"""Catalog-localized text wins; playback remains field-wise fallback (#132)."""
import asyncio
from dataclasses import replace
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gamdl.download import Tags
from gamdl.download.exceptions import TagResolutionError
from gamdl.media import SongCodec

from apple_tags import resolve_tags

TEXT_FIELDS = ('title', 'artist', 'album', 'album_artist', 'composer', 'genre')
ALBUM = {'id':'2', 'type':'albums', 'attributes':{'name':'曲库专辑', 'artistName':'曲库专辑艺人',
    'genreNames':['国语流行'], 'trackCount':12, 'copyright':'Catalog copyright', 'isCompilation':False}}
RAW = {'id':'1', 'type':'songs', 'attributes':{'name':'曲库歌曲', 'artistName':'曲库艺人',
    'albumName':'曲库专辑', 'composerName':'曲库作曲', 'genreNames':['国语流行'],
    'isrc':'CATALOG123', 'trackNumber':2, 'discNumber':1, 'releaseDate':'2026-11-13',
    'contentRating':'explicit'}, 'relationships':{'albums':{'data':[ALBUM]}}}
PLAYBACK = Tags(title='Playback song', artist='Playback artist', album='Playback album',
    album_artist='Playback album artist', composer='Playback composer', genre=('Mandopop',),
    title_id=1, album_id=2, track_number=9, track_total=20, disc_number=3, disc_total=4,
    release_date='2026-11-13T12:00:00Z', copyright='Playback copyright', compilation=True,
    explicit=False, isrc='PLAYBACK123', lyrics='Original lyrics', storefront=143465)


class CatalogTextTests(unittest.IsolatedAsyncioTestCase):
    async def resolve(self, raw=RAW, playback=PLAYBACK, *, album=ALBUM, error=None, codec=SongCodec.ALAC):
        loader=AsyncMock(side_effect=error, return_value=album)
        with patch('gamdl.download.TagResolver.get_tags',new=AsyncMock(return_value=playback)) as fetch:
            tags,warnings=await resolve_tags(SimpleNamespace(id='1'),raw,codec,object(),album_loader=loader)
        return tags,warnings,loader,fetch

    async def test_catalog_text_overrides_complete_english_playback_for_every_codec(self):
        for codec in (SongCodec.ALAC, SongCodec.AAC):
            with self.subTest(codec=codec):
                tags,warnings,loader,fetch=await self.resolve(codec=codec)
                self.assertEqual(tuple(getattr(tags,k) for k in TEXT_FIELDS),
                    ('曲库歌曲','曲库艺人','曲库专辑','曲库专辑艺人','曲库作曲',('国语流行',)))
                self.assertEqual(warnings,[]);loader.assert_not_awaited()
                self.assertEqual(tags.album_sort, '曲库专辑')
                self.assertEqual(fetch.call_args.kwargs['codec'],codec)

    async def test_non_text_playback_fields_are_not_replaced(self):
        tags,_,_,_=await self.resolve()
        for key in ('title_id','album_id','track_number','track_total','disc_number','disc_total',
                'release_date','copyright','compilation','explicit','isrc','lyrics','storefront'):
            with self.subTest(key=key):self.assertEqual(getattr(tags,key),getattr(PLAYBACK,key))

    async def test_each_absent_catalog_field_preserves_its_own_playback_value(self):
        for field,key in (('title','name'),('artist','artistName'),('composer','composerName'),('genre','genreNames')):
            for bad in (None,'', '   ', [], {}):
                with self.subTest(field=field,bad=bad):
                    raw={**RAW,'attributes':{**RAW['attributes'],key:bad}}
                    if field=='genre':raw['relationships']={}
                    tags,warnings,_,_=await self.resolve(raw)
                    self.assertEqual(getattr(tags,field),getattr(PLAYBACK,field))
                    self.assertEqual(tags.album,'曲库专辑');self.assertEqual(warnings,[])

    async def test_absent_song_album_name_uses_matching_album_catalog_before_playback(self):
        raw={**RAW,'attributes':{**RAW['attributes'],'albumName':None}}
        tags,warnings,loader,_=await self.resolve(raw)
        self.assertEqual(tags.album,'曲库专辑');self.assertEqual(warnings,[]);loader.assert_not_awaited()

    async def test_missing_catalog_album_text_falls_back_without_guessing_a_relationship(self):
        raw={**RAW,'attributes':{**RAW['attributes'],'albumName':None},'relationships':{}}
        tags,warnings,loader,_=await self.resolve(raw)
        self.assertEqual((tags.album,tags.album_artist),(PLAYBACK.album,PLAYBACK.album_artist))
        self.assertEqual(tags.title,'曲库歌曲');self.assertEqual(warnings,[]);loader.assert_not_awaited()

    async def test_explicit_song_album_artist_avoids_album_lookup_when_playback_complete(self):
        raw={**RAW,'attributes':{**RAW['attributes'],'albumArtistName':'歌曲内专辑艺人'},
            'relationships':{'albums':{'data':[{'id':'2','type':'albums','attributes':{'genreNames':['Pop']}}]}}}
        tags,warnings,loader,_=await self.resolve(raw)
        self.assertEqual(tags.album_artist,'歌曲内专辑艺人');self.assertEqual(warnings,[]);loader.assert_not_awaited()

    async def test_album_artist_is_localized_even_when_playback_is_complete(self):
        raw={**RAW,'relationships':{'albums':{'data':[{'id':'2','type':'albums'}]}}}
        tags,warnings,loader,_=await self.resolve(raw)
        self.assertEqual(tags.album_artist,'曲库专辑艺人');self.assertEqual(warnings,[]);loader.assert_awaited_once_with('2')

    async def test_partial_embedded_album_metadata_uses_playback_for_missing_album_artist(self):
        raw={**RAW,'relationships':{'albums':{'data':[{'id':'2','type':'albums','attributes':{'name':'曲库专辑','genreNames':['Pop']}}]}}}
        tags,warnings,loader,_=await self.resolve(raw)
        self.assertEqual(tags.album_artist,PLAYBACK.album_artist)
        self.assertEqual(tags.album,'曲库专辑');self.assertEqual(warnings,[]);loader.assert_not_awaited()

    async def test_album_lookup_timeout_keeps_available_catalog_text_and_playback_fallback(self):
        raw={**RAW,'relationships':{'albums':{'data':[{'id':'2','type':'albums'}]}}}
        tags,warnings,loader,_=await self.resolve(raw,error=TimeoutError('private response'))
        self.assertEqual((tags.title,tags.album_artist),('曲库歌曲',PLAYBACK.album_artist))
        self.assertEqual(warnings[0]['code'],'album_metadata_unavailable');self.assertNotIn('private',str(warnings))
        loader.assert_awaited_once_with('2')

    async def test_unrelated_album_response_never_overwrites_playback_album_artist(self):
        raw={**RAW,'relationships':{'albums':{'data':[{'id':'2','type':'albums'}]}}}
        tags,warnings,_,_=await self.resolve(raw,album={**ALBUM,'id':'9'})
        self.assertEqual(tags.album_artist,PLAYBACK.album_artist)
        self.assertEqual(warnings[0]['code'],'album_metadata_unavailable')

    async def test_unrelated_song_identity_still_rejected(self):
        with self.assertRaises(TagResolutionError):await self.resolve({**RAW,'id':'9'})
        with self.assertRaises(TagResolutionError):await self.resolve(playback=replace(PLAYBACK,title_id=9))

    async def test_album_authentication_and_cancellation_still_propagate(self):
        raw={**RAW,'relationships':{'albums':{'data':[{'id':'2','type':'albums'}]}}}
        forbidden=ValueError('private');forbidden.status_code=403
        for error in (forbidden,asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                await self.resolve(raw,error=error)

    async def test_english_catalog_is_kept_as_original_text_without_translation(self):
        raw={**RAW,'attributes':{**RAW['attributes'],'name':'Catalog original','artistName':'Original artist',
            'albumName':'Original album','composerName':'Original composer','genreNames':['Rock']},
            'relationships':{'albums':{'data':[{**ALBUM,'attributes':{**ALBUM['attributes'],'artistName':'Original album artist','genreNames':['Rock']}}]}}}
        tags,warnings,_,_=await self.resolve(raw)
        self.assertEqual(tuple(getattr(tags,k) for k in TEXT_FIELDS),
            ('Catalog original','Original artist','Original album','Original album artist','Original composer',('Rock',)))
        self.assertEqual(warnings,[])

    async def test_both_sources_missing_optional_text_does_not_fabricate_it(self):
        raw={**RAW,'attributes':{k:v for k,v in RAW['attributes'].items() if k not in ('composerName','genreNames')},'relationships':{}}
        tags,warnings,_,_=await self.resolve(raw,playback=replace(PLAYBACK,composer=None,genre=()))
        self.assertIsNone(tags.composer);self.assertEqual(tags.genre,());self.assertEqual(warnings,[])
