"""Windows-safe output budgets and private publication recovery (#148)."""
import errno
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import mkdtemp

from apple_music import AppleMusicError

MAX_PATH_UNITS = 240
MAX_ROOT_UNITS = 180
COLLISION_RESERVE = 16
MIN_COMPONENT_UNITS = 12
OPERATIONS = {'root_check', 'path_plan', 'source_check', 'destination_check', 'mkdir', 'backup', 'replace'}
PROBLEMS = {'path_too_long', 'source_missing', 'destination_missing', 'io'}


def path_units(value):
    return len(str(value).encode('utf-16-le', errors='surrogatepass')) // 2


def sanitize_output(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, allowed in (('operation', OPERATIONS), ('problem', PROBLEMS),
                         ('rollback', {'not_needed', 'completed', 'failed'})):
        if isinstance(value.get(key), str) and value[key] in allowed:
            result[key] = value[key]
    for key in ('path_units', 'parent_units', 'root_units', 'component_units', 'limit_units', 'root_limit_units', 'rollback_errors'):
        number = value.get(key)
        if type(number) is int and 0 <= number <= 1000000:
            result[key] = number
    for key in ('source_exists', 'parent_exists', 'backups_retained', 'cleanup_failed'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    return result


def _length_error(root, candidate=None):
    error = AppleMusicError('output_path_too_long',
        'The output path cannot fit safely on Windows. Choose a shorter download folder or fewer folder levels.')
    fields = {'operation': 'path_plan' if candidate is not None else 'root_check',
        'problem': 'path_too_long', 'root_units': path_units(root), 'limit_units': MAX_PATH_UNITS,
        'root_limit_units': MAX_ROOT_UNITS}
    if candidate is not None:
        fields.update(path_units=path_units(candidate), parent_units=path_units(candidate.parent))
    error._qrip_output_diagnostic = fields
    return error


def validate_root(root):
    if sys.platform == 'win32' and path_units(root) > MAX_ROOT_UNITS:
        raise _length_error(root)


def shorten_component(value, limit):
    if path_units(value) <= limit:
        return value
    if limit < MIN_COMPONENT_UNITS:
        raise ValueError('Insufficient output component budget')
    suffix = '~' + hashlib.sha256(value.encode('utf-8', errors='surrogatepass')).hexdigest()[:10]
    prefix, used = [], 0
    for char in value:
        width = path_units(char)
        if used + width > limit - len(suffix):
            break
        prefix.append(char); used += width
    return (''.join(prefix).rstrip(' .') or '_') + suffix


def output_candidate(root, folders, stem, extension, disc=None):
    """Reserve suffix space and keep parent names independent of track length.

    Earlier folder levels get a fixed budget with room for later levels. A long
    track or CD10 must not move one album into a differently-shortened parent.
    No global long-path policy or extended namespace is required (#148).
    """
    if sys.platform != 'win32':
        parent = root.joinpath(*folders)
        return (parent / disc if disc else parent) / (stem + extension)
    validate_root(root)
    available = MAX_PATH_UNITS - COLLISION_RESERVE - path_units(root) - 1
    disc_reserve = 8 if disc else 0  # /CD10000, independent of this track's disc.
    file_reserve = min(64, max(24, (available - disc_reserve) // 3))
    folder_budget = available - disc_reserve - 1 - file_reserve
    remaining = folder_budget - max(0, len(folders) - 1)
    fitted = []
    for index, component in enumerate(folders):
        limit = remaining - MIN_COMPONENT_UNITS * (len(folders) - index - 1)
        if limit < MIN_COMPONENT_UNITS:
            raise _length_error(root, root.joinpath(*folders, stem + extension))
        part = shorten_component(component, limit)
        fitted.append(part); remaining -= path_units(part)
    parent = root.joinpath(*fitted)
    if disc:
        parent /= disc
    stem_limit = MAX_PATH_UNITS - COLLISION_RESERVE - path_units(parent) - 1 - path_units(extension)
    if stem_limit < MIN_COMPONENT_UNITS:
        raise _length_error(root, parent / (stem + extension))
    return parent / (shorten_component(stem, stem_limit) + extension)


def _exists(path):
    if path is None:
        return None
    try:
        return path.exists()
    except OSError:
        return None


def publication_failure(error, operation, root, source=None, destination=None):
    fields = {'operation': operation, 'problem': 'io', 'root_units': path_units(root)}
    if destination is not None:
        fields.update(path_units=path_units(destination), parent_units=path_units(destination.parent),
            component_units=path_units(destination.name), parent_exists=_exists(destination.parent))
    if source is not None:
        fields['source_exists'] = _exists(source)
    code = None
    if getattr(error, 'winerror', None) == 206 or getattr(error, 'errno', None) == errno.ENAMETOOLONG:
        code, fields['problem'] = 'output_path_too_long', 'path_too_long'
    elif isinstance(error, FileNotFoundError):
        if operation == 'source_check' or (operation == 'replace' and fields.get('source_exists') is False):
            code, fields['problem'] = 'output_source_missing', 'source_missing'
        elif fields.get('parent_exists') is False or (operation == 'backup' and fields.get('source_exists') is False):
            code, fields['problem'] = 'output_destination_missing', 'destination_missing'
    if code:
        messages = {'output_path_too_long': 'The final output path is too long. Choose a shorter folder or template.',
            'output_source_missing': 'The verified temporary audio file disappeared before publication. Retry the download.',
            'output_destination_missing': 'The destination folder became unavailable during publication. Check the drive and retry.'}
        wrapped = AppleMusicError(code, messages[code])
    else:
        wrapped = error
    wrapped._qrip_output_diagnostic = sanitize_output(fields)
    return wrapped


class PublicationWorkspace:
    """Never remove original-file backups after an unsuccessful rollback."""
    def __init__(self, root):
        self.root = root
        self.path = None
        self.retained = False
        self.cleanup_failed = False
        self._identity = None
        self._resolved_path = None

    def __enter__(self):
        try:
            self.path = Path(mkdtemp(prefix='.qrip-apple-', dir=self.root))
        except OSError as primary:
            error = publication_failure(primary, 'mkdir', self.root, destination=self.root / '.qrip-apple-work')
            if error is primary:
                raise
            raise error from primary
        info = self.path.stat()
        self._identity = (info.st_dev, info.st_ino)
        self._resolved_path = self.path.resolve()
        return self

    def retain(self, originals):
        self.retained = True  # Set before best-effort private recovery metadata.
        try:
            record = {'schema_version': 1, 'backups': [
                {'backup': str(backup.relative_to(self.path)), 'destination': str(destination)}
                for backup, destination in originals]}
            (self.path / 'publication-recovery.json').write_text(json.dumps(record), encoding='utf-8')
        except (OSError, ValueError):
            pass

    def __exit__(self, *exc):
        if not self.retained:
            try:
                info = self.path.stat()
                if (self.path.is_symlink() or self.path.resolve() != self._resolved_path
                        or (info.st_dev, info.st_ino) != self._identity):
                    raise OSError('The private working folder changed.')
                shutil.rmtree(self.path)
            except OSError:
                # A cleanup problem must not mask the publication failure or
                # turn an already-committed album into a failed download.
                self.retained = self.cleanup_failed = True
                if len(exc) > 1 and isinstance(exc[1], BaseException):
                    fields = getattr(exc[1], '_qrip_output_diagnostic', None)
                    if isinstance(fields, dict):
                        fields['cleanup_failed'] = True
