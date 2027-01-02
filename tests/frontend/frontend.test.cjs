// Run with npm run test:frontend. No browser or account needed.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const root = path.resolve(__dirname, '../../src')

test('verified audio notices use fixed metadata codes and never render raw diagnostics', () => {
  const { downloadWarnings } = load('downloadWarnings.ts')
  const notices = downloadWarnings([{ title: 'Fixture', verified: true, warnings: [
    { code: 'catalog_tags_fallback', diagnostic: { message: 'private-token-and-url' } },
    { code: 'catalog_tags_fallback' }, { code: 'manifest_quality_mismatch' },
    { code: 'lyrics_unavailable' }, { code: 'artwork_unavailable' }, { code: 'album_metadata_unavailable' },
    { code: 'private-token-and-url' }, null,
  ] }])
  assert.equal(notices.length, 5)
  assert.equal(notices[0].code, 'catalog_tags_fallback')
  assert.equal(notices[1].code, 'manifest_quality_mismatch')
  assert.ok(!JSON.stringify(notices).includes('private-token'))
  assert.deepEqual(Array.from(downloadWarnings(null)), [])
  assert.equal(downloadWarnings([{ warnings: [{ code: 'catalog_tags_fallback' }] }]).length, 0)
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const language of ['en', 'zh']) {
    assert.ok(tr[language]['dl.metadataNotices'])
    for (const code of ['catalog_tags_fallback', 'manifest_quality_mismatch', 'lyrics_unavailable', 'artwork_unavailable', 'album_metadata_unavailable']) assert.ok(tr[language][`dl.warning.${code}`])
    assert.notEqual(tr[language]['apple.error.quality_mismatch'], tr[language]['apple.error.quality_limit_exceeded'])
  }
})

function load(file, globals = {}, suffix = '') {
  const source = fs.readFileSync(path.join(root, file), 'utf8').replace('import.meta', '__importMeta') + suffix
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2020 } }).outputText
  const exports = {}
  vm.runInNewContext(code, { exports, require: name => {
    if (name === './backendStatus') return load('backendStatus.ts', globals)
    if (name === './api') return { API_BASE: 'http://127.0.0.1:8000', apiFetch: async () => {} }
    return require(name)
  }, console, URL, Headers, Promise, AbortController, AbortSignal, performance, window: {}, __importMeta: { env: {} }, ...globals })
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

function componentLoader(accounts, lang = 'en', accountOverrides = {}, environment = {}) {
  const cache = new Map()
  const providers = load('providers.tsx')
  const api = { API_BASE: 'http://127.0.0.1:8000', apiFetch: async () => { throw Error('SSR must not request data') }, errorMessage: load('api.ts').errorMessage }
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
      if (target === path.join(root, 'providers')) return { ...providers, useAccounts: () => ({ providers: accounts, loading: false, reachable: true, refresh: async () => {}, ...accountOverrides }) }
      return read(['.tsx', '.ts', ''].map(ext => target + ext).find(candidate => fs.existsSync(candidate)))
    }, console, URL, Headers, Promise, AbortController, AbortSignal, window: {}, localStorage: { getItem: () => lang }, __importMeta: { env: {} }, ...environment })
    return exports
  }
  return file => read(path.join(root, file))
}

test('verified-file metadata notices render in both languages without raw error text', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({}, language)
    const { MetadataWarnings } = read('pages/DownloadsTab.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const files = [{ title: 'Fixture', verified: true, warnings: [
      { code: 'catalog_tags_fallback', diagnostic: { message: 'private-token-and-url' } },
      { code: 'manifest_quality_mismatch' },
      { code: 'lyrics_unavailable' }, { code: 'artwork_unavailable' }, { code: 'album_metadata_unavailable' },
    ] }]
    const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(MetadataWarnings, { files })))
    assert.match(markup, /role="status"/)
    assert.match(markup, /Fixture/)
    assert.ok(!markup.includes('private-token'))
    assert.ok(!markup.includes('dl.warning.'))
    assert.match(markup, language === 'zh' ? /音频已验证/ : /Verified audio/)
    assert.match(markup, language === 'zh' ? /歌词未能获取/ : /Lyrics could not be retrieved/)
    assert.match(markup, language === 'zh' ? /封面未能获取/ : /requested artwork/)
    assert.match(markup, language === 'zh' ? /补充专辑信息/ : /Additional album information/)
    assert.equal(renderToStaticMarkup(React.createElement(Language, null,
      React.createElement(MetadataWarnings, { files: [{ title: 'Normal', verified: true, warnings: [] }] }))), '')
    assert.equal(renderToStaticMarkup(React.createElement(Language, null,
      React.createElement(MetadataWarnings, { files: [{ ...files[0], verified: false }] }))), '')
  }
})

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
  assert.match(errorMessage(payload, english, 'login.errFailed'), /Qobuz sign-in did not finish/)
  assert.match(errorMessage(payload, chinese, 'login.errFailed'), /Qobuz 登录未成功/)
  const source = fs.readFileSync(path.join(root, 'components/QobuzLogin.tsx'), 'utf8')
  assert.ok(source.includes('sanitizeQobuzDiagnostic'))
  assert.ok(!source.includes('setFailure(t('))
})

test('generic failures and invalid music URLs have Chinese guidance', () => {
  const { errorMessage } = load('api.ts')
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const t = key => translations.zh[key] || key
  assert.equal(errorMessage({ detail: { code: 'request_failed' } }, t, 'login.errFailed'), translations.zh['api.error.request_failed'])
  const invalid = errorMessage({ detail: { code: 'invalid_url' } }, t, 'search.errResolve')
  assert.match(invalid, /音乐链接/)
  assert.doesNotMatch(invalid, /Qobuz|Apple Music/)
  assert.ok(!invalid.includes('The request failed'))
})

test('invalid links mention only the selected platform in English and Chinese', () => {
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const t = (key, vars = {}) => (translations[lang][key] || key).replace('{platform}', vars.platform || '')
    for (const source of ['qobuz', 'apple_music']) {
      const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, lang)
      const { linkResolveError } = read('pages/SearchTab.tsx')
      for (const data of [{ detail: { code: 'invalid_url' } }, { code: 'invalid_url' }]) {
        const message = linkResolveError(data, source, t)
        assert.match(message, source === 'qobuz' ? /Qobuz/ : /Apple Music/)
        assert.doesNotMatch(message, source === 'qobuz' ? /Apple Music/ : /Qobuz/)
        assert.match(message, /https:\/\//)
      }
      assert.equal(linkResolveError({ detail: { code: 'connection_failed' } }, source, t), translations[lang]['api.error.connection_failed'])
    }
  }
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(source.includes("setError(linkResolveError(data, source, t))"))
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


test('download cards retain progress across transfer, processing and verification in both languages', () => {
  for (const lang of ['zh', 'en']) {
    const read = componentLoader({}, lang)
    const { DownloadProgress, DownloadPhase } = read('pages/DownloadsTab.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const render = item => renderToStaticMarkup(React.createElement(Language, null,
      React.createElement(DownloadProgress, { item }), React.createElement(DownloadPhase, { item })))
    for (const source of ['qobuz', 'apple_music']) {
      const base = { source, name: 'Test', total: 0, downloaded: 10.3, speed: '4.1', phase: 'downloading' }
      assert.match(render({ ...base, progress_percent: 99 }), /width:99%/)
      assert.match(render({ ...base, track_count: 4, tracks_downloaded: 1 }), /width:25%/)
      assert.match(render({ ...base, total: 10, downloaded: 9.8 }), /width:98%/)
      assert.match(render(base), /4\.1 MB\/s/)
      assert.doesNotMatch(render(base), /aria-valuenow/)
      const processing = render({ ...base, phase: 'processing', progress_percent: 100 })
      assert.match(processing, /width:100%/)
      assert.match(processing, lang === 'zh' ? /正在处理文件/ : /Processing files/)
      for (const phase of ['processing', 'publication', 'muxing', 'tagging', 'converting', 'verifying', 'retrying', 'output']) {
        assert.doesNotMatch(render({ ...base, phase }), /MB\/s|dl\.phase\./)
      }
      const verifying = { ...base, phase: 'verifying', verification_total: 8, verification_checked: 3 }
      const html = render(verifying)
      assert.match(html, /aria-valuemax="8"/)
      assert.match(html, /aria-valuenow="3"/)
      assert.match(html, /width:37\.5%/)
      assert.match(html, /3\/8/)
      assert.match(render({ ...verifying, verification_checked: 0 }), /animate-pulse/)
      assert.match(render({ ...verifying, verification_checked: 8 }), /width:100%/)
      const paused = render({ ...verifying, paused: true })
      assert.match(paused, /width:37\.5%/)
      assert.match(paused, lang === 'zh' ? /已暂停/ : /Paused/)
      assert.doesNotMatch(paused, /MB\/s|animate-pulse/)
    }
  }
})

test('paused downloads always retain Resume even at the verification boundary', () => {
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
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


test('source quality batches use at most two simultaneous lookups', async () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { loadQualityBatch } = read('hooks/useSourceQuality.ts')
  const targets = Array.from({ length: 7 }, (_, index) => ({ id: String(index), source: 'apple_music', type: 'track' }))
  let active = 0, maximum = 0
  const completed = []
  await loadQualityBatch(targets, new AbortController().signal, async (target) => {
    active++; maximum = Math.max(maximum, active)
    await new Promise(resolve => setTimeout(resolve, 1))
    active--
    return { ...target, bit_depth: 24, sampling_rate: 192, quality_status: 'complete' }
  }, (target, value) => completed.push([target.id, value.quality_status]))
  assert.equal(maximum, 2)
  assert.equal(completed.length, 7)
})

test('hidden or replaced searches ignore late quality responses and stop scheduling', async () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { loadQualityBatch } = read('hooks/useSourceQuality.ts')
  const controller = new AbortController()
  const released = [], updates = [], requested = []
  const targets = ['first', 'second', 'third'].map(id => ({ id, source: 'apple_music', type: 'track' }))
  const promise = loadQualityBatch(targets, controller.signal, async (target) => {
    requested.push(target.id)
    return await new Promise(resolve => released.push(() => resolve({ ...target, quality_status: 'complete', bit_depth: 24, sampling_rate: 192 })))
  }, (...args) => updates.push(args))
  controller.abort()
  released.forEach(resolve => resolve())
  await promise
  assert.deepEqual(requested, ['first', 'second'])
  assert.equal(updates.length, 0)
})

test('failed source lookups stay unknown instead of inventing a maximum', async () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { loadQualityBatch, sourceQualityTags } = read('hooks/useSourceQuality.ts')
  let result
  await loadQualityBatch([{ id: '1', source: 'apple_music', type: 'track' }], new AbortController().signal,
    async () => { throw Error('offline') }, (_target, quality) => { result = quality })
  assert.equal(result.quality_status, 'unknown')
  assert.equal(result.bit_depth, null)
  assert.equal(sourceQualityTags(result, 'apple_music').length, 0)
})

test('partial source maxima and individual track badges are not presented as decoded files', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } }, 'zh')
  const { SourceQualityLine } = read('components/SearchResultCard.tsx')
  const Language = read('i18n.tsx').LanguageProvider
  const quality = { id: 'album', source: 'apple_music', type: 'album', quality_status: 'partial', bit_depth: 24, sampling_rate: 96, checked_tracks: 2, total_tracks: 10 }
  const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, { quality, source: 'apple_music', onRetry: () => {} })))
  assert.ok(markup.includes('ALAC 24-bit'))
  assert.ok(markup.includes('96 kHz'))
  assert.ok(markup.includes('已查到的最高音质'))
  assert.ok(markup.includes('已查 2/10 首'))
  assert.ok(markup.includes('重查音质'))
  assert.ok(markup.includes('完整文件解码在下载后验证'))
  const qobuz = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, {
    quality: { ...quality, type: 'track', source: 'qobuz', quality_status: 'complete', bit_depth: 16, sampling_rate: 44.1 }, source: 'qobuz', compact: true,
  })))
  assert.ok(qobuz.includes('FLAC 16-bit'))
  assert.ok(qobuz.includes('44.1 kHz'))
})

test('download preparation shows localized retries and safe provider errors', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { preparationText } = read('pages/DownloadsTab.tsx')
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const t = (key, args) => (translations[lang][key] || key).replace(/\{(\w+)\}/g, (_, k) => args[k])
    for (const [source, label] of [['apple_music', 'Apple Music'], ['qobuz', 'Qobuz']]) {
      const text = preparationText({ source, phase: 'reconnecting', reconnect_attempt: 2, reconnect_limit: 3 }, t)
      assert.ok(text.includes(label) && text.includes('2/3'))
      assert.match(text, lang === 'zh' ? /重新连接/ : /Reconnecting/)
    }
    for (const code of ['qobuz_connection', 'qobuz_catalog', 'qobuz_credentials_rejected']) {
      const message = preparationText({ source: 'qobuz', error_code: code, error: 'SECRET' }, t)
      assert.ok(message.includes('Qobuz') && !message.includes('SECRET'))
      if (lang === 'zh') assert.match(message, /[\u4e00-\u9fff]/)
    }
    assert.equal(preparationText({ source: 'qobuz', phase: 'retrying' }, t), undefined)
  }
})

test('verification counters are shared and prefer completed checks over the current index', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { verificationProgress } = read('pages/DownloadsTab.tsx')
  const progress = verificationProgress({ verification_checked: 3, verification_total: 10, verification_index: 4, verification_count: 10 })
  assert.equal(progress.checked, 3)
  assert.equal(progress.total, 10)
  assert.equal(verificationProgress({ verification_index: 4, verification_count: 10 }).checked, 4)
  assert.equal(verificationProgress({ verification_checked: 99, verification_total: 10 }).checked, 10)
  assert.equal(verificationProgress({}), null)
})

test('Apple quality labels switch ALAC and FLAC while preserving cap indices', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { appleQualityOptions } = read('pages/SettingsTab.tsx')
  const alac = appleQualityOptions(false), flac = appleQualityOptions(true)
  assert.equal(alac.length, 4)
  assert.equal(flac.length, 4)
  assert.equal(alac[3], 'AAC 256 kbps')
  assert.equal(flac[3], 'AAC 256 kbps')
  for (let index = 0; index < 3; index++) {
    assert.equal(alac[index].replace('ALAC', ''), flac[index].replace('FLAC', ''))
    assert.equal(alac.indexOf(alac[index]), flac.indexOf(flac[index]))
  }
  assert.equal(alac[2], 'ALAC 24-bit / 192 kHz')
  assert.equal(flac[2], 'FLAC 24-bit / 192 kHz')
  const source = fs.readFileSync(path.join(root, 'pages/SettingsTab.tsx'), 'utf8')
  assert.ok(!source.includes("label={t('set.quality')}"))
})

test('Apple quality menu lists AAC first without shifting stored quality values', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } }, lang)
    const { default: Settings, appleQualityOptions } = read('pages/SettingsTab.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    const labels = [...html.matchAll(/role="option"[\s\S]*?<span class="min-w-0 break-words">([^<]+)<\/span>/g)]
      .map(match => match[1]).filter(label => /^(AAC|ALAC) /.test(label))
    assert.deepEqual(labels, ['AAC 256 kbps', 'ALAC 16-bit / 44.1 kHz', 'ALAC 24-bit / 96 kHz', 'ALAC 24-bit / 192 kHz'])
    const stored = appleQualityOptions(false)
    assert.deepEqual(labels.map(label => stored.indexOf(label)), [3, 0, 1, 2])
  }
})

test('Apple login accepts a linked email or international phone without changing verification logic', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  assert.match(tr.en['apple.accountPlaceholder'], /phone number/i)
  assert.ok(tr.zh['apple.accountPlaceholder'].includes('手机号'))
  assert.match(tr.en['apple.accountPlaceholder'], /email/i)
  assert.match(tr.zh['apple.phoneHint'], /绑定的邮箱/)
  assert.equal(tr.en['apple.error.authentication_failed'], 'Apple Music authentication did not complete. See the error details and export diagnostics.')
  const source = fs.readFileSync(path.join(root, 'components/AppleLogin.tsx'), 'utf8')
  assert.ok(source.includes("username.startsWith('+') ? 'tel' : 'email'"))
  assert.ok(source.includes('autoComplete="one-time-code"'))
})


test('link mode only accepts recognized music links for the selected provider', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { linkSourceMismatch } = read('pages/SearchTab.tsx')
  assert.equal(linkSourceMismatch('https://music.apple.com/cn/album/test/123?i=456', 'qobuz'), 'apple_music')
  assert.equal(linkSourceMismatch('https://beta.music.apple.com/us/song/456', 'qobuz'), 'apple_music')
  assert.equal(linkSourceMismatch('https://open.qobuz.com/album/test', 'apple_music'), 'qobuz')
  assert.equal(linkSourceMismatch('https://www.qobuz.com/us-en/album/test', 'apple_music'), 'qobuz')
  assert.equal(linkSourceMismatch('https://music.apple.com/cn/song/456', 'apple_music'), null)
  assert.equal(linkSourceMismatch('https://play.qobuz.com/album/test', 'qobuz'), null)
  // Unknown/invalid URLs still reach the backend's existing safe validation.
  for (const url of ['https//music.apple.com/cn/song/1', 'https://unknown.invalid', 'https://music.apple.com.evil.invalid/song/1', 'https://music.apple.com@evil.invalid/song/1', 'ftp://music.apple.com/song/1']) {
    assert.equal(linkSourceMismatch(url, 'qobuz'), null)
  }
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(source.indexOf('const mismatch = linkSourceMismatch(urlInput, source)') < source.indexOf('apiFetch(`${API_BASE}/search/resolve`'))
  assert.ok(source.includes("if (mismatch) { setResolving(false); return }"))
  assert.ok(source.includes("if (itemSource !== source) { setMismatchedSource(itemSource); setError(''); return }"))
})

test('link labels and cross-provider guidance follow language and current platform', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  assert.equal(tr.zh['search.pasteLabel'], '粘贴 Qobuz 链接')
  assert.equal(tr.zh['search.pasteAppleLabel'], '粘贴 Apple Music 链接')
  assert.equal(tr.en['search.pasteAppleLabel'], 'Paste an Apple Music link')
  assert.ok(tr.zh['search.switchPlatform'].includes('请先切换到'))
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(source.includes("t(source === 'apple_music' ? 'search.pasteAppleLabel' : 'search.pasteLabel')"))
})


test('cross-provider guidance replaces every occurrence of the platform name', () => {
  const i18n = load('i18n.tsx', { localStorage: { getItem: () => 'zh' } })
  function Message() { return React.createElement('p', null, i18n.useI18n().t('search.switchPlatform', { platform: 'Apple Music' })) }
  const markup = renderToStaticMarkup(React.createElement(i18n.LanguageProvider, null, React.createElement(Message)))
  assert.ok(markup.includes('这是 Apple Music 链接，请先切换到 Apple Music。'))
  assert.ok(!markup.includes('{platform}'))
})


test('All searches paginate each category independently and stop exhausted categories', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { initialSearchCursors, searchPagePlan, nextSearchCursor, aggregateSearchPagination } = read('pages/SearchTab.tsx')
  const cursors = initialSearchCursors()
  const plain = value => JSON.parse(JSON.stringify(value))
  assert.deepEqual(plain(searchPagePlan('all', cursors, false)), [
    { kind: 'album', offset: 0 }, { kind: 'track', offset: 0 }, { kind: 'playlist', offset: 0 },
  ])
  cursors.album = nextSearchCursor(0, { results: Array(20), total: 45 })
  cursors.track = nextSearchCursor(0, { results: Array(17), total: 17 })
  cursors.playlist = nextSearchCursor(0, { results: Array(2), total: 3 })
  assert.deepEqual(plain(searchPagePlan('all', cursors, true)), [{ kind: 'album', offset: 20 }, { kind: 'playlist', offset: 2 }])
  assert.equal(aggregateSearchPagination('all', cursors).remaining, 26)
  cursors.album = nextSearchCursor(20, { results: Array(20), total: 45 })
  cursors.playlist = nextSearchCursor(2, { results: Array(1), total: 3 })
  assert.deepEqual(plain(searchPagePlan('all', cursors, true)), [{ kind: 'album', offset: 40 }])
  cursors.album = nextSearchCursor(40, { results: Array(5), total: 45 })
  assert.equal(searchPagePlan('all', cursors, true).length, 0)
  assert.equal(aggregateSearchPagination('all', cursors).hasMore, false)
  assert.equal(aggregateSearchPagination('all', cursors).remaining, 0)
  assert.deepEqual(plain(searchPagePlan('track', initialSearchCursors(), false)), [{ kind: 'track', offset: 0 }])
})

test('All search merging deduplicates identities without mixing sources or losing offsets', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { mergeSearchResults, nextSearchCursor, initialSearchCursors, aggregateSearchPagination } = read('pages/SearchTab.tsx')
  const album = { source: 'qobuz', type: 'album', id: 'same' }
  const merged = mergeSearchResults([album], [album, { ...album, type: 'track' }, { ...album, source: 'apple_music' }])
  assert.equal(merged.length, 3)
  assert.equal(nextSearchCursor(20, { results: [album, album], total: 40 }).offset, 22)
  const cursors = initialSearchCursors()
  cursors.album = nextSearchCursor(0, { results: [album], total: 2, total_is_estimate: true, has_more: true })
  cursors.track = nextSearchCursor(0, { results: [], total: 0, has_more: false })
  cursors.playlist = nextSearchCursor(0, { results: [], total: 0, has_more: false })
  assert.equal(aggregateSearchPagination('all', cursors).remaining, null)
  assert.equal(aggregateSearchPagination('all', cursors).hasMore, true)
  assert.equal(nextSearchCursor(0, { results: [], total: 100, has_more: true }).hasMore, false)
})

test('no-results guidance only belongs to the completed visible query and filter', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { showNoSearchResults } = read('pages/SearchTab.tsx')
  const input = { mode: 'search', query: 'missing', filter: 'all', source: 'apple_music',
    completed: { query: 'missing', filter: 'all', source: 'apple_music' }, resultCount: 0, loading: false, error: false }
  assert.equal(showNoSearchResults(input), true)
  for (const change of [{ completed: null }, { query: '' }, { query: '   ' }, { query: 'different' }, { filter: 'album' },
    { source: 'qobuz' }, { mode: 'url' }, { loading: true }, { error: true }, { resultCount: 1 }]) {
    assert.equal(showNoSearchResults({ ...input, ...change }), false, JSON.stringify(change))
  }
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  assert.equal(tr.zh['search.noResults'], '没有找到结果')
  assert.equal(tr.en['search.noResults'], 'No results found')
})

test('late search and link responses cannot update a replaced or aborted request', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { requestIsCurrent } = read('pages/SearchTab.tsx')
  const old = new AbortController(), next = new AbortController()
  assert.equal(requestIsCurrent(old, old), true)
  assert.equal(requestIsCurrent(old, next), false)
  old.abort()
  assert.equal(requestIsCurrent(old, old), false)
  assert.equal(requestIsCurrent(next, undefined), false)
})

test('replacement links clear old actionable results before resolve and retain abort guards', () => {
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  const resolve = source.slice(source.indexOf('  const handleResolve = async'), source.indexOf('  const runSearch = async'))
  assert.ok(resolve.indexOf('setUrlResults([])') < resolve.indexOf('apiFetch('))
  assert.ok(resolve.includes('signal: controller.signal'))
  assert.ok(resolve.includes('if (!current()) return'))
  assert.ok(resolve.includes('if (current()) setError('))
  assert.ok(source.includes('searchRequest.current?.abort(); resolveRequest.current?.abort()'))
})


test('mounted provider searches use distinct input ids with matching labels', () => {
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(source.includes('const inputId = `music-search-${source}`'))
  assert.ok(source.includes('htmlFor={inputId}'))
  assert.ok(source.includes('id={inputId}'))
  assert.ok(!source.includes('id="qobuz-search"'))
  assert.ok(!source.includes('htmlFor="qobuz-search"'))
  assert.notEqual(`music-search-${'qobuz'}`, `music-search-${'apple_music'}`)
})


test('Apple format changes remount only the quality control to invalidate stale native AX values', () => {
  const source = fs.readFileSync(path.join(root, 'pages/SettingsTab.tsx'), 'utf8')
  assert.ok(source.includes("<SettingsSelect key={appleFlac ? 'flac' : 'alac'} label={t('set.qualityCap')}"))
  assert.ok(source.includes('value={appleQualities[appleQuality] || appleQualities[2]}'))
  assert.ok(source.includes("old combobox value even after its visible label updates (#101)"))
  assert.ok(!source.includes("setAppleQuality(appleFlac"))
})


test('hidden mounted search tabs keep primary requests alive but pause optional quality polling', () => {
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(!source.includes('if (!active)'))
  assert.ok(!source.includes('}, [active])'))
  assert.ok(source.includes('useSourceQuality(uniqueQualityTargets, resultQualityActive, qualityScope)'))
  assert.ok(source.includes("const resultQualityActive = active && !(mode === 'search' && artistMode)"))
  assert.ok(source.includes('useEffect(() => () => { searchRequest.current?.abort(); resolveRequest.current?.abort() }, [])'))
  assert.ok(source.includes('const current = () => requestIsCurrent(controller, resolveRequest.current)'))
  assert.ok(source.includes('const current = () => requestIsCurrent(controller, searchRequest.current)'))
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { requestIsCurrent } = read('pages/SearchTab.tsx')
  const request = new AbortController()
  // Hiding a mounted tab does not replace or cancel the request identity.
  assert.equal(requestIsCurrent(request, request), true)
  request.abort()
  assert.equal(requestIsCurrent(request, request), false)
})


function losslessProposal(codec = 'alac') {
  return { proposal_id: 'proposal-private-id', eligible: true, reason_code: 'repeated_truncation', retry_scope: 'task',
    tracks: [
      { key: 'occurrence:0', id: 'same-id', title: 'First occurrence', from: { codec, bit_depth: 24, sample_rate: 192000 }, to: { codec, bit_depth: 24, sample_rate: 96000 } },
      { key: 'occurrence:2', id: 'same-id', title: 'Repeated occurrence', from: { codec, bit_depth: 24, sample_rate: 192000 }, to: { codec, bit_depth: 16, sample_rate: 44100 } },
    ] }
}

test('only an explicit backend eligibility hint enables lossless recovery', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { canOfferRecovery } = read('components/QualityRecovery.tsx')
  for (const error of ['CRC failed', 'network timeout', 'permission denied', 'disk full', 'repeated truncation']) {
    assert.equal(canOfferRecovery({ failure_id: 'f', error }), false)
    assert.equal(canOfferRecovery({ failure_id: 'f', recovery: { eligible: false }, error }), false)
  }
  assert.equal(canOfferRecovery({ recovery: { eligible: true } }), false)
  assert.equal(canOfferRecovery({ failure_id: 'f', recovery: { eligible: true } }), true)
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
  assert.ok(source.includes('canOfferRecovery(f) && <RecoveryAction'))
})

test('recovery previews use GET and keep duplicate playlist occurrence keys', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { fetchRecoveryProposal } = read('components/QualityRecovery.tsx')
  const calls = []
  const proposal = await fetchRecoveryProposal('failure/1', new AbortController().signal, async (url, init) => {
    calls.push({ url, init }); return { ok: true, json: async () => losslessProposal() }
  })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].init.method, 'GET')
  assert.ok(calls[0].url.endsWith('/download/failed/failure%2F1/recovery'))
  assert.equal(calls[0].init.body, undefined)
  assert.equal(proposal.tracks.length, 2)
  assert.equal(proposal.tracks[0].id, proposal.tracks[1].id)
  assert.notEqual(proposal.tracks[0].key, proposal.tracks[1].key)
})

test('cancelling a preview never submits a lower-quality download', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { RecoveryOperationGate, fetchRecoveryProposal } = read('components/QualityRecovery.tsx')
  const gate = new RecoveryOperationGate(), operation = gate.begin(), calls = []
  await fetchRecoveryProposal('f', operation.signal, async (_url, init) => {
    calls.push(init.method); return { ok: true, json: async () => losslessProposal() }
  })
  gate.cancel()
  assert.equal(operation.signal.aborted, true)
  assert.deepEqual(calls, ['GET'])
  const source = fs.readFileSync(path.join(root, 'components/QualityRecovery.tsx'), 'utf8')
  const cancel = source.slice(source.indexOf('  const cancel = () =>'), source.indexOf('  const preview = async'))
  assert.ok(!cancel.includes('confirmRecoveryProposal'))
  assert.ok(!cancel.includes('apiFetch'))
})

test('confirmed recovery posts only the reviewed proposal id and explicit consent', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { confirmRecoveryProposal } = read('components/QualityRecovery.tsx')
  for (const status of ['queued', 'already_queued']) {
    let sent
    const result = await confirmRecoveryProposal('f', 'reviewed-proposal', new AbortController().signal, async (url, init) => {
      sent = { url, init }; return { ok: true, json: async () => ({ status }) }
    })
    assert.equal(result, status)
    assert.equal(sent.init.method, 'POST')
    assert.ok(sent.url.endsWith('/download/failed/f/recover'))
    assert.deepEqual(JSON.parse(sent.init.body), { proposal_id: 'reviewed-proposal', confirmed: true })
  }
})

test('double clicks and cancelled late responses cannot acquire the recovery operation twice', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { RecoveryOperationGate } = read('components/QualityRecovery.tsx')
  const gate = new RecoveryOperationGate(), first = gate.begin()
  assert.ok(first)
  assert.equal(gate.begin(), null)
  gate.cancel()
  const second = gate.begin()
  assert.ok(second)
  assert.equal(gate.finish(first), false)
  assert.equal(gate.owns(first), false)
  assert.equal(gate.owns(second), true)
  assert.equal(gate.finish(second), true)
})

test('expired and context-changed recovery offers remain explicit safe failures', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { confirmRecoveryProposal, fetchRecoveryProposal } = read('components/QualityRecovery.tsx')
  for (const code of ['recovery_offer_expired', 'recovery_context_changed', 'recovery_not_confirmed', 'recovery_unavailable']) {
    await assert.rejects(confirmRecoveryProposal('f', 'p', new AbortController().signal, async () => ({ ok: false,
      json: async () => ({ detail: { code, message: 'Untrusted text must not be shown' } }) })), error => error.code === code)
  }
  await assert.rejects(fetchRecoveryProposal('f', new AbortController().signal, async () => ({ ok: true,
    json: async () => ({ eligible: false, reason_code: 'no_candidate' }) })), error => error.code === 'recovery_unavailable')
})

test('invalid or lossy recovery variants are not presented for confirmation', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { parseRecoveryProposal } = read('components/QualityRecovery.tsx')
  for (const codec of ['aac', 'mp3', 'unknown']) assert.throws(() => parseRecoveryProposal(losslessProposal(codec)), error => error.code === 'recovery_failed')
  const proposal = losslessProposal(); proposal.tracks[0].to.sample_rate = 0
  assert.throws(() => parseRecoveryProposal(proposal), error => error.code === 'recovery_failed')
})

test('recovery confirmation explains native specs, whole-task scope, and unchanged quality cap in both languages', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, lang)
    const { RecoveryConfirmation, parseRecoveryProposal } = read('components/QualityRecovery.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(RecoveryConfirmation, {
      proposal: parseRecoveryProposal(losslessProposal()), busy: false, disabled: false, onCancel: () => {}, onConfirm: () => {},
    })))
    assert.ok(markup.includes('ALAC 24-bit / 192 kHz'))
    assert.ok(markup.includes('ALAC 24-bit / 96 kHz'))
    assert.ok(markup.includes('ALAC 16-bit / 44.1 kHz'))
    assert.ok(markup.includes(lang === 'zh' ? '整个任务会重新排队' : 'The task will be queued again'))
    assert.ok(markup.includes(lang === 'zh' ? '其他曲目保持原来的规格' : 'other tracks keep their original quality'))
    assert.ok(markup.includes(lang === 'zh' ? '取消不会加入下载' : 'Cancelling queues nothing'))
    assert.ok(markup.includes(lang === 'zh' ? '不改变设置中的最高音质上限' : 'does not change your maximum-quality setting'))
  }
})

test('successful recoveries show exact native source transitions without claiming CD or FLAC conversion', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, 'zh')
  const { QualityRecoveries } = read('components/QualityRecovery.tsx')
  const Language = read('i18n.tsx').LanguageProvider
  const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(QualityRecoveries, { records: [
    { title: 'Recovered track', path: '/private/track.flac', from: { codec: 'alac', bit_depth: 24, sample_rate: 192000 },
      to: { codec: 'alac', bit_depth: 24, sample_rate: 96000 }, reason_code: 'original_audio_ambiguous', mode: 'confirmed' },
  ] })))
  assert.ok(markup.includes('ALAC 24-bit / 192 kHz'))
  assert.ok(markup.includes('ALAC 24-bit / 96 kHz'))
  assert.ok(markup.includes('经你确认'))
  assert.ok(markup.includes('最终输出格式和实际音质'))
  assert.ok(!markup.includes('CD'))
  assert.ok(!markup.includes('FLAC 24-bit'))
})


function qualityCardsFixture() {
  const target = (id, type, source = 'apple_music') => ({ id, type, source })
  return [
    { target: target('album-a', 'album'), visible: true, expanded: true,
      tracks: [target('child-a', 'track'), target('child-b', 'track')] },
    { target: target('album-b', 'album'), visible: true, expanded: true,
      tracks: [target('child-c', 'track')] },
    { target: target('playlist-c', 'playlist'), visible: true, expanded: true,
      tracks: [target('child-a', 'track')] },
  ]
}

async function executePlannedQualityRequests(lib, cards, authorized, cache, calls) {
  const targets = lib.planQualityTargets(cards, authorized)
  lib.seedQualityTargets(cache, targets)
  await lib.loadQualityBatch(lib.pendingQualityTargets(targets, cache), new AbortController().signal,
    async target => {
      // This fake request records the actual production plan/batch, not a
      // source-string assertion. Unauthorized items must never arrive here.
      calls.push({ source: target.source, type: target.type, id: target.id })
      return { ...target, quality_status: 'complete', bit_depth: 24, sampling_rate: 192,
        tracks: target.type === 'track' ? [] : [{ id: 'child-a', bit_depth: 16, sampling_rate: 44.1, quality_status: 'complete' }] }
    }, (target, value) => lib.cacheSourceQuality(cache, target, value))
}

test('AM collection search, expansion and scrolling send zero unauthorized quality requests', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const lib = read('hooks/useSourceQuality.ts'), cards = qualityCardsFixture(), cache = new Map(), calls = []
  await executePlannedQualityRequests(lib, cards, new Set(), cache, calls)
  await executePlannedQualityRequests(lib, cards.map(card => ({ ...card, visible: false, expanded: false })), new Set(), cache, calls)
  await executePlannedQualityRequests(lib, cards.map(card => ({ ...card, visible: true, expanded: true })), new Set(), cache, calls)
  assert.deepEqual(calls, [])
  assert.equal(cache.size, 0)
})

test('checking one AM collection cannot authorize sibling collections or individual children', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const lib = read('hooks/useSourceQuality.ts'), cards = qualityCardsFixture(), cache = new Map(), calls = []
  const scope = 'account-a', initial = { scope, keys: new Set() }
  const selected = lib.authorizeCollectionQuality(initial, scope, cards[0].target)
  assert.equal(lib.authorizeCollectionQuality(selected, scope, cards[0].target), selected)
  await executePlannedQualityRequests(lib, cards, lib.authorizedCollectionKeys(selected, scope), cache, calls)
  assert.deepEqual(calls, [{ source: 'apple_music', type: 'album', id: 'album-a' }])
  assert.equal(cache.get('apple_music:track:child-a').bit_depth, 16)
  assert.equal(cache.get('apple_music:track:child-a').sampling_rate, 44.1)
  // A finished result and its child snapshot are reused without another POST.
  await executePlannedQualityRequests(lib, cards, lib.authorizedCollectionKeys(selected, scope), cache, calls)
  assert.equal(calls.length, 1)
  assert.equal(lib.prepareQualityRetry(cache, cards[0].target), false)
  assert.equal(lib.authorizedCollectionKeys(selected, 'account-b').size, 0)
  await executePlannedQualityRequests(lib, cards, lib.authorizedCollectionKeys(selected, 'account-b'), new Map(), calls)
  assert.equal(calls.length, 1)
})

test('Qobuz automatic parent/child lookups and independent AM tracks remain automatic', async () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const lib = read('hooks/useSourceQuality.ts'), calls = [], cache = new Map()
  const cards = [...qualityCardsFixture(),
    { target: { source: 'apple_music', type: 'track', id: 'standalone' }, visible: true },
    { target: { source: 'qobuz', type: 'album', id: 'q-album' }, visible: true, expanded: true,
      tracks: [{ source: 'qobuz', type: 'track', id: 'q-child' }] },
  ]
  await executePlannedQualityRequests(lib, cards, new Set(), cache, calls)
  assert.deepEqual(calls, [
    { source: 'apple_music', type: 'track', id: 'standalone' },
    { source: 'qobuz', type: 'album', id: 'q-album' },
    { source: 'qobuz', type: 'track', id: 'q-child' },
  ])
})

test('manual collection retry resets a terminal failure only once while pending', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const lib = read('hooks/useSourceQuality.ts'), target = { source: 'apple_music', type: 'album', id: 'a' }, cache = new Map()
  cache.set(lib.qualityKey(target), lib.normalizeSourceQuality({ quality_status: 'unknown' }, target))
  assert.equal(lib.prepareQualityRetry(cache, target), true)
  assert.equal(lib.prepareQualityRetry(cache, target), false)
  assert.equal(cache.get(lib.qualityKey(target)).quality_status, 'pending')
})

test('highest-original caption is collection-only and unqueried AM children show no fake checking state', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { SourceQualityLine } = read('components/SearchResultCard.tsx'), Language = read('i18n.tsx').LanguageProvider
  for (const source of ['qobuz', 'apple_music']) {
    const quality = { id: 't', source, type: 'track', quality_status: 'complete', bit_depth: 24, sampling_rate: 96 }
    const track = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, { quality, source, mediaType: 'track' })))
    assert.ok(track.includes('24-bit'))
    assert.ok(track.includes('96 kHz'))
    assert.ok(!track.includes('Highest original quality'))
    const album = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, { quality: { ...quality, type: 'album' }, source, mediaType: 'album' })))
    assert.ok(album.includes('Highest original quality'))
  }
  const idleChild = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, { source: 'apple_music', mediaType: 'track', compact: true })))
  assert.equal(idleChild, '')
})

test('manual collection controls expose idle, progress, terminal retry and cached states', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { CollectionQualityControl } = read('components/SearchResultCard.tsx'), Language = read('i18n.tsx').LanguageProvider
  const render = props => renderToStaticMarkup(React.createElement(Language, null, React.createElement(CollectionQualityControl, { requested: false, onQuery: () => {}, ...props })))
  const idle = render({})
  assert.ok(idle.includes('Check highest quality'))
  assert.ok(!idle.includes('disabled=""'))
  const pending = render({ requested: true, quality: { quality_status: 'partial', checked_tracks: 3, total_tracks: 10 } })
  assert.ok(pending.includes('disabled=""'))
  assert.ok(pending.includes('aria-busy="true"'))
  assert.ok(pending.includes('3/10'))
  const cached = render({ requested: true, quality: { quality_status: 'complete' } })
  assert.ok(cached.includes('Cached'))
  assert.ok(cached.includes('disabled=""'))
  const retry = render({ requested: true, quality: { quality_status: 'unknown' } })
  assert.ok(retry.includes('Retry lookup'))
  assert.ok(!retry.includes('disabled=""'))
})

test('download scheduling defers only active Apple work, keeping progress and cache (#171)', () => {
  const read = componentLoader({})
  const { appleQualityWait } = read('pages/DownloadsTab.tsx')
  const { pendingQualityTargets, qualityKey } = read('hooks/useSourceQuality.ts')
  const item = { source: 'apple_music', status: 'downloading' }
  assert.equal(appleQualityWait([{ ...item, source: 'qobuz' }, { ...item, status: 'queued' }]), null)
  assert.equal(appleQualityWait([item]), 'downloading')
  assert.equal(appleQualityWait([{ ...item, paused: true }]), 'paused')
  assert.equal(appleQualityWait([{ ...item, status: 'paused' }]), 'paused')
  const targets = [
    { id: '1', source: 'apple_music', type: 'track', quality_status: 'pending' },
    { id: '2', source: 'apple_music', type: 'album', quality_status: 'partial', checked_tracks: 1, total_tracks: 4 },
    { id: '3', source: 'apple_music', type: 'playlist', quality_status: 'complete' },
    { id: '4', source: 'qobuz', type: 'track', quality_status: 'pending' },
  ]
  const cache = new Map(targets.map(row => [qualityKey(row), row]))
  const runnable = current => pendingQualityTargets(targets, cache, !!appleQualityWait(current)).map(row => row.id)
  assert.deepEqual(runnable([item]), ['4'])
  assert.deepEqual(runnable([{ ...item, paused: true }]), ['4'])
  for (const status of ['completed', 'failed', 'cancelled']) {
    assert.deepEqual(runnable([{ ...item, status }]), ['1', '2', '4'])
  }
  assert.equal(cache.get(qualityKey(targets[1])).checked_tracks, 1)
})

test('quality cards show waiting instead of a spinner and resume in both languages (#171)', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang)
    const { AppleQualityWaitContext } = read('hooks/useSourceQuality.ts')
    const { CollectionQualityControl, SourceQualityLine } = read('components/SearchResultCard.tsx')
    const quality = { source: 'apple_music', type: 'playlist', quality_status: 'partial', checked_tracks: 3, total_tracks: 9 }
    const render = (value, row = quality) => renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null,
      React.createElement(AppleQualityWaitContext.Provider, { value },
        React.createElement(SourceQualityLine, { source: row.source, quality: row }),
        row.type === 'playlist' && React.createElement(CollectionQualityControl, { requested: true, quality: row }))))
    const waiting = render('downloading')
    assert.ok(waiting.includes(lang === 'zh' ? '等待中' : 'Waiting'))
    assert.ok(waiting.includes('3/9') && !waiting.includes('animate-spin') && !waiting.includes('aria-busy="true"'))
    assert.ok(render('paused').includes(lang === 'zh' ? '下载已暂停' : 'Download paused'))
    assert.ok(render(null).includes('animate-spin'))
    assert.ok(render('downloading', { ...quality, quality_status: 'complete' }).includes(lang === 'zh' ? '已缓存' : 'Cached'))
    const track = { type: 'track', quality_status: 'pending' }
    const { __translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const tr = __translations[lang]
    assert.ok(render('downloading', { ...track, source: 'apple_music' }).includes('<span>' + tr['quality.waitForDownload'] + '</span>'))
    assert.ok(render('downloading', { ...track, source: 'qobuz' }).includes('<span>' + tr['quality.trackPending'] + '</span>'))
  }
})

test('selected navigation keeps white-on-purple labels and contrasting activity badges', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const TabBar = read('components/TabBar.tsx').default
  const icon = () => React.createElement('svg')
  const markup = renderToStaticMarkup(React.createElement(TabBar, {
    tabs: [{ key: 'search', label: 'Search', icon }, { key: 'downloads', label: 'Downloads', icon, badge: 2 }], active: 'downloads', onChange: () => {},
  }))
  assert.ok(markup.includes('selection-active'))
  assert.ok(markup.includes('bg-white text-purple'))
  const css = fs.readFileSync(path.join(root, 'index.css'), 'utf8')
  assert.ok(css.includes('.selection-active, .selection-active:enabled:hover'))
  assert.ok(css.includes('@apply border border-purple-hover bg-purple text-white shadow-sm'))
})


test('finished partial collections stop polling and allow an explicit retry', async () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const lib = read('hooks/useSourceQuality.ts'), cards = qualityCardsFixture(), cache = new Map(), calls = []
  const target = cards[0].target, key = lib.qualityKey(target), authorized = new Set([key])
  const partial = { ...target, quality_status: 'partial', bit_depth: 24, sampling_rate: 96, checked_tracks: 10, total_tracks: 10 }
  cache.set(key, partial)
  assert.equal(lib.qualityIsInProgress(partial), false)
  assert.equal(lib.qualityIsInProgress({ ...partial, checked_tracks: 3 }), true)
  await executePlannedQualityRequests(lib, cards, authorized, cache, calls)
  assert.equal(calls.length, 0)
  assert.equal(lib.prepareQualityRetry(cache, target), true)
  assert.equal(lib.prepareQualityRetry(cache, target), false)
  await executePlannedQualityRequests(lib, cards, authorized, cache, calls)
  assert.deepEqual(calls, [{ source: 'apple_music', type: 'album', id: 'album-a' }])
  const { CollectionQualityControl } = read('components/SearchResultCard.tsx'), Language = read('i18n.tsx').LanguageProvider
  const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(CollectionQualityControl, {
    quality: partial, requested: true, onQuery: () => {},
  })))
  assert.ok(markup.includes('Retry lookup'))
  assert.ok(!markup.includes('disabled=""'))
  assert.ok(!markup.includes('aria-busy="true"'))
})


function statusPayload({ qobuz = false, apple = false, state = 'not_needed', saved = false } = {}) {
  return { authenticated: qobuz || apple, providers: { qobuz: { authenticated: qobuz }, apple_music: { authenticated: apple } },
    apple_restore: { state, saved_session: saved } }
}

test('cold-start connection failures stay on startup until a real deadline, not a login error', () => {
  const lib = load('providers.tsx')
  let state = lib.createAccountStartup(0)
  for (const now of [0, 1, 2500, 10000, lib.BACKEND_START_TIMEOUT - 1]) {
    state = lib.reduceAccountStartup(state, { type: 'unavailable', now })
    assert.equal(lib.accountStartupView(state), 'startup')
    assert.equal(state.error, null)
  }
  state = lib.reduceAccountStartup(state, { type: 'tick', now: lib.BACKEND_START_TIMEOUT })
  assert.equal(lib.accountStartupView(state), 'error')
  assert.equal(state.error, 'backend_timeout')
  state = lib.reduceAccountStartup(state, { type: 'retry', now: lib.BACKEND_START_TIMEOUT + 1 })
  assert.equal(lib.accountStartupView(state), 'startup')
  assert.equal(state.error, null)
  assert.equal(lib.accountStartupDeadline(state), lib.BACKEND_START_TIMEOUT * 2 + 1)
})

test('AM-only saved restoration never selects Login while not_started or restoring', () => {
  const lib = load('providers.tsx')
  let state = lib.createAccountStartup(0)
  state = lib.reduceAccountStartup(state, { type: 'status', now: 10,
    status: lib.parseAccountStatus(statusPayload({ state: 'not_started', saved: true })) })
  assert.equal(lib.accountStartupView(state), 'startup')
  assert.equal(state.phase, 'restoring')
  state = lib.reduceAccountStartup(state, { type: 'status', now: 1000,
    status: lib.parseAccountStatus(statusPayload({ state: 'restoring', saved: true })) })
  assert.equal(state.restoreSince, 10)
  assert.equal(lib.accountStartupView(state), 'startup')
  state = lib.reduceAccountStartup(state, { type: 'status', now: 2000,
    status: lib.parseAccountStatus(statusPayload({ apple: true, state: 'complete', saved: true })) })
  assert.equal(lib.accountStartupView(state), 'main')
  assert.equal(lib.accountStartupDeadline(state), null)
})

test('a working Qobuz account bypasses pending Apple restoration immediately', () => {
  const lib = load('providers.tsx')
  const state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 2,
    status: lib.parseAccountStatus(statusPayload({ qobuz: true, state: 'restoring', saved: true })) })
  assert.equal(lib.accountStartupView(state), 'main')
  assert.equal(state.phase, 'ready')
  assert.equal(lib.accountStartupDeadline(state), null)
})

test('slow restoration is non-fatal and later backend status enters Main without another login request', () => {
  const lib = load('providers.tsx')
  let state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 100,
    status: lib.parseAccountStatus(statusPayload({ state: 'restoring', saved: true })) })
  state = lib.reduceAccountStartup(state, { type: 'tick', now: 100 + lib.APPLE_RESTORE_NOTICE })
  assert.equal(lib.accountStartupView(state), 'startup')
  assert.equal(state.error, null)
  assert.equal(state.restoreSlow, true)
  assert.equal(lib.accountStartupDeadline(state), null)
  state = lib.reduceAccountStartup(state, { type: 'status', now: 101 + lib.APPLE_RESTORE_NOTICE,
    status: lib.parseAccountStatus(statusPayload({ apple: true, state: 'complete', saved: true })) })
  assert.equal(lib.accountStartupView(state), 'main')
  assert.equal(state.error, null)
})

test('explicitly failed or absent saved sessions can enter Login without waiting', () => {
  const lib = load('providers.tsx')
  for (const payload of [statusPayload({ state: 'failed', saved: true }), statusPayload(), statusPayload({ state: 'not_started', saved: false })]) {
    const state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 10, status: lib.parseAccountStatus(payload) })
    assert.equal(lib.accountStartupView(state), 'login')
    assert.equal(state.reachable, true)
  }
})

test('Apple retry backoff remains restoring while Qobuz is usable independently', () => {
  const lib = load('providers.tsx')
  for (const qobuz of [false, true]) {
    const payload = statusPayload({ qobuz, state: 'restoring', saved: true })
    payload.apple_restore.code = 'runtime_health_failed'
    const state = lib.reduceAccountStartup(lib.createAccountStartup(0), {
      type: 'status', now: 100, status: lib.parseAccountStatus(payload),
    })
    assert.equal(lib.accountStartupView(state), qobuz ? 'main' : 'startup')
  }
})

test('Apple restore failure distinguishes temporary faults from required sign-in in both languages', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    for (const code of ['runtime_unavailable', 'authentication_failed', 'no_saved_session', 'subscription_required']) {
      const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, lang,
        { appleRestore: { state: 'failed', saved_session: true, code } })
      const Page = read('pages/LoginPage.tsx').default
      const Language = read('i18n.tsx').LanguageProvider
      const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Page)))
      const key = code === 'runtime_unavailable' ? 'startup.restoreFailed' : code === 'subscription_required'
        ? 'apple.error.subscription_required' : 'startup.signInRequired'
      assert.ok(html.includes(tr[lang][key]))
      const other = code === 'runtime_unavailable' ? 'startup.signInRequired' : 'startup.restoreFailed'
      assert.ok(!html.includes(tr[lang][other]))
    }
  }
})

test('a brief disconnect after reaching Login or Main preserves the existing view and account snapshot', () => {
  const lib = load('providers.tsx')
  for (const qobuz of [false, true]) {
    let state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 10,
      status: lib.parseAccountStatus(statusPayload({ qobuz })) })
    const view = lib.accountStartupView(state)
    state = lib.reduceAccountStartup(state, { type: 'unavailable', now: 20 })
    assert.equal(lib.accountStartupView(state), view)
    assert.equal(state.reachable, qobuz) // Only Main has a second live status feed.
    assert.equal(state.error, null)
  }
})

test('the status reader and startup reducer handle refused -> restoring -> authenticated without POSTs', async () => {
  const lib = load('providers.tsx'), calls = []
  const responses = [new Error('connection refused'), statusPayload({ state: 'restoring', saved: true }), statusPayload({ apple: true, state: 'complete', saved: true })]
  const views = []
  let state = lib.createAccountStartup(0)
  for (let index = 0; index < responses.length; index++) {
    try {
      const status = await lib.readAccountStatus(new AbortController().signal, async (url, init) => {
        calls.push({ url, method: init.method || 'GET' })
        if (responses[index] instanceof Error) throw responses[index]
        return { ok: true, json: async () => responses[index] }
      })
      state = lib.reduceAccountStartup(state, { type: 'status', status, now: index * 1000 })
    } catch { state = lib.reduceAccountStartup(state, { type: 'unavailable', now: index * 1000 }) }
    views.push(lib.accountStartupView(state))
  }
  assert.deepEqual(views, ['startup', 'startup', 'main'])
  assert.ok(calls.every(call => call.method === 'GET' && call.url.endsWith('/auth/status')))
})

test('malformed successful status responses cannot masquerade as logged-out readiness', async () => {
  const lib = load('providers.tsx')
  for (const value of [null, {}, [], { providers: {} }, { authenticated: false, apple_restore: { state: 'mystery', saved_session: true } }]) {
    await assert.rejects(lib.readAccountStatus(new AbortController().signal, async () => ({ ok: true, json: async () => value })))
  }
  assert.equal(lib.parseAccountStatus({ authenticated: true }).providers.qobuz.authenticated, true)
})

test('startup and timeout screens are bilingual global states without premature account forms', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, lang)
    const { StartupScreen } = read('App.tsx'), Language = read('i18n.tsx').LanguageProvider
    const render = props => renderToStaticMarkup(React.createElement(Language, null, React.createElement(StartupScreen, { restoring: false, error: null, onRetry: () => {}, ...props })))
    const connecting = render({})
    assert.ok(connecting.includes(lang === 'zh' ? '正在连接本机后端' : 'Connecting to the local backend'))
    assert.ok(!connecting.includes('role="alert"'))
    assert.ok(!connecting.includes('Sign in with Qobuz'))
    const restoring = render({ restoring: true })
    assert.ok(restoring.includes(lang === 'zh' ? '正在恢复已保存的 Apple Music 登录' : 'Restoring your saved Apple Music sign-in'))
    const timeout = render({ error: 'backend_timeout' })
    assert.ok(timeout.includes('role="alert"'))
    assert.ok(timeout.includes(lang === 'zh' ? '重新检查' : 'Check again'))
  }
})

test('a saved Apple restore failure selects Apple setup rather than a Qobuz backend warning', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, 'en', {
    appleRestore: { state: 'failed', saved_session: true },
  })
  const Login = read('pages/LoginPage.tsx').default, Language = read('i18n.tsx').LanguageProvider
  const markup = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Login)))
  assert.match(markup, /aria-pressed="true"[^>]*>Apple Music<\/button>/)
  assert.ok(markup.includes('The saved Apple Music session has not been restored'))
  assert.ok(!markup.includes('The local Qrip backend is temporarily unreachable'))
})

test('supported first-use setup offers imports only after capabilities are known', async () => {
  const view = appleInstallerComponent({ desktop: {} })
  assert.equal(view.button('Import Apple installer'), undefined)
  await view.flush()
  assert.ok(view.button('Import Apple installer'))
  assert.ok(view.button('Prepare / repair environment'))
  const advanced = view.nodes().find(node => node.type === 'details')
  assert.ok(advanced)
  assert.ok(view.text(advanced).includes('Import runtime bundle'))
  assert.ok(view.text(advanced).includes('Repair runtime resources'))
  assert.ok(view.text(advanced).includes('Apple components, virtual machines and saved sessions are kept'))
  view.unmount()
})


test('a backend arriving after the cold-start error clears it automatically without Retry', () => {
  const lib = load('providers.tsx')
  let state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'tick', now: lib.BACKEND_START_TIMEOUT })
  assert.equal(lib.accountStartupView(state), 'error')
  state = lib.reduceAccountStartup(state, { type: 'status', now: lib.BACKEND_START_TIMEOUT + 1,
    status: lib.parseAccountStatus(statusPayload()) })
  assert.equal(lib.accountStartupView(state), 'login')
  assert.equal(state.error, null)
  assert.equal(state.reachable, true)
})

// Exercise the production component's hooks, event handlers and IPC promises
// without opening an app, requesting an account or adding a DOM dependency.
function appleInstallerComponent({ desktop, qobuz, refresh = async () => {}, runtime = () => ({ state: 'needs_package', code: 'apple_package_required' }), lang = 'en', api, accountRestore, authenticated = false, freshLogin = false, component = 'components/AppleLogin.tsx', componentProps = {} } = {}) {
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const slots = [], effects = [], timers = new Map(), requests = []
  let cursor = 0, tree, dirty = true, disposed = false, lateWrites = 0, timerId = 0
  const hooks = {
    useId: () => 'test-component-id',
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { value: typeof initial === 'function' ? initial() : initial }
      return [slots[index].value, next => {
        if (disposed) { lateWrites++; return }
        slots[index].value = typeof next === 'function' ? next(slots[index].value) : next
        dirty = true
      }]
    },
    useRef(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { value: { current: initial } }
      return slots[index].value
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (!previous || !deps || deps.some((value, i) => !Object.is(value, previous.deps?.[i]))) {
        effects.push(() => { previous?.cleanup?.(); slots[index] = { deps, cleanup: effect() } })
      }
    },
  }
  const source = fs.readFileSync(path.join(root, component), 'utf8')
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true, target: ts.ScriptTarget.ES2020 } }).outputText
  const exports = {}
  vm.runInNewContext(code, { exports, require: name => {
    if (name === 'react') return { ...React, ...hooks }
    if (name === '../../electron/qobuz-session-diagnostics.cts') return load('../electron/qobuz-session-diagnostics.cts')
    if (name === '../namingTemplates') return load('namingTemplates.ts')
    if (name === '../runtimeDownload') return componentLoader({}, lang)('runtimeDownload.ts')
    if (name === './SettingsSelect') return componentLoader({}, lang)('components/SettingsSelect.tsx')
    if (name === './QobuzSessionDetails') return componentLoader({}, lang)('components/QobuzSessionDetails.tsx')
    if (name === './AppleSessionDetails') return componentLoader({}, lang)('components/AppleSessionDetails.tsx')
    if (name === '../appleSessionDiagnostics') return componentLoader({}, lang)('appleSessionDiagnostics.ts')
    if (name === '../api') return { API_BASE: 'http://127.0.0.1:8000', apiFetch: async (url, init) => {
      requests.push({ url: String(url), method: init?.method || 'GET' })
      if (api) return api(String(url), init)
      return { ok: true, json: async () => String(url).endsWith('/apple/challenge') ? { pending: false } : {
        can_prepare: true, can_acquire_installer: true, can_import_package: true, can_import_runtime: true, ...runtime(),
      } }
    } }
    if (name === '../i18n') return { useI18n: () => ({ lang, t: (key, vars) => {
      let text = translations[lang][key] || key
      for (const [key, value] of Object.entries(vars || {})) text = text.split(`{${key}}`).join(String(value))
      return text
    } }) }
    if (name === '../providers') return { useAccounts: () => ({ providers: { apple_music: { authenticated, fresh_login: freshLogin }, qobuz }, refresh, appleRestore: accountRestore }), appleRestorePending: load('providers.tsx').appleRestorePending }
    return require(name)
  }, window: { electronAPI: desktop }, console, Promise, AbortSignal,
  setTimeout: fn => { timers.set(++timerId, fn); return timerId }, clearTimeout: id => timers.delete(id) })
  function render() {
    if (disposed) return
    cursor = 0; dirty = false
    tree = exports.default(componentProps)
    while (effects.length) effects.shift()()
  }
  function nodes(value) {
    if (!arguments.length) value = tree
    if (Array.isArray(value)) return value.flatMap(item => nodes(item))
    if (!React.isValidElement(value)) return []
    return [value, ...nodes(value.props.children)]
  }
  function text(value) {
    if (!arguments.length) value = tree
    if (Array.isArray(value)) return value.map(item => text(item)).join('')
    if (typeof value === 'string' || typeof value === 'number') return String(value)
    return React.isValidElement(value) ? text(value.props.children) : ''
  }
  render()
  return {
    requests, nodes, text,
    get lateWrites() { return lateWrites },
    button(label) { return nodes().find(node => node.type === 'button' && text(node) === label) },
    async flush() { for (let i = 0; i < 15; i++) { await Promise.resolve(); if (dirty) render() } },
    setLang(value) { lang = value; render() },
    async poll() { const [id, fn] = timers.entries().next().value || []; if (fn) { timers.delete(id); await fn() }; await this.flush() },
    unmount() { for (const slot of slots) slot?.cleanup?.(); disposed = true },
  }
}

function deferredInstaller() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

test('pending Apple verification survives an unsupported poll and a desktop reload', async () => {
  const view = appleInstallerComponent({ desktop: {}, api: async url => ({ ok: true, json: async () =>
    url.endsWith('/apple/challenge') ? { challenge_id: 'synthetic-challenge', kind: 'two_factor' }
      : { state: 'unsupported', code: 'windows_setup_unverified' } }) })
  await view.flush()
  assert.ok(view.text().includes('Waiting for Apple verification'))
  assert.ok(view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'one-time-code'))
  assert.equal(view.button('Get installer & prepare'), undefined)
  assert.equal(view.button('Prepare / repair environment'), undefined)
  assert.ok(!view.text().includes('Local environment ready'), 'a pending challenge does not invent native readiness')
  const reads = view.requests.length
  await view.poll()
  assert.equal(view.requests.length, reads, 'runtime polling pauses while 2FA owns the native worker')
  view.unmount()
})

test('Apple login pauses health polling and exposes the code field before verification', async () => {
  const login = deferredInstaller()
  const response = value => ({ ok: true, json: async () => value })
  const view = appleInstallerComponent({ api: async (url, init) => {
    if (init?.method === 'POST') return login.promise
    return response(url.endsWith('/apple/challenge') ? { pending: false } : { state: 'ready' })
  } })
  await view.flush()
  for (const [autocomplete, value] of [['username', 'synthetic-account'], ['current-password', 'synthetic-password']]) {
    view.nodes().find(node => node.type === 'input' && node.props.autoComplete === autocomplete).props.onChange({ target: { value } })
  }
  await view.flush()
  view.nodes().find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
  await view.flush()
  assert.ok(view.text().includes('Signing in to Apple Music'))
  const reads = view.requests.length
  await view.poll()
  assert.equal(view.requests.length, reads)
  login.resolve(response({ challenge_id: 'synthetic-challenge', kind: 'two_factor' }))
  await view.flush()
  assert.ok(view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'one-time-code'))
  assert.equal(view.button('Verify and connect').props.disabled, true)
  assert.ok(!view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'current-password'))
  view.unmount()
})

test('an expired verification request restores sign-in instead of trapping an unusable code field', async () => {
  const view = appleInstallerComponent({ api: async (url, init) => ({
    ok: init?.method !== 'POST', json: async () => init?.method === 'POST'
      ? { detail: { code: 'invalid_challenge', message: 'never display raw native errors' } }
      : url.endsWith('/apple/challenge') ? { challenge_id: 'synthetic-challenge' } : { state: 'ready' },
  }) })
  await view.flush()
  view.nodes().find(node => node.type === 'input' && node.props.autoComplete === 'one-time-code').props.onChange({ target: { value: '000000' } })
  await view.flush()
  view.nodes().find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
  await view.flush()
  assert.ok(!view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'one-time-code'))
  assert.ok(view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'username'))
  assert.ok(view.text().includes('verification request has expired'))
  assert.ok(!view.text().includes('raw native errors'))
  view.unmount()
})

test('unsupported Windows hides acquisition and imports before any installer IPC', async () => {
  let acquired = 0
  const view = appleInstallerComponent({ desktop: { acquireAppleInstaller: () => { acquired++ } }, runtime: () => ({
    state: 'unsupported', code: 'windows_x64_required', runtime_kind: 'wsl2', can_prepare: false,
    can_acquire_installer: false, can_import_package: false, can_import_runtime: false,
  }) })
  await view.flush()
  assert.equal(view.button('Get installer & prepare'), undefined)
  assert.equal(view.button('Import Apple installer'), undefined)
  assert.equal(view.button('Prepare / repair environment').props.disabled, true)
  assert.equal(acquired, 0)
  assert.ok(view.text().includes('Windows 11 x64'))
  assert.ok(view.text().includes('19041'))
  view.unmount()
})

test('Windows system repair explains UAC and waits for an explicit action', async () => {
  const view = appleInstallerComponent({ runtime: () => ({ state: 'needs_admin', code: 'windows_prerequisites_required',
    runtime_kind: 'wsl2', can_prepare: true, can_system_prepare: true, can_acquire_installer: false, can_import_package: false, can_import_runtime: false }) })
  await view.flush()
  assert.ok(view.text().includes('Windows will ask for administrator permission'))
  assert.ok(view.text().includes('will not restart the computer automatically'))
  assert.ok(view.requests.every(request => request.method === 'GET'))
  assert.equal(view.button('Get installer & prepare'), undefined)
  view.button('Allow Windows setup / repair…').props.onClick()
  await view.flush()
  assert.equal(view.requests.filter(request => request.method === 'POST').length, 1)
  assert.ok(view.requests.find(request => request.method === 'POST').url.endsWith('/system-prepare'))
  view.unmount()
})

test('reboot can be deferred and is never requested by rendering the Windows step', async () => {
  let restarts = 0
  const view = appleInstallerComponent({ desktop: { restartForAppleRuntime: async () => { restarts++; return { code: 'cancelled' } } },
    runtime: () => ({ state: 'needs_reboot', code: 'windows_restart_required', runtime_kind: 'wsl2',
      can_prepare: true, can_acquire_installer: false, can_import_package: false, can_import_runtime: false }) })
  await view.flush()
  assert.equal(restarts, 0)
  assert.ok(view.text().includes('Choose a suitable time and save your work'))
  assert.ok(view.text().includes('Open Qrip after restarting to continue'))
  await view.button('Choose whether to restart now…').props.onClick()
  assert.equal(restarts, 1)
  view.unmount()
})

test('AAC download results show actual bitrate instead of lossless bit depth', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
  const { formatDownloadQuality } = read('pages/DownloadsTab.tsx')
  assert.equal(formatDownloadQuality({ codec: 'aac', bitrate: 256000, bit_depth: 16, sample_rate: 44100 }), 'AAC / 256 kbps / 44.1 kHz')
  assert.equal(formatDownloadQuality({ codec: 'alac', bit_depth: 24, sample_rate: 96000 }), 'ALAC / 24-bit / 96 kHz')
  assert.equal(formatDownloadQuality({ codec: 'aac', sample_rate: 44100 }), 'AAC / 44.1 kHz')
})

test('AAC guidance and unavailable lossless sources are distinguished in both languages', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const language of ['en', 'zh']) {
    assert.match(tr[language]['set.appleAacHint'], /256 kbps/)
    assert.match(tr[language]['quality.appleLosslessUnavailable'], /AAC/)
    for (const code of ['aac_unavailable', 'invalid_aac']) assert.ok(tr[language][`apple.error.${code}`])
  }
  const source = fs.readFileSync(path.join(root, 'pages/SettingsTab.tsx'), 'utf8')
  assert.ok(source.includes("disabled={appleQuality === 3}"))
  assert.ok(source.includes("if (index === 3) setAppleFlac(false)"))
  assert.ok(source.includes("appleQuality === 3 ? 'set.appleAacHint'"))
})

test('Apple maximum quality guidance includes original AAC without failure-driven downgrade', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } }, lang)
    const Settings = read('pages/SettingsTab.tsx').default
    const Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    assert.match(html, /ALAC.*AAC/)
    assert.match(html, lang === 'en' ? /if no ALAC fits/ : /没有符合上限的 ALAC/)
    assert.match(html, lang === 'en' ? /AAC stays in M4A/ : /AAC 仍保存为 M4A/)
  }
})


test('disabled FLAC switch is off, greyed and cannot be activated for AAC', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const Toggle = read('components/Toggle.tsx').default
  const html = renderToStaticMarkup(React.createElement(Toggle, { enabled: false, disabled: true, onChange: () => {}, labelledBy: 'flac', describedBy: 'hint' }))
  assert.match(html, /aria-checked="false"/)
  assert.match(html, /disabled=""/)
  assert.match(html, /disabled:opacity-50/)
})

test('confirmed AAC maximum shares the ALAC badge UI without invented bit depth or rate', () => {
  const readQuality = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { sourceQualityTags, cacheSourceQuality } = readQuality('hooks/useSourceQuality.ts')
  assert.deepEqual(Array.from(sourceQualityTags({ codec: 'aac', bit_depth: null, sampling_rate: null }, 'apple_music')), ['AAC'])
  const cache = new Map()
  const album = { id: 'album', source: 'apple_music', type: 'album' }
  cacheSourceQuality(cache, album, { ...album, codec: 'aac', quality_status: 'complete', tracks: [{ id: 'song', codec: 'aac', quality_status: 'complete' }] })
  assert.equal(cache.get('apple_music:track:song').codec, 'aac')
  assert.equal(cache.get('apple_music:track:song').quality_status, 'complete')
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } }, 'zh')
  const { SourceQualityLine } = read('components/SearchResultCard.tsx')
  const html = renderToStaticMarkup(React.createElement(SourceQualityLine, { source: 'apple_music', mediaType: 'album', quality: { codec: 'aac', quality_status: 'complete' } }))
  assert.match(html, /AAC/)
  assert.match(html, /quality.sourceMaximum/)
  assert.doesNotMatch(html, /选择 AAC|bit|kHz/)
})

test('Apple catalog shows AAC before quality lookup only when lossy stereo is declared', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } }, lang)
    const { catalogQualityTags } = read('pages/SearchTab.tsx')
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const t = key => tr[lang][key] || key
    for (const attrs of [{ audio_traits: ['lossy-stereo'] }, { audioTraits: ['lossy-stereo'] }]) {
      assert.deepEqual(Array.from(catalogQualityTags(attrs, 'apple_music', t)), ['AAC'])
    }
    assert.deepEqual(Array.from(catalogQualityTags({ audio_traits: ['lossy-stereo', 'lossless'] }, 'apple_music', t)), [t('apple.lossless')])
    assert.deepEqual(Array.from(catalogQualityTags({ audio_traits: ['lossy-stereo', 'hi-res-lossless'] }, 'apple_music', t)), [t('apple.lossless')])
    for (const attrs of [{}, { audio_traits: [] }, { audio_traits: ['atmos'] }, { audio_traits: 'lossy-stereo' }]) {
      assert.deepEqual(Array.from(catalogQualityTags(attrs, 'apple_music', t)), [])
    }
    assert.deepEqual(Array.from(catalogQualityTags({ audio_traits: ['lossy-stereo'] }, 'qobuz', t)), [])
    assert.deepEqual(Array.from(catalogQualityTags({ bit_depth: 24, sampling_rate: 96 }, 'qobuz', t)), ['FLAC 24-bit', '96 kHz'])
    const { SourceQualityLine } = read('components/SearchResultCard.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(SourceQualityLine, {
      source: 'apple_music', mediaType: 'album', fallbackTags: catalogQualityTags({ audio_traits: ['lossy-stereo'] }, 'apple_music', t),
    })))
    assert.match(html, /AAC/)
    assert.doesNotMatch(html, /最高原始音质|Highest original quality|kbps|kHz/)
  }
})

test('expanded Apple tracks retain catalog AAC badges without requesting collection quality', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const Card = read('components/SearchResultCard.tsx').default
  const html = renderToStaticMarkup(React.createElement(Card, {
    id: 'album', source: 'apple_music', type: 'album', title: 'Album', artist: 'Artist', meta: [], qualityTags: ['AAC'],
    expanded: true, tracks: [{ id: 'song', title: 'Song', artist: 'Artist', qualityTags: ['AAC'] }],
    manualCollectionQuality: true, collectionQualityRequested: false, onQueryCollectionQuality: () => {},
    onDownload: () => {}, onView: () => {}, onRetryTracks: () => {}, onTrackDownload: () => {},
  }))
  assert.equal((html.match(/>AAC</g) || []).length, 2)
  assert.doesNotMatch(html, /quality.sourceMaximum|quality.checkingShort/)
  const source = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(source.includes('qualityTags: catalogQualityTags(track, r.source, t)'))
})

test('partial completed-file cleanup keeps records and displays safe reasons in both languages', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, lang)
    const { CleanupNotice } = read('pages/DownloadsTab.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const reasons = ['active_download', 'file_changed', 'unsafe_path', 'snapshot_missing', 'delete_failed']
    const cleanup = { files: reasons.map((reason, index) => ({ path: `/music/Album/${index}.m4a`, status: 'retained', reason })),
      directories: [{ path: '/music/Album', status: 'failed', reason: 'private-untrusted-error' }] }
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(CleanupNotice, { cleanup })))
    for (const reason of reasons) assert.ok(html.includes(tr[lang][`dl.cleanup.${reason}`]))
    assert.doesNotMatch(html, /private-untrusted-error|\/music\//)
    assert.match(html, /0.m4a/)
    assert.equal(renderToStaticMarkup(React.createElement(CleanupNotice, { cleanup: { files: [{ path: 'done', status: 'deleted' }], directories: [] } })), '')
  }
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
  assert.ok(source.includes("if (result.status === 'cleared') setCompleted([])"))
  assert.ok(source.includes("else if (result.status === 'partial') setControlError('dl.clearPartial')"))
  assert.ok(source.includes('disabled={clearingCompleted}'))
})

test('system-browser failure is localized and all new diagnostic codes have paired translations', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const codes = ['dns_failed','proxy_failed','certificate_failed','network_failed','access_denied','storage_failed','renderer_failed','navigation_blocked','prepare_failed','browser_failed']
  for (const suffix of codes) for (const lang of ['en','zh']) assert.ok(tr[lang][`apple.error.installer_${suffix}`])
  const view = appleInstallerComponent({ desktop: { acquireAppleInstaller: async () => ({}), openAppleInstallerInBrowser: async () => { throw Error('private file path') } } })
  await view.flush(); await view.button('Open Apple Music download page').props.onClick(); await view.flush()
  assert.ok(view.text().includes(tr.en['apple.error.installer_browser_failed']))
  assert.ok(!view.text().includes('private file path'))
  view.unmount()
})

test('Apple download reports contain only bounded diagnostic fields, not queue records or titles', () => {
  const read = componentLoader({ qobuz: {}, apple_music: {} })
  const { buildDownloadFailureReport, sanitizeDownloadDiagnostic } = read('components/DownloadFailureDetails.tsx')
  const secret = 'private-account-cookie-signed-url'
  const value = { stage: 'selection', reason: 'http', attempt: 3, exceptions: [{ type: 'HTTPStatusError', http_status: 403, message: secret }],
    source: { codec: 'alac', sample_rate: 96000, bit_depth: 24, url: secret },
    actual: { codec: 'alac', sample_rate: 44100, bit_depth: 16 },
    license: { http_status: 200, apple_status: -1002, license: secret }, quality: 2, flac: true, path: secret }
  const report = buildDownloadFailureReport({ error_code: 'operation_failed', failure_diagnostic: value,
    token: secret, path: secret, title: secret, failed_tracks: [
      { id: '123', title: secret, code: 'operation_failed', diagnostic: value },
      { id: 'pl.u-private', code: secret, diagnostic: { stage: secret, exceptions: [{ type: secret }] } },
    ] }, '1.2.1')
  assert.doesNotMatch(report, /private|signed-url|cookie|pl\.u-/)
  const parsed = JSON.parse(report)
  assert.equal(parsed.app_version, '1.2.1')
  assert.equal(parsed.tracks[0].id, '123')
  assert.equal(parsed.tracks[0].diagnostic.exceptions[0].http_status, 403)
  assert.equal(parsed.tracks[1].diagnostic.exceptions[0].type, 'UnknownError')
  assert.equal(JSON.parse(buildDownloadFailureReport({ failed_tracks: Array(103).fill({ code: 'operation_failed' }) })).omitted_tracks, 3)
  assert.doesNotMatch(JSON.stringify(sanitizeDownloadDiagnostic({ stage: {}, reason: [], attempt: true,
    exceptions: Array(12).fill({ type: secret, http_status: Infinity }), actual: { codec: 'alac', sample_rate: '44100', bit_depth: 16 } })), /private|actual|Infinity/)
})

test('download error details show failed songs, stages, status, specs and copy control in both languages', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: {}, apple_music: {} }, lang)
    const Details = read('components/DownloadFailureDetails.tsx').default
    const Language = read('i18n.tsx').LanguageProvider
    const item = { error_code: 'collection_incomplete', failed_tracks: [
      { id: '1', title: 'Song one <safe>', code: 'operation_failed', diagnostic: { stage: 'selection', attempt: 3, reason: 'http',
        exceptions: [{ type: 'GamdlApiResponseError', http_status: 403 }], quality: 2, flac: true } },
      { id: '2', title: 'Song two', code: 'quality_mismatch', diagnostic: { stage: 'verification', attempt: 2, reason: 'unknown',
        source: { codec: 'alac', sample_rate: 96000, bit_depth: 24 }, actual: { codec: 'alac', sample_rate: 44100, bit_depth: 16 },
        limit: { codec: 'alac', sample_rate: 192000, bit_depth: 24 } } },
    ] }
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Details, { item })))
    assert.match(html, /Song one &lt;safe&gt;/)
    assert.match(html, /Song two/)
    assert.match(html, /HTTP 403/)
    assert.match(html, /GamdlApiResponseError/)
    assert.match(html, /96 kHz/)
    assert.match(html, /44\.1 kHz/)
    assert.match(html, lang === 'zh' ? /获取和选择音源/ : /Get and select audio sources/)
    assert.match(html, lang === 'zh' ? /复制脱敏错误报告/ : /Copy safe error report/)
    assert.doesNotMatch(html, /dl\.diagnostic\.|apple\.error\./)
  }
})

test('generic Apple failure summary uses the recorded stage and cause, while known codes keep their messages', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: {}, apple_music: {} }, lang)
    const { downloadFailureSummary } = read('components/DownloadFailureDetails.tsx')
    const t = (key, vars = {}) => (tr[lang][key] || key).replace(/\{(\w+)\}/g, (_, key) => String(vars[key]))
    const summary = downloadFailureSummary({ error_code: 'operation_failed', failure_diagnostic: { stage: 'publication', reason: 'permission' } }, t)
    assert.match(summary, lang === 'zh' ? /写入最终文件/ : /Publish output files/)
    assert.match(summary, lang === 'zh' ? /访问被拒绝/ : /access was denied/)
    assert.equal(downloadFailureSummary({ error_code: 'license_failed' }, t), tr[lang]['apple.error.license_failed'])
  }
})

test('copying download diagnostics uses the safe report and propagates clipboard failures for visible feedback', async () => {
  let text
  const read = componentLoader({ qobuz: {}, apple_music: {} }, 'en', {}, {
    window: { electronAPI: { appVersion: async () => '1.2.1' } }, navigator: { clipboard: { writeText: async value => { text = value } } },
  })
  await read('components/DownloadFailureDetails.tsx').copyDownloadFailureReport({ error_code: 'operation_failed', token: 'secret' })
  assert.equal(JSON.parse(text).app_version, '1.2.1')
  assert.doesNotMatch(text, /secret/)
  const denied = componentLoader({ qobuz: {}, apple_music: {} }, 'en', {}, {
    navigator: { clipboard: { writeText: async () => { throw Error('permission denied') } } },
  })
  await assert.rejects(denied('components/DownloadFailureDetails.tsx').copyDownloadFailureReport({}), /permission denied/)
})


test('download report button shows both successful copying and denied clipboard feedback', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) for (const denied of [false, true]) {
    let state = 'idle'
    const { default: Details } = load('components/DownloadFailureDetails.tsx', {
      require: name => {
        if (name === 'react') return { ...React, useState: () => [state, value => { state = value }] }
        if (name === '../i18n') return { useI18n: () => ({ t: key => tr[lang][key] || key }) }
        return require(name)
      },
      navigator: { clipboard: { writeText: async () => { if (denied) throw Error('private error') } } },
    })
    const tree = Details({ item: {} })
    const button = tree.props.children.find(child => child?.type === 'button')
    await button.props.onClick()
    const html = renderToStaticMarkup(Details({ item: {} }))
    assert.match(html, denied ? /role="alert"/ : /role="status"/)
    assert.ok(html.includes(tr[lang][denied ? 'dl.diagnostic.copyFailed' : 'dl.diagnostic.copied']))
    assert.doesNotMatch(html, /private error/)
  }
})


test('failed Windows component setup stays specific, exports and retries only on an explicit click', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const requests = []; let exports = 0
    const failure = { runtime_kind: 'wsl2', state: 'failed', code: 'windows_prerequisites_failed',
      can_prepare: true, can_system_prepare: true, can_acquire_installer: false, can_import_package: false }
    const view = appleInstallerComponent({ lang, runtime: () => failure,
      desktop: { exportDiagnostics: async () => { exports++; return { saved: true } } },
      api: async (url, init) => {
        requests.push({ url, method: init?.method || 'GET' })
        return { ok: true, json: async () => url.endsWith('/challenge') ? { pending: false } : failure }
      },
    })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes('windows_prerequisites_failed'))
    assert.ok(view.text().includes(tr[lang]['apple.runtime.windows_prerequisites_failed']))
    assert.equal(view.button(tr[lang]['apple.prepare']), undefined)
    assert.ok(!requests.some(row => row.method === 'POST'))
    await view.button(tr[lang]['apple.exportDiagnostics']).props.onClick(); await view.flush()
    assert.equal(exports, 1)
    await view.button(tr[lang]['apple.windows.retrySystem']).props.onClick(); await view.flush()
    assert.ok(requests.some(row => row.url.endsWith('/system-prepare') && row.method === 'POST'))
    view.unmount()
  }
})


test('manual sign-in failure displays its exact category, preserves safe details, and exports', async () => {
  let exported = 0
  const diagnostic = { operation: 'login', stage: 'native_auth', outcome: 'failed', code: 'session_login_failed',
    http_status: 502, native_code: 'authentication_failed', native: { callback_failure: 'unhandled_dialog', apple_error_code: -42 } }
  const view = appleInstallerComponent({ desktop: { exportDiagnostics: async () => { exported++; return { saved: true } } },
    runtime: () => ({ state: 'ready' }), api: async (url, init) => {
      if (url.endsWith('/apple/login')) return { ok: false, json: async () => ({ detail: { code: 'session_login_failed', session_diagnostic: diagnostic } }) }
      return { ok: true, json: async () => url.endsWith('/status') ? { state: 'ready' } : {} }
    } })
  await view.flush()
  view.nodes().find(n => n.type === 'input' && n.props.autoComplete === 'username').props.onChange({ target: { value: '+8612345678901' } })
  view.nodes().find(n => n.type === 'input' && n.props.autoComplete === 'current-password').props.onChange({ target: { value: 'synthetic' } })
  await view.flush()
  view.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await view.flush()
  assert.ok(view.text().includes('could not complete authentication'))
  assert.ok(!view.text().includes('check the password'))
  const details = view.nodes().find(n => n.props.value?.native_code === 'authentication_failed')
  assert.equal(details.props.value.http_status, 502)
  await view.button('Export safe diagnostics').props.onClick(); await view.flush()
  assert.equal(exported, 1)
  assert.ok(view.text().includes('Diagnostics saved'))
  view.unmount()
})

test('old sign-in diagnostic reload cannot overwrite a new failure and both languages show native details', async () => {
  const pending = deferredInstaller()
  const view = appleInstallerComponent({ desktop: {}, runtime: () => ({ state: 'ready' }), api: async url => {
    if (url.endsWith('/session-diagnostics')) return pending.promise
    if (url.endsWith('/apple/restore')) return { ok: false, json: async () => ({ detail: { code: 'session_timeout', session_diagnostic: { operation: 'restore', code: 'session_timeout', outcome: 'failed', stage: 'request' } } }) }
    return { ok: true, json: async () => ({ state: 'ready' }) }
  } })
  await view.flush(); await view.button('Restore saved sign-in').props.onClick(); await view.flush()
  pending.resolve({ ok: true, json: async () => ({ apple_session: { operation: 'login', outcome: 'failed', code: 'session_service_failed' } }) })
  await view.flush()
  assert.ok(view.text().includes('request timed out'))
  assert.ok(!view.text().includes('returned an error'))
  view.unmount()
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang), Details = read('components/AppleSessionDetails.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Details, { value: {
      operation: 'login', stage: 'native_auth', code: 'session_login_failed', http_status: 502, native_log: 'restart_required',
      native: { stage: 'callback_rejected', callback_failure: 'unhandled_dialog', apple_error_code: -42, message: 'private-secret' },
    } })))
    assert.match(html, /HTTP 502/)
    assert.match(html, /-42/)
    assert.match(html, lang === 'zh' ? /正常退出并重开/ : /normal Qrip quit and reopen/)
    assert.doesNotMatch(html, /private-secret|apple\.session\./)
  }
})

test('post-authentication validation details explain token stage and local gateway status in both languages', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang), Details = read('components/AppleSessionDetails.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Details, { value: {
      operation: 'login', stage: 'session_validation', code: 'session_validation_failed', http_status: 502,
      native_code: 'session_validation_music_json_invalid', validation_stage: 'music_token', validation_reason: 'json_invalid',
      password: 'private-secret', body: 'private-token',
    } })))
    assert.match(html, /session_validation_music_json_invalid/)
    assert.match(html, lang === 'zh' ? /获取音乐会话令牌/ : /Request music session token/)
    assert.match(html, lang === 'zh' ? /来自本地服务/ : /from the local service/)
    assert.match(html, lang === 'zh' ? /JSON 对象/ : /JSON object/)
    assert.doesNotMatch(html, /private-secret|private-token|apple\.session\./)
  }
})


test('installed WSL service errors explain activation failure without asking to reinstall components', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'failed',
      code: 'wsl_service_start_failed', can_prepare: true, can_system_prepare: false,
      can_acquire_installer: false, can_import_package: false }), desktop: {} })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_service_start_failed']))
    assert.ok(view.text().includes('wsl_service_start_failed'))
    assert.ok(view.button(tr[lang]['apple.prepare']))
    assert.equal(view.button(tr[lang]['apple.windows.retrySystem']), undefined)
    assert.equal(view.button(tr[lang]['apple.windows.authorize']), undefined)
    assert.equal(view.button(tr[lang]['apple.getInstaller']), undefined)
    for (const code of ['windows_starting_service', 'wsl_service_start_timeout', 'wsl_service_disabled',
      'wsl_service_access_denied', 'wsl_service_command_unavailable', 'wsl_service_missing'])
      assert.ok(tr[lang][`apple.runtime.${code}`])
    view.unmount()
  }
})

test('interrupted WSL setup explains preserved disks, offers explicit retry and exports in both languages', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const requests = []; let exported = 0
    const runtime = { runtime_kind: 'wsl2', state: 'failed', code: 'wsl_partial_import_needs_review',
      can_prepare: true, can_system_prepare: false, can_acquire_installer: true, can_import_package: true }
    const view = appleInstallerComponent({ lang, runtime: () => runtime,
      desktop: { exportDiagnostics: async () => { exported++; return { saved: true } } },
      api: async (url, init) => {
        requests.push({ url, method: init?.method || 'GET' })
        return { ok: true, json: async () => url.endsWith('/challenge') ? { pending: false } : runtime }
      } })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_partial_import_needs_review']))
    assert.ok(view.text().includes('wsl_partial_import_needs_review'))
    assert.equal(view.button(tr[lang]['apple.windows.authorize']), undefined)
    assert.ok(!requests.some(row => row.method === 'POST'))
    await view.button(tr[lang]['apple.exportDiagnostics']).props.onClick(); await view.flush()
    assert.equal(exported, 1)
    await view.button(tr[lang]['apple.prepare']).props.onClick(); await view.flush()
    assert.ok(requests.some(row => row.url.endsWith('/runtime/prepare') && row.method === 'POST'))
    for (const code of ['wsl_command_unavailable', 'wsl_partial_registration_missing', 'wsl_partial_guest_needs_review',
      'wsl_import_image_mismatch', 'wsl_guest_owner_mismatch', 'wsl_install_directory_mismatch'])
      assert.ok(tr[lang][`apple.runtime.${code}`])
    view.unmount()
  }
})


test('manual installer flow opens only the system browser and imports only a selected file', async () => {
  let opened = 0, acquired = 0, selected = 0
  const pending = deferredInstaller()
  let state = { state: 'needs_package', apple_package_present: false }
  const view = appleInstallerComponent({ runtime: () => state, desktop: {
    openAppleInstallerInBrowser: () => { opened++; return pending.promise },
    acquireAppleInstaller: () => { acquired++; throw Error('retired') },
    pickApplePackage: async () => { selected++; return '/fixture/AppleMusic.apkm' },
  }, api: async (url, init) => {
    if (url.endsWith('/import-package')) { state = { state: 'stopped', code: 'apple_package_verified', apple_package_present: true }; return { ok: true, json: async () => state } }
    return { ok: true, json: async () => url.endsWith('/status') ? { can_prepare: true, can_import_package: true, ...state } : {} }
  } })
  await view.flush()
  assert.equal(view.button('Get installer & prepare'), undefined)
  const link = view.button('Open Apple Music download page'); link.props.onClick(); link.props.onClick()
  await view.flush(); assert.equal(opened, 1); assert.equal(acquired, 0); assert.equal(selected, 0)
  pending.resolve({ code: 'installer_browser_opened' }); await view.flush()
  assert.ok(view.text().includes('Download the APK/APKM there'))
  assert.equal(selected, 0)
  await view.button('Import Apple installer').props.onClick(); await view.flush()
  assert.equal(selected, 1)
  assert.equal(view.button('Open Apple Music download page'), undefined)
  assert.ok(view.text().includes('no need to download it again'))
  assert.ok(view.button('Continue preparing environment'))
  view.unmount()
})

test('imported package stays available after failed preparation and polling without reopening any browser', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    let opened = 0, prepared = 0, exports = 0
    const status = { state: 'failed', code: 'wsl_guest_start_failed', runtime_kind: 'wsl2', apple_package_present: true,
      can_prepare: true, can_import_package: true }
    const view = appleInstallerComponent({ lang, runtime: () => status, desktop: {
      openAppleInstallerInBrowser: async () => { opened++; return { code: 'installer_browser_opened' } },
      exportDiagnostics: async () => { exports++; return { saved: true } },
    }, api: async (url, init) => {
      if (init?.method === 'POST') prepared++
      return { ok: true, json: async () => url.endsWith('/challenge') ? { pending: false } : status }
    } })
    await view.flush(); await view.poll()
    assert.equal(view.button(tr[lang]['apple.installer.openBrowser']), undefined)
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_guest_start_failed']))
    await view.button(tr[lang]['apple.continuePrepare']).props.onClick(); await view.flush()
    await view.button(tr[lang]['apple.exportDiagnostics']).props.onClick(); await view.flush()
    assert.equal(prepared, 1); assert.equal(exports, 1); assert.equal(opened, 0)
    view.unmount()
  }
})

test('cancelled or rejected manual imports never mark a package ready or begin preparation', async () => {
  let file = null
  const view = appleInstallerComponent({ desktop: { pickApplePackage: async () => file },
    api: async (url, init) => ({ ok: init?.method !== 'POST', json: async () => init?.method === 'POST'
      ? { detail: { code: 'invalid_apple_package' } } : { state: 'needs_package', can_import_package: true, can_prepare: true } }) })
  await view.flush(); await view.button('Import Apple installer').props.onClick(); await view.flush()
  assert.ok(!view.requests.some(row => row.method === 'POST'))
  file = '/fixture/invalid.apkm'
  await view.button('Import Apple installer').props.onClick(); await view.flush()
  assert.ok(view.text().includes('Choose the required Apple Music 3.6.0-beta'))
  assert.equal(view.button('Continue preparing environment'), undefined)
  assert.ok(!view.requests.some(row => row.url.endsWith('/prepare')))
  view.unmount()
})

test('unreadable old WSL storage explains preservation and still offers diagnostics in both languages', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    let exported = 0
    const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'failed',
      code: 'wsl_storage_inspection_failed', apple_package_present: true, can_prepare: true,
      can_import_package: true, can_system_prepare: false }), desktop: {
      exportDiagnostics: async () => { exported++; return { saved: true } },
    } })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_storage_inspection_failed']))
    assert.ok(view.button(tr[lang]['apple.continuePrepare']))
    assert.equal(view.button(tr[lang]['apple.installer.openBrowser']), undefined)
    await view.button(tr[lang]['apple.exportDiagnostics']).props.onClick(); await view.flush()
    assert.equal(exported, 1)
    view.unmount()
  }
})

test('Windows checking stays distinct from backend failure and never requests UAC by polling', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'checking',
      code: 'windows_checking', can_prepare: false, can_system_prepare: false, can_import_package: false }) })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.windows_checking']))
    assert.ok(!view.text().includes(tr[lang]['apple.runtime.backend_unavailable']))
    assert.equal(view.button(tr[lang]['apple.windows.authorize']), undefined)
    assert.ok(view.requests.every(r => r.method === 'GET'))
    view.unmount()
  }
})

test('Windows control timeout separates a non-elevated recheck from explicit component repair', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'failed',
      code: 'wsl_service_start_timeout', can_prepare: true, can_system_prepare: true,
      can_import_package: false, apple_package_present: true }) })
    await view.flush()
    assert.ok(view.text().includes(tr[lang]['apple.windows.uacPurpose']))
    assert.ok(!view.text().includes('3.0.5'))
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_service_start_timeout']))
    view.button(tr[lang]['apple.windows.recheck']).props.onClick(); await view.flush()
    assert.equal(view.requests.filter(r => r.method === 'POST' && r.url.endsWith('/prepare')).length, 1)
    assert.equal(view.requests.filter(r => r.method === 'POST' && r.url.endsWith('/system-prepare')).length, 0)
    view.button(tr[lang]['apple.windows.retrySystem']).props.onClick(); await view.flush()
    assert.equal(view.requests.filter(r => r.method === 'POST' && r.url.endsWith('/system-prepare')).length, 1)
    view.unmount()
  }
})

test('failed post-repair check stops repeat authorization and offers explicit restart, recheck and export', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    let restarts = 0, exports = 0
    const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'failed',
      code: 'wsl_repair_restart_required', can_prepare: true, can_system_prepare: false,
      can_import_package: false, apple_package_present: true }), desktop: {
      restartForAppleRuntime: async () => { restarts++; return { code: 'cancelled' } },
      exportDiagnostics: async () => { exports++; return { saved: true } },
    } })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.wsl_repair_restart_required']))
    assert.ok(view.text().includes(tr[lang]['apple.windows.repairRestartHint']))
    assert.equal(view.button(tr[lang]['apple.windows.authorize']), undefined)
    assert.equal(view.button(tr[lang]['apple.windows.retrySystem']), undefined)
    assert.equal(restarts, 0)
    view.button(tr[lang]['apple.windows.recheck']).props.onClick(); await view.flush()
    assert.ok(view.requests.filter(r => r.method === 'POST').every(r => r.url.endsWith('/prepare')))
    await view.button(tr[lang]['apple.exportDiagnostics']).props.onClick(); await view.flush()
    assert.equal(exports, 1)
    await view.button(tr[lang]['apple.windows.restart']).props.onClick(); await view.flush()
    assert.equal(restarts, 1)
    view.unmount()
  }
})

test('Windows setup has no experimental notice and never requests authorization automatically', async () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    assert.equal(tr[lang]['apple.windows.experimentalTitle'], undefined)
    assert.equal(tr[lang]['apple.windows.experimentalHint'], undefined)
    for (const support of ['win10_experimental', 'win11']) {
      const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'wsl2', state: 'needs_admin',
        code: 'windows_prerequisites_required', windows_support: support, can_prepare: true,
        can_system_prepare: true, can_import_package: false }), desktop: {} })
      await view.flush(); await view.poll()
      assert.ok(!view.nodes().some(node => node.props.role === 'note'))
      assert.equal(view.requests.filter(row => row.method === 'POST').length, 0)
      assert.ok(view.button(tr[lang]['apple.windows.authorize']))
      view.unmount()
    }
    assert.match(tr[lang]['apple.runtime.windows_x64_required'], /19041/)
  }
})

test('completed verification with failed session attachment unlocks explicit restore without resending credentials', async () => {
  const posts = []
  const view = appleInstallerComponent({ desktop: {}, api: async (url, init) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: JSON.parse(init.body || '{}') })
      return { ok: url.endsWith('/apple/restore'), json: async () => url.endsWith('/apple/restore')
        ? { authenticated: true } : { detail: { code: 'session_connect_failed', session_diagnostic: {
          operation: 'challenge', stage: 'connect', outcome: 'failed', code: 'session_connect_failed', http_status: 200,
          connect_step: 'account_validation', connect_service: 'apple_music', connect_http_status: 502,
        } } } }
    }
    return { ok: true, json: async () => url.endsWith('/apple/challenge') ? { challenge_id: 'synthetic-challenge' } : { state: 'ready' } }
  } })
  await view.flush()
  assert.equal(view.button('Restore saved sign-in').props.disabled, true)
  view.nodes().find(n => n.type === 'input' && n.props.autoComplete === 'one-time-code').props.onChange({ target: { value: '123456' } })
  await view.flush(); view.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await view.flush()
  assert.ok(!view.nodes().some(n => n.type === 'input' && n.props.autoComplete === 'one-time-code'))
  const restore = view.button('Retry session connection')
  assert.equal(restore.props.disabled, false)
  await restore.props.onClick(); await view.flush()
  assert.equal(posts.length, 2)
  assert.ok(posts[0].url.endsWith('/apple/challenge'))
  assert.ok(posts[1].url.endsWith('/apple/restore'))
  assert.deepEqual(posts[1].body, {})
  view.unmount()
})

test('an incorrect verification code keeps the active challenge and restore remains disabled', async () => {
  const view = appleInstallerComponent({ desktop: {}, api: async (url, init) => ({ ok: init?.method !== 'POST', json: async () =>
    init?.method === 'POST' ? { detail: { code: 'invalid_code', session_diagnostic: {
      operation: 'challenge', stage: 'request', outcome: 'failed', code: 'invalid_code', http_status: 400,
    } } } : url.endsWith('/apple/challenge') ? { challenge_id: 'synthetic-challenge' } : { state: 'ready' } }) })
  await view.flush()
  view.nodes().find(n => n.type === 'input' && n.props.autoComplete === 'one-time-code').props.onChange({ target: { value: '123456' } })
  await view.flush(); view.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await view.flush()
  assert.ok(view.nodes().some(n => n.type === 'input' && n.props.autoComplete === 'one-time-code'))
  assert.equal(view.button('Restore saved sign-in').props.disabled, true)
  view.unmount()
})

test('connect diagnostics preserve fixed substeps and separate login/local/upstream statuses in both languages', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang)
    const { sanitizeSessionDiagnostic } = read('appleSessionDiagnostics.ts')
    const value = { operation: 'login', stage: 'connect', code: 'session_connect_failed', http_status: 200,
      connect_step: 'credentials', connect_service: 'wrapper', connect_http_status: 502, token: 'private-secret', url: 'private-secret' }
    const safe = sanitizeSessionDiagnostic(value)
    assert.equal(safe.connect_step, 'credentials')
    assert.equal(safe.connect_http_status, 502)
    assert.equal(safe.connect_service, 'wrapper')
    const markup = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(read('components/AppleSessionDetails.tsx').default, { value })))
    assert.ok(markup.includes('502') && markup.includes('200'))
    assert.ok(markup.includes(lang === 'en' ? 'local Wrapper' : '本机 Wrapper'))
    assert.ok(!markup.includes('private-secret'))
    assert.equal(sanitizeSessionDiagnostic({ ...value, connect_step: 'private-secret', connect_service: 'private-secret', connect_http_status: true }).connect_step, undefined)
  }
})

test('switching accounts opens a blank Apple form without a saved login action (#170)', async () => {
  const view = appleInstallerComponent({ desktop: {}, freshLogin: true, runtime: () => ({ state: 'ready' }) })
  await view.flush()
  assert.equal(view.button('Restore saved sign-in'), undefined)
  for (const field of ['username', 'current-password']) {
    assert.equal(view.nodes().find(n => n.type === 'input' && n.props.autoComplete === field).props.value, '')
  }
  view.unmount()
  const requests = []
  const connected = appleInstallerComponent({ desktop: {}, authenticated: true, api: async url => {
    requests.push(url)
    return { ok: true, json: async () => ({ state: 'ready' }) }
  } })
  await connected.flush()
  assert.ok(!requests.some(url => url.endsWith('/apple/challenge') || url.endsWith('/apple/session-diagnostics')))
  connected.unmount()
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false, fresh_login: true } }, lang)
    const login = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(read('pages/LoginPage.tsx').default)))
    assert.match(login, /aria-pressed="true"[^>]*>Apple Music/)
  }
})

test('an existing native account requires an explicit restore click and never silently switches accounts', async () => {
  const posts=[]
  const view=appleInstallerComponent({ desktop:{}, api:async (url,init)=>{
    if(init?.method==='POST'){
      posts.push(url)
      return {ok:false,json:async()=>({detail:{code:'session_already_authenticated',session_diagnostic:{operation:'login',stage:'request',code:'session_already_authenticated',native_code:'already_authenticated',http_status:409}}})}
    }
    return {ok:true,json:async()=>url.endsWith('/apple/challenge')?{pending:false}:{state:'ready'}}
  }})
  await view.flush()
  view.nodes().find(n=>n.type==='input'&&n.props.autoComplete==='username').props.onChange({target:{value:'synthetic-other-account'}})
  view.nodes().find(n=>n.type==='input'&&n.props.autoComplete==='current-password').props.onChange({target:{value:'synthetic-password'}})
  await view.flush();view.nodes().find(n=>n.type==='form').props.onSubmit({preventDefault(){}});await view.flush()
  assert.ok(view.text().includes('does not switch to the account you just entered'))
  assert.equal(view.button('Restore saved sign-in').props.disabled,false)
  assert.equal(posts.length,1);assert.ok(posts[0].endsWith('/apple/login'))
  view.unmount()
})

test('a late old challenge lookup cannot relock restore after session attachment fails', async () => {
  const pending=deferredInstaller()
  const view=appleInstallerComponent({desktop:{},api:async (url,init)=>{
    if(url.endsWith('/apple/challenge')&&!init?.method)return pending.promise
    if(url.endsWith('/apple/login'))return {ok:false,json:async()=>({detail:{code:'session_connect_failed',session_diagnostic:{operation:'login',stage:'connect',code:'session_connect_failed',http_status:200}}})}
    return {ok:true,json:async()=>({state:'ready'})}
  }})
  await view.flush()
  view.nodes().find(n=>n.type==='input'&&n.props.autoComplete==='username').props.onChange({target:{value:'synthetic'}})
  view.nodes().find(n=>n.type==='input'&&n.props.autoComplete==='current-password').props.onChange({target:{value:'synthetic'}})
  await view.flush();view.nodes().find(n=>n.type==='form').props.onSubmit({preventDefault(){}});await view.flush()
  pending.resolve({ok:true,json:async()=>({challenge_id:'expired-synthetic'})});await view.flush()
  assert.ok(!view.nodes().some(n=>n.type==='input'&&n.props.autoComplete==='one-time-code'))
  assert.equal(view.button('Retry session connection').props.disabled,false)
  view.unmount()
})

test('a missing WSL record offers inspection and requires a separate confirmation before recovery', async () => {
  const posts=[]
  const view=appleInstallerComponent({desktop:{},lang:'zh',api:async (url,init)=>{
    if(init?.method==='POST'){
      posts.push({url,body:JSON.parse(init.body||'{}')})
      return {ok:true,json:async()=>url.endsWith('/recovery/check')?{recovery_id:'a'.repeat(64)}:{state:'ready',code:'runtime_ready',runtime_kind:'wsl2'}}
    }
    return {ok:true,json:async()=>url.endsWith('/apple/challenge')?{pending:false}:{state:'failed',code:'wsl_owner_conflict',runtime_kind:'wsl2',can_prepare:true}}
  }})
  await view.flush();assert.equal(posts.length,0)
  const check=view.button('检查并找回已有环境');assert.ok(check)
  await check.props.onClick();await view.flush();assert.equal(posts.length,1)
  const confirm=view.button('确认找回并检查连接');assert.equal(confirm.props.disabled,true)
  view.nodes().find(n=>n.type==='input'&&n.props.type==='checkbox').props.onChange({target:{checked:true}});await view.flush()
  await view.button('确认找回并检查连接').props.onClick();await view.flush()
  assert.equal(posts.length,2);assert.equal(posts[1].body.confirmed,true);assert.equal(posts[1].body.recovery_id,'a'.repeat(64))
  assert.ok(view.text().includes('旧环境登记已恢复'))
  assert.ok(!view.nodes().some(n=>n.type==='input'&&n.props.type==='checkbox'))
  view.unmount()
})

test('failed or cancelled environment inspection never confirms or sends private candidate fields', async () => {
  for(const lang of ['en','zh']){
    const {__translations:tr}=load('i18n.tsx',{},'\nexport const __translations = translations;')
    const posts=[];let fail=false
    const view=appleInstallerComponent({desktop:{},lang,api:async(url,init)=>{
      if(init?.method==='POST'){
        posts.push({url,body:JSON.parse(init.body||'{}')})
        return {ok:!fail,json:async()=>fail?{detail:{code:'wsl_recovery_components_mismatch',owner:'private-secret'}}:{recovery_id:'a'.repeat(64),owner:'private-secret',path:'private-secret'}}
      }
      return {ok:true,json:async()=>url.endsWith('/apple/challenge')?{pending:false}:{state:'failed',code:'wsl_owner_conflict',runtime_kind:'wsl2',can_prepare:true}}
    }})
    await view.flush();await view.button(tr[lang]['apple.windows.recovery.check']).props.onClick();await view.flush()
    assert.ok(!view.text().includes('private-secret'));assert.equal(view.button(tr[lang]['apple.windows.recovery.confirm']).props.disabled,true)
    await view.button(tr[lang]['apple.cancel']).props.onClick();await view.flush();assert.equal(posts.length,1)
    fail=true;await view.button(tr[lang]['apple.windows.recovery.check']).props.onClick();await view.flush()
    assert.equal(view.button(tr[lang]['apple.windows.recovery.confirm']),undefined)
    assert.ok(view.text().includes(tr[lang]['apple.error.wsl_recovery_components_mismatch']))
    assert.ok(posts.every(p=>p.url.endsWith('/recovery/check')));assert.ok(!JSON.stringify(posts).includes('private-secret'))
    view.unmount()
  }
})

test('native drag strip is decorative and limited to Electron on macOS', () => {
  for (const [electron, userAgent, visible] of [[true, 'Macintosh', true], [false, 'Macintosh', false], [true, 'Windows NT', false], [true, 'Linux', false]]) {
    const { default: WindowDragRegion } = load('components/WindowDragRegion.tsx', {
      window: electron ? { electronAPI: {} } : {}, navigator: { userAgent },
    })
    const markup = renderToStaticMarkup(React.createElement(WindowDragRegion))
    assert.equal(markup.includes('native-window-drag'), visible)
    if (visible) {
      assert.match(markup, /aria-hidden="true"/)
      assert.ok(!markup.includes('tabindex'))
    }
  }
})

test('one shared drag strip survives startup, login and main screen transitions', () => {
  const source = fs.readFileSync(path.join(root, 'App.tsx'), 'utf8')
  assert.equal((source.match(/<WindowDragRegion\s*\/>/g) || []).length, 1)
  assert.ok(source.indexOf('<WindowDragRegion') < source.indexOf('<AccountsProvider>'))
  const css = fs.readFileSync(path.join(root, 'index.css'), 'utf8')
  assert.match(css, /\.native-window-drag\s*\{[^}]*position:\s*fixed;[^}]*height:\s*32px;[^}]*-webkit-app-region:\s*drag;/s)
  assert.match(css, /\.native-window-controls\s*\{[^}]*-webkit-app-region:\s*no-drag;/s)
  for (const file of ['App.tsx', 'pages/LoginPage.tsx']) {
    assert.match(fs.readFileSync(path.join(root, file), 'utf8'), /role="group"[^\n]*native-window-controls/)
  }
})


test('temporary Apple restore failure explains scheduled retry without asking for credentials', () => {
  for (const lang of ['en', 'zh']) {
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, lang,
      { appleRestore: { state: 'failed', saved_session: true, code: 'runtime_health_failed', retry_pending: true } })
    const Page = read('pages/LoginPage.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Page)))
    assert.ok(tr[lang]['startup.restoreRetrying'])
    assert.ok(html.includes(tr[lang]['startup.restoreRetrying']))
    assert.ok(!html.includes(tr[lang]['startup.signInRequired']))
  }
})

test('automatic restore diagnostics preserve only allowlisted steps, attempts and recovery fields', () => {
  const { sanitizeSessionDiagnostic } = load('appleSessionDiagnostics.ts')
  const input = { operation: 'restore', code: 'session_restore_failed', stage: 'runtime_prepare', outcome: 'recovered',
    automatic: true, attempt: 4, restore_code: 'runtime_health_failed', password: 'private-secret', body: 'private-token' }
  const safe = sanitizeSessionDiagnostic(input)
  assert.equal(safe?.automatic, true)
  assert.equal(safe?.attempt, 4)
  assert.equal(safe?.outcome, 'recovered')
  assert.equal(safe?.restore_code, 'runtime_health_failed')
  assert.doesNotMatch(JSON.stringify(safe), /private/)
  const unknown = sanitizeSessionDiagnostic({ ...input, attempt: '4', restore_code: 'private-secret', automatic: 'true' })
  assert.ok(!('attempt' in unknown)); assert.ok(!('automatic' in unknown)); assert.ok(!('restore_code' in unknown))
})


test('automatic restore detail labels are translated and recovered records are not shown as new failures', async () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang), Details = read('components/AppleSessionDetails.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const diagnostic = { operation: 'restore', code: 'session_restore_failed', stage: 'runtime_prepare', outcome: 'failed',
      automatic: true, attempt: 4, restore_code: 'runtime_health_failed', password: 'private-secret' }
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Details, { value: diagnostic })))
    assert.match(html, /runtime_health_failed/)
    assert.match(html, lang === 'zh' ? /自动恢复会话/ : /Automatic session restore/)
    assert.doesNotMatch(html, /apple\.session\.|private-secret/)
    const view = appleInstallerComponent({ lang, runtime: () => ({ state: 'ready' }), api: async url => {
      if (url.endsWith('/session-diagnostics')) return { ok: true, json: async () => ({ apple_session: { ...diagnostic, outcome: 'recovered' } }) }
    } })
    await view.flush()
    assert.ok(!view.text().includes('runtime_health_failed'))
    view.unmount()
  }
})

test('expired Apple session remains in main for recovery but never claims downloadable access', () => {
  const lib=load('providers.tsx')
  const parsed=lib.parseAccountStatus({providers:{qobuz:{authenticated:false},apple_music:{authenticated:false,session_recovery_required:true}},apple_restore:{state:'failed',saved_session:true,code:'session_restore_required'}})
  const state=lib.reduceAccountStartup(lib.createAccountStartup(0),{type:'status',status:parsed,now:1})
  assert.equal(lib.accountStartupView(state),'main')
  assert.equal(state.providers.apple_music.authenticated,false)
  const source=fs.readFileSync(path.join(root,'App.tsx'),'utf8')
  assert.ok(source.includes('providers.apple_music.session_recovery_required'))
})

test('both languages expose recovery without logout when Apple authentication has expired', () => {
  for(const lang of ['en','zh']){
    const read=componentLoader({qobuz:{authenticated:true},apple_music:{authenticated:false,session_recovery_required:true}},lang)
    const Language=read('i18n.tsx').LanguageProvider
    const html=renderToStaticMarkup(React.createElement(Language,null,React.createElement(read('pages/SettingsTab.tsx').default)))
    assert.ok(html.includes(lang==='en'?'Session needs recovery':'会话需要恢复'))
    assert.ok(html.includes(lang==='en'?'Checking the local environment':'正在检查本机环境'), 'The saved-session form is mounted automatically; its restore button appears after readiness')
    const apple=html.slice(html.indexOf('Apple Music',html.indexOf(lang==='en'?'Accounts':'账号')))
    assert.ok(!apple.slice(0,apple.indexOf('</section>')).includes(lang==='en'?'Signed in · Ready to download':'已登录 · 可下载'))
  }
})

test('download-expiry diagnostics remain translated and contain no untrusted text', () => {
  for(const lang of ['en','zh']){
    const read=componentLoader({},lang),Language=read('i18n.tsx').LanguageProvider
    const value={operation:'download',stage:'download',code:'session_restore_required',outcome:'failed',http_status:403,native_code:'authentication_required',token:'private-secret'}
    const safe=read('appleSessionDiagnostics.ts').sanitizeSessionDiagnostic(value)
    assert.equal(safe.operation,'download');assert.equal(safe.code,'session_restore_required');assert.ok(!JSON.stringify(safe).includes('private-secret'))
    const html=renderToStaticMarkup(React.createElement(Language,null,React.createElement(read('components/AppleSessionDetails.tsx').default,{value})))
    assert.ok(html.includes(lang==='en'?'Audio download session check':'下载音频时检查会话'))
    assert.ok(html.includes('403')&&html.includes('authentication_required'))
    assert.ok(!html.includes('private-secret'))
  }
})

test('corrupt recovery flags cannot keep an unauthenticated user in main', () => {
  const lib=load('providers.tsx')
  for(const value of ['true',1,{},[]]){
    assert.throws(()=>lib.parseAccountStatus({providers:{qobuz:{authenticated:false},apple_music:{authenticated:false,session_recovery_required:value}}}))
  }
})

test('restoration of a saved account never sends logout, password or a verification code', async () => {
  const posts=[]
  const view=appleInstallerComponent({desktop:{},runtime:()=>({state:'ready'}),api:async (url,init)=>{
    if(init?.method==='POST'){posts.push({url,body:init.body});return {ok:true,json:async()=>({authenticated:true})}}
    return {ok:true,json:async()=>url.endsWith('/apple/challenge')?{pending:false}:{state:'ready'}}
  }})
  await view.flush()
  assert.equal(view.button('Restore saved sign-in').props.disabled,false)
  await view.button('Restore saved sign-in').props.onClick();await view.flush()
  assert.equal(posts.length,1);assert.ok(posts[0].url.endsWith('/apple/restore'));assert.equal(posts[0].body,undefined)
  view.unmount()
})

test('session lifecycle history keeps bounded restart and restore evidence but no private input', () => {
  const { sanitizeSessionLifecycle } = load('appleSessionDiagnostics.ts')
  const events = Array.from({ length: 80 }, (_, i) => ({ event: 'account_status', sequence: i + 1,
    timestamp_ms: 1000 + i, elapsed_ms: i, authenticated: false, saved_session: true, restore_state: 'failed',
    code: 'runtime_unavailable', connect_step: 'account_validation', connect_service: 'apple_music', connect_http_status: 502,
    account: 'private-secret', service: { observation: 'available', runtime_kind: 'lima',
      main_pid: 44, children: [{ pid: 45, started_ticks: 99, command: 'private-secret' }], environment: 'private-secret' } }))
  const safe = sanitizeSessionLifecycle({ schema_version: 1, events })
  assert.equal(safe.events.length, 64)
  assert.equal(safe.events[0].sequence, 17)
  assert.equal(safe.events.at(-1).saved_session, true)
  assert.equal(safe.events.at(-1).connect_step, 'account_validation')
  assert.equal(safe.events.at(-1).connect_http_status, 502)
  assert.deepEqual(JSON.parse(JSON.stringify(safe.events[0].service.children)), [{ pid: 45, started_ticks: 99 }])
  assert.doesNotMatch(JSON.stringify(safe), /private/)
  assert.equal(sanitizeSessionLifecycle({ events: 'private-secret' }), undefined)
  const invalid = sanitizeSessionLifecycle({ schema_version: 1, events: [{ event: 'backend_started', sequence: true, timestamp_ms: 1, elapsed_ms: 1 }] })
  assert.equal(invalid.events.length, 0)
})

test('existing-environment recovery is shared by Win10 and Win11 without experiment-only wording', async () => {
  for (const support of ['win10_experimental', 'win11']) {
    for (const lang of ['en', 'zh']) {
      const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
      const view = appleInstallerComponent({ desktop: {}, lang, runtime: () => ({ runtime_kind: 'wsl2',
        state: 'failed', code: 'wsl_owner_conflict', windows_support: support, can_prepare: true }) })
      await view.flush()
      assert.ok(view.button(tr[lang]['apple.windows.recovery.check']))
      assert.ok(!view.nodes().some(node => node.props.role === 'note'))
      assert.doesNotMatch(tr[lang]['apple.windows.recovery.consent'], /experimental|实验/)
      assert.doesNotMatch(tr[lang]['apple.windows.recovery.checked'], /experimental|实验/)
      assert.equal(view.requests.filter(row => row.method === 'POST').length, 0)
      view.unmount()
    }
  }
})

test('Mac first-boot and recovery messages distinguish dependencies, share and service errors in both languages', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    for (const code of ['runtime_waiting_guest_boot', 'runtime_recovering_share', 'runtime_guest_boot_incomplete',
      'runtime_shared_assets_failed', 'runtime_guest_install_failed', 'runtime_service_start_failed']) {
      assert.ok(tr[lang]['apple.runtime.' + code])
      const view = appleInstallerComponent({ lang, runtime: () => ({ runtime_kind: 'lima', state: 'failed', code,
        can_prepare: true, apple_package_present: true }), desktop: {} })
      await view.flush()
      assert.ok(view.text().includes(tr[lang]['apple.runtime.' + code]))
      assert.equal(view.requests.filter(row => row.method === 'POST').length, 0)
      view.unmount()
    }
  }
})

test('exhausted native busy waits show a specific bilingual message and safe copied error', () => {
  const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: true } })
  const { downloadFailureSummary, buildDownloadFailureReport } = read('components/DownloadFailureDetails.tsx')
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const item = { error_code: 'runtime_busy', failure_diagnostic: { stage: 'transfer', attempt: 1, reason: 'timeout',
    exceptions: [{ type: 'WorkerBusyTimeout', service: 'wrapper', operation: 'wrapper_context', http_status: 503,
      bridge_code: 'worker_busy', bridge_retryable: true, bridge_restart_required: false, message: 'private-secret' }] } }
  for (const language of ['en', 'zh']) {
    const message = downloadFailureSummary(item, key => tr[language][key] || key)
    assert.equal(message, tr[language]['apple.error.runtime_busy'])
    assert.ok(message)
    assert.doesNotMatch(message, /apple\.error\./)
  }
  const report = JSON.parse(buildDownloadFailureReport(item, '1.2.3-test.1'))
  assert.equal(report.code, 'runtime_busy')
  assert.equal(report.diagnostic.exceptions[0].type, 'WorkerBusyTimeout')
  assert.equal(report.diagnostic.exceptions[0].bridge_code, 'worker_busy')
  assert.doesNotMatch(JSON.stringify(report), /private-secret/)
})

test('worker contention history survives frontend sanitization with fixed labels only', () => {
  const { sanitizeSessionLifecycle: sanitize } = load('appleSessionDiagnostics.ts')
  const value = { schema_version: 1, events: [{ event: 'worker_request', sequence: 1, timestamp_ms: 2, elapsed_ms: 3,
    worker_operation: 'context', worker_state: 'completed', worker_busy_retries: 2, worker_elapsed_ms: 100,
    worker_wait_ms: 90, worker_blocking_operation: 'session', uri: 'private-secret', password: 'private-secret' }] }
  const row = sanitize(value).events[0]
  assert.equal(row.worker_operation, 'context')
  assert.equal(row.worker_busy_retries, 2)
  assert.equal(row.worker_blocking_operation, 'session')
  assert.doesNotMatch(JSON.stringify(row), /private-secret/)
  const invalid = sanitize({ ...value, events: [{ ...value.events[0], worker_operation: 'private-secret',
    worker_state: [], worker_blocking_operation: 'private-secret', worker_busy_retries: true, worker_wait_ms: -1 }] }).events[0]
  for (const key of ['worker_operation', 'worker_state', 'worker_blocking_operation', 'worker_busy_retries', 'worker_wait_ms']) assert.equal(invalid[key], undefined)
})

test('both providers share a persisted 1–5 parallel-track selector with clear scope', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, lang)
    const { default: Settings, PARALLEL_TRACK_CHOICES } = read('pages/SettingsTab.tsx')
    assert.deepEqual(Array.from(PARALLEL_TRACK_CHOICES), [1, 2, 3, 4, 5])
    const Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    assert.match(html, lang === 'zh' ? /最大并行歌曲数/ : /Maximum parallel tracks/)
    assert.match(html, lang === 'zh' ? /当前任务/ : /current task/)
    assert.match(html, /Qobuz/); assert.match(html, /Apple Music/)
  }
  const source = fs.readFileSync(path.join(root, 'pages/SettingsTab.tsx'), 'utf8')
  assert.ok(source.includes("parallel.select(Number(value), count => update('max_parallel_tracks', count), readParallelLimit)"))
  assert.ok(source.includes('PARALLEL_TRACK_CHOICES.includes(d.max_parallel_tracks)'))
})

test('parallel progress labels count finished tracks and expose active workers in both languages', () => {
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
  assert.ok(source.includes('d.tracks_downloaded || 0'))
  assert.ok(source.includes("t('dl.parallelActive')"))
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) assert.ok(tr[lang]['dl.parallelActive'].includes('{count}'))
})

test('artist releases sort edition dates, partial years and unknown dates without mutating input', () => {
  const { visibleReleases } = load('artistCatalog.ts')
  const release = (id, year, title = id, release_type = 'album') => ({ id, year, title, release_type })
  const rows = [release('old', '1993-01-01'), release('new', '2026-10-01'), release('unknown', ''),
    release('year', '2005'), release('broken', '2026-02-30'), release('single', '2026-10-02', 'Single', 'single')]
  const ids = result => Array.from(result, row => row.id)
  const newest = visibleReleases(rows, 'all', 'newest'), oldest = visibleReleases(rows, 'all', 'oldest')
  assert.deepEqual(ids(newest).slice(0, 4), ['single', 'new', 'year', 'old'])
  assert.deepEqual(ids(oldest).slice(0, 4), ['old', 'year', 'new', 'single'])
  assert.deepEqual(ids(newest).slice(-2), ids(oldest).slice(-2))
  assert.equal(rows[0].id, 'old')
  assert.equal(visibleReleases(rows, 'single', 'newest').length, 1)
  assert.equal(visibleReleases(rows, 'album', 'newest').length, 5)
})

test('artist release classification comes from providers, not title suffixes or number of tracks', () => {
  const { visibleReleases } = load('artistCatalog.ts')
  const rows = [{ id: '1', title: 'Label - Single', tracks_count: 1, release_type: 'album' },
    { id: '2', title: 'Full length', tracks_count: 20, release_type: 'single' },
    { id: '3', title: 'Unknown - EP', tracks_count: 2, release_type: 'other' }]
  assert.equal(visibleReleases(rows, 'single', 'newest')[0].id, '2')
  assert.equal(visibleReleases(rows, 'album', 'newest')[0].id, '1')
  assert.equal(visibleReleases(rows, 'all', 'newest').length, 3)
})

test('artist catalogs reject incomplete lists, wrong identities and foreign providers', () => {
  const { parseArtistCatalog } = load('artistCatalog.ts')
  const artist = { id: '123', source: 'qobuz', type: 'artist', title: 'Artist' }
  const row = { id: 'abc', source: 'qobuz', type: 'album', title: 'Release', artist: 'Artist', release_type: 'single' }
  const payload = { artist, results: [row], total: 1, complete: true }
  assert.equal(parseArtistCatalog(payload, 'qobuz', '123').results.length, 1)
  for (const change of [{ complete: false }, { total: 2 }, { artist: { ...artist, id: '999' } },
    { results: [{ ...row, source: 'apple_music' }] }, { results: [{ ...row, type: 'track' }] },
    { results: [{ ...row, release_type: 'guessed' }] }, { results: [{ ...row, id: '../x' }] }]) {
    assert.throws(() => parseArtistCatalog({ ...payload, ...change }, 'qobuz', '123'))
  }
  assert.equal(parseArtistCatalog({ ...payload, results: [row, row], total: 2 }, 'qobuz', '123').results.length, 1)
})

test('artist selected downloads are an intersection with the current visible sorted list', () => {
  const { selectedReleases } = load('artistCatalog.ts')
  const rows = [{ id: 'b' }, { id: 'a' }]
  assert.deepEqual(Array.from(selectedReleases(rows, new Set(['hidden', 'a', 'b'])), row => row.id), ['b', 'a'])
  assert.equal(selectedReleases(rows, new Set()).length, 0)
})

test('artist batch responses preserve per-release status and reject reordered or missing rows', () => {
  const { parseBatchResult } = load('artistCatalog.ts')
  const ids = ['1', '2', '3'], results = ids.map((id, i) => ({ id, status: ['queued', 'already_queued', 'failed'][i] }))
  const result = parseBatchResult({ results }, ids)
  assert.equal(result.queued, 1); assert.equal(result.skipped, 1)
  assert.deepEqual(Array.from(result.failed), ['3'])
  assert.throws(() => parseBatchResult({ results: results.slice().reverse() }, ids))
  assert.throws(() => parseBatchResult({ results: [] }, ids))
  assert.throws(() => parseBatchResult({ results: results.map(row => ({ ...row, status: 'other' })) }, ids))
})

test('artist browser retains the original search shell and uses the settings dropdown', () => {
  const source = fs.readFileSync(path.join(root, 'components/ArtistBrowser.tsx'), 'utf8')
  const search = fs.readFileSync(path.join(root, 'pages/SearchTab.tsx'), 'utf8')
  assert.ok(search.includes("t('artist.filter')"))
  assert.ok(search.includes('setArtistMode(false)'))
  assert.ok(source.includes("import SettingsSelect from './SettingsSelect'"))
  assert.ok(!source.includes('<select'))
  assert.ok(source.includes('<SearchResultCard'))
  assert.ok(source.includes('selected={selected.has(row.id)}'))
  assert.ok(source.includes('selectAll.current.indeterminate = partlySelected'))
  assert.ok(source.includes('if (value !== filter) setSelected(new Set())'))
  assert.ok(source.includes('parseArtistCatalog(data, source, entry.id)'))
  assert.ok(source.includes('parseBatchResult(data, ids)'))
  assert.ok(source.includes('for (const id of result.failed) next.add(id)'))
  assert.ok(source.includes('key={scope}'))
  assert.ok(source.includes('catalogScope(props.source, account)'))
  assert.ok(source.includes("onRetryQuality={source === 'qobuz' ? () => retry(row) : undefined}"))
})

test('search artist links use distinct provider ids, never split a band name or link playlist owners', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, 'zh')
  const Card = read('components/SearchResultCard.tsx').default, Language = read('i18n.tsx').LanguageProvider
  const artist = { id: '11', source: 'apple_music', type: 'artist', title: 'One & Two' }
  const props = { id: '42', source: 'apple_music', title: 'Release', artist: artist.title, type: 'album',
    artists: [artist], meta: [], qualityTags: [], onOpenArtist() {}, onDownload() {}, onView() {}, onRetryTracks() {}, onTrackDownload() {} }
  const render = extra => renderToStaticMarkup(React.createElement(Language, null, React.createElement(Card, { ...props, ...extra })))
  const count = html => (html.match(/查看艺人：/g) || []).length
  assert.equal(count(render({})), 1)
  assert.equal(count(render({ type: 'track', artists: [artist, { ...artist, id: '12' }] })), 2)
  assert.equal(count(render({ artists: undefined })), 1)
  assert.equal(count(render({ type: 'playlist' })), 0)
  assert.equal(count(render({ onOpenArtist: undefined })), 0)
  assert.equal(count(render({ artist: 'Unknown', artists: [] })), 0)
  assert.equal(count(render({ type: 'playlist', tracks: [{ id: '3', title: 'T', artist: 'Name' }], expanded: true })), 1)
})

test('artist targets cannot link a foreign artist or treat a malformed item as an id', () => {
  const { artistTargets } = load('artistCatalog.ts')
  const artist = { id: '11', source: 'qobuz', type: 'artist', title: 'Artist' }
  const row = { id: 'ABC', type: 'album', artist: 'Band & Friends', artists: [artist] }
  assert.equal(artistTargets(row, 'qobuz')[0].artist.id, '11')
  assert.equal(artistTargets({ ...row, id: '345' }, 'apple_music')[0].artist, undefined)
  assert.equal(artistTargets({ ...row, id: '../1' }, 'qobuz').length, 0)
  assert.equal(artistTargets({ ...row, type: 'playlist' }, 'qobuz').length, 0)
  assert.equal(artistTargets({ ...row, artists: [{ ...artist, id: '0' }] }, 'qobuz')[0].name, row.artist)
  assert.equal(artistTargets({ ...row, artists: [artist, artist] }, 'qobuz').length, 1)
})

test('artist selections add optional accessible checkboxes without changing ordinary cards', () => {
  const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: true } }, 'zh')
  const Card = read('components/SearchResultCard.tsx').default, Language = read('i18n.tsx').LanguageProvider
  const props = { title: 'Release', artist: 'Artist', type: 'album', meta: [], qualityTags: [], onDownload() {}, onView() {}, onRetryTracks() {}, onTrackDownload() {} }
  const render = extra => renderToStaticMarkup(React.createElement(Language, null, React.createElement(Card, { ...props, ...extra })))
  assert.ok(!render({}).includes('type="checkbox"'))
  const html = render({ selected: true, onSelectionChange() {}, typeLabel: '单曲 / EP' })
  assert.match(html, /type="checkbox"/)
  assert.match(html, /aria-label="选择《Release》"/)
  assert.match(html, /checked/)
  assert.match(html, /单曲 \/ EP/)
})

test('download controls retain only the three queue-wide buttons in both languages', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({}, language)
    const Controls = read('components/DownloadControls.tsx').default
    const Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Controls,
      { items: [{ status: 'downloading' }, { status: 'queued' }], failedCount: 1, busy: false, onAction() {} })))
    for (const text of language === 'zh' ? ['全部停止', '全部删除', '全部重试'] : ['Stop all', 'Delete all', 'Retry all']) assert.ok(html.includes(text))
    assert.equal((html.match(/<button/g) || []).length, 3)
    assert.ok(!html.includes('disabled=""'))
    assert.match(html, /justify-end/)
    assert.match(html, language === 'zh' ? /保留已完成的音频文件/ : /Completed audio files are kept/)
    assert.match(html, language === 'zh' ? /title="[^"]*失败任务[^"]*">全部删除/ : /title="[^"]*failed tasks[^"]*">Delete all/)
    assert.ok(!html.includes('下载批次') && !html.includes('Download batches'))
  }
})

test('global start and stop state follows every task including individually added downloads', () => {
  const { downloadControlState } = componentLoader({})('components/DownloadControls.tsx')
  assert.equal(downloadControlState([{ status: 'queued', paused: true }, { status: 'downloading', paused: true }], 0).toggle, 'resume')
  assert.equal(downloadControlState([{ status: 'queued', paused: true }, { status: 'downloading' }], 0).toggle, 'pause')
  assert.equal(downloadControlState([{ status: 'paused' }], 0).toggle, 'resume')
  assert.equal(downloadControlState([{ status: 'queued' }], 0).toggle, 'pause')
  assert.equal(downloadControlState([], 2).retry, true)
  assert.equal(downloadControlState([], 0).pending, false)
})

test('queue controls disable empty, completed-only and in-flight operations', () => {
  const read = componentLoader({}, 'zh')
  const Controls = read('components/DownloadControls.tsx').default
  const Language = read('i18n.tsx').LanguageProvider
  const render = props => renderToStaticMarkup(React.createElement(Language, null, React.createElement(Controls,
    { items: [], failedCount: 0, busy: false, onAction() {}, ...props })))
  assert.equal((render({}).match(/disabled=""/g) || []).length, 3)
  assert.equal((render({ items: [{status:'queued'}], failedCount: 1, busy: true }).match(/disabled=""/g) || []).length, 3)
  const onlyFailures = render({ failedCount: 2 })
  assert.equal((onlyFailures.match(/disabled=""/g) || []).length, 1)
  assert.match(onlyFailures, /<button[^>]*disabled=""[^>]*>全部开始<\/button>/)
  assert.match(onlyFailures, /<button(?![^>]*disabled)[^>]*>全部删除<\/button>/)
  assert.match(onlyFailures, /<button(?![^>]*disabled)[^>]*>全部重试<\/button>/)
  assert.equal((render({ failedCount: 1, busy: true }).match(/disabled=""/g) || []).length, 3)
  assert.match(render({ items: [{status:'queued', paused:true}] }), /全部开始/)
})

test('download page uses the whole-queue endpoint and no longer renders grouping', () => {
  const source = fs.readFileSync(path.join(root, 'pages/DownloadsTab.tsx'), 'utf8')
  assert.ok(source.includes('/download/control/${action}'))
  assert.ok(source.includes('items={[...downloading, ...queued]}'))
  assert.ok(source.includes('failedCount={failed.length}'))
  assert.ok(!source.includes('DownloadBatch') && !source.includes('batch_id') && !source.includes('setBatches'))
  assert.ok(source.includes('if (controlRequest.current) return'))
  assert.ok(source.includes('busyIds: new Set([...current, ...waiting]'))
  assert.ok(source.includes('q.paused ?'))
  for (const section of ['Active downloads', 'Queued', 'Failed', 'Completed']) assert.ok(source.includes(section))
})

test('folder and filename presets use halfwidth hyphens and expose quality tokens', () => {
  const { FOLDER_PRESETS, FILE_PRESETS, TEMPLATE_TOKENS } = load('namingTemplates.ts')
  assert.ok([...FOLDER_PRESETS, ...FILE_PRESETS].every(value => !value.includes('—')))
  assert.ok(FOLDER_PRESETS.some(value => value.includes('{bit_depth}') && value.includes('{sampling_rate}')))
  assert.ok(TEMPLATE_TOKENS.folder.includes('{sampling_rate}'))
  assert.ok(!TEMPLATE_TOKENS.folder.includes('{track}'))
  assert.ok(TEMPLATE_TOKENS.file.includes('{track}'))
})

test('template translations roundtrip repeated quality fields and preserve literal punctuation', () => {
  const { templateToDisplay, displayToTemplate } = load('namingTemplates.ts')
  const value = '{artist} — {album} [{bit_depth}bit-{sampling_rate}kHz] {artist}'
  const display = templateToDisplay(value, 'zh')
  assert.ok(display.includes('{位深}') && display.includes('{采样率}'))
  assert.equal((display.match(/\{歌手\}/g) || []).length, 2)
  assert.equal(displayToTemplate(display, 'zh'), value)
  assert.equal(templateToDisplay(value, 'en'), value)
  assert.equal(templateToDisplay('{track:02d}', 'zh'), '{音轨:02d}')
  assert.equal(displayToTemplate('{音轨:02d}', 'zh'), '{track:02d}')
})

test('preview replaces all occurrences without inventing units and supports track padding', () => {
  const { previewTemplate, deleteLastUnit } = load('namingTemplates.ts')
  assert.equal(previewTemplate('{artist}/{album} [{bit_depth}bit-{sampling_rate}kHz]/{album}', 'folder'),
    'Daft Punk/Random Access Memories [24bit-96kHz]/Random Access Memories')
  assert.equal(previewTemplate('{track:02d} - {title}', 'file'), '01 - Get Lucky')
  assert.equal(previewTemplate('{unknown}', 'folder'), '{unknown}')
  assert.equal(deleteLastUnit('{artist} - {album}'), '{artist} - ')
  assert.equal(deleteLastUnit(''), '')
})

test('folder and filename editors both keep the original settings style and independent labels', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({}, language)
    const Editor = read('components/NamingTemplate.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const helpers = read('namingTemplates.ts')
    const render = kind => renderToStaticMarkup(React.createElement(Language, null, React.createElement(Editor,
      { kind, value: helpers[kind === 'folder' ? 'FOLDER_PRESETS' : 'FILE_PRESETS'][0], presets: [], onSave: async () => true })))
    const folder = render('folder'), file = render('file')
    assert.match(folder, language === 'zh' ? /自定义文件夹模板/ : /Customize folder template/)
    assert.match(file, language === 'zh' ? /自定义文件名模板/ : /Customize file name template/)
    assert.match(folder, /aria-expanded="false"/)
    assert.match(folder, /secondary-button/)
    assert.ok(!folder.includes('—') && !file.includes('—'))
    assert.ok(!folder.includes('Unknown') && !file.includes('Unknown'))
    assert.ok(!folder.includes('Random Access Memories (2013).flac'))
    assert.ok(file.includes('Get Lucky.flac'))
  }
})

test('both naming editors copy the selected template, not the preview, and discard unsaved changes', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const { FOLDER_PRESETS, FILE_PRESETS, templateToDisplay } = load('namingTemplates.ts')
  for (const lang of ['en', 'zh']) {
    const editors = ['folder', 'file'].map(kind => {
      const presets = kind === 'folder' ? FOLDER_PRESETS : FILE_PRESETS
      const saved = []
      const props = { kind, value: presets[0], presets, onSave: async next => {
        if (next.includes('invalid')) return false
        saved.push(next)
        props.value = next
        return true
      } }
      const mount = () => appleInstallerComponent({ component: 'components/NamingTemplate.tsx', componentProps: props, lang })
      const view = mount()
      const input = () => view.nodes().find(n => n.type === 'input')
      const click = async key => { view.button(tr[lang]['set.' + key]).props.onClick(); await view.flush() }
      const change = async value => { input().props.onChange({ target: { value } }); await view.flush() }
      return { props, view, mount, input, click, change, saved }
    })
    const [folder, file] = editors
    for (const editor of editors) {
      const { props, view, click, change, input, saved } = editor
      await click('customOpen')
      assert.equal(input().props.value, templateToDisplay(props.value, lang))
      await change('{invalid}')
      await click('saveTemplate')
      assert.ok(view.text().includes(tr[lang]['set.templateInvalid']))
      assert.equal(input().props.value, '{invalid}')
      await click('customClose')
      assert.deepEqual(saved, [])
      assert.equal(props.value, props.presets[0])
      await click('customOpen')
      assert.equal(input().props.value, templateToDisplay(props.value, lang))
      const custom = props.kind === 'folder' ? '{artist}/{album}  [{year}]' : '{track:03d}-{title}  {artist}'
      await change(templateToDisplay(custom, lang))
      editor.custom = custom
    }
    for (const editor of [file, folder]) {
      const { click, saved, view, custom, mount } = editor
      await click('saveTemplate')
      assert.deepEqual(saved, [custom])
      assert.ok(!view.nodes().some(n => n.type === 'input'))
      await click('customOpen')
      assert.equal(editor.input().props.value, templateToDisplay(custom, lang))
      view.unmount()
      const reopened = mount()
      reopened.button(tr[lang]['set.customOpen']).props.onClick(); await reopened.flush()
      assert.equal(reopened.nodes().find(n => n.type === 'input').props.value, templateToDisplay(custom, lang))
      reopened.unmount()
    }
  }
})

test('a late settings read updates untouched naming editors, never a typed, empty or button-edited draft', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const { FOLDER_PRESETS, FILE_PRESETS, templateToDisplay, previewTemplate } = load('namingTemplates.ts')
  for (const lang of ['en', 'zh']) for (const kind of ['folder', 'file']) {
    const presets = kind === 'folder' ? FOLDER_PRESETS : FILE_PRESETS
    const custom = kind === 'folder' ? '{artist}/{album}  {year}' : '{track:03d}  -  {title}'
    const props = { kind, value: presets[0], presets, onSave: async () => assert.fail('a read or cancel must not save') }
    const view = appleInstallerComponent({ component: 'components/NamingTemplate.tsx', componentProps: props, lang })
    const click = async label => { view.button(label).props.onClick(); await view.flush() }
    const input = () => view.nodes().find(n => n.type === 'input')
    const settingsArrived = value => { props.value = value; view.setLang(lang) }
    await click(tr[lang]['set.customOpen'])
    settingsArrived(custom)
    assert.equal(input().props.value, templateToDisplay(custom, lang))
    assert.ok(view.text().includes(previewTemplate(custom, kind)))
    await click('-')
    settingsArrived(presets[1])
    assert.equal(input().props.value, templateToDisplay(custom + '-', lang))
    for (const value of ['', '  {artist}  ']) {
      const display = templateToDisplay(value, lang)
      input().props.onChange({ target: { value: display } }); await view.flush()
      settingsArrived(value ? presets[0] : custom)
      assert.equal(input().props.value, display)
    }
    await click(tr[lang]['set.customClose'])
    await click(tr[lang]['set.customOpen'])
    assert.equal(input().props.value, templateToDisplay(presets[0], lang))
    view.unmount()
  }
})

test('saved custom naming options stay selected with exact spaces and can be reselected after a preset', async () => {
  const { FOLDER_PRESETS, FILE_PRESETS, templateToDisplay } = load('namingTemplates.ts')
  for (const lang of ['en', 'zh']) for (const kind of ['folder', 'file']) {
    const presets = kind === 'folder' ? FOLDER_PRESETS : FILE_PRESETS
    const custom = kind === 'folder' ? '{artist}  /  {album}{year}' : '{track:02d}  -   {title}{artist}'
    const saved = []
    const props = { kind, value: custom, presets, onSave: async next => { saved.push(next); props.value = next; return true } }
    const view = appleInstallerComponent({ component: 'components/NamingTemplate.tsx', componentProps: props, lang })
    const select = () => view.nodes().find(n => n.props.onSelect)
    const display = value => templateToDisplay(value, lang)
    for (const next of [presets[0], presets[1], custom]) {
      const menu = select()
      assert.equal(menu.props.options.filter(value => value === display(custom)).length, 1)
      assert.equal(menu.props.options.length, presets.length + 1)
      const html = renderToStaticMarkup(menu)
      assert.equal((html.match(/aria-selected="true"/g) || []).length, 1)
      assert.equal(menu.props.value, display(props.value))
      assert.ok(menu.props.options.includes(display(next)))
      menu.props.onSelect(display(next)); await view.flush()
    }
    assert.deepEqual(saved, [presets[0], presets[1], custom])
    assert.equal(select().props.value, display(custom))
    const html = renderToStaticMarkup(view.nodes()[0])
    assert.ok(html.includes('[&amp;_[role=combobox]&gt;span]:whitespace-pre'))
    assert.ok(html.includes('[&amp;_[role=option]&gt;span]:whitespace-pre-wrap'))
    view.unmount()
  }
})

test('naming buttons append exactly the selected text, keeping adjacent fields and explicit spaces', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const { templateToDisplay } = load('namingTemplates.ts')
  for (const lang of ['en', 'zh']) for (const kind of ['folder', 'file']) {
    const saved = []
    const props = { kind, value: '{album}', presets: [], onSave: async next => {
      saved.push(next); props.value = next; return true
    } }
    const view = appleInstallerComponent({ component: 'components/NamingTemplate.tsx', componentProps: props, lang })
    const click = async text => { view.button(text).props.onClick(); await view.flush() }
    const input = () => view.nodes().find(n => n.type === 'input')
    await click(tr[lang]['set.customOpen'])
    let value = '{artist}{album}  '
    input().props.onChange({ target: { value: templateToDisplay(value, lang) } }); await view.flush()
    for (const unit of ['[', '{bit_depth}', 'bit', '-', '{sampling_rate}', 'kHz', ']', ' ', '(', '{year}', ')', '{artist}', '{album}', '.']) {
      await click(unit === ' ' ? '␣' : templateToDisplay(unit, lang))
      value += unit
      assert.equal(input().props.value, templateToDisplay(value, lang))
    }
    assert.ok(view.text().includes('Daft PunkRandom Access Memories  [24bit-96kHz] (2013)Daft PunkRandom Access Memories.'))
    await click(tr[lang]['set.saveTemplate'])
    assert.deepEqual(saved, [value])
    await click(tr[lang]['set.customOpen'])
    assert.equal(input().props.value, templateToDisplay(value, lang))
    await click('/')
    assert.equal(input().props.value, templateToDisplay(value + '/', lang))
    view.unmount()
  }
})

test('download settings share one full-width quality hint below both naming templates', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, language)
    const Settings = read('pages/SettingsTab.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    assert.equal((html.match(/Unknown/g) || []).length, 1)
    assert.match(html, /<p class="[^"]*md:col-span-2[^"]*">[^<]*Qobuz[^<]*Apple Music[^<]*Unknown[^<]*<\/p>/)
    const hintIndex = html.indexOf('Unknown')
    assert.ok(hintIndex > html.indexOf(language === 'zh' ? '文件夹结构' : 'Folder structure'))
    assert.ok(hintIndex > html.indexOf(language === 'zh' ? '文件名模板' : 'File name template'))
    assert.match(html, /mb-4 flex flex-wrap items-center gap-x-4 gap-y-2/)
    assert.match(html, /min-w-\[min\(100%,16rem\)\] flex-1/)
  }
})

test('compact selects keep the label inline and narrow only the numeric control', () => {
  const Select = componentLoader({})('components/SettingsSelect.tsx').default
  const render = extra => renderToStaticMarkup(React.createElement(Select,
    { label: 'Maximum parallel tracks', value: '1', options: ['1', '2', '3', '4', '5'], onSelect() {}, ...extra }))
  const compact = render({ compact: true }), ordinary = render({})
  assert.match(compact, /flex shrink-0 items-center gap-3/)
  assert.match(compact, /h-10 w-20 shrink-0/)
  assert.ok(!compact.includes('mb-1.5'))
  assert.match(ordinary, /h-10 w-full/)
  assert.match(ordinary, /mb-1.5 block/)
  assert.ok(!ordinary.includes('w-20'))
  assert.equal((compact.match(/role="option"/g) || []).length, 5)
  assert.match(compact, /role="combobox"[^>]*aria-labelledby="[^"]+"/)
})

// Run the actual preference provider with deterministic hooks and media events.
function themePreferences({ stored = {}, dark = false, blocked = false } = {}) {
  const slots = [], effects = [], listeners = new Set(), dataset = {}, writes = []
  let cursor = 0, tree
  const media = { matches: dark, addEventListener: (_, listener) => listeners.add(listener), removeEventListener: (_, listener) => listeners.delete(listener) }
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { value: typeof initial === 'function' ? initial() : initial }
      return [slots[index].value, value => { slots[index].value = value }]
    },
    useLayoutEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (!previous || deps.some((value, i) => !Object.is(value, previous.deps[i]))) {
        effects.push(() => { previous?.cleanup?.(); slots[index] = { deps, cleanup: effect() } })
      }
    },
  }
  const { ThemeProvider } = load('theme.tsx', {
    require: name => name === 'react' ? { ...React, ...hooks } : require(name),
    document: { documentElement: { dataset } }, window: { matchMedia: () => media },
    localStorage: {
      getItem(key) { if (blocked) throw Error('storage unavailable'); return stored[key] ?? null },
      setItem(key, value) { if (blocked) throw Error('storage unavailable'); stored[key] = value; writes.push([key, value]) },
    },
  })
  function render() { cursor = 0; tree = ThemeProvider({ children: null }); while (effects.length) effects.shift()() }
  render()
  return {
    dataset, writes, listeners,
    get value() { return tree.props.value },
    selectMode(value) { tree.props.value.setTheme(value); render() },
    selectColor(value) { tree.props.value.setColorTheme(value); render() },
    systemDark(value) { media.matches = value; for (const listener of listeners) listener() },
    unmount() { for (const slot of slots) slot.cleanup?.() },
  }
}

test('theme preferences default to purple and safely ignore invalid stored values', () => {
  for (const stored of [{}, { 'qrip-theme': 'invalid', 'qrip-color-theme': 'invalid' }]) {
    const view = themePreferences({ stored })
    assert.equal(view.value.colorTheme, 'purple')
    assert.equal(view.value.theme, 'system')
    assert.deepEqual(view.dataset, { colorTheme: 'purple', theme: 'light' })
    assert.equal(view.writes.length, 0)
    view.unmount()
    assert.equal(view.listeners.size, 0)
  }
})

test('theme color and appearance persist independently and reload without overwriting each other', () => {
  const stored = { 'qrip-theme': 'dark', 'qrip-color-theme': 'blue' }
  const view = themePreferences({ stored })
  assert.deepEqual(view.dataset, { colorTheme: 'blue', theme: 'dark' })
  view.selectColor('purple')
  assert.equal(view.dataset.theme, 'dark')
  assert.equal(stored['qrip-theme'], 'dark')
  view.selectMode('light')
  assert.equal(stored['qrip-color-theme'], 'purple')
  assert.deepEqual(view.writes, [['qrip-color-theme', 'purple'], ['qrip-theme', 'light']])
  const reopened = themePreferences({ stored })
  assert.deepEqual(reopened.dataset, { colorTheme: 'purple', theme: 'light' })
  view.unmount(); reopened.unmount()
})

test('blue follows system appearance without duplicating listeners on palette switches', () => {
  const view = themePreferences({ stored: { 'qrip-color-theme': 'blue' } })
  assert.equal(view.listeners.size, 1)
  view.systemDark(true)
  assert.deepEqual(view.dataset, { colorTheme: 'blue', theme: 'dark' })
  view.selectColor('purple'); view.selectColor('blue')
  assert.equal(view.listeners.size, 1)
  view.selectMode('light')
  assert.equal(view.listeners.size, 0)
  view.systemDark(true)
  assert.equal(view.dataset.theme, 'light')
  view.selectMode('system')
  assert.deepEqual(view.dataset, { colorTheme: 'blue', theme: 'dark' })
  view.systemDark(false)
  assert.equal(view.dataset.theme, 'light')
  view.unmount()
  assert.equal(view.listeners.size, 0)
})

test('both palette and appearance remain usable when local storage cannot be read or written', () => {
  const view = themePreferences({ blocked: true })
  view.selectColor('blue'); view.selectMode('dark')
  assert.deepEqual(view.dataset, { colorTheme: 'blue', theme: 'dark' })
  view.unmount()
})

test('general settings expose accessible purple and blue choices while retaining all appearance modes', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, language)
    const Settings = read('pages/SettingsTab.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    const general = html.slice(0, html.indexOf('</section>'))
    assert.match(general, language === 'zh' ? /主题配色/ : /Theme color/)
    assert.match(general, language === 'zh' ? /紫色/ : /Purple/)
    assert.match(general, language === 'zh' ? /蓝色/ : /Blue/)
    const choices = [...general.matchAll(/<input[^>]*name="qrip-color-theme"[^>]*>/g)].map(match => match[0])
    assert.equal(choices.length, 2)
    assert.match(choices.find(choice => choice.includes('value="purple"')), /checked=""/)
    assert.ok(!choices.find(choice => choice.includes('value="blue"')).includes('checked=""'))
    assert.equal((general.match(/name="qrip-theme"/g) || []).length, 3)
    assert.match(general, /peer-checked:bg-purple peer-checked:text-white/)
  }
})

function colorPalettes() {
  const css = fs.readFileSync(path.join(root, 'index.css'), 'utf8')
  const block = selector => {
    const start = css.indexOf(selector + ' {')
    assert.ok(start >= 0, selector)
    return Object.fromEntries([...css.slice(start, css.indexOf('}', start)).matchAll(/--([a-z-]+):\s*([\d. ]+);/g)]
      .map(([, key, value]) => [key, value.trim().split(/\s+/).map(Number)]))
  }
  const purpleLight = block(':root'), purpleDark = { ...purpleLight, ...block(":root[data-theme='dark']") }
  const blue = block(":root[data-color-theme='blue']")
  const blueDark = block(":root[data-theme='dark'][data-color-theme='blue']")
  return { purpleLight, purpleDark, blueLight: { ...purpleLight, ...blue }, blueDark: { ...purpleDark, ...blue, ...blueDark } }
}

test('blue palettes replace controls and glass colors as well as the backdrop in light and dark', () => {
  const palettes = colorPalettes()
  const tokens = ['bg-deep', 'bg-base', 'bg-input', 'border', 'text-primary', 'text-secondary', 'text-muted',
    'accent', 'accent-hover', 'accent-text', 'accent-tint', 'ambient', 'ambient-cool', 'ambient-rose', 'glass-shadow', 'glint', 'trace-color', 'trace-tip']
  for (const mode of ['Light', 'Dark']) for (const token of tokens) {
    assert.notDeepEqual(palettes[`blue${mode}`][token], palettes[`purple${mode}`][token], mode + ':' + token)
  }
  const css = fs.readFileSync(path.join(root, 'index.css'), 'utf8')
  const config = fs.readFileSync(path.resolve(root, '../config/tailwind.config.ts'), 'utf8')
  assert.ok(config.includes("DEFAULT: 'rgb(var(--accent) / <alpha-value>)'"))
  for (const selector of ['.primary-button {', '.selection-active, .selection-active:enabled:hover {', '.settings-options [data-highlighted=\'true\'] {']) {
    const block = css.slice(css.indexOf(selector), css.indexOf('}', css.indexOf(selector)))
    assert.match(block, /purple/)
  }
  assert.match(css, /\.runtime-progress::-webkit-progress-value\s*\{ background: rgb\(var\(--accent\)\)/)
  assert.match(fs.readFileSync(path.join(root, 'components/Toggle.tsx'), 'utf8'), /border-purple bg-purple/)
})

test('all four palettes keep normal text and white button labels readable', () => {
  const luminance = rgb => rgb.map(value => value / 255).map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
    .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0)
  const contrast = (left, right) => (Math.max(luminance(left), luminance(right)) + 0.05) / (Math.min(luminance(left), luminance(right)) + 0.05)
  for (const [name, palette] of Object.entries(colorPalettes())) {
    for (const foreground of ['text-primary', 'text-secondary', 'text-muted']) for (const background of ['bg-deep', 'bg-card', 'bg-input']) {
      assert.ok(contrast(palette[foreground], palette[background]) >= 4.5, `${name}: ${foreground} on ${background}`)
    }
    for (const background of ['accent', 'accent-hover']) assert.ok(contrast([255, 255, 255], palette[background]) >= 4.5, `${name}: white on ${background}`)
    assert.ok(contrast(palette['accent-text'], palette['accent-tint']) >= 4.5, name + ': selected text')
  }
})

test('dark blue surfaces are brighter than the initial near-black navy palette', () => {
  const palette = colorPalettes().blueDark
  const original = { 'bg-deep': [13, 20, 35], 'bg-base': [17, 27, 44], 'bg-card': [23, 34, 53], 'bg-input': [29, 44, 64], accent: [37, 99, 235] }
  for (const [token, rgb] of Object.entries(original)) {
    assert.ok(palette[token].every((channel, index) => channel > rgb[index]), token)
  }
})

test('general controls share one responsive row ordered language, color theme, appearance', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, language)
    const Settings = read('pages/SettingsTab.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Settings)))
    const general = html.slice(0, html.indexOf('</section>'))
    const names = language === 'zh' ? ['语言', '主题配色', '外观'] : ['Language', 'Theme color', 'Appearance']
    assert.ok(general.indexOf(names[0]) < general.indexOf(names[1]))
    assert.ok(general.indexOf(names[1]) < general.indexOf(names[2]))
    assert.match(general, /sm:grid-cols-\[minmax\(0,1fr\)_minmax\(0,1\.2fr\)_minmax\(0,1\.8fr\)\]/)
    assert.ok(!general.includes('min-w-24') && !general.includes('inline-grid'))
    assert.equal((general.match(/min-h-\[30px\]/g) || []).length, 5)
  }
})

function clipboardLibrary({ read, desktopRead, request, unavailable = false } = {}) {
  return load('clipboardDownload.ts', {
    window: { electronAPI: desktopRead ? { readClipboardText: desktopRead } : undefined },
    navigator: { clipboard: unavailable ? undefined : { readText: read || (async () => '') } },
    require: name => name === './api' ? { API_BASE: 'http://127.0.0.1:8142', apiFetch: request }
      : name === './providers' ? load('providers.tsx') : require(name),
  })
}
const clipboardAccounts = () => ({ qobuz: { authenticated: true }, apple_music: { authenticated: true } })
const clipboardResponse = (data, ok = true) => ({ ok, json: async () => data })

test('clipboard source accepts only a single bounded provider URL', () => {
  const { clipboardSource } = clipboardLibrary()
  for (const host of ['qobuz.com', 'www.qobuz.com', 'open.qobuz.com', 'play.qobuz.com']) assert.equal(clipboardSource(` https://${host}/track/123\n`), 'qobuz')
  for (const host of ['music.apple.com', 'beta.music.apple.com']) assert.equal(clipboardSource(`https://${host}/cn/album/123?i=124`), 'apple_music')
  for (const text of ['', '   ', null, 'private clipboard text', 'file:///tmp/a', 'javascript:alert(1)',
    'https://music.apple.com.evil.invalid/a', 'https://user:private@music.apple.com/a', 'https://qobuz.com:8443/track/1',
    'https://music.apple.com/album/1 https://music.apple.com/album/2', 'https://qobuz.com/album/' + 'a'.repeat(4096)]) {
    assert.throws(() => clipboardSource(text), error => ['empty', 'invalid'].includes(error.code))
  }
})

test('clipboard is not read at module load and desktop reads do not fall back after a native failure', async () => {
  let native = 0, browser = 0
  const lib = clipboardLibrary({ desktopRead: async () => { native++; return 'a link' }, read: async () => { browser++; return 'other' } })
  assert.equal(native + browser, 0)
  assert.equal(await lib.readClipboardText(), 'a link')
  assert.equal(native, 1); assert.equal(browser, 0)
  const denied = clipboardLibrary({ desktopRead: async () => { throw Error('private clipboard content') }, read: async () => { browser++; return 'other' } })
  await assert.rejects(denied.readClipboardText(), error => error.code === 'read_failed' && !error.message.includes('private'))
  assert.equal(browser, 0)
  assert.equal(await clipboardLibrary({ read: async () => 'browser link' }).readClipboardText(), 'browser link')
  await assert.rejects(clipboardLibrary({ unavailable: true }).readClipboardText(), error => error.code === 'read_failed')
  await assert.rejects(clipboardLibrary({ read: async () => { throw Error('private permission detail') } }).readClipboardText(), error => error.code === 'read_failed')
})

test('clipboard directly resolves and queues every supported media type for both providers', async () => {
  for (const source of ['qobuz', 'apple_music']) for (const type of ['track', 'album', 'playlist']) {
    const calls = [], signal = new AbortController().signal
    const url = source === 'qobuz' ? `https://open.qobuz.com/${type}/123` : `https://music.apple.com/us/${type === 'track' ? 'song' : type}/123`
    const request = async (path, init) => {
      calls.push({ path, body: JSON.parse(init.body), signal: init.signal })
      return clipboardResponse(path.endsWith('/resolve') ? { type, data: { id: source === 'qobuz' ? 123 : '123', title: 'Fixture', ...(source === 'apple_music' ? { source } : {}) } } : { status: 'queued' })
    }
    const { queueClipboardLink } = clipboardLibrary()
    const result = await queueClipboardLink(' ' + url + '\n', clipboardAccounts(), new Set(), signal, request)
    assert.equal(result.status, 'queued'); assert.equal(result.target.source, source); assert.equal(result.target.type, type)
    assert.equal(calls.length, 2)
    assert.deepEqual(calls[0].body, { url })
    assert.deepEqual(calls[1].body, { item_id: '123', media_type: type, source })
    assert.ok(calls.every(call => call.signal === signal))
    assert.ok(!('quality' in calls[1].body), 'the existing configured ceiling still applies')
  }
})

test('clipboard validates the matching account and recovery state before making requests', async () => {
  let calls = 0
  const { queueClipboardLink } = clipboardLibrary()
  for (const source of ['qobuz', 'apple_music']) {
    const url = source === 'qobuz' ? 'https://open.qobuz.com/track/1' : 'https://music.apple.com/us/song/1'
    const accounts = clipboardAccounts(); accounts[source] = { authenticated: false }
    await assert.rejects(queueClipboardLink(url, accounts, new Set(), undefined, async () => { calls++ }), error => error.code === 'sign_in' && error.source === source)
    accounts[source] = { authenticated: false, session_recovery_required: true }
    await assert.rejects(queueClipboardLink(url, accounts, new Set(), undefined, async () => { calls++ }), error => error.code === 'restore' && error.source === source)
  }
  assert.equal(calls, 0)
})

test('untrusted or unsupported resolve results never reach the queue', async () => {
  const { queueClipboardLink } = clipboardLibrary()
  for (const payload of [null, [], { type: 'artist', data: { id: '1' } }, { type: ['album'], data: { id: '1' } },
    { type: 'track', data: { id: '1', source: 'apple_music' } }, { source: 'apple_music', type: 'track', data: { id: '1', source: 'qobuz' } },
    { type: 'track', data: { id: '1', type: 'album' } }, { type: 'track', data: { id: '' } }, { type: 'track', data: { id: {} } }]) {
    let calls = 0
    await assert.rejects(queueClipboardLink('https://open.qobuz.com/track/1', clipboardAccounts(), new Set(), undefined, async () => { calls++; return clipboardResponse(payload) }),
      error => ['resolve_failed', 'unsupported'].includes(error.code))
    assert.equal(calls, 1)
  }
})

test('clipboard queue failures use fixed messages and never retry a queue POST', async () => {
  const { queueClipboardLink } = clipboardLibrary()
  for (const mode of ['resolve_http', 'resolve_json', 'resolve_network', 'queue_http', 'queue_network', 'queue_status']) {
    let calls = 0
    const request = async path => {
      calls++
      const stage = path.endsWith('/resolve') ? 'resolve' : 'queue'
      if (mode === stage + '_network') throw Error('private raw URL and token')
      if (mode === stage + '_json') return { ok: true, json: async () => { throw Error('private raw response') } }
      if (mode === stage + '_http') return clipboardResponse({ detail: 'private raw upstream data' }, false)
      return clipboardResponse(stage === 'resolve' ? { type: 'track', data: { id: '123' } } : { status: 'unexpected' })
    }
    await assert.rejects(queueClipboardLink('https://open.qobuz.com/track/1', clipboardAccounts(), new Set(), undefined, request),
      error => error.code === (mode.startsWith('resolve') ? 'resolve_failed' : 'queue_failed') && !error.message.includes('private'))
    assert.equal(calls, mode.startsWith('resolve') ? 1 : 2)
  }
})

test('clipboard respects existing busy IDs and backend deduplication across providers', async () => {
  const { queueClipboardLink } = clipboardLibrary()
  for (const source of ['qobuz', 'apple_music']) for (const known of [true, false]) {
    let calls = 0
    const request = async path => { calls++; return clipboardResponse(path.endsWith('/resolve') ? { type: 'track', data: { id: '123', source } } : { status: 'already_queued' }) }
    const url = source === 'qobuz' ? 'https://open.qobuz.com/track/123' : 'https://music.apple.com/us/song/123'
    const busy = new Set(known ? [source === 'qobuz' ? '123' : 'apple_music:track:123'] : [])
    const result = await queueClipboardLink(url, clipboardAccounts(), busy, undefined, request)
    assert.equal(result.status, 'already_queued'); assert.equal(calls, known ? 1 : 2)
  }
})

test('clipboard cancellation after resolve prevents a later queue POST', async () => {
  const controller = new AbortController(), { queueClipboardLink } = clipboardLibrary(); let calls = 0
  const request = async () => { calls++; controller.abort(); return clipboardResponse({ type: 'track', data: { id: '1' } }) }
  await assert.rejects(queueClipboardLink('https://open.qobuz.com/track/1', clipboardAccounts(), new Set(), controller.signal, request), error => error.name === 'AbortError')
  assert.equal(calls, 1)
})

function clipboardButton({ read = async () => 'https://open.qobuz.com/track/123', language = 'zh', queueStatus = 'queued' } = {}) {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  let cursor = 0, dirty = true, disposed = false, tree, lateWrites = 0
  const slots = [], effects = [], calls = [], notifications = [], sources = []
  const hooks = {
    useState(initial) { const index = cursor++; if (!(index in slots)) slots[index] = { value: typeof initial === 'function' ? initial() : initial }; return [slots[index].value, value => { if (disposed) { lateWrites++; return }; slots[index].value = value; dirty = true }] },
    useRef(initial) { const index = cursor++; if (!(index in slots)) slots[index] = { value: { current: initial } }; return slots[index].value },
    useEffect(effect) { const index = cursor++; if (!(index in slots)) effects.push(() => { slots[index] = { cleanup: effect() } }) },
  }
  const lib = clipboardLibrary({ read, request: async (url, init) => { calls.push({ url, body: JSON.parse(init.body) }); return clipboardResponse(url.endsWith('/resolve') ? { type: 'track', data: { id: '123', title: 'Fixture', source: 'qobuz' } } : { status: queueStatus }) } })
  const Component = load('components/ClipboardDownload.tsx', { require: name => name === 'react' ? { ...React, ...hooks }
    : name === '../clipboardDownload' ? lib : name === '../providers' ? { sourceName: load('providers.tsx').sourceName, useAccounts: () => ({ providers: clipboardAccounts() }) }
    : name === '../i18n' ? { useI18n: () => ({ t: (key, vars = {}) => (tr[language][key] || key).replace(/\{(\w+)\}/g, (_, key) => String(vars[key])) }) } : require(name) }).default
  function render() { cursor = 0; dirty = false; tree = Component({ busyIds: new Set(), onQueued: value => notifications.push(value), onSource: value => sources.push(value) }); while (effects.length) effects.shift()() }
  function nodes(value = tree) { if (Array.isArray(value)) return value.flatMap(value => nodes(value)); return React.isValidElement(value) ? [value, ...nodes(value.props.children ?? null)] : [] }
  function text(value = tree) { if (Array.isArray(value)) return value.map(value => text(value)).join(''); return React.isValidElement(value) ? text(value.props.children ?? null) : typeof value === 'string' ? value : '' }
  render()
  return { calls, notifications, sources, nodes, text, get lateWrites() { return lateWrites },
    click() { nodes().find(node => node.type === 'button').props.onClick({ currentTarget: { getBoundingClientRect: () => ({ x: 1, y: 2 }) } }) },
    async flush() { for (let i = 0; i < 35; i++) { await Promise.resolve(); if (dirty) render() } },
    unmount() { for (const slot of slots) slot.cleanup?.(); disposed = true },
  }
}

test('one clipboard click queues directly, blocks same-event duplicates and reports successful acceptance', async () => {
  let reads = 0, finish
  const view = clipboardButton({ read: () => { reads++; return new Promise(resolve => { finish = resolve }) } })
  assert.equal(reads, 0)
  view.click(); view.click(); await view.flush()
  assert.equal(reads, 1); assert.ok(view.nodes().find(node => node.type === 'button').props.disabled)
  finish('https://open.qobuz.com/track/123'); await view.flush()
  assert.equal(view.calls.length, 2); assert.equal(view.notifications.length, 1)
  assert.deepEqual(view.sources, ['qobuz'])
  assert.match(view.text(), /已加入下载队列.*Fixture/)
  assert.equal(view.nodes().find(node => node.type === 'button').props.disabled, false)
  view.unmount()
})

test('clipboard permission failure shows guidance without sending music requests', async () => {
  const view = clipboardButton({ read: async () => { throw Error('private clipboard detail') } })
  view.click(); await view.flush()
  assert.equal(view.calls.length, 0); assert.match(view.text(), /无法读取剪贴板/)
  assert.ok(!view.text().includes('private'))
  assert.ok(view.nodes().some(node => node.props.role === 'alert'))
  view.unmount()
})

test('unmount while reading clipboard never queues or updates a disposed component', async () => {
  let finish
  const view = clipboardButton({ read: () => new Promise(resolve => { finish = resolve }) })
  view.click(); view.unmount(); finish('https://open.qobuz.com/track/123'); await view.flush()
  assert.equal(view.calls.length, 0); assert.equal(view.lateWrites, 0)
})

test('clipboard entry is bilingual, accessible and rendered once beside the global platform selector', () => {
  for (const language of ['en', 'zh']) {
    const read = componentLoader(clipboardAccounts(), language)
    const Search = read('pages/SearchTab.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Search, { busyIds: new Set(), onQueued() {} })))
    const label = language === 'zh' ? '剪贴板下载' : 'Clipboard download'
    assert.equal((html.match(new RegExp(label, 'g')) || []).length, 1)
    assert.match(html, /aria-busy="false"/)
    assert.ok(html.indexOf(label) < html.indexOf(language === 'zh' ? '粘贴 Qobuz 链接' : 'Paste a Qobuz link'))
    assert.ok(html.includes(language === 'zh' ? '打开链接' : 'Open link'))
  }
})


test('restore failure hints do not point to a button hidden by an unready runtime', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    for (const key of ['startup.restoreFailed', 'startup.restoreRetrying']) {
      assert.match(tr[lang][key], lang === 'zh' ? /环境就绪后/ : /[Oo]nce the environment is ready/)
    }
  }
})


test('new Mac runtime errors survive the UI sanitizer and show the environment step before sign-in', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const { sanitizeSessionDiagnostic, sanitizeSessionLifecycle } = load('appleSessionDiagnostics.ts')
  for (const code of ['runtime_guest_not_ready', 'runtime_service_start_failed', 'runtime_ownership_failed', 'runtime_prepare_timeout']) {
    assert.equal(sanitizeSessionDiagnostic({ operation: 'restore', code: 'session_restore_failed', restore_code: code }).restore_code, code)
    const safe = sanitizeSessionLifecycle({ schema_version: 1, events: [{ event: 'restore_state_changed',
      sequence: 1, elapsed_ms: 0, timestamp_ms: 1, code, restore_state: 'failed' }] })
    assert.equal(safe.events[0].code, code)
    for (const lang of ['en', 'zh']) {
      const view = appleInstallerComponent({ lang, desktop: {}, runtime: () => ({ state: 'failed', code,
        runtime_kind: 'lima', apple_package_present: true }) })
      await view.flush()
      assert.ok(view.text().includes(code))
      assert.ok(view.text().includes(tr[lang]['apple.runtime.' + code]))
      assert.ok(view.button(tr[lang]['apple.continuePrepare']))
      assert.equal(view.button(tr[lang]['apple.restore']), undefined)
      view.unmount()
    }
  }
})

test('Mac setup transitions failed -> preparing -> ready without offering an unusable restore button', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    let state = { state: 'failed', code: 'runtime_guest_not_ready' }
    const view = appleInstallerComponent({ desktop: {}, lang, runtime: () => ({ ...state,
      runtime_kind: 'lima', apple_package_present: true }) })
    await view.flush()
    assert.equal(view.button(tr[lang]['apple.restore']), undefined)
    assert.ok(view.button(tr[lang]['apple.continuePrepare']))
    state = { state: 'preparing', code: 'runtime_waiting_guest_services' }
    await view.poll()
    assert.equal(view.button(tr[lang]['apple.continuePrepare']).props.disabled, true)
    assert.equal(view.button(tr[lang]['apple.restore']), undefined)
    state = { state: 'ready', code: 'runtime_ready' }
    await view.poll()
    assert.equal(view.button(tr[lang]['apple.restore']).props.disabled, false)
    assert.equal(view.button(tr[lang]['apple.continuePrepare']), undefined)
    assert.ok(view.nodes().some(node => node.type === 'input' && node.props.autoComplete === 'username'))
    assert.equal(view.requests.filter(row => row.method === 'POST').length, 0)
    view.unmount()
  }
})

test('an automatic saved-session operation hides manual login and restore until it settles', async () => {
  for (const state of ['not_started', 'restoring']) {
    const view = appleInstallerComponent({ desktop: {}, runtime: () => ({ state: 'ready' }),
      accountRestore: { state, saved_session: true } })
    await view.flush()
    assert.ok(view.text().includes('Restoring your saved Apple Music sign-in'))
    assert.equal(view.button('Restore saved sign-in'), undefined)
    assert.ok(!view.nodes().some(node => node.type === 'form'))
    assert.equal(view.requests.filter(row => row.method === 'POST').length, 0)
    view.unmount()
  }
})
test('one failed Qobuz track offers the exact next native quality and never labels it fixed CD', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({ qobuz: { authenticated: true }, apple_music: { authenticated: false } }, lang)
    const { RecoveryConfirmation, recoveryReasonKey } = read('components/QualityRecovery.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    for (const rate of [96000, 44100]) {
      const proposal = { proposal_id: 'safe', eligible: true, retry_scope: 'failed_tracks', reason_code: 'repeated_short_response',
        tracks: [{ key: 'album:16', id: '11189575', title: 'Fixture', from: { codec: 'flac', bit_depth: 24, sample_rate: 192000 },
          to: { codec: 'flac', bit_depth: rate === 44100 ? 16 : 24, sample_rate: rate } }] }
      const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(RecoveryConfirmation, {
        proposal, busy: false, disabled: false, onCancel() {}, onConfirm() {},
      })))
      assert.ok(html.includes(rate === 96000 ? '24-bit / 96 kHz' : '16-bit / 44.1 kHz'))
      assert.match(html, lang === 'zh' ? /仅此曲改用/ : /Retry only this track as/)
      assert.match(html, lang === 'zh' ? /只对下面列出的失败曲目/ : /Only the listed failed occurrences/)
      assert.ok(!html.includes('CD'))
      assert.equal(recoveryReasonKey(proposal.reason_code), 'recovery.reason.repeated_short_response')
      assert.ok(!html.includes('recovery.reason.unknown'))
    }
  }
})

test('192-second and longer startup keeps restoring without an account reset or fatal timeout', () => {
  const lib = load('providers.tsx')
  for (const elapsed of [179999, 180000, 192000, 360000, 1200000]) {
    let state = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 0,
      status: lib.parseAccountStatus(statusPayload({ state: 'restoring', saved: true })) })
    state = lib.reduceAccountStartup(state, { type: 'tick', now: elapsed })
    assert.equal(state.phase, 'restoring'); assert.equal(state.error, null)
    assert.equal(state.restoreSlow, elapsed >= 180000)
    state = lib.reduceAccountStartup(state, { type: 'status', now: elapsed + 1,
      status: lib.parseAccountStatus(statusPayload({ apple: true, state: 'complete', saved: true })) })
    assert.equal(lib.accountStartupView(state), 'main')
    assert.equal(state.restoreSlow, false)
  }
})

test('startup exposes management and diagnostic export before and after the slow notice', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) for (const slowRestoring of [false, true]) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, lang, {},
      { window: { electronAPI: { exportDiagnostics: async () => ({ saved: true }) } } })
    const { StartupScreen } = read('App.tsx'), Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(StartupScreen, {
      restoring: true, slowRestoring, error: null, onRetry() {}, onManage() {}, onQobuz() {},
    })))
    assert.ok(html.includes(tr[lang]['startup.manageEnvironment']))
    assert.ok(html.includes(tr[lang]['qobuz.continue']))
    assert.ok(html.includes(tr[lang]['apple.exportDiagnostics']))
    assert.ok(!html.includes('role="alert"'))
    if (slowRestoring) assert.ok(html.includes(tr[lang]['startup.restoreSlow']))
    assert.ok(!html.includes(tr[lang]['apple.rebuild.confirm']))
  }
})

test('startup diagnostic export uses the existing IPC without authentication or a rebuild request', async () => {
  let exports = 0
  const view = appleInstallerComponent({ component: 'components/DiagnosticExportButton.tsx',
    desktop: { exportDiagnostics: async () => { exports++; return { saved: true, code: 'diagnostics_saved' } } } })
  await view.flush(); await view.button('Export safe diagnostics').props.onClick(); await view.flush()
  assert.equal(exports, 1); assert.equal(view.requests.length, 0)
  assert.ok(view.text().includes('saved'))
  view.unmount()
})

test('diagnostic export cancellation and failure remain retryable on startup', async () => {
  for (const code of ['cancelled', 'diagnostics_unavailable']) {
    const view = appleInstallerComponent({ component: 'components/DiagnosticExportButton.tsx',
      desktop: { exportDiagnostics: async () => ({ saved: false, code }) } })
    await view.flush(); await view.button('Export safe diagnostics').props.onClick(); await view.flush()
    assert.equal(view.button('Export safe diagnostics').props.disabled, false)
    assert.equal(view.requests.length, 0); view.unmount()
  }
})

test('ready, preparing, unsupported and authenticated accounts never offer destructive replacement', async () => {
  for (const entry of [{ state: 'ready' }, { state: 'preparing' }, { state: 'unsupported' }, { state: 'failed', authenticated: true }]) {
    const view = appleInstallerComponent({ desktop: {}, authenticated: !!entry.authenticated,
      runtime: () => ({ ...entry, runtime_kind: 'lima', can_rebuild: true, apple_package_present: true }) })
    await view.flush()
    assert.equal(view.button('Check whether replacement is available'), undefined)
    assert.equal(view.requests.filter(r => r.method === 'POST').length, 0)
    view.unmount()
  }
})

test('rebuild check requires an explicit click and deletion requires a separate checkbox and click', async () => {
  const posts = []
  const runtime = { state: 'failed', code: 'runtime_guest_not_ready', runtime_kind: 'lima', can_rebuild: true, apple_package_present: true }
  const view = appleInstallerComponent({ desktop: {}, api: async (url, init) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: init.body && JSON.parse(init.body) })
      return { ok: true, json: async () => url.endsWith('/check') ? { rebuild_id: 'a'.repeat(64) } : { state: 'preparing', code: 'runtime_rebuilding' } }
    }
    return { ok: true, json: async () => url.endsWith('/runtime/status') ? runtime : {} }
  } })
  await view.flush(); assert.equal(posts.length, 0)
  await view.button('Check whether replacement is available').props.onClick(); await view.flush()
  assert.equal(posts.length, 1)
  const confirm = 'Delete old environment and create a new one'
  assert.equal(view.button(confirm).props.disabled, true)
  const checkbox = view.nodes().find(n => n.type === 'input' && n.props.type === 'checkbox')
  checkbox.props.onChange({ target: { checked: true } }); await view.flush()
  assert.equal(view.button(confirm).props.disabled, false)
  await view.button(confirm).props.onClick(); await view.flush()
  assert.equal(posts.length, 2)
  assert.deepEqual(posts[1].body, { rebuild_id: 'a'.repeat(64), confirmed: true })
  assert.equal(view.button(confirm), undefined)
  view.unmount()
})

test('cancelled rebuild confirmation never sends a deletion request', async () => {
  const posts = []
  const view = appleInstallerComponent({ desktop: {}, api: async (url, init) => {
    if (init?.method === 'POST') { posts.push(url); return { ok: true, json: async () => ({ rebuild_id: 'b'.repeat(64) }) } }
    return { ok: true, json: async () => url.endsWith('/runtime/status') ? { state: 'failed', can_rebuild: true } : {} }
  } })
  await view.flush(); await view.button('Check whether replacement is available').props.onClick(); await view.flush()
  view.button('Cancel').props.onClick(); await view.flush()
  assert.equal(posts.length, 1); assert.equal(view.button('Delete old environment and create a new one'), undefined)
  view.unmount()
})

test('Windows never receives the macOS rebuild offer', async () => {
  const view = appleInstallerComponent({ desktop: {}, runtime: () => ({ state: 'failed', runtime_kind: 'wsl2', can_rebuild: true }) })
  await view.flush(); assert.equal(view.button('Check whether replacement is available'), undefined)
  assert.equal(view.requests.filter(r => r.method === 'POST').length, 0); view.unmount()
})

test('publication errors export fixed operation, path lengths and Win32 code without any local path', () => {
  const { buildDownloadFailureReport, sanitizeDownloadDiagnostic, downloadFailureSummary } = componentLoader({})('components/DownloadFailureDetails.tsx')
  const diagnostic = { stage: 'publication', attempt: 1, reason: 'path_too_long',
    exceptions: [{ type: 'FileNotFoundError', system_error: 'ENAMETOOLONG', winerror: 206, message: 'private-secret', filename: 'private-secret' }],
    output: { operation: 'replace', problem: 'path_too_long', path_units: 310, limit_units: 240,
      root_units: 70, parent_exists: true, source_exists: true, rollback: 'completed', backups_retained: false,
      path: 'private-secret', artist: 'private-secret' } }
  const text = buildDownloadFailureReport({ error_code: 'output_path_too_long', failure_diagnostic: diagnostic }, '1.3.1-test.2')
  const report = JSON.parse(text)
  assert.equal(report.code, 'output_path_too_long')
  assert.equal(report.diagnostic.output.operation, 'replace')
  assert.equal(report.diagnostic.output.path_units, 310)
  assert.equal(report.diagnostic.exceptions[0].winerror, 206)
  assert.doesNotMatch(text, /private-secret/)
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    for (const code of ['output_path_too_long', 'output_source_missing', 'output_destination_missing']) {
      assert.equal(downloadFailureSummary({ error_code: code }, key => tr[lang][key] || key), tr[lang]['apple.error.' + code])
    }
    assert.ok(tr[lang]['apple.error.output_path_too_long'].includes('D:\\Qrip'))
  }
  for (const value of [-1, 1000001, true, 1.5, [], {}, 'private-secret']) {
    const safe = sanitizeDownloadDiagnostic({ output: { operation: value, path_units: value, path: 'private-secret' },
      exceptions: [{ type: 'OSError', winerror: value }] })
    assert.equal(safe.output, undefined)
    assert.equal(safe.exceptions[0].winerror, undefined)
  }
})

test('publication recovery details display translated operation and retained-backup warning in both languages', () => {
  for (const lang of ['en', 'zh']) {
    const read = componentLoader({}, lang), Details = read('components/DownloadFailureDetails.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Details, { item: {
      error_code: 'output_source_missing', failure_diagnostic: { stage: 'publication', reason: 'source_missing',
        exceptions: [{ type: 'FileNotFoundError', system_error: 'ENOENT', winerror: 2 }],
        output: { operation: 'source_check', path_units: 230, limit_units: 240, root_units: 60,
          rollback: 'failed', backups_retained: true, cleanup_failed: true, path: 'private-secret' } },
    } })))
    assert.match(html, /Win32 2/)
    assert.match(html, /230/)
    assert.match(html, lang === 'zh' ? /检查已验证的临时文件/ : /Checking the verified temporary file/)
    assert.match(html, /\.qrip-apple-/)
    assert.doesNotMatch(html, /private-secret|dl\.diagnostic\./)
  }
})

test('plain track placeholders preview as 01 without rewriting stored or explicit formats', () => {
  const { previewTemplate, templateToDisplay, displayToTemplate, FILE_PRESETS } = load('namingTemplates.ts')
  assert.equal(previewTemplate('{track} - {title}', 'file'), '01 - Get Lucky')
  assert.equal(previewTemplate('{title} - {tracknumber} - {track}', 'file'), 'Get Lucky - 01 - 01')
  assert.equal(previewTemplate('{track:} - {title}', 'file'), '01 - Get Lucky')
  for (const [spec, result] of [['1d', '1'], ['01d', '1'], ['02d', '01'], ['03d', '001'], ['04d', '0001'], ['4d', '   1']]) {
    assert.equal(previewTemplate(`{track:${spec}}`, 'file'), result)
  }
  assert.equal(previewTemplate('{{track}} - {title}', 'file'), '{track} - Get Lucky')
  assert.equal(previewTemplate('{artist} - {title}', 'file'), 'Daft Punk - Get Lucky')
  assert.ok(FILE_PRESETS.filter(value => value.includes('{track}')).every(value => previewTemplate(value, 'file').startsWith('01')))
  const template = '{track} - {title}'
  assert.equal(displayToTemplate(templateToDisplay(template, 'zh'), 'zh'), template)
})

test('Mac automatic startup can stop and offer a clean reinstall without posting a reset', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) {
    const status = { runtime_kind: 'lima', state: 'preparing', code: 'runtime_rechecking', can_cancel: true }
    const view = appleInstallerComponent({ lang, desktop: {}, accountRestore: { state: 'restoring', saved_session: true },
      api: async url => ({ ok: true, json: async () => url.endsWith('/runtime/status') ? status :
        url.endsWith('/runtime/cancel') ? { ...status, state: 'failed', code: 'runtime_prepare_interrupted', can_cancel: false, can_rebuild: true } : {} }) })
    await view.flush()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.runtime_rechecking']))
    assert.equal(view.button(tr[lang]['apple.rebuild.check']), undefined)
    await view.button(tr[lang]['apple.stopPreparation']).props.onClick()
    await view.flush()
    assert.ok(view.button(tr[lang]['apple.rebuild.check']))
    assert.ok(view.text().includes(tr[lang]['apple.runtime.runtime_prepare_interrupted']))
    assert.deepEqual(view.requests.filter(r => r.method === 'POST').map(r => r.url.split('/').pop()), ['cancel'])
    view.unmount()
  }
})

test('Mac clean install requests a fresh login instead of offering the erased session', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) for (const required of [true, false]) {
    const view = appleInstallerComponent({ lang, desktop: {}, runtime: () => ({
      runtime_kind: 'lima', state: 'ready', requires_sign_in: required }) })
    await view.flush()
    assert.equal(view.text().includes(tr[lang]['apple.runtime.runtime_rebuilt']), required)
    assert.equal(!!view.button(tr[lang]['apple.restore']), !required)
    view.unmount()
  }
})

test('main warns on the third account failure since either valid status; downloads can clear the warning', () => {
  const lib = load('providers.tsx')
  for (const payload of [statusPayload({ apple: true }), statusPayload({ qobuz: true }),
    { providers: { qobuz: { authenticated: false }, apple_music: { authenticated: false, session_recovery_required: true } } }]) {
    const status = lib.parseAccountStatus(payload)
    let now = 0, state = lib.createAccountStartup(now)
    function step(type) {
      state = lib.reduceAccountStartup(state, { type, status, now: now += 2500 })
      assert.equal(lib.accountStartupView(state), 'main')
      assert.equal(state.providers, status.providers)
      return state.reachable
    }
    step('status')
    assert.equal(step('unavailable'), true)
    assert.equal(step('unavailable'), true)
    assert.equal(step('unavailable'), false)
    assert.equal(step('download_ok'), true)
    for (let i = 0; i < 5; i++) {
      assert.equal(step('unavailable'), true)
      assert.equal(step('download_ok'), true)
    }
    for (const expected of [true, true, false, false]) assert.equal(step('unavailable'), expected)
    assert.equal(step('status'), true)
    assert.equal(step('unavailable'), true)
    step('status')
    for (const expected of [true, true, false]) assert.equal(step('unavailable'), expected)
  }
})

test('late download responses cannot authenticate, complete startup, or change the login screen', () => {
  const lib = load('providers.tsx')
  for (const payload of [null, statusPayload(), statusPayload({ state: 'restoring', saved: true })]) {
    let state = lib.createAccountStartup(0)
    if (payload) state = lib.reduceAccountStartup(state, { type: 'status', now: 1, status: lib.parseAccountStatus(payload) })
    state = lib.reduceAccountStartup(state, { type: 'unavailable', now: 2 })
    assert.equal(state.reachable, false)
    assert.equal(lib.reduceAccountStartup(state, { type: 'download_ok', now: 3 }), state)
  }
})

test('backend poll timeouts identify desktop lookup, headers or response body and ignore disposal', async () => {
  for (const stage of ['connection', 'headers', 'body']) {
    const events = [], owner = new AbortController()
    let timer = new AbortController()
    const lib = load('backendStatus.ts', { window: { electronAPI: { recordBackendPoll: async event => events.push(event) } },
      AbortSignal: { any: signals => AbortSignal.any(signals), timeout: ms => { assert.equal(ms, 8000); return timer.signal } } })
    const hang = () => new Promise(() => {})
    const request = async (_url, _init, dispatch) => {
      if (stage === 'connection') return hang()
      dispatch()
      if (stage === 'headers') return hang()
      return { ok: true, status: 200, json: hang }
    }
    const pending = lib.pollStatus('auth', owner.signal, x => x, request)
    await new Promise(resolve => setImmediate(resolve))
    timer.abort()
    await assert.rejects(pending)
    assert.equal(events.length, 1)
    assert.equal(events[0].stage, stage)
    assert.equal(events[0].reason, 'timeout')
    assert.equal(events[0].timeout_ms, 8000)
    assert.equal(events[0].http_status, stage === 'body' ? 200 : undefined)
    timer = new AbortController()
    const cancelled = lib.pollStatus('download', owner.signal, x => x, request)
    owner.abort()
    await assert.rejects(cancelled)
    assert.equal(events.length, 1)
  }
})

test('backend poll diagnostics distinguish transport, local HTTP, malformed responses and recovery without raw details', async () => {
  const events = []
  const lib = load('backendStatus.ts', { window: { electronAPI: { recordBackendPoll: async e => events.push(e) } } })
  const signal = new AbortController().signal
  const response = { ok: true, status: 200, json: async () => ({ token: 'private' }) }
  const ok = async () => response
  await lib.pollStatus('download', signal, x => x, ok)
  assert.equal(events.length, 0)
  const fail = async (request, parse = x => x) => assert.rejects(lib.pollStatus('auth', signal, parse, request))
  await fail(async (_url, _init, dispatch) => { dispatch(); throw Error('http://private') })
  await fail(async () => ({ ok: false, status: 503, body: 'private' }))
  await fail(async () => ({ ...response, json: async () => { throw new SyntaxError('private') } }))
  await fail(ok, () => { throw Error('private') })
  await lib.pollStatus('auth', signal, x => x, ok)
  await lib.pollStatus('auth', signal, x => x, ok)
  assert.deepEqual(events.map(e => e.reason), ['transport', 'http', 'invalid_json', 'invalid_payload', 'recovered'])
  assert.equal(events[1].http_status, 503)
  assert.equal(events[4].consecutive_failures, 4)
  assert.ok(events[4].failure_duration_ms >= 0)
  assert.ok(events[0].peer_success_age_ms >= 0)
  assert.doesNotMatch(JSON.stringify(events), /private|token/)
})

test('download health requires a usable queue snapshot, including when empty', () => {
  const { parseDownloadStatus } = componentLoader({})('pages/DownloadsTab.tsx')
  const valid = { downloading: [], completed: [], failed: [], queue: [] }
  assert.equal(parseDownloadStatus(valid), valid)
  for (const invalid of [null, {}, [], { ...valid, queue: {} }, { ...valid, downloading: [null] },
    { ...valid, failed: [false] }, { ...valid, completed: [{}] }]) assert.throws(() => parseDownloadStatus(invalid))
})

test('backend poll sampling preserves changed HTTP codes and recovery without a write on every retry', async () => {
  const events = []
  const lib = load('backendStatus.ts', {
    window: { electronAPI: { recordBackendPoll: async event => { events.push(event); throw Error('unavailable') } } },
  })
  const signal = new AbortController().signal
  for (const status of [503, 503, 503, 503, 401, 401]) {
    await assert.rejects(lib.pollStatus('download', signal, x => x, async () => ({ ok: false, status })))
  }
  assert.equal(await lib.pollStatus('download', signal, x => x, async () => ({ ok: true, status: 200, json: async () => 1 })), 1)
  assert.deepEqual(events.map(e => [e.reason, e.http_status, e.consecutive_failures]),
    [['http', 503, 1], ['http', 503, 3], ['http', 401, 5], ['recovered', 200, 6]])
})

test('account rows show full current identities, not stale values or secrets', () => {
  const accounts = { qobuz: { authenticated: true, account_label: 'member@example.com' },
    apple_music: { authenticated: true, account_label: '+8613800001111' } }
  for (const language of ['en', 'zh']) {
    const read = componentLoader(accounts, language)
    const render = () => renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(read('pages/SettingsTab.tsx').default)))
    const active = render()
    assert.ok(active.includes('member@example.com') && active.includes('+8613800001111'))
    assert.ok(!active.includes(language === 'zh' ? '切换账号' : 'Switch account'))
    assert.equal(active.split(language === 'zh' ? '退出登录' : 'Sign Out').length - 1, 2)
    accounts.apple_music.authenticated = false
    accounts.apple_music.logout_pending = true
    const pending = render()
    assert.ok(!pending.includes('+8613800001111') && pending.includes('member@example.com'))
    const login = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(read('components/AppleLogin.tsx').default)))
    assert.ok(login.includes(language === 'zh' ? '重试退出' : 'Retry sign-out'))
    assert.ok(!login.includes('type="password"'))
    accounts.apple_music.authenticated = true
    delete accounts.apple_music.logout_pending
  }
})

test('runtime recovery on both platforms names the failed download and separates import from explicit repair', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) for (const component of ['wsl', 'ubuntu', 'debian']) {
    const state = { runtime_kind: component === 'debian' ? 'lima' : 'wsl2', state: 'failed', code: 'component_download_failed',
      can_prepare: true, can_system_prepare: component === 'wsl', download: { component, reason: 'http', http_status: 503 } }
    const calls = []
    const view = appleInstallerComponent({ lang, runtime: () => state, desktop: {
      openWindowsComponent: async kind => { calls.push(kind) }, pickWindowsComponent: async () => 'picked' },
      api: async (url, init) => {
        if (init?.method === 'POST') calls.push([url.split('/').pop(), JSON.parse(init.body)])
        return { ok: true, json: async () => state }
      } })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes('HTTP 503'))
    assert.ok(view.text().includes(tr[lang]['apple.windows.component.' + component]))
    assert.deepEqual(calls, [])
    await view.button(tr[lang]['apple.windows.browser']).props.onClick(); await view.flush()
    await view.button(tr[lang]['apple.windows.import']).props.onClick(); await view.flush()
    assert.deepEqual(calls, [component, ['import-component', { path: 'picked' }]])
    view.unmount()
  }
})

test('on-demand setup polls past three minutes without retrying, opening a browser or losing cancel', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) for (const [component, version] of [['debian', '20261103-2651'], ['ubuntu', '24.04.5'], ['wsl', '3.0.5.0']]) {
    const mac = component === 'debian'
    const state = { runtime_kind: mac ? 'lima' : 'wsl2', state: 'preparing', can_cancel: true, progress: 7,
      code: mac ? 'macos_downloading_image' : 'windows_checking_payload', apple_package_present: true,
      download: { component, version, source: 'primary', stage: 'downloading', received: 24000000, total: 96000000, attempt: 1, max_attempts: 4 } }
    const view = appleInstallerComponent({ lang, desktop: { openWindowsComponent() {}, pickWindowsComponent() {} },
      componentProps: { environmentOnly: true }, runtime: () => state })
    await view.flush()
    assert.ok(view.text().includes(version))
    assert.ok(view.text().includes(tr[lang]['apple.download.stage.downloading']))
    assert.ok(view.text().includes(tr[lang]['apple.download.source.primary']))
    assert.ok(view.text().includes('24.0 / 96.0 MB'))
    assert.ok(view.text().includes('1/4'))
    assert.equal(view.nodes().find(n => n.type === 'progress').props.value, 25)
    for (let i = 0; i < 65; ++i) await view.poll()
    Object.assign(state.download, { source: 'alternate', stage: 'retrying', attempt: 2, reason: 'timeout' })
    await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.download.source.alternate']))
    assert.ok(view.text().includes(tr[lang]['apple.download.stage.retrying']))
    assert.ok(view.text().includes('2/4'))
    assert.equal(view.button(tr[lang]['apple.windows.browser']), undefined)
    assert.equal(view.button(tr[lang]['apple.windows.import']), undefined)
    for (const stage of ['catalog', 'verifying', 'importing']) {
      state.download.stage = stage
      await view.poll()
      assert.ok(view.text().includes(tr[lang]['apple.download.stage.' + stage]))
      assert.equal(view.nodes().find(n => n.type === 'progress').props.value, 7)
    }
    assert.equal(view.requests.filter(r => r.method === 'POST').length, 0)
    view.button(tr[lang][mac ? 'apple.stopPreparation' : 'apple.cancel']).props.onClick()
    await view.flush()
    assert.deepEqual(view.requests.filter(r => r.method === 'POST').map(r => r.url.split('/').pop()), ['cancel'])
    view.unmount()
  }
})

test('Debian recovery uses versioned browser fallback, handles cancel and resumes only on explicit prepare', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) {
    const calls = [], file = deferredInstaller()
    let state = { runtime_kind: 'lima', state: 'failed', code: 'component_download_failed', can_prepare: true,
      apple_package_present: true, download: { component: 'debian', reason: 'space', source: 'alternate', version: '20261103-2651', attempt: 4, max_attempts: 4 } }
    const view = appleInstallerComponent({ lang, desktop: {
      openWindowsComponent: async (...args) => calls.push(args), pickWindowsComponent: async kind => { calls.push(kind); return file.promise } },
      api: async (url, init) => {
        if (init?.method === 'POST') {
          calls.push(url.split('/').pop())
          state = { ...state, state: 'installed', code: 'macos_component_verified', download: undefined }
        }
        return { ok: true, json: async () => state }
      } })
    await view.flush()
    assert.ok(view.text().includes(tr[lang]['apple.windows.reason.space']))
    assert.ok(view.text().includes(tr[lang]['apple.download.source.alternate']))
    assert.ok(view.text().includes('4/4'))
    assert.ok(view.button(tr[lang]['apple.download.retry']))
    await view.button(tr[lang]['apple.windows.browser']).props.onClick()
    await view.flush()
    const choose = view.button(tr[lang]['apple.windows.import']).props.onClick
    const selected = choose(); choose(); await view.flush()
    assert.deepEqual(calls, [['debian', '20261103-2651'], 'debian'])
    file.resolve('selected-image')
    await selected; await view.flush()
    assert.deepEqual(calls, [['debian', '20261103-2651'], 'debian', 'import-component'])
    assert.ok(view.text().includes(tr[lang]['apple.runtime.macos_component_verified']))
    assert.equal(view.button(tr[lang]['apple.windows.browser']), undefined)
    view.button(tr[lang]['apple.continuePrepare']).props.onClick(); await view.flush()
    assert.deepEqual(calls.slice(-2), ['import-component', 'prepare'])
    view.unmount()
  }
})

test('component progress and diagnostics ignore untrusted fields and mismatched platform or version', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const data = { component: 'debian', stage: 'https://private', source: 'private', reason: 'http', http_status: 700,
    received: -1, total: 'private', attempt: 4, max_attempts: 2, path: 'private' }
  const state = { state: 'failed', code: 'component_download_failed', runtime_kind: 'lima', download: data }
  const view = appleInstallerComponent({ desktop: { openWindowsComponent() {}, pickWindowsComponent: async () => null }, runtime: () => state })
  await view.flush()
  assert.doesNotMatch(view.text(), /private|700|NaN|4\/2|apple\.windows\.reason|apple\.download\./)
  await view.button(tr.en['apple.windows.import']).props.onClick(); await view.flush()
  assert.equal(view.requests.filter(r => r.method === 'POST').length, 0)
  for (const invalid of [{ component: 'ubuntu' }, { component: 'other' }, { version: '../private' }, { version: '1.2?private' }]) {
    state.download = { ...data, ...invalid }; await view.poll()
    assert.equal(view.button(tr.en['apple.windows.browser']), undefined)
    assert.doesNotMatch(view.text(), /private/)
  }
  view.unmount()
})

test('old environment cleanup requires a ready, eligible Mac and separate check, consent and confirm', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) {
    const t = tr[lang], id = 'e'.repeat(64), calls = []
    const state = { runtime_kind: 'lima', state: 'ready', can_cleanup_redundant: true }
    let check = { cleanup_id: 'private', count: 2 }
    const view = appleInstallerComponent({ lang, componentProps: { environmentOnly: true }, api: async (url, init) => {
      if (init?.method !== 'POST') return { ok: true, json: async () => state }
      calls.push([url.split('/').slice(-2).join('/'), init.body ? JSON.parse(init.body) : null])
      return { ok: true, json: async () => url.endsWith('/check') ? check : { removed: 2 } }
    } })
    await view.flush()
    assert.deepEqual(calls, [])
    const click = async label => { view.button(t[label]).props.onClick(); await view.flush() }
    await click('apple.cleanup.check')
    assert.ok(view.text().includes(t['apple.error.redundant_failed']))
    assert.equal(view.button(t['apple.cleanup.confirm']), undefined)
    check = { cleanup_id: id, count: 2 }
    await click('apple.cleanup.check')
    assert.ok(view.text().includes(t['apple.cleanup.hint'].replace('{count}', '2')))
    assert.ok(!view.text().includes(id))
    assert.equal(view.button(t['apple.cleanup.confirm']).props.disabled, true)
    await click('apple.cancel')
    assert.equal(view.button(t['apple.cleanup.confirm']), undefined)
    assert.equal(calls.length, 2)
    await click('apple.cleanup.check')
    const agree = async () => {
      view.nodes().find(n => n.type === 'input' && n.props.type === 'checkbox').props.onChange({ target: { checked: true } })
      await view.flush()
    }
    await agree()
    state.can_cleanup_redundant = false; await view.poll()
    assert.equal(view.button(t['apple.cleanup.confirm']), undefined)
    state.can_cleanup_redundant = true; await view.poll()
    await click('apple.cleanup.check')
    assert.equal(view.button(t['apple.cleanup.confirm']).props.disabled, true)
    await agree()
    assert.equal(view.button(t['apple.cleanup.confirm']).props.disabled, false)
    await click('apple.cleanup.confirm')
    assert.deepEqual(calls.slice(-2), [['redundant/check', null], ['redundant/confirm', { cleanup_id: id, confirmed: true }]])
    assert.equal(calls.length, 5)
    assert.ok(view.text().includes(t['apple.cleanup.done'].replace('{count}', '2')))
    assert.equal(view.button(t['apple.cleanup.check']), undefined)
    view.unmount()
  }
})

test('old environment cleanup is hidden on Windows, during preparation, and outside management', async () => {
  for (const [runtime_kind, state, environmentOnly] of [['wsl2', 'ready', true], ['lima', 'failed', true], ['lima', 'preparing', true], ['lima', 'ready', false]]) {
    const view = appleInstallerComponent({ componentProps: { environmentOnly },
      runtime: () => ({ runtime_kind, state, can_cleanup_redundant: true }) })
    await view.flush()
    assert.equal(view.button('Clean up old environments'), undefined)
    assert.equal(view.requests.some(r => r.method === 'POST'), false)
    view.unmount()
  }
})

test('Qobuz-only and explicit Qobuz startup do not mount Apple setup or wait for an Apple restore', () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const lib = load('providers.tsx')
  for (const lang of ['zh', 'en']) for (const saved of [false, true]) {
    const read = componentLoader({ qobuz: { authenticated: false }, apple_music: { authenticated: false } }, lang, {
      reachable: true, appleRestore: { state: saved ? 'restoring' : 'not_needed', saved_session: saved },
    })
    const Login = read('pages/LoginPage.tsx').default, Language = read('i18n.tsx').LanguageProvider
    const html = renderToStaticMarkup(React.createElement(Language, null, React.createElement(Login, saved ? { initialSource: 'qobuz' } : {})))
    assert.match(html, /aria-pressed="true"[^>]*>Qobuz<\/button>/)
    assert.ok(!html.includes(tr[lang]['apple.intro']))
    assert.ok(!html.includes(tr[lang]['apple.prepare']))
    const status = lib.parseAccountStatus(statusPayload({ qobuz: true, state: saved ? 'restoring' : 'not_needed', saved }))
    const startup = lib.reduceAccountStartup(lib.createAccountStartup(0), { type: 'status', now: 5, status })
    assert.equal(lib.accountStartupView(startup), 'main')
    assert.equal(lib.accountStartupDeadline(startup), null)
  }
})

test('a lost status poll preserves the active download, explicit cancel and latest successful operation', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  const status = { state: 'preparing', runtime_kind: 'lima', can_cancel: true, can_prepare: true, code: 'macos_downloading_image',
    download: { component: 'debian', version: '20261103-2651', stage: 'downloading', received: 12000000, total: 24000000 } }
  const stale = deferredInstaller()
  let polls = 0
  const view = appleInstallerComponent({ componentProps: { environmentOnly: true }, desktop: {}, api: async (url, init) => {
    if (init?.method === 'POST') return { ok: true, json: async () => ({ state: 'stopped', code: 'runtime_cancelled' }) }
    if (++polls === 2) throw Error('private')
    if (polls === 3) return stale.promise
    return { ok: true, json: async () => status }
  } })
  await view.flush(); await view.poll()
  assert.ok(view.text().includes(tr.en['apple.download.pollInterrupted']))
  assert.ok(view.text().includes('12.0 / 24.0 MB'))
  assert.ok(view.button(tr.en['apple.stopPreparation']))
  assert.equal(view.requests.filter(r => r.method === 'POST').length, 0)
  const late = view.poll()
  view.button(tr.en['apple.stopPreparation']).props.onClick(); await view.flush()
  stale.resolve({ ok: true, json: async () => status }); await late
  assert.ok(view.text().includes(tr.en['apple.runtime.runtime_cancelled']))
  assert.ok(!view.text().includes(tr.en['apple.download.pollInterrupted']))
  assert.ok(!view.text().includes('12.0 / 24.0 MB'))
  assert.equal(view.requests.filter(r => r.method === 'POST').length, 1)
  view.unmount()
})

test('both platforms localize environment decisions, cached progress and recoverable download errors', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) for (const kind of ['lima', 'wsl2']) {
    const state = { runtime_kind: kind, state: 'ready', code: 'runtime_ready', environment_action: 'existing' }
    const view = appleInstallerComponent({ lang, desktop: { openWindowsComponent() {}, pickWindowsComponent() {} },
      componentProps: { environmentOnly: true }, runtime: () => state })
    await view.flush()
    for (const action of ['existing', 'resumed', 'continued', 'recovered', 'created']) {
      state.environment_action = action; await view.poll()
      assert.ok(view.text().includes(tr[lang]['apple.environment.' + action]))
      assert.equal(view.button(tr[lang]['apple.windows.import']), undefined)
    }
    Object.assign(state, { state: 'failed', environment_action: 'conflict', code: kind === 'lima' ? 'runtime_owner_conflict' : 'wsl_owner_conflict' })
    await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.environment.conflict']))
    const download = { component: kind === 'lima' ? 'debian' : 'ubuntu', stage: 'verifying', source: 'cache' }
    Object.assign(state, { state: 'preparing', code: 'checking_runtime', download, environment_action: 'hidden-principal' })
    await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.download.source.cache']))
    assert.ok(!view.text().includes('hidden-principal'))
    Object.assign(state, { state: 'failed', code: 'component_download_failed' })
    for (const reason of ['space', 'busy', 'permission', 'dns', 'connection', 'http', 'checksum', 'incomplete', 'timeout', 'response', 'tls', 'io']) {
      Object.assign(download, { source: 'manual', reason }); await view.poll()
      assert.ok(view.text().includes(tr[lang]['apple.windows.reason.' + reason]))
      assert.ok(view.text().includes(tr[lang]['apple.download.source.manual']))
      assert.equal(!!view.button(tr[lang]['apple.windows.import']), reason !== 'busy')
    }
    assert.equal(view.requests.some(r => r.method === 'POST'), false)
    view.unmount()
  }
})

test('optional WSL feature has its own consent and unrecognized features do not invite reinstall', async () => {
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) for (const required of [true, false]) {
    const state = { runtime_kind: 'wsl2', state: 'failed', can_prepare: true, can_system_prepare: required,
      code: required ? 'wsl_optional_component_required' : 'windows_feature_unavailable' }
    const posts = []
    const view = appleInstallerComponent({ lang, runtime: () => state, desktop: {},
      api: async (url, init) => {
        if (init?.method === 'POST') posts.push(url)
        return { ok: true, json: async () => state }
      } })
    await view.flush(); await view.poll()
    assert.ok(view.text().includes(tr[lang]['apple.runtime.' + state.code]))
    assert.equal(view.button(tr[lang]['apple.windows.retrySystem']), undefined)
    assert.deepEqual(posts, [])
    const button = view.button(tr[lang]['apple.windows.enableOptional'])
    if (required) {
      await button.props.onClick(); await view.flush()
      assert.equal(posts.length, 1)
      assert.ok(posts[0].endsWith('/system-prepare'))
    } else assert.equal(button, undefined)
    view.unmount()
  }
})

test('Qobuz startup distinguishes a pending check, a failed check and an expired live session', () => {
  const provider = load('providers.tsx')
  const status = qobuz => provider.parseAccountStatus({ providers: { apple_music: { authenticated: false }, qobuz: { authenticated: false, ...qobuz } } })
  const view = qobuz => provider.accountStartupView(provider.reduceAccountStartup(
    provider.createAccountStartup(0), { type: 'status', status: status(qobuz), now: 10 }))
  assert.equal(view({ saved_session: true, restore_state: 'restoring' }), 'login')
  assert.equal(view({ saved_session: true, restore_state: 'failed' }), 'login')
  assert.equal(view({ saved_session: true, restore_state: 'failed', session_recovery_required: true }), 'main')
  for (const bad of [{ session_recovery_required: 'yes' }, { saved_session: 1 }, { restore_state: 'ok' }]) assert.throws(() => status(bad))
})

test('Qobuz client check 403 has its own localized advice, safe details and scoped export', () => {
  const failure = { operation: 'popup', stage: 'client_check', outcome: 'failed', code: 'qobuz_check_rejected',
    upstream_http_status: 403, local_http_status: 502, route: 'system_proxy', attempt: 1, message: 'secret', user_id: 'secret' }
  for (const lang of ['zh', 'en']) {
    const accounts = { qobuz: { authenticated: false, restore_state: 'failed', saved_session: true, login_diagnostic: failure },
      apple_music: { authenticated: false } }
    const read = componentLoader(accounts, lang, {}, { window: { electronAPI: { exportDiagnostics: async () => {} } } })
    const Login = read('pages/LoginPage.tsx').QobuzLogin
    const markup = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(Login)))
    assert.match(markup, /role="alert"/)
    assert.match(markup, /HTTP 403/)
    assert.match(markup, /HTTP 502/)
    assert.match(markup, lang === 'zh' ? /播放校验/ : /playback check/i)
    assert.match(markup, lang === 'zh' ? /系统代理/ : /system proxy/i)
    assert.match(markup, lang === 'zh' ? /恢复已保存的登录/ : /Restore saved sign-in/)
    assert.match(markup, lang === 'zh' ? /导出脱敏诊断/ : /Export.*diagnostics/)
    assert.doesNotMatch(markup, /secret|qobuz\.stage|qobuz\.error|有效的 Qobuz Token/)
  }
})

test('settings expose one global diagnostic action in Environment for either service (#172)', async () => {
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const t = translations[lang]
    const calls = []
    const desktop = { exportDiagnostics: async request => { calls.push(request); return { saved: true } } }
    for (const [qobuz, apple] of [[true, false], [false, true], [true, true]]) {
      const accounts = { qobuz: { authenticated: qobuz }, apple_music: { authenticated: apple } }
      const read = componentLoader(accounts, lang, {}, { window: { electronAPI: desktop } })
      const html = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null,
        React.createElement(read('pages/SettingsTab.tsx').default)))
      const sections = html.split('<section ')
      const at = sections.findIndex(s => s.includes(t['set.environment'] + '</h2>'))
      assert.ok(at > 0 && sections[at - 1].includes(t['set.account'] + '</h2>'))
      assert.ok(sections[at + 1].includes(t['set.about'] + '</h2>'))
      assert.ok(sections[at].includes(t['apple.exportDiagnostics']))
      assert.equal(html.split(t['apple.exportDiagnostics']).length - 1, 1)
      assert.doesNotMatch(html, /Manage local environment|管理本机运行环境|切换账号|Switch account/)
    }
    const view = appleInstallerComponent({ component: 'components/DiagnosticExportButton.tsx',
      desktop, lang, componentProps: { request: { source: 'app' } } })
    await view.button(t['apple.exportDiagnostics']).props.onClick()
    await view.flush()
    assert.deepEqual(calls, [{ source: 'app' }])
    assert.ok(view.text().includes(t['apple.diagnosticsSaved']))
    view.unmount()
  }
})

test('Qobuz errors and phases are translated and both UI and desktop enforce a fixed schema', () => {
  const schema = load('../electron/qobuz-session-diagnostics.cts')
  const { __translations: translations } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['zh', 'en']) {
    for (const reason of schema.qobuzReasons) assert.ok(translations[lang]['qobuz.error.' + reason], reason)
    for (const reason of schema.qobuzProbeReasons) assert.ok(translations[lang]['qobuz.probe.' + reason], reason)
    for (const stage of schema.qobuzStages) assert.ok(translations[lang]['qobuz.stage.' + stage], stage)
  }
  const d = { code: 'qobuz_tls', stage: 'network', outcome: 'failed', operation: 'restore',
    route: 'proxy-secret', url: 'secret', http_status: 401, upstream_http_status: 1000, account: 'secret',
    direct_probe: 'timeout', proxy_probe: 'secret', proxy_probe_http: 407 }
  assert.equal(schema.sanitizeQobuzDiagnostic(d).direct_probe, 'timeout')
  assert.equal(schema.sanitizeQobuzDiagnostic(d).proxy_probe_http, undefined)
  assert.equal(schema.sanitizeQobuzDiagnostic({ ...d, code: 'qobuz_secret' }), undefined)
  assert.doesNotMatch(JSON.stringify(schema.sanitizeQobuzDiagnostic(d)), /secret|http_status/)
})

test('Apple native failure before 2FA and expired session are actionable without inventing a server cause', () => {
  for (const lang of ['zh', 'en']) {
    const read = componentLoader({}, lang), Details = read('components/AppleSessionDetails.tsx').default
    const value = { operation: 'login', stage: 'native_auth', code: 'session_login_failed', http_status: 502,
      request_step: 'login', duration_ms: 1320, native: { stage: 'native_response', response_type: 4, hsa2_requested: false, password: 'secret' } }
    const markup = renderToStaticMarkup(React.createElement(read('i18n.tsx').LanguageProvider, null, React.createElement(Details, { value })))
    assert.match(markup, lang === 'zh' ? /未请求验证码/ : /did not request a verification code/i)
    assert.match(markup, lang === 'zh' ? /本地服务/ : /local service/i)
    assert.match(markup, /1320/)
    assert.doesNotMatch(markup, /secret/)
  }
})

test('Apple connection check only runs on click and presents both trust contexts without account claims', async () => {
  for (const lang of ['zh', 'en']) {
    const pending = deferredInstaller()
    const view = appleInstallerComponent({ component: 'components/AppleLoginCheck.tsx', lang, api: () => pending.promise })
    await view.flush()
    assert.equal(view.requests.length, 0)
    const button = view.button(lang === 'zh' ? '检查登录连接' : 'Check sign-in connection')
    const first = button.props.onClick()
    const duplicate = button.props.onClick()
    await view.flush()
    assert.equal(view.requests.length, 1)
    assert.match(view.requests[0].url, /\/apple\/login-connection-check$/)
    assert.equal(view.requests[0].method, 'POST')
    pending.resolve({ ok: true, json: async () => ({ schema_version: 1, timestamp_ms: 343, guest_kind: 'lima',
      desktop: { idmsa: 'ok', gsa: 'ok' }, guest: { idmsa: 'ok', gsa: 'certificate' }, clock_differs: false, message: 'secret' }) })
    await Promise.all([first, duplicate]); await view.flush()
    assert.match(view.text(), lang === 'zh' ? /证书校验失败/ : /certificate check failed/i)
    assert.match(view.text(), /gsa.apple.com/)
    assert.doesNotMatch(view.text(), /secret|apple\.check\./)
    view.unmount()
  }
})

function qobuzView(options = {}) {
  return appleInstallerComponent({ component: 'components/QobuzLogin.tsx', ...options })
}
function displayedFailure(view) {
  return view.nodes().find(node => node.props.value?.outcome === 'failed')?.props.value
}

test('Qobuz double clicks open one popup and verify once before completing', async () => {
  const pending = deferredInstaller(), client = deferredInstaller()
  const order = []
  const view = qobuzView({ desktop: { openOAuth: () => { order.push('popup'); return pending.promise } },
    refresh: async () => order.push('refresh'), componentProps: { onDone: () => order.push('done') },
    api: (url, init) => {
      order.push('verify')
      assert.match(url, /\/auth\/login\/google$/)
      assert.equal(init.method, 'POST')
      assert.deepEqual(JSON.parse(init.body), { user_id: '1234', token: 'sensitive' })
      return client.promise
    } })
  const click = view.button('Sign in with Qobuz').props.onClick
  click(); click(); await view.flush()
  assert.deepEqual(order, ['popup'])
  pending.resolve(JSON.stringify({ userId: '1234', token: 'sensitive' })); await view.flush()
  assert.deepEqual(order, ['popup', 'verify'])
  assert.match(view.text(), /Verifying your Qobuz account/)
  assert.doesNotMatch(view.text(), /sensitive/)
  client.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) })
  await view.flush()
  assert.deepEqual(order, ['popup', 'verify', 'refresh', 'done'])
  assert.equal(view.requests.length, 1)
  assert.equal(displayedFailure(view), undefined)
  view.unmount()
})

test('Qobuz cancel, timeout, crash or malformed handoff never submit credentials or show raw errors', async () => {
  const cases = [[null, 'popup_closed'], ['bad-sensitive', 'popup_failed'],
    [{ error: 'load-failed', code: -105, url: 'sensitive' }, 'popup_failed'],
    [{ error: 'timeout' }, 'popup_timeout'], [{ error: 'busy' }, 'busy'],
    [{ userId: 'abc', token: 'sensitive' }, 'popup_incomplete'], [{ token: 'sensitive' }, 'popup_incomplete']]
  for (const [raw, reason] of cases) {
    const view = qobuzView({ desktop: { openOAuth: async () => raw && (typeof raw === 'string' ? raw : JSON.stringify(raw)) } })
    view.button('Sign in with Qobuz').props.onClick()
    await view.flush()
    assert.equal(view.requests.length, 0)
    assert.equal(displayedFailure(view)?.code, 'qobuz_' + reason)
    assert.doesNotMatch(JSON.stringify(displayedFailure(view)), /sensitive/)
    assert.equal(view.button('Sign in with Qobuz').props.disabled, false)
    view.unmount()
  }
  const pending = deferredInstaller()
  const view = qobuzView({ desktop: { openOAuth: () => pending.promise } })
  view.button('Sign in with Qobuz').props.onClick()
  view.unmount()
  pending.resolve(JSON.stringify({ userId: '42', token: 'sensitive' }))
  await view.flush()
  assert.equal(view.lateWrites, 0)
  assert.equal(view.requests.length, 0)
})

test('Qobuz token form masks and clears input and rejects a mismatched backend diagnosis', async () => {
  const pending = deferredInstaller()
  let body
  const view = qobuzView({ api: (url, init) => { body = JSON.parse(init.body); return pending.promise } })
  view.button('Sign in with Token ▾').props.onClick()
  await view.flush()
  const inputs = () => view.nodes().filter(node => node.type === 'input')
  assert.equal(inputs()[1].props.type, 'password')
  inputs()[0].props.onChange({ target: { value: 'a123' } })
  inputs()[1].props.onChange({ target: { value: 'sensitive' } })
  await view.flush()
  const submit = view.nodes().find(node => node.type === 'form').props.onSubmit
  submit({ preventDefault() {} }); submit({ preventDefault() {} })
  await view.flush()
  assert.equal(view.requests.length, 1)
  assert.equal(inputs()[1].props.value, '')
  assert.deepEqual(body, { user_id: '123', token: 'sensitive' })
  pending.resolve({ ok: false, status: 503, json: async () => ({ detail: { qobuz_session: {
    operation: 'popup', stage: 'client_check', outcome: 'failed', code: 'qobuz_check_rejected', token: 'sensitive',
  } } }) })
  await view.flush()
  assert.equal(displayedFailure(view)?.code, 'qobuz_backend_response')
  assert.equal(displayedFailure(view)?.local_http_status, 503)
  assert.doesNotMatch(JSON.stringify(displayedFailure(view)), /sensitive/)
  view.unmount()
})

test('Qobuz saved sign-in is not removed by an accidental click or while restoring', async () => {
  const qobuz = { authenticated: false, saved_session: true, restore_state: 'failed' }
  const pending = qobuzView({ qobuz: { ...qobuz, restore_state: 'restoring' } })
  assert.equal(pending.button('Remove saved Qobuz sign-in'), undefined)
  pending.unmount()
  const view = qobuzView({ qobuz, api: async () => ({ ok: false, status: 500,
    json: async () => ({ detail: { code: 'qobuz_storage_failed' } }) }) })
  view.button('Remove saved Qobuz sign-in').props.onClick(); await view.flush()
  assert.equal(view.requests.length, 0)
  view.button('Cancel').props.onClick(); await view.flush()
  assert.equal(view.requests.length, 0)
  view.button('Remove saved Qobuz sign-in').props.onClick(); await view.flush()
  view.button('Confirm removal').props.onClick(); await view.flush()
  assert.equal(view.requests.length, 1)
  assert.match(view.requests[0].url, /\/auth\/logout\?source=qobuz$/)
  assert.equal(displayedFailure(view)?.code, 'qobuz_storage_failed')
  view.unmount()
})

test('Apple password and verification are each sent once; a rejected code is cleared, not replayed', async () => {
  const sent = []
  const view = appleInstallerComponent({ api: async (url, init) => {
    if (init?.method === 'POST') {
      sent.push(JSON.parse(init.body))
      if (url.endsWith('/login')) return { ok: true, status: 202, json: async () => ({ challenge_id: 'challenge' }) }
      return { ok: false, status: 401, json: async () => ({ detail: { code: 'invalid_code' } }) }
    }
    return { ok: true, json: async () => url.endsWith('/challenge') ? { pending: false } : { state: 'ready' } }
  } })
  const field = kind => view.nodes().find(node => node.type === 'input' && node.props.autoComplete === kind)
  const doubleSubmit = async () => {
    const submit = view.nodes().find(node => node.type === 'form').props.onSubmit
    submit({ preventDefault() {} }); submit({ preventDefault() {} })
    await view.flush()
  }
  await view.flush()
  field('username').props.onChange({ target: { value: 'account' } })
  field('current-password').props.onChange({ target: { value: 'sensitive' } })
  await view.flush(); await doubleSubmit()
  field('one-time-code').props.onChange({ target: { value: '123456' } })
  await view.flush(); await doubleSubmit()
  assert.equal(field('one-time-code').props.value, '')
  await view.poll()
  assert.deepEqual(sent, [{ username: 'account', password: 'sensitive' }, { challenge_id: 'challenge', code: '123456' }])
  assert.doesNotMatch(view.text(), /123456|sensitive/)
  view.unmount()
})

test('Apple offline or malformed login reply exports only the visible local failure without retrying credentials', async () => {
  for (const mode of ['offline', 'malformed', 'incomplete', 'mismatched']) {
    let saved
    const view = appleInstallerComponent({
      desktop: { exportDiagnostics: async report => { saved = report; return { saved: true } } },
      api: async (url, init) => {
        if (init?.method !== 'POST') return { ok: true, json: async () => url.endsWith('/challenge') ? { pending: false } : { state: 'ready' } }
        if (mode === 'offline') throw Error('sensitive')
        if (mode === 'malformed') return { ok: false, status: 502, json: async () => { throw Error('sensitive') } }
        if (mode === 'mismatched') return { ok: false, status: 409, json: async () => ({ detail: {
          code: 'session_busy', session_diagnostic: { operation: 'restore', code: 'session_expired', stage: 'request' },
        } }) }
        return { ok: true, status: 200, json: async () => ({ state: 'unknown' }) }
      } })
    await view.flush()
    for (const name of ['username', 'current-password']) {
      view.nodes().find(node => node.type === 'input' && node.props.autoComplete === name).props.onChange({ target: { value: 'sensitive' } })
    }
    await view.flush()
    view.nodes().find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
    await view.flush()
    const exportButton = view.button('Export safe diagnostics')
    assert.ok(exportButton, mode)
    exportButton.props.onClick(); await view.flush()
    assert.equal(saved.source, 'apple_music')
    assert.equal(saved.diagnostic.operation, 'login')
    assert.equal(saved.diagnostic.stage, 'backend')
    assert.equal(saved.diagnostic.code, mode === 'offline' ? 'backend_unavailable' : mode === 'mismatched' ? 'session_busy' : 'session_invalid_response')
    assert.equal(saved.diagnostic.local_http_status, ({ malformed: 502, incomplete: 200, mismatched: 409 })[mode])
    assert.doesNotMatch(JSON.stringify(saved), /sensitive|session_expired/)
    assert.equal(view.requests.filter(row => row.method === 'POST').length, 1)
    view.unmount()
  }
})

test('a late Apple restore retry never replaces a settled login form with the startup screen', () => {
  const lib = load('providers.tsx')
  let state = lib.createAccountStartup(0)
  const update = (now, phase, apple = false) => {
    const status = lib.parseAccountStatus(statusPayload({ state: phase, saved: true, apple }))
    state = lib.reduceAccountStartup(state, { type: 'status', now, status })
    return lib.accountStartupView(state)
  }
  assert.equal(update(1, 'restoring'), 'startup')
  assert.equal(update(2, 'failed'), 'login')
  assert.equal(update(5002, 'restoring'), 'login')
  assert.equal(state.appleRestore.state, 'restoring')
  assert.equal(lib.accountStartupDeadline(state), null)
  assert.equal(update(5100, 'complete', true), 'main')
})

test('foreground Qobuz popup and Apple verification keep the login form until completion or unmount', async () => {
  const pending = deferredInstaller(), states = []
  const qobuz = qobuzView({ desktop: { openOAuth: () => pending.promise },
    componentProps: { onPendingChange: value => states.push(value) } })
  qobuz.button('Sign in with Qobuz').props.onClick()
  await qobuz.flush()
  assert.deepEqual(states, [true])
  pending.resolve(null)
  await qobuz.flush()
  assert.deepEqual(states, [true, false])
  qobuz.unmount()
  const apple = appleInstallerComponent({ componentProps: { onPendingChange: value => states.push(value) },
    api: async url => ({ ok: true, json: async () => url.endsWith('/apple/challenge')
      ? { challenge_id: 'synthetic-challenge' } : { state: 'ready' } }) })
  await apple.flush()
  assert.deepEqual(states, [true, false, true])
  apple.unmount()
  assert.deepEqual(states, [true, false, true, false])
})

test('live parallel settings ignore stale reads, serialize rapid writes and roll back to the last success', async () => {
  const { ParallelSetting } = load('parallelSetting.ts')
  const values = [], writes = [], finish = []
  const settings = new ParallelSetting(value => values.push(value))
  const read = settings.beginRead()
  read(5)
  const old = settings.beginRead()
  const persist = value => new Promise(resolve => { writes.push(value); finish.push(resolve) })
  const first = settings.select(4, persist)
  const stale = settings.beginRead()
  const second = settings.select(3, persist)
  const last = settings.select(1, persist)
  old(2)
  await new Promise(setImmediate)
  assert.deepEqual(writes, [4])
  finish.shift()(true)
  await new Promise(setImmediate)
  assert.deepEqual(writes, [4, 3])
  finish.shift()(false)
  await new Promise(setImmediate)
  finish.shift()(false)
  await Promise.all([first, second, last])
  stale(5)
  assert.deepEqual(values, [5, 4, 3, 1, 4])
  await settings.select(5, async () => { throw Error('secret') })
  assert.equal(values.at(-1), 4)
  await settings.select(2, async () => true)
  assert.equal(values.at(-1), 2)
})

test('live parallel reads accept only the newest response and validate integers', async () => {
  const { ParallelSetting } = load('parallelSetting.ts')
  const values = [], settings = new ParallelSetting(value => values.push(value))
  const oldRead = settings.beginRead(), current = settings.beginRead()
  current(3); oldRead(1)
  for (const bad of [0, 6, 1.5, true, '2', NaN]) {
    settings.beginRead()(bad)
    await settings.select(bad, async () => { throw Error('must not write') })
  }
  assert.deepEqual(values, [3])
})

test('failure summaries identify the responding service and require explicit evidence of session loss', () => {
  const { diagnosticReason, sanitizeDownloadDiagnostic } = componentLoader({})('components/DownloadFailureDetails.tsx')
  const reason = (service, http_status, bridge_code, kind = 'http') => diagnosticReason(sanitizeDownloadDiagnostic({
    reason: kind, exceptions: [{ type: 'GamdlApiResponseError', service, http_status, bridge_code }] }))
  assert.equal(reason('wrapper', 502), 'localHttp')
  assert.equal(reason('wrapper', 502, 'authentication_required'), 'localHttp')
  assert.equal(reason('wrapper', 403), 'localHttp')
  assert.equal(reason('apple_music', 403, 'session_expired'), 'upstreamHttp')
  assert.equal(reason('itunes', 502), 'upstreamHttp')
  assert.equal(reason('wrapper', 401, 'authentication_required'), 'session')
  assert.equal(reason('wrapper', 403, 'session_expired'), 'session')
  assert.equal(reason('wrapper', 503, 'worker_busy'), 'busy')
  assert.equal(reason('wrapper', 504, 'worker_timeout'), 'timeout')
  assert.equal(reason('secret', 502), 'http')
  assert.equal(reason(undefined, undefined, undefined, 'network'), 'network')
  assert.equal(reason(undefined, undefined, undefined, 'timeout'), 'timeout')
})

test('failure history and copied live reports reject private and malformed fields on both providers', () => {
  const read = componentLoader({})
  const { sanitizeFailureContext, buildDownloadFailureReport } = read('components/DownloadFailureDetails.tsx')
  const { historyRecords } = read('components/DownloadHistory.tsx')
  for (const source of ['apple_music', 'qobuz']) {
    const row = { source, media_type:'album', started_ms:1700000000000, failed_ms:1700000000400, elapsed_ms:400,
      peak:5, initial_limit:5, final_limit:1, name:'secret', token:'secret', errors:Array(12).fill({
        type:'GamdlApiResponseError', reason:'http', stage:'transfer', attempt:3, active:4, limit:1, offset_ms:300,
        service:'wrapper', operation:'wrapper_context', http_status:502, url:'secret', message:'secret', bridge_code:'secret',
      }) }
    const safe = sanitizeFailureContext(row)
    assert.equal(safe.errors.length, 8)
    assert.equal(safe.errors[0].http_status, 502)
    assert.equal(safe.errors[0].active, 4)
    assert.equal(safe.errors[0].limit, 1)
    assert.equal(historyRecords({schema_version:1, records:Array(40).fill(row)}).length, 32)
    assert.equal(historyRecords({schema_version:2, records:[row]}).length, 0)
    const report = JSON.parse(buildDownloadFailureReport({source, failure_context:row, error:'secret'}))
    assert.equal(report.source, source)
    assert.equal(report.failure_context.peak, 5)
    assert.doesNotMatch(JSON.stringify(report), /secret/)
    for (const bad of [{peak: true}, {elapsed_ms:-1}, {initial_limit:6}, {source:'secret'}, {media_type:'secret'}, {failed_ms:Infinity}]) {
      assert.equal(sanitizeFailureContext({...row,...bad}), undefined)
    }
  }
})

test('repeat 502s in a collection report a common cause but a mixed album keeps its general message', () => {
  const read = componentLoader({})
  const { downloadFailureSummary } = read('components/DownloadFailureDetails.tsx')
  const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
  for (const lang of ['en', 'zh']) {
    const t = (key, vars = {}) => (tr[lang][key] || key).replace(/\{(\w+)\}/g, (_, key) => String(vars[key]))
    const track = (service, status) => ({code:'operation_failed', diagnostic:{stage:'transfer',reason:'http',
      exceptions:[{service, http_status:status}]}})
    const report = rows => downloadFailureSummary({error_code:'collection_incomplete', failed_tracks:rows}, t)
    const local = track('wrapper',502)
    assert.match(report([local, local]), /Wrapper/)
    assert.match(report([local, local]), /HTTP 502/)
    assert.doesNotMatch(report([local, track('apple_music',502)]), /Wrapper/)
    assert.doesNotMatch(report([local, track('wrapper',503)]), /HTTP 502/)
    assert.doesNotMatch(report([local, {code:'lossless_unavailable'}]), /Wrapper/)
  }
})

test('both languages render bounded history and copy only the summary, without paths or titles', async () => {
  for (const lang of ['en', 'zh']) {
    let copied = ''
    const read = componentLoader({}, lang, {}, { navigator: { clipboard: { writeText: async text => { copied = text } } } })
    const { HistoryEntry, default: History } = read('components/DownloadHistory.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const row = { source:'qobuz', media_type:'track', started_ms:100, failed_ms:300, elapsed_ms:200,
      peak:3,initial_limit:3,final_limit:1,title:'secret',errors:[{stage:'transfer',reason:'timeout',active:2,limit:1,offset_ms:12}] }
    const view = component => renderToStaticMarkup(React.createElement(Language, null, React.createElement(component, {value:row})))
    assert.match(view(History), lang === 'zh' ? /失败诊断记录/ : /Failure history/)
    const html = view(HistoryEntry)
    assert.match(html, /Qobuz/)
    assert.match(html, /3 → 1/)
    assert.doesNotMatch(html, /secret|dl\.history|dl\.diagnostic/)
    const { HistoryEntry: entry } = load('components/DownloadHistory.tsx', {
      require: name => {
        if (name === 'react') return {...React,useState:()=>['',()=>{}]}
        if (name === '../i18n') return {useI18n:()=>({t:key=>key})}
        if (name === '../api') return {}
        if (name === './DownloadFailureDetails') return read('components/DownloadFailureDetails.tsx')
        return require(name)
      }, navigator:{clipboard:{writeText:async value=>{copied=value}}},
    })
    await entry({value:row}).props.children[1].props.children[0].props.onClick()
    assert.equal(JSON.parse(copied).failure_context.peak, 3)
    assert.doesNotMatch(copied, /secret/)
  }
})

test('lost save response reconciles the on-disk value and cannot beat the next selection', async () => {
  const { ParallelSetting } = load('parallelSetting.ts')
  const values = [], settings = new ParallelSetting(value => values.push(value))
  settings.beginRead()(5)
  await settings.select(1, async () => false, async () => 1)
  await new Promise(setImmediate)
  assert.equal(values.at(-1), 1)
  let resolveRead
  await settings.select(3, async () => false, () => new Promise(resolve => { resolveRead = resolve }))
  await settings.select(4, async () => true)
  resolveRead(3)
  await new Promise(setImmediate)
  assert.equal(values.at(-1), 4)
  await settings.select(5, async () => false, async () => { throw Error('offline') })
  await new Promise(setImmediate)
  assert.equal(values.at(-1), 4)
})

test('Apple queue and restore observations use closed enums and bounded counters', () => {
  const { sanitizeSessionDiagnostic, sanitizeSessionLifecycle } = load('appleSessionDiagnostics.ts')
  const data = { operation: 'restore', code: 'session_busy', session_state: 'authenticated',
    session_blocker: 'invalid_counts', operations: 7, operation_count: 0, raw: 'PRIVATE' }
  const safe = sanitizeSessionDiagnostic(data)
  assert.equal(safe.operations, 7)
  assert.equal(safe.operation_count, 0)
  assert.equal(safe.session_blocker, 'invalid_counts')
  for (const bad of [null, true, -1, 1.5, 1000001, 'PRIVATE', {}]) {
    const input = { ...data, operations: bad, operation_count: bad, session_state: 'PRIVATE', session_blocker: 'PRIVATE' }
    const history = sanitizeSessionLifecycle({ schema_version: 1, events: [
      { ...input, event: 'service_health_checked', sequence: 1, timestamp_ms: 0, elapsed_ms: 0,
        failure_streak: 2, health_result: 'session_only', worker_operation: 'context' }] })
    assert.equal(history.events[0].health_result, 'session_only')
    for (const row of [sanitizeSessionDiagnostic(input), history.events[0]]) {
      for (const key of ['operations', 'operation_count', 'session_state', 'session_blocker']) assert.equal(row[key], undefined)
      assert.doesNotMatch(JSON.stringify(row), /PRIVATE/)
    }
  }
})

test('the previous-account action only reconnects, without replaying the typed password', async () => {
  const posts = []
  const view = appleInstallerComponent({ desktop: {}, api: async (url, init) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: init.body })
      if (url.endsWith('/apple/restore')) return { ok: true, json: async () => ({ authenticated: true }) }
      return { ok: false, json: async () => ({ detail: { code: 'session_already_authenticated',
        session_diagnostic: { operation: 'login', code: 'session_already_authenticated', stage: 'request',
          session_state: 'authenticated', operations: 4 } } }) }
    }
    return { ok: true, json: async () => url.endsWith('/apple/challenge') ? { pending: false } : { state: 'ready' } }
  } })
  await view.flush()
  for (const input of view.nodes().filter(n => n.type === 'input')) input.props.onChange({ target: { value: 'PRIVATE' } })
  await view.flush()
  view.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} })
  await view.flush()
  assert.equal(posts.length, 1)
  await view.button('Reconnect existing account').props.onClick()
  await view.flush()
  assert.equal(posts.length, 2)
  assert.ok(posts[1].url.endsWith('/apple/restore'))
  assert.equal(posts[1].body, undefined)
  view.unmount()
})

test('Apple certificate update requires a separate click, prevents duplicates and shows the new check in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const pending = deferredInstaller()
    const check = { schema_version: 1, timestamp_ms: 42, guest_kind: 'wsl2', ca_status: 'factory',
      desktop: { idmsa: 'ok', gsa: 'ok' }, guest: { idmsa: 'ok', gsa: 'certificate' },
      certificate_errors: { guest: { gsa: 'issuer' } }, ca_update: 'available', clock_differs: false }
    const view = appleInstallerComponent({ component: 'components/AppleLoginCheck.tsx', lang,
      api: url => url.endsWith('/login-connection-check') ? { ok: true, json: async () => check } : pending.promise })
    await view.button(lang === 'zh' ? '检查登录连接' : 'Check sign-in connection').props.onClick()
    await view.flush()
    assert.match(view.text(), lang === 'zh' ? /签发机构/ : /issuer/i)
    assert.equal(view.requests.length, 1)
    const update = view.button(lang === 'zh' ? '验证并更新运行环境证书' : 'Verify and update environment certificates')
    const first = update.props.onClick(), second = update.props.onClick()
    await view.flush()
    assert.equal(view.requests.length, 2)
    assert.match(view.requests[1].url, /\/apple\/login-certificate-update$/)
    assert.equal(view.requests[1].method, 'POST')
    pending.resolve({ ok: true, json: async () => ({ ...check, guest: check.desktop, ca_status: 'current', ca_update: 'updated' }) })
    await Promise.all([first, second]); await view.flush()
    assert.match(view.text(), lang === 'zh' ? /已更新/ : /updated/i)
    assert.doesNotMatch(view.text(), /apple\.check\.|issuer|签发机构/)
    assert.equal(view.requests.length, 2)
    view.unmount()
  }
})

test('Apple certificate errors give targeted advice without offering unsafe updates or leaking raw values', async () => {
  for (const [reason, advice] of [['hostname', /域名/], ['expired', /过期/], ['not_yet_valid', /尚未生效/],
    ['revoked', /吊销/], ['self_signed', /自签名/], ['unknown-secret', /证书校验失败/]]) {
    const check = { schema_version: 1, timestamp_ms: 42, guest_kind: 'lima', ca_status: 'unknown',
      desktop: { idmsa: 'ok', gsa: 'ok' }, guest: { idmsa: 'ok', gsa: 'certificate' },
      certificate_errors: { guest: { gsa: reason } }, ca_update: 'available', clock_differs: true }
    const view = appleInstallerComponent({ component: 'components/AppleLoginCheck.tsx', lang: 'zh',
      api: () => ({ ok: true, json: async () => check }) })
    await view.button('检查登录连接').props.onClick(); await view.flush()
    assert.match(view.text(), advice)
    assert.match(view.text(), /自动校时/)
    assert.doesNotMatch(view.text(), /secret|验证并更新|apple\.check\./)
    view.unmount()
  }
})

test('Apple certificate recovery explains rejected candidates, missing roots, busy and changed results without retrying credentials', async () => {
  for (const [outcome, expected] of [['not_trusted', /未替换/], ['unreachable', /网络/], ['busy', /操作结束/],
    ['blocked', /未更新/], ['failed', /未能确认/], ['changed', /复检仍有异常/]]) {
    const check = { schema_version: 1, timestamp_ms: 42, guest_kind: 'wsl2', ca_status: 'missing',
      desktop: { idmsa: 'ok', gsa: 'ok' }, guest: { idmsa: 'unavailable', gsa: 'unavailable' },
      ca_update: 'available', clock_differs: false }
    const view = appleInstallerComponent({ component: 'components/AppleLoginCheck.tsx', lang: 'zh',
      api: url => url.endsWith('/login-connection-check') ? { ok: true, json: async () => check } :
        outcome === 'busy' ? { ok: false, status: 409 } : { ok: true, json: async () => ({ ...check,
          ca_status: 'current', ca_update: outcome === 'changed' ? 'updated' : outcome }) } })
    await view.button('检查登录连接').props.onClick(); await view.flush()
    assert.match(view.text(), /缺少证书包/)
    await view.button('验证并更新运行环境证书').props.onClick(); await view.flush()
    assert.match(view.text(), expected)
    assert.doesNotMatch(view.text(), /apple\.check\.|请重新登录/)
    assert.equal(view.requests.length, 2)
    view.unmount()
  }
})

test('catalog scope changes on replacement, region change and sign-out but not harmless polls (#168)', () => {
  const { catalogScope } = load('providers.tsx')
  const account = { authenticated: true, storefront: 'cn', catalog_revision: 'first', account_label: 'private@example.com' }
  const scope = catalogScope('apple_music', account)
  assert.ok(!scope.includes('private@'))
  for (const extra of [{ authenticated: false }, { storefront: 'kr' }, { catalog_revision: 'second' }]) {
    assert.notEqual(catalogScope('apple_music', { ...account, ...extra }), scope)
  }
  assert.equal(catalogScope('apple_music', { ...account, restore_state: 'complete' }), scope)
  assert.notEqual(catalogScope('qobuz', account), scope)
  assert.notEqual(catalogScope('qobuz', account), catalogScope('qobuz', { ...account, catalog_revision: 'next' }))
})

test('search actually remounts the affected catalog, not the other platform (#168)', () => {
  const accounts = { qobuz: { authenticated: true, catalog_revision: 'q' },
    apple_music: { authenticated: true, storefront: 'cn', catalog_revision: 'a' } }
  const providers = { ...load('providers.tsx'), useAccounts: () => ({ providers: accounts }) }
  const Search = load('pages/SearchTab.tsx', { require: name => {
    if (name === 'react') return { ...React, useState: initial => [initial, () => {}], useEffect() {} }
    if (name === '../providers') return providers
    if (name === '../i18n') return { useI18n: () => ({ t: key => key }) }
    if (name.startsWith('../')) return () => null
    return require(name)
  } }).default
  function keys() {
    const nodes = React.Children.toArray(Search({ busyIds: new Set(), onQueued() {} }).props.children)
    return Object.fromEntries(nodes.filter(n => n.props.children?.props?.source)
      .map(n => [n.props.children.props.source, n.key]))
  }
  const first = keys()
  assert.ok(first.qobuz && first.apple_music)
  assert.deepEqual(keys(), first)
  accounts.apple_music.storefront = 'kr'
  const korean = keys()
  assert.notEqual(korean.apple_music, first.apple_music)
  assert.equal(korean.qobuz, first.qobuz)
  accounts.apple_music.catalog_revision = 'another'
  assert.notEqual(keys().apple_music, korean.apple_music)
  accounts.qobuz.catalog_revision = 'another'
  assert.notEqual(keys().qobuz, first.qobuz)
})

test('unavailable tracks use original positions, escaped titles and localized completion counts', () => {
  for (const lang of ['zh', 'en']) {
    const read = componentLoader({}, lang)
    const { SkippedTracks, preparationText } = read('pages/DownloadsTab.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const render = item => renderToStaticMarkup(React.createElement(Language, null, React.createElement(SkippedTracks, { item })))
    const skipped_tracks = [{ position: 51, title: '<Song>' }, { position: 54, title: '' }]
    const html = render({ status: 'completed', completed_track_count: 85, skipped_tracks })
    assert.match(html, lang === 'zh' ? /已下载 85 首，跳过 2 首/ : /Downloaded: 85 · Skipped: 2/)
    assert.match(html, /51.*&lt;Song&gt;.*54/)
    assert.match(html, lang === 'zh' ? /暂不可播放/ : /Currently unavailable/)
    assert.equal(render({ status: 'completed', skipped_tracks: [] }), '')
    assert.doesNotMatch(render({ status: 'failed', skipped_tracks }), /已下载|Downloaded:/)
    const { __translations: tr } = load('i18n.tsx', {}, '\nexport const __translations = translations;')
    const t = (key, args) => (tr[lang][key] || key).replace(/\{(\w+)\}/g, (_, name) => args[name])
    for (const source of ['qobuz', 'apple_music']) {
      assert.match(preparationText({ source, error_code: 'collection_unavailable' }, t),
        lang === 'zh' ? /没有可下载的歌曲/ : /None of the tracks/)
    }
    const message = preparationText({ source: 'qobuz', error_code: 'collection_incomplete', expected_track_count: 85,
      completed_track_count: 83, error: 'Collection incomplete: private' }, t)
    assert.match(message, lang === 'zh' ? /85 首中已完成 83 首/ : /83 of 85/)
    assert.doesNotMatch(message, /private|occurrences/)
  }
})

test('public update prompts show plain-text notes, restart consent and all three choices in both languages', () => {
  for (const lang of ['zh', 'en']) {
    const read = componentLoader({}, lang)
    const { UpdatePrompt, UpdateSettings } = read('components/AppUpdates.tsx')
    const Language = read('i18n.tsx').LanguageProvider
    const render = state => renderToStaticMarkup(React.createElement(Language, null,
      React.createElement(UpdatePrompt, { state, act() {} })))
    const html = render({ phase: 'available', version: '1.8.7', notes: 'new <script>text</script>' })
    assert.match(html, /1\.8\.7/)
    assert.match(html, /&lt;script&gt;/)
    assert.doesNotMatch(html, /<script>|updates\./)
    assert.equal((html.match(/<button/g) || []).length, 3)
    for (const word of lang === 'zh' ? ['立即更新', '稍后提醒', '跳过此版本', '自动重启'] : ['Update now', 'Remind me later', 'Skip this version', 'restart']) assert.ok(html.includes(word))
    for (const error of ['invalid', 'storage', 'network', 'unpublished', 'install', 'rollback']) {
      const failure = render({ phase: 'error', error })
      assert.doesNotMatch(failure, /updates\.|Update now|立即更新/)
      assert.match(failure, lang === 'zh' ? /重新检查/ : /Check again/)
    }
    const inactive = renderToStaticMarkup(React.createElement(Language, null, React.createElement(UpdateSettings)))
    assert.doesNotMatch(inactive, /role="switch"/)
    assert.match(inactive, lang === 'zh' ? /查看发布页/ : /View releases/)
  }
})
