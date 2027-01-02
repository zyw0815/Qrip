"""Explicit re-adoption of this profile's leftover WSL, never name-only trust (#123)."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import uuid

from apple_runtime_windows import WslRuntimeError


def recovery_spec():
    from apple_runtime import APPLE_PROFILES
    from apple_login_ca import WINDOWS_CA_SHA256 as refreshed_ca
    from windows_runtime_assets import BINARIES, CA_SHA256, expected_assets
    profile = APPLE_PROFILES['x86_64']
    files = {'/opt/qrip-wrapper/wrapperd': BINARIES['wrapperd'],
        '/opt/qrip-wrapper/worker-launch': BINARIES['worker-launch'],
        '/var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker': BINARIES['apple-music-worker'],
        '/var/lib/qrip-wrapper/rootfs/etc/ssl/certs/ca-certificates.crt': (CA_SHA256, refreshed_ca)}
    files.update({'/var/lib/qrip-wrapper/rootfs/system/' + name.removeprefix('android-system/'): digest
        for name, digest in expected_assets().items() if name.startswith('android-system/')})
    files.update({'/var/lib/qrip-wrapper/rootfs/system/lib64/' + name: digest
        for name, digest in profile['apple_libraries'].items()})
    return {'files': files, 'profile': {'architecture': 'x86_64', 'profile': profile['profile'],
        'context_profile': profile['profile'], 'context_supported': True}}


def guest_script(spec, port):
    # Only pinned application inputs are embedded. Never interpolate UI paths,
    # shell commands, account data, a guessed owner or a newly generated owner.
    return ("SPEC = " + repr(spec) + "\nPORT = " + str(port) + '\n' + GUEST_INSPECTION).encode()


def _host(wsl):
    wsl._check_paths()
    if wsl.record_path.exists() or wsl.record_path.is_symlink():
        raise WslRuntimeError('wsl_recovery_record_present')
    entry = wsl._registration()
    if entry is None:
        raise WslRuntimeError('wsl_recovery_registration_invalid')
    try:
        identifier = str(uuid.UUID(entry['id'].strip('{}')))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise WslRuntimeError('wsl_recovery_registration_invalid') from None
    target = wsl.install_directory.resolve()
    for name, other in wsl.registry()[0].items():
        if name == wsl.name.casefold():
            continue
        if not isinstance(other, dict) or not isinstance(other.get('base_path'), str):
            raise WslRuntimeError('wsl_recovery_registration_invalid')
        path = Path(other['base_path'].removeprefix('\\\\?\\')).resolve()
        if path == target or path in target.parents or target in path.parents:
            raise WslRuntimeError('wsl_recovery_registration_invalid')
    disk = wsl.install_directory / 'ext4.vhdx'
    try:
        mode = disk.lstat()
        if (disk.is_symlink() or disk.resolve() != disk.absolute() or not stat.S_ISREG(mode.st_mode)
                or mode.st_size < 1024 * 1024 or mode.st_nlink != 1):
            raise ValueError()
        try:
            with disk.open('rb') as data:
                if data.read(8) != b'vhdxfile':
                    raise ValueError()
        except OSError as error:
            # An attached WSL disk may deny shared reads. Metadata/identity and
            # the actual in-guest filesystem/component check remain mandatory.
            if getattr(error, 'winerror', None) not in (32, 33):
                raise
    except (OSError, ValueError):
        raise WslRuntimeError('wsl_recovery_disk_unavailable') from None
    # Boot can legitimately change VHDX size/mtime. File identity must not change.
    return {'registration': identifier, 'disk': [mode.st_dev, mode.st_ino]}


def inspect(wsl, port):
    before = _host(wsl)
    spec = recovery_spec()
    try:
        raw = wsl._guest('/usr/bin/python3', '-', input=guest_script(spec, port),
            timeout=90, stage='inspect_recovery')
    except WslRuntimeError as error:
        code = {81: 'wsl_recovery_marker_invalid', 82: 'wsl_recovery_configuration_invalid',
                83: 'wsl_recovery_components_mismatch', 84: 'wsl_recovery_guest_invalid'}.get(getattr(error, 'exit_code', None))
        raise WslRuntimeError(code or 'wsl_recovery_guest_unavailable') from None
    try:
        if not isinstance(raw, str) or len(raw) > 4096:
            raise ValueError()
        value = json.loads(raw)
        if (not isinstance(value, dict) or set(value) != {'owner', 'proof'}
                or any(not isinstance(value[k], str) or not re.fullmatch('[a-f0-9]{64}', value[k]) for k in value)):
            raise ValueError()
    except (ValueError, TypeError):
        raise WslRuntimeError('wsl_recovery_guest_invalid') from None
    if _host(wsl) != before:
        raise WslRuntimeError('wsl_recovery_changed')
    # The user must confirm this exact checked candidate, not merely a name.
    return {**before, **value, 'worker_sha256': spec['files']['/var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker']}


def restore(wsl, candidate, port):
    current = inspect(wsl, port)
    if current != candidate:
        raise WslRuntimeError('wsl_recovery_changed')
    record = {'schema': 1, 'name': wsl.name, 'owner': current['owner'],
        'install_directory': str(wsl.install_directory), 'phase': 'owned',
        'wsl_configured': True, 'bootstrap_complete': False,
        'worker_sha256': current['worker_sha256'], 'recovered_record': True}
    # Do not invent provenance for a deleted original import record. If this
    # disk later disappears, normal import-image validation must stop reimport.
    temporary = wsl.directory / ('.recovery-record-' + secrets.token_hex(16))
    try:
        with temporary.open('x', encoding='utf-8') as output:
            json.dump(record, output, indent=2)
            output.flush()
            os.fsync(output.fileno())
        expected = {key: current[key] for key in ('registration', 'disk')}
        if _host(wsl) != expected:
            raise WslRuntimeError('wsl_recovery_changed')
        # An atomic, exclusive publish: never overwrite another process's record,
        # and a failed/partial write must not leave a truncated ownership file.
        os.link(temporary, wsl.record_path)
    except FileExistsError:
        raise WslRuntimeError('wsl_recovery_record_present') from None
    except OSError:
        raise WslRuntimeError('wsl_recovery_record_write_failed') from None
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # Do not hide the original result if an AV holds the temp link.
    return record


GUEST_INSPECTION = r'''
import configparser, hashlib, ipaddress, json, os, platform, pwd, re, stat
from pathlib import Path
ROOT = Path('/')
ROOT_UID = 0
proof = hashlib.sha256()
def fail(code): raise SystemExit(code)
def path(name): return ROOT / name.lstrip('/')
def regular(name, limit, owner=ROOT_UID):
    p = path(name)
    try:
        if any(x.is_symlink() for x in (p, *p.parents)): fail(82)
        s = p.stat()
        if not stat.S_ISREG(s.st_mode) or s.st_size > limit or s.st_uid != owner or s.st_mode & 0o022: fail(82)
        return p
    except OSError: fail(82)
def read(name, limit=16384, owner=ROOT_UID):
    p = regular(name, limit, owner)
    value = p.read_bytes()
    proof.update(name.encode() + b'\0' + hashlib.sha256(value).digest())
    return value.decode('utf-8')
try:
    if platform.machine() != 'x86_64': fail(84)
    try: marker = read('/etc/qrip-managed-owner', 128).strip()
    except SystemExit: fail(81)
    if not re.fullmatch('[a-f0-9]{64}', marker): fail(81)
    user = pwd.getpwnam('qrip')
    if user.pw_dir != '/var/lib/qrip-wrapper' or user.pw_shell != '/usr/sbin/nologin': fail(82)
    osinfo = dict(line.split('=', 1) for line in read('/usr/lib/os-release').splitlines() if '=' in line)
    if osinfo.get('ID', '').strip('"') != 'ubuntu' or osinfo.get('VERSION_ID', '').strip('"') != '24.04': fail(84)
    config = configparser.ConfigParser()
    config.read_string(read('/etc/wsl.conf'))
    for section, key, expected in [('boot','systemd','true'),('automount','enabled','false'),('interop','enabled','false'),('interop','appendwindowspath','false')]:
        if config.get(section, key, fallback='').lower() != expected: fail(82)
    unit = read('/etc/systemd/system/qrip-wrapper.service')
    if '# Qrip managed runtime ' + marker not in unit.splitlines(): fail(81)
    lines = [v.strip() for v in unit.splitlines() if v.strip() and not v.lstrip().startswith('#')]
    dns = [v for v in lines if v.startswith('Environment=WRAPPER_DNS=')]
    if len(dns) != 1: fail(82)
    names = dns[0].split('=', 2)[2].split(',')
    if not 1 <= len(names) <= 4: fail(82)
    for value in names: ipaddress.ip_address(value)
    required = {'[Unit]', 'Description=Qrip Apple Music runtime', 'After=network-online.target', '[Service]',
        'Type=simple', 'User=qrip', 'Group=qrip', 'UMask=0077', 'WorkingDirectory=/var/lib/qrip-wrapper',
        'Environment=WRAPPER_HOST=127.0.0.1', 'Environment=WRAPPER_PORT=' + str(PORT), 'Environment=WRAPPER_ARCH=x86_64',
        'Environment=WRAPPER_LAUNCHER=/opt/qrip-wrapper/worker-launch', 'Environment=WRAPPER_ROOTFS=/var/lib/qrip-wrapper/rootfs',
        'ExecStart=/opt/qrip-wrapper/wrapperd', 'StandardOutput=null', 'Restart=on-failure', 'KillMode=control-group',
        '[Install]', 'WantedBy=multi-user.target', dns[0]}
    optional = {'StandardError=journal', 'StandardError=null', 'Environment=RUST_LOG=warn'}
    if (len(lines) != len(set(lines)) or not required <= set(lines) or set(lines) - required - optional
            or len(set(lines) & {'StandardError=journal', 'StandardError=null'}) != 1): fail(82)
    drop = path('/etc/systemd/system/qrip-wrapper.service.d')
    if drop.is_symlink(): fail(82)
    if drop.exists():
        if not drop.is_dir(): fail(82)
        for p in drop.iterdir():
            if p.name != 'qrip-auth-diagnostics.conf': fail(82)
            if read('/etc/systemd/system/qrip-wrapper.service.d/' + p.name) != '[Service]\nStandardError=journal\nEnvironment=RUST_LOG=warn\n': fail(82)
    for name, expected in SPEC['files'].items():
        owner = user.pw_uid if name.startswith('/var/lib/qrip-wrapper/') else ROOT_UID
        p = regular(name, 128 * 1024**2, owner)
        with p.open('rb') as stream: actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual not in (expected if isinstance(expected, tuple) else (expected,)): fail(83)
        proof.update(name.encode() + b'\0' + bytes.fromhex(actual))
    profile = json.loads(read('/var/lib/qrip-wrapper/rootfs/worker-profile.json', 4096, user.pw_uid))
    if profile != SPEC['profile'] or type(profile.get('context_supported')) is not bool: fail(83)
    data = path('/var/lib/qrip-wrapper/rootfs/data')
    if data.is_symlink() or not data.is_dir() or data.stat().st_uid != user.pw_uid: fail(82)
    print(json.dumps({'owner': marker, 'proof': proof.hexdigest()}))
except SystemExit: raise
except (OSError, ValueError, KeyError, configparser.Error): fail(82)
'''
