"""Windows WSL2 desktop lifecycle. Independent of the macOS Lima launcher."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

import click
import httpx

from apple_runtime_probe import probe_native
from apple_runtime_windows import ManagedWsl, WslRuntimeError
from windows_runtime_assets import BINARIES, installation_payload, guest_install_script, validate_assets
from windows_system import (ROOTFS, WSL, OPTIONAL_REQUIRED, SERVICE_FAILURE_CODES, WindowsSystem,
    WindowsSetupError, import_component, secure_directory, verified_download, version_tuple)


class WindowsAppleRuntime:
    def __init__(self, *, env=None):
        from apple_runtime import loopback_url
        self.env = dict(os.environ if env is None else env)
        self.data = Path(self.env.get('QRIP_DATA_DIR') or click.get_app_dir('Qrip')).expanduser().resolve()
        self.directory = self.data / 'apple-runtime'
        self.library_path = self.directory / 'apple-libraries'
        self.resources = Path(self.env['QRIP_RUNTIME_RESOURCES']).expanduser().resolve() if self.env.get('QRIP_RUNTIME_RESOURCES') else None
        self.url = loopback_url(self.env.get('QRIP_WRAPPER_URL', 'http://127.0.0.1:18080'))
        self.port = urlsplit(self.url).port
        identity = hashlib.sha256(str(self.directory).casefold().encode()).hexdigest()[:10]
        self.wsl = ManagedWsl(self.directory / 'wsl', name='Qrip-Apple-x64-' + identity)
        self.system = WindowsSystem(self.directory / 'windows-system')
        self._lock = asyncio.Lock()
        self._prepare_task = None
        self._session_restore_task = None
        self._native_generation = 0
        self._owner_recovery = None
        self._cancelled = threading.Event()
        self._native_verified = False
        self._owned_running = False
        self._system_active = False
        self._image_spec = ROOTFS
        self._environment_action = None
        self._inspection = None
        self._inspection_task = None
        self._inspection_time = 0
        self._assets_available = None
        self._caps = {'runtime_kind': 'wsl2', 'can_prepare': False, 'can_acquire_installer': False,
            'can_import_package': False, 'can_import_runtime': False}
        self._state = {'state': 'stopped', 'code': 'windows_prepare_required', 'progress': 0, **self._caps}
        self.intent_path = self.directory / 'windows-prepare-intent.json'

    def _set(self, state, code, progress=0, *, download=None):
        self._state = {'state': state, 'code': code, 'progress': progress, **self._caps,
            'can_cancel': state == 'preparing' and not self._system_active}
        if download:
            self._state['download'] = download
        if self._environment_action:
            self._state['environment_action'] = self._environment_action
        return dict(self._state)

    async def _file(self, function, *args, **kwargs):
        # Do not abandon a file publisher/importer while a retry takes its lock.
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    def _check_cancelled(self):
        if self._cancelled.is_set():
            raise WindowsSetupError('runtime_cancelled')

    def _write_intent(self, pending=True):
        if not pending:
            self.intent_path.unlink(missing_ok=True)
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.intent_path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'schema': 1, 'action': 'prepare'}))
        temporary.replace(self.intent_path)

    async def _inspect(self, *, refresh=False, background=False):
        async def inspect():
            try:
                if platform.system() != 'Windows':
                    value = {'supported': False, 'virtualization_available': False, 'wsl_ready': False}
                else:
                    value = await self._file(self.system.inspect)
                self._inspection = value
            except Exception:
                self._inspection = {'detection_failed': True}
            self._inspection_time = time.monotonic()
            return self._inspection
        running = self._inspection_task and not self._inspection_task.done()
        if not running and (refresh or self._inspection is None or time.monotonic() - self._inspection_time > 60):
            self._inspection_task = asyncio.create_task(inspect())
            running = True
        if running:
            # HTTP polls/export must not wait for CIM, --version or COM. Share
            # one bounded worker so repeated eight-second polls cannot pile up.
            return None if background else await asyncio.shield(self._inspection_task)
        return self._inspection

    async def capabilities(self):
        try:
            info = await self._inspect(background=True)
            if info is None:
                return {**self._caps, 'detection_pending': True}
            if info.get('detection_failed'):
                raise WindowsSetupError('windows_detection_failed')
            supported = info.get('supported') is True
            available = supported and info.get('virtualization_available') is True
            ready = available and info.get('wsl_ready') is True and not info.get('reboot_required')
            blocked = await self._file(self.system.repair_blocked, info)
            installed = max(version_tuple(info.get('wsl_version')), version_tuple(info.get('installed_wsl_version')))
            # Discovery must stay offline. A newer 3.x may have its own
            # reviewed MSI; only the explicit repair checks the live index.
            newer = bool(installed and installed[0] > 3)
            unknown = not installed and info.get('service') not in (None, 'Missing') and not info.get('pinned_msi_installed')
            optional = info.get('wsl_check_code') == OPTIONAL_REQUIRED
            unavailable = self._state['code'] == 'windows_feature_unavailable'
            service_failed = self._state['state'] == 'failed' and self._state['code'] in SERVICE_FAILURE_CODES
            assets = False
            if ready and self.resources is not None:
                if self._assets_available is None:
                    try:
                        await self._file(validate_assets, self.resources)
                        self._assets_available = True
                    except (OSError, ValueError):
                        self._assets_available = False
                assets = self._assets_available
            self._caps = {'runtime_kind': 'wsl2', 'can_prepare': available,
                'windows_support': info.get('windows_support', 'unsupported'),
                'can_system_prepare': available and not ready and not info.get('reboot_required') and not blocked
                    and not unavailable and (optional or (not newer and not unknown)),
                'optional_component_required': optional,
                'can_acquire_installer': ready and assets and not service_failed, 'can_import_package': ready and not service_failed,
                'can_import_runtime': False, 'supported': supported,
                'apple_package_present': (self.library_path / 'verification.json').is_file()}
            return dict(self._caps)
        except Exception:
            self._caps = {**self._caps, 'can_prepare': True, 'can_system_prepare': False,
                'can_acquire_installer': False, 'can_import_package': False}
            return {**self._caps, 'code': 'windows_detection_failed'}

    def _recovery_available(self):
        return not (self._system_active or self._lock.locked() or
            (self._prepare_task is not None and not self._prepare_task.done()))

    async def check_existing_environment(self):
        from wsl_owner_recovery import inspect
        if not self._recovery_available():
            raise WslRuntimeError('wsl_recovery_busy')
        async with self._lock:
            self._owner_recovery = None
            try:
                info = await self._inspect(refresh=True)
                if not info or not all(info.get(key) for key in ('supported', 'virtualization_available', 'wsl_ready')) or info.get('reboot_required'):
                    raise WslRuntimeError('wsl_recovery_unavailable')
                candidate = await self._file(inspect, self.wsl, self.port)
                recovery_id = secrets.token_hex(32)
                self._owner_recovery = (recovery_id, time.monotonic() + 300, candidate)
                self.wsl._diagnostic['record_recovery'] = 'checked'
                return {'recovery_id': recovery_id}
            except WslRuntimeError as error:
                self.wsl._diagnostic['record_recovery'] = str(error).removeprefix('wsl_recovery_')
                raise

    async def recover_existing_environment(self, recovery_id, *, confirmed=False):
        from wsl_owner_recovery import restore
        if confirmed is not True:
            raise WslRuntimeError('wsl_recovery_not_confirmed')
        if not self._recovery_available():
            raise WslRuntimeError('wsl_recovery_busy')
        async with self._lock:
            checked, self._owner_recovery = self._owner_recovery, None
            try:
                if not checked or not secrets.compare_digest(recovery_id, checked[0]) or time.monotonic() > checked[1]:
                    raise WslRuntimeError('wsl_recovery_expired')
                self._cancelled.clear()
                record = await self._file(restore, self.wsl, checked[2], self.port)
                self.wsl._diagnostic['record_recovery'] = 'restored'
                self._set('stopped', 'wsl_record_recovered')
                return await self._resume_recovered(record)
            except WslRuntimeError as error:
                self.wsl._diagnostic['record_recovery'] = str(error).removeprefix('wsl_recovery_')
                raise

    async def _resume_recovered(self, record):
        self._environment_action = 'recovered' if record.get('recovered_record') else 'resumed'
        # The record is restored, not a license to reinstall over unknown data.
        # Start the checked old unit only; never stop, re-import or copy payloads.
        await self._file(self.wsl.keep_alive)
        self._owned_running = True
        await self._file(self.wsl.run, '/usr/bin/systemctl', 'start', 'qrip-wrapper.service', timeout=30, stage='start_runtime')
        self._native_verified = False
        for _ in range(10):
            self._check_cancelled()
            if await self._probe():
                if not record.get('bootstrap_complete'):
                    record['bootstrap_complete'] = True
                    await self._file(self.wsl._write_record, record)
                self._native_generation += 1
                self._write_intent(False)
                return self._set('ready', 'runtime_ready', 100)
            await asyncio.sleep(1)
        return self._set('failed', 'runtime_health_failed')

    async def _probe(self):
        self._native_verified = await probe_native(self.url, previously_verified=self._native_verified)
        return self._native_verified

    async def _pending_verification(self):
        # A restarted desktop must not recycle an owned worker that is waiting
        # for a code. This is not advertised as a new successful native probe.
        try:
            from gamdl.api.wrapper import WrapperApi
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3) as client:
                info = await client.get(self.url + '/info')
                info.raise_for_status()
                WrapperApi.validate_info(info.json())
                response = await client.get(self.url + '/session/challenge')
                if response.status_code != 202:
                    return False
                value = response.json()
                return (isinstance(value, dict) and isinstance(value.get('challenge_id'), str)
                    and 0 < len(value['challenge_id']) <= 128)
        except Exception:
            return False

    async def status(self):
        if self._lock.locked() or (self._prepare_task and not self._prepare_task.done()):
            return dict(self._state)
        caps = await self.capabilities()
        if caps.get('detection_pending'):
            return {**self._state, **caps} if self._state['state'] == 'failed' else self._set('checking', 'windows_checking')
        if caps.get('code'):
            return self._set('failed', caps['code'])
        info = await self._inspect(background=True)
        if info is None:
            return self._set('checking', 'windows_checking')
        if not info.get('supported') or not info.get('virtualization_available') or info.get('reboot_required') or not info.get('wsl_ready'):
            self._native_verified = False
        if not info.get('supported'):
            return self._set('unsupported', 'windows_x64_required')
        if not info.get('virtualization_available'):
            return self._set('unavailable', 'windows_virtualization_required')
        if info.get('reboot_required'):
            return self._set('needs_reboot', 'windows_restart_required')
        if not info.get('wsl_ready'):
            if await self._file(self.system.repair_blocked, info):
                return self._set('failed', 'wsl_repair_restart_required')
            # Polling/export must not erase the UAC/MSI/postcheck failure that
            # explains why another authorization would repeat the loop (#121).
            if self._state['code'] == 'windows_component_verified' and self._state['state'] == 'needs_admin' and not info.get('wsl_check_code'):
                return {**self._state, **caps}
            if (self._state['state'] == 'failed' and
                    (info.get('wsl_check_code') != OPTIONAL_REQUIRED or self._state['code'] in
                     (OPTIONAL_REQUIRED, 'windows_feature_unavailable', 'uac_denied', 'windows_prerequisites_failed'))):
                return {**self._state, **caps}
            if info.get('wsl_check_code'):
                return self._set('failed', info['wsl_check_code'])
            return self._set('needs_admin', 'windows_prerequisites_required')
        if self._state.get('download', {}).get('component') == 'wsl' or self._state['code'] in (OPTIONAL_REQUIRED, 'windows_feature_unavailable'):
            self._set('stopped', 'windows_prepare_required')
        if await self._probe():
            return self._set('ready', 'runtime_ready', 100)
        if self._state['code'] == 'windows_component_verified' and self._state['state'] == 'stopped':
            return {**self._state, **caps}
        if self._state['state'] in ('failed', 'needs_package') and self._state['code'] != 'windows_detection_failed':
            return {**self._state, **caps}
        return self._set('stopped', 'windows_prepare_required')

    async def begin_prepare(self, *, repair=False, system=False):
        if self._lock.locked() or (self._prepare_task and not self._prepare_task.done()):
            return dict(self._state)
        self._cancelled.clear()
        self._environment_action = None
        self._set('preparing', 'windows_checking', 2)
        self._prepare_task = asyncio.create_task(self._background(repair=repair, system=system))
        return dict(self._state)

    async def _background(self, *, repair=False, system=False):
        try:
            generation = self._native_generation
            result = await self._prepare(repair=repair, system=system)
            if result.get('state') == 'ready' and self._native_generation != generation:
                # Session restoration takes the session lock and may await
                # prepare(). Run it after this preparation task can finish,
                # rather than deadlocking a startup restore awaiting us.
                self._session_restore_task = asyncio.create_task(self._restore_saved_session())
            return result
        except asyncio.CancelledError:
            return self._set('stopped', 'runtime_cancelled')
        except (WindowsSetupError, WslRuntimeError, ValueError) as error:
            code = str(error)
            if not re.fullmatch('[a-z_]{1,80}', code):
                code = 'runtime_start_failed'
            if code in ('wsl_owner_conflict', 'wsl_owner_mismatch', 'wsl_guest_owner_mismatch',
                    'wsl_install_directory_mismatch', 'wsl_partial_import_needs_review'):
                self._environment_action = 'conflict'
            if code == 'windows_feature_unavailable':
                self._caps['can_system_prepare'] = False
            return self._set('stopped' if code == 'runtime_cancelled' else 'failed', code,
                download=getattr(error, 'download', None))
        except Exception:
            return self._set('failed', 'runtime_start_failed')

    async def _restore_saved_session(self):
        if not self.env.get('QRIP_API_TOKEN'):
            return
        from auth import apple_settings
        if not apple_settings().get('apple_connected'):
            return
        from apple_integration import restore_apple, get_provider, apple_restore_status
        # Startup already owns a session restore that is awaiting prepare().
        # Let it finish instead of posting a second native restore afterward.
        if apple_restore_status().get('state') == 'restoring':
            return
        try:
            await restore_apple()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # A rejected concurrent operation must not close its provider.
            if getattr(error, 'status_code', None) == 409:
                return
            # Do not leave cached authenticated=True after a failed native
            # restore. Saved credentials stay in the owned guest for retry.
            try:
                await get_provider().close()
            except Exception:
                pass

    async def prepare(self):
        if not self._prepare_task or self._prepare_task.done():
            previous = self._prepare_task
            state = await self.begin_prepare()
            if self._prepare_task is previous:
                return state  # An import/recovery holds the same slot.
        return await asyncio.shield(self._prepare_task)

    async def _prepare(self, *, repair=False, system=False):
        if self._lock.locked():
            return dict(self._state)
        async with self._lock:
            # A recheck may change the required action after the user read the prompt.
            authorized_optional = self._caps.get('optional_component_required', False)
            self._set('preparing', 'windows_checking', 2)
            await self.capabilities()
            info = await self._inspect(refresh=True)
            await self.capabilities()
            if info.get('detection_failed'):
                return self._set('failed', 'windows_detection_failed')
            if not info.get('supported'):
                return self._set('unsupported', 'windows_x64_required')
            if not info.get('virtualization_available'):
                return self._set('unavailable', 'windows_virtualization_required')
            await self._file(secure_directory, self.directory)
            self._write_intent()
            if info.get('reboot_required'):
                return self._set('needs_reboot', 'windows_restart_required')
            if not info.get('wsl_ready'):
                if await self._file(self.system.repair_blocked, info):
                    return self._set('failed', 'wsl_repair_restart_required')
                if not system or authorized_optional != (info.get('wsl_check_code') == OPTIONAL_REQUIRED):
                    if info.get('wsl_check_code'):
                        return self._set('failed', info['wsl_check_code'])
                    return self._set('needs_admin', 'windows_prerequisites_required')
                await self._file(secure_directory, self.system.directory)
                def system_progress(detail):
                    # The transfer is cancellable, an authorized installer is not.
                    self._system_active = detail is None
                    self._set('preparing', 'windows_system_repair', 5, download=detail)
                self.system.notify = system_progress
                system_progress(None)
                try:
                    result = await self._file(self.system.repair, info, cancelled=self._cancelled)
                finally:
                    self.system.notify = None
                    self._system_active = False
                self._inspection = None
                self._native_verified = False
                if result.get('reboot_required'):
                    return self._set('needs_reboot', 'windows_restart_required')
                info = await self._inspect(refresh=True)
                await self._file(self.system.record_postcheck, info)
                await self.capabilities()
                if not info.get('wsl_ready'):
                    if info.get('wsl_check_code') == OPTIONAL_REQUIRED and result.get('stage') != 'wsl_feature':
                        raise WindowsSetupError(OPTIONAL_REQUIRED)
                    raise WindowsSetupError('wsl_repair_restart_required')
            self._check_cancelled()
            existing = None
            if self.wsl.record_path.exists() or self.wsl.record_path.is_symlink():
                existing = await self._file(self.wsl._host_record, phases=('owned', 'importing', 'imported'))
            # An interrupted import remains bound to its original verified image.
            # A newer catalogue must not invalidate an already registered guest.
            required_sha = (existing or {}).get('image_sha256')
            if required_sha is not None and (not isinstance(required_sha, str) or not re.fullmatch('[a-f0-9]{64}', required_sha)):
                raise WslRuntimeError('wsl_import_image_mismatch')
            digest = required_sha or ROOTFS['sha256']
            needs_image = await self._file(self.wsl.creation_needs_image, sha256=digest)
            if existing is not None:
                # A partial/lost guest must finish create() before the worker
                # updater can require a verified owner (#121, #122).
                if existing['phase'] == 'owned' and not needs_image:
                    existing = await self._file(self.wsl._owned_record)
            owned = existing is not None and existing['phase'] == 'owned' and not needs_image
            if owned:
                self._environment_action = 'existing' if existing.get('bootstrap_complete') else 'continued'
            elif existing and not needs_image:
                self._environment_action = 'continued'
            upgrade = False
            if self.resources is not None and owned:
                # A successful handshake alone cannot identify the worker build.
                installed = await self._file(self.wsl.run, '/bin/sh', '-c',
                    'if test -f /var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker; then '
                    'sha256sum /var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker; else printf missing; fi')
                upgrade = installed.split(' ', 1)[0] != BINARIES['apple-music-worker']
            if owned and (repair or upgrade) and await self._pending_verification():
                # Do not destroy a user's in-progress 2FA continuation.
                await self._file(self.wsl.keep_alive)
                self._owned_running = True
                self._write_intent(False)
                return self._set('stopped', 'windows_verification_pending')
            if owned and existing.get('recovered_record') is True and not existing.get('bootstrap_complete') and not upgrade:
                return await self._resume_recovered(existing)
            if not upgrade and (existing is None or owned) and await self._probe():
                # A preconfigured external Wrapper is usable but remains external.
                self._environment_action = 'existing'
                if owned:
                    await self._file(self.wsl.keep_alive)
                    self._owned_running = True
                self._write_intent(False)
                return self._set('ready', 'runtime_ready', 100)
            self._set('preparing', 'windows_starting_service', 8)
            try:
                await self._file(self.system.ensure_available)
            finally:
                self._inspection = None
            self._check_cancelled()
            if not upgrade and owned:
                if not repair and existing.get('bootstrap_complete') is True and await self._pending_verification():
                    await self._file(self.wsl.keep_alive)
                    self._owned_running = True
                    self._write_intent(False)
                    return self._set('stopped', 'windows_verification_pending')
                if existing.get('bootstrap_complete') is True:
                    # Service stopped is not a missing guest. Retry just the
                    # owned service without reimporting libraries or a distro.
                    result = await self._resume_recovered(existing)
                    if not repair or result['state'] == 'ready':
                        return result
                    if await self._pending_verification():
                        return self._set('stopped', 'windows_verification_pending')
            if self.resources is None:
                raise WindowsSetupError('bundled_runtime_invalid')
            self._set('preparing', 'checking_bundled_runtime', 10)
            await self._file(validate_assets, self.resources)
            if not (self.library_path / 'verification.json').is_file():
                self._write_intent(False)
                return self._set('needs_package', 'apple_package_required')
            self._set('preparing', 'windows_checking_payload', 15)
            payload = await self._file(installation_payload, self.resources, self.library_path)
            self._check_cancelled()
            image = None
            if needs_image:
                self._set('preparing', 'windows_downloading_image', 20)
                from runtime_catalog import select_component
                downloads = self.directory / 'downloads'
                detail = None
                def notify(value):
                    nonlocal detail
                    detail = value
                    self._set('preparing', 'windows_downloading_image', 20, download=value)
                def progress(received, length):
                    if length:
                        self._set('preparing', 'windows_downloading_image',
                            20 + min(30, int(received / length * 30)), download=detail)
                spec = await self._file(select_component, 'ubuntu', ROOTFS, downloads,
                    required_sha=required_sha, build=info.get('build'), cancelled=self._cancelled, notify=notify)
                self._image_spec = spec
                digest = spec['sha256']
                if required_sha is not None and required_sha != digest:
                    raise WslRuntimeError('wsl_import_image_mismatch')
                self._check_cancelled()
                image = await self._file(verified_download, spec, downloads / spec['url'].rsplit('/', 1)[-1],
                    cancelled=self._cancelled, progress=progress, notify=notify)
                self._check_cancelled()
            if needs_image or existing is None or existing['phase'] != 'owned':
                self._set('preparing', 'windows_importing_distro', 52)
                await self._file(self.wsl.create, image, sha256=digest)
                self._environment_action = 'created' if needs_image else 'continued'
            record = await self._file(self.wsl._owned_record)
            self._check_cancelled()
            if record.get('wsl_configured') is not True:
                self._set('preparing', 'windows_configuring_distro', 65)
                configure = b'''set -eu
umask 077
getent passwd qrip >/dev/null || useradd --system --home-dir /var/lib/qrip-wrapper --shell /usr/sbin/nologin qrip
cat > /etc/wsl.conf <<'CONFIG'
[boot]
systemd=true
[automount]
enabled=false
[interop]
enabled=false
appendWindowsPath=false
CONFIG
'''
                await self._file(self.wsl.run, '/bin/sh', '-s', input=configure, timeout=60, stage='configure_distro')
                await self._file(self.wsl.stop)
                record['wsl_configured'] = True
                await self._file(self.wsl._write_record, record)
            self._check_cancelled()
            await self._file(self.wsl.keep_alive)
            self._owned_running = True
            architecture = await self._file(self.wsl.run, '/bin/uname', '-m', stage='check_architecture')
            if architecture != 'x86_64':
                raise WslRuntimeError('unexpected_guest_architecture')
            await self._stop_service_if_owned()
            self._set('preparing', 'windows_updating_runtime' if upgrade else 'installing_runtime', 75)
            stage = await self._file(self.wsl.run, '/usr/bin/mktemp', '-d', '/opt/qrip-stage.XXXXXXXX', stage='stage_directory')
            if not re.fullmatch(r'/opt/qrip-stage\.[A-Za-z0-9]+', stage):
                raise WslRuntimeError('invalid_guest_stage')
            try:
                await self._file(self.wsl.run, '/bin/tar', '-x', '--no-same-owner', '-C', stage, input=payload, timeout=180, stage='extract_payload')
                self._check_cancelled()
                await self._file(self.wsl.run, '/bin/sh', '-s', input=guest_install_script(stage, record['owner'], self.port), timeout=180, stage='install_runtime')
            finally:
                # stage was generated in this owned guest and checked against
                # the fixed /opt/qrip-stage.<nonce> pattern above. No data/ path.
                await self._file(self.wsl.run, '/bin/rm', '-rf', '--', stage, timeout=30, stage='cleanup_stage')
            self._check_cancelled()
            self._set('preparing', 'windows_native_handshake', 90)
            await self._file(self.wsl.run, '/usr/bin/systemctl', 'start', 'qrip-wrapper.service', timeout=60, stage='start_runtime')
            for _ in range(60):
                self._check_cancelled()
                if await self._probe():
                    record['bootstrap_complete'] = True
                    record['worker_sha256'] = BINARIES['apple-music-worker']
                    await self._file(self.wsl._write_record, record)
                    self._write_intent(False)
                    self._native_generation += 1
                    return self._set('ready', 'runtime_ready', 100)
                await asyncio.sleep(1)
            raise WslRuntimeError('runtime_health_failed')

    async def _stop_service_if_owned(self):
        record = await self._file(self.wsl._owned_record)
        script = f'''set -eu
file=/etc/systemd/system/qrip-wrapper.service
if test -e "$file"; then
  grep -qFx '# Qrip managed runtime {record['owner']}' "$file"
  systemctl stop qrip-wrapper.service
fi
'''.encode()
        await self._file(self.wsl.run, '/bin/sh', '-s', input=script, timeout=30, stage='stop_runtime')
        self._native_verified = False

    async def cancel(self, *, forget=True):
        if self._system_active:
            return dict(self._state)  # Let an authorized Windows installer finish.
        self._cancelled.set()
        if forget:
            self._write_intent(False)
        active = self._prepare_task and not self._prepare_task.done()
        if active:
            self._prepare_task.cancel()
            await asyncio.gather(self._prepare_task, return_exceptions=True)
        if active and self._owned_running:
            try:
                await self._stop_service_if_owned()
                await self._file(self.wsl.stop)
            finally:
                self.wsl.release()
                self._owned_running = False
        return self._set('stopped', 'runtime_cancelled')

    async def import_component(self, path):
        # Only the last failed transfer chooses the destination, never the renderer.
        kind = self._state.get('download', {}).get('component')
        if not self._recovery_available() or kind not in ('wsl', 'ubuntu'):
            return dict(self._state)
        async with self._lock:
            self._cancelled.clear()
            spec, root = ((getattr(self.system, 'installer_spec', WSL), self.system.directory)
                if kind == 'wsl' else (self._image_spec, self.directory))
            detail = dict(component=kind, stage='importing', source='manual')
            if spec.get('version'):
                detail['version'] = spec['version']
            self._set('preparing', 'windows_component_verifying', download=detail)
            target = root / 'downloads' / spec['url'].rsplit('/', 1)[-1]
            try:
                await self._file(secure_directory, root)
                await self._file(import_component, spec, path, target, cancelled=self._cancelled)
            except WindowsSetupError as error:
                if str(error) == 'runtime_cancelled':
                    return self._set('stopped', 'runtime_cancelled')
                return self._set('failed', str(error), download={**detail, **(error.download or {})})
            except OSError:
                return self._set('failed', 'component_download_failed', download={**detail, 'reason': 'io'})
            return self._set('needs_admin' if kind == 'wsl' else 'stopped', 'windows_component_verified', 100)

    async def import_package(self, path):
        from apple_runtime import verify_apple_package
        caps = await self.capabilities()
        if not caps.get('can_import_package'):
            return await self.status()
        if self._lock.locked():
            return dict(self._state)
        async with self._lock:
            self._set('preparing', 'checking_apple_package', 20)
            try:
                await self._file(secure_directory, self.directory)
                await self._file(verify_apple_package, Path(path).expanduser(), self.library_path, abi='x86_64')
            except Exception:
                return self._set('failed', 'invalid_apple_package')
            return self._set('stopped', 'apple_package_verified', 100)

    async def import_runtime(self, _path):
        return self._set('needs_package', 'bundled_runtime_invalid')

    async def startup(self):
        # Resume only this profile's persisted prepare intent or owned runtime.
        # UAC is always a fresh, explicit desktop action and is never auto-resumed.
        completed = False
        try:
            if not self.wsl.record_path.is_symlink() and self.wsl.record_path.stat().st_size < 65536:
                record = json.loads(self.wsl.record_path.read_text())
                completed = record.get('phase') == 'owned' and record.get('bootstrap_complete') is True
        except (OSError, ValueError, AttributeError):
            pass
        if self.intent_path.is_file() or completed:
            await self.begin_prepare()

    async def diagnostics(self):
        status = await self.status()
        try:
            inspection = await self._inspect(background=True)
            inspection = {**(inspection or self._inspection or {}), 'inspection_state':
                'running' if inspection is None else 'failed' if inspection.get('detection_failed') else 'completed'}
        except Exception:
            inspection = {'detection_failed': True}
        system = await self._file(self.system.diagnostics, inspection)
        if status.get('download'):
            system['download'] = status['download']
        system['distribution'] = await self._file(self.wsl.diagnostics)
        return {'schema_version': 1, 'system': 'Windows', 'architecture': platform.machine(),
            'windows_setup': system,
            'runtime': status, 'managed_launcher_configured': self.wsl.record_path.is_file(),
            'imported_runtime_present': self.resources is not None,
            'apple_package': {'architecture': 'x86_64', 'build': 1109}
                if (self.library_path / 'verification.json').is_file() else None}

    async def shutdown(self):
        await self.cancel(forget=False)
        if self._inspection_task and not self._inspection_task.done():
            self._inspection_task.cancel()
            await asyncio.gather(self._inspection_task, return_exceptions=True)
        if self._session_restore_task and not self._session_restore_task.done():
            self._session_restore_task.cancel()
            await asyncio.gather(self._session_restore_task, return_exceptions=True)
        if self._owned_running:
            try:
                await self._stop_service_if_owned()
                await self._file(self.wsl.stop)
            except Exception:
                pass
            finally:
                self.wsl.release()
                self._owned_running = False
