import { app, BrowserWindow, ipcMain, dialog, shell, clipboard, net } from 'electron'
import { spawn, execFileSync, type ChildProcess } from 'child_process'
import path from 'path'
import fs from 'fs'
import Store from 'electron-store'
import { PublicUpdater, prepareInstaller } from './updates.cjs'
import { randomBytes } from 'crypto'
import { fileURLToPath } from 'url'
import { INSTALLER_PAGE, installerDiagnostic, sanitizeInstallerDiagnostic, type InstallerDiagnostic } from './apple-installer.cjs'
import { componentVersion, environmentAction, sanitizeRuntimeDownload } from './runtime-download.cjs'
import { sanitizeWindowsDiagnostics } from './windows-diagnostics.cjs'
import { sanitizeMacosDiagnostics } from './macos-diagnostics.cjs'
import { qobuzReport } from './qobuz-session-diagnostics.cjs'
import { sanitizeSessionDiagnostic, sanitizeSessionLifecycle, sanitizeLoginCheck } from './apple-session-diagnostics.cjs'
import { backendStatus, sanitizePoll } from './backend-status.cjs'
import { sanitizeWorkerDiagnostics } from './apple-worker-diagnostics.cjs'

// Node warnings also write to these inherited pipes, independently of our
// console helpers. A detached Windows GUI must survive a closed parent pipe.
if (process.platform === 'win32') {
  const closedConsole = (error: NodeJS.ErrnoException) => {
    if (error.code !== 'EPIPE' && error.code !== 'ERR_STREAM_DESTROYED') throw error
  }
  process.stdout?.on('error', closedConsole)
  process.stderr?.on('error', closedConsole)
}

// Private validation may use a separate profile without touching an installed
// Qrip's cookies, language, theme or single-instance lock (#101).
// NSIS may start the app through Explorer, without the installer's environment.
// A locally built experiment therefore also has safe defaults in its metadata.
const windowsExperiment = process.platform === 'win32' && app.getName() === 'qrip-windows-experiment'
if (process.env.QRIP_ELECTRON_USER_DATA || windowsExperiment) {
  const userData = path.resolve(process.env.QRIP_ELECTRON_USER_DATA || path.join(app.getPath('appData'), 'Qrip Windows Experiment'))
  fs.mkdirSync(userData, { recursive: true, mode: 0o700 })
  app.setPath('userData', userData)
}
const store = new Store({ name: 'qrip-config' })
const hasInstanceLock = app.requestSingleInstanceLock()
// A new secret for every desktop process; never put it in URLs, argv or logs.
const backendToken = randomBytes(32).toString('hex')
const updateToken = randomBytes(32).toString('hex')
const updateCache = path.join(app.getPath('userData'), 'public-updates')
const updateNonce = process.env.QRIP_UPDATE_READY ||
  process.argv?.find(arg => arg.startsWith('--qrip-update-ready='))?.split('=')[1]
delete process.env.QRIP_UPDATE_READY
let startupConfirmed = false
let rendererReady = false
let backendReady = false
function confirmStartup() {
  if (startupConfirmed || !rendererReady || !backendReady || !updateNonce || !/^[a-f0-9]{32}$/.test(updateNonce)) return
  try {
    fs.writeFileSync(path.join(updateCache, 'ready-' + updateNonce), app.getVersion(), { flag: 'wx', mode: 0o600 })
    startupConfirmed = true
  } catch { app.quit() } // Never keep using a candidate that cannot acknowledge startup.
}
const defaultPort = windowsExperiment ? 18071 : 8000
const requestedPort = Number(process.env.QRIP_PORT || defaultPort)
const backendPort = Number.isInteger(requestedPort) && requestedPort > 0 && requestedPort < 65536 ? requestedPort : defaultPort
const backendUrl = `http://127.0.0.1:${backendPort}`
let uiLanguage: 'en' | 'zh' = (() => {
  try { return store.get('ui-language') === 'zh' ? 'zh' : 'en' } catch { return 'en' }
})()
const localText = (en: string, zh: string) => uiLanguage === 'zh' ? zh : en
// A Windows GUI launch may inherit pipes whose parent has already exited.
// backend.log remains the diagnostic sink; writing to those pipes raises EPIPE
// and blocks the window with an uncaught-exception dialog before it is ready.
const logToConsole = (...values: unknown[]) => { if (process.platform !== 'win32') console.log(...values) }
const errorToConsole = (...values: unknown[]) => { if (process.platform !== 'win32') console.error(...values) }
const backendEnvironment = () => ({
  ...process.env,
  ...(windowsExperiment ? {
    QRIP_DEV: '0',
    QRIP_DATA_DIR: process.env.QRIP_DATA_DIR || path.join(app.getPath('userData'), 'backend-profile'),
    QRIP_WRAPPER_URL: process.env.QRIP_WRAPPER_URL || 'http://127.0.0.1:18081',
  } : {}),
  PYTHONUNBUFFERED: '1',
  QRIP_API_TOKEN: backendToken,
  QRIP_UPDATE_TOKEN: updateToken,
  QRIP_PORT: String(backendPort),
  QRIP_RUNTIME_RESOURCES: process.env.QRIP_RUNTIME_RESOURCES || (app.isPackaged ? path.join(process.resourcesPath, 'runtime') : ''),
})

let mainWindow: BrowserWindow | null = null
let authWin: BrowserWindow | null = null
let pythonProcess: ChildProcess | null = null
let quitting = false
let backendRestarts = 0
let restartTimer: ReturnType<typeof setTimeout> | null = null
let installerBrowserOpening: Promise<{ code: string; diagnostic?: InstallerDiagnostic }> | null = null
const installerDiagnostics: InstallerDiagnostic[] = []
const rememberInstallerFailure = (value: unknown) => {
  const diagnostic = sanitizeInstallerDiagnostic(value)
  installerDiagnostics.push(diagnostic)
  if (installerDiagnostics.length > 10) installerDiagnostics.shift()
  return diagnostic
}

// All backend output goes here so users can send it for diagnostics —
// the Electron console is invisible in packaged builds.
function backendLogPath() {
  return path.join(app.getPath('userData'), 'backend.log')
}
let backendLog: fs.WriteStream | null = null

// Qobuz sends X-User-Auth-Token header on authenticated API requests.
// Intercept it during the OAuth window's session to capture credentials.
function interceptQobuzAuth(session: Electron.Session, onCaptured: (token: string) => void) {
  session.webRequest.onBeforeSendHeaders(
    { urls: ['*://*.qobuz.com/*', '*://play.qobuz.com/*'] },
    (details, callback) => {
      const authToken = details.requestHeaders['X-User-Auth-Token']
      if (authToken && typeof authToken === 'string' && authToken.length > 10) {
        onCaptured(authToken)
      }
      callback({ requestHeaders: details.requestHeaders })
    },
  )
}

function startPython() {
  if (quitting || pythonProcess) return
  // Roll the log when it grows past 1MB — it's for diagnostics, not history.
  if (!backendLog) {
    try {
      if (fs.existsSync(backendLogPath()) && fs.statSync(backendLogPath()).size > 1024 * 1024) {
        fs.writeFileSync(backendLogPath(), '[log rolled]\n')
      }
    } catch {
      // userData unreadable — logging will just fail silently below
    }
    backendLog = fs.createWriteStream(backendLogPath(), { flags: 'a' })
    // A diagnostic log failure must not crash the desktop app (#84).
    backendLog.on('error', (err) => errorToConsole('Backend log unavailable:', err.message))
  }
  backendLog.write(
    `\n=== Qrip ${app.getVersion()} (${process.platform} ${process.arch}) starting backend ===\n`,
  )

  if (app.isPackaged) {
    // Packaged: spawn the PyInstaller-built standalone backend binary.
    // onedir layout: resources/backend/qrip-server/qrip-server(.exe)
    const binaryName = process.platform === 'win32' ? 'qrip-server.exe' : 'qrip-server'
    pythonProcess = spawn(
      path.join(process.resourcesPath, 'backend', 'qrip-server', binaryName),
      [],
      { env: backendEnvironment(), ...(process.platform === 'win32' ? { windowsHide: true } : {}) },
    )
  } else {
    // Dev: use the conda env python directly.
    pythonProcess = spawn(
      process.env.QRIP_PYTHON || '/opt/anaconda3/envs/music/bin/python3',
      [path.join(__dirname, '..', 'python', 'server.py')],
      { env: backendEnvironment(), ...(process.platform === 'win32' ? { windowsHide: true } : {}) },
    )
  }

  const child = pythonProcess
  let spawnFailed = false
  let portConflict = false
  let ready = false
  const checkReady = (msg: string) => {
    if (!ready && msg.includes('Uvicorn running')) {
      ready = true
      backendReady = true
      confirmStartup()
      mainWindow?.webContents.send('python-status', 'ready')
      if (backendRestarts > 0) {
        void dialog.showMessageBox({
          type: 'warning', title: localText('Qrip — backend restarted', 'Qrip — 后端已恢复'),
          message: localText('The backend was restarted. Please re-add any unfinished downloads.', '后端已恢复，未完成的下载请重新加入队列。'),
        }).catch(errorToConsole)
      }
    }
  }

  child.stdout?.on('data', (data) => {
    const msg = data.toString()
    logToConsole(`[py] ${msg}`)
    backendLog?.write(`[out] ${msg}`)
    checkReady(msg)
  })

  child.stderr?.on('data', (data) => {
    const msg = data.toString()
    errorToConsole(`[py:err] ${msg}`)
    backendLog?.write(`[err] ${msg}`)
    if (/address already in use|EADDRINUSE|10048|Errno (48|98)/i.test(msg)) portConflict = true
    checkReady(msg) // Uvicorn reports readiness on stderr, not stdout (#84).
    mainWindow?.webContents.send('python-status', msg)
  })

  child.on('error', (err) => {
    spawnFailed = true
    // Spawn failure (binary missing, quarantined by AV, permissions) —
    // without this handler Node throws an uncaught exception and the
    // whole app crashes silently. Show the reason instead.
    const msg = `Failed to start the backend: ${err.message}`
    backendLog?.write(`[err] ${msg}\n`)
    errorToConsole(msg)
    dialog.showErrorBox(
      localText('Qrip — backend failed to start', 'Qrip — 后端启动失败'),
      localText(
        'The local backend could not start. Check that the installed application is complete, then restart Qrip.',
        '本机后端未能启动。请检查应用是否安装完整，然后重新打开 Qrip。',
      ) + `\n\n${localText('Log', '日志')}: ${backendLogPath()}`,
    )
  })

  child.on('close', (code, signal) => {
    if (pythonProcess !== child) return
    pythonProcess = null
    backendReady = false
    backendLog?.write(`[exit] backend exited with code ${code}, signal ${signal}\n`)
    logToConsole(`[py] process exited with code ${code}`)
    if (quitting || spawnFailed || !mainWindow) return
    if (!portConflict && backendRestarts < 2) {
      backendRestarts++
      backendLog?.write(`[restart] restarting backend (${backendRestarts}/2)\n`)
      mainWindow.webContents.send('python-status', 'restarting')
      restartTimer = setTimeout(() => { restartTimer = null; startPython() }, 1000)
      return
    }
    mainWindow.webContents.send('python-status', 'failed')
    dialog.showErrorBox(
      localText('Qrip — backend stopped', 'Qrip — 后端已停止'),
      (portConflict
        ? localText(`Port ${backendPort} is already in use. Close other Qrip instances and restart.`, `端口 ${backendPort} 已被占用，请退出其他 Qrip 实例后重试。`)
        : localText('The backend stopped and could not recover. Restart Qrip and provide the diagnostic log if it happens again.', '后端停止后未能自动恢复。请重新打开 Qrip；如果再次出现，请提供诊断日志。')) +
        `\n\n${localText('Log', '日志')}: ${backendLogPath()}`,
    )
  })
}

function stopPython() {
  quitting = true
  if (restartTimer) clearTimeout(restartTimer)
  const child = pythonProcess
  pythonProcess = null
  if (!child || child.exitCode !== null) return
  try {
    if (process.platform === 'win32' && child.pid) {
      // PyInstaller can own a descendant server process. Kill only our
      // spawned tree so it cannot keep port 8000 after exit (#84).
      execFileSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
        stdio: 'ignore', windowsHide: true, timeout: 5000,
      })
    } else {
      child.kill()
    }
  } catch (err) {
    errorToConsole('Backend cleanup failed:', err)
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 960,
    height: 680,
    minWidth: 720,
    minHeight: 520,
    backgroundColor: '#08080f',
    titleBarStyle: 'hiddenInset',
    title: 'Qrip',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  })

  // The privileged preload stays on the app document; external links use
  // openExternal instead of navigating the token-bearing window (#101).
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isAppUrl(url)) event.preventDefault()
  })
  mainWindow.webContents.setWindowOpenHandler?.(() => ({ action: 'deny' }))

  // On macOS the renderer can still report visible after the native window hides.
  const notifyVisibility = (visible: boolean) => {
    if (!mainWindow || mainWindow.isDestroyed()) return
    const contents = mainWindow.webContents
    if (!contents.isDestroyed()) contents.send('window-visibility', visible)
  }
  mainWindow.on('hide', () => notifyVisibility(false))
  mainWindow.on('minimize', () => notifyVisibility(false))
  mainWindow.on('show', () => notifyVisibility(true))
  mainWindow.on('restore', () => notifyVisibility(true))

  if (process.env.VITE_DEV_SERVER_URL) {
    mainWindow.loadURL(process.env.VITE_DEV_SERVER_URL)
  } else {
    mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html'))
  }

  mainWindow.on('closed', () => {
    mainWindow = null
    // Closing the main window quits the app, even if the OAuth window is
    // still open (window-all-closed wouldn't fire while it exists).
    if (authWin && !authWin.isDestroyed()) authWin.close()
    app.quit()
  })
}

// Only the app renderer may retrieve the local credential or select runtime
// files. A remote OAuth page must never gain access through its own preload.
function isAppUrl(url: string) {
  try {
    const target = new URL(url)
    if (process.env.VITE_DEV_SERVER_URL) {
      return target.origin === new URL(process.env.VITE_DEV_SERVER_URL).origin
    }
    return target.protocol === 'file:' && path.normalize(fileURLToPath(target)) ===
      path.join(__dirname, '..', 'dist', 'index.html')
  } catch { return false }
}

function requireMainSender(event: Electron.IpcMainInvokeEvent) {
  if (!mainWindow || mainWindow.isDestroyed() || event?.sender !== mainWindow.webContents ||
      (event.senderFrame && !isAppUrl(event.senderFrame.url))) {
    throw new Error('Untrusted IPC sender')
  }
}

let updater: PublicUpdater | undefined
function desktopUpdater() {
  if (updater) return updater
  const enabled = app.isPackaged && !windowsExperiment && !process.env.QRIP_ELECTRON_USER_DATA
    && !process.env.VITE_DEV_SERVER_URL && !process.env.QRIP_DATA_DIR && !process.env.QRIP_PORT
  let publicKey = ''
  if (enabled) {
    try { publicKey = fs.readFileSync(path.join(process.resourcesPath, 'public-updater', 'update-public.pem'), 'utf8') }
    catch { /* Unpackaged tests and incomplete installations cannot install updates. */ }
  }
  updater = new PublicUpdater({
    current: app.getVersion(), platform: process.platform, arch: process.arch, enabled, publicKey, store,
    cache: updateCache,
    get: (url, signal) => net.fetch(url, { signal, credentials: 'omit', cache: 'no-store' }),
    notify: state => {
      if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('update:state', state)
    },
    idle: async reserve => {
      if (authWin || quitting || !pythonProcess?.pid || !backendReady) return false
      let result
      try {
        result = await fetch(backendUrl + '/internal/update', {
          method: 'POST', redirect: 'error', signal: AbortSignal.timeout(5000),
          headers: { Authorization: 'Bearer ' + backendToken, 'X-Qrip-Update': updateToken,
            'X-Qrip-Reserve': reserve ? '1' : '0' },
        })
        return result.ok && (await result.json()).idle === true && !authWin && !quitting
      } catch { return false }
    },
    prepare: (file, asset, signal) => prepareInstaller(process.resourcesPath, updateCache, file, asset, signal,
      pythonProcess?.pid || 0, app.getVersion()),
    quit: () => app.quit(),
  })
  return updater
}

ipcMain.handle('update:action', (event, action: unknown) => {
  requireMainSender(event)
  if (typeof action !== 'string' || !['ready', 'check', 'install', 'cancel', 'later', 'skip', 'enable', 'disable'].includes(action)) {
    throw new Error('Unsupported update action')
  }
  const service = desktopUpdater()
  if (action === 'ready') {
    rendererReady = true
    confirmStartup()
    const failed = path.join(updateCache, 'rollback')
    if (service.snapshot().phase !== 'disabled' && fs.existsSync(failed)) {
      try { fs.unlinkSync(failed) } catch { /* Keep reporting a retained backup. */ }
      service.reportRollback()
    }
    service.start()
    return service.snapshot()
  }
  return service.action(action)
})

ipcMain.handle('backend:connection', (event) => {
  requireMainSender(event)
  return { url: backendUrl, token: backendToken }
})
ipcMain.handle('clipboard:read-text', (event) => {
  requireMainSender(event)
  try {
    const text = clipboard.readText()
    if (text.length > 4096) throw new Error()
    return text
  } catch { throw new Error('Clipboard text unavailable') }
})
ipcMain.handle('ui:language', (event, lang: unknown) => {
  requireMainSender(event)
  if (lang !== 'en' && lang !== 'zh') return false
  uiLanguage = lang
  store.set('ui-language', lang)
  return true
})

// IPC Handlers
ipcMain.handle('open-oauth', async (event, url: string) => {
  requireMainSender(event)
  if (url !== 'https://play.qobuz.com/login') throw new Error('Unsupported OAuth URL')
  if (authWin && !authWin.isDestroyed()) {
    if (authWin.isMinimized()) authWin.restore()
    authWin.focus()
    return JSON.stringify({ error: 'busy' })
  }
  return new Promise<string | null>((resolve) => {
    // Fresh in-memory partition every time — no cookies, no remembered
    // Google account. The user always starts from a clean login page.
    const partition = `oauth-${Date.now()}-${Math.random().toString(36).slice(2)}`
    authWin = new BrowserWindow({
      width: 1200,
      height: 800,
      title: localText('Qrip — Qobuz Login', 'Qrip — Qobuz 登录'),
      webPreferences: {
        partition,
      },
    })
    const oauthWindow = authWin
    const oauthSession = oauthWindow.webContents.session

    let resolved = false, polling = false
    let pollInterval: ReturnType<typeof setInterval> | undefined
    let handoffTimer: ReturnType<typeof setTimeout> | undefined
    let capturedToken = ''
    const finish = (result: string | null) => {
      if (resolved) return
      resolved = true
      capturedToken = ''
      clearTimeout(deadline)
      if (handoffTimer) clearTimeout(handoffTimer)
      if (pollInterval) clearInterval(pollInterval)
      if (authWin === oauthWindow) authWin = null
      // The window can already be destroyed by a manual close. A failing
      // cleanup must never strand the renderer in the signing-in state.
      try { oauthSession.webRequest.onBeforeSendHeaders(null) } catch { /* session closed */ }
      try { if (!oauthWindow.isDestroyed()) oauthWindow.destroy() } catch { /* window closed */ }
      resolve(result)
      try { void oauthSession.clearStorageData().catch(() => {}) } catch { /* session already destroyed */ }
    }
    const deadline = setTimeout(() => finish(JSON.stringify({ error: 'timeout' })), 300_000)
    oauthWindow.webContents.on('did-fail-load', (_e, code, _description, _url, isMainFrame) => {
      // ERR_ABORTED is a normal redirect, and a failed iframe is not a failed login.
      if (isMainFrame && code !== -3) finish(JSON.stringify({ error: 'load-failed', code }))
    })
    oauthWindow.webContents.on('render-process-gone', () => finish(JSON.stringify({ error: 'load-failed' })))

    // Capture X-User-Auth-Token from any authenticated Qobuz API call.
    // This is the reliable way — the web player sends it on every
    // request after login.
    interceptQobuzAuth(oauthSession, (token) => {
      if (resolved) return
      handoffTimer ??= setTimeout(() => finish(JSON.stringify({ error: 'incomplete' })), 30_000)
      capturedToken = token
    })

    // Poll every 2s — once we have a captured token, pair it with
    // the user id from localStorage and finish.
    pollInterval = setInterval(async () => {
      if (resolved || polling || !capturedToken) return
      polling = true
      try {
        let userId = ''
        const localUser = await oauthWindow.webContents.executeJavaScript(
          `localStorage.getItem('localuser') || ''`,
        )
        try {
          const parsed = JSON.parse(localUser)
          if (parsed.id) userId = String(parsed.id)
          else {
            const m = localUser.match(/"id":(\d+)/)
            if (m) userId = m[1]
          }
        } catch { /* ignore */ }
        if (!resolved && /^[0-9]{1,20}$/.test(userId)) finish(JSON.stringify({ token: capturedToken, userId }))
      } catch { /* Navigation can interrupt a read. The handoff timer bounds retries. */ }
      finally { polling = false }
    }, 2000)

    oauthWindow.on('closed', () => finish(null))
    void oauthWindow.loadURL(url).catch(error => {
      if (error?.code !== 'ERR_ABORTED' && error?.errno !== -3) {
        finish(JSON.stringify({ error: 'load-failed', code: Number.isInteger(error?.errno) ? error.errno : undefined }))
      }
    })
  })
})

ipcMain.handle('store:get', (_e, key: string) => store.get(key))
ipcMain.handle('store:set', (_e, key: string, value: unknown) => {
  store.set(key, value)
  return true
})
ipcMain.handle('store:delete', (_e, key: string) => {
  store.delete(key)
  return true
})
ipcMain.handle('get-download-path', () => app.getPath('music'))

ipcMain.handle('dialog:pick-folder', async () => {
  const result = await dialog.showOpenDialog(mainWindow!, {
    properties: ['openDirectory', 'createDirectory'],
    title: localText('Select download folder', '选择下载文件夹'),
    defaultPath: app.getPath('music'),
  })
  return result.canceled ? null : result.filePaths[0]
})

ipcMain.handle('dialog:pick-apple-runtime', async (event) => {
  requireMainSender(event)
  const result = await dialog.showOpenDialog(mainWindow!, {
    properties: ['openFile'],
    title: localText('Select Apple Music runtime bundle', '选择 Apple Music 运行环境包'),
    filters: [{ name: localText('Runtime archive', '运行环境压缩包'), extensions: ['tar', 'gz', 'tgz'] }],
  })
  return result.canceled ? null : result.filePaths[0]
})
ipcMain.handle('dialog:pick-apple-package', async (event) => {
  requireMainSender(event)
  const result = await dialog.showOpenDialog(mainWindow!, {
    properties: ['openFile'],
    title: localText('Select Apple Music Android package', '选择 Apple Music Android 安装包'),
    filters: [{ name: 'Apple Music', extensions: ['apk', 'apkm'] }],
  })
  return result.canceled ? null : result.filePaths[0]
})

// Match the reviewed channels in runtime_catalog.py. Only the version can
// vary; the renderer never chooses a host, path, query, or cache destination.
function runtimeComponent(event: Electron.IpcMainInvokeEvent, kind: unknown, requested?: unknown) {
  requireMainSender(event)
  if (kind !== 'debian' && kind !== 'wsl' && kind !== 'ubuntu') throw new Error('unknown_component')
  const supported = kind === 'debian' ? process.platform === 'darwin' && process.arch === 'arm64'
    : process.platform === 'win32' && process.arch === 'x64'
  if (!supported) throw new Error('unsupported_platform')
  const fallback = { wsl: '3.0.5.0', ubuntu: '24.04.5', debian: '20261103-2651' }
  const version = requested === undefined ? fallback[kind] : requested
  if (!componentVersion(kind, version)) throw new Error('invalid_component_version')
  if (kind === 'wsl') return { name: 'Microsoft WSL', extension: 'msi',
    url: 'https://github.com/microsoft/WSL/releases/download/' + version.slice(0, -2) + '/wsl.' + version + '.x64.msi' }
  if (kind === 'ubuntu') return { name: 'Ubuntu', extension: 'wsl',
    url: 'https://releases.ubuntu.com/' + version + '/ubuntu-' + version + '-wsl-amd64.wsl' }
  return { name: 'Debian ARM64', extension: 'qcow2',
    url: 'https://cloud.debian.org/images/cloud/trixie/' + version + '/debian-13-genericcloud-arm64-' + version + '.qcow2' }
}
ipcMain.handle('windows-component:open', async (event, kind: unknown, version?: unknown) => {
  await shell.openExternal(runtimeComponent(event, kind, version).url)
})
ipcMain.handle('windows-component:pick', async (event, kind: unknown) => {
  const { name, extension } = runtimeComponent(event, kind)
  const result = await dialog.showOpenDialog(mainWindow!, {
    properties: ['openFile'], filters: [{ name, extensions: [extension] }],
  })
  return result.canceled ? null : result.filePaths[0]
})

ipcMain.handle('apple-installer:open-browser', async event => {
  requireMainSender(event)
  if (installerBrowserOpening) return installerBrowserOpening
  installerBrowserOpening = (async () => {
    if (quitting) return { code: 'cancelled' }
    try {
      // Fixed HTTPS destination only; never accept a renderer-provided URL (#118).
      await shell.openExternal(INSTALLER_PAGE)
      return { code: 'installer_browser_opened' }
    } catch (error) {
      const diagnostic = rememberInstallerFailure({ ...installerDiagnostic('external', error), code: 'installer_browser_failed' })
      return { code: diagnostic.code, diagnostic }
    }
  })()
  try { return await installerBrowserOpening }
  finally { installerBrowserOpening = null }
})
ipcMain.handle('apple-runtime:restart-system', async event => {
  requireMainSender(event)
  if (process.platform !== 'win32') return { code: 'unsupported_platform' }
  try {
    const response = await fetch(`${backendUrl}/apple/runtime/status`, {
      headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(15000),
    })
    if (!response.ok || (await response.json()).state !== 'needs_reboot') return { code: 'restart_not_required' }
    const answer = await dialog.showMessageBox(mainWindow!, {
      type: 'question', title: localText('Qrip — Windows restart', 'Qrip — 重启 Windows'),
      message: localText('Restart Windows now? Save your work first. Open Qrip after the restart to continue preparation.', '现在重启 Windows 吗？请先保存工作。重启后打开 Qrip，将继续准备。'),
      buttons: [localText('Later', '稍后'), localText('Restart now', '现在重启')], defaultId: 0, cancelId: 0,
    })
    if (answer.response !== 1) return { code: 'cancelled' }
    execFileSync(path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'shutdown.exe'), ['/r', '/t', '0'], { windowsHide: true })
    return { code: 'restart_requested' }
  } catch { return { code: 'windows_restart_failed' } }
})

// Keep a bounded record independently of Python, so a hung backend can
// still be diagnosed from the existing export button after a restart.
let pollStore: Store | undefined
let pollHistory: Record<string, unknown>[] | undefined
function loadPollHistory() {
  if (pollHistory) return pollHistory
  try {
    pollStore = new Store({ name: 'backend-status' })
    pollHistory = backendStatus(pollStore.get('polls'))?.polls ?? []
  } catch { pollHistory = [] }
  return pollHistory
}

ipcMain.handle('backend:poll-diagnostic', (event, input: unknown) => {
  requireMainSender(event)
  const row = sanitizePoll(input)
  if (!row) return
  const rows = loadPollHistory()
  rows.push(row)
  if (rows.length > 32) rows.shift()
  try { pollStore?.set('polls', rows) } catch { /* Keep in memory on write failure. */ }
})

async function saveReport(data: unknown, filename: string) {
  const result = await dialog.showSaveDialog(mainWindow!, {
    title: localText('Save diagnostic report', '保存诊断报告'),
    defaultPath: path.join(app.getPath('downloads'), filename),
    filters: [{ name: 'JSON', extensions: ['json'] }],
  })
  if (result.canceled || !result.filePath) return { saved: false, code: 'cancelled' }
  fs.writeFileSync(result.filePath, JSON.stringify(data, null, 2) + '\n', { mode: 0o600 })
  return { saved: true, code: 'diagnostics_saved' }
}

// Keep reports usable when one service is absent. The renderer never
// supplies a URL or a payload for the application-wide report (#172).
async function readDiagnostics(route: '/auth/qobuz/diagnostics' | '/apple/session-diagnostics' | '/apple/runtime/diagnostics') {
  try {
    const response = await fetch(`${backendUrl}${route}`, {
      headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(6000),
    })
    if (!response.ok) return
    const body = await response.json()
    if (body && typeof body === 'object' && !Array.isArray(body)) return body
  } catch { /* Local history and the other services remain available. */ }
}

ipcMain.handle('diagnostics:export', async (event, request?: { source?: unknown; diagnostic?: unknown }) => {
  requireMainSender(event)
  try {
    if (request?.source === 'qobuz') {
      const report = qobuzReport(await readDiagnostics('/auth/qobuz/diagnostics'), request.diagnostic)
      if (!report) return { saved: false, code: 'diagnostics_unavailable' }
      return await saveReport({ schema_version: 1, app_version: app.getVersion(), platform: process.platform,
        architecture: process.arch, ...report }, 'Qrip-Qobuz-diagnostics.json')
    }
    const globalReport = request?.source === 'app'
    if (request !== undefined && !globalReport && request?.source !== 'apple_music') {
      return { saved: false, code: 'diagnostics_unavailable' }
    }
    const [session, runtime, qobuz] = await Promise.all([
      readDiagnostics('/apple/session-diagnostics'),
      readDiagnostics('/apple/runtime/diagnostics'),
      globalReport ? readDiagnostics('/auth/qobuz/diagnostics') : undefined,
    ])
    const qobuzData = globalReport ? qobuzReport(qobuz, undefined) : undefined
    // A targeted export keeps the failure the user expanded, even after a retry.
    const visible = globalReport ? undefined : sanitizeSessionDiagnostic(request?.diagnostic)
    const sessionDiagnostic = visible?.outcome === 'failed' ? visible : sanitizeSessionDiagnostic(session?.apple_session)
    const loginCheck = sanitizeLoginCheck(session?.apple_login_check)
    const sessionLifecycle = sanitizeSessionLifecycle(session?.apple_session_lifecycle)
    const workerDiagnostic = sanitizeWorkerDiagnostics(session?.apple_worker)
    const status = backendStatus(loadPollHistory(), session?.backend_timing)
    if (!globalReport && !runtime && !status && !installerDiagnostics.length && !sessionDiagnostic && !loginCheck && !sessionLifecycle && !workerDiagnostic) {
      return { saved: false, code: 'diagnostics_unavailable' }
    }
    const raw = runtime ?? {}
    const textField = (value: unknown) => typeof value === 'string' && /^[A-Za-z0-9_.-]{1,80}$/.test(value) ? value : undefined
    // Export fixed structural fields only. Never copy raw logs, paths,
    // account IDs, request/response bodies or arbitrary exception messages.
    const data = {
      schema_version: 1, app_version: app.getVersion(), platform: process.platform,
      architecture: process.arch, system: textField(raw.system),
      ...(globalReport && {
        source: 'app',
        available: { qobuz: !!qobuz, apple_session: !!session, runtime: !!runtime },
        qobuz_session: qobuzData?.qobuz_session,
        qobuz_session_lifecycle: qobuzData?.qobuz_session_lifecycle,
      }),
      python_version: textField(raw.python_version),
      runtime: { state: textField(raw.runtime?.state), code: textField(raw.runtime?.code),
        environment_action: environmentAction(raw.runtime?.environment_action),
        download: sanitizeRuntimeDownload(raw.runtime?.download, process.platform) },
      windows_setup: sanitizeWindowsDiagnostics(raw.windows_setup),
      macos_setup: sanitizeMacosDiagnostics(raw.macos_setup),
      apple_session: sessionDiagnostic,
      apple_login_check: loginCheck,
      apple_session_lifecycle: sessionLifecycle,
      apple_worker: workerDiagnostic,
      backend_status: status,
      managed_launcher_configured: raw.managed_launcher_configured === true,
      imported_runtime_present: raw.imported_runtime_present === true,
      installer_acquisition: installerDiagnostics.map(sanitizeInstallerDiagnostic),
      apple_package: raw.apple_package ? {
        profile: textField(raw.apple_package.profile), architecture: textField(raw.apple_package.architecture),
        build: raw.apple_package.build === 1109 ? 1109 : undefined,
        libraries: raw.apple_package.libraries === 18 ? 18 : undefined,
      } : null,
    }
    return await saveReport(data, 'Qrip-diagnostics.json')
  } catch { return { saved: false, code: 'diagnostics_unavailable' } }
})

ipcMain.handle('open-external', async (_e, url: string) => {
  // Only allow http/https links — anything else is refused.
  if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return
  await shell.openExternal(url)
})

ipcMain.handle('app-version', () => app.getVersion())

app.on('second-instance', () => {
  if (!mainWindow) return
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
})

if (!hasInstanceLock) {
  app.quit()
} else {
  void app.whenReady().then(() => {
    if (updateNonce && /^[a-f0-9]{32}$/.test(updateNonce)) {
      setTimeout(() => { if (!startupConfirmed) app.quit() }, 180000)
    }
    startPython()
    createWindow()
  })
}

app.on('window-all-closed', () => app.quit())
app.on('before-quit', () => {
  updater?.stop()
  stopPython()
})
