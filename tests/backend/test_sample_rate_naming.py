"""Trim integer sample-rate suffixes in paths without rounding metadata (#146)."""
import tempfile
from pathlib import Path
import unittest

from apple_provider import output_path
from test_metadata import metadata

RATES = ((44.1, '44.1'), (48.0, '48'), (88.2, '88.2'), (96.0, '96'),
         (176.4, '176.4'), (192.0, '192'), (48, '48'), (192, '192'))


class SampleRateNamingTests(unittest.TestCase):
    def test_qobuz_folder_and_filename_trim_only_integer_fraction(self):
        for rate, expected in RATES:
            with self.subTest(rate=rate):
                track = metadata(); track.info.sampling_rate = rate; track.album.info.sampling_rate = rate
                self.assertEqual(track.album.format_folder_path('[24 - {sampling_rate}]'), '[24 - '+expected+']')
                self.assertEqual(track.format_track_path('{sampling_rate}kHz-{sampling_rate}'), expected+'kHz-'+expected)
                self.assertEqual(track.info.sampling_rate, rate)
                self.assertEqual(track.album.info.sampling_rate, rate)
                self.assertIs(type(track.info.sampling_rate), type(rate))
                self.assertIs(type(track.album.info.sampling_rate), type(rate))

    def test_apple_folder_and_filename_use_the_same_compact_sample_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rate, expected in RATES:
                with self.subTest(rate=rate):
                    actual = {'sample_rate': round(rate * 1000), 'bit_depth': 24, 'codec': 'alac'}
                    path = output_path(Path(tmp), {'name': 'Song', 'albumName': 'Album', 'trackNumber': 1},
                        {'folder_format': '[{bit_depth} - {sampling_rate}]', 'track_format': '{tracknumber:02d}-{sampling_rate}'},
                        '.m4a', actual, disc_number=2)
                    self.assertEqual(path.relative_to(tmp).as_posix(), '[24 - '+expected+']/CD2/01-'+expected+'.m4a')
                    self.assertEqual(actual['sample_rate'], round(rate * 1000))

    def test_fractional_sample_rate_is_not_rounded_or_truncated(self):
        track = metadata(); track.info.sampling_rate = 44.123456789; track.album.info.sampling_rate = 44.123456789
        self.assertEqual(track.format_track_path('{sampling_rate}'), '44.123456789')
        self.assertEqual(track.album.format_folder_path('{sampling_rate}'), '44.123456789')

    def test_missing_and_zero_sample_rate_still_use_unknown(self):
        for rate in (None, 0, 0.0):
            track = metadata(); track.info.sampling_rate = rate; track.album.info.sampling_rate = rate
            self.assertEqual(track.format_track_path('{sampling_rate}'), 'Unknown')
            self.assertEqual(track.album.format_folder_path('{sampling_rate}'), 'Unknown')
            with tempfile.TemporaryDirectory() as tmp:
                path = output_path(Path(tmp), {'name': 'Song'}, {'folder_format': '{sampling_rate}', 'track_format': '{sampling_rate}'},
                    '.m4a', {'sample_rate': rate})
                self.assertEqual(path.relative_to(tmp).as_posix(), 'Unknown/Unknown.m4a')

    def test_file_creation_preserves_old_paths_and_uses_compact_new_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); old = root/'[24 - 48.0]'; old.mkdir(); marker = old/'existing.keep'; marker.write_bytes(b'existing')
            track = metadata(); track.info.sampling_rate = 48.0; track.album.info.sampling_rate = 48.0
            qobuz = root/track.album.format_folder_path('Qobuz/[24 - {sampling_rate}]')/(track.format_track_path('{sampling_rate}')+'.flac')
            apple = output_path(root, {'name': 'Song'}, {'folder_format': 'Apple/[24 - {sampling_rate}]', 'track_format': '{sampling_rate}'},
                '.m4a', {'sample_rate': 48000, 'bit_depth': 24})
            for path in (qobuz, apple):
                path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'path-only fixture')
                self.assertIn('[24 - 48]', path.parts)
                self.assertNotIn('48.0', path.as_posix())
            self.assertEqual(marker.read_bytes(), b'existing')
