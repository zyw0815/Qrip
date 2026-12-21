"""Windows library edition: exercise paths, real tags, cover files and search (#152)."""
import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import tomllib
import unittest
from unittest.mock import AsyncMock, patch

from mutagen.flac import FLAC
from mutagen.mp4 import MP4
from PIL import Image

import auth
import config_api
import download
import search
from apple_provider import AppleMusicProvider, output_path, pcm_hash
from streamrip.config import Config
from streamrip.media.artwork import download_artwork, make_sidecars, published_cover
from streamrip.metadata.edition import FOLDER_FORMAT, TRACK_FORMAT, blocked_label
from test_album_layout import album, song
import test_apple_provider as reference
from test_metadata import ALBUM, TRACK, metadata


def jpeg(width, height):
    data = BytesIO()
    Image.new('RGB', (width, height), '#398773').save(data, 'JPEG')
    return data.getvalue()


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    async def test_public_upgrade_uses_new_defaults_without_overwriting_account_or_public_presets(self):
        path = self.root / 'settings.toml'
        path.write_text('[settings]\nfolder_format = "{albumartist} - {title}"\ntrack_format = "{title}"\n'
                        'saved_max_width = -1\nsave_artwork = false\napple_connected = true\n'
                        'apple_flac = true\nquality = 3\nmax_parallel_tracks = 4\n')
        credentials = self.root / 'credentials.toml'
        credentials.write_text('[qobuz]\n')
        with patch.object(auth, '_config', None), patch.object(auth, '_logged_in', False), \
                patch.dict(auth._apple_settings, auth._APPLE_DEFAULTS), \
                patch.object(auth, '_QRIP_CONFIG_PATH', str(credentials)), patch.object(auth, '_QRIP_SETTINGS_PATH', str(path)):
            cfg = auth.get_config()
            self.assertTrue(auth.apple_settings()['apple_connected'])
            self.assertTrue(auth.apple_settings()['apple_flac'])
            self.assertTrue(cfg.session.filepaths.add_singles_to_folder)
            self.assertFalse(cfg.session.downloads.disc_subdirectories)
            self.assertEqual(cfg.session.downloads.max_connections, 4)
            self.assertEqual(cfg.session.filepaths.folder_format, FOLDER_FORMAT)
            self.assertEqual(cfg.session.filepaths.track_format, TRACK_FORMAT)
            self.assertTrue(cfg.session.artwork.save_artwork)
            self.assertEqual(cfg.session.artwork.saved_max_width, 1400)
            ui = await config_api.get_config_all()
            self.assertEqual(ui['track_format'], '{discnumber:02d}-{track:02d} {title}')
            self.assertEqual(config_api.ui_to_native(ui['folder_format'], 'folder'), FOLDER_FORMAT)
            cfg.session.artwork.saved_max_width = 600
            auth._save_settings(cfg)
            data = tomllib.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(data['settings']['track_format'], '{title}')
            self.assertEqual(data['settings']['saved_max_width'], -1)
            self.assertFalse(data['settings']['save_artwork'])
            self.assertEqual(data['junhao']['saved_max_width'], 600)
            reloaded = Config.defaults()
            auth._load_settings(reloaded)
            self.assertEqual(reloaded.session.artwork.saved_max_width, 600)
            self.assertEqual(reloaded.session.filepaths.track_format, TRACK_FORMAT)
            self.assertEqual(credentials.read_text(), '[qobuz]\n')

    def test_exact_apple_examples_and_no_fake_upc(self):
        opts = {'folder_format': FOLDER_FORMAT, 'track_format': TRACK_FORMAT}
        attrs = {'name': '湘女多情', 'artistName': '艺人', 'albumName': '太阳之子', 'discNumber': 1,
                 'trackNumber': 4, 'upc': '4711448401668', 'releaseDate': '2026-02-01'}
        def output(rate=48000, codec='alac'):
            path = output_path(self.root, attrs, opts, '.m4a', {'bit_depth': 24, 'sample_rate': rate, 'codec': codec})
            return path.relative_to(self.root).as_posix()
        self.assertEqual(output(), '艺人/2026 - 太阳之子(4711448401668)【24bit／48kHz】/01-04 湘女多情.m4a')
        attrs.update(name='美女无情', albumName='幸福 - Single', isSingle=True, upc='1944242342',
                     releaseDate='2022-01-02', discNumber=2, trackNumber=3)
        self.assertEqual(output(44100), '艺人/2022 - 幸福 - Single(1944242342)【24bit／44.1kHz】/02-03 美女无情.m4a')
        attrs.update(albumName='四万年 - Single', upc='2900300183114', contentRating='explicit',
                     releaseDate='2020-01-01')
        path = output_path(self.root, attrs, opts, '.m4a',
                           {'bit_depth': 16, 'sample_rate': 44100, 'codec': 'alac'})
        self.assertEqual(path.parent.name, '2020 - 四万年Ⓔ - Single(2900300183114)【16bit／44.1kHz】')
        attrs.update(releaseDate='2022-01-02', artistName='A/B', albumName='A<B>:"x/y" - EP', upc='../../bad', trackNumber=101,
                     contentRating='explicit', name='a/b')
        self.assertEqual(output(192000), 'A／B/2022 - A＜B＞：“x／y”Ⓔ - EP【24bit／192kHz】/02-101 a／b.m4a')
        self.assertIn('Ⓔ - EP【AAC】', output(codec='aac'))

    def test_qobuz_keeps_leading_zero_and_localized_names(self):
        tags = metadata(album=dict(ALBUM, title='A/B - EP', release_type='ep', parental_warning=True),
                        track=dict(TRACK, title='星:"夜"', media_number=2, track_number=3))
        self.assertEqual(Path(tags.album.format_folder_path(FOLDER_FORMAT)).as_posix(),
                         'Hans Zimmer/2014 - A／BⒺ - EP(0794043201943)【24bit／48kHz】')
        self.assertEqual(tags.format_track_path(TRACK_FORMAT), '02-03 星：“夜”')

    def test_m4a_catalog_id_has_one_representation_at_the_mp4_width_boundary(self):
        import subprocess
        from gamdl.download import Tags
        from gamdl.muxer import Muxer
        from apple_provider import _mp4_extra, ffmpeg_path

        text_key = '----:com.apple.iTunes:ITUNESCATALOGID'
        for codec in ('alac', 'aac'):
            source = self.root / (codec + '.m4a')
            subprocess.run([ffmpeg_path(), '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                'anullsrc=r=44100:cl=stereo', '-t', '0.1', '-c:a', codec, str(source)], check=True)
            for ident in (1234567890, 2147483647, 2147483648, 4294967295, 4294967296, 6809745616):
                with self.subTest(codec=codec, ident=ident):
                    path = self.root / 'copy.m4a'
                    shutil.copyfile(source, path)
                    Muxer().tag(path, tags=Tags(title_id=ident, album_id=6809745612))
                    audio = MP4(path)
                    # An old freeform copy must not yield a second value.
                    audio[text_key.lower()] = [b'1']
                    audio.save()
                    for _ in range(2):
                        _mp4_extra(path, {'ITUNESALBUMID': '6809745612'})
                        actual = MP4(path)
                        self.assertEqual(actual['plID'], [6809745612])
                        self.assertEqual(actual['----:com.apple.iTunes:ITUNESALBUMID'], [b'6809745612'])
                        self.assertNotIn(text_key.lower(), actual)
                        if ident <= 2147483647:
                            self.assertEqual(actual['cnID'], [ident])
                            self.assertNotIn(text_key, actual)
                        else:
                            self.assertNotIn('cnID', actual)
                            self.assertEqual(actual[text_key], [str(ident).encode()])

    def test_small_exact_and_large_artwork_with_invalid_or_missing_upc(self):
        image = self.root / 'source.jpg'
        for size in (600, 1400, 1800):
            data = jpeg(size, size // 2)
            image.write_bytes(data)
            for upc in (None, 'bad/../thing', '  ', '０１２', '1' * 100):
                self.assertEqual(make_sidecars(image, upc, 1400), {'cover.jpg': image})
            files = make_sidecars(image, '00123', 1400)
            self.assertEqual(set(files), {'00123.jpg', 'cover.jpg'} if size > 1400 else {'00123.jpg'})
            with Image.open(files['00123.jpg']) as saved:
                self.assertEqual(saved.size, (min(size, 1400), min(size, 1400) // 2))
            self.assertEqual(image.read_bytes(), data)

    async def test_qobuz_sidecars_are_registered_and_embed_is_independent(self):
        from streamrip.client import BasicDownloadable
        cfg = Config.defaults().session.artwork
        cfg.embed = False
        cfg.save_artwork = True
        cfg.saved_max_width = 600
        tags = metadata()
        raw = jpeg(1400, 1400)
        async def write(_obj, path, *_args):
            Path(path).write_bytes(raw)
        files = []
        token = published_cover.set(files.append)
        try:
            with patch.object(BasicDownloadable, 'download', write):
                embedded, full = await download_artwork(None, str(self.root), tags.album.covers, cfg, False, tags.album.upc)
        finally:
            published_cover.reset(token)
        self.assertIsNone(embedded)
        self.assertEqual(Path(full).read_bytes(), raw)
        self.assertEqual({Path(f).name for f in files}, {'cover.jpg', '0794043201943.jpg'})
        with Image.open(self.root / '0794043201943.jpg') as small:
            self.assertEqual(small.size, (600, 600))

    async def test_filtered_catalog_offsets_and_direct_lookup(self):
        label = 'UME - Global Clearing House'
        self.assertTrue(blocked_label('  ume  - Global Clearing House '))
        self.assertFalse(blocked_label(label + ' Records'))
        blocked = album()
        blocked['attributes']['recordLabel'] = label
        other = dict(album(), id='22')
        artist = {'type': 'artists', 'id': '75', 'attributes': {'name': 'Artist'}}
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(storefront='HK', aclose=AsyncMock(), get_search_results=AsyncMock(
            return_value={'results': {'albums': {'data': [blocked], 'next': '?offset=1'}}}),
            get_song=AsyncMock(), get_playlist=AsyncMock(), get_album=AsyncMock(return_value={'data': [blocked]}))
        self.addAsyncCleanup(provider.close)
        result = await provider.search('query', 'album', 20)
        self.assertEqual(result['results'], [])
        self.assertEqual(result['next_offset'], 21)
        self.assertTrue(result['has_more'])
        self.assertEqual((await provider._metadata('20', 'album'))['id'], '20')
        with patch('artist_catalog.apple_releases', AsyncMock(return_value=(artist, [(blocked, 'album'), (other, 'single')]))):
            result = await provider.artist_releases('75')
        self.assertEqual(result['storefront'], 'hk')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['results'][0]['id'], '22')
        @asynccontextmanager
        async def client():
            yield SimpleNamespace(search=AsyncMock(return_value={'albums': {'total': 44, 'items': [
                dict(ALBUM, label={'name': label}), dict(ALBUM, id='22')]}}))
        with patch.object(search, 'qobuz_client', client):
            result = await search.search(search.SearchRequest(query='test', media_type='album', offset=20))
        self.assertEqual([r['id'] for r in result['results']], ['22'])
        self.assertEqual(result['next_offset'], 22)
        self.assertTrue(result['has_more'])


@unittest.skipUnless(shutil.which('ffmpeg'), 'Requires real FFmpeg fixtures')
class AlbumPublicationTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(reference.NativeTests.setUpClass.__func__)
    tearDownClass = classmethod(reference.NativeTests.tearDownClass.__func__)
    asyncSetUp = reference.NativeTests.asyncSetUp
    asyncTearDown = reference.NativeTests.asyncTearDown
    fixture = reference.NativeTests.fixture

    async def test_publication_through_app_config_reads_actual_tags_and_one_set_of_covers(self):
        from gamdl.media import Song
        from gamdl.download import Tags
        source = jpeg(1600, 1600)
        for flac in (False, True):
            with self.subTest(flac=flac):
                parent = album()
                parent['attributes'].update(name='太阳之子', artistName='歌手', upc='0012345', contentRating='explicit')
                records = [song('1', 1), song('2', 2)]
                for row in records:
                    row['attributes'].update(albumArtistName='歌手', artistName='演唱者', genreNames=['音乐', 'J-Pop'],
                                             hasLyrics=True, releaseDate='1993-10-01T08:00:00Z')
                tags = Tags(artist_sort='English Alias', composer_sort='Omit', title_sort='Omit', lyrics='Omit', comment='Omit')
                cover = SimpleNamespace(get_cover_bytes=AsyncMock(return_value=source))
                item = {'item_id': 'apple_music:album:20', 'source_id':'20', 'media_type':'album', 'quality':2, '_apple_flac':flac}
                with patch.object(auth, '_config', None), patch.object(auth, '_QRIP_SETTINGS_PATH', str(self.root / 'settings.toml')), \
                        patch.object(auth, '_QRIP_CONFIG_PATH', str(self.root / 'credentials.toml')), patch.object(auth, '_logged_in', False), \
                        patch.dict(auth._apple_settings, auth._APPLE_DEFAULTS), patch.object(download, '_pause_events', {}), \
                        patch.object(download, '_cancel_events', {}), patch.object(download, '_rip_tasks', {}):
                    cfg = auth.get_config()
                    cfg.session.downloads.folder = str(self.root / str(flac))
                    cfg.session.downloads.max_connections = 2
                    cfg.session.artwork.embed = False
                    async with self.fixture():
                        with patch('apple_integration.get_provider', return_value=self.provider), \
                                patch.object(self.provider, '_track_records', AsyncMock(return_value=(parent, records))), \
                                patch('gamdl.download.tag_resolver.TagResolver.get_tags', AsyncMock(return_value=tags)), \
                                patch.object(Song, 'get_cover', AsyncMock(return_value=cover)):
                            await download._download_apple_item(item)
                cover.get_cover_bytes.assert_awaited_once_with(width='max', height='max', format='jpg')
                folder = self.root.resolve() / str(flac) / '歌手' / '2026 - 太阳之子Ⓔ(0012345)【16bit／44.1kHz】'
                self.assertEqual((folder / 'cover.jpg').read_bytes(), source)
                self.assertIn(str(folder / '0012345.jpg'), item['written_files'])
                with Image.open(folder / '0012345.jpg') as image:
                    self.assertEqual(image.size, (1400, 1400))
                self.assertEqual(len(item['files']), 2)
                for disc, row in enumerate(item['files'], 1):
                    path = Path(row['path'])
                    self.assertEqual(path.parent, folder)
                    self.assertEqual(path.stem, f'0{disc}-01 Song {disc}')
                    self.assertEqual(row['pcm_sha256'], await pcm_hash(self.fixtures / '44100.mp4'))
                    audio = FLAC(path) if flac else MP4(path)
                    banned = {'COMMENT', 'LYRICS', 'TITLESORT', 'COMPOSERSORT', 'COMPOSERSORTORDER', 'TITLESORTORDER',
                              '©cmt', '©lyr', 'sonm', 'soco'}
                    self.assertFalse(banned.intersection(audio.keys()))
                    self.assertEqual(audio['date' if flac else '©day'], ['1993-10-01'])
                    self.assertEqual(audio['genre' if flac else '©gen'], ['J-Pop'])
                    self.assertEqual(audio['artistsort' if flac else 'soar'], ['歌手'])
                    self.assertEqual(audio['albumartist' if flac else 'aART'], ['歌手'])
                    if flac:
                        self.assertEqual(audio['ITUNESALBUMID'], ['20'])
                        self.assertEqual(audio['ITUNESCATALOGID'], [str(disc)])
                    else:
                        self.assertEqual(audio['cnID'], [disc])
                        self.assertEqual(audio['----:com.apple.iTunes:ITUNESALBUMID'], [b'20'])
