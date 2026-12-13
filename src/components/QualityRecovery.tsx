import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'

export interface NativeLosslessVariant {
  codec: 'alac' | 'flac'
  bit_depth: number
  sample_rate: number
}
export interface RecoveryTrack {
  key: string
  id: string
  title: string
  from: NativeLosslessVariant
  to: NativeLosslessVariant
}
export interface RecoveryProposal {
  proposal_id: string
  eligible: true
  reason_code: string
  retry_scope: 'task' | 'failed_tracks'
  tracks: RecoveryTrack[]
}
export interface QualityRecoveryRecord {
  title: string
  path: string
  from: NativeLosslessVariant
  to: NativeLosslessVariant
  reason_code: string
  mode: 'automatic' | 'confirmed'
}
const recoveryErrors = new Set(['recovery_unavailable', 'recovery_offer_expired', 'recovery_context_changed', 'recovery_not_confirmed', 'recovery_failed'])

export class RecoveryUiError extends Error {
  constructor(public code: string) { super(code) }
}
function errorCode(value: unknown): string {
  const code = (value as { detail?: { code?: unknown } })?.detail?.code
  return typeof code === 'string' && recoveryErrors.has(code) ? code : 'recovery_failed'
}
export function validLosslessVariant(value: unknown): value is NativeLosslessVariant {
  const item = value as Partial<NativeLosslessVariant> | null
  return !!item && (item.codec === 'alac' || item.codec === 'flac') &&
    Number.isInteger(item.bit_depth) && Number(item.bit_depth) > 0 &&
    Number.isInteger(item.sample_rate) && Number(item.sample_rate) > 0
}
export function nativeVariantText(value: NativeLosslessVariant): string {
  return `${value.codec.toUpperCase()} ${value.bit_depth}-bit / ${value.sample_rate / 1000} kHz`
}
export function canOfferRecovery(value: { failure_id?: string; recovery?: { eligible?: boolean } }): boolean {
  return !!value.failure_id && value.recovery?.eligible === true
}
export function parseRecoveryProposal(value: unknown): RecoveryProposal {
  const raw = value as Partial<RecoveryProposal> | null
  if (!raw || raw.eligible !== true) throw new RecoveryUiError('recovery_unavailable')
  if (typeof raw.proposal_id !== 'string' || !raw.proposal_id || !Array.isArray(raw.tracks) || !raw.tracks.length) throw new RecoveryUiError('recovery_failed')
  const tracks = raw.tracks.map((track) => {
    if (typeof track?.key !== 'string' || !track.key || typeof track.id !== 'string' || !track.id || typeof track.title !== 'string' ||
        !validLosslessVariant(track.from) || !validLosslessVariant(track.to)) throw new RecoveryUiError('recovery_failed')
    // Keep the occurrence key opaque: duplicate playlist tracks may have
    // different proposals, even when their catalog IDs are the same (#102).
    return { key: track.key, id: track.id, title: track.title, from: track.from, to: track.to }
  })
  return { proposal_id: raw.proposal_id, eligible: true,
    reason_code: typeof raw.reason_code === 'string' ? raw.reason_code : 'unknown',
    retry_scope: raw.retry_scope === 'failed_tracks' ? 'failed_tracks' : 'task', tracks }
}
export async function fetchRecoveryProposal(failureId: string, signal: AbortSignal, request = apiFetch): Promise<RecoveryProposal> {
  const response = await request(`${API_BASE}/download/failed/${encodeURIComponent(failureId)}/recovery`, { method: 'GET', signal })
  const value = await response.json()
  if (!response.ok) throw new RecoveryUiError(errorCode(value))
  return parseRecoveryProposal(value)
}
export async function confirmRecoveryProposal(failureId: string, proposalId: string, signal: AbortSignal, request = apiFetch): Promise<'queued' | 'already_queued'> {
  const response = await request(`${API_BASE}/download/failed/${encodeURIComponent(failureId)}/recover`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
    body: JSON.stringify({ proposal_id: proposalId, confirmed: true }),
  })
  const value = await response.json()
  if (!response.ok) throw new RecoveryUiError(errorCode(value))
  if (value.status !== 'queued' && value.status !== 'already_queued') throw new RecoveryUiError('recovery_failed')
  return value.status
}
export class RecoveryOperationGate {
  private current: AbortController | null = null
  begin() {
    if (this.current) return null
    this.current = new AbortController()
    return this.current
  }
  owns(operation: AbortController) { return this.current === operation && !operation.signal.aborted }
  finish(operation: AbortController) {
    if (this.current !== operation) return false
    this.current = null
    return true
  }
  cancel() { const active = !!this.current; this.current?.abort(); this.current = null; return active }
}
export function recoveryReasonKey(reason: string): string {
  return ['repeated_truncation', 'repeated_short_response', 'original_audio_ambiguous', 'stable_source_corruption'].includes(reason)
    ? `recovery.reason.${reason}` : 'recovery.reason.unknown'
}

export function RecoveryConfirmation({ proposal, busy, disabled, cancelButton, onCancel, onConfirm }: {
  proposal: RecoveryProposal; busy: boolean; disabled: boolean; cancelButton?: RefObject<HTMLButtonElement>;
  onCancel: () => void; onConfirm: () => void
}) {
  const { t } = useI18n()
  const regionId = useId()
  return <section aria-labelledby={regionId} className="rounded-xl border border-purple/30 bg-purple-ghost/40 p-3 text-sm">
      <h3 id={regionId} className="font-semibold text-text-primary">{t('recovery.confirmTitle')}</h3>
      <p className="mt-2 leading-relaxed text-text-secondary">{t(recoveryReasonKey(proposal.reason_code))}</p>
      <p className="mt-2 leading-relaxed text-text-secondary">{t(proposal.retry_scope === 'task' ? 'recovery.scopeTask' : 'recovery.scopeTracks')}</p>
      <ul className="mt-3 space-y-2">
        {proposal.tracks.map((track) => <li key={track.key} className="break-words rounded-lg border border-border bg-bg-input p-2.5">
          <p className="font-medium text-text-primary">{track.title || track.id}</p>
          <p className="mt-1 text-xs text-text-secondary">{nativeVariantText(track.from)} → {nativeVariantText(track.to)}</p>
        </li>)}
      </ul>
      <p className="mt-3 text-xs leading-relaxed text-text-muted">{t('recovery.confirmHint')}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button ref={cancelButton} type="button" disabled={busy} onClick={onCancel} className="secondary-button min-h-10 text-sm">{t('recovery.cancel')}</button>
        <button type="button" disabled={disabled || busy} onClick={onConfirm} className="primary-button min-h-10 text-sm disabled:opacity-50">
          {busy ? t('recovery.submitting') : proposal.tracks.length === 1
            ? t('recovery.confirmSingle', { quality: nativeVariantText(proposal.tracks[0].to) }) : t('recovery.confirm')}
        </button>
      </div>
    </section>
}

export function RecoveryAction({ failureId, disabled, onBusyChange, onQueued }: {
  failureId: string; disabled: boolean; onBusyChange: (busy: boolean) => void; onQueued: () => void
}) {
  const { t } = useI18n()
  const gate = useRef(new RecoveryOperationGate())
  const [proposal, setProposal] = useState<RecoveryProposal | null>(null)
  const [busy, setBusy] = useState<'proposal' | 'confirm' | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const cancelButton = useRef<HTMLButtonElement>(null)
  useEffect(() => () => { if (gate.current.cancel()) onBusyChange(false) }, [onBusyChange])
  useEffect(() => { if (proposal) cancelButton.current?.focus({ preventScroll: true }) }, [proposal])
  const finish = (operation: AbortController) => {
    if (gate.current.finish(operation)) { setBusy(null); onBusyChange(false) }
  }
  const cancel = () => {
    gate.current.cancel()
    setBusy(null); setProposal(null); setError(''); setNotice(''); onBusyChange(false)
  }
  const preview = async () => {
    if (disabled) return
    const operation = gate.current.begin()
    if (!operation) return
    setBusy('proposal'); onBusyChange(true); setError(''); setNotice(''); setProposal(null)
    try {
      const value = await fetchRecoveryProposal(failureId, AbortSignal.any([operation.signal, AbortSignal.timeout(120_000)]))
      if (gate.current.owns(operation)) setProposal(value)
    } catch (failure) {
      if (gate.current.owns(operation)) setError(failure instanceof RecoveryUiError ? failure.code : 'recovery_failed')
    } finally { finish(operation) }
  }
  const confirm = async () => {
    if (disabled || !proposal) return
    const operation = gate.current.begin()
    if (!operation) return
    setBusy('confirm'); onBusyChange(true); setError('')
    try {
      const status = await confirmRecoveryProposal(failureId, proposal.proposal_id,
        AbortSignal.any([operation.signal, AbortSignal.timeout(120_000)]))
      if (!gate.current.owns(operation)) return
      setProposal(null); setNotice(status === 'already_queued' ? 'dl.alreadyQueued' : 'recovery.queued'); onQueued()
    } catch (failure) {
      if (gate.current.owns(operation)) {
        // An expired/context-changed proposal must be fetched and reviewed
        // again; never resubmit a stale choice or silently choose another.
        setProposal(null); setError(failure instanceof RecoveryUiError ? failure.code : 'recovery_failed')
      }
    } finally { finish(operation) }
  }
  return <div className="mt-3">
    {!proposal && busy !== 'confirm' && <div className="flex flex-wrap items-center gap-2">
      <button type="button" disabled={disabled || !!busy} onClick={() => void preview()} className="secondary-button min-h-10 text-sm disabled:opacity-50">
        {t(busy === 'proposal' ? 'recovery.checking' : 'recovery.offer')}
      </button>
      {busy === 'proposal' && <button type="button" onClick={cancel} className="secondary-button min-h-10 text-sm">{t('recovery.cancel')}</button>}
    </div>}
    {proposal && <RecoveryConfirmation proposal={proposal} busy={busy === 'confirm'} disabled={disabled}
      cancelButton={cancelButton} onCancel={cancel} onConfirm={() => void confirm()} />}
    {error && <p role="alert" className="mt-2 text-sm text-danger">{t(`recovery.error.${error}`)}</p>}
    {notice && <p role="status" className="mt-2 text-sm text-text-secondary">{t(notice)}</p>}
  </div>
}

export function QualityRecoveries({ records }: { records: QualityRecoveryRecord[] }) {
  const { t } = useI18n()
  const validRecords = records.filter((record) => validLosslessVariant(record.from) && validLosslessVariant(record.to) &&
    (record.mode === 'automatic' || record.mode === 'confirmed'))
  if (!validRecords.length) return null
  return <div className="mt-2 text-sm">
    <p className="font-medium text-purple-light">{t('recovery.successTitle')}</p>
    <ul className="mt-1.5 space-y-2">
      {validRecords.map((record, index) => <li key={`${record.path}-${index}`} className="break-words">
        <p className="text-text-secondary">{record.title} · {t(record.mode === 'automatic' ? 'recovery.automatic' : 'recovery.confirmed')}</p>
        <p className="mt-0.5 text-purple-light">{nativeVariantText(record.from)} → {nativeVariantText(record.to)}</p>
        <p className="mt-0.5 text-xs leading-relaxed text-text-muted">{t(recoveryReasonKey(record.reason_code))}</p>
      </li>)}
    </ul>
    <p className="mt-1.5 text-xs leading-relaxed text-text-muted">{t('recovery.sourceSpecsHint')}</p>
  </div>
}
