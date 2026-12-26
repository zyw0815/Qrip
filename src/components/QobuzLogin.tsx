import { useEffect, useRef, useState } from 'react'
import { LoaderCircle, Music2 } from 'lucide-react'
import { apiFetch, API_BASE } from '../api'
import { useAccounts } from '../providers'
import { useI18n } from '../i18n'
import { sanitizeQobuzDiagnostic, type QobuzDiagnostic, type QobuzReason } from '../../electron/qobuz-session-diagnostics.cts'
import QobuzSessionDetails from './QobuzSessionDetails'

type Method = 'popup' | 'token' | 'restore'
const endpoint = { popup: '/auth/login/google', token: '/auth/login/token', restore: '/auth/restore/qobuz' }

export default function QobuzLogin({ onPendingChange, onDone }: { onPendingChange?: (pending: boolean) => void; onDone?: () => void }) {
  const { refresh, providers } = useAccounts()
  const account = providers?.qobuz
  const { t } = useI18n()
  const [token, setToken] = useState('')
  const [userId, setUserId] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [confirmForget, setConfirmForget] = useState(false)
  const [failure, setFailure] = useState<QobuzDiagnostic>()
  const [loading, setLoading] = useState<Method | 'checking' | 'forget' | null>(null)
  const active = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const restoring = account?.saved_session && ['restoring', 'not_started'].includes(account.restore_state || '')
  const busy = loading !== null
  useEffect(() => {
    if (!busy) return
    onPendingChange?.(true)
    return () => onPendingChange?.(false)
  }, [busy, onPendingChange])
  const isElectron = typeof window !== 'undefined' && !!window.electronAPI?.openOAuth
  const saved = account?.saved_session === true
  const visible = failure || (!busy && !restoring && account?.login_diagnostic)

  const submit = async (method: Method | 'forget') => {
    if (active.current) return
    active.current = true
    setLoading(method); setFailure(undefined); setConfirmForget(false)
    const operation = method === 'forget' ? 'restore' : method
    const start = Date.now()
    const fail = (stage: QobuzDiagnostic['stage'], reason: QobuzReason, extra: Record<string, unknown> = {}) => {
      if (!mounted.current) return
      setFailure(sanitizeQobuzDiagnostic({ operation, stage, code: `qobuz_${reason}`, outcome: 'failed',
        timestamp_ms: Date.now(), duration_ms: Date.now() - start, ...extra }))
    }
    try {
      let credentials: { user_id: string; token: string } | undefined
      if (method === 'popup') {
        if (!isElectron) return fail('popup', 'browser_only')
        try {
          const raw = await window.electronAPI.openOAuth('https://play.qobuz.com/login')
          if (!mounted.current) return
          if (!raw) return fail('popup', 'popup_closed')
          const result = JSON.parse(raw)
          if (result?.error === 'busy') return fail('popup', 'busy')
          if (result?.error === 'timeout') return fail('popup', 'popup_timeout')
          if (result?.error === 'load-failed') return fail('popup', 'popup_failed', { browser_error: result.code })
          if (result?.error || typeof result?.token !== 'string' || !result.token.trim()
            || typeof result.userId !== 'string' || !/^[0-9]{1,24}$/.test(result.userId)) return fail('popup', 'popup_incomplete')
          credentials = { user_id: result.userId, token: result.token }
          setLoading('checking')
        } catch { return fail('popup', 'popup_failed') }
      } else if (method === 'token') {
        credentials = { user_id: userId.trim(), token: token.trim() }
        setToken('')
      }
      // Closing the browser only completes the first step. The backend still
      // has to validate the account before the renderer may report success.
      const signal = AbortSignal.timeout(60_000)
      try {
        const url = method === 'forget' ? '/auth/logout?source=qobuz' : endpoint[method]
        const response = await apiFetch(API_BASE + url, { method: 'POST', signal,
          ...(credentials ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(credentials) } : {}) })
        const result = await response.json().catch(() => null)
        if (!mounted.current) return
        if (response.ok && result?.status === (method === 'forget' ? 'logged_out' : 'ok')) {
          setUserId(''); setToken('')
          await refresh()
          if (mounted.current && method !== 'forget') onDone?.()
          return
        }
        const d = sanitizeQobuzDiagnostic(result?.detail?.qobuz_session)
        if (d?.outcome === 'failed' && d.operation === operation) {
          setFailure({ ...d, local_http_status: response.status })
        } else {
          const code = result?.detail?.code
          const reason = code === 'qobuz_busy' ? 'busy' : code === 'qobuz_cancelled' ? 'cancelled'
            : code === 'qobuz_storage_failed' ? 'storage_failed' : response.status === 422 ? 'invalid_input' : 'backend_response'
          fail(reason === 'storage_failed' ? 'storage' : 'backend', reason, { local_http_status: response.status })
        }
      } catch { fail('backend', signal.aborted ? 'backend_timeout' : 'backend_unavailable') }
    } finally {
      active.current = false
      if (mounted.current) setLoading(null)
    }
  }

  return <div aria-busy={busy}>
    {saved && <div className="mb-4 space-y-2 rounded-xl bg-purple-ghost p-3 text-sm text-text-secondary">
      {restoring && !busy ? <p role="status" className="flex items-center gap-2">
        <LoaderCircle size={16} aria-hidden="true" className="motion-safe:animate-spin" />{t('qobuz.restoring')}
      </p> : <button type="button" disabled={busy} onClick={() => void submit('restore')} className="secondary-button min-h-10 w-full text-sm disabled:opacity-50">
        {t(loading === 'restore' ? 'qobuz.restoring' : 'apple.restore')}
      </button>}
      {!account?.session_recovery_required && !restoring && !busy && (confirmForget
        ? <div className="space-y-2">
          <p>{t('qobuz.forgetHint')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={() => setConfirmForget(false)} className="secondary-button min-h-9 text-xs">{t('apple.cancel')}</button>
            <button type="button" onClick={() => void submit('forget')} className="secondary-button min-h-9 text-xs !text-danger">{t('qobuz.forgetConfirm')}</button>
          </div>
        </div>
        : <button type="button" onClick={() => setConfirmForget(true)} className="min-h-8 text-xs text-text-muted underline">{t('qobuz.forget')}</button>)}
    </div>}
    <button type="button" onClick={() => void submit('popup')} disabled={busy} aria-describedby="popup-login-hint"
      className="primary-button flex min-h-12 w-full items-center justify-center gap-2 text-sm text-white disabled:opacity-50">
      {loading === 'popup' || loading === 'checking' ? <LoaderCircle size={18} aria-hidden="true" className="motion-safe:animate-spin" /> : <Music2 size={18} aria-hidden="true" />}
      {t(loading === 'popup' ? 'login.opening' : loading === 'checking' ? 'qobuz.checking' : 'login.popup')}
    </button>
    <p id="popup-login-hint" className="mt-2.5 text-xs leading-relaxed text-text-muted">
      {t(isElectron ? 'login.popupHintElectron' : 'login.popupHintBrowser')}
    </p>
    <div className="my-5 flex items-center gap-3">
      <span className="h-px flex-1 bg-border" /><span className="text-xs text-text-muted">{t('login.or')}</span>
      <span className="h-px flex-1 bg-border" />
    </div>
    {!showToken ? <button type="button" disabled={busy} onClick={() => setShowToken(true)} className="secondary-button min-h-10 w-full text-sm">
      {t('login.tokenLink')}
    </button> : <form className="flex flex-col gap-2.5 text-left" onSubmit={event => {
      event.preventDefault()
      if (!busy && userId && token.trim()) void submit('token')
    }}>
      <input type="text" required autoFocus inputMode="numeric" autoComplete="off" maxLength={24} pattern="[0-9]+"
        disabled={busy} value={userId} onChange={event => setUserId(event.target.value.replace(/\D/g, ''))}
        aria-label={t('qobuz.userId')} placeholder={t('qobuz.userId')} className="field-control h-11 w-full text-sm" />
      <input type="password" required autoComplete="off" maxLength={4096} spellCheck={false} disabled={busy}
        value={token} onChange={event => setToken(event.target.value)} aria-label={t('login.tokenPlaceholder')}
        placeholder={t('login.tokenPlaceholder')} className="field-control h-11 w-full text-sm" />
      <button type="submit" disabled={busy || !userId || !token.trim()} className="secondary-button min-h-10 w-full text-sm disabled:opacity-50">
        {t(loading === 'token' ? 'login.authenticating' : 'login.tokenBtn')}
      </button>
    </form>}
    {!!visible && <QobuzSessionDetails value={visible} retrying={!failure && account?.restore_state === 'retry_wait'} />}
  </div>
}
