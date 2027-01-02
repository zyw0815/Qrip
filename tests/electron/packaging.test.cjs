const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = path.resolve(__dirname, '../..')

function hook(file, childProcess) {
  const module = { exports: {} }
  vm.runInNewContext(fs.readFileSync(path.join(root, 'scripts', file), 'utf8'), {
    module, __dirname: path.join(root, 'scripts'), process: { env: {} },
    require: name => name === 'child_process' ? childProcess
      : name === '7zip-bin' ? { path7za: '/pinned/7za' } : require(name),
  })
  return module.exports
}

test('Windows prepack audit is mandatory and propagates missing resource failures', async () => {
  const failure = new Error('missing runtime')
  let args
  const before = hook('before-pack.cjs', { execFileSync: (...call) => { args = call; throw failure } })
  await assert.rejects(before({ electronPlatformName: 'win32', packager: { projectDir: root } }), error => error === failure)
  assert.equal(args[1][1], '--runtime')
  assert.equal(args[1][2], path.join(root, 'python', 'dist', 'apple-runtime-windows'))
})

test('Windows postpack audit checks the actual output and propagates failures', async () => {
  const failure = new Error('corrupt runtime')
  let args
  const after = hook('after-pack.cjs', { execFileSync: (...call) => { args = call; throw failure } })
  await assert.rejects(after({ electronPlatformName: 'win32', appOutDir: '/app', packager: { projectDir: root } }), error => error === failure)
  assert.equal(args[1][1], '--layout')
  assert.equal(args[1][2], '/app')
})

test('Mac hooks preserve Lima signing entitlements without Windows verification', async () => {
  let sign
  const child = { execFileSync: (_bin, args) => {
    assert.equal(path.basename(args[0]), 'build-update-helper.cjs')
    assert.equal(args[1], 'darwin')
  }, execSync: command => { sign = command } }
  await hook('before-pack.cjs', child)({ electronPlatformName: 'darwin', packager: { projectDir: root } })
  await hook('after-pack.cjs', child)({ electronPlatformName: 'darwin', appOutDir: '/out', packager: { appInfo: { productFilename: 'Qrip' } } })
  assert.equal(sign, 'codesign --force --deep --preserve-metadata=entitlements --sign - "/out/Qrip.app"')
})

test('final NSIS audit checks installer bytes and blocks a failed verification', async () => {
  const failure = new Error('private file in installer')
  let args
  const final = hook('after-artifacts.cjs', { execFileSync: (...call) => { args = call; throw failure } })
  await assert.rejects(final({ artifactPaths: ['/out/Qrip.exe'] }), error => error === failure)
  assert.equal(args[1][1], '--installer')
  assert.equal(args[1][2], '/out/Qrip.exe')
  assert.equal(args[1][4], '/pinned/7za')
})

test('Mac artifacts do not invoke the Windows NSIS verifier', async () => {
  const final = hook('after-artifacts.cjs', { execFileSync: () => assert.fail('Windows audit ran on Mac') })
  const result = await final({ artifactPaths: ['/out/Qrip.dmg', '/out/Qrip.zip'] })
  assert.equal(result.length, 0)
})
