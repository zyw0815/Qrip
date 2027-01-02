import { useState } from 'react'
import AppleLogin from '../components/AppleLogin'
import { useAccounts, type MusicSource } from '../providers'
import { Languages } from 'lucide-react'
import { useI18n } from '../i18n'

import QobuzLogin from '../components/QobuzLogin'
export { QobuzLogin }

export default function LoginPage({ initialSource, onQobuzPending, onApplePending, onContinue }: {
  initialSource?: MusicSource
  onQobuzPending?: (pending: boolean) => void
  onApplePending?: (pending: boolean) => void
  onContinue?: () => void
} = {}) {
  const { t, lang, setLang } = useI18n()
  const { reachable, refresh, appleRestore, providers } = useAccounts()
  const freshApple = providers?.apple_music?.fresh_login
  const [source, setSource] = useState<MusicSource>(initialSource || (appleRestore?.saved_session || providers?.apple_music?.logout_pending || freshApple ? 'apple_music' : 'qobuz'))
  const restoreHint = appleRestore?.retry_pending ? 'startup.restoreRetrying' : appleRestore?.code === 'subscription_required' ? 'apple.error.subscription_required'
    : ['authentication_failed', 'not_authenticated', 'no_saved_session', 'session_expired', 'verification_required'].includes(appleRestore?.code || '')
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
            <div className={source === 'qobuz' ? '' : 'hidden'}><QobuzLogin onPendingChange={onQobuzPending} /></div>
            {source === 'apple_music' && <AppleLogin key={freshApple ? 'fresh' : 'existing'} onPendingChange={onApplePending} />}
            {onContinue && <button type="button" className="secondary-button mt-4 min-h-10 w-full text-sm"
              onClick={onContinue}>{t('login.continueSignedIn')}</button>}
          </section>
        </div>
      </div>
    </main>
  )
}
