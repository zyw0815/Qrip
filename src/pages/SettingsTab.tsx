import { apiFetch } from '../api'
import { useState, useEffect } from 'react'
import {
  ChevronRight, Download, FolderOpen, Image, Info, Monitor,
  Moon, ShieldCheck, SlidersHorizontal, Sun, type LucideIcon,
} from 'lucide-react'
import Toggle from '../components/Toggle'
import SettingsSelect from '../components/SettingsSelect'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'
import { useTheme } from '../theme'
import { useAccounts, sourceName, type MusicSource } from '../providers'
import AppleLogin from '../components/AppleLogin'
import { QobuzLogin } from './LoginPage'

const FOLDER_PRESETS = [
  "{artist} — {album} ({year})",
  "{artist} / {album}",
  "{artist} / ({year}) {album}",
  "{artist} — {album}",
]
const FILE_PRESETS = [
  "{artist} — {title}",
  "{track}. {title}",
  "{track} — {title}",
  "{track} {artist} — {title}",
]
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

// Template tokens are the wire format (English) — in Chinese mode the UI
// shows localized token names but stores/sends the English originals.
const TOKEN_ZH: Record<string, string> = {
  '{track}': '{音轨}',
  '{title}': '{歌名}',
  '{artist}': '{歌手}',
  '{album}': '{专辑}',
  '{year}': '{年份}',
  '{bit_depth}': '{位深}',
}
const TOKEN_ZH_REVERSE: Record<string, string> = Object.fromEntries(
  Object.entries(TOKEN_ZH).map(([en, zh]) => [zh, en]),
)

function templateToDisplay(template: string, lang: 'en' | 'zh'): string {
  if (lang === 'en') return template
  return template.replace(/\{(track|title|artist|album|year|bit_depth)\}/g, (m) => TOKEN_ZH[m] ?? m)
}

function displayToTemplate(display: string, lang: 'en' | 'zh'): string {
  if (lang === 'en') return display
  return display.replace(/\{[^}]+\}/g, (m) => TOKEN_ZH_REVERSE[m] ?? m)
}

// Split a template into units (a {token} or a separator chunk) and drop
// the last one — deletes whole tokens instead of one character at a time.
function deleteLastUnit(template: string): string {
  const parts = template.split(/(\{[^}]*\})/).filter(Boolean)
  if (parts.length === 0) return ''
  parts.pop()
  return parts.join('')
}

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

function TemplatePreview({ template, type, extension = '.flac' }: { template: string; type: 'folder' | 'file'; extension?: string }) {
  const artist = "Daft Punk"
  const album = "Random Access Memories"
  const year = "2013"
  const track = "01"
  const trackArtist = artist
  const title = "Get Lucky"
  const bit = "24"
  const result = template
    .replace("{artist}", type === 'folder' ? artist : trackArtist)
    .replace("{album}", album)
    .replace("{year}", year)
    .replace("{track}", track)
    .replace("{title}", title)
    .replace("{bit_depth}", `${bit}bit`)
  return <span className="text-text-secondary">{result}{type === 'file' ? extension : ''}</span>
}

export default function SettingsTab() {
  const { t, lang, setLang } = useI18n()
  const { theme, setTheme } = useTheme()
  const { providers, refresh, reachable } = useAccounts()
  const [connecting, setConnecting] = useState<MusicSource | null>(null)
  const [appleQuality, setAppleQuality] = useState(2)
  const [appleFlac, setAppleFlac] = useState(false)
  const [settingsError, setSettingsError] = useState('')
  const [folder, setFolder] = useState('~/Music/Qrip')
  const [qualityIdx, setQualityIdx] = useState(3)
  const [parallelTracks, setParallelTracks] = useState(1)
  const [folderFmt, setFolderFmt] = useState(FOLDER_PRESETS[0])
  const [fileFmt, setFileFmt] = useState(FILE_PRESETS[0])
  const [embedCover, setEmbedCover] = useState(true)
  const [embedSize, setEmbedSize] = useState(EMBED_SIZES[2])
  const [saveCover, setSaveCover] = useState(false)
  const [savedWidth, setSavedWidth] = useState(SAVED_WIDTHS[3])
  const [version, setVersion] = useState('dev')

  const [customOpen, setCustomOpen] = useState(false)
  const [templateError, setTemplateError] = useState(false)
  // Snapshot of the template before the custom editor opened —
  // closing discards the edit and restores it.
  const [editorSnapshot, setEditorSnapshot] = useState(FILE_PRESETS[0])

  useEffect(() => {
    apiFetch(`${API_BASE}/config/`)
      .then((r) => r.json())
      .then((d) => {
        if (d.download_folder) setFolder(d.download_folder)
        if (PARALLEL_TRACK_CHOICES.includes(d.max_parallel_tracks)) setParallelTracks(d.max_parallel_tracks)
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
      .catch(() => {})
    // Show the real app version from Electron (browser dev shows "dev")
    if (window.electronAPI) {
      window.electronAPI
        .appVersion()
        .then((v) => { if (v) setVersion(v) })
        .catch(() => {})
    }
  }, [reachable])

  const update = (key: string, value: string | number | boolean) => {
    setSettingsError('')
    apiFetch(`${API_BASE}/config/update`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key, value }),
    }).then((response) => { if (!response.ok) setSettingsError('set.saveError') }).catch(() => setSettingsError('set.saveError'))
  }

  const signOut = async (source: MusicSource) => {
    setSettingsError('')
    try {
      const response = await apiFetch(`${API_BASE}/auth/logout?source=${source}`, { method: 'POST' })
      if (!response.ok) throw new Error()
      await refresh()
    } catch { setSettingsError('set.signOutError') }
  }

  const appleNeedsRecovery = providers.apple_music.session_recovery_required === true
  const connectionSource = connecting || (appleNeedsRecovery ? 'apple_music' : null)

  const currentQuality = QUALITY_TIERS[qualityIdx]?.label || QUALITY_TIERS[3].label
  const appleQualities = appleQualityOptions(appleFlac)

  return (
    <div className="page-content grid gap-4 animate-fade-in">
      {settingsError && <p role="alert" className="rounded-xl bg-danger/10 p-3 text-sm text-danger">{t(settingsError)}</p>}
      <section className={panel}>
        <SectionHeading Icon={SlidersHorizontal}>{t('set.general')}</SectionHeading>
        <div className="grid items-end gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)] sm:gap-5">
          <SettingsSelect
            label={t('set.language')}
            value={lang === 'zh' ? '中文' : 'English'}
            options={['English', '中文']}
            onSelect={(v) => setLang(v === '中文' ? 'zh' : 'en')}
          />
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
                    <Icon size={14} aria-hidden="true" className="hidden shrink-0 min-[380px]:block" />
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

        <div className="mb-4 max-w-md">
          <SettingsSelect label={t('set.parallelTracks')} value={String(parallelTracks)}
            options={PARALLEL_TRACK_CHOICES.map(String)}
            onSelect={(value) => { setParallelTracks(Number(value)); update('max_parallel_tracks', Number(value)) }} />
          <p className="mt-1.5 text-xs leading-relaxed text-text-muted">{t('set.parallelTracksHint')}</p>
        </div>

        <div className="grid gap-4 border-t border-border pt-4 md:grid-cols-2">
          <div className="min-w-0">
            <SettingsSelect
              label={t('set.folderStruct')}
              value={templateToDisplay(folderFmt, lang)}
              options={FOLDER_PRESETS.map((p) => templateToDisplay(p, lang))}
              onSelect={(v) => {
                const real = displayToTemplate(v, lang)
                setFolderFmt(real)
                update('folder_format', real)
              }}
            />
            <p className="mt-1.5 break-words text-xs text-text-muted">
              {t('set.preview')} <TemplatePreview template={folderFmt} type="folder" />
            </p>
          </div>

          <div className="min-w-0">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-[min(100%,16rem)] flex-1">
                <SettingsSelect
                  label={t('set.fileNameTemplate')}
                  value={templateToDisplay(fileFmt, lang)}
                  options={FILE_PRESETS.map((p) => templateToDisplay(p, lang))}
                  onSelect={(v) => {
                    const real = displayToTemplate(v, lang)
                    setFileFmt(real)
                    update('track_format', real)
                  }}
                />
              </div>
              <button
                type="button"
                aria-expanded={customOpen}
                onClick={() => {
                  if (customOpen) {
                    // Close = discard this edit session, restore the
                    // template that was active before the editor opened.
                    setFileFmt(editorSnapshot)
                    setTemplateError(false)
                    setCustomOpen(false)
                  } else {
                    // Open = start from a blank template.
                    setEditorSnapshot(fileFmt)
                    setFileFmt('')
                    setTemplateError(false)
                    setCustomOpen(true)
                  }
                }}
                className="secondary-button h-10 self-end px-3 text-sm"
              >
                {customOpen ? t('set.customClose') : t('set.customOpen')}
              </button>
            </div>
            {customOpen && (
              <div className="mt-3 rounded-xl border border-border bg-bg-input p-3 animate-fade-in">
                <p className="mb-2 text-xs font-medium text-text-secondary">{t('set.tokens')}</p>
                <div className="flex gap-1.5 flex-wrap mb-3">
                  {['{track}', '{title}', '{artist}', '{album}', '{year}', '{bit_depth}'].map((tk) => (
                    <button
                      key={tk}
                      onClick={() => setFileFmt((fileFmt + tk).replace('}{', '} {'))}
                      className="rounded-md border border-transparent bg-purple-ghost px-2 py-1 text-xs font-medium text-purple-light transition-colors hover:border-purple focus-visible:outline-purple"
                    >{templateToDisplay(tk, lang)}</button>
                  ))}
                </div>
                <p className="mb-2 text-xs font-medium text-text-secondary">{t('set.separators')}</p>
                <div className="flex gap-1.5 flex-wrap mb-3">
                  {[' — ', '.', '/', '(', ')', ' '].map((s) => (
                    <button
                      key={s}
                      onClick={() => setFileFmt(fileFmt + s)}
                      className="min-w-7 rounded-md border border-border bg-bg-card px-2 py-1 text-xs text-text-secondary transition-colors hover:border-purple hover:text-purple-light focus-visible:outline-purple"
                    >{s.trim() === '' ? '␣' : s}</button>
                  ))}
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    onClick={() => setFileFmt(deleteLastUnit(fileFmt))}
                    className="secondary-button min-h-10 flex-1 px-3 text-sm"
                  >{t('set.deleteLast')}</button>
                  <button
                    onClick={() => {
                      // Valid template: non-empty AND contains at least one token
                      if (!/\{[a-z_]+\}/.test(fileFmt)) {
                        setTemplateError(true)
                        return
                      }
                      setTemplateError(false)
                      update('track_format', fileFmt)
                      setEditorSnapshot(fileFmt)
                      setCustomOpen(false)
                    }}
                    className="primary-button min-h-10 flex-1 px-3 text-sm text-white"
                  >{t('set.saveTemplate')}</button>
                </div>
                {templateError && (
                  <p role="alert" className="mt-2 text-sm text-danger">
                    {t('set.templateEmpty')}
                  </p>
                )}
              </div>
            )}
            <p className="mt-1.5 break-words text-xs text-text-muted">
              {t('set.preview')} <TemplatePreview template={fileFmt} type="file" extension={!providers.qobuz.authenticated && (appleQuality === 3 || !appleFlac) ? ".m4a" : ".flac"} />
            </p>
          </div>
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
        <details className="mt-4 border-t border-border pt-3">
          <summary className="cursor-pointer text-sm font-medium text-purple-light">{t('apple.manageEnvironment')}</summary>
          <div className="mt-3"><AppleLogin environmentOnly /></div>
        </details>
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
              <div className="flex items-center gap-2.5">
                <span className={`h-2 w-2 shrink-0 rounded-full ${providers[source].session_recovery_required ? 'bg-danger' : providers[source].authenticated ? 'bg-green-quality' : 'bg-text-muted'}`} aria-hidden="true" />
                <div><p className="text-sm font-medium text-text-primary">{sourceName(source)}</p>
                  <p className="mt-0.5 text-xs text-text-muted">{t(providers[source].session_recovery_required ? 'set.appleSessionRecovery' : providers[source].authenticated ? 'set.signedIn' : 'platform.notConnected')}</p></div>
              </div>
              {providers[source].session_recovery_required && <button type="button" onClick={() => void signOut(source)} className="secondary-button min-h-10 text-sm !text-danger">{t('set.signOut')}</button>}
              {providers[source].authenticated ? <button type="button" onClick={() => void signOut(source)} className="secondary-button min-h-10 text-sm !text-danger">{t('set.signOut')}</button>
                : !providers[source].session_recovery_required && <button type="button" aria-expanded={connectionSource === source} onClick={() => setConnecting(connecting === source ? null : source)} className="secondary-button min-h-10 text-sm">{t(connecting === source ? 'apple.cancel' : 'platform.connect')}</button>}
            </div>
          ))}
        </div>
        {connectionSource && !providers[connectionSource].authenticated && <div className="mt-5 border-t border-border pt-4">
          <h3 className="mb-3 text-sm font-semibold text-text-primary">{sourceName(connectionSource)}</h3>
          {connectionSource === 'apple_music' ? <AppleLogin onDone={() => setConnecting(null)} /> : <QobuzLogin onDone={() => setConnecting(null)} />}
        </div>}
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
