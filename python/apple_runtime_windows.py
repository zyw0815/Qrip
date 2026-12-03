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
import subprocess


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

    @staticmethod
    def _environment():
        environment = dict(os.environ)
        for key in ("QRIP_API_TOKEN", "QRIP_APPLE_API_TOKEN"):
            environment.pop(key, None)
        return environment

    def _command(self, *arguments, input=None, timeout=30, binary=False):
        try:
            result = self.runner([self.binary, *arguments], input=input,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                env=self._environment(), check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise WslRuntimeError("wsl_command_timed_out") from None
        if result.returncode:
            # Never put arbitrary guest output or account data in an exception.
            raise WslRuntimeError("wsl_command_failed")
        return result.stdout if binary else decode_wsl_output(result.stdout)

    def _guest(self, *arguments, input=None, timeout=30, binary=False):
        return self._command("--distribution", self.name, "--user", "root",
            "--exec", *arguments, input=input, timeout=timeout, binary=binary)

    def _write_record(self, record):
        temporary = self.directory / (".managed-" + secrets.token_hex(12))
        try:
            with temporary.open("x", encoding="utf-8") as output:
                json.dump(record, output, indent=2)
            temporary.replace(self.record_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _owned_record(self):
        if self.directory.resolve() != self.directory or self.install_directory.resolve() != self.install_directory:
            raise WslRuntimeError("wsl_state_directory_replaced")
        if self.record_path.is_symlink() or not self.record_path.is_file() or self.record_path.stat().st_size > 65536:
            raise WslRuntimeError("wsl_owner_missing")
        try:
            record = json.loads(self.record_path.read_text(encoding="utf-8"))
            valid = (record.get("schema") == 1 and record.get("name") == self.name
                and record.get("install_directory") == str(self.install_directory)
                and re.fullmatch(r"[a-f0-9]{64}", record.get("owner", ""))
                and record.get("phase") == "owned")
        except (ValueError, TypeError, AttributeError):
            valid = False
        entry = self.registry()[0].get(self.name.casefold())
        if not valid or entry is None or entry["version"] != 2:
            raise WslRuntimeError("wsl_owner_mismatch")
        base = entry["base_path"].removeprefix("\\\\?\\")
        if Path(base).resolve() != self.install_directory.resolve():
            raise WslRuntimeError("wsl_install_directory_mismatch")
        if self._guest("/bin/cat", self.MARKER) != record["owner"]:
            raise WslRuntimeError("wsl_guest_owner_mismatch")
        return record

    def create(self, image, *, sha256):
        if platform.system() != "Windows" or platform.machine().lower() not in ("amd64", "x86_64"):
            raise WslRuntimeError("windows_x64_required")
        if self.record_path.exists():
            self._owned_record()
            return
        entries, old_default = self.registry()
        if self.name.casefold() in entries or self.install_directory.exists():
            raise WslRuntimeError("wsl_owner_conflict")
        source = Path(image)
        if source.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", sha256):
            raise WslRuntimeError("invalid_wsl_image")
        with source.open("rb") as image_file:
            if hashlib.file_digest(image_file, "sha256").hexdigest() != sha256:
                raise WslRuntimeError("wsl_image_checksum_mismatch")
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {"schema": 1, "name": self.name, "owner": secrets.token_hex(32),
            "install_directory": str(self.install_directory), "image_sha256": sha256,
            "phase": "importing"}
        # Refuse to replace a record created by a concurrent Qrip process.
        with self.record_path.open("x", encoding="utf-8") as output:
            json.dump(record, output, indent=2)
        self._command("--import", self.name, str(self.install_directory), str(source.resolve()),
            "--version", "2", timeout=600)
        record["phase"] = "imported"
        self._write_record(record)
        entry = self.registry()[0].get(self.name.casefold())
        if entry is None or Path(entry["base_path"].removeprefix("\\\\?\\")).resolve() != self.install_directory.resolve():
            raise WslRuntimeError("wsl_import_registration_mismatch")
        marker_script = ("set -eu\numask 077\ntest ! -e " + self.MARKER
            + "\nprintf '%s' '" + record["owner"] + "' > " + self.MARKER + "\n").encode()
        self._guest("/bin/sh", "-s", input=marker_script, timeout=120)
        record["phase"] = "owned"
        self._write_record(record)
        self._owned_record()
        # An initially absent default may be assigned by WSL's first import.
        # Never issue --set-default or replace a pre-existing default.
        if old_default is not None and self.registry()[1] != old_default:
            raise WslRuntimeError("wsl_existing_default_changed")

    def run(self, *arguments, input=None, timeout=30, binary=False):
        self._owned_record()
        return self._guest(*arguments, input=input, timeout=timeout, binary=binary)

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
                "--user", "qrip", "--exec", "/bin/cat"], stdin=subprocess.PIPE,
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
        self._command("--terminate", self.name)
        self.release()
