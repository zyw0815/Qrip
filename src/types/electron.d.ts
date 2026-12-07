export type AppleInstallerStatus = {
  state: 'idle' | 'browsing' | 'downloading' | 'verifying' | 'importing' | 'preparing' | 'failed'
  code?: string
  received?: number
  total?: number
  retryable?: boolean
  diagnostic?: AppleInstallerDiagnostic
}

export type AppleInstallerDiagnostic = {
  stage: string; code: string; attempt: number; error_code?: number; system_error?: string
  renderer_reason?: string; exit_code?: number; source?: string; proxy?: string
}

export interface ElectronAPI {
  acquireAppleInstaller?(): Promise<{ code: string; diagnostic?: AppleInstallerDiagnostic }>
  retryAppleInstaller?(): Promise<{ retried: boolean }>
  openAppleInstallerInBrowser?(): Promise<{ code: string; diagnostic?: AppleInstallerDiagnostic }>
  cancelAppleInstaller?(): Promise<void>
  restartForAppleRuntime?(): Promise<{ code: string }>
  onAppleInstallerStatus?(cb: (status: AppleInstallerStatus) => void): () => void
  exportDiagnostics(): Promise<{ saved: boolean; code: string }>
  getBackendConnection(): Promise<{ url: string; token: string }>
  setLanguage(lang: 'en' | 'zh'): Promise<boolean>
  pickAppleRuntime(): Promise<string | null>
  pickApplePackage(): Promise<string | null>
  openOAuth(url: string): Promise<string | null>
  getStoreValue(key: string): Promise<unknown>
  setStoreValue(key: string, value: unknown): Promise<boolean>
  deleteStoreValue(key: string): Promise<boolean>
  onPythonStatus(cb: (status: string) => void): void
  onWindowVisibility(cb: (visible: boolean) => void): () => void
  getDownloadPath(): Promise<string>
  pickFolder(): Promise<string | null>
  openExternal(url: string): Promise<void>
  appVersion(): Promise<string>
}

declare global {
  interface Window {
    electronAPI: ElectronAPI
  }
}

export {}
