// Export fixed setup facts, never raw PowerShell/MSI output or helper state (#121).
export function sanitizeWindowsDiagnostics(input: unknown) {
  const object = (value: unknown): Record<string, unknown> => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
  if (!input || typeof input !== 'object' || Array.isArray(input)) return undefined
  const value = object(input), inspection = object(value.checks), repair = object(value.repair)
  const checks: Record<string, unknown> = {}, result: Record<string, unknown> = {}
  for (const key of ['supported', 'virtualization_available', 'hypervisor', 'virtualization', 'pinned_msi_installed', 'wsl_ready', 'reboot_required', 'detection_failed'])
    if (typeof inspection[key] === 'boolean') checks[key] = inspection[key]
  const number = (source: Record<string, unknown>, target: Record<string, unknown>, key: string, low: number, high: number) => {
    const value = source[key]
    if (typeof value === 'number' && Number.isInteger(value) && value >= low && value <= high) target[key] = value
  }
  number(inspection, checks, 'build', 0, 9999999)
  number(inspection, checks, 'os_product_type', 1, 3)
  number(inspection, checks, 'feature', 0, 4)
  number(inspection, checks, 'wsl_version_exit', -2147483648, 4294967295)
  number(inspection, checks, 'wsl_control_exit', -2147483648, 4294967295)
  number(inspection, checks, 'wsl_control_winerror', 0, 65535)
  for (const [key, choices] of [
    ['architecture', ['AMD64', 'ARM64', 'x86']],
    ['windows_support', ['win10_experimental', 'win11', 'unsupported']],
    ['service', ['Missing', 'Running', 'Stopped', 'StartPending', 'StopPending', 'Paused', 'PausePending', 'ContinuePending']],
    ['service_start_type', ['Automatic', 'Manual', 'Disabled']],
    ['wsl_version_check', ['not_run', 'completed', 'failed', 'timeout', 'unavailable']],
    ['wsl_control_check', ['not_run', 'completed', 'failed', 'timeout', 'unavailable']],
    ['inspection_state', ['running', 'completed', 'failed']],
    ['wsl_control_error', ['WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED', 'ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
      'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED', 'RPC_S_SERVER_UNAVAILABLE', 'REGDB_E_CLASSNOTREG']],
  ] as const) if (typeof inspection[key] === 'string' && (choices as readonly string[]).includes(inspection[key] as string)) checks[key] = inspection[key]
  for (const key of ['wsl_version', 'installed_wsl_version'])
    if (typeof inspection[key] === 'string' && /^\d{1,6}(?:\.\d{1,6}){3}$/.test(inspection[key] as string)) checks[key] = inspection[key]
  for (const [key, choices] of [
    ['result_state', ['missing', 'pending', 'invalid', 'available']],
    ['stage', ['signature', 'feature', 'wsl_feature', 'msi', 'complete']],
    ['postcheck', ['passed', 'failed']],
  ] as const) if (typeof repair[key] === 'string' && (choices as readonly string[]).includes(repair[key] as string)) result[key] = repair[key]
  for (const key of ['success', 'reboot_required']) if (typeof repair[key] === 'boolean') result[key] = repair[key]
  for (const key of ['feature_exit', 'msi_exit']) number(repair, result, key, -2147483648, 4294967295)
  const report: Record<string, unknown> = { checks, repair: result }
  const download = object(value.download)
  if ((download.component === 'wsl' || download.component === 'ubuntu') && typeof download.reason === 'string'
      && ['dns', 'timeout', 'tls', 'http', 'connection', 'incomplete', 'response', 'io', 'checksum'].includes(download.reason)) {
    const detail: Record<string, unknown> = { component: download.component, reason: download.reason }
    if (download.reason === 'http') number(download, detail, 'http_status', 100, 599)
    report.download = detail
  }
  if (value.distribution && typeof value.distribution === 'object' && !Array.isArray(value.distribution)) {
    const source = object(value.distribution), distribution: Record<string, unknown> = {}
    for (const [key, choices] of [
      ['record_phase', ['missing', 'invalid', 'importing', 'imported', 'owned']],
      ['registration', ['missing', 'matched', 'mismatch', 'unknown']],
      ['storage', ['missing', 'empty', 'nonempty', 'unavailable', 'invalid']],
      ['recovery', ['reimport_required', 'reimporting', 'reimported']],
      ['marker', ['matched', 'mismatch', 'unknown']],
      ['record_recovery', ['checked', 'restored', 'record_present', 'registration_invalid', 'disk_unavailable', 'marker_invalid', 'configuration_invalid', 'components_mismatch', 'guest_invalid', 'guest_unavailable', 'changed', 'expired', 'not_confirmed', 'unavailable', 'busy', 'record_write_failed']],
    ] as const) if (typeof source[key] === 'string' && (choices as readonly string[]).includes(source[key] as string)) distribution[key] = source[key]
    const command = (input: unknown) => {
      const source = object(input), result: Record<string, unknown> = {}
      for (const [key, choices] of [
        ['stage', ['start_guest', 'import_distro', 'initialize_owner', 'verify_owner', 'configure_distro', 'stop_distro',
          'check_architecture', 'stage_directory', 'extract_payload', 'install_runtime', 'cleanup_stage',
          'start_runtime', 'stop_runtime', 'guest_command', 'management', 'inspect_recovery']],
        ['state', ['completed', 'failed', 'timeout', 'unavailable']],
        ['error_id', ['ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
          'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED', 'ERROR_FILE_NOT_FOUND',
          'ERROR_PATH_NOT_FOUND', 'ERROR_ALREADY_EXISTS', 'ERROR_DISK_FULL', 'ERROR_NOT_SUPPORTED',
          'ERROR_SHARING_VIOLATION', 'ERROR_INVALID_PARAMETER', 'ERROR_INVALID_STATE', 'RPC_S_SERVER_UNAVAILABLE',
          'REGDB_E_CLASSNOTREG', 'HCS_E_HYPERV_NOT_INSTALLED', 'HCS_E_SERVICE_NOT_AVAILABLE',
          'HCS_E_CONNECTION_TIMEOUT', 'WSL_E_DISTRO_NOT_FOUND', 'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED',
          'WSL_E_USER_NOT_FOUND', 'WSL_E_USER_VHD_ALREADY_ATTACHED', 'VM_E_INVALID_STATE', 'WSAENOTCONN',
          'E_UNEXPECTED', 'E_FAIL', 'E_INVALIDARG', 'ERROR_UNHANDLED_EXCEPTION', 'ERROR_TIMEOUT', 'HCS_E_CONNECTION_CLOSED']],
        ['host_stage', ['CreateInstance', 'CreateVm', 'MountVhd', 'MountDisk', 'ConfigureNetworking',
          'CreateProcess', 'CreateLxProcess', 'RegisterDistro', 'HCS', 'HNS']],
        ['guest_error', ['root_user_missing', 'shell_exec_failed', 'filesystem_mount_failed']],
      ] as const) if (typeof source[key] === 'string' && (choices as readonly string[]).includes(source[key] as string)) result[key] = source[key]
      number(source, result, 'exit_code', -2147483648, 4294967295)
      number(source, result, 'winerror', 0, 65535)
      number(source, result, 'hresult', 0, 4294967295)
      number(source, result, 'linux_errno', 0, 4095)
      if (typeof source.output_present === 'boolean') result.output_present = source.output_present
      return result
    }
    if (source.command && typeof source.command === 'object' && !Array.isArray(source.command)) distribution.command = command(source.command)
    if (Array.isArray(source.failures)) distribution.failures = source.failures.slice(-4)
      .filter(item => ['failed', 'timeout', 'unavailable'].includes(String(object(item).state))).map(command)
    report.distribution = distribution
  }
  return report
}
