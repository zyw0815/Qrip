"""Fixed, non-sensitive WSL creation facts persisted across desktop restarts."""

import re

STAGES = frozenset(('start_guest', 'import_distro', 'initialize_owner', 'verify_owner', 'configure_distro',
    'stop_distro', 'check_architecture', 'stage_directory', 'extract_payload', 'install_runtime',
    'cleanup_stage', 'start_runtime', 'stop_runtime', 'guest_command', 'management', 'inspect_recovery'))
RECORD_RECOVERY = frozenset(('checked', 'restored', 'record_present', 'registration_invalid', 'disk_unavailable',
    'marker_invalid', 'configuration_invalid', 'components_mismatch', 'guest_invalid', 'guest_unavailable',
    'changed', 'expired', 'not_confirmed', 'unavailable', 'busy', 'record_write_failed'))
ERRORS = frozenset(('ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
    'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED', 'ERROR_FILE_NOT_FOUND',
    'ERROR_PATH_NOT_FOUND', 'ERROR_ALREADY_EXISTS', 'ERROR_DISK_FULL', 'ERROR_NOT_SUPPORTED',
    'ERROR_SHARING_VIOLATION', 'ERROR_INVALID_PARAMETER', 'ERROR_INVALID_STATE',
    'RPC_S_SERVER_UNAVAILABLE', 'REGDB_E_CLASSNOTREG', 'HCS_E_HYPERV_NOT_INSTALLED',
    'HCS_E_SERVICE_NOT_AVAILABLE', 'HCS_E_CONNECTION_TIMEOUT', 'WSL_E_DISTRO_NOT_FOUND',
    'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED', 'WSL_E_USER_NOT_FOUND', 'WSL_E_USER_VHD_ALREADY_ATTACHED',
    'VM_E_INVALID_STATE', 'WSAENOTCONN', 'E_UNEXPECTED', 'E_FAIL', 'E_INVALIDARG',
    'ERROR_UNHANDLED_EXCEPTION', 'ERROR_TIMEOUT', 'HCS_E_CONNECTION_CLOSED'))
HOST_STAGES = frozenset(('CreateInstance', 'CreateVm', 'MountVhd', 'MountDisk', 'ConfigureNetworking',
    'CreateProcess', 'CreateLxProcess', 'RegisterDistro', 'HCS', 'HNS'))
GUEST_ERRORS = frozenset(('root_user_missing', 'shell_exec_failed', 'filesystem_mount_failed'))


def extract_failure(stdout, stderr):
    # WSL host messages may be UTF-16 even when the Linux stderr is UTF-8.
    texts = []
    for data in (stdout, stderr):
        data = data[:32768]
        texts.append(data.decode('utf-8', errors='replace'))
        if b'\x00' in data or data.startswith((b'\xff\xfe', b'\xfe\xff')):
            encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-16-le'
            texts.append(data.decode(encoding, errors='replace'))
    raw = '\n'.join(texts)
    value = {'output_present': bool(stdout or stderr)}
    for chain in re.findall(r'\b[Ww][Ss][Ll]/[A-Za-z0-9_/x]+', raw):
        tokens = chain.split('/')
        known = [token for token in tokens if token in HOST_STAGES]
        if known: value['host_stage'] = next((token for token in reversed(known) if token not in ('HCS', 'HNS')), known[-1])
        if tokens[-1] in ERRORS: value['error_id'] = tokens[-1]
        if re.fullmatch(r'0x[0-9a-fA-F]{8}', tokens[-1]): value['hresult'] = int(tokens[-1], 16)
    if 'error_id' not in value:
        symbol = next((token for token in re.findall(r'\b[A-Z][A-Z0-9_]{2,80}\b', raw) if token in ERRORS), None)
        if symbol: value['error_id'] = symbol
    # Only fixed signatures/errno numbers, never the surrounding text or paths.
    for pattern, category in ((r'getpwuid\(0\) failed\s+(\d{1,4})', 'root_user_missing'),
            (r'execvpe[^\r\n]{0,180}/bin/(?:sh|true)[^\r\n]{0,40}failed\s+(\d{1,4})', 'shell_exec_failed')):
        match = re.search(pattern, raw)
        if match:
            value['guest_error'] = category; value['linux_errno'] = int(match[1]); break
    if 'Processing fstab with mount -a failed' in raw: value['guest_error'] = 'filesystem_mount_failed'
    return command_diagnostic(value)


def command_diagnostic(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, choices in (('stage', STAGES), ('state', ('completed', 'failed', 'timeout', 'unavailable')),
                         ('error_id', ERRORS), ('host_stage', HOST_STAGES), ('guest_error', GUEST_ERRORS)):
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key, low, high in (('exit_code', -2147483648, 4294967295), ('winerror', 0, 65535), ('hresult', 0, 4294967295), ('linux_errno', 0, 4095)):
        if type(value.get(key)) is int and low <= value[key] <= high:
            result[key] = value[key]
    if type(value.get('output_present')) is bool:
        result['output_present'] = value['output_present']
    return result


def sanitize(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, choices in (('record_phase', ('missing', 'invalid', 'importing', 'imported', 'owned')),
                         ('registration', ('missing', 'matched', 'mismatch', 'unknown')),
                         ('storage', ('missing', 'empty', 'nonempty', 'unavailable', 'invalid')),
                         ('recovery', ('reimport_required', 'reimporting', 'reimported')),
                         ('marker', ('matched', 'mismatch', 'unknown')),
                         ('record_recovery', RECORD_RECOVERY)):
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    if isinstance(value.get('command'), dict):
        result['command'] = command_diagnostic(value['command'])
    if isinstance(value.get('failures'), list):
        result['failures'] = [command_diagnostic(item) for item in value['failures'][-4:]
            if isinstance(item, dict) and item.get('state') in ('failed', 'timeout', 'unavailable')]
    return result
