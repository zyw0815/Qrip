// Run with node --test src/tests/frontend.test.cjs. No browser or account needed.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const root = path.resolve(__dirname, '..')

function load(file, globals = {}, suffix = '') {
  const source = fs.readFileSync(path.join(root, file), 'utf8').replace('import.meta', '__importMeta') + suffix
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2020 } }).outputText
  const exports = {}
  vm.runInNewContext(code, { exports, require: name => {
    if (name === './api') return { API_BASE: 'http://127.0.0.1:8000', apiFetch: async () => {} }
    return require(name)
  }, console, URL, Headers, Promise, window: {}, __importMeta: { env: {} }, ...globals })
  return exports
}

test('source keys distinguish same numeric ids across providers and Apple media types', () => {
  const { downloadKey } = load('providers.tsx')
  assert.equal(downloadKey('qobuz', 'track', '123'), '123')
  assert.equal(downloadKey('apple_music', 'track', '123'), 'apple_music:track:123')
  assert.notEqual(downloadKey('apple_music', 'album', '123'), downloadKey('apple_music', 'track', '123'))
})

test('English and Chinese have the same translation keys and placeholders', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  assert.deepEqual(Object.keys(tr.en).sort(), Object.keys(tr.zh).sort())
  for (const key of Object.keys(tr.en)) {
    assert.deepEqual((tr.en[key].match(/\{[^}]+\}/g) || []).sort(), (tr.zh[key].match(/\{[^}]+\}/g) || []).sort(), key)
  }
  for (const language of ['en', 'zh']) {
    for (const state of ['checking', 'ready', 'stopped', 'preparing', 'needs_package', 'unsupported', 'unavailable', 'failed']) {
      assert.ok(tr[language][`apple.runtime.${state}`])
    }
  }
})

test('language chosen before login is used immediately by descendants', () => {
  const memory = { getItem: () => 'zh' }
  const i18n = load('i18n.tsx', { localStorage: memory })
  function Child() { return React.createElement('p', null, i18n.useI18n().t('apple.signIn')) }
  assert.match(renderToStaticMarkup(React.createElement(i18n.LanguageProvider, null, React.createElement(Child))), /登录 Apple Music/)
})

test('API token is fetched once and only attached to the chosen loopback backend', async () => {
  let count = 0
  const requests = []
  const { apiFetch } = load('api.ts', {
    window: { electronAPI: { getBackendConnection: async () => { count++; return { url: 'http://127.0.0.1:8123', token: 'private-test-token' } } } },
    fetch: async (url, init) => { requests.push({ url: String(url), init }); return { ok: true } },
  })
  await Promise.all([apiFetch('http://127.0.0.1:8000/auth/status'), apiFetch('http://127.0.0.1:8000/config/')])
  assert.equal(count, 1)
  assert.equal(requests.length, 2)
  assert.equal(requests[0].url, 'http://127.0.0.1:8123/auth/status')
  assert.equal(requests[0].init.headers.get('Authorization'), 'Bearer private-test-token')
  assert.ok(requests.every(r => !r.url.includes('private-test-token')))
  await assert.rejects(apiFetch('https://example.invalid/steal'))
  assert.equal(requests.length, 2)
})

test('connection failures are not silently retried without authentication', async () => {
  let calls = 0
  const { apiFetch } = load('api.ts', {
    window: { electronAPI: { getBackendConnection: async () => { throw Error('not ready') } } },
    fetch: async () => { calls++; return { ok: true } },
  })
  await assert.rejects(apiFetch('/auth/status'))
  assert.equal(calls, 0)
})

test('a remote backend URL is rejected before the token can be sent', async () => {
  let calls = 0
  const { apiFetch } = load('api.ts', {
    window: { electronAPI: { getBackendConnection: async () => ({ url: 'https://example.invalid', token: 'secret' }) } },
    fetch: async () => { calls++ },
  })
  await assert.rejects(apiFetch('/auth/status'))
  assert.equal(calls, 0)
})

test('structured errors become localized text rather than React object children', () => {
  const { errorMessage } = load('api.ts')
  const t = key => ({ 'apple.error.not_authenticated': '请先登录', fallback: '请求失败' }[key] || key)
  assert.equal(errorMessage({ detail: { code: 'not_authenticated', message: 'ignored' } }, t, 'fallback'), '请先登录')
  assert.equal(errorMessage({ detail: { code: 'unknown', arbitrary: 'secret' } }, t, 'fallback'), '请求失败')
  assert.equal(errorMessage({ detail: [{ unexpected: true }] }, t, 'fallback'), '请求失败')
})

function componentLoader(accounts, lang = 'en') {
  const cache = new Map()
  const providers = load('providers.tsx')
  const api = { API_BASE: 'http://127.0.0.1:8000', apiFetch: async () => { throw Error('SSR must not request data') }, errorMessage: () => '' }
  function read(file) {
    file = path.resolve(file)
    if (cache.has(file)) return cache.get(file)
    const exports = {}
    cache.set(file, exports)
    const source = fs.readFileSync(file, 'utf8').replace('import.meta', '__importMeta')
    const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2020 } }).outputText
    vm.runInNewContext(code, { exports, require: name => {
      if (!name.startsWith('.')) return require(name)
      const target = path.resolve(path.dirname(file), name)
      if (target === path.join(root, 'App') || target === path.join(root, 'api')) return api
      if (target === path.join(root, 'providers')) return { ...providers, useAccounts: () => ({ providers: accounts, loading: false, reachable: true, refresh: async () => {} }) }
      return read(['.tsx', '.ts'].map(ext => target + ext).find(candidate => fs.existsSync(candidate)))
    }, console, URL, Headers, Promise, window: {}, localStorage: { getItem: () => lang }, __importMeta: { env: {} } })
    return exports
  }
  return file => read(path.join(root, file))
}

for (const [name, accounts] of [
  ['Apple-only', { qobuz: { authenticated: false }, apple_music: { authenticated: true } }],
  ['Qobuz-only', { qobuz: { authenticated: true }, apple_music: { authenticated: false } }],
  ['both services', { qobuz: { authenticated: true }, apple_music: { authenticated: true } }],
]) {
  test(`${name}: only authenticated providers expose their settings`, () => {
    const read = componentLoader(accounts, 'zh')
    const Settings = read('pages/SettingsTab.tsx').default
    const Language = read('i18n.tsx').LanguageProvider
    const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    assert.equal(markup.includes('Qobuz 设置'), accounts.qobuz.authenticated)
    assert.equal(markup.includes('Apple Music 设置'), accounts.apple_music.authenticated)
    assert.equal(markup.includes('将 Apple Music 下载转换为 FLAC'), accounts.apple_music.authenticated)
    assert.ok(markup.includes('基础下载文件夹'))
    assert.ok(markup.includes('文件夹结构'))
    assert.ok(markup.includes('在音频文件中内嵌封面'))
  })
}

test('Apple setup renders translated guidance without requiring a terminal', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, 'zh')
  const Login = read('components/AppleLogin.tsx').default
  const Language = read('i18n.tsx').LanguageProvider
  const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Login)))
  assert.ok(markup.includes('正在检查本机环境'))
  assert.ok(markup.includes('准备 / 修复运行环境'))
  assert.ok(!markup.includes('wsl --install'))
  assert.ok(!markup.includes('docker run'))
  assert.ok(!markup.includes('Apple Music components are required'))
})

test('common API errors take precedence over Apple-specific messages', () => {
  const { errorMessage } = load('api.ts')
  const t = key => ({ 'api.error.connection_failed': '通用连接失败', 'apple.error.connection_failed': 'Apple连接失败', fallback: '失败' }[key] || key)
  assert.equal(errorMessage({ detail: { code: 'connection_failed' } }, t, 'fallback'), '通用连接失败')
})

test('the same stored Qobuz failure follows the current language', () => {
  const { errorMessage } = load('api.ts')
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const payload = { detail: { code: 'qobuz_authentication_failed', message: 'Do not display this upstream text' } }
  const english = key => translations.en[key] || key
  const chinese = key => translations.zh[key] || key
  assert.match(errorMessage(payload, english, 'login.errFailed'), /Qobuz did not accept/)
  assert.match(errorMessage(payload, chinese, 'login.errFailed'), /Qobuz 登录未成功/)
  const source = fs.readFileSync(path.join(root, 'pages/LoginPage.tsx'), 'utf8')
  assert.ok(source.includes("setError({ data, fallback: 'login.errFailed' })"))
  assert.ok(source.includes("setError({ data, fallback: 'login.errInvalid' })"))
  assert.ok(!source.includes('setError(t('))
})

test('generic failures and invalid music URLs have Chinese guidance', () => {
  const { errorMessage } = load('api.ts')
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const t = key => translations.zh[key] || key
  assert.equal(errorMessage({ detail: { code: 'request_failed' } }, t, 'login.errFailed'), translations.zh['api.error.request_failed'])
  const invalid = errorMessage({ detail: { code: 'invalid_url' } }, t, 'search.errResolve')
  assert.match(invalid, /Qobuz 或 Apple Music/)
  assert.ok(!invalid.includes('The request failed'))
})

test('malformed error codes and development text cannot become object children', () => {
  const { errorMessage } = load('api.ts')
  const t = key => key === 'fallback' ? '请求失败' : key
  assert.equal(errorMessage({ detail: { code: { nested: true } } }, t, 'fallback'), '请求失败')
  assert.equal(errorMessage({ detail: ['invalid'] }, t, 'fallback'), '请求失败')
  assert.equal(errorMessage({ detail: 'Development detail' }, t, 'fallback'), 'Development detail')
})


test('estimated Apple totals never claim an exact remaining count', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { searchPagination } = read('pages/SearchTab.tsx')
  const first = searchPagination(21, 20, true, true)
  assert.equal(first.hasMore, true)
  assert.equal(first.remaining, null)
  const second = searchPagination(41, 40, true, true)
  assert.equal(second.hasMore, true)
  assert.equal(second.remaining, null)
  assert.equal(searchPagination(100, 40, false, true).hasMore, false)
  assert.equal(searchPagination(20, 20, true, true).hasMore, true)
})

test('Qobuz exact totals retain the remaining count and fallback paging', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: false } })
  const { searchPagination } = read('pages/SearchTab.tsx')
  const first = searchPagination(73, 20)
  assert.equal(first.hasMore, true)
  assert.equal(first.remaining, 53)
  assert.equal(searchPagination(73, 73).hasMore, false)
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  assert.equal(tr.zh['search.loadMoreUnknown'], '加载更多 ▾')
  assert.equal(tr.en['search.loadMoreUnknown'], 'Load more ▾')
  assert.ok(!tr.zh['search.loadMoreUnknown'].includes('{n}'))
  assert.ok(tr.zh['search.loadMore'].includes('{n}'))
})


test('paused downloads always retain Resume even at the verification boundary', () => {
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
  assert.ok(source.includes("d.phase === 'verifying' && !d.paused ? ("))
  assert.ok(source.includes("d.phase === 'verifying' && !d.paused && <ShieldCheck"))
  assert.ok(source.includes("d.paused ? t('dl.pausedLabel') : d.phase === 'verifying' ? t('dl.verifying')"))
  assert.ok(source.includes("(d.phase !== 'verifying' || d.paused) && ("))
  assert.ok(source.includes("{d.paused ? t('dl.resume') : t('dl.pause')}"))
})


test('card duration floors fractional seconds and formats hours without changing source precision', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { formatDuration } = read('pages/SearchTab.tsx')
  for (const [value, expected] of [
    [256.733, '4:16'], ['256.733', '4:16'], [256, '4:16'], [59.999, '0:59'],
    [60, '1:00'], [0, '0:00'], [3600, '1:00:00'], [3661.999, '1:01:01'], [7200, '2:00:00'],
    [NaN, ''], [Infinity, ''], [-1, ''], [null, ''], [undefined, ''], ['', ''], [' ', ''], ['invalid', ''], [{}, ''], [false, ''],
  ]) assert.equal(formatDuration(value), expected, String(value))
  const metadata = { duration: 256.733 }
  formatDuration(metadata.duration)
  assert.equal(metadata.duration, 256.733)
})
