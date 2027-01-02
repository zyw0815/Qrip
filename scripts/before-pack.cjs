const path = require('path')
const { execFileSync } = require('child_process')
module.exports = async function beforePack(context) {
  const project = context.packager.projectDir
  if (context.electronPlatformName === 'win32') {
    execFileSync(process.env.QRIP_BUILD_PYTHON || 'python', [
      path.join(project, 'scripts', 'verify-windows-package.py'),
      '--runtime', path.join(project, 'python', 'dist', 'apple-runtime-windows'),
    ], { cwd: project, stdio: 'inherit', windowsHide: true })
  }
  execFileSync(process.execPath, [path.join(project, 'scripts', 'build-update-helper.cjs'),
    context.electronPlatformName], { cwd: project, stdio: 'inherit', windowsHide: true })
}
