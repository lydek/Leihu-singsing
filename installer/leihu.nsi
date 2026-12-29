; 雷虎練唱台 安裝程式
Unicode true
ManifestDPIAware true
!include "MUI2.nsh"
!include "x64.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "nsDialogs.nsh"

!define VERSION "2.4.5.1"
!ifdef TEST_BUILD
  ; 測試版（LEIHU_TEST=1 sh installer/build.sh）：名稱、安裝位置、登錄檔都和正式版不同，兩個可以裝在同一台電腦
  !define APPNAME "雷虎練唱台 測試版"
  !define INSTNAME "LeihuLiantaiTest"
  !define OUTNAME "雷虎練唱台測試版${VERSION}.exe"
!else
  ; fork 的正式版也和原版（雷虎練唱台、LeihuLiantai）分開，不會蓋掉原版。檔名靠 4 段版號就分得出來
  !define APPNAME "雷虎練唱台 Fork 版"
  !define INSTNAME "LeihuLiantaiFork"
  !define OUTNAME "雷虎練唱台${VERSION}.exe"
!endif
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${INSTNAME}"

Name "${APPNAME} ${VERSION}"
OutFile "out\${OUTNAME}"
InstallDir "$LOCALAPPDATA\${INSTNAME}"
InstallDirRegKey HKCU "${REGKEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${APPNAME} ${VERSION}"
VIProductVersion "${VERSION}"
VIAddVersionKey /LANG=1028 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=1028 "FileDescription" "${APPNAME} ${VERSION} 安裝程式"
VIAddVersionKey /LANG=1028 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1028 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1028 "LegalCopyright" "© 2026 雷虎肯茲 (Leihustore)"

!define MUI_ICON "payload\static\icon.ico"
!define MUI_UNICON "payload\static\icon.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "安裝 ${APPNAME} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "雷虎練唱台會把歌曲分成主唱、合音、伴奏，畫出主唱旋律、找到歌詞，讓你調 KEY、放慢速度練唱。$\r$\n$\r$\n安裝時會自動下載 Python、AI 套件與模型，約 3–5 GB；顯示卡記憶體 6 GB 以上時預設再多下載約 1.5 GB 的高品質分離模型（可以取消勾選），依網路速度需要 15–40 分鐘。有 NVIDIA 或支援的 AMD 顯示卡時會自動安裝顯示卡加速版。$\r$\n$\r$\n安裝過程會開啟一個黑色視窗顯示進度，請不要關閉它。"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "開啟雷虎練唱台"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_SHOWREADME "$INSTDIR\使用說明.html"
!define MUI_FINISHPAGE_SHOWREADME_TEXT "閱讀使用說明"

!insertmacro MUI_PAGE_WELCOME
!define MUI_LICENSEPAGE_TEXT_TOP "請閱讀以下聲明。安裝即表示您同意這些內容。"
!define MUI_LICENSEPAGE_TEXT_BOTTOM "同意以上內容請按「我同意」繼續安裝。"
!insertmacro MUI_PAGE_LICENSE "license.txt"
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE DirectoryLeave
!insertmacro MUI_PAGE_DIRECTORY
Page custom HqModelsPage HqModelsLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "TradChinese"
!include "fork.nsh"

Var PS
; HqModels 為 1：安裝時先下載高品質分離模型（靜默安裝、程式內更新不顯示選項頁，照預設）
Var HqModels
Var HqCheck

Function .onInit
  StrCpy $HqModels "1"
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "雷虎練唱台需要 64 位元的 Windows 10 或 11。"
    Abort
  ${EndIf}
  Call FindOldFork
FunctionEnd

Function HqModelsPage
  !insertmacro MUI_HEADER_TEXT "AI 模型" "選擇安裝時要先下載的模型"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateCheckbox} 0 0 100% 24u "先下載高品質分離模型（約 1.5 GB；有 NVIDIA 或支援的 AMD 顯示卡、顯示卡記憶體 6 GB 以上時才下載）"
  Pop $HqCheck
  ${If} $HqModels == "1"
    ${NSD_Check} $HqCheck
  ${EndIf}
  ; 按「上一步」也要記住（leave 只在按「下一步」時執行），回來時才不會又勾回去
  ${NSD_OnBack} HqModelsLeave
  nsDialogs::Show
FunctionEnd

Function HqModelsLeave
  ${NSD_GetState} $HqCheck $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $HqModels "1"
  ${Else}
    StrCpy $HqModels "0"
  ${EndIf}
FunctionEnd

Function FindPowerShell
  ; 32 位元的安裝程式要透過 Sysnative 才能開 64 位元的 PowerShell
  StrCpy $PS "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
  ${IfNot} ${FileExists} "$PS"
    StrCpy $PS "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
  ${EndIf}
FunctionEnd

!macro StopApp DIR
  StrCpy $PS "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
  ${IfNot} ${FileExists} "$PS"
    StrCpy $PS "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
  ${EndIf}
  ; fork（38）：路徑用環境變數傳（子程序會繼承）、用 StartsWith 比對。嵌進單引號字串時路徑含「'」會語法錯誤，
  ; -like 還會把 [ ] 當萬用字元
  System::Call 'kernel32::SetEnvironmentVariable(t "LEIHU_STOP_DIR", t "${DIR}\python\")i'
  nsExec::Exec `"$PS" -NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$env:LEIHU_STOP_DIR, [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force }"`
  Pop $0
  Sleep 1500
!macroend

; 只刪安裝程式自己放的檔案：資料夾可能是手動輸入的、裡面有別的東西。payload 多了檔案時這裡也要加
!macro RemoveProgramFiles
  !insertmacro RemoveCode "python"
  !insertmacro RemoveCode "downloads"
  !insertmacro RemoveCode "static"
  !insertmacro RemoveCode "leihu"
  !insertmacro RemoveCode "setup"
  !insertmacro RemoveCode "bin"
  !insertmacro RemoveCode "__pycache__"
  !insertmacro RemoveCode ".webview"
  !insertmacro RemoveCode ".appwin"
  Delete "$INSTDIR\app.py"
  Delete "$INSTDIR\desktop.py"
  Delete "$INSTDIR\installer.py"
  Delete "$INSTDIR\pipeline.py"
  Delete "$INSTDIR\claude_api.py"
  Delete "$INSTDIR\share.py"
  Delete "$INSTDIR\score_sheet.py"
  Delete "$INSTDIR\hotkeys.py"
  Delete "$INSTDIR\gpu_worker.py"
  Delete "$INSTDIR\exporter.py"
  Delete "$INSTDIR\mms_align.py"
  Delete "$INSTDIR\requirements-win.txt"
  Delete "$INSTDIR\installed.json"
!macroend

; 解除安裝時另外要拿掉的（全新重裝保留模型和紀錄）
!macro RemoveRestOfProgram
  !insertmacro RemoveCode "models"
  !insertmacro RemoveCode "logs"
  Delete "$INSTDIR\版權與使用聲明.txt"
  Delete "$INSTDIR\LICENSE.md"
  Delete "$INSTDIR\使用說明.html"
  Delete "$INSTDIR\VERSION"
  Delete "$INSTDIR\.test-install"
  Delete "$INSTDIR\.copying"
  Delete "$INSTDIR\uninstall.exe"
!macroend

Function LaunchApp
  Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\desktop.py"'
FunctionEnd

Section "Install"
  AddSize 7000000
  Call CheckFolder
  ; 不能裝進已經放了別的東西的資料夾（例如手動輸入 D:\Music）：之後的更新、解除安裝可能刪到裡面的檔案。
  ; 用「瀏覽」選的資料夾會自動加上 ${INSTNAME}；裝過的（含解除安裝時保留歌曲庫的）照常
  ${GetFileName} "$INSTDIR" $1
  ${DirState} "$INSTDIR" $2
  Call OnlyCopying
  ${If} $2 == 1
  ${AndIf} $1 != "${INSTNAME}"
  ${AndIfNot} ${FileExists} "$INSTDIR\VERSION"
  ${AndIfNot} ${FileExists} "$INSTDIR\.test-install"
  ${AndIfNot} ${FileExists} "$INSTDIR\setup\install.ps1"
  ${AndIfNot} ${FileExists} "$INSTDIR\installed.json"
  ${AndIfNot} ${FileExists} "$INSTDIR\.kept-data"
  ${AndIf} $3 != "yes"
    MessageBox MB_ICONSTOP "這個資料夾裡已經有其他檔案：$INSTDIR$\r$\n$\r$\n請選空的資料夾，或按「瀏覽」讓安裝程式建立 ${INSTNAME} 資料夾。" /SD IDOK
    Abort "請選其他安裝位置"
  ${EndIf}
  ; 偵測之前的安裝：完整安裝過 → 問要更新還是全新重裝；裝到一半中斷 → 問要接著修復還是清除重裝
  ; 程式內一鍵更新會用安靜模式（/S）執行：不問，直接選「是」（沿用已下載的套件與模型）
  ${If} ${FileExists} "$INSTDIR\python\python.exe"
    ${If} ${FileExists} "$INSTDIR\installed.json"
      MessageBox MB_YESNOCANCEL|MB_ICONQUESTION "這台電腦已經安裝過雷虎練唱台。$\r$\n$\r$\n「是」：更新（沿用已下載的套件與模型，最快）$\r$\n「否」：全新重裝（清除舊的程式與套件，重新下載）$\r$\n「取消」：不安裝$\r$\n$\r$\n兩種方式都會保留歌曲庫、錄音與設定。" /SD IDYES IDYES keep IDNO wipe
    ${Else}
      MessageBox MB_YESNOCANCEL|MB_ICONEXCLAMATION "偵測到上次安裝沒有完成。$\r$\n$\r$\n「是」：接著安裝，並自動檢查、修復不完整的檔案（建議）$\r$\n「否」：清除上次留下的檔案後全新安裝$\r$\n「取消」：不安裝$\r$\n$\r$\n兩種方式都會保留歌曲庫、錄音與設定。" /SD IDYES IDYES keep IDNO wipe
    ${EndIf}
    Abort "已取消安裝"
  wipe:
    !insertmacro MarkCopying   ; 在 StopApp 前面：寫不進去時練唱台還開著，不會無故關掉
    !insertmacro StopApp "$INSTDIR"
    DetailPrint "清除舊的程式與套件…"
    !insertmacro RemoveProgramFiles
  keep:
  ${EndIf}
  !insertmacro MarkCopying
  !insertmacro StopApp "$INSTDIR"
  ; fork（舊前端已移除）：「更新」不清 static，舊版留下的舊前端要另外刪，不然 /static/index.html 還開得到
  Delete "$INSTDIR\static\index.html"
  Delete "$INSTDIR\static\app.js"
  Delete "$INSTDIR\static\timing.html"   ; 2.4.5 拿掉逐句調整視窗
  ; fork：程式碼資料夾整個換新，這一版改名、拿掉的檔案才不會留著（裡面有歌就留著，見 RemoveCode）
  !insertmacro RemoveCode "leihu"
  ; fork：static\v2\assets 的檔名每版都不同，不先清掉，舊版的會一直累積
  Delete "$INSTDIR\static\v2\assets\*.*"
  SetOutPath "$INSTDIR"
  !insertmacro WriteKind
  !insertmacro CopyProgram   ; fork：放 payload 的檔案，放不進去會停

  DetailPrint "下載並安裝 Python、AI 套件與模型（會開啟一個進度視窗）…"
  Call FindPowerShell
  StrCpy $1 ""
  ${If} $HqModels == "1"
    StrCpy $1 " -HqModels"
  ${EndIf}
  ExecWait '"$PS" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup\install.ps1" -AppDir "$INSTDIR"$1' $0
  ${If} $0 != 0
    ; fork：從程式裡更新時，安裝檔在暫存資料夾，使用者找不到；裝過的電腦有「修復與更新」。
    ; 捷徑修的是最後裝完的那一份：正在裝的就是那個資料夾才叫他用
    ReadRegStr $1 HKCU "${REGKEY}" "InstallLocation"
    ${If} ${FileExists} "$SMPROGRAMS\${APPNAME}\${APPNAME} 修復與更新.lnk"
    ${AndIf} $1 == $INSTDIR
      MessageBox MB_ICONEXCLAMATION "安裝沒有完成，多半是網路中斷，或檔案被防毒、備份程式鎖住。$\r$\n$\r$\n請稍後從開始功能表執行「${APPNAME} 修復與更新」，已下載的部分不會重來。$\r$\n詳細紀錄：$INSTDIR\logs\install.log"
    ${Else}
      MessageBox MB_ICONEXCLAMATION "安裝沒有完成，多半是網路中斷，或檔案被防毒、備份程式鎖住。$\r$\n$\r$\n請稍後重新執行安裝程式，選「是」接著安裝，已下載的部分不會重來。$\r$\n詳細紀錄：$INSTDIR\logs\install.log"
    ${EndIf}
    Abort "安裝沒有完成"
  ${EndIf}

  ; 捷徑
  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\desktop.py"' "$INSTDIR\static\icon.ico" 0
  CreateDirectory "$SMPROGRAMS\${APPNAME}"
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\desktop.py"' "$INSTDIR\static\icon.ico" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME} 修復與更新.lnk" "$PS" '-NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup\install.ps1" -AppDir "$INSTDIR" -Repair' "$INSTDIR\static\icon.ico" 0
  ; 舊版的捷徑名稱：固定裝 NVIDIA 版，AMD 電腦點了會裝錯
  Delete "$SMPROGRAMS\${APPNAME}\${APPNAME} 修復（強制使用顯示卡加速）.lnk"
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME} 修復（強制使用 NVIDIA 顯示卡加速）.lnk" "$PS" '-NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup\install.ps1" -AppDir "$INSTDIR" -Repair -Gpu cu128' "$INSTDIR\static\icon.ico" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME} 修復（強制使用 AMD 顯示卡加速）.lnk" "$PS" '-NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\setup\install.ps1" -AppDir "$INSTDIR" -Repair -Gpu rocm' "$INSTDIR\static\icon.ico" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME} 使用說明.lnk" "$INSTDIR\使用說明.html"
  CreateShortCut "$SMPROGRAMS\${APPNAME}\解除安裝 ${APPNAME}.lnk" "$INSTDIR\uninstall.exe"

  ; 「應用程式」清單中的解除安裝項目
  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${REGKEY}" "Publisher" "雷虎肯茲 (Leihustore)"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\static\icon.ico"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${REGKEY}" "EstimatedSize" 7000000
  ; fork：2.4.3.1 以前和原版同名，更新後只留新名稱的
  !insertmacro RemoveIdentity "雷虎練唱台" "LeihuLiantai"

  ; 安靜模式不會顯示完成頁，裝好直接重新開啟程式
  ${If} ${Silent}
    Call LaunchApp
  ${EndIf}
SectionEnd

Section "Uninstall"
  !insertmacro StopApp "$INSTDIR"
  !insertmacro RemoveIdentity "${APPNAME}" "${INSTNAME}"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "要一併刪除歌曲庫、錄音與設定（含 API 金鑰）嗎？$\r$\n$\r$\n選「否」會保留在：$INSTDIR\library" /SD IDNO IDYES all
    ; 保留歌曲庫：只移除程式
    !insertmacro RemoveProgramFiles
    !insertmacro RemoveRestOfProgram
    Goto done
  all:
    ; 只刪自己的程式和資料（資料夾名稱是預設的也一樣，裡面可能放了別的東西），全空了才移除資料夾
    !insertmacro RemoveProgramFiles
    !insertmacro RemoveRestOfProgram
    !insertmacro RemoveDir "library"
    !insertmacro RemoveDir "setlists"
    ; * 也包含改名保留的 *.bad 和寫到一半的 *.tmp（裡面可能有 API 金鑰）
    Delete "$INSTDIR\config.json*"
    Delete "$INSTDIR\usage.json*"
    Delete "$INSTDIR\setlist.json*"
    Delete "$INSTDIR\ui_prefs.json*"
    Delete "$INSTDIR\queue.json*"
    Delete "$INSTDIR\hotkeys_status.json*"
    Delete "$INSTDIR\.hotkeys_pause"
    Delete "$INSTDIR\.duet_cleaned"
    Delete "$INSTDIR\.hui_fixed"
    Delete "$INSTDIR\.twp_fixed.json*"
    Delete "$INSTDIR\.song_cache.json*"
    Delete "$INSTDIR\spawn.log"
    RMDir "$INSTDIR"
  done:
  !insertmacro KeepData
SectionEnd
