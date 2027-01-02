"""Smoke-test the formal NSIS artifact on a disposable GitHub-hosted runner."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import uuid


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


# electron-builder 24 derives this registry key from the stable application ID.
GUID = str(uuid.uuid5(uuid.UUID('50e065bc-3134-11e6-9bab-38c9862bdaf3'), 'com.qrip.app'))
APP_KEY = 'Software\\' + GUID
REMOVE_KEY = 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\' + GUID


def registry(key, name):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except FileNotFoundError:
        return None


def invoke(exe, args, expected=0):
    # /D= and _?= must be the final, unquoted parameter, even with spaces.
    result = subprocess.run(f'"{exe}" /S {args}', executable=str(exe), timeout=180)
    print(f'{exe.name} /S {args} -> {result.returncode}', flush=True)
    require(result.returncode == expected, f'Expected exit {expected}, got {result.returncode}')


def check_install(folder):
    require(Path(registry(APP_KEY, 'InstallLocation') or '') == folder, 'Wrong install location')
    require(registry(APP_KEY, 'QripSelectiveUninstall') == 1, 'Missing selective uninstall marker')
    uninstall = folder / 'Uninstall Qrip.exe'
    registered = (registry(REMOVE_KEY, 'UninstallString') or '').split('"')
    require(uninstall.is_file() and len(registered) >= 3 and Path(registered[1]) == uninstall,
            'Uninstaller does not match the registered application')
    require((folder / 'resources/app.asar').is_file(), 'Missing application assets')
    # Check the installed executable without opening the GUI or starting WSL.
    probe = subprocess.run([str(folder / 'Qrip.exe'), '-e',
                            "process.exit(process.versions.electron ? 0 : 1)"],
                           env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, timeout=30)
    require(probe.returncode == 0, 'Installed Electron executable cannot start')


def uninstall(folder, scratch):
    # Match the updater: run a copy and wait for the real uninstaller, not
    # the bootstrap process which detaches a temporary child on Windows.
    copy = scratch / 'uninstall-test.exe'
    shutil.copy2(folder / 'Uninstall Qrip.exe', copy)
    invoke(copy, f'/currentuser _?={folder}')
    require(registry(APP_KEY, 'InstallLocation') is None and
            registry(REMOVE_KEY, 'UninstallString') is None, 'Stale uninstall registration')
    for rel in ('Qrip.exe', 'resources/app.asar', 'Uninstall Qrip.exe'):
        require(not (folder / rel).exists(), 'Application file left behind: ' + rel)


def main():
    require(sys.platform == 'win32' and os.environ.get('GITHUB_ACTIONS') == 'true' and
            os.environ.get('QRIP_TEST_RUNNER') == 'github-hosted',
            'Only a disposable GitHub-hosted Windows runner may run this test')
    installers = list(Path('release/formal').resolve().glob('*.exe'))
    require(len(installers) == 1, 'Expected one formal NSIS installer')
    setup = installers[0]
    default = Path(os.environ['LOCALAPPDATA']) / 'Programs/Qrip'
    profile = Path(os.environ['APPDATA']) / 'Qrip'
    require(not default.exists(), 'Refusing to touch an existing installation folder')
    require(not profile.exists(), 'Refusing to touch an existing profile')
    require(registry(APP_KEY, 'InstallLocation') is None and
            registry(REMOVE_KEY, 'UninstallString') is None, 'Existing installation in registry')

    with TemporaryDirectory(dir=os.environ['RUNNER_TEMP'], prefix='qrip-setup-') as base:
        scratch = Path(base)
        occupied = scratch / 'Downloads'
        occupied.mkdir()
        existing = occupied / 'existing.flac'
        existing.write_bytes(b'do-not-overwrite')
        invoke(setup, f'/D={occupied}', expected=2)
        require(existing.read_bytes() == b'do-not-overwrite' and list(occupied.iterdir()) == [existing],
                'Rejected install changed an unrelated file')
        require(registry(APP_KEY, 'InstallLocation') is None, 'Rejected install created a registration')

        invoke(setup, '')
        check_install(default)
        # An open Windows handle without FILE_SHARE_DELETE must leave the
        # uninstaller registered, so closing the handle and retrying works.
        retry = scratch / 'retry-uninstall.exe'
        shutil.copy2(default / 'Uninstall Qrip.exe', retry)
        with (default / 'resources/app.asar').open('rb'):
            invoke(retry, f'/currentuser _?={default}', expected=2)
        require((default / 'Uninstall Qrip.exe').is_file() and
                registry(REMOVE_KEY, 'UninstallString') and
                Path(registry(APP_KEY, 'InstallLocation') or '') == default,
                'Failed removal lost the uninstall entry')
        uninstall(default, scratch)

        # Run a real one-click -> assisted upgrade only during an explicit
        # validation build. Tag builds must not depend on a previous release.
        if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch':
            import urllib.request
            legacy = scratch / 'legacy.exe'
            url = 'https://github.com/zyw0815/Qrip/releases/download/v1.3.4/Qrip.Setup.1.3.4.exe'
            with urllib.request.urlopen(url, timeout=90) as response, legacy.open('xb') as out:
                require(response.geturl().startswith('https://'), 'Insecure legacy artifact redirect')
                shutil.copyfileobj(response, out)
            with legacy.open('rb') as data:
                require(hashlib.file_digest(data, 'sha256').hexdigest() ==
                        '9f936552c17386b34bacf691b69b0c5e017ad2a3765316d1ff377160bc5fd236',
                        'Unexpected legacy installer')
            invoke(legacy, '')
            require(Path(registry(APP_KEY, 'InstallLocation') or '') == default, 'Legacy location changed')
            marker = default / 'do-not-delete.flac'
            marker.write_bytes(b'preserve-me')
            invoke(setup, '--updated', expected=2)
            require(marker.read_bytes() == b'preserve-me', 'Legacy upgrade lost unrelated files')
            marker.unlink()
            # A known legacy directory must still reject unexpected children.
            nested = default / 'resources/backend/qrip-server/_internal/attrs-26.1.0.dist-info/licenses/extra.flac'
            nested.write_bytes(b'preserve-me')
            invoke(setup, '--updated', expected=2)
            require(nested.read_bytes() == b'preserve-me', 'Legacy upgrade lost a nested user file')
            nested.unlink()
            invoke(setup, '--updated')
            check_install(default)
            uninstall(default, scratch)
            print('Windows setup: legacy 1.3.4 mixed folder guarded, clean upgrade passed.')

        custom = scratch / '中文 音乐工具' / '播放器'
        invoke(setup, f'/D={custom}')
        check_install(custom)
        items = [custom / 'personal.flac', custom / 'resources/歌词.lrc',
                 profile / 'settings.toml', profile / 'apple-runtime/test-marker']
        for item in items:
            item.parent.mkdir(exist_ok=True, parents=True)
            item.write_bytes(b'preserve-me')
        # Exercise the actual updater's backup / NSIS / rollback path on the
        # same disposable custom installation, never a user's registered app.
        subprocess.run(['go', 'test', '-count=1', '-run', '^TestWindowsInstalledUpdate$', '-v', '.'],
                       cwd=Path(__file__).resolve().parents[1] / 'updater',
                       env={**os.environ, 'QRIP_TEST_INSTALL_ROOT': str(custom), 'QRIP_TEST_INSTALLER': str(setup.resolve())},
                       check=True, timeout=360)
        check_install(custom)
        require(all(item.read_bytes() == b'preserve-me' for item in items), 'Rollback lost user files')
        invoke(setup, '--updated')
        check_install(custom)
        require(not (default / 'Qrip.exe').exists(), 'Update moved the application')
        require(all(item.read_bytes() == b'preserve-me' for item in items), 'Update lost user files')
        uninstall(custom, scratch)
        require(all(item.read_bytes() == b'preserve-me' for item in items), 'Uninstall lost user files')
        for item in items[-2:]:
            item.unlink()
        (profile / 'apple-runtime').rmdir()
        profile.rmdir()
        print('Windows setup: default/custom install, conflict refusal, upgrade and removal passed.')


if __name__ == '__main__':
    main()
