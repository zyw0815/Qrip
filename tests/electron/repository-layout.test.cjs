const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { execFileSync } = require('node:child_process')
const root = path.resolve(__dirname, '../..')
const read = file => fs.readFileSync(path.join(root, file), 'utf8')

test('movable tool configs live under config while the IDE project entry stays at root', () => {
  for (const file of ['vite.config.ts', 'postcss.config.js', 'tailwind.config.ts', 'tsconfig.node.json']) {
    assert.ok(fs.existsSync(path.join(root, 'config', file)), file)
    assert.ok(!fs.existsSync(path.join(root, file)), file)
  }
  const tsconfig = JSON.parse(read('tsconfig.json'))
  assert.equal(tsconfig.references[0].path, './config/tsconfig.node.json')
  assert.deepEqual(tsconfig.include, ['src'])
})

test('every Vite entry uses the relocated config and style scans remain rooted in source', () => {
  const { scripts } = JSON.parse(read('package.json'))
  for (const name of ['dev', 'build', 'preview']) assert.match(scripts[name], /--config config\/vite\.config\.ts/)
  assert.match(scripts['electron:dev'], /npm run dev/)
  assert.match(scripts['electron:build'], /npm run build && electron-builder/)
  assert.match(read('config/vite.config.ts'), /alias:.*projectRoot.*src/)
  assert.match(read('config/vite.config.ts'), /postcss:.*__dirname/)
  assert.match(read('config/tailwind.config.ts'), /relative: true/)
  assert.match(read('config/tailwind.config.ts'), /\.\.\/src/)
})

test('all three test layers have explicit discoverable commands without source-directory tests', () => {
  assert.ok(fs.readdirSync(path.join(root, 'tests/backend')).some(x => /^test_.*\.py$/.test(x)))
  assert.equal(fs.readdirSync(path.join(root, 'python')).filter(x => /^test_.*\.py$/.test(x)).length, 0)
  assert.equal(fs.readdirSync(path.join(root, 'electron')).filter(x => x.endsWith('.test.cjs')).length, 0)
  assert.ok(fs.existsSync(path.join(root, 'tests/frontend/frontend.test.cjs')))
  const { scripts } = JSON.parse(read('package.json'))
  assert.equal(scripts['test:backend'], 'python scripts/test-backend.py')
  assert.equal(scripts['test:frontend'], 'node --test tests/frontend/frontend.test.cjs')
  assert.match(read('scripts/test-electron.cjs'), /tests.*electron/)
  const ci = read('.github/workflows/build.yml')
  assert.equal((ci.match(/npm run test:backend/g) || []).length, 2)
  assert.equal((ci.match(/npm run test:frontend/g) || []).length, 2)
  assert.doesNotMatch(ci, /npx vite build|src\/tests/)
})

test('compiled Electron outputs are ignored and never required from version control', () => {
  const tracked = execFileSync('git', ['ls-files', '--', 'dist-electron'], { cwd: root, encoding: 'utf8' })
  assert.equal(tracked.trim(), '')
  assert.ok(read('.gitignore').split(/\r?\n/).includes('dist-electron/'))
  const { main, build } = JSON.parse(read('package.json'))
  assert.equal(main, 'dist-electron/main.cjs')
  assert.ok(build.files.includes('dist-electron/**/*'))
})

test('acknowledgments are discoverable from both language READMEs', () => {
  assert.ok(!fs.existsSync(path.join(root, 'ACKNOWLEDGMENTS.md')))
  assert.match(read('docs/ACKNOWLEDGMENTS.md'), /streamrip/)
  for (const file of ['README.md', 'README.en.md']) assert.match(read(file), /docs\/ACKNOWLEDGMENTS\.md/)
})

test('junhao shares the installed identity and only packages Windows on manual dispatch', () => {
  const { name, build } = JSON.parse(read('package.json'))
  assert.equal(name, 'qrip')
  assert.equal(build.appId, 'com.qrip.app')
  assert.equal(build.productName, 'Qrip')
  assert.equal(build.icon, 'img/icon.png')
  const ci = read('.github/workflows/build.yml')
  assert.match(ci, /build-macos:\s+if: github.ref != 'refs\/heads\/junhao'/)
  assert.match(ci, /branches: \[junhao\]/)
  assert.doesNotMatch(ci, /tags:|release\/experiment|--publish always/)
  const windows = ci.split('  build-windows:')[1]
  const steps = windows.split('      - name: ')
  const packaging = steps.filter(step => /electron-builder|build-backend\.py|upload-artifact|verify-windows-package/.test(step))
  assert.equal(packaging.length, 4)
  for (const step of packaging) assert.match(step, /if: github.event_name == 'workflow_dispatch'/)
  assert.match(windows, /--win nsis --x64 --publish never/)
})
