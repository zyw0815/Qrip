"""Long Windows names must preserve template fields, not just fit (#148)."""
from pathlib import Path, PureWindowsPath
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import apple_provider as a
from apple_music import AppleMusicError
from apple_output import output_candidate, path_units


FOLDER = '{artist} - {title} ({year}) [{bit_depth}bit-{sampling_rate}kHz]'
CLASSICAL = ("Vivaldi: The Four Seasons; L'estro armonico - Bach: Brandenburg "
             "Concertos Nos. 3 & 5 & Suites - " + 'Long Classical Edition ' * 8)


class TemplateFieldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.platform = patch.object(sys, 'platform', 'win32')
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def path(self, *, artist='Berlin Philharmonic & Herbert von Karajan', album=CLASSICAL,
             title='Concerto ' + 'L' * 200, folder=FOLDER, track='{tracknumber:02d} - {title}',
             rate=192000, bits=24, disc=10, extension='.m4a', root=None):
        return a.output_path(root or self.root,
            {'artistName': artist, 'albumName': album, 'name': title,
             'releaseDate': '2026-10-01', 'trackNumber': 12, 'discNumber': disc},
            {'folder_format': folder, 'track_format': track}, extension,
            {'sample_rate': rate, 'bit_depth': bits}, disc_number=disc)

    def test_reported_classical_album_keeps_year_and_quality_suffix(self):
        path = self.path()
        self.assertTrue(path.parent.parent.name.endswith('(2026) [24bit-192kHz]'), path)
        self.assertIn('Berlin', path.parent.parent.name)
        self.assertIn('Vivaldi', path.parent.parent.name)
        self.assertEqual(path.parent.name, 'CD10')
        self.assertLessEqual(path_units(path), 224)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture')
        self.assertEqual(path.read_bytes(), b'fixture')

    def test_track_number_and_quality_after_long_title_are_preserved(self):
        path = self.path(track='{title} - {tracknumber:02d} [CD{discnumber}] [{bit_depth}bit-{sampling_rate}kHz]')
        self.assertTrue(path.name.endswith('- 12 [CD10] [24bit-192kHz].m4a'), path)

    def test_reordered_and_repeated_fields_keep_literals_and_values(self):
        path = self.path(folder='[{bit_depth}bit-{sampling_rate}kHz] {artist} ({year}) - {album} [{year}] {container}')
        folder = path.parent.parent.name
        self.assertTrue(folder.startswith('[24bit-192kHz] '), folder)
        self.assertIn(' (2026) - ', folder)
        self.assertTrue(folder.endswith('[2026] m4a'), folder)

    def test_parent_remains_stable_across_tracks_discs_and_extensions(self):
        paths = [self.path(title=title, disc=disc, extension=ext)
                 for title in ('Short', '曲🎵' * 300)
                 for disc in (1, 10, 10000) for ext in ('.m4a', '.flac')]
        self.assertEqual(len({p.parent.parent for p in paths}), 1)
        self.assertTrue(all(p.parent.parent.name.endswith('(2026) [24bit-192kHz]') for p in paths))
        self.assertTrue(all(path_units(p) <= 224 for p in paths))

    def test_chinese_and_astral_names_keep_quality_and_valid_unicode(self):
        for rate, label in ((44100, '44.1'), (48000, '48'), (192000, '192')):
            with self.subTest(rate=rate):
                path = self.path(artist='演奏家🎻' * 80, album='古典再版专辑🎹' * 120,
                                 title='協奏曲🎵' * 200, rate=rate)
                self.assertTrue(path.parent.parent.name.endswith(f'(2026) [24bit-{label}kHz]'), path)
                str(path).encode('utf-16-le')
                str(path).encode('utf-8')
                self.assertLessEqual(path_units(path), 224)

    def test_quality_is_retained_when_only_one_name_is_long(self):
        for artist, album in (('A' * 400, 'Album'), ('Artist', 'B' * 400)):
            with self.subTest(artist=artist[:5]):
                path = self.path(artist=artist, album=album)
                folder = path.parent.parent.name
                self.assertIn(' - ', folder)
                self.assertTrue(folder.endswith('(2026) [24bit-192kHz]'), folder)
                self.assertIn('Album' if album == 'Album' else 'Artist', folder)

    def test_short_names_unchanged_and_have_no_hash(self):
        path = self.path(artist='Artist', album='Album', title='Song', disc=1)
        self.assertEqual(path.relative_to(self.root).as_posix(),
                         'Artist - Album (2026) [24bit-192kHz]/CD1/12 - Song.m4a')

    def test_distinct_hidden_title_endings_keep_distinct_stable_hashes(self):
        first = self.path(album=CLASSICAL + 'one')
        second = self.path(album=CLASSICAL + 'two')
        self.assertNotEqual(first.parent.parent, second.parent.parent)
        self.assertEqual(first, self.path(album=CLASSICAL + 'one'))
        self.assertRegex(first.parent.parent.name, r'~[0-9a-f]{10} \(2026\) \[24bit-192kHz\]$')
        self.assertEqual(first.parent.parent.name.count('~'), 1)

    def test_more_than_one_folder_level_reserves_later_protected_fields(self):
        path = self.path(artist='A' * 400,
                         folder='{artist}/{album} ({year}) [{bit_depth}bit-{sampling_rate}kHz]')
        self.assertTrue(path.parent.parent.name.endswith('(2026) [24bit-192kHz]'), path)
        self.assertLessEqual(path_units(path), 224)

    def test_structured_component_handles_both_limits_without_a_second_hash(self):
        component = a._component(FOLDER, {'artist': 'A' * 400, 'title': CLASSICAL,
            'year': '2026', 'bit_depth': 24, 'sampling_rate': '192'})
        path = output_candidate(PureWindowsPath('D:/Qrip'), [component], 'Song', '.m4a')
        self.assertTrue(path.parent.name.endswith('(2026) [24bit-192kHz]'), path)
        self.assertEqual(len(re.findall(r'~[0-9a-f]{10}', path.parent.name)), 1)
        self.assertLessEqual(len(path.parent.name.encode('utf-8')), 180)

    def test_protected_only_component_is_not_silently_truncated(self):
        component = a._component('{year} [{bit_depth}bit-{sampling_rate}kHz]',
            {'year': '2026', 'bit_depth': 24, 'sampling_rate': '192'})
        with self.assertRaises(AppleMusicError) as raised:
            output_candidate(PureWindowsPath('D:/') / ('R' * 177), [component], 'S', '.m4a')
        self.assertEqual(raised.exception.code, 'output_path_too_long')

    def test_overlong_fixed_literal_is_explicitly_rejected(self):
        with self.assertRaises(AppleMusicError) as raised:
            self.path(folder='fixed-' * 80 + ' ({year}) [{bit_depth}bit-{sampling_rate}kHz]')
        self.assertEqual(raised.exception.code, 'output_path_too_long')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_literal_only_folder_and_escaped_braces_are_unchanged(self):
        path = self.path(folder='{{edition}} (2026) [24bit-192kHz]', title='Song')
        self.assertEqual(path.parent.parent.name, '{edition} (2026) [24bit-192kHz]')

    def test_metadata_cannot_become_placeholders_or_directory_separators(self):
        path = self.path(artist='../Artist/{year}\\Escape', album='Album:{sampling_rate}?' + 'A' * 300)
        self.assertEqual(len(path.relative_to(self.root).parts), 3)
        self.assertIn('{year}', path.parent.parent.name)
        self.assertNotIn(':', path.parent.parent.name)
        self.assertNotIn('?', path.parent.parent.name)
        self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))

    def test_reserved_and_empty_metadata_still_have_safe_names(self):
        for title in ('CON', 'NUL', 'COM1', '...', '\x00:?*'):
            with self.subTest(title=title):
                path = self.path(title=title, track='{title}', folder='Album')
                self.assertNotIn(path.stem.upper(), {'CON', 'NUL', 'COM1', '.', '..', ''})
                self.assertEqual(path.parent.name, 'CD10')

    def test_playlist_name_is_literal_and_shortened_without_interpreting_braces(self):
        path = a.output_path(self.root, {'name': 'Song'}, {}, '.m4a',
                             playlist_name='Favorites {year} / ' + '曲' * 300)
        self.assertIn('{year}', path.parent.name)
        self.assertEqual(len(path.relative_to(self.root).parts), 2)
        self.assertLessEqual(path_units(path), 224)

    def test_unknown_quality_values_are_kept_as_unknown(self):
        path = self.path(rate=None, bits=None)
        self.assertTrue(path.parent.parent.name.endswith('(2026) [Unknownbit-UnknownkHz]'), path)

    def test_non_windows_retains_existing_naming_behavior(self):
        with patch.object(sys, 'platform', 'darwin'):
            path = self.path(artist='Artist', album='Album', title='Song')
        self.assertEqual(path.parent.parent.name, 'Artist - Album (2026) [24bit-192kHz]')

    def test_artist_parent_is_stable_across_album_lengths_and_quality_fallbacks(self):
        paths = [self.path(artist='Artist ' + 'A' * 400, album=album, rate=rate, bits=bits,
                          folder='{artist}/{album} ({year}) [{bit_depth}bit-{sampling_rate}kHz]')
                 for album in ('Short', CLASSICAL)
                 for rate, bits in ((44100, 16), (192000, 24), (None, None))]
        self.assertEqual(len({p.parent.parent.parent for p in paths}), 1)

    def test_composer_fields_can_shorten_but_identifiers_are_preserved(self):
        component = a._component('{composer} - {albumcomposer} [{id}] ({year})',
            {'composer': '作曲家' * 200, 'albumcomposer': 'Composer' * 100,
             'id': '1234567890', 'year': '2026'})
        path = output_candidate(PureWindowsPath('D:/Qrip'), [component], 'Song', '.flac')
        self.assertTrue(path.parent.name.endswith('[1234567890] (2026)'), path)
        self.assertEqual(path.parent.name.count('~'), 1)

    def test_shortening_small_fields_does_not_force_an_unnecessary_hash(self):
        component = a._component('{artist}-{album}', {'artist': 'aa', 'album': 'bb'})
        path = output_candidate(PureWindowsPath('D:/Qrip'), [component], 'S', '.m4a')
        self.assertEqual(path.parent.name, 'aa-bb')

    def test_fixed_suffix_too_large_for_filename_is_rejected_not_removed(self):
        with self.assertRaises(AppleMusicError) as raised:
            self.path(track='{title} ' + 'fixed-' * 25 + '[{bit_depth}bit-{sampling_rate}kHz]')
        self.assertEqual(raised.exception.code, 'output_path_too_long')

    def test_all_invalid_text_is_safe_and_does_not_erase_structural_fields(self):
        path = self.path(artist='\x00:?*', album='<>|', title='\x00:?*')
        self.assertTrue(path.parent.parent.name.endswith('(2026) [24bit-192kHz]'), path)
        self.assertNotIn('\x00', str(path))

    def test_quality_template_literal_braces_are_not_reparsed(self):
        path = self.path(folder='{title} {{bit_depth}} ({year}) [{bit_depth}bit-{sampling_rate}kHz]')
        self.assertTrue(path.parent.parent.name.endswith('{bit_depth} (2026) [24bit-192kHz]'), path)


if __name__ == '__main__':
    unittest.main()
