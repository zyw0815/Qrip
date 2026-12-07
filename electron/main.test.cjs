const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

async function desktop({ lock = true, platform = 'darwin', appName = 'qrip', spawnProcess, env = {}, storedLanguage = 'en', diagnosticsPayload = {}, capabilitiesPayload = { can_acquire_installer: true }, saveCancelled = true, sessionDiagnosticPayload, sessionDiagnosticsFailure = false, installerModule, consoleOutput, messageBoxResponse = { response: 0 }, browserFailure, diagnosticsFailure = false } = {}) {
  const app = new EventEmitter()
  const children = [], windows = [], timers = [], errors = [], notices = [], treeKills = []
  const handlers = new Map()
  const calls = [], picks = [], fileWrites = [], fetches = [], external = [], stored = new Map([['ui-language', storedLanguage]])
  const log = new EventEmitter()
  const hostStdout = new EventEmitter(), hostStderr = new EventEmitter()
  log.write = () => true
  app.requestSingleInstanceLock = () => lock
  app.getVersion = () => '0.4.5'
  app.getName = () => appName
  const paths = new Map()
  app.getPath = key => paths.get(key) || '/test/userData'
  app.setPath = (key, value) => paths.set(key, value)
  app.whenReady = () => Promise.resolve()
  app.quitCount = 0
  app.quit = () => { app.quitCount++; app.emit('before-quit', { preventDefault() {} }) }
  app.isPackaged = platform === 'win32'
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.options = options
      this.statuses = []
      this.contents = new EventEmitter()
      this.contents.send = (...args) => this.statuses.push(args)
      this.contents.session = {
        webRequest: { onBeforeSendHeaders() {} },
        clearStorageData: async () => { this.storageCleared = true },
      }
      this.focusCount = 0
      windows.push(this)
    }
    loadFile() {}
    loadURL() { return Promise.resolve() }
    get webContents() {
      if (this.destroyed) throw Error('Object has been destroyed')
      return this.contents
    }
    isDestroyed() { return !!this.destroyed }
    close() { this.destroyed = true; this.emit('closed') }
    destroy() { this.close() }
    isMinimized() { return true }
    restore() { this.restored = true }
    show() {}
    focus() { this.focusCount++ }
  }
  const modules = {
    electron: { app, BrowserWindow: Window, ipcMain: { handle: (name, fn) => handlers.set(name, fn) }, shell: { openExternal: async url => { external.push(url); if (browserFailure) throw browserFailure } }, dialog: {
      showErrorBox: (...args) => errors.push(args),
      showOpenDialog: async (_window, options) => { picks.push(options); return { canceled: true, filePaths: [] } },
      showSaveDialog: async () => ({ canceled: saveCancelled, filePath: '/test/diagnostics.json' }),
      showMessageBox: (...args) => { notices.push(args); return Promise.resolve(messageBoxResponse) },
    } },
    'child_process': {
      spawn: (...args) => {
        calls.push(args)
        const child = spawnProcess ? spawnProcess(...args) : new EventEmitter()
        if (!spawnProcess) {
          child.stdout = new EventEmitter(); child.stderr = new EventEmitter()
          child.pid = 501 + children.length; child.exitCode = null
          child.kill = () => { child.killed = true }
        }
        children.push(child)
        return child
      },
      execFileSync: (...args) => treeKills.push(args),
    },
    fs: { existsSync: () => false, createWriteStream: () => log, mkdirSync: () => {}, writeFileSync: (...args) => fileWrites.push(args) },
    'electron-store': class Store { get(key) { return stored.get(key) } set(key, value) { stored.set(key, value) } },
    './apple-installer.cjs': { ...require('../dist-electron/apple-installer.cjs'), ...installerModule },
    './windows-diagnostics.cjs': require('../dist-electron/windows-diagnostics.cjs'),
    './apple-session-diagnostics.cjs': require('../dist-electron/apple-session-diagnostics.cjs'),
  }
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../dist-electron/main.cjs'), 'utf8'), {
    require: name => name in modules ? modules[name] : require(name),
    exports: {}, __dirname,
    process: { platform, arch: 'arm64', env, resourcesPath: '/test/resources', stdout: hostStdout, stderr: hostStderr },
    URL, AbortSignal,
    fetch: async (url, options) => { fetches.push([url, options]); if (String(url).endsWith('/apple/session-diagnostics')) return { ok: !sessionDiagnosticsFailure, json: async () => ({ apple_session: sessionDiagnosticPayload }) }; if (diagnosticsFailure && String(url).endsWith('/diagnostics')) throw Error('private backend detail'); return { ok: true, json: async () => String(url).endsWith('/capabilities') ? capabilitiesPayload : diagnosticsPayload } },
    console: consoleOutput || { log() {}, error() {} },
    setTimeout: (fn, delay) => { const timer = { fn, delay }; timers.push(timer); return timer },
    clearTimeout: timer => { timer.cancelled = true },
    setInterval, clearInterval,
  })
  await new Promise(resolve => setImmediate(resolve))
  return { app, children, windows, timers, errors, notices, treeKills, log, handlers, calls, picks, stored, fileWrites, fetches, external, hostStdout, hostStderr }
}

test('a second application instance does not spawn a competing backend', async () => {
  const d = await desktop({ lock: false })
  assert.equal(d.children.length, 0)
  assert.equal(d.windows.length, 0)
  assert.equal(d.app.quitCount, 1)
})

test('opening again focuses the existing window without another backend', async () => {
  const d = await desktop()
  d.app.emit('second-instance')
  assert.equal(d.children.length, 1)
  assert.equal(d.windows[0].focusCount, 1)
  assert.equal(d.windows[0].restored, true)
})

test('readiness is detected on stderr and a crash recovers', async () => {
  const d = await desktop()
  d.children[0].stderr.emit('data', Buffer.from('Uvicorn running on http://127.0.0.1:8000'))
  assert.equal(d.windows[0].statuses.at(-2)[1], 'ready')
  d.children[0].emit('close', 1, null)
  assert.equal(d.timers.length, 1)
  d.timers[0].fn()
  assert.equal(d.children.length, 2)
  d.children[1].stderr.emit('data', Buffer.from('Uvicorn running on http://127.0.0.1:8000'))
  assert.equal(d.notices.length, 1)
  d.app.quit()
})

test('persistent crashes stop after two restarts and show a diagnostic', async () => {
  const d = await desktop()
  for (let i = 0; i < 2; i++) {
    d.children[i].emit('close', 1, null)
    d.timers[i].fn()
  }
  d.children[2].emit('close', 1, null)
  assert.equal(d.children.length, 3)
  assert.equal(d.timers.length, 2)
  assert.equal(d.errors.length, 1)
  assert.match(d.errors[0][1], /could not recover/)
})

test('a port conflict explains the collision without repeatedly spawning or killing others', async () => {
  const d = await desktop()
  d.children[0].stderr.emit('data', Buffer.from('[Errno 10048] bind failed'))
  d.children[0].emit('close', 3, null)
  assert.equal(d.timers.length, 0)
  assert.equal(d.treeKills.length, 0)
  assert.match(d.errors[0][1], /8000 is already in use/)
})

test('normal quit cancels recovery and terminates the owned backend', async () => {
  const d = await desktop()
  d.children[0].emit('close', 1, null)
  d.app.quit()
  assert.equal(d.timers[0].cancelled, true)
  d.timers[0].fn()
  assert.equal(d.children.length, 1)
  const active = await desktop()
  active.app.quit()
  assert.equal(active.children[0].killed, true)
})

test('Windows quit terminates only the spawned process tree', async () => {
  const d = await desktop({ platform: 'win32' })
  d.app.quit()
  assert.equal(d.treeKills.length, 1)
  assert.equal(d.treeKills[0][0], 'taskkill')
  assert.deepEqual(Array.from(d.treeKills[0][1]), ['/PID', '501', '/T', '/F'])
})

test('Windows GUI startup survives unavailable console pipes and keeps backend readiness', async () => {
  const unavailable = () => { throw Object.assign(new Error('broken console pipe'), { code: 'EPIPE' }) }
  const d = await desktop({ platform: 'win32', consoleOutput: { log: unavailable, error: unavailable } })
  assert.equal(d.calls[0][2].windowsHide, true)
  assert.doesNotThrow(() => d.hostStdout.emit('error', Object.assign(new Error('closed stdout'), { code: 'EPIPE' })))
  assert.doesNotThrow(() => d.hostStderr.emit('error', Object.assign(new Error('Node warning on closed stderr'), { code: 'EPIPE' })))
  assert.doesNotThrow(() => d.hostStderr.emit('error', Object.assign(new Error('destroyed stderr'), { code: 'ERR_STREAM_DESTROYED' })))
  assert.throws(() => d.hostStderr.emit('error', Object.assign(new Error('unrelated stream failure'), { code: 'EIO' })), /unrelated stream failure/)
  assert.doesNotThrow(() => d.children[0].stdout.emit('data', Buffer.from('backend output')))
  assert.doesNotThrow(() => d.children[0].stderr.emit('data', Buffer.from('Uvicorn running on http://127.0.0.1:8000')))
  assert.ok(d.windows[0].statuses.some(value => value[1] === 'ready'))
  assert.doesNotThrow(() => d.log.emit('error', new Error('log directory unavailable')))
  assert.doesNotThrow(() => d.app.quit())
})

test('macOS retains console diagnostics and its original backend spawn options', async () => {
  const messages = []
  const d = await desktop({ platform: 'darwin', consoleOutput: {
    log: value => messages.push(['out', value]), error: value => messages.push(['err', value]),
  } })
  assert.equal(d.calls[0][2].windowsHide, undefined)
  assert.equal(d.hostStdout.listenerCount('error'), 0)
  assert.equal(d.hostStderr.listenerCount('error'), 0)
  d.children[0].stdout.emit('data', Buffer.from('backend output'))
  d.children[0].stderr.emit('data', Buffer.from('Uvicorn running on http://127.0.0.1:8000'))
  assert.ok(messages.some(([level, value]) => level === 'out' && value.includes('backend output')))
  assert.ok(messages.some(([level, value]) => level === 'err' && value.includes('Uvicorn running')))
  d.app.quit()
})

test('spawn and logging errors do not crash the app or create a retry loop', async () => {
  const d = await desktop()
  d.log.emit('error', new Error('log directory not writable'))
  d.children[0].emit('error', new Error('backend quarantined'))
  d.children[0].emit('close', -2, null)
  assert.equal(d.errors.length, 1)
  assert.equal(d.timers.length, 0)
})

test('closing OAuth does not access a destroyed webContents or crash the main window', async () => {
  const d = await desktop()
  const result = d.handlers.get('open-oauth')(null, 'https://play.qobuz.com/login')
  d.windows[1].close()
  assert.equal(await result, null)
  assert.equal(d.windows[1].storageCleared, true)
  assert.equal(d.app.quitCount, 0)
  d.app.quit()
})

test('OAuth page-load failure resolves an error and cleans its session', async () => {
  const d = await desktop()
  const result = d.handlers.get('open-oauth')(null, 'https://play.qobuz.com/login')
  d.windows[1].contents.emit('did-fail-load', {}, -105, 'NAME_NOT_RESOLVED', '', true)
  assert.equal(JSON.parse(await result).error, 'load-failed')
  assert.equal(d.windows[1].storageCleared, true)
  d.app.quit()
})

// The same compiled process supervisor is also exercised against a real
// Python HTTP child, isolated from the user's application on port 8000.
test('real HTTP backend recovers after being killed, then exits cleanly', async () => {
  const { spawn } = require('node:child_process')
  const http = require('node:http')
  const net = require('node:net')
  const socket = net.createServer()
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
  const port = socket.address().port
  await new Promise(resolve => socket.close(resolve))
  const localPython = '/opt/anaconda3/envs/music/bin/python3'
  const python = process.env.QRIP_TEST_PYTHON || (fs.existsSync(localPython) ? localPython : 'python')
  const d = await desktop({ spawnProcess: () => spawn(python, ['-m', 'http.server', String(port), '--bind', '127.0.0.1']) })
  const reachable = () => new Promise(resolve => {
    const request = http.get(`http://127.0.0.1:${port}/`, response => { response.resume(); resolve(true) })
    request.on('error', () => resolve(false))
    request.setTimeout(500, () => { request.destroy(); resolve(false) })
  })
  async function until(condition) {
    for (let i = 0; i < 100; i++) {
      if (await condition()) return
      await new Promise(resolve => setTimeout(resolve, 50))
    }
    throw new Error('backend lifecycle timed out')
  }
  try {
    await until(reachable)
    d.children[0].kill('SIGKILL')
    await until(() => d.timers.length === 1)
    d.timers[0].fn()
    await until(reachable)
    assert.equal(d.children.length, 2)
    d.app.quit()
    await until(async () => !await reachable())
  } finally {
    for (const child of d.children) if (child.exitCode === null) child.kill('SIGKILL')
  }
})


test('local API secret is per desktop process, sent via env but never argv', async () => {
  const d = await desktop({ env: { QRIP_PORT: '8123', QRIP_PYTHON: '/custom/python' } })
  const c = d.handlers.get('backend:connection')({ sender: d.windows[0].contents })
  assert.equal(c.url, 'http://127.0.0.1:8123')
  assert.match(c.token, /^[a-f0-9]{64}$/)
  assert.equal(d.calls[0][0], '/custom/python')
  assert.equal(d.calls[0][2].env.QRIP_API_TOKEN, c.token)
  assert.equal(d.calls[0][2].env.QRIP_PORT, '8123')
  assert.equal(JSON.stringify(d.calls[0].slice(0, 2)).includes(c.token), false)
  assert.throws(() => d.handlers.get('backend:connection')({ sender: d.windows[1] }), /Untrusted/)
  assert.throws(() => d.handlers.get('backend:connection')({ sender: d.windows[0].contents, senderFrame: { url: 'https://evil.invalid/' } }), /Untrusted/)
  const second = await desktop()
  const other = second.handlers.get('backend:connection')({ sender: second.windows[0].contents })
  assert.notEqual(c.token, other.token)
  d.app.quit(); second.app.quit()
})

test('language selection controls native dialogs and persists across launches', async () => {
  const d = await desktop()
  assert.equal(d.handlers.get('ui:language')({ sender: d.windows[0].contents }, 'zh'), true)
  assert.equal(d.stored.get('ui-language'), 'zh')
  assert.equal(d.handlers.get('ui:language')({ sender: d.windows[0].contents }, 'invalid'), false)
  d.children[0].emit('error', new Error('missing'))
  assert.equal(d.errors[0][0], 'Qrip — 后端启动失败')
  assert.equal(d.errors[0][1].includes('The local backend'), false)
  d.app.quit()
})

test('runtime file dialogs are limited to the application renderer', async () => {
  const d = await desktop({ storedLanguage: 'zh' })
  await assert.rejects(d.handlers.get('dialog:pick-apple-runtime')({ sender: {} }), /Untrusted/)
  assert.equal(await d.handlers.get('dialog:pick-apple-runtime')({ sender: d.windows[0].contents }), null)
  assert.equal(d.picks[0].title, '选择 Apple Music 运行环境包')
  d.app.quit()
})

test('the main window refuses external navigation', async () => {
  const d = await desktop({ env: { VITE_DEV_SERVER_URL: 'http://localhost:5173' } })
  let blocked = 0
  d.windows[0].contents.emit('will-navigate', { preventDefault: () => blocked++ }, 'https://evil.invalid/')
  d.windows[0].contents.emit('will-navigate', { preventDefault: () => blocked++ }, 'http://localhost:5173/')
  assert.equal(blocked, 1)
  d.app.quit()
})


test('an explicitly isolated profile is configured before app storage and launch', async () => {
  const d = await desktop({ env: { QRIP_ELECTRON_USER_DATA: '/private/qrip-test-profile' } })
  assert.equal(d.app.getPath('userData'), path.resolve('/private/qrip-test-profile'))
  d.app.quit()
})


test('diagnostic export drops raw messages, account details, paths and secrets', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsPayload: {
    system: 'Darwin', python_version: '3.11.15',
    runtime: { state: 'ready', code: 'runtime_ready', error: 'private-secret' },
    account: 'private@example.invalid', path: '/private/secret', token: 'private-secret',
    apple_package: { profile: 'apple-music-1109-arm64-v8a', architecture: 'arm64-v8a', build: 1109, libraries: 18 },
    raw_logs: 'private-secret',
  } })
  const result = await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  assert.equal(result.saved, true)
  assert.equal(d.fileWrites.length, 1)
  const exported = d.fileWrites[0][1]
  assert.equal(exported.includes('private-secret'), false)
  assert.equal(exported.includes('private@example.invalid'), false)
  assert.equal(exported.includes('/private/secret'), false)
  assert.equal(JSON.parse(exported).runtime.state, 'ready')
  const c = d.handlers.get('backend:connection')({ sender: d.windows[0].contents })
  assert.equal(d.fetches[0][1].headers.Authorization, `Bearer ${c.token}`)
  assert.equal(d.fileWrites[0][2].mode, 0o600)
  d.app.quit()
})

test('installer IPC is app-only, uses an unprivileged ephemeral window and deduplicates clicks', async () => {
  let options, settle, focused = 0, cancelled = 0
  const result = new Promise(done => { settle = done })
  const d = await desktop({ storedLanguage: 'zh', installerModule: { acquireInstaller: value => {
    options = value
    return { result, focus: () => focused++, cancel: () => { cancelled++; settle({ code: 'cancelled' }) } }
  } } })
  const trusted = { sender: d.windows[0].contents }
  await assert.rejects(d.handlers.get('apple-installer:acquire')({ sender: {} }), /Untrusted/)
  assert.throws(() => d.handlers.get('apple-installer:cancel')({ sender: {} }), /Untrusted/)
  const first = d.handlers.get('apple-installer:acquire')(trusted)
  const second = d.handlers.get('apple-installer:acquire')(trusted)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(d.windows.length, 2)
  assert.equal(focused, 1)
  const preferences = d.windows[1].options.webPreferences
  assert.equal(preferences.preload, undefined)
  assert.equal(preferences.nodeIntegration, false)
  assert.equal(preferences.contextIsolation, true)
  assert.equal(preferences.sandbox, true)
  assert.equal(preferences.webSecurity, true)
  assert.match(preferences.partition, /^apple-installer-/)
  assert.equal(preferences.partition.startsWith('persist:'), false)
  assert.match(d.windows[1].options.title, /获取/)
  options.status({ state: 'downloading', received: 50, total: 100 })
  assert.equal(d.windows[0].statuses.at(-1)[0], 'apple-installer:status')
  assert.equal(await options.importPackage('/test/installer.apkm'), false)
  const connection = d.handlers.get('backend:connection')(trusted)
  assert.equal(d.fetches.at(-1)[0], connection.url + '/apple/runtime/import-package')
  assert.equal(d.fetches.at(-1)[1].headers.Authorization, `Bearer ${connection.token}`)
  assert.equal(d.fetches.at(-1)[1].body, '{"path":"/test/installer.apkm"}')
  d.handlers.get('apple-installer:cancel')(trusted)
  assert.equal((await first).code, 'cancelled')
  assert.equal((await second).code, 'cancelled')
  assert.equal(cancelled, 1)
  d.app.quit()
})

test('application quit cancels only its active installer acquisition', async () => {
  let cancelled = 0, settle
  const result = new Promise(done => { settle = done })
  const d = await desktop({ installerModule: { acquireInstaller: () => ({
    result, focus() {}, cancel() { cancelled++; settle({ code: 'cancelled' }) },
  }) } })
  const pending = d.handlers.get('apple-installer:acquire')({ sender: d.windows[0].contents })
  await new Promise(resolve => setImmediate(resolve))
  d.app.quit()
  assert.equal((await pending).code, 'cancelled')
  assert.equal(cancelled, 1)
})

test('installer backend capability rejection opens no remote window', async () => {
  const d = await desktop({ capabilitiesPayload: { can_acquire_installer: false } })
  const result = await d.handlers.get('apple-installer:acquire')({ sender: d.windows[0].contents })
  assert.equal(result.code, 'runtime_prerequisites_required')
  assert.equal(d.windows.length, 1)
  d.app.quit()
})

test('Windows experiment defaults stay isolated when Explorer drops installer environment', async () => {
  const d = await desktop({ platform: 'win32', appName: 'qrip-windows-experiment' })
  const env = d.calls[0][2].env
  assert.match(env.QRIP_DATA_DIR, /Qrip Windows Experiment[\\/]backend-profile$/)
  assert.equal(env.QRIP_PORT, '18071')
  assert.equal(env.QRIP_WRAPPER_URL, 'http://127.0.0.1:18081')
  assert.equal(env.QRIP_DEV, '0')
  d.app.quit()
  const mac = await desktop({ platform: 'darwin', appName: 'qrip-windows-experiment' })
  assert.equal(mac.calls[0][2].env.QRIP_DATA_DIR, undefined)
  assert.equal(mac.calls[0][2].env.QRIP_WRAPPER_URL, undefined)
  assert.equal(mac.calls[0][2].env.QRIP_PORT, '8000')
  mac.app.quit()
})

test('a pending capability check cannot open an installer window after quit', async () => {
  const d = await desktop()
  const pending = d.handlers.get('apple-installer:acquire')({ sender: d.windows[0].contents })
  d.app.quit()
  assert.equal((await pending).code, 'cancelled')
  assert.equal(d.windows.length, 1)
})

test('Windows restart requires the backend reboot state and explicit local confirmation', async () => {
  const d = await desktop({ platform: 'win32', diagnosticsPayload: { state: 'needs_reboot' } })
  const result = await d.handlers.get('apple-runtime:restart-system')({ sender: d.windows[0].contents })
  assert.equal(result.code, 'cancelled')
  const options = d.notices.at(-1)[1]
  assert.equal(options.defaultId, 0)
  assert.equal(options.cancelId, 0)
  assert.ok(!d.treeKills.some(args => String(args[0]).endsWith('shutdown.exe')))
  d.app.quit()
  const healthy = await desktop({ platform: 'win32', diagnosticsPayload: { state: 'ready' }, messageBoxResponse: { response: 1 } })
  assert.equal((await healthy.handlers.get('apple-runtime:restart-system')({ sender: healthy.windows[0].contents })).code, 'restart_not_required')
  assert.equal(healthy.notices.length, 0)
  assert.ok(!healthy.treeKills.some(args => String(args[0]).endsWith('shutdown.exe')))
  healthy.app.quit()
})

test('installer preload listener can be removed without cancelling the operation', async () => {
  const renderer = new EventEmitter(), calls = []
  renderer.invoke = (...args) => { calls.push(args); return Promise.resolve({ code: 'cancelled' }) }
  let api
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../dist-electron/preload.cjs'), 'utf8'), {
    require: name => { assert.equal(name, 'electron'); return { contextBridge: { exposeInMainWorld: (_name, value) => { api = value } }, ipcRenderer: renderer } },
    exports: {},
  })
  let value
  const stop = api.onAppleInstallerStatus(data => { value = data })
  renderer.emit('apple-installer:status', {}, { state: 'browsing' })
  assert.equal(value.state, 'browsing')
  stop()
  assert.equal(renderer.listenerCount('apple-installer:status'), 0)
  assert.equal(calls.length, 0)
  await api.acquireAppleInstaller()
  await api.cancelAppleInstaller()
  assert.deepEqual(calls.map(c => c[0]), ['apple-installer:acquire', 'apple-installer:cancel'])
})

test('installer retry and system-browser fallback are app-only and fixed-destination', async () => {
  const { INSTALLER_PAGE } = require('../dist-electron/apple-installer.cjs')
  let settle, retries = 0, cancellations = 0
  const result = new Promise(done => { settle = done })
  const d = await desktop({ installerModule: { acquireInstaller: () => ({ result, focus() {},
    retry() { retries++; return true }, cancel() { cancellations++; settle({ code: 'cancelled' }) },
  }) } })
  const trusted = { sender: d.windows[0].contents }
  assert.throws(() => d.handlers.get('apple-installer:retry')({ sender: {} }), /Untrusted/)
  await assert.rejects(d.handlers.get('apple-installer:open-browser')({ sender: {} }), /Untrusted/)
  const pending = d.handlers.get('apple-installer:acquire')(trusted)
  await new Promise(done => setImmediate(done))
  assert.equal(d.handlers.get('apple-installer:retry')(trusted).retried, true)
  assert.equal(retries, 1)
  const opened = await d.handlers.get('apple-installer:open-browser')(trusted, 'file:///private/secret')
  assert.equal(opened.code, 'installer_browser_opened')
  assert.equal((await pending).code, 'cancelled')
  assert.equal(cancellations, 1)
  assert.deepEqual(d.external, [INSTALLER_PAGE])
  assert.equal(d.treeKills.length, 0, 'fallback never elevates or restarts the system')
  d.app.quit()
})

test('temporary-directory access failures are classified and exported without paths', async () => {
  const d = await desktop({ saveCancelled: false, installerModule: { acquireInstaller() {
    throw Object.assign(Error('/private/path secret-token'), { code: 'EACCES', path: '/private/path' })
  } } })
  const trusted = { sender: d.windows[0].contents }
  const failure = await d.handlers.get('apple-installer:acquire')(trusted)
  assert.equal(failure.code, 'installer_access_denied')
  assert.equal(failure.diagnostic.stage, 'temp')
  assert.equal(failure.diagnostic.system_error, 'EACCES')
  assert.equal(d.windows[1].destroyed, true)
  await d.handlers.get('diagnostics:export')(trusted)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.installer_acquisition[0].system_error, 'EACCES')
  assert.equal(/private|secret/.test(JSON.stringify(report)), false)
  d.app.quit()
})

test('installer diagnostics are bounded and still export when backend diagnostics fail', async () => {
  let options, settle
  const result = new Promise(done => { settle = done })
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, installerModule: { acquireInstaller(value) {
    options = value
    return { result, focus() {}, retry() { return true }, cancel() { settle({ code: 'cancelled' }) } }
  } } })
  const trusted = { sender: d.windows[0].contents }
  const pending = d.handlers.get('apple-installer:acquire')(trusted)
  await new Promise(done => setImmediate(done))
  for (let attempt = 1; attempt <= 12; attempt++) options.status({ state: 'failed', code: 'installer_dns_failed', retryable: true,
    diagnostic: { stage: 'page', code: 'installer_dns_failed', attempt, error_code: -105, proxy: 'configured',
      url: 'https://secret.invalid/?token=private', path: '/private/file', raw: 'private' } })
  const exported = await d.handlers.get('diagnostics:export')(trusted)
  assert.equal(exported.saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.installer_acquisition.length, 10)
  assert.equal(report.installer_acquisition[0].attempt, 3)
  assert.equal(report.installer_acquisition[9].error_code, -105)
  assert.equal(/private|secret|token/.test(JSON.stringify(report)), false)
  const sent = d.windows[0].statuses.at(-1)[1]
  assert.equal(JSON.stringify(sent.diagnostic).includes('secret'), false)
  d.app.quit(); await pending
})

test('system-browser launch failure returns a safe diagnostic instead of the OS message', async () => {
  const d = await desktop({ browserFailure: Object.assign(Error('secret local path'), { code: 'EPERM' }) })
  const result = await d.handlers.get('apple-installer:open-browser')({ sender: d.windows[0].contents })
  assert.equal(result.code, 'installer_browser_failed')
  assert.equal(result.diagnostic.stage, 'external')
  assert.equal(result.diagnostic.system_error, 'EPERM')
  assert.equal(JSON.stringify(result).includes('secret'), false)
  d.app.quit()
})


test('Windows diagnostic export keeps setup return codes but drops private helper and command fields', async () => {
  const secret = 'private-user-path-account-nonce'
  const d = await desktop({ platform: 'win32', saveCancelled: false, diagnosticsPayload: {
    runtime: { state: 'failed', code: 'windows_prerequisites_failed' }, windows_setup: {
      checks: { architecture: 'AMD64', build: 26300, feature: 1, service: 'Stopped', wsl_ready: false,
        wsl_version_check: 'not_run', boot: secret, raw_output: secret },
      repair: { result_state: 'available', stage: 'msi', success: false, msi_exit: 1603,
        feature_exit: 0, reboot_required: true, nonce: secret, path: secret },
      distribution: { record_phase: 'imported', registration: 'matched', owner: secret, path: secret,
        command: { stage: 'verify_owner', state: 'completed', exit_code: 0, stdout: secret },
        failures: [{ stage: 'initialize_owner', state: 'failed', exit_code: 1, error_id: 'ERROR_ACCESS_DENIED', stderr: secret }] },
    },
  } })
  const response = await d.handlers.get('diagnostics:export')({ sender: d.windows[0].webContents })
  assert.equal(response.saved, true)
  const report = JSON.parse(d.fileWrites.at(-1)[1])
  assert.equal(report.runtime.code, 'windows_prerequisites_failed')
  assert.equal(report.windows_setup.checks.service, 'Stopped')
  assert.equal(report.windows_setup.repair.msi_exit, 1603)
  assert.equal(report.windows_setup.repair.reboot_required, true)
  assert.deepEqual(report.windows_setup.distribution.failures, [
    { stage: 'initialize_owner', state: 'failed', exit_code: 1, error_id: 'ERROR_ACCESS_DENIED' },
  ])
  assert.equal(report.windows_setup.distribution.record_phase, 'imported')
  assert.doesNotMatch(JSON.stringify(report), /private-user|nonce|raw_output|"boot"/)
  d.app.quit()
})

test('WSL creation diagnostics reject arbitrary values and bound persisted failures', () => {
  const { sanitizeWindowsDiagnostics } = require('../dist-electron/windows-diagnostics.cjs')
  const value = sanitizeWindowsDiagnostics({ distribution: { record_phase: 'private-account', registration: {},
    command: { stage: 'private-path', state: 'private', exit_code: true, error_id: 'SECRET', winerror: Infinity },
    failures: Array.from({ length: 20 }, () => ({ stage: 'import_distro', state: 'timeout', raw: 'secret' })) } })
  assert.deepEqual(value.distribution.command, {})
  assert.equal(value.distribution.failures.length, 4)
  assert.doesNotMatch(JSON.stringify(value), /secret|private|raw/)
})


test('Windows setup sanitizer rejects unbounded values, arbitrary strings and absent Mac data', () => {
  const { sanitizeWindowsDiagnostics } = require('../dist-electron/windows-diagnostics.cjs')
  assert.equal(sanitizeWindowsDiagnostics(undefined), undefined)
  assert.deepEqual(sanitizeWindowsDiagnostics({ checks: { build: true, feature: 99, service: 'private path',
    architecture: {}, wsl_version: 'private account', wsl_version_exit: Infinity },
    repair: { stage: 'private command', msi_exit: '1603', success: 1, nonce: 'secret' } }), { checks: {}, repair: {} })
})


test('sign-in diagnostics survive runtime export failure and are re-sanitized by the main process', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, sessionDiagnosticPayload: {
    operation: 'login', stage: 'native_auth', outcome: 'failed', code: 'session_login_failed', http_status: 502,
    native_code: 'authentication_failed', account: 'private-secret', password: 'private-secret',
    native: { stage: 'callback_rejected', callback_failure: 'unhandled_dialog', apple_error_code: -42,
      credential_callbacks: 2, message: 'private-secret', path: 'private-secret' },
    exceptions: [{ type: 'private-secret', http_status: 403, raw: 'private-secret' }],
  } })
  const trusted = { sender: d.windows[0].contents }
  const response = await d.handlers.get('diagnostics:export')(trusted)
  assert.equal(response.saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_session.http_status, 502)
  assert.equal(report.apple_session.native.apple_error_code, -42)
  assert.equal(report.apple_session.exceptions[0].type, 'UnknownError')
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  const token = d.handlers.get('backend:connection')(trusted).token
  assert.ok(d.fetches.every(([, options]) => options.headers.Authorization === `Bearer ${token}`))
  d.app.quit()
})

test('old services remain exportable and session schema copies stay aligned across boundaries', async () => {
  const d = await desktop({ saveCancelled: false, sessionDiagnosticsFailure: true, diagnosticsPayload: { runtime: { state: 'ready', code: 'runtime_ready' } } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_session, undefined)
  assert.equal(report.runtime.state, 'ready')
  assert.equal(fs.readFileSync(path.join(__dirname, 'apple-session-diagnostics.cts'), 'utf8'), fs.readFileSync(path.join(__dirname, '../src/appleSessionDiagnostics.ts'), 'utf8'))
  const { sanitizeSessionDiagnostic: sanitize } = require('../dist-electron/apple-session-diagnostics.cjs')
  assert.equal(sanitize({ operation: 'private', code: 'private' }), undefined)
  assert.deepEqual(sanitize({ operation: 'login', code: 'session_timeout', stage: {}, http_status: true,
    native_code: 'private', native: { apple_error_code: 1e50, response_type: '4', hsa2_requested: 'true' } }), { schema_version: 1, operation: 'login', code: 'session_timeout' })
  d.app.quit()
})


test('WSL activation diagnostics retain fixed service errors without distro names or command output', () => {
  const { sanitizeWindowsDiagnostics } = require('../dist-electron/windows-diagnostics.cjs')
  const value = sanitizeWindowsDiagnostics({ checks: { service: 'Stopped', service_start_type: 'Disabled',
    wsl_control_check: 'failed', wsl_control_exit: -1, wsl_control_error: 'ERROR_SERVICE_DISABLED',
    wsl_control_winerror: 5, output: 'Private Distro', path: 'private-account-path' }, repair: {} })
  assert.equal(value.checks.wsl_control_error, 'ERROR_SERVICE_DISABLED')
  assert.equal(value.checks.wsl_control_exit, -1)
  assert.equal(value.checks.wsl_control_winerror, 5)
  assert.equal(value.checks.service_start_type, 'Disabled')
  assert.doesNotMatch(JSON.stringify(value), /Private|private/)
  const bad = sanitizeWindowsDiagnostics({ checks: { wsl_control_error: 'Private_Distro',
    wsl_control_exit: Infinity, wsl_control_winerror: true, wsl_control_check: 'private' } })
  assert.deepEqual(bad.checks, {})
})
