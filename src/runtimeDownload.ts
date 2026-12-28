import { sanitizeRuntimeDownload } from '../electron/runtime-download.cts'
export { environmentAction } from '../electron/runtime-download.cts'

export function runtimeDownload(raw: unknown, kind?: string) {
  const info = sanitizeRuntimeDownload(raw, kind === 'wsl2' ? 'win32' : kind === 'lima' ? 'darwin' : '')
  if (!info) return
  const { received, total, stage, attempt, max_attempts } = info
  const transferred = received === undefined ? undefined : (received / 1e6).toFixed(1)
  return {
    ...info,
    attempts: attempt ? attempt + '/' + max_attempts : undefined,
    bytes: transferred && (total ? transferred + ' / ' + (total / 1e6).toFixed(1) : transferred) + ' MB',
    progress: stage === 'downloading' && total && received !== undefined ? received * 100 / total : undefined,
  }
}
