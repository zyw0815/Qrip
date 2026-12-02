import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { API_BASE, apiFetch } from './api'

export type MusicSource = 'qobuz' | 'apple_music'
export const sourceName = (source: MusicSource) => source === 'apple_music' ? 'Apple Music' : 'Qobuz'
export const downloadKey = (source: MusicSource, type: string, id: string) =>
  source === 'apple_music' ? `apple_music:${type}:${id}` : id
export interface ProviderStatus { authenticated: boolean; storefront?: string; mode?: string }
interface AuthState {
  providers: Record<MusicSource, ProviderStatus>
  loading: boolean
  reachable: boolean
  refresh: () => Promise<void>
}
const empty = { qobuz: { authenticated: false }, apple_music: { authenticated: false } }
const AuthContext = createContext<AuthState>({ providers: empty, loading: true, reachable: false, refresh: async () => {} })
export function AccountsProvider({ children }: { children: ReactNode }) {
  const [providers, setProviders] = useState(empty)
  const [loading, setLoading] = useState(true)
  const [reachable, setReachable] = useState(false)
  const refresh = useCallback(async () => {
    try {
      const response = await apiFetch(`${API_BASE}/auth/status`, { signal: AbortSignal.timeout(8000) })
      if (!response.ok) throw new Error()
      const value = await response.json()
      setProviders(value.providers || { ...empty, qobuz: { authenticated: !!value.authenticated } })
      setReachable(true)
    } catch { setReachable(false) }
    finally { setLoading(false) }
  }, [])
  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      await refresh()
      if (!stopped) timer = setTimeout(poll, 2500)
    }
    void poll()
    return () => { stopped = true; clearTimeout(timer) }
  }, [refresh])
  return <AuthContext.Provider value={{ providers, loading, reachable, refresh }}>{children}</AuthContext.Provider>
}
export const useAccounts = () => useContext(AuthContext)
