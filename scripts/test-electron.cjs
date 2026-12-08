// Node 20 on Windows receives shell globs literally. Enumerate every test
// explicitly so the same suite runs under cmd, PowerShell and Unix shells.
const fs = require('fs')
const path = require('path')
const { spawnSync } = require('child_process')
const root = path.resolve(__dirname, '..')
const files = fs.readdirSync(path.join(root, 'tests', 'electron'))
  .filter(file => file.endsWith('.test.cjs')).sort()
  .map(file => path.join(root, 'tests', 'electron', file))
if (!files.length) throw new Error('No Electron tests discovered')
const result = spawnSync(process.execPath, ['--test', ...files], { cwd: root, stdio: 'inherit', windowsHide: true })
if (result.error) throw result.error
process.exit(result.status === null ? 1 : result.status)
