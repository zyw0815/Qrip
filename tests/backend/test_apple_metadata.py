"""Field-wise catalog enrichment and optional-resource boundaries (#120)."""
import asyncio
import errno
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gamdl.download import Tags
from gamdl.download.exceptions import TagResolutionError


RAW = {'id': '1', 'type': 'songs', 'attributes': {'name': 'Catalog song', 'artistName': 'Catalog artist',
    'albumName': 'Catalog album', 'composerName': 'Composer', 'isrc': 'TEST123',
    'trackNumber': 2, 'discNumber': 1, 'releaseDate': '2022-01-01', 'genreNames': ['Pop'],
    'contentRating': 'explicit'}, 'relationships': {'albums': {'data': [{'id': '2', 'type': 'albums'}]}}}
ALBUM = {'id': '2', 'type': 'albums', 'attributes': {'name': 'Catalog album', 'artistName': 'Album artist',
    'trackCount': 12, 'copyright': 'Copyright', 'isCompilation': False, 'genreNames': ['Pop']}}


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    async def resolve(self, tags=None, error=None, raw=RAW, album=ALBUM):
        from apple_tags import resolve_tags
        loader = AsyncMock(return_value=album)
        with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=error, return_value=tags)):
            tags, warnings = await resolve_tags(SimpleNamespace(id='1'), raw, None, None, album_loader=loader)
        return (tags, warnings[0] if warnings else None), loader

    async def test_catalog_text_wins_while_other_existing_values_are_preserved(self):
        (tags, warning), loader = await self.resolve(Tags(title='Playback title', album='Playback album', explicit=False))
        self.assertEqual((tags.title, tags.album, tags.explicit), ('Catalog song', 'Catalog album', False))
        self.assertEqual((tags.artist, tags.composer, tags.isrc), ('Catalog artist', 'Composer', 'TEST123'))
        self.assertEqual((tags.album_artist, tags.album_id, tags.track_total), ('Album artist', 2, 12))
        self.assertEqual((tags.track_number, tags.disc_number, tags.genre), (2, 1, ('Pop',)))
        self.assertFalse(tags.compilation)
        self.assertIsNone(warning)  # Routine enrichment is not an error notice.
        loader.assert_awaited_once_with('2')

    async def test_complete_catalog_text_and_playback_fields_do_not_require_album_lookup(self):
        original = Tags(title='Song', artist='Artist', album='Album', album_artist='Artist',
            title_id=1, album_id=2, track_total=12, copyright='Copyright', compilation=False)
        raw = {**RAW, 'attributes': {**RAW['attributes'], 'albumArtistName': 'Catalog album artist'},
            'relationships': {'albums': {'data': [{'id': '2', 'attributes': {'genreNames': ['Pop']}}]}}}
        (tags, warning), loader = await self.resolve(original, raw=raw)
        self.assertEqual((tags.title, tags.album_artist, tags.copyright), ('Catalog song', 'Catalog album artist', 'Copyright'))
        self.assertIsNone(warning)
        loader.assert_not_awaited()

    async def test_unrelated_catalog_or_playback_identity_is_rejected(self):
        for raw, tags in (({**RAW, 'id': '9'}, Tags(title='Song')), (RAW, Tags(title='Song', title_id=9))):
            with self.assertRaises(TagResolutionError):
                await self.resolve(tags, raw=raw)

    async def test_incomplete_playback_structure_recovers_from_matching_catalog(self):
        (tags, warning), _ = await self.resolve(error=TagResolutionError('private upstream body'))
        self.assertEqual((tags.title_id, tags.album_artist, tags.track_total), (1, 'Album artist', 12))
        self.assertEqual(warning['code'], 'catalog_tags_fallback')
        self.assertNotIn('private', str(warning))

    async def test_core_album_name_can_be_filled_from_explicit_album_relationship(self):
        raw = {**RAW, 'attributes': {k: v for k, v in RAW['attributes'].items() if k != 'albumName'}}
        (tags, _), _ = await self.resolve(error=TagResolutionError('missing tags'), raw=raw)
        self.assertEqual(tags.album, 'Catalog album')

    async def test_embedded_album_metadata_avoids_an_extra_request(self):
        raw = {**RAW, 'relationships': {'albums': {'data': [ALBUM]}}}
        (tags, _), loader = await self.resolve(Tags(title='Song'), raw=raw)
        self.assertEqual(tags.album_artist, 'Album artist')
        loader.assert_not_awaited()

    async def test_wrong_album_response_is_not_used_and_only_adds_a_fixed_notice(self):
        (tags, warning), _ = await self.resolve(Tags(title='Song'), album={**ALBUM, 'id': '9'})
        self.assertIsNone(tags.album_artist)
        self.assertEqual(warning['code'], 'album_metadata_unavailable')

    async def test_no_album_relationship_never_triggers_same_name_search_or_lookup(self):
        raw = {**RAW, 'relationships': {}}
        (tags, warning), loader = await self.resolve(Tags(title='Song'), raw=raw)
        self.assertIsNone(tags.album_artist)
        self.assertIsNone(warning)
        loader.assert_not_awaited()

    async def test_ambiguous_or_malformed_album_relationship_is_not_guessed(self):
        for relation in ('bad', {'albums':'bad'}, {'albums':{'data':[{'id':'2'},{'id':'9'}]}}):
            raw={**RAW,'relationships':relation}
            (tags, warning), loader = await self.resolve(Tags(title='Song'), raw=raw)
            self.assertIsNone(tags.album_artist)
            self.assertIsNone(warning)
            loader.assert_not_awaited()

    async def test_wrong_album_resource_type_is_not_used(self):
        (tags, warning), _ = await self.resolve(Tags(title='Song'), album={**ALBUM, 'type':'songs'})
        self.assertIsNone(tags.album_artist)
        self.assertEqual(warning['code'], 'album_metadata_unavailable')

    async def test_optional_request_errors_keep_safe_notices_without_private_text(self):
        from apple_tags import optional_metadata
        for kind in ('lyrics', 'artwork', 'album_metadata'):
            warnings = []
            result = await optional_metadata(kind, AsyncMock(side_effect=TimeoutError('private URL')), warnings)
            self.assertIsNone(result)
            self.assertEqual(warnings[0]['code'], kind + '_unavailable')
            self.assertNotIn('private', str(warnings))

    async def test_optional_authentication_cancellation_io_and_programming_errors_propagate(self):
        from apple_tags import optional_metadata
        errors = [asyncio.CancelledError(), OSError(errno.ENOSPC, 'full'), PermissionError('denied'), RuntimeError('bug')]
        for status in (401, 403):
            error = ValueError('private'); error.status_code = status; errors.append(error)
        for error in errors:
            warnings = []
            with self.assertRaises(type(error)):
                await optional_metadata('lyrics', AsyncMock(side_effect=error), warnings)
            self.assertEqual(warnings, [])

    async def test_optional_timeout_is_bounded_and_missing_resource_is_a_notice(self):
        from apple_tags import optional_metadata
        warnings = []
        self.assertIsNone(await optional_metadata('lyrics', lambda: asyncio.sleep(10), warnings, timeout=.001))
        self.assertEqual(len(warnings), 1)
        self.assertIsNone(await optional_metadata('lyrics', AsyncMock(return_value=None), warnings))
        self.assertEqual(len(warnings), 1)

    async def test_unavailable_core_metadata_is_not_fabricated(self):
        with self.assertRaises(TagResolutionError):
            await self.resolve(error=TagResolutionError('missing'), raw={'id': '1', 'attributes': {}})

    async def test_invalid_artwork_is_rejected_before_the_audio_tag_writer(self):
        from apple_tags import artwork_bytes, optional_metadata
        warnings = []
        cover = SimpleNamespace(get_cover_bytes=AsyncMock(return_value=b'<html>not an image</html>'))
        result = await optional_metadata('artwork', lambda: artwork_bytes(cover, 600), warnings)
        self.assertIsNone(result)
        self.assertEqual(warnings[0]['code'], 'artwork_unavailable')
