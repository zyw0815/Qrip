"""Identity-checked catalog enrichment and optional metadata recovery (#120)."""
import asyncio
import re
import unicodedata
from dataclasses import fields, replace
from io import BytesIO

from apple_download_diagnostics import download_diagnostic


CATALOG_TEXT_FIELDS = frozenset(('title', 'artist', 'album', 'album_artist', 'composer', 'genre'))

# Apple includes its localized Music root beside real genres. Treat only exact
# root labels as empty, not specific names such as World Music (#149).
_GENRE_ROOTS = frozenset(value.casefold() for value in (
    'Music', '音乐', '音樂', 'ミュージック', '음악', 'Musique', 'Musik',
    'Música', 'Musica', 'Музыка', 'Muziek', 'Müzik'))


def _genres(values):
    result, seen = [], set()
    for value in values[:16] if isinstance(values, (list, tuple)) else ():
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            continue
        value = value.strip()
        key = unicodedata.normalize('NFKC', value).casefold()
        if key not in _GENRE_ROOTS and key not in seen:
            result.append(value)
            seen.add(key)
    return tuple(result)


def _album_genres(attrs):
    return _genres([attrs.get('primaryGenreName')]) or _genres(attrs.get('genreNames'))


class AlbumGenreLookup:
    """Disambiguate multiple album genres once per album, never by title (#154)."""

    def __init__(self, storefront):
        self.storefront = storefront
        self.cache = {}
        self.lock = asyncio.Lock()

    async def _fetch(self, album_id):
        from gamdl.api.itunes import ItunesApi

        # Do not reuse the authenticated client, or request its English default.
        async with await ItunesApi.create(storefront=self.storefront, language='', search_only=True) as client:
            response = await client.get_lookup_result(album_id)
        rows = response.get('results') if isinstance(response, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if (isinstance(row, dict) and row.get('wrapperType') == 'collection'
                        and str(row.get('collectionId')) == album_id):
                    return _genres([row.get('primaryGenreName')])
        return ()

    async def __call__(self, album_id):
        import httpx
        from gamdl.api.exceptions import GamdlApiError

        if not _id(album_id) or not isinstance(self.storefront, str) or not re.fullmatch('[a-z]{2}', self.storefront):
            return ()
        async with self.lock:
            if album_id not in self.cache:
                # The public lookup is optional. A failure must not suppress
                # catalog tags, retry the song or invalidate the user's login.
                try:
                    result = await asyncio.wait_for(self._fetch(album_id), timeout=2)
                except (GamdlApiError, httpx.HTTPError, OSError, ValueError):
                    result = ()
                self.cache[album_id] = result
            return self.cache[album_id]


def _text(attrs, key):
    value = attrs.get(key)
    return value if isinstance(value, str) and value.strip() and len(value) <= 8192 else None


def _number(attrs, key):
    value = attrs.get(key)
    return value if type(value) is int and 0 < value <= 10000 else None


def _id(value):
    return str(value) if re.fullmatch(r'[0-9]{1,20}', str(value)) and int(value) > 0 else None


def complete_disc_count(records, track_count):
    """Infer a total only for a complete album, never a playlist or selection."""
    if type(track_count) is not int or not records or len(records) != track_count:
        return None
    discs, ids = set(), set()
    for row in records:
        attrs = row.get('attributes') if isinstance(row, dict) else None
        if not isinstance(attrs, dict) or row.get('type') != 'songs':
            return None
        disc, ident = _number(attrs, 'discNumber'), _id(row.get('id'))
        if not disc or not ident or ident in ids:
            return None
        discs.add(disc)
        ids.add(ident)
    return len(discs) if max(discs) == len(discs) else None


class TrackTagLookup:
    """One download, one storefront. Some stores omit songs in album lookups (#168)."""

    def __init__(self, storefront, records):
        self.storefront = storefront.lower() if isinstance(storefront, str) else ''
        self.batches, self.results, self.locks = {}, {}, {}
        ids = list(dict.fromkeys(ident for row in records if isinstance(row, dict) and row.get('type') == 'songs'
                                 and (ident := _id(row.get('id')))))
        for offset in range(0, len(ids), 25):
            batch = tuple(ids[offset:offset + 25])
            self.batches.update(dict.fromkeys(batch, batch))

    async def _fetch(self, batch):
        from gamdl.api.itunes import ItunesApi
        async with await ItunesApi.create(storefront=self.storefront, language='', search_only=True) as client:
            response = await client.get_lookup_result(','.join(batch), entity='song')
        rows = response.get('results') if isinstance(response, dict) else None
        found = {}
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict) or row.get('wrapperType') != 'track' or row.get('kind') != 'song':
                continue
            ident = _id(row.get('trackId'))
            if ident in batch and _id(row.get('collectionId')):
                # Reject ambiguous IDs rather than relying on response order.
                found[ident] = None if ident in found else {
                    key: row.get(key) for key in ('trackId', 'collectionId', 'artistId',
                        'trackExplicitness', 'discNumber', 'discCount', 'trackNumber', 'trackCount')}
        return found

    async def __call__(self, track_id, album_id):
        import httpx
        from gamdl.api.exceptions import GamdlApiError
        batch = self.batches.get(track_id)
        if not batch or not re.fullmatch('[a-z]{2}', self.storefront):
            return None
        async with self.locks.setdefault(batch, asyncio.Lock()):
            if batch not in self.results:
                try:
                    self.results[batch] = await asyncio.wait_for(self._fetch(batch), timeout=3)
                except (GamdlApiError, httpx.HTTPError, OSError, ValueError):
                    # Optional public metadata must never interfere with sign-in or audio.
                    self.results[batch] = {}
            row = self.results[batch].get(track_id)
            if row and (not album_id or _id(row.get('collectionId')) == album_id):
                return row
        return None


async def _supplement(tags, attrs, album_attrs, lookup, album_id):
    # Zero is a real advisory; only a missing value needs a replacement.
    rating = tags.rating
    if rating is None:
        rating = {'explicit': 1, 'clean': 2}.get(_text(attrs, 'contentRating'))
    if rating is None and tags.explicit is True:
        rating = 1
    disc = tags.disc_number or None
    total = tags.disc_total or _number(album_attrs, 'discCount')
    if total and total < (disc or 1):
        total = None
    row = {}
    if lookup and (rating is None or not total):
        row = await lookup(str(tags.title_id), album_id or _id(tags.album_id)) or {}
    if rating is None:
        rating = {'notExplicit': 0, 'explicit': 1, 'cleaned': 2}.get(_text(row, 'trackExplicitness'))
    # Never apply track/disc positions from a conflicting edition.
    row_disc = _number(row, 'discNumber')
    row_track = _number(row, 'trackNumber')
    if (disc and row_disc and disc != row_disc) or (
            tags.track_number and row_track and tags.track_number != row_track):
        row = {}
        row_disc = row_track = None
    disc = disc or row_disc
    if not total and (count := _number(row, 'discCount')) and count >= (disc or 1):
        total = count
    track = tags.track_number or row_track
    count = _number(row, 'trackCount')
    artist_id = _id(row.get('artistId'))
    return replace(tags, rating=rating,
        explicit=tags.explicit if tags.explicit is not None or rating is None else rating == 1,
        disc_number=disc, disc_total=total, track_number=track,
        track_total=tags.track_total or (count if count and count >= (track or 1) else None),
        artist_id=tags.artist_id or (int(artist_id) if artist_id and int(artist_id) < 2**63 else None))


def catalog_album(raw):
    """Use only an explicit album relationship, never a same-name match."""
    ident, attrs = _id(raw.get('qrip_album_id')), raw.get('qrip_album_attributes')
    if ident and isinstance(attrs, dict):
        return ident, attrs
    relationships = raw.get('relationships')
    relation = relationships.get('albums') if isinstance(relationships, dict) else None
    rows = relation.get('data') if isinstance(relation, dict) else None
    albums = {str(row['id']): row for row in (rows[:16] if isinstance(rows, list) else [])
        if isinstance(row, dict) and _id(row.get('id')) and row.get('type', 'albums') == 'albums'}
    if len(albums) != 1:
        return None, {}
    ident, row = next(iter(albums.items()))
    attrs = row.get('attributes')
    return ident, attrs if isinstance(attrs, dict) else {}


def catalog_tags(raw, expected_id, *, album=None, require_core=True):
    from gamdl.download import Tags
    attrs = raw.get('attributes') if isinstance(raw, dict) else None
    if not isinstance(attrs, dict) or raw.get('type', 'songs') != 'songs' or str(raw.get('id')) != str(expected_id) or not _id(expected_id):
        raise ValueError('catalog identity unavailable')
    album_id, album_attrs = catalog_album(raw)
    if album is not None:
        if not album_id or not isinstance(album, dict) or album.get('type', 'albums') != 'albums' or str(album.get('id')) != album_id or not isinstance(album.get('attributes'), dict):
            raise ValueError('album identity unavailable')
        album_attrs = {**album_attrs, **album['attributes']}
    genres = _album_genres(album_attrs)[:1] or _genres(attrs.get('genreNames'))
    rating = attrs.get('contentRating')
    tags = Tags(title=_text(attrs, 'name'), artist=_text(attrs, 'artistName'),
        album=_text(attrs, 'albumName') or _text(album_attrs, 'name'),
        album_artist=_text(attrs, 'albumArtistName') or _text(album_attrs, 'artistName'),
        title_id=int(expected_id), album_id=int(album_id) if album_id else None,
        composer=_text(attrs, 'composerName'), isrc=_text(attrs, 'isrc'),
        track_number=_number(attrs, 'trackNumber'), disc_number=_number(attrs, 'discNumber'),
        track_total=_number(album_attrs, 'trackCount'),
        release_date=_text(attrs, 'releaseDate') or _text(album_attrs, 'releaseDate'), genre=genres,
        copyright=_text(attrs, 'copyright') or _text(album_attrs, 'copyright'),
        compilation=album_attrs.get('isCompilation') if type(album_attrs.get('isCompilation')) is bool else None,
        explicit=True if rating == 'explicit' else False if rating == 'clean' else None)
    if require_core and not all((tags.title, tags.artist, tags.album)):
        raise ValueError('catalog tags incomplete')
    return tags


def _missing(value):
    return value is None or value == () or isinstance(value, str) and not value.strip() or type(value) is int and value <= 0


def library_tags(tags, raw):
    """Use storefront-localized artist text instead of the playback sort alias."""
    album_id, _ = catalog_album(raw)
    day = tags.release_date
    if isinstance(day, str):
        day = re.sub(r"^(\d{4}-\d{2}-\d{2})[T ].*$", r"\1", day)
    return replace(tags, release_date=day, title_sort=None, composer_sort=None,
        comment=None, lyrics=None, artist_sort=tags.album_artist or tags.artist,
        album_id=int(album_id) if album_id else tags.album_id)


def _auth_error(error):
    from gamdl.api.exceptions import GamdlAuthenticationError
    for _ in range(4):
        if error is None:
            break
        if isinstance(error, GamdlAuthenticationError) or getattr(error, 'status_code', None) in (401, 403) or getattr(getattr(error, 'response', None), 'status_code', None) in (401, 403):
            return True
        error = error.__cause__
    return False


def _notice(warnings, kind, error=None):
    code = kind + '_unavailable'
    if not any(row.get('code') == code for row in warnings):
        row = {'code': code}
        if error is not None:
            row['diagnostic'] = download_diagnostic(error, stage='catalog' if kind == 'album_metadata' else kind)
        warnings.append(row)


async def optional_metadata(kind, loader, warnings, *, timeout=20, missing_ok=False):
    """Only optional fetch/parse operations belong here; never file writes."""
    import httpx
    from gamdl.api.exceptions import GamdlApiError
    from gamdl.media.exceptions import GamdlMediaError, StreamNotAvailableError
    if kind not in ('lyrics', 'artwork', 'album_metadata'):
        raise ValueError('invalid optional metadata kind')
    try:
        value = await asyncio.wait_for(loader(), timeout)
    except (GamdlApiError, GamdlMediaError, httpx.HTTPError, TimeoutError, ConnectionError, ValueError) as error:
        if _auth_error(error) or isinstance(error, StreamNotAvailableError):
            raise
        _notice(warnings, kind, error)
        return None
    if value is None and not missing_ok:
        _notice(warnings, kind)
    return value


async def artwork_bytes(cover, size):
    """Reject an error page or invalid image before passing bytes to tag I/O."""
    data = await cover.get_cover_bytes(width=size, height=size, format='jpg')
    if data is None:
        return None
    if not isinstance(data, bytes) or not 0 < len(data) <= 16 * 1024 * 1024:
        raise ValueError('invalid artwork size')

    def check():
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format not in ('JPEG', 'PNG'):
                    raise ValueError('unsupported artwork format')
                image.verify()
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise ValueError('invalid artwork image') from error
    await asyncio.to_thread(check)
    return data


async def resolve_tags(song, raw, codec, wrapper, *, album_loader=None, genre_lookup=None, track_lookup=None):
    from gamdl.download import TagResolver, Tags
    from gamdl.download.exceptions import TagResolutionError
    warnings = []
    if not isinstance(raw, dict) or str(raw.get('id')) != str(song.id):
        raise TagResolutionError('Catalog song identity mismatch')
    try:
        tags = await TagResolver(wrapper_api=wrapper).get_tags(song, codec=codec)
    except Exception as error:
        request = getattr(error, '_qrip_request_diagnostic', {})
        known_playback = isinstance(request, dict) and request.get('service') == 'wrapper' and request.get('operation') == 'wrapper_playback' and request.get('bridge_code') in {'playback_failed', 'playback_unavailable', 'invalid_playback_response'}
        if _auth_error(error) or not (known_playback or isinstance(error, TagResolutionError)):
            raise
        tags = Tags()
        warnings.append({'code': 'catalog_tags_fallback', 'diagnostic': download_diagnostic(error, stage='tagging')})
    if not _missing(tags.title_id) and str(tags.title_id) != str(song.id):
        raise TagResolutionError('Playback song identity mismatch')
    tags = replace(tags, genre=_genres(tags.genre))
    try:
        extra = catalog_tags(raw, song.id, require_core=False)
    except ValueError as error:
        raise TagResolutionError('Matching catalog tags unavailable') from error
    album_id, album_attrs = catalog_album(raw)
    album = None
    # Complete playback text can still be a different localization (#132).
    # Fetch an absent related album even when playback text is complete.
    # Partial catalog responses still fall back field by field, rather than
    # requiring extra optional requests for every omitted attribute (#120).
    needs_album = any(_missing(getattr(extra, key)) for key in ('album', 'album_artist')) or any(
        _missing(getattr(tags, key)) and _missing(getattr(extra, key))
        for key in ('track_total', 'copyright', 'compilation'))
    # A song subgenre is not evidence of its album's primary genre. A full
    # parent already supplied by an album download need not be fetched again.
    needs_genre = not _album_genres(album_attrs) and (not extra.genre or 'qrip_album_attributes' not in raw)
    if album_loader and album_id and ((not album_attrs and needs_album) or needs_genre):
        async def load_album():
            record = await album_loader(album_id)
            if record is not None:
                catalog_tags(raw, song.id, album=record, require_core=False)
            return record
        album = await optional_metadata('album_metadata', load_album, warnings)
    if album is not None:
        extra = catalog_tags(raw, song.id, album=album, require_core=False)
        album_attrs = {**album_attrs, **album['attributes']}
    if genre_lookup and album_id and len(_album_genres(album_attrs)) > 1:
        primary = await genre_lookup(album_id)
        if primary:
            extra = replace(extra, genre=primary)
    changes = {field.name: getattr(extra, field.name) for field in fields(extra)
        if (field.name in CATALOG_TEXT_FIELDS or _missing(getattr(tags, field.name)))
        and not _missing(getattr(extra, field.name))}
    tags = replace(tags, **changes)
    if not all(isinstance(value, str) and value.strip() for value in (tags.title, tags.artist, tags.album)):
        raise TagResolutionError('Required song tags unavailable')
    # Filling absent catalog fields is routine and quiet. Notices describe
    # failed optional requests or a complete playback-tag fallback only.
    tags = await _supplement(tags, raw['attributes'], album_attrs, track_lookup, album_id)
    return replace(tags, album_sort=tags.album), warnings
