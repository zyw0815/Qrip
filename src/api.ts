// The desktop owns the loopback token. It never appears in URLs or storage (#101).
const env = (import.meta as ImportMeta & { env?: Record<string, string> }).env
export let API_BASE = env?.VITE_API_BASE || 'http://127.0.0.1:8000'
let connection: Promise<{ url: string; token?: string }> | undefined

async function getConnection() {
  const desktop = window.electronAPI as typeof window.electronAPI & {
    getBackendConnection?: () => Promise<{ url: string; token?: string }>
  }
  if (!connection) {
    connection = (desktop?.getBackendConnection?.() || Promise.resolve({ url: API_BASE }))
      .then((value) => {
        const url = new URL(value.url)
        if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
          throw new Error('Invalid local backend address')
        }
        API_BASE = value.url.replace(/\/$/, '')
        return { ...value, url: API_BASE }
      }).catch((error) => { connection = undefined; throw error })
  }
  return connection
}

export async function apiFetch(input: string, init?: RequestInit, onDispatch?: () => void): Promise<Response> {
  const oldBase = API_BASE
  const current = await getConnection()
  const target = input.startsWith(oldBase) ? `${current.url}${input.slice(oldBase.length)}` : input
  const url = new URL(target, `${current.url}/`)
  if (url.origin !== new URL(current.url).origin) throw new Error('Not a local API request')
  const headers = new Headers(init?.headers)
  if (current.token) headers.set('Authorization', `Bearer ${current.token}`)
  init?.signal?.throwIfAborted()
  onDispatch?.()
  return fetch(url, { cache: 'no-store', ...init, headers, redirect: 'error' })
}

export function errorMessage(data: unknown, t: (key: string) => string, fallback: string): string {
  const detail = (data as { detail?: unknown })?.detail
  const code = typeof detail === 'object' && detail !== null
    ? (detail as { code?: string }).code : (data as { code?: string })?.code
  if (typeof code === 'string') {
    for (const prefix of ['api.error', 'apple.error']) {
      const key = `${prefix}.${code}`
      const translated = t(key)
      if (translated !== key) return translated
    }
    return t(fallback)
  }
  // Qobuz errors can be upstream text; Apple errors use localized stable codes.
  return typeof detail === 'string' ? detail : t(fallback)
}
