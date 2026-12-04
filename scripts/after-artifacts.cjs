// Audit the embedded NSIS application, not merely the staging directory.
const path = require('path')
const { execFileSync } = require('child_process')
module.exports = async function afterAllArtifactBuild(context) {
  const project = path.resolve(__dirname, '..')
  for (const artifact of context.artifactPaths.filter(file => file.endsWith('.exe'))) {
    execFileSync(process.env.QRIP_BUILD_PYTHON || 'python', [
      path.join(project, 'scripts', 'verify-windows-package.py'),
      '--installer', artifact, '--sevenzip', require('7zip-bin').path7za,
      '--evidence', artifact + '.audit.json',
    ], { cwd: project, stdio: 'inherit', windowsHide: true })
  }
  return []
}
