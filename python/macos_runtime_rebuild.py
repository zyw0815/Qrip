"""Single-slot macOS guest recovery (#145).

Automatic replacement requires the same persistent local failure before
and after a verified restart and again after the slow-boot grace period. Cancellation and timeouts only allow manual inspection.
"""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import time
from uuid import uuid4


class RebuildError(RuntimeError):
    pass


@asynccontextmanager
async def _unguarded():
    yield


class ManagedRebuild:
    def __init__(self, runtime):
        self.runtime = runtime
        self.offer = None
        self.active = False
        self.attempted = self.login_marker.exists()
        self.removed = False
        self.login_required = self.login_marker.exists()
        self.phase = None
        self.restarted = False
        self.automatic = False

    @property
    def receipt(self):
        return self.runtime.bundle_path.parent / 'rebuild-removal.json'

    @property
    def login_marker(self):
        return self.runtime.bundle_path.parent / 'rebuild-sign-in-required'

    @property
    def auto_marker(self):
        return self.runtime.bundle_path.parent / 'rebuild-auto-attempted'

    @property
    def install_marker(self):
        return self.runtime.bundle_path.parent / 'rebuild-install-pending'

    def pending_install(self):
        return platform.system() == 'Darwin' and (self.receipt.exists() or (
            self.login_marker.is_file() and self.install_marker.is_file()))

    async def finish_install(self):
        from apple_integration import _session_lock, _environment_removed, ensure_idle
        async with _session_lock:
            ensure_idle()
            try:
                state = await self.runtime.prepare()
                if self.login_required:
                    await _environment_removed()
                    if state.get('state') == 'ready':
                        self.phase = 'complete'
                        self.runtime._set('ready', 'runtime_rebuilt', 100)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.runtime._set('failed', 'runtime_rebuild_failed', retryable=False)
            else:
                # A normal failure remains visible for manual repair. Only an
                # interrupted install (or unfinished disk cleanup) resumes.
                self.install_marker.unlink(missing_ok=True)

    def complete_login(self):
        for marker in (self.login_marker, self.install_marker, self.auto_marker):
            marker.unlink(missing_ok=True)
        self.login_required = self.attempted = self.removed = self.restarted = False

    def _mark_removed(self):
        self.removed = self.login_required = self.attempted = True
        # Keep the sign-in requirement across process exits between disk removal
        # and the settings update. This contains no account data (#145).
        if self.login_marker.is_symlink():
            raise RebuildError('runtime_rebuild_cleanup_pending')
        with os.fdopen(os.open(self.login_marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                | getattr(os, 'O_NOFOLLOW', 0), 0o600), 'w') as output:
            output.write('1\n')
            output.flush()
            os.fsync(output.fileno())
        if not self.install_marker.exists():
            self.install_marker.touch(mode=0o600, exist_ok=False)

    def eligible(self):
        runtime = self.runtime
        return (platform.system() == 'Darwin' and not self.active and not self.attempted
            and runtime._state.get('state') == 'failed'
            and runtime._state.get('code') in {'runtime_guest_not_ready', 'runtime_vm_start_failed',
                'runtime_service_start_failed', 'runtime_health_failed', 'runtime_prepare_interrupted',
                'runtime_prepare_timeout'})

    def _busy(self):
        runtime = self.runtime
        return runtime._lock.locked() or (runtime._prepare_task is not None and not runtime._prepare_task.done())

    def _default_slot(self, config):
        return (config and not any(self.runtime.env.get(k) for k in (
            'QRIP_LIMA_HOME', 'QRIP_LIMA_INSTANCE', 'QRIP_LIMA_SERVICE', 'QRIP_WRAPPER_GUEST_ROOT'))
            and config[2:] == ('qrip-apple', 'qrip-wrapper-live.service'))

    def _orphan_record(self, config):
        # Some reinstalls kept the short Lima home but lost the profile
        # receipt. Only the explicit confirmation flow may use this fallback.
        root = self.runtime.bundle_path.parent
        record = root / 'managed-vm.json'
        if (not self._default_slot(config) or record.exists() or record.is_symlink()
                or Path(config[1]).is_symlink() or Path(self.runtime._effective_home or config[1]).is_symlink()):
            return None
        context = self.runtime._managed_context(config)
        directory = Path(context['home']) / context['instance']
        stamp, yaml = directory / '.qrip-managed-owner', directory / 'lima.yaml'
        try:
            if (directory.is_symlink() or any(p.is_symlink() or not p.is_file()
                    or p.stat().st_uid != os.getuid() for p in (stamp, yaml))
                    or stamp.stat().st_size != 64 or yaml.stat().st_size > 2 * 1024**2):
                return None
            owner = stamp.read_text()
            spec = json.loads(yaml.read_text())
            if (not re.fullmatch('[a-f0-9]{64}', owner)
                    or spec.get('message') != 'Qrip managed runtime ' + owner
                    or spec['images'][0]['location'] != str((root / 'installed/base.img').resolve())
                    or spec['mounts'] != [{'location': str((root / 'boot-assets').resolve()),
                        'mountPoint': '/mnt/qrip-runtime', 'writable': False}]):
                return None
            return {**context, 'owner': owner, 'bootstrap_complete': True, 'recovered': True}
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

    def _snapshot(self):
        runtime = self.runtime
        config = runtime._lima()
        record = runtime._managed_record(config) if config else None
        if not record and config:
            record = self._orphan_record(config)
        if not record or record.get('bootstrap_complete') is not True:
            raise RebuildError('runtime_rebuild_unowned')
        directory = Path(record['home']) / record['instance']
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or directory.is_symlink() or info.st_uid != os.getuid():
            raise RebuildError('runtime_rebuild_unowned')
        return {'record': record, 'device': info.st_dev, 'inode': info.st_ino,
            'config_hash': hashlib.sha256((directory / 'lima.yaml').read_bytes()).hexdigest()}

    def _require(self, snapshot):
        try:
            if self._snapshot() != snapshot:
                raise RebuildError('runtime_rebuild_changed')
        except (OSError, ValueError):
            raise RebuildError('runtime_rebuild_changed') from None

    def _validate_inputs(self):
        from tempfile import TemporaryDirectory
        from apple_runtime import assemble_boot_assets
        # Validate all public inputs and imported Apple libraries without changing
        # the running guest's existing share or retaining an account backup.
        with TemporaryDirectory(prefix='qrip-rebuild-inputs-') as temporary:
            assemble_boot_assets(self.runtime.bundle_path, self.runtime.library_path, Path(temporary) / 'assets')
        home = Path(self._snapshot()['record']['home'])
        if home.stat().st_dev != home.parent.stat().st_dev:
            raise RebuildError('runtime_rebuild_unavailable')
        if shutil.disk_usage(home).free < 8 * 1024**3:
            raise RebuildError('runtime_rebuild_disk_space')

    def _local_failure(self, state):
        details = self.runtime._macos_setup
        command = details.get('command', {})
        if command.get('state') != 'failed':
            return None
        if (state.get('code') == 'runtime_guest_not_ready' and command.get('stage') == 'guest_ready'
                and details.get('ready_attempts') == 12 and command.get('exit_code') == 255
                and details.get('broken_connections') == 12):
            return 'guest'
        if (state.get('code') == 'runtime_service_start_failed' and command.get('stage') == 'service_start'
                and command.get('reason') == 'service_missing'):
            return 'service'
        return None

    async def _settle(self, snapshot, idle):
        # A new guest on the affected Mac needed 192 seconds. Give the
        # restarted guest four more minutes, exiting early if it recovers.
        rt = self.runtime
        rt._set('preparing', 'runtime_rechecking', 70)
        for _ in range(48):
            await asyncio.sleep(5)
            idle()
            self._require(snapshot)
            if await rt._probe():
                return rt._set('ready', 'runtime_ready', 100)
        return await rt._prepare_once()

    async def recover(self, state):
        """Called only by the tracked restore owner, already inside the session lock."""
        from apple_integration import ensure_idle, get_provider, _environment_removed, _session_lock
        from apple_worker import has_work
        rt = self.runtime
        config = rt._lima()
        if (not self.eligible() or self.restarted or self.auto_marker.exists()
                or not self._default_slot(config) or not _session_lock.locked()
                or asyncio.current_task() is not rt._prepare_task):
            return state
        cause = self._local_failure(state)
        if not cause and state.get('code') != 'runtime_health_failed':
            return state

        def idle():
            ensure_idle()
            if has_work(rt.url) or get_provider().status().get('authenticated'):
                raise RebuildError('runtime_rebuild_busy')

        try:
            snapshot = self._snapshot()
            if snapshot['record'].get('recovered'):
                return state
            idle()
            if await rt._probe():
                return rt._set('ready', 'runtime_ready', 100)
            self._require(snapshot)
            idle()
            self.restarted = True
            self.active = True
            self.phase = 'restarting'
            rt._set('preparing', 'runtime_restarting', 30)
            instance = config[2]
            if not cause:
                # A failed HTTP handshake alone is never proof of a bad VM.
                await rt._command('shell', instance, 'systemctl', '--user', 'restart', config[3],
                    timeout=45, stage='service_start')
            else:
                await rt._command('stop', instance, timeout=90, stage='rebuild_stop')
                if not await self._stopped(instance):
                    raise RebuildError('runtime_rebuild_stop_failed')
            self._require(snapshot)
            idle()
            second = await rt._prepare_once()
            self._require(snapshot)
            if second.get('state') == 'ready':
                self.phase = 'complete'
                return second
            self.phase = 'failed'
            if not cause or self._local_failure(second) != cause or not rt._existing_guest:
                return second
            self.phase = 'rechecking'
            final = await self._settle(snapshot, idle)
            self._require(snapshot)
            if final.get('state') == 'ready':
                self.phase = 'complete'
                return final
            self.phase = 'failed'
            if self._local_failure(final) != cause or not rt._existing_guest:
                return final
            # Account or network failures, slow boots and VM command timeouts
            # never enter this path. Reserve one attempt even across restarts.
            idle()
            self.auto_marker.touch(mode=0o600, exist_ok=False)
            self.automatic = True
            self.phase = 'checking'
            rt._set('preparing', 'runtime_rebuilding', 5)
            await self._job(snapshot, _unguarded(), idle, _environment_removed)
            if rt._state.get('state') == 'failed':
                rt._state['retryable'] = False
            return dict(rt._state)
        except asyncio.CancelledError:
            self.phase = 'cancelled'
            raise
        except Exception as error:
            self.phase = 'failed'
            code = str(error) if isinstance(error, RebuildError) else state['code']
            return rt._set('failed', code, retryable=False)
        finally:
            self.active = False

    async def inspect(self):
        from apple_runtime import _file_task
        if not self.eligible():
            raise RebuildError('runtime_rebuild_unavailable')
        if self._busy():
            raise RebuildError('runtime_rebuild_busy')
        async with self.runtime._lock:
            if await self.runtime._probe():
                self.runtime._set('ready', 'runtime_ready', 100)
                raise RebuildError('runtime_rebuild_healthy')
            snapshot = self._snapshot()
            try:
                await _file_task(self._validate_inputs)
            except RebuildError:
                raise
            except Exception:
                raise RebuildError('runtime_rebuild_inputs_invalid') from None
            self._require(snapshot)
            self.offer = {'id': os.urandom(32).hex(), 'expires': time.monotonic() + 300, 'snapshot': snapshot}
            return {'rebuild_id': self.offer['id'], 'expires_in': 300, 'requires_sign_in': True}

    async def begin(self, rebuild_id, *, confirmed, session_guard=None, check_idle=lambda: None, on_removed=None):
        if confirmed is not True:
            raise RebuildError('runtime_rebuild_confirmation_required')
        offer = self.offer
        if not offer or offer['id'] != rebuild_id or offer['expires'] < time.monotonic():
            raise RebuildError('runtime_rebuild_expired')
        if not self.eligible() or self._busy():
            raise RebuildError('runtime_rebuild_busy')
        async with self.runtime._lock:
            if await self.runtime._probe():
                self.offer = None
                self.runtime._set('ready', 'runtime_ready', 100)
                raise RebuildError('runtime_rebuild_healthy')
            self._require(offer['snapshot'])
            check_idle()
            self.offer = None  # Consume before starting; duplicate POSTs cannot repeat deletion.
            self.active = True
            self.automatic = False
            self.phase = 'checking'
            self.runtime._set('preparing', 'runtime_rebuilding', 5)
            self.runtime._prepare_task = asyncio.create_task(self._job(offer['snapshot'],
                session_guard or _unguarded(), check_idle, on_removed))
            return dict(self.runtime._state)

    async def _stopped(self, instance):
        output = await self.runtime._command('list', '--json', timeout=20, stage='rebuild_stop')
        values = [json.loads(row) for row in output.splitlines() if row.strip()]
        entry = next((row for row in values if row.get('name') == instance), None)
        return entry is not None and entry.get('status') == 'Stopped'

    async def _job(self, snapshot, session_guard, check_idle, on_removed):
        from apple_runtime import _file_task
        try:
            async with session_guard:
                check_idle()
                try:
                    async with self.runtime._lock:
                        self._require(snapshot)
                        if await self.runtime._probe():
                            self.phase = 'complete'
                            self.runtime._set('ready', 'runtime_ready', 100)
                            return
                        try:
                            await _file_task(self._validate_inputs)
                        except RebuildError:
                            raise
                        except Exception:
                            raise RebuildError('runtime_rebuild_inputs_invalid') from None
                        self._require(snapshot)
                        check_idle()
                        if await self.runtime._probe():
                            self.phase = 'complete'
                            self.runtime._set('ready', 'runtime_ready', 100)
                            return
                        self._require(snapshot)
                        check_idle()
                        self.phase = 'stopping'
                        instance = snapshot['record']['instance']
                        try:
                            await self.runtime._command('stop', instance, timeout=90, stage='rebuild_stop')
                        except (RuntimeError, asyncio.TimeoutError):
                            pass
                        if not await self._stopped(instance):
                            self._require(snapshot)
                            await self.runtime._command('stop', '--force', instance, timeout=30, stage='rebuild_stop')
                            if not await self._stopped(instance):
                                raise RebuildError('runtime_rebuild_stop_failed')
                        self._require(snapshot)
                        check_idle()
                        self.phase = 'removing'
                        await _file_task(self._remove, snapshot)
                        self.runtime._owned_vm = self.runtime._owned_service = False
                finally:
                    if self.removed and on_removed:
                        # Join the account-flag update even if cancellation coincided
                        # with committed removal. Never leave a detached background writer.
                        task = asyncio.create_task(on_removed())
                        cancelled = False
                        while not task.done():
                            try:
                                await asyncio.shield(task)
                            except asyncio.CancelledError:
                                cancelled = True
                        task.result()
                        if cancelled:
                            raise asyncio.CancelledError()
                self.phase = 'creating'
                state = await self.runtime.prepare()
                self.phase = 'complete' if state.get('state') == 'ready' else 'failed'
                if state.get('state') == 'ready':
                    self.runtime._set('ready', 'runtime_rebuilt', 100)
        except asyncio.CancelledError:
            self.phase = 'cancelled'
            self.runtime._set('stopped', 'runtime_cancelled')
            raise
        except Exception as error:
            self.phase = 'failed'
            code = str(error) if isinstance(error, RebuildError) else 'runtime_rebuild_failed'
            self.runtime._set('failed', code)
        finally:
            self.active = False
            if self.removed and self.phase in ('complete', 'failed') and not self.receipt.exists():
                self.install_marker.unlink(missing_ok=True)

    def _write_receipt(self, value):
        if self.receipt.exists() or self.receipt.is_symlink():
            raise RebuildError('runtime_rebuild_cleanup_pending')
        temporary = self.receipt.with_name('.rebuild-' + uuid4().hex)
        try:
            with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as output:
                json.dump(value, output)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.receipt)
        finally:
            temporary.unlink(missing_ok=True)

    def _remove(self, snapshot):
        self._require(snapshot)
        record = snapshot['record']
        directory = Path(record['home']) / record['instance']
        quarantine = directory.parent.parent / ('.qrip-rebuild-' + uuid4().hex)
        value = {'schema': 1, **snapshot, 'quarantine': str(quarantine)}
        self._write_receipt(value)
        try:
            directory.rename(quarantine)
        except OSError:
            self.receipt.unlink(missing_ok=True)
            raise RebuildError('runtime_rebuild_remove_failed') from None
        identity = quarantine.lstat()
        if (identity.st_dev, identity.st_ino) != (snapshot['device'], snapshot['inode']):
            # A same-user replacement raced the final rename. Do not erase or
            # claim it; restore its name only while the active slot is empty.
            if not directory.exists() and not directory.is_symlink():
                quarantine.rename(directory)
                self.receipt.unlink(missing_ok=True)
            raise RebuildError('runtime_rebuild_changed')
        self.removed = self.login_required = self.attempted = True
        # The directory is now outside Lima's active home. A crash during erase
        # cannot leave a half-deleted active instance or trigger a second reset.
        self.resume(self.runtime._lima())

    def resume(self, config):
        """Finish erasing only a quarantine from an earlier confirmed action."""
        if not self.receipt.exists() and not self.receipt.is_symlink():
            return
        try:
            if self.receipt.is_symlink() or self.receipt.stat().st_size > 16384:
                raise ValueError()
            receipt_identity = self.receipt.stat()
            if receipt_identity.st_uid != os.getuid() or (os.name != 'nt' and receipt_identity.st_mode & 0o077):
                raise ValueError()
            value = json.loads(self.receipt.read_text())
            record = value['record']
            context = self.runtime._managed_context(config)
            if (value.get('schema') != 1 or record['home'] != context['home']
                    or record['instance'] != context['instance']
                    or not re.fullmatch('[a-f0-9]{64}', record['owner'])):
                raise ValueError()
            home = Path(record['home'])
            quarantine = Path(value['quarantine'])
            if (quarantine.parent != home.parent or not re.fullmatch(r'\.qrip-rebuild-[a-f0-9]{32}', quarantine.name)
                    or quarantine.is_symlink()):
                raise ValueError()
            if quarantine.exists():
                info = quarantine.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_dev != value['device'] or info.st_ino != value['inode']
                        or info.st_uid != os.getuid() or not shutil.rmtree.avoids_symlink_attacks):
                    raise ValueError()
                self._mark_removed()
                shutil.rmtree(quarantine)
            elif not (home / record['instance']).exists():
                self._mark_removed()
            current = self.receipt.stat()
            if (current.st_dev, current.st_ino) != (receipt_identity.st_dev, receipt_identity.st_ino):
                raise ValueError()
            self.receipt.unlink()
        except (OSError, KeyError, TypeError, ValueError):
            raise RebuildError('runtime_rebuild_cleanup_pending') from None

    def diagnostic(self):
        return {'phase': self.phase, 'removed': self.removed, 'cleanup_pending': self.receipt.exists(),
            'automatic': self.automatic, 'restarted': self.restarted, 'install_pending': self.pending_install()}
