"""Stable public boot shares and fixed-schema startup evidence for Lima (#131)."""
import hashlib
from pathlib import Path
import re
import stat

STAGES = frozenset(('vm_list', 'vm_start', 'guest_boot', 'assets', 'share_check', 'share_restart',
    'guest_install', 'guest_ready', 'service_start', 'service_diagnostics', 'health', 'management', 'rebuild_stop'))
STATES = frozenset(('completed', 'failed', 'timeout', 'unavailable'))
CONNECTION_REASONS = frozenset(('connection_refused', 'connection_reset', 'connection_closed',
    'connection_timeout', 'guest_unavailable', 'user_service_unavailable'))
REASONS = CONNECTION_REASONS | {'permission', 'disk_full', 'missing_file', 'busy', 'service_missing', 'other'}
# Preserve these codes through both automatic recovery and safe exports (#145).
# Ownership, disk/share integrity and installation errors require user attention.
RESTORE_TRANSIENT = frozenset(('runtime_vm_inspection_failed', 'runtime_vm_start_failed',
    'runtime_guest_boot_incomplete', 'runtime_guest_not_ready', 'runtime_service_start_failed', 'runtime_prepare_timeout'))
RESTORE_TERMINAL = frozenset(('runtime_boot_assets_invalid', 'runtime_ownership_failed',
    'runtime_shared_assets_failed', 'runtime_share_recovery_failed', 'runtime_guest_install_failed',
    'runtime_architecture_unverified', 'runtime_owner_conflict', 'runtime_existing_home_too_long',
    'runtime_alias_mismatch', 'runtime_home_invalid', 'runtime_rebuild_cleanup_pending',
    # Transfer retries belong to the downloader, not to the saved-login loop.
    'component_download_failed', 'component_checksum_failed', 'component_signature_failed',
    'runtime_permissions_failed', 'runtime_cancelled', 'runtime_rebuild_inputs_invalid',
    'wsl_owner_conflict', 'wsl_owner_mismatch', 'wsl_guest_owner_mismatch', 'wsl_install_directory_mismatch',
    'wsl_import_image_mismatch', 'wsl_partial_import_needs_review', 'windows_verification_pending'))


def sanitize(value):
    if not isinstance(value, dict): return {}
    out = {}
    if isinstance(value.get('stage'), str) and value['stage'] in STAGES: out['stage'] = value['stage']
    for key, allowed in [('share', ('matched', 'missing', 'mismatch')),
            ('recovery', ('restarting', 'restarted', 'blocked'))]:
        if isinstance(value.get(key), str) and value[key] in allowed: out[key] = value[key]
    def command(v):
        if not isinstance(v, dict): return {}
        r = {}
        for k, allowed in [('stage', STAGES), ('state', STATES), ('reason', REASONS)]:
            if isinstance(v.get(k), str) and v[k] in allowed: r[k] = v[k]
        code = v.get('exit_code')
        if type(code) is int and -2147483648 <= code <= 4294967295: r['exit_code'] = code
        return r if r.get('stage') and r.get('state') else {}
    if item := command(value.get('command')): out['command'] = item
    failures = value.get('failures')
    if isinstance(failures, list): out['failures'] = [v for raw in failures[:4] if (v := command(raw))]
    if type(value.get('ready_attempts')) is int and 1 <= value['ready_attempts'] <= 12:
        out['ready_attempts'] = value['ready_attempts']
    if isinstance(value.get('service'), dict):
        from apple_session_lifecycle import sanitize_service
        out['service'] = sanitize_service(value['service'])
    if isinstance(value.get('rebuild'), dict):
        source = value['rebuild']
        out['rebuild'] = {}
        if source.get('phase') in {'checking', 'restarting', 'rechecking', 'stopping', 'removing', 'creating', 'complete', 'failed', 'cancelled'}:
            out['rebuild']['phase'] = source['phase']
        for key in ('removed', 'cleanup_pending', 'restarted', 'automatic', 'install_pending'):
            if type(source.get(key)) is bool:
                out['rebuild'][key] = source[key]
    return out


def failure_reason(stderr):
    text = stderr.decode('utf-8', 'replace').lower() if isinstance(stderr, bytes) else ''
    if re.search(r'\bunit\b[^\n]{0,256}\b(?:not found|could not be found)\b', text):
        return 'service_missing'
    for label, patterns in [('permission', ('permission denied', 'operation not permitted')),
            ('disk_full', ('no space left', 'disk full')),
            ('connection_refused', ('connection refused',)),
            ('connection_reset', ('connection reset', 'broken pipe')),
            ('connection_closed', ('connection closed', 'connection aborted')),
            ('connection_timeout', ('connection timed out', 'i/o timeout', 'ssh timeout')),
            ('guest_unavailable', ('guest agent is not running', 'host agent is not running', 'instance is not running')),
            ('user_service_unavailable', ('qrip_guest_user_not_ready', 'failed to connect to bus')),
            ('service_missing', ('unit could not be found', 'unit not found')),
            ('missing_file', ('no such file', 'not found')),
            ('busy', ('resource busy', 'could not get lock'))]:
        if any(p in text for p in patterns): return label
    return 'other'


def publish_assets(staged, output):
    # A VZ directory share can hold the original directory after rename/unlink.
    # Keep every existing directory inode; only replace verified runtime files.
    expected = {p.relative_to(staged): p for p in staged.rglob('*')}
    if output.is_symlink(): raise ValueError('runtime_boot_assets_invalid')
    if not output.exists():
        staged.replace(output)
        return
    if not output.is_dir(): raise ValueError('runtime_boot_assets_invalid')
    for p in output.rglob('*'):
        relative = p.relative_to(output)
        wanted = expected.get(relative)
        if p.is_symlink() or wanted is None or p.is_dir() != wanted.is_dir() or not (p.is_dir() or p.is_file()):
            raise ValueError('runtime_boot_assets_invalid')
    for relative, source in sorted(expected.items(), key=lambda item: len(item[0].parts)):
        target = output / relative
        if source.is_dir():
            target.mkdir(mode=stat.S_IMODE(source.stat().st_mode), exist_ok=True)
        else:
            source.replace(target)


def share_script(assets):
    files = {str(p.relative_to(assets)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in assets.rglob('*') if p.is_file()}
    if 'wrapperd' not in files or 'worker-launch' not in files:
        raise ValueError('runtime_boot_assets_invalid')
    return ("FILES = " + repr(files) + '\n' + SHARE_CHECK).encode()


SHARE_CHECK = r'''
import hashlib
from pathlib import Path
root = Path('/mnt/qrip-runtime')
result = 'matched'
for name, expected in FILES.items():
    p = root / name
    try:
        if not p.is_file(): result = 'missing'; break
        if any(parent.is_symlink() for parent in (p, *p.parents)): result = 'mismatch'; break
        with p.open('rb') as data: actual = hashlib.file_digest(data, 'sha256').hexdigest()
        if actual != expected: result = 'mismatch'; break
    except OSError: result = 'missing'; break
print(result)
'''

# cloud-init returns 2 for deprecation warnings too. Lima's own completion marker
# must match this boot's instance ID, so warnings alone cannot block recovery.
BOOT_WAIT = b'''set -eu
cloud-init status --wait >/dev/null 2>&1 || :
expected=$(cat /var/lib/cloud/data/instance-id)
test -n "$expected"
test "$(cat /run/lima-boot-done)" = "$expected"
'''

# Running only describes the VM process. Its SSH connection and user manager
# can become available later, including on boots after initial setup (#145).
GUEST_READY = b'''set -eu
if ! systemctl --user show-environment >/dev/null 2>&1; then
 printf 'QRIP_GUEST_USER_NOT_READY\n' >&2
 exit 75
fi
'''
