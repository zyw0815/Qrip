"""Actual container specs and signature-bounded completed-file cleanup (#101)."""
import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import download as d


class CompletedCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'music'
        self.root.mkdir()
        self.config = SimpleNamespace(session=SimpleNamespace(downloads=SimpleNamespace(folder=str(self.root))))
        self.patches = [patch.object(d, 'get_config', return_value=self.config), patch.object(d, '_active_item', None),
                        patch.object(d, '_completed', []), patch.object(d, '_downloading', {})]
        for mocked in self.patches:
            mocked.start()

    def tearDown(self):
        for mocked in reversed(self.patches):
            mocked.stop()
        self.temp.cleanup()

    def item(self, paths, source='qobuz'):
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'owned file')
        item = {'source': source, 'download_root': str(self.root), 'written_files': [str(path) for path in paths]}
        d._completed_snapshot(item)
        return item

    def test_both_sources_delete_owned_cover_and_nested_empty_directories_but_never_root(self):
        for source in ('qobuz', 'apple_music'):
            with self.subTest(source=source):
                artist = self.root / source
                album = artist / 'album'
                item = self.item([album / 'Disc 1/song.flac', album / 'cover.jpg'], source)
                (artist / '.DS_Store').write_bytes(b'\x00\x00\x00\x01Bud1' + b'\x00' * 32)
                d._delete_completed_files(item)
                self.assertFalse(artist.exists())
                self.assertTrue(self.root.is_dir())

    def test_user_content_and_metadata_lookalikes_are_not_deleted(self):
        album = self.root / 'album'
        item = self.item([album / 'song.flac'])
        (album / 'notes.txt').write_text('keep')
        d._delete_completed_files(item)
        self.assertEqual((album / 'notes.txt').read_text(), 'keep')
        item = self.item([album / 'song.flac'])
        (album / 'notes.txt').unlink()
        (album / '.DS_Store').write_text('This is a user file, not Finder metadata')
        d._delete_completed_files(item)
        self.assertTrue((album / '.DS_Store').exists())

    def test_replaced_and_active_files_survive_old_completion_cleanup(self):
        album = self.root / 'album'
        own, replaced, active = (album / name for name in ('own.flac', 'reused.flac', 'active.flac'))
        item = self.item([own, replaced, active])
        replacement = album / 'replacement'; replacement.write_bytes(b'new later download')
        replacement.replace(replaced)
        with patch.object(d, '_active_item', {'written_files': [str(active)], 'download_root': str(self.root)}):
            d._delete_completed_files(item)
        self.assertFalse(own.exists())
        self.assertEqual(replaced.read_bytes(), b'new later download')
        self.assertTrue(active.exists())
        self.assertTrue(album.exists())

    def test_resolving_active_task_protects_shared_collection_folder(self):
        album = self.root / 'album'
        item = self.item([album / 'song.flac'])
        active = {'task_folder': str(album), 'download_root': str(self.root), 'written_files': []}
        with patch.object(d, '_active_item', active):
            d._delete_completed_files(item)
        self.assertTrue((album / 'song.flac').exists())

    def test_changed_root_cleans_original_task_folder_not_either_root(self):
        album = self.root / 'artist/album'
        item = self.item([album / 'song.flac'])
        new_root = Path(self.temp.name) / 'new music'
        new_root.mkdir(); (new_root / 'other.flac').write_bytes(b'keep')
        self.config.session.downloads.folder = str(new_root)
        d._delete_completed_files(item)
        self.assertFalse((self.root / 'artist').exists())
        self.assertTrue(self.root.exists())
        self.assertEqual((new_root / 'other.flac').read_bytes(), b'keep')

    def test_newly_selected_nested_download_root_is_preserved(self):
        album = self.root / 'artist/album'
        item = self.item([album / 'song.flac'])
        self.config.session.downloads.folder = str(album)
        d._delete_completed_files(item)
        self.assertTrue(album.is_dir())
        self.assertTrue(self.root.is_dir())

    def test_symlink_retarget_and_outside_boundary_are_preserved(self):
        album = self.root / 'album'
        item = self.item([album / 'song.flac'])
        moved = self.root / 'moved'; album.rename(moved)
        try:
            album.symlink_to(moved, target_is_directory=True)
        except OSError as error:
            if getattr(error, 'winerror', None) == 1314:
                self.skipTest('Windows symlink creation requires a privilege unavailable to this user')
            raise
        d._delete_completed_files(item)
        self.assertEqual((moved / 'song.flac').read_bytes(), b'owned file')
        outside = Path(self.temp.name) / 'outside.flac'; outside.write_bytes(b'keep')
        item['completed_files'][str(outside)] = d._file_signature(str(outside))
        d._delete_completed_files(item)
        self.assertEqual(outside.read_bytes(), b'keep')

    def test_clear_without_delete_is_only_list_cleanup(self):
        item = self.item([self.root / 'album/song.flac'])
        with patch.object(d, '_completed', [item]):
            result = asyncio.run(d.clear_completed(d.ClearCompletedRequest(delete_files=False)))
            self.assertEqual(result['status'], 'cleared')
            self.assertFalse(d._completed)
        self.assertTrue((self.root / 'album/song.flac').exists())

    def clear(self, item):
        with patch.object(d, '_completed', [item]):
            result = asyncio.run(d.clear_completed(d.ClearCompletedRequest(delete_files=True)))
            return result, list(d._completed)

    def test_metadata_only_changes_allow_deletion_after_content_hash_check(self):
        for source in ('qobuz', 'apple_music'):
            with self.subTest(source=source):
                path = self.root / source / 'album/song.m4a'
                item = self.item([path], source)
                path.chmod(0o600 if path.stat().st_mode & 0o777 != 0o600 else 0o640)
                result, remaining = self.clear(item)
                self.assertEqual(result['status'], 'cleared')
                self.assertFalse(remaining); self.assertFalse(path.exists())
                self.assertFalse(path.parent.exists()); self.assertTrue(self.root.is_dir())

    def test_partial_unlink_failure_keeps_record_and_can_be_retried(self):
        good, locked = self.root / 'album/one.flac', self.root / 'album/two.m4a'
        item = self.item([good, locked], 'apple_music')
        unlink = d.os.unlink
        def remove(path):
            if os.fspath(path) == str(locked): raise PermissionError('private filesystem detail')
            return unlink(path)
        with patch.object(d.os, 'unlink', side_effect=remove):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(remaining, [item]); self.assertFalse(good.exists()); self.assertTrue(locked.exists())
        self.assertNotIn('private filesystem detail', str(result))
        row = next(row for row in item['cleanup']['files'] if row['path'] == str(locked))
        self.assertEqual(row['reason'], 'delete_failed')
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'cleared'); self.assertFalse(remaining)
        self.assertFalse(locked.parent.exists()); self.assertTrue(self.root.is_dir())

    def test_active_folder_retains_record_until_new_download_finishes(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        active = {'task_folders': [str(path.parent)], 'download_root': str(self.root), 'written_files': []}
        with patch.object(d, '_active_item', active):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertTrue(path.exists()); self.assertEqual(item['cleanup']['files'][0]['reason'], 'active_download')
        self.assertEqual(self.clear(item)[0]['status'], 'cleared'); self.assertFalse(path.parent.exists())

    def test_same_inode_size_and_restored_mtime_do_not_hide_content_edits(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        info = path.stat(); path.write_bytes(b'other file')
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(d._file_signature(str(path))[:4], item['completed_files'][str(path)][:4])
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertEqual(path.read_bytes(), b'other file')
        self.assertEqual(item['cleanup']['files'][0]['reason'], 'file_changed')

    def test_empty_folder_of_resolving_active_task_is_not_pruned(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); path.unlink()
        active = {'task_folders': [str(path.parent)], 'download_root': str(self.root), 'written_files': []}
        with patch.object(d, '_active_item', active):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertTrue(path.parent.is_dir())

    def test_matching_stat_does_not_bypass_content_verification(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        signature = item['completed_files'][str(path)]
        path.write_bytes(b'other file')
        # Windows Python 3.11 exposes creation time as ctime, so a same-size
        # edit with restored mtime can reproduce the entire saved signature.
        with patch.object(d, '_file_signature', return_value=signature):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertEqual(path.read_bytes(), b'other file')

    def test_matching_stat_with_failed_digest_recheck_keeps_file(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        with patch.object(d, '_completed_content_hash', return_value=None):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertTrue(path.is_file())

    def test_snapshot_without_digest_is_not_sufficient_to_delete(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); item.pop('_completed_hashes')
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertEqual(item['cleanup']['files'][0]['reason'], 'snapshot_missing')
        self.assertTrue(path.is_file())

    def test_replaced_file_with_identical_bytes_is_still_protected(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        replacement = path.with_suffix('.replacement'); replacement.write_bytes(path.read_bytes()); replacement.replace(path)
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item]); self.assertTrue(path.exists())

    def test_missing_ownership_snapshot_is_not_silently_forgotten(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); item['completed_files'].clear()
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item]); self.assertTrue(path.exists())
        self.assertEqual(item['cleanup']['files'][0]['reason'], 'snapshot_missing')

    def test_empty_directory_permission_failure_keeps_retryable_record(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); rmdir = d.os.rmdir
        def remove(directory):
            if os.fspath(directory) == str(path.parent): raise PermissionError('fixture denial')
            return rmdir(directory)
        with patch.object(d.os, 'rmdir', side_effect=remove):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item]); self.assertFalse(path.exists())
        self.assertTrue(item['cleanup']['directories'])
        self.assertEqual(self.clear(item)[0]['status'], 'cleared'); self.assertFalse(path.parent.exists())

    def test_shared_user_folder_can_remain_after_all_owned_files_are_deleted(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); user = path.parent / 'notes.txt'; user.write_text('keep')
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'cleared'); self.assertFalse(remaining); self.assertFalse(path.exists())
        self.assertEqual(user.read_text(), 'keep')

    def test_file_already_removed_is_success_and_still_cleans_empty_album(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); path.unlink()
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'cleared'); self.assertFalse(remaining); self.assertFalse(path.parent.exists())

    def test_failed_file_cleanup_can_be_dismissed_without_deleting_files(self):
        path = self.root / 'album/song.flac'; item = self.item([path]); path.write_bytes(b'user replacement')
        result, remaining = self.clear(item); self.assertTrue(remaining)
        with patch.object(d, '_completed', remaining):
            result = asyncio.run(d.clear_completed(d.ClearCompletedRequest(delete_files=False)))
            self.assertEqual(result['status'], 'cleared'); self.assertFalse(d._completed)
        self.assertEqual(path.read_bytes(), b'user replacement')

    def test_repeated_completed_downloads_sharing_one_path_clear_in_one_pass(self):
        path = self.root / 'album/song.m4a'; older = self.item([path], 'qobuz')
        path.write_bytes(b'newer completed download')
        newer = {'source': 'apple_music', 'download_root': str(self.root), 'written_files': [str(path)]}
        d._completed_snapshot(newer)
        with patch.object(d, '_completed', [older, newer]):
            result = asyncio.run(d.clear_completed(d.ClearCompletedRequest(delete_files=True)))
            self.assertEqual(result['status'], 'cleared'); self.assertFalse(d._completed)
        self.assertFalse(path.parent.exists()); self.assertTrue(self.root.is_dir())

    def test_finder_metadata_unlink_failure_keeps_the_album_retryable(self):
        path = self.root / 'album/song.m4a'; item = self.item([path], 'apple_music')
        metadata = path.parent / '.DS_Store'; metadata.write_bytes(b'\x00\x00\x00\x01Bud1' + b'\x00' * 24)
        unlink = d.os.unlink
        def remove(name):
            if os.fspath(name) == str(metadata): raise PermissionError('fixture lock')
            return unlink(name)
        with patch.object(d.os, 'unlink', side_effect=remove):
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item])
        self.assertTrue(metadata.exists()); self.assertFalse(path.exists())
        self.assertEqual(self.clear(item)[0]['status'], 'cleared'); self.assertFalse(path.parent.exists())

    def test_legacy_snapshot_without_hash_preserves_metadata_changed_files(self):
        path = self.root / 'album/song.m4a'; item = self.item([path]); item.pop('_completed_hashes')
        path.chmod(0o600 if path.stat().st_mode & 0o777 != 0o600 else 0o640)
        # Some Windows filesystems do not update ctime for chmod; inject the
        # metadata-only signature delta while keeping all bytes unchanged.
        signature = item['completed_files'][str(path)]
        item['completed_files'][str(path)] = (*signature[:4], signature[4] - 1)
        result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item]); self.assertTrue(path.exists())

    def test_digest_recheck_and_symlink_replacement_do_not_delete_changed_targets(self):
        path = self.root / 'album/song.flac'; item = self.item([path])
        with patch.object(d, '_completed_content_hash', return_value=None):
            path.chmod(0o600 if path.stat().st_mode & 0o777 != 0o600 else 0o640)
            original = item['completed_files'][str(path)]
            item['completed_files'][str(path)] = (*original[:4], original[4] - 1)
            result, remaining = self.clear(item)
        self.assertEqual(result['status'], 'partial'); self.assertEqual(remaining, [item]); self.assertTrue(path.exists())
        target = path.parent / 'user.flac'; target.write_bytes(b'keep user audio'); path.unlink()
        try:
            path.symlink_to(target)
        except OSError as error:
            if getattr(error, 'winerror', None) == 1314:
                self.skipTest('Windows symlink creation requires unavailable privilege')
            raise
        self.assertEqual(self.clear(item)[0]['status'], 'partial')
        self.assertTrue(path.is_symlink()); self.assertEqual(target.read_bytes(), b'keep user audio')


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is needed for local codec fixtures')
class ActualCompletedFileTests(unittest.TestCase):
    def test_flac_and_mp3_show_actual_specs_and_only_real_verified_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for codec, extension, arguments in (('flac', 'flac', ['-ar', '96000', '-sample_fmt', 's32']),
                                                  ('libmp3lame', 'mp3', ['-ar', '44100', '-b:a', '320k'])):
                target = root / ('fixture.' + extension)
                subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i', 'sine=duration=0.25',
                    '-c:a', codec, *arguments, '-metadata', 'title=Actual fixture title', '-metadata', 'artist=Actual artist',
                    str(target)], check=True, capture_output=True)
                item = {'source': 'qobuz', 'source_id': 'task', 'written_files': [str(target)], 'track_map': {str(target): '42'}}
                failures = d._verify_item(item, {'42': 0.25})
                self.assertEqual(failures, [])
                d._qobuz_completed_files(item)
                row = item['files'][0]
                self.assertEqual(row['source_id'], '42')
                self.assertEqual(row['title'], 'Actual fixture title')
                self.assertEqual(row['codec'], extension)
                self.assertEqual(row['sample_rate'], 96000 if extension == 'flac' else 44100)
                self.assertEqual(row['bit_depth'], 24 if extension == 'flac' else None)
                self.assertTrue(row['verified'])
                self.assertEqual(row['verification_status'], 'verified')
                self.assertEqual((item['verification_checked'], item['verification_total']), (1, 1))
                item.pop('verification_results')
                d._qobuz_completed_files(item)
                self.assertFalse(item['files'][0]['verified'])

    def test_completed_order_uses_real_disc_and_track_tags_with_unknown_stable_at_tail(self):
        from mutagen import File as audio_file
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for codec, extension in (("flac", "flac"), ("libmp3lame", "mp3")):
                with self.subTest(codec=extension):
                    fixture = root / ("source." + extension)
                    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.25",
                        "-c:a", codec, str(fixture)], check=True, capture_output=True)
                    # File names and transfer order deliberately contradict the
                    # tags, including renumbered playlist-style n/total values.
                    records = [("missing-disc", "2/12", None), ("disc2-track1", "1/12", "2/2"),
                               ("disc1-track3", "3/12", "1/2"), ("invalid-track", "13/12", "1/2"),
                               ("disc1-track1", "1/12", "1/2"), ("missing-track", None, "1/2"),
                               ("disc1-track2", "2/12", "1/2"), ("bad-disc", "4/12", "not-a-number")]
                    paths = []
                    for index, (title, track, disc) in enumerate(records):
                        target = root / (f"{len(records) - index:02d}-wrong-filename-{extension}." + extension)
                        shutil.copyfile(fixture, target)
                        audio = audio_file(target, easy=True)
                        audio["title"] = [title]
                        if track is not None:
                            audio["tracknumber"] = [track]
                        if disc is not None:
                            audio["discnumber"] = [disc]
                        audio.save()
                        paths.append(str(target))
                    item = {"written_files": paths, "track_map": {path: str(index) for index, path in enumerate(paths)}}
                    d._qobuz_completed_files(item)
                    rows = item["files"]
                    self.assertEqual([row["title"] for row in rows], ["disc1-track1", "disc1-track2", "disc1-track3", "disc2-track1",
                        "missing-disc", "invalid-track", "missing-track", "bad-disc"])
                    self.assertEqual([(row["disc_number"], row["track_number"]) for row in rows[:4]], [(1, 1), (1, 2), (1, 3), (2, 1)])
                    self.assertIsNone(rows[4]["disc_number"])
                    self.assertIsNone(rows[5]["track_number"])
                    self.assertTrue(all(not row["verified"] for row in rows))

    def test_renumbered_playlist_uses_global_track_position_not_source_disc(self):
        from mutagen import File as audio_file
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for codec, extension in (("flac", "flac"), ("libmp3lame", "mp3")):
                fixture = root / ("source." + extension)
                subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.25",
                    "-c:a", codec, str(fixture)], check=True, capture_output=True)
                paths = []
                for title, track, disc in (("third", "3/3", "2/4"), ("first", "1/3", "3/4"), ("second", "2/3", "1/4")):
                    target = root / (title + "." + extension); shutil.copyfile(fixture, target)
                    audio = audio_file(target, easy=True)
                    audio["title"] = [title]; audio["tracknumber"] = [track]; audio["discnumber"] = [disc]; audio.save()
                    paths.append(str(target))
                for renumber, expected in ((True, ["first", "second", "third"]), (False, ["third", "first", "second"]), (None, ["third", "first", "second"])):
                    with self.subTest(codec=extension, renumber=renumber):
                        item = {"media_type": "playlist", "renumber_playlist_tracks": renumber,
                            "written_files": paths, "track_map": {path: str(index) for index, path in enumerate(paths)}}
                        d._qobuz_completed_files(item)
                        self.assertEqual([row["title"] for row in item["files"]], expected)

    def test_unreadable_audio_looking_file_is_listed_as_unknown_not_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'broken.flac'; path.write_bytes(b'not audio')
            item = {'written_files': [str(path)], 'track_map': {str(path): '42'}}
            d._qobuz_completed_files(item)
            self.assertEqual(item['files'][0]['codec'], 'unknown')
            self.assertFalse(item['files'][0]['verified'])


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is needed for local codec fixtures')
class RealPlaylistWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def run_playlist(self, ids, *, catalog=None, skipped=(), failed_postprocess=(), download_errors=(), recover_transfer=(), recover_crc=()):
        from streamrip.config import Config
        from streamrip.media.playlist import Playlist, PendingPlaylistTrack
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / 'fixture.flac'
            subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i', 'sine=duration=0.25',
                '-c:a', 'flac', str(fixture)], check=True, capture_output=True)
            cfg = Config.defaults(); cfg.session.downloads.folder = str(root)
            client = SimpleNamespace(login=AsyncMock())
            if catalog is not None:
                client.source = "qobuz"
                client.get_metadata = AsyncMock(return_value={'name': 'Real Playlist', 'tracks': {'items': catalog}})
            folder = root / 'Real Playlist'
            item = {'item_id': 'playlist-test', 'source_id': 'playlist-test', 'source': 'qobuz',
                    'media_type': 'playlist', 'quality': 2, 'status': 'queued', 'total': 0}
            tracks = [PendingPlaylistTrack(str(track_id), client, cfg, str(folder), 'Real Playlist', index + 1, None)
                      for index, track_id in enumerate(ids)]
            media = Playlist('Real Playlist', cfg, client, tracks)
            self.assertFalse(hasattr(media, 'meta'))
            self.assertFalse(hasattr(media, 'folder'))
            attempts = {}
            async def resolve(pending):
                if pending.position in skipped:
                    return None  # Vendored Playlist.download intentionally swallows this.
                path = folder / f'{pending.position}.flac'
                track = SimpleNamespace(meta=SimpleNamespace(info=SimpleNamespace(id=pending.id), title=f'Track {pending.position}'),
                    download_path=str(path), folder=str(folder), position=pending.position)
                async def download():
                    attempts[pending.position] = attempts.get(pending.position, 0) + 1
                    destination = Path(track.download_path)
                    destination.parent.mkdir(exist_ok=True)
                    item.setdefault('written_files', []).append(str(destination))
                    item.setdefault('track_map', {})[str(destination)] = pending.id
                    if attempts[pending.position] == 1 and pending.position in recover_transfer:
                        destination.write_bytes(b'partial')
                        item.setdefault('transfer_errors', {})[str(destination)] = 'incomplete transfer'
                        raise d._IncompleteTransferError('incomplete transfer')
                    if attempts[pending.position] == 1 and pending.position in recover_crc:
                        destination.write_bytes(b'not a complete FLAC')
                    else:
                        shutil.copyfile(fixture, destination)
                    item.get('transfer_errors', {}).pop(str(destination), None)
                    if pending.position in download_errors:
                        item.setdefault('download_errors', {})[str(destination)] = 'network failed before rewriting an existing output'
                async def preprocess():
                    pass
                async def finalise():
                    await d._patched_track_postprocess(track)
                async def rip():
                    await download()
                    await finalise()
                track.preprocess = preprocess
                track.download = download
                track.postprocess = finalise
                track.rip = rip
                return track
            async def postprocess(track, *args, **kwargs):
                if track.position in failed_postprocess:
                    raise RuntimeError('tagging failed')
            completed, failed = [], []
            pending = d.PendingPlaylist if catalog is not None else lambda *_: SimpleNamespace(resolve=AsyncMock(return_value=media))
            with patch.object(d, 'get_config', return_value=cfg), patch.object(d, 'QobuzClient', return_value=client), \
                 patch.object(d, 'PendingPlaylist', new=pending), \
                 patch.object(PendingPlaylistTrack, 'resolve', new=resolve), \
                 patch.object(d, '_orig_track_postprocess', new=postprocess), \
                 patch.object(d, '_fetch_expected_durations', new=AsyncMock(return_value={str(tid): 0.25 for tid in ids})), \
                 patch('streamrip.media.playlist.progress.add_title'), patch('streamrip.media.playlist.progress.remove_title'), \
                 patch.object(d, 'remove_artwork_tempdirs'), patch.object(d, 'close_client', new=AsyncMock()), \
                 patch.object(d, '_download_queue', [item]), patch.object(d, '_downloading', {}), \
                 patch.object(d, '_completed', completed), patch.object(d, '_failed', failed), \
                 patch.object(d, '_pause_events', {}), patch.object(d, '_cancel_events', {}):
                worker = asyncio.create_task(d._download_worker())
                try:
                    async def wait():
                        while not completed and not failed:
                            await asyncio.sleep(0.01)
                    await asyncio.wait_for(wait(), timeout=5)
                    self.assertEqual(item['name'], 'Real Playlist')
                    if ids:
                        self.assertEqual(item['task_folder'], str(folder))
                    self.assertEqual(Path(item['download_root']), root.resolve())
                    return item, bool(completed), bool(failed)
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_actual_playlist_without_meta_completes_and_keeps_duplicate_occurrences(self):
        item, completed, failed = await self.run_playlist(['a', 'a', 'b'])
        self.assertTrue(completed); self.assertFalse(failed)
        self.assertEqual((item['expected_track_count'], item['completed_track_count']), (3, 3))
        self.assertEqual(len(item['files']), 3)
        self.assertTrue(all(row['verified'] for row in item['files']))

    async def test_missing_duplicate_occurrence_cannot_be_hidden_by_an_id_set(self):
        item, completed, failed = await self.run_playlist(['a', 'a', 'b'], skipped=(2,))
        self.assertFalse(completed); self.assertTrue(failed)
        self.assertEqual(item['error_code'], 'collection_incomplete')
        self.assertEqual(item['missing_tracks'], [{'id': 'a', 'count': 1}])
        self.assertEqual((item['expected_track_count'], item['completed_track_count']), (3, 2))

    async def test_zero_output_and_empty_playlist_are_not_false_success(self):
        for ids, skipped in ((['a', 'b'], (1, 2)), ([], ())):
            with self.subTest(ids=ids):
                item, completed, failed = await self.run_playlist(ids, skipped=skipped)
                self.assertFalse(completed); self.assertTrue(failed)
                self.assertEqual(item['error_code'], 'collection_incomplete')

    async def test_swallowed_postprocess_failure_or_old_output_after_network_failure_is_not_complete(self):
        for options in ({'failed_postprocess': (2,)}, {'download_errors': (2,)}):
            with self.subTest(options=options):
                item, completed, failed = await self.run_playlist(['a', 'b'], **options)
                self.assertFalse(completed); self.assertTrue(failed)
                self.assertEqual(item['completed_track_count'], 1)

    async def test_initial_transfer_or_integrity_failure_uses_existing_retry_then_completes(self):
        for options in ({'recover_transfer': (2,)}, {'recover_crc': (2,)}):
            with self.subTest(options=options):
                item, completed, failed = await self.run_playlist(['a', 'b'], **options)
                self.assertTrue(completed); self.assertFalse(failed)
                self.assertEqual(item['completed_track_count'], 2)
                self.assertTrue(all(row['verified'] for row in item['files']))
                self.assertEqual(len({(row['id'], row['path']) for row in item['completed_occurrences']}), 2)

    async def test_real_playlist_87_positions_with_two_unavailable_completes_85_verified_files(self):
        from test_metadata import ALBUM, TRACK
        catalog = [dict(TRACK, id=i, album=ALBUM) if i not in (51, 54)
                   else {"id": i, "streamable": False, "title": f"Unavailable {i}"}
                   for i in range(1, 88)]
        item, completed, failed = await self.run_playlist(range(1, 88), catalog=catalog)
        self.assertTrue(completed, item.get("error"))
        self.assertFalse(failed)
        self.assertEqual((len(item["catalog_occurrence_ids"]), item["expected_track_count"],
                          item["completed_track_count"]), (87, 85, 85))
        self.assertEqual(len(item["files"]), 85)
        self.assertTrue(all(row["verified"] for row in item["files"]))
        self.assertEqual(item["skipped_tracks"], [{"position": i, "title": f"Unavailable {i}"} for i in (51, 54)])

    async def test_unavailable_mixed_with_lost_occurrence_still_fails(self):
        from test_metadata import ALBUM, TRACK
        duplicate = dict(TRACK, album=ALBUM)
        item, completed, failed = await self.run_playlist([TRACK["id"]] * 3,
            catalog=[duplicate, dict(duplicate, streamable=False), duplicate], skipped=(2,))
        self.assertFalse(completed)
        self.assertTrue(failed)
        self.assertEqual(item["error_code"], "collection_incomplete")
        self.assertEqual(item["missing_tracks"], [{"id": str(TRACK["id"]), "count": 1}])
        self.assertEqual((item["expected_track_count"], item["completed_track_count"]), (2, 1))

    async def test_unavailable_only_gives_distinct_failure_not_success(self):
        item, completed, failed = await self.run_playlist([], catalog=[{"id": 1, "streamable": False}])
        self.assertTrue(failed)
        self.assertFalse(completed)
        self.assertEqual(item["error_code"], "collection_unavailable")
        self.assertEqual(item["skipped_tracks"], [{"position": 1, "title": ""}])

    def test_collection_missing_file_and_out_of_root_anchor_are_rejected(self):
        from streamrip.config import Config
        from streamrip.media.playlist import Playlist
        cfg = Config.defaults()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = SimpleNamespace(id='a', folder=str(root / 'playlist'))
            media = Playlist('Real Playlist', cfg, None, [pending])
            path = str(root / 'playlist' / 'missing.flac')
            item = {'download_root': str(root), 'written_files': [path], 'completed_occurrences': [{'id': 'a', 'path': path}]}
            with self.assertRaises(d._IncompleteCollectionError):
                d._require_complete_collection(item, media)
            Path(path).parent.mkdir(); Path(path).write_bytes(b'owned')
            media.tracks.append(SimpleNamespace(id='a', folder=pending.folder))
            item['completed_occurrences'].append({'id': 'a', 'path': path})
            with self.assertRaises(d._IncompleteCollectionError):
                d._require_complete_collection(item, media)
            self.assertEqual(item['completed_track_count'], 1)  # Same-path retry is not another occurrence.
            pending.folder = str(root.parent / 'outside')
            with self.assertRaises(ValueError):
                d._remember_media_folders(item, media)


if __name__ == '__main__':
    unittest.main()
