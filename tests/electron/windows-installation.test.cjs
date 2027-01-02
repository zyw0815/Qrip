const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { inventory, writeInventory } = require('../../scripts/windows-install-files.cjs')
const { build } = require('../../package.json')
const root = path.join(__dirname, '..', '..')
const nsis = fs.readFileSync(path.join(root, build.nsis.include), 'utf8')

function layout(t, product = 'Qrip') {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'qrip-nsis-'))
  t.after(() => fs.rmSync(base, { recursive: true, force: true }))
  const dir = path.join(base, '音乐 工具', product)
  fs.mkdirSync(path.join(dir, 'resources', '后端 程序'), { recursive: true })
  for (const rel of [product + '.exe', 'resources/app.asar', 'resources/后端 程序/runtime.dll']) {
    fs.writeFileSync(path.join(dir, rel), 'app')
  }
  return dir
}

test('assisted Windows setup keeps the public install identity and per-user scope', () => {
  // makensis.exe resolves relative includes with Win32 backslashes only.
  assert.ok(nsis.includes('!include "' + '$' + '{PROJECT_DIR}\\python\\dist\\windows-install-files.nsh"'))
  assert.equal(build.appId, 'com.qrip.app')
  assert.equal(build.productName, 'Qrip')
  assert.equal(build.win.target, 'nsis')
  assert.equal(build.nsis.oneClick, false)
  assert.equal(build.nsis.allowToChangeInstallationDirectory, true)
  assert.equal(build.nsis.perMachine, false)
  assert.equal(build.nsis.allowElevation, false)
  assert.equal(build.nsis.deleteAppDataOnUninstall, false)
  assert.deepEqual(build.nsis.installerLanguages, ['en_US', 'zh_CN'])
  assert.match(nsis, /!insertmacro setInstallModePerUser/)
  assert.match(nsis, /StrCpy \$isForceCurrentInstall "1"/)
  assert.match(nsis, /!define MUI_DIRECTORYPAGE_VARIABLE \$QripChoice/)
  assert.match(nsis, /!insertmacro MUI_PAGE_DIRECTORY/)
  assert.match(nsis, /QripDirectoryShow[\s\S]+EnableWindow \$mui\.DirectoryPage\.BrowseButton 0/)
  assert.match(nsis, /QripDirectoryLeave[\s\S]+GetWindowTextW[\s\S]+Call QripValidate/)
  assert.doesNotMatch(nsis, /StrContains|StrCpy \$INSTDIR "\$INSTDIR\\/)
})

test('validation runs before interactive and silent changes, including legacy upgrades', () => {
  const init = nsis.split('!macro customInit')[1].split('!macroend')[0]
  assert.match(nsis, /!macro preInit[\s\S]+StrCpy \$QripChoice \$INSTDIR[\s\S]+!macro customInit/)
  assert.match(init, /setInstallModePerUser[\s\S]+StrCmp \$QripChoice "" \+2\s+StrCpy \$INSTDIR \$QripChoice/)
  assert.doesNotMatch(nsis, /GetCommandLineW|StrStrIW|lstrcpynW/)
  assert.match(init, /ReadRegStr \$QripExisting HKCU "\$\{INSTALL_REGISTRY_KEY\}" "InstallLocation"/)
  assert.match(init, /\$\{Silent\}[\s\S]+\$\{isUpdated\}[\s\S]+Call QripValidate[\s\S]+SetErrorLevel 2[\s\S]+Quit/)
  for (const check of ['GetDriveTypeW', 'GetFullPathNameW', 'PathIsPrefixW', 'QripCheckAncestors',
    'GetTempFileName', 'DriveSpace', 'APP_64_UNPACKED_SIZE', 'QRIP_DIR_LIMIT']) {
    assert.ok(nsis.includes(check), check)
  }
  assert.match(nsis, /GetFullPathNameW[^\n]+\n\s+StrCmp \$1 0 qripUnsafe\s+IntCmp \$1 \$\{NSIS_MAX_STRLEN\} qripUnsafe 0 qripUnsafe/)
  assert.match(nsis, /IntCmp \$1 3 qripUnsafe qripUnsafe/)
  assert.match(nsis, /StrCmp \$QripExisting \$INSTDIR 0 qripOccupied/)
  assert.match(nsis, /Call GetInQuotes[\s\S]+UNINSTALL_FILENAME[\s\S]+QripCheckLegacy/)
  assert.match(nsis, /!insertmacro QripCheckStart "\$INSTDIR" empty\s+!insertmacro QripCheckEnd empty/)
  assert.doesNotMatch(nsis, /RMDir\s+\/r\b|Delete\s+[^"\n]*"[^"\n]*[*?]/i)
  for (const key of ['QripUnsafe', 'QripReuse', 'QripOccupied', 'QripWrite', 'QripSpace', 'QripLocation']) {
    for (const lang of ['ENGLISH', 'SIMPCHINESE']) assert.ok(nsis.includes('LangString ' + key + ' $' + '{LANG_' + lang + '}'))
  }
})

test('setup stages its per-user default without changing the installed builder', t => {
  const appOutDir = layout(t)
  const projectDir = path.dirname(appOutDir)
  const source = path.join(path.dirname(require.resolve('app-builder-lib/package.json')), 'templates', 'nsis', 'multiUser.nsh')
  const original = fs.readFileSync(source, 'utf8')
  writeInventory({ appOutDir, packager: { projectDir, appInfo: { productFilename: 'Qrip' } } })
  const staged = fs.readFileSync(path.join(projectDir, 'python', 'dist', 'nsis-templates', 'multiUser.nsh'), 'utf8')
  const header = fs.readFileSync(path.join(projectDir, 'python', 'dist', 'windows-install-files.nsh'), 'utf8')
  assert.ok(header.startsWith('\uFEFF!cd "' + path.join('${PROJECT_DIR}', 'python', 'dist', 'nsis-templates') + '"'))
  assert.match(staged, /ReadRegStr \$perUserInstallationFolder HKCU .* InstallLocation/)
  assert.ok(staged.includes('$LocalAppData\\Programs'))
  assert.doesNotMatch(staged, /System::Store S|\*\$2\(&w/)
  assert.equal(fs.readFileSync(source, 'utf8'), original)
})

test('packaged inventory covers Unicode paths and experimental names without guessing a directory depth', t => {
  const product = 'Qrip Windows Experiment'
  const appOutDir = layout(t, product)
  const projectDir = path.dirname(appOutDir)
  fs.mkdirSync(path.join(projectDir, 'python', 'dist'), { recursive: true })
  writeInventory({ appOutDir, packager: { projectDir, appInfo: { productFilename: product } } })
  const script = fs.readFileSync(path.join(projectDir, 'python', 'dist', 'windows-install-files.nsh'), 'utf8')
  assert.equal(script.charCodeAt(0), 0xfeff)
  assert.ok(script.includes('Delete "$INSTDIR\\Qrip Windows Experiment.exe"'))
  assert.ok(script.includes('Delete "$INSTDIR\\resources\\后端 程序\\runtime.dll"'))
  assert.ok(script.includes('StrCmp $R5 "Uninstall Qrip Windows Experiment.exe"'))
  assert.ok(script.includes('StrCmp $R5 "后端 程序" 0 +2\n  IntCmp $4 16 qripNext'))
  assert.ok(script.includes('StrCmp $R5 "runtime.dll" 0 +2\n  IntCmp $4 0 qripNext'))
  const limit = Number(script.match(/QRIP_DIR_LIMIT (\d+)/)[1])
  assert.equal(limit + '\\Uninstall Qrip Windows Experiment.exe'.length, 259)
  assert.doesNotMatch(script, /RMDir\s+\/r\b/i)
})

test('selective uninstall leaves unrelated downloads and settings even inside package subdirectories', t => {
  const dir = layout(t)
  const script = inventory(dir, 'Qrip').split('!macro QripRemovePayload\n')[1].split('!macroend')[0]
  // Simulate only the emitted literal NSIS instructions. No native installer,
  // user profiles, registry or Windows privileges are needed for this check.
  for (const name of ['resources/elevate.exe', '歌曲.flac', 'resources/后端 程序/settings.toml']) {
    fs.writeFileSync(path.join(dir, name), name)
  }
  assert.match(nsis, /qripBusy:\s+MessageBox .*QripBusy.*\s+SetErrorLevel 2\s+Quit/)
  assert.ok(script.includes('IfFileExists "$INSTDIR\\resources\\app.asar" qripBusy'))
  for (const instruction of script.trim().split('\n')) {
    if (instruction.trim().startsWith('IfFileExists ')) {
      const guard = instruction.trim().match(/^IfFileExists "\$INSTDIR\\([^"*?]+)" qripBusy$/)
      assert.ok(guard && !fs.existsSync(path.join(dir, ...guard[1].split('\\'))), instruction)
      continue
    }
    const match = instruction.trim().match(/^(Delete|RMDir) "\$INSTDIR\\([^"*?]+)"$/)
    assert.ok(match, instruction)
    const file = path.join(dir, ...match[2].split('\\'))
    assert.ok(file.startsWith(dir + path.sep))
    if (match[1] === 'Delete') fs.unlinkSync(file)
    else if (!fs.readdirSync(file).length) fs.rmdirSync(file)
  }
  for (const rel of ['歌曲.flac', 'resources/后端 程序/settings.toml']) {
    assert.equal(fs.readFileSync(path.join(dir, rel), 'utf8'), rel)
  }
  for (const rel of ['Qrip.exe', 'resources/后端 程序/runtime.dll', 'resources/elevate.exe']) {
    assert.equal(fs.existsSync(path.join(dir, rel)), false)
  }
})

test('inventory fails closed for missing app data, links, and NSIS interpolation in filenames', t => {
  const dir = layout(t)
  assert.throws(() => inventory(dir, 'Other'), /incomplete/)
  const bad = path.join(dir, '$TEMP')
  fs.writeFileSync(bad, '')
  assert.throws(() => inventory(dir, 'Qrip'), /Unsafe/)
  fs.unlinkSync(bad)
  const link = path.join(dir, 'external')
  fs.symlinkSync(path.join(dir, 'resources'), link, 'junction')
  assert.throws(() => inventory(dir, 'Qrip'), /Unsafe/)
})

test('an attrs version change admits only the exact old metadata for legacy validation (#173)', t => {
  const dir = layout(t)
  const current = path.join(dir, 'resources/backend/qrip-server/_internal/attrs-26.2.0.dist-info')
  fs.mkdirSync(current, { recursive: true })
  fs.writeFileSync(path.join(current, 'METADATA'), 'current')
  const [checks, removal] = inventory(dir, 'Qrip').split('!macro QripRemovePayload')
  assert.match(checks, /StrCmp \$R5 "attrs-26\.1\.0\.dist-info" 0 \+2\n  IntCmp \$4 16 qripNext/)
  const old = checks.split('!insertmacro QripCheckStart ').filter(section => section.includes('attrs-26.1.0.dist-info\\licenses"'))
  assert.equal(old.length, 1)
  assert.match(old[0], /StrCmp \$R5 "LICENSE" 0 \+2\n  IntCmp \$4 0 qripNext/)
  assert.doesNotMatch(old[0], /extra\.flac|\*|\.\.\\/)
  assert.doesNotMatch(removal, /attrs-26\.1\.0/)
  assert.match(removal, /attrs-26\.2\.0/)
})
