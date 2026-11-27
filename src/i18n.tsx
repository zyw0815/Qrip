import { createContext, useContext, useState, type ReactNode } from 'react'

export type Lang = 'en' | 'zh'

const translations: Record<Lang, Record<string, string>> = {
  en: {
    // App / shell
    'app.starting': 'Starting up…',

    // Tabs
    'tab.search': 'Search',
    'tab.downloads': 'Downloads',
    'tab.downloadActivity': 'Downloads ({active} active, {queued} queued)',
    'tab.settings': 'Settings',

    // Login
    'login.subtitle': 'Sign in to start downloading',
    'login.popup': 'Sign in with Qobuz',
    'login.opening': 'Opening...',
    'login.popupHintElectron': 'Opens the Qobuz sign-in window — any login method works',
    'login.popupHintBrowser': 'Popup login is only available in the desktop app. Use Token login below.',
    'login.or': 'or',
    'login.tokenLink': 'Sign in with Token ▾',
    'login.tokenPlaceholder': 'Paste your Qobuz auth token...',
    'login.authenticating': 'Authenticating...',
    'login.tokenBtn': 'Authenticate with Token',
    'login.errClosed': 'OAuth window closed without completing login',
    'login.errFlow': 'OAuth flow failed',
    'login.errNetwork': 'Could not open the Qobuz login page — check your network or VPN',
    'login.errBackend': 'Could not reach the Qrip backend — it may still be starting up, or antivirus may have blocked it',
    'login.errConn': 'Connection failed. Check your network or proxy — Qobuz must be reachable from your region.',
    'login.errInvalid': 'Invalid token',
    'login.errFailed': 'Login failed',

    // Search
    'search.urlTab': 'Link',
    'search.searchTab': 'Search',
    'search.pasteLabel': 'Paste a Qobuz link',
    'search.searchLabel': 'Search Qobuz',
    'search.searchPlaceholder': 'Artist, album, or track name...',
    'search.supported': 'Supported Links',
    'search.trackLink': 'Track',
    'search.albumLink': 'Album',
    'search.playlistLink': 'Playlist',
    'search.filterAll': 'All',
    'search.filterAlbums': 'Albums',
    'search.filterTracks': 'Tracks',
    'search.filterPlaylists': 'Playlists',
    'search.working': 'Working...',
    'search.resolve': 'Open link',
    'search.searchBtn': 'Search',
    'search.loadMore': 'Load more ({n} left) ▾',
    'search.loadingMore': 'Loading...',
    'search.errResolve': 'Failed to resolve URL',
    'search.errSearch': 'Search failed',
    'search.errConn': 'Backend connection failed',
    'search.errAdd': 'Failed to add to download queue',
    'search.errTracks': 'Failed to load tracks',
    'search.metaTracks': '{n} tracks',

    // Downloads
    'dl.empty': 'No downloads yet',
    'dl.emptyHint': 'Search for music or paste a URL to get started',
    'dl.downloading': 'Downloading — {n} active',
    'dl.verifying': 'Verifying files…',
    'dl.retrying': 'Retrying at the original quality…',
    'dl.retryingCd': 'Retrying with CD quality…',
    'dl.cdFallback': '{track} · Downloaded in CD quality (FLAC 16-bit / 44.1 kHz)',
    'dl.queued': 'Queued',
    'dl.failed': 'Failed',
    'dl.errorDetails': 'Show error details',
    'dl.completed': 'Completed',
    'dl.retry': '↻ Retry',
    'dl.retryError': 'Could not retry this download.',
    'dl.alreadyQueued': 'This download is already in progress or queued.',
    'dl.clearCompleted': '✕ Clear',
    'dl.deleteFilesToo': 'Delete files too',
    'dl.pausedLabel': '⏸ Paused',
    'dl.pause': '⏸ Pause',
    'dl.resume': '▶ Resume',
    'dl.delete': '✕ Delete',
    'dl.deleteFailedHint': 'Remove this failed task and its incomplete files',
    'dl.deleteFailedError': 'Could not remove the failed download. Close any app using its files and try again.',

    // Settings
    'set.general': 'General',
    'set.appearance': 'Appearance',
    'set.themeSystem': 'System',
    'set.themeLight': 'Light',
    'set.themeDark': 'Dark',
    'set.language': 'Language',
    'set.download': 'Download',
    'set.baseFolder': 'Base download folder',
    'set.quality': 'Audio quality',
    'set.folderStruct': 'Folder structure',
    'set.pickFolder': 'Choose folder',
    'set.fileNameTemplate': 'File name template',
    'set.customOpen': '+ Custom ▸',
    'set.customClose': '✕ Close',
    'set.tokens': 'TOKENS',
    'set.separators': 'SEPARATORS',
    'set.deleteLast': '⌫ Delete Last',
    'set.saveTemplate': '✓ Save Template',
    'set.templateEmpty': 'Template must contain at least one token',
    'set.preview': 'Preview:',
    'set.artwork': 'Artwork',
    'set.embedCover': 'Embed cover in audio files',
    'set.embedCoverHint': 'Write cover art into FLAC metadata',
    'set.embedSize': 'Embedded cover size',
    'set.saveCover': 'Save cover.jpg separately',
    'set.saveCoverHint': 'Save highest-quality cover next to audio files',
    'set.savedWidth': 'Saved cover max width',
    'set.account': 'Account',
    'set.connected': 'Qobuz — Connected',
    'set.signedIn': 'Signed in · Ready to download',
    'set.signOut': 'Sign Out',
    'set.about': 'About',
    'set.version': 'Version',
    'set.checkUpdates': 'Check for updates',
    'set.check': 'Check ▸',
    'set.author': 'Author',

    // Search result card
    'card.download': 'Download',
    'card.adding': 'Adding…',
    'card.added': 'Added',
    'card.view': 'View tracks',
    'card.hide': 'Hide tracks',
    'card.tracksLoading': 'Loading tracks…',
    'card.tracksEmpty': 'No tracks to show',
    'card.tracksRetry': 'Try again',
    'card.album': 'Album',
    'card.playlist': 'Playlist',
    'card.track': 'Track',
  },
  zh: {
    // App / shell
    'app.starting': '启动中…',

    // Tabs
    'tab.search': '搜索',
    'tab.downloads': '下载',
    'tab.downloadActivity': '下载（{active} 项进行中，{queued} 项等待中）',
    'tab.settings': '设置',

    // Login
    'login.subtitle': '登录以开始下载',
    'login.popup': '登录 Qobuz',
    'login.opening': '打开中...',
    'login.popupHintElectron': '弹出 Qobuz 登录窗口 — 任意登录方式均可',
    'login.popupHintBrowser': '弹窗登录仅在桌面应用中可用，请使用下方 Token 登录。',
    'login.or': '或',
    'login.tokenLink': '使用 Token 登录 ▾',
    'login.tokenPlaceholder': '粘贴你的 Qobuz auth token...',
    'login.authenticating': '认证中...',
    'login.tokenBtn': 'Token 认证',
    'login.errClosed': 'OAuth 窗口关闭，未完成登录',
    'login.errFlow': 'OAuth 流程失败',
    'login.errNetwork': '无法打开 Qobuz 登录页 — 请检查网络或代理（你的网络需要能访问 Qobuz）',
    'login.errBackend': '无法连接 Qrip 后端 — 可能仍在启动中，或被杀毒软件拦截',
    'login.errConn': '连接失败。请检查网络或代理 — 你的网络必须能访问 Qobuz。',
    'login.errInvalid': 'Token 无效',
    'login.errFailed': '登录失败',

    // Search
    'search.urlTab': '链接',
    'search.searchTab': '搜索',
    'search.pasteLabel': '粘贴 Qobuz 链接',
    'search.searchLabel': '搜索 Qobuz',
    'search.searchPlaceholder': '艺人、专辑或曲目名称...',
    'search.supported': '支持的链接',
    'search.trackLink': '单曲',
    'search.albumLink': '专辑',
    'search.playlistLink': '歌单',
    'search.filterAll': '全部',
    'search.filterAlbums': '专辑',
    'search.filterTracks': '单曲',
    'search.filterPlaylists': '歌单',
    'search.working': '处理中...',
    'search.resolve': '打开链接',
    'search.searchBtn': '搜索',
    'search.loadMore': '加载更多（还剩 {n}）▾',
    'search.loadingMore': '加载中...',
    'search.errResolve': 'URL 解析失败',
    'search.errSearch': '搜索失败',
    'search.errConn': '后端连接失败',
    'search.errAdd': '加入下载队列失败',
    'search.errTracks': '加载曲目失败',
    'search.metaTracks': '{n} 首',

    // Downloads
    'dl.empty': '还没有下载任务',
    'dl.emptyHint': '搜索音乐或粘贴链接开始下载',
    'dl.downloading': '下载中 — {n} 项',
    'dl.verifying': '正在验证文件…',
    'dl.retrying': '正在以原音质重试…',
    'dl.retryingCd': '正在以 CD 音质补下载…',
    'dl.cdFallback': '{track} · 已用 CD 音质下载（FLAC 16-bit / 44.1 kHz）',
    'dl.queued': '等待中',
    'dl.failed': '失败',
    'dl.errorDetails': '查看错误详情',
    'dl.completed': '已完成',
    'dl.retry': '↻ 重试',
    'dl.retryError': '无法重试这个下载任务。',
    'dl.alreadyQueued': '此任务已在下载或排队。',
    'dl.clearCompleted': '✕ 清空',
    'dl.deleteFilesToo': '同时删除文件',
    'dl.pausedLabel': '⏸ 已暂停',
    'dl.pause': '⏸ 暂停',
    'dl.resume': '▶ 继续',
    'dl.delete': '✕ 删除',
    'dl.deleteFailedHint': '移除失败任务并删除其不完整文件',
    'dl.deleteFailedError': '无法删除失败任务。请关闭占用文件的应用后重试。',

    // Settings
    'set.general': '通用',
    'set.appearance': '外观',
    'set.themeSystem': '跟随系统',
    'set.themeLight': '浅色',
    'set.themeDark': '深色',
    'set.language': '语言',
    'set.download': '下载',
    'set.baseFolder': '基础下载文件夹',
    'set.quality': '音质',
    'set.folderStruct': '文件夹结构',
    'set.pickFolder': '选择文件夹',
    'set.fileNameTemplate': '文件名模板',
    'set.customOpen': '+ 自定义 ▸',
    'set.customClose': '✕ 关闭',
    'set.tokens': '占位符',
    'set.separators': '分隔符',
    'set.deleteLast': '⌫ 删除末位',
    'set.saveTemplate': '✓ 保存模板',
    'set.templateEmpty': '模板必须包含至少一个占位符',
    'set.preview': '预览：',
    'set.artwork': '封面',
    'set.embedCover': '在音频文件中内嵌封面',
    'set.embedCoverHint': '将封面写入 FLAC 元数据',
    'set.embedSize': '内嵌封面尺寸',
    'set.saveCover': '单独保存 cover.jpg',
    'set.saveCoverHint': '在音频旁保存最高质量封面',
    'set.savedWidth': '保存的封面最大宽度',
    'set.account': '账号',
    'set.connected': 'Qobuz — 已连接',
    'set.signedIn': '已登录 · 可下载',
    'set.signOut': '退出登录',
    'set.about': '关于',
    'set.version': '版本',
    'set.checkUpdates': '检查更新',
    'set.check': '检查 ▸',
    'set.author': '作者',

    // Search result card
    'card.download': '下载',
    'card.adding': '正在加入…',
    'card.added': '已加入',
    'card.view': '查看曲目',
    'card.hide': '收起曲目',
    'card.tracksLoading': '正在加载曲目…',
    'card.tracksEmpty': '没有可显示的曲目',
    'card.tracksRetry': '重试',
    'card.album': '专辑',
    'card.playlist': '歌单',
    'card.track': '单曲',
  },
}

interface I18nValue {
  lang: Lang
  setLang: (l: Lang) => void
  t: (key: string, vars?: Record<string, string | number>) => string
}

const I18nContext = createContext<I18nValue>({
  lang: 'en',
  setLang: () => {},
  t: (k) => k,
})

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(() => {
    try {
      return localStorage.getItem('qrip-lang') === 'zh' ? 'zh' : 'en'
    } catch {
      return 'en'
    }
  })

  const setLang = (l: Lang) => {
    setLangState(l)
    try {
      localStorage.setItem('qrip-lang', l)
    } catch {
      // localStorage unavailable — language just won't persist
    }
  }

  const t = (key: string, vars?: Record<string, string | number>) => {
    let s = translations[lang][key] ?? translations.en[key] ?? key
    if (vars) {
      for (const [k, v] of Object.entries(vars)) s = s.replace(`{${k}}`, String(v))
    }
    return s
  }

  return <I18nContext.Provider value={{ lang, setLang, t }}>{children}</I18nContext.Provider>
}

export function useI18n() {
  return useContext(I18nContext)
}
