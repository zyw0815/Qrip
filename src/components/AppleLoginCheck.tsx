import { useEffect, useRef, useState } from 'react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { sanitizeLoginCheck } from '../appleSessionDiagnostics'

export default function AppleLoginCheck() {
  const { t } = useI18n()
  const [status, setStatus] = useState<'idle' | 'checking' | 'failed' | 'done'>('idle')
  const [report, setReport] = useState<ReturnType<typeof sanitizeLoginCheck>>()
  const running = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  async function check() {
    if (running.current) return
    running.current = true
    setStatus('checking'); setReport(undefined)
    try {
      const response = await apiFetch(API_BASE + '/apple/login-connection-check', {
        method: 'POST', signal: AbortSignal.timeout(15_000),
      })
      const result = response.ok ? sanitizeLoginCheck(await response.json()) : undefined
      if (!mounted.current) return
      setStatus(result ? 'done' : 'failed')
      setReport(result)
    } catch { if (mounted.current) setStatus('failed') }
    finally { running.current = false }
  }
  return <div className="mt-3 space-y-2 border-t border-border pt-3 text-xs text-text-secondary">
    <button type="button" className="secondary-button min-h-10 text-xs disabled:opacity-50"
      onClick={check} disabled={status === 'checking'}>{t(status === 'checking' ? 'apple.check.checking' : 'apple.check.start')}</button>
    <p>{t('apple.check.hint')}</p>
    {status === 'failed' && <p role="status">{t('apple.check.failed')}</p>}
    {report && <div role="status" className="space-y-2">
      {(['idmsa', 'gsa'] as const).map(key => <div key={key}>
        <p className="font-medium text-text-primary">{key}.apple.com</p>
        <p>{t('apple.check.desktop')}: {t('apple.check.' + report.desktop[key])}</p>
        <p>{t('apple.check.guest')}: {t('apple.check.' + report.guest[key])}</p>
      </div>)}
      {report.clock_differs && <p className="text-danger">{t('apple.check.clock')}</p>}
      <p>{t('apple.check.export')}</p>
    </div>}
  </div>
}
