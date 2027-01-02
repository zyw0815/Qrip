"""Account-specific catalog recovery, without a live account or network (#168)."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from gamdl.download import TagResolver, Tags
from gamdl.download.exceptions import TagResolutionError
from gamdl.media import SongCodec

import apple_tags as tags


def song(n=1):
    return {'id': str(100 + n), 'type': 'songs', 'attributes': {
        'artistName': '유덕화', 'name': '曲目', 'albumName': 'EP', 'discNumber': 1, 'trackNumber': n},
        'qrip_album_id': '90', 'qrip_album_attributes': {'name': 'EP', 'artistName': '유덕화',
        'trackCount': 6, 'isCompilation': False, 'genreNames': ['홍콩 팝']}}


def public(n=1, **fields):
    return {'wrapperType': 'track', 'kind': 'song', 'trackId': 100 + n, 'collectionId': 90,
        'artistName': 'English alias', 'trackName': 'Foreign text', 'artistId': 19345683,
        'discNumber': 1, 'discCount': 1, 'trackExplicitness': 'notExplicit', **fields}


class StorefrontTagTests(unittest.IsolatedAsyncioTestCase):
    async def resolve(self, raw, lookup, playback=None):
        response = (AsyncMock(side_effect=TagResolutionError('fixture')) if playback is None
                    else AsyncMock(return_value=playback))
        with patch.object(TagResolver, 'get_tags', response):
            return await tags.resolve_tags(SimpleNamespace(id=raw['id']), raw, SongCodec.ALAC,
                object(), track_lookup=lookup)

    def lookup(self, rows, records=None, country='kr'):
        client = MagicMock()
        client.__aenter__.return_value = client
        client.get_lookup_result = AsyncMock(return_value={'results': rows})
        self.create = AsyncMock(return_value=client)
        ctx = patch('gamdl.api.itunes.ItunesApi.create', self.create)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.request = client.get_lookup_result
        return tags.TrackTagLookup(country, records if records is not None else [song()])

    async def test_real_fallback_shape_backfills_zero_and_one_not_localized_text(self):
        result, warnings = await self.resolve(song(), self.lookup([public()]))
        self.assertEqual((result.rating, result.explicit, result.disc_number, result.disc_total), (0, False, 1, 1))
        self.assertEqual((result.artist, result.title, result.artist_id), ('유덕화', '曲目', 19345683))
        self.assertEqual((result.track_total, result.album_id, result.title_id), (6, 90, 101))
        self.assertEqual(warnings[0]['code'], 'catalog_tags_fallback')
        self.create.assert_awaited_once_with(storefront='kr', language='', search_only=True)
        self.request.assert_awaited_once_with('101', entity='song')

    async def test_complete_playback_skips_lookup_even_for_zero(self):
        for rating in (0, 1, 2):
            lookup = self.lookup([public(trackExplicitness='explicit', discCount=3)])
            result, _ = await self.resolve(song(), lookup, Tags(rating=rating, disc_total=1))
            self.assertEqual((result.rating, result.disc_total), (rating, 1))
            self.create.assert_not_awaited()

    async def test_numeric_zero_and_existing_fields_survive_partial_recovery(self):
        result, _ = await self.resolve(song(), self.lookup([public(trackExplicitness='explicit', discCount=3)]),
            Tags(rating=0, artist_id=77, track_total=7))
        self.assertEqual((result.rating, result.artist_id, result.track_total, result.disc_total), (0, 77, 7, 3))
        for text, rating in [('explicit', 1), ('cleaned', 2), ('notExplicit', 0), ('unknown', None), ([], None)]:
            result, _ = await self.resolve(song(), self.lookup([public(trackExplicitness=text)]), Tags(disc_total=2))
            self.assertEqual((result.rating, result.disc_total), (rating, 2))

    async def test_catalog_rating_and_disc_count_work_even_when_lookup_is_offline(self):
        for value, expected in [('explicit', 1), ('clean', 2)]:
            raw = song()
            raw['attributes']['contentRating'] = value
            raw['qrip_album_attributes']['discCount'] = 2
            result, _ = await self.resolve(raw, self.lookup([]))
            self.assertEqual((result.rating, result.disc_total), (expected, 2))
            self.create.assert_not_awaited()

    async def test_ambiguous_malformed_and_mismatched_responses_do_not_supply_tags(self):
        for rows in [None, [], [None, 'x'], [public(collectionId=91)], [public(trackId=102)],
                [public(kind='music-video')], [public(wrapperType='collection')], [public(), public()],
                [public(discCount=True, trackExplicitness={})], [public(discCount=-1, trackExplicitness='')]]:
            result, _ = await self.resolve(song(), self.lookup(rows))
            self.assertEqual((result.rating, result.disc_total), (None, None), rows)
        raw = song()
        raw['attributes']['discNumber'] = 2
        result, _ = await self.resolve(raw, self.lookup([public()]))
        self.assertIsNone(result.disc_total)

    async def test_storefront_scoped_parallel_batches_are_deduplicated_and_bounded(self):
        records = [song(n) for n in range(1, 61)]
        for region in ('kr', 'cn', 'gb', 'jp', 'us', 'br', 'de'):
            lookup = self.lookup([], records + records, region)
            async def page(ids, *, entity):
                await asyncio.sleep(0)
                self.assertEqual(entity, 'song')
                self.assertLessEqual(len(ids.split(',')), 25)
                return {'results': [public(int(i) - 100) for i in reversed(ids.split(','))]}
            self.request.side_effect = page
            values = await asyncio.gather(*(lookup(r['id'], '90') for r in records + records))
            self.assertEqual([v['trackId'] for v in values], [int(r['id']) for r in records + records])
            self.assertEqual(self.request.await_count, 3)
            self.assertTrue(all(c.kwargs['storefront'] == region for c in self.create.await_args_list))
            self.assertFalse(await lookup('101', '91'))
            self.assertFalse(await lookup('99999', '90'))
            self.assertEqual(self.request.await_count, 3)

    async def test_optional_lookup_failure_never_discards_audio_or_replays_login(self):
        for error in (TimeoutError(), OSError(), ValueError()):
            lookup = self.lookup([])
            self.request.side_effect = error
            result, _ = await self.resolve(song(), lookup)
            self.assertEqual((result.title, result.rating, result.disc_total), ('曲目', None, None))
            self.assertFalse(await lookup('101', '90'))
            self.request.assert_awaited_once()
        lookup = self.lookup([])
        self.request.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await lookup('101', '90')

    async def test_missing_or_invalid_region_does_not_fall_back_to_us(self):
        for region in ('', None, 'en-us', '../kr', True):
            result, _ = await self.resolve(song(), self.lookup([public()], country=region))
            self.assertIsNone(result.rating)
            self.create.assert_not_awaited()

    def test_disc_count_inference_requires_a_complete_same_album_not_a_playlist(self):
        records = [song(n) for n in range(1, 7)]
        self.assertEqual(tags.complete_disc_count(records, 6), 1)
        records[-1]['attributes']['discNumber'] = 2
        self.assertEqual(tags.complete_disc_count(records, 6), 2)
        for count in (5, 7, None, True):
            self.assertIsNone(tags.complete_disc_count(records, count))
        for bad in (None, 0, True, 3, '2', 9999999):
            records[-1]['attributes']['discNumber'] = bad
            self.assertIsNone(tags.complete_disc_count(records, 6))

    async def test_untrusted_counts_and_ids_cannot_break_tagging_or_reverse_explicit(self):
        raw = song()
        raw['attributes'].update(discNumber=2, trackNumber=4)
        result, _ = await self.resolve(raw, self.lookup([public(discNumber=1, discCount=3,
            artistId=10**19, trackCount=3)]), Tags(explicit=True))
        self.assertEqual((result.artist_id, result.disc_total, result.rating), (None, None, 1))
        result, _ = await self.resolve(raw, self.lookup([public(discNumber=2, discCount=3)]),
            Tags(disc_total=-1, disc_number=2))
        self.assertEqual(result.disc_total, 3)

    async def test_real_alac_aac_flac_keep_advisory_zero_and_disc_total(self):
        import os
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path
        from gamdl.muxer import Muxer
        from mutagen.flac import FLAC
        from mutagen.mp4 import MP4
        from apple_provider import _catalog_extra, _flac_tags, _mp4_extra

        raw = song()
        result, _ = await self.resolve(raw, self.lookup([public()]))
        ffmpeg = os.environ.get('QRIP_FFMPEG') or shutil.which('ffmpeg')
        with tempfile.TemporaryDirectory() as directory:
            for codec in ('alac', 'aac', 'flac'):
                output = Path(directory) / (codec + ('.flac' if codec == 'flac' else '.m4a'))
                subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'anullsrc=r=44100:cl=stereo', '-t', '0.1', '-c:a', codec, str(output)],
                    check=True, capture_output=True)
                if codec == 'flac':
                    _flac_tags(output, result, None, _catalog_extra(raw))
                    audio = FLAC(output)
                    self.assertEqual((audio['itunesadvisory'], audio['disctotal']), (['0'], ['1']))
                else:
                    Muxer().tag(output, tags=result)
                    _mp4_extra(output, _catalog_extra(raw))
                    audio = MP4(output)
                    self.assertEqual((audio['rtng'], audio['disk'], audio['©ART']), ([0], [(1, 1)], ['유덕화']))
