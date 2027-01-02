"""Catalog availability must not excuse a failed transfer, or shift a retry (#169)."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import download as d


class CollectionAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def catalog(self, rows, kind="album", resume=None, rest=None):
        response = {"title": "Record", "tracks": {"items": rows, "total": len(rows) + len(rest or [])}}
        client = SimpleNamespace(get_metadata=AsyncMock(return_value=response),
            _api_request=AsyncMock(return_value=(200, {"tracks": {"offset": len(rows), "items": rest}})))
        item = {"item_id": "p", "source_id": "p", "media_type": kind, "_resume": resume}
        d._complete_qobuz_metadata(client, item)
        result = await client.get_metadata("p", kind)
        self.assertEqual(response["tracks"]["items"], rows)
        return item, result["tracks"]["items"]

    async def test_page_boundaries_and_original_occurrence_keys_survive_filtering(self):
        for kind in ("album", "playlist"):
            with self.subTest(kind=kind):
                item, tracks = await self.catalog(
                    [{"id": "a"}, {"id": "a", "streamable": False, "title": "removed"}], kind,
                    rest=[{"id": "a"}, {"id": "b", "streamable": False}, {"id": "c"}])
                media = SimpleNamespace(tracks=[SimpleNamespace(id=row["id"]) for row in tracks])
                d._bind_qobuz_occurrences(item, media)
                self.assertEqual([track.key for track in media.tracks], ["p:1", "p:3", "p:5"])
                self.assertEqual([row["position"] for row in item["skipped_tracks"]], [2, 4])
                self.assertEqual(item["catalog_occurrence_ids"], ["a", "a", "a", "b", "c"])
                self.assertNotIn("_playable_positions", d._public_item(item))

    async def test_late_track_response_must_match_the_pending_occurrence(self):
        for flag, response_id, skipped in ((False, "a", True), (False, "other", False), (None, "a", False)):
            with self.subTest(flag=flag, response_id=response_id):
                item, _ = await self.catalog([{"id": "x", "streamable": False}, {"id": "a"}])
                client = SimpleNamespace(get_metadata=AsyncMock(return_value={
                    "id": response_id, "title": "Later", "streamable": flag}))
                d._complete_qobuz_metadata(client, item)
                async def resolve():
                    await client.get_metadata("a", "track")
                    return None
                pending = d._OccurrencePending(SimpleNamespace(id="a", resolve=resolve), "p:2", item)
                self.assertIsNone(await pending.resolve())
                expected = d._UnavailableCollectionError if skipped else d._IncompleteCollectionError
                with self.assertRaises(expected):
                    d._require_complete_collection(item, SimpleNamespace())
                self.assertEqual(len(item["skipped_tracks"]), 2 if skipped else 1)

    async def test_unknown_flags_are_not_an_excuse_for_missing_audio(self):
        for flag in ({}, {"streamable": None}, {"streamable": "false"}, {"streamable": 0}):
            item, tracks = await self.catalog([{"id": "a", **flag}, {"id": "b", "streamable": False}])
            self.assertEqual(len(tracks), 1)
            with self.assertRaises(d._IncompleteCollectionError):
                d._require_complete_collection(item, SimpleNamespace())
            self.assertEqual(item["missing_tracks"], [{"id": "a", "count": 1}])

    async def test_same_destination_cannot_satisfy_different_catalog_tracks(self):
        item, _ = await self.catalog([{"id": "a"}, {"id": "b"}])
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "same.flac"
            path.write_bytes(b"one file")
            item.update(written_files={str(path)}, completed_occurrences=[
                {"id": i, "path": str(path)} for i in ("a", "b")])
            with self.assertRaises(d._IncompleteCollectionError):
                d._require_complete_collection(item, SimpleNamespace())
            self.assertEqual(item["completed_track_count"], 1)

    async def test_retry_only_preserves_postprocessed_verified_siblings_from_the_same_list(self):
        rows = [{"id": "a"}, {"id": "gone", "streamable": False}, {"id": "a"}]
        with tempfile.TemporaryDirectory() as root:
            item, _ = await self.catalog(rows, "playlist")
            path = str(Path(root) / "one.flac")
            Path(path).write_bytes(b"verified")
            item.update(source="qobuz", status="failed", failure_id="f", quality=3, _generation=1,
                download_root=root, _recovery_source_context="test", _path_keys={path: "p:1"},
                track_map={path: "a"}, verification_results={path: {"verified": True, "signature": d._file_signature(path)}})
            self.assertIsNone(d._collection_retry(item))  # no completed postprocess
            item["completed_occurrences"] = [{"id": "a", "path": path}]
            with patch.object(d, "_recovery_context_signature", return_value="test"), \
                    patch.object(d, "start_worker"), patch.object(d, "_failed", [item]), \
                    patch.object(d, "_download_queue", []), patch.object(d, "_downloading", {}), \
                    patch.object(d, "_item_gen", {"p": 1}), patch.object(d, "_pause_events", {}), \
                    patch.object(d, "_cancel_events", {}):
                self.assertEqual((await d.retry_download("f"))["status"], "queued")
                queued = d._download_queue[0]
            self.assertNotIn("_resume", d._public_item(queued))
            self.assertEqual(list(queued["_retained_qobuz"]), ["p:1"])
            self.assertEqual(queued["_recovery_expected_context"], "test")
            fresh, _ = await self.catalog(rows, "playlist", queued["_resume"])
            queued.update(fresh, download_root=root)
            d._restore_retained_qobuz(queued)
            pending = SimpleNamespace(id="a", resolve=AsyncMock(return_value=object()))
            media = SimpleNamespace(tracks=[pending, pending])
            d._bind_qobuz_occurrences(queued, media)
            self.assertIsNone(await media.tracks[0].resolve())
            self.assertIsNotNone(await media.tracks[1].resolve())
            pending.resolve.assert_awaited_once()
            with self.assertRaises(d._IncompleteCollectionError):
                d._require_complete_collection(queued, media)
            second = str(Path(root) / "three.flac")
            Path(second).write_bytes(b"second")
            queued["written_files"] = [second]
            queued["completed_occurrences"].append({"id": "a", "path": second})
            d._require_complete_collection(queued, media)
            self.assertEqual(queued["completed_track_count"], 2)
            for changed in ([rows[1], rows[0], rows[2]], [rows[0], {"id": "gone"}, rows[2]]):
                with self.assertRaises(d.HTTPException):
                    await self.catalog(changed, "playlist", queued["_resume"])
            Path(path).write_bytes(b"user replacement")
            with self.assertRaises(d.HTTPException):
                d._collection_retry(item)
            self.assertEqual(Path(path).read_bytes(), b"user replacement")
