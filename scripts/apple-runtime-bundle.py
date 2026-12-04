#!/usr/bin/env python3
"""Build a non-secret private/developer runtime archive, never from a VM disk.

Input is a fresh pinned OS image, public Android system files, Wrapper binaries,
and a CA bundle. Apple libraries and account state are explicitly excluded.
"""
import argparse
import gzip
import hashlib
import json
import platform
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
from apple_runtime import APPLE_PROFILES, BASE_IMAGES, RUNTIME_BINARIES, _sha256_file


def bundle(source, output, abi='arm64-v8a'):
    pins = APPLE_PROFILES[abi]
    expected = {**RUNTIME_BINARIES[abi], 'base.img': BASE_IMAGES[abi],
        **{f'android-system/{name}': digest for name, digest in pins['android_system'].items()}}
    files = {}
    for name, expected_hash in expected.items():
        path = source / name
        if path.is_symlink() or not path.is_file() or _sha256_file(path) != expected_hash:
            raise ValueError('Source does not match the pinned runtime profile: ' + name)
        files[name] = expected_hash
    for name in ('ca-certificates.crt', 'THIRD_PARTY_NOTICES.md', 'android-system/NOTICE.txt'):
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing runtime notices or CA trust: ' + name)
        files[name] = _sha256_file(path)
    manifest = {'format': 'qrip-apple-runtime', 'version': 1,
        'platform': f'{platform.system().lower()}-{platform.machine().lower()}',
        'source_revision': 'c87379dc611e48d92d7dbd55d70ec337b0b12dab',
        'architecture': abi, 'files': files}
    output.parent.mkdir(parents=True, exist_ok=True)
    import io
    # Fixed metadata keeps an identical set of public pins byte-reproducible (#108).
    with output.open('wb') as destination, gzip.GzipFile(fileobj=destination, filename='', mode='wb', compresslevel=1, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            raw = json.dumps(manifest, indent=2).encode()
            info = tarfile.TarInfo('manifest.json'); info.size = len(raw); info.mode = 0o600
            archive.addfile(info, io.BytesIO(raw))
            for name in sorted(files):
                path = source / name
                info = tarfile.TarInfo(name); info.size = path.stat().st_size
                info.mode = 0o755 if name.startswith('bin/') else 0o644
                with path.open('rb') as data:
                    archive.addfile(info, data)
    output.chmod(0o600)
    return {'files': len(files), 'bytes': output.stat().st_size, 'sha256': _sha256_file(output)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(json.dumps(bundle(args.source, args.output), indent=2))
