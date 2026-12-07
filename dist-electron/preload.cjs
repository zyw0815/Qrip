"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
electron_1.contextBridge.exposeInMainWorld('electronAPI', {
    exportDiagnostics: () => electron_1.ipcRenderer.invoke('diagnostics:export'),
    getBackendConnection: () => electron_1.ipcRenderer.invoke('backend:connection'),
    setLanguage: (lang) => electron_1.ipcRenderer.invoke('ui:language', lang),
    pickAppleRuntime: () => electron_1.ipcRenderer.invoke('dialog:pick-apple-runtime'),
    pickApplePackage: () => electron_1.ipcRenderer.invoke('dialog:pick-apple-package'),
    acquireAppleInstaller: () => electron_1.ipcRenderer.invoke('apple-installer:acquire'),
    cancelAppleInstaller: () => electron_1.ipcRenderer.invoke('apple-installer:cancel'),
    retryAppleInstaller: () => electron_1.ipcRenderer.invoke('apple-installer:retry'),
    openAppleInstallerInBrowser: () => electron_1.ipcRenderer.invoke('apple-installer:open-browser'),
    restartForAppleRuntime: () => electron_1.ipcRenderer.invoke('apple-runtime:restart-system'),
    onAppleInstallerStatus: (cb) => {
        const listener = (_event, value) => cb(value);
        electron_1.ipcRenderer.on('apple-installer:status', listener);
        return () => { electron_1.ipcRenderer.removeListener('apple-installer:status', listener); };
    },
    openOAuth: (url) => electron_1.ipcRenderer.invoke('open-oauth', url),
    getStoreValue: (key) => electron_1.ipcRenderer.invoke('store:get', key),
    setStoreValue: (key, value) => electron_1.ipcRenderer.invoke('store:set', key, value),
    deleteStoreValue: (key) => electron_1.ipcRenderer.invoke('store:delete', key),
    onPythonStatus: (cb) => electron_1.ipcRenderer.on('python-status', (_e, status) => cb(status)),
    onWindowVisibility: (cb) => {
        const listener = (_event, visible) => cb(visible);
        electron_1.ipcRenderer.on('window-visibility', listener);
        return () => { electron_1.ipcRenderer.removeListener('window-visibility', listener); };
    },
    getDownloadPath: () => electron_1.ipcRenderer.invoke('get-download-path'),
    pickFolder: () => electron_1.ipcRenderer.invoke('dialog:pick-folder'),
    openExternal: (url) => electron_1.ipcRenderer.invoke('open-external', url),
    appVersion: () => electron_1.ipcRenderer.invoke('app-version'),
});
