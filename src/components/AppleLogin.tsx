import { useEffect, useRef, useState } from 'react'
import { Download, LoaderCircle, RefreshCw, ShieldCheck, Upload } from 'lucide-react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { appleRestorePending, useAccounts } from '../providers'
import type { AppleInstallerStatus } from '../types/electron'

type RuntimeStatus = { state: string; code?: string; progress?: number; runtime_kind?: string;
  can_prepare?: boolean; can_acquire_installer?: boolean; can_import_package?: boolean;
  can_import_runtime?: boolean; can_cancel?: boolean }
export default function AppleLogin({ onDone, environmentOnly = false }: { onDone?: () => void; environmentOnly?: boolean }) {
  const { t, lang } = useI18n()
  const { refresh, appleRestore } = useAccounts()
  const restoringSavedSession = !!appleRestore && appleRestorePending(appleRestore)
  const [runtime, setRuntime] = useState<RuntimeStatus>({ state: 'checking' })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [challenge, setChallenge] = useState('')
  const [operationBusy, setOperationBusy] = useState(false)
  const [sessionBusy, setSessionBusy] = useState(false)
  const [installerPending, setInstallerPending] = useState(false)
  const [installerCancelling, setInstallerCancelling] = useState(false)
  const [installerStatus, setInstallerStatus] = useState<AppleInstallerStatus>({ state: 'idle' })
  const installerRequest = useRef(false)
  const installerCancelRequest = useRef(false)
  const mounted = useRef(true)
  const busy = operationBusy || installerPending
  const authenticating = !environmentOnly && (sessionBusy || !!challenge)
  const [errorCode, setErrorCode] = useState('')
  const [diagnosticsSaved, setDiagnosticsSaved] = useState(false)

  useEffect(() => {
    mounted.current = true
    const unsubscribe = window.electronAPI?.onAppleInstallerStatus?.((value) => {
      // A different settings/login instance must not adopt this operation's
      // events, and a closed panel must not receive late IPC updates (#105).
      if (!mounted.current || !installerRequest.current) return
      setInstallerStatus(value)
      if (value.state === 'failed') setErrorCode(value.code || 'installer_download_failed')
    })
    return () => { mounted.current = false; unsubscribe?.() }
  }, [])

  useEffect(() => {
    if (authenticating) return
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const check = async () => {
      try {
        const response = await apiFetch(`${API_BASE}/apple/runtime/status`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) throw new Error()
        const value = await response.json()
        if (!stopped) setRuntime(value)
      } catch { if (!stopped) setRuntime({ state: 'unavailable', code: 'backend_unavailable' }) }
      if (!stopped) timer = setTimeout(check, 3000)
    }
    void check()
    return () => { stopped = true; clearTimeout(timer) }
  }, [authenticating])

  useEffect(() => {
    if (environmentOnly) return
    let stopped = false
    const recover = async () => {
      try {
        const response = await apiFetch(`${API_BASE}/apple/challenge`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) return
        const value = await response.json()
        if (!stopped && typeof value.challenge_id === 'string' && value.challenge_id) setChallenge(value.challenge_id)
      } catch { /* No pending challenge is required for a fresh sign-in. */ }
    }
    void recover()
    return () => { stopped = true }
  }, [environmentOnly])

  const request = async (path: string, body?: object) => {
    setOperationBusy(true)
    setSessionBusy(['/apple/login', '/apple/challenge', '/apple/restore'].includes(path))
    setErrorCode('')
    try {
      const response = await apiFetch(`${API_BASE}${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        ...(body ? { body: JSON.stringify(body) } : {}),
      })
      const value = await response.json()
      if (!response.ok) {
        setErrorCode(typeof value.detail?.code === 'string' ? value.detail.code : 'operation_failed')
        if (value.detail?.code === 'invalid_challenge') { setChallenge(''); setCode('') }
        return false
      }
      if (value.state && path.includes('/runtime/')) setRuntime(value)
      if (value.challenge_id) { setChallenge(value.challenge_id); setCode('') }
      if (value.authenticated) { setChallenge(''); setCode(''); setUsername(''); await refresh(); onDone?.() }
      return true
    } catch { setErrorCode('backend_unavailable'); return false }
    finally { setPassword(''); setSessionBusy(false); setOperationBusy(false) }
  }
  const acquireInstaller = async () => {
    const desktop = window.electronAPI
    if (!desktop?.acquireAppleInstaller || installerRequest.current || busy || runtime.state === 'preparing') return
    // React may not render disabled before a second click/Enter arrives.
    installerRequest.current = true
    installerCancelRequest.current = false
    setInstallerPending(true)
    setInstallerCancelling(false)
    setInstallerStatus({ state: 'browsing' })
    setErrorCode('')
    try {
      const result = await desktop.acquireAppleInstaller()
      if (!mounted.current) return
      if (result.code === 'cancelled') { setErrorCode(''); return }
      if (result.code !== 'installer_ready') { setErrorCode(result.code || 'installer_load_failed'); return }
      // installer_ready means import and prepare were accepted, not that the
      // Linux environment has finished starting. Read its real state (#105).
      try {
        const response = await apiFetch(`${API_BASE}/apple/runtime/status`, { signal: AbortSignal.timeout(8000) })
        if (!response.ok) throw new Error()
        const value = await response.json()
        if (mounted.current) setRuntime(value)
      } catch { if (mounted.current) setErrorCode('backend_unavailable') }
    } catch { if (mounted.current) setErrorCode('installer_load_failed') }
    finally {
      installerRequest.current = false
      installerCancelRequest.current = false
      if (mounted.current) {
        setInstallerPending(false)
        setInstallerCancelling(false)
        setInstallerStatus({ state: 'idle' })
      }
    }
  }
  const cancelInstaller = async () => {
    if (!installerRequest.current || installerCancelRequest.current || !window.electronAPI?.cancelAppleInstaller) return
    installerCancelRequest.current = true
    setInstallerCancelling(true)
    try { await window.electronAPI.cancelAppleInstaller() }
    catch {
      installerCancelRequest.current = false
      if (mounted.current) { setInstallerCancelling(false); setErrorCode('operation_failed') }
    }
  }
  const received = Number.isFinite(installerStatus.received) && installerStatus.received! >= 0 ? Math.floor(installerStatus.received!) : 0
  const total = Number.isFinite(installerStatus.total) && installerStatus.total! > 0 ? Math.floor(installerStatus.total!) : null
  const downloadPercent = total ? Math.min(100, received / total * 100) : null
  const formatBytes = (value: number) => value.toLocaleString(lang === 'zh' ? 'zh-CN' : 'en-US')
  const runtimeText = (value: string) => {
    const translated = t(`apple.runtime.${value}`)
    return translated === `apple.runtime.${value}` ? t('apple.runtime.unavailable') : translated
  }
  const errorText = errorCode ? t(`apple.error.${errorCode}`) : ''
  const ready = runtime.state === 'ready'
  const showSetup = !ready && !authenticating
  const windows = runtime.runtime_kind === 'wsl2'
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
            {showSetup && <p className="mt-1 text-xs leading-relaxed text-text-muted">{runtimeText(runtime.code || 'setup_hint')}</p>}
            {runtime.state === 'preparing' && typeof runtime.progress === 'number' && (
              <progress className="runtime-progress mt-2 w-full" max="100" value={runtime.progress} aria-label={t('apple.prepare')} />
            )}
          </div>
        </div>
        {showSetup && runtime.can_acquire_installer === true && !!window.electronAPI?.acquireAppleInstaller && <div className="mt-3 space-y-2">
          <button type="button" disabled={busy || runtime.state === 'preparing'} onClick={() => void acquireInstaller()}
            className="primary-button inline-flex min-h-11 items-center justify-center gap-2 text-sm disabled:opacity-50">
            {installerPending ? <LoaderCircle size={15} className="motion-safe:animate-spin" aria-hidden="true" /> : <Download size={15} aria-hidden="true" />}
            {t('apple.getInstaller')}
          </button>
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.installerHint')}</p>
          {windows && <p className="text-xs leading-relaxed text-text-muted">{t('apple.windows.firewallHint')}</p>}
        </div>}
        {installerPending && <div className="mt-3 rounded-lg border border-purple/25 bg-purple-ghost p-3">
          <p role="status" className="text-xs font-medium leading-relaxed text-text-secondary">
            {t(installerCancelling ? 'apple.installer.cancelling' : `apple.installer.${installerStatus.state}`)}
          </p>
          {installerStatus.state === 'downloading' && <>
            <progress className="runtime-progress mt-2 w-full" max="100" value={downloadPercent ?? undefined} aria-label={t('apple.installer.downloading')} />
            <p className="mt-1 text-xs tabular-nums text-text-muted">{total && downloadPercent !== null
              ? t('apple.installer.bytesTotal', { received: formatBytes(received), total: formatBytes(total), percent: String(Math.floor(downloadPercent * 10) / 10) })
              : t('apple.installer.bytesReceived', { received: formatBytes(received) })}</p>
          </>}
          {!!window.electronAPI?.cancelAppleInstaller && <button type="button" disabled={installerCancelling} onClick={() => void cancelInstaller()}
            className="secondary-button mt-2 min-h-9 text-xs disabled:opacity-50">{t('apple.cancel')}</button>}
        </div>}
        {showSetup && <div className="mt-3 flex flex-wrap gap-2">
          {runtime.can_import_package === true && !!window.electronAPI && <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button min-h-10 text-sm"
            onClick={async () => {
              const desktop = window.electronAPI as typeof window.electronAPI & { pickApplePackage?: () => Promise<string | null> }
              if (!desktop.pickApplePackage) { setErrorCode('runtime_bundle_required'); return }
              try { const path = await desktop.pickApplePackage(); if (path) await request('/apple/runtime/import-package', { path }) }
              catch { setErrorCode('invalid_apple_package') }
            }}><Upload size={14} aria-hidden="true" />{t('apple.importPackage')}</button>}
          <button type="button" disabled={busy || runtime.state === 'preparing' || runtime.can_prepare !== true} className="secondary-button min-h-10 text-sm disabled:opacity-50"
            onClick={() => void request('/apple/runtime/prepare')}>{t('apple.prepare')}</button>
        </div>}
        {windows && showSetup && (runtime.state === 'needs_admin' || runtime.code === 'uac_denied') && <div className="mt-3 space-y-2 rounded-lg bg-purple-ghost p-3">
          <p className="text-xs leading-relaxed text-text-secondary">{t('apple.windows.uacPurpose')}</p>
          <button type="button" disabled={busy} className="primary-button min-h-11 text-sm"
            onClick={() => void request('/apple/runtime/system-prepare')}>{t('apple.windows.authorize')}</button>
        </div>}
        {windows && runtime.state === 'needs_reboot' && <div className="mt-3 space-y-2 rounded-lg bg-purple-ghost p-3">
          <p className="text-xs leading-relaxed text-text-secondary">{t('apple.windows.restartHint')}</p>
          {!!window.electronAPI?.restartForAppleRuntime && <button type="button" disabled={busy} className="secondary-button min-h-11 text-sm"
            onClick={async () => {
              try { await window.electronAPI!.restartForAppleRuntime!() }
              catch { setErrorCode('windows_restart_failed') }
            }}>{t('apple.windows.restart')}</button>}
        </div>}
        {windows && runtime.can_cancel && runtime.state === 'preparing' && <button type="button" disabled={busy}
          className="secondary-button mt-3 min-h-10 text-sm" onClick={() => void request('/apple/runtime/cancel')}>{t('apple.cancel')}</button>}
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
        {showSetup && runtime.can_import_package === true && <p className="mt-2 text-xs leading-relaxed text-text-muted">{t(windows ? 'apple.windows.packageHint' : 'apple.packageHint')}</p>}
        {!!window.electronAPI && <button type="button" disabled={busy} className="mt-3 text-xs font-medium text-purple-light underline"
          onClick={async () => {
            const desktop = window.electronAPI as typeof window.electronAPI & { exportDiagnostics?: () => Promise<{ saved: boolean; code: string }> }
            if (!desktop.exportDiagnostics) return
            try { const result = await desktop.exportDiagnostics(); setDiagnosticsSaved(result.saved); if (!result.saved && result.code !== 'cancelled') setErrorCode('diagnostics_failed') }
            catch { setErrorCode('diagnostics_failed') }
          }}>{t('apple.exportDiagnostics')}</button>}
        {diagnosticsSaved && <p role="status" className="mt-2 text-xs text-text-muted">{t('apple.diagnosticsSaved')}</p>}
      </div>
      {restoringSavedSession && !environmentOnly && <p role="status" className="rounded-xl bg-purple-ghost px-3 py-2.5 text-sm text-text-secondary">{t('startup.restoring')}</p>}
      {(ready || !!challenge) && !environmentOnly && !restoringSavedSession && <>
        <button type="button" disabled={busy || !!challenge} className="secondary-button min-h-10 w-full text-sm disabled:opacity-50"
          onClick={() => void request('/apple/restore')}>{t('apple.restore')}</button>
        {!challenge ? <form className="space-y-3" onSubmit={(event) => {
          event.preventDefault()
          if (!busy && username.trim() && password) void request('/apple/login', { username: username.trim(), password })
        }}>
          <label className="block text-sm text-text-secondary">{t('apple.account')}
            <input autoComplete="username" inputMode="tel" value={username} onChange={(event) => setUsername(event.target.value)}
              spellCheck={false} autoCapitalize="none" disabled={busy} required
              className="field-control mt-1.5 h-11 w-full text-sm" placeholder={t('apple.accountPlaceholder')} />
          </label>
          <p className="text-xs leading-relaxed text-text-muted">{t('apple.phoneHint')}</p>
          <label className="block text-sm text-text-secondary">{t('apple.password')}
            <input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)}
              disabled={busy} required className="field-control mt-1.5 h-11 w-full text-sm" />
          </label>
          <button type="submit" disabled={busy || !username.trim() || !password} className="primary-button flex min-h-11 w-full items-center justify-center gap-2 disabled:opacity-50">
            {busy && <LoaderCircle size={16} className="motion-safe:animate-spin" aria-hidden="true" />}{t('apple.signIn')}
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
            <button type="submit" disabled={busy || !/^\d{6}$/.test(code)} className="primary-button min-h-11 flex-1 disabled:opacity-50">{t('apple.verify')}</button>
          </div>
        </form>}
      </>}
      {errorCode && <p role="alert" className="rounded-xl bg-danger/10 px-3 py-2.5 text-sm leading-relaxed text-danger">
        {errorText === `apple.error.${errorCode}` ? t('apple.error.operation_failed') : errorText}
      </p>}
      {!environmentOnly && <p className="text-xs leading-relaxed text-text-muted">{t('apple.privacy')}</p>}
    </div>
  )
}
