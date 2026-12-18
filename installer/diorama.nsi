[% extends "pyapp.nsi" %]
[# Pynsist の雛形との違い: 管理者の許可なしで自分のフォルダ(%LOCALAPPDATA%\Programs)に入れる、
   日本語、デスクトップのアイコン、最後に開く。
   NSIS に渡る部分には日本語を書かない(makensis は BOM の無いファイルを ANSI として読む)。 #]

[% block modernui %]
RequestExecutionLevel user
!include "MUI2.nsh"
!define MUI_ABORTWARNING
!define MUI_ICON "[[icon]]"
!define MUI_UNICON "[[icon]]"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION open_app
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE [[license_file]]
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Japanese"

Function open_app
  Exec '"$INSTDIR\Python\pythonw.exe" "$INSTDIR\app.py"'
FunctionEnd
[% endblock modernui %]

[# 雛形の super() は script=../app.py をそのまま "$INSTDIR\../app.py" にして壊れるので、自分で作る。 #]
[% block install_shortcuts %]
  SetOutPath "$INSTDIR"
  CreateShortCut "$SMPROGRAMS\Diorama.lnk" "$INSTDIR\Python\pythonw.exe" '"$INSTDIR\app.py"' "$INSTDIR\diorama.ico"
  CreateShortCut "$DESKTOP\Diorama.lnk" "$INSTDIR\Python\pythonw.exe" '"$INSTDIR\app.py"' "$INSTDIR\diorama.ico"
[% endblock install_shortcuts %]

[% block uninstall_files %]
[[ super() ]]
  RMDir /r "$INSTDIR\__pycache__"
[% endblock uninstall_files %]

[% block uninstall_shortcuts %]
[[ super() ]]
  Delete "$DESKTOP\Diorama.lnk"
[% endblock uninstall_shortcuts %]
