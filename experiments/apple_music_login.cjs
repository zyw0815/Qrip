// A disposable official-site login window, not the product UI (#100).
// Usage: electron experiments/apple_music_login.cjs /private/path/connection.json
const { app, BrowserWindow, dialog, session } = require('electron')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const connectionPath = process.argv[2]
let connection = JSON.parse(fs.readFileSync(connectionPath, 'utf8'))
const endpoint = new URL(connection.api_url)
if (endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1' || endpoint.username || endpoint.password) {
  throw new Error('The development backend must use IPv4 loopback HTTP')
}
if (typeof connection.api_token !== 'string' || connection.api_token.length < 24) {
  throw new Error('A valid private connection file is required')
}

const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-apple-login-'))
fs.chmodSync(profile, 0o700)
app.setPath('userData', profile)
app.setName('Qrip Apple Music experiment')
let window
let loginSession
let timer
let submitting = false
let lastToken = ''
let quitting = false
let announced = false

function official(url) {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' && (parsed.hostname === 'apple.com' || parsed.hostname.endsWith('.apple.com'))
  } catch { return false }
}

async function submit(token) {
  if (submitting || quitting || !token || token === lastToken) return
  submitting = true
  lastToken = token
  try {
    const response = await fetch(new URL('/apple/session/token', endpoint), {
      method: 'POST',
      headers: { Authorization: `Bearer ${connection.api_token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
      signal: AbortSignal.timeout(90000),
    })
    if (!response.ok) throw new Error('The backend could not validate this Apple Music session')
    console.log('Apple Music session connected; tokens remain in backend memory only')
    if (!announced) {
      announced = true
      await dialog.showMessageBox(window, {
        type: 'info', title: 'Qrip — Apple Music',
        message: '登录已连接到本机后端。请暂时保留此窗口，后端重启时会自动续接，调试期间不用反复登录。',
      })
      if (!window.isDestroyed()) window.minimize()
    }
  } catch {
    if (!quitting) {
      const result = await dialog.showMessageBox(window, {
        type: 'warning', title: 'Qrip — Apple Music',
        message: '后端暂时无法验证登录，请确认 Apple Music 订阅、网络和本机后端状态。',
        buttons: ['重试', '关闭'], cancelId: 1,
      })
      if (result.response === 0) lastToken = ''
      else app.quit()
    }
  } finally { submitting = false }
}

app.on('web-contents-created', (_event, contents) => {
  contents.on('will-navigate', (event, url) => { if (!official(url)) event.preventDefault() })
  contents.setWindowOpenHandler(({ url }) => {
    if (url !== 'about:blank' && !official(url)) return { action: 'deny' }
    return { action: 'allow', overrideBrowserWindowOptions: {
      webPreferences: { session: loginSession, nodeIntegration: false, contextIsolation: true, sandbox: true },
    } }
  })
})

app.whenReady().then(() => {
  loginSession = session.fromPartition(`apple-login-${Date.now()}`, { cache: false })
  window = new BrowserWindow({
    width: 1100, height: 800, title: 'Qrip — 在 Apple 官网登录',
    webPreferences: { session: loginSession, nodeIntegration: false, contextIsolation: true, sandbox: true },
  })
  loginSession.webRequest.onBeforeSendHeaders({ urls: ['https://*.music.apple.com/*', 'https://music.apple.com/*'] }, (details, callback) => {
    const entry = Object.entries(details.requestHeaders).find(([name]) => name.toLowerCase() === 'media-user-token')
    callback({ requestHeaders: details.requestHeaders })
    if (entry && typeof entry[1] === 'string') void submit(entry[1])
  })
  timer = setInterval(async () => {
    if (quitting) return
    try {
      // Keep the official-site session in memory during this development run.
      // Only reconnect to the same loopback endpoint when its private token
      // rotates; never copy Apple credentials into a file (#100).
      const next = JSON.parse(fs.readFileSync(connectionPath, 'utf8'))
      if (next.api_url === connection.api_url && typeof next.api_token === 'string' && next.api_token.length >= 24 && next.api_token !== connection.api_token) {
        connection = next
        lastToken = ''
      }
      const cookies = await loginSession.cookies.get({ url: 'https://music.apple.com/' })
      const token = cookies.find(cookie => cookie.name === 'media-user-token')
      if (token) void submit(token.value)
    } catch { /* The window/session may be closing. */ }
  }, 2000)
  void window.loadURL('https://music.apple.com/cn/browse').catch(() => {
    if (!quitting) void dialog.showMessageBox(window, { type: 'error', message: 'Apple Music 网页加载失败，请检查网络。' })
  })
  window.on('closed', () => app.quit())
})

app.on('before-quit', event => {
  if (quitting) return
  event.preventDefault()
  quitting = true
  clearInterval(timer)
  Promise.resolve(loginSession?.clearStorageData()).finally(() => app.quit())
})
app.on('quit', () => {
  try { fs.rmSync(profile, { recursive: true, force: true }) } catch { /* OS cleanup on next login. */ }
})
