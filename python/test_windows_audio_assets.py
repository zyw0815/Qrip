"""A green CI host must not hide nonportable audio-tool shims."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

import windows_audio_assets as audio


class WindowsAudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        data = bytearray(128)
        data[:2] = b'MZ'; data[60:64] = (64).to_bytes(4, 'little')
        data[64:70] = b'PE\x00\x00\x64\x86'
        self.data = bytes(data)
        (self.root / 'ffmpeg.exe').write_bytes(self.data)
        self.pins = {'version': 'fixture', 'files': {'ffmpeg.exe': hashlib.sha256(self.data).hexdigest()}}
        self.enterContext(patch.object(audio, 'PINS', self.pins))

    def test_changed_hash_missing_file_and_extra_file_fail(self):
        (self.root / 'account.session').write_bytes(b'synthetic')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            audio.validate_audio(self.root, probe=False)
        (self.root / 'account.session').unlink()
        (self.root / 'ffmpeg.exe').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            audio.validate_audio(self.root, probe=False)
        (self.root / 'ffmpeg.exe').unlink()
        with self.assertRaisesRegex(ValueError, 'inventory'):
            audio.validate_audio(self.root, probe=False)

    def test_x86_shim_is_rejected_even_with_an_updated_checksum(self):
        data = bytearray(self.data); data[68:70] = b'\x4c\x01'
        (self.root / 'ffmpeg.exe').write_bytes(data)
        self.pins['files']['ffmpeg.exe'] = hashlib.sha256(data).hexdigest()
        with self.assertRaisesRegex(ValueError, 'real x64 PE'):
            audio.validate_audio(self.root, probe=False)

    def test_nonportable_startup_blocks_package(self):
        failed = subprocess.CompletedProcess([], 1, stdout='Cannot find Chocolatey target', stderr='')
        with patch.object(audio.subprocess, 'run', return_value=failed) as run:
            with self.assertRaisesRegex(ValueError, 'Standalone Windows audio probe failed'):
                audio.validate_audio(self.root)
            self.assertNotIn('chocolatey', run.call_args.kwargs['env']['PATH'].lower())

    def test_failed_archive_stage_preserves_the_prior_output(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/fetch-windows-audio-tools.py'
        spec = importlib.util.spec_from_file_location('audio_stage_test', script)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        archive = self.root / 'input.zip'
        with zipfile.ZipFile(archive, 'w') as output:
            output.writestr('build/bin/ffmpeg.exe', b'corrupt binary')
        destination = self.root / 'existing'
        destination.mkdir(); (destination / 'keep').write_bytes(b'prior stage')
        with patch.object(module, 'PINS', {'files': {'ffmpeg.exe': '0' * 64}, 'members': {'build/bin/ffmpeg.exe': 'ffmpeg.exe'}}):
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                module.stage(archive, destination)
        self.assertEqual((destination / 'keep').read_bytes(), b'prior stage')

    def test_atomic_stage_does_not_move_a_just_executed_binary_directory(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/fetch-windows-audio-tools.py'
        spec = importlib.util.spec_from_file_location('audio_promotion_test', script)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        notice = (script.parent / 'runtime-notices/WINDOWS_AUDIO_SOURCE.txt').read_bytes()
        self.pins['files']['SOURCE_NOTICE.txt'] = hashlib.sha256(notice).hexdigest()
        archive = self.root / 'input.zip'
        with zipfile.ZipFile(archive, 'w') as output:
            output.writestr('build/bin/ffmpeg.exe', self.data)
        pins = {'files': self.pins['files'], 'members': {'build/bin/ffmpeg.exe': 'ffmpeg.exe'}}
        with patch.object(module, 'PINS', pins), patch.object(audio.subprocess, 'run', side_effect=AssertionError('executed before promotion')):
            destination = module.stage(archive, self.root / 'promoted')
        self.assertEqual((destination / 'ffmpeg.exe').read_bytes(), self.data)
