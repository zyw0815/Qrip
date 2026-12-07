"""Fixed, non-sensitive WSL creation facts persisted across desktop restarts."""

STAGES = frozenset(('import_distro', 'initialize_owner', 'verify_owner', 'configure_distro',
    'stop_distro', 'check_architecture', 'stage_directory', 'extract_payload', 'install_runtime',
    'cleanup_stage', 'start_runtime', 'stop_runtime', 'guest_command', 'management'))
ERRORS = frozenset(('ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
    'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED', 'ERROR_FILE_NOT_FOUND',
    'ERROR_PATH_NOT_FOUND', 'ERROR_ALREADY_EXISTS', 'ERROR_DISK_FULL', 'ERROR_NOT_SUPPORTED',
    'ERROR_SHARING_VIOLATION', 'ERROR_INVALID_PARAMETER', 'ERROR_INVALID_STATE',
    'RPC_S_SERVER_UNAVAILABLE', 'REGDB_E_CLASSNOTREG', 'HCS_E_HYPERV_NOT_INSTALLED',
    'HCS_E_SERVICE_NOT_AVAILABLE', 'HCS_E_CONNECTION_TIMEOUT', 'WSL_E_DISTRO_NOT_FOUND',
    'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED'))


def command_diagnostic(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, choices in (('stage', STAGES), ('state', ('completed', 'failed', 'timeout', 'unavailable')),
                         ('error_id', ERRORS)):
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key, low, high in (('exit_code', -2147483648, 4294967295), ('winerror', 0, 65535)):
        if type(value.get(key)) is int and low <= value[key] <= high:
            result[key] = value[key]
    return result


def sanitize(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, choices in (('record_phase', ('missing', 'invalid', 'importing', 'imported', 'owned')),
                         ('registration', ('missing', 'matched', 'mismatch', 'unknown')),
                         ('marker', ('matched', 'mismatch', 'unknown'))):
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    if isinstance(value.get('command'), dict):
        result['command'] = command_diagnostic(value['command'])
    if isinstance(value.get('failures'), list):
        result['failures'] = [command_diagnostic(item) for item in value['failures'][-4:]
            if isinstance(item, dict) and item.get('state') in ('failed', 'timeout', 'unavailable')]
    return result
