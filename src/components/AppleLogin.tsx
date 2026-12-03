import { useEffect, useState } from 'react'
import { LoaderCircle, RefreshCw, ShieldCheck, Upload } from 'lucide-react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { appleRestorePending, useAccounts } from '../providers'

type RuntimeStatus = { state: string; code?: string; progress?: number }
export default function AppleLogin({ onDone, environmentOnly = false }: { onDone?: () => void; environmentOnly?: boolean }) {
  const { t } = useI18n()
  const { refresh, appleRestore } = useAccounts()
  const restoringSavedSession = !!appleRestore && appleRestorePending(appleRestore)
  const [runtime, setRuntime] = useState<RuntimeStatus>({ state: 'checking' })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [challenge, setChallenge] = useState('')
  const [busy, setBusy] = useState(false)
  const [errorCode, setErrorCode] = useState('')
  const [diagnosticsSaved, setDiagnosticsSaved] = useState(false)

  useEffect(() => {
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
  }, [])

  const request = async (path: string, body?: object) => {
    setBusy(true)
    setErrorCode('')
    try {
      const response = await apiFetch(`${API_BASE}${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        ...(body ? { body: JSON.stringify(body) } : {}),
      })
      const value = await response.json()
      if (!response.ok) {
        setErrorCode(typeof value.detail?.code === 'string' ? value.detail.code : 'operation_failed')
        return false
      }
      if (value.state && path.includes('/runtime/')) setRuntime(value)
      if (value.challenge_id) { setChallenge(value.challenge_id); setCode('') }
      if (value.authenticated) { setChallenge(''); setCode(''); setUsername(''); await refresh(); onDone?.() }
      return true
    } catch { setErrorCode('backend_unavailable'); return false }
    finally { setPassword(''); setBusy(false) }
  }
  const runtimeText = (value: string) => {
    const translated = t(`apple.runtime.${value}`)
    return translated === `apple.runtime.${value}` ? t('apple.runtime.unavailable') : translated
  }
  const errorText = errorCode ? t(`apple.error.${errorCode}`) : ''
  const ready = runtime.state === 'ready'
  return (
    <div className="space-y-4 text-left" aria-busy={busy}>
      <p className="text-sm leading-relaxed text-text-muted">{t(environmentOnly ? 'apple.environmentHint' : 'apple.intro')}</p>
      <div className="rounded-xl border border-border bg-bg-input p-3.5">
        <div className="flex items-start gap-2.5">
          {ready ? <ShieldCheck size={18} className="mt-0.5 shrink-0 text-green-quality" aria-hidden="true" />
            : <RefreshCw size={17} className={`mt-0.5 shrink-0 text-purple-light ${runtime.state === 'preparing' ? 'motion-safe:animate-spin' : ''}`} aria-hidden="true" />}
          <div className="min-w-0 flex-1">
            <p role="status" className="text-sm font-medium text-text-primary">{runtimeText(runtime.state)}</p>
            {!ready && <p className="mt-1 text-xs leading-relaxed text-text-muted">{runtimeText(runtime.code || 'setup_hint')}</p>}
            {runtime.state === 'preparing' && typeof runtime.progress === 'number' && (
              <progress className="runtime-progress mt-2 w-full" max="100" value={runtime.progress} aria-label={t('apple.prepare')} />
            )}
          </div>
        </div>
        {!ready && <div className="mt-3 flex flex-wrap gap-2">
          {!!window.electronAPI && <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button min-h-10 text-sm"
            onClick={async () => {
              const desktop = window.electronAPI as typeof window.electronAPI & { pickApplePackage?: () => Promise<string | null> }
              if (!desktop.pickApplePackage) { setErrorCode('runtime_bundle_required'); return }
              try { const path = await desktop.pickApplePackage(); if (path) await request('/apple/runtime/import-package', { path }) }
              catch { setErrorCode('invalid_apple_package') }
            }}><Upload size={14} aria-hidden="true" />{t('apple.importPackage')}</button>}
          <button type="button" disabled={busy || runtime.state === 'preparing'} className="secondary-button min-h-10 text-sm disabled:opacity-50"
            onClick={() => void request('/apple/runtime/prepare')}>{t('apple.prepare')}</button>
        </div>}
        {!ready && !!window.electronAPI && <details className="mt-3 text-xs text-text-muted">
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
        {!ready && <p className="mt-2 text-xs leading-relaxed text-text-muted">{t('apple.packageHint')}</p>}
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
      {ready && !environmentOnly && !restoringSavedSession && <>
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
