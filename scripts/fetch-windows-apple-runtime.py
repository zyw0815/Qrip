"""Fetch reviewed, public-only Windows x64 inputs into a strict runtime stage."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import ssl
import sys
import tarfile
from tempfile import TemporaryDirectory
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from windows_runtime_assets import expected_assets, SOURCE_REVISION

PINS = json.loads((ROOT / 'scripts/windows-runtime-pins.json').read_text(encoding='utf-8'))


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def download(spec, destination):
    destination = Path(destination)
    if not spec['url'].startswith('https://') or len(spec['sha256']) != 64:
        raise ValueError('Pinned HTTPS input required')
    if destination.exists():
        if destination.is_symlink() or sha256(destination) != spec['sha256']:
            raise ValueError('Cached public input checksum mismatch')
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + '.partial')
    context = ssl.create_default_context()
    # Add the packaged public Mozilla roots without disabling system trust,
    # certificate validation or hostname verification.
    import certifi
    context.load_verify_locations(certifi.where())
    try:
        with urllib.request.urlopen(spec['url'], context=context, timeout=60) as response, temporary.open('xb') as output:
            if not response.geturl().startswith('https://'):
                raise ValueError('HTTPS downgrade rejected')
            count = 0
            while chunk := response.read(1024 * 1024):
                count += len(chunk)
                if count > spec['size']:
                    raise ValueError('Public input size mismatch')
                output.write(chunk)
        if temporary.stat().st_size != spec['size'] or sha256(temporary) != spec['sha256']:
            raise ValueError('Public input checksum mismatch')
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def extract_selected(archive, destination, mapping, *, exact=False):
    """No extractall, links, duplicates, traversal, or unpinned input files."""
    seen = set()
    expected = expected_assets()
    with tarfile.open(archive, 'r:*') as source:
        for member in source:
            if member.name not in mapping:
                if exact:
                    raise ValueError('Unexpected public native archive member')
                continue
            if member.name in seen or not member.isfile():
                raise ValueError('Invalid public archive member')
            seen.add(member.name)
            name = mapping[member.name]
            if name not in expected or member.size > 128 * 1024**2:
                raise ValueError('Unpinned public archive member')
            data = source.extractfile(member).read()
            if hashlib.sha256(data).hexdigest() != expected[name]:
                raise ValueError('Public member checksum mismatch: ' + name)
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    if seen != set(mapping):
        raise ValueError('Missing public archive member')


def fetch_and_stage(cache, destination):
    cache = Path(cache).resolve()
    native = download(PINS['public_inputs']['native'], cache / 'native.tar.xz')
    source = download(PINS['public_inputs']['source'], cache / 'source.tar.gz')
    spec = importlib.util.spec_from_file_location('windows_stage', ROOT / 'scripts/stage-windows-apple-runtime.py')
    staging = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(staging)
    expected = expected_assets()
    with TemporaryDirectory(prefix='public-windows-input-', dir=cache) as temporary:
        raw = Path(temporary).resolve() / 'runtime'
        raw.mkdir()
        native_names = {name: name for name in expected if not name.startswith('android-system/')}
        android_names = {'wrapper-v2-' + SOURCE_REVISION + '/vendor/android-system/x86_64/' + name.removeprefix('android-system/'): name
                         for name in expected if name.startswith('android-system/')}
        extract_selected(native, raw, native_names, exact=True)
        extract_selected(source, raw, android_names)
        staging.stage(raw, Path(destination).resolve())
    return {'platform': 'windows-amd64', 'source_revision': SOURCE_REVISION,
            'public_files': len(expected), 'inputs': PINS['public_inputs']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=ROOT / 'python/build/windows-public-inputs')
    parser.add_argument('--output', type=Path, default=ROOT / 'python/dist/apple-runtime-windows')
    args = parser.parse_args()
    print(json.dumps(fetch_and_stage(args.cache, args.output), indent=2))
