"""Single-slot macOS guest recovery (#145).

Automatic recovery may restart the owned guest once. Replacement requires a
fresh check and explicit user confirmation, even for persistent failures.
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
        self.cleanup_offer = None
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
            and config[2] == (self.runtime._recovered_instance or 'qrip-apple')
            and config[3] == 'qrip-wrapper-live.service')

    def _proven_slot(self, config, name):
        """Recognize only this profile's original generated config and private stamp."""
        rt = self.runtime
        root = rt.bundle_path.parent
        if (not self._default_slot(config) or not isinstance(name, str)
                or not re.fullmatch(r'qrip-apple(?:-[a-zA-Z0-9_-]{1,50})?', name)
                or Path(config[1]).is_symlink() or Path(rt._effective_home or config[1]).is_symlink()):
            return None
        context = {**rt._managed_context(config), 'instance': name}
        directory = Path(context['home']) / name
        stamp, yaml = directory / '.qrip-managed-owner', directory / 'lima.yaml'
        try:
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or any(p.is_symlink() or not p.is_file() or p.stat().st_uid != os.getuid()
                           for p in (stamp, yaml))
                    or stamp.stat().st_size != 64 or yaml.stat().st_size > 2 * 1024**2):
                return None
            owner = stamp.read_text()
            contents = yaml.read_bytes()
            spec = json.loads(contents)
            if (not re.fullmatch('[a-f0-9]{64}', owner)
                    or spec.get('message') != 'Qrip managed runtime ' + owner
                    or spec['images'][0]['location'] != str((root / 'installed/base.img').resolve())
                    or spec['mounts'] != [{'location': str((root / 'boot-assets').resolve()),
                        'mountPoint': '/mnt/qrip-runtime', 'writable': False}]):
                return None
            return {'record': {'schema': 1, **context, 'owner': owner, 'bootstrap_complete': True},
                'device': info.st_dev, 'inode': info.st_ino, 'config_hash': hashlib.sha256(contents).hexdigest()}
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

    def _orphan_record(self, config):
        path = self.runtime.bundle_path.parent / 'managed-vm.json'
        if path.exists() or path.is_symlink():
            return None
        slot = self._proven_slot(config, config[2])
        if slot:
            return {**slot['record'], 'recovered': True}
        return None

    def existing_slot(self, config, instances):
        """Never allocate alongside an unlisted guest, duplicate or ambiguous owner."""
        rt = self.runtime
        names = [row.get('name') for row in instances]
        if any(not isinstance(name, str) for name in names) or len(names) != len(set(names)):
            raise RebuildError('runtime_ownership_failed')
        entries = {row['name']: row for row in instances}
        current = config[2]
        if not self._default_slot(config):
            return config, entries.get(current)
        home = Path(rt._managed_context(config)['home'])
        path = home / current
        if current not in entries:
            if path.exists() or path.is_symlink():
                raise RebuildError('runtime_ownership_failed')
            alternatives = [n for n in entries if self._proven_slot(config, n)]
            running = [n for n in alternatives if entries[n].get('status') == 'Running']
            if alternatives:
                # After a successful recovery the restored receipt takes
                # precedence over a similarly named VM on the next launch.
                recorded = [n for n in alternatives if rt._managed_record((config[0], config[1], n, config[3]))]
                choices = recorded or running or alternatives
                if len(choices) != 1:
                    raise RebuildError('runtime_ownership_failed')
                current = choices[0]
                rt._recovered_instance = current
                config = rt._lima()
            elif home.is_dir() and any(self._proven_slot(config, d.name) for d in home.glob('qrip-apple-*')):
                raise RebuildError('runtime_ownership_failed')
            else:
                # Never silently overwrite a receipt pointing at another
                # home, e.g. after a change in Lima's socket-path handling.
                receipt = rt.bundle_path.parent / 'managed-vm.json'
                if receipt.is_symlink() or receipt.exists():
                    try:
                        if receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 65536:
                            raise ValueError()
                        saved = json.loads(receipt.read_text())
                        if (not isinstance(saved, dict) or saved.get('schema') != 1
                                or any(saved.get(k) != v for k, v in rt._managed_context(config).items())
                                or not isinstance(saved.get('owner'), str)
                                or not re.fullmatch('[a-f0-9]{64}', saved['owner'])):
                            raise ValueError()
                    except (OSError, ValueError):
                        raise RebuildError('runtime_ownership_failed') from None
        if current in entries:
            rt._resume_pending_stamp(config)
            record = rt._managed_record(config) or self._orphan_record(config)
            if not record or entries[current].get('status') not in ('Running', 'Stopped'):
                raise RebuildError('runtime_ownership_failed')
        return config, entries.get(current)

    def redundant(self):
        # An external, recovered-only or unverified primary is never a basis
        # for discarding another environment, even after user confirmation.
        rt = self.runtime
        cfg = rt._lima()
        if not self._default_slot(cfg) or rt._state.get('state') != 'ready' or self.pending_install():
            return None
        primary = rt._managed_record(cfg)
        if not primary or not primary.get('bootstrap_complete'):
            return None
        home = Path(primary['home'])
        others = {}
        for directory in home.glob('qrip-apple-*'):
            if directory.name == primary['instance']:
                continue
            slot = self._proven_slot(cfg, directory.name)
            if slot and slot['record']['owner'] != primary['owner']:
                others[directory.name] = slot
        if not others or len({s['record']['owner'] for s in others.values()}) != len(others):
            return None
        return self._snapshot(), others

    async def _stopped_replicas(self):
        rt = self.runtime
        if not await rt._probe():
            raise RebuildError('runtime_rebuild_unavailable')
        rows = [json.loads(line) for line in (await rt._command('list', '--json')).splitlines() if line.strip()]
        states = {row['name']: row['status'] for row in rows}
        found = self.redundant()
        if not found or len(states) != len(rows) or states.get(found[0]['record']['instance']) != 'Running':
            raise RebuildError('runtime_rebuild_unavailable')
        stopped = {name: slot for name, slot in found[1].items() if states.get(name) == 'Stopped'}
        if not stopped:
            raise RebuildError('runtime_rebuild_unavailable')
        return found[0], stopped

    async def cleanup(self, *, cleanup_id=None, confirmed=False, check_idle=lambda: None):
        if self._busy() or self.active:
            raise RebuildError('runtime_rebuild_busy')
        async with self.runtime._lock:
            check_idle()
            if cleanup_id is None:
                self.cleanup_offer = None
                primary, stopped = await self._stopped_replicas()
                ticket = os.urandom(32).hex()
                self.cleanup_offer = (ticket, time.monotonic() + 300, primary, stopped)
                return {'cleanup_id': ticket, 'count': len(stopped)}
            if confirmed is not True:
                raise RebuildError('runtime_rebuild_confirmation_required')
            offer, self.cleanup_offer = self.cleanup_offer, None
            if not offer or offer[0] != cleanup_id or offer[1] < time.monotonic():
                raise RebuildError('runtime_rebuild_expired')
            expected = dict(offer[3])
            for name in offer[3]:
                if await self._stopped_replicas() != (offer[2], expected):
                    raise RebuildError('runtime_rebuild_changed')
                check_idle()
                # No --force: Lima itself must refuse a guest started after
                # our final check; never run a recursive delete by directory.
                try:
                    await self.runtime._command('delete', '--tty=false', name, timeout=60)
                except (RuntimeError, asyncio.TimeoutError):
                    raise RebuildError('runtime_rebuild_remove_failed') from None
                removed = Path(expected.pop(name)['record']['home']) / name
                if removed.exists() or removed.is_symlink():
                    raise RebuildError('runtime_rebuild_remove_failed')
            return {'removed': len(offer[3])}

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
        # Validate all public inputs and imported Apple libraries without changing
        # the running guest's existing share or retaining an account backup.
        with TemporaryDirectory(prefix='qrip-rebuild-inputs-') as temporary:
            self.runtime._assemble_boot_assets(Path(temporary) / 'assets')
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
        from apple_integration import ensure_idle, get_provider, _session_lock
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
            # Repeated failure is a reason to offer replacement, not consent
            # to erase this user's only account disk (#163).
            idle()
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
                # The check route must stay local: a missing disk image can
                # take minutes to download. Fetch it on the cancellable job,
                # then validate everything again before stopping any guest.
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
            self.runtime._download_cancelled.clear()
            self.runtime._set('preparing', 'runtime_rebuilding', 5)
            self.runtime._prepare_task = asyncio.create_task(self._job(offer['snapshot'],
                session_guard or _unguarded(), check_idle, on_removed))
            return dict(self.runtime._state)

    async def _stopped(self, instance):
        output = await self.runtime._command('list', '--json', timeout=20, stage='rebuild_stop')
        values = [json.loads(row) for row in output.splitlines() if row.strip()]
        matches = [row for row in values if row.get('name') == instance]
        return len(matches) == 1 and matches[0].get('status') == 'Stopped'

    async def _job(self, snapshot, session_guard, check_idle, on_removed):
        from apple_runtime import _file_task
        from windows_system import WindowsSetupError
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
                            # Inputs may change between the offer and confirmation.
                            # Do not fetch an image if the Apple package went missing.
                            await _file_task(self._validate_inputs)
                            await self.runtime._ensure_creation_inputs()
                            await _file_task(self._validate_inputs)
                        except (RebuildError, WindowsSetupError):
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
        except WindowsSetupError as error:
            if str(error) == 'runtime_cancelled':
                self.phase = 'cancelled'
                self.runtime._set('stopped', 'runtime_cancelled')
            else:
                self.phase = 'failed'
                self.runtime._set('failed', str(error), download=error.download)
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
