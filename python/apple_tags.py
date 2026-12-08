"""Recover ancillary tags only after an identified Wrapper playback error (#120)."""
import re

from apple_download_diagnostics import download_diagnostic


def catalog_tags(raw, expected_id):
    from gamdl.download import Tags
    attrs = raw.get('attributes') if isinstance(raw, dict) else None
    if not isinstance(attrs, dict) or str(raw.get('id')) != str(expected_id) or not re.fullmatch(r'[0-9]+', str(expected_id)):
        raise ValueError('catalog identity unavailable')

    def text(key):
        value = attrs.get(key)
        return value if isinstance(value, str) and value.strip() and len(value) <= 8192 else None

    def number(key):
        value = attrs.get(key)
        return value if type(value) is int and 0 < value <= 10000 else None

    if not all(text(key) for key in ('name', 'artistName', 'albumName')):
        raise ValueError('catalog tags incomplete')
    genres = attrs.get('genreNames')
    genres = tuple(value for value in genres[:16] if isinstance(value, str) and 0 < len(value) <= 256) if isinstance(genres, list) else ()
    rating = attrs.get('contentRating')
    return Tags(title=text('name'), artist=text('artistName'), album=text('albumName'),
        title_id=int(expected_id), composer=text('composerName'), isrc=text('isrc'),
        track_number=number('trackNumber'), disc_number=number('discNumber'),
        release_date=text('releaseDate'), genre=genres,
        explicit=True if rating == 'explicit' else False if rating == 'clean' else None)


async def resolve_tags(song, raw, codec, wrapper):
    from gamdl.download import TagResolver
    try:
        return await TagResolver(wrapper_api=wrapper).get_tags(song, codec=codec), None
    except Exception as error:
        from gamdl.api.exceptions import GamdlAuthenticationError
        if isinstance(error, GamdlAuthenticationError) or getattr(error, 'status_code', None) in (401, 403):
            raise
        request = getattr(error, '_qrip_request_diagnostic', {})
        # Do not conceal authentication, worker failures, cancellation or a
        # failed media/license operation as an optional metadata problem.
        if not isinstance(request, dict) or request.get('service') != 'wrapper' or request.get('operation') != 'wrapper_playback' or request.get('bridge_code') not in {'playback_failed', 'playback_unavailable', 'invalid_playback_response'}:
            raise
        try:
            tags = catalog_tags(raw, song.id)
        except ValueError:
            raise error
        return tags, {'code': 'catalog_tags_fallback', 'diagnostic': download_diagnostic(error, stage='tagging')}
