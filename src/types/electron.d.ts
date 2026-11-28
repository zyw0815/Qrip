export interface ElectronAPI {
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
