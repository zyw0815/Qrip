"""Stage fixed real FFmpeg executables, never package-manager launch shims."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT / 'scripts/windows-audio-pins.json').read_text(encoding='utf-8'))
spec = importlib.util.spec_from_file_location('public_input_download', ROOT / 'scripts/fetch-windows-apple-runtime.py')
fetch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetch)


def stage(archive, destination):
    destination = Path(destination).absolute()
    if destination.resolve() != destination or destination == Path(destination.anchor):
        raise ValueError('Explicit real audio staging directory required')
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = PINS['files']
    with TemporaryDirectory(prefix='.windows-audio-', dir=destination.parent) as directory:
        prepared = Path(directory).resolve() / 'audio'
        prepared.mkdir()
        seen = set()
        with zipfile.ZipFile(archive) as source:
            for member in source.infolist():
                name = PINS['members'].get(member.filename)
                if name is None:
                    continue
                if name in seen or member.is_dir() or member.file_size > 512 * 1024**2:
                    raise ValueError('Invalid audio archive inventory')
                seen.add(name)
                data = source.read(member)
                if hashlib.sha256(data).hexdigest() != expected[name]:
                    raise ValueError('Audio member checksum mismatch')
                (prepared / name).write_bytes(data)
        if seen != set(PINS['members'].values()):
            raise ValueError('Missing audio archive member')
        notice = (ROOT / 'scripts/runtime-notices/WINDOWS_AUDIO_SOURCE.txt').read_bytes()
        if hashlib.sha256(notice).hexdigest() != expected['SOURCE_NOTICE.txt']:
            raise ValueError('Audio source notice mismatch')
        (prepared / 'SOURCE_NOTICE.txt').write_bytes(notice)
        from windows_audio_assets import validate_audio
        # Windows can retain executable section handles briefly after exit.
        # Check immutable content before the atomic rename; execute only at
        # its final location, rather than moving a just-executed directory.
        validate_audio(prepared, probe=False)
        previous = destination.with_name(destination.name + '.previous')
        if previous.exists():
            raise ValueError('Previous audio stage requires inspection')
        if destination.exists():
            destination.replace(previous)
        try:
            prepared.replace(destination)
        except BaseException:
            if previous.exists():
                previous.replace(destination)
            raise
        if previous.exists():
            if previous.is_symlink() or previous.resolve().parent != destination.parent:
                raise ValueError('Invalid previous audio stage')
            shutil.rmtree(previous)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=ROOT / 'python/build/windows-public-inputs')
    parser.add_argument('--output', type=Path, default=ROOT / 'python/dist/audio-tools/windows')
    args = parser.parse_args()
    archive = fetch.download(PINS['archive'], args.cache / 'ffmpeg-9.1-essentials.zip')
    stage(archive, args.output)
    from windows_audio_assets import validate_audio
    validate_audio(args.output)
    print(json.dumps({'source': PINS['archive'], 'files': PINS['files']}, indent=2))
