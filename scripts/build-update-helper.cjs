// One native helper per release; the maintainer's private key is never needed here.
const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const { createPublicKey } = require('node:crypto')
const root = path.resolve(__dirname, '..')
const dest = path.join(root, 'python', 'dist', 'public-updater')
const key = fs.readFileSync(path.join(root, 'config', 'update-public.pem'))
const jwk = createPublicKey(key).export({ format: 'jwk' })
if (jwk.crv !== 'Ed25519') throw Error('Invalid update signing key')
const platform = process.argv[2]
if (!['darwin', 'win32'].includes(platform)) throw Error('Unsupported update target')
const win = platform === 'win32'
const flags = ['-s', '-w', '-X', 'main.publicKey=' + Buffer.from(jwk.x, 'base64url').toString('base64')]
if (win) flags.push('-H=windowsgui')
fs.mkdirSync(dest, { recursive: true })
fs.writeFileSync(path.join(dest, 'update-public.pem'), key)
// Go and x/sys ship under the same license.
fs.copyFileSync(path.join(root, 'updater', 'LICENSE-Go.txt'), path.join(dest, 'LICENSE-Go.txt'))
execFileSync('go', ['build', '-trimpath', '-mod=readonly', '-ldflags', flags.join(' '),
  '-o', path.join(dest, win ? 'qrip-update.exe' : 'qrip-update'), '.'], {
  cwd: path.join(root, 'updater'), stdio: 'inherit', windowsHide: true,
  env: { ...process.env, CGO_ENABLED: '0', GOOS: win ? 'windows' : 'darwin', GOARCH: win ? 'amd64' : 'arm64' },
})
