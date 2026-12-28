# Keep the directory page, but replace electron-builder 24's substring-based
# suffix check with an exact destination and validation before uninstall (#160).
!ifndef allowToChangeInstallationDirectory
  !error "Qrip requires the assisted directory chooser"
!endif
!undef allowToChangeInstallationDirectory
!include "${PROJECT_DIR}\python\dist\windows-install-files.nsh"

!macro customInstallMode
  StrCpy $isForceCurrentInstall "1"
!macroend

!macro QripCheckFolder FOLDER
  StrCpy $4 "${FOLDER}"
  System::Call 'kernel32::GetFileAttributesW(w r4) i.r4 ?e'
  Pop $5
  ${If} $4 == -1
    # Missing folders are normal; access denied is not.
    StrCmp $5 2 +2
    StrCmp $5 3 0 qripUnsafe
  ${Else}
    IntOp $4 $4 & 0x410
    IntCmp $4 16 +2
    Goto qripUnsafe
  ${EndIf}
!macroend

!macro QripCheckAncestors
  StrCpy $3 $INSTDIR
  qripAncestor:
    StrCpy $1 $3 1 -1
    StrCmp $1 "." qripUnsafe
    StrCmp $1 " " qripUnsafe
    !insertmacro QripCheckFolder "$3"
    ${GetParent} "$3" $3
    StrLen $1 $3
    IntCmp $1 3 0 0 qripAncestor
!macroend

!ifdef BUILD_UNINSTALLER
  # Stock un.atomicRMDir and un.restoreFiles are unused with customRemoveFiles.
  !pragma warning disable 6010
  !macro customRemoveFiles
    ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" "InstallLocation"
    StrCmp $0 "" qripUnsafe
    StrCmp $0 $INSTDIR 0 qripUnsafe
    !insertmacro QripCheckAncestors
    !insertmacro QripCheckFolders
    SetOutPath "$TEMP"
    !insertmacro QripRemovePayload
    Delete "$INSTDIR\${UNINSTALL_FILENAME}"
    IfFileExists "$INSTDIR\${UNINSTALL_FILENAME}" qripBusy
    RMDir "$INSTDIR"
    Goto qripRemoved
    qripBusy:
      MessageBox MB_ICONSTOP|MB_OK "$(QripBusy)" /SD IDOK
      SetErrorLevel 2
      Quit
    qripUnsafe:
      MessageBox MB_ICONSTOP|MB_OK "$(QripUnsafe)" /SD IDOK
      SetErrorLevel 2
      Abort
    qripRemoved:
  !macroend
!else
  Var QripExisting
  Var QripChoice
  Var QripProblem

  !macro QripCheckStart DIR ID
    !insertmacro QripCheckFolder "${DIR}"
    StrCmp $4 -1 qripMissing${ID}
    ClearErrors
    FindFirst $R4 $R5 "${DIR}\*"
    IfErrors qripOccupied
    qripLoop${ID}:
    StrCmp $R5 "" qripDone${ID}
    StrCmp $R5 "." qripNext${ID}
    StrCmp $R5 ".." qripNext${ID}
    StrCpy $4 "${DIR}\$R5"
    System::Call 'kernel32::GetFileAttributesW(w r4) i.r4'
    IntOp $4 $4 & 0x410
  !macroend

  !macro QripCheckEnd ID
    FindClose $R4
    Goto qripOccupied
    qripNext${ID}:
      FindNext $R4 $R5
      Goto qripLoop${ID}
    qripDone${ID}:
      FindClose $R4
    qripMissing${ID}:
  !macroend

  !macro preInit
    # NSIS has already parsed the final /D= argument, including Unicode and
    # spaces. Save it before electron-builder sets the per-user default.
    StrCpy $QripChoice $INSTDIR
  !macroend

  !macro customInit
    # Preserve the one-click installer's per-user scope and registry identity.
    ${If} ${isForAllUsers}
      MessageBox MB_ICONSTOP|MB_OK "$(QripUser)" /SD IDOK
      SetErrorLevel 2
      Quit
    ${EndIf}
    StrCpy $hasPerMachineInstallation "0"
    !insertmacro setInstallModePerUser
    ReadRegStr $QripExisting HKCU "${INSTALL_REGISTRY_KEY}" "InstallLocation"
    StrCmp $QripChoice "" +2
    StrCpy $INSTDIR $QripChoice
    StrCpy $QripChoice $INSTDIR
    ${If} ${Silent}
    ${OrIf} ${isUpdated}
      Call QripValidate
      ${If} $QripProblem != ""
        MessageBox MB_ICONSTOP|MB_OK "$QripProblem" /SD IDOK
        SetErrorLevel 2
        Quit
      ${EndIf}
    ${EndIf}
  !macroend

  !macro customPageAfterChangeDir
    !define MUI_DIRECTORYPAGE_VARIABLE $QripChoice
    !define MUI_DIRECTORYPAGE_TEXT_TOP "$(QripLocation)"
    !define MUI_PAGE_CUSTOMFUNCTION_PRE QripDirectoryPre
    !define MUI_PAGE_CUSTOMFUNCTION_SHOW QripDirectoryShow
    !define MUI_PAGE_CUSTOMFUNCTION_LEAVE QripDirectoryLeave
    !insertmacro MUI_PAGE_DIRECTORY

    Function QripDirectoryPre
      ${If} ${isUpdated}
        Abort
      ${EndIf}
    FunctionEnd

    Function QripDirectoryShow
      # A manual upgrade can still be cancelled, but must not move the app.
      ${If} $QripExisting != ""
        EnableWindow $mui.DirectoryPage.Directory 0
        EnableWindow $mui.DirectoryPage.BrowseButton 0
        SendMessage $mui.DirectoryPage.Text ${WM_SETTEXT} 0 "STR:$(QripReuse)"
      ${EndIf}
    FunctionEnd

    Function QripDirectoryLeave
      # NSIS can publish DirVar after Leave, so read the visible edit control.
      StrCpy $0 $mui.DirectoryPage.Directory
      System::Call 'user32::GetWindowTextW(p r0, w .r1, i ${NSIS_MAX_STRLEN}) i.r2'
      StrCpy $INSTDIR $1
      Call QripValidate
      ${If} $QripProblem != ""
        MessageBox MB_ICONSTOP|MB_OK "$QripProblem"
        Abort
      ${EndIf}
    FunctionEnd
  !macroend

  !macro customInstall
    WriteRegDWORD HKCU "${INSTALL_REGISTRY_KEY}" "QripSelectiveUninstall" 1
  !macroend
!endif

!macro customHeader
  !ifdef BUILD_UNINSTALLER
    LangString QripBusy ${LANG_ENGLISH} "Could not remove an application file. Close Qrip, check file permissions and run the uninstaller again."
    LangString QripBusy ${LANG_SIMPCHINESE} "有程序文件无法删除。请关闭 Qrip，检查文件权限后重新运行卸载程序。"
  !endif
  LangString QripUnsafe ${LANG_ENGLISH} "Choose a dedicated local folder, not a drive root, Windows directory, link or app data folder. Check the path length."
  LangString QripUnsafe ${LANG_SIMPCHINESE} "请选择本机专用文件夹，不能使用盘符根目录、系统目录、链接或应用数据目录。请检查路径长度。"
  !ifndef BUILD_UNINSTALLER
    LangString QripLocation ${LANG_ENGLISH} "Choose an empty folder for the application. Music downloads, account settings and the Apple Music environment are stored separately. Updates reuse this location."
    LangString QripLocation ${LANG_SIMPCHINESE} "请选择空文件夹安装应用。歌曲下载目录、账号设置及 Apple Music 运行环境独立存放，不会随安装目录迁移。更新将沿用此位置。"
    LangString QripReuse ${LANG_ENGLISH} "Qrip will update in its current folder. To move the application, uninstall it first. Your account, downloads and runtime are stored separately."
    LangString QripReuse ${LANG_SIMPCHINESE} "更新将沿用当前安装目录。若需更改位置，请先卸载应用。账号、下载内容和运行环境独立存放。"
    LangString QripUser ${LANG_ENGLISH} "Install Qrip for the current user only."
    LangString QripUser ${LANG_SIMPCHINESE} "请仅为当前用户安装 Qrip。"
    LangString QripOccupied ${LANG_ENGLISH} "This folder contains other files or a different installation. Choose an empty folder. For an update, move personal files out of the old app folder first."
    LangString QripOccupied ${LANG_SIMPCHINESE} "此目录包含其他文件或安装。请选择空文件夹。若为更新，请先将个人文件移出原应用目录。"
    LangString QripWrite ${LANG_ENGLISH} "Cannot write to this folder. Check the drive and folder permissions or choose another location."
    LangString QripWrite ${LANG_SIMPCHINESE} "无法写入此文件夹。请检查磁盘和目录权限，或选择其他位置。"
    LangString QripSpace ${LANG_ENGLISH} "Not enough free space for Qrip. Free up space or select another drive."
    LangString QripSpace ${LANG_SIMPCHINESE} "磁盘空间不足。请释放空间或选择其他磁盘。"

    Function QripValidate
      StrCpy $QripProblem "$(QripUnsafe)"
      StrLen $1 $INSTDIR
      IntCmp $1 3 qripUnsafe qripUnsafe
      IntCmp $1 ${QRIP_DIR_LIMIT} 0 0 qripUnsafe
      StrCpy $0 $INSTDIR 2 1
      StrCmp $0 ":\" 0 qripUnsafe
      StrCpy $0 $INSTDIR 3
      System::Call 'kernel32::GetDriveTypeW(w r0) i.r1'
      StrCmp $1 3 +2
      StrCmp $1 2 0 qripUnsafe
      StrCpy $0 $INSTDIR "" 3
      System::Call 'shlwapi::StrPBrkW(w r0, w "*?<>|:/") p.r1'
      StrCmp $1 0 0 qripUnsafe
      # Unlike the NSIS command, the Win32 call normalizes missing paths too.
      StrCpy $2 $INSTDIR
      System::Call 'kernel32::GetFullPathNameW(w r2, i ${NSIS_MAX_STRLEN}, w .r0, p 0) i.r1'
      StrCmp $1 0 qripUnsafe
      IntCmp $1 ${NSIS_MAX_STRLEN} qripUnsafe 0 qripUnsafe
      StrCmp $0 $INSTDIR 0 qripUnsafe
      StrCpy $2 "$WINDIR"
      System::Call 'shlwapi::PathIsPrefixW(w r2, w r0) i.r1'
      StrCmp $1 0 0 qripUnsafe
      StrCpy $2 "$APPDATA"
      System::Call 'shlwapi::PathIsPrefixW(w r2, w r0) i.r1'
      StrCmp $1 0 0 qripUnsafe
      StrCpy $2 "$LOCALAPPDATA\${PRODUCT_FILENAME}"
      System::Call 'shlwapi::PathIsPrefixW(w r2, w r0) i.r1'
      StrCmp $1 0 0 qripUnsafe
      StrCmp $INSTDIR "$PROFILE" qripUnsafe
      StrCmp $INSTDIR "$PROGRAMFILES" qripUnsafe
      StrCmp $INSTDIR "$PROGRAMFILES64" qripUnsafe
      StrCmp $INSTDIR "$LOCALAPPDATA" qripUnsafe
      StrCmp $INSTDIR "$APPDATA" qripUnsafe

      # Reject junctions in the chosen path and the existing package tree.
      !insertmacro QripCheckAncestors

      ReadRegStr $0 HKCU "${UNINSTALL_REGISTRY_KEY}" "UninstallString"
      ${If} $QripExisting == ""
        StrCmp $0 "" 0 qripOccupied
        !insertmacro QripCheckStart "$INSTDIR" empty
        !insertmacro QripCheckEnd empty
      ${Else}
        StrCmp $QripExisting $INSTDIR 0 qripOccupied
        Push $0
        Call GetInQuotes
        Pop $1
        StrCmp $1 "$INSTDIR\${UNINSTALL_FILENAME}" 0 qripOccupied
        IfFileExists "$INSTDIR\${APP_EXECUTABLE_FILENAME}" 0 qripOccupied
        IfFileExists "$INSTDIR\resources\app.asar" 0 qripOccupied
        IfFileExists "$INSTDIR\${UNINSTALL_FILENAME}" 0 qripOccupied
        !insertmacro QripCheckFolders
        ReadRegDWORD $1 HKCU "${INSTALL_REGISTRY_KEY}" "QripSelectiveUninstall"
        ${If} $1 != 1
          !insertmacro QripCheckLegacy
        ${EndIf}
      ${EndIf}

      StrCpy $QripProblem "$(QripWrite)"
      ClearErrors
      CreateDirectory "$INSTDIR"
      IfErrors qripUnsafe
      GetTempFileName $1 "$INSTDIR"
      IfErrors qripUnsafe
      Delete "$1"
      IfErrors qripUnsafe
      ClearErrors
      ${DriveSpace} "$INSTDIR" "/D=F /S=K" $2
      IfErrors qripUnsafe
      StrCmp $2 "" qripUnsafe
      StrCpy $QripProblem "$(QripSpace)"
      System::Int64Op $2 < ${APP_64_UNPACKED_SIZE}
      Pop $2
      StrCmp $2 1 qripUnsafe
      StrCpy $QripProblem ""
      Return
      qripOccupied:
        StrCpy $QripProblem "$(QripOccupied)"
      qripUnsafe:
    FunctionEnd
  !endif
!macroend
