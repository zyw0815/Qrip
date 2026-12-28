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
  let index = 0
  for (const [dir, names] of dirs) {
    const target = installPath(dir)
    lines.push('  !insertmacro QripCheckStart "' + target + '" ' + index)
    for (const name of names) {
      const attributes = dirs.has(path.join(dir, name)) ? 16 : 0
      lines.push('  StrCmp $R5 "' + name + '" 0 +2', '  IntCmp $4 ' + attributes + ' qripNext' + index)
    }
    lines.push('  !insertmacro QripCheckEnd ' + index++)
  }
  lines.push('!macroend', '!macro QripRemovePayload')
  for (const file of files) lines.push('  Delete "' + installPath(file) + '"')
  for (const dir of [...dirs.keys()].reverse()) {
    if (dir) lines.push('  RMDir "' + installPath(dir) + '"')
  }
  lines.push('!macroend', '')
  return lines.join('\n')
}

function writeInventory({ appOutDir, packager }) {
  const output = path.join(packager.projectDir, 'python', 'dist', 'windows-install-files.nsh')
  fs.writeFileSync(output, '\uFEFF' + inventory(appOutDir, packager.appInfo.productFilename))
}

module.exports = { inventory, writeInventory }
