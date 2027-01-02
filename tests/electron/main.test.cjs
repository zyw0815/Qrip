const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

async function desktop({ lock = true, platform = 'darwin', arch = platform === 'win32' ? 'x64' : 'arm64', appName = 'qrip', spawnProcess, env = {}, storedLanguage = 'en', diagnosticsPayload = {}, capabilitiesPayload = { can_acquire_installer: true }, saveCancelled = true, sessionDiagnosticPayload, sessionLifecyclePayload, workerDiagnosticPayload, loginCheck, backendTiming, sessionDiagnosticsFailure = false, installerModule, consoleOutput, messageBoxResponse = { response: 0 }, browserFailure, diagnosticsFailure = false, clipboardText = '', clipboardFailure = false } = {}) {
  const app = new EventEmitter()
  const children = [], windows = [], timers = [], errors = [], notices = [], treeKills = []
  const handlers = new Map()
  const calls = [], picks = [], fileWrites = [], fetches = [], external = [], clipboardReads = [], stored = new Map([['ui-language', storedLanguage]])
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
    electron: { app, BrowserWindow: Window, ipcMain: { handle: (name, fn) => handlers.set(name, fn) }, clipboard: { readText: () => { clipboardReads.push(true); if (clipboardFailure) throw Error('private clipboard content'); return clipboardText } }, shell: { openExternal: async url => { external.push(url); if (browserFailure) throw browserFailure } }, dialog: {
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
    './apple-installer.cjs': { ...require('../../dist-electron/apple-installer.cjs'), ...installerModule },
    './updates.cjs': require('../../dist-electron/updates.cjs'),
    './runtime-download.cjs': require('../../dist-electron/runtime-download.cjs'),
    './windows-diagnostics.cjs': require('../../dist-electron/windows-diagnostics.cjs'),
    './macos-diagnostics.cjs': require('../../dist-electron/macos-diagnostics.cjs'),
    './qobuz-session-diagnostics.cjs': require('../../dist-electron/qobuz-session-diagnostics.cjs'),
    './apple-session-diagnostics.cjs': require('../../dist-electron/apple-session-diagnostics.cjs'),
    './backend-status.cjs': require('../../dist-electron/backend-status.cjs'),
    './apple-worker-diagnostics.cjs': require('../../dist-electron/apple-worker-diagnostics.cjs'),
  }
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../dist-electron/main.cjs'), 'utf8'), {
    require: name => name in modules ? modules[name] : require(name),
    exports: {}, __dirname: path.resolve(__dirname, '../../dist-electron'),
    process: { platform, arch, env, resourcesPath: '/test/resources', stdout: hostStdout, stderr: hostStderr },
    URL, AbortSignal,
    fetch: async (url, options) => {
      fetches.push([url, options])
      if (url.endsWith('/apple/session-diagnostics')) return { ok: !sessionDiagnosticsFailure, json: async () => ({
        apple_session: sessionDiagnosticPayload, apple_login_check: loginCheck, apple_session_lifecycle: sessionLifecyclePayload,
        apple_worker: workerDiagnosticPayload, backend_timing: backendTiming,
      }) }
      if (diagnosticsFailure && url.endsWith('/diagnostics') &&
          (diagnosticsFailure === true || url.endsWith(diagnosticsFailure))) throw Error('private backend detail')
      return { ok: true, json: async () => url.endsWith('/capabilities') ? capabilitiesPayload : diagnosticsPayload }
    },
    console: consoleOutput || { log() {}, error() {} },
    setTimeout: (fn, delay) => { const timer = { fn, delay }; timers.push(timer); return timer },
    clearTimeout: timer => { timer.cancelled = true },
    setInterval, clearInterval,
  })
  await new Promise(resolve => setImmediate(resolve))
  return { app, children, windows, timers, errors, notices, treeKills, log, handlers, calls, picks, stored, fileWrites, fetches, external, clipboardReads, hostStdout, hostStderr }
}

test('clipboard reads are on-demand and restricted to the trusted main window on both platforms', async () => {
  for (const platform of ['darwin', 'win32']) {
    const d = await desktop({ platform, clipboardText: 'https://music.apple.com/cn/album/1541731711' })
    assert.equal(d.clipboardReads.length, 0)
    const read = d.handlers.get('clipboard:read-text')
    assert.throws(() => read({ sender: {} }), /Untrusted/)
    assert.throws(() => read({ sender: d.windows[0].contents, senderFrame: { url: 'https://evil.invalid' } }), /Untrusted/)
    assert.equal(d.clipboardReads.length, 0)
    assert.equal(read({ sender: d.windows[0].contents }), 'https://music.apple.com/cn/album/1541731711')
    assert.equal(d.clipboardReads.length, 1)
    d.app.quit()
  }
})

test('clipboard IPC bounds text and hides native clipboard errors', async () => {
  for (const options of [{ clipboardText: 'private'.repeat(1000) }, { clipboardFailure: true }]) {
    const d = await desktop(options)
    assert.throws(() => d.handlers.get('clipboard:read-text')({ sender: d.windows[0].contents }), error => {
      assert.equal(error.message, 'Clipboard text unavailable')
      assert.ok(!error.message.includes('private'))
      return true
    })
    d.app.quit()
  }
})

test('preload exposes only a no-argument clipboard text read', async () => {
  const calls = [], renderer = new EventEmitter(); let api
  renderer.invoke = (...args) => { calls.push(args); return Promise.resolve('a link') }
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../dist-electron/preload.cjs'), 'utf8'), {
    require: () => ({ contextBridge: { exposeInMainWorld: (_name, value) => { api = value } }, ipcRenderer: renderer }), exports: {},
  })
  assert.equal(await api.readClipboardText(), 'a link')
  assert.deepEqual(calls, [['clipboard:read-text']])
  assert.equal(api.readClipboardHTML, undefined)
  assert.equal(api.writeClipboard, undefined)
})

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
  const result = d.handlers.get('open-oauth')({ sender: d.windows[0].contents }, 'https://play.qobuz.com/login')
  d.windows[1].close()
  assert.equal(await result, null)
  assert.equal(d.windows[1].storageCleared, true)
  assert.equal(d.app.quitCount, 0)
  d.app.quit()
})

test('OAuth page-load failure resolves an error and cleans its session', async () => {
  const d = await desktop()
  const result = d.handlers.get('open-oauth')({ sender: d.windows[0].contents }, 'https://play.qobuz.com/login')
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
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  const value = sanitizeWindowsDiagnostics({ distribution: { record_phase: 'private-account', registration: {},
    command: { stage: 'private-path', state: 'private', exit_code: true, error_id: 'SECRET', winerror: Infinity },
    failures: Array.from({ length: 20 }, () => ({ stage: 'import_distro', state: 'timeout', raw: 'secret' })) } })
  assert.deepEqual(value.distribution.command, {})
  assert.equal(value.distribution.failures.length, 4)
  assert.doesNotMatch(JSON.stringify(value), /secret|private|raw/)
})


test('Windows setup sanitizer rejects unbounded values, arbitrary strings and absent Mac data', () => {
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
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
  assert.equal(fs.readFileSync(path.join(__dirname, '../../electron/apple-session-diagnostics.cts'), 'utf8'), fs.readFileSync(path.join(__dirname, '../../src/appleSessionDiagnostics.ts'), 'utf8'))
  const { sanitizeSessionDiagnostic: sanitize } = require('../../dist-electron/apple-session-diagnostics.cjs')
  assert.equal(sanitize({ operation: 'private', code: 'private' }), undefined)
  assert.deepEqual(sanitize({ operation: 'login', code: 'session_timeout', stage: {}, http_status: true,
    native_code: 'private', native: { apple_error_code: 1e50, response_type: '4', hsa2_requested: 'true' } }), { schema_version: 1, operation: 'login', code: 'session_timeout' })
  d.app.quit()
})

test('lifecycle export survives cleared login failures and unavailable runtime diagnostics', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, sessionLifecyclePayload: {
    schema_version: 1, events: [
      { event: 'backend_stopping', sequence: 1, timestamp_ms: 1000, elapsed_ms: 100, token: 'private-secret' },
      { event: 'backend_started', sequence: 2, timestamp_ms: 2000, elapsed_ms: 0, backend_pid: 55 },
      { event: 'session_request_failed', sequence: 3, timestamp_ms: 2100, elapsed_ms: 100, operation: 'restore',
        automatic: true, stage: 'runtime_prepare', code: 'runtime_unavailable', response: 'private-secret' },
      { event: 'session_connected', sequence: 4, timestamp_ms: 2300, elapsed_ms: 300,
        service: { observation: 'available', main_pid: 44, children: [{ pid: 45, started_ticks: 99, command: 'private-secret' }] } },
    ],
  } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_session, undefined)
  assert.equal(report.apple_session_lifecycle.events.length, 4)
  assert.equal(report.apple_session_lifecycle.events[2].automatic, true)
  assert.equal(report.apple_session_lifecycle.events[2].stage, 'runtime_prepare')
  assert.equal(report.apple_session_lifecycle.events[3].service.children[0].pid, 45)
  assert.doesNotMatch(JSON.stringify(report), /private-secret|command|response/)
  d.app.quit()
})

test('validation diagnostics keep only fixed token step/reason and cannot export native response text', async () => {
  const d = await desktop({ saveCancelled: false, sessionDiagnosticPayload: {
    operation: 'login', stage: 'session_validation', code: 'session_validation_failed', http_status: 502,
    native_code: 'session_validation_api_body_invalid', validation_stage: 'api_token', validation_reason: 'body_invalid',
    response: { token: 'private-secret' }, url: 'private-secret', account: 'private-secret',
  } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_session.validation_stage, 'api_token')
  assert.equal(report.apple_session.validation_reason, 'body_invalid')
  assert.equal(report.apple_session.native_code, 'session_validation_api_body_invalid')
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  const { sanitizeSessionDiagnostic: sanitize } = require('../../dist-electron/apple-session-diagnostics.cjs')
  const invalid = sanitize({ operation: 'login', code: 'session_validation_failed',
    validation_stage: 'private-secret', validation_reason: true, native_code: 'session_validation_private' })
  assert.deepEqual(invalid, { schema_version: 1, operation: 'login', code: 'session_validation_failed' })
  d.app.quit()
})


test('WSL activation diagnostics retain fixed service errors without distro names or command output', () => {
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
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


test('manual installer IPC opens a fixed external page without a child window or backend import', async () => {
  const { INSTALLER_PAGE } = require('../../dist-electron/apple-installer.cjs')
  const d = await desktop(), trusted = { sender: d.windows[0].contents }
  await assert.rejects(d.handlers.get('apple-installer:open-browser')({ sender: {} }), /Untrusted/)
  const result = await d.handlers.get('apple-installer:open-browser')(trusted, 'file:///private/secret')
  assert.equal(result.code, 'installer_browser_opened')
  assert.deepEqual(d.external, [INSTALLER_PAGE])
  assert.equal(d.windows.length, 1)
  assert.ok(!d.fetches.some(([url]) => /import-package|prepare|capabilities/.test(url)))
  for (const route of ['apple-installer:acquire', 'apple-installer:retry', 'apple-installer:cancel']) assert.equal(d.handlers.has(route), false)
  d.app.quit()
})

test('preload exposes manual browser and file picker but no embedded acquisition controls', async () => {
  const renderer = new EventEmitter(), calls = []
  renderer.invoke = (...args) => { calls.push(args); return Promise.resolve() }
  let api
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../dist-electron/preload.cjs'), 'utf8'), {
    require: () => ({ contextBridge: { exposeInMainWorld: (_name, value) => { api = value } }, ipcRenderer: renderer }), exports: {},
  })
  for (const key of ['acquireAppleInstaller', 'cancelAppleInstaller', 'retryAppleInstaller', 'onAppleInstallerStatus']) assert.equal(api[key], undefined)
  await api.openAppleInstallerInBrowser(); await api.pickApplePackage()
  await api.openWindowsComponent('debian', '20261103-2651'); await api.openWindowsComponent('ubuntu'); await api.pickWindowsComponent('debian')
  assert.deepEqual(calls, [['apple-installer:open-browser'], ['dialog:pick-apple-package'],
    ['windows-component:open', 'debian', '20261103-2651'], ['windows-component:open', 'ubuntu'], ['windows-component:pick', 'debian']])
})


test('WSL host and guest startup facts survive IPC export without raw output', async () => {
  const d = await desktop({ platform: 'win32', saveCancelled: false, diagnosticsPayload: {
    windows_setup: { distribution: { command: { stage: 'start_guest', state: 'failed', exit_code: 4294967295,
      host_stage: 'MountVhd', hresult: 2147942402, guest_error: 'root_user_missing', linux_errno: 2,
      output_present: true, raw: 'private-account', error_path: 'private-path' } } },
  } })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites.at(-1)[1]), command = report.windows_setup.distribution.command
  assert.equal(command.stage, 'start_guest'); assert.equal(command.host_stage, 'MountVhd')
  assert.equal(command.hresult, 2147942402); assert.equal(command.linux_errno, 2)
  assert.equal(command.output_present, true)
  assert.doesNotMatch(JSON.stringify(report), /private|raw|error_path/)
  d.app.quit()
})


test('rebuild diagnostics export only fixed storage and recovery facts', async () => {
  const d = await desktop({ platform: 'win32', saveCancelled: false, diagnosticsPayload: {
    windows_setup: { distribution: { record_phase: 'imported', registration: 'missing', storage: 'missing',
      recovery: 'reimport_required', path: 'private-path', backup: 'private-backup', owner: 'private-owner' } },
  } })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites.at(-1)[1])
  assert.deepEqual(report.windows_setup.distribution, { record_phase: 'imported', registration: 'missing',
    storage: 'missing', recovery: 'reimport_required' })
  assert.doesNotMatch(JSON.stringify(report), /private|backup|owner/)
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  assert.deepEqual(sanitizeWindowsDiagnostics({ distribution: { storage: 'private', recovery: 'account' } }).distribution, {})
  d.app.quit()
})

test('slow inspection and failed post-repair checks export fixed states without private helper data', () => {
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  const report = sanitizeWindowsDiagnostics({ checks: { inspection_state: 'running', wsl_version_check: 'timeout',
    wsl_control_check: 'timeout', output: 'private output' }, repair: { stage: 'complete', postcheck: 'failed',
    success: true, installer_version: 'private', nonce: 'private', path: 'private' } })
  assert.deepEqual(report.checks, { wsl_version_check: 'timeout', wsl_control_check: 'timeout', inspection_state: 'running' })
  assert.deepEqual(report.repair, { stage: 'complete', postcheck: 'failed', success: true })
  assert.doesNotMatch(JSON.stringify(report), /private|nonce|path/)
  assert.deepEqual(sanitizeWindowsDiagnostics({ checks: { inspection_state: 'private' }, repair: { postcheck: 'private' } }), { checks: {}, repair: {} })
})

test('Windows experimental support diagnostics retain only fixed labels', () => {
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  for (const label of ['win10_experimental', 'win11', 'unsupported']) {
    const report = sanitizeWindowsDiagnostics({ checks: { build: 19045, windows_support: label, path: 'private path' } })
    assert.equal(report.checks.windows_support, label)
    assert.doesNotMatch(JSON.stringify(report), /private/)
  }
  for (const label of ['private-value', {}, true, null]) {
    assert.deepEqual(sanitizeWindowsDiagnostics({ checks: { windows_support: label } }).checks, {})
  }
})


test('Windows product type diagnostics use bounded numeric values only', () => {
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  for (const value of [1, 2, 3]) assert.equal(sanitizeWindowsDiagnostics({ checks: { os_product_type: value } }).checks.os_product_type, value)
  for (const value of [0, 4, true, 'private', {}]) assert.deepEqual(sanitizeWindowsDiagnostics({ checks: { os_product_type: value } }).checks, {})
})

test('connection substeps and distinct response statuses survive export without session credentials', async () => {
  const d=await desktop({saveCancelled:false,sessionDiagnosticPayload:{operation:'login',stage:'connect',code:'session_connect_failed',http_status:200,
    connect_step:'credentials',connect_service:'wrapper',connect_http_status:502,password:'private-secret',url:'private-secret'}})
  assert.equal((await d.handlers.get('diagnostics:export')({sender:d.windows[0].contents})).saved,true)
  const report=JSON.parse(d.fileWrites[0][1]);assert.equal(report.apple_session.http_status,200)
  assert.equal(report.apple_session.connect_step,'credentials');assert.equal(report.apple_session.connect_service,'wrapper');assert.equal(report.apple_session.connect_http_status,502)
  assert.doesNotMatch(JSON.stringify(report),/private-secret/)
  const {sanitizeSessionDiagnostic:sanitize}=require('../../dist-electron/apple-session-diagnostics.cjs')
  const bad=sanitize({operation:'restore',code:'session_connect_failed',connect_step:'private-secret',connect_service:[],connect_http_status:true})
  assert.equal(bad.connect_step,undefined);assert.equal(bad.connect_service,undefined);assert.equal(bad.connect_http_status,undefined)
  d.app.quit()
})

test('record recovery export retains fixed results without the inspection nonce or internal owner', async () => {
  const d=await desktop({saveCancelled:false,diagnosticsPayload:{runtime:{state:'failed',code:'wsl_owner_conflict'},windows_setup:{distribution:{record_phase:'missing',registration:'matched',storage:'nonempty',record_recovery:'components_mismatch',owner:'private-secret',recovery_id:'private-secret',command:{stage:'inspect_recovery',state:'failed',exit_code:83,stdout:'private-secret'}}}}})
  assert.equal((await d.handlers.get('diagnostics:export')({sender:d.windows[0].contents})).saved,true)
  const report=JSON.parse(d.fileWrites[0][1]);assert.equal(report.windows_setup.distribution.record_recovery,'components_mismatch')
  assert.equal(report.windows_setup.distribution.command.stage,'inspect_recovery');assert.equal(report.windows_setup.distribution.command.exit_code,83)
  assert.doesNotMatch(JSON.stringify(report),/private-secret/);d.app.quit()
})

test('automatic restore diagnostics retain fixed attempts and recovered outcome at the export boundary', async () => {
  const d = await desktop({ saveCancelled: false, sessionDiagnosticPayload: { operation: 'restore',
    stage: 'runtime_prepare', code: 'session_restore_failed', outcome: 'recovered', automatic: true, attempt: 4,
    restore_code: 'runtime_health_failed', password: 'private-secret', message: 'private-token' } })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_session.automatic, true)
  assert.equal(report.apple_session.attempt, 4)
  assert.equal(report.apple_session.restore_code, 'runtime_health_failed')
  assert.equal(report.apple_session.outcome, 'recovered')
  assert.doesNotMatch(JSON.stringify(report), /private-secret|private-token/)
  d.app.quit()
})

test('download-time native authentication loss survives safe diagnostics export', async () => {
  const d=await desktop({saveCancelled:false,sessionDiagnosticPayload:{operation:'download',stage:'download',outcome:'failed',code:'session_restore_required',http_status:403,native_code:'authentication_required',password:'private-secret',url:'private-secret'}})
  const result=await d.handlers.get('diagnostics:export')({sender:d.windows[0].contents});assert.equal(result.saved,true)
  const report=JSON.parse(d.fileWrites[0][1]);assert.equal(report.apple_session.operation,'download');assert.equal(report.apple_session.stage,'download')
  assert.equal(report.apple_session.code,'session_restore_required');assert.equal(report.apple_session.http_status,403)
  assert.doesNotMatch(JSON.stringify(report),/private-secret/);d.app.quit()
})

test('Mac startup diagnostics export only fixed steps, recovery and exit codes', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsPayload: { macos_setup: {
    stage: 'share_check', share: 'missing', recovery: 'restarted', path: 'private-secret',
    command: { stage: 'guest_install', state: 'failed', exit_code: 1, reason: 'permission', stderr: 'private-secret' },
    failures: [{ stage: 'vm_start', state: 'timeout', token: 'private-secret' }],
  } } })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.macos_setup.stage, 'share_check'); assert.equal(report.macos_setup.recovery, 'restarted')
  assert.equal(report.macos_setup.command.exit_code, 1); assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  const { sanitizeMacosDiagnostics } = require('../../dist-electron/macos-diagnostics.cjs')
  assert.equal(sanitizeMacosDiagnostics({ stage: [], command: { stage: 'private-secret', state: 'failed' } }), undefined)
  d.app.quit()
})

test('worker contention diagnostics survive export without keys, URLs or passwords', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, workerDiagnosticPayload: {
    schema_version: 1, active: { operation: 'context', state: 'running', uri: 'private-secret', password: 'private-secret' },
    pending: [{ operation: 'credentials', state: 'queued', blocking_operation: 'context', wait_ms: 120 }],
    recent: [{ operation: 'context', state: 'completed', busy_retries: 3, elapsed_ms: 1400, http_status: 200,
      request: 'private-secret', response: 'private-secret' }],
  } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_worker.active.operation, 'context')
  assert.equal(report.apple_worker.pending[0].blocking_operation, 'context')
  assert.equal(report.apple_worker.recent[0].busy_retries, 3)
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  d.app.quit()
})

test('worker diagnostic schema bounds records and rejects arbitrary labels and numeric types', () => {
  const { sanitizeWorkerDiagnostics: sanitize } = require('../../dist-electron/apple-worker-diagnostics.cjs')
  assert.equal(sanitize(null), undefined)
  assert.equal(sanitize({ schema_version: true }), undefined)
  const result = sanitize({ schema_version: 1, active: { operation: ['context'] }, pending: [null, { operation: 'private-secret' }],
    recent: Array.from({ length: 40 }, () => ({ operation: 'context', state: 'wait_timeout', blocking_operation: 'private-secret',
      busy_retries: true, wait_ms: -1, http_status: 600, elapsed_ms: 20, raw: 'private-secret' })) })
  assert.equal(result.active, null)
  assert.equal(result.pending.length, 0)
  assert.equal(result.recent.length, 32)
  assert.deepEqual(result.recent[0], { operation: 'context', state: 'wait_timeout', elapsed_ms: 20 })
  assert.doesNotMatch(JSON.stringify(result), /private-secret/)
})

test('persisted worker contention remains exportable after reopening the backend', async () => {
  const d = await desktop({ saveCancelled: false, sessionLifecyclePayload: { schema_version: 1, events: [
    { event: 'worker_request', sequence: 3, timestamp_ms: 5, elapsed_ms: 10, worker_operation: 'context',
      worker_state: 'wait_timeout', worker_blocking_operation: 'session', worker_busy_retries: 6,
      worker_elapsed_ms: 135000, worker_wait_ms: 134000, http_status: 503, uri: 'private-secret' },
  ] } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1]), row = report.apple_session_lifecycle.events[0]
  assert.equal(row.worker_operation, 'context')
  assert.equal(row.worker_blocking_operation, 'session')
  assert.equal(row.worker_wait_ms, 134000)
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  d.app.quit()
})


test('Mac recovery export preserves connection categories, service exit status and precise restore codes', async () => {
  const { sanitizeMacosDiagnostics } = require('../../dist-electron/macos-diagnostics.cjs')
  const { sanitizeSessionDiagnostic, sanitizeSessionLifecycle } = require('../../dist-electron/apple-session-diagnostics.cjs')
  const setup = sanitizeMacosDiagnostics({ stage: 'guest_ready', ready_attempts: 2,
    command: { stage: 'guest_ready', state: 'failed', exit_code: 255, reason: 'connection_refused', stderr: 'private-secret' },
    service: { observation: 'available', active_state: 'failed', result: 'exit-code', exit_status: 203, restarts: 2, token: 'private-secret' },
  })
  assert.equal(setup.command.reason, 'connection_refused')
  assert.equal(setup.service.exit_status, 203)
  assert.equal(setup.ready_attempts, 2)
  assert.doesNotMatch(JSON.stringify(setup), /private-secret/)
  for (const code of ['runtime_guest_not_ready', 'runtime_service_start_failed', 'runtime_ownership_failed', 'runtime_prepare_timeout']) {
    const diagnostic = sanitizeSessionDiagnostic({ operation: 'restore', code: 'session_restore_failed', restore_code: code })
    assert.equal(diagnostic.restore_code, code)
    const lifecycle = sanitizeSessionLifecycle({ schema_version: 1, events: [{ event: 'restore_state_changed',
      sequence: 1, elapsed_ms: 0, timestamp_ms: 1, code, restore_state: 'failed' }] })
    assert.equal(lifecycle.events[0].code, code)
  }
  assert.equal(sanitizeMacosDiagnostics({ ready_attempts: 'private-secret', service: { active_state: 'private-secret' } }), undefined)
})

test('the actual diagnostics IPC exports new Mac service evidence and keeps secrets out', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsPayload: {
    macos_setup: { stage: 'service_start', ready_attempts: 12,
      command: { stage: 'service_start', state: 'failed', exit_code: 255, reason: 'connection_closed', stderr: 'private-secret' },
      service: { observation: 'available', active_state: 'failed', result: 'exit-code', exit_status: 203, token: 'private-secret' } },
  }, sessionDiagnosticPayload: { operation: 'restore', code: 'session_restore_failed', restore_code: 'runtime_guest_not_ready',
      stage: 'runtime_prepare', retryable: false, message: 'private-secret' },
    sessionLifecyclePayload: { schema_version: 1, events: [{ event: 'restore_state_changed', sequence: 1,
      timestamp_ms: 1, elapsed_ms: 0, code: 'runtime_guest_not_ready', restore_state: 'failed', token: 'private-secret' }] },
  })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.macos_setup.command.reason, 'connection_closed')
  assert.equal(report.macos_setup.service.exit_status, 203)
  assert.equal(report.macos_setup.ready_attempts, 12)
  assert.equal(report.apple_session.restore_code, 'runtime_guest_not_ready')
  assert.equal(report.apple_session_lifecycle.events[0].code, 'runtime_guest_not_ready')
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
  d.app.quit()
})

test('confirmed Mac replacement diagnostics export phases but never confirmation or machine identity', () => {
  const { sanitizeMacosDiagnostics } = require('../../dist-electron/macos-diagnostics.cjs')
  for (const phase of ['checking', 'stopping', 'removing', 'creating', 'complete', 'failed', 'cancelled']) {
    const result = sanitizeMacosDiagnostics({ stage: 'rebuild_stop', rebuild: {
      phase, removed: true, cleanup_pending: false, rebuild_id: 'private-secret', owner: 'private-secret', path: '/private-secret',
    } })
    assert.deepEqual(result, { stage: 'rebuild_stop', rebuild: { phase, removed: true, cleanup_pending: false } })
  }
  assert.equal(sanitizeMacosDiagnostics({ rebuild: { phase: 'private-secret', removed: 'true', cleanup_pending: 1 } }), undefined)
})

test('Mac restart and retry diagnostics keep only recovery flags, not directory or owner data', () => {
  const { sanitizeMacosDiagnostics } = require('../../dist-electron/macos-diagnostics.cjs')
  for (const phase of ['restarting', 'rechecking']) {
    const flags = { phase, automatic: false, restarted: true, install_pending: false }
    assert.deepEqual(sanitizeMacosDiagnostics({ rebuild: { ...flags, owner: 'private', path: 'private',
      cleanup_pending: 'private' } }), { rebuild: flags })
  }
})

test('backend poll history survives offline export, drops forged fields, and bounds stored events', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, sessionDiagnosticsFailure: true })
  const record = d.handlers.get('backend:poll-diagnostic')
  const trusted = { sender: d.windows[0].contents }
  assert.throws(() => record({ sender: {} }, {}), /Untrusted/)
  assert.throws(() => record({ ...trusted, senderFrame: { url: 'https://evil.invalid' } }, {}), /Untrusted/)
  const row = { endpoint: 'auth', reason: 'timeout', stage: 'headers', elapsed_ms: 8020, timeout_ms: 8000,
    consecutive_failures: 3, peer_success_age_ms: 920, timestamp_ms: 1797657271552, exception: 'private-token', http_status: 999 }
  for (let i = 0; i < 40; i++) record(trusted, { ...row, elapsed_ms: 8020 + i })
  for (const field of ['endpoint', 'stage', 'reason', 'timestamp_ms']) record(trusted, { ...row, [field]: 'private-value' })
  record(trusted, null)
  record(trusted, { ...row, reason: 'recovered', stage: 'complete', failure_duration_ms: 12900 })
  assert.equal((await d.handlers.get('diagnostics:export')(trusted)).saved, true)
  const text = d.fileWrites.at(-1)[1]
  const report = JSON.parse(text).backend_status
  assert.equal(report.schema_version, 1)
  assert.equal(report.polls.length, 32)
  assert.equal(report.polls.at(-2).elapsed_ms, 8059)
  assert.equal(report.polls.at(-2).peer_success_age_ms, 920)
  assert.equal(report.polls.at(-2).http_status, undefined)
  assert.equal(report.polls.at(-1).failure_duration_ms, 12900)
  assert.doesNotMatch(text, /private|evil/)
  assert.doesNotMatch(JSON.stringify([...d.stored.values()]), /private|evil/)
})

test('backend timing export only retains fixed slow routes and loop delay with bounded integers', async () => {
  const timing = { event: 'event_loop_lag', elapsed_ms: 5000, timestamp_ms: 1797657271552, raw: 'private' }
  const d = await desktop({ saveCancelled: false, backendTiming: [
    timing, { ...timing, event: 'auth_status', http_status: 200 }, { ...timing, event: 'download_status', http_status: 'private' },
    { ...timing, event: '/private' }, { ...timing, elapsed_ms: -30 }, { ...timing, timestamp_ms: 'token' }, null
  ] })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites.at(-1)[1]).backend_status
  assert.deepEqual(report.timing.map(row => row.event), ['event_loop_lag', 'auth_status', 'download_status'])
  assert.equal(report.timing[1].http_status, 200)
  assert.doesNotMatch(JSON.stringify(report), /private|token/)
})

test('backend poll history is sanitized again when reloaded before an offline export', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsFailure: true, sessionDiagnosticsFailure: true })
  const good = { endpoint: 'download', stage: 'body', reason: 'timeout', http_status: 200, elapsed_ms: 8050,
    timestamp_ms: 1797657271552, auth: 'private' }
  d.stored.set('polls', [good, { ...good, stage: 'private' }])
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const text = d.fileWrites.at(-1)[1]
  assert.equal(JSON.parse(text).backend_status.polls.length, 1)
  assert.doesNotMatch(text, /private/)
})

test('runtime picker and browser restrict component versions, senders, platforms and file types', async () => {
  const cases = [
    ['win32', 'x64', 'wsl', '3.1.27.0', 'msi', 'https://github.com/microsoft/WSL/releases/download/3.1.27/wsl.3.1.27.0.x64.msi'],
    ['win32', 'x64', 'ubuntu', '24.04.15', 'wsl', 'https://releases.ubuntu.com/24.04.15/ubuntu-24.04.15-wsl-amd64.wsl'],
    ['darwin', 'arm64', 'debian', '20270101-1234', 'qcow2', 'https://cloud.debian.org/images/cloud/trixie/20270101-1234/debian-13-genericcloud-arm64-20270101-1234.qcow2'],
  ]
  for (const [platform, arch, component, version, extension, expected] of cases) {
    const d = await desktop({ platform, arch }), trusted = { sender: d.windows[0].contents }
    const open = d.handlers.get('windows-component:open'), pick = d.handlers.get('windows-component:pick')
    const other = platform === 'win32' ? 'debian' : 'ubuntu'
    await assert.rejects(open({ sender: {} }, component, version), /Untrusted/)
    await assert.rejects(pick({ sender: {} }, component), /Untrusted/)
    await assert.rejects(open(trusted, other))
    await assert.rejects(pick(trusted, other))
    for (const bad of [null, true, {}, [version], '', 'https://example.org/', 'file:///tmp', '../', '2.0.0.0',
      '3.0.5.1', '3.1234567.0.0', '20261103-1234567', '24.10.1', version + '?token=1', version + '\n', version + '/private']) {
      await assert.rejects(open(trusted, component, bad))
    }
    await open(trusted, component, version)
    assert.deepEqual(d.external, [expected])
    assert.equal(await pick(trusted, component), null)
    assert.deepEqual(Array.from(d.picks.at(-1).filters[0].extensions), [extension])
    if (component === 'debian') {
      await open(trusted, component)
      assert.equal(d.external.at(-1), require('../../scripts/macos-runtime-pins.json').base.url)
    }
    d.app.quit()
  }
  for (const [platform, arch, component] of [['darwin', 'x64', 'debian'], ['linux', 'arm64', 'debian'], ['win32', 'arm64', 'wsl']]) {
    const d = await desktop({ platform, arch })
    await assert.rejects(d.handlers.get('windows-component:open')({ sender: d.windows[0].contents }, component))
    assert.equal(d.external.length, 0)
    d.app.quit()
  }
})

test('runtime export allows transfer facts and environment actions, never paths, URLs or arbitrary fields', async () => {
  const privateData = 'private-user-id-and-path'
  for (const [platform, component, version, setup] of [['win32', 'ubuntu', '24.04.6', 'windows_setup'], ['darwin', 'debian', '20261103-2651', 'macos_setup']]) {
    const expected = { component, version, source: 'alternate', stage: 'retrying', reason: 'http',
      http_status: 503, attempt: 2, max_attempts: 4, received: 5, total: 10 }
    const download = { ...expected, path: privateData, url: privateData, token: privateData, host: privateData }
    const payload = { runtime: { state: 'preparing', code: 'runtime_preparing', download, environment_action: 'resumed' },
      [setup]: { download, environment_action: 'existing', user: privateData } }
    const d = await desktop({ platform, saveCancelled: false, diagnosticsPayload: payload })
    const exportReport = async () => {
      const result = await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
      assert.equal(result.saved, true)
      const text = d.fileWrites.at(-1)[1]
      assert.ok(!text.includes(privateData))
      return JSON.parse(text)
    }
    const report = await exportReport()
    assert.deepEqual(report.runtime.download, expected)
    assert.equal(report.runtime.environment_action, 'resumed')
    assert.deepEqual(report[setup].download, expected)
    assert.equal(report[setup].environment_action, 'existing')
    payload.runtime.environment_action = privateData
    Object.assign(download, { component: platform === 'win32' ? 'debian' : 'ubuntu' })
    const invalid = await exportReport()
    assert.equal(invalid.runtime.download, undefined)
    assert.equal(invalid.runtime.environment_action, undefined)
    assert.equal(invalid[setup]?.download, undefined)
    d.app.quit()
  }
})

test('component export bounds counters, status and allowlisted fields consistently on both platforms', () => {
  const { sanitizeRuntimeDownload, environmentAction } = require('../../dist-electron/runtime-download.cjs')
  for (const action of ['existing', 'resumed', 'recovered', 'continued', 'created', 'conflict']) assert.equal(environmentAction(action), action)
  for (const action of [false, null, 'user', [], ['existing']]) assert.equal(environmentAction(action), undefined)
  for (const reason of ['busy', 'permission', 'space', 'timeout', 'checksum']) {
    const input = { component: 'debian', reason, version: '20261103-2651', source: 'private', stage: 'private', received: 6,
      total: 5, attempt: -1, max_attempts: 999, http_status: 499, nonce: 'private' }
    assert.deepEqual(sanitizeRuntimeDownload(input, 'darwin'), { component: 'debian', version: '20261103-2651', reason, total: 5 })
    assert.equal(sanitizeRuntimeDownload({ ...input, version: '20261103-2651?private' }, 'darwin'), undefined)
  }
  for (const stage of ['catalog', 'retrying', 'downloading', 'verifying', 'importing']) for (const source of ['primary', 'alternate', 'cache', 'manual']) {
    const input = { component: 'wsl', version: '3.0.5.0', stage, source, received: 0, total: 100, max_attempts: 3, attempt: 1 }
    assert.deepEqual(sanitizeRuntimeDownload(input, 'win32'), input)
  }
})

test('Windows component recovery only opens pinned public downloads and exports fixed diagnostics', async () => {
  const d = await desktop({ platform: 'win32' }), trusted = { sender: d.windows[0].contents }
  const open = d.handlers.get('windows-component:open')
  await assert.rejects(open({ sender: {} }, 'wsl'), /Untrusted/)
  await assert.rejects(open(trusted, 'https://example.com'))
  for (const kind of ['wsl', 'ubuntu']) {
    await open(trusted, kind)
    assert.equal(await d.handlers.get('windows-component:pick')(trusted, kind), null)
  }
  assert.deepEqual(d.external, ['https://github.com/microsoft/WSL/releases/download/3.0.5/wsl.3.0.5.0.x64.msi',
    'https://releases.ubuntu.com/24.04.5/ubuntu-24.04.5-wsl-amd64.wsl'])
  const { sanitizeWindowsDiagnostics } = require('../../dist-electron/windows-diagnostics.cjs')
  const safe = sanitizeWindowsDiagnostics({ checks: { wsl_control_error: 'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED' },
    download: { component: 'wsl', reason: 'http', http_status: 502, path: 'secret' }, repair: { stage: 'wsl_feature' } })
  assert.equal(safe.checks.wsl_control_error, 'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED')
  assert.equal(safe.repair.stage, 'wsl_feature')
  assert.deepEqual(safe.download, { component: 'wsl', reason: 'http', http_status: 502 })
  assert.equal(sanitizeWindowsDiagnostics({ download: { component: 'ubuntu', reason: 'private' } }).download, undefined)
  d.app.quit()
})

test('application diagnostics combine sanitized sources and tolerate missing services (#172)', async () => {
  const failure = { operation: 'popup', stage: 'popup', outcome: 'failed', code: 'qobuz_popup_timeout',
    token: 'private-secret', user_id: 'private-secret', url: 'private-secret' }
  for (const missing of [false, '/apple/runtime/diagnostics', '/auth/qobuz/diagnostics', true]) {
    const appleOffline = missing === true || missing === '/apple/runtime/diagnostics'
    const qobuzOffline = missing === true || missing === '/auth/qobuz/diagnostics'
    const d = await desktop({ saveCancelled: false, sessionDiagnosticsFailure: appleOffline, diagnosticsFailure: missing,
      diagnosticsPayload: { runtime: { state: 'ready', code: 'runtime_ready' }, qobuz_session: failure, events: [failure], path: 'private-secret' },
      sessionDiagnosticPayload: { operation: 'login', stage: 'native_auth', outcome: 'failed', code: 'session_login_failed', password: 'private-secret' },
      backendTiming: [{ event: 'auth_status', elapsed_ms: 12, timestamp_ms: 200, message: 'private-secret' }] })
    const send = d.handlers.get('diagnostics:export')
    await assert.rejects(send({ sender: {} }, { source: 'app' }), /Untrusted/)
    const result = await send({ sender: d.windows[0].contents }, { source: 'app', diagnostic: { ...failure, code: 'qobuz_popup_failed' } })
    assert.ok(result.saved)
    assert.equal(d.fileWrites.length, 1)
    const report = JSON.parse(d.fileWrites[0][1])
    assert.equal(report.source, 'app')
    assert.ok(report.app_version && report.platform && report.architecture)
    assert.equal(report.available.qobuz, !qobuzOffline)
    assert.equal(report.available.runtime, !appleOffline)
    assert.equal(report.qobuz_session?.code, qobuzOffline ? undefined : 'qobuz_popup_timeout')
    assert.equal(report.qobuz_session_lifecycle?.events.length, qobuzOffline ? undefined : 1)
    assert.equal(report.apple_session?.code, appleOffline ? undefined : 'session_login_failed')
    assert.equal(report.backend_status?.timing[0]?.elapsed_ms, appleOffline ? undefined : 12)
    assert.doesNotMatch(d.fileWrites[0][1], /private-secret|private backend detail|password|user_id|token/)
    assert.equal(d.fileWrites[0][2].mode, 0o600)
    assert.equal(d.fetches.length, 3)
    d.app.quit()
  }
})

test('healthy installations can export an application report with no failure history (#172)', async () => {
  const d = await desktop({ saveCancelled: false, diagnosticsPayload: {
    runtime: { state: 'ready', code: 'runtime_ready' }, events: [],
  } })
  const result = await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents }, { source: 'app' })
  assert.equal(result.saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.source, 'app')
  assert.equal(report.runtime.state, 'ready')
  assert.equal(report.qobuz_session, undefined)
  assert.equal(report.apple_session, undefined)
  d.app.quit()
})

test('global diagnostics respect save cancellation and reject unknown scopes (#172)', async () => {
  const d = await desktop()
  const send = source => d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents }, { source })
  assert.equal((await send('other')).saved, false)
  assert.equal(d.fetches.length, 0)
  assert.equal((await send('app')).code, 'cancelled')
  assert.equal(d.fileWrites.length, 0)
  d.app.quit()
})

test('Qobuz report keeps the displayed failure and recent attempts, never Apple data or raw errors', async () => {
  const failure = { operation: 'popup', stage: 'client_check', outcome: 'failed', code: 'qobuz_check_rejected',
    upstream_http_status: 403, local_http_status: 403, route: 'system_proxy', timestamp_ms: 123, attempt: 1,
    automatic: false, message: 'secret', password: 'secret', token: 'secret', account: 'secret' }
  const d = await desktop({ saveCancelled: false, diagnosticsPayload: { qobuz_session: failure,
    events: [...Array(20).fill(failure), { ...failure, stage: 'secret' }], apple_session: { native: 'secret' } } })
  const send = d.handlers.get('diagnostics:export')
  await assert.rejects(send({ sender: {} }, { source: 'qobuz' }), /Untrusted/)
  const marker = { operation: 'popup', stage: 'popup', outcome: 'failed', code: 'qobuz_popup_failed',
    browser_error: -105, url: 'secret', credentials: 'secret', proxy: 'secret' }
  const result = await send({ sender: d.windows[0].contents }, { source: 'qobuz', diagnostic: marker })
  assert.equal(result.saved, true)
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.source, 'qobuz')
  assert.equal(report.qobuz_session.code, marker.code)
  assert.equal(report.qobuz_session.browser_error, -105)
  const history = report.qobuz_session_lifecycle.events
  assert.ok(history.length > 0 && history.length <= 16)
  assert.equal(history[0].upstream_http_status, 403)
  assert.equal(history[0].local_http_status, 403)
  assert.equal(history[0].route, 'system_proxy')
  assert.doesNotMatch(d.fileWrites[0][1], /secret|apple_session|credentials|account|password|token/)
  assert.equal(d.fetches.filter(([url]) => url.includes('/apple/')).length, 0)
  assert.ok(d.fetches.some(([url]) => url.endsWith('/auth/qobuz/diagnostics')))
  d.app.quit()
})

test('Qobuz can export a popup failure offline and rejects malformed or cancelled reports', async () => {
  for (const cancel of [true, false]) {
    const d = await desktop({ saveCancelled: cancel, diagnosticsFailure: true })
    const send = diagnostic => d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents }, { source: 'qobuz', diagnostic })
    assert.equal((await send({ code: 'secret' })).saved, false)
    const result = await send({ operation: 'popup', stage: 'popup', outcome: 'failed', code: 'qobuz_popup_timeout',
      browser_error: -999999, token: 'secret', message: 'secret', attempt: 1234567 })
    assert.equal(result.saved, !cancel)
    assert.equal(d.fileWrites.length, cancel ? 0 : 1)
    if (!cancel) assert.doesNotMatch(d.fileWrites[0][1], /secret|browser_error|attempt/)
    d.app.quit()
  }
})

test('OAuth rejects other senders, bounds waiting, ignores redirects and releases its single window', async () => {
  const d = await desktop()
  const open = sender => d.handlers.get('open-oauth')({ sender }, 'https://play.qobuz.com/login')
  await assert.rejects(open({}), /Untrusted/)
  const sender = d.windows[0].contents
  const first = open(sender)
  const duplicate = JSON.parse(await open(sender))
  assert.equal(duplicate.error, 'busy')
  assert.equal(d.windows.length, 2)
  const w = d.windows[1]
  w.contents.emit('did-fail-load', {}, -3, 'secret', '', true)
  w.contents.emit('did-fail-load', {}, -105, 'secret', '', false)
  assert.equal(w.isDestroyed(), false)
  d.timers.find(timer => !timer.cancelled && timer.delay === 300000).fn()
  assert.equal(JSON.parse(await first).error, 'timeout')
  assert.equal(w.storageCleared, true)
  const second = open(sender)
  d.windows[2].contents.emit('render-process-gone', {}, { reason: 'secret' })
  assert.equal(JSON.parse(await second).error, 'load-failed')
  assert.equal(d.windows[2].storageCleared, true)
  d.app.quit()
})

test('Apple diagnostics preserve the last native result per attempt and correctly name expired sessions', () => {
  const { sanitizeSessionDiagnostic, sanitizeSessionLifecycle } = require('../../dist-electron/apple-session-diagnostics.cjs')
  const expired = { operation: 'restore', code: 'session_expired', native_code: 'session_expired',
    restore_code: 'session_expired', request_step: 'restore', duration_ms: 912, attempt: 2 }
  const failure = { ...expired, event: 'session_request_failed', sequence: 1, timestamp_ms: 1, elapsed_ms: 1,
    native: { stage: 'native_response', response_type: 4, hsa2_requested: false, raw: 'secret' } }
  assert.deepEqual(sanitizeSessionDiagnostic(expired), { schema_version: 1, ...expired })
  const events = sanitizeSessionLifecycle({ schema_version: 1, events: [failure, { ...failure,
    sequence: 2, request_step: 'secret', duration_ms: -1, attempt: 9, native: { raw: 'secret' } }] }).events
  assert.equal(events[0].native.hsa2_requested, false)
  assert.equal(events[0].duration_ms, 912)
  assert.equal(events[0].request_step, 'restore')
  assert.equal(events[1].duration_ms, undefined)
  assert.equal(events[1].attempt, undefined)
  assert.doesNotMatch(JSON.stringify(events), /secret/)
})

test('Apple connectivity export never triggers a probe or writes guest output and raw errors', async () => {
  const d = await desktop({ saveCancelled: false, loginCheck: { schema_version: 1, timestamp_ms: 500, guest_kind: 'lima',
    desktop: { idmsa: 'ok', gsa: 'ok', ip: 'secret' }, guest: { idmsa: 'secret', gsa: 'certificate' },
    clock_differs: true, account: 'secret', ca_status: 'factory', ca_update: 'secret',
    previous_guest_errors: { idmsa: 'secret', gsa: 'untrusted_root' }, previous_ca_status: 'factory',
    certificate_errors: { desktop: { idmsa: 'revoked' }, guest: { idmsa: 'secret', gsa: 'issuer', extra: 'secret' } } } })
  await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })
  const report = JSON.parse(d.fileWrites[0][1])
  assert.equal(report.apple_login_check.guest.gsa, 'certificate')
  assert.equal(report.apple_login_check.guest.idmsa, 'unavailable')
  assert.equal(report.apple_login_check.clock_differs, true)
  assert.equal(report.apple_login_check.ca_status, 'factory')
  assert.equal(report.apple_login_check.ca_update, undefined)
  assert.deepEqual(report.apple_login_check.previous_guest_errors, { gsa: 'untrusted_root' })
  assert.equal(report.apple_login_check.previous_ca_status, 'factory')
  assert.deepEqual(report.apple_login_check.certificate_errors, { desktop: {}, guest: { gsa: 'issuer' } })
  assert.doesNotMatch(d.fileWrites[0][1], /secret/)
  assert.ok(d.fetches.every(([url]) => !url.endsWith('/login-connection-check')))
  d.app.quit()
})

test('a synchronous session cleanup failure never blocks closing or retrying an OAuth popup', async () => {
  const d = await desktop()
  const open = () => d.handlers.get('open-oauth')({ sender: d.windows[0].contents }, 'https://play.qobuz.com/login')
  const first = open()
  d.windows[1].contents.session.clearStorageData = () => { throw Error('destroyed') }
  d.windows[1].close()
  assert.equal(await first, null)
  const second = open()
  d.windows[2].close()
  assert.equal(await second, null)
  d.app.quit()
})

test('Apple exports the displayed failure when offline or when a later session replaced it', async () => {
  for (const offline of [true, false]) {
    const d = await desktop({ saveCancelled: false, diagnosticsFailure: offline,
      diagnosticsPayload: { apple_session: { operation: 'restore', stage: 'request', code: 'session_expired' } } })
    const send = diagnostic => d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents }, { source: 'apple_music', diagnostic })
    const result = await send({ operation: 'login', stage: 'backend', outcome: 'failed', code: 'backend_unavailable',
      local_http_status: 504, duration_ms: 1122, password: 'sensitive', debug: 'sensitive', challenge_id: 'sensitive' })
    assert.equal(result.saved, true)
    const report = JSON.parse(d.fileWrites[0][1])
    assert.equal(report.apple_session.stage, 'backend')
    assert.equal(report.apple_session.operation, 'login')
    assert.equal(report.apple_session.local_http_status, 504)
    assert.equal(report.apple_session.code, 'backend_unavailable')
    assert.doesNotMatch(d.fileWrites[0][1], /sensitive|session_expired|challenge_id|password/)
    assert.ok(d.fetches.every(([url]) => !url.includes('/auth/qobuz')))
    d.app.quit()
  }
})

test('export distinguishes a working session check from a held Apple queue', async () => {
  const data = { session_state: 'authenticated', operations: 4, operation_count: false, raw: 'PRIVATE' }
  const d = await desktop({ saveCancelled: false, sessionDiagnosticPayload: { ...data, code: 'session_busy',
    operation: 'restore', session_blocker: 'operations_active' }, sessionLifecyclePayload: { schema_version: 1, events: [
    { event: 'queue_held', sequence: 1, timestamp_ms: 2, elapsed_ms: 0, held_count: 12 },
    { event: 'service_health_checked', sequence: 2, timestamp_ms: 3, elapsed_ms: 1, worker_operation: 'context',
      failure_streak: 2, health_result: 'busy', ...data },
    { event: 'session_rechecked', sequence: 3, timestamp_ms: 4, elapsed_ms: 2, ...data },
    { event: 'queue_released', sequence: 4, timestamp_ms: 5, elapsed_ms: 3, held_count: 11 },
  ] } })
  assert.equal((await d.handlers.get('diagnostics:export')({ sender: d.windows[0].contents })).saved, true)
  const report = JSON.parse(d.fileWrites[0][1]), rows = report.apple_session_lifecycle.events
  assert.equal(report.apple_session.session_blocker, 'operations_active')
  assert.equal(report.apple_session.operations, 4)
  assert.equal(rows[0].held_count, 12)
  assert.equal(rows[1].health_result, 'busy')
  assert.equal(rows[1].failure_streak, 2)
  assert.equal(rows[2].session_state, 'authenticated')
  assert.equal(rows[3].held_count, 11)
  assert.doesNotMatch(JSON.stringify(report), /PRIVATE|operation_count/)
  d.app.quit()
})

test('the updater accepts only fixed actions from the main app and never enables the experiment', async () => {
  const d = await desktop({platform:'win32', appName:'qrip-windows-experiment'})
  const action = d.handlers.get('update:action')
  const trusted = {sender:d.windows[0].contents}
  assert.throws(() => action({sender:{}}, 'install'), /Untrusted/)
  assert.throws(() => action(trusted, {url:'https://example.invalid'}), /Unsupported/)
  assert.equal(action(trusted, 'ready').phase, 'disabled')
  assert.equal(action(trusted, 'install').phase, 'disabled')
  assert.equal(d.app.quitCount, 0)
})
