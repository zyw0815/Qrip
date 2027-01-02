import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('electronAPI', {
  exportDiagnostics: (request?: { source: 'qobuz' | 'apple_music' | 'app'; diagnostic?: unknown }) => request === undefined
    ? ipcRenderer.invoke('diagnostics:export') : ipcRenderer.invoke('diagnostics:export', request),
  recordBackendPoll: (event: unknown) => ipcRenderer.invoke('backend:poll-diagnostic', event),
  getBackendConnection: () => ipcRenderer.invoke('backend:connection'),
  readClipboardText: () => ipcRenderer.invoke('clipboard:read-text'),
  setLanguage: (lang: 'en' | 'zh') => ipcRenderer.invoke('ui:language', lang),
  pickAppleRuntime: () => ipcRenderer.invoke('dialog:pick-apple-runtime'),
  openWindowsComponent: (kind: 'wsl' | 'ubuntu' | 'debian', version?: string) => version === undefined
    ? ipcRenderer.invoke('windows-component:open', kind) : ipcRenderer.invoke('windows-component:open', kind, version),
  pickWindowsComponent: (kind: 'wsl' | 'ubuntu' | 'debian') => ipcRenderer.invoke('windows-component:pick', kind),
  pickApplePackage: () => ipcRenderer.invoke('dialog:pick-apple-package'),
  openAppleInstallerInBrowser: () => ipcRenderer.invoke('apple-installer:open-browser'),
  restartForAppleRuntime: () => ipcRenderer.invoke('apple-runtime:restart-system'),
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
  updateAction: (action: string) => ipcRenderer.invoke('update:action', action),
  onUpdate: (cb: (value: unknown) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, value: unknown) => cb(value)
    ipcRenderer.on('update:state', listener)
    return () => { ipcRenderer.removeListener('update:state', listener) }
  },
  appVersion: () => ipcRenderer.invoke('app-version'),
})
