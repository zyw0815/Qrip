const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const vm = require('node:vm')
const real = require('../../dist-electron/apple-installer.cjs')

// Controller cases simulate Electron download events, not a remote download.
// The real verifier is also tested against wrong-size, full-size and linked files.
function fixture({ hash = real.INSTALLER_SHA256, importOK = true, prepareOK = true, loadFailure = false, verificationWait, load, proxy = 'DIRECT', fakeTimers = false } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-installer-test-'))
  const compiled = fs.readFileSync(path.join(__dirname, '../../dist-electron/apple-installer.cjs'), 'utf8')
  const exports = {}, timers = []
  vm.runInNewContext(compiled, {
    require: name => name === 'fs' ? { ...fs, promises: { ...fs.promises,
      lstat: async file => {
        if (verificationWait) await verificationWait
        const stat = await fs.promises.lstat(file)
        return { isFile: () => stat.isFile(), isSymbolicLink: () => stat.isSymbolicLink(), size: real.INSTALLER_BYTES }
      },
    } } : name === 'crypto' ? { createHash: () => ({ update() {}, digest: () => hash }) } : require(name),
    exports, URL, setTimeout: fakeTimers ? (fn, delay) => { const timer = { fn, delay }; timers.push(timer); return timer } : setTimeout,
    clearTimeout: fakeTimers ? timer => { if (timer) timer.cancelled = true } : clearTimeout,
  })
  const session = new EventEmitter()
  session.setPermissionRequestHandler = fn => { session.permissionRequest = fn }
  session.setPermissionCheckHandler = fn => { session.permissionCheck = fn }
  session.clearStorageData = async () => { session.cleared = true }
  session.resolveProxy = async () => proxy
  const contents = new EventEmitter()
  contents.session = session
  contents.setWindowOpenHandler = fn => { contents.popup = fn }
  const window = new EventEmitter()
  window.webContents = contents
  window.isDestroyed = () => !!window.destroyed
  window.close = () => { window.destroyed = true; window.emit('closed') }
  window.destroy = () => { window.destroyed = true; window.emit('closed') }
  window.loadURL = url => { window.url = url; return load ? load(url) : loadFailure ? Promise.reject(Error('secret CDN token')) : Promise.resolve() }
  window.show = () => { window.shown = true }
  window.hide = () => { window.hidden = true }
  window.focus = () => { window.focused = true }
  const states = [], imports = [], preparations = []
  const operation = exports.acquireInstaller({
    window, tempRoot: root, status: value => states.push(value),
    importPackage: async file => { imports.push(file); return importOK },
    prepare: async () => { preparations.push(true); return prepareOK },
  })
  const download = ({ url = 'https://download.apkmirror.com/asset', urls = [url], bytes = real.INSTALLER_BYTES,
    filename = 'AppleMusic.apkm', origin = contents } = {}) => {
    const candidate = new EventEmitter()
    candidate.received = 0
    candidate.getURLChain = () => urls
    candidate.getTotalBytes = () => bytes
    candidate.getFilename = () => filename
    candidate.getReceivedBytes = () => candidate.received
    candidate.setSavePath = file => { candidate.file = file; fs.writeFileSync(file, 'controller fixture, not an APK') }
    candidate.cancel = () => { candidate.cancelled = true; candidate.emit('done', {}, 'cancelled') }
    let prevented = false
    session.emit('will-download', { preventDefault: () => { prevented = true } }, candidate, origin)
    candidate.prevented = prevented
    return candidate
  }
  return { root, window, contents, session, operation, states, imports, preparations, download, timers,
    async end() { operation.cancel(); await operation.result; fs.rmSync(root, { recursive: true, force: true }) } }
}

test('only HTTPS APKMirror URLs without credentials or custom ports are trusted', () => {
  for (const url of ['https://www.apkmirror.com/a', 'https://download.apkmirror.com/a', 'https://apkmirror.com/'])
    assert.equal(real.isInstallerSource(url), true, url)
  for (const url of ['http://www.apkmirror.com/a', 'https://apkmirror.com.evil.invalid/a',
    'https://evil-apkmirror.com/a', 'https://apkmirror.com@evil.invalid/a', 'https://user@apkmirror.com/a',
    'https://apkmirror.com:8443/a', 'file:///tmp/a.apkm', 'javascript:alert(1)', 'https://127.0.0.1/a'])
    assert.equal(real.isInstallerSource(url), false, url)
})

test('real verifier rejects wrong-size and full-size corrupt files', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-installer-verifier-'))
  try {
    const file = path.join(root, 'candidate.apkm')
    fs.writeFileSync(file, 'bad')
    assert.equal(await real.verifyInstaller(file), false)
    fs.truncateSync(file, real.INSTALLER_BYTES)
    assert.equal(await real.verifyInstaller(file), false)
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})

test('real verifier rejects symlinked files when the OS permits creating them', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-installer-link-'))
  try {
    const file = path.join(root, 'candidate.apkm')
    const link = path.join(root, 'link.apkm')
    fs.writeFileSync(file, '')
    fs.truncateSync(file, real.INSTALLER_BYTES)
    try { fs.symlinkSync(file, link) }
    catch (error) {
      if (process.platform === 'win32' && ['EPERM', 'EACCES'].includes(error.code)) {
        t.skip('Windows symlink creation requires a privilege unavailable to this ordinary-user test')
        return
      }
      throw error
    }
    assert.equal(await real.verifyInstaller(link), false)
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})

test('download redirects trust only the observed R2 bucket, not arbitrary Cloudflare tenants', () => {
  const host = 'eb5e7388c3df147b74dd2379b7cf8323.r2.cloudflarestorage.com'
  assert.equal(real.isInstallerDownloadSource(`https://${host}/signed-file.apkm?token=example`), true)
  assert.equal(real.isInstallerDownloadSource('https://different.r2.cloudflarestorage.com/file.apkm'), false)
  assert.equal(real.isInstallerDownloadSource(`http://${host}/file.apkm`), false)
  assert.equal(real.isInstallerDownloadSource(`https://${host}.evil.invalid/file.apkm`), false)
  assert.equal(real.isInstallerDownloadSource(`https://user@${host}/file.apkm`), false)
  assert.equal(real.isInstallerSource(`https://${host}/file.apkm`), false)
})

test('fixed source opens without script injection and denies permissions and external navigation', async () => {
  const f = fixture()
  assert.equal(f.window.url, real.INSTALLER_PAGE)
  assert.equal(f.states[0].state, 'browsing')
  assert.equal(f.session.permissionCheck(), false)
  let granted
  f.session.permissionRequest(null, 'camera', value => { granted = value })
  assert.equal(granted, false)
  let blocked = 0
  for (const event of ['will-navigate', 'will-redirect']) {
    f.contents.emit(event, { preventDefault: () => blocked++ }, 'http://127.0.0.1:8000/')
    f.contents.emit(event, { preventDefault: () => blocked++ }, real.INSTALLER_PAGE)
  }
  assert.equal(blocked, 2)
  assert.equal(f.contents.popup({ url: 'file:///private/secret' }).action, 'deny')
  assert.equal(f.window.url, real.INSTALLER_PAGE)
  f.operation.focus()
  assert.equal(f.window.focused, true)
  await f.end()
})

test('closing or cancelling the browsing window resolves without importing and cleans its own directory', async t => {
  for (const close of [false, true]) {
    const f = fixture()
    t.after(() => f.end())
    const directory = path.join(f.root, fs.readdirSync(f.root)[0])
    // POSIX mode bits do not represent the inherited per-user Windows ACL.
    if (process.platform !== 'win32') assert.equal(fs.statSync(directory).mode & 0o777, 0o700)
    close ? f.window.close() : f.operation.cancel()
    assert.equal((await f.operation.result).code, 'cancelled')
    assert.equal(fs.existsSync(directory), false)
    assert.equal(f.session.listenerCount('will-download'), 0)
    assert.equal(f.session.cleared, true)
    assert.equal(f.imports.length, 0)
    await f.end()
  }
})

test('controller reports bytes then verifies, imports and starts preparation once', async () => {
  const f = fixture()
  const item = f.download({ bytes: 0 })
  item.received = 500
  item.emit('updated', {}, 'progressing')
  assert.equal(f.states.at(-1).received, 500)
  assert.equal(f.states.at(-1).total, real.INSTALLER_BYTES)
  item.emit('done', {}, 'completed')
  assert.equal((await f.operation.result).code, 'installer_ready')
  assert.deepEqual(f.states.map(s => s.state), ['browsing', 'downloading', 'downloading', 'verifying', 'importing', 'preparing', 'idle'])
  assert.equal(f.imports.length, 1)
  assert.equal(f.preparations.length, 1)
  assert.equal(fs.existsSync(item.file), false)
  await f.end()
})

test('wrong source, mixed redirect chain, filename, size or WebContents never reaches an importer', async () => {
  for (const options of [{ url: 'https://evil.invalid/a' }, { urls: [real.INSTALLER_PAGE, 'http://download.apkmirror.com/a'] },
    { bytes: real.INSTALLER_BYTES + 1 }, { filename: 'bad.exe' }, { origin: {} }, { urls: [] }]) {
    const f = fixture()
    assert.equal(f.download(options).prevented, true)
    assert.equal((await f.operation.result).code, 'invalid_installer')
    assert.equal(f.imports.length, 0)
    await f.end()
  }
})

test('hash mismatch blocks import and deletes the candidate', async () => {
  const f = fixture({ hash: '0'.repeat(64) })
  const item = f.download()
  item.emit('done', {}, 'completed')
  assert.equal((await f.operation.result).code, 'invalid_installer')
  assert.equal(f.imports.length, 0)
  assert.equal(fs.existsSync(item.file), false)
  await f.end()
})

test('interrupted transfer and excess bytes stop without attempting import', async () => {
  for (const excess of [false, true]) {
    const f = fixture()
    const item = f.download()
    item.received = excess ? real.INSTALLER_BYTES + 1 : 200
    item.emit('updated', {}, excess ? 'progressing' : 'interrupted')
    assert.equal((await f.operation.result).code, excess ? 'invalid_installer' : 'installer_download_failed')
    assert.equal(item.cancelled, true)
    assert.equal(f.imports.length, 0)
    await f.end()
  }
})

test('cancel during transfer deletes partial data without a red failure', async () => {
  const f = fixture()
  const item = f.download()
  f.operation.cancel()
  assert.equal((await f.operation.result).code, 'cancelled')
  assert.equal(item.cancelled, true)
  assert.equal(f.states.at(-1).state, 'idle')
  assert.equal(fs.existsSync(item.file), false)
  await f.end()
})

test('cancelling during verification waits for the reader and never imports', async () => {
  let release
  const wait = new Promise(done => { release = done })
  const f = fixture({ verificationWait: wait })
  const item = f.download()
  item.emit('done', {}, 'completed')
  f.operation.cancel()
  assert.equal(fs.existsSync(item.file), true)
  release()
  assert.equal((await f.operation.result).code, 'cancelled')
  assert.equal(f.imports.length, 0)
  assert.equal(fs.existsSync(item.file), false)
  await f.end()
})

test('a second download is refused without corrupting the first', async () => {
  const f = fixture()
  const first = f.download()
  assert.equal(f.download().prevented, true)
  first.emit('done', {}, 'completed')
  assert.equal((await f.operation.result).code, 'installer_ready')
  assert.equal(f.imports.length, 1)
  await f.end()
})

test('import or prepare failure returns a fixed error and cleans data', async () => {
  for (const options of [{ importOK: false }, { prepareOK: false }]) {
    const f = fixture(options)
    const item = f.download()
    item.emit('done', {}, 'completed')
    assert.equal((await f.operation.result).code, options.prepareOK === false ? 'installer_prepare_failed' : 'installer_import_failed')
    assert.equal(fs.existsSync(item.file), false)
    await f.end()
  }
})

test('load failure preserves the guarded window for explicit retry without raw exceptions', async () => {
  const f = fixture({ loadFailure: true })
  await new Promise(done => setImmediate(done))
  assert.equal(f.states.at(-1).code, 'installer_load_failed')
  assert.equal(f.window.isDestroyed(), false)
  assert.equal(f.window.hidden, true)
  assert.equal(JSON.stringify(f.states).includes('secret CDN token'), false)
  await f.end()
})

test('ERR_ABORTED from the load promise is ignored just like the navigation event', async () => {
  const f = fixture({ load: () => Promise.reject(Object.assign(Error('private URL'), { errno: -3, code: 'ERR_ABORTED' })) })
  await new Promise(done => setImmediate(done))
  assert.equal(f.window.isDestroyed(), false)
  assert.equal(f.states.at(-1).state, 'browsing')
  await f.end()
})

test('specific page failures are safe, retryable and can reach a verified download', async () => {
  for (const [errno, code] of [[-105, 'installer_dns_failed'], [-130, 'installer_proxy_failed'], [-202, 'installer_certificate_failed'], [-118, 'installer_network_failed']]) {
    let loads = 0
    const f = fixture({ proxy: 'PROXY username:password@private-proxy:1234', load: () => ++loads === 1
      ? Promise.reject(Object.assign(Error('https://private.example/?token=secret'), { errno })) : Promise.resolve() })
    await new Promise(done => setImmediate(done))
    assert.equal(f.states.at(-1).code, code)
    assert.equal(f.states.at(-1).diagnostic.error_code, errno)
    assert.equal(f.states.at(-1).diagnostic.proxy, 'configured')
    assert.equal(/secret|password|private-proxy/.test(JSON.stringify(f.states)), false)
    assert.equal(f.operation.retry(), true)
    await new Promise(done => setImmediate(done))
    const item = f.download(); item.emit('done', {}, 'completed')
    assert.equal((await f.operation.result).code, 'installer_ready')
    assert.equal(f.operation.retry(), false)
    await f.end()
  }
})

test('renderer exit keeps its bounded reason, not arbitrary exit data', async () => {
  const f = fixture()
  f.contents.emit('render-process-gone', {}, { reason: 'integrity-failure', exitCode: 123, privateToken: 'secret' })
  assert.equal(f.states.at(-1).code, 'installer_renderer_failed')
  assert.equal(f.states.at(-1).diagnostic.renderer_reason, 'integrity-failure')
  assert.equal(f.states.at(-1).diagnostic.exit_code, 123)
  assert.equal(f.window.isDestroyed(), false)
  await f.end()
})

test('late promise errors from an earlier attempt cannot replace the retried state', async () => {
  let rejectFirst, loads = 0
  const f = fixture({ load: () => ++loads === 1 ? new Promise((_resolve, reject) => { rejectFirst = reject }) : Promise.resolve() })
  await new Promise(done => setImmediate(done))
  f.contents.emit('did-fail-load', {}, -105, 'private detail', 'https://www.apkmirror.com/?secret', true)
  assert.equal(f.operation.retry(), true)
  await new Promise(done => setImmediate(done))
  rejectFirst(Object.assign(Error('secret'), { errno: -130 }))
  await new Promise(done => setImmediate(done))
  assert.equal(f.states.at(-1).state, 'browsing')
  await f.end()
})

test('diagnostic sanitizer drops URLs, proxy credentials, raw messages and unknown strings', () => {
  const row = real.sanitizeInstallerDiagnostic({ stage: 'page', code: 'installer_dns_failed', attempt: 2,
    error_code: -105, proxy: 'configured', renderer_reason: 'private-password', source: 'https://private/?token', message: 'secret', path: '/private/file' })
  assert.equal(row.error_code, -105)
  assert.equal(row.stage, 'page')
  assert.equal(/private|secret|token/.test(JSON.stringify(row)), false)
})

test('a remote beforeunload handler cannot keep an unguarded window after cancellation', async () => {
  const f = fixture()
  f.window.close = () => { /* remote page vetoes close */ }
  f.operation.cancel()
  assert.equal((await f.operation.result).code, 'cancelled')
  assert.equal(f.window.isDestroyed(), true)
  assert.equal(f.session.listenerCount('will-download'), 0)
  await f.end()
})

test('direct links and redirect chains to the pinned CDN follow the same guarded download path', async () => {
  const f = fixture()
  const url = 'https://eb5e7388c3df147b74dd2379b7cf8323.r2.cloudflarestorage.com/file.apkm'
  let blocked = false
  f.contents.emit('will-navigate', { preventDefault: () => { blocked = true } }, url)
  assert.equal(blocked, false)
  const item = f.download({ urls: [real.INSTALLER_PAGE, url] })
  assert.equal(item.prevented, false)
  item.emit('done', {}, 'completed')
  assert.equal((await f.operation.result).code, 'installer_ready')
  await f.end()
})


test('a hanging or aborted page gets a retryable deadline without bypassing verification', async () => {
  for (const aborted of [false, true]) {
    const f = fixture({ fakeTimers: true, load: () => aborted
      ? Promise.reject({ errno: -3, code: 'ERR_ABORTED' }) : new Promise(() => {}) })
    await new Promise(done => setImmediate(done))
    const deadline = f.timers.find(timer => timer.delay === 45000)
    assert.equal(deadline.cancelled, undefined)
    deadline.fn()
    assert.equal(f.states.at(-1).code, 'installer_network_failed')
    assert.equal(f.states.at(-1).diagnostic.error_code, -118)
    assert.equal(f.window.hidden, true)
    await f.end()
    assert.equal(deadline.cancelled, true)
  }
})

test('renderer failure during transfer cancels the file and keeps the exit diagnostic', async () => {
  const f = fixture(); const item = f.download()
  f.contents.emit('render-process-gone', {}, { reason: 'crashed', exitCode: 99 })
  assert.equal((await f.operation.result).code, 'installer_renderer_failed')
  assert.equal(item.cancelled, true)
  assert.equal(f.states.at(-1).diagnostic.renderer_reason, 'crashed')
  assert.equal(f.imports.length, 0)
  await f.end()
})

test('a late generic load error cannot hide the original renderer exit reason', async () => {
  let rejectLoad
  const f = fixture({ load: () => new Promise((_resolve, reject) => { rejectLoad = reject }) })
  f.contents.emit('render-process-gone', {}, { reason: 'launch-failed', exitCode: 5 })
  rejectLoad(Object.assign(Error('private URL'), { errno: -2 }))
  await new Promise(done => setImmediate(done))
  assert.equal(f.states.at(-1).code, 'installer_renderer_failed')
  assert.equal(f.states.at(-1).diagnostic.renderer_reason, 'launch-failed')
  await f.end()
})

test('late popup events cannot navigate or publish status after cancellation', async () => {
  const f = fixture(); await f.end()
  const count = f.states.length
  f.contents.popup({ url: real.INSTALLER_PAGE })
  await new Promise(done => setImmediate(done))
  assert.equal(f.states.length, count)
  assert.equal(f.operation.retry(), false)
})
