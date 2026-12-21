"""Specific catalog genres survive generic parent categories (#149)."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from gamdl.download import Tags
from gamdl.media import SongCodec

from apple_tags import catalog_tags, resolve_tags


ALBUM = {'id': '2', 'type': 'albums', 'attributes': {
    'name': 'Album', 'artistName': 'Artist', 'genreNames': ['Classical', 'Music']}}
RAW = {'id': '1', 'type': 'songs', 'attributes': {
    'name': 'Song', 'artistName': 'Artist', 'albumName': 'Album',
    'albumArtistName': 'Artist', 'genreNames': ['Music']},
    'relationships': {'albums': {'data': [ALBUM]}}}
PLAYBACK = Tags(title='Song', artist='Artist', album='Album', album_artist='Artist',
    title_id=1, genre=('Classical',), track_total=1, copyright='Copyright', compilation=False)


def song(genres, *, album=ALBUM):
    return {**RAW, 'attributes': {**RAW['attributes'], 'genreNames': genres},
        'relationships': {'albums': {'data': [album]}} if album else {}}


class GenreCatalogTests(unittest.TestCase):
    def test_generic_parents_are_removed_in_known_localizations(self):
        for root in ('Music', '音乐', '音樂', 'ミュージック', '음악', 'Musique',
                'Musik', 'Música', 'Musica', 'Музыка', 'Muziek', 'Müzik'):
            with self.subTest(root=root):
                tags = catalog_tags(song([root, 'Classical', root], album=None), '1')
                self.assertEqual(tags.genre, ('Classical',))

    def test_exact_root_matching_preserves_real_genres_containing_music(self):
        values = ['World Music', 'Music of India', 'Música Mexicana', 'Musique concrète',
            'J-Pop', 'Classical', 'Music']
        self.assertEqual(catalog_tags(song(values, album=None), '1').genre, tuple(values[:-1]))

    def test_trim_deduplicate_and_compare_unicode_without_translating(self):
        values = [' Ｍｕｓｉｃ ', ' Classical ', 'CLASSICAL', 'Classical', '古典音乐', '古典音乐']
        self.assertEqual(catalog_tags(song(values, album=None), '1').genre, ('Classical', '古典音乐'))

    def test_album_primary_genre_wins_over_track_subgenre(self):
        album = {**ALBUM, 'attributes': {'genreNames': ['ミュージック', 'クラシック']}}
        raw = song(['管弦楽', 'ミュージック'], album=album)
        self.assertEqual(catalog_tags(raw, '1').genre, ('クラシック',))
        album['attributes'].update(primaryGenreName='J-Pop', genreNames=['Pop', 'Music'])
        self.assertEqual(catalog_tags(raw, '1').genre, ('J-Pop',))
        album['attributes'].update(primaryGenreName='Music', genreNames=['Music'])
        self.assertEqual(catalog_tags(raw, '1').genre, ('管弦楽',))

    def test_absent_invalid_or_generic_song_uses_matching_embedded_album(self):
        for value in (None, '', {}, 1, [], ['Music'], [' ', None, 2], ['x' * 257]):
            with self.subTest(value=value):
                self.assertEqual(catalog_tags(song(value), '1').genre, ('Classical',))

    def test_no_specific_source_does_not_invent_a_genre(self):
        self.assertEqual(catalog_tags(song(['Music'], album=None), '1').genre, ())

    def test_wrong_or_ambiguous_album_identity_is_never_guessed(self):
        for relationships in ({}, {'albums': {'data': [ALBUM, {**ALBUM, 'id': '9'}]}},
                {'albums': {'data': [{**ALBUM, 'type': 'songs'}]}}):
            with self.subTest(relationships=relationships):
                self.assertEqual(catalog_tags({**RAW, 'relationships': relationships}, '1').genre, ())
        with self.assertRaises(ValueError):
            catalog_tags(RAW, '1', album={**ALBUM, 'id': '9'})

    def test_explicit_album_context_is_used_without_a_name_match(self):
        raw = {**song(['Music'], album=None), 'qrip_album_id': '2',
            'qrip_album_attributes': ALBUM['attributes']}
        self.assertEqual(catalog_tags(raw, '1').genre, ('Classical',))

    def test_input_bounds_and_source_objects_are_preserved(self):
        values = [f'Genre {n}' for n in range(20)]
        raw = song(values, album=None)
        self.assertEqual(catalog_tags(raw, '1').genre, tuple(values[:16]))
        self.assertEqual(raw['attributes']['genreNames'], values)


class GenreResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def resolve(self, raw=RAW, *, playback=PLAYBACK, album=ALBUM, error=None, codec=SongCodec.ALAC):
        loader = AsyncMock(return_value=album, side_effect=error)
        with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(return_value=playback)):
            tags, warnings = await resolve_tags(SimpleNamespace(id='1'), raw, codec, object(), album_loader=loader)
        return tags, warnings, loader

    async def test_embedded_album_beats_generic_song_for_alac_and_aac(self):
        for codec in (SongCodec.ALAC, SongCodec.AAC):
            tags, warnings, loader = await self.resolve(codec=codec)
            self.assertEqual(tags.genre, ('Classical',))
            self.assertEqual(warnings, [])
            loader.assert_not_awaited()

    async def test_partial_album_is_completed_even_if_song_has_a_subgenre(self):
        raw = song(['Orchestral', 'Music'], album={'id': '2'})
        tags, warnings, loader = await self.resolve(raw)
        self.assertEqual(tags.genre, ('Classical',))
        self.assertEqual(warnings, [])
        loader.assert_awaited_once_with('2')
        for album in ({'id': '9', 'attributes': ALBUM['attributes']},
                      {'id': '2', 'attributes': {'genreNames': ['Music']}}):
            tags, _, _ = await self.resolve(raw, album=album)
            self.assertEqual(tags.genre, ('Orchestral',))

    async def test_album_sort_matches_final_localized_text_or_playback_fallback(self):
        for title in ('夜の音楽「東京」', '繁體專輯名稱', 'Rock & Roll', None):
            raw = song(['J-Pop'], album=None)
            raw['attributes']['albumName'] = title
            tags, _, _ = await self.resolve(raw, playback=replace(PLAYBACK, album_sort='Alias'))
            self.assertEqual(tags.album_sort, title or PLAYBACK.album)

    async def test_multiple_album_genres_use_matching_store_primary_only_once(self):
        from apple_tags import AlbumGenreLookup
        album = {'id': '6809745612', 'attributes': {'genreNames': ['管弦楽', 'ミュージック', 'クラシック']}}
        raw = song(['管弦楽'], album=album)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get_lookup_result.return_value = {'results': [
            {'wrapperType': 'track', 'collectionId': 6809745612, 'primaryGenreName': 'Track'},
            {'wrapperType': 'collection', 'collectionId': 9, 'primaryGenreName': 'Wrong'},
            {'wrapperType': 'collection', 'collectionId': 6809745612, 'primaryGenreName': 'クラシック'}]}
        lookup = AlbumGenreLookup('jp')
        with patch('gamdl.api.itunes.ItunesApi.create', new=AsyncMock(return_value=client)) as create, \
                patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(return_value=PLAYBACK)):
            results = await asyncio.gather(*(resolve_tags(SimpleNamespace(id='1'), raw, SongCodec.ALAC,
                object(), genre_lookup=lookup) for _ in range(5)))
        for tags, warnings in results:
            self.assertEqual(tags.genre, ('クラシック',))
            self.assertEqual(warnings, [])
        self.assertEqual(create.await_args.kwargs['storefront'], 'jp')
        self.assertTrue(create.await_args.kwargs['search_only'])
        client.get_lookup_result.assert_awaited_once_with('6809745612')

    async def test_primary_lookup_failure_is_optional_and_does_not_swallow_cancel(self):
        from apple_tags import AlbumGenreLookup
        raw = song(['Orchestral'], album={'id': '2', 'attributes': {'genreNames': ['Classical', 'Baroque']}})
        with patch('gamdl.api.itunes.ItunesApi.create', new=AsyncMock(side_effect=TimeoutError)) as create, \
                patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(return_value=PLAYBACK)):
            lookup = AlbumGenreLookup('jp')
            for _ in range(2):
                tags, warnings = await resolve_tags(SimpleNamespace(id='1'), raw, SongCodec.AAC,
                    object(), genre_lookup=lookup)
                self.assertEqual((tags.genre, warnings), (('Classical',), []))
            create.assert_awaited_once()
            create.side_effect = asyncio.CancelledError()
            with self.assertRaises(asyncio.CancelledError):
                await resolve_tags(SimpleNamespace(id='1'), raw, SongCodec.AAC,
                    object(), genre_lookup=AlbumGenreLookup('jp'))

    async def test_generic_or_absent_partial_album_is_loaded_before_playback_fallback(self):
        for attrs in (None, {'name': 'Album'}, {'genreNames': ['Music']}):
            album = {'id': '2', 'type': 'albums'}
            if attrs is not None:
                album['attributes'] = attrs
            tags, warnings, loader = await self.resolve(song(['Music'], album=album),
                playback=replace(PLAYBACK, genre=('Pop',)))
            self.assertEqual(tags.genre, ('Classical',))
            self.assertEqual(warnings, [])
            loader.assert_awaited_once_with('2')

    async def test_playback_fallback_is_also_cleaned(self):
        tags, warnings, loader = await self.resolve(song(['Music'], album=None),
            playback=replace(PLAYBACK, genre=('Music', 'J-Pop', 'j-pop', '音乐')))
        self.assertEqual(tags.genre, ('J-Pop',))
        self.assertEqual(warnings, [])
        loader.assert_not_awaited()

    async def test_partial_genre_refresh_preserves_existing_localized_album_text(self):
        embedded = {**ALBUM, 'attributes': {'name': '曲库专辑', 'artistName': '曲库艺人'}}
        raw = song(['Music'], album=embedded)
        raw['attributes'] = {k: v for k, v in raw['attributes'].items()
            if k not in ('albumName', 'albumArtistName')}
        fetched = {**ALBUM, 'attributes': {'genreNames': ['Classical', 'Music']}}
        tags, warnings, loader = await self.resolve(raw, album=fetched)
        self.assertEqual((tags.album, tags.album_artist, tags.genre),
            ('曲库专辑', '曲库艺人', ('Classical',)))
        self.assertEqual(warnings, [])
        loader.assert_awaited_once_with('2')

    async def test_all_generic_or_empty_sources_leave_genre_unset(self):
        tags, warnings, _ = await self.resolve(song(['Music'], album={'id': '2'}),
            album={**ALBUM, 'attributes': {'genreNames': ['音乐']}},
            playback=replace(PLAYBACK, genre=('Music',)))
        self.assertEqual(tags.genre, ())
        self.assertEqual(warnings, [])

    async def test_failed_or_mismatched_album_lookup_keeps_specific_playback(self):
        for album, error in ((None, None), ({**ALBUM, 'id': '9'}, None),
                (ALBUM, TimeoutError('private response'))):
            tags, warnings, loader = await self.resolve(song(['Music'], album={'id': '2'}),
                album=album, error=error)
            self.assertEqual(tags.genre, ('Classical',))
            self.assertEqual(warnings[0]['code'], 'album_metadata_unavailable')
            self.assertNotIn('private', str(warnings))
            loader.assert_awaited_once_with('2')

    async def test_authentication_and_cancellation_are_not_treated_as_missing_genres(self):
        for status in (401, 403):
            error = ValueError('private'); error.status_code = status
            with self.assertRaises(ValueError):
                await self.resolve(song(['Music'], album={'id': '2'}), error=error)
        with self.assertRaises(asyncio.CancelledError):
            await self.resolve(song(['Music'], album={'id': '2'}), error=asyncio.CancelledError())

    async def test_other_text_and_playback_numeric_tags_keep_their_existing_priority(self):
        tags, _, _ = await self.resolve({**RAW, 'attributes': {**RAW['attributes'], 'name': '曲库歌曲'}},
            playback=replace(PLAYBACK, track_number=7, release_date='2003-01-01T12:00:00Z'))
        self.assertEqual((tags.title, tags.track_number, tags.release_date),
            ('曲库歌曲', 7, '2003-01-01T12:00:00Z'))


class GenreContainerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_alac_aac_and_flac_files_store_only_specific_genres(self):
        from gamdl.muxer import Muxer
        from mutagen.flac import FLAC
        from mutagen.mp4 import MP4
        from apple_provider import _flac_tags

        ffmpeg = os.environ.get('QRIP_FFMPEG') or shutil.which('ffmpeg')
        self.assertTrue(ffmpeg, 'ffmpeg is required for real tag-container regression tests')
        cases = ((RAW, PLAYBACK, ['Classical']),
            (song(['管弦楽'], album={'id': '2', 'attributes': {'genreNames': ['クラシック']}}),
                replace(PLAYBACK, album_sort='Alias'), ['クラシック']),
            (song(['Music', 'Classical', 'Orchestral', 'CLASSICAL'], album=None), PLAYBACK, ['Classical', 'Orchestral']),
            (song(['Music'], album=None), replace(PLAYBACK, genre=('Music',)), None),
            (song(['Music'], album=None), replace(PLAYBACK, genre=('Music', 'J-Pop')), ['J-Pop']))
        with tempfile.TemporaryDirectory(prefix='qrip-genre-tags-') as directory:
            for codec, suffix in (('alac', '.m4a'), ('aac', '.m4a'), ('flac', '.flac')):
                source = Path(directory) / (codec + suffix)
                subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'anullsrc=r=44100:cl=stereo', '-t', '0.1', '-c:a', codec, str(source)],
                    capture_output=True, check=True)
                for index, (raw, playback, expected) in enumerate(cases):
                    with self.subTest(codec=codec, case=index):
                        output = Path(directory) / (codec + str(index) + suffix)
                        shutil.copyfile(source, output)
                        with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(return_value=playback)):
                            tags, _ = await resolve_tags(SimpleNamespace(id='1'), raw,
                                SongCodec.AAC if codec == 'aac' else SongCodec.ALAC, object())
                        if codec == 'flac':
                            _flac_tags(output, tags, None)
                            actual = FLAC(output).get('genre')
                            self.assertEqual(FLAC(output)['albumsort'], [tags.album])
                        else:
                            Muxer().tag(output, tags=tags)
                            actual = MP4(output).get('©gen')
                            self.assertEqual(MP4(output)['soal'], [tags.album])
                        self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
