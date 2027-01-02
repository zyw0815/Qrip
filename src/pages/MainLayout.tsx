import { useCallback, useRef, useState } from 'react'
import { Download, Search, Settings2 } from 'lucide-react'
import TabBar, { type Tab } from '../components/TabBar'
import SearchTab from './SearchTab'
import DownloadsTab, { type DownloadActivity } from './DownloadsTab'
import SettingsTab from './SettingsTab'
import { useI18n } from '../i18n'
import { useAccounts } from '../providers'
import { AppleQualityWaitContext } from '../hooks/useSourceQuality'

export default function MainLayout() {
  const [activeTab, setActiveTab] = useState('search')
  const [activity, setActivity] = useState<DownloadActivity>({
    active: 0, queued: 0, busyIds: new Set(), appleQualityWait: null,
  })
  const [refreshKey, setRefreshKey] = useState(0)
  const downloadsButton = useRef<HTMLButtonElement>(null)
  const { t } = useI18n()
  const { providers, reachable, refresh } = useAccounts()

  const refreshDownloads = useCallback(() => setRefreshKey((value) => value + 1), [])
  const updateActivity = useCallback((next: DownloadActivity) => {
    setActivity((previous) => (
      next.active === previous.active && next.queued === previous.queued &&
      next.appleQualityWait === previous.appleQualityWait &&
      next.busyIds.size === previous.busyIds.size &&
      [...next.busyIds].every((id) => previous.busyIds.has(id))
        ? previous : next
    ))
  }, [])

  const showQueued = useCallback((origin?: DOMRect) => {
    refreshDownloads()
    const target = downloadsButton.current
    if (!target || !origin || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

    const destination = target.getBoundingClientRect()
    const x = origin.left + origin.width / 2
    const y = origin.top + origin.height / 2
    const dx = destination.left + destination.width / 2 - x
    const dy = destination.top + destination.height / 2 - y
    const icon = document.createElement('span')
    icon.setAttribute('aria-hidden', 'true')
    icon.dataset.downloadFlight = ''
    icon.className = 'download-flight pointer-events-none fixed z-50 h-9 w-9 rounded-full border border-white/40 text-xl'
    icon.style.left = `${x - 18}px`
    icon.style.top = `${y - 18}px`
    icon.textContent = '↓'
    document.body.append(icon)
    const flight = icon.animate([
      { transform: 'translate(0, 0) scale(0.85)', opacity: 1 },
      { transform: `translate(${dx * 0.52}px, ${dy * 0.52 - 32}px) scale(1.1)`, opacity: 1, offset: 0.57 },
      { transform: `translate(${dx}px, ${dy}px) scale(0.64)`, opacity: 0 },
    ], { duration: 540, easing: 'cubic-bezier(0.2, 0.55, 0.35, 1)' })
    void flight.finished.then(() => {
      icon.remove()
      target.animate([{ transform: 'scale(1)' }, { transform: 'scale(1.04)' }, { transform: 'scale(1)' }],
        { duration: 180 })
    }, () => icon.remove())
  }, [refreshDownloads])

  const downloadCount = activity.active + activity.queued
  const TABS: Tab[] = [
    { key: 'search', label: t('tab.search'), icon: Search },
    {
      key: 'downloads',
      label: t('tab.downloads'),
      icon: Download,
      badge: downloadCount > 0 ? downloadCount : undefined,
      description: downloadCount > 0
        ? t('tab.downloadActivity', { active: activity.active, queued: activity.queued })
        : undefined,
      buttonRef: downloadsButton,
    },
    { key: 'settings', label: t('tab.settings'), icon: Settings2 },
  ]

  const nativeMac = !!window.electronAPI && navigator.userAgent.includes('Macintosh')

  return (
    <div className="app-backdrop flex h-screen flex-col overflow-hidden">
      <div className={`shrink-0 ${nativeMac ? 'pt-9' : 'pt-4'}`}>
        <header className="glass-panel page-width flex flex-wrap items-center justify-between gap-3 px-3 py-2.5 sm:px-4">
          <h1 className="text-3xl font-bold tracking-tight text-text-primary">Qrip</h1>
          <TabBar tabs={TABS} active={activeTab} onChange={setActiveTab} />
        </header>
      </div>

      {!reachable && <div role="status" className="page-width mt-3 rounded-xl bg-danger/10 px-4 py-2 text-sm text-danger">
        {t('startup.backendUnavailable')} <button type="button" className="underline" onClick={() => void refresh()}>{t('apple.retry')}</button>
      </div>}

      {providers.qobuz.session_recovery_required && <div role="alert" className="page-width mt-3 rounded-xl bg-danger/10 px-4 py-2 text-sm text-danger">
        {t('qobuz.recoveryHint')} <button type="button" className="underline" onClick={() => setActiveTab('settings')}>{t('apple.openRecovery')}</button>
      </div>}
      {providers.apple_music.session_recovery_required && <div role="alert" className="page-width mt-3 rounded-xl bg-danger/10 px-4 py-2 text-sm text-danger">
        {t('apple.sessionRecoveryHint')} <button type="button" className="underline" onClick={() => setActiveTab('settings')}>{t('apple.openRecovery')}</button>
      </div>}

      {/* Tab content — all tabs stay mounted; CSS toggles visibility
          so search results, download polling, and loaded settings survive
          tab switches */}
      <main className="scroll-stable min-h-0 flex-1">
        <div className={activeTab === 'search' ? '' : 'hidden'}>
          <AppleQualityWaitContext.Provider value={activity.appleQualityWait}>
            <SearchTab busyIds={activity.busyIds} onQueued={showQueued} active={activeTab === 'search'} />
          </AppleQualityWaitContext.Provider>
        </div>
        <div className={activeTab === 'downloads' ? 'h-full' : 'hidden'}>
          <DownloadsTab refreshKey={refreshKey} onActivityChange={updateActivity} onRefresh={refreshDownloads} />
        </div>
        <div className={activeTab === 'settings' ? '' : 'hidden'}>
          <SettingsTab />
        </div>
      </main>
    </div>
  )
}
