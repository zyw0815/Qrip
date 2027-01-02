import { useEffect, useRef, useState } from 'react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { sanitizeLoginCheck } from '../appleSessionDiagnostics'

type Report = NonNullable<ReturnType<typeof sanitizeLoginCheck>>
const endpoints = ['idmsa', 'gsa'] as const

function canUpdate(report: Report) {
  if (report.ca_update !== 'available' || report.clock_differs !== false ||
    report.guest_kind === 'unavailable' || !endpoints.every(key => report.desktop[key] === 'ok')) return false
  if (report.ca_status === 'missing') return endpoints.every(key => report.guest[key] === 'unavailable')
  return report.ca_status === 'factory' && endpoints.some(key => report.guest[key] === 'certificate') &&
    endpoints.every(key => report.guest[key] === 'ok' || ['issuer', 'untrusted_root'].includes(report.certificate_errors.guest[key] || ''))
}

function advice(report: Report) {
  const results = [...Object.values(report.desktop), ...Object.values(report.guest)]
  const reasons = [...Object.values(report.certificate_errors.desktop), ...Object.values(report.certificate_errors.guest)]
  if (report.clock_differs) return 'clock'
  if (report.ca_update === 'updated') return results.every(code => code === 'ok') ? 'updated' : 'recheck'
  if (report.ca_update === 'unverified') return 'unverified'
  if (report.ca_update === 'blocked') return 'blocked'
  if (report.ca_update === 'not_trusted') return 'rejected'
  if (report.ca_update === 'unreachable') return 'transportAdvice'
  if (report.ca_update === 'failed') return 'updateFailed'
  if (canUpdate(report)) return 'offer'
  if (reasons.some(code => code === 'expired' || code === 'not_yet_valid')) return 'dateAdvice'
  if (results.includes('certificate')) return 'networkAdvice'
  if (results.some(code => code !== 'ok' && code !== 'unavailable')) return 'transportAdvice'
}

export default function AppleLoginCheck() {
  const { t } = useI18n()
  const [status, setStatus] = useState<'idle' | 'checking' | 'updating' | 'failed' | 'updateFailed' | 'busy'>('idle')
  const [report, setReport] = useState<Report>()
  const running = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  async function check(update = false) {
    if (running.current || (update && (!report || !canUpdate(report)))) return
    running.current = true
    setStatus(update ? 'updating' : 'checking'); setReport(undefined)
    const failure = update ? 'updateFailed' : 'failed'
    try {
      const response = await apiFetch(API_BASE + (update ? '/apple/login-certificate-update' : '/apple/login-connection-check'), {
        method: 'POST', signal: AbortSignal.timeout(update ? 45_000 : 15_000),
      })
      const result = response.ok ? sanitizeLoginCheck(await response.json()) : undefined
      if (!mounted.current) return
      setStatus(result ? 'idle' : response.status === 409 ? 'busy' : failure)
      setReport(result)
    } catch { if (mounted.current) setStatus(failure) }
    finally { running.current = false }
  }
  const pending = status === 'checking' || status === 'updating'
  const hint = report && advice(report)
  function describe(side: 'desktop' | 'guest', key: typeof endpoints[number]) {
    if (!report) return ''
    const reason = report.certificate_errors[side][key]
    const result = t('apple.check.' + report[side][key])
    return reason && reason !== 'other' ? result + ' · ' + t('apple.check.' + reason) : result
  }
  return <div className="mt-3 space-y-2 border-t border-border pt-3 text-xs text-text-secondary">
    <button type="button" className="secondary-button min-h-10 text-xs disabled:opacity-50"
      onClick={() => check()} disabled={pending}>{t('apple.check.' + (pending ? status : 'start'))}</button>
    <p>{t('apple.check.hint')}</p>
    {!pending && status !== 'idle' && <p role="status">{t('apple.check.' + status)}</p>}
    {report && <div role="status" className="space-y-2">
      {endpoints.map(key => <div key={key}>
        <p className="font-medium text-text-primary">{key}.apple.com</p>
        <p>{t('apple.check.desktop')}: {describe('desktop', key)}</p>
        <p>{t('apple.check.guest')}: {describe('guest', key)}</p>
      </div>)}
      {report.ca_status === 'missing' && <p>{t('apple.check.missing')}</p>}
      {hint && <p className="font-medium">{t('apple.check.' + hint)}</p>}
      {canUpdate(report) && <button type="button" className="secondary-button min-h-10 text-xs"
        onClick={() => check(true)}>{t('apple.check.update')}</button>}
      <p>{t('apple.check.export')}</p>
    </div>}
  </div>
}
