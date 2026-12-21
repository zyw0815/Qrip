import { apiFetch } from '../api'
import { useState } from 'react'
import AppleLogin from '../components/AppleLogin'
import { useAccounts, type MusicSource } from '../providers'
import { errorMessage } from '../api'
import { Languages, Music2 } from 'lucide-react'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'

export function QobuzLogin({ onDone }: { onDone?: () => void }) {
  const { refresh } = useAccounts()
  const onAuthSuccess = () => { void refresh(); onDone?.() }
  const { t } = useI18n()
  const [token, setToken] = useState('')
  const [showToken, setShowToken] = useState(false)
  // Keep the code/payload, not already-translated text, so language changes
  // also update a failed sign-in that is still visible (#101).
  const [error, setError] = useState<string | { data: unknown; fallback: string }>('')
  const [loading, setLoading] = useState<'popup' | 'token' | null>(null)
  const busy = loading !== null

  const isElectron = typeof window !== 'undefined' && !!window.electronAPI

  const handlePopupLogin = async () => {
    if (!isElectron) {
      setError('login.popupHintBrowser')
      return
    }
    setLoading('popup')
    setError('')
    try {
      const captured = await window.electronAPI?.openOAuth(
        'https://play.qobuz.com/login',
      )
      if (captured) {
        let userId = ''
        let token = ''
        try {
          const parsed = JSON.parse(captured)
          // The main process reports page-load failures (network down,
          // region-blocked Qobuz) as {error: 'load-failed'} markers.
          if (parsed.error) {
            setError('login.errNetwork')
            return
          }
          userId = parsed.userId || ''
          token = parsed.token || ''
        } catch {
          // Old format: raw token string
          token = captured
        }
        // Catch this fetch separately from the OAuth window above: the
        // window runs on Chromium's network stack and the backend on
        // Python's, so lumping both into the outer catch reported a dead
        // backend as "OAuth flow failed" and sent users chasing the wrong
        // layer (issue #78).
        let r: Response
        try {
          r = await apiFetch(`${API_BASE}/auth/login/google`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, token }),
          })
        } catch {
          setError('login.errBackend')
          return
        }
        if (r.ok) onAuthSuccess()
        else {
          const data = await r.json()
          setError({ data, fallback: 'login.errFailed' })
        }
      } else {
        setError('login.errClosed')
      }
    } catch {
      setError('login.errFlow')
    } finally {
      setLoading(null)
    }
  }

  const handleTokenLogin = async () => {
    setLoading('token')
    setError('')
    try {
      const r = await apiFetch(`${API_BASE}/auth/login/token`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
      })
      if (r.ok) onAuthSuccess()
      else {
        const data = await r.json()
        setError({ data, fallback: 'login.errInvalid' })
      }
    } catch {
      // This fetch targets 127.0.0.1:8000, so a throw here means the
      // backend is unreachable — not that Qobuz is. The old wording blamed
      // the user's region/proxy for what is a local problem (issue #78).
      setError('login.errBackend')
    } finally {
      setLoading(null)
    }
  }

  return <div>            <button
              type="button"
              onClick={handlePopupLogin}
              disabled={busy}
              aria-describedby="popup-login-hint"
              className="primary-button flex min-h-12 w-full items-center justify-center gap-2 text-sm text-white disabled:opacity-50"
            >
              <Music2 size={18} aria-hidden="true" />
              {loading === 'popup' ? t('login.opening') : t('login.popup')}
            </button>
            <p id="popup-login-hint" className="mt-2.5 text-xs leading-relaxed text-text-muted">
              {isElectron ? t('login.popupHintElectron') : t('login.popupHintBrowser')}
            </p>

            <div className="my-5 flex items-center gap-3">
              <span className="h-px flex-1 bg-border" />
              <span className="text-xs text-text-muted">{t('login.or')}</span>
              <span className="h-px flex-1 bg-border" />
            </div>

            {!showToken ? (
              <button
                type="button"
                onClick={() => setShowToken(true)}
                className="secondary-button min-h-10 w-full text-sm"
              >
                {t('login.tokenLink')}
              </button>
            ) : (
              <form className="flex flex-col gap-2.5 text-left" onSubmit={(e) => {
                e.preventDefault()
                if (!busy && token.trim()) void handleTokenLogin()
              }}>
                <textarea
                  autoFocus
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  aria-label={t('login.tokenPlaceholder')}
                  placeholder={t('login.tokenPlaceholder')}
                  spellCheck={false}
                  className="field-control min-h-[72px] w-full resize-y px-3 py-2.5 text-sm placeholder:text-text-muted"
                />
                <button
                  type="submit"
                  disabled={busy || !token.trim()}
                  className="secondary-button min-h-10 w-full text-sm disabled:opacity-50"
                >
                  {loading === 'token' ? t('login.authenticating') : t('login.tokenBtn')}
                </button>
              </form>
            )}

            {error && (
              <p role="alert" className="mt-4 break-words rounded-xl bg-danger/10 px-3 py-2.5 text-sm text-danger">
                {typeof error === 'string' ? t(error) : errorMessage(error.data, t, error.fallback)}
              </p>
            )}</div>
}

export default function LoginPage() {
  const { t, lang, setLang } = useI18n()
  const { reachable, refresh, appleRestore, providers } = useAccounts()
  const [source, setSource] = useState<MusicSource>(appleRestore?.saved_session || providers?.apple_music?.logout_pending ? 'apple_music' : 'qobuz')
  const restoreHint = appleRestore?.retry_pending ? 'startup.restoreRetrying' : appleRestore?.code === 'subscription_required' ? 'apple.error.subscription_required'
    : ['authentication_failed', 'not_authenticated', 'no_saved_session'].includes(appleRestore?.code || '')
    ? 'startup.signInRequired' : 'startup.restoreFailed'
  return (
    <main className="app-backdrop h-full overflow-y-auto">
      <div className="relative flex min-h-full flex-col px-4 py-4 sm:px-6">
        <div role="group" aria-label={t('set.language')} className="native-window-controls glass-panel flex shrink-0 items-center gap-1 self-end !rounded-full p-1">
          <Languages size={16} aria-hidden="true" className="mx-1.5 text-text-muted" />
          {(['en', 'zh'] as const).map((value) => (
            <button key={value} type="button" lang={value === 'zh' ? 'zh-CN' : 'en'} aria-pressed={lang === value}
              onClick={() => setLang(value)} className={`rounded-full px-3 py-1.5 text-xs font-medium ${lang === value ? 'bg-purple-ghost text-purple-light' : 'text-text-secondary'}`}>
              {value === 'en' ? 'English' : '中文'}
            </button>
          ))}
        </div>
        <div className="grid flex-1 place-items-center py-5">
          <section aria-labelledby="login-heading" className="glass-panel w-full max-w-[460px] px-6 py-7 animate-fade-in sm:px-9 sm:py-8">
            <h1 id="login-heading" className="text-center text-5xl font-bold tracking-tight text-text-primary">Qrip</h1>
            <p className="mb-5 mt-2.5 text-center text-sm text-text-secondary">{t('login.subtitle')}</p>
            <div role="group" aria-label={t('platform.choose')} className="mb-5 grid grid-cols-2 gap-1 rounded-xl border border-border bg-bg-input p-1">
              {(['qobuz', 'apple_music'] as MusicSource[]).map((value) => (
                <button key={value} type="button" aria-pressed={source === value} onClick={() => setSource(value)}
                  className={`min-h-10 rounded-lg text-sm font-semibold ${source === value ? 'bg-purple-ghost text-purple-light' : 'text-text-muted'}`}>
                  {value === 'qobuz' ? 'Qobuz' : 'Apple Music'}
                </button>
              ))}
            </div>
            {!reachable && <div role="alert" className="mb-4 rounded-xl bg-danger/10 px-3 py-2.5 text-sm text-danger">
              {t('startup.backendUnavailable')} <button type="button" onClick={() => void refresh()} className="underline">{t('apple.retry')}</button>
            </div>}
            {source === 'apple_music' && appleRestore?.saved_session && appleRestore.state === 'failed' && <p role="status" className="mb-4 rounded-xl bg-purple-ghost px-3 py-2.5 text-sm leading-relaxed text-text-secondary">{t(restoreHint)}</p>}
            <div className={source === 'qobuz' ? '' : 'hidden'}><QobuzLogin /></div>
            {source === 'apple_music' && <AppleLogin />}
          </section>
        </div>
      </div>
    </main>
  )
}
