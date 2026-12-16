"""Filename-only numbering; preserve tags, explicit formats and path safety (#150)."""
import asyncio
import copy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from apple_provider import output_path
from apple_output import path_units
from config_api import ui_to_native
from streamrip.metadata.tagger import Container, tag_file
from test_metadata import metadata


class TrackNumberFilenameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.attrs = {'name': 'Song', 'albumName': 'Album', 'artistName': 'Artist',
            'trackNumber': 1, 'discNumber': 2, 'releaseDate': '2026-01-01'}

    def qobuz(self, number, template='{track} - {title}'):
        track = metadata(); track.tracknumber = number
        return track.format_track_path(ui_to_native(template, 'file'))

    def apple(self, number, template='{track} - {title}', **kwargs):
        return output_path(self.root, {**self.attrs, 'trackNumber': number},
            {'folder_format': '{album}', 'track_format': template}, '.m4a', **kwargs)

    def test_both_providers_default_single_digits_to_two_places(self):
        for number in range(1, 10):
            with self.subTest(number=number):
                self.assertTrue(self.qobuz(number).startswith(f'{number:02d} - '))
                for field in ('track', 'tracknumber'):
                    self.assertEqual(self.apple(number, '{'+field+'} - {title}').name, f'{number:02d} - Song.m4a')

    def test_empty_format_and_unknown_track_zero_do_not_invent_a_number(self):
        self.assertEqual(self.apple(0, '{track:} - {title}').name, '00 - Song.m4a')
        self.assertTrue(self.qobuz(0, '{track:} - {title}').startswith('00 - '))
        self.assertEqual(self.apple('9').name, '09 - Song.m4a')

    def test_tens_and_larger_numbers_are_not_truncated(self):
        for number in (10, 11, 20, 99, 100, 999, 10000):
            with self.subTest(number=number):
                self.assertTrue(self.qobuz(number).startswith(str(number)+' - '))
                self.assertEqual(self.apple(number).name, f'{number} - Song.m4a')

    def test_explicit_numeric_formats_are_preserved(self):
        for spec in ('01d', '1d', '02d', '03d', '04d', '4d'):
            with self.subTest(spec=spec):
                template = '{title} - {track:'+spec+'}'
                self.assertTrue(self.qobuz(1, template).endswith(' - '+format(1, spec)))
                # Apple filename sanitation trims only final spaces, not internal padding.
                self.assertEqual(self.apple(1, template).name, 'Song - '+format(1, spec)+'.m4a')

    def test_repeated_and_trailing_numbers_share_the_same_default(self):
        template = '{track} - {title} - {tracknumber}'
        self.assertEqual(self.apple(2, template).name, '02 - Song - 02.m4a')
        self.assertEqual(self.qobuz(2, template), '02 - Cornfield Chase - 02')

    def test_escaped_braces_and_trackless_templates_are_not_rewritten(self):
        self.assertEqual(self.apple(1, '{{track}} - {title}').name, '{track} - Song.m4a')
        self.assertEqual(self.qobuz(1, '{{tracknumber}} - {title}'), '{tracknumber} - Cornfield Chase')
        self.assertEqual(self.apple(1, '{artist} - {title}').name, 'Artist - Song.m4a')

    def test_metadata_numbers_and_disc_layout_remain_unchanged(self):
        track = metadata(); track.tracknumber = 1; track.discnumber = 2
        before = dict(Container.FLAC.get_tag_pairs(track))
        self.assertEqual(track.format_track_path('{discnumber}-{tracknumber}'), '2-01')
        self.assertIs(type(track.tracknumber), int)
        self.assertEqual(dict(Container.FLAC.get_tag_pairs(track)), before)
        attrs = copy.deepcopy(self.attrs)
        path = self.apple(1, '{track}', disc_number=2)
        self.assertEqual(path.relative_to(self.root).as_posix(), 'Album/CD2/01.m4a')
        self.assertEqual(self.attrs, attrs)

    def test_explicit_three_digit_template_handles_hundred_track_collections(self):
        template = '{track:03d} - {title}'
        expected = [self.apple(n, template).name for n in range(1, 121)]
        self.assertEqual(sorted(expected), expected)
        self.assertEqual(self.apple(1, template).name, '001 - Song.m4a')
        self.assertEqual(self.apple(100, template).name, '100 - Song.m4a')

    def test_file_manager_lexical_order_matches_tracks_one_to_twenty(self):
        expected = [self.apple(n).name for n in range(1, 21)]
        self.assertEqual(sorted(expected), expected)
        expected = [self.qobuz(n) for n in range(1, 21)]
        self.assertEqual(sorted(expected), expected)

    def test_windows_long_path_preserves_padded_number_and_quality(self):
        with patch.object(sys, 'platform', 'win32'):
            path = output_path(self.root, {**self.attrs, 'name': 'Long title ' * 80},
                {'folder_format': '{album}', 'track_format': '{title} - {track} [{bit_depth}bit-{sampling_rate}kHz]'},
                '.m4a', {'bit_depth': 24, 'sample_rate': 192000}, disc_number=2)
        self.assertTrue(path.name.endswith(' - 01 [24bit-192kHz].m4a'), path)
        self.assertLessEqual(path_units(path), 224)

    def test_writing_new_files_does_not_rename_existing_unpadded_files(self):
        old = self.root / 'Album' / '1 - Song.m4a'; old.parent.mkdir(); old.write_bytes(b'old-user-file')
        new = self.apple(1)
        self.assertNotEqual(old, new)
        self.assertEqual(old.read_bytes(), b'old-user-file')


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required for real container fixtures')
class TrackNumberContainerTests(unittest.TestCase):
    def test_qobuz_padded_filenames_keep_native_track_tags_in_all_containers(self):
        track = metadata(); track.tracknumber = 1
        with tempfile.TemporaryDirectory() as tmp:
            for extension, codec in (('flac', 'flac'), ('mp3', 'libmp3lame'), ('m4a', 'alac')):
                with self.subTest(container=extension):
                    filename = track.format_track_path('{tracknumber} - {title}') + '.' + extension
                    self.assertTrue(filename.startswith('01 - '))
                    path = Path(tmp) / filename
                    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=0.15', '-c:a', codec, str(path)], check=True)
                    asyncio.run(tag_file(str(path), track, None, source='qobuz'))
                    if extension == 'flac': self.assertEqual(FLAC(path)['tracknumber'], ['01'])
                    elif extension == 'mp3': self.assertEqual(str(ID3(path)['TRCK']).split('/')[0], '1')
                    else: self.assertEqual(MP4(path)['trkn'][0][0], 1)
                    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-f', 'null', '-'], check=True)

    def test_apple_alac_aac_and_flac_keep_numeric_tags_and_decodable_audio(self):
        from gamdl.download import Tags
        from gamdl.muxer import Muxer
        from apple_provider import _flac_tags
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            attrs = {'name': 'Song', 'albumName': 'Album', 'artistName': 'Artist', 'trackNumber': 1, 'discNumber': 2}
            tags = Tags(title='Song', artist='Artist', album='Album', track_number=1,
                track_total=12, disc_number=2, disc_total=2)
            for extension, codec in (('.m4a', 'alac'), ('.m4a', 'aac'), ('.flac', 'flac')):
                with self.subTest(codec=codec):
                    path = output_path(root, attrs,
                        {'folder_format': '{album}', 'track_format': '{track} - {title}'}, extension)
                    self.assertEqual(path.name, '01 - Song'+extension)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    subprocess.run(['ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=0.15', '-c:a', codec, str(path)], check=True)
                    if extension == '.flac':
                        _flac_tags(path, tags, None)
                        self.assertEqual(FLAC(path)['tracknumber'], ['1'])
                        self.assertEqual(FLAC(path)['discnumber'], ['2'])
                    else:
                        Muxer().tag(path, tags=tags)
                        self.assertEqual(MP4(path)['trkn'], [(1, 12)])
                        self.assertEqual(MP4(path)['disk'], [(2, 2)])
                    self.assertIs(type(tags.track_number), int)
                    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-f', 'null', '-'], check=True)
