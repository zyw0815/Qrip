import LoginPage from './pages/LoginPage'
import MainLayout from './pages/MainLayout'
import { LanguageProvider, useI18n } from './i18n'
import { ThemeProvider } from './theme'
import GlassBackdrop from './components/GlassBackdrop'
import WindowDragRegion from './components/WindowDragRegion'
import { Languages, LoaderCircle } from 'lucide-react'

export { API_BASE } from './api'
import { AccountsProvider, useAccounts, type StartupError } from './providers'

export default function App() {
  return (
    <LanguageProvider>
      <ThemeProvider>
        <GlassBackdrop />
        <WindowDragRegion />
        <AccountsProvider><AppInner /></AccountsProvider>
      </ThemeProvider>
    </LanguageProvider>
  )
}

export function StartupScreen({ restoring, error, onRetry }: { restoring: boolean; error: StartupError | null; onRetry: () => void }) {
  const { t, lang, setLang } = useI18n()
  return <main className="app-backdrop relative flex min-h-screen items-center justify-center px-5 py-20" aria-busy={!error}>
    <div role="group" aria-label={t('set.language')} className="native-window-controls glass-panel absolute right-4 top-4 flex items-center gap-1 !rounded-full p-1">
      <Languages size={16} aria-hidden="true" className="mx-1.5 text-text-muted" />
      {(['en', 'zh'] as const).map((value) => <button key={value} type="button" aria-pressed={lang === value}
        onClick={() => setLang(value)} lang={value === 'zh' ? 'zh-CN' : 'en'}
        className={`rounded-full px-3 py-1.5 text-xs font-medium ${lang === value ? 'bg-purple-ghost text-purple-light' : 'text-text-secondary'}`}>
        {value === 'zh' ? '中文' : 'English'}
      </button>)}
    </div>
    <div className="w-full max-w-[440px] text-center animate-fade-in">
      <h1 className="mb-4 text-[32px] font-extrabold tracking-[-0.5px] text-purple-light">Qrip</h1>
      {error ? <section role="alert" className="glass-panel px-5 py-6">
        <h2 className="text-lg font-semibold text-text-primary">{t('startup.waitingTitle')}</h2>
        <p className="mt-3 text-sm leading-relaxed text-text-secondary">{t(error === 'restore_timeout' ? 'startup.restoreTimeout' : 'startup.backendTimeout')}</p>
        <p className="mt-2 text-xs leading-relaxed text-text-muted">{t('startup.keepsChecking')}</p>
        <button type="button" className="primary-button mt-5 min-h-11" onClick={onRetry}>{t('startup.retry')}</button>
      </section> : <div role="status" aria-live="polite">
        <LoaderCircle size={24} aria-hidden="true" className="mx-auto mb-4 text-purple-light motion-safe:animate-spin" />
        <p className="text-lg text-text-secondary">{t(restoring ? 'startup.restoring' : 'startup.connecting')}</p>
        <p className="mt-2 text-sm leading-relaxed text-text-muted">{t(restoring ? 'startup.restoreHint' : 'startup.connectingHint')}</p>
      </div>}
    </div>
  </main>
}

function AppInner() {
  const { providers, loading, startupPhase, startupError, retryStartup } = useAccounts()
  // A working Qobuz account must not wait for Apple VM/session restoration.
  if (providers.qobuz.authenticated || providers.apple_music.authenticated || providers.apple_music.session_recovery_required) return <MainLayout />
  if (loading || startupPhase === 'error') return <StartupScreen restoring={startupPhase === 'restoring'}
    error={startupError} onRetry={() => void retryStartup()} />
  return <LoginPage />
}
