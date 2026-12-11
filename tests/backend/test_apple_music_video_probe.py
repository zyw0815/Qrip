"""Offline checks for the opt-in MV experiment, not Apple account validation."""

import asyncio
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = spec_from_file_location('apple_music_video_probe', ROOT / 'experiments/apple_music_video_probe.py')
probe = module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class MusicVideoProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory(prefix='qrip-mv-unit-')
        cls.root = Path(cls.temporary.name)
        cls.video = cls.root / 'video.fmp4'
        cls.audio = cls.root / 'audio.fmp4'
        for output, inputs, options in [
            (cls.video, ['-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10:duration=2'], ['-c:v', 'libx264', '-an']),
            (cls.audio, ['-f', 'lavfi', '-i', 'sine=frequency=440:duration=2'], ['-c:a', 'aac', '-vn']),
        ]:
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *inputs, *options,
                '-movflags', '+empty_moov+default_base_moof+skip_trailer', '-frag_duration',
                '500000', '-f', 'mp4', str(output)], capture_output=True, check=True)
        from gamdl.download import Tags
        from gamdl.muxer import Muxer
        cls.merged = cls.root / 'merged.mp4'
        muxer = Muxer()
        muxer.mux_file(video=cls.video, audio=cls.audio, destination=cls.merged, container='mp4')
        muxer.tag(cls.merged, tags=Tags(title='Offline MV', artist='Fixture', media_type=6))

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_catalog_mv_url(self):
        for url in ('https://music.apple.com/cn/music-video/1726905177',
                    'https://music.apple.com/us/music-video/example/1726905177?l=en'):
            self.assertEqual(probe.video_id(url), '1726905177')

    def test_song_album_and_library_are_rejected(self):
        for url in ('https://music.apple.com/cn/song/123', 'https://music.apple.com/cn/album/123',
                    'https://music.apple.com/library/music-videos/i.abc'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                probe.video_id(url)

    def test_lookalike_and_insecure_hosts_are_rejected(self):
        for url in ('https://music.apple.com.example.com/cn/music-video/123',
                    'http://music.apple.com/cn/music-video/123',
                    'https://music.apple.com@evil.test/cn/music-video/123'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                probe.video_id(url)

    def test_native_av_mux_tag_and_full_decode(self):
        result = probe.inspect_video(self.merged, expected_ms=2000)
        self.assertEqual(result['full_decode'], 'passed')
        self.assertEqual(len(result['sha256']), 64)
        self.assertEqual({s['codec_type'] for s in result['streams']}, {'video', 'audio'})
        from mutagen.mp4 import MP4
        self.assertEqual(MP4(self.merged)['\xa9nam'], ['Offline MV'])

    def test_audio_only_cannot_pass_as_mv(self):
        with self.assertRaises(ValueError):
            probe.inspect_video(self.audio)

    def test_video_without_sound_is_rejected(self):
        with self.assertRaises(ValueError):
            probe.inspect_video(self.video)

    def test_short_preview_is_not_full_download(self):
        with self.assertRaises(ValueError):
            probe.inspect_video(self.merged, expected_ms=300000)

    def test_damaged_output_is_rejected(self):
        broken = self.root / 'broken.mp4'
        broken.write_bytes(self.merged.read_bytes()[:40])
        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
            probe.inspect_video(broken)

    def test_attached_cover_is_not_a_video_track(self):
        from json import dumps
        payload = {'streams': [{'codec_type': 'video', 'width': 10, 'height': 10,
            'disposition': {'attached_pic': 1}}, {'codec_type': 'audio'}],
            'format': {'duration': '2'}}
        with patch.object(probe.subprocess, 'run', return_value=SimpleNamespace(stdout=dumps(payload))):
            with self.assertRaises(ValueError):
                probe.inspect_video(self.merged)

    def test_errors_never_include_signed_url_or_token(self):
        error = OSError('HTTP 403 https://cdn.example.test/media?token=SECRET&signature=PRIVATE')
        from json import dumps
        text = dumps(probe.failure_details(error))
        self.assertNotIn('SECRET', text)
        self.assertNotIn('PRIVATE', text)
        self.assertNotIn('cdn.example', text)
        self.assertIn('403', text)
        mismatch = OSError('Decryption key ID does not match the encrypted media')
        self.assertEqual(probe.failure_details(mismatch)['category'], 'content_key_id_mismatch')
        self.assertNotIn('PRIVATE', str(probe.failure_details(OSError('PRIVATE'))))

    def test_stream_summary_never_includes_drm_payload(self):
        class Source:
            codec, origin, bitrate = 'h264', 'itunes-hls', 100000
            async def get_drm_info(self):
                return SimpleNamespace(encryption_method='SAMPLE-AES', widevine_pssh='SECRET',
                    fairplay_streaming='skd://PRIVATE')
            async def get_segments(self):
                return [SimpleNamespace(duration=2), SimpleNamespace(duration=None)]
        result = asyncio.run(probe.stream_summary(Source()))
        self.assertEqual(result['duration'], 2)
        self.assertTrue(result['encrypted'])
        self.assertNotIn('SECRET', str(result))
        self.assertNotIn('PRIVATE', str(result))


if __name__ == '__main__':
    unittest.main()
