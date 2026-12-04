"""Assemble the pinned public Mac runtime from clean, independently checked inputs.

Only reviewed open-source executables/public roots are vendored. The pristine
Debian image and Android system files come from fixed upstream HTTPS inputs.
Never accept an APK, extracted Apple library, live disk, or arbitrary manifest.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.util
import json
from pathlib import Path
import re
import shutil
import ssl
import struct
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from apple_runtime import APPLE_PROFILES, RUNTIME_BINARIES, RUNTIME_CA_SHA256

PINS = json.loads((ROOT / 'scripts/macos-runtime-pins.json').read_text(encoding='utf-8'))
LICENSE_SHA256 = 'c1fcf7121736e11acb7a1b4b3d1826f0c3ccd2030768d711a7b5d8161541d7a7'
NOTICE_HASHES = {'THIRD_PARTY_NOTICES.md': '06674e8c919794c17949e9c7d605cb065fdb52486586e5504d548c9946fe0e62',
                'android-system/NOTICE.txt': '96f4af60b81880b4cdbfa461f8bede900732f52967dcf539d808fe7742470ed8'}


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def checked_file(path, spec):
    path = Path(path)
    if path.is_symlink() or path.resolve() != path.absolute() or not path.is_file():
        raise ValueError('Public input must be a regular file in a real directory')
    if (type(spec.get('size')) is not int or spec['size'] <= 0
            or not re.fullmatch('[a-f0-9]{64}', spec.get('sha256', ''))
            or path.stat().st_size != spec['size'] or sha256(path) != spec['sha256']):
        raise ValueError('Public input size or checksum mismatch')
    if 'sha512' in spec:
        with path.open('rb') as source:
            actual = hashlib.file_digest(source, 'sha512').hexdigest()
        if not re.fullmatch('[a-f0-9]{128}', spec['sha512']) or actual != spec['sha512']:
            raise ValueError('Public input SHA512 mismatch')
    return path


def download(spec, destination):
    destination = Path(destination)
    if (not spec.get('url', '').startswith('https://')
            or not re.fullmatch('[a-f0-9]{64}', spec.get('sha256', ''))
            or type(spec.get('size')) is not int or spec['size'] <= 0):
        raise ValueError('Pinned HTTPS URL, size and SHA256 are required')
    if destination.exists() or destination.is_symlink():
        return checked_file(destination, spec)
    destination.parent.mkdir(parents=True, exist_ok=True)
    import certifi
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    # Retry transport failures, not a completed but untrusted component (#108).
    for attempt in range(3):
        with TemporaryDirectory(prefix='.public-download-', dir=destination.parent) as temporary:
            part = Path(temporary).resolve() / 'component'
            try:
                request = urllib.request.Request(spec['url'], headers={'User-Agent': 'Qrip-Public-Mac-Build/1'})
                with urllib.request.urlopen(request, context=context, timeout=60) as source, part.open('xb') as output:
                    if not source.geturl().startswith('https://'):
                        raise ValueError('Insecure public input redirect')
                    received = 0
                    while chunk := source.read(1024 * 1024):
                        received += len(chunk)
                        if received > spec['size']:
                            raise ValueError('Oversized public input')
                        output.write(chunk)
                if received < spec['size']:
                    raise urllib.error.URLError('Truncated public input')
                checked_file(part, spec)
                part.replace(destination)
                return destination
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead, ssl.SSLError):
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)


def extract_selected(archive, destination, mapping, expected, *, exact=False):
    seen = set()
    with tarfile.open(archive, 'r:*') as source:
        for member in source:
            if member.name not in mapping:
                if exact:
                    raise ValueError('Unexpected public native archive member')
                continue
            name = mapping[member.name]
            if member.name in seen or not member.isfile() or not 0 <= member.size <= 128 * 1024**2:
                raise ValueError('Invalid public archive member')
            seen.add(member.name)
            if name not in expected or '..' in Path(name).parts or Path(name).is_absolute():
                raise ValueError('Unpinned public archive member')
            with source.extractfile(member) as data:
                content = data.read()
            if len(content) != member.size or hashlib.sha256(content).hexdigest() != expected[name]:
                raise ValueError('Public member checksum mismatch: ' + name)
            if name.startswith('bin/') and (content[:6] != b'\x7fELF\x02\x01'
                    or len(content) < 20 or struct.unpack_from('<H', content, 18)[0] != 183):
                raise ValueError('Public native program must be Linux ARM64')
            target = Path(destination) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    if seen != set(mapping):
        raise ValueError('Missing public archive member')


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fetch_and_bundle(cache, output):
    cache, output = Path(cache).resolve(), Path(output).absolute()
    if output.resolve() != output or output.is_symlink():
        raise ValueError('Runtime output must be an explicit real path')
    relative = Path(PINS['native']['path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Invalid vendored public input path')
    native = checked_file(ROOT / relative, PINS['native'])
    source = download(PINS['source'], cache / 'wrapper-source.tar.gz')
    image = download(PINS['base'], cache / 'debian-arm64.qcow2')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.public-mac-', dir=output.parent) as temporary:
        temp = Path(temporary).resolve()
        raw = temp / 'runtime'
        raw.mkdir()
        expected = {**RUNTIME_BINARIES['arm64-v8a'], 'ca-certificates.crt': RUNTIME_CA_SHA256,
                    'WRAPPER-LICENSE.txt': LICENSE_SHA256}
        extract_selected(native, raw, {name: name for name in expected}, expected, exact=True)
        android = {**{'android-system/' + name: digest for name, digest in APPLE_PROFILES['arm64-v8a']['android_system'].items()}, **NOTICE_HASHES}
        prefix = 'wrapper-v2-' + PINS['source_revision'] + '/'
        mapping = {prefix + 'vendor/android-system/arm64-v8a/' + name.removeprefix('android-system/'): name
                   for name in android if name.startswith('android-system/')}
        mapping[prefix + 'THIRD_PARTY_NOTICES.md'] = 'THIRD_PARTY_NOTICES.md'
        extract_selected(source, raw, mapping, android)
        shutil.copyfile(image, raw / 'base.img')
        archive = temp / 'runtime.tar.gz'
        load_script('mac_public_bundle', 'apple-runtime-bundle.py').bundle(raw, archive)
        # Reuse the same exact manifest/member gate as the final app stage.
        load_script('mac_public_stage', 'stage-apple-runtime.py').validate_runtime(archive, temp)
        checked = {'platform': 'darwin-arm64', 'source_revision': PINS['source_revision'],
                   'size': archive.stat().st_size, 'sha256': sha256(archive), 'inputs': PINS}
        archive.replace(output)
    return checked


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=ROOT / 'python/build/macos-public-inputs')
    parser.add_argument('--output', type=Path, default=ROOT / 'python/build/macos-public-runtime.tar.gz')
    args = parser.parse_args()
    print(json.dumps(fetch_and_bundle(args.cache, args.output), indent=2))
