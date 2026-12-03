"""Build the standalone backend with the native Apple adapter and verifier.

Runs on each target OS; PyInstaller cannot cross-compile. Only open-source
runtime components belong here, never an Apple APK, extracted library or session.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    audio_binaries = []
    # ffprobe supplies packet evidence; relying on a developer's PATH would
    # make recovery classification behave differently in an installed app (#102).
    for name in ('ffmpeg', 'ffprobe'):
        variable = 'QRIP_' + name.upper()
        binary = os.environ.get(variable) or shutil.which(name)
        if not binary or not Path(binary).is_file():
            raise SystemExit(f'{name} is required to build the bundled audio verifier. Set {variable} to its executable.')
        audio_binaries.extend(['--add-binary', str(Path(binary).resolve()) + os.pathsep + 'audio-tools'])
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--onedir', '--name', 'qrip-server',
        '--add-data', str(ROOT / 'streamrip/config.toml') + os.pathsep + 'streamrip',
        *audio_binaries,
        '--collect-all', 'gamdl', '--paths', str(ROOT / 'python'), '--paths', str(ROOT),
        str(ROOT / 'python/server.py')]
    return subprocess.call(command, cwd=ROOT / 'python')


if __name__ == '__main__':
    raise SystemExit(main())
