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
    ffmpeg = os.environ.get('QRIP_FFMPEG') or shutil.which('ffmpeg')
    if not ffmpeg or not Path(ffmpeg).is_file():
        raise SystemExit('FFmpeg is required to build the bundled audio verifier. Set QRIP_FFMPEG to its executable.')
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--onedir', '--name', 'qrip-server',
        '--add-data', str(ROOT / 'streamrip/config.toml') + os.pathsep + 'streamrip',
        '--add-binary', str(Path(ffmpeg).resolve()) + os.pathsep + 'audio-tools',
        '--collect-all', 'gamdl', '--paths', str(ROOT / 'python'), '--paths', str(ROOT),
        str(ROOT / 'python/server.py')]
    return subprocess.call(command, cwd=ROOT / 'python')


if __name__ == '__main__':
    raise SystemExit(main())
