"""Qobuz output tags, audio-preserving cleanup and source isolation (#130)."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TXXX
from mutagen.mp4 import MP4
from PIL import Image

from streamrip.media.track import Track
from streamrip.metadata.tagger import tag_file
from test_metadata import ALBUM, TRACK, metadata

FFMPEG = os.environ.get('QRIP_FFMPEG') or shutil.which('ffmpeg')
FORMATS = (('flac', 'flac'), ('mp3', 'libmp3lame'), ('m4a', 'aac'))
OMITTED = {
    'flac': ('ITUNESADVISORY', 'MEDIATYPE', 'YEAR'),
    'mp3': ('TXXX:ITUNESADVISORY', 'TXXX:MEDIATYPE', 'TXXX:YEAR'),
    'm4a': ('rtng', '----:com.apple.iTunes:ITUNESADVISORY',
            '----:com.apple.iTunes:MEDIATYPE', '----:com.apple.iTunes:YEAR'),
}


def postprocess(path, meta, cover=None, source='qobuz'):
    # Qrip retains the original postprocessor before wrapping queue bookkeeping.
    process = getattr(sys.modules.get('download'), '_orig_track_postprocess', Track.postprocess)
    track = SimpleNamespace(is_single=False, download_path=str(path), meta=meta, cover_path=str(cover) if cover else None,
        downloadable=SimpleNamespace(source=source), db=SimpleNamespace(set_downloaded=Mock()),
        config=SimpleNamespace(session=SimpleNamespace(conversion=SimpleNamespace(enabled=False))))
    asyncio.run(process(track))
    track.db.set_downloaded.assert_called_once_with(meta.info.id)


def read(path):
    return {'flac': FLAC, 'mp3': ID3, 'm4a': MP4}[path.suffix[1:]](path)


def seed(path):
    audio = read(path)
    for key in OMITTED[path.suffix[1:]]:
        if path.suffix == '.mp3':
            audio.add(TXXX(encoding=3, desc=key.split(':', 1)[1], text='old value'))
        else:
            audio[key] = [1] if key == 'rtng' else [b'old value'] if path.suffix == '.m4a' else ['old value']
    audio.save(path) if path.suffix == '.mp3' else audio.save()


def fingerprint(path, codec):
    value = subprocess.check_output([FFMPEG, '-nostdin', '-v', 'error', '-xerror', '-err_detect', 'explode',
        '-i', str(path), '-map', '0:a:0', '-vn', '-sn', '-dn', '-c:a', codec, '-f', 'hash', '-hash', 'sha256', '-'])
    return value.decode().strip()


def visible_tags(path):
    audio = read(path)
    if path.suffix == '.mp3':
        return {key: frame.pprint() for key, frame in audio.items()}
    return dict(audio)


class SourceRoutingTests(unittest.TestCase):
    def test_actual_postprocessor_passes_the_download_source_to_the_tagger(self):
        for source in ('qobuz', 'tidal'):
            with patch('streamrip.media.track.tag_file', new=AsyncMock()) as write:
                meta = metadata()
                postprocess(Path('synthetic.flac'), meta, source=source)
                write.assert_awaited_once_with('synthetic.flac', meta, None, source=source)


@unittest.skipUnless(FFMPEG, 'ffmpeg required for actual container fixtures')
class QobuzTagCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cover = self.root / 'cover.jpg'
        Image.new('RGB', (16, 16), 'purple').save(self.cover)
        self.meta = metadata(dict(TRACK, performers='Hans Zimmer, MainArtist - Test Producer, Producer'),
            dict(ALBUM, description='Keep this album description'))

    def fixture(self, extension, codec):
        path = self.root / ('fixture.' + extension)
        subprocess.run([FFMPEG, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.5',
            '-map_metadata', '-1', '-c:a', codec, str(path)], check=True)
        return path

    def assert_clean(self, path):
        audio = read(path)
        for key in OMITTED[path.suffix[1:]]:
            self.assertNotIn(key, audio)
        if path.suffix == '.flac':
            self.assertEqual(audio['date'], ['2014-11-18'])
            self.assertEqual(audio['description'], ['Keep this album description'])
            self.assertEqual(audio['isrc'], [TRACK['isrc']])
            self.assertEqual(audio['upc'], ['0794043201943'])
            self.assertEqual(len(audio.pictures), 1)
        elif path.suffix == '.mp3':
            self.assertEqual(str(audio['TDRC']), '2014')
            self.assertEqual(str(audio['TSRC']), TRACK['isrc'])
            self.assertTrue(audio.getall('APIC'))
        else:
            self.assertEqual(audio['\xa9day'], ['2014'])
            self.assertEqual(audio['----:com.apple.iTunes:ISRC'], [TRACK['isrc'].encode()])
            self.assertTrue(audio['covr'])

    def test_new_qobuz_files_omit_only_the_requested_fields_and_preserve_audio(self):
        before = repr(self.meta)
        for extension, codec in FORMATS:
            with self.subTest(format=extension):
                path = self.fixture(extension, codec)
                control = path.with_name('control.' + extension); shutil.copy2(path, control)
                encoded, pcm = fingerprint(path, 'copy'), fingerprint(path, 'pcm_s32le')
                # The unfiltered source provides a baseline for every other tag.
                postprocess(control, self.meta, self.cover, source='tidal')
                postprocess(path, self.meta, self.cover)
                self.assert_clean(path)
                expected = visible_tags(control)
                for key in OMITTED[extension]: expected.pop(key.lower() if extension == 'flac' else key, None)
                self.assertEqual(visible_tags(path), expected)
                self.assertEqual(fingerprint(path, 'copy'), encoded)
                self.assertEqual(fingerprint(path, 'pcm_s32le'), pcm)
        self.assertEqual(repr(self.meta), before)
        self.assertEqual(self.meta.album.year, '2014')

    def test_preexisting_unwanted_tags_are_removed_and_retagging_is_idempotent(self):
        for extension, codec in FORMATS:
            with self.subTest(format=extension):
                path = self.fixture(extension, codec); seed(path)
                pcm = fingerprint(path, 'pcm_s32le')
                postprocess(path, self.meta, self.cover); self.assert_clean(path)
                first = visible_tags(path)
                # A metadata-only repeat must keep the cover already embedded.
                postprocess(path, self.meta); self.assert_clean(path)
                self.assertEqual(visible_tags(path), first)
                self.assertEqual(fingerprint(path, 'pcm_s32le'), pcm)

    def test_unscoped_legacy_tagger_keeps_its_existing_behavior(self):
        path = self.fixture('flac', 'flac')
        asyncio.run(tag_file(str(path), self.meta, None))
        audio = FLAC(path)
        self.assertEqual(audio['itunesadvisory'], ['0'])
        self.assertEqual(audio['mediatype'], ['album'])
        self.assertEqual(audio['year'], ['2014'])

    def test_missing_release_date_is_not_replaced_by_a_fabricated_year(self):
        path = self.fixture('flac', 'flac')
        meta = metadata(album=dict(ALBUM, release_date_original=None))
        postprocess(path, meta)
        self.assertNotIn('DATE', FLAC(path)); self.assertNotIn('YEAR', FLAC(path))
        self.assertEqual(meta.album.year, 'Unknown')

    def test_apple_music_own_flac_writer_keeps_rating_and_media_type(self):
        from apple_provider import _flac_tags
        path = self.fixture('flac', 'flac')
        tags = SimpleNamespace(rating=1, media_type='song', release_date='2025-11-12', title='Apple fixture')
        _flac_tags(path, tags, self.cover.read_bytes())
        audio = FLAC(path)
        self.assertEqual(audio['ITUNESADVISORY'], ['1'])
        self.assertEqual(audio['APPLE_MEDIA_TYPE'], ['song'])
        self.assertEqual(audio['DATE'], ['2025-11-12'])
        self.assertEqual(len(audio.pictures), 1)
