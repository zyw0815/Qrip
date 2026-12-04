"use strict";
var __importDefault = (this && this.__importDefault) || function (mod) {
    return (mod && mod.__esModule) ? mod : { "default": mod };
};
Object.defineProperty(exports, "__esModule", { value: true });
exports.INSTALLER_SHA256 = exports.INSTALLER_BYTES = exports.INSTALLER_PAGE = void 0;
exports.isInstallerSource = isInstallerSource;
exports.isInstallerDownloadSource = isInstallerDownloadSource;
exports.verifyInstaller = verifyInstaller;
exports.acquireInstaller = acquireInstaller;
const fs_1 = __importDefault(require("fs"));
const path_1 = __importDefault(require("path"));
const crypto_1 = require("crypto");
// Pin the complete reviewed bundle, not a short-lived CDN URL or a filename
// supplied by the website. Native libraries receive a second check in Python (#105).
exports.INSTALLER_PAGE = 'https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/';
exports.INSTALLER_BYTES = 87748418;
exports.INSTALLER_SHA256 = '5be907af370a7f6bd73344e646dcfebe2e64c2da3b9ad71192110c91950f3f67';
// Observed as APKMirror's signed file redirect. Do not trust every R2 tenant.
const INSTALLER_CDN = 'eb5e7388c3df147b74dd2379b7cf8323.r2.cloudflarestorage.com';
function isInstallerSource(value) {
    try {
        const url = new URL(value);
        return url.protocol === 'https:' && !url.username && !url.password && !url.port &&
            (url.hostname === 'apkmirror.com' || url.hostname.endsWith('.apkmirror.com'));
    }
    catch {
        return false;
    }
}
function isInstallerDownloadSource(value) {
    if (isInstallerSource(value))
        return true;
    try {
        const url = new URL(value);
        return url.protocol === 'https:' && !url.username && !url.password && !url.port && url.hostname === INSTALLER_CDN;
    }
    catch {
        return false;
    }
}
async function verifyInstaller(file) {
    const stat = await fs_1.default.promises.lstat(file);
    if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== exports.INSTALLER_BYTES)
        return false;
    const digest = (0, crypto_1.createHash)('sha256');
    const fd = fs_1.default.openSync(file, fs_1.default.constants.O_RDONLY | (fs_1.default.constants.O_NOFOLLOW || 0));
    const input = fs_1.default.createReadStream(file, { fd, autoClose: true });
    for await (const chunk of input)
        digest.update(chunk);
    return digest.digest('hex') === exports.INSTALLER_SHA256;
}
function acquireInstaller(options) {
    const { window, status } = options;
    const contents = window.webContents;
    const session = contents.session;
    const directory = fs_1.default.mkdtempSync(path_1.default.join(options.tempRoot, 'qrip-apple-installer-'));
    fs_1.default.chmodSync(directory, 0o700);
    const file = path_1.default.join(directory, 'AppleMusic-1109.apkm');
    let item = null;
    let downloading = false;
    let processing = false;
    let aborted = false;
    let settled = false;
    let failure = '';
    let resolve;
    const result = new Promise(done => { resolve = done; });
    const finish = async (code) => {
        if (settled)
            return;
        settled = true;
        clearTimeout(deadline);
        session.removeListener('will-download', onDownload);
        // A remote beforeunload handler must not retain an unguarded window after
        // this operation has settled. All transfer/import work has unwound here.
        if (!window.isDestroyed())
            window.destroy();
        await session.clearStorageData().catch(() => { });
        await fs_1.default.promises.rm(directory, { recursive: true, force: true }).catch(() => { });
        status(code === 'installer_ready' || code === 'cancelled' ? { state: 'idle' } : { state: 'failed', code });
        resolve({ code });
    };
    const cancel = (code = 'cancelled') => {
        if (settled)
            return;
        aborted = true;
        if (code !== 'cancelled')
            failure = code;
        if (downloading && item)
            item.cancel();
        // Chromium owns an open file during transfer. Its done event, or the
        // verifier/importer's unwind, is the point at which cleanup is safe.
        else if (!processing)
            void finish(failure || 'cancelled');
    };
    const onDownload = (event, candidate, origin) => {
        const urls = candidate.getURLChain();
        const bytes = candidate.getTotalBytes();
        if (settled || aborted || item || origin !== contents || !urls.length ||
            !urls.every(isInstallerDownloadSource) || !/\.apkm$/i.test(candidate.getFilename()) ||
            (bytes !== 0 && bytes !== exports.INSTALLER_BYTES)) {
            event.preventDefault();
            // An unrelated download must never be imported or use an OS save dialog.
            if (!item && !settled)
                void finish('invalid_installer');
            return;
        }
        item = candidate;
        downloading = true;
        candidate.setSavePath(file);
        status({ state: 'downloading', received: 0, total: exports.INSTALLER_BYTES });
        candidate.on('updated', (_event, state) => {
            if (settled || aborted)
                return;
            const received = candidate.getReceivedBytes();
            if (received > exports.INSTALLER_BYTES || state === 'interrupted') {
                cancel(received > exports.INSTALLER_BYTES ? 'invalid_installer' : 'installer_download_failed');
            }
            else
                status({ state: 'downloading', received, total: exports.INSTALLER_BYTES });
        });
        candidate.once('done', async (_event, state) => {
            downloading = false;
            if (settled)
                return;
            if (aborted || state !== 'completed') {
                await finish(failure || (aborted || state === 'cancelled' ? 'cancelled' : 'installer_download_failed'));
                return;
            }
            processing = true;
            let code = 'invalid_installer';
            try {
                status({ state: 'verifying' });
                if (await verifyInstaller(file) && !aborted) {
                    status({ state: 'importing' });
                    code = 'installer_import_failed';
                    if (await options.importPackage(file) && !aborted) {
                        status({ state: 'preparing' });
                        if (await options.prepare())
                            code = 'installer_ready';
                    }
                }
            }
            catch { /* Only fixed error codes cross IPC; no CDN tokens or local paths. */ }
            finally {
                processing = false;
                await finish(aborted ? failure || 'cancelled' : code);
            }
        });
    };
    const deadline = setTimeout(() => cancel('installer_download_failed'), 15 * 60 * 1000);
    session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    session.setPermissionCheckHandler(() => false);
    session.on('will-download', onDownload);
    contents.on('will-navigate', (event, url) => { if (!isInstallerDownloadSource(url))
        event.preventDefault(); });
    contents.on('will-redirect', (event, url, _inPlace, isMainFrame) => {
        if (!isInstallerDownloadSource(url)) {
            event.preventDefault();
            if (isMainFrame)
                cancel('installer_download_failed');
        }
    });
    contents.on('will-attach-webview', event => event.preventDefault());
    contents.setWindowOpenHandler(({ url }) => {
        if (isInstallerDownloadSource(url))
            void window.loadURL(url).catch(() => { });
        return { action: 'deny' };
    });
    contents.on('did-fail-load', (_event, code, _description, _url, isMainFrame) => {
        // A navigation converted to a file download normally reports ERR_ABORTED.
        if (isMainFrame && code !== -3 && !item)
            cancel('installer_load_failed');
    });
    contents.on('render-process-gone', () => cancel('installer_load_failed'));
    window.on('closed', () => cancel());
    status({ state: 'browsing' });
    void window.loadURL(exports.INSTALLER_PAGE).catch(() => { if (!item)
        cancel('installer_load_failed'); });
    return { result, cancel: () => cancel(), focus: () => { if (!window.isDestroyed()) {
            window.show();
            window.focus();
        } } };
}
