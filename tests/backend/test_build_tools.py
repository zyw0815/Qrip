"""Packaging checks: installed recovery must not need a terminal or PATH."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('qrip_build_backend', ROOT / 'scripts/build-backend.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class AudioToolPackagingTests(unittest.TestCase):
    def setUp(self):
        # Preserve the existing Mac/PATH contract on every host. The stricter
        # Windows physical-binary contract is exercised separately below.
        self.enterContext(patch.object(builder, 'IS_WINDOWS', False))

    def test_both_explicit_binaries_are_packaged(self):
        with tempfile.TemporaryDirectory() as folder:
            binaries = {name: Path(folder) / name for name in ('ffmpeg', 'ffprobe')}
            for binary in binaries.values():
                binary.touch()
            env = {'QRIP_' + name.upper(): str(path) for name, path in binaries.items()}
            with patch.dict(os.environ, env), patch.object(builder.subprocess, 'call', return_value=0) as call:
                self.assertEqual(builder.main(), 0)
            command = call.call_args.args[0]
            packaged = [command[index + 1] for index, value in enumerate(command) if value == '--add-binary']
            self.assertEqual(packaged, [str(path.resolve()) + os.pathsep + 'audio-tools' for path in binaries.values()])
            self.assertEqual(call.call_args.kwargs['cwd'], ROOT / 'python')

    def test_portable_audio_licenses_and_source_notice_are_bundled(self):
        with tempfile.TemporaryDirectory() as folder:
            binaries = {name: Path(folder) / name for name in ('ffmpeg', 'ffprobe')}
            for binary in binaries.values():
                binary.touch()
            notices = [Path(folder) / name for name in ('COPYING.LGPLv2.1', 'COPYING.LAME', 'SOURCE_NOTICE.txt')]
            for notice in notices:
                notice.write_text('reviewed component attribution')
            env = {'QRIP_' + name.upper(): str(path) for name, path in binaries.items()}
            with patch.dict(os.environ, env), patch.object(builder.subprocess, 'call', return_value=0) as call:
                self.assertEqual(builder.main(), 0)
            command = call.call_args.args[0]
            data = [command[index + 1] for index, value in enumerate(command) if value == '--add-data']
            for notice in notices:
                self.assertEqual(data.count(str(notice.resolve()) + os.pathsep + 'audio-tools'), 1)

    def test_missing_probe_fails_before_pyinstaller(self):
        with patch.dict(os.environ, {'QRIP_FFMPEG': __file__, 'QRIP_FFPROBE': ''}), \
             patch.object(builder.shutil, 'which', return_value=None), \
             patch.object(builder.subprocess, 'call') as call:
            with self.assertRaisesRegex(SystemExit, 'QRIP_FFPROBE'):
                builder.main()
            call.assert_not_called()

    def test_missing_ffmpeg_fails_before_pyinstaller(self):
        with patch.dict(os.environ, {'QRIP_FFMPEG': '', 'QRIP_FFPROBE': __file__}), \
             patch.object(builder.shutil, 'which', return_value=None), \
             patch.object(builder.subprocess, 'call') as call:
            with self.assertRaisesRegex(SystemExit, 'QRIP_FFMPEG'):
                builder.main()
            call.assert_not_called()

    def test_system_binaries_and_build_exit_status_are_preserved(self):
        with patch.dict(os.environ, {'QRIP_FFMPEG': '', 'QRIP_FFPROBE': ''}), \
             patch.object(builder.shutil, 'which', return_value=__file__) as which, \
             patch.object(builder.subprocess, 'call', return_value=12):
            self.assertEqual(builder.main(), 12)
            self.assertEqual([args.args[0] for args in which.call_args_list], ['ffmpeg', 'ffprobe'])


class WindowsAudioBuildTests(unittest.TestCase):
    def test_invalid_windows_tools_block_pyinstaller(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ('ffmpeg.exe', 'ffprobe.exe'):
                (root / name).write_bytes(b'synthetic shim')
            env = {'QRIP_FFMPEG': str(root / 'ffmpeg.exe'), 'QRIP_FFPROBE': str(root / 'ffprobe.exe')}
            with patch.dict(os.environ, env), patch.object(builder, 'IS_WINDOWS', True), \
                 patch('windows_audio_assets.validate_audio', side_effect=ValueError('invalid audio')) as verify, \
                 patch.object(builder.subprocess, 'call') as build:
                with self.assertRaisesRegex(ValueError, 'invalid audio'):
                    builder.main()
                verify.assert_called_once_with(root)
                build.assert_not_called()

    def test_windows_tools_and_all_distribution_notices_are_bundled(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ('ffmpeg.exe', 'ffprobe.exe', 'LICENSE.txt', 'README.txt', 'SOURCE_NOTICE.txt'):
                (root / name).touch()
            env = {'QRIP_FFMPEG': str(root / 'ffmpeg.exe'), 'QRIP_FFPROBE': str(root / 'ffprobe.exe')}
            with patch.dict(os.environ, env), patch.object(builder, 'IS_WINDOWS', True), \
                 patch('windows_audio_assets.validate_audio'), patch.object(builder.subprocess, 'call', return_value=0) as build:
                self.assertEqual(builder.main(), 0)
            command = build.call_args.args[0]
            data = [command[index + 1] for index, value in enumerate(command) if value == '--add-data']
            for name in ('LICENSE.txt', 'README.txt', 'SOURCE_NOTICE.txt'):
                self.assertEqual(data.count(str(root / name) + os.pathsep + 'audio-tools'), 1)


if __name__ == '__main__':
    unittest.main()


class BackendTestEntrypointTests(unittest.TestCase):
    def setUp(self):
        import sys
        spec = importlib.util.spec_from_file_location('qrip_test_backend_runner', ROOT / 'scripts/test-backend.py')
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)
        self.enterContext(patch.object(sys, 'path', list(sys.path)))
        self.enterContext(patch.dict(os.environ))

    def test_empty_discovery_is_an_error_not_a_green_zero_test_run(self):
        with patch.object(self.runner.unittest.defaultTestLoader, 'discover', return_value=unittest.TestSuite()):
            with self.assertRaisesRegex(SystemExit, 'No backend tests discovered'):
                self.runner.main()

    def test_discovery_and_child_import_paths_use_repository_locations(self):
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        os.environ['PYTHONPATH'] = '/existing-path'
        with patch.object(self.runner.unittest.defaultTestLoader, 'discover', return_value=suite) as discover, \
             patch.object(self.runner.unittest, 'TextTestRunner') as factory:
            factory.return_value.run.return_value.wasSuccessful.return_value = True
            self.assertEqual(self.runner.main(), 0)
        discover.assert_called_once_with(str(ROOT / 'tests/backend'), pattern='test_*.py')
        self.assertEqual(os.environ['PYTHONPATH'].split(os.pathsep)[:2], [str(ROOT / 'python'), str(ROOT)])
        self.assertEqual(os.environ['PYTHONPATH'].split(os.pathsep)[-1], '/existing-path')

    def test_a_failed_test_run_returns_a_nonzero_exit(self):
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        with patch.object(self.runner.unittest.defaultTestLoader, 'discover', return_value=suite), \
             patch.object(self.runner.unittest, 'TextTestRunner') as factory:
            factory.return_value.run.return_value.wasSuccessful.return_value = False
            self.assertEqual(self.runner.main(), 1)
