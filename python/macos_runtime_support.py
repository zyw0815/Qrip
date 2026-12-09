"""Stable public boot shares and fixed-schema startup evidence for Lima (#131)."""
import hashlib
from pathlib import Path
import stat

STAGES = frozenset(('vm_list', 'vm_start', 'guest_boot', 'assets', 'share_check', 'share_restart',
    'guest_install', 'service_start', 'health', 'management'))
STATES = frozenset(('completed', 'failed', 'timeout', 'unavailable'))
REASONS = frozenset(('permission', 'disk_full', 'missing_file', 'busy', 'other'))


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
    return out


def failure_reason(stderr):
    text = stderr.decode('utf-8', 'replace').lower() if isinstance(stderr, bytes) else ''
    for label, patterns in [('permission', ('permission denied', 'operation not permitted')),
            ('disk_full', ('no space left', 'disk full')), ('missing_file', ('no such file', 'not found')),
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
