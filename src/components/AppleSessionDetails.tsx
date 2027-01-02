import AppleLoginCheck from './AppleLoginCheck'
import { useI18n } from '../i18n'
import { sanitizeSessionDiagnostic } from '../appleSessionDiagnostics'

export default function AppleSessionDetails({ value }: { value: unknown }) {
  const { t } = useI18n(), diagnostic = sanitizeSessionDiagnostic(value)
  if (!diagnostic) return null
  return <>
    {diagnostic.native?.stage === 'native_response' && diagnostic.native.response_type === 4 && diagnostic.native.hsa2_requested === false &&
      <p className="mt-2 text-xs leading-relaxed text-text-secondary">{t('apple.session.noChallenge')}</p>}
    {['native_auth', 'session_validation', 'connect'].includes(diagnostic.stage) && <AppleLoginCheck />}
    <details className="mt-3 text-xs text-text-secondary">
      <summary className="cursor-pointer font-medium text-purple-light">{t('apple.session.details')}</summary>
      <div className="mt-2 space-y-2 break-words">
        {diagnostic.automatic && <p>{t('apple.session.automatic', { attempt: String(diagnostic.attempt || 1) })}</p>}
        {diagnostic.restore_code && <p className="font-mono">{t('apple.session.restoreCode')}: {diagnostic.restore_code}</p>}
        <p>{t('apple.session.stage')}: {t(`apple.session.stage.${diagnostic.stage || 'request'}`)}</p>
        <p className="font-mono">{diagnostic.code}</p>
        {diagnostic.session_state && <p>{t('apple.session.observed')}: {diagnostic.session_state}</p>}
        {diagnostic.session_blocker && <p>{t('apple.session.blocker')}: {diagnostic.session_blocker}</p>}
        {['operation_count', 'operations'].map(key => diagnostic[key] !== undefined &&
          <p key={key}>{t('apple.session.outstanding')} ({key}): {diagnostic[key]}</p>)}
        {diagnostic.local_http_status !== undefined && <p>{t('apple.session.backendResponse')}: HTTP {diagnostic.local_http_status}</p>}
        {diagnostic.http_status !== undefined && <p>{t('apple.session.local')} · {t(diagnostic.request_step ? `apple.session.step.${diagnostic.request_step}` : 'apple.session.initialResponse')}: HTTP {diagnostic.http_status}</p>}
        {diagnostic.duration_ms !== undefined && <p>{t('login.duration', { ms: diagnostic.duration_ms })}</p>}
        {diagnostic.connect_step && <p>{t('apple.session.connectStep')}: {t(`apple.session.connect.${diagnostic.connect_step}`)}</p>}
        {diagnostic.connect_service && <p>{t(`apple.session.service.${diagnostic.connect_service}`)}{diagnostic.connect_http_status !== undefined && ` · HTTP ${diagnostic.connect_http_status}`}</p>}
        {diagnostic.validation_stage && <p>{t('apple.session.validationStep')}: {t(`apple.session.validation.${diagnostic.validation_stage}`)}</p>}
        {diagnostic.validation_reason && <p>{t('apple.session.validationReason')}: {t(`apple.session.validation.${diagnostic.validation_reason}`)}</p>}
        {(diagnostic.connect_service === 'wrapper' || ['session_validation', 'download'].includes(diagnostic.stage)) && <p>{t('apple.session.gatewayStatus')}</p>}
        {diagnostic.native_code && <p className="font-mono">{t('apple.session.serviceCode')}: {diagnostic.native_code}</p>}
        {diagnostic.exceptions?.map((error: { type: string; http_status?: number }, index: number) => <p key={index} className="font-mono">
          {error.type}{error.http_status !== undefined && ` · HTTP ${error.http_status}`}
        </p>)}
        {diagnostic.native?.callback_failure === 'unhandled_dialog' && <p>{t('apple.session.unhandledDialog')}</p>}
        {diagnostic.native && <details>
          <summary className="cursor-pointer text-purple-light">{t('apple.session.nativeDetails')}</summary>
          <pre className="mt-2 overflow-x-auto rounded-lg bg-card p-3 text-text-secondary">{JSON.stringify(diagnostic.native, null, 2)}</pre>
        </details>}
        {diagnostic.native_log === 'restart_required' && <p>{t('apple.session.restart')}</p>}
        {['unavailable', 'external', 'no_event'].includes(diagnostic.native_log) && <p>{t('apple.session.nativeUnavailable')}</p>}
        <p>{t('apple.session.exportHint')}</p>
      </div>
    </details>
  </>
}
