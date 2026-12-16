Unicode true
!include "x64.nsh"
!include "MUI2.nsh"
Name "Freefall Desktop Preview"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Freefall Desktop"
RequestExecutionLevel user
SetCompressor /SOLID lzma
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\FreefallDesktopPreview"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${STAGE}/LICENSE"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "Freefall requires 64-bit Windows."
    Abort
  ${EndIf}
FunctionEnd

Section "Freefall"
  SetOutPath "$INSTDIR"
  File /r "${STAGE}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  SetOutPath "$LOCALAPPDATA\Freefall Desktop"
  CreateShortcut "$SMPROGRAMS\Freefall Desktop.lnk" "$INSTDIR\pythonw.exe" "-I -B -m freefall_desktop"
  WriteRegStr HKCU "${KEY}" "DisplayName" "Freefall Desktop Preview"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\pythonw.exe"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\Freefall Desktop.lnk"
  DeleteRegKey HKCU "${KEY}"
  !include "${MANIFEST}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
