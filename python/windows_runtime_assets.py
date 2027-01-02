"""Pinned public x64 assets and private, allowlisted WSL installation payload."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tarfile

BINARIES = {
    'wrapperd': '25ee55bf92abd1779d1c59eca796eaab43afd8f0849334a85f15de9da31d11ce',
    'worker-launch': '7810d3c6e72fd4f9cbe325aa789962fc46705bf369c7dd7485a5512180e8f729',
    'apple-music-worker': '895142b4ba0e96be7bb6f5a31a96ce7e98f292f96e4ffc662dfdd9fd3e28ec89',
}
CA_SHA256 = 'ecd9dc38bc3efb7dbd6431f57e29d2f8d6a0f0d211e1464b3fef2cbfe266fcd2'
SOURCE_REVISION = 'c87379dc611e48d92d7dbd55d70ec337b0b12dab'
NOTICES = {
    'BUILD_PROVENANCE.json': '0f4c70d8402b75e20353658ebcba2fdc485ac860e393d458ae214cb1484da735',
    'session-validation.patch': 'f854440baa33bb7f350e22f30a1858fefcf0d552ab447c57d814c37952dc1db8',
    'WRAPPER-LICENSE.txt': 'c1fcf7121736e11acb7a1b4b3d1826f0c3ccd2030768d711a7b5d8161541d7a7',
    'THIRD_PARTY_NOTICES.md': '06674e8c919794c17949e9c7d605cb065fdb52486586e5504d548c9946fe0e62',
    'NOTICE-android-x86_64.txt': '8ff5f5332fcb194953f5934e2368815dc9123465d0a2aa378a59add7997be1f9',
}


def expected_assets():
    from apple_runtime import APPLE_PROFILES
    return {**{'bin/' + name: digest for name, digest in BINARIES.items()},
        **{'android-system/' + name: digest for name, digest in APPLE_PROFILES['x86_64']['android_system'].items()},
        'ca-certificates.crt': CA_SHA256, **{'notices/' + name: digest for name, digest in NOTICES.items()}}


def verified_files(directory, expected):
    root = Path(directory)
    if root.resolve() != root.absolute() or not root.is_dir():
        raise ValueError('bundled_runtime_invalid')
    files = {}
    for name, digest in expected.items():
        path = root / name
        if (path.is_symlink() or path.resolve() != path.absolute() or not path.is_file()
                or path.stat().st_size > 128 * 1024**2):
            raise ValueError('bundled_runtime_invalid')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('bundled_runtime_invalid')
        files[name] = data
    return files


def validate_assets(directory):
    root = Path(directory)
    expected = expected_assets()
    if not root.is_dir() or root.resolve() != root.absolute():
        raise ValueError('bundled_runtime_invalid')
    parents = {str(Path(name).parent).replace('\\', '/') for name in expected}
    parents |= {parent.as_posix() for name in expected for parent in Path(name).parents if str(parent) != '.'}
    found = set()
    for path in root.rglob('*'):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or path.resolve() != path.absolute():
            raise ValueError('bundled_runtime_invalid')
        if path.is_dir():
            if name not in parents:
                raise ValueError('bundled_runtime_extra_files')
        elif path.is_file():
            found.add(name)
        else:
            raise ValueError('bundled_runtime_invalid')
    if found not in (set(expected), set(expected) | {'manifest.json'}):
        raise ValueError('bundled_runtime_inventory_invalid')
    if 'manifest.json' in found:
        manifest_file = root / 'manifest.json'
        if manifest_file.stat().st_size > 128 * 1024:
            raise ValueError('bundled_runtime_manifest_invalid')
        manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
        if manifest != {'schema': 1, 'platform': 'windows-amd64',
                        'source_revision': SOURCE_REVISION, 'files': expected}:
            raise ValueError('bundled_runtime_manifest_invalid')
    files = verified_files(directory, expected)
    for name, data in files.items():
        if name.startswith('bin/') or name == 'android-system/bin/linker64' or name.endswith('.so'):
            # ELF64, little endian, EM_X86_64. Hashes alone must not conceal an
            # accidental architecture change when a maintainer updates pins.
            if len(data) < 64 or data[:6] != b'\x7fELF\x02\x01' or int.from_bytes(data[18:20], 'little') != 62:
                raise ValueError('bundled_runtime_architecture_invalid')
    return files


def installation_payload(directory, libraries):
    from apple_login_ca import windows_bundle
    from apple_runtime import APPLE_PROFILES
    public = validate_assets(directory)
    profile = APPLE_PROFILES['x86_64']
    try:
        apple = verified_files(libraries, profile['apple_libraries'])
    except ValueError:
        raise ValueError('apple_package_required') from None
    files = {'bin/wrapperd': public['bin/wrapperd'], 'bin/worker-launch': public['bin/worker-launch'],
        'rootfs/system/bin/apple-music-worker': public['bin/apple-music-worker'],
        'rootfs/etc/ssl/certs/ca-certificates.crt': windows_bundle(public['ca-certificates.crt']),
        'rootfs/worker-profile.json': json.dumps({'architecture': 'x86_64', 'profile': profile['profile'],
            'context_profile': profile['profile'], 'context_supported': True}).encode(),
        **{'rootfs/system/' + name.removeprefix('android-system/'): data
            for name, data in public.items() if name.startswith('android-system/')},
        **{'rootfs/system/lib64/' + name: data for name, data in apple.items()}}
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o755 if name.startswith(('bin/', 'rootfs/system/bin/')) else 0o644
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def guest_install_script(stage, owner, port):
    import re
    if not re.fullmatch(r'/opt/qrip-stage\.[A-Za-z0-9]+', stage) or not re.fullmatch('[a-f0-9]{64}', owner):
        raise ValueError('wsl_owner_mismatch')
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError('invalid_port')
    # Inputs are application-owned verified paths and scalars, never commands
    # from an APK, imported archive, renderer, or remote source. Preserve data/.
    return fr'''set -eu
umask 077
test "$(cat /etc/qrip-managed-owner)" = '{owner}'
stage='{stage}'
test -f "$stage/bin/wrapperd"
install -d -m 755 /opt/qrip-wrapper
install -m 755 "$stage/bin/wrapperd" /opt/qrip-wrapper/wrapperd
install -m 755 "$stage/bin/worker-launch" /opt/qrip-wrapper/worker-launch
setcap cap_sys_admin,cap_sys_chroot=ep /opt/qrip-wrapper/worker-launch
install -d -o qrip -g qrip -m 700 /var/lib/qrip-wrapper /var/lib/qrip-wrapper/rootfs
cp -R "$stage/rootfs/system" /var/lib/qrip-wrapper/rootfs/
cp -R "$stage/rootfs/etc" /var/lib/qrip-wrapper/rootfs/
cp "$stage/rootfs/worker-profile.json" /var/lib/qrip-wrapper/rootfs/worker-profile.json
mkdir -p /var/lib/qrip-wrapper/rootfs/proc /var/lib/qrip-wrapper/rootfs/dev /var/lib/qrip-wrapper/rootfs/tmp /var/lib/qrip-wrapper/rootfs/data/data/com.apple.android.music/files/mpl_db
chmod 1777 /var/lib/qrip-wrapper/rootfs/tmp
chmod 700 /var/lib/qrip-wrapper/rootfs/data/data/com.apple.android.music/files
chown -R qrip:qrip /var/lib/qrip-wrapper
python3 - '{owner}' '{port}' <<'PY'
from pathlib import Path
import ipaddress,re,sys
owner,port=sys.argv[1:]
names=re.findall(r'^nameserver\s+(\S+)',Path('/etc/resolv.conf').read_text(),re.M)
dns=','.join(str(ipaddress.ip_address(value)) for value in names[:4])
if not dns:raise RuntimeError('missing_guest_dns')
service=f"""# Qrip managed runtime {{owner}}
[Unit]
Description=Qrip Apple Music runtime
After=network-online.target
[Service]
Type=simple
User=qrip
Group=qrip
UMask=0077
WorkingDirectory=/var/lib/qrip-wrapper
Environment=WRAPPER_HOST=127.0.0.1
Environment=WRAPPER_PORT={{port}}
Environment=WRAPPER_ARCH=x86_64
Environment=WRAPPER_LAUNCHER=/opt/qrip-wrapper/worker-launch
Environment=WRAPPER_ROOTFS=/var/lib/qrip-wrapper/rootfs
Environment=WRAPPER_DNS={{dns}}
ExecStart=/opt/qrip-wrapper/wrapperd
StandardOutput=null
StandardError=journal
Environment=RUST_LOG=warn
Restart=on-failure
KillMode=control-group
[Install]
WantedBy=multi-user.target
"""
Path('/etc/systemd/system/qrip-wrapper.service').write_text(service)
PY
systemctl daemon-reload
systemctl enable qrip-wrapper.service
rm -r -- "$stage"
'''.encode()
