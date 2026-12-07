"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.sanitizeWindowsDiagnostics = sanitizeWindowsDiagnostics;
// Export fixed setup facts, never raw PowerShell/MSI output or helper state (#121).
function sanitizeWindowsDiagnostics(input) {
    const object = (value) => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    if (!input || typeof input !== 'object' || Array.isArray(input))
        return undefined;
    const value = object(input), inspection = object(value.checks), repair = object(value.repair);
    const checks = {}, result = {};
    for (const key of ['supported', 'virtualization_available', 'hypervisor', 'virtualization', 'pinned_msi_installed', 'wsl_ready', 'reboot_required', 'detection_failed'])
        if (typeof inspection[key] === 'boolean')
            checks[key] = inspection[key];
    const number = (source, target, key, low, high) => {
        const value = source[key];
        if (typeof value === 'number' && Number.isInteger(value) && value >= low && value <= high)
            target[key] = value;
    };
    number(inspection, checks, 'build', 0, 9999999);
    number(inspection, checks, 'feature', 0, 4);
    number(inspection, checks, 'wsl_version_exit', -2147483648, 4294967295);
    number(inspection, checks, 'wsl_control_exit', -2147483648, 4294967295);
    number(inspection, checks, 'wsl_control_winerror', 0, 65535);
    for (const [key, choices] of [
        ['architecture', ['AMD64', 'ARM64', 'x86']],
        ['service', ['Missing', 'Running', 'Stopped', 'StartPending', 'StopPending', 'Paused', 'PausePending', 'ContinuePending']],
        ['service_start_type', ['Automatic', 'Manual', 'Disabled']],
        ['wsl_version_check', ['not_run', 'completed', 'failed', 'timeout', 'unavailable']],
        ['wsl_control_check', ['not_run', 'completed', 'failed', 'timeout', 'unavailable']],
        ['wsl_control_error', ['ERROR_SERVICE_DISABLED', 'ERROR_SERVICE_DOES_NOT_EXIST', 'ERROR_SERVICE_NOT_ACTIVE',
                'ERROR_SERVICE_REQUEST_TIMEOUT', 'ERROR_ACCESS_DENIED', 'E_ACCESSDENIED', 'RPC_S_SERVER_UNAVAILABLE', 'REGDB_E_CLASSNOTREG']],
    ])
        if (typeof inspection[key] === 'string' && choices.includes(inspection[key]))
            checks[key] = inspection[key];
    for (const key of ['wsl_version', 'installed_wsl_version'])
        if (typeof inspection[key] === 'string' && /^\d{1,6}(?:\.\d{1,6}){3}$/.test(inspection[key]))
            checks[key] = inspection[key];
    for (const [key, choices] of [
        ['result_state', ['missing', 'pending', 'invalid', 'available']],
        ['stage', ['signature', 'feature', 'msi', 'complete']],
    ])
        if (typeof repair[key] === 'string' && choices.includes(repair[key]))
            result[key] = repair[key];
    for (const key of ['success', 'reboot_required'])
        if (typeof repair[key] === 'boolean')
            result[key] = repair[key];
    for (const key of ['feature_exit', 'msi_exit'])
        number(repair, result, key, -2147483648, 4294967295);
    return { checks, repair: result };
}
