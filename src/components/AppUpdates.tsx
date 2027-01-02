import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowDownToLine, RefreshCw, TriangleAlert } from 'lucide-react'
import Toggle from './Toggle'
import { useI18n } from '../i18n'
import type { UpdateAction, UpdateSnapshot } from '../types/electron'

type Controls = { state: UpdateSnapshot; act: (action: UpdateAction) => void }
const disabled: UpdateSnapshot = { phase: 'disabled', automatic: false }
const Updates = createContext<Controls>({ state: disabled, act: () => {} })
const releasePage = () => window.electronAPI?.openExternal('https://github.com/zyw0815/Qrip/releases/latest')

export function UpdateProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<UpdateSnapshot>(disabled)
  const { t } = useI18n()
  useEffect(() => {
    const api = window.electronAPI
    if (!api?.updateAction || !api.onUpdate) return
    let active = true
    const unsubscribe = api.onUpdate(value => { if (active) setState(value) })
    void api.updateAction('ready').then(value => { if (active) setState(value) }).catch(() => {})
    return () => { active = false; unsubscribe() }
  }, [])
  const act = (action: UpdateAction) => {
    void window.electronAPI?.updateAction?.(action).catch(() =>
      setState(current => ({ automatic: current.automatic, phase: 'error', error: 'install' })))
  }
  const pending = ['downloading', 'waiting', 'preparing', 'installing'].includes(state.phase)
  return <Updates.Provider value={{ state, act }}>
    {children}
    {(state.phase === 'available' || state.phase === 'error') && <UpdatePrompt state={state} act={act} />}
    {pending && <aside className="glass-panel fixed bottom-5 right-5 z-50 w-[min(360px,90vw)] p-4 shadow-xl" aria-live="polite">
      <div className="flex items-center gap-2 text-sm font-semibold text-text-primary">
        <RefreshCw size={16} aria-hidden="true" className="shrink-0 text-purple-light motion-safe:animate-spin" />
        <span className="flex-1">{t('updates.' + state.phase, { v: state.version || '', n: state.percent || 0 })}</span>
        {state.phase !== 'installing' && <button className="secondary-button shrink-0 text-xs" onClick={() => act('cancel')}>{t('updates.cancel')}</button>}
      </div>
      {state.phase === 'downloading' && <progress className="runtime-progress mt-3 w-full" max={100} value={state.percent || 0} />}
      {state.phase === 'waiting' && <p className="mt-2 text-xs text-text-secondary">{t('updates.waitHint')}</p>}
    </aside>}
  </Updates.Provider>
}

export function UpdatePrompt({ state, act }: Controls) {
  const { t } = useI18n()
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  const error = state.phase === 'error'
  const Icon = error ? TriangleAlert : ArrowDownToLine
  return <dialog ref={dialog} aria-labelledby="update-title" className="m-auto w-[min(460px,90vw)] rounded-3xl bg-deep p-0 text-text-primary shadow-xl backdrop:bg-black/35"
    onCancel={e => { e.preventDefault(); act('later') }}>
    <div className="glass-panel p-6">
      <h2 id="update-title" className="flex items-center gap-3 text-lg font-semibold">
        <Icon size={22} className="text-purple-light" aria-hidden="true" />
        {error ? t('updates.failed') : t('updates.available', { v: state.version || '' })}
      </h2>
      {error ? <p className="mt-4 text-sm leading-relaxed text-text-secondary">{t('updates.error.' + state.error)}</p>
        : <>
          <p className="mt-4 max-h-[35vh] overflow-y-auto whitespace-pre-wrap break-words rounded-xl bg-purple-ghost p-4 text-sm leading-relaxed">{state.notes}</p>
          <p className="mt-4 text-sm leading-relaxed text-text-secondary">{t('updates.restart')}</p>
        </>}
      <div className="mt-5 flex flex-wrap items-center justify-end gap-2 text-sm">
        <button className="mr-auto font-medium text-purple-light" onClick={() => error ? releasePage() : act('skip')}>
          {t(error ? 'updates.releases' : 'updates.skip')}
        </button>
        <button className="secondary-button" onClick={() => act('later')}>{t(error ? 'updates.close' : 'updates.later')}</button>
        <button className="primary-button" onClick={() => act(error ? 'check' : 'install')}>{t(error ? 'updates.retry' : 'updates.now')}</button>
      </div>
    </div>
  </dialog>
}

export function UpdateSettings() {
  const { t } = useI18n()
  const { state, act } = useContext(Updates)
  const supported = state.phase !== 'disabled'
  return <>
    <div className="flex items-center justify-between gap-3 py-2.5">
      <dt className="text-text-secondary">{t('set.checkUpdates')}</dt>
      <dd className="flex items-center gap-2">
        {state.phase === 'current' && <span className="text-xs text-text-muted">{t('updates.current')}</span>}
        <button type="button" className="rounded text-sm font-medium text-purple-light transition-colors hover:text-text-primary disabled:opacity-60"
          disabled={!['disabled', 'idle', 'current'].includes(state.phase)} onClick={() => supported ? act('check') : releasePage()}>
          {t(!supported ? 'updates.releases' : state.phase === 'checking' ? 'updates.checking' : 'set.check')}
        </button>
      </dd>
    </div>
    {supported && <div className="flex items-center justify-between gap-3 py-2.5">
      <dt id="updates-auto-label" className="text-text-secondary">{t('updates.automatic')}
        <span id="updates-auto-help" className="mt-0.5 block text-xs text-text-muted">{t('updates.autoHint')}</span>
      </dt>
      <dd><Toggle enabled={state.automatic} labelledBy="updates-auto-label" describedBy="updates-auto-help"
        onChange={enabled => act(enabled ? 'enable' : 'disable')} /></dd>
    </div>}
  </>
}
