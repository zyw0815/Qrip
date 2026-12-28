"""Windows-only WSL primitives for the live Apple Music validation (#101).

This module deliberately does not change or inherit the macOS Lima launcher.
It never repairs Windows, chooses a default distro, or shuts down shared WSL.
Only a checksum-verified image and a matching host/guest ownership pair permit
execution. The desktop wizard will be connected after the native live test.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import subprocess
import time
from wsl_diagnostics import sanitize as safe_diagnostics, STAGES, extract_failure


class WslRuntimeError(RuntimeError):
    pass


def decode_wsl_output(data: bytes) -> str:
    """WSL management replies are UTF-16; Linux command output is UTF-8."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16").strip()
    encoding = "utf-16-le" if b"\x00" in data[:100] else "utf-8"
    return data.decode(encoding, errors="replace").strip()


def _registry_state():
    import winreg

    distributions, default = {}, None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Lxss")
    except FileNotFoundError:
        return distributions, default
    with key:
        try:
            default = winreg.QueryValueEx(key, "DefaultDistribution")[0]
        except FileNotFoundError:
            pass
        for index in range(winreg.QueryInfoKey(key)[0]):
            identifier = winreg.EnumKey(key, index)
            with winreg.OpenKey(key, identifier) as child:
                name = winreg.QueryValueEx(child, "DistributionName")[0]
                base = winreg.QueryValueEx(child, "BasePath")[0]
                version = winreg.QueryValueEx(child, "Version")[0]
            if name.casefold() in distributions and name.casefold().startswith('qrip-apple-'):
                raise WslRuntimeError('wsl_owner_conflict')
            distributions[name.casefold()] = {
                "id": identifier, "base_path": base, "version": version,
            }
    return distributions, default


class ManagedWsl:
    MARKER = "/etc/qrip-managed-owner"

    def __init__(self, directory, *, name="Qrip-Apple-Validation-x64",
                 runner=subprocess.run, registry=_registry_state,
                 launcher=subprocess.Popen):
        if not re.fullmatch(r"Qrip-Apple-[A-Za-z0-9-]{1,64}", name):
            raise ValueError("invalid_qrip_distro_name")
        raw = Path(directory).absolute()
        if raw == Path(raw.anchor) or raw.resolve() != raw:
            raise ValueError("invalid_wsl_state_directory")
        self.directory = raw
        self.install_directory = raw / "distro"
        self.record_path = raw / "managed-distro.json"
        self.name = name
        self.runner = runner
        self.registry = registry
        self.launcher = launcher
        self._keepalive = None
        self.binary = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/wsl.exe")
        self.diagnostic_path = raw / 'wsl-diagnostics.json'
        self._diagnostic = {}
        try:
            if (self.directory.resolve() == self.directory and not self.diagnostic_path.is_symlink()
                    and self.diagnostic_path.stat().st_size <= 65536):
                self._diagnostic = safe_diagnostics(json.loads(self.diagnostic_path.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass

    @staticmethod
    def _environment():
        environment = dict(os.environ)
        for key in ("QRIP_API_TOKEN", "QRIP_APPLE_API_TOKEN"):
            environment.pop(key, None)
        return environment

    def _remember_command(self, value):
        value = safe_diagnostics({'command': value}).get('command', {})
        self._diagnostic['command'] = value
        if value.get('state') != 'completed':
            failures = self._diagnostic.setdefault('failures', [])
            failures.append(value)
            if len(failures) > 4:
                failures[:] = [failures[0], *failures[-3:]]
        # Best effort only: diagnostics cannot replace the original failure.
        try:
            if self.directory.resolve() != self.directory or not self.directory.is_dir():
                return
            temporary = self.directory / ('.wsl-diagnostic-' + secrets.token_hex(12))
            try:
                with temporary.open('x', encoding='utf-8') as output:
                    json.dump(safe_diagnostics(self._diagnostic), output)
                temporary.replace(self.diagnostic_path)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass

    def _command(self, *arguments, input=None, timeout=30, binary=False, stage='management'):
        stage = stage if stage in STAGES else 'management'
        try:
            result = self.runner([self.binary, *arguments], input=input,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                env=self._environment(), check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            self._remember_command({'stage': stage, 'state': 'timeout'})
            raise WslRuntimeError("wsl_command_timed_out") from None
        except OSError as error:
            self._remember_command({'stage': stage, 'state': 'unavailable', 'winerror': getattr(error, 'winerror', None)})
            raise WslRuntimeError('wsl_command_unavailable') from None
        if result.returncode:
            # Never put arbitrary guest output or account data in an exception.
            self._remember_command({'stage': stage, 'state': 'failed', 'exit_code': result.returncode,
                **extract_failure(result.stdout, result.stderr)})
            error = WslRuntimeError('wsl_command_failed')
            error.exit_code = result.returncode
            raise error
        self._remember_command({'stage': stage, 'state': 'completed', 'exit_code': 0})
        return result.stdout if binary else decode_wsl_output(result.stdout)

    def _guest(self, *arguments, input=None, timeout=30, binary=False, stage='guest_command'):
        return self._command("--distribution", self.name, "--user", "root",
            "--cd", "/", "--exec", *arguments, input=input, timeout=timeout, binary=binary, stage=stage)

    def _start_guest(self):
        # First-import boot failures must not be confused with marker-script
        # failures. Retry only known transient host errors, never re-import (#121).
        transient = {'HCS_E_CONNECTION_TIMEOUT', 'HCS_E_CONNECTION_CLOSED', 'WSAENOTCONN', 'VM_E_INVALID_STATE'}
        for attempt in range(3):
            try:
                self._guest('/bin/true', input=b'', timeout=90, stage='start_guest')
                return
            except WslRuntimeError as error:
                diagnostic = self._diagnostic.get('command', {})
                if attempt < 2 and diagnostic.get('error_id') in transient:
                    time.sleep(2 * (attempt + 1))
                    continue
                code = 'wsl_guest_start_timeout' if str(error) == 'wsl_command_timed_out' else 'wsl_guest_start_failed'
                raise WslRuntimeError(code) from None

    def _write_record(self, record):
        temporary = self.directory / (".managed-" + secrets.token_hex(12))
        try:
            with temporary.open("x", encoding="utf-8") as output:
                json.dump(record, output, indent=2)
            temporary.replace(self.record_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _check_paths(self):
        if self.directory.resolve() != self.directory or self.install_directory.resolve() != self.install_directory:
            raise WslRuntimeError("wsl_state_directory_replaced")

    def _host_record(self, *, phases=('owned',)):
        self._check_paths()
        if self.record_path.is_symlink() or not self.record_path.is_file() or self.record_path.stat().st_size > 65536:
            raise WslRuntimeError("wsl_owner_missing")
        try:
            record = json.loads(self.record_path.read_text(encoding="utf-8"))
            valid = (isinstance(record, dict) and type(record.get('schema')) is int and record.get("schema") == 1 and record.get("name") == self.name
                and record.get("install_directory") == str(self.install_directory)
                and isinstance(record.get('owner'), str) and re.fullmatch(r"[a-f0-9]{64}", record['owner'])
                and record.get("phase") in phases)
        except (OSError, ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise WslRuntimeError("wsl_owner_mismatch")
        return record

    def _registration(self):
        entry = self.registry()[0].get(self.name.casefold())
        if entry is None:
            return None
        if not isinstance(entry, dict) or type(entry.get('version')) is not int or entry.get('version') != 2 or not isinstance(entry.get('base_path'), str):
            raise WslRuntimeError('wsl_owner_mismatch')
        base = entry["base_path"].removeprefix("\\\\?\\")
        if Path(base).resolve() != self.install_directory.resolve():
            raise WslRuntimeError("wsl_install_directory_mismatch")
        return entry

    def _owned_record(self):
        record = self._host_record()
        if self._registration() is None:
            raise WslRuntimeError('wsl_owner_mismatch')
        if self._guest("/bin/cat", self.MARKER, stage='verify_owner') != record["owner"]:
            self._diagnostic['marker'] = 'mismatch'
            raise WslRuntimeError("wsl_guest_owner_mismatch")
        self._diagnostic['marker'] = 'matched'
        return record

    def _import_location_state(self):
        self._check_paths()
        try:
            mode = self.install_directory.lstat().st_mode
            if not stat.S_ISDIR(mode):
                raise WslRuntimeError('wsl_state_directory_replaced')
            return 'nonempty' if any(self.install_directory.iterdir()) else 'empty'
        except FileNotFoundError:
            return 'missing'
        except OSError:
            # A denied/incomplete check is not proof that a disk is absent.
            raise WslRuntimeError('wsl_storage_inspection_failed') from None

    def _assert_unregistered_location(self, *, skip_current=False):
        target = self.install_directory.resolve()
        for key, entry in self.registry()[0].items():
            if skip_current and key == self.name.casefold():
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get('base_path'), str):
                raise WslRuntimeError('wsl_storage_inspection_failed')
            base = Path(entry['base_path'].removeprefix('\\\\?\\')).resolve()
            if base == target or base in target.parents or target in base.parents:
                raise WslRuntimeError('wsl_owner_conflict')

    def creation_needs_image(self, *, sha256):
        self._check_paths()
        if not self.record_path.exists() and not self.record_path.is_symlink():
            # Missing app data does not mean a registered distro or its disk
            # disappeared. Offer owner recovery before fetching another image.
            if self.name.casefold() in self.registry()[0] or self._import_location_state() != 'missing':
                raise WslRuntimeError('wsl_owner_conflict')
            self._assert_unregistered_location()
            return True
        record = self._host_record(phases=('owned', 'importing', 'imported'))
        if record['phase'] != 'owned' and record.get('image_sha256') != sha256:
            raise WslRuntimeError('wsl_import_image_mismatch')
        if self._registration() is not None:
            self._assert_unregistered_location(skip_current=True)
            if record['phase'] == 'owned':
                self._owned_record()
            return False
        if record.get('image_sha256') != sha256:
            raise WslRuntimeError('wsl_import_image_mismatch')
        self._assert_unregistered_location()
        # A WSL reset may remove both registration and disk but leave Qrip's
        # host intent. Recreate only at that validated, provably empty location.
        if self._import_location_state() == 'nonempty':
            raise WslRuntimeError('wsl_partial_import_needs_review')
        if record['phase'] in ('imported', 'owned'):
            self._diagnostic['recovery'] = 'reimport_required'
        return True

    def _begin_reimport(self, record):
        original = self.record_path.read_bytes()
        if json.loads(original) != record:
            raise WslRuntimeError('wsl_owner_mismatch')
        backup = self.directory / ('managed-distro-before-rebuild-' + secrets.token_hex(12) + '.json')
        with backup.open('xb') as output:
            output.write(original)
            output.flush()
            os.fsync(output.fileno())
        # A new guest must not inherit completed configuration/session flags.
        replacement = {'schema': 1, 'name': self.name, 'owner': secrets.token_hex(32),
            'install_directory': str(self.install_directory), 'image_sha256': record['image_sha256'],
            'phase': 'importing'}
        self._write_record(replacement)
        self._diagnostic['recovery'] = 'reimporting'
        return replacement

    def diagnostics(self):
        value = safe_diagnostics(self._diagnostic)
        value['record_phase'] = 'missing'
        try:
            if self.record_path.exists() or self.record_path.is_symlink():
                value['record_phase'] = self._host_record(phases=('owned', 'importing', 'imported'))['phase']
        except (OSError, ValueError, WslRuntimeError):
            value['record_phase'] = 'invalid'
        try:
            value['registration'] = 'matched' if self._registration() else 'missing'
        except WslRuntimeError:
            value['registration'] = 'mismatch'
        except Exception:
            value['registration'] = 'unknown'
        try:
            value['storage'] = self._import_location_state()
        except WslRuntimeError as error:
            value['storage'] = 'unavailable' if str(error) == 'wsl_storage_inspection_failed' else 'invalid'
        except (OSError, ValueError, RuntimeError):
            value['storage'] = 'unavailable'
        return safe_diagnostics(value)

    def create(self, image, *, sha256):
        if platform.system() != "Windows" or platform.machine().lower() not in ("amd64", "x86_64"):
            raise WslRuntimeError("windows_x64_required")
        self._check_paths()
        entries, old_default = self.registry()
        existing = self.record_path.exists() or self.record_path.is_symlink()
        if not existing and (self.name.casefold() in entries or self.install_directory.exists()):
            raise WslRuntimeError("wsl_owner_conflict")
        if not isinstance(sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", sha256):
            raise WslRuntimeError("invalid_wsl_image")
        needs_image = self.creation_needs_image(sha256=sha256)
        if needs_image:
            source = Path(image) if image is not None else None
            if source is None or source.is_symlink() or not source.is_file():
                raise WslRuntimeError('invalid_wsl_image')
            with source.open('rb') as image_file:
                if hashlib.file_digest(image_file, 'sha256').hexdigest() != sha256:
                    raise WslRuntimeError('wsl_image_checksum_mismatch')
        if existing:
            record = self._host_record(phases=('owned', 'importing', 'imported'))
            if record['phase'] == 'owned' and not needs_image:
                self._owned_record()
                return
            if needs_image and (record['phase'] != 'importing'
                    or record.get('bootstrap_complete') or record.get('wsl_configured')):
                # Recheck immediately before replacing the intent; never clean
                # up a disk or change any registration to make this check pass.
                if not self.creation_needs_image(sha256=sha256):
                    raise WslRuntimeError('wsl_owner_conflict')
                record = self._begin_reimport(record)
        else:
            self.directory.mkdir(parents=True, exist_ok=True)
            record = {"schema": 1, "name": self.name, "owner": secrets.token_hex(32),
                "install_directory": str(self.install_directory), "image_sha256": sha256, "phase": "importing"}
            # Refuse to replace an intent created by a concurrent Qrip process.
            with self.record_path.open('x', encoding='utf-8') as output:
                json.dump(record, output, indent=2)
        if needs_image:
            self._command('--import', self.name, str(self.install_directory), str(source.resolve()),
                '--version', '2', timeout=600, stage='import_distro')
        record["phase"] = "imported"
        self._write_record(record)
        if self._registration() is None:
            raise WslRuntimeError("wsl_import_registration_mismatch")
        self._start_guest()
        marker_script = ("set -eu\numask 077\nmarker=" + self.MARKER + "\n"
            + "test ! -L \"$marker\" || exit 74\nif test -e \"$marker\"; then\n"
            + " test -f \"$marker\" && test \"$(cat \"$marker\")\" = '" + record['owner'] + "' || exit 74\nelse\n"
            + " for path in /var/lib/qrip-wrapper /opt/qrip-wrapper /etc/systemd/system/qrip-wrapper.service; do\n"
            + "  test ! -e \"$path\" && test ! -L \"$path\" || exit 75\n done\n"
            + " set -C\n printf '%s' '" + record['owner'] + "' > \"$marker\"\nfi\n").encode()
        try:
            self._guest('/bin/sh', '-s', input=marker_script, timeout=120, stage='initialize_owner')
        except WslRuntimeError as error:
            if getattr(error, 'exit_code', None) in (74, 75):
                raise WslRuntimeError('wsl_guest_owner_mismatch' if error.exit_code == 74 else 'wsl_partial_guest_needs_review') from None
            raise
        record["phase"] = "owned"
        self._write_record(record)
        if self._diagnostic.get('recovery') == 'reimporting':
            self._diagnostic['recovery'] = 'reimported'
        self._owned_record()
        # An initially absent default may be assigned by WSL's first import.
        # Never issue --set-default or replace a pre-existing default.
        if old_default is not None and self.registry()[1] != old_default:
            raise WslRuntimeError("wsl_existing_default_changed")

    def run(self, *arguments, input=None, timeout=30, binary=False, stage='guest_command'):
        self._owned_record()
        return self._guest(*arguments, input=input, timeout=timeout, binary=binary, stage=stage)

    def keep_alive(self):
        """Keep WSL active only while this application's stdin pipe is open.

        systemd services alone do not keep a WSL instance running. No shell,
        Windows drive, account data or administrator process is involved here.
        An abrupt application exit closes the pipe too, allowing cat to exit.
        """
        self._owned_record()
        if self._keepalive is not None and self._keepalive.poll() is None:
            return
        self.release()
        try:
            self._keepalive = self.launcher([self.binary, "--distribution", self.name,
                "--user", "qrip", "--cd", "/", "--exec", "/bin/cat"], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=self._environment(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            raise WslRuntimeError("wsl_keepalive_failed") from None

    def release(self):
        """Release only our own subprocess; never use a stored PID to kill it."""
        process, self._keepalive = self._keepalive, None
        if process is None:
            return
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def stop(self):
        self._owned_record()
        self._command("--terminate", self.name, stage='stop_distro')
        self.release()
