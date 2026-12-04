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
IS_WINDOWS = sys.platform == 'win32'


def main():
    audio_binaries = []
    audio_notices = []
    # ffprobe supplies packet evidence; relying on a developer's PATH would
    # make recovery classification behave differently in an installed app (#102).
    for name in ('ffmpeg', 'ffprobe'):
        variable = 'QRIP_' + name.upper()
        binary = os.environ.get(variable) or shutil.which(name)
        if not binary or not Path(binary).is_file():
            raise SystemExit(f'{name} is required to build the bundled audio verifier. Set {variable} to its executable.')
        audio_binaries.extend(['--add-binary', str(Path(binary).resolve()) + os.pathsep + 'audio-tools'])
        for name in ('COPYING.LGPLv2.1', 'COPYING.LAME', 'SOURCE_NOTICE.txt'):
            notice = Path(binary).resolve().parent / name
            if notice.is_file() and str(notice) not in audio_notices:
                audio_notices.append(str(notice))
    if IS_WINDOWS:
        # A package-manager shim can work on a CI host while being unusable
        # after installation. Require the fixed physical tools and notices.
        sys.path.insert(0, str(ROOT / 'python'))
        from windows_audio_assets import validate_audio
        binaries = [Path(audio_binaries[index + 1].rsplit(os.pathsep, 1)[0])
                    for index, value in enumerate(audio_binaries) if value == '--add-binary']
        if len({p.parent for p in binaries}) != 1 or {p.name for p in binaries} != {'ffmpeg.exe', 'ffprobe.exe'}:
            raise SystemExit('Stage the pinned Windows audio tools before building the backend')
        validate_audio(binaries[0].parent)
        audio_notices = [str(binaries[0].parent / name) for name in ('LICENSE.txt', 'README.txt', 'SOURCE_NOTICE.txt')]
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--onedir', '--name', 'qrip-server',
        '--add-data', str(ROOT / 'streamrip/config.toml') + os.pathsep + 'streamrip',
        *audio_binaries,
        *[value for notice in audio_notices for value in ('--add-data', notice + os.pathsep + 'audio-tools')],
        '--collect-all', 'gamdl', '--paths', str(ROOT / 'python'), '--paths', str(ROOT),
        str(ROOT / 'python/server.py')]
    return subprocess.call(command, cwd=ROOT / 'python')


if __name__ == '__main__':
    raise SystemExit(main())
