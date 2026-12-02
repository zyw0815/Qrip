import LoginPage from './pages/LoginPage'
import MainLayout from './pages/MainLayout'
import { LanguageProvider, useI18n } from './i18n'
import { ThemeProvider } from './theme'
import GlassBackdrop from './components/GlassBackdrop'

export { API_BASE } from './api'
import { AccountsProvider, useAccounts } from './providers'

export default function App() {
  return (
    <LanguageProvider>
      <ThemeProvider>
        <GlassBackdrop />
        <AccountsProvider><AppInner /></AccountsProvider>
      </ThemeProvider>
    </LanguageProvider>
  )
}

function AppInner() {
  const { providers, loading } = useAccounts()
  const { t } = useI18n()
  if (loading) return (
    <div className="app-backdrop min-h-screen flex items-center justify-center">
      <div className="text-center animate-fade-in">
        <h1 className="text-[32px] font-extrabold tracking-[-0.5px] text-purple-light mb-3">Qrip</h1>
        <p className="text-lg text-text-muted">{t('app.starting')}</p>
      </div>
    </div>
  )
  if (!providers.qobuz.authenticated && !providers.apple_music.authenticated) {
    return <LoginPage />
  }
  return <MainLayout />
}
