"""Real HTTP/audio round-trips under each parallel limit, without account data (#137)."""
import asyncio
import copy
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
from unittest.mock import AsyncMock, Mock, patch

from apple_provider import pcm_hash
from streamrip.client.downloadable import BasicDownloadable
from streamrip.config import Config
from streamrip.media.album import PendingAlbum
from streamrip.media.playlist import PendingPlaylistTrack, Playlist
import test_apple_provider as reference
from test_album_layout import song, album
from test_metadata import ALBUM, TRACK
from verify import verify_audio


class Counter:
    def __init__(self): self.active = self.peak = 0; self.lock = threading.Lock()
    def handler(self, base):
        counter = self
        class Handler(base):
            def do_GET(self):
                with counter.lock:
                    counter.active += 1; counter.peak = max(counter.peak, counter.active)
                try:
                    time.sleep(.08)
                    return super().do_GET()
                finally:
                    with counter.lock: counter.active -= 1
            def log_message(self, *args): pass
        return Handler


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for native audio fixtures')
class AppleParallelAudioTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(reference.NativeTests.setUpClass.__func__)
    tearDownClass = classmethod(reference.NativeTests.tearDownClass.__func__)
    asyncSetUp = reference.NativeTests.asyncSetUp
    asyncTearDown = reference.NativeTests.asyncTearDown
    fixture = reference.NativeTests.fixture

    async def test_real_six_track_album_at_all_five_limits_with_alac_and_flac(self):
        from mutagen.mp4 import MP4
        from mutagen.flac import FLAC
        from gamdl.download import Tags
        checksum = await pcm_hash(self.fixtures/'44100.mp4')
        for limit in range(1,6):
            for flac in (False, True):
                with self.subTest(limit=limit, flac=flac):
                    rows = [song(str(i+1), disc=1+i//3, date='1993-01-01' if i%2 else '2025-12-10') for i in range(6)]
                    counter = Counter()
                    item = {'item_id':'apple_music:album:20','source_id':'20','media_type':'album','quality':2}
                    with patch.object(reference, 'FixtureHandler', counter.handler(reference.FixtureHandler)):
                        async with self.fixture():
                            with patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(),rows))), \
                                    patch('gamdl.download.tag_resolver.TagResolver.get_tags', AsyncMock(return_value=Tags())):
                                await self.provider.download_item(item, {'download_folder':str(self.root), 'max_parallel_tracks':limit,
                                    'apple_flac':flac,'track_format':'{id}-{title}'}, asyncio.Event(), asyncio.Event())
                    self.assertEqual(counter.active,0); self.assertEqual(counter.peak,limit)
                    self.assertEqual(len(item['files']),6)
                    self.assertEqual([row['id'] for row in item['files']],[str(i+1) for i in range(6)])
                    for source, result in zip(rows,item['files']):
                        path=Path(result['path']);audio=FLAC(path) if flac else MP4(path)
                        self.assertTrue(result['verified']);self.assertEqual(result['pcm_sha256'],checksum)
                        self.assertEqual(audio['date' if flac else '\xa9day'],[source['attributes']['releaseDate']])
                        self.assertEqual(path.parent.name,'CD'+str(source['attributes']['discNumber']))
                        self.assertIsNone(verify_audio(str(path),4) if flac else None)
                    self.assertFalse(list(self.root.glob('.qrip-apple-*')))

    async def test_real_parallel_playlist_keeps_occurrences_and_order(self):
        item={'item_id':'apple_music:playlist:fixture','source_id':'fixture','media_type':'playlist','quality':2}
        rows=[song('1')]*6
        parent={'id':'fixture','attributes':{'name':'Parallel Playlist'}}
        async with self.fixture():
            with patch.object(self.provider,'_track_records',AsyncMock(return_value=(parent,rows))):
                await self.provider.download_item(item,{'download_folder':str(self.root),'max_parallel_tracks':5,
                    'track_format':'{tracknumber:02d}'},asyncio.Event(),asyncio.Event())
        self.assertEqual([Path(row['path']).name for row in item['files']],[f'{i:02d}.m4a' for i in range(1,7)])
        self.assertTrue(all(row['verified'] for row in item['files']))

    async def test_five_real_aac_tracks_stay_m4a_even_with_saved_flac_preference(self):
        from gamdl.media import HttpStream,Song,SongCodec,StreamOrigin
        from gamdl.download import Tags
        from mutagen.mp4 import MP4
        source=self.fixtures/'aac.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','sine=duration=4',
            '-c:a','aac','-b:a','256k','-movflags','+empty_moov+default_base_moof+skip_trailer',str(source)],check=True)
        counter=Counter();handler=counter.handler(reference.FixtureHandler)
        server=ThreadingHTTPServer(('127.0.0.1',0),partial(handler,directory=str(self.fixtures)))
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02});thread.start()
        stream=HttpStream(f'http://127.0.0.1:{server.server_port}/aac.mp4',codec=SongCodec.AAC,
            origin=StreamOrigin.ASSET_ENHANCED_HLS,bitrate=256000)
        item={'item_id':'apple_music:album:20','source_id':'20','media_type':'album','quality':3}
        try:
            with patch.object(Song,'get_streams',AsyncMock(return_value=[stream])), \
                    patch.object(Song,'get_cover',AsyncMock(return_value=None)), \
                    patch('gamdl.download.tag_resolver.TagResolver.get_tags',AsyncMock(return_value=Tags(lyrics='remove', comment='remove', title_sort='remove', composer_sort='remove', artist_sort='alias', release_date='2025-03-01T08:00:00Z'))), \
                    patch.object(self.provider,'_track_records',AsyncMock(return_value=(album(),[song(str(i+1)) for i in range(5)]))):
                await self.provider.download_item(item,{'download_folder':str(self.root),'max_parallel_tracks':5,
                    'apple_flac':True},asyncio.Event(),asyncio.Event())
        finally:await asyncio.to_thread(server.shutdown);thread.join();server.server_close()
        self.assertEqual(counter.peak,5);self.assertEqual(len(item['files']),5)
        for row in item['files']:
            self.assertTrue(row['verified']);self.assertEqual(row['codec'],'aac')
            self.assertEqual(Path(row['path']).suffix,'.m4a')
            audio = MP4(row['path'])
            self.assertEqual(audio.info.codec,'mp4a.40.2')
            self.assertEqual(audio['----:com.apple.iTunes:ITUNESALBUMID'], [b'20'])
            self.assertEqual(audio['soar'], audio['aART'])
            self.assertEqual(audio['©day'], ['2025-03-01'])
            self.assertFalse({'©cmt', '©lyr', 'sonm', 'soco'}.intersection(audio.keys()))
        self.assertFalse(list(self.root.rglob('*.flac')))


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for native audio fixtures')
class QobuzParallelAudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import download
        self.d=download
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.fixtures=self.root/'http';self.fixtures.mkdir()
        self.source=self.fixtures/'fixture.flac'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','anoisesrc=duration=0.5:seed=3',
            '-c:a','flac',str(self.source)],check=True)
        self.checksum=await pcm_hash(self.source)
        from PIL import Image
        Image.new('RGB',(32,32),'purple').save(self.fixtures/'cover.jpg')

    @asynccontextmanager
    async def http(self):
        counter=Counter();handler=counter.handler(SimpleHTTPRequestHandler)
        server=ThreadingHTTPServer(('127.0.0.1',0),partial(handler,directory=str(self.fixtures)))
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02});thread.start()
        try:yield f'http://127.0.0.1:{server.server_port}/fixture.flac',counter
        finally:await asyncio.to_thread(server.shutdown);thread.join();server.server_close()

    async def test_real_flac_album_and_playlist_all_five_limits_preserve_tags_and_pcm(self):
        import aiohttp
        from mutagen.flac import FLAC
        for media_type in ('album','playlist'):
            for limit in range(1,6):
                with self.subTest(media_type=media_type,limit=limit):
                    cfg=Config.defaults();cfg.session.downloads.folder=str(self.root/f'{media_type}-{limit}')
                    cfg.session.downloads.source_subdirectories=False;cfg.session.filepaths.folder_format='{title} ({year})'
                    cfg.session.filepaths.track_format='{tracknumber}-{id}'
                    cfg.session.downloads.concurrency=True;cfg.session.downloads.max_connections=limit
                    cfg.session.cli.progress_bars=False;cfg.session.conversion.enabled=False
                    cfg.session.artwork.embed=True;cfg.session.artwork.save_artwork=False
                    rows=[dict(TRACK,id=str(i+1),track_number=i%3+1,media_number=i//3+1,
                        release_date_original='1993-01-01' if i%2 else '2025-12-10') for i in range(6)]
                    raw=dict(ALBUM,tracks_count=6,release_date_original='2026-10-01',tracks={'items':rows})
                    async def metadata(ident,kind):
                        return copy.deepcopy(raw if kind=='album' else dict(rows[int(ident)-1],album=raw))
                    async with self.http() as (url,counter),aiohttp.ClientSession() as session:
                        raw['image']={size:url.replace('fixture.flac','cover.jpg') for size in ('large','small','thumbnail')}
                        async def downloadable(ident,quality):
                            result=BasicDownloadable(session,url,'flac',source='qobuz')
                            result._qrip_variant={'codec':'flac','bit_depth':16,'sample_rate':48000}
                            return result
                        client=SimpleNamespace(source='qobuz',session=session,get_metadata=AsyncMock(side_effect=metadata),
                            get_downloadable=AsyncMock(side_effect=downloadable))
                        db=SimpleNamespace(downloaded=Mock(return_value=False),set_failed=Mock(),set_downloaded=Mock())
                        if media_type=='album':
                            media=await PendingAlbum('fixture',client,cfg,db).resolve()
                        else:
                            media=Playlist('Parallel Playlist',cfg,client,[PendingPlaylistTrack(str(i+1),client,cfg,
                                cfg.session.downloads.folder,'Parallel Playlist',i+1,db) for i in range(6)])
                        item={'item_id':'parallel-fixture','source_id':'fixture','media_type':media_type,'quality':4,
                            'download_root':cfg.session.downloads.folder,'source':'qobuz'}
                        Path(item['download_root']).mkdir(parents=True,exist_ok=True)
                        self.d._pause_events[item['item_id']]=asyncio.Event();self.d._cancel_events[item['item_id']]=asyncio.Event()
                        self.d._bind_qobuz_occurrences(item,media)
                        with patch.object(self.d,'_active_item',item):
                            try:
                                await self.d._rip_qobuz_collection(media,item,cfg)
                            finally:
                                self.d._pause_events.pop(item['item_id'],None);self.d._cancel_events.pop(item['item_id'],None)
                    self.assertEqual(counter.active,0);self.assertEqual(counter.peak,limit)
                    files=list(Path(item['download_root']).rglob('*.flac'))
                    self.assertEqual(len(files),12) # Six published FLACs plus six raw evidence snapshots.
                    self.assertEqual(len(item['track_map']),6)
                    self.assertEqual(len(item['completed_occurrences']),6)
                    for path,ident in item['track_map'].items():
                        tags=FLAC(path);source=rows[int(ident)-1]
                        self.assertEqual(len(tags.pictures),1)
                        self.assertEqual(tags['date'],[source['release_date_original']])
                        self.assertEqual(tags['album'],['Parallel Playlist' if media_type=='playlist' else raw['title']])
                        self.assertEqual(await pcm_hash(path),self.checksum)
                        self.assertIsNone(verify_audio(path,.5))
                        for key in ('year','itunesadvisory','mediatype'):self.assertNotIn(key,tags)
                    self.assertEqual(len({Path(a['_snapshot']).parent for values in item['_raw_attempts'].values() for a in values}),1)
                    self.d._cleanup_partial(item)
                    if item.get('_raw_directory'):shutil.rmtree(item['_raw_directory'])
                    self.assertFalse(list(Path(item['download_root']).rglob('*.flac')))
