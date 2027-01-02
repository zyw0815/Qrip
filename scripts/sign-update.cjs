// Run only on the maintainer's machine, after verifying the two release artifacts.
// The private key never enters the application, repository or CI artifacts.
const crypto = require('node:crypto')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const publicFile = path.join(__dirname, '..', 'config', 'update-public.pem')
const keyFile = path.join(os.homedir(), '.config', 'qrip-release', 'update-ed25519.pem')

function initialize(pub, secret) {
  if (fs.existsSync(pub) || fs.existsSync(secret)) throw Error('A release key already exists; do not rotate it automatically.')
  const keys = crypto.generateKeyPairSync('ed25519')
  fs.mkdirSync(path.dirname(secret), { recursive: true, mode: 0o700 })
  fs.writeFileSync(secret, keys.privateKey.export({ type: 'pkcs8', format: 'pem' }), { flag: 'wx', mode: 0o600 })
  fs.writeFileSync(pub, keys.publicKey.export({ type: 'spki', format: 'pem' }), { flag: 'wx' })
}

async function sign(version, dir, notes, pub = publicFile, secret = keyFile) {
  if (!/^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})$/.test(version)) throw Error('Expected a stable version without v')
  const text = fs.readFileSync(notes, 'utf8').trim()
  if (!text || text.length > 12000) throw Error('Use 1–12000 characters of plain-text release notes')
  const files = {}
  for (const name of ['Qrip-' + version + '-arm64.dmg', 'Qrip.Setup.' + version + '.exe']) {
    const file = path.join(dir, name)
    const stat = fs.lstatSync(file)
    if (!stat.isFile() || !stat.size || stat.size > 1024 ** 3) throw Error('Unexpected release file: ' + name)
    const digest = crypto.createHash('sha256')
    for await (const block of fs.createReadStream(file)) digest.update(block)
    files[name] = { bytes: stat.size, sha256: digest.digest('hex') }
  }
  const data = Buffer.from(JSON.stringify({ schema: 1, product: 'com.qrip.app', version, notes: text, files }))
  const signature = crypto.sign(null, data, fs.readFileSync(secret))
  if (!crypto.verify(null, data, fs.readFileSync(pub), signature)) throw Error('Wrong release key')
  fs.writeFileSync(path.join(dir, 'Qrip-update.json'), JSON.stringify({
    payload: data.toString('base64'), signature: signature.toString('base64'),
  }) + '\n', { flag: 'wx' })
}

module.exports = { initialize, sign }
if (require.main === module) {
  const [version, dir, notes] = process.argv.slice(2)
  if (version === '--init') initialize(publicFile, keyFile)
  else if (!version || !dir || !notes) throw Error('Usage: node scripts/sign-update.cjs VERSION ARTIFACT_DIR NOTES_TXT')
  else sign(version, dir, notes).catch(error => { console.error(error.message); process.exitCode = 1 })
}
