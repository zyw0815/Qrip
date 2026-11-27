import { useState } from 'react'
import { AudioLines, Languages, Music2 } from 'lucide-react'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'

export default function LoginPage({ onAuthSuccess }: { onAuthSuccess: () => void }) {
  const { t, lang, setLang } = useI18n()
  const [token, setToken] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState<'popup' | 'token' | null>(null)
  const busy = loading !== null

  const isElectron = typeof window !== 'undefined' && !!window.electronAPI

  const handlePopupLogin = async () => {
    if (!isElectron) {
      setError(t('login.popupHintBrowser'))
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
            setError(t('login.errNetwork'))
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
          r = await fetch(`${API_BASE}/auth/login/google`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, token }),
          })
        } catch {
          setError(t('login.errBackend'))
          return
        }
        if (r.ok) onAuthSuccess()
        else {
          const data = await r.json()
          setError(data.detail || t('login.errFailed'))
        }
      } else {
        setError(t('login.errClosed'))
      }
    } catch {
      setError(t('login.errFlow'))
    } finally {
      setLoading(null)
    }
  }

  const handleTokenLogin = async () => {
    setLoading('token')
    setError('')
    try {
      const r = await fetch(`${API_BASE}/auth/login/token`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
      })
      if (r.ok) onAuthSuccess()
      else {
        const data = await r.json()
        setError(data.detail || t('login.errInvalid'))
      }
    } catch {
      // This fetch targets 127.0.0.1:8000, so a throw here means the
      // backend is unreachable — not that Qobuz is. The old wording blamed
      // the user's region/proxy for what is a local problem (issue #78).
      setError(t('login.errBackend'))
    } finally {
      setLoading(null)
    }
  }

  return (
    <main className="app-backdrop h-full overflow-y-auto">
      <div className="relative flex min-h-full flex-col px-4 py-4 sm:px-6">
        {/* Language is available before users can reach Settings. */}
        <div role="group" aria-label={t('set.language')}
          className="glass-panel flex shrink-0 items-center gap-1 self-end !rounded-full p-1"
        >
          <Languages size={16} aria-hidden="true" className="mx-1.5 text-text-muted" />
          {(['en', 'zh'] as const).map((l) => (
            <button
              key={l}
              type="button"
              lang={l === 'zh' ? 'zh-CN' : 'en'}
              aria-pressed={lang === l}
              onClick={() => setLang(l)}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-purple ${
                lang === l ? 'bg-purple-ghost text-purple-light' : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              {l === 'en' ? 'English' : '中文'}
            </button>
          ))}
        </div>

        <div className="grid flex-1 place-items-center py-5">
          <section aria-labelledby="login-heading"
            className="glass-panel w-full max-w-[420px] px-6 py-7 text-center animate-fade-in sm:px-9 sm:py-8"
          >
            <span className="qrip-mark mx-auto mb-3 grid h-14 w-14 place-items-center" aria-hidden="true">
              <AudioLines size={29} />
            </span>
            <h1 id="login-heading" className="text-4xl font-bold tracking-tight text-text-primary">Qrip</h1>
            <p className="mb-6 mt-1.5 text-sm text-text-secondary">{t('login.subtitle')}</p>

            <button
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
                {error}
              </p>
            )}
          </section>
        </div>
      </div>
    </main>
  )
}
