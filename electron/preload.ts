import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('electronAPI', {
  exportDiagnostics: () => ipcRenderer.invoke('diagnostics:export'),
  getBackendConnection: () => ipcRenderer.invoke('backend:connection'),
  setLanguage: (lang: 'en' | 'zh') => ipcRenderer.invoke('ui:language', lang),
  pickAppleRuntime: () => ipcRenderer.invoke('dialog:pick-apple-runtime'),
  pickApplePackage: () => ipcRenderer.invoke('dialog:pick-apple-package'),
  acquireAppleInstaller: () => ipcRenderer.invoke('apple-installer:acquire'),
  cancelAppleInstaller: () => ipcRenderer.invoke('apple-installer:cancel'),
  retryAppleInstaller: () => ipcRenderer.invoke('apple-installer:retry'),
  openAppleInstallerInBrowser: () => ipcRenderer.invoke('apple-installer:open-browser'),
  restartForAppleRuntime: () => ipcRenderer.invoke('apple-runtime:restart-system'),
  onAppleInstallerStatus: (cb: (value: unknown) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, value: unknown) => cb(value)
    ipcRenderer.on('apple-installer:status', listener)
    return () => { ipcRenderer.removeListener('apple-installer:status', listener) }
  },
  openOAuth: (url: string) => ipcRenderer.invoke('open-oauth', url),
  getStoreValue: (key: string) => ipcRenderer.invoke('store:get', key),
  setStoreValue: (key: string, value: unknown) => ipcRenderer.invoke('store:set', key, value),
  deleteStoreValue: (key: string) => ipcRenderer.invoke('store:delete', key),
  onPythonStatus: (cb: (status: string) => void) =>
    ipcRenderer.on('python-status', (_e, status) => cb(status)),
  onWindowVisibility: (cb: (visible: boolean) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, visible: boolean) => cb(visible)
    ipcRenderer.on('window-visibility', listener)
    return () => { ipcRenderer.removeListener('window-visibility', listener) }
  },
  getDownloadPath: () => ipcRenderer.invoke('get-download-path'),
  pickFolder: () => ipcRenderer.invoke('dialog:pick-folder'),
  openExternal: (url: string) => ipcRenderer.invoke('open-external', url),
  appVersion: () => ipcRenderer.invoke('app-version'),
})
