"""Artist-owned release pagination, classifications and queue routing (#138)."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pydantic import ValidationError
import artist_catalog as catalog
from apple_provider import AppleMusicProvider
from search_quality import CatalogPaginationError
import search
import download


def album(ident, **attrs):
    return {"id": str(ident), "type": "albums", "attributes": {"name": f"Release {ident}", "artistName": "Artist", "isSingle": False, **attrs}}


def apple_api(albums=None, singles=None, **kwargs):
    raw = {"data": [{"id": "123", "type": "artists", "attributes": {"name": "Artist"},
                     "relationships": {"albums": {"data": []} if albums is None else albums},
                     "views": {"singles": {"data": []} if singles is None else singles}}]}
    return SimpleNamespace(storefront="cn", get_artist=AsyncMock(return_value=raw),
                           get_extended_api_data=AsyncMock(**kwargs))


class ArtistShapeTests(unittest.TestCase):
    def test_artist_ids_are_bounded_ascii_numbers(self):
        self.assertTrue(catalog.artist_id("19345683"))
        for value in ("", "../1", "１２", "a", 123, "1" * 33):
            self.assertFalse(catalog.artist_id(value))

    def test_qobuz_release_schema_keeps_edition_date_and_provider_specs(self):
        row = catalog.qobuz_release_row({"id": "a", "title": "Reissue", "dates": {"original": "2026-10-01"},
            "release_date_original": "1993-01-01", "audio_info": {"maximum_bit_depth": 24, "maximum_sampling_rate": 96},
            "artist": {"name": {"display": "Artist"}}})
        result = search.item_to_dict(row, "album")
        self.assertEqual((result["year"], result["artist"], result["bit_depth"], result["sampling_rate"]), ("2026-10-01", "Artist", 24, 96))

    def test_release_type_is_never_guessed_from_title_or_track_count(self):
        for value in ("single", "ep", "epSingle", "ep_single", "epmini"):
            self.assertEqual(catalog.release_kind(value), "single")
        for value in ("album", "live", "compilation", "soundtrack", "bestof"):
            self.assertEqual(catalog.release_kind(value), "album")
        for value in (None, "", "not-known"):
            self.assertEqual(catalog.release_kind(value), "other")

    def test_qobuz_artist_result_has_identity_and_photo_not_album_quality(self):
        result = search.item_to_dict({"id": 12, "name": "Artist", "image": {"large": "https://image.invalid/a"}, "albums_count": 20}, "artist")
        self.assertEqual((result["id"], result["title"], result["type"], result["source"]), ("12", "Artist", "artist", "qobuz"))
        self.assertEqual(result["cover"], "https://image.invalid/a")
        self.assertIsNone(result["bit_depth"])


class QobuzArtistTests(unittest.IsolatedAsyncioTestCase):
    def client(self, pages):
        return SimpleNamespace(get_metadata=AsyncMock(return_value={"id": 123, "name": "Artist"}),
            _api_request=AsyncMock(side_effect=[(200, page) for page in pages]))

    async def test_loads_all_release_pages_and_advances_by_raw_count(self):
        client = self.client([{"items": [{"id": "a"}, {"id": "b"}], "has_more": True},
                              {"items": [{"id": "b"}, {"id": "c"}], "has_more": False}])
        artist, rows = await catalog.qobuz_releases(client, "123")
        self.assertEqual([row["id"] for row in rows], ["a", "b", "c"])
        self.assertEqual(client._api_request.await_args.args[1]["offset"], 2)
        self.assertEqual(client._api_request.await_args.args[0], "artist/getReleasesList")
        self.assertEqual(client._api_request.await_args.args[1]["release_type"], "all")

    async def test_empty_complete_artist_is_valid(self):
        _, rows = await catalog.qobuz_releases(self.client([{"items": [], "has_more": False}]), "123")
        self.assertEqual(rows, [])

    async def test_repeated_or_empty_incomplete_pages_fail(self):
        for page in ({"items": [], "has_more": True}, {"items": [{"id": "a"}], "has_more": False}):
            client = self.client([{"items": [{"id": "a"}], "has_more": True}, page])
            with self.subTest(page=page), self.assertRaises(CatalogPaginationError):
                await catalog.qobuz_releases(client, "123")

    async def test_missing_completion_and_malformed_rows_are_errors(self):
        for page in ({"items": []}, {"items": [], "has_more": 0}, {"items": [None], "has_more": False}, {"items": [{}], "has_more": False}):
            with self.subTest(page=page), self.assertRaises(CatalogPaginationError):
                await catalog.qobuz_releases(self.client([page]), "123")

    async def test_provider_failure_never_returns_partial_success(self):
        client = self.client([{"items": [{"id": "a"}], "has_more": True}])
        client._api_request.side_effect = [(200, {"items": [{"id": "a"}], "has_more": True}), (503, {"message": "private"})]
        with self.assertRaises(CatalogPaginationError):
            await catalog.qobuz_releases(client, "123")

    async def test_foreign_artist_and_catalog_limit_rejected(self):
        client = self.client([{"items": [{"id": "a"}, {"id": "b"}], "has_more": False}])
        with patch.object(catalog, "MAX_RELEASES", 1), self.assertRaises(CatalogPaginationError):
            await catalog.qobuz_releases(client, "123")
        client.get_metadata.return_value = {"id": 999}
        with self.assertRaises(CatalogPaginationError):
            await catalog.qobuz_releases(client, "123")

    async def test_timeout_cancellation_propagates_without_completion(self):
        client = self.client([])
        client._api_request.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await catalog.qobuz_releases(client, "123")


class AppleArtistTests(unittest.IsolatedAsyncioTestCase):
    async def test_ep_classification_uses_full_singles_view(self):
        ep = album(2, name="Six tracks but not guessed", isSingle=False)
        api = apple_api({"data": [album(1), ep]}, {"data": [ep]})
        artist, rows = await catalog.apple_releases(api, "123")
        self.assertEqual([(row["id"], kind) for row, kind in rows], [("1", "album"), ("2", "single")])
        api.get_artist.assert_awaited_once_with("123", include="albums", views="singles", limit=100)

    async def test_all_album_and_singles_pages_are_deduplicated(self):
        api = apple_api({"data": [album(1)], "next": "/v1/catalog/cn/artists/123/albums?offset=1"},
            {"data": [album(2)], "next": "/v1/catalog/cn/artists/123/view/singles?offset=1"},
            side_effect=[{"data": [album(1), album(2)]}, {"data": [album(3)]}])
        _, rows = await catalog.apple_releases(api, "123")
        self.assertEqual([(row["id"], kind) for row, kind in rows], [("1", "album"), ("2", "single"), ("3", "single")])

    async def test_cursors_cannot_change_host_storefront_artist_or_relationship(self):
        for cursor in ("http://amp-api.music.apple.com/v1/catalog/cn/artists/123/albums?offset=1",
                       "https://evil.invalid/v1/catalog/cn/artists/123/albums?offset=1",
                       "/v1/catalog/us/artists/123/albums?offset=1", "/v1/catalog/cn/artists/999/albums?offset=1",
                       "/v1/catalog/cn/artists/123/view/singles?offset=1", "/v1/catalog/cn/artists/123/albums?offset=no"):
            api = apple_api({"data": [album(1)], "next": cursor})
            with self.subTest(cursor=cursor), self.assertRaises(CatalogPaginationError):
                await catalog.apple_releases(api, "123")
            api.get_extended_api_data.assert_not_awaited()

    async def test_repeated_cursor_or_no_progress_are_errors(self):
        cursor = "/v1/catalog/cn/artists/123/albums?offset=1"
        for page in ({"data": [album(2)], "next": cursor}, {"data": [album(1)], "next": cursor}, {"data": [], "next": cursor}):
            api = apple_api({"data": [album(1)], "next": cursor}, return_value=page)
            with self.subTest(page=page), self.assertRaises(CatalogPaginationError):
                await catalog.apple_releases(api, "123")

    async def test_bad_artist_relationship_and_resource_types_fail(self):
        for page in ({}, {"data": [None]}, {"data": [{"id": "1", "type": "songs"}]}):
            api = apple_api(page)
            with self.subTest(page=page), self.assertRaises(CatalogPaginationError):
                await catalog.apple_releases(api, "123")
        api = apple_api(); api.get_artist.return_value["data"][0]["id"] = "999"
        with self.assertRaises(CatalogPaginationError): await catalog.apple_releases(api, "123")

    async def test_missing_classification_is_not_guessed(self):
        raw = album(1, name="Title - EP", trackCount=1); raw["attributes"].pop("isSingle")
        _, rows = await catalog.apple_releases(apple_api({"data": [raw]}), "123")
        self.assertEqual(rows[0][1], "other")

    async def test_artist_search_uses_artists_and_does_not_enable_artist_downloads(self):
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(get_search_results=AsyncMock(return_value={"results": {"artists": {"data": [
            {"id": "123", "type": "artists", "attributes": {"name": "Artist"}}], "next": "next"}}}))
        with patch.object(provider, "_require_session"):
            result = await provider.search("Artist", "artist", 20)
        self.assertEqual(result["results"][0]["type"], "artist")
        self.assertTrue(result["has_more"])
        self.assertEqual(provider.api.get_search_results.await_args.kwargs["types"], "artists")
        from apple_provider import _validate_id
        with self.assertRaises(Exception): _validate_id("123", "artist")


class ArtistRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_artist_rejected_before_provider(self):
        with patch.object(search, "qobuz_client") as client:
            with self.assertRaises(HTTPException) as raised:
                await search.get_artist_releases("bad", "qobuz")
            self.assertEqual(raised.exception.status_code, 422); client.assert_not_called()

    async def test_apple_delegate_and_incomplete_error_are_sanitized(self):
        import apple_integration
        provider = SimpleNamespace(artist_releases=AsyncMock(return_value={"complete": True}))
        with patch.object(apple_integration, "get_provider", return_value=provider):
            self.assertTrue((await search.get_artist_releases("123", "apple_music"))["complete"])
            provider.artist_releases.side_effect = CatalogPaginationError("private-token")
            with self.assertRaises(HTTPException) as raised:
                await search.get_artist_releases("123", "apple_music")
            self.assertEqual(raised.exception.detail["code"], "artist_catalog_incomplete")
            self.assertNotIn("private-token", str(raised.exception.detail))

    async def test_qobuz_route_formats_only_complete_releases(self):
        @asynccontextmanager
        async def client(): yield object()
        with patch.object(search, "qobuz_client", client), patch.object(catalog, "qobuz_releases", AsyncMock(return_value=(
            {"id": "123", "name": "Artist"}, [{"id": "a", "title": "EP", "release_type": "ep", "dates": {"original": "2026-01-01"}}]))):
            result = await search.get_artist_releases("123", "qobuz")
        self.assertTrue(result["complete"]); self.assertEqual(result["total"], 1)
        self.assertEqual(result["results"][0]["release_type"], "single")


class ArtistBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_reuses_album_queue_in_order_and_reports_each_status(self):
        add = AsyncMock(side_effect=[{"status": "queued"}, {"status": "already_queued"}, HTTPException(409, {"code": "account_changing"})])
        with patch.object(download, "_add_to_queue", add):
            result = await download.add_album_batch(download.AlbumBatchRequest(source="apple_music", item_ids=["1", "2", "3"]))
        self.assertEqual([row["status"] for row in result["results"]], ["queued", "already_queued", "failed"])
        self.assertEqual([(call.args[0].item_id, call.args[0].media_type, call.args[0].source, call.args[0].quality) for call in add.await_args_list],
            [(str(i), "album", "apple_music", None) for i in (1, 2, 3)])

    async def test_invalid_batch_is_rejected_before_any_enqueue(self):
        for ids in (["a", "../bad"], ["a", ""], ["１２"], ["a" * 513]):
            with self.subTest(ids=ids), patch.object(download, "_add_to_queue") as add, self.assertRaises(HTTPException):
                await download.add_album_batch(download.AlbumBatchRequest(source="qobuz", item_ids=ids))
            add.assert_not_called()

    async def test_unknown_errors_are_safe_and_successful_rows_survive(self):
        with patch.object(download, "_add_to_queue", AsyncMock(side_effect=[RuntimeError("private signed url"), {"status": "queued"}])):
            result = await download.add_album_batch(download.AlbumBatchRequest(source="qobuz", item_ids=["a", "b"]))
        self.assertEqual(result["results"][0]["code"], "queue_add_failed")
        self.assertEqual(result["results"][1]["status"], "queued")
        self.assertNotIn("private", str(result))

    async def test_real_queue_keeps_provider_identity_and_quality_snapshot_without_duplicates(self):
        import auth, apple_integration
        queue = []
        cfg = SimpleNamespace(session=SimpleNamespace(qobuz=SimpleNamespace(quality=4)))
        with patch.object(download, "_download_queue", queue), patch.object(download, "_downloading", {}), \
             patch.object(download, "_pause_events", {}), patch.object(download, "_cancel_events", {}), \
             patch.object(download, "_item_gen", {}), patch.object(download, "get_config", return_value=cfg), \
             patch.object(download, "start_worker"), patch.object(auth, "apple_settings", return_value={"apple_quality": 2, "apple_flac": False}), \
             patch.object(apple_integration, "get_provider", return_value=SimpleNamespace(status=lambda: {"authenticated": True})):
            first = await download.add_album_batch(download.AlbumBatchRequest(source="qobuz", item_ids=["123", "123"]))
            second = await download.add_album_batch(download.AlbumBatchRequest(source="apple_music", item_ids=["123", "123"]))
        self.assertEqual([row["status"] for row in first["results"]], ["queued", "already_queued"])
        self.assertEqual([row["status"] for row in second["results"]], ["queued", "already_queued"])
        self.assertEqual([(row["item_id"], row["quality"]) for row in queue], [("123", 4), ("apple_music:album:123", 2)])

    def test_batch_limit_and_provider_validation(self):
        for kwargs in ({"source": "qobuz", "item_ids": []}, {"source": "qobuz", "item_ids": ["a"] * 10001}, {"source": "other", "item_ids": ["a"]}):
            with self.subTest(kwargs={k: len(v) if isinstance(v, list) else v for k, v in kwargs.items()}), self.assertRaises(ValidationError):
                download.AlbumBatchRequest(**kwargs)
