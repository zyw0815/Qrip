"""Packaging checks: installed recovery must not need a terminal or PATH."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('qrip_build_backend', ROOT / 'scripts/build-backend.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class AudioToolPackagingTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
