import { apiFetch } from '../api'
import { ParallelSetting } from '../parallelSetting'
import { useState, useEffect } from 'react'
import {
  Activity, ChevronRight, Download, FolderOpen, Image, Info, Monitor,
  Moon, ShieldCheck, SlidersHorizontal, Sun, type LucideIcon,
} from 'lucide-react'
import Toggle from '../components/Toggle'
import SettingsSelect from '../components/SettingsSelect'
import NamingTemplate from '../components/NamingTemplate'
import { FOLDER_PRESETS, FILE_PRESETS } from '../namingTemplates'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'
import { useTheme } from '../theme'
import { useAccounts, sourceName, type MusicSource } from '../providers'
import AppleLogin from '../components/AppleLogin'
import QobuzLogin from '../components/QobuzLogin'
import DiagnosticExportButton from '../components/DiagnosticExportButton'

export const PARALLEL_TRACK_CHOICES = [1, 2, 3, 4, 5]
const QUALITY_TIERS = [
  { label: "MP3 320 kbps", value: 0 },
  { label: "FLAC 16-bit / 44.1 kHz", value: 1 },
  { label: "FLAC 24-bit / 96 kHz", value: 2 },
  { label: "FLAC 24-bit / 192 kHz", value: 3 },
]
const APPLE_QUALITY_TIERS = ['16-bit / 44.1 kHz', '24-bit / 96 kHz', '24-bit / 192 kHz']
export const appleQualityOptions = (flac: boolean) => [...APPLE_QUALITY_TIERS.map((tier) => `${flac ? 'FLAC' : 'ALAC'} ${tier}`), 'AAC 256 kbps']
const EMBED_SIZES = ["Thumbnail (≈250×250)", "Small (≈600×600)", "Large (≈1400×1400)", "Original"]
const SAVED_WIDTHS = ["250", "600", "1400", "Original (no resize)"]
const THEME_CHOICES = [
  { value: 'system', label: 'set.themeSystem', Icon: Monitor },
  { value: 'light', label: 'set.themeLight', Icon: Sun },
  { value: 'dark', label: 'set.themeDark', Icon: Moon },
] as const
const COLOR_THEME_CHOICES = [
  { value: 'purple', label: 'set.colorPurple', swatch: 'rgb(109 57 196)' },
  { value: 'blue', label: 'set.colorBlue', swatch: 'rgb(29 78 216)' },
] as const

const fieldLabel = 'mb-1.5 block text-sm font-medium text-text-secondary'
const panel = 'glass-panel min-w-0 p-4 sm:p-5'

function SectionHeading({ Icon, children }: { Icon: LucideIcon; children: string }) {
  return (
    <h2 className="mb-4 flex items-center gap-2.5 text-base font-semibold text-text-primary">
      <span className="grid h-8 w-8 shrink-0 place-items-center rounded-[10px] bg-purple-ghost text-purple-light">
        <Icon size={17} aria-hidden="true" />
      </span>
      {children}
    </h2>
  )
}

export default function SettingsTab() {
  const { t, lang, setLang } = useI18n()
  const { theme, setTheme, colorTheme, setColorTheme } = useTheme()
  const { providers, refresh, reachable } = useAccounts()
  const [connecting, setConnecting] = useState<MusicSource | null>(null)
  const [signingOut, setSigningOut] = useState<MusicSource | null>(null)
  const [appleQuality, setAppleQuality] = useState(2)
  const [appleFlac, setAppleFlac] = useState(false)
  const [settingsError, setSettingsError] = useState('')
  const [folder, setFolder] = useState('~/Music/Qrip')
  const [qualityIdx, setQualityIdx] = useState(3)
  const [parallelTracks, setParallelTracks] = useState<number | null>(null)
  const [parallel] = useState(() => new ParallelSetting(setParallelTracks))
  const [configRead, setConfigRead] = useState(0)
  const [configFailed, setConfigFailed] = useState(false)
  const [folderFmt, setFolderFmt] = useState(FOLDER_PRESETS[0])
  const [fileFmt, setFileFmt] = useState(FILE_PRESETS[0])
  const [embedCover, setEmbedCover] = useState(true)
  const [embedSize, setEmbedSize] = useState(EMBED_SIZES[2])
  const [saveCover, setSaveCover] = useState(false)
  const [savedWidth, setSavedWidth] = useState(SAVED_WIDTHS[3])
  const [version, setVersion] = useState('dev')

  useEffect(() => {
    const acceptLimit = parallel.beginRead()
    let stale = false
    setConfigFailed(false)
    apiFetch(`${API_BASE}/config/`)
      .then((r) => { if (!r.ok) throw new Error(); return r.json() })
      .then((d) => {
        if (stale) return
        if (d.download_folder) setFolder(d.download_folder)
        if (PARALLEL_TRACK_CHOICES.includes(d.max_parallel_tracks)) acceptLimit(d.max_parallel_tracks)
        else setConfigFailed(true)
        if (typeof d.quality === 'number') setQualityIdx(d.quality)
        if (typeof d.apple_quality === 'number') setAppleQuality(d.apple_quality)
        if (typeof d.apple_flac === 'boolean') setAppleFlac(d.apple_flac)
        if (d.folder_format) setFolderFmt(d.folder_format)
        if (d.track_format) setFileFmt(d.track_format)
        if (typeof d.embed_cover === 'boolean') setEmbedCover(d.embed_cover)
        if (d.embed_size) setEmbedSize(d.embed_size)
        if (typeof d.save_artwork === 'boolean') setSaveCover(d.save_artwork)
        if (typeof d.saved_max_width === 'string') setSavedWidth(d.saved_max_width)
      })
      .catch(() => { if (!stale) setConfigFailed(true) })
    // Show the real app version from Electron (browser dev shows "dev")
    if (window.electronAPI) {
      window.electronAPI
        .appVersion()
        .then((v) => { if (v) setVersion(v) })
        .catch(() => {})
    }
    return () => { stale = true }
  }, [reachable, parallel, configRead])

  const update = (key: string, value: string | number | boolean) => {
    setSettingsError('')
    return apiFetch(`${API_BASE}/config/update`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key, value }),
    }).then((response) => { if (!response.ok) setSettingsError(response.status === 422 && (key === 'folder_format' || key === 'track_format') ? 'set.templateInvalid' : 'set.saveError'); return response.ok }).catch(() => { setSettingsError('set.saveError'); return false })
  }

  const readParallelLimit = async () => {
    const response = await apiFetch(API_BASE + '/config/', { cache: 'no-store' })
    if (!response.ok) throw new Error()
    return (await response.json()).max_parallel_tracks
  }

  const signOut = async (source: MusicSource) => {
    if (signingOut) return
    setSigningOut(source)
    setSettingsError('')
    try {
      const response = await apiFetch(`${API_BASE}/auth/logout?source=${source}`, { method: 'POST' })
      if (!response.ok) {
        const data = await response.json().catch(() => null)
        if (source === 'apple_music' && data?.detail?.code === 'downloads_active') {
          setSettingsError('apple.error.downloads_active')
          return
        }
        if (source === 'apple_music' && data?.detail?.code === 'logout_pending') {
          setConnecting('apple_music')
          await refresh()
          return
        }
        throw new Error()
      }
      await refresh()
    } catch { setSettingsError('set.signOutError') }
    finally { setSigningOut(null) }
  }

  const appleNeedsRecovery = providers.apple_music.session_recovery_required === true
  const qobuzNeedsRecovery = providers.qobuz.session_recovery_required === true
  const connectionSource = (connecting && !providers[connecting].authenticated ? connecting : null)
    || (appleNeedsRecovery || providers.apple_music.logout_pending ? 'apple_music' : qobuzNeedsRecovery ? 'qobuz' : null)

  const currentQuality = QUALITY_TIERS[qualityIdx]?.label || QUALITY_TIERS[3].label
  const appleQualities = appleQualityOptions(appleFlac)

  return (
    <div className="page-content grid gap-4 animate-fade-in">
      {settingsError && <p role="alert" className="rounded-xl bg-danger/10 p-3 text-sm text-danger">{t(settingsError)}</p>}
      <section className={panel}>
        <SectionHeading Icon={SlidersHorizontal}>{t('set.general')}</SectionHeading>
        <div className="grid items-end gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_minmax(0,1.8fr)]">
          <SettingsSelect
            label={t('set.language')}
            value={lang === 'zh' ? '中文' : 'English'}
            options={['English', '中文']}
            onSelect={(v) => setLang(v === '中文' ? 'zh' : 'en')}
          />
          <fieldset className="min-w-0">
            <legend className={fieldLabel}>{t('set.colorTheme')}</legend>
            <div className="grid grid-cols-2 gap-1 rounded-xl border border-border bg-bg-input p-1">
              {COLOR_THEME_CHOICES.map(({ value, label, swatch }) => (
                <label key={value} className="relative min-w-0">
                  <input type="radio" name="qrip-color-theme" value={value}
                    checked={colorTheme === value} onChange={() => setColorTheme(value)} className="peer sr-only" />
                  <span className="flex min-h-[30px] cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-transparent px-2 py-0.5 text-xs font-medium text-text-secondary transition-colors hover:text-text-primary peer-checked:border-purple-hover peer-checked:bg-purple peer-checked:text-white peer-checked:shadow-sm peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-purple">
                    <span aria-hidden="true" className="h-2.5 w-2.5 shrink-0 rounded-full ring-1 ring-white/40" style={{ backgroundColor: swatch }} />
                    {t(label)}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="min-w-0">
            <legend className={fieldLabel}>{t('set.appearance')}</legend>
            <div className="grid grid-cols-3 gap-1 rounded-xl border border-border bg-bg-input p-1">
              {THEME_CHOICES.map(({ value, label, Icon }) => (
                <label key={value} className="relative min-w-0">
                  <input
                    type="radio"
                    name="qrip-theme"
                    value={value}
                    checked={theme === value}
                    onChange={() => setTheme(value)}
                    className="peer sr-only"
                  />
                  <span className="flex min-h-[30px] cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-transparent px-1.5 py-0.5 text-center text-xs font-medium text-text-secondary transition-colors hover:text-text-primary peer-checked:border-purple/35 peer-checked:bg-purple-ghost peer-checked:text-purple-light peer-checked:shadow-sm peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-purple">
                    <Icon size={14} aria-hidden="true" className="hidden shrink-0 md:block" />
                    {t(label)}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
        </div>
      </section>

      <section className={panel}>
        <SectionHeading Icon={Download}>{t('set.download')}</SectionHeading>

        <div className="mb-4 grid gap-4 sm:grid-cols-1">
          <div className="min-w-0">
            <label htmlFor="download-folder" className={fieldLabel}>{t('set.baseFolder')}</label>
            <div className="flex gap-2">
              <input id="download-folder" value={folder}
                onChange={(e) => { setFolder(e.target.value); update('download_folder', e.target.value) }}
                className="field-control h-10 min-w-0 flex-1 px-3 py-0 font-mono text-sm"
              />
              <button
                type="button"
                aria-label={t('set.pickFolder')}
                title={t('set.pickFolder')}
                onClick={async () => {
                  if (window.electronAPI?.pickFolder) {
                    const path = await window.electronAPI.pickFolder()
                    if (path) { setFolder(path); update('download_folder', path) }
                  }
                }}
                className="secondary-button grid h-10 w-10 shrink-0 place-items-center p-0"
              >
                <FolderOpen size={17} aria-hidden="true" />
              </button>
            </div>
          </div>

        </div>

        <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2">
          <SettingsSelect compact label={t('set.parallelTracks')} value={parallelTracks === null ? '–' : String(parallelTracks)} disabled={parallelTracks === null}
            options={PARALLEL_TRACK_CHOICES.map(String)}
            onSelect={(value) => { void parallel.select(Number(value), count => update('max_parallel_tracks', count), readParallelLimit) }} />
          {configFailed && <button type="button" className="secondary-button text-xs"
            onClick={() => setConfigRead(n => n + 1)}>{t('set.reloadSettings')}</button>}
          <p className="min-w-[min(100%,16rem)] flex-1 text-xs leading-relaxed text-text-muted">{t('set.parallelTracksHint')}</p>
        </div>

        <div className="grid gap-4 border-t border-border pt-4 md:grid-cols-2">
          <NamingTemplate kind="folder" value={folderFmt} presets={FOLDER_PRESETS} onSave={async (value) => {
            const saved = await update('folder_format', value)
            if (saved) setFolderFmt(value)
            return saved
          }} />
          <NamingTemplate kind="file" value={fileFmt} presets={FILE_PRESETS}
            extension={!providers.qobuz.authenticated && (appleQuality === 3 || !appleFlac) ? '.m4a' : '.flac'}
            onSave={async (value) => {
              const saved = await update('track_format', value)
              if (saved) setFileFmt(value)
              return saved
            }} />
          <p className="text-xs leading-relaxed text-text-muted md:col-span-2">{t('set.folderQualityHint')}</p>
        </div>
      </section>

      {providers.qobuz.authenticated && <section className={panel}>
        <SectionHeading Icon={Download}>{t('set.qobuz')}</SectionHeading>
          <SettingsSelect label={t('set.qualityCap')} value={currentQuality} options={QUALITY_TIERS.map((t) => t.label)}
            onSelect={(v) => {
              const idx = QUALITY_TIERS.findIndex((t) => t.label === v)
              setQualityIdx(idx)
              update('quality', idx)
            }}
          />
        <p className="mt-2 text-xs leading-relaxed text-text-muted">{t('set.qualityCapHint')}</p>
      </section>}
      {providers.apple_music.authenticated && <section className={panel}>
        <SectionHeading Icon={Download}>{t('set.apple')}</SectionHeading>
        {/* Remount only this control on codec changes: native AX can retain the
            old combobox value even after its visible label updates (#101). */}
        <SettingsSelect key={appleFlac ? 'flac' : 'alac'} label={t('set.qualityCap')} value={appleQualities[appleQuality] || appleQualities[2]} options={[appleQualities[3], ...appleQualities.slice(0, 3)]}
          onSelect={(value) => { const index = appleQualities.indexOf(value); setAppleQuality(index); if (index === 3) setAppleFlac(false); update('apple_quality', index) }} />
        <p className="mt-2 text-xs leading-relaxed text-text-muted">{t(appleQuality === 3 ? 'set.appleAacHint' : 'set.appleQualityCapHint')}</p>
        <div className={`mt-4 flex items-center justify-between gap-3 border-t border-border pt-4 ${appleQuality === 3 ? 'opacity-60' : ''}`}>
          <div><p id="apple-flac-label" className="text-sm font-medium text-text-primary">{t('set.appleFlac')}</p>
            <p id="apple-flac-hint" className="mt-1 text-xs leading-relaxed text-text-muted">{t(appleQuality === 3 ? 'set.appleFlacDisabled' : 'set.appleFlacHint')}</p></div>
          <Toggle enabled={appleQuality !== 3 && appleFlac} disabled={appleQuality === 3} labelledBy="apple-flac-label" describedBy="apple-flac-hint" onChange={(value) => { setAppleFlac(value); update('apple_flac', value) }} />
        </div>
      </section>}

      <section className={panel}>
        <SectionHeading Icon={Image}>{t('set.artwork')}</SectionHeading>
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p id="embed-cover-label" className="text-sm font-medium text-text-primary">{t('set.embedCover')}</p>
              <p id="embed-cover-hint" className="mt-0.5 text-xs text-text-muted">{t('set.embedCoverHint')}</p>
            </div>
            <Toggle enabled={embedCover} labelledBy="embed-cover-label" describedBy="embed-cover-hint"
              onChange={(v) => { setEmbedCover(v); update('embed_cover', v) }}
            />
          </div>
          <SettingsSelect label={t('set.embedSize')} value={embedSize} options={EMBED_SIZES}
            disabled={!embedCover}
            onSelect={(v) => { setEmbedSize(v); update('embed_size', v) }}
          />
        </div>

        <div className="mt-4 space-y-3 border-t border-border pt-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p id="save-cover-label" className="text-sm font-medium text-text-primary">{t('set.saveCover')}</p>
              <p id="save-cover-hint" className="mt-0.5 text-xs text-text-muted">{t('set.saveCoverHint')}</p>
            </div>
            <Toggle enabled={saveCover} labelledBy="save-cover-label" describedBy="save-cover-hint"
              onChange={(v) => { setSaveCover(v); update('save_artwork', v) }}
            />
          </div>
          {saveCover && (
            <SettingsSelect label={t('set.savedWidth')} value={savedWidth} options={SAVED_WIDTHS}
              onSelect={(v) => { setSavedWidth(v); update('saved_max_width', v) }}
            />
          )}
        </div>
      </section>

      <section className={panel}>
        <SectionHeading Icon={ShieldCheck}>{t('set.account')}</SectionHeading>
        <div className="space-y-4">
          {(['qobuz', 'apple_music'] as MusicSource[]).map((source) => (
            <div key={source} className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex min-w-0 max-w-full flex-1 items-center gap-2.5">
                <span className={`h-2 w-2 shrink-0 rounded-full ${providers[source].session_recovery_required || providers[source].logout_pending ? 'bg-danger' : providers[source].authenticated ? 'bg-green-quality' : 'bg-text-muted'}`} aria-hidden="true" />
                <div className="min-w-0">
                  <p className="flex flex-wrap items-baseline gap-x-2 text-sm font-medium text-text-primary">
                    {sourceName(source)}
                    {providers[source].authenticated && typeof providers[source].account_label === 'string' && providers[source].account_label &&
                      <bdi dir="ltr" className="min-w-0 max-w-full font-normal text-text-secondary [overflow-wrap:anywhere]">{providers[source].account_label}</bdi>}
                  </p>
                  <p className="mt-0.5 text-xs text-text-muted">{t(providers[source].logout_pending ? 'apple.logoutPending' : providers[source].session_recovery_required ? 'set.appleSessionRecovery' : providers[source].authenticated ? 'set.signedIn' : source === 'qobuz' && providers.qobuz.restore_state === 'restoring' ? 'qobuz.restoring' : source === 'qobuz' && providers.qobuz.login_diagnostic ? 'qobuz.checkFailed' : 'platform.notConnected')}</p></div>
              </div>
              {providers[source].session_recovery_required && source !== connectionSource && <button type="button" onClick={() => setConnecting(source)} className="secondary-button min-h-10 text-sm">{t('apple.restore')}</button>}
              {providers[source].authenticated || providers[source].session_recovery_required ? <button type="button" disabled={!!signingOut} onClick={() => void signOut(source)} className="secondary-button min-h-10 text-sm !text-danger disabled:opacity-60">{t(signingOut === source ? 'set.signingOut' : 'set.signOut')}</button>
                : !providers[source].session_recovery_required && !providers[source].logout_pending && <button type="button" aria-expanded={connectionSource === source} onClick={() => setConnecting(connecting === source ? null : source)} className="secondary-button min-h-10 text-sm">{t(connecting === source ? 'apple.cancel' : 'platform.connect')}</button>}
            </div>
          ))}
        </div>
        {connectionSource && !providers[connectionSource].authenticated && <div className="mt-5 border-t border-border pt-4">
          <h3 className="mb-3 text-sm font-semibold text-text-primary">{sourceName(connectionSource)}</h3>
          {connectionSource === 'apple_music' ? <AppleLogin key={providers.apple_music.fresh_login ? 'fresh' : 'existing'} showRuntimeExport={false} onDone={() => setConnecting(null)} /> : <QobuzLogin onDone={() => setConnecting(null)} />}
        </div>}
      </section>

      <section className={panel}>
        <SectionHeading Icon={Activity}>{t('set.environment')}</SectionHeading>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="min-w-0 flex-1 basis-64">
            <p className="flex items-center gap-2.5 text-sm font-medium text-text-primary">
              <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-full ${reachable ? 'bg-green-quality' : 'bg-danger'}`} />
              {t(reachable ? 'set.backendOnline' : 'set.backendOffline')}
            </p>
            <p className="mt-1 pl-[1.125rem] text-xs leading-relaxed text-text-muted">{t('set.diagnosticsHint')}</p>
          </div>
          <DiagnosticExportButton request={{ source: 'app' }} />
        </div>
      </section>

      <section className={panel}>
        <SectionHeading Icon={Info}>{t('set.about')}</SectionHeading>
        <dl className="divide-y divide-border text-sm">
          <div className="flex items-center justify-between gap-3 pb-2.5">
            <dt className="text-text-secondary">{t('set.version')}</dt>
            <dd className="font-mono text-text-primary">{version}</dd>
          </div>
          <div className="flex items-center justify-between gap-3 py-2.5">
            <dt className="text-text-secondary">{t('set.checkUpdates')}</dt>
            <dd>
              <button
                type="button"
                className="rounded text-sm font-medium text-purple-light transition-colors hover:text-text-primary focus-visible:outline-purple"
                onClick={() => window.electronAPI?.openExternal('https://github.com/zyw0815/Qrip')}
              >
                {t('set.check')}
              </button>
            </dd>
          </div>
          <div className="flex items-center justify-between gap-3 pt-2.5">
            <dt className="text-text-secondary">{t('set.author')}</dt>
            <dd>
              <button
                type="button"
                className="flex items-center gap-0.5 rounded text-sm font-medium text-purple-light transition-colors hover:text-text-primary focus-visible:outline-purple"
                onClick={() => window.electronAPI?.openExternal('https://github.com/zyw0815')}
              >
                zyw0815 <ChevronRight size={14} aria-hidden="true" />
              </button>
            </dd>
          </div>
        </dl>
      </section>
    </div>
  )
}
