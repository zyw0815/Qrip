"use strict";
var __importDefault = (this && this.__importDefault) || function (mod) {
    return (mod && mod.__esModule) ? mod : { "default": mod };
};
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
const child_process_1 = require("child_process");
const path_1 = __importDefault(require("path"));
const fs_1 = __importDefault(require("fs"));
const electron_store_1 = __importDefault(require("electron-store"));
const crypto_1 = require("crypto");
const url_1 = require("url");
const apple_installer_cjs_1 = require("./apple-installer.cjs");
const windows_diagnostics_cjs_1 = require("./windows-diagnostics.cjs");
const apple_session_diagnostics_cjs_1 = require("./apple-session-diagnostics.cjs");
// Node warnings also write to these inherited pipes, independently of our
// console helpers. A detached Windows GUI must survive a closed parent pipe.
if (process.platform === 'win32') {
    const closedConsole = (error) => {
        if (error.code !== 'EPIPE' && error.code !== 'ERR_STREAM_DESTROYED')
            throw error;
    };
    process.stdout?.on('error', closedConsole);
    process.stderr?.on('error', closedConsole);
}
// Private validation may use a separate profile without touching an installed
// Qrip's cookies, language, theme or single-instance lock (#101).
// NSIS may start the app through Explorer, without the installer's environment.
// A locally built experiment therefore also has safe defaults in its metadata.
const windowsExperiment = process.platform === 'win32' && electron_1.app.getName() === 'qrip-windows-experiment';
if (process.env.QRIP_ELECTRON_USER_DATA || windowsExperiment) {
    const userData = path_1.default.resolve(process.env.QRIP_ELECTRON_USER_DATA || path_1.default.join(electron_1.app.getPath('appData'), 'Qrip Windows Experiment'));
    fs_1.default.mkdirSync(userData, { recursive: true, mode: 0o700 });
    electron_1.app.setPath('userData', userData);
}
const store = new electron_store_1.default({ name: 'qrip-config' });
const hasInstanceLock = electron_1.app.requestSingleInstanceLock();
// A new secret for every desktop process; never put it in URLs, argv or logs.
const backendToken = (0, crypto_1.randomBytes)(32).toString('hex');
const defaultPort = windowsExperiment ? 18071 : 8000;
const requestedPort = Number(process.env.QRIP_PORT || defaultPort);
const backendPort = Number.isInteger(requestedPort) && requestedPort > 0 && requestedPort < 65536 ? requestedPort : defaultPort;
const backendUrl = `http://127.0.0.1:${backendPort}`;
let uiLanguage = (() => {
    try {
        return store.get('ui-language') === 'zh' ? 'zh' : 'en';
    }
    catch {
        return 'en';
    }
})();
const localText = (en, zh) => uiLanguage === 'zh' ? zh : en;
// A Windows GUI launch may inherit pipes whose parent has already exited.
// backend.log remains the diagnostic sink; writing to those pipes raises EPIPE
// and blocks the window with an uncaught-exception dialog before it is ready.
const logToConsole = (...values) => { if (process.platform !== 'win32')
    console.log(...values); };
const errorToConsole = (...values) => { if (process.platform !== 'win32')
    console.error(...values); };
const backendEnvironment = () => ({
    ...process.env,
    ...(windowsExperiment ? {
        QRIP_DEV: '0',
        QRIP_DATA_DIR: process.env.QRIP_DATA_DIR || path_1.default.join(electron_1.app.getPath('userData'), 'backend-profile'),
        QRIP_WRAPPER_URL: process.env.QRIP_WRAPPER_URL || 'http://127.0.0.1:18081',
    } : {}),
    PYTHONUNBUFFERED: '1',
    QRIP_API_TOKEN: backendToken,
    QRIP_PORT: String(backendPort),
    QRIP_RUNTIME_RESOURCES: process.env.QRIP_RUNTIME_RESOURCES || (electron_1.app.isPackaged ? path_1.default.join(process.resourcesPath, 'runtime') : ''),
});
let mainWindow = null;
let authWin = null;
let pythonProcess = null;
let quitting = false;
let backendRestarts = 0;
let restartTimer = null;
let installerAcquisition = null;
let installerBrowserOpening = null;
const installerDiagnostics = [];
const rememberInstallerFailure = (value) => {
    const diagnostic = (0, apple_installer_cjs_1.sanitizeInstallerDiagnostic)(value);
    installerDiagnostics.push(diagnostic);
    if (installerDiagnostics.length > 10)
        installerDiagnostics.shift();
    return diagnostic;
};
let waitingForInstallerQuit = false;
// All backend output goes here so users can send it for diagnostics —
// the Electron console is invisible in packaged builds.
function backendLogPath() {
    return path_1.default.join(electron_1.app.getPath('userData'), 'backend.log');
}
let backendLog = null;
// Qobuz sends X-User-Auth-Token header on authenticated API requests.
// Intercept it during the OAuth window's session to capture credentials.
function interceptQobuzAuth(session, onCaptured) {
    session.webRequest.onBeforeSendHeaders({ urls: ['*://*.qobuz.com/*', '*://play.qobuz.com/*'] }, (details, callback) => {
        const authToken = details.requestHeaders['X-User-Auth-Token'];
        if (authToken && typeof authToken === 'string' && authToken.length > 10) {
            onCaptured(authToken);
        }
        callback({ requestHeaders: details.requestHeaders });
    });
}
function startPython() {
    if (quitting || pythonProcess)
        return;
    // Roll the log when it grows past 1MB — it's for diagnostics, not history.
    if (!backendLog) {
        try {
            if (fs_1.default.existsSync(backendLogPath()) && fs_1.default.statSync(backendLogPath()).size > 1024 * 1024) {
                fs_1.default.writeFileSync(backendLogPath(), '[log rolled]\n');
            }
        }
        catch {
            // userData unreadable — logging will just fail silently below
        }
        backendLog = fs_1.default.createWriteStream(backendLogPath(), { flags: 'a' });
        // A diagnostic log failure must not crash the desktop app (#84).
        backendLog.on('error', (err) => errorToConsole('Backend log unavailable:', err.message));
    }
    backendLog.write(`\n=== Qrip ${electron_1.app.getVersion()} (${process.platform} ${process.arch}) starting backend ===\n`);
    if (electron_1.app.isPackaged) {
        // Packaged: spawn the PyInstaller-built standalone backend binary.
        // onedir layout: resources/backend/qrip-server/qrip-server(.exe)
        const binaryName = process.platform === 'win32' ? 'qrip-server.exe' : 'qrip-server';
        pythonProcess = (0, child_process_1.spawn)(path_1.default.join(process.resourcesPath, 'backend', 'qrip-server', binaryName), [], { env: backendEnvironment(), ...(process.platform === 'win32' ? { windowsHide: true } : {}) });
    }
    else {
        // Dev: use the conda env python directly.
        pythonProcess = (0, child_process_1.spawn)(process.env.QRIP_PYTHON || '/opt/anaconda3/envs/music/bin/python3', [path_1.default.join(__dirname, '..', 'python', 'server.py')], { env: backendEnvironment(), ...(process.platform === 'win32' ? { windowsHide: true } : {}) });
    }
    const child = pythonProcess;
    let spawnFailed = false;
    let portConflict = false;
    let ready = false;
    const checkReady = (msg) => {
        if (!ready && msg.includes('Uvicorn running')) {
            ready = true;
            mainWindow?.webContents.send('python-status', 'ready');
            if (backendRestarts > 0) {
                void electron_1.dialog.showMessageBox({
                    type: 'warning', title: localText('Qrip — backend restarted', 'Qrip — 后端已恢复'),
                    message: localText('The backend was restarted. Please re-add any unfinished downloads.', '后端已恢复，未完成的下载请重新加入队列。'),
                }).catch(errorToConsole);
            }
        }
    };
    child.stdout?.on('data', (data) => {
        const msg = data.toString();
        logToConsole(`[py] ${msg}`);
        backendLog?.write(`[out] ${msg}`);
        checkReady(msg);
    });
    child.stderr?.on('data', (data) => {
        const msg = data.toString();
        errorToConsole(`[py:err] ${msg}`);
        backendLog?.write(`[err] ${msg}`);
        if (/address already in use|EADDRINUSE|10048|Errno (48|98)/i.test(msg))
            portConflict = true;
        checkReady(msg); // Uvicorn reports readiness on stderr, not stdout (#84).
        mainWindow?.webContents.send('python-status', msg);
    });
    child.on('error', (err) => {
        spawnFailed = true;
        // Spawn failure (binary missing, quarantined by AV, permissions) —
        // without this handler Node throws an uncaught exception and the
        // whole app crashes silently. Show the reason instead.
        const msg = `Failed to start the backend: ${err.message}`;
        backendLog?.write(`[err] ${msg}\n`);
        errorToConsole(msg);
        electron_1.dialog.showErrorBox(localText('Qrip — backend failed to start', 'Qrip — 后端启动失败'), localText('The local backend could not start. Check that the installed application is complete, then restart Qrip.', '本机后端未能启动。请检查应用是否安装完整，然后重新打开 Qrip。') + `\n\n${localText('Log', '日志')}: ${backendLogPath()}`);
    });
    child.on('close', (code, signal) => {
        if (pythonProcess !== child)
            return;
        pythonProcess = null;
        backendLog?.write(`[exit] backend exited with code ${code}, signal ${signal}\n`);
        logToConsole(`[py] process exited with code ${code}`);
        if (quitting || spawnFailed || !mainWindow)
            return;
        if (!portConflict && backendRestarts < 2) {
            backendRestarts++;
            backendLog?.write(`[restart] restarting backend (${backendRestarts}/2)\n`);
            mainWindow.webContents.send('python-status', 'restarting');
            restartTimer = setTimeout(() => { restartTimer = null; startPython(); }, 1000);
            return;
        }
        mainWindow.webContents.send('python-status', 'failed');
        electron_1.dialog.showErrorBox(localText('Qrip — backend stopped', 'Qrip — 后端已停止'), (portConflict
            ? localText(`Port ${backendPort} is already in use. Close other Qrip instances and restart.`, `端口 ${backendPort} 已被占用，请退出其他 Qrip 实例后重试。`)
            : localText('The backend stopped and could not recover. Restart Qrip and provide the diagnostic log if it happens again.', '后端停止后未能自动恢复。请重新打开 Qrip；如果再次出现，请提供诊断日志。')) +
            `\n\n${localText('Log', '日志')}: ${backendLogPath()}`);
    });
}
function stopPython() {
    quitting = true;
    if (restartTimer)
        clearTimeout(restartTimer);
    const child = pythonProcess;
    pythonProcess = null;
    if (!child || child.exitCode !== null)
        return;
    try {
        if (process.platform === 'win32' && child.pid) {
            // PyInstaller can own a descendant server process. Kill only our
            // spawned tree so it cannot keep port 8000 after exit (#84).
            (0, child_process_1.execFileSync)('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
                stdio: 'ignore', windowsHide: true, timeout: 5000,
            });
        }
        else {
            child.kill();
        }
    }
    catch (err) {
        errorToConsole('Backend cleanup failed:', err);
    }
}
function createWindow() {
    mainWindow = new electron_1.BrowserWindow({
        width: 960,
        height: 680,
        minWidth: 720,
        minHeight: 520,
        backgroundColor: '#08080f',
        titleBarStyle: 'hiddenInset',
        title: 'Qrip',
        webPreferences: {
            preload: path_1.default.join(__dirname, 'preload.cjs'),
            contextIsolation: true,
            nodeIntegration: false,
        },
    });
    // The privileged preload stays on the app document; external links use
    // openExternal instead of navigating the token-bearing window (#101).
    mainWindow.webContents.on('will-navigate', (event, url) => {
        if (!isAppUrl(url))
            event.preventDefault();
    });
    mainWindow.webContents.setWindowOpenHandler?.(() => ({ action: 'deny' }));
    // On macOS the renderer can still report visible after the native window hides.
    const notifyVisibility = (visible) => {
        if (!mainWindow || mainWindow.isDestroyed())
            return;
        const contents = mainWindow.webContents;
        if (!contents.isDestroyed())
            contents.send('window-visibility', visible);
    };
    mainWindow.on('hide', () => notifyVisibility(false));
    mainWindow.on('minimize', () => notifyVisibility(false));
    mainWindow.on('show', () => notifyVisibility(true));
    mainWindow.on('restore', () => notifyVisibility(true));
    if (process.env.VITE_DEV_SERVER_URL) {
        mainWindow.loadURL(process.env.VITE_DEV_SERVER_URL);
    }
    else {
        mainWindow.loadFile(path_1.default.join(__dirname, '..', 'dist', 'index.html'));
    }
    mainWindow.on('closed', () => {
        mainWindow = null;
        // Closing the main window quits the app, even if the OAuth window is
        // still open (window-all-closed wouldn't fire while it exists).
        if (authWin && !authWin.isDestroyed())
            authWin.close();
        electron_1.app.quit();
    });
}
// Only the app renderer may retrieve the local credential or select runtime
// files. A remote OAuth page must never gain access through its own preload.
function isAppUrl(url) {
    try {
        const target = new URL(url);
        if (process.env.VITE_DEV_SERVER_URL) {
            return target.origin === new URL(process.env.VITE_DEV_SERVER_URL).origin;
        }
        return target.protocol === 'file:' && path_1.default.normalize((0, url_1.fileURLToPath)(target)) ===
            path_1.default.join(__dirname, '..', 'dist', 'index.html');
    }
    catch {
        return false;
    }
}
function requireMainSender(event) {
    if (!mainWindow || mainWindow.isDestroyed() || event?.sender !== mainWindow.webContents ||
        (event.senderFrame && !isAppUrl(event.senderFrame.url))) {
        throw new Error('Untrusted IPC sender');
    }
}
electron_1.ipcMain.handle('backend:connection', (event) => {
    requireMainSender(event);
    return { url: backendUrl, token: backendToken };
});
electron_1.ipcMain.handle('ui:language', (event, lang) => {
    requireMainSender(event);
    if (lang !== 'en' && lang !== 'zh')
        return false;
    uiLanguage = lang;
    store.set('ui-language', lang);
    return true;
});
// IPC Handlers
electron_1.ipcMain.handle('open-oauth', async (_e, url) => {
    if (url !== 'https://play.qobuz.com/login')
        throw new Error('Unsupported OAuth URL');
    return new Promise((resolve) => {
        // Fresh in-memory partition every time — no cookies, no remembered
        // Google account. The user always starts from a clean login page.
        const partition = `oauth-${Date.now()}-${Math.random().toString(36).slice(2)}`;
        authWin = new electron_1.BrowserWindow({
            width: 1200,
            height: 800,
            title: localText('Qrip — Qobuz Login', 'Qrip — Qobuz 登录'),
            webPreferences: {
                partition,
            },
        });
        const oauthWindow = authWin;
        const oauthSession = oauthWindow.webContents.session;
        // If Qobuz is unreachable (network down, region block), the main frame
        // fails to load and the window would sit on Chromium's error page —
        // resolve with an error marker so the login page can explain.
        // (code -3 = ERR_ABORTED, fired on every redirect — ignore it.)
        authWin.webContents.on('did-fail-load', (_e, code, desc, _url, isMainFrame) => {
            if (isMainFrame && code !== -3) {
                logToConsole(`[oauth] page load failed: ${code} ${desc}`);
                finish(JSON.stringify({ error: 'load-failed', code, desc }));
            }
        });
        let resolved = false;
        let pollInterval = null;
        let capturedToken = '';
        const finish = (token) => {
            if (resolved)
                return;
            resolved = true;
            if (pollInterval)
                clearInterval(pollInterval);
            oauthSession.webRequest.onBeforeSendHeaders(null);
            oauthWindow.removeAllListeners();
            if (!oauthWindow.isDestroyed())
                oauthWindow.close();
            // Drop the session's in-memory data so nothing lingers.
            // BrowserWindow.webContents is already destroyed after close (#84).
            void oauthSession.clearStorageData().catch(errorToConsole);
            if (authWin === oauthWindow)
                authWin = null;
            resolve(token);
        };
        // Capture X-User-Auth-Token from any authenticated Qobuz API call.
        // This is the reliable way — the web player sends it on every
        // request after login.
        interceptQobuzAuth(authWin.webContents.session, (token) => {
            if (resolved)
                return;
            logToConsole(`[oauth] captured X-User-Auth-Token (${token.length} chars)`);
            capturedToken = token;
        });
        // Poll every 2s — once we have a captured token, pair it with
        // the user id from localStorage and finish.
        pollInterval = setInterval(async () => {
            if (resolved || !capturedToken)
                return;
            try {
                let userId = '';
                const localUser = await authWin.webContents.executeJavaScript(`localStorage.getItem('localuser') || ''`);
                try {
                    const parsed = JSON.parse(localUser);
                    if (parsed.id)
                        userId = String(parsed.id);
                    else {
                        const m = localUser.match(/"id":(\d+)/);
                        if (m)
                            userId = m[1];
                    }
                }
                catch { /* ignore */ }
                logToConsole(`[oauth] poll: token=YES, userId=${userId || 'no'}`);
                if (userId)
                    finish(JSON.stringify({ token: capturedToken, userId }));
            }
            catch (err) {
                logToConsole(`[oauth] poll error: ${err}`);
            }
        }, 2000);
        authWin.on('closed', () => finish(null));
        // did-fail-load above supplies the user-visible error marker; consume
        // the matching rejected load promise instead of leaving it unhandled.
        void oauthWindow.loadURL(url).catch(() => { });
    });
});
electron_1.ipcMain.handle('store:get', (_e, key) => store.get(key));
electron_1.ipcMain.handle('store:set', (_e, key, value) => {
    store.set(key, value);
    return true;
});
electron_1.ipcMain.handle('store:delete', (_e, key) => {
    store.delete(key);
    return true;
});
electron_1.ipcMain.handle('get-download-path', () => electron_1.app.getPath('music'));
electron_1.ipcMain.handle('dialog:pick-folder', async () => {
    const result = await electron_1.dialog.showOpenDialog(mainWindow, {
        properties: ['openDirectory', 'createDirectory'],
        title: localText('Select download folder', '选择下载文件夹'),
        defaultPath: electron_1.app.getPath('music'),
    });
    return result.canceled ? null : result.filePaths[0];
});
electron_1.ipcMain.handle('dialog:pick-apple-runtime', async (event) => {
    requireMainSender(event);
    const result = await electron_1.dialog.showOpenDialog(mainWindow, {
        properties: ['openFile'],
        title: localText('Select Apple Music runtime bundle', '选择 Apple Music 运行环境包'),
        filters: [{ name: localText('Runtime archive', '运行环境压缩包'), extensions: ['tar', 'gz', 'tgz'] }],
    });
    return result.canceled ? null : result.filePaths[0];
});
electron_1.ipcMain.handle('dialog:pick-apple-package', async (event) => {
    requireMainSender(event);
    const result = await electron_1.dialog.showOpenDialog(mainWindow, {
        properties: ['openFile'],
        title: localText('Select Apple Music Android package', '选择 Apple Music Android 安装包'),
        filters: [{ name: 'Apple Music', extensions: ['apk', 'apkm'] }],
    });
    return result.canceled ? null : result.filePaths[0];
});
electron_1.ipcMain.handle('apple-installer:acquire', async (event) => {
    requireMainSender(event);
    if (installerAcquisition) {
        installerAcquisition.focus();
        return installerAcquisition.result;
    }
    try {
        const response = await fetch(`${backendUrl}/apple/runtime/capabilities`, {
            headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(15000),
        });
        if (!response.ok || (await response.json()).can_acquire_installer !== true)
            return { code: 'runtime_prerequisites_required' };
    }
    catch {
        return { code: 'runtime_prerequisites_required' };
    }
    if (quitting)
        return { code: 'cancelled' };
    // Two IPC calls may have waited on the same capability check.
    if (installerAcquisition) {
        installerAcquisition.focus();
        return installerAcquisition.result;
    }
    // Remote installer pages get neither the app preload nor its API secret.
    // They use a disposable session and ordinary user-driven site navigation (#105).
    let window = null;
    let stage = 'window';
    try {
        window = new electron_1.BrowserWindow({
            width: 1100, height: 780, parent: mainWindow,
            title: localText('Qrip — Get Apple Music installer', 'Qrip — 获取 Apple Music 安装包'),
            webPreferences: {
                partition: `apple-installer-${(0, crypto_1.randomBytes)(12).toString('hex')}`,
                contextIsolation: true, nodeIntegration: false, sandbox: true,
                webSecurity: true, allowRunningInsecureContent: false,
            },
        });
        const runtimePost = async (route, body) => {
            const response = await fetch(`${backendUrl}/apple/runtime/${route}`, {
                method: 'POST', headers: { Authorization: `Bearer ${backendToken}`, 'Content-Type': 'application/json' },
                ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(120000),
            });
            if (!response.ok)
                return null;
            return response.json();
        };
        stage = 'temp';
        const operation = (0, apple_installer_cjs_1.acquireInstaller)({
            window, tempRoot: electron_1.app.getPath('temp'),
            status: value => {
                if (value.diagnostic)
                    value = { ...value, diagnostic: rememberInstallerFailure(value.diagnostic) };
                if (mainWindow && !mainWindow.isDestroyed())
                    mainWindow.webContents.send('apple-installer:status', value);
                if (value.state === 'failed' && mainWindow && !mainWindow.isDestroyed()) {
                    mainWindow.show();
                    mainWindow.focus();
                }
            },
            importPackage: async (file) => (await runtimePost('import-package', { path: file }))?.code === 'apple_package_verified',
            prepare: async () => ['preparing', 'ready'].includes((await runtimePost('prepare'))?.state),
        });
        installerAcquisition = operation;
        try {
            return await operation.result;
        }
        finally {
            if (installerAcquisition === operation)
                installerAcquisition = null;
        }
    }
    catch (error) {
        if (window && !window.isDestroyed())
            window.destroy();
        const diagnostic = rememberInstallerFailure((0, apple_installer_cjs_1.installerDiagnostic)(stage, error));
        return { code: diagnostic.code, diagnostic };
    }
});
electron_1.ipcMain.handle('apple-installer:retry', event => {
    requireMainSender(event);
    return { retried: installerAcquisition?.retry() || false };
});
electron_1.ipcMain.handle('apple-installer:open-browser', async (event) => {
    requireMainSender(event);
    if (installerBrowserOpening)
        return installerBrowserOpening;
    installerBrowserOpening = (async () => {
        const operation = installerAcquisition;
        if (operation) {
            operation.cancel();
            await operation.result;
        }
        if (quitting)
            return { code: 'cancelled' };
        try {
            // Fixed HTTPS destination only; never accept a renderer-provided URL (#118).
            await electron_1.shell.openExternal(apple_installer_cjs_1.INSTALLER_PAGE);
            return { code: 'installer_browser_opened' };
        }
        catch (error) {
            const diagnostic = rememberInstallerFailure({ ...(0, apple_installer_cjs_1.installerDiagnostic)('external', error), code: 'installer_browser_failed' });
            return { code: diagnostic.code, diagnostic };
        }
    })();
    try {
        return await installerBrowserOpening;
    }
    finally {
        installerBrowserOpening = null;
    }
});
electron_1.ipcMain.handle('apple-installer:cancel', event => {
    requireMainSender(event);
    installerAcquisition?.cancel();
});
electron_1.ipcMain.handle('apple-runtime:restart-system', async (event) => {
    requireMainSender(event);
    if (process.platform !== 'win32')
        return { code: 'unsupported_platform' };
    try {
        const response = await fetch(`${backendUrl}/apple/runtime/status`, {
            headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(15000),
        });
        if (!response.ok || (await response.json()).state !== 'needs_reboot')
            return { code: 'restart_not_required' };
        const answer = await electron_1.dialog.showMessageBox(mainWindow, {
            type: 'question', title: localText('Qrip — Windows restart', 'Qrip — 重启 Windows'),
            message: localText('Restart Windows now? Save your work first. Open Qrip after the restart to continue preparation.', '现在重启 Windows 吗？请先保存工作。重启后打开 Qrip，将继续准备。'),
            buttons: [localText('Later', '稍后'), localText('Restart now', '现在重启')], defaultId: 0, cancelId: 0,
        });
        if (answer.response !== 1)
            return { code: 'cancelled' };
        (0, child_process_1.execFileSync)(path_1.default.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'shutdown.exe'), ['/r', '/t', '0'], { windowsHide: true });
        return { code: 'restart_requested' };
    }
    catch {
        return { code: 'windows_restart_failed' };
    }
});
electron_1.ipcMain.handle('diagnostics:export', async (event) => {
    requireMainSender(event);
    try {
        let sessionDiagnostic;
        try {
            const response = await fetch(`${backendUrl}/apple/session-diagnostics`, {
                headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(6000),
            });
            if (response.ok)
                sessionDiagnostic = (0, apple_session_diagnostics_cjs_1.sanitizeSessionDiagnostic)((await response.json())?.apple_session);
        }
        catch { /* A previous backend may only expose runtime diagnostics. */ }
        let raw;
        try {
            const response = await fetch(`${backendUrl}/apple/runtime/diagnostics`, {
                headers: { Authorization: `Bearer ${backendToken}` }, signal: AbortSignal.timeout(6000),
            });
            if (!response.ok)
                throw new Error('Runtime diagnostics unavailable');
            raw = await response.json();
        }
        catch {
            if (!installerDiagnostics.length && !sessionDiagnostic)
                return { saved: false, code: 'diagnostics_unavailable' };
            raw = {};
        }
        const textField = (value) => typeof value === 'string' && /^[A-Za-z0-9_.-]{1,80}$/.test(value) ? value : undefined;
        // Export fixed structural fields only. Never copy raw logs, paths,
        // account IDs, request/response bodies or arbitrary exception messages.
        const data = {
            schema_version: 1, app_version: electron_1.app.getVersion(), platform: process.platform,
            architecture: process.arch, system: textField(raw.system),
            python_version: textField(raw.python_version),
            runtime: { state: textField(raw.runtime?.state), code: textField(raw.runtime?.code) },
            windows_setup: (0, windows_diagnostics_cjs_1.sanitizeWindowsDiagnostics)(raw.windows_setup),
            apple_session: sessionDiagnostic,
            managed_launcher_configured: raw.managed_launcher_configured === true,
            imported_runtime_present: raw.imported_runtime_present === true,
            installer_acquisition: installerDiagnostics.map(apple_installer_cjs_1.sanitizeInstallerDiagnostic),
            apple_package: raw.apple_package ? {
                profile: textField(raw.apple_package.profile), architecture: textField(raw.apple_package.architecture),
                build: raw.apple_package.build === 1109 ? 1109 : undefined,
                libraries: raw.apple_package.libraries === 18 ? 18 : undefined,
            } : null,
        };
        const result = await electron_1.dialog.showSaveDialog(mainWindow, {
            title: localText('Save diagnostic report', '保存诊断报告'),
            defaultPath: path_1.default.join(electron_1.app.getPath('downloads'), 'Qrip-diagnostics.json'),
            filters: [{ name: 'JSON', extensions: ['json'] }],
        });
        if (result.canceled || !result.filePath)
            return { saved: false, code: 'cancelled' };
        fs_1.default.writeFileSync(result.filePath, JSON.stringify(data, null, 2) + '\n', { mode: 0o600 });
        return { saved: true, code: 'diagnostics_saved' };
    }
    catch {
        return { saved: false, code: 'diagnostics_unavailable' };
    }
});
electron_1.ipcMain.handle('open-external', async (_e, url) => {
    // Only allow http/https links — anything else is refused.
    if (typeof url !== 'string' || !/^https?:\/\//i.test(url))
        return;
    await electron_1.shell.openExternal(url);
});
electron_1.ipcMain.handle('app-version', () => electron_1.app.getVersion());
electron_1.app.on('second-instance', () => {
    if (!mainWindow)
        return;
    if (mainWindow.isMinimized())
        mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
});
if (!hasInstanceLock) {
    electron_1.app.quit();
}
else {
    void electron_1.app.whenReady().then(() => {
        startPython();
        createWindow();
    });
}
electron_1.app.on('window-all-closed', () => electron_1.app.quit());
electron_1.app.on('before-quit', event => {
    if (installerAcquisition) {
        event.preventDefault();
        if (waitingForInstallerQuit)
            return;
        waitingForInstallerQuit = true;
        const operation = installerAcquisition;
        operation.cancel();
        // Let Chromium close a partial file and let an in-flight local import
        // release it before the application exits and removes its temp folder.
        void operation.result.finally(() => {
            if (installerAcquisition === operation)
                installerAcquisition = null;
            electron_1.app.quit();
        });
        return;
    }
    stopPython();
});
