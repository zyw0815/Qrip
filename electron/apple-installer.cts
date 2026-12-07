import type { BrowserWindow, DownloadItem } from 'electron'
import fs from 'fs'
import path from 'path'
import { createHash } from 'crypto'

// Pin the complete reviewed bundle, not a short-lived CDN URL or a filename
// supplied by the website. Native libraries receive a second check in Python (#105).
export const INSTALLER_PAGE = 'https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/'
export const INSTALLER_BYTES = 87748418
export const INSTALLER_SHA256 = '5be907af370a7f6bd73344e646dcfebe2e64c2da3b9ad71192110c91950f3f67'
// Observed as APKMirror's signed file redirect. Do not trust every R2 tenant.
const INSTALLER_CDN = 'eb5e7388c3df147b74dd2379b7cf8323.r2.cloudflarestorage.com'

export type InstallerStatus = {
  state: 'idle' | 'browsing' | 'downloading' | 'verifying' | 'importing' | 'preparing' | 'failed'
  code?: string; received?: number; total?: number
  retryable?: boolean; diagnostic?: InstallerDiagnostic
}

const stages = ['window', 'temp', 'page', 'download', 'verify', 'import', 'prepare', 'external'] as const
const failureCodes = ['installer_load_failed', 'installer_network_failed', 'installer_dns_failed',
  'installer_proxy_failed', 'installer_certificate_failed', 'installer_access_denied', 'installer_storage_failed',
  'installer_renderer_failed', 'installer_navigation_blocked', 'installer_download_failed', 'invalid_installer',
  'installer_import_failed', 'installer_prepare_failed', 'installer_browser_failed'] as const
const rendererReasons = ['clean-exit', 'abnormal-exit', 'killed', 'crashed', 'oom', 'launch-failed', 'integrity-failure', 'memory-eviction']
export type InstallerDiagnostic = {
  stage: typeof stages[number]; code: typeof failureCodes[number]; attempt: number
  error_code?: number; system_error?: string; renderer_reason?: string; exit_code?: number
  source?: 'apkmirror' | 'download_cdn' | 'blocked' | 'unknown'; proxy?: 'direct' | 'configured' | 'unknown'
}

// Never export raw Error messages, URLs, local paths or proxy endpoints (#118).
export function sanitizeInstallerDiagnostic(input: unknown): InstallerDiagnostic {
  const value = input && typeof input === 'object' ? input as Record<string, unknown> : {}
  const member = <T extends string>(list: readonly T[], key: string) => list.includes(value[key] as T) ? value[key] as T : undefined
  const integer = (key: string, min: number, max: number) => typeof value[key] === 'number' && Number.isInteger(value[key]) && value[key] >= min && value[key] <= max ? value[key] as number : undefined
  return {
    stage: member(stages, 'stage') || 'page', code: member(failureCodes, 'code') || 'installer_load_failed',
    attempt: integer('attempt', 1, 9999) || 1, error_code: integer('error_code', -999, -1),
    system_error: member(['EACCES', 'EPERM', 'ENOSPC', 'EDQUOT', 'ENOENT', 'EROFS', 'EIO'], 'system_error'),
    renderer_reason: member(rendererReasons, 'renderer_reason'), exit_code: integer('exit_code', -2147483648, 4294967295),
    source: member(['apkmirror', 'download_cdn', 'blocked', 'unknown'], 'source'),
    proxy: member(['direct', 'configured', 'unknown'], 'proxy'),
  }
}

export function installerDiagnostic(stage: InstallerDiagnostic['stage'], error: unknown, attempt = 1): InstallerDiagnostic {
  const value = error && typeof error === 'object' ? error as Record<string, unknown> : {}
  const number = typeof value.errno === 'number' ? value.errno : undefined
  let code: InstallerDiagnostic['code'] = 'installer_load_failed'
  if (['EACCES', 'EPERM', 'EROFS'].includes(String(value.code))) code = 'installer_access_denied'
  else if (['ENOSPC', 'EDQUOT', 'EIO', 'ENOENT'].includes(String(value.code))) code = 'installer_storage_failed'
  else if (number === -105 || number === -137) code = 'installer_dns_failed'
  else if (number === -130 || number === -131 || number === -111) code = 'installer_proxy_failed'
  else if (number !== undefined && number <= -200 && number >= -299) code = 'installer_certificate_failed'
  else if (number !== undefined && number !== -3) code = 'installer_network_failed'
  return sanitizeInstallerDiagnostic({ stage, code, attempt, error_code: number, system_error: value.code })
}

function navigationAborted(error: unknown) {
  const value = error as { code?: string; errno?: number } | null
  return value?.errno === -3 || value?.code === 'ERR_ABORTED'
}

export function isInstallerSource(value: string) {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password && !url.port &&
      (url.hostname === 'apkmirror.com' || url.hostname.endsWith('.apkmirror.com'))
  } catch { return false }
}

export function isInstallerDownloadSource(value: string) {
  if (isInstallerSource(value)) return true
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password && !url.port && url.hostname === INSTALLER_CDN
  } catch { return false }
}

export async function verifyInstaller(file: string) {
  const stat = await fs.promises.lstat(file)
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== INSTALLER_BYTES) return false
  const digest = createHash('sha256')
  const fd = fs.openSync(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0))
  const input = fs.createReadStream(file, { fd, autoClose: true })
  for await (const chunk of input) digest.update(chunk)
  return digest.digest('hex') === INSTALLER_SHA256
}

export function acquireInstaller(options: {
  window: BrowserWindow
  tempRoot: string
  status: (value: InstallerStatus) => void
  importPackage: (file: string) => Promise<boolean>
  prepare: () => Promise<boolean>
}) {
  const { window, status } = options
  const contents = window.webContents
  const session = contents.session
  const directory = fs.mkdtempSync(path.join(options.tempRoot, 'qrip-apple-installer-'))
  try { fs.chmodSync(directory, 0o700) }
  catch (error) { fs.rmSync(directory, { recursive: true, force: true }); throw error }
  const file = path.join(directory, 'AppleMusic-1109.apkm')
  let item: DownloadItem | null = null
  let downloading = false
  let processing = false
  let aborted = false
  let settled = false
  let failure = ''
  let attempt = 0
  let pageFailed = false
  let proxy: InstallerDiagnostic['proxy'] = 'unknown'
  let failureDiagnostic: InstallerDiagnostic | undefined
  let pageTimer: ReturnType<typeof setTimeout> | undefined
  let resolve!: (value: { code: string }) => void
  const result = new Promise<{ code: string }>(done => { resolve = done })
  const finish = async (code: string) => {
    if (settled) return
    settled = true
    clearTimeout(deadline)
    clearTimeout(pageTimer)
    session.removeListener('will-download', onDownload)
    // A remote beforeunload handler must not retain an unguarded window after
    // this operation has settled. All transfer/import work has unwound here.
    if (!window.isDestroyed()) window.destroy()
    await session.clearStorageData().catch(() => {})
    await fs.promises.rm(directory, { recursive: true, force: true }).catch(() => {})
    status(code === 'installer_ready' || code === 'cancelled' ? { state: 'idle' } : { state: 'failed', code,
      diagnostic: failureDiagnostic?.code === code ? failureDiagnostic : sanitizeInstallerDiagnostic({ stage: 'download', code, attempt }) })
    resolve({ code })
  }
  const cancel = (code = 'cancelled', diagnostic?: InstallerDiagnostic) => {
    if (settled) return
    aborted = true
    if (code !== 'cancelled') failure = code
    if (diagnostic) failureDiagnostic = diagnostic
    if (downloading && item) item.cancel()
    // Chromium owns an open file during transfer. Its done event, or the
    // verifier/importer's unwind, is the point at which cleanup is safe.
    else if (!processing) void finish(failure || 'cancelled')
  }
  const pageFailure = (error: unknown, extra: Partial<InstallerDiagnostic> = {}) => {
    if (settled || aborted || item || navigationAborted(error)) return
    // The load promise often rejects after a renderer exit. Preserve that
    // more useful process diagnosis instead of replacing it with ERR_FAILED.
    if (pageFailed && failureDiagnostic?.code === 'installer_renderer_failed') return
    const diagnostic = sanitizeInstallerDiagnostic({ ...installerDiagnostic('page', error, attempt),
      proxy, source: failureDiagnostic?.source, ...extra })
    if (pageFailed && JSON.stringify(failureDiagnostic) === JSON.stringify(diagnostic)) return
    pageFailed = true
    failureDiagnostic = diagnostic
    // A child window stays above its parent on macOS. Keep it alive for retry,
    // but hide the failed page so the recovery controls remain clickable.
    if (!window.isDestroyed()) window.hide()
    status({ state: 'failed', code: diagnostic.code, retryable: true, diagnostic })
  }
  const loadPage = async (url = INSTALLER_PAGE) => {
    if (settled || aborted || item || window.isDestroyed()) return
    const generation = ++attempt
    clearTimeout(pageTimer)
    pageFailed = false
    failureDiagnostic = undefined
    status({ state: 'browsing' })
    pageTimer = setTimeout(() => { if (generation === attempt) pageFailure({ errno: -118 }) }, 45000)
    // Observe the effective proxy, not its address or credentials. A delayed
    // lookup cannot hold page navigation or overwrite a newer attempt.
    try {
      void session.resolveProxy(INSTALLER_PAGE).then(value => {
        if (generation === attempt && !settled) proxy = value.trim() === 'DIRECT' ? 'direct' : value.trim() ? 'configured' : 'unknown'
      }).catch(() => {})
    } catch { proxy = 'unknown' }
    try {
      await window.loadURL(url)
      if (generation === attempt) clearTimeout(pageTimer)
    } catch (error) {
      if (generation === attempt && !navigationAborted(error)) {
        clearTimeout(pageTimer)
        pageFailure(error)
      }
    }
  }
  const retry = () => {
    if (settled || aborted || item || processing || !pageFailed || window.isDestroyed()) return false
    window.show(); window.focus()
    void loadPage()
    return true
  }
  const onDownload = (event: Electron.Event, candidate: DownloadItem, origin: Electron.WebContents) => {
    const urls = candidate.getURLChain()
    const bytes = candidate.getTotalBytes()
    if (settled || aborted || item || origin !== contents || !urls.length ||
        !urls.every(isInstallerDownloadSource) || !/\.apkm$/i.test(candidate.getFilename()) ||
        (bytes !== 0 && bytes !== INSTALLER_BYTES)) {
      event.preventDefault()
      // An unrelated download must never be imported or use an OS save dialog.
      if (!item && !settled) void finish('invalid_installer')
      return
    }
    item = candidate
    downloading = true
    candidate.setSavePath(file)
    status({ state: 'downloading', received: 0, total: INSTALLER_BYTES })
    candidate.on('updated', (_event, state) => {
      if (settled || aborted) return
      const received = candidate.getReceivedBytes()
      if (received > INSTALLER_BYTES || state === 'interrupted') {
        cancel(received > INSTALLER_BYTES ? 'invalid_installer' : 'installer_download_failed')
      } else status({ state: 'downloading', received, total: INSTALLER_BYTES })
    })
    candidate.once('done', async (_event, state) => {
      downloading = false
      if (settled) return
      if (aborted || state !== 'completed') {
        await finish(failure || (aborted || state === 'cancelled' ? 'cancelled' : 'installer_download_failed'))
        return
      }
      processing = true
      let code = 'invalid_installer'
      let stage: InstallerDiagnostic['stage'] = 'verify'
      try {
        status({ state: 'verifying' })
        if (await verifyInstaller(file) && !aborted) {
          status({ state: 'importing' })
          stage = 'import'
          code = 'installer_import_failed'
          if (await options.importPackage(file) && !aborted) {
            status({ state: 'preparing' })
            stage = 'prepare'
            code = 'installer_prepare_failed'
            if (await options.prepare()) code = 'installer_ready'
          }
        }
      } catch (error) {
        failureDiagnostic = installerDiagnostic(stage, error, attempt)
        if (failureDiagnostic.system_error) code = failureDiagnostic.code
      }
      finally {
        processing = false
        if (!failureDiagnostic) failureDiagnostic = sanitizeInstallerDiagnostic({ stage, code, attempt })
        await finish(aborted ? failure || 'cancelled' : code)
      }
    })
  }
  const deadline = setTimeout(() => cancel('installer_download_failed'), 15 * 60 * 1000)
  session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
  session.setPermissionCheckHandler(() => false)
  session.on('will-download', onDownload)
  contents.on('will-navigate', (event, url) => { if (!isInstallerDownloadSource(url)) event.preventDefault() })
  contents.on('will-redirect', (event, url, _inPlace, isMainFrame) => {
    if (!isInstallerDownloadSource(url)) {
      event.preventDefault()
      if (isMainFrame) pageFailure({}, { code: 'installer_navigation_blocked', source: 'blocked' })
    }
  })
  contents.on('will-attach-webview', event => event.preventDefault())
  contents.on('did-finish-load', () => { if (!pageFailed) clearTimeout(pageTimer) })
  contents.setWindowOpenHandler(({ url }) => {
    if (isInstallerDownloadSource(url)) void loadPage(url)
    return { action: 'deny' }
  })
  contents.on('did-fail-load', (_event, code, _description, _url, isMainFrame) => {
    // A navigation converted to a file download normally reports ERR_ABORTED.
    if (isMainFrame && code !== -3 && !item) pageFailure({ errno: code }, {
      source: isInstallerSource(_url) ? 'apkmirror' : isInstallerDownloadSource(_url) ? 'download_cdn' : 'unknown',
    })
  })
  contents.on('render-process-gone', (_event, details) => {
    const diagnostic = sanitizeInstallerDiagnostic({ stage: 'window', attempt, proxy,
      code: 'installer_renderer_failed', renderer_reason: details?.reason, exit_code: details?.exitCode })
    if (item) cancel(diagnostic.code, diagnostic)
    else pageFailure({}, diagnostic)
  })
  window.on('closed', () => cancel())
  void loadPage()
  return { result, retry, cancel: () => cancel(), focus: () => { if (!window.isDestroyed()) { window.show(); window.focus() } } }
}
