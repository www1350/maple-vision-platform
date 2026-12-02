Unicode true
RequestExecutionLevel user
Name "Maple Vision 离线预览"
Caption "Maple Vision 离线预览安装"
OutFile "MapleVision-Offline-Setup.exe"
SetCompressor zlib
CRCCheck force
AllowSkipFiles off
ShowInstDetails show
!include "MUI2.nsh"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"

Section "首次离线安装"
  SetShellVarContext current
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "install-engine.exe"
  File "carrier.zip"
  ; CreateShortCut takes its working directory from $OUTDIR. Assign the
  ; variable only: SetOutPath would create the final program directory.
  StrCpy $OUTDIR "$LOCALAPPDATA\MapleVision-Offline-Preview"
  ClearErrors
  CreateShortCut "$PLUGINSDIR\entry.lnk" "$OUTDIR\打开 Maple Vision.cmd"
  IfErrors bad_shortcut
  SetOutPath "$PLUGINSDIR"
  ClearErrors
  ExecWait '"$PLUGINSDIR\install-engine.exe"' $0
  IfErrors failed
  StrCmp $0 0 done
  StrCmp $0 2 collision
  StrCmp $0 6 bad_shortcut
  Goto failed
  collision:
    StrCpy $1 "无法首次安装。已有程序、开始菜单快捷方式或此版本的用户数据需要保留。请从原位置打开已有程序。"
    Goto stop
  bad_shortcut:
    StrCpy $0 6
    StrCpy $1 "快捷方式建立失败。如果程序已经安装，可以直接双击 $LOCALAPPDATA\MapleVision-Offline-Preview 内的“打开 Maple Vision.cmd”。已有数据保留。"
    Goto stop
  failed:
    StrCpy $0 3
    StrCpy $1 "离线安装失败。请检查本地用户目录和可用空间。已有程序、用户数据及本次暂存目录保留。"
  stop:
    DetailPrint "$1"
    MessageBox MB_OK|MB_ICONSTOP "$1" /SD IDOK
    SetErrorLevel $0
    Abort
  done:
    DetailPrint "请从开始菜单打开“Maple Vision 离线预览”。"
    SetErrorLevel 0
SectionEnd
