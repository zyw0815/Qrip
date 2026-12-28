// electron-builder afterPack hook — runs after the .app bundle is
// assembled but before the dmg is created. Ad-hoc sign the whole
// bundle so Gatekeeper doesn't reject it outright as "damaged".
// (electron-builder skips signing entirely on CI without a certificate;
// an unsigned bundle triggers the harsher "damaged" error on macOS.)
// Preserve Lima's virtualization entitlement when signing nested tools (#104).
const { execSync, execFileSync } = require('child_process')
const path = require('path')

module.exports = async function afterPack(context) {
  if (context.electronPlatformName === 'win32') {
    const project = context.packager.projectDir
    execFileSync(process.env.QRIP_BUILD_PYTHON || 'python', [
      path.join(project, 'scripts', 'verify-windows-package.py'), '--layout', context.appOutDir,
    ], { cwd: project, stdio: 'inherit', windowsHide: true })
    require(path.join(project, 'scripts', 'windows-install-files.cjs')).writeInventory(context)
    return
  }
  if (context.electronPlatformName !== 'darwin') return
  const appPath = `${context.appOutDir}/${context.packager.appInfo.productFilename}.app`
  execSync(`codesign --force --deep --preserve-metadata=entitlements --sign - "${appPath}"`, { stdio: 'inherit' })
}
