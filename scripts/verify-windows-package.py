"""Fail closed before/after packaging, and inspect the actual NSIS payload."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from windows_runtime_assets import validate_assets, expected_assets
from windows_audio_assets import validate_audio


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_runtime(path):
    path = Path(path)
    if not (path / 'manifest.json').is_file():
        raise ValueError('Windows runtime manifest is missing')
    validate_assets(path)
    return {'files': expected_assets(), 'manifest_sha256': digest(path / 'manifest.json')}


def verify_layout(layout):
    layout = Path(layout)
    runtime = verify_runtime(layout / 'resources/runtime')
    backend = layout / 'resources/backend/qrip-server/qrip-server.exe'
    data = backend.read_bytes()
    pe = int.from_bytes(data[60:64], 'little') if len(data) >= 64 else 0
    if data[:2] != b'MZ' or data[pe:pe+4] != b'PE\x00\x00' or data[pe+4:pe+6] != b'\x64\x86':
        raise ValueError('Packaged backend must be Windows x64 PE')
    asar = layout / 'resources/app.asar'
    if asar.stat().st_size == 0:
        raise ValueError('Packaged renderer is missing')
    audio = validate_audio(layout / 'resources/backend/qrip-server/_internal/audio-tools')
    forbidden = {'.apk', '.apkm', '.vhd', '.vhdx', '.m4a', '.flac', '.mp3', '.wav'}
    for path in layout.rglob('*'):
        if path.is_symlink() or path.resolve() != path.absolute():
            raise ValueError('Package link rejected')
        if path.is_file() and (path.suffix.lower() in forbidden or path.name.lower() in {'.env', 'credentials.toml', 'settings.toml', 'managed-distro.json'}):
            raise ValueError('Private file rejected from package')
    return {'platform': 'windows-amd64', 'runtime': runtime,
            'audio': audio, 'backend_sha256': digest(backend), 'app_asar_sha256': digest(asar)}


def sevenzip(binary, *args):
    return subprocess.check_output([str(binary), *map(str, args)], encoding='utf-8', errors='replace')


def verify_installer(installer, binary):
    installer = Path(installer).resolve()
    with TemporaryDirectory(prefix='qrip-nsis-audit-') as directory:
        temporary = Path(directory).resolve()
        # electron-builder's NSIS stub embeds the application 7z stream.
        # The pinned 7za finds that stream directly (Type = 7z), even when
        # the full 7-Zip NSIS handler is unavailable on a clean runner.
        listing = sevenzip(binary, 'l', '-slt', installer)
        entries = listing.split('----------', 1)
        if len(entries) != 2 or '\nType = 7z\n' not in entries[0]:
            raise ValueError('Invalid NSIS payload listing')
        count, size, names = 0, 0, set()
        for block in entries[1].strip().split('\n\n'):
            fields = dict(line.split(' = ', 1) for line in block.splitlines() if ' = ' in line)
            if 'Path' not in fields:
                continue
            name = fields['Path'].replace('\\', '/')
            if (not name or name.startswith('/') or ':' in name
                    or '..' in PurePosixPath(name).parts or name.casefold() in names
                    or 'Symbolic Link' in fields or 'Hard Link' in fields
                    or fields.get('Mode', '').startswith('l')):
                raise ValueError('Unsafe NSIS payload path')
            names.add(name.casefold())
            count += 1
            size += int(fields.get('Size', 0))
        if not 0 < count < 20000 or size > 2 * 1024**3:
            raise ValueError('NSIS payload exceeds audit bounds')
        layout = temporary / 'app'
        sevenzip(binary, 'x', installer, '-o' + str(layout), '-y')
        result = verify_layout(layout)
        result.update(installer=installer.name, installer_size=installer.stat().st_size,
                      installer_sha256=digest(installer), extracted_entries=count)
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--runtime', type=Path)
    group.add_argument('--layout', type=Path)
    group.add_argument('--installer', type=Path)
    parser.add_argument('--sevenzip', type=Path)
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args()
    if args.installer and not args.sevenzip:
        parser.error('--sevenzip is required for installer auditing')
    result = verify_installer(args.installer, args.sevenzip) if args.installer else verify_layout(args.layout.resolve()) if args.layout else verify_runtime(args.runtime.resolve())
    result['source_commit'] = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
