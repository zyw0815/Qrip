// electron-builder's default uninstaller recursively deletes the selected folder.
// Compile the shipped files into the uninstaller instead of trusting a writable
// manifest in the user's installation directory (#160).
const fs = require('node:fs')
const path = require('node:path')

function inventory(layout, product) {
  const dirs = new Map()
  const seen = new Set()
  const files = []
  function walk(dir) {
    const children = new Set()
    dirs.set(dir, children)
    for (const entry of fs.readdirSync(path.join(layout, dir), { withFileTypes: true })) {
      const name = entry.name
      // Never interpolate NSIS directives, wildcards or alternate data streams.
      if (/["$<>:|?*\\/\x00-\x1f]/u.test(name) || /[ .]$/.test(name) || entry.isSymbolicLink()) {
        throw new Error('Unsafe Windows payload entry: ' + name)
      }
      children.add(name)
      const rel = path.join(dir, name)
      const key = rel.toLowerCase()
      if (seen.has(key)) throw new Error('Ambiguous Windows payload entry: ' + rel)
      seen.add(key)
      if (entry.isDirectory()) walk(rel)
      else if (entry.isFile()) files.push(rel)
      else throw new Error('Not an ordinary file: ' + rel)
    }
  }
  walk('')
  if (!files.includes(product + '.exe') || !files.includes(path.join('resources', 'app.asar'))) {
    throw new Error('Cannot build an incomplete Windows uninstall inventory')
  }
  // The elevation helper is added after afterPack by NSIS, outside the ASAR.
  if (!dirs.get('resources').has('elevate.exe')) {
    dirs.get('resources').add('elevate.exe')
    files.push(path.join('resources', 'elevate.exe'))
  }
  dirs.get('').add('Uninstall ' + product + '.exe')
  const installPath = rel => '$INSTDIR' + (rel ? '\\' + rel.split(path.sep).join('\\') : '')
  const longest = Math.max(...files.map(f => f.length), ('Uninstall ' + product + '.exe').length)
  if (longest > 254) throw new Error('Windows payload paths are too long')
  const lines = [
    '!define QRIP_DIR_LIMIT ' + (258 - longest),
    '!macro QripCheckFolders',
    ...[...dirs.keys()].map(dir => '  !insertmacro QripCheckFolder "' + installPath(dir) + '"'),
    '!macroend',
    '!macro QripCheckLegacy',
  ]
  // Earlier one-click uninstallers remove the whole tree on upgrade. Refuse to
  // run them over added user files, including files in subfolders.
  const legacyDirs = new Map(dirs)
  const internal = path.join('resources', 'backend', 'qrip-server', '_internal')
  // The pinned 1.3.4 installer shipped attrs 26.1.0. A newer wheel changes
  // its directory name. Accept only those exact legacy metadata entries,
  // never a wildcard and never add them to the new uninstaller (#173).
  const oldAttrs = 'attrs-26.1.0.dist-info'
  const previous = path.join(internal, oldAttrs)
  if (product === 'Qrip' && dirs.has(internal) && !dirs.has(previous)) {
    legacyDirs.set(internal, new Set([...dirs.get(internal), oldAttrs]))
    legacyDirs.set(previous, new Set(['INSTALLER', 'METADATA', 'RECORD', 'WHEEL', 'licenses']))
    legacyDirs.set(path.join(previous, 'licenses'), new Set(['LICENSE']))
  }
  let index = 0
  for (const [dir, names] of legacyDirs) {
    const target = installPath(dir)
    lines.push('  !insertmacro QripCheckStart "' + target + '" ' + index)
    for (const name of names) {
      const attributes = legacyDirs.has(path.join(dir, name)) ? 16 : 0
      lines.push('  StrCmp $R5 "' + name + '" 0 +2', '  IntCmp $4 ' + attributes + ' qripNext' + index)
    }
    lines.push('  !insertmacro QripCheckEnd ' + index++)
  }
  lines.push('!macroend', '!macro QripRemovePayload')
  for (const file of files) {
    // Keep the registered uninstaller available if a locked file needs a retry.
    lines.push('  Delete "' + installPath(file) + '"', '  IfFileExists "' + installPath(file) + '" qripBusy')
  }
  for (const dir of [...dirs.keys()].reverse()) {
    if (dir) lines.push('  RMDir "' + installPath(dir) + '"')
  }
  lines.push('!macroend', '')
  return lines.join('\n')
}

// The builder 24 template dereferences a shell string as a fixed-size buffer.
// On some fresh profiles System.dll exits before the directory wizard opens.
// Use its existing per-user fallback for new installs and its original HKCU
// lookup on upgrades. Never patch the shared node_modules checkout (#160).
function stageTemplates(projectDir) {
  const source = path.join(path.dirname(require.resolve('app-builder-lib/package.json')), 'templates', 'nsis')
  const target = path.join(projectDir, 'python', 'dist', 'nsis-templates')
  const original = fs.readFileSync(path.join(source, 'multiUser.nsh'), 'utf8').replace(/\r\n/g, '\n')
  const hash = require('node:crypto').createHash('sha256').update(original).digest('hex')
  if (hash !== 'afa9046492317e72e79e022cdb1f42edba4687ea605300bfc01c002f3106201c') {
    throw new Error('Review the new electron-builder per-user installer template before packaging')
  }
  const template = original.replace(/System::Store S[\s\S]*?System::Store L/, '# Keep the current user Programs folder.')
  fs.cpSync(source, target, { recursive: true })
  fs.writeFileSync(path.join(target, 'multiUser.nsh'), template)
}

function writeInventory({ appOutDir, packager }) {
  stageTemplates(packager.projectDir)
  const output = path.join(packager.projectDir, 'python', 'dist', 'windows-install-files.nsh')
  // !cd (unlike !include) expects the build host's native separators.
  const templates = path.join('${PROJECT_DIR}', 'python', 'dist', 'nsis-templates')
  fs.writeFileSync(output, '\uFEFF!cd "' + templates + '"\n' + inventory(appOutDir, packager.appInfo.productFilename))
}

module.exports = { inventory, writeInventory }
