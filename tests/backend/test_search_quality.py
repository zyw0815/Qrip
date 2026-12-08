"""Catalog-only source specs, complete pagination and source routing (#101)."""
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import search
from search_quality import CatalogPaginationError, catalog_quality, complete_collection, quality_result


class CatalogQualityTests(unittest.TestCase):
    def test_each_track_owns_its_specs_not_its_albums_maximum(self):
        self.assertEqual(catalog_quality({"album": {"maximum_bit_depth": 24, "maximum_sampling_rate": 192}}),
            {"bit_depth": None, "sampling_rate": None, "quality_status": "unknown"})
        self.assertEqual(catalog_quality({"maximum_bit_depth": 16, "maximum_sampling_rate": 44100})["sampling_rate"], 44.1)
        self.assertEqual(catalog_quality({"maximum_bit_depth": True, "maximum_sampling_rate": float('nan')})["quality_status"], "unknown")
        self.assertEqual(catalog_quality({"streamable": False})["quality_status"], "unavailable")

    def test_collection_never_combines_different_tracks_into_a_fictional_pair(self):
        result = quality_result("p", "playlist", {}, [
            {"id": 1, "maximum_bit_depth": 24, "maximum_sampling_rate": 96},
            {"id": 2, "maximum_bit_depth": 16, "maximum_sampling_rate": 192}])
        self.assertEqual((result["bit_depth"], result["sampling_rate"]), (24, 96))
        self.assertEqual(result["quality_status"], "complete")
        self.assertEqual(result["checked_tracks"], 2)

    def test_declared_album_max_does_not_fill_unknown_track_specs(self):
        result = quality_result("a", "album", {"maximum_bit_depth": 24, "maximum_sampling_rate": 192}, [{"id": 1}])
        self.assertEqual(result["quality_status"], "partial")
        self.assertIsNone(result["tracks"][0]["bit_depth"])
        self.assertEqual(result["checked_tracks"], 0)


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_loads_all_pages_with_raw_api_offset_and_preserves_duplicate_occurrences(self):
        first = {"tracks_count": 4, "tracks": {"total": 4, "items": [{"id": 1}, {"id": 1}]}}
        client = SimpleNamespace(get_metadata=AsyncMock(return_value=first),
            _api_request=AsyncMock(return_value=(200, {"tracks": {"offset": 2, "total": 4, "items": [{"id": 1}, {"id": 1}]}})))
        _, tracks = await complete_collection(client, "p", "playlist")
        self.assertEqual(len(tracks), 4)
        self.assertEqual(client._api_request.await_args.args, ('playlist/get', {'playlist_id': 'p', 'limit': 500, 'offset': 2, 'extra': 'tracks'}))

    async def test_repeated_offset_incomplete_page_and_limit_are_not_silent_success(self):
        for page in ({"offset": 0, "items": [{"id": 1}]}, {"offset": 1, "items": []}):
            client = SimpleNamespace(get_metadata=AsyncMock(return_value={"tracks_count": 2, "tracks": {"items": [{"id": 1}]}}),
                _api_request=AsyncMock(return_value=(200, {"tracks": page})))
            with self.subTest(page=page), self.assertRaises(CatalogPaginationError):
                await complete_collection(client, 'p', 'playlist')
        client.get_metadata.return_value['tracks_count'] = 20001
        with self.assertRaises(CatalogPaginationError):
            await complete_collection(client, 'p', 'playlist')

    async def test_complete_client_wrapper_is_scoped_and_duration_list_is_full(self):
        import download
        client = SimpleNamespace(get_metadata=AsyncMock(return_value={"tracks_count": 2, "tracks": {"items": [{"id": 1, "duration": 10}]}}),
            _api_request=AsyncMock(return_value=(200, {"tracks": {"offset": 1, "items": [{"id": 2, "duration": 20}], "total": 2}})))
        download._complete_qobuz_metadata(client)
        response = await client.get_metadata('p', 'playlist')
        self.assertEqual(len(response['tracks']['items']), 2)
        self.assertEqual(await download._fetch_expected_durations(client, 'p', 'playlist'), {'1': 10., '2': 20.})

    async def test_search_tracks_and_quality_use_own_fields_and_new_contract(self):
        client = SimpleNamespace(get_metadata=AsyncMock(return_value={"maximum_bit_depth": 24, "maximum_sampling_rate": 192,
            "tracks": {"items": [{"id": 1, "title": "Low", "maximum_bit_depth": 16, "maximum_sampling_rate": 44.1},
                                   {"id": 2, "title": "Unknown", "album": {"maximum_bit_depth": 24, "maximum_sampling_rate": 192}}]}}))
        @asynccontextmanager
        async def context():
            yield client
        with patch.object(search, 'qobuz_client', context):
            rows = (await search.get_album_tracks('a', 'album', 'qobuz'))['tracks']
            self.assertEqual(rows[0]['sampling_rate'], 44.1)
            self.assertEqual(rows[0]['source'], 'qobuz')
            self.assertEqual(rows[1]['quality_status'], 'unknown')
            result = await search.get_quality(search.QualityRequest(item_id='a', media_type='album', source='qobuz'))
            self.assertEqual(result['type'], 'album')
            self.assertEqual(result['total_tracks'], 2)

    async def test_apple_quality_delegate_is_a_snapshot_not_a_download(self):
        import apple_integration
        provider = SimpleNamespace(quality=AsyncMock(return_value={'quality_status': 'pending', 'checked_tracks': 0}))
        with patch.object(apple_integration, 'get_provider', return_value=provider):
            result = await search.get_quality(search.QualityRequest(item_id='a', media_type='album', source='apple_music'))
            self.assertEqual(result['quality_status'], 'pending')
            provider.quality.assert_awaited_once_with('a', 'album')


if __name__ == '__main__':
    unittest.main()
