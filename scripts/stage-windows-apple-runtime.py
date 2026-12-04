"""Stage only pinned public Windows runtime files, never Apple inputs or disks."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from windows_runtime_assets import expected_assets, validate_assets


def stage(source, destination):
    source, destination = Path(source).absolute(), Path(destination).absolute()
    if source.resolve() != source or destination.resolve() != destination or destination == Path(destination.anchor):
        raise ValueError('Runtime directories must be real, explicit directories')
    expected = expected_assets()
    found = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file() or p.is_symlink()}
    if found != set(expected):
        raise ValueError('Source must contain exactly the pinned public runtime files')
    files = validate_assets(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.windows-runtime-', dir=destination.parent) as temporary:
        prepared = Path(temporary) / 'runtime'
        prepared.mkdir()
        for name, data in files.items():
            path = prepared / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (prepared / 'manifest.json').write_text(json.dumps({'schema': 1, 'platform': 'windows-amd64',
            'source_revision': 'c87379dc611e48d92d7dbd55d70ec337b0b12dab', 'files': expected}, indent=2), encoding='utf-8')
        previous = destination.with_name(destination.name + '.previous')
        if previous.exists():
            raise ValueError('Previous runtime stage requires inspection before replacement')
        if destination.exists():
            destination.replace(previous)
        try:
            prepared.replace(destination)
        except BaseException:
            if previous.exists():
                previous.replace(destination)
            raise
        if previous.exists():
            # This exact sibling was just created by us, after resolving and
            # checking the explicitly supplied destination above.
            if previous.is_symlink() or previous.resolve().parent != destination.parent.resolve():
                raise ValueError('Invalid previous runtime directory')
            shutil.rmtree(previous)
    return destination


def main():
    source = os.environ.get('QRIP_WINDOWS_RUNTIME_SOURCE')
    if not source:
        raise SystemExit('Set QRIP_WINDOWS_RUNTIME_SOURCE to the verified public x64 runtime build; no Apple files are accepted.')
    stage(source, ROOT / 'python/dist/apple-runtime-windows')
    print('Staged pinned public Windows x64 runtime; Apple libraries and sessions excluded.')


if __name__ == '__main__':
    main()
