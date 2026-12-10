"""Album-version folders, disc layout and independent song dates (#136)."""
import asyncio
import copy
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from apple_provider import AppleMusicProvider, pcm_hash
from streamrip.config import Config
from streamrip.media.album import PendingAlbum
from streamrip.media.track import PendingSingle
from streamrip.media.playlist import PendingPlaylistTrack
from streamrip.metadata.album import AlbumMetadata
from streamrip.metadata.track import TrackMetadata
from streamrip.metadata.tagger import Container
import test_apple_provider as reference
from test_metadata import ALBUM as QALBUM, TRACK as QTRACK


def song(ident='1', disc=1, date='1993-01-01'):
    return {**reference.SONG, 'id': ident, 'attributes': {**reference.SONG['attributes'],
        'name': 'Song ' + ident, 'artistName': 'Guest ' + ident, 'albumArtistName': 'Various Artists',
        'releaseDate': date, 'discNumber': disc, 'trackNumber': 1}}


def album(date='2026-10-01'):
    return {'id': '20', 'type': 'albums', 'attributes': {
        'name': 'Reissue', 'artistName': 'Album Artist', 'releaseDate': date}}


class AppleAlbumLayoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.provider = AppleMusicProvider()
        self.provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        self.addAsyncCleanup(self.provider.close)
        self.records = []

    async def run_album(self, parent, songs, media_type='album', **options):
        async def transfer(raw, directory, *args):
            self.records.append(copy.deepcopy(raw))
            path = directory / 'fake.m4a'; path.write_bytes(b'verified-fixture')
            rate = 96000 if raw['id'] == '2' else 44100
            return path, {'codec': 'alac', 'sample_rate': rate, 'bit_depth': 24 if rate == 96000 else 16,
                'channels': 2, 'size': 16}, None
        item = {'item_id': f'apple_music:{media_type}:20', 'source_id': '20', 'media_type': media_type, 'quality': 2}
        with patch.object(self.provider, '_track_records', AsyncMock(return_value=(parent, songs))), \
                patch.object(self.provider, '_download_song', side_effect=transfer):
            await self.provider.download_item(item, {'download_folder': str(self.root), **options}, asyncio.Event(), asyncio.Event())
        return item, [Path(row['path']).relative_to(self.root) for row in item['files']]

    async def test_reissue_uses_album_date_and_keeps_song_dates(self):
        songs = [song(), song('2', date='2001-02-03')]
        before = copy.deepcopy(songs)
        item, paths = await self.run_album(album(), songs)
        self.assertEqual({p.parent.as_posix() for p in paths}, {'Album Artist — Reissue (2026)'})
        self.assertEqual([r['attributes']['releaseDate'] for r in self.records], ['1993-01-01', '2001-02-03'])
        self.assertEqual(songs, before)
        self.assertTrue(item['publication_complete'])

    async def test_prereleased_single_does_not_split_next_year_album(self):
        _, paths = await self.run_album(album('2027-01-05'), [song(date='2026-12-10'), song('2', date='2027-01-05')])
        self.assertEqual({p.parent.name for p in paths}, {'Album Artist — Reissue (2027)'})

    async def test_multidisc_album_uses_cd_folders_and_track_numbers(self):
        item, paths = await self.run_album(album(), [song(disc=1), song('2', disc=2)], track_format='{tracknumber:02d}')
        self.assertEqual([p.as_posix() for p in paths], [
            'Album Artist — Reissue (2026)/CD1/01.m4a', 'Album Artist — Reissue (2026)/CD2/01.m4a'])
        self.assertTrue(all((self.root/p).is_file() for p in paths))
        self.assertIn(str(self.root/'Album Artist — Reissue (2026)'), item['created_dirs'])

    async def test_single_track_from_disc_two_is_not_split(self):
        record = song(disc=2)
        _, paths = await self.run_album(record, [record], media_type='track')
        self.assertEqual(len(paths[0].parts), 2)
        self.assertNotIn('CD2', paths[0].parts)

    async def test_single_uses_explicit_album_date_without_adding_a_disc_folder(self):
        record = {**song(disc=2), 'relationships': {'albums': {'data': [album()]}}}
        _, paths = await self.run_album(record, [record], media_type='track')
        self.assertEqual(paths[0].parent.name, 'Album Artist — Reissue (2026)')
        self.assertEqual(len(paths[0].parts), 2)
        self.assertEqual(self.records[0]['attributes']['releaseDate'], '1993-01-01')

    async def test_shared_disc_setting_can_disable_subdirectories(self):
        _, paths = await self.run_album(album(), [song(), song('2', disc=2)], disc_subdirectories=False)
        self.assertEqual({len(p.parts) for p in paths}, {2})

    async def test_missing_album_date_has_one_stable_fallback(self):
        for date, expected in ((None, 'Unknown'), ('not-a-date', 'Unknown')):
            with self.subTest(date=date):
                _, paths = await self.run_album(album(date), [song(), song('2', date='2001-01-01')])
                self.assertEqual({p.parent.name for p in paths}, {f'Album Artist — Reissue ({expected})'})
        _, paths = await self.run_album(album(None), [song(), song('2')])
        self.assertEqual({p.parent.name for p in paths}, {'Album Artist — Reissue (1993)'})

    async def test_bad_disc_numbers_are_safe_and_do_not_create_fake_discs(self):
        for value in (None, 0, -1, True, 'bad', '../2', 10001):
            with self.subTest(value=value):
                _, paths = await self.run_album(album(), [song(disc=value), song('2')])
                self.assertEqual({len(p.parts) for p in paths}, {2})
        _, paths = await self.run_album(album(), [song(disc=None), song('2', disc=3)])
        self.assertEqual({p.parent.name for p in paths}, {'CD1', 'CD3'})

    async def test_folder_templates_share_album_identity_but_filenames_keep_song_fields(self):
        _, paths = await self.run_album(album(), [song(), song('2', date='2001-01-01')],
            folder_format='{artist}/{id}/{albumcomposer}/{year}/{title}',
            track_format='{id}-{year}-{artist}-{title}')
        self.assertEqual(paths[0].parent, paths[1].parent)
        self.assertEqual(paths[0].parent.as_posix(), 'Album Artist/20/Unknown/2026/Reissue')
        self.assertEqual(paths[0].name, '1-1993-Guest 1-Song 1.m4a')
        self.assertEqual(paths[1].name, '2-2001-Guest 2-Song 2.m4a')

    async def test_mixed_quality_template_stays_one_album_and_uses_real_pair(self):
        _, paths = await self.run_album(album(), [song(), song('2')],
            folder_format='{title} ({year}) {bit_depth}-{sampling_rate}-{container}')
        self.assertEqual({p.parent.name for p in paths}, {'Reissue (2026) 24-96.0-m4a'})

    async def test_mixed_aac_and_flac_do_not_split_album_by_container_placeholder(self):
        async def transfer(raw, directory, *args):
            codec = 'aac' if raw['id'] == '1' else 'flac'
            path = directory/('fake.m4a' if codec == 'aac' else 'fake.flac'); path.write_bytes(b'fixture')
            return path, {'codec': codec, 'bit_depth': None if codec == 'aac' else 24,
                'sample_rate': 44100 if codec == 'aac' else 96000, 'size': 7}, None
        item = {'item_id': 'apple_music:album:20', 'source_id': '20', 'media_type': 'album', 'quality': 2}
        with patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), [song(), song('2')]))), \
                patch.object(self.provider, '_download_song', side_effect=transfer):
            await self.provider.download_item(item, {'download_folder': str(self.root),
                'folder_format': '{title}-{container}-{bit_depth}-{sampling_rate}'}, asyncio.Event(), asyncio.Event())
        paths = [Path(row['path']) for row in item['files']]
        self.assertEqual(len(paths), 2)
        self.assertEqual({p.parent.name for p in paths}, {'Reissue-flac-24-96.0'})
        self.assertEqual({p.suffix for p in paths}, {'.m4a', '.flac'})

    async def test_playlist_does_not_acquire_cd_folders_or_album_date(self):
        parent = {'id': 'pl.'+'a'*32, 'attributes': {'name': 'My Playlist', 'releaseDate': '2026-01-01'}}
        _, paths = await self.run_album(parent, [song(), song('2', disc=2)], media_type='playlist', track_format='{tracknumber:02d}')
        self.assertEqual([p.as_posix() for p in paths], ['My Playlist/01.m4a', 'My Playlist/02.m4a'])

    async def test_public_red_album_snapshot_groups_38_tracks_and_two_discs(self):
        import json
        data = json.loads((Path(__file__).parent/'fixtures/apple_red_album_2023.json').read_text(encoding='utf-8'))
        self.assertEqual(len(data['songs']), 38)
        self.assertIn('1965', {r['attributes']['releaseDate'][:4] for r in data['songs']})
        _, paths = await self.run_album(data['album'], data['songs'], track_format='{tracknumber:02d}-{title}')
        self.assertEqual({p.parent.parent.name for p in paths}, {
            'The Beatles — The Beatles 1962–1966 (2023 Edition) [The Red Album] (2023)'})
        self.assertEqual({p.parent.name for p in paths}, {'CD1', 'CD2'})
        self.assertEqual(len(set(paths)), 38)
        self.assertEqual([r['attributes']['releaseDate'] for r in self.records],
            [r['attributes']['releaseDate'] for r in data['songs']])

    async def test_cancel_on_second_disc_keeps_existing_files_and_removes_staging(self):
        original = self.root/'Album Artist — Reissue (2026)'/'CD1'/'01.m4a'
        original.parent.mkdir(parents=True); original.write_bytes(b'keep-original')
        async def cancel_second(raw, directory, *args):
            if raw['id'] == '2': raise asyncio.CancelledError()
            path = directory/'fake.m4a'; path.write_bytes(b'staged')
            return path, {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16, 'size': 6}, None
        with patch.object(self.provider, '_download_song', side_effect=cancel_second):
            item = {'item_id': 'apple_music:album:20', 'source_id': '20', 'media_type': 'album', 'quality': 2}
            with patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), [song(), song('2', disc=2)]))):
                with self.assertRaises(asyncio.CancelledError):
                    await self.provider.download_item(item, {'download_folder': str(self.root), 'track_format': '{tracknumber:02d}'}, asyncio.Event(), asyncio.Event())
        self.assertEqual(original.read_bytes(), b'keep-original')
        self.assertFalse(list(self.root.glob('.qrip-apple-*')))
        self.assertFalse((original.parent.parent/'CD2').exists())

    async def test_cd_symlink_outside_root_is_rejected_before_transfer(self):
        from apple_music import AppleMusicError
        with tempfile.TemporaryDirectory() as outside:
            parent = self.root/'Album Artist — Reissue (2026)'; parent.mkdir()
            try: (parent/'CD2').symlink_to(outside, target_is_directory=True)
            except OSError as error: self.skipTest(str(error))
            with self.assertRaises(AppleMusicError) as raised:
                await self.run_album(album(), [song('2', disc=2)])
            self.assertEqual(raised.exception.code, 'unsafe_path')
            self.assertEqual(self.records, [])
            self.assertEqual(list(Path(outside).iterdir()), [])

    async def test_completed_disc_cleanup_preserves_unrelated_album_files(self):
        import download
        item, paths = await self.run_album(album(), [song(), song('2', disc=2)])
        unrelated = self.root/'Album Artist — Reissue (2026)'/'keep.txt'; unrelated.write_bytes(b'keep')
        download._cleanup_partial(item)
        self.assertTrue(all(not (self.root/p).exists() for p in paths))
        self.assertEqual(unrelated.read_bytes(), b'keep')
        self.assertFalse(any(p.is_dir() for p in unrelated.parent.iterdir()))


class QobuzAlbumLayoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = Config.defaults(); self.config.session.downloads.folder = str(self.root)
        self.config.session.downloads.source_subdirectories = False
        self.config.session.filepaths.add_singles_to_folder = True
        self.config.session.filepaths.folder_format = '{albumartist} — {title} ({year})'
        self.db = SimpleNamespace(downloaded=Mock(return_value=False), set_failed=Mock(), set_downloaded=Mock())
        self.raw = dict(QALBUM, qobuz_id='reissue', title='Reissue', released_at=1790812800,
            release_date_original='2026-10-01', tracks_count=2,
            tracks={'items': [dict(QTRACK, id='1', media_number=1, release_date_original='1993-01-01'),
                dict(QTRACK, id='2', media_number=2, release_date_original='1993-01-01')]})
        async def metadata(ident, media_type):
            if media_type == 'album': return copy.deepcopy(self.raw)
            return dict(self.raw['tracks']['items'][int(ident)-1], album=copy.deepcopy(self.raw))
        self.client = SimpleNamespace(source='qobuz', session=object(), get_metadata=AsyncMock(side_effect=metadata),
            get_downloadable=AsyncMock(return_value=SimpleNamespace(extension='flac')))

    async def resolve_album(self):
        with patch('streamrip.media.album.download_artwork', AsyncMock(return_value=(None, None))):
            parent = await PendingAlbum('reissue', self.client, self.config, self.db).resolve()
        self.assertIsNotNone(parent)
        tracks = [await pending.resolve() for pending in parent.tracks]
        self.assertTrue(all(tracks))
        return parent, tracks

    async def test_reissue_folder_date_matches_catalog_display_not_tag_year(self):
        import search
        meta = AlbumMetadata.from_qobuz(self.raw)
        display = search.item_to_dict(self.raw, 'album')['year'][:4]
        self.assertEqual(display, '2026')
        self.assertEqual(meta.format_folder_path('{year}'), display)
        self.assertEqual((meta.date, meta.year), ('2026-10-01', '2026'))
        track = TrackMetadata.from_qobuz(meta, self.raw['tracks']['items'][0])
        self.assertEqual(dict(Container.FLAC.get_tag_pairs(track))['DATE'], '1993-01-01')

    async def test_multidisc_root_and_names_match_apple(self):
        parent, tracks = await self.resolve_album()
        self.assertEqual(Path(parent.folder).name, 'Hans Zimmer — Reissue (2026)')
        self.assertEqual([Path(track.folder).relative_to(parent.folder).as_posix() for track in tracks], ['CD1', 'CD2'])

    async def test_single_and_single_disc_never_get_cd_subfolders(self):
        with patch('streamrip.media.track.download_artwork', AsyncMock(return_value=(None, None))):
            single = await PendingSingle('2', self.client, self.config, self.db).resolve()
        self.assertEqual(Path(single.folder).name, 'Hans Zimmer — Reissue (2026)')
        self.raw['tracks']['items'][1]['media_number'] = 1
        parent, tracks = await self.resolve_album()
        self.assertTrue(all(t.folder == parent.folder for t in tracks))

    async def test_bad_disc_numbers_and_empty_track_list_default_to_one(self):
        for values in ([], [None, 0, -1, True, 'bad', 10001]):
            with self.subTest(values=values):
                self.raw['tracks']['items'] = [dict(QTRACK, media_number=v) for v in values]
                meta = AlbumMetadata.from_qobuz(self.raw)
                self.assertEqual(meta.disctotal, 1)
        track = TrackMetadata.from_qobuz(meta, dict(QTRACK, media_number=None))
        self.assertEqual(track.discnumber, 1)

    async def test_dates_fallback_historical_and_invalid_timestamp(self):
        import search
        for released, original, expected in ((-327459600, '1959-08-17', '1959'),
                (None, '2014-11-18', '2014'), (float('inf'), '2014-11-18', '2014'),
                (True, '2014-11-18', '2014')):
            with self.subTest(released=released):
                raw = {**self.raw, 'released_at': released, 'release_date_original': original}
                self.assertEqual(AlbumMetadata.from_qobuz(raw).format_folder_path('{year}'), expected)
                self.assertEqual(search.item_to_dict(raw, 'album')['year'][:4], expected)

    async def test_explicit_calendar_date_wins_over_previous_utc_day_or_year(self):
        import search
        for timestamp, date in ((1699570800, '2023-11-10'), (1767222000, '2026-01-01')):
            raw = {**self.raw, 'released_at': timestamp, 'release_date_original': date}
            self.assertEqual(search.item_to_dict(raw, 'album')['year'], date)
            self.assertEqual(AlbumMetadata.from_qobuz(raw).format_folder_path('{year}'), date[:4])
        raw = {**self.raw, 'released_at': -327459600, 'release_date_original': None}
        self.assertEqual(search.item_to_dict(raw, 'album')['year'], '1959-08-16')

    async def test_track_date_tags_can_differ_without_mutating_parent_or_folder(self):
        parent = AlbumMetadata.from_qobuz(self.raw)
        track = TrackMetadata.from_qobuz(parent, dict(QTRACK, release_date_original='2025-12-10'))
        tags = dict(Container.FLAC.get_tag_pairs(track))
        self.assertEqual(tags['DATE'], '2025-12-10')
        self.assertEqual(parent.date, '2026-10-01')
        self.assertEqual(track.album.format_folder_path('{year}'), '2026')

    async def test_playlist_album_name_still_changes_when_track_has_own_date(self):
        self.raw['tracks']['items'][0]['release_date_original'] = '2025-12-10'
        with patch('streamrip.media.playlist.download_artwork', AsyncMock(return_value=(None, None))):
            track = await PendingPlaylistTrack('1', self.client, self.config, str(self.root),
                'My Playlist', 7, self.db).resolve()
        self.assertEqual(track.meta.album.album, 'My Playlist')
        self.assertEqual(track.meta.tracknumber, 7)
        self.assertEqual(Path(track.folder), self.root)
        self.assertEqual(dict(Container.FLAC.get_tag_pairs(track.meta))['DATE'], '2025-12-10')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for actual Qobuz tag/audio read-back')
    async def test_real_qobuz_disc_files_preserve_independent_dates_and_pcm(self):
        from mutagen.flac import FLAC
        from verify import verify_audio
        original = self.root/'fixture.flac'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'sine=frequency=440:duration=0.5', '-c:a', 'flac', str(original)], check=True)
        checksum = await pcm_hash(original)
        async def transfer(path, callback):
            shutil.copyfile(original, path)
        self.client.get_downloadable.return_value = SimpleNamespace(source='qobuz', extension='flac',
            size=AsyncMock(return_value=original.stat().st_size), download=AsyncMock(side_effect=transfer))
        self.raw['tracks']['items'][0]['release_date_original'] = '2025-12-10'
        self.config.session.cli.progress_bars = False
        self.config.session.conversion.enabled = False
        self.config.session.downloads.concurrency = False
        parent, tracks = await self.resolve_album()
        for track, date, disc in zip(tracks, ['2025-12-10', '1993-01-01'], [1, 2]):
            await track.rip()
            path = Path(track.download_path)
            self.assertEqual(path.parent.name, f'CD{disc}')
            self.assertEqual(path.parent.parent, Path(parent.folder))
            tags = FLAC(path)
            self.assertEqual(tags['date'], [date])
            for name in ('YEAR', 'ITUNESADVISORY', 'MEDIATYPE'): self.assertNotIn(name, tags)
            self.assertEqual(await pcm_hash(path), checksum)
            self.assertIsNone(verify_audio(str(path), .5))


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for actual audio publication')
class AppleAlbumAudioTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(reference.NativeTests.setUpClass.__func__)
    tearDownClass = classmethod(reference.NativeTests.tearDownClass.__func__)
    asyncSetUp = reference.NativeTests.asyncSetUp
    asyncTearDown = reference.NativeTests.asyncTearDown
    fixture = reference.NativeTests.fixture

    async def test_real_alac_and_flac_publish_under_album_date_and_discs_with_song_tags(self):
        from mutagen.mp4 import MP4
        from mutagen.flac import FLAC
        from gamdl.download import Tags
        from verify import verify_audio
        for flac in (False, True):
            with self.subTest(flac=flac):
                records = [song(), song('2', disc=2, date='2001-02-03')]
                item = {'item_id': 'apple_music:album:20', 'source_id': '20', 'media_type': 'album', 'quality': 2}
                # Missing playback dates allow identity-checked catalog fallback.
                async with self.fixture():
                    with patch('gamdl.download.tag_resolver.TagResolver.get_tags', AsyncMock(return_value=Tags())), \
                            patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), records))):
                        await self.provider.download_item(item, {'download_folder': str(self.root), 'apple_flac': flac,
                            'track_format': '{tracknumber:02d}-{title}'}, asyncio.Event(), asyncio.Event())
                self.assertEqual(len(item['files']), 2)
                self.assertTrue(all(row['verified'] for row in item['files']))
                for row, date, disc in zip(item['files'], ['1993-01-01', '2001-02-03'], [1, 2]):
                    path = Path(row['path'])
                    self.assertEqual(path.parent.name, f'CD{disc}')
                    self.assertEqual(path.parent.parent.name, 'Album Artist — Reissue (2026)')
                    audio = FLAC(path) if flac else MP4(path)
                    self.assertEqual(audio['date' if flac else '\xa9day'], [date])
                    self.assertEqual(row['pcm_sha256'], await pcm_hash(self.fixtures/'44100.mp4'))
                    self.assertIsNone(verify_audio(str(path), 4) if flac else None)
                self.assertFalse(list(self.root.glob('.qrip-apple-*')))
