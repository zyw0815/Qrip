"""Build-time checks for the fixed standalone Windows audio tools and notices."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

PINS = json.loads((Path(__file__).resolve().parents[1] / 'scripts/windows-audio-pins.json').read_text(encoding='utf-8'))


def validate_audio(directory, *, probe=True):
    root = Path(directory).absolute()
    if root.resolve() != root or not root.is_dir():
        raise ValueError('Invalid Windows audio directory')
    if {p.name for p in root.iterdir()} != set(PINS['files']):
        raise ValueError('Windows audio inventory mismatch')
    for name, expected in PINS['files'].items():
        path = root / name
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError('Invalid Windows audio file')
        with path.open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != expected:
                raise ValueError('Windows audio checksum mismatch')
        if name.endswith('.exe'):
            with path.open('rb') as source:
                header = source.read(64)
                offset = int.from_bytes(header[60:64], 'little')
                if not 64 <= offset < 1024**2 or header[:2] != b'MZ':
                    raise ValueError('Windows audio must be real x64 PE executables')
                source.seek(offset)
                if source.read(6) != b'PE\x00\x00\x64\x86':
                    raise ValueError('Windows audio must be real x64 PE executables')
    if probe:
        # No Chocolatey, developer PATH or build working directory. Hashes pin
        # actual static binaries; this also proves they can start independently.
        system = os.environ.get('SystemRoot', r'C:\Windows')
        env = {'SystemRoot': system, 'WINDIR': system, 'PATH': str(Path(system) / 'System32')}
        with TemporaryDirectory(prefix='qrip-audio-probe-') as temporary:
            for name in ('ffmpeg', 'ffprobe'):
                result = subprocess.run([str(root / (name + '.exe')), '-version'],
                    cwd=temporary, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=20, text=True, encoding='utf-8', errors='replace',
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode or not result.stdout.startswith(name + ' version ' + PINS['version']):
                    raise ValueError('Standalone Windows audio probe failed')
    return {'version': PINS['version'], 'files': dict(PINS['files']), 'standalone_probe': probe}
