import { useEffect, useRef, useState } from 'react'
import { ExternalLink, LoaderCircle, RefreshCw, ShieldCheck, Upload } from 'lucide-react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { appleRestorePending, useAccounts } from '../providers'
import type { AppleInstallerDiagnostic } from '../types/electron'
import AppleSessionDetails from './AppleSessionDetails'
import { sanitizeSessionDiagnostic } from '../appleSessionDiagnostics'
import { environmentAction, runtimeDownload } from '../runtimeDownload'

type RuntimeStatus = { state: string; code?: string; progress?: number; runtime_kind?: string;
  optional_component_required?: boolean; can_cleanup_redundant?: boolean;
  download?: unknown; environment_action?: unknown;
  windows_support?: 'win10_experimental' | 'win11' | 'unsupported';
  can_prepare?: boolean; can_acquire_installer?: boolean; can_import_package?: boolean;
  apple_package_present?: boolean; can_import_runtime?: boolean; can_cancel?: boolean; can_system_prepare?: boolean; can_rebuild?: boolean; requires_sign_in?: boolean }
export default function AppleLogin({ onPendingChange, onDone, environmentOnly = false, showRuntimeExport = true }: {
  onPendingChange?: (pending: boolean) => void; onDone?: () => void; environmentOnly?: boolean; showRuntimeExport?: boolean
}) {
  const { t } = useI18n()
  const { providers, refresh, appleRestore } = useAccounts()
  const logoutPending = providers?.apple_music?.logout_pending === true
  const freshLogin = providers?.apple_music?.fresh_login === true
  const authenticated = providers?.apple_music?.authenticated === true
  const restoringSavedSession = !!appleRestore && appleRestorePending(appleRestore)
  const [runtime, setRuntime] = useState<RuntimeStatus>({ state: 'checking' })
  const [pollInterrupted, setPollInterrupted] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [challenge, setChallenge] = useState('')
  const [operationBusy, setOperationBusy] = useState(false)
  const [sessionBusy, setSessionBusy] = useState(false)
  const [installerDiagnostic, setInstallerDiagnostic] = useState<AppleInstallerDiagnostic | undefined>()
  const [browserOpened, setBrowserOpened] = useState(false)
  const [recoveryId, setRecoveryId] = useState('')
  const [recoveryConfirmed, setRecoveryConfirmed] = useState(false)
  const [recoveryDone, setRecoveryDone] = useState(false)
  const [rebuildId, setRebuildId] = useState('')
  const [rebuildConfirmed, setRebuildConfirmed] = useState(false)
  const [cleanup, setCleanup] = useState<{ id: string; count: number; confirmed: boolean }>()
  const [removed, setRemoved] = useState<number>()
  const canCleanup = environmentOnly && runtime.runtime_kind === 'lima' && runtime.state === 'ready' && runtime.can_cleanup_redundant === true
  useEffect(() => { if (!canCleanup && cleanup) setCleanup(undefined) }, [canCleanup, cleanup])
  const browserRequest = useRef(false)
  const mounted = useRef(true)
  const busy = operationBusy
  const authenticating = !environmentOnly && (sessionBusy || !!challenge)
  useEffect(() => {
    if (!authenticating) return
    onPendingChange?.(true)
    return () => onPendingChange?.(false)
  }, [authenticating, onPendingChange])
  const [errorCode, setErrorCode] = useState('')
  const [diagnosticsSaved, setDiagnosticsSaved] = useState(false)
  const [sessionDiagnostic, setSessionDiagnostic] = useState<Record<string, any>>()
  const sessionGeneration = useRef(0)
  const pendingRequest = useRef(false)
  const runtimeGeneration = useRef(0)
  const [challengeCheck, setChallengeCheck] = useState(0)
  const [exportError, setExportError] = useState(false)
  const [sessionAction, setSessionAction] = useState('')

  useEffect(() => {
    if (runtime.can_rebuild !== true || runtime.state !== 'failed') {
      setRebuildId(''); setRebuildConfirmed(false)
    }
  }, [runtime.can_rebuild, runtime.state])

  useEffect(() => {
    if (authenticated || environmentOnly || pendingRequest.current || sessionGeneration.current > 0) return
    let stopped = false
    const generation = sessionGeneration.current
    void (async () => {
      try {
        const response = await apiFetch(`${API_BASE}/apple/session-diagnostics`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) return
        const value = sanitizeSessionDiagnostic((await response.json()).apple_session)
        if (!stopped && generation === sessionGeneration.current && value?.outcome === 'failed') {
          setSessionDiagnostic(value); setErrorCode(value.code)
        }
      } catch { /* Older backends may not expose sign-in diagnostics. */ }
    })()
    return () => { stopped = true }
  }, [authenticated, environmentOnly, appleRestore?.state, appleRestore?.code])

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    if (authenticating) return
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const check = async () => {
      const generation = runtimeGeneration.current
      try {
        const response = await apiFetch(`${API_BASE}/apple/runtime/status`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) throw new Error()
        const value = await response.json()
        if (!value || typeof value.state !== 'string') throw new Error()
        if (!stopped && generation === runtimeGeneration.current) {
          setRuntime(value); setPollInterrupted(false)
        }
      } catch {
        if (!stopped && generation === runtimeGeneration.current) {
          // A missed poll is not evidence that an active file transfer stopped.
          setPollInterrupted(true)
          setRuntime(previous => previous.state === 'preparing' ? previous : { state: 'unavailable', code: 'backend_unavailable' })
        }
      }
      if (!stopped) timer = setTimeout(check, 3000)
    }
    void check()
    return () => { stopped = true; clearTimeout(timer) }
  }, [authenticating])

  useEffect(() => {
    // A first read can precede guest startup. Recheck once it becomes ready,
    // or when the native service reports a verification already in progress.
    if (authenticated || environmentOnly || logoutPending || challenge || pendingRequest.current) return
    let stopped = false
    const generation = sessionGeneration.current
    const recover = async () => {
      try {
        const response = await apiFetch(`${API_BASE}/apple/challenge`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) return
        const value = await response.json()
        if (!stopped && generation === sessionGeneration.current && typeof value.challenge_id === 'string'
          && value.challenge_id.trim() && value.challenge_id.length <= 128) {
          setChallenge(value.challenge_id)
          setErrorCode(previous => ['session_busy', 'verification_required'].includes(previous) ? '' : previous)
        }
      } catch { /* No pending challenge is required for a fresh sign-in. */ }
    }
    void recover()
    return () => { stopped = true }
  }, [authenticated, environmentOnly, logoutPending, runtime.state === 'ready', challengeCheck, appleRestore?.code])

  const request = async (path: string, body?: object) => {
    if (pendingRequest.current || browserRequest.current) return false
    pendingRequest.current = true
    if (path.includes('/redundant/')) { setCleanup(undefined); setRemoved(undefined) }
    const session = ['/apple/login', '/apple/challenge', '/apple/restore'].includes(path)
    const operation = path.slice('/apple/'.length)
    const started = Date.now()
    // Local HTTP failures have no native response. Keep them separate from
    // the wrapper status, especially when no backend diagnostic is available.
    const localFailure = (code: string, status?: number) => {
      setErrorCode(code)
      if (!session) return
      const fields = { operation, stage: 'backend', outcome: 'failed', local_http_status: status, duration_ms: Date.now() - started }
      setSessionDiagnostic(sanitizeSessionDiagnostic({ ...fields, code })
        ?? sanitizeSessionDiagnostic({ ...fields, code: 'session_invalid_response' }))
    }
    if (session || path === '/apple/logout') {
      sessionGeneration.current++; setSessionDiagnostic(undefined); setDiagnosticsSaved(false); setExportError(false)
    }
    // The POST body is already captured. Do not retain a password or OTP in
    // its input while a response is pending or after a rejected attempt.
    if (path === '/apple/login') setPassword('')
    if (path === '/apple/challenge') setCode('')
    setOperationBusy(true); setSessionBusy(session); setSessionAction(session ? path : '')
    const signal = session && path !== '/apple/restore' ? AbortSignal.timeout(210_000) : undefined
    setErrorCode('')
    try {
      const response = await apiFetch(`${API_BASE}${path}`, {
        method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
        ...(body ? { body: JSON.stringify(body) } : {}),
      })
      const value = await response.json().catch(() => null)
      if (!mounted.current) return false
      if (!value || typeof value !== 'object' || Array.isArray(value)) {
        localFailure(session ? 'session_invalid_response' : 'operation_failed', response.status)
        return false
      }
      if (path.includes('/redundant/')) {
        if (!response.ok) {
          setErrorCode(value.detail?.code === 'runtime_rebuild_busy' ? 'runtime_rebuild_busy' : 'redundant_failed')
          return false
        }
        if (path.endsWith('/check') && typeof value.cleanup_id === 'string' && /^[a-f0-9]{64}$/.test(value.cleanup_id)
          && Number.isSafeInteger(value.count) && value.count > 0) {
          setCleanup({ id: value.cleanup_id, count: value.count, confirmed: false })
        } else if (path.endsWith('/confirm') && Number.isSafeInteger(value.removed) && value.removed >= 0) {
          setRemoved(value.removed)
          runtimeGeneration.current++
          setRuntime(previous => ({ ...previous, can_cleanup_redundant: false }))
        } else { setErrorCode('redundant_failed'); return false }
        return true
      }
      if (!response.ok) {
        if (path.includes('/rebuild/')) { setRebuildId(''); setRebuildConfirmed(false) }
        if (path.includes('/recovery/')) { setRecoveryId(''); setRecoveryConfirmed(false) }
        const code = typeof value.detail?.code === 'string' ? value.detail.code : 'operation_failed'
        if (['verification_required', 'session_busy'].includes(value.detail?.code)) setChallengeCheck(n => n + 1)
        if (value.detail?.code === 'logout_pending') await refresh()
        const diagnostic = sanitizeSessionDiagnostic(value.detail?.session_diagnostic)
        if (session && diagnostic?.operation === operation) {
          setErrorCode(code)
          setSessionDiagnostic({ ...diagnostic, local_http_status: response.status })
        } else {
          if (!session) setSessionDiagnostic(undefined)
          localFailure(code, response.status)
        }
        if (['invalid_challenge', 'session_already_authenticated', 'session_expired'].includes(value.detail?.code) || diagnostic?.stage === 'connect') { setChallenge(''); setCode('') }
        return false
      }
      if (value.state && path.includes('/runtime/')) {
        // A status poll started before import, retry or cancel can finish after it.
        runtimeGeneration.current++
        setPollInterrupted(false)
        setRuntime(previous => ({ ...previous, download: undefined, environment_action: undefined, ...value,
          ...(path === '/apple/runtime/import-package' && value.code === 'apple_package_verified' ? { apple_package_present: true } : {}),
        }))
      }
      if (path === '/apple/runtime/recovery/check' && typeof value.recovery_id === 'string' && /^[a-f0-9]{64}$/.test(value.recovery_id)) {
        setRecoveryId(value.recovery_id); setRecoveryConfirmed(false)
      }
      if (path === '/apple/runtime/recovery/confirm') { setRecoveryId(''); setRecoveryConfirmed(false); setRecoveryDone(true) }
      if (path === '/apple/runtime/rebuild/check' && typeof value.rebuild_id === 'string' && /^[a-f0-9]{64}$/.test(value.rebuild_id)) {
        setRebuildId(value.rebuild_id); setRebuildConfirmed(false)
      }
      if (path === '/apple/runtime/cancel') await refresh()
      if (path === '/apple/runtime/rebuild/confirm') { setRebuildId(''); setRebuildConfirmed(false); await refresh() }
      if (session && (value.challenge_id !== undefined || response.status === 202)) {
        if (typeof value.challenge_id !== 'string' || !value.challenge_id.trim() || value.challenge_id.length > 128) {
          localFailure('session_invalid_response', response.status); return false
        }
        setChallenge(value.challenge_id); setCode('')
      } else if (session && value.authenticated !== true && !(operation === 'challenge' && (body as {code?: string})?.code === '')) {
        localFailure('session_invalid_response', response.status)
        return false
      }
      if (path === '/apple/logout') {
        setChallenge(''); setCode(''); setUsername(''); setSessionDiagnostic(undefined)
        await refresh()
      }
      if (value.authenticated === true) { setChallenge(''); setCode(''); setUsername(''); await refresh(); onDone?.() }
      return true
    } catch {
      if (mounted.current) localFailure(signal?.aborted ? 'session_timeout' : 'backend_unavailable')
      return false
    } finally {
      pendingRequest.current = false
      if (mounted.current) { setSessionBusy(false); setSessionAction(''); setOperationBusy(false) }
    }
  }
  const exportDiagnostics = async () => {
    setExportError(false)
    try {
      const result = await window.electronAPI?.exportDiagnostics?.(sessionDiagnostic
        ? { source: 'apple_music', diagnostic: sessionDiagnostic } : undefined)
      if (mounted.current && result) {
        setDiagnosticsSaved(result.saved)
        if (!result.saved && result.code !== 'cancelled') setExportError(true)
      }
    } catch { if (mounted.current) setExportError(true) }
  }
  const openInstallerInBrowser = async () => {
    if (browserRequest.current || !window.electronAPI?.openAppleInstallerInBrowser) return
    browserRequest.current = true
    setOperationBusy(true)
    try {
      const result = await window.electronAPI.openAppleInstallerInBrowser()
      if (!mounted.current) return
      if (result.diagnostic) setInstallerDiagnostic(result.diagnostic)
      if (result.code === 'installer_browser_opened') { setBrowserOpened(true); setErrorCode('') }
      else if (result.code !== 'cancelled') setErrorCode(result.code)
    } catch { if (mounted.current) setErrorCode('installer_browser_failed') }
    finally { browserRequest.current = false; if (mounted.current) setOperationBusy(false) }
  }
  const runtimeText = (value: string) => {
    const translated = t(`apple.runtime.${value}`)
    return translated === `apple.runtime.${value}` ? t('apple.runtime.unavailable') : translated
  }
  const translatedError = errorCode ? t(`apple.error.${errorCode}`) : ''
  const errorText = translatedError === `apple.error.${errorCode}` && errorCode.startsWith('runtime_') ? runtimeText(errorCode) : translatedError
  const ready = runtime.state === 'ready'
  const showSetup = !ready && !authenticating
  const windows = runtime.runtime_kind === 'wsl2'
  const download = runtime.state === 'failed' || runtime.state === 'preparing'
    ? runtimeDownload(runtime.download, runtime.runtime_kind) : undefined
  const failedDownload = download && runtime.state === 'failed'
  const progress = download?.progress ?? runtime.progress
  const action = environmentAction(runtime.environment_action)
  const componentAction = async (action: 'browser' | 'import') => {
    const desktop = window.electronAPI
    if (!failedDownload || !download || !desktop || pendingRequest.current || browserRequest.current) return
    browserRequest.current = true
    setOperationBusy(true); setErrorCode('')
    let selected: string | null | undefined
    try {
      if (action === 'browser') {
        if (download.version) await desktop.openWindowsComponent?.(download.component, download.version)
        else await desktop.openWindowsComponent?.(download.component)
      } else selected = await desktop.pickWindowsComponent?.(download.component)
    } catch {
      if (mounted.current) setErrorCode(action === 'browser' ? 'component_browser_failed' : 'component_pick_failed')
    } finally {
      browserRequest.current = false
      if (mounted.current) setOperationBusy(false)
    }
    if (mounted.current && selected) await request('/apple/runtime/import-component', { path: selected })
  }
  const optional = runtime.optional_component_required || runtime.code === 'wsl_optional_component_required'
  const recheckWindows = windows && (runtime.can_system_prepare || ['windows_detection_failed',
    'windows_feature_unavailable', 'wsl_repair_restart_required', 'wsl_newer_version_repair_required', 'wsl_version_unverified'].includes(runtime.code || ''))
  const installerError = !!errorCode && (errorCode.startsWith('installer_') || errorCode === 'invalid_installer')
  return (
    <div className="space-y-4 text-left" aria-busy={busy}>
      <p className="text-sm leading-relaxed text-text-muted">{t(environmentOnly ? 'apple.environmentHint' : 'apple.intro')}</p>
      <div className="rounded-xl border border-border bg-bg-input p-3.5">
        {windows && showSetup && <p className="mb-3 text-xs leading-relaxed text-text-muted">{t('apple.windows.flow')}</p>}
        <div className="flex items-start gap-2.5">
          {ready ? <ShieldCheck size={18} className="mt-0.5 shrink-0 text-green-quality" aria-hidden="true" />
            : <RefreshCw size={17} className={`mt-0.5 shrink-0 text-purple-light ${runtime.state === 'preparing' ? 'motion-safe:animate-spin' : ''}`} aria-hidden="true" />}
          <div className="min-w-0 flex-1">
            <p role="status" className="text-sm font-medium text-text-primary">{authenticating ? t(challenge ? 'apple.verificationPending' : 'apple.signingIn') : runtimeText(runtime.state)}</p>
            {environmentOnly && action && ((ready && action !== 'conflict') || (runtime.state === 'failed' && action === 'conflict')) &&
              <p className="mt-1 text-xs text-text-secondary">{t('apple.environment.' + action)}</p>}
            {ready && runtime.requires_sign_in && <p role="status" className="mt-1 text-xs text-text-secondary">{runtimeText('runtime_rebuilt')}</p>}
            {showSetup && !failedDownload && !download?.stage && <p className="mt-1 text-xs leading-relaxed text-text-muted">{runtimeText(runtime.code || 'setup_hint')}</p>}
            {runtime.state === 'failed' && typeof runtime.code === 'string' && /^[a-z][a-z0-9_]{0,70}$/.test(runtime.code) && <p className="mt-1 break-words font-mono text-xs text-danger">{runtime.code}</p>}
            {showSetup && download && <div className="mt-1 space-y-1 text-xs leading-relaxed">
              <p className="break-words text-text-secondary" role="status">{[
                t('apple.windows.component.' + download.component), download.version,
                !failedDownload && download.stage && t('apple.download.stage.' + download.stage),
              ].filter(Boolean).join(' · ')}</p>
              <p className="text-text-muted tabular-nums">{[
                download.source && t('apple.download.source.' + download.source),
                download.attempts && t('apple.download.attempt', { count: download.attempts }),
                download.bytes,
              ].filter(Boolean).join(' · ')}</p>
            </div>}
            {runtime.state === 'preparing' && pollInterrupted &&
              <p role="status" className="mt-1 text-xs text-text-secondary">{t('apple.download.pollInterrupted')}</p>}
            {runtime.state === 'preparing' && typeof progress === 'number' && Number.isFinite(progress) && (
              <progress className="runtime-progress mt-2 w-full" max="100" value={progress}
                aria-label={t(download?.progress !== undefined ? 'apple.download.stage.downloading' : 'apple.prepare')} />
            )}
          </div>
        </div>
        {showSetup && failedDownload && download && <div className="mt-3 space-y-2 rounded-lg bg-purple-ghost p-3 text-xs leading-relaxed">
          <p className="text-text-secondary">
            {download.reason ? t('apple.windows.reason.' + download.reason) : runtimeText(runtime.code || 'component_download_failed')}
            {download.http_status && ' HTTP ' + download.http_status}
          </p>
          {download.reason !== 'busy' && <>
            <p className="text-text-muted">{t('apple.windows.manualHint')}</p>
            <div className="flex flex-wrap gap-3">
              {window.electronAPI?.openWindowsComponent && <button type="button" disabled={busy}
                className="inline-flex min-h-10 items-center gap-1 text-sm text-purple-light underline underline-offset-4"
                onClick={() => componentAction('browser')}><ExternalLink size={14} aria-hidden="true" />{t('apple.windows.browser')}</button>}
              {window.electronAPI?.pickWindowsComponent && <button type="button" disabled={busy}
                className="secondary-button min-h-10 text-sm"
                onClick={() => componentAction('import')}><Upload size={14} aria-hidden="true" />{t('apple.windows.import')}</button>}
            </div>
          </>}
        </div>}
        {showSetup && runtime.can_import_package === true && !runtime.apple_package_present && <div className="mt-3 space-y-2">
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.installerHint')}</p>
          {!!window.electronAPI?.openAppleInstallerInBrowser && <button type="button"
            disabled={busy || runtime.state === 'preparing'} onClick={() => void openInstallerInBrowser()}
            className="inline-flex min-h-10 items-center gap-1.5 text-sm text-purple-light underline underline-offset-4 disabled:opacity-50">
            <ExternalLink size={14} aria-hidden="true" />{t('apple.installer.openBrowser')}
          </button>}
          {browserOpened && <p role="status" className="text-xs leading-relaxed text-text-muted">{t('apple.installer.browserHint')}</p>}
        </div>}
        {showSetup && runtime.apple_package_present && <p className="mt-3 text-xs leading-relaxed text-text-secondary">{t('apple.installer.importedHint')}</p>}
        {showSetup && <div className="mt-3 flex flex-wrap gap-2">
          {runtime.can_import_package === true && !!window.electronAPI && <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button min-h-10 text-sm"
            onClick={async () => {
              const desktop = window.electronAPI as typeof window.electronAPI & { pickApplePackage?: () => Promise<string | null> }
              if (!desktop.pickApplePackage) { setErrorCode('runtime_bundle_required'); return }
              try { const path = await desktop.pickApplePackage(); if (path) await request('/apple/runtime/import-package', { path }) }
              catch { setErrorCode('invalid_apple_package') }
            }}><Upload size={14} aria-hidden="true" />{t('apple.importPackage')}</button>}
          <button type="button" disabled={busy || runtime.state === 'preparing' || runtime.can_prepare !== true} className="secondary-button min-h-10 text-sm disabled:opacity-50"
            onClick={() => void request('/apple/runtime/prepare')}>{t(recheckWindows ? 'apple.windows.recheck' : failedDownload ? 'apple.download.retry' : runtime.apple_package_present ? 'apple.continuePrepare' : 'apple.prepare')}</button>
        </div>}
        {windows && showSetup && runtime.code === 'wsl_owner_conflict' && <div className="mt-3 space-y-3 rounded-lg bg-purple-ghost p-3">
          <p className="text-xs leading-relaxed text-text-secondary">{t('apple.windows.recovery.hint')}</p>
          {!recoveryId ? <button type="button" disabled={busy} className="secondary-button min-h-10 text-sm"
            onClick={() => void request('/apple/runtime/recovery/check')}>{t('apple.windows.recovery.check')}</button> : <>
            <p className="text-xs leading-relaxed text-text-secondary">{t('apple.windows.recovery.checked')}</p>
            <label className="flex items-start gap-2 text-xs leading-relaxed text-text-secondary">
              <input type="checkbox" checked={recoveryConfirmed} disabled={busy} onChange={event => setRecoveryConfirmed(event.target.checked)} />
              {t('apple.windows.recovery.consent')}
            </label>
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={busy || !recoveryConfirmed} className="primary-button min-h-10 text-sm disabled:opacity-50"
                onClick={() => void request('/apple/runtime/recovery/confirm', { recovery_id: recoveryId, confirmed: true })}>{t('apple.windows.recovery.confirm')}</button>
              <button type="button" disabled={busy} className="secondary-button min-h-10 text-sm"
                onClick={() => { setRecoveryId(''); setRecoveryConfirmed(false) }}>{t('apple.cancel')}</button>
            </div>
          </>}
        </div>}
        {recoveryDone && <p role="status" className="mt-3 text-xs leading-relaxed text-text-secondary">{t('apple.windows.recovery.done')}</p>}
        {windows && showSetup && runtime.can_system_prepare && <div className="mt-3 space-y-2 rounded-lg bg-purple-ghost p-3">
          <p className="text-xs leading-relaxed text-text-secondary">{t(optional ? 'apple.windows.optionalHint' : 'apple.windows.uacPurpose')}</p>
          <button type="button" disabled={busy || runtime.state === 'preparing'} className="primary-button min-h-11 text-sm"
            onClick={() => void request('/apple/runtime/system-prepare')}>{t(optional ? 'apple.windows.enableOptional' : runtime.state === 'failed' ? 'apple.windows.retrySystem' : 'apple.windows.authorize')}</button>
        </div>}
        {windows && (runtime.state === 'needs_reboot' || runtime.code === 'wsl_repair_restart_required') && <div className="mt-3 space-y-2 rounded-lg bg-purple-ghost p-3">
          <p className="text-xs leading-relaxed text-text-secondary">{t(runtime.code === 'wsl_repair_restart_required' ? 'apple.windows.repairRestartHint' : 'apple.windows.restartHint')}</p>
          {!!window.electronAPI?.restartForAppleRuntime && <button type="button" disabled={busy} className="secondary-button min-h-11 text-sm"
            onClick={async () => {
              try { await window.electronAPI!.restartForAppleRuntime!() }
              catch { setErrorCode('windows_restart_failed') }
            }}>{t('apple.windows.restart')}</button>}
        </div>}
        {runtime.can_cancel && runtime.state === 'preparing' && <button type="button" disabled={busy}
          className="secondary-button mt-3 min-h-10 text-sm" onClick={() => void request('/apple/runtime/cancel')}>{t(runtime.runtime_kind === 'lima' ? 'apple.stopPreparation' : 'apple.cancel')}</button>}
        {canCleanup && <div className="mt-3 space-y-3 rounded-lg bg-purple-ghost p-3">
          {!cleanup ? <button type="button" disabled={busy} className="secondary-button min-h-10 text-sm"
            onClick={() => void request('/apple/runtime/redundant/check')}>{t('apple.cleanup.check')}</button> : <>
            <p className="text-xs leading-relaxed text-text-secondary">{t('apple.cleanup.hint', { count: cleanup.count })}</p>
            <label className="flex items-start gap-2 text-xs leading-relaxed text-text-secondary">
              <input type="checkbox" checked={cleanup.confirmed} disabled={busy}
                onChange={event => setCleanup({ ...cleanup, confirmed: event.target.checked })} />
              {t('apple.cleanup.consent')}
            </label>
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={busy || !cleanup.confirmed} className="secondary-button min-h-10 text-sm !text-danger disabled:opacity-50"
                onClick={() => { if (cleanup.confirmed) void request('/apple/runtime/redundant/confirm', { cleanup_id: cleanup.id, confirmed: true }) }}>{t('apple.cleanup.confirm')}</button>
              <button type="button" disabled={busy} className="secondary-button min-h-10 text-sm"
                onClick={() => setCleanup(undefined)}>{t('apple.cancel')}</button>
            </div>
          </>}
        </div>}
        {environmentOnly && removed !== undefined && <p role="status" className="mt-2 text-xs text-text-secondary">{t('apple.cleanup.done', { count: removed })}</p>}
        {windows && environmentOnly && ready && runtime.can_prepare === true && <div className="mt-3 space-y-2">
          <button type="button" disabled={busy} className="secondary-button min-h-10 text-sm"
            onClick={() => void request('/apple/runtime/repair')}>{t('apple.windows.repair')}</button>
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.windows.repairHint')}</p>
        </div>}
        {showSetup && runtime.can_import_runtime === true && !!window.electronAPI && <details className="mt-3 text-xs text-text-muted">
          <summary className="cursor-pointer text-purple-light">{t('apple.advancedRuntime')}</summary>
          <p className="mt-2 leading-relaxed">{t('apple.advancedRuntimeHint')}</p>
          <p className="mt-2 leading-relaxed">{t('apple.repairRuntimeHint')}</p>
          <div className="mt-2 flex flex-wrap gap-2">
          <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button min-h-10 text-sm"
            onClick={() => void request('/apple/runtime/repair')}>{t('apple.repairBundledRuntime')}</button>
          {!!window.electronAPI && <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button inline-flex min-h-10 items-center gap-2 text-sm"
            onClick={async () => {
              const desktop = window.electronAPI as typeof window.electronAPI & { pickAppleRuntime?: () => Promise<string | null> }
              if (!desktop.pickAppleRuntime) { setErrorCode('runtime_bundle_required'); return }
              try { const path = await desktop.pickAppleRuntime(); if (path) await request('/apple/runtime/import', { path }) }
              catch { setErrorCode('runtime_import_failed') }
            }}><Upload size={14} aria-hidden="true" />{t('apple.importRuntime')}</button>}
          </div>
        </details>}
        {!windows && !providers?.apple_music?.authenticated && !authenticating && runtime.state === 'failed' && runtime.can_rebuild === true && <details className="mt-4 rounded-lg border border-danger/30 p-3 text-sm">
          <summary className="cursor-pointer font-medium text-danger">{t('apple.rebuild.title')}</summary>
          <p className="mt-2 text-xs leading-relaxed text-text-secondary">{t('apple.rebuild.hint')}</p>
          {!rebuildId ? <button type="button" disabled={busy} className="secondary-button mt-3 min-h-11 text-sm"
            onClick={() => void request('/apple/runtime/rebuild/check')}>{t('apple.rebuild.check')}</button> : <>
            <p className="mt-3 text-xs text-text-secondary">{t('apple.rebuild.checked')}</p>
            <label className="mt-3 flex items-start gap-2 text-xs leading-relaxed text-text-secondary">
              <input type="checkbox" checked={rebuildConfirmed} disabled={busy} onChange={event => setRebuildConfirmed(event.target.checked)} />
              {t('apple.rebuild.consent')}
            </label>
            <div className="mt-3 flex flex-wrap gap-2">
              <button type="button" disabled={busy || !rebuildConfirmed} className="secondary-button min-h-11 text-sm !text-danger disabled:opacity-50"
                onClick={() => void request('/apple/runtime/rebuild/confirm', { rebuild_id: rebuildId, confirmed: true })}>{t('apple.rebuild.confirm')}</button>
              <button type="button" disabled={busy} className="secondary-button min-h-11 text-sm" onClick={() => { setRebuildId(''); setRebuildConfirmed(false) }}>{t('apple.cancel')}</button>
            </div>
          </>}
        </details>}
        {showSetup && !runtime.apple_package_present && runtime.can_import_package === true && <p className="mt-2 text-xs leading-relaxed text-text-muted">{t(windows ? 'apple.windows.packageHint' : 'apple.packageHint')}</p>}
        {showRuntimeExport && !!window.electronAPI && !(errorCode && sessionDiagnostic) && <button type="button" disabled={busy} className="mt-3 text-xs font-medium text-purple-light underline"
          onClick={() => void exportDiagnostics()}>{t('apple.exportDiagnostics')}</button>}
        {exportError && <p role="alert" className="mt-2 text-xs text-danger">{t('apple.error.diagnostics_failed')}</p>}
        {diagnosticsSaved && <p role="status" className="mt-2 text-xs text-text-muted">{t('apple.diagnosticsSaved')}</p>}
      </div>
      {restoringSavedSession && !environmentOnly && <p role="status" className="rounded-xl bg-purple-ghost px-3 py-2.5 text-sm text-text-secondary">{t('startup.restoring')}</p>}
      {!environmentOnly && logoutPending && <div className="space-y-2">
        <p role="alert" className="text-sm text-danger">{t('apple.error.logout_pending')}</p>
        <button type="button" disabled={busy} className="secondary-button min-h-10 w-full text-sm !text-danger"
          onClick={() => void request('/apple/logout')}>{t('apple.retryLogout')}</button>
      </div>}
      {(ready || !!challenge) && !environmentOnly && !restoringSavedSession && !logoutPending && <>
        {!freshLogin && !runtime.requires_sign_in && !['session_expired', 'no_saved_session'].includes(errorCode) && <button type="button" disabled={busy || !!challenge} className="secondary-button min-h-10 w-full text-sm disabled:opacity-50"
          onClick={() => void request('/apple/restore')}>{t(sessionAction === '/apple/restore' ? 'apple.session.restoring' : sessionDiagnostic?.stage === 'connect' ? 'apple.retryConnection' : 'apple.restore')}</button>}
        {!challenge ? <form className="space-y-3" onSubmit={(event) => {
          event.preventDefault()
          if (!busy && username.trim() && password) void request('/apple/login', { username: username.trim(), password })
        }}>
          <label className="block text-sm text-text-secondary">{t('apple.account')}
            <input autoComplete="username" inputMode={username.startsWith('+') ? 'tel' : 'email'} value={username} onChange={(event) => setUsername(event.target.value)}
              spellCheck={false} autoCapitalize="none" disabled={busy} required
              className="field-control mt-1.5 h-11 w-full text-sm" placeholder={t('apple.accountPlaceholder')} />
          </label>
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.phoneHint')}</p>
          <label className="block text-sm text-text-secondary">{t('apple.password')}
            <input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)}
              disabled={busy} required className="field-control mt-1.5 h-11 w-full text-sm" />
          </label>
          <button type="submit" disabled={busy || !username.trim() || !password} className="primary-button flex min-h-11 w-full items-center justify-center gap-2 disabled:opacity-50">
            {busy && <LoaderCircle size={16} className="motion-safe:animate-spin" aria-hidden="true" />}{t(sessionAction === '/apple/login' ? 'apple.session.signingIn' : 'apple.signIn')}
          </button>
        </form> : <form className="space-y-3" onSubmit={(event) => {
          event.preventDefault(); if (!busy && /^\d{6}$/.test(code)) void request('/apple/challenge', { challenge_id: challenge, code })
        }}>
          <label className="block text-sm text-text-secondary">{t('apple.code')}
            <input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} autoFocus required
              value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, '').slice(0, 6))}
              disabled={busy} className="field-control mt-1.5 h-12 w-full text-center font-mono text-xl tracking-[0.4em]" />
          </label>
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.codeHint')}</p>
          <div className="flex gap-2">
            <button type="button" disabled={busy} className="secondary-button min-h-11"
              onClick={async () => { if (await request('/apple/challenge', { challenge_id: challenge, code: '' })) { setChallenge(''); setCode('') } }}>{t('apple.cancel')}</button>
            <button type="submit" disabled={busy || !/^\d{6}$/.test(code)} className="primary-button min-h-11 flex-1 disabled:opacity-50">{t(sessionAction === '/apple/challenge' ? 'apple.session.verifying' : 'apple.verify')}</button>
          </div>
        </form>}
      </>}
      {errorCode && !(logoutPending && errorCode === 'logout_pending') && <div className="rounded-xl border border-danger/20 bg-danger/10 px-3 py-2.5 text-sm leading-relaxed">
        <p role="alert" className="text-danger">{errorText === `apple.error.${errorCode}` ? t('apple.error.operation_failed') : errorText}</p>
        {!freshLogin && !logoutPending && !challenge && !environmentOnly && ready && (errorCode === 'session_already_authenticated' ||
          (errorCode === 'session_busy' && sessionDiagnostic?.session_state === 'authenticated')) &&
          <button type="button" disabled={busy} className="secondary-button mt-3 mr-2 min-h-10 text-sm"
            onClick={() => void request('/apple/restore')}>{t('apple.reconnectAccount')}</button>}
        {errorCode === 'session_already_authenticated' && !logoutPending && <button type="button" disabled={busy}
          className="secondary-button mt-3 min-h-10 text-sm !text-danger" onClick={() => void request('/apple/logout')}>{t('apple.closePrevious')}</button>}
        {sessionDiagnostic && <>
          <AppleSessionDetails value={sessionDiagnostic} />
          {!!window.electronAPI?.exportDiagnostics && <button type="button" disabled={busy}
            onClick={() => void exportDiagnostics()} className="secondary-button mt-3 min-h-10 text-xs disabled:opacity-50">
            {t('apple.exportDiagnostics')}
          </button>}
        </>}
        {installerError && <>
          {installerDiagnostic && <details className="mt-3 text-xs text-text-secondary">
            <summary className="cursor-pointer font-medium text-purple-light">{t('apple.installer.details')}</summary>
            <p className="mt-2">{t('apple.installer.stageLabel')} {t(`apple.installer.stage.${installerDiagnostic.stage}`)} · {t('apple.installer.attempt', { n: installerDiagnostic.attempt })}</p>
            <p className="mt-1 break-words font-mono">{installerDiagnostic.code}
              {installerDiagnostic.error_code !== undefined && ` · ${installerDiagnostic.error_code}`}
              {installerDiagnostic.system_error && ` · ${installerDiagnostic.system_error}`}
              {installerDiagnostic.renderer_reason && ` · ${installerDiagnostic.renderer_reason}`}
              {installerDiagnostic.exit_code !== undefined && ` · ${installerDiagnostic.exit_code}`}</p>
            {installerDiagnostic.proxy && <p className="mt-1">{t(`apple.installer.proxy.${installerDiagnostic.proxy}`)}</p>}
            <p className="mt-2 text-text-muted">{t('apple.installer.diagnosticHint')}</p>
          </details>}
          <details className="mt-3 text-xs text-text-secondary">
            <summary className="cursor-pointer font-medium text-purple-light">{t('apple.installer.moreHelp')}</summary>
            <p className="mt-2">{t('apple.installer.restartHint')}</p>
          </details>
        </>}
      </div>}
      {!environmentOnly && <p className="text-xs leading-relaxed text-text-muted">{t('apple.privacy')}</p>}
    </div>
  )
}
