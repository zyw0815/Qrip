"""Stage pinned, non-secret Apple runtime resources for a macOS ARM64 app.

Clean builds assemble fixed public inputs; maintainers may override the bundle.
End users need neither this script nor Python/Homebrew/Docker: resources ship in the app.
Apple APKs, extracted Apple libraries and live VM disks are never build inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from apple_runtime import APPLE_PROFILES, BASE_IMAGES, RUNTIME_BINARIES, RUNTIME_CA_SHA256, import_bundle

LIMA_VERSION = '2.3.0'
LIMA_URL = f'https://github.com/lima-vm/lima/releases/download/v{LIMA_VERSION}/lima-{LIMA_VERSION}-Darwin-arm64.tar.gz'
LIMA_REVISION = '800a96b14e96b5d2ceb20ab2602147c1e79224ea'
GO_TOOLCHAIN = 'go1.26.8'
LIMA_SHA256 = 'b7af444bd8f91d3c307477e562f2cf3bd7595d62b9429185e4fa841563578cfc'
LIMA_FILES = {'bin/limactl', 'share/lima/lima-guestagent.Linux-aarch64.gz',
              'share/doc/lima/LICENSE', 'share/doc/lima/VERSION'}
NOTICE_HASHES = {'THIRD_PARTY_NOTICES.md': '06674e8c919794c17949e9c7d605cb065fdb52486586e5504d548c9946fe0e62',
                'android-system/NOTICE.txt': '96f4af60b81880b4cdbfa461f8bede900732f52967dcf539d808fe7742470ed8'}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, destination, expected_sha):
    if not url.startswith('https://') or len(expected_sha) != 64 or any(c not in '0123456789abcdef' for c in expected_sha):
        raise ValueError('Downloads require an HTTPS URL and a pinned SHA256')
    # Build-time only; never derive executable URLs from the application renderer.
    with urllib.request.urlopen(url, timeout=60) as source, Path(destination).open('wb') as output:
        if not source.geturl().startswith('https://'):
            raise ValueError('Refusing an insecure download redirect')
        shutil.copyfileobj(source, output)
    if sha256(destination) != expected_sha:
        Path(destination).unlink()
        raise ValueError('Downloaded component SHA256 mismatch')


def extract_lima(archive, destination):
    if Path(archive).is_symlink() or sha256(archive) != LIMA_SHA256:
        raise ValueError('Lima archive does not match the pinned official release')
    found = set()
    with tarfile.open(archive, 'r:gz') as source:
        for member in source:
            name = member.name.removeprefix('./')
            if name not in LIMA_FILES:
                continue
            if name in found or not member.isfile() or member.size > 150 * 1024**2:
                raise ValueError('Invalid Lima resource')
            found.add(name)
            target = Path(destination) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as data, target.open('wb') as output:
                shutil.copyfileobj(data, output)
            target.chmod(0o755 if name.startswith('bin/') else 0o644)
    if found != LIMA_FILES:
        raise ValueError('Required Lima resources are missing')


def verify_macos_launcher(path):
    # Do not advertise macOS 13 while silently shipping a newer-OS Mach-O.
    data = Path(path).read_bytes()
    if len(data) < 32 or data[:4] != b'\xcf\xfa\xed\xfe' or struct.unpack_from('<I', data, 4)[0] != 0x0100000C:
        raise ValueError('The Lima launcher must be a native ARM64 Mach-O')
    count, size = struct.unpack_from('<II', data, 16)
    end, offset, minimum = 32 + size, 32, None
    if end > len(data) or count > 1000:
        raise ValueError('Invalid Lima Mach-O commands')
    for _ in range(count):
        if offset + 8 > end:
            raise ValueError('Invalid Lima Mach-O commands')
        command, length = struct.unpack_from('<II', data, offset)
        if length < 8 or offset + length > end:
            raise ValueError('Invalid Lima Mach-O commands')
        if command == 0x32 and length >= 24:
            system, minimum = struct.unpack_from('<II', data, offset + 8)
            if system != 1:
                raise ValueError('The Lima launcher is not for macOS')
        elif command == 0x24 and length >= 16:
            minimum = struct.unpack_from('<I', data, offset + 8)[0]
        offset += length
    if minimum is None or minimum > (13 << 16):
        raise ValueError('The Lima launcher requires a newer macOS than the supported 13.0')
    return f'{minimum >> 16}.{(minimum >> 8) & 255}'


def verify_lima_entitlements(data):
    entitlements = plistlib.loads(data)
    if not isinstance(entitlements, dict) or any(entitlements.get(key) is not True for key in (
            'com.apple.security.network.client', 'com.apple.security.network.server', 'com.apple.security.virtualization')):
        raise ValueError('Lima network and virtualization entitlements must be preserved')


def build_lima(destination, temporary, source=None):
    source = Path(source).resolve() if source else Path(temporary) / 'lima-source'
    if not source.exists():
        subprocess.run(['git', 'clone', '--depth=1', '--branch=v' + LIMA_VERSION,
                        'https://github.com/lima-vm/lima.git', str(source)], check=True)
    revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=normal'], text=True)
    if revision != LIMA_REVISION or dirty.strip():
        raise ValueError('Lima source must be the clean, pinned official revision')
    env = {**os.environ, 'MACOSX_DEPLOYMENT_TARGET': '13.0', 'CGO_ENABLED': '1',
           'GOFLAGS': '-trimpath', 'GOTOOLCHAIN': GO_TOOLCHAIN}
    subprocess.run(['make', 'limactl'], cwd=source, env=env, check=True)
    binary = source / '_output/bin/limactl'
    minimum = verify_macos_launcher(binary)
    subprocess.run(['codesign', '--verify', '--strict', str(binary)], check=True)
    verify_lima_entitlements(subprocess.check_output(['codesign', '-d', '--entitlements', '-', '--xml', str(binary)], stderr=subprocess.DEVNULL))
    dependencies = subprocess.check_output(['otool', '-L', str(binary)], text=True).splitlines()[1:]
    if any(not line.strip().startswith(('/usr/lib/', '/System/Library/')) for line in dependencies):
        raise ValueError('Lima launcher must not depend on Homebrew or developer libraries')
    shutil.copyfile(binary, Path(destination) / 'bin/limactl')
    (Path(destination) / 'bin/limactl').chmod(0o755)
    return minimum


def validate_runtime(archive, temporary):
    installed = Path(temporary) / 'validated'
    import_bundle(Path(archive), installed)
    expected = {**RUNTIME_BINARIES['arm64-v8a'], 'base.img': BASE_IMAGES['arm64-v8a'],
                **{f'android-system/{name}': digest for name, digest in APPLE_PROFILES['arm64-v8a']['android_system'].items()},
                'ca-certificates.crt': RUNTIME_CA_SHA256, **NOTICE_HASHES}
    manifest = json.loads((installed / 'manifest.json').read_text())
    if (set(manifest) != {'format', 'version', 'platform', 'source_revision', 'architecture', 'files'}
            or manifest.get('source_revision') != 'c87379dc611e48d92d7dbd55d70ec337b0b12dab'
            or manifest.get('architecture') != 'arm64-v8a' or manifest['files'] != expected):
        raise ValueError('Runtime bundle must contain exactly the pinned public components and notices')
    return manifest


def stage(bundle, lima_archive, destination, lima_source=None):
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.apple-runtime-', dir=destination.parent) as directory:
        temp = Path(directory)
        source_manifest = validate_runtime(bundle, temp)
        staged = temp / 'runtime'
        staged.mkdir()
        extract_lima(lima_archive, staged / 'lima')
        minimum = build_lima(staged / 'lima', temp, lima_source)
        license_file = ROOT / 'scripts/runtime-notices/WRAPPER-LICENSE.txt'
        if sha256(license_file) != 'c1fcf7121736e11acb7a1b4b3d1826f0c3ccd2030768d711a7b5d8161541d7a7':
            raise ValueError('Wrapper license does not match the pinned source')
        shutil.copyfile(license_file, staged / 'WRAPPER-LICENSE.txt')
        # The prebuilt ARM64 worker includes a local source patch. Ship its
        # corresponding source and dependency notices, not just a bare tag (#108).
        for name in ('BUILD_PROVENANCE.json', 'auth-diagnostic.patch',
                     'NATIVE_THIRD_PARTY_LICENSES.txt', 'NATIVE_LICENSE_INVENTORY.json',
                     'CA_CERTIFICATES_COPYRIGHT.txt'):
            document = ROOT / 'vendor/macos-native' / name
            if document.is_symlink() or not document.is_file():
                raise ValueError('Missing public native source provenance: ' + name)
            shutil.copyfile(document, staged / name)
        shutil.copyfile(bundle, staged / 'runtime.tar.gz')
        checksum = sha256(staged / 'runtime.tar.gz')
        metadata = {'schema': 1, 'archive': 'runtime.tar.gz', 'sha256': checksum,
                    'size': (staged / 'runtime.tar.gz').stat().st_size, 'platform': 'darwin-arm64',
                    'wrapper_revision': source_manifest.get('source_revision'), 'lima_version': LIMA_VERSION,
                    'lima_archive_sha256': LIMA_SHA256, 'lima_source': LIMA_URL,
                    'lima_source_revision': LIMA_REVISION, 'lima_go_toolchain': GO_TOOLCHAIN,
                    'lima_min_macos': minimum, 'lima_host_sha256': sha256(staged / 'lima/bin/limactl')}
        (staged / 'manifest.json').write_text(json.dumps(metadata, indent=2) + '\n')
        (staged / 'THIRD_PARTY_NOTICES.md').write_text(
            '# Qrip Apple runtime components\n\n'
            f'Lima {LIMA_VERSION}: {LIMA_URL}\n'
            f'Host launcher rebuilt from revision {LIMA_REVISION} with {GO_TOOLCHAIN}, '
            'MACOSX_DEPLOYMENT_TARGET=13.0 and GOFLAGS=-trimpath.\n'
            'Lima license: lima/share/doc/lima/LICENSE. Source: https://github.com/lima-vm/lima\n\n'
            'The data-only runtime.tar.gz contains a pristine pinned Debian image, open-source Wrapper binaries, '
            'Android system components and their original notices. Wrapper license: WRAPPER-LICENSE.txt. Its THIRD_PARTY_NOTICES.md and '
            'android-system/NOTICE.txt are retained unchanged. Wrapper source: '
            'https://github.com/glomatico/wrapper-v2/tree/c87379dc611e48d92d7dbd55d70ec337b0b12dab\n\n'
            'The ARM64 worker also includes auth-diagnostic.patch. BUILD_PROVENANCE.json records its '
            'historical toolchain and public CA sources; NATIVE_THIRD_PARTY_LICENSES.txt and '
            'NATIVE_LICENSE_INVENTORY.json retain the native dependency licenses and revisions. '
            'CA_CERTIFICATES_COPYRIGHT.txt retains the separate Debian/Mozilla CA notices.\n\n'
            'No Apple package, proprietary Apple libraries, account state or user VM disk is included. '
            'Apple components must be imported locally by the user.\n')
        # Preserve a previous complete stage if validation or copying failed.
        backup = destination.with_name(destination.name + '.previous')
        if backup.exists():
            raise ValueError('Previous staging backup exists; inspect it before replacing resources')
        if destination.exists():
            destination.rename(backup)
        try:
            staged.rename(destination)
        except BaseException:
            if backup.exists():
                backup.rename(destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)
    return metadata


def main():
    if platform.system() != 'Darwin' or platform.machine().lower() not in ('arm64', 'aarch64'):
        print('Apple runtime staging is only supported on Apple Silicon macOS; other platforms remain Qobuz-only.')
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-bundle', default=os.environ.get('QRIP_APPLE_RUNTIME_BUNDLE'))
    parser.add_argument('--runtime-url', default=os.environ.get('QRIP_APPLE_RUNTIME_BUNDLE_URL'))
    parser.add_argument('--runtime-sha256', default=os.environ.get('QRIP_APPLE_RUNTIME_BUNDLE_SHA256'))
    parser.add_argument('--lima-archive', default=os.environ.get('QRIP_LIMA_ARCHIVE'))
    parser.add_argument('--lima-source', default=os.environ.get('QRIP_LIMA_SOURCE'))
    parser.add_argument('--output', type=Path, default=ROOT / 'python/dist/apple-runtime')
    args = parser.parse_args()
    with TemporaryDirectory(prefix='qrip-public-build-') as temporary:
        temp = Path(temporary).resolve()
        bundle = Path(args.runtime_bundle) if args.runtime_bundle else temp / 'runtime.tar.gz'
        if not args.runtime_bundle:
            if bool(args.runtime_url) != bool(args.runtime_sha256):
                parser.error('A runtime URL and its pinned SHA256 must be provided together.')
            if args.runtime_url:
                download(args.runtime_url, bundle, args.runtime_sha256)
            else:
                spec = importlib.util.spec_from_file_location('mac_public_inputs', ROOT / 'scripts/fetch-macos-apple-runtime.py')
                inputs = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(inputs)
                inputs.fetch_and_bundle(ROOT / 'python/build/macos-public-inputs', bundle)
        lima = Path(args.lima_archive) if args.lima_archive else temp / 'lima.tar.gz'
        if not args.lima_archive:
            download(LIMA_URL, lima, LIMA_SHA256)
        print(json.dumps(stage(bundle, lima, args.output, args.lima_source), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
