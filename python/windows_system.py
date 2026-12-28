"""Fixed Windows prerequisites for Qrip's WSL2 runtime; no guest/account work.

Under UAC, repair the pinned Microsoft WSL MSI and Virtual Machine Platform,
or enable the WSL optional feature when explicitly required. Never change default distributions, boot configuration or global
WSL settings. A reboot is reported to the desktop and is never initiated here.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import errno
import shutil
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import threading
import urllib.request
import urllib.error

WSL = {
    'component': 'wsl', 'asset_id': 690574807,
    'version': '3.0.5.0',
    'size': 367788032,
    'url': 'https://github.com/microsoft/WSL/releases/download/3.0.5/wsl.3.0.5.0.x64.msi',
    'sha256': '2313efc5873e3f8552f42e77f950fabd913c0289078fa89d2100f3421a525eaa',
    'product': '{8ACC61B3-7BB9-4E69-9382-B0F4AA8F2677}',
}
ROOTFS = {
    'component': 'ubuntu', 'version': '24.04.5',
    'url': 'https://releases.ubuntu.com/24.04.5/ubuntu-24.04.5-wsl-amd64.wsl',
    'sha256': 'bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e',
    'size': 388975696,
}


class WindowsSetupError(RuntimeError):
    def __init__(self, code, *, download=None):
        super().__init__(code)
        self.download = download


OPTIONAL_REQUIRED = 'wsl_optional_component_required'
OPTIONAL_SYMBOL = 'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED'
SERVICE_ERRORS = {OPTIONAL_SYMBOL, 'ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
    'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED',
    'RPC_S_SERVER_UNAVAILABLE', 'REGDB_E_CLASSNOTREG'}
SERVICE_FAILURE_CODES = {OPTIONAL_REQUIRED, 'wsl_service_start_failed', 'wsl_service_start_timeout', 'wsl_service_disabled',
    'wsl_service_access_denied', 'wsl_service_command_unavailable', 'wsl_service_missing'}


def windows_support(build, architecture, product_type=None):
    # WSL 3.0.5 declares build 19041 as its desktop package floor (#123).
    if type(build) is not int or not isinstance(architecture, str) or architecture.upper() != 'AMD64':
        return 'unsupported'
    if build >= 22000:
        return 'win11'
    return 'win10_experimental' if build >= 19041 and type(product_type) is int and product_type == 1 else 'unsupported'


def safe_system_diagnostics(inspection, repair):
    """Fixed fields only; never export boot times, paths or helper nonces (#121)."""
    inspection = inspection if isinstance(inspection, dict) else {}
    repair = repair if isinstance(repair, dict) else {}
    checks = {}
    for key in ('supported', 'virtualization_available', 'hypervisor', 'virtualization',
            'pinned_msi_installed', 'wsl_ready', 'reboot_required', 'detection_failed'):
        if type(inspection.get(key)) is bool:
            checks[key] = inspection[key]
    for key, low, high in (('build', 0, 9999999), ('feature', 0, 4), ('os_product_type', 1, 3),
            ('wsl_version_exit', -2147483648, 4294967295),
            ('wsl_control_exit', -2147483648, 4294967295), ('wsl_control_winerror', 0, 65535)):
        value = inspection.get(key)
        if type(value) is int and low <= value <= high:
            checks[key] = value
    for key, values in (('architecture', ('AMD64', 'ARM64', 'x86')),
            ('windows_support', ('win10_experimental', 'win11', 'unsupported')),
            ('service', ('Missing', 'Running', 'Stopped', 'StartPending', 'StopPending', 'Paused', 'PausePending', 'ContinuePending')),
            ('service_start_type', ('Automatic', 'Manual', 'Disabled')),
            ('wsl_version_check', ('not_run', 'completed', 'failed', 'timeout', 'unavailable')),
            ('wsl_control_check', ('not_run', 'completed', 'failed', 'timeout', 'unavailable')),
            ('inspection_state', ('running', 'completed', 'failed')),
            ('wsl_control_error', SERVICE_ERRORS)):
        if isinstance(inspection.get(key), str) and inspection[key] in values:
            checks[key] = inspection[key]
    for key in ('wsl_version', 'installed_wsl_version'):
        value = inspection.get(key)
        if isinstance(value, str) and re.fullmatch(r'\d{1,6}(?:\.\d{1,6}){3}', value):
            checks[key] = value
    result = {}
    for key, values in (('result_state', ('missing', 'pending', 'invalid', 'available')),
            ('postcheck', ('passed', 'failed')),
            ('stage', ('signature', 'feature', 'wsl_feature', 'msi', 'complete'))):
        if repair.get(key) in values:
            result[key] = repair[key]
    for key in ('success', 'reboot_required'):
        if type(repair.get(key)) is bool:
            result[key] = repair[key]
    for key in ('feature_exit', 'msi_exit'):
        value = repair.get(key)
        if type(value) is int and -2147483648 <= value <= 4294967295:
            result[key] = value
    return {'checks': checks, 'repair': result}


def version_tuple(value):
    return tuple(map(int, value.split('.'))) if isinstance(value, str) and re.fullmatch(r'\d{1,6}(?:\.\d{1,6}){3}', value) else ()


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def powershell(script, *, timeout=60, runner=subprocess.run):
    home = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0'
    binary = home / 'powershell.exe'
    environment = dict(os.environ)
    # A PowerShell 7 parent exports Core-only module paths. Our fixed 5.1 host
    # must load its own CIM/Appx/signature modules, not incompatible ones (#121).
    environment['PSModulePath'] = os.pathsep.join((str(home / 'Modules'),
        str(Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'WindowsPowerShell/Modules')))
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    try:
        result = runner([str(binary), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False, env=environment, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        raise WindowsSetupError('windows_command_failed') from None
    if result.returncode:
        raise WindowsSetupError('windows_command_failed')
    try:
        return json.loads(result.stdout.decode('utf-8-sig'))
    except (ValueError, UnicodeError):
        raise WindowsSetupError('windows_response_invalid') from None


def secure_directory(directory):
    """Limit a new Qrip-private tree using NTFS ACLs, not POSIX mode bits."""
    directory = Path(directory)
    if directory.resolve() != directory.absolute() or directory == Path(directory.anchor):
        raise WindowsSetupError('runtime_permissions_failed')
    directory.mkdir(parents=True, exist_ok=True)
    script = fr"""$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$path={ps_literal(directory)}
& "$env:SystemRoot\System32\icacls.exe" $path /inheritance:r /grant:r "*$($sid):(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) {{ throw 'acl_failed' }}
@{{secured=$true}} | ConvertTo-Json -Compress
"""
    if powershell(script).get('secured') is not True:
        raise WindowsSetupError('runtime_permissions_failed')


def _failure(spec, reason, status=None):
    # Neither filenames, response bodies nor signed redirect URLs belong in diagnostics.
    detail = {'component': spec.get('component', 'wsl' if spec is WSL else 'ubuntu'), 'reason': reason}
    if type(status) is int and 100 <= status <= 599:
        detail['http_status'] = status
    code = 'component_checksum_failed' if reason in ('checksum', 'incomplete') else 'component_download_failed'
    return WindowsSetupError(code, download=detail)


def _transport_failure(spec, error):
    if isinstance(error, urllib.error.HTTPError):
        return _failure(spec, 'http', error.code)
    cause = getattr(error, 'reason', error)
    for kind, reason in ((socket.gaierror, 'dns'), (TimeoutError, 'timeout'), (ssl.SSLError, 'tls')):
        if isinstance(cause, kind):
            return _failure(spec, reason)
    return _failure(spec, 'connection')


def _check_cache_directory(spec, destination):
    # Check the cache entry itself, not OS aliases above it (e.g. macOS /var).
    directory = destination.parent
    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve() != directory.parent.resolve() / directory.name:
        raise _failure(spec, 'io')


def import_component(spec, source, destination, *, cancelled=None):
    """Copy a local file into a private staging file, not directly into the live cache."""
    source, destination = Path(source), Path(destination)
    cancelled = cancelled or threading.Event()
    temporary = destination.with_name('.import-' + secrets.token_hex(12))
    try:
        if cancelled.is_set():
            raise WindowsSetupError('runtime_cancelled')
        if (not source.is_absolute() or source.drive.startswith('\\\\') or source.is_symlink()
                or source.suffix.lower() != destination.suffix or not source.is_file()
                or source.stat().st_size != spec['size']):
            raise _failure(spec, 'checksum')
        with _cache_lock(spec, destination):
            _space(spec, destination.parent, spec["size"])
            digest = hashlib.sha256()
            received = 0
            with source.open('rb') as src, temporary.open('xb') as dst:
                while chunk := src.read(1024 * 1024):
                    if cancelled.is_set():
                        raise WindowsSetupError('runtime_cancelled')
                    received += len(chunk)
                    if received > spec['size']:
                        raise _failure(spec, 'checksum')
                    dst.write(chunk)
                    digest.update(chunk)
            if received != spec['size'] or digest.hexdigest() != spec['sha256']:
                raise _failure(spec, 'checksum')
            if cancelled.is_set():
                raise WindowsSetupError('runtime_cancelled')
            temporary.replace(destination)
            _partial(spec, destination).unlink(missing_ok=True)
            return destination
    except (ValueError, OSError) as error:
        raise _failure(spec, _io_reason(error) if isinstance(error, OSError) else 'io') from None
    finally:
        temporary.unlink(missing_ok=True)


def _io_reason(error):
    if error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', -1)) or getattr(error, 'winerror', None) == 112:
        return 'space'
    return 'permission' if isinstance(error, PermissionError) else 'io'


def _space(spec, directory, remaining):
    if remaining > 0 and shutil.disk_usage(directory).free < remaining:
        raise _failure(spec, 'space')


@contextmanager
def _cache_lock(spec, destination):
    # Keep the lock inode across exits: unlinking a live lock can let a third
    # writer into the same critical section. OS locks are released on a crash.
    _check_cache_directory(spec, destination)
    key = hashlib.sha256(destination.name.encode('utf-8')).hexdigest()
    path = destination.with_name('.lock-' + key)
    for entry in (path, destination):
        if entry.is_symlink() or (entry.exists() and (not entry.is_file() or entry.stat().st_nlink != 1)):
            raise _failure(spec, 'io')
    with path.open('a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise _failure(spec, 'busy') from None
        yield


def _partial(spec, destination):
    return destination.with_name('.part-' + spec['sha256'])


def verified_download(spec, destination, *, cancelled=None, progress=None, notify=None):
    from runtime_catalog import sources, tls_context
    destination = Path(destination)
    cancelled = cancelled or threading.Event()
    if cancelled.is_set():
        raise WindowsSetupError('runtime_cancelled')
    if not spec['url'].startswith('https://') or not re.fullmatch('[a-f0-9]{64}', spec['sha256']):
        raise _failure(spec, 'checksum')
    detail = {'component': spec.get('component', 'ubuntu'), 'stage': 'verifying', 'source': 'cache'}
    if 'version' in spec:
        detail['version'] = spec['version']
    def report(**data):
        detail.update(data)
        if notify:
            notify(dict(detail))
    try:
        with _cache_lock(spec, destination):
            length = spec.get('size') or 0
            report(total=length, received=0)
            if destination.is_file() and (not length or destination.stat().st_size == length):
                if sha256(destination) == spec['sha256']:
                    return destination
            part = _partial(spec, destination)
            if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink != 1)):
                raise _failure(spec, 'io')
            if part.exists() and (not length or part.stat().st_size > length):
                part.unlink()
            urls = sources(spec)
            resumed = part.exists() and part.stat().st_size > 0
            for attempt in range(8):
                if cancelled.is_set():
                    raise WindowsSetupError('runtime_cancelled')
                offset = part.stat().st_size if part.exists() else 0
                _space(spec, destination.parent, length - offset)
                if length and offset == length:
                    if sha256(part) == spec['sha256']:
                        if cancelled.is_set():
                            raise WindowsSetupError('runtime_cancelled')
                        part.replace(destination)
                        return destination
                    part.unlink()
                    resumed, offset = False, 0
                url = urls[attempt % len(urls)]
                report(stage='downloading', source='primary' if url == urls[0] else 'alternate',
                       attempt=attempt+1, max_attempts=8, received=offset, total=length)
                failure = None
                delay = min(4, .2 * 2**attempt)
                headers = {'User-Agent': 'Qrip-Runtime/1', 'Accept-Encoding': 'identity',
                           'Accept': 'application/octet-stream'}
                if offset and length:
                    headers['Range'] = f'bytes={offset}-{length-1}'
                try:
                    request = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(request, context=tls_context(), timeout=20) as response:
                        if not response.geturl().startswith('https://'):
                            raise _failure(spec, 'response')
                        status = getattr(response, 'status', 200)
                        try:
                            declared = int(response.headers.get('Content-Length') or 0)
                        except (ValueError, TypeError):
                            raise _failure(spec, 'response') from None
                        if status == 206:
                            if (not offset or not length or declared not in (0, length-offset)
                                    or response.headers.get('Content-Range') != f'bytes {offset}-{length-1}/{length}'):
                                part.unlink(missing_ok=True)
                                raise _failure(spec, 'response')
                            received, mode = offset, 'ab'
                        elif status == 200:
                            if declared < 0 or declared > 1024**3 or (length and declared and declared != length):
                                raise _failure(spec, 'checksum')
                            length = length or declared
                            received, mode = 0, 'wb' if part.exists() else 'xb'
                        else:
                            raise _failure(spec, 'http', status)
                        with part.open(mode) as output:
                            while True:
                                if cancelled.is_set():
                                    raise WindowsSetupError('runtime_cancelled')
                                try:
                                    chunk = response.read(128 * 1024)
                                except http.client.IncompleteRead as error:
                                    chunk = error.partial
                                    failure = _failure(spec, 'incomplete')
                                if not chunk:
                                    break
                                received += len(chunk)
                                if received > (length or 1024**3):
                                    raise _failure(spec, 'checksum')
                                output.write(chunk)
                                report(received=received, total=length)
                                if progress:
                                    progress(received, length)
                                if failure:
                                    break
                except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, socket.gaierror, ssl.SSLError) as error:
                    failure = _transport_failure(spec, error)
                    if isinstance(error, urllib.error.HTTPError):
                        if error.code == 416 and offset:
                            part.unlink(missing_ok=True)
                        wait = (error.headers or {}).get('Retry-After', '')
                        if str(wait).isdigit() and len(str(wait)) < 6:
                            delay = max(delay, min(10, int(wait)))
                        error.close()
                except WindowsSetupError as error:
                    if not error.download:
                        raise
                    failure = error
                    if error.download['reason'] == 'checksum':
                        part.unlink(missing_ok=True)
                        if len(urls) == 1:
                            raise
                if cancelled.is_set():
                    raise WindowsSetupError('runtime_cancelled')
                received = part.stat().st_size if part.exists() else 0
                if (length and received == length) or (not length and received and not failure):
                    report(stage='verifying', received=received)
                    if sha256(part) == spec['sha256']:
                        if cancelled.is_set():
                            raise WindowsSetupError('runtime_cancelled')
                        part.replace(destination)
                        return destination
                    part.unlink()
                    failure = _failure(spec, 'checksum')
                    if not resumed and len(urls) == 1:
                        raise failure
                    resumed = False
                if attempt == 7 or (failure and failure.download['reason'] == 'response' and not offset and len(urls) == 1):
                    raise failure or _failure(spec, 'incomplete' if received else 'connection')
                report(stage='retrying', received=received)
                logging.getLogger(__name__).warning('Public runtime input interrupted: %d/%d bytes; retry %d/8',
                    received, length, attempt + 2)
                if cancelled.wait(delay):
                    raise WindowsSetupError('runtime_cancelled')
    except WindowsSetupError as error:
        if not error.download:
            raise
        failure = error
    except OSError as error:
        failure = _failure(spec, _io_reason(error))
    except Exception:
        failure = _failure(spec, 'response')
    if notify:
        failure.download = {**detail, **failure.download}
    raise failure from None


class WindowsSystem:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.notify = None
        self.installer_spec = WSL
        self.pending = self.directory / 'system-pending.json'
        self._control_diagnostic = {'wsl_control_check': 'not_run'}

    def _completed_result(self):
        def read(path):
            if path.is_symlink() or path.stat().st_size > 8192:
                raise ValueError('invalid_system_result')
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(value, dict):
                raise ValueError('invalid_system_result')
            return value
        pending = read(self.pending)
        nonce = pending.get('nonce')
        if (not isinstance(nonce, str) or not re.fullmatch('[a-f0-9]{48}', nonce)
                or pending.get('result') != 'system-result-' + nonce + '.json'):
            raise ValueError('invalid_system_result')
        completed = read(self.directory / pending['result'])
        if completed.get('nonce') != nonce:
            raise ValueError('invalid_system_result')
        return pending, completed

    def diagnostics(self, inspection):
        try:
            _, completed = self._completed_result()
            repair = {**completed, 'result_state': 'available'}
        except FileNotFoundError:
            repair = {'result_state': 'pending' if self.pending.is_file() else 'missing'}
        except (OSError, ValueError, KeyError, TypeError):
            repair = {'result_state': 'invalid'}
        return safe_system_diagnostics({**(inspection if isinstance(inspection, dict) else {}), **self._control_diagnostic}, repair)

    def repair_blocked(self, inspection):
        try:
            pending, result = self._completed_result()
            # An MSI postcheck can reveal a distinct missing optional feature (#157).
            if inspection.get('wsl_check_code') == OPTIONAL_REQUIRED and result.get('stage') != 'wsl_feature':
                return False
            return (pending.get('boot') == inspection.get('boot') and result.get('success') is True
                and result.get('installer_version') == pending.get('installer_version', WSL['version']) and result.get('postcheck') == 'failed')
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def record_postcheck(self, inspection):
        pending, result = self._completed_result()
        result['postcheck'] = 'passed' if inspection.get('wsl_ready') is True else 'failed'
        destination = self.directory / pending['result']
        temporary = self.directory / ('postcheck-' + secrets.token_hex(12) + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as output:
                json.dump(result, output)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    def ensure_available(self):
        # Unlike --version, this goes through WSL's normal COM service activation.
        # Quiet enumeration succeeds with no distributions and starts no guest;
        # never change a service's start type or reinstall it just for Stopped (#121).
        from apple_runtime_windows import decode_wsl_output
        binary = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/wsl.exe'
        self._control_diagnostic = {'wsl_control_check': 'not_run'}
        try:
            reply = subprocess.run([str(binary), '--list', '--quiet'], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=30,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired:
            self._control_diagnostic['wsl_control_check'] = 'timeout'
            raise WindowsSetupError('wsl_service_start_timeout') from None
        except OSError as error:
            self._control_diagnostic['wsl_control_check'] = 'unavailable'
            if type(getattr(error, 'winerror', None)) is int:
                self._control_diagnostic['wsl_control_winerror'] = error.winerror
            raise WindowsSetupError('wsl_service_command_unavailable') from None
        self._control_diagnostic.update(wsl_control_exit=reply.returncode,
            wsl_control_check='completed' if reply.returncode == 0 else 'failed')
        if reply.returncode:
            # Enumerated names and arbitrary error text may be private. Only
            # recognized fixed Windows error symbols cross the diagnostic boundary.
            output = decode_wsl_output(reply.stdout) + '\n' + decode_wsl_output(reply.stderr)
            symbols = re.findall(r'\b[A-Z][A-Z0-9_]{2,80}\b', output)
            symbol = next((value for value in symbols if value in SERVICE_ERRORS), None)
            if symbol:
                self._control_diagnostic['wsl_control_error'] = symbol
            code = {OPTIONAL_SYMBOL: OPTIONAL_REQUIRED, 'ERROR_SERVICE_DISABLED': 'wsl_service_disabled',
                'ERROR_SERVICE_DOES_NOT_EXIST': 'wsl_service_missing',
                'ERROR_ACCESS_DENIED': 'wsl_service_access_denied',
                'E_ACCESSDENIED': 'wsl_service_access_denied'}.get(symbol, 'wsl_service_start_failed')
            raise WindowsSetupError(code)

    def inspect(self):
        self._control_diagnostic = {'wsl_control_check': 'not_run'}
        script = fr"""$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$os=Get-CimInstance Win32_OperatingSystem
$computer=Get-CimInstance Win32_ComputerSystem
$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1
$feature=Get-CimInstance Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'"
$service=Get-Service WslService -ErrorAction SilentlyContinue
$msi=Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{WSL['product']}' -ErrorAction SilentlyContinue
$installed=$null -ne $msi
$package=Get-AppxPackage -Name MicrosoftCorporationII.WindowsSubsystemForLinux -ErrorAction SilentlyContinue | Select-Object -First 1
$versions=@()
if ($package) {{$versions += [string]$package.Version}}
if ($msi) {{$versions += [string]$msi.DisplayVersion}}
# A newer MSI has its own product GUID. Never rely on the old GUID alone
# when --version has timed out, or trust a path supplied by the registry.
$wslBinary=Join-Path $env:ProgramFiles 'WSL\wsl.exe'
if (Test-Path -LiteralPath $wslBinary -PathType Leaf) {{
  $info=(Get-Item -LiteralPath $wslBinary).VersionInfo
  $versions += [string]::Join('.',@($info.FileMajorPart,$info.FileMinorPart,$info.FileBuildPart,$info.FilePrivatePart))
}}
$version=[string]($versions | Where-Object {{$_ -match '^[0-9]+(\.[0-9]+){{3}}$'}} | Sort-Object {{[version]$_}} -Descending | Select-Object -First 1)
@{{build=[int]$os.BuildNumber; os_product_type=[int]$os.ProductType; architecture=if($cpu.Architecture -eq 9){{'AMD64'}}elseif($cpu.Architecture -eq 12){{'ARM64'}}else{{$env:PROCESSOR_ARCHITECTURE}}; hypervisor=[bool]$computer.HypervisorPresent; virtualization=[bool]$cpu.VirtualizationFirmwareEnabled; feature=[int]$feature.InstallState; service=if($service){{[string]$service.Status}}else{{'Missing'}}; service_start_type=if($service){{[string]$service.StartType}}else{{''}}; boot=$os.LastBootUpTime.ToUniversalTime().ToString('o'); pinned_msi_installed=[bool]$installed; installed_wsl_version=$version}} | ConvertTo-Json -Compress
"""
        result = powershell(script)
        result['windows_support'] = windows_support(result.get('build'), result.get('architecture'), result.get('os_product_type'))
        result['supported'] = result['windows_support'] != 'unsupported'
        result['virtualization_available'] = result.get('hypervisor') is True or result.get('virtualization') is True
        result['wsl_ready'] = False
        result['wsl_version_check'] = 'not_run'
        result['wsl_control_check'] = 'not_run'
        if result['supported'] and result['virtualization_available'] and result.get('feature') == 1 and result.get('service') in ('Running', 'Stopped', 'StartPending', 'StopPending', 'Paused', 'PausePending', 'ContinuePending'):
            binary = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/wsl.exe'
            from apple_runtime_windows import decode_wsl_output
            try:
                reply = subprocess.run([str(binary), '--version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                match = re.search(r'\d+\.\d+\.\d+\.\d+', decode_wsl_output(reply.stdout))
                result['wsl_version'] = match.group(0) if match else ''
                result['wsl_version_exit'] = reply.returncode
                result['wsl_version_check'] = 'completed' if reply.returncode == 0 and match else 'failed'
                result['wsl_ready'] = reply.returncode == 0 and match is not None and tuple(map(int, match.group(0).split('.'))) >= (2, 5, 10, 0)
            except subprocess.TimeoutExpired:
                result['wsl_version_check'] = 'timeout'
            except OSError:
                result['wsl_version_check'] = 'unavailable'
            # --version can hang independently of WSL's control plane. The
            # installed version is a fallback, never proof that a guest works.
            compatible = version_tuple(result.get('wsl_version') or result.get('installed_wsl_version')) >= (2, 5, 10, 0)
            try:
                self.ensure_available()
                result['wsl_ready'] = compatible
                if not compatible:
                    result['wsl_check_code'] = 'wsl_version_unverified'
            except WindowsSetupError as error:
                result['wsl_ready'] = False
                result['wsl_check_code'] = str(error)
            result.update(self._control_diagnostic)
        try:
            pending, completed = self._completed_result()
            result['reboot_required'] = (completed.get('nonce') == pending['nonce'] and completed.get('reboot_required') is True
                and pending['boot'] == result['boot'])
        except (OSError, ValueError, KeyError, TypeError):
            result['reboot_required'] = False
        return result

    def repair(self, inspection, *, cancelled=None, progress=None):
        if not inspection.get('supported'):
            raise WindowsSetupError('windows_x64_required')
        if not inspection.get('virtualization_available'):
            raise WindowsSetupError('windows_virtualization_required')
        if self.repair_blocked(inspection):
            raise WindowsSetupError('wsl_repair_restart_required')
        if inspection.get('reboot_required'):
            raise WindowsSetupError('wsl_repair_restart_required')
        if cancelled and cancelled.is_set():
            raise WindowsSetupError('runtime_cancelled')
        optional = inspection.get('wsl_check_code') == OPTIONAL_REQUIRED
        if not optional:
            installer = self._verified_installer(inspection, cancelled, progress)
        spec = WSL if optional else self.installer_spec
        if self.notify:
            self.notify(None)
        if cancelled and cancelled.is_set():
            raise WindowsSetupError('runtime_cancelled')
        nonce = secrets.token_hex(24)
        result_name = 'system-result-' + nonce + '.json'
        pending = {'schema': 1, 'nonce': nonce, 'boot': inspection['boot'], 'result': result_name, 'installer_version': spec['version']}
        self.pending.write_text(json.dumps(pending))
        # Everything below is fixed system prerequisite code. Paths are literals,
        # MSI content and signature are rechecked after elevation to avoid swaps.
        if optional:
            # Separate fixed script: this path never downloads or repairs any MSI.
            script = fr"""$ErrorActionPreference='Stop'
$result=@{{schema=1;nonce={ps_literal(nonce)};stage='wsl_feature';reboot_required=$false;installer_version='{spec['version']}'}}
try {{
 $p=Start-Process "$env:SystemRoot\System32\dism.exe" -ArgumentList @('/Online','/Enable-Feature','/FeatureName:Microsoft-Windows-Subsystem-Linux','/All','/NoRestart','/Quiet') -Wait -PassThru -WindowStyle Hidden
 $result.feature_exit=$p.ExitCode
 $result.success=$p.ExitCode -in @(0,3010)
 $result.reboot_required=$p.ExitCode -eq 3010
}} catch {{$result.success=$false}}
"""
        else:
            script = fr"""$ErrorActionPreference='Stop'
$result=@{{schema=1;nonce={ps_literal(nonce)};stage='signature';reboot_required=$false;installer_version='{spec['version']}'}}
try {{
 $msi={ps_literal(installer)}
 $signature=Get-AuthenticodeSignature -LiteralPath $msi
 if ((Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash.ToLower() -ne '{spec['sha256']}' -or $signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation(?:,|$)') {{throw 'signature_failed'}}
 $result.stage='feature'
 if ((Get-CimInstance Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'").InstallState -ne 1) {{
  $p=Start-Process "$env:SystemRoot\System32\dism.exe" -ArgumentList @('/Online','/Enable-Feature','/FeatureName:VirtualMachinePlatform','/All','/NoRestart','/Quiet') -Wait -PassThru -WindowStyle Hidden
  $result.feature_exit=$p.ExitCode
  if ($p.ExitCode -eq 3010) {{$result.reboot_required=$true}}
  if ($p.ExitCode -notin @(0,3010)) {{throw 'feature_failed'}}
 }}
 $result.stage='msi'
 $mode=if(Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{spec['product']}'){{'/fvamus'}}else{{'/i'}}
 $p=Start-Process "$env:SystemRoot\System32\msiexec.exe" -ArgumentList @($mode,('"'+$msi+'"'),'/qn','/norestart') -Wait -PassThru -WindowStyle Hidden
 $result.msi_exit=$p.ExitCode
 if($p.ExitCode -in @(3010,1641)){{$result.reboot_required=$true}}
 if($p.ExitCode -notin @(0,3010,1641)){{throw 'msi_failed'}}
 $result.stage='complete';$result.success=$true
}} catch {{$result.success=$false}}
"""
        script += fr"""$result | ConvertTo-Json -Compress | Set-Content -LiteralPath {ps_literal(self.directory / result_name)} -Encoding UTF8
"""
        encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        launch = fr"""$ErrorActionPreference='Stop'
try {{
 $p=Start-Process "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Verb RunAs -WindowStyle Hidden -ArgumentList @('-NoProfile','-NonInteractive','-EncodedCommand','{encoded}') -PassThru
 $p.WaitForExit()
 @{{launched=$true}} | ConvertTo-Json -Compress
}} catch {{
 @{{launched=$false;denied=($_.Exception.NativeErrorCode -eq 1223 -or $_.Exception.InnerException.NativeErrorCode -eq 1223)}} | ConvertTo-Json -Compress
}}
"""
        launched = powershell(launch, timeout=1800)
        if not launched.get('launched'):
            raise WindowsSetupError('uac_denied' if launched.get('denied') else 'windows_prerequisites_failed')
        try:
            result = json.loads((self.directory / result_name).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            raise WindowsSetupError('windows_prerequisites_failed') from None
        if not isinstance(result, dict) or result.get('nonce') != nonce:
            raise WindowsSetupError('windows_prerequisites_failed')
        if result.get('stage') in ('feature', 'wsl_feature') and result.get('feature_exit') in (0x800F080C, 0x800F080C - 2**32):
            raise WindowsSetupError('windows_feature_unavailable')
        if result.get('success') is not True:
            raise WindowsSetupError('windows_prerequisites_failed')
        return result

    def _verified_installer(self, inspection, cancelled, progress):
        version = max(version_tuple(inspection.get('wsl_version')), version_tuple(inspection.get('installed_wsl_version')))
        from runtime_catalog import select_component
        directory = self.directory / 'downloads'
        self.installer_spec = select_component('wsl', WSL, directory, build=inspection.get('build'),
            cancelled=cancelled, notify=self.notify, minimum_version=version)
        spec = self.installer_spec
        if version > version_tuple(spec['version']):
            raise WindowsSetupError('wsl_newer_version_repair_required')
        if not version and inspection.get('service') not in (None, 'Missing') and not inspection.get('pinned_msi_installed'):
            raise WindowsSetupError('wsl_version_unverified')
        installer = verified_download(spec, directory / spec['url'].rsplit('/', 1)[1],
            cancelled=cancelled, progress=progress, notify=self.notify)
        signature = powershell(f"""$s=Get-AuthenticodeSignature -LiteralPath {ps_literal(installer)}
@{{valid=($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'O=Microsoft Corporation(?:,|$)')}} | ConvertTo-Json -Compress
""")
        if signature.get('valid') is not True:
            raise WindowsSetupError('component_signature_failed')
        return installer
