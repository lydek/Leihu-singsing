; fork：和原版、測試版分開安裝。獨立一個檔案，同步原版時 leihu.nsi 才不會衝突
!include "TextFunc.nsh"
!include "WordFunc.nsh"

!define UNINSTALLKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall"
!ifdef TEST_BUILD
  !define KIND "test"
!else
  !define KIND "fork"
!endif

; 拿掉一種版本的捷徑和解除安裝項目，只在登錄檔記的就是這個資料夾時：指到別處的是另一份安裝的，不能動
!macro RemoveIdentity NAME KEY
  ReadRegStr $0 HKCU "${UNINSTALLKEY}\${KEY}" "InstallLocation"
  ${If} $0 == $INSTDIR
    Delete "$DESKTOP\${NAME}.lnk"
    Delete "$SMPROGRAMS\${NAME}\*.lnk"
    RMDir "$SMPROGRAMS\${NAME}"
    DeleteRegKey HKCU "${UNINSTALLKEY}\${KEY}"
  ${EndIf}
!macroend

; 遞迴刪除一個資料夾。裡面放著另一份練唱台（desktop.py）就整個留著。不用 RMDir /r：它會順著連結（mklink /J）刪到對面，
; rd 只拿掉連結。路徑用環境變數加 /v:on 傳，名稱裡有 % & ^ 也不會被 cmd 解讀
!macro RemoveDir DIR
  ${If} ${FileExists} "$INSTDIR\${DIR}"
    System::Call 'kernel32::SetEnvironmentVariable(t "LEIHU_DIR", t "$INSTDIR\${DIR}")i'
    nsExec::Exec `"$SYSDIR\cmd.exe" /d /v:on /c dir /s /b /a-d "!LEIHU_DIR!\desktop.py" >nul 2>nul && exit 9 || rd /s /q "!LEIHU_DIR!"`
    Pop $0
    ${If} $0 == 9
      MessageBox MB_ICONINFORMATION "這個資料夾裡還有另一份雷虎練唱台，所以留著：$INSTDIR\${DIR}" /SD IDOK
    ${EndIf}
  ${EndIf}
!macroend

; $6＝資料夾裡會被使用、解除安裝時會刪的歌曲庫、模型、歌單、設定現在的樣子：每個檔案和資料夾的名稱、建立時間，加上檔案的大小、修改時間，
; 算成一個值。換成別的、裡面多了錄音、改過歌詞都會不一樣。都沒有是 none，讀不到是空的。
; 不比資料夾的修改時間：Windows 會晚一點才更新，沒人動過也會不一樣（多了、少了檔案從名稱就看得出來）
!macro DataPrint
  System::Call 'kernel32::SetEnvironmentVariable(t "LEIHU_DIR", t "$INSTDIR")i'
  nsExec::ExecToStack `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$$ErrorActionPreference = 'Stop'; Set-Location -LiteralPath $$env:LEIHU_DIR; $$n = 'library', 'models', 'setlists', 'setlist.json', 'config.json', 'ui_prefs.json' | Where-Object { Test-Path -LiteralPath $$_ }; if (!$$n) { [Console]::Write('none'); exit }; $$t = @(Get-Item -LiteralPath $$n -Force) + @(Get-ChildItem -LiteralPath $$n -Recurse -Force | Sort-Object FullName); $$s = ($$t | ForEach-Object { $$_.FullName; $$_.CreationTimeUtc.Ticks; if (!$$_.PSIsContainer) { $$_.Length; $$_.LastWriteTimeUtc.Ticks } }) -join '|'; [Console]::Write([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($$s))))"`
  Pop $0
  Pop $6
  ${If} $0 != 0
    StrCpy $6 ""
  ${EndIf}
!macroend

; 解除安裝最後：有留下來的資料就記下來，之後才裝得回同一個資料夾
!macro KeepData
  !insertmacro DataPrint
  ${If} $6 != ""
  ${AndIf} $6 != "none"
    FileOpen $0 "$INSTDIR\.kept-data" w
    FileWrite $0 "${INSTNAME} $6"
    FileClose $0
  ${EndIf}
!macroend

; 標記或版號寫不進去、刪不掉就停：裝下去會認錯是哪一種
Function StopOnError
  ${If} ${Errors}
    MessageBox MB_ICONSTOP "寫不進安裝資料夾，檔案可能被其他程式開著：$INSTDIR$\r$\n$\r$\n關掉相關程式後再裝一次。" /SD IDOK
    Abort "安裝沒有完成"
  ${EndIf}
FunctionEnd

; 最先寫標記和版號，裝到一半中斷時，下次才認得出是哪一種、可以接著裝。標記要在版號前面：只有版號會被當成正式版
!macro WriteKind
  ClearErrors
!ifdef TEST_BUILD
  ; 測試版標記：程式看到它就不做程式內更新（更新會裝上正式版的安裝檔，寫正式版的登錄檔與捷徑）
  FileOpen $0 "$INSTDIR\.test-install" w
  FileWrite $0 "${APPNAME} ${VERSION}"
  FileClose $0
!else
  Delete "$INSTDIR\.test-install"   ; 只剩標記的測試版資料夾
!endif
  Call StopOnError
  File "payload\VERSION"
  Call StopOnError
  Delete "$INSTDIR\.kept-data"
!macroend

; $3＝外層的另一份練唱台，沒有就是空的
Function FindOuter
  StrCpy $3 ""
  StrCpy $4 $INSTDIR
  ${DoUntil} $4 == ""
    ${GetParent} "$4" $4
    ${If} $4 != ""
    ${AndIf} ${FileExists} "$4\desktop.py"
      StrCpy $3 $4
    ${EndIf}
  ${Loop}
FunctionEnd

; $3＝資料夾裡裝的是哪一種：new（沒有程式，例如解除安裝後留下的歌曲庫）、orig（原版）、fork、test、bad（看不出來）。
; 只看 VERSION 的段數（原版 3 段、fork 4 段）和測試版標記；不看 leihu 資料夾：原版蓋過 fork 時不會清掉它
Function FolderKind
  StrCpy $3 "bad"
  ${IfNot} ${FileExists} "$INSTDIR\VERSION"
    ${IfNot} ${FileExists} "$INSTDIR\desktop.py"
    ${AndIfNot} ${FileExists} "$INSTDIR\app.py"
    ${AndIfNot} ${FileExists} "$INSTDIR\setup\install.ps1"
    ${AndIfNot} ${FileExists} "$INSTDIR\python\python.exe"
    ${AndIfNot} ${FileExists} "$INSTDIR\installed.json"
      StrCpy $3 "new"
    ${EndIf}
    Return
  ${EndIf}
  ClearErrors
  FileOpen $4 "$INSTDIR\VERSION" r
  ${If} ${Errors}
    Return
  ${EndIf}
  FileRead $4 $5
  ClearErrors
  FileRead $4 $6
  ${IfNot} ${Errors}   ; 還有第二行
    FileClose $4
    Return
  ${EndIf}
  FileClose $4
  ${TrimNewLines} "$5" $5
  ${StrFilter} "$5" "1" "." "" $6   ; 只留數字和點：和原本不同就是壞掉
  ${If} $5 == ""
  ${OrIf} $5 != $6
    Return
  ${EndIf}
  ${WordFind} "$5" "." "E#" $6
  ${If} ${Errors}
    Return
  ${EndIf}
  StrCpy $7 ""   ; 段數不算連續和頭尾的點：重新組起來要和原本一樣
  ${For} $8 1 $6
    ${WordFind} "$5" "." "+$8" $9
    StrCpy $7 "$7.$9"
  ${Next}
  ${If} $7 != ".$5"
    Return
  ${EndIf}
  ${If} $6 == 3
    StrCpy $3 "orig"
  ${ElseIf} $6 == 4
    StrCpy $3 "fork"
    ${If} ${FileExists} "$INSTDIR\.test-install"
      StrCpy $3 "test"   ; 標記的版號不同也算：正式版裝進測試版資料夾過，要讓測試版裝回去修好
    ${EndIf}
  ${EndIf}
FunctionEnd

; 只裝進沒有程式的資料夾或同一種版本，不然會蓋掉別的版本，捷徑和解除安裝也會指錯。$3＝不能裝的原因，空的＝可以裝
Function FolderBlocked
  Call FolderKind
  ${If} $3 == "new"
    Call FindOuter
    ${If} $3 != ""
      StrCpy $3 "這個位置在另一份雷虎練唱台的資料夾裡，那一份解除安裝時會連這裡一起刪掉：$3$\r$\n$\r$\n請選其他資料夾。"
    ${Else}
      ; 可能是原版搬到這裡的，或設定檔記著原版歌曲庫的位置：裝進去會兩邊共用。只認自己解除安裝時留下、之後沒變過的
      ${DirState} "$INSTDIR" $0
      ${If} $0 == 1
        !insertmacro DataPrint
        ${If} $6 != "none"
          StrCpy $5 ""
          FileOpen $0 "$INSTDIR\.kept-data" r
          FileRead $0 $5
          FileClose $0
          ${If} $6 == ""
          ${OrIf} $5 != "${INSTNAME} $6"
            StrCpy $3 "這個資料夾裡已經有歌曲庫、模型、歌單或設定，看不出是誰的，另一份練唱台可能正在用：$INSTDIR$\r$\n$\r$\n請選其他資料夾。要用裡面的歌，裝好後再把 library 複製過去。"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${ElseIf} $3 == "${KIND}"
    StrCpy $3 ""
  ${ElseIf} $3 == "orig"
    StrCpy $3 "這個資料夾裝的是原版的雷虎練唱台，裝進去會蓋掉它：$INSTDIR$\r$\n$\r$\n請選其他資料夾。"
  ${ElseIf} $3 == "fork"
    StrCpy $3 "這個資料夾裝的是雷虎練唱台 Fork 版，裝進去會蓋掉它：$INSTDIR$\r$\n$\r$\n請選其他資料夾。"
  ${ElseIf} $3 == "test"
    StrCpy $3 "這個資料夾裝的是雷虎練唱台 測試版，裝進去會蓋掉它：$INSTDIR$\r$\n$\r$\n請選其他資料夾。"
  ${Else}
    StrCpy $3 "看不出這個資料夾裝的是哪一種雷虎練唱台（VERSION 檔不見或壞掉）：$INSTDIR$\r$\n$\r$\n請選其他資料夾。裡面的歌在 library 資料夾，裝好後可以複製過去。"
  ${EndIf}
FunctionEnd

; 選資料夾頁按「下一步」：不能裝就留在這一頁重選
Function DirectoryLeave
  Call FolderBlocked
  ${If} $3 != ""
    MessageBox MB_ICONSTOP "$3"
    Abort
  ${EndIf}
  ; 從舊版一鍵更新來的會留在原版的預設資料夾，登錄檔也記著它
  ${If} $INSTDIR == "$LOCALAPPDATA\LeihuLiantai"
    MessageBox MB_YESNO|MB_ICONQUESTION "這是原版雷虎練唱台的預設資料夾，之後安裝原版會蓋掉這裡的程式。$\r$\n$\r$\n「是」：改裝到 $LOCALAPPDATA\${INSTNAME}，和原版分開。歌曲庫和設定留在這裡，裝好後要自己複製過去（說明頁「可以和原版一起裝嗎？」）$\r$\n「否」：照樣裝在這裡（不會安裝原版的話選這個）" IDNO stay
    StrCpy $INSTDIR "$LOCALAPPDATA\${INSTNAME}"
    ${NSD_SetText} $mui.DirectoryPage.Directory "$INSTDIR"
    Abort
  stay:
  ${EndIf}
FunctionEnd

; 安裝一開始再擋一次：安靜模式沒有選資料夾頁
Function CheckFolder
  Call FolderBlocked
  ${If} $3 != ""
    MessageBox MB_ICONSTOP "$3" /SD IDOK
    Abort "請選其他安裝位置"
  ${EndIf}
FunctionEnd

; 2.4.3.1 以前登記在原版的名稱下。第一次換新名稱時先指到那裡，不然會另外裝一份、歌曲庫是空的
Function FindOldFork
!ifndef TEST_BUILD
  ReadRegStr $0 HKCU "${REGKEY}" "InstallLocation"
  ReadRegStr $1 HKCU "${UNINSTALLKEY}\LeihuLiantai" "InstallLocation"
  System::Call 'kernel32::GetCommandLine()t.r2'   ; $CMDLINE 沒有 /D=
  ${WordFind} "$2" " /D=" "E+1" $2
  ${If} ${Errors}   ; 沒有用 /D= 指定資料夾
  ${AndIf} $0 == ""
  ${AndIf} $1 != ""
    StrCpy $INSTDIR $1
    Call FolderKind
    ${If} $3 != "fork"
      StrCpy $INSTDIR "$LOCALAPPDATA\${INSTNAME}"
    ${EndIf}
  ${EndIf}
!endif
FunctionEnd
