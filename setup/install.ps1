# 雷虎練唱台 安裝：準備獨立的 Python，再交給 installer.py 安裝套件與模型。
param([Parameter(Mandatory=$true)][string]$AppDir, [switch]$Repair, [string]$Gpu = "", [switch]$HqModels)
$ErrorActionPreference = "Continue"   # 外部程式寫到 stderr 不算錯誤；自己檢查結束代碼
$ProgressPreference = "SilentlyContinue"   # 關掉進度列，Invoke-WebRequest 會快很多
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Host.UI.RawUI.WindowTitle = "雷虎練唱台 Fork 安裝中…（請勿關閉）"
New-Item -ItemType Directory -Force -Path "$AppDir\logs" | Out-Null
$log = "$AppDir\logs\install.log"
function Say($m) { Write-Host $m; Add-Content -LiteralPath $log -Value $m -Encoding UTF8 }

function Get-File($url, $out) {
  # -OutFile 遇到含 [ ] 的路徑會失敗（跳脫也沒用）：先下載到暫存資料夾，再用 -LiteralPath 搬過去
  $part = Join-Path $env:TEMP ("leihu-dl-" + [guid]::NewGuid().ToString("N"))
  for ($i = 1; $i -le 3; $i++) {
    try {
      Invoke-WebRequest -Uri $url -OutFile $part -UseBasicParsing -ErrorAction Stop
      Move-Item -LiteralPath $part -Destination $out -Force -ErrorAction Stop
      return
    }
    catch {
      Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue   # fork（2.3.6 審查）：不留半個暫存檔
      Say "  下載失敗（第 $i 次）：$($_.Exception.Message)"; Start-Sleep -Seconds 3
    }
  }
  throw "無法下載 $url"
}

# Python 安裝檔固定版本，下載後核對 SHA-256（O14）：下載不完整或被換掉就重下，兩次都不對就停止安裝
$PyZipUrl = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
$PyZipSha = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"
function Get-Python($out) {
  for ($i = 1; $i -le 2; $i++) {
    Get-File $PyZipUrl $out
    if ((Get-FileHash -LiteralPath $out -Algorithm SHA256).Hash -eq $PyZipSha) { return }
    Say "  Python 安裝檔檢查碼不符（下載不完整或被換掉），重新下載…"
    Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
  }
  throw "Python 安裝檔檢查碼不符，請確認網路連線後重新執行安裝程式"
}

# 解壓用 .NET，不用 Expand-Archive：它的目的資料夾遇 [ ] 會解錯地方；從 PowerShell 7 開出來時
# 還會載到 PS7 的模組而直接失敗
function Expand-Python($zip, $dir) {
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $archive = [IO.Compression.ZipFile]::OpenRead($zip)
  try {
    foreach ($entry in $archive.Entries) {
      if (-not $entry.Name) { continue }   # 資料夾項目
      $out = [IO.Path]::Combine($dir, $entry.FullName)
      [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($out))
      [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $out, $true)
    }
  } finally { $archive.Dispose() }
}

# 資料夾裡有沒有歌（有人把歌曲庫放進來接用過）；看不到裡面就當作有
function Test-Songs($dir) {
  try { return [bool](Get-ChildItem -LiteralPath $dir -Recurse -Force -Filter meta.json -ErrorAction Stop | Select-Object -First 1) }
  catch { return $true }
}

# get-pip.py 會被直接執行：釘住 pypa/get-pip 的 commit（2026-11-03 版，2026-11-21 下載核對過），核對 SHA-256 才執行
$GetPipUrl = "https://raw.githubusercontent.com/pypa/get-pip/c7135ee10cd1b1fcb8fbf63d5d0004885cba7aa4/public/get-pip.py"
$GetPipSha = "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98"
function Get-GetPip($out) {
  for ($i = 1; $i -le 2; $i++) {
    Get-File $GetPipUrl $out
    if ((Get-FileHash -LiteralPath $out -Algorithm SHA256).Hash -eq $GetPipSha) { return }
    Say "  get-pip.py 檢查碼不符（下載不完整或被換掉），重新下載…"
    Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
  }
  throw "get-pip.py 檢查碼不符，請確認網路連線後重新執行安裝程式"
}

try {
  Say ""
  Say "雷虎練唱台 安裝程式"
  Say "========================================"
  # fork：安裝檔放程式檔放到一半就中斷（斷電、強制關機）：這裡沒有程式檔可以補，要重新執行安裝檔
  if (Test-Path -LiteralPath (Join-Path $AppDir ".copying")) {
    Say "上次更新到一半中斷了，程式檔不完整，這裡修不好。"
    Say "請重新下載安裝檔再裝一次。歌曲庫、錄音和設定都還在。"
    if ($Repair) { Read-Host "按 Enter 關閉" }
    exit 1
  }
  # 關掉正在執行的雷虎練唱台，避免檔案被鎖住
  Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith("$AppDir\python\", [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  $py = Join-Path $AppDir "python\python.exe"
  if (Test-Path -LiteralPath $py) {
    # 上次安裝中斷時 Python 可能只解壓縮了一半：能執行才沿用，不能就整個重下
    & $py -c "import sys, zipfile, json, ssl" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
      Say "偵測到不完整的 Python（可能是上次安裝中斷），清除後重新下載…"
      # 裡面有歌就不整個刪：只拿掉 python.exe，下面重新解壓縮會蓋掉其他的
      if (Test-Songs (Join-Path $AppDir "python")) { Remove-Item -LiteralPath $py -Force -ErrorAction SilentlyContinue }
      else { Remove-Item -LiteralPath (Join-Path $AppDir "python") -Recurse -Force -ErrorAction SilentlyContinue }
    }
  }
  if (-not (Test-Path -LiteralPath $py)) {
    Say "下載 Python 3.11（約 11 MB）…"
    $tmp = Join-Path $env:TEMP "leihu-python.zip"
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    Get-Python $tmp
    try { Expand-Python $tmp (Join-Path $AppDir "python") }
    catch {   # 壓縮檔下載不完整：重下一次。解到一半的不用刪，再解一次會蓋掉（資料夾裡可能有歌）
      Say "  Python 壓縮檔損壞，重新下載…"
      Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
      Get-Python $tmp
      Expand-Python $tmp (Join-Path $AppDir "python")
    }
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath $py)) { throw "Python 解壓縮失敗" }
    # 讓這份 Python 能安裝套件，並找得到程式本體（上一層資料夾）
    Set-Content -LiteralPath (Join-Path $AppDir "python\python311._pth") -Encoding ASCII -Value @(
      "python311.zip", ".", "Lib\site-packages", "..", "import site")
  }
  $pipOk = $false
  & $py -m pip --version 2>&1 | Out-Null
  $pipOk = ($LASTEXITCODE -eq 0)
  if (-not $pipOk) {
    Say "安裝 pip…"
    $gp = Join-Path $AppDir "python\get-pip.py"
    Get-GetPip $gp
    & $py $gp --no-warn-script-location 2>&1 | ForEach-Object { "$_" } | Add-Content -LiteralPath $log -Encoding UTF8
    if ($LASTEXITCODE -ne 0) { throw "pip 安裝失敗" }
  }
  chcp 65001 > $null
  $env:PYTHONIOENCODING = "utf-8"
  $args2 = @((Join-Path $AppDir "installer.py"))
  if ($Repair) { $args2 += @("--repair", "--launch", "--pause") }
  if ($Gpu) { $args2 += @("--gpu=$Gpu") }
  if ($HqModels) { $args2 += @("--hq-models") }   # 安裝頁勾了「先下載高品質分離模型」
  & $py @args2
  exit $LASTEXITCODE
}
catch {
  Say ""
  Say "安裝沒有完成：$($_.Exception.Message)"
  Say "請確認網路連線後重新執行安裝程式。紀錄在 $log"
  if ($Repair) { Read-Host "按 Enter 關閉" }
  exit 1
}
