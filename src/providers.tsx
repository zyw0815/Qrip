import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { apiFetch } from './api'
import { pollStatus } from './backendStatus'

export type MusicSource = 'qobuz' | 'apple_music'
export const sourceName = (source: MusicSource) => source === 'apple_music' ? 'Apple Music' : 'Qobuz'
export const downloadKey = (source: MusicSource, type: string, id: string) =>
  source === 'apple_music' ? `apple_music:${type}:${id}` : id
export function catalogScope(source: MusicSource, account: ProviderStatus): string {
  return JSON.stringify([source, account.authenticated, account.storefront || '', account.catalog_revision || ''])
}
export interface ProviderStatus {
  catalog_revision?: string
  saved_session?: boolean
  restore_state?: 'not_started' | 'restoring' | 'retry_wait' | 'complete' | 'failed' | 'not_needed'
  login_diagnostic?: unknown
  authenticated: boolean; account_label?: string; logout_pending?: boolean; fresh_login?: boolean; session_recovery_required?: boolean; storefront?: string; mode?: string }
export interface AppleRestoreStatus {
  state: 'not_started' | 'restoring' | 'complete' | 'failed' | 'not_needed'
  saved_session: boolean
  retry_pending?: boolean
  code?: string
}
export type StartupPhase = 'connecting' | 'restoring' | 'ready' | 'error'
export type StartupError = 'backend_timeout' | 'restore_timeout'
export interface AccountStatus {
  providers: Record<MusicSource, ProviderStatus>
  appleRestore: AppleRestoreStatus
}
export interface AccountStartup extends AccountStatus {
  reachable: boolean
  missedChecks: number
  phase: StartupPhase
  error: StartupError | null
  settled: boolean
  connectionSince: number | null
  restoreSince: number | null
  restoreSlow: boolean
}
export const BACKEND_START_TIMEOUT = 60_000
export const APPLE_RESTORE_NOTICE = 180_000
const empty = { qobuz: { authenticated: false }, apple_music: { authenticated: false } }
const noRestore: AppleRestoreStatus = { state: 'not_needed', saved_session: false }
const restoreStates = new Set(['not_started', 'restoring', 'complete', 'failed', 'not_needed'])
export function appleRestorePending(restore: AppleRestoreStatus): boolean {
  return restore.saved_session && (restore.state === 'not_started' || restore.state === 'restoring')
}
export function createAccountStartup(now: number): AccountStartup {
  return { providers: empty, appleRestore: noRestore, reachable: false, missedChecks: 0, phase: 'connecting', error: null,
    settled: false, connectionSince: now, restoreSince: null, restoreSlow: false }
}
export function parseAccountStatus(value: unknown): AccountStatus {
  const raw = value as { authenticated?: unknown; providers?: Partial<Record<MusicSource, ProviderStatus>>; apple_restore?: AppleRestoreStatus } | null
  if (!raw || typeof raw !== 'object') throw new Error('Invalid local account status')
  let providers: Record<MusicSource, ProviderStatus>
  if (raw.providers) {
    if (typeof raw.providers.qobuz?.authenticated !== 'boolean' || typeof raw.providers.apple_music?.authenticated !== 'boolean') throw new Error('Invalid provider status')
    if (raw.providers.apple_music.session_recovery_required !== undefined && typeof raw.providers.apple_music.session_recovery_required !== 'boolean') throw new Error('Invalid Apple recovery state')
    if (raw.providers.apple_music.logout_pending !== undefined && typeof raw.providers.apple_music.logout_pending !== 'boolean') throw new Error('Invalid Apple sign-out state')
    if (raw.providers.apple_music.fresh_login !== undefined && typeof raw.providers.apple_music.fresh_login !== 'boolean') throw new Error('Invalid Apple sign-in state')
    const qobuz = raw.providers.qobuz
    if ((qobuz.saved_session !== undefined && typeof qobuz.saved_session !== 'boolean')
      || (qobuz.session_recovery_required !== undefined && typeof qobuz.session_recovery_required !== 'boolean')
      || (qobuz.restore_state !== undefined && !restoreStates.has(qobuz.restore_state) && qobuz.restore_state !== 'retry_wait')) {
      throw new Error('Invalid Qobuz recovery state')
    }
    providers = { qobuz: raw.providers.qobuz, apple_music: raw.providers.apple_music }
  } else {
    if (typeof raw.authenticated !== 'boolean') throw new Error('Invalid local account status')
    providers = { qobuz: { authenticated: raw.authenticated }, apple_music: empty.apple_music }
  }
  const restore = raw.apple_restore || noRestore
  if (!restoreStates.has(restore.state) || typeof restore.saved_session !== 'boolean' ||
    (restore.retry_pending !== undefined && typeof restore.retry_pending !== 'boolean')) throw new Error('Invalid restoration status')
  return { providers, appleRestore: restore }
}
export async function readAccountStatus(signal: AbortSignal, request = apiFetch): Promise<AccountStatus> {
  return pollStatus('auth', signal, parseAccountStatus, request)
}
type StartupAction = { type: 'status'; status: AccountStatus; now: number } | { type: 'unavailable' | 'download_ok' | 'tick' | 'retry'; now: number }
export function reduceAccountStartup(previous: AccountStartup, action: StartupAction): AccountStartup {
  let next = previous
  if (action.type === 'status') {
    const mainAvailable = action.status.providers.qobuz.authenticated || action.status.providers.qobuz.session_recovery_required === true || action.status.providers.apple_music.authenticated || action.status.providers.apple_music.session_recovery_required === true
    // Once the form is visible, a scheduled Apple retry must not unmount it.
    const restoring = !previous.settled && !mainAvailable && appleRestorePending(action.status.appleRestore)
    next = { ...previous, ...action.status, reachable: true, missedChecks: 0, settled: !restoring, error: null,
      connectionSince: null, restoreSince: restoring ? previous.restoreSince ?? action.now : null }
  } else if (action.type === 'download_ok') {
    // A validated download response proves liveness, never authentication (#153).
    if (!previous.missedChecks || accountStartupView(previous) !== 'main') return previous
    return { ...previous, missedChecks: 0, reachable: true, connectionSince: null }
  } else if (action.type === 'unavailable') {
    if (accountStartupView(previous) === 'main') {
      const missedChecks = Math.min(previous.missedChecks + 1, 3)
      return { ...previous, missedChecks, reachable: missedChecks < 3 }
    }
    next = { ...previous, reachable: false, connectionSince: previous.connectionSince ?? action.now }
  } else if (action.type === 'retry') {
    // Retrying this screen only reconnects/polls. It never sends an Apple
    // login/restore request or resets a previously usable account (#104).
    next = { ...previous, error: null, restoreSlow: false, connectionSince: action.now,
      restoreSince: appleRestorePending(previous.appleRestore) ? action.now : previous.restoreSince }
  }
  if (next.settled) return { ...next, phase: 'ready', error: null, restoreSlow: false }
  if (!next.reachable) {
    const expired = action.now - (next.connectionSince ?? action.now) >= BACKEND_START_TIMEOUT
    return { ...next, phase: expired ? 'error' : 'connecting', error: expired ? 'backend_timeout' : null }
  }
  if (appleRestorePending(next.appleRestore)) {
    // Three minutes is a non-blocking notice, not a VM/session deadline (#145).
    const restoreSlow = action.now - (next.restoreSince ?? action.now) >= APPLE_RESTORE_NOTICE
    return { ...next, phase: 'restoring', error: null, restoreSlow }
  }
  return { ...next, phase: 'ready', settled: true, error: null }
}
export function accountStartupView(state: AccountStartup): 'main' | 'login' | 'startup' | 'error' {
  if (state.providers.qobuz.authenticated || state.providers.qobuz.session_recovery_required === true || state.providers.apple_music.authenticated || state.providers.apple_music.session_recovery_required === true) return 'main'
  if (state.phase === 'error') return 'error'
  return state.phase === 'ready' ? 'login' : 'startup'
}
export function accountStartupDeadline(state: AccountStartup): number | null {
  if (state.settled) return null
  if (state.phase === 'connecting' && state.connectionSince !== null) return state.connectionSince + BACKEND_START_TIMEOUT
  if (state.phase === 'restoring' && !state.restoreSlow && state.restoreSince !== null) return state.restoreSince + APPLE_RESTORE_NOTICE
  return null
}
interface AuthState {
  providers: Record<MusicSource, ProviderStatus>
  loading: boolean
  reachable: boolean
  startupPhase: StartupPhase
  startupError: StartupError | null
  restoreSlow: boolean
  appleRestore: AppleRestoreStatus
  downloadResponded: () => void
  refresh: () => Promise<void>
  retryStartup: () => Promise<void>
}
const AuthContext = createContext<AuthState>({ providers: empty, loading: true, reachable: false,
  startupPhase: 'connecting', startupError: null, restoreSlow: false, appleRestore: noRestore, downloadResponded: () => {}, refresh: async () => {}, retryStartup: async () => {} })
export function AccountsProvider({ children }: { children: ReactNode }) {
  const [snapshot, setSnapshot] = useState(() => createAccountStartup(Date.now()))
  const mounted = useRef(true)
  const currentRequest = useRef<AbortController | null>(null)
  const inFlight = useRef<Promise<void> | null>(null)
  const downloadResponded = useCallback(() => {
    setSnapshot(previous => reduceAccountStartup(previous, { type: 'download_ok', now: Date.now() }))
  }, [])
  const refresh = useCallback((background = false): Promise<void> => {
    // A status read started before login/logout is not a post-action refresh.
    if (background && inFlight.current) return inFlight.current
    currentRequest.current?.abort()
    const controller = new AbortController()
    currentRequest.current = controller
    const current = () => mounted.current && currentRequest.current === controller && !controller.signal.aborted
    const pending = (async () => {
      try {
        const status = await readAccountStatus(controller.signal)
        if (current()) setSnapshot((previous) => reduceAccountStartup(previous, { type: 'status', status, now: Date.now() }))
      } catch {
        if (current()) setSnapshot((previous) => reduceAccountStartup(previous, { type: 'unavailable', now: Date.now() }))
      } finally {
        if (currentRequest.current === controller) { currentRequest.current = null; inFlight.current = null }
      }
    })()
    inFlight.current = pending
    return pending
  }, [])
  const retryStartup = useCallback(async () => {
    setSnapshot((previous) => reduceAccountStartup(previous, { type: 'retry', now: Date.now() }))
    await refresh()
  }, [refresh])
  useEffect(() => {
    mounted.current = true
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      await refresh(true)
      if (!stopped) timer = setTimeout(poll, 2500)
    }
    void poll()
    return () => {
      stopped = true; mounted.current = false; clearTimeout(timer)
      currentRequest.current?.abort(); currentRequest.current = null; inFlight.current = null
    }
  }, [refresh])
  const deadline = accountStartupDeadline(snapshot)
  useEffect(() => {
    if (deadline === null) return
    const timer = setTimeout(() => setSnapshot((previous) => reduceAccountStartup(previous, { type: 'tick', now: Date.now() })), Math.max(0, deadline - Date.now()))
    return () => clearTimeout(timer)
  }, [deadline])
  return <AuthContext.Provider value={{ providers: snapshot.providers, reachable: snapshot.reachable,
    loading: snapshot.phase === 'connecting' || snapshot.phase === 'restoring', startupPhase: snapshot.phase,
    startupError: snapshot.error, restoreSlow: snapshot.restoreSlow, appleRestore: snapshot.appleRestore, downloadResponded, refresh, retryStartup }}>{children}</AuthContext.Provider>
}
export const useAccounts = () => useContext(AuthContext)
