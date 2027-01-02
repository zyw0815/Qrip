"""Offline catalog, transaction and native audio regressions for issue #101."""
import asyncio
from contextlib import asynccontextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from apple_music import AppleMusicError
from apple_provider import (AppleMusicProvider, _gate, _publish, catalog_item,
    output_path, parse_url, pcm_hash, select_lossless, stream_specs, ffmpeg_path,
    lossless_variants, next_lossless_variant, variant_spec, _stream_profile, _transfer_receipt, collection_signature)


SONG = {"id": "1", "type": "songs", "attributes": {"name": "Song", "artistName": "Artist",
    "albumName": "Album", "releaseDate": "2020-01-01", "trackNumber": 1,
    "durationInMillis": 4000, "hasLyrics": False, "playParams": {"id": "1", "kind": "song"}}}
ALBUM = {"id": "2", "type": "albums", "attributes": {"name": "Album", "artistName": "Artist"},
    "relationships": {"tracks": {"data": [SONG]}}}


def candidate(rate, depth, bitrate=0, codec="alac-hires"):
    from test_apple_source_specs import initialization
    stream = SimpleNamespace(codec=SimpleNamespace(value=codec), audio_group=f"audio-alac-stereo-{rate}-{depth}", bitrate=bitrate)
    spec = stream_specs(stream)
    stream.get_init_segment = AsyncMock(return_value=initialization(*spec) if spec else None)
    return stream


class PolicyTests(unittest.TestCase):
    def test_frozen_bundle_ffmpeg_precedes_system_path(self):
        with tempfile.TemporaryDirectory() as temp:
            binary=Path(temp)/"audio-tools"/"ffmpeg";binary.parent.mkdir();binary.touch()
            with patch("apple_provider.sys.frozen",True,create=True),\
                 patch("apple_provider.sys._MEIPASS",temp,create=True),\
                 patch("apple_provider.sys.platform","darwin"),\
                 patch.dict("os.environ",{},clear=True),\
                 patch("apple_provider.shutil.which",return_value="/system/ffmpeg"):
                self.assertEqual(ffmpeg_path(),str(binary))

    def test_explicit_ffmpeg_path_has_priority_and_windows_bundle_uses_exe(self):
        with patch.dict("os.environ",{"QRIP_FFMPEG":"/explicit/ffmpeg"}):
            self.assertEqual(ffmpeg_path(),"/explicit/ffmpeg")
        with tempfile.TemporaryDirectory() as temp:
            binary=Path(temp)/"audio-tools"/"ffmpeg.exe";binary.parent.mkdir();binary.touch()
            with patch("apple_provider.sys.frozen",True,create=True),\
                 patch("apple_provider.sys._MEIPASS",temp,create=True),\
                 patch("apple_provider.sys.platform","win32"),\
                 patch.dict("os.environ",{},clear=True):
                self.assertEqual(ffmpeg_path(),str(binary))

    def test_catalog_never_invents_exact_quality(self):
        result = catalog_item({**SONG, "attributes": {**SONG["attributes"], "audioTraits": ["hi-res-lossless"]}}, "track")
        self.assertIsNone(result["bit_depth"])
        self.assertIsNone(result["sampling_rate"])
        self.assertEqual(result["source"], "apple_music")

    def test_song_album_query_and_playlist_links(self):
        for url, expected in (
            ("https://music.apple.com/cn/song/title/123", ("track", "123")),
            ("https://music.apple.com/cn/album/title/123?i=456", ("track", "456")),
            ("https://music.apple.com/cn/album/title/123", ("album", "123")),
            ("https://music.apple.com/cn/playlist/name/pl." + "a"*32, ("playlist", "pl."+"a"*32)),
        ):
            with self.subTest(url=url):
                self.assertEqual(parse_url(url), expected)

    def test_unsupported_and_lookalike_urls(self):
        for url in ("https://music.apple.com.evil.invalid/cn/song/123", "https://music.apple.com/cn/artist/123", "file:///tmp/123"):
            with self.subTest(url=url), self.assertRaises(AppleMusicError):
                parse_url(url)

    def test_quality_upper_limits_not_upsampling(self):
        streams = [candidate(44, 16), candidate(48, 24), candidate(96, 24), candidate(192, 24), candidate(384, 24)]
        for quality, rate in ((0,44100), (1,96000), (2,192000)):
            with self.subTest(quality=quality):
                self.assertEqual(stream_specs(select_lossless(streams, quality))[0], rate)
        self.assertIs(select_lossless(streams[:1], 2), streams[0])

    def test_both_depth_and_rate_caps_apply(self):
        streams = [candidate(44, 24), candidate(48, 16)]
        with self.assertRaises(AppleMusicError):
            select_lossless(streams, 0)
        self.assertIs(select_lossless(streams, 1), streams[1])

    def test_aac_unknown_groups_and_invalid_quality_are_rejected(self):
        for stream in (candidate(44, 16, codec="aac"), SimpleNamespace(codec=SimpleNamespace(value="alac"), audio_group=None)):
            with self.assertRaises(AppleMusicError):
                select_lossless([stream], 2)
        for value in (True, -1, 3, "2"):
            with self.assertRaises(AppleMusicError):
                select_lossless([], value)

    def test_next_native_variant_skips_aliases_and_never_invents_a_tier(self):
        streams=[candidate(192,24,100),candidate(192,24,200),candidate(48,24),candidate(44,16)]
        unique=lossless_variants(streams,2)
        self.assertEqual([stream_specs(x) for x in unique],[(192000,24),(48000,24),(44100,16)])
        self.assertIs(unique[0],streams[1])
        self.assertEqual(variant_spec(next_lossless_variant(streams,2,variant_spec(unique[0]))),
            {"codec":"alac","bit_depth":24,"sample_rate":48000})
        self.assertIsNone(next_lossless_variant(streams,0,{"codec":"alac","bit_depth":16,"sample_rate":44100}))

    def test_lower_variant_cannot_raise_either_dimension_or_exceed_original_cap(self):
        streams=[candidate(192,24),candidate(48,24),candidate(44,16),candidate(44,16,codec="aac")]
        next_stream=next_lossless_variant(streams,2,{"codec":"alac","bit_depth":16,"sample_rate":96000})
        self.assertEqual(stream_specs(next_stream),(44100,16))
        self.assertEqual([stream_specs(x) for x in lossless_variants(streams,1)],[(48000,24),(44100,16)])

    def test_transfer_evidence_uses_emitted_not_retried_network_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"source";path.write_bytes(b"full")
            progress=SimpleNamespace(total_bytes=4,emitted_bytes=4,downloaded_bytes=400,completed_parts=2,total_parts=2)
            receipt=_transfer_receipt({"expected_bytes":4,"length_basis":"manifest_ranges"},progress,path,True,"temari")
            self.assertIs(receipt["complete"],True)
            progress.total_bytes=None
            unknown=_transfer_receipt({"expected_bytes":None,"length_basis":"unknown"},progress,path,True,"temari")
            self.assertIsNone(unknown["complete"])
            progress.completed_parts=1
            self.assertIs(_transfer_receipt({"expected_bytes":4},progress,path,True,"temari")["complete"],False)
            self.assertIs(_transfer_receipt({"expected_bytes":4},progress,path,False,"temari")["complete"],False)

    def test_nested_template_and_actual_quality_placeholders(self):
        root = Path(tempfile.gettempdir()).resolve()
        result = output_path(root, {**SONG["attributes"], "id":"1"},
            {"folder_format":"{albumartist}/{title} ({year}) [{bit_depth}-{sampling_rate}]", "track_format":"{tracknumber:02d}. {title}"},
            ".m4a", {"sample_rate":96000,"bit_depth":24})
        self.assertEqual(result.relative_to(root).as_posix(), "Artist/Album (2020) [24-96]/01. Song.m4a")

    def test_untrusted_metadata_cannot_create_path_components(self):
        root = Path(tempfile.gettempdir()).resolve()
        result = output_path(root, {"artistName":"../../bad", "albumName":"outside/thing", "name":"../song"}, {}, ".m4a")
        self.assertTrue(result.resolve().is_relative_to(root))
        self.assertEqual(len(result.relative_to(root).parts),2)

    def test_folder_traversal_and_format_attribute_access_rejected(self):
        for options in ({"folder_format":"../escape"}, {"folder_format":"/absolute"},
                        {"track_format":"{artist.__class__}"}, {"track_format":"{title!r}"}, {"track_format":"{title:99999}"}):
            with self.subTest(options=options), self.assertRaises(AppleMusicError):
                output_path(Path("/tmp/root"), SONG["attributes"],options,".m4a")

    def test_symlink_escape_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/"root"
            root.mkdir()
            try:
                (root/"Album").symlink_to(Path(temp), target_is_directory=True)
            except OSError as error:
                if getattr(error, 'winerror', None) == 1314:
                    self.skipTest('Windows symlink creation requires a privilege unavailable to this user')
                raise
            with self.assertRaises(AppleMusicError):
                output_path(root, SONG["attributes"], {"folder_format":"Album"}, ".m4a")

    def test_publication_rolls_back_all_replacements_on_io_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); stage=root/"stage"; stage.mkdir(); backup=stage/"backup"; backup.mkdir()
            dest1=root/"one.m4a"; dest1.write_bytes(b"original")
            source1=stage/"one"; source1.write_bytes(b"new-one")
            source2=stage/"two"; source2.write_bytes(b"new-two")
            import os
            original_replace=os.replace
            def replacement(source,dest):
                if source == source2:raise OSError("test I/O failure")
                return original_replace(source,dest)
            with patch("apple_provider.os.replace",side_effect=replacement), self.assertRaises(OSError):
                _publish([(source1,dest1),(source2,root/"new"/"two.m4a")],root,backup)
            self.assertEqual(dest1.read_bytes(),b"original")
            self.assertFalse((root/"new").exists())


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider=AppleMusicProvider()
        self.api=SimpleNamespace(storefront="cn", get_song=AsyncMock(return_value={"data":[SONG]}),
            get_album=AsyncMock(return_value={"data":[ALBUM]}), get_playlist=AsyncMock(return_value={"data":[ALBUM]}),
            get_search_results=AsyncMock(), get_extended_api_data=AsyncMock(), aclose=AsyncMock())
        self.provider.api=self.api

    async def asyncTearDown(self):
        await self.provider.close()

    async def test_search_pagination_shape_and_unknown_total(self):
        self.api.get_search_results.return_value={"results":{"songs":{"data":[SONG],"next":"/next"}}}
        result=await self.provider.search("Song","track",20)
        self.assertEqual((result["total"],result["has_more"]),(22,True))
        self.assertTrue(result["total_is_estimate"])
        self.api.get_search_results.assert_awaited_once_with("Song",types="songs",limit=20,offset=20)

    async def test_search_validation(self):
        for query, kind, offset in (("x","station",0),("x","track",-1),("","track",0)):
            with self.assertRaises(AppleMusicError):await self.provider.search(query,kind,offset)
        self.api.get_search_results.assert_not_awaited()

    async def test_tracks_follow_all_pages_and_keep_order(self):
        first={**ALBUM,"relationships":{"tracks":{"data":[SONG],"next":"/next"}}}
        second={**SONG,"id":"3"}
        self.api.get_album.return_value={"data":[first]}
        self.api.get_extended_api_data.return_value={"data":[second]}
        result=await self.provider.tracks("2","album")
        self.assertEqual([row["id"] for row in result["tracks"]],["1","3"])

    async def test_repeated_cursor_fails_instead_of_looping(self):
        page={"data":[SONG],"next":"/next"}
        self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":page}}]}
        self.api.get_extended_api_data.return_value=page
        with self.assertRaises(AppleMusicError) as caught:await self.provider.tracks("2","album")
        self.assertEqual(caught.exception.code,"invalid_pagination")
        self.api.get_extended_api_data.assert_awaited_once()

    async def test_external_pagination_hosts_are_rejected_before_request(self):
        for cursor in ("https://evil.invalid/next", "//evil.invalid/next", "http://amp-api.music.apple.com/next", "https://user@amp-api.music.apple.com/next"):
            self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG],"next":cursor}}}]}
            with self.subTest(cursor=cursor),self.assertRaises(AppleMusicError):
                await self.provider.tracks("2","album")
        self.api.get_extended_api_data.assert_not_awaited()

    async def test_unauthenticated_catalog_calls_do_not_make_network_requests(self):
        self.provider.api=None
        for function in (lambda:self.provider.search("x","track"),lambda:self.provider.resolve("https://music.apple.com/cn/song/1"),lambda:self.provider.tracks("2","album")):
            with self.assertRaises(AppleMusicError):await function()
        self.api.get_song.assert_not_awaited()
        self.api.get_album.assert_not_awaited()
        self.api.get_search_results.assert_not_awaited()

    async def test_track_count_limit_is_explicit_not_silent_truncation(self):
        self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG]*10001}}}]}
        with self.assertRaises(AppleMusicError) as caught:await self.provider.tracks("2","album")
        self.assertEqual(caught.exception.code,"collection_too_large")

    async def test_resolve_single_track_and_album(self):
        single=await self.provider.resolve("https://music.apple.com/cn/album/title/2?i=1")
        album=await self.provider.resolve("https://music.apple.com/cn/album/title/2")
        self.assertEqual((single["type"],single["data"]["id"]),("track","1"))
        self.assertEqual(album["type"],"album")

    async def test_id_path_injection_is_rejected_before_requests(self):
        with self.assertRaises(AppleMusicError):await self.provider.tracks("../x","album")
        self.api.get_album.assert_not_awaited()

    async def test_paused_gate_keeps_event_loop_free_and_cancels(self):
        pause,cancel=asyncio.Event(),asyncio.Event();pause.set()
        task=asyncio.create_task(_gate(pause,cancel))
        await asyncio.sleep(.02)
        self.assertFalse(task.done())
        cancel.set()
        with self.assertRaises(asyncio.CancelledError):await task

    async def _fake_download(self, raw, directory, quality, options, item, pause, cancel, completed):
        path=directory/"fake.m4a";path.write_bytes(b"verified-fixture")
        return path,{"codec":"alac","sample_rate":44100,"bit_depth":16,"channels":2,"duration":4,"size":16,"pcm_sha256":"0"*64,"selected_codec":"alac-lossless"},None

    async def test_apple_catalog_does_not_stack_retries_or_repeat_proxy_auth_rejection(self):
        import httpx
        from gamdl.api.exceptions import GamdlTransportError
        from gamdl.api import AppleMusicApi
        from gamdl.transport import ApiHttpClient
        from httpx_retries import Retry
        for error, expected in [(httpx.ConnectError('reset'), 3), (httpx.ProxyError('407 refused'), 1),
                                (httpx.ProxyError('proxy reset'), 4)]:
            calls = []
            def fail(request):
                calls.append(request.method)
                raise error
            async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
                http = ApiHttpClient('apple_music', client=client)
                credentials = SimpleNamespace(developer_token='fixture', media_user_token=None)
                self.provider.api = AppleMusicApi(http, credentials, 'us', 'en')
                item = {'item_id': 'apple_music:track:1', 'source_id': '1', 'media_type': 'track', 'quality': 2}
                with tempfile.TemporaryDirectory() as temp, patch.object(Retry, 'asleep', new=AsyncMock()), \
                        patch('catalog_retry.DELAYS', (.01, .01, .01)), self.assertRaises(GamdlTransportError):
                    await self.provider.download_item(item, {'download_folder': temp}, asyncio.Event(), asyncio.Event())
                self.assertEqual(calls, ['GET'] * expected)
                self.assertNotIn('reconnect_attempt', item)

    async def test_catalog_proxy_reset_recovers_only_failed_page_before_publication(self):
        import httpx
        from gamdl.api import AppleMusicApi
        from gamdl.transport import ApiHttpClient
        from apple_download_diagnostics import observe_download_requests
        paths = []
        item = {'item_id': 'apple_music:album:2', 'source_id': '2', 'media_type': 'album', 'quality': 2}

        def serve(request):
            paths.append(request.url.path)
            if len(paths) == 1:
                return httpx.Response(200, json={'data': [{**ALBUM, 'relationships': {
                    'tracks': {'data': [], 'next': '/v1/catalog/us/albums/2/tracks'}}}]})
            if len(paths) == 2:
                raise httpx.ProxyError('temporary tunnel reset')
            return httpx.Response(200, json={'data': [SONG]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            http = ApiHttpClient('apple_music', client=client)
            observe_download_requests(http)
            credentials = SimpleNamespace(developer_token='fixture', media_user_token=None)
            self.provider.api = AppleMusicApi(http, credentials, 'us', 'en')
            with tempfile.TemporaryDirectory() as temp, patch.object(
                    self.provider, '_download_song', side_effect=self._fake_download) as publish:
                await self.provider.download_item(item, {'download_folder': temp}, asyncio.Event(), asyncio.Event())
                self.assertTrue(item['publication_complete'])
                publish.assert_awaited_once()
        self.assertEqual(paths, ['/v1/catalog/us/albums/2'] + ['/v1/catalog/us/albums/2/tracks'] * 2)
        self.assertNotIn('reconnect_attempt', item)

    async def test_repeated_download_atomically_replaces_and_records_only_its_files(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(self.provider,"_download_song",side_effect=self._fake_download):
            root=Path(temp); destination=output_path(root,SONG["attributes"],{},".m4a")
            destination.parent.mkdir();destination.write_bytes(b"old-original")
            unrelated=root/"unrelated.flac";unrelated.write_bytes(b"keep")
            item={"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":2}
            await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
            self.assertEqual(destination.read_bytes(),b"verified-fixture")
            self.assertTrue(item["publication_complete"])
            self.assertEqual(item["written_files"],{str(destination.resolve())})
            self.assertEqual(unrelated.read_bytes(),b"keep")
            self.assertFalse(list(root.glob(".qrip-apple-*")))

    async def test_cancel_second_track_does_not_replace_existing_first_track(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); destination=output_path(root,SONG["attributes"],{},".m4a")
            destination.parent.mkdir();destination.write_bytes(b"original")
            calls=0
            async def fake(*args):
                nonlocal calls
                calls+=1
                if calls==2:raise asyncio.CancelledError()
                return await self._fake_download(*args)
            self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG,{**SONG,"id":"3"}]}}}]}
            with patch.object(self.provider,"_download_song",side_effect=fake):
                with self.assertRaises(asyncio.CancelledError):
                    await self.provider.download_item({"item_id":"apple_music:album:2","source_id":"2","media_type":"album","quality":2},
                        {"download_folder":temp},asyncio.Event(),asyncio.Event())
            self.assertEqual(destination.read_bytes(),b"original")
            self.assertFalse(list(root.glob(".qrip-apple-*")))

    async def test_playlist_literal_name_directory_and_duplicate_occurrences(self):
        name="../{artist.__class__}/Playlist"
        playlist={"id":"pl."+"a"*32,"type":"playlists","attributes":{"name":name},
            "relationships":{"tracks":{"data":[SONG,SONG]}}}
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            item={"item_id":"apple_music:playlist:"+playlist["id"],"source_id":playlist["id"],"media_type":"playlist","quality":2}
            with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,[SONG,SONG]))),\
                 patch.object(self.provider,"_download_song",side_effect=self._fake_download):
                await self.provider.download_item(item,{"download_folder":temp,"folder_format":"{unknown}","track_format":"{title}"},asyncio.Event(),asyncio.Event())
            paths=[Path(row["path"]) for row in item["files"]]
            self.assertEqual(len(set(paths)),2)
            self.assertEqual(paths[0].parent,paths[1].parent)
            self.assertEqual(len(paths[0].relative_to(root).parts),2)
            self.assertIn("{artist.__class__}",paths[0].parent.name)
            self.assertTrue(paths[1].name.endswith("[2].m4a"))

    async def test_playlist_file_template_uses_renumbered_positions(self):
        playlist={"id":"pl."+"a"*32,"type":"playlists","attributes":{"name":"My Playlist"}}
        with tempfile.TemporaryDirectory() as temp:
            item={"item_id":"apple_music:playlist:"+playlist["id"],"source_id":playlist["id"],"media_type":"playlist","quality":2}
            with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,[SONG,SONG]))),\
                 patch.object(self.provider,"_download_song",side_effect=self._fake_download):
                await self.provider.download_item(item,{"download_folder":temp,"track_format":"{tracknumber:02d}. {title}"},asyncio.Event(),asyncio.Event())
            self.assertEqual([Path(row["path"]).name for row in item["files"]],["01. Song.m4a","02. Song.m4a"])
            self.assertEqual({Path(row["path"]).parent.name for row in item["files"]},{"My Playlist"})

    async def test_transient_failure_retries_same_track_without_aac(self):
        with tempfile.TemporaryDirectory() as temp:
            calls=0
            async def fake(*args):
                nonlocal calls
                calls+=1
                if calls<3:raise _temporary_error()
                return await self._fake_download(*args)
            item={"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":1}
            with patch.object(self.provider,"_download_song",side_effect=fake):
                await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
            self.assertEqual(calls,3)
            self.assertEqual(item["files"][0]["codec"],"alac")

    async def test_single_deterministic_failures_keep_code_without_redundant_retries(self):
        for code in ("lossless_unavailable","invalid_id","unsupported_media","invalid_template","ffmpeg_missing"):
            with self.subTest(code=code),tempfile.TemporaryDirectory() as temp:
                failure=AppleMusicError(code,"secret=not-for-output; https://signed.invalid/token")
                item={"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":0}
                with patch.object(self.provider,"_download_song",new=AsyncMock(side_effect=failure)) as transfer:
                    with self.assertRaises(AppleMusicError) as caught:
                        await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
                self.assertEqual(caught.exception.code,code)
                self.assertEqual(transfer.await_count,1)
                self.assertNotIn("secret",str(caught.exception))
                self.assertNotIn("secret",str(item["failed_tracks"]))
                self.assertEqual(item["written_files"],set())

    async def test_single_transient_or_verification_failure_retries_three_times_and_keeps_code(self):
        for code in ("connection_failed","quality_mismatch","audio_verification_failed"):
            with self.subTest(code=code),tempfile.TemporaryDirectory() as temp:
                item={"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":2}
                with patch.object(self.provider,"_download_song",new=AsyncMock(side_effect=AppleMusicError(code,"secret"))) as transfer:
                    with self.assertRaises(AppleMusicError) as caught:
                        await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
                self.assertEqual(caught.exception.code,code)
                self.assertEqual(transfer.await_count,3)
                self.assertNotIn("secret",str(caught.exception))

    async def test_unavailable_occurrences_only_skip_typed_catalog_errors(self):
        from gamdl.media.exceptions import MediaNotFoundError, MediaNotStreamableError, StreamNotAvailableError
        for kind in ("playlist", "album"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                calls = []
                async def transfer(raw, *args):
                    calls.append(raw["qrip_occurrence_key"])
                    index = int(raw["qrip_occurrence_key"].split(":")[-1])
                    if index == 2:
                        raise MediaNotStreamableError("not for display")
                    if index == 4:
                        raise MediaNotFoundError("not for display")
                    return await self._fake_download(raw, *args)
                item = {"item_id": "a", "media_type": kind, "quality": 2}
                with patch.object(self.provider, "_track_records", return_value=(ALBUM, [SONG] * 4)), \
                     patch.object(self.provider, "_download_song", side_effect=transfer):
                    await self.provider.download_item(item, {"download_folder": folder, "max_parallel_tracks": 5},
                                                      asyncio.Event(), asyncio.Event())
                self.assertCountEqual(calls, ["a:1", "a:2", "a:3", "a:4"])
                self.assertEqual(item["skipped_tracks"], [{"position": i, "title": "Song"} for i in (2, 4)])
                self.assertEqual(item["completed_track_count"], 2)
                self.assertEqual(len(set(row["path"] for row in item["files"])), 2)
                self.assertNotIn("failed_tracks", item)
        for failure, expected in ((MediaNotStreamableError, "collection_unavailable"),
                                  (StreamNotAvailableError, "collection_incomplete"),
                                  (TimeoutError, "collection_incomplete")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                item = {"item_id": "2", "media_type": "album", "quality": 2}
                with patch.object(self.provider, "_download_song", side_effect=failure("private")), \
                     self.assertRaises(AppleMusicError) as error:
                    await self.provider.download_item(item, {"download_folder": folder}, asyncio.Event(), asyncio.Event())
                self.assertEqual(error.exception.code, expected)
                self.assertEqual(bool(item.get("skipped_tracks")), expected == "collection_unavailable")
                self.assertFalse(list(Path(folder).iterdir()))

    async def test_partial_retry_preserves_duplicates_and_rechecks_disk_and_order(self):
        import download as d
        records = [SONG, SONG, {**SONG, "id": "3"}]
        with tempfile.TemporaryDirectory() as folder:
            options = {"download_folder": folder, "track_format": "{title}"}
            base = {"item_id": "2", "source": "apple_music", "media_type": "playlist", "quality": 2}
            item = dict(base, _recovery_source_context="fixture")
            async def partial(raw, *args):
                if raw["qrip_occurrence_key"] == "2:2":
                    raise AppleMusicError("lossless_unavailable", "No matching quality")
                return await self._fake_download(raw, *args)
            with patch.object(self.provider, "_track_records", return_value=(ALBUM, records)), \
                 patch.object(self.provider, "_download_song", side_effect=partial), self.assertRaises(AppleMusicError):
                await self.provider.download_item(item, options, asyncio.Event(), asyncio.Event())
            resume = d._collection_retry(item)
            first, third = [Path(row["path"]) for row in item["files"]]
            original = first.stat()
            with patch.object(self.provider, "_track_records", return_value=(ALBUM, records[::-1])), \
                 patch.object(self.provider, "_download_song") as transfer, self.assertRaises(AppleMusicError) as changed:
                await self.provider.download_item(dict(base, _resume=resume), options, asyncio.Event(), asyncio.Event())
            self.assertEqual(changed.exception.code, "recovery_context_changed")
            transfer.assert_not_called()
            retry = dict(base, _resume=resume)
            with patch.object(self.provider, "_track_records", return_value=(ALBUM, records)), \
                 patch.object(self.provider, "_download_song", side_effect=self._fake_download) as transfer:
                await self.provider.download_item(retry, options, asyncio.Event(), asyncio.Event())
            transfer.assert_awaited_once()
            self.assertEqual(transfer.await_args.args[0]["qrip_occurrence_key"], "2:2")
            self.assertEqual([row["id"] for row in retry["files"]], ["1", "1", "3"])
            self.assertEqual(len(retry["written_files"]), 3)
            self.assertEqual(first.stat().st_mtime_ns, original.st_mtime_ns)
            third.write_bytes(b"changed by user")
            with patch.object(self.provider, "_track_records", return_value=(ALBUM, records)), \
                 patch.object(self.provider, "_download_song") as transfer, self.assertRaises(AppleMusicError):
                await self.provider.download_item(dict(base, _resume=resume), options, asyncio.Event(), asyncio.Event())
            transfer.assert_not_called()
            self.assertEqual(third.read_bytes(), b"changed by user")

    async def test_failed_collection_keeps_verified_tracks_and_reports_failed_ids(self):
        self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG,{**SONG,"id":"3"}]}}}]}
        with tempfile.TemporaryDirectory() as temp:
            async def fake(raw,*args):
                if raw["id"]=="3":raise _temporary_error()
                return await self._fake_download(raw,*args)
            item={"item_id":"apple_music:album:2","source_id":"2","media_type":"album","quality":2}
            with patch.object(self.provider,"_download_song",side_effect=fake),self.assertRaises(AppleMusicError):
                await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
            self.assertEqual(len(item["written_files"]),1)
            self.assertEqual(item["failed_tracks"][0]["id"],"3")


def _temporary_error():return AppleMusicError("connection_failed","Synthetic connection failure.")


class QualityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider=AppleMusicProvider()
        self.api=SimpleNamespace(storefront="cn",get_song=AsyncMock(return_value={"data":[SONG]}),
            get_album=AsyncMock(return_value={"data":[ALBUM]}),get_playlist=AsyncMock(return_value={"data":[ALBUM]}),
            get_extended_api_data=AsyncMock(),aclose=AsyncMock())
        self.provider.api=self.api

    async def asyncTearDown(self):
        await self.provider.close()

    async def settle(self,item_id="1",kind="track",status=None):
        for _ in range(200):
            result=await self.provider.quality(item_id,kind)
            if status and result["quality_status"]==status:return result
            if not status and result["quality_status"] not in {"pending","partial"}:return result
            await asyncio.sleep(.005)
        self.fail("Quality probe did not settle")

    async def test_single_manifest_highest_is_independent_of_download_ceiling(self):
        from gamdl.media import Song
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[candidate(44,16),candidate(96,24),candidate(192,24)])):
            first=await self.provider.quality("1","track")
            self.assertEqual(first["quality_status"],"pending")
            self.assertIsNone(first["bit_depth"])
            result=await self.settle()
        self.assertEqual((result["bit_depth"],result["sampling_rate"]),(24,192))
        self.assertEqual((result["checked_tracks"],result["total_tracks"]),(1,1))
        self.assertEqual(result["quality_source"],"initialization")

    async def test_collection_tracks_have_their_own_specs_and_partial_progress(self):
        from gamdl.media import Song
        second={**SONG,"id":"3"};release=asyncio.Event()
        self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG,second]}}}]}
        async def streams(song,**_kwargs):
            if song.id=="3":await release.wait()
            return [candidate(44,16)] if song.id=="1" else [candidate(96,24)]
        with patch.object(Song,"get_streams",new=streams):
            await self.provider.quality("2","album")
            partial=await self.settle("2","album","partial")
            self.assertEqual((partial["checked_tracks"],partial["total_tracks"]),(1,2))
            self.assertEqual(partial["tracks"][0]["sampling_rate"],44.1)
            self.assertIsNone(partial["tracks"][1]["sampling_rate"])
            release.set();complete=await self.settle("2","album","complete")
        self.assertEqual([row["sampling_rate"] for row in complete["tracks"]],[44.1,96])
        self.assertEqual(complete["sampling_rate"],96)
        expanded=await self.provider.tracks("2","album")
        self.assertEqual([row["sampling_rate"] for row in expanded["tracks"]],[44.1,96])

    async def test_playlist_duplicate_ids_share_one_probe_but_preserve_occurrences(self):
        from gamdl.media import Song
        playlist_id="pl."+"a"*32
        self.api.get_playlist.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG,SONG]}}}]}
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[candidate(44,16)])) as probe:
            result=await self.settle(playlist_id,"playlist","complete")
        self.assertEqual(result["total_tracks"],2)
        self.assertEqual([row["id"] for row in result["tracks"]],["1","1"])
        self.assertEqual(probe.await_count,1)

    async def test_failed_manifest_is_unknown_without_catalog_trait_substitution(self):
        from gamdl.media import Song
        self.api.get_song.return_value={"data":[{**SONG,"attributes":{**SONG["attributes"],"audioTraits":["hi-res-lossless"]}}]}
        with patch.object(Song,"get_streams",new=AsyncMock(side_effect=RuntimeError("secret signed URL"))):
            result=await self.settle()
        self.assertEqual(result["quality_status"],"unknown")
        self.assertIsNone(result["bit_depth"])
        self.assertNotIn("secret",str(result))

    async def test_no_alac_manifest_is_unavailable(self):
        from gamdl.media import Song
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[candidate(44,16,codec="aac")])):
            result=await self.settle()
        self.assertEqual(result["quality_status"],"unavailable")
        self.assertIsNone(result["sampling_rate"])

    async def test_quality_is_cached_and_ttl_expiration_requeries(self):
        from gamdl.media import Song
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[candidate(44,16)])) as probe:
            await self.settle();await self.provider.quality("1")
            self.assertEqual(probe.await_count,1)
            cached=self.provider._quality_cache["1"]
            self.provider._quality_cache["1"]=(0,cached[1])
            await self.settle()
            self.assertEqual(probe.await_count,2)

    async def test_close_invalidates_cache_and_cancels_pending_session_jobs(self):
        from gamdl.media import Song
        entered=asyncio.Event();release=asyncio.Event()
        async def streams(_song,**_kwargs):
            entered.set();await release.wait();return [candidate(192,24)]
        with patch.object(Song,"get_streams",new=streams):
            await self.provider.quality("1");await entered.wait()
            await self.provider.close();release.set();await asyncio.sleep(0)
        self.assertFalse(self.provider._quality_cache)
        self.assertFalse(self.provider._quality_song_jobs)
        self.assertIsNone(self.provider.api)
        self.provider.api=self.api
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[candidate(44,16)])):
            result=await self.settle()
        self.assertEqual(result["sampling_rate"],44.1)

    async def test_manifest_queries_wait_for_download_and_are_serial(self):
        from gamdl.media import Song
        active=0;peak=0
        async def streams(_song,**_kwargs):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            await asyncio.sleep(.005)
            active-=1
            return [candidate(44,16)]
        with patch.object(Song,"get_streams",new=streams):
            async with self.provider._lock:
                for i in range(1,8):await self.provider.quality(str(i))
                await asyncio.sleep(.02)
                self.api.get_song.assert_not_awaited()
            for _ in range(200):
                if len(self.provider._quality_cache)==7:break
                await asyncio.sleep(.005)
        self.assertEqual(peak,1)
        self.assertEqual(len(self.provider._quality_cache),7)

    async def test_unauthenticated_or_invalid_ids_start_no_jobs(self):
        self.provider.api=None
        with self.assertRaises(AppleMusicError):await self.provider.quality("1")
        self.provider.api=self.api
        with self.assertRaises(AppleMusicError):await self.provider.quality("../x")
        self.api.get_song.assert_not_awaited()
        self.assertFalse(self.provider._quality_song_jobs)

    async def test_collection_partial_does_not_overwrite_unknown_track_specs(self):
        from gamdl.media import Song
        second={**SONG,"id":"3"}
        self.api.get_album.return_value={"data":[{**ALBUM,"relationships":{"tracks":{"data":[SONG,second]}}}]}
        async def streams(song,**_kwargs):
            if song.id=="3":raise RuntimeError("not available")
            return [candidate(192,24)]
        with patch.object(Song,"get_streams",new=streams):
            for _ in range(200):
                result=await self.provider.quality("2","album")
                if result["checked_tracks"]==2:break
                await asyncio.sleep(.005)
        self.assertEqual(result["quality_status"],"partial")
        self.assertEqual(result["tracks"][0]["sampling_rate"],192)
        self.assertIsNone(result["tracks"][1]["sampling_rate"])
        self.assertEqual(result["tracks"][1]["quality_status"],"unknown")


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider=AppleMusicProvider()
        self.provider.api=SimpleNamespace(storefront="cn",get_song=AsyncMock(return_value={"data":[SONG]}),
            get_album=AsyncMock(),get_playlist=AsyncMock(),aclose=AsyncMock())
        self.original=candidate(192,24,100)
        self.lower=candidate(48,24,100)

    async def asyncTearDown(self):await self.provider.close()

    def context(self,key="1:1",fault="original_ambiguity"):
        variant=variant_spec(self.original)
        evidence=[{"attempt_id":str(index),"variant":variant,"fault_class":fault,"stage":"original",
            "postprocess_untouched":True,"failure_signature":"alac_sample_invalid","tools_healthy":True,
            "strict_decode":"media_invalid","raw_sha256":"1"*64,"audio_sha256":"2"*64,
            "fingerprint_complete":True,"raw_fingerprint_complete":True,"transfer_complete":None,
            "source_certain":False,"plaintext_certain":False} for index in range(3)]
        return {"key":key,"id":"1","title":"Song","cap":2,"session_epoch":self.provider._quality_epoch,
            "from":variant,"profile":_stream_profile(self.original),"attempts":evidence,
            "collection_signature":collection_signature([SONG]),"collection_size":1}

    def item(self,fault="original_ambiguity"):
        return {"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":2,
            "_recovery_context":{"1:1":self.context(fault=fault)}}

    async def test_ambiguous_encrypted_audio_only_offers_a_real_confirmation_step(self):
        from gamdl.media import Song
        from quality_recovery import assess_recovery
        item=self.item()
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,candidate(192,24,200),self.lower])):
            choices=await self.provider.recovery_candidates(item,{})
        self.assertEqual(len(choices),1)
        self.assertEqual(choices[0]["to"],variant_spec(self.lower))
        self.assertEqual(assess_recovery(item["_recovery_context"]["1:1"]["attempts"])["mode"],"confirmation")
        self.assertNotIn("url",str(choices).lower())

    async def test_operational_faults_never_request_any_lower_candidate(self):
        from gamdl.media import Song
        for fault in ("network","http","auth","license","decryption","runtime","tool","io","permission","unsupported","metadata","postprocess","conversion","validator_disagreement"):
            with self.subTest(fault=fault),patch.object(Song,"get_streams",new=AsyncMock()) as probe:
                self.assertEqual(await self.provider.recovery_candidates(self.item(fault),{}),[])
                probe.assert_not_awaited()

    async def test_unknown_or_incomplete_evidence_cannot_create_an_offer(self):
        from gamdl.media import Song
        item=self.item();item["_recovery_context"]["1:1"]["attempts"][0]["tools_healthy"]=False
        with patch.object(Song,"get_streams",new=AsyncMock()) as probe:
            self.assertEqual(await self.provider.recovery_candidates(item,{}),[])
            probe.assert_not_awaited()

    async def test_floor_or_missing_next_variant_does_not_guess_cd_or_aac(self):
        from gamdl.media import Song
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,candidate(192,24,300),candidate(44,16,codec="aac")])):
            self.assertEqual(await self.provider.recovery_candidates(self.item(),{}),[])

    async def test_session_change_and_candidate_change_invalidate_confirmation(self):
        from gamdl.media import Song
        item=self.item()
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,self.lower])):
            choices=await self.provider.recovery_candidates(item,{})
            self.assertTrue(await self.provider.validate_recovery(item,{},choices))
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,candidate(44,16)])):
            self.assertFalse(await self.provider.validate_recovery(item,{},choices))
        self.provider._quality_epoch+=1
        with patch.object(Song,"get_streams",new=AsyncMock()) as probe:
            self.assertFalse(await self.provider.validate_recovery(item,{},choices))
            probe.assert_not_awaited()

    async def test_changed_lower_source_profile_invalidates_same_spec_offer(self):
        from gamdl.media import Song,StreamOrigin
        item=self.item()
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,self.lower])):
            choices=await self.provider.recovery_candidates(item,{})
        replacement=candidate(48,24);replacement.origin=StreamOrigin.ASSET_ENHANCED_HLS
        with patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,replacement])):
            self.assertFalse(await self.provider.validate_recovery(item,{},choices))

    async def test_collection_reordering_or_duplicate_count_change_invalidates_offer(self):
        from gamdl.media import Song
        playlist_id="pl."+"a"*32;second={**SONG,"id":"3"}
        records=[SONG,second,SONG]
        item=self.item();item.update(source_id=playlist_id,media_type="playlist",item_id="apple_music:playlist:"+playlist_id)
        context=self.context(f"{playlist_id}:1")
        context.update(collection_signature=collection_signature(records),collection_size=3)
        item["_recovery_context"]={context["key"]:context}
        playlist={"id":playlist_id,"type":"playlists","attributes":{"name":"Playlist"}}
        with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,records))),\
             patch.object(Song,"get_streams",new=AsyncMock(return_value=[self.original,self.lower])):
            choices=await self.provider.recovery_candidates(item,{})
            self.assertEqual(len(choices),1)
        for changed in ([second,SONG,SONG],[SONG,second],[SONG,SONG,second]):
            with self.subTest(changed=[row["id"] for row in changed]),\
                 patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,changed))),\
                 patch.object(Song,"get_streams",new=AsyncMock()) as probe:
                self.assertFalse(await self.provider.validate_recovery(item,{},choices))
                probe.assert_not_awaited()

    async def test_confirmed_queue_rechecks_fresh_collection_before_any_transfer(self):
        playlist_id="pl."+"a"*32;second={**SONG,"id":"3"};records=[SONG,second]
        item=self.item();item.update(source_id=playlist_id,media_type="playlist",item_id="apple_music:playlist:"+playlist_id)
        key=f"{playlist_id}:1";context=self.context(key)
        context.update(collection_signature=collection_signature(records),collection_size=2,candidate_profile=_stream_profile(self.lower))
        item["_recovery_context"]={key:context}
        item["_recovery_overrides"]={key:{"from":context["from"],"to":variant_spec(self.lower),"reason_code":"original_audio_ambiguous","mode":"confirmed"}}
        with tempfile.TemporaryDirectory() as temp,\
             patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(ALBUM,[second,SONG]))),\
             patch.object(self.provider,"_download_song",new=AsyncMock()) as transfer:
            with self.assertRaises(AppleMusicError) as error:
                await self.provider.download_item(item,{"download_folder":temp},asyncio.Event(),asyncio.Event())
            self.assertEqual(error.exception.code,"recovery_context_changed")
            transfer.assert_not_awaited()

    def test_occurrence_context_refuses_another_catalog_id_even_at_same_spec(self):
        item=self.item()
        with self.assertRaises(AppleMusicError) as error:
            self.provider._select_attempt_source([self.original,self.lower],{**SONG,"id":"3","qrip_occurrence_key":"1:1"},item,2)
        self.assertEqual(error.exception.code,"recovery_context_changed")

    async def test_confirmed_failure_cannot_offer_another_automatic_step(self):
        from gamdl.media import Song
        item=self.item();item["_recovery_context"]["1:1"]["confirmed_attempted"]=True
        with patch.object(Song,"get_streams",new=AsyncMock()) as probe:
            self.assertEqual(await self.provider.recovery_candidates(item,{}),[])
            probe.assert_not_awaited()

    def test_original_retries_stay_on_selected_profile_even_when_higher_appears(self):
        raw={**SONG,"qrip_occurrence_key":"1:1"};item=self.item()
        lower_context=item["_recovery_context"]["1:1"]
        lower_context["from"]=variant_spec(self.lower);lower_context["profile"]=_stream_profile(self.lower)
        selected,_=self.provider._select_attempt_source([self.original,self.lower],raw,item,2)
        self.assertIs(selected,self.lower)

    def test_confirmed_override_targets_only_its_duplicate_occurrence(self):
        item=self.item();item["_recovery_context"]["1:2"]=self.context("1:2")
        item["_recovery_context"]["1:2"]["candidate_profile"]=_stream_profile(self.lower)
        item["_recovery_overrides"]={"1:2":{"from":variant_spec(self.original),"to":variant_spec(self.lower),
            "reason_code":"original_audio_ambiguous","mode":"confirmed"}}
        first,_=self.provider._select_attempt_source([self.original,self.lower],{**SONG,"qrip_occurrence_key":"1:1"},item,2)
        second,_=self.provider._select_attempt_source([self.original,self.lower],{**SONG,"qrip_occurrence_key":"1:2"},item,2)
        self.assertIs(first,self.original);self.assertIs(second,self.lower)

    def test_unconfirmed_or_out_of_cap_override_is_rejected(self):
        item=self.item();item["_recovery_overrides"]={"1:1":{"from":variant_spec(self.original),"to":variant_spec(self.lower),
            "reason_code":"original_audio_ambiguous","mode":"automatic"}}
        with self.assertRaises(AppleMusicError):
            self.provider._select_attempt_source([self.original,self.lower],{**SONG,"qrip_occurrence_key":"1:1"},item,2)

    async def test_raw_compatibility_quirk_with_valid_original_is_not_recovery(self):
        from quality_recovery import assess_recovery
        item=self.item();context=item["_recovery_context"]["1:1"]
        context["attempts"]=[]
        with tempfile.TemporaryDirectory() as temp:
            raw=Path(temp)/"source";raw.write_bytes(b"synthetic raw compatibility fixture")
            probe={"raw_sha256":"1"*64,"audio_sha256":"2"*64,"tools_healthy":True,"strict_decode":"media_invalid",
                "fingerprint_complete":True,"raw_fingerprint_complete":True}
            with patch("quality_recovery.probe_media",new=AsyncMock(return_value=probe)):
                for index in range(3):
                    await self.provider._record_source_attempt(item,context,{"attempt_id":str(index),"variant":context["from"],
                        "strict_decode":"passed","integrity":"valid","fault_class":"none","compatibility_result":"same_spec_passed"},raw)
        self.assertFalse(assess_recovery(context["attempts"])["eligible"])


class FixtureHandler(SimpleHTTPRequestHandler):
    slow=False
    def log_message(self,*_args):pass
    def copyfile(self,source,output):
        try:
            while block:=source.read(16384):
                output.write(block);output.flush()
                if self.slow:time.sleep(.02)
        except (BrokenPipeError,ConnectionResetError):pass


@unittest.skipUnless(shutil.which("ffmpeg"),"FFmpeg required for generated audio fixtures")
class NativeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory();cls.fixtures=Path(cls.directory.name)
        for rate,fmt in ((44100,"s16p"),(96000,"s32p"),(192000,"s32p")):
            subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",f"anoisesrc=sample_rate={rate}:duration=4:seed=3",
                "-c:a","alac","-sample_fmt",fmt,"-movflags","+empty_moov+default_base_moof+skip_trailer","-frag_duration","250000",str(cls.fixtures/f"{rate}.mp4")],check=True)

    @classmethod
    def tearDownClass(cls):cls.directory.cleanup()

    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        # Keep synthetic audio fixtures offline even when playback tags are sparse.
        lookup = patch("apple_tags.TrackTagLookup._fetch", new=AsyncMock(return_value={}))
        lookup.start()
        self.addCleanup(lookup.stop)
        # Missing song genres can now request the identity-matched album (#149).
        self.provider=AppleMusicProvider();self.provider.api=SimpleNamespace(storefront="cn",aclose=AsyncMock(),
            get_song=AsyncMock(),get_playlist=AsyncMock(),get_album=AsyncMock(side_effect=lambda ident:
                {"data":[{"id":str(ident),"type":"albums","attributes":{}}]}))

    async def asyncTearDown(self):
        await self.provider.close();self.temp.cleanup()

    @asynccontextmanager
    async def fixture(self,rate=44100,slow=False,claimed_rate=None,verified_specs=None):
        from gamdl.media import HttpStream,Song,SongCodec
        from gamdl.download import Tags
        handler=type("Handler",(FixtureHandler,),{"slow":slow})
        server=ThreadingHTTPServer(("127.0.0.1",0),partial(handler,directory=str(self.fixtures)))
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.02});thread.start()
        stream=HttpStream(f"http://127.0.0.1:{server.server_port}/{rate}.mp4",codec=SongCodec.ALAC_LOSSLESS if rate==44100 else SongCodec.ALAC_HIRES)
        stream.audio_group=f"audio-alac-stereo-{claimed_rate or rate}-{16 if rate==44100 else 24}"
        if verified_specs is not None:
            stream._qrip_native_specs = verified_specs
        try:
            with patch.object(Song,"get_streams",new=AsyncMock(return_value=[stream])),\
                 patch.object(Song,"get_cover",new=AsyncMock(return_value=None)),\
                 patch("gamdl.download.tag_resolver.TagResolver.get_tags",new=AsyncMock(return_value=Tags(title="Fixture",artist="Offline",album="Album",composer="Composer",isrc="TEST123"))):
                yield
        finally:
            await asyncio.to_thread(server.shutdown);thread.join();server.server_close()

    def item(self,quality=2):return {"item_id":"apple_music:track:1","source_id":"1","media_type":"track","quality":quality}

    async def download(self,quality=2,flac=False):
        item=self.item(quality)
        with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
            await self.provider.download_item(item,{"download_folder":str(self.root),"apple_flac":flac},asyncio.Event(),asyncio.Event())
        return item

    async def test_catalog_fallback_in_album_writes_zero_and_infers_disc_total_without_disc_lookup(self):
        from gamdl.download.exceptions import TagResolutionError
        from mutagen.mp4 import MP4

        self.provider.api.storefront = 'kr'
        album = {**ALBUM, 'attributes': {**ALBUM['attributes'], 'trackCount': 1, 'genreNames': ['Pop']}}
        song = {**SONG, 'attributes': {**SONG['attributes'], 'discNumber': 1, 'artistName': '유덕화'}}
        item = {**self.item(), 'source_id': '2', 'item_id': 'apple_music:album:2', 'media_type': 'album'}
        async def fetch(lookup, batch):
            self.assertEqual((lookup.storefront, batch), ('kr', ('1',)))
            return {'1': {'collectionId': 2, 'trackExplicitness': 'notExplicit'}}
        async with self.fixture():
            with patch.object(self.provider, '_track_records', new=AsyncMock(return_value=(album, [song]))), \
                    patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=TagResolutionError('fixture'))), \
                    patch('apple_tags.TrackTagLookup._fetch', new=fetch):
                await self.provider.download_item(item, {'download_folder': str(self.root)}, asyncio.Event(), asyncio.Event())
        audio = MP4(next(self.root.rglob('*.m4a')))
        self.assertEqual((audio['rtng'], audio['disk'], audio['©ART']), ([0], [(1, 1)], ['유덕화']))

    async def test_actual_alac_16bit_44100_decode_matches_source(self):
        async with self.fixture():item=await self.download(0)
        result=item["files"][0]
        self.assertEqual((result["codec"],result["sample_rate"],result["bit_depth"]),("alac",44100,16))
        self.assertEqual(result["pcm_sha256"],await pcm_hash(self.fixtures/"44100.mp4"))

    async def test_busy_context_http_recovers_without_redownloading_before_real_audio_publication(self):
        import httpx
        import apple_worker
        from gamdl.api.wrapper import WrapperApi
        from gamdl.stream import Streamer
        from test_apple_worker import native_http_fixture
        enter = Streamer.__aenter__
        for flac in (False, True):
            async with native_http_fixture() as (url, state), httpx.AsyncClient(trust_env=False) as client:
                apple_worker.install_client(client, url)
                wrapper = await WrapperApi.create(base_url=url, client=client)
                # Generated unencrypted audio exercises the actual transfer,
                # mux/tag/strict-decode/publication path. Inject the synthetic
                # native context exchange at transfer entry, not real DRM.
                async def enter_with_context(streamer):
                    await wrapper.get_context('1', 'skd://fixture-content-key')
                    return await enter(streamer)
                self.provider.wrapper = wrapper
                try:
                    async with self.fixture():
                        with patch.object(Streamer, '__aenter__', new=enter_with_context), \
                                patch.multiple(apple_worker, RETRY_DELAY=.005, MAX_RETRY_DELAY=.01):
                            item = await self.download(quality=2, flac=flac)
                    self.assertEqual(item['_download_attempt'], 1)
                    actual = item['files'][0]
                    self.assertTrue(actual['verified'])
                    self.assertEqual(actual['codec'], 'flac' if flac else 'alac')
                    self.assertEqual(actual['pcm_sha256'], await pcm_hash(self.fixtures/'44100.mp4'))
                    self.assertEqual(state.calls.count('/key'), 3)
                    self.assertEqual(apple_worker.snapshot(url)['recent'][-1]['busy_retries'], 2)
                    self.assertFalse(list(self.root.glob('.qrip-apple-*')))
                finally:
                    self.provider.wrapper = None
                    await wrapper.aclose()

    async def test_optional_lyrics_and_cover_failures_do_not_redownload_valid_audio(self):
        from gamdl.media import Song
        from gamdl.media.exceptions import GamdlMediaError
        raw={**SONG,'attributes':{**SONG['attributes'],'hasLyrics':True}}
        for flac in (False,True):
            item=self.item();lyrics=AsyncMock(side_effect=TimeoutError('private lyrics URL'))
            async with self.fixture():
              with patch.object(Song,'get_lyrics',new=lyrics),\
                   patch.object(Song,'get_cover',new=AsyncMock(side_effect=GamdlMediaError('private cover URL'))),\
                   patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(raw,[raw]))):
                await self.provider.download_item(item,{'download_folder':str(self.root),'apple_flac':flac},asyncio.Event(),asyncio.Event())
            actual=item['files'][0]
            self.assertTrue(actual['verified'])
            self.assertEqual(actual['pcm_sha256'],await pcm_hash(self.fixtures/'44100.mp4'))
            self.assertEqual({row['code'] for row in actual['warnings']},{'lyrics_unavailable','artwork_unavailable'})
            self.assertNotIn('private',str(actual['warnings']))
            lyrics.assert_awaited_once()
            self.assertEqual(item['_download_attempt'],1)

    async def test_existing_lyrics_are_preserved_without_another_request(self):
        from gamdl.media import Song
        from gamdl.download import Tags
        from mutagen.mp4 import MP4
        raw={**SONG,'attributes':{**SONG['attributes'],'hasLyrics':True}}
        lyrics=AsyncMock(side_effect=AssertionError('existing lyrics must be kept'));item=self.item()
        async with self.fixture():
          with patch.object(Song,'get_lyrics',new=lyrics),\
               patch('gamdl.download.TagResolver.get_tags',new=AsyncMock(return_value=Tags(title='Song',artist='Artist',album='Album',lyrics='Existing lyrics'))),\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(raw,[raw]))):
            await self.provider.download_item(item,{'download_folder':str(self.root),'embed_cover':False},asyncio.Event(),asyncio.Event())
        self.assertEqual(MP4(item['files'][0]['path'])['\xa9lyr'],['Existing lyrics'])
        self.assertFalse(item['files'][0].get('warnings'))
        lyrics.assert_not_awaited()

    async def test_invalid_artwork_bytes_leave_verified_audio_without_bad_cover(self):
        from gamdl.media import Song
        from mutagen.mp4 import MP4
        cover=SimpleNamespace(get_cover_bytes=AsyncMock(return_value=b'<html>not artwork</html>'))
        item=self.item()
        async with self.fixture():
          with patch.object(Song,'get_cover',new=AsyncMock(return_value=cover)),\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(SONG,[SONG]))):
            await self.provider.download_item(item,{'download_folder':str(self.root),'save_artwork':True},asyncio.Event(),asyncio.Event())
        self.assertTrue(item['files'][0]['verified'])
        self.assertNotIn('covr',MP4(item['files'][0]['path']))
        self.assertFalse(list(self.root.rglob('cover.jpg')))
        self.assertEqual([row['code'] for row in item['files'][0]['warnings']],['artwork_unavailable'])

    async def test_missing_song_cover_uses_explicit_related_album_artwork(self):
        from io import BytesIO
        from PIL import Image
        from gamdl.media import Cover
        from mutagen.mp4 import MP4
        image=BytesIO();Image.new('RGB',(3,3),'purple').save(image,format='JPEG')
        data=image.getvalue();cover=SimpleNamespace(get_cover_bytes=AsyncMock(return_value=data))
        album={**ALBUM,'attributes':{**ALBUM['attributes'],'artwork':{'url':'https://artwork.invalid/album.jpg'}}}
        raw={**SONG,'relationships':{'albums':{'data':[album]}}};item=self.item()
        async with self.fixture():
          with patch.object(Cover,'from_metadata',return_value=cover) as resolve,\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(raw,[raw]))):
            await self.provider.download_item(item,{'download_folder':str(self.root)},asyncio.Event(),asyncio.Event())
        self.assertEqual(bytes(MP4(item['files'][0]['path'])['covr'][0]),data)
        self.assertFalse(item['files'][0].get('warnings'))
        resolve.assert_called_once_with(album['attributes']['artwork'])

    async def test_related_album_lookup_is_shared_and_playlist_tags_still_win(self):
        from mutagen.mp4 import MP4
        raw={**SONG,'relationships':{'albums':{'data':[{'id':'2','type':'albums'}]}}}
        second={**raw,'id':'3'}
        album={**ALBUM,'attributes':{**ALBUM['attributes'],'artistName':'Album Artist','trackCount':12,'copyright':'Copyright','isCompilation':False}}
        lookup=AsyncMock(return_value=album)
        playlist={'id':'pl.'+'a'*32,'type':'playlists','attributes':{'name':'Playlist'}}
        item={'item_id':'apple_music:playlist:'+playlist['id'],'source_id':playlist['id'],'media_type':'playlist','quality':2}
        async with self.fixture():
          with patch.object(self.provider,'_metadata',new=lookup),\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(playlist,[raw,second]))):
            await self.provider.download_item(item,{'download_folder':str(self.root),'embed_cover':False},asyncio.Event(),asyncio.Event())
        lookup.assert_awaited_once_with('2','album')
        for index,row in enumerate(item['files'],1):
            tags=MP4(row['path'])
            self.assertEqual(tags['aART'],['Album Artist'])
            self.assertEqual(tags['\xa9alb'],['Playlist'])
            self.assertEqual(tags['trkn'],[(index,2)])
            self.assertFalse(row.get('warnings'))

    async def test_optional_lyrics_authentication_failure_still_fails_download(self):
        from gamdl.media import Song
        from gamdl.api.exceptions import GamdlAuthenticationError
        raw={**SONG,'attributes':{**SONG['attributes'],'hasLyrics':True}}
        item=self.item();lyrics=AsyncMock(side_effect=GamdlAuthenticationError('private',status_code=401))
        async with self.fixture():
          with patch.object(Song,'get_lyrics',new=lyrics),\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(raw,[raw]))):
            with self.assertRaises(AppleMusicError) as caught:
                await self.provider.download_item(item,{'download_folder':str(self.root)},asyncio.Event(),asyncio.Event())
        self.assertEqual(caught.exception.code,'authentication_failed')
        self.assertFalse(list(self.root.rglob('*.m4a')))
        lyrics.assert_awaited_once()

    async def test_tag_writer_disk_failure_is_not_an_optional_metadata_notice(self):
        import errno
        from gamdl.muxer import Muxer
        item=self.item()
        async with self.fixture():
          with patch.object(Muxer,'tag',side_effect=OSError(errno.ENOSPC,'disk full')),\
               patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(SONG,[SONG]))):
            with self.assertRaises(AppleMusicError):
                await self.provider.download_item(item,{'download_folder':str(self.root)},asyncio.Event(),asyncio.Event())
        self.assertFalse(list(self.root.rglob('*.m4a')))
        self.assertEqual(item['failed_tracks'][0]['diagnostic']['reason'],'storage')

    async def test_24bit_96khz_original_not_upsampled(self):
        async with self.fixture(96000):item=await self.download(1)
        self.assertEqual(item["files"][0]["bit_depth"],24)
        self.assertEqual(item["files"][0]["sample_rate"],96000)
        self.assertEqual(item["files"][0]["pcm_sha256"],await pcm_hash(self.fixtures/"96000.mp4"))

    async def test_24bit_192khz_original_not_upsampled(self):
        async with self.fixture(192000):item=await self.download(2)
        self.assertEqual(item["files"][0]["sample_rate"],192000)
        self.assertEqual(item["files"][0]["pcm_sha256"],await pcm_hash(self.fixtures/"192000.mp4"))

    async def test_flac_pcm_crc_and_tags(self):
        from mutagen.flac import FLAC
        from verify import verify_audio
        async with self.fixture(96000):item=await self.download(1,True)
        result=item["files"][0];path=Path(result["path"])
        self.assertEqual(result["codec"],"flac")
        self.assertIsNone(verify_audio(str(path),4))
        self.assertEqual(FLAC(path)["composer"],["Composer"])
        self.assertEqual(result["pcm_sha256"],await pcm_hash(self.fixtures/"96000.mp4"))

    async def test_embedded_and_external_cover_preserved_during_flac_conversion(self):
        from io import BytesIO
        from PIL import Image
        from gamdl.media import Song
        from mutagen.flac import FLAC
        image=BytesIO();Image.new("RGB",(3,3),"purple").save(image,format="JPEG")
        artwork=image.getvalue();cover=SimpleNamespace(get_cover_bytes=AsyncMock(return_value=artwork))
        item=self.item()
        async with self.fixture(44100):
          with patch.object(Song,"get_cover",new=AsyncMock(return_value=cover)),\
               patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
            await self.provider.download_item(item,{"download_folder":str(self.root),"apple_flac":True,
                "embed_cover":True,"embed_size":"small","save_artwork":True,"saved_max_width":600},asyncio.Event(),asyncio.Event())
        path=Path(item["files"][0]["path"])
        self.assertEqual(FLAC(path).pictures[0].data,artwork)
        self.assertEqual((path.parent/"cover.jpg").read_bytes(),artwork)
        self.assertIn(str(path.parent/"cover.jpg"),item["written_files"])
        cover.get_cover_bytes.assert_any_await(width=600,height=600,format="jpg")

    async def test_external_cover_can_be_saved_without_embedding(self):
        from io import BytesIO
        from PIL import Image
        from gamdl.media import Song
        from mutagen.mp4 import MP4
        image=BytesIO();Image.new("RGB",(3,3),"purple").save(image,format="JPEG")
        artwork=image.getvalue();cover=SimpleNamespace(get_cover_bytes=AsyncMock(return_value=artwork))
        item=self.item()
        async with self.fixture(44100):
          with patch.object(Song,"get_cover",new=AsyncMock(return_value=cover)),\
               patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
            await self.provider.download_item(item,{"download_folder":str(self.root),"embed_cover":False,
                "save_artwork":True,"saved_max_width":600},asyncio.Event(),asyncio.Event())
        path=Path(item["files"][0]["path"])
        self.assertNotIn("covr",MP4(path))
        self.assertEqual((path.parent/"cover.jpg").read_bytes(),artwork)

    async def test_catalog_upc_label_and_explicit_survive_both_formats(self):
        from mutagen.mp4 import MP4
        from mutagen.flac import FLAC
        raw={**SONG,"attributes":{**SONG["attributes"],"contentRating":"explicit"},
            "relationships":{"albums":{"data":[{"id":"2","attributes":{"upc":"123456789","recordLabel":"Test Label"}}]}}}
        for flac in (False,True):
            with self.subTest(flac=flac):
                item=self.item()
                async with self.fixture(44100):
                  with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(raw,[raw]))):
                    await self.provider.download_item(item,{"download_folder":str(self.root),"apple_flac":flac},asyncio.Event(),asyncio.Event())
                path=Path(item["files"][0]["path"])
                if flac:
                    audio=FLAC(path)
                    self.assertEqual(audio["UPC"],["123456789"])
                    self.assertEqual(audio["LABEL"],["Test Label"])
                    self.assertEqual(audio["EXPLICIT"],["1"])
                else:
                    audio=MP4(path)
                    self.assertEqual(bytes(audio["----:com.apple.iTunes:UPC"][0]),b"123456789")
                    self.assertEqual(bytes(audio["----:com.apple.iTunes:LABEL"][0]),b"Test Label")

    async def test_playlist_default_tag_overrides_and_cover_per_song_survive_both_formats(self):
        from io import BytesIO
        from PIL import Image
        from gamdl.media import Song
        from gamdl.download import Tags
        from mutagen.mp4 import MP4
        from mutagen.flac import FLAC
        images={}
        for media_id,color in (("1","purple"),("3","green")):
            image=BytesIO();Image.new("RGB",(3,3),color).save(image,format="JPEG")
            images[media_id]=image.getvalue()
        async def original_cover(song):
            return SimpleNamespace(get_cover_bytes=AsyncMock(return_value=images[song.id]))
        playlist={"id":"pl."+"a"*32,"type":"playlists","attributes":{"name":"Literal {name} Playlist"}}
        second={**SONG,"id":"3","attributes":{**SONG["attributes"],"albumName":"Another Album","trackNumber":9}}
        for flac in (False,True):
            item={"item_id":"apple_music:playlist:"+playlist["id"],"source_id":playlist["id"],"media_type":"playlist","quality":2}
            async with self.fixture(44100):
              with patch.object(Song,"get_cover",new=original_cover),\
                   patch("gamdl.download.tag_resolver.TagResolver.get_tags",new=AsyncMock(return_value=Tags(title="Fixture",artist="Offline",album="Source Album",track_number=9,track_total=20))),\
                   patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,[SONG,second]))):
                await self.provider.download_item(item,{"download_folder":str(self.root),"apple_flac":flac,"track_format":"{tracknumber:02d}. {title}"},asyncio.Event(),asyncio.Event())
            self.assertEqual({Path(row["path"]).parent.name for row in item["files"]},{"Literal {name} Playlist"})
            for index,row in enumerate(item["files"],1):
                if flac:
                    audio=FLAC(row["path"])
                    self.assertEqual(audio["album"],["Literal {name} Playlist"])
                    self.assertEqual(audio["albumsort"],["Literal {name} Playlist"])
                    self.assertEqual(audio["tracknumber"],[str(index)])
                    self.assertEqual(audio["tracktotal"],["2"])
                    self.assertEqual(audio.pictures[0].data,images[row["id"]])
                else:
                    audio=MP4(row["path"])
                    self.assertEqual(audio["\xa9alb"],["Literal {name} Playlist"])
                    self.assertEqual(audio["soal"],["Literal {name} Playlist"])
                    self.assertEqual(audio["trkn"],[(index,2)])
                    self.assertEqual(bytes(audio["covr"][0]),images[row["id"]])

    async def test_playlist_preserves_catalog_album_and_playback_track_numbers(self):
        from gamdl.download import Tags
        from mutagen.mp4 import MP4
        playlist={"id":"pl."+"a"*32,"type":"playlists","attributes":{"name":"Playlist"}}
        item={"item_id":"apple_music:playlist:"+playlist["id"],"source_id":playlist["id"],"media_type":"playlist","quality":2}
        async with self.fixture(44100):
          with patch("gamdl.download.tag_resolver.TagResolver.get_tags",new=AsyncMock(return_value=Tags(title="Fixture",artist="Offline",album="Original Album",track_number=9,track_total=20))),\
               patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,[SONG]))):
            await self.provider.download_item(item,{"download_folder":str(self.root),"set_playlist_to_album":False,"renumber_playlist_tracks":False},asyncio.Event(),asyncio.Event())
        path=Path(item["files"][0]["path"]);audio=MP4(path)
        self.assertEqual(path.parent.name,"Playlist")
        self.assertEqual(audio["\xa9alb"],[SONG["attributes"]["albumName"]])
        self.assertEqual(audio["soal"],audio["\xa9alb"])
        self.assertEqual(audio["trkn"],[(9,20)])

    async def test_rate_above_cap_is_not_published(self):
        async with self.fixture(192000):
            with self.assertRaises(AppleMusicError):await self.download(1)
        self.assertFalse(list(self.root.rglob("*.m4a")))
        self.assertFalse(list(self.root.glob(".qrip-apple-*")))

    async def test_actual_rate_must_match_confirmed_initialization(self):
        async with self.fixture(96000,claimed_rate=44100,verified_specs=(44100,24)):
            with self.assertRaises(AppleMusicError):await self.download(1)
        self.assertFalse(list(self.root.rglob("*.m4a")))

    async def test_collection_prepares_every_track_before_any_verification(self):
        records=[SONG,{**SONG,"id":"3"}];events=[]
        prepare=self.provider._download_song;verify=self.provider._verify_song
        async def preparing(raw,*args):
            events.append(("prepare",raw["id"]))
            return await prepare(raw,*args)
        async def verifying(staged,prepared,*args):
            events.append(("verify",prepared["attrs"]["id"]))
            return await verify(staged,prepared,*args)
        item={"item_id":"apple_music:album:2","source_id":"2","media_type":"album","quality":2}
        async with self.fixture(44100):
          with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(ALBUM,records))),\
               patch.object(self.provider,"_download_song",side_effect=preparing),\
               patch.object(self.provider,"_verify_song",side_effect=verifying):
            await self.provider.download_item(item,{"download_folder":str(self.root),"apple_flac":True},asyncio.Event(),asyncio.Event())
        self.assertEqual(events,[("prepare","1"),("prepare","3"),("verify","1"),("verify","3")])
        self.assertEqual((item["verification_checked"],item["verification_total"]),(2,2))
        self.assertTrue(all(row["verified"] for row in item["files"]))
        self.assertTrue(item["created_dirs"])
        self.assertEqual(item["download_root"],str(self.root.resolve()))

    async def test_collection_verification_redownloads_only_the_corrupt_track(self):
        records=[SONG,{**SONG,"id":"3"}];preparations=[];first=True
        prepare=self.provider._download_song;verify=self.provider._verify_song
        async def preparing(raw,*args):
            preparations.append(raw["id"])
            return await prepare(raw,*args)
        async def verifying(staged,prepared,*args):
            nonlocal first
            if prepared["attrs"]["id"]=="1" and first:
                first=False
                staged.write_bytes(b"intentionally-corrupted-fixture")
            return await verify(staged,prepared,*args)
        item={"item_id":"apple_music:album:2","source_id":"2","media_type":"album","quality":2}
        async with self.fixture(44100):
          with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(ALBUM,records))),\
               patch.object(self.provider,"_download_song",side_effect=preparing),\
               patch.object(self.provider,"_verify_song",side_effect=verifying):
            await self.provider.download_item(item,{"download_folder":str(self.root)},asyncio.Event(),asyncio.Event())
        self.assertEqual(preparations,["1","3","1"])
        self.assertEqual(len(item["files"]),2)
        self.assertEqual(item["verification_checked"],2)

    async def test_cancel_during_collection_verification_preserves_existing_outputs(self):
        records=[SONG,{**SONG,"id":"3"}];entered=asyncio.Event();release=asyncio.Event()
        destination=output_path(self.root.resolve(),SONG["attributes"],{},".m4a")
        destination.parent.mkdir(parents=True);destination.write_bytes(b"original-user-file")
        async def verifying(*_args):
            entered.set();await release.wait()
        item={"item_id":"apple_music:album:2","source_id":"2","media_type":"album","quality":2}
        async with self.fixture(44100):
          with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(ALBUM,records))),\
               patch.object(self.provider,"_verify_song",side_effect=verifying):
            task=asyncio.create_task(self.provider.download_item(item,{"download_folder":str(self.root)},asyncio.Event(),asyncio.Event()))
            try:
                await asyncio.wait_for(entered.wait(),5)
                self.assertEqual(item["tracks_downloaded"],2)
                self.assertEqual(item["phase"],"verifying")
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(destination.read_bytes(),b"original-user-file")
        self.assertFalse(list(self.root.glob(".qrip-apple-*")))

    @staticmethod
    def original_context(stream,key="1:1",cap=2,records=None):
        records=records or [SONG]
        return {"key":key,"id":"1","title":"Song","cap":cap,"session_epoch":0,
            "from":variant_spec(stream),"profile":_stream_profile(stream),"attempts":[],
            "collection_signature":collection_signature(records),"collection_size":len(records)}

    async def test_healthy_original_records_complete_raw_evidence_without_recovery(self):
        async with self.fixture(44100):item=await self.download(2)
        evidence=item["_recovery_context"]["1:1"]["attempts"][-1]
        self.assertIs(evidence["transfer_complete"],True)
        self.assertEqual(evidence["strict_decode"],"passed")
        self.assertEqual(evidence["compatibility_result"],"same_spec_passed")
        self.assertTrue(evidence["raw_fingerprint_complete"])
        self.assertTrue(evidence["fingerprint_complete"])
        self.assertNotIn("quality_recoveries",item)
        self.assertFalse(list(self.root.glob(".qrip-apple-*")))

    async def test_confirmed_next_original_flac_keeps_native_from_to_and_pcm(self):
        from gamdl.media import Song,HttpStream,SongCodec
        item=self.item(1)
        options={"download_folder":str(self.root),"apple_flac":True}
        before=dict(options)
        async with self.fixture(96000):
            original=Song.get_streams.return_value[0]
            lower=HttpStream(original.url.replace("96000.mp4","44100.mp4"),codec=SongCodec.ALAC_LOSSLESS)
            lower.audio_group="audio-alac-stereo-44100-16"
            context=self.original_context(original,cap=1)
            context["candidate_profile"]=_stream_profile(lower)
            item["_recovery_context"]={"1:1":context}
            item["_recovery_overrides"]={"1:1":{"from":variant_spec(original),"to":variant_spec(lower),
                "reason_code":"original_audio_ambiguous","mode":"confirmed"}}
            with patch.object(Song,"get_streams",new=AsyncMock(return_value=[original,lower])),\
                 patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
                await self.provider.download_item(item,options,asyncio.Event(),asyncio.Event())
        self.assertEqual(options,before)
        self.assertEqual(item["files"][0]["codec"],"flac")
        self.assertEqual(item["files"][0]["pcm_sha256"],await pcm_hash(self.fixtures/"44100.mp4"))
        recovery=item["quality_recoveries"][0]
        self.assertEqual(recovery["from"],{"codec":"alac","sample_rate":96000,"bit_depth":24})
        self.assertEqual(recovery["to"],{"codec":"alac","sample_rate":44100,"bit_depth":16})
        self.assertEqual(recovery["mode"],"confirmed")
        self.assertEqual(recovery["path"],item["files"][0]["path"])

    async def test_confirmed_bad_lower_does_not_cascade_to_a_further_variant(self):
        from gamdl.media import Song,HttpStream,SongCodec
        from apple_music import inspect_alac
        item=self.item(2);seen=[]
        async def bad_pcm(path):
            seen.append(inspect_alac(path)["sample_rate"])
            raise AppleMusicError("audio_verification_failed","Fault-injected local validator failure")
        async with self.fixture(192000):
            original=Song.get_streams.return_value[0]
            lower=HttpStream(original.url.replace("192000.mp4","96000.mp4"),codec=SongCodec.ALAC_HIRES);lower.audio_group="audio-alac-stereo-96000-24"
            further=HttpStream(original.url.replace("192000.mp4","44100.mp4"),codec=SongCodec.ALAC_LOSSLESS);further.audio_group="audio-alac-stereo-44100-16"
            item["_recovery_context"]={"1:1":{**self.original_context(original),"candidate_profile":_stream_profile(lower)}}
            item["_recovery_overrides"]={"1:1":{"from":variant_spec(original),"to":variant_spec(lower),
                "reason_code":"original_audio_ambiguous","mode":"confirmed"}}
            with patch.object(Song,"get_streams",new=AsyncMock(return_value=[original,lower,further])),\
                 patch("apple_provider.pcm_hash",side_effect=bad_pcm),\
                 patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
                with self.assertRaises(AppleMusicError):
                    await self.provider.download_item(item,{"download_folder":str(self.root)},asyncio.Event(),asyncio.Event())
        self.assertEqual(seen,[96000,96000,96000])
        self.assertFalse(item["recovery"]["eligible"])
        self.assertNotIn("quality_recoveries",item)
        self.assertFalse(list(self.root.rglob("*.m4a")))

    async def test_mixed_duplicate_playlist_only_confirmed_occurrence_uses_lower(self):
        from gamdl.media import Song,HttpStream,SongCodec
        from mutagen.mp4 import MP4
        playlist_id="pl."+"a"*32
        playlist={"id":playlist_id,"type":"playlists","attributes":{"name":"Recovery Playlist"}}
        item={"item_id":"apple_music:playlist:"+playlist_id,"source_id":playlist_id,"media_type":"playlist","quality":1}
        async with self.fixture(96000):
            original=Song.get_streams.return_value[0]
            lower=HttpStream(original.url.replace("96000.mp4","44100.mp4"),codec=SongCodec.ALAC_LOSSLESS);lower.audio_group="audio-alac-stereo-44100-16"
            item["_recovery_context"]={f"{playlist_id}:{index}":self.original_context(original,key=f"{playlist_id}:{index}",cap=1,records=[SONG,SONG]) for index in (1,2)}
            item["_recovery_context"][f"{playlist_id}:2"]["candidate_profile"]=_stream_profile(lower)
            item["_recovery_overrides"]={f"{playlist_id}:2":{"from":variant_spec(original),"to":variant_spec(lower),
                "reason_code":"repeated_truncation","mode":"confirmed"}}
            with patch.object(Song,"get_streams",new=AsyncMock(return_value=[original,lower])),\
                 patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(playlist,[SONG,SONG]))):
                await self.provider.download_item(item,{"download_folder":str(self.root),"track_format":"{tracknumber:02d}. {title}"},asyncio.Event(),asyncio.Event())
        self.assertEqual([row["sample_rate"] for row in item["files"]],[96000,44100])
        self.assertEqual(len(item["quality_recoveries"]),1)
        self.assertEqual(item["quality_recoveries"][0]["path"],item["files"][1]["path"])
        self.assertEqual([MP4(row["path"])["trkn"] for row in item["files"]],[[(1,2)],[(2,2)]])
        self.assertEqual({Path(row["path"]).parent.name for row in item["files"]},{"Recovery Playlist"})
        self.assertEqual((item["verification_checked"],item["verification_total"]),(2,2))

    async def test_pause_resume_and_cancel_do_not_block_loop_or_publish(self):
        async with self.fixture(192000,slow=True):
            item=self.item();pause,cancel=asyncio.Event(),asyncio.Event()
            with patch.object(self.provider,"_track_records",new=AsyncMock(return_value=(SONG,[SONG]))):
                task=asyncio.create_task(self.provider.download_item(item,{"download_folder":str(self.root)},pause,cancel))
                try:
                    for _ in range(150):
                        if item.get("downloaded",0)>0:break
                        await asyncio.sleep(.02)
                    self.assertFalse(task.done())
                    pause.set()
                    for _ in range(150):
                        if item.get("paused"):break
                        await asyncio.sleep(.02)
                    self.assertTrue(item.get("paused"))
                    held=item.get("downloaded",0);await asyncio.sleep(.15)
                    self.assertEqual(item.get("downloaded",0),held)
                    pause.clear();await asyncio.sleep(.1)
                    cancel.set();task.cancel()
                    with self.assertRaises(asyncio.CancelledError):await task
                    self.assertFalse(list(self.root.rglob("*.m4a")))
                    self.assertFalse(list(self.root.glob(".qrip-apple-*")))
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)



if __name__=="__main__":unittest.main()
