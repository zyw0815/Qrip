const path = require('path')
const { execFileSync } = require('child_process')
module.exports = async function beforePack(context) {
  if (context.electronPlatformName !== 'win32') return
  const project = context.packager.projectDir
  execFileSync(process.env.QRIP_BUILD_PYTHON || 'python', [
    path.join(project, 'scripts', 'verify-windows-package.py'),
    '--runtime', path.join(project, 'python', 'dist', 'apple-runtime-windows'),
  ], { cwd: project, stdio: 'inherit', windowsHide: true })
}
