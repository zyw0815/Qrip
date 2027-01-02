"""Search credits must identify the artist on the selected service (#167)."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from apple_provider import AppleMusicProvider, catalog_item
import search


class SearchCredits(unittest.IsolatedAsyncioTestCase):
    def test_album_and_track_choose_different_qobuz_credits(self):
        row = {"id": "123", "artist": {"id": 21, "name": {"display": "Group"}},
               "performer": {"id": 32, "name": "Singer"}}
        for kind, name, ident in (("track", "Singer", "32"), ("album", "Group", "21")):
            result = search.item_to_dict(row, kind)
            self.assertEqual(result["artist"], name)
            self.assertEqual(result["artists"], [{"id": ident, "title": name, "type": "artist", "source": "qobuz"}])

    def test_no_title_parsing_or_unrelated_credits(self):
        for ident in ("", "１２", "../3", 0, "0", "4" * 33, True, None):
            row = {"artist": {"name": "Band & Friends", "id": ident}, "performer": {"id": 99, "name": "Another"}}
            self.assertFalse(search.item_to_dict(row, "album").get("artists"))
        self.assertFalse(search.item_to_dict({"owner": {"id": 1, "name": "User"}}, "playlist").get("artists"))
        self.assertFalse(catalog_item({"attributes": {"curatorName": "User"},
            "relationships": {"artists": {"data": [{"id": "3", "type": "artists"}]}}}, "playlist").get("artists"))

    def test_qobuz_only_links_named_performers_not_composers(self):
        row = {"performer": {"name": "X & Y", "id": 18}, "artists": [
            {"id": 12, "name": "X", "roles": ["main-artist"]},
            {"id": 13, "name": "Y", "roles": ["featured-artist"]},
            {"id": 14, "name": "Writer", "roles": ["composer"]}]}
        self.assertEqual([a["id"] for a in search.item_to_dict(row, "track")["artists"]], ["12", "13"])

    def test_apple_preserves_same_name_different_ids_and_rejects_bad_relations(self):
        def credit(ident):
            return {"type": "artists", "id": ident, "attributes": {"name": "Same"}}
        row = {"id": "11", "attributes": {"artistName": "Same & Same"},
               "relationships": {"artists": {"data": [credit("1"), credit("2"), credit("1")]}}}
        for media in ("track", "album"):
            result = catalog_item(row, media)
            self.assertEqual([a["id"] for a in result["artists"]], ["1", "2"])
            self.assertTrue(all(a["source"] == "apple_music" for a in result["artists"]))
        for data in (None, {}, ["bad"], [{"id": "11", "type": "songs"}], [credit("../bad")],
                     [{"id": "3", "type": "artists"}, {"id": "4", "type": "artists"}]):
            row["relationships"]["artists"]["data"] = data
            self.assertFalse(catalog_item(row, "track").get("artists"))

    async def test_apple_missing_relationship_is_lazy_and_uses_the_item_not_a_name_search(self):
        provider = AppleMusicProvider()
        row = {"id": "123", "attributes": {"artistName": "A & B"}}
        api = provider.api = SimpleNamespace(storefront="hk", get_search_results=AsyncMock(
            return_value={"results": {"songs": {"data": [row]}}}), get_extended_api_data=AsyncMock(
            return_value={"data": [{"id": "99", "type": "artists", "attributes": {"name": "A & B"}}]}))
        with patch.object(provider, "_require_session"), patch("apple_integration.get_provider", return_value=provider):
            results = await provider.search("test", "track")
            self.assertFalse(results["results"][0].get("artists"))
            api.get_extended_api_data.assert_not_awaited()
            for kind, resource in (("track", "songs"), ("album", "albums")):
                credits = await search.get_item_artists("123", kind, "apple_music")
                self.assertEqual(credits["artists"], [{"source": "apple_music", "id": "99", "type": "artist", "title": "A & B"}])
                api.get_extended_api_data.assert_awaited_with(f"/v1/catalog/hk/{resource}/123/artists")
            api.get_search_results.assert_awaited_once()

    async def test_qobuz_lookup_checks_item_identity_and_preserves_track_list_credits(self):
        track = {"id": 33, "performer": {"id": 777, "name": "Name"}}
        client = SimpleNamespace(get_metadata=AsyncMock(return_value={**track, "id": "ABC"}))

        @asynccontextmanager
        async def session():
            yield client
        with patch.object(search, "qobuz_client", session):
            result = await search.get_item_artists("ABC", "album", "qobuz")
            self.assertEqual(result["artists"][0]["id"], "777")
            with self.assertRaises(HTTPException):
                await search.get_item_artists("456", "track", "qobuz")
            with patch.object(search, "complete_collection", AsyncMock(return_value=({}, [track]))):
                tracks = await search.get_album_tracks("ABC", "album", "qobuz")
                self.assertEqual(tracks["tracks"][0]["artists"], result["artists"])

    async def test_invalid_lookup_never_reaches_a_provider(self):
        with patch.object(search, "qobuz_client") as q, patch("apple_integration.get_provider") as a:
            for source, kind, ident in (("qobuz", "album", ".."), ("apple_music", "album", "ABC"),
                                        ("apple_music", "track", "1/2"), ("qobuz", "track", "1" * 513)):
                with self.assertRaises(HTTPException) as caught:
                    await search.get_item_artists(ident, kind, source)
                self.assertEqual(caught.exception.status_code, 422)
            q.assert_not_called()
            a.assert_not_called()

    def test_qobuz_guest_credit_does_not_replace_primary_artist(self):
        row = {"performer": {"name": "Singer", "id": 18},
               "artists": [{"id": 19, "name": "Guest", "roles": ["featured-artist"]}]}
        self.assertEqual([a["id"] for a in search.item_to_dict(row, "track")["artists"]], ["18", "19"])

    async def test_apple_identifier_only_relationship_fetches_the_artist_not_an_unrelated_name(self):
        provider = AppleMusicProvider()
        api = provider.api = SimpleNamespace(storefront="cn", get_extended_api_data=AsyncMock(
            return_value={"data": [{"id": "88", "type": "artists"}]}),
            get_artist=AsyncMock(return_value={"data": [{"id": "88", "type": "artists", "attributes": {"name": "Artist"}}]}))
        with patch.object(provider, "_require_session"):
            artists = await provider.item_artists("123", "track")
            self.assertEqual([row["id"] for row in artists], ["88"])
            api.get_artist.assert_awaited_once_with("88", include="", views="")
            api.get_artist.return_value["data"][0]["id"] = "99"
            self.assertEqual(await provider.item_artists("123", "track"), [])

    async def test_lookup_failure_and_timeout_are_redacted(self):
        for exc, status in ((TimeoutError("private"), 504), (RuntimeError("private"), 502)):
            provider = SimpleNamespace(item_artists=AsyncMock(side_effect=exc))
            with patch("apple_integration.get_provider", return_value=provider), self.assertRaises(HTTPException) as caught:
                await search.get_item_artists("123", "track", "apple_music")
            self.assertEqual(caught.exception.status_code, status)
            self.assertNotIn("private", str(caught.exception.detail))

    async def test_session_is_required_before_lookup(self):
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(get_extended_api_data=AsyncMock())
        with patch.object(provider, "_require_session", side_effect=RuntimeError("offline")), self.assertRaises(RuntimeError):
            await provider.item_artists("123", "track")
        provider.api.get_extended_api_data.assert_not_awaited()
