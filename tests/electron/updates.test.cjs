const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setImmediate: turn } = require('node:timers/promises')
const { sign, initialize } = require('../../scripts/sign-update.cjs')
const { PublicUpdater, feed, readManifest, newer } = require('../../dist-electron/updates.cjs')

async function fixture(t, options = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-update-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  const pub = path.join(root, 'pub'), secret = path.join(root, 'secret')
  initialize(pub, secret)
  assert.throws(() => initialize(pub, secret))
  const notes = path.join(root, 'notes')
  fs.writeFileSync(notes, 'New release\n版本说明 <script>test</script>')
  const payload = Buffer.alloc(8192, 17)
  for (const name of ['Qrip-1.10.0-arm64.dmg', 'Qrip.Setup.1.10.0.exe']) fs.writeFileSync(path.join(root, name), payload)
  await sign('1.10.0', root, notes, pub, secret)
  const envelope = fs.readFileSync(path.join(root, 'Qrip-update.json'), 'utf8')
  const calls = [], store = new Map(), events = []
  const deps = {
    current: '1.9.9', enabled: true, publicKey: fs.readFileSync(pub, 'utf8'), platform: 'darwin', arch: 'arm64',
    cache: path.join(root, 'cache'), now: () => 1_000_000_000, store,
    get: async url => { calls.push(url); return new Response(url === feed ? envelope : payload) },
    notify: state => events.push(state), delay: async () => turn(), idle: async () => true,
    prepare: async file => {
      assert.deepEqual(fs.readFileSync(file), payload)
      return { commit: () => calls.push('commit'), cancel: () => calls.push('cancel') }
    }, quit: () => calls.push('quit'), ...options,
  }
  const service = new PublicUpdater(deps)
  t.after(() => service.stop())
  const until = async phase => {
    for (let i = 0; i < 300; i++) {
      if (service.snapshot().phase === phase) return
      await new Promise(resolve => setTimeout(resolve, 3))
    }
    assert.fail(JSON.stringify(service.snapshot()) + ' expected ' + phase)
  }
  return { service, deps, calls, events, store, envelope, payload, until, root }
}

test('numeric stable releases only; never install an equal, older or prerelease version', () => {
  assert.ok(newer('1.10.0', '1.9.99'))
  for (const v of ['1.9.99', '1.9.0', '1.010.2', '../2.0.0', '1.11.0-test.1', '1.2', '2.0.0+foo', 'v2.0.0'])
    assert.equal(newer(v, '1.9.99'), false, v)
})

test('only the signed, platform-specific file is selectable; tampering and substituted keys fail', async t => {
  const { deps, envelope } = await fixture(t)
  assert.equal(readManifest(envelope, deps.publicKey, 'darwin', 'arm64').name, 'Qrip-1.10.0-arm64.dmg')
  assert.equal(readManifest(envelope, deps.publicKey, 'win32', 'x64').url, 'https://github.com/zyw0815/Qrip/releases/download/v1.10.0/Qrip.Setup.1.10.0.exe')
  assert.throws(() => readManifest(envelope, deps.publicKey, 'darwin', 'x64'))
  assert.throws(() => readManifest(envelope, 'bad', 'darwin', 'arm64'))
  const forged = JSON.parse(envelope)
  forged.payload = Buffer.from('{"version":"100.0.0"}').toString('base64')
  assert.throws(() => readManifest(JSON.stringify(forged), deps.publicKey, 'darwin', 'arm64'))
  assert.throws(() => readManifest('{"error":"private"}', deps.publicKey, 'darwin', 'arm64'))
})

test('disabled builds and unsupported platforms never access the network', async t => {
  for (const flags of [{ enabled: false }, { platform: 'linux' }, { current: '1.3.5-test.1' }, { publicKey: '' }, { arch: 'x64' }]) {
    const { service, calls } = await fixture(t, flags)
    await service.check(true)
    service.action('install')
    assert.equal(service.snapshot().phase, 'disabled')
    assert.deepEqual(calls, [])
  }
})

test('automatic checks respect settings, daily reminder and skip; manual check overrides them', async t => {
  const { service, store, deps, calls } = await fixture(t)
  service.action('disable')
  assert.equal(new PublicUpdater(deps).snapshot().automatic, false)
  await service.check(false)
  assert.deepEqual(calls, [])
  service.action('enable')
  await service.check(false)
  assert.equal(service.snapshot().phase, 'available')
  assert.deepEqual(calls, [feed])
  service.action('later')
  await service.check(false)
  assert.deepEqual(calls, [feed])
  store.set('update-last', 1)
  await service.check(false)
  service.action('skip')
  store.set('update-last', 1)
  await service.check(false)
  assert.equal(service.snapshot().phase, 'idle')
  await service.check(true)
  assert.equal(service.snapshot().phase, 'available')
  assert.equal(calls.length, 4)
  assert.ok(calls.every(url => url === feed))
  store.set('update-skip', '1.9.5')
  store.set('update-last', 1)
  const restarted = new PublicUpdater(deps)
  await restarted.check(false)
  assert.equal(restarted.snapshot().phase, 'available')
})

test('check and install clicks coalesce; an unprompted check cannot start a download', async t => {
  const { service, calls, until } = await fixture(t)
  service.action('install')
  await Promise.all([service.check(true), service.check(true)])
  assert.deepEqual(calls, [feed])
  service.action('install'); service.action('install')
  await until('installing')
  assert.equal(calls.length, 4)
  assert.deepEqual(calls.slice(-2), ['commit', 'quit'])
})

test('update waits for work and rechecks atomically when a task arrives during preparation', async t => {
  const checks = [], answers = [false, true, false, true, true]
  const { service, until, events, calls } = await fixture(t, {
    platform: 'win32', arch: 'x64', idle: async reserve => { checks.push(reserve); return answers.shift() },
  })
  await service.check(true)
  service.action('install')
  await until('installing')
  assert.deepEqual(checks, [false, false, true, false, true])
  assert.equal(events.filter(x => x.phase === 'waiting').length, 2)
  assert.deepEqual(calls.slice(-3), ['cancel', 'commit', 'quit'])
  assert.ok(calls[1].endsWith('.exe'))
})

test('corrupt and oversized assets never reach the installer or quit', async t => {
  for (const length of [8192, 8193]) {
    const { service, calls, deps, until, envelope } = await fixture(t)
    deps.get = async url => new Response(url === feed ? envelope : Buffer.alloc(length))
    await service.check(true); service.action('install')
    await until('error')
    assert.equal(service.snapshot().error, 'invalid')
    assert.deepEqual(calls, [])
  }
})

test('a truncated response retries from scratch and preserves the signed digest', async t => {
  const { service, calls, deps, until, envelope, payload } = await fixture(t)
  let downloads = 0
  deps.get = async url => new Response(url === feed ? envelope : ++downloads === 1 ? payload.subarray(0, 40) : payload)
  await service.check(true); service.action('install')
  await until('installing')
  assert.equal(downloads, 2)
  assert.deepEqual(calls, ['commit', 'quit'])
})

test('missing manifest, offline, same version and forbidden redirects fail safely', async t => {
  const { service, deps, calls } = await fixture(t, { current: '1.10.0' })
  await service.check(true)
  assert.equal(service.snapshot().phase, 'current')
  deps.get = async () => new Response('missing', { status: 404 })
  await service.check(true)
  assert.equal(service.snapshot().error, 'unpublished')
  deps.get = async () => { throw Error('private-url') }
  await service.check(true)
  assert.equal(service.snapshot().error, 'network')
  assert.ok(!JSON.stringify(service.snapshot()).includes('private-url'))
  service.action('later'); await service.check(false)
  assert.equal(service.snapshot().phase, 'idle')
  deps.get = async () => Object.defineProperty(new Response('no'), 'url', {value:'https://github.com.invalid/a'})
  await service.check(true)
  assert.equal(service.snapshot().error, 'invalid')
  assert.deepEqual(calls, [feed])
})

test('a cancelled wait and a failed installer leave the current app running', async t => {
  const { service, deps, until, calls } = await fixture(t, {idle: async () => false})
  await service.check(true); service.action('install')
  await until('waiting'); service.action('cancel')
  await until('idle')
  deps.idle = async () => true
  deps.prepare = async () => { throw Error('bad staging') }
  await service.check(true); service.action('install')
  await until('error')
  assert.ok(!calls.includes('quit'))
})
