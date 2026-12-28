"""Select reviewed stable guest inputs. No paths, URLs or commands from the index."""
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import sys
import urllib.request

DEBIAN = {
    'component': 'debian', 'version': '20261103-2651',
    'url': 'https://cloud.debian.org/images/cloud/trixie/20261103-2651/debian-13-genericcloud-arm64-20261103-2651.qcow2',
    'size': 337641472,
    'sha256': '178e4a70e7a35e1dc7f3b5c319fb30dea8878a948d0ae7447756597871f12b7c',
}
INDEXES = (
    'https://raw.githubusercontent.com/zyw0815/Qrip/main/config/runtime-catalog-v1.json',
    'https://api.github.com/repos/zyw0815/Qrip/contents/config/runtime-catalog-v1.json?ref=main',
)
_TARGETS = {'debian': ('darwin', 'arm64', r'[0-9]{8}-[0-9]{1,6}'),
            'ubuntu': ('windows', 'x64', r'24\.04\.[0-9]{1,6}'),
            'wsl': ('windows', 'x64', r'3\.[0-9]{1,6}\.[0-9]{1,6}\.0')}
# Compatibility refers to the bootstrap/guest protocol, not the desktop version.
PROTOCOL = 1


def _version(spec):
    return tuple(map(int, re.split('[.-]', spec['version'])))


def _reviewed(kind, row, build):
    if not isinstance(row, dict) or row.get('component') != kind:
        return
    system, arch, pattern = _TARGETS[kind]
    if (row.get('platform') != system or row.get('arch') != arch or row.get('channel') != 'stable'
            or not all(type(row.get(field)) is int for field in ('size', 'min_build', 'min_protocol', 'max_protocol'))
            or not row['min_protocol'] <= PROTOCOL <= row['max_protocol']
            or not 0 <= row['min_build'] <= build or not 0 < row['size'] <= 1024**3
            or not isinstance(row.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', row['sha256'])
            or not isinstance(row.get('version'), str) or not re.fullmatch(pattern, row['version'])):
        return
    spec = {key: row[key] for key in ('component', 'version', 'sha256', 'size')}
    version = spec['version']
    if kind == 'wsl':
        if (type(row.get('asset_id')) is not int or not 1 <= row['asset_id'] <= 10**15
                or not isinstance(row.get('product'), str)
                or not re.fullmatch(r'\{[A-F0-9]{8}(?:-[A-F0-9]{4}){3}-[A-F0-9]{12}\}', row['product'])):
            return
        spec.update(product=row['product'], asset_id=row['asset_id'],
            url=f'https://github.com/microsoft/WSL/releases/download/{version[:-2]}/wsl.{version}.x64.msi')
    elif kind == 'ubuntu':
        spec['url'] = f'https://releases.ubuntu.com/{version}/ubuntu-{version}-wsl-amd64.wsl'
    else:
        spec['url'] = f'https://cloud.debian.org/images/cloud/trixie/{version}/debian-13-genericcloud-arm64-{version}.qcow2'
    return spec


def sources(spec):
    url = spec['url']
    kind = spec.get('component')
    if kind == 'debian':
        other = url.replace('cloud.debian.org/images/', 'cdimage.debian.org/cdimage/')
    elif kind == 'ubuntu':
        other = url.replace('releases.ubuntu.com/', 'mirrors.edge.kernel.org/ubuntu-releases/')
    elif kind == 'wsl' and spec.get('asset_id'):
        other = f"https://api.github.com/repos/microsoft/WSL/releases/assets/{spec['asset_id']}"
    else:
        return (url,)
    return (url, other) if url != other else (url,)


def tls_context():
    # The frozen OpenSSL default path may not contain the host root store.
    import certifi
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def _read_index(url):
    request = urllib.request.Request(url, headers={'Accept': 'application/vnd.github.raw+json',
        'User-Agent': 'Qrip-Runtime/1'})
    with urllib.request.urlopen(request, context=tls_context(), timeout=5) as response:
        if response.geturl() != url or response.status != 200:
            raise ValueError('catalog_source')
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('catalog_size')
    index = json.loads(raw)
    if (not isinstance(index, dict) or type(index.get('schema')) is not int or index['schema'] != 1
            or not isinstance(index.get('components'), list) or len(index['components']) > 128):
        raise ValueError('catalog_schema')
    return index['components']


def _cached(spec, directory):
    from windows_system import sha256
    path = Path(directory) / spec['url'].rsplit('/', 1)[1]
    try:
        return (not path.is_symlink() and path.is_file() and path.stat().st_size == spec['size']
                and sha256(path) == spec['sha256'])
    except OSError:
        return False


def select_component(kind, fallback, directory, *, cancelled=None, notify=None, required_sha=None, build=None):
    """Only call on demand. Never let a changing index replace an interrupted install."""
    from windows_system import WindowsSetupError
    if not fallback.get('url') or 'version' not in fallback:
        return fallback
    if cancelled and cancelled.is_set():
        raise WindowsSetupError('runtime_cancelled')
    if required_sha == fallback['sha256'] or (not required_sha and _cached(fallback, directory)):
        return fallback
    if type(build) is not int:
        if kind == 'debian':
            import platform
            build = int(platform.mac_ver()[0].split('.')[0] or 0)
        else:
            build = 19041
    # Source checkouts use the checked-in pins unless explicitly testing the production index.
    if getattr(sys, 'frozen', False) or os.getenv('QRIP_RUNTIME_CATALOG_ONLINE') == '1':
        for i, url in enumerate(INDEXES):
            if cancelled and cancelled.is_set():
                raise WindowsSetupError('runtime_cancelled')
            detail = dict(component=kind, stage='catalog', attempt=i+1, max_attempts=len(INDEXES),
                          source='alternate' if i else 'primary')
            if notify:
                notify(detail)
            try:
                rows = _read_index(url)
            except (ValueError, OSError, RecursionError, EOFError, http.client.HTTPException) as exc:
                if notify:
                    from windows_system import _transport_failure
                    info = _transport_failure(fallback, exc).download if isinstance(exc, OSError) else {'reason': 'response'}
                    notify({**detail, **info})
                continue
            eligible = {}
            for row in rows:
                spec = _reviewed(kind, row, build)
                if not spec or _version(spec) <= _version(fallback):
                    continue
                # Ambiguous entries must never repin a released version.
                key = _version(spec)
                if key in eligible and eligible[key] != spec:
                    eligible[key] = None
                else:
                    eligible[key] = spec
            for key in sorted(eligible, reverse=True):
                spec = eligible[key]
                if spec and (not required_sha or spec['sha256'] == required_sha):
                    return spec
    if required_sha:
        raise WindowsSetupError('component_checksum_failed',
            download={'component': kind, 'reason': 'checksum', 'stage': 'catalog'})
    return fallback
