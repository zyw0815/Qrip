"""Qrip naming fields and exact legacy-preset migration (#140)."""
import re
import string

FOLDER_FIELDS = {'upc', 'barcode', 'release_type', 'quality', 'explicit', 'artist', 'album', 'year', 'bit_depth', 'sampling_rate', 'albumartist', 'title', 'id', 'container', 'albumcomposer'}
FILE_FIELDS = {'track', 'tracknumber', 'title', 'artist', 'album', 'year', 'bit_depth', 'sampling_rate',
               'id', 'albumartist', 'albumcomposer', 'composer', 'explicit', 'disc', 'discnumber', 'container'}
LEGACY_PRESETS = {
    'folder_format': {'{albumartist} — {title} ({year})', '{albumartist} — {title}'},
    'track_format': {'{artist} — {title}', '{tracknumber} — {title}', '{tracknumber} {artist} — {title}'},
}


def migrate_preset(key, value):
    # Do not rewrite custom templates, song titles, or already-downloaded paths.
    return value.replace(' — ', ' - ') if isinstance(value, str) and value in LEGACY_PRESETS.get(key, ()) else value


def validate_template(value, kind):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024 or '\x00' in value:
        raise ValueError('Invalid naming template')
    fields = FOLDER_FIELDS if kind == 'folder' else FILE_FIELDS
    found = False
    for _, field, spec, conversion in string.Formatter().parse(value):
        if field is None:
            continue
        found = True
        if field not in fields or conversion or (spec and not re.fullmatch(r'0?[1-4]d', spec)):
            raise ValueError('Unsupported naming placeholder')
    if not found:
        raise ValueError('A naming template needs a placeholder')
    if kind == 'folder':
        relative = value.replace('\\', '/')
        if relative.startswith('/') or re.match(r'^[a-zA-Z]:', relative) or any(part in ('.', '..') for part in relative.split('/')):
            raise ValueError('A folder template must be relative')
    return value
