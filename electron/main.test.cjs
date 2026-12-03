const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

async function desktop({ lock = true, platform = 'darwin', spawnProcess, env = {}, storedLanguage = 'en', diagnosticsPayload = {}, saveCancelled = true, installerModule } = {}) {
  const app = new EventEmitter()
  const children = [], windows = [], timers = [], errors = [], notices = [], treeKills = []
  const handlers = new Map()
  const calls = [], picks = [], fileWrites = [], fetches = [], stored = new Map([['ui-language', storedLanguage]])
  const log = new EventEmitter()
  log.write = () => true
  app.requestSingleInstanceLock = () => lock
  app.getVersion = () => '0.4.5'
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
    isMinimized() { return true }
    restore() { this.restored = true }
    show() {}
    focus() { this.focusCount++ }
  }
  const modules = {
    electron: { app, BrowserWindow: Window, ipcMain: { handle: (name, fn) => handlers.set(name, fn) }, shell: {}, dialog: {
      showErrorBox: (...args) => errors.push(args),
      showOpenDialog: async (_window, options) => { picks.push(options); return { canceled: true, filePaths: [] } },
      showSaveDialog: async () => ({ canceled: saveCancelled, filePath: '/test/diagnostics.json' }),
      showMessageBox: (...args) => { notices.push(args); return Promise.resolve({}) },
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
    './apple-installer.cjs': installerModule || require('../dist-electron/apple-installer.cjs'),
  }
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../dist-electron/main.cjs'), 'utf8'), {
    require: name => name in modules ? modules[name] : require(name),
    exports: {}, __dirname,
    process: { platform, arch: 'arm64', env, resourcesPath: '/test/resources' },
    URL, AbortSignal,
    fetch: async (url, options) => { fetches.push([url, options]); return { ok: true, json: async () => diagnosticsPayload } },
    console: { log() {}, error() {} },
    setTimeout: (fn, delay) => { const timer = { fn, delay }; timers.push(timer); return timer },
    clearTimeout: timer => { timer.cancelled = true },
    setInterval, clearInterval,
  })
  await new Promise(resolve => setImmediate(resolve))
  return { app, children, windows, timers, errors, notices, treeKills, log, handlers, calls, picks, stored, fileWrites, fetches }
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
  assert.equal(d.app.getPath('userData'), '/private/qrip-test-profile')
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
  d.app.quit()
  assert.equal((await pending).code, 'cancelled')
  assert.equal(cancelled, 1)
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
