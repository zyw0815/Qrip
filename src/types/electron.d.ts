export type AppleInstallerDiagnostic = {
  stage: string; code: string; attempt: number; error_code?: number; system_error?: string
  renderer_reason?: string; exit_code?: number; source?: string; proxy?: string
}

export type UpdateAction = 'ready' | 'check' | 'install' | 'skip' | 'later' | 'enable' | 'disable' | 'cancel'
export type UpdateSnapshot = {
  phase: 'idle' | 'checking' | 'current' | 'available' | 'downloading' | 'waiting' | 'preparing' | 'installing' | 'error' | 'disabled'
  automatic: boolean
  version?: string
  notes?: string
  percent?: number
  error?: string
}

export interface ElectronAPI {
  updateAction?(action: UpdateAction): Promise<UpdateSnapshot>
  onUpdate?(cb: (state: UpdateSnapshot) => void): () => void
  openAppleInstallerInBrowser?(): Promise<{ code: string; diagnostic?: AppleInstallerDiagnostic }>
  restartForAppleRuntime?(): Promise<{ code: string }>
  exportDiagnostics(request?: { source: 'qobuz' | 'apple_music' | 'app'; diagnostic?: unknown }): Promise<{ saved: boolean; code: string }>
  recordBackendPoll?(event: Record<string, unknown>): Promise<void>
  getBackendConnection(): Promise<{ url: string; token: string }>
  readClipboardText?(): Promise<string>
  setLanguage(lang: 'en' | 'zh'): Promise<boolean>
  pickAppleRuntime(): Promise<string | null>
  openWindowsComponent?(kind: 'wsl' | 'ubuntu' | 'debian', version?: string): Promise<void>
  pickWindowsComponent?(kind: 'wsl' | 'ubuntu' | 'debian'): Promise<string | null>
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
