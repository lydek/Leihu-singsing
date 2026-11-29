# 審查問題追蹤：2.3.5.1（`origin/refactor`）

- 審查對象：`origin/refactor`（224355d）相對 `upstream/main`（6ee0964）。所有 `path:line` 都指 224355d。
- 來源：兩輪審查（每輪各一次 Codex CLI 覆核），加上使用者提供的一份靜態覆核。該覆核的主張逐項查過才併入，不成立的列在文末。
- 狀態欄：`待修`、`修復中`、`已修`（附 commit）、`不修`（附理由）。
- 修法都是建議，尚未實作、也未驗證。
- 「來源」欄：`refactor` 是本分支新增；`上游` 是 `upstream/main` 就有；`fork` 是本 fork 較早加的功能。

## 建議修復順序

1. H1
2. F1、B1
3. M1、M2、N1、R1

## 總表

| ID | 嚴重度 | 來源 | 問題 | 狀態 |
|---|---|---|---|---|
| [H1](#h1) | 高 | refactor | 歌曲開頭的錄音被拒絕並丟失 | 已修（f85073d） |
| [F1](#f1) | 中 | refactor | 離線時分離品質無聲降級 | 待修 |
| [B1](#b1) | 中 | 上游 | 搬移歌曲庫靜默漏檔 | 待修 |
| [M1](#m1) | 中 | 上游 | 改完歌詞時間馬上切歌，修改遺失 | 待修 |
| [M2](#m2) | 中 | 上游 | 錄音中切歌，錄音存到另一首 | 待修 |
| [M3](#m3) | 中 | 上游 | 評分排在佇列最後，5 分鐘後顯示失敗 | 待修 |
| [N1](#n1) | 中 | 上游 | 辨識完成蓋掉等待期間儲存的手動歌詞 | 待修 |
| [L6](#l6) | 中 | 上游 | 解除安裝或重裝刪掉不相干的檔案 | 待修 |
| [R1](#r1) | 中 | 上游 | 子程序死掉時錯誤訊息遺失，CPU 備援不觸發 | 待修 |
| [R2](#r2) | 中低 | 上游 | 等子程序啟動或空位時，停止和暫停無效 | 待修 |
| [L4](#l4) | 中低 | 上游 | 極小的 `.xlsx` 吃光記憶體 | 待修 |
| [N4](#n4) | 中低 | refactor | 移調要等整個重新處理工作做完 | 待修 |
| [B4](#b4) | 中低 | 上游 | 取消的預先下載重開後又自動下載 | 待修 |
| [B5](#b5) | 中低 | 上游 | 等預先下載的鎖時，停止和暫停無效 | 待修 |
| [B7](#b7) | 中低 | 上游 | 隨機埠下次找不到，開出第二份伺服器 | 待修 |
| [F2](#f2) | 低 | refactor | `*.bad` 備份檔沒被 `.gitignore` 忽略 | 待修 |
| [F3](#f3) | 低 | 上游 | `setlist.json` 內容是 `[]` 時回 500 | 待修 |
| [F4](#f4) | 低 | refactor | push 到 `refactor` 不跑測試 | 待修 |
| [F5](#f5) | 低 | refactor | CPU 備援沿用高品質參數 | 待修 |
| [F6](#f6) | 低 | refactor | 預先下載期間搬移歌曲庫會失敗 | 待修 |
| [F7](#f7) | 低 | refactor | core 用 `exec` 載入，沒有模組邊界 | 待修 |
| [F8](#f8) | 低 | refactor | CI 不跑 `ruff` | 待修 |
| [B2](#b2) | 低 | 上游 | 設定檔讀改寫沒有共用鎖 | 待修 |
| [B3](#b3) | 低 | fork | 不同 `LIANTAI_DATA` 誤共用伺服器 | 待修 |
| [B6](#b6) | 低 | 上游 | 安裝檢查失敗仍回成功 | 待修 |
| [L1](#l1) | 低 | 上游 | 排隊中的匯出撞同一檔名 | 待修 |
| [L2](#l2) | 低 | 上游 | Claude 建議回寫蓋掉重新評分 | 待修 |
| [L3](#l3) | 低 | 上游 | CSV 歌單公式注入 | 待修 |
| [L5](#l5) | 低 | 上游 | Windows 上 ffmpeg 錯誤訊息遺失 | 待修 |
| [L7](#l7) | 低 | 上游 | 安裝路徑含 `[ ]` 時 `install.ps1` 失效 | 待修 |
| [L8](#l8) | 低 | refactor | 契約快照測試在 CI 不跑 | 待修 |
| [N2](#n2) | 低 | refactor | 換歌曲庫後，排隊工作跑到新庫 | 待修 |
| [N3](#n3) | 低 | 上游 | `shutdown` 漏掉啟動中的子程序 | 待修 |
| [R3](#r3) | 低 | 上游 | 壞掉的歷史歌單或 `.xlsx` 回 500 | 待修 |

## 高

### H1

**歌曲開頭的錄音被拒絕並丟失**（refactor，f8195cb 引入）

- 位置：`leihu/web/takes.py:35`；`static/app.js:3021`、`:3027`、`:3086`
- 觸發：位置 0 直接錄音、A-B 循環的 A 在開頭、錄音中跳回開頭。
- 影響：前端送 `start=-0.060`，後端回 400。錄音只在瀏覽器記憶體，唱完才看到錯誤，無法重送。
- 修法：後端接受小幅負值，下限 `start >= -0.5`。前端最小值是 `-0.09`（`cur()` 不小於 0，`speed` 上限 1.5）。不要改成前端夾到 0，對齊會偏移。
- 驗收：加回歸測試，`start=-0.09` 要成功。現有 `tests/test_errors.py:127` 的 `start="-1"` 仍要被拒（下限不能寫成 `>= -1`）。
- 下游：`pipeline.py:1809`、`:1873` 和 `share.py:92` 已會裁掉超出範圍的索引，接受負值不需另改（讀碼）。
- 驗證：瀏覽器實跑重現（假音源代替麥克風）；讀碼確認。
- 修復（f85073d，分支 `claude/fix-h1-take-start`）：下限改 `-0.5`，加 `-0.060`、`-0.090` 回歸測試。`pytest` 482 passed、1 deselected。合成音訊跑過 `score_take`、`vocal_track`（音高分析用替身）。沒用瀏覽器和麥克風複測。

## 中

### F1

**離線時分離品質無聲降級**（refactor）

- 位置：`leihu/core/separation.py:376`、`:382`；`leihu/core/process.py:30-31`
- 觸發：模型設定檔缺少或和釘住版本不同，且連不到 GitHub raw 和 jsDelivr。
- 影響：先刪檔才下載。下載失敗退回聲像分離（DSP），重新處理時覆蓋原本較好的分軌。`live_light` 可能被清掉，之後不再自動補做高品質。
- 同類位置：`leihu/core/separation.py:400`（`ensure_model`）在小檔大小對、內容不符時也是先刪再抓。模型下載失敗（含標準模型備援也失敗）同樣走到 `:1003` 退回 DSP。
- 修法：兩處都要新檔下載成功才取代舊檔；下載失敗不要退回 DSP；結果是 `dsp` 時不可清 `live_light`。
- 驗證：刪檔加丟錯實跑重現；整條控制流程用替身確認；沒處理真實音訊。

### B1

**搬移歌曲庫靜默漏檔**（上游）

- 位置：`pipeline.py:2167-2175`
- 觸發：`os.walk` 列舉失敗，或 `stat()` 丟 `OSError`。
- 影響：核對只比漏掉後的清單，仍回報成功。使用者再刪舊位置就永久遺失。
- 修法：任何列舉或 `stat` 失敗就中止搬移，保留舊設定。
- 驗證：記憶體重現（`stat` 失敗仍回成功）。

### M1

**改完歌詞時間 700 ms 內切歌，修改遺失**（上游）

- 位置：`static/app.js:1951-1952`；`leihu/web/lyrics.py:130-133`
- 觸發：按「這句對準」或拖時間軸後馬上切歌。
- 影響：原歌的修改沒存。另一首歌被寫回自己的歌詞，來源由 `whisper` 變 `manual`，畫面顯示「歌詞已儲存」。
- 修法：排程時就記下歌曲 ID 和歌詞內容；`openSong` 先送出待存內容。
- 驗證：瀏覽器實跑重現。

### M2

**錄音中切歌，錄音存到另一首**（上游）

- 位置：`static/app.js:3013-3030`、`:3082`
- 觸發：錄音中切歌。
- 影響：上傳時才讀 `S.song.id`，演唱掛到另一首並用它的旋律評分。
- 相關：`static/app.js:3085` 評分完呼叫 `refreshTakes(res.id)`，期間切過歌就會用新歌的 ID 去查舊歌的錄音（`:3168`），跳出錯誤（讀碼）。
- 修法：開始錄音時把歌曲 ID 記在錄音物件上，上傳用它；評分完若目前歌曲已換，不選取該錄音。
- 驗證：實跑 8 次中 3 次存錯（很小的測試歌曲庫；實際比例沒量）。

### M3

**評分排在佇列最後，5 分鐘後顯示失敗**（上游）

- 位置：`leihu/core/jobs.py:375-397`；`pipeline.py:1601`；`leihu/web/background.py:247`
- 觸發：佇列有很多首時錄音或匯出。
- 影響：超過 300 秒顯示「評分沒有完成」，工作其實還在排隊。此時關程式，評分工作丟失（錄音 WAV／JSON 仍在）。
- 修法：失敗訊息改依工作實際狀態判斷；評分可考慮插到長工作前面。
- 驗證：直接呼叫 `Jobs._next` 實跑重現；沒跑真的分離。

### N1

**辨識完成蓋掉等待期間儲存的手動歌詞**（上游）

- 位置：`pipeline.py:1423`、`:1430`、`:1436`；`leihu/web/lyrics.py:133`
- 觸發：辨識進行中貼上或修正歌詞並儲存。
- 影響：保護名單沒有 `manual`。辨識成功會覆蓋；品質不佳會清空。
- 修法：保護「工作開始後才儲存」的版本。只把 `manual` 加進名單可能讓使用者主動重新辨識失效，改之前要先確認。
- 驗證：用假辨識結果執行 `step_lyrics` 重現。

### L6

**解除安裝或重裝刪掉不相干的檔案**（上游；refactor 多了 `leihu` 等刪除目標）

- 位置：`installer/leihu.nsi:105-115`、`:171-191`
- 觸發：安裝路徑手動輸入成已有檔案的資料夾（用「瀏覽」按鈕不會）。
- 影響：解除安裝或全新重裝可能遞迴刪除使用者自己的檔案，無法復原。
- 修法：拒絕裝到非空且沒有安裝標記的資料夾；解除安裝只刪自己裝的項目。
- 嚴重度歧異：Codex 評高，第二輪 session 評低。
- 驗證：只讀碼，沒建安裝檔實測。

### R1

**子程序死掉時錯誤訊息遺失，CPU 備援不觸發**（上游；第 7 批的錯誤摘要和備援因此被繞過）

- 位置：`gpu_worker.py:304`、`:309`、`:645-648`、`:664-665`、`:766`
- 觸發：子程序在 `import pipeline` 時失敗，或工作途中直接結束。
- 影響：
  - `serve()` 在 `import pipeline` 前就送 `hello`，`_spawn` 誤判啟動成功。
  - `Pool.call` 的 `send`、`recv` 沒接 `EOFError`、`OSError`，走不到 `:664-665` 的結束代碼和原因。
  - 拋出的不是 `WorkerFailed`，`:766` 的 CPU 備援不觸發。
  - `import` 失敗時，`leihu-spawn-*.txt` 留在暫存目錄。
- 修法：`hello` 移到初始化完成之後；`Pool.call` 接住 `send`、`recv` 的例外，等行程結束後回報代碼和 `_exit_reason`。`import` 變慢後要確認 `SPAWN_TIMEOUT`（90 秒）仍夠。
- 驗證：實跑重現。`import pipeline` 失敗時拋 `BrokenPipeError`；途中結束時拋空訊息的 `EOFError`。兩者都不是 `WorkerFailed`。用替身 `pipeline.py`，沒用真模型。

## 中低

### R2

**等子程序啟動或空位時，停止和暫停無效**（上游）

- 位置：`gpu_worker.py:542-567`、`:572-580`
- 觸發：子程序啟動卡住，或所有子程序都忙。
- 影響：兩個等待迴圈都不呼叫 `CURRENT.check()`。啟動最久卡 90 秒（`SPAWN_TIMEOUT`）；等空位沒有上限。
- 修法：等待迴圈裡呼叫 `check()`；`_spawn` 被取消時先結束還沒連上的行程。
- 驗證：只讀碼。

### L4

**極小的 `.xlsx` 吃光記憶體**（上游）

- 位置：`leihu/core/batch_import.py:183-200`
- 觸發：匯入的歌單某格欄位代號很長，例如 `ZZZZZ1`。
- 影響：278 bytes 的檔案解析 22.5 秒、約 200 MB；更長的代號會卡死伺服器。
- 修法：欄號設上限（Excel 上限 16384）；解壓大小也設上限。
- 嚴重度歧異：Codex 評中，第二輪 session 評低。
- 驗證：實跑重現到 `ZZZZZ1`。解壓大小問題只讀碼。

### N4

**移調要等整個重新處理工作做完**（refactor）

- 位置：`leihu/web/common.py:34`；`leihu/core/jobs.py:489-493`；`static/app.js:1429`
- 觸發：已有分軌的歌重新處理中，切換沒快取的 KEY 或速度。
- 影響：分軌寫完後的分析階段仍擋住移調和載入。過度等待，未證實死鎖。
- 修法：只在實際寫分軌的階段阻擋。
- 嚴重度歧異：Codex 評中。
- 驗證：局部排程重現。

### B4

**取消的預先下載重開後又自動下載**（上游）

- 位置：`leihu/core/youtube.py:215-220`；`leihu/web/background.py:33-35`
- 觸發：取消排隊歌曲，之後背景預取遇到斷線或限流。
- 影響：`dl_state` 回到 `queued`，取消標記消失。
- 修法：預取所有收尾分支都保留取消狀態。
- 驗證：記憶體重現。

### B5

**等預先下載的鎖時，停止和暫停無效**（上游）

- 位置：`leihu/core/youtube.py:252`
- 觸發：正式工作輪到正在慢速預取的歌。
- 影響：停止、暫停不生效，主佇列和搬移跟著等。
- 修法：取鎖改成有 timeout 的迴圈，期間檢查取消與暫停。
- 驗證：記憶體重現。

### B7

**隨機埠下次找不到，開出第二份伺服器**（上游）

- 位置：`desktop.py:28-37`、`:119`、`:316-317`
- 觸發：8765 被其他程式占用。
- 影響：兩份伺服器共用同一資料目錄，而鎖只在單一程序內有效。
- 修法：最小做法是 `pick_port` 先依序試 `preferred` 到 `preferred+9`（和 `find_instance` 掃的範圍一致），都不行才用 0。完整做法是保存實際位置或單實例機制。
- 嚴重度歧異：Codex 評中。
- 驗證：只讀碼。

## 低

### F2

**`*.bad` 備份檔沒被忽略**（refactor）

- 位置：`pipeline.py:184-193`；`.gitignore:2`
- 影響：`config.json.*.bad` 可能含 Anthropic API key，開發 checkout 可能誤 commit。`usage.json.*.bad`、`setlist.json.*.bad` 同樣沒忽略。沒有已外洩的證據。
- 修法：`.gitignore` 加 `*.bad`。
- 驗證：`git check-ignore` 確認。

### F3

**`setlist.json` 內容是 `[]` 時回 500**（上游）

- 位置：`leihu/web/live.py:126-129`、`:315`
- 影響：歌單讀取、新增、清除全部 500。
- 修法：解析結果不是物件時當成損毀檔處理。
- 驗證：實跑重現。

### F4

**push 到 `refactor` 不跑測試**（refactor）

- 位置：`.github/workflows/test.yml:5`、`:9`；`.github/workflows/installer.yml:86`
- 影響：只有 PR 和 `main` 會跑 `pytest`；release job 不依賴測試。產物是 draft release，不會自動公開。
- 修法：push 觸發加 `refactor`；release 依賴測試。
- 驗證：讀碼。

### F5

**CPU 備援沿用高品質參數**（refactor）

- 位置：`gpu_worker.py:518-520`、`:763`
- 影響：耗時沒人量過。`docs/next-version-plan.md` 已記為待量測的取捨。
- 修法：先量測，再決定是否降參數。
- 驗證：只讀碼。

### F6

**預先下載期間搬移歌曲庫會失敗**（refactor）

- 位置：`leihu/web/background.py:24-25`；`leihu/core/youtube.py:68`；`leihu/web/storage.py:38`
- 影響：單次下載上限 1800 秒，搬移只等 600 秒。等待期間其他寫入被擋。
- 修法：搬移前取消或暫停預取，或縮小 `library_writer` 範圍。
- 驗證：只讀碼。

### F7

**core 用 `exec` 載入，沒有模組邊界**（refactor）

- 位置：`pipeline.py:66-76`
- 影響：架構維護成本，不是注入漏洞。`docs/pipeline-split-plan.md` 寫明是為了好同步上游。
- 修法：文件化取捨，可以標 `不修`。
- 驗證：讀碼。

### F8

**CI 不跑 `ruff`**（refactor）

- 位置：`pyproject.toml:46-73`
- 影響：`ruff` 0.17.6 跑出 311 個錯誤，多數不代表功能 bug。
- 修法：先清或設 baseline，再加進 CI。
- 驗證：數量是單次實跑，Codex 未獨立確認。

### B2

**設定檔讀改寫沒有共用鎖**（上游）

- 位置：`leihu/core/jobs.py:326-328`；`leihu/web/system.py:141-161`；`pipeline.py:2213-2221`
- 影響：可能把搬移後的路徑蓋回舊值。時間窗很小。
- 修法：所有設定修改共用一把鎖，包住讀、改、寫。
- 嚴重度歧異：Codex 評中。
- 驗證：固定時序的記憶體重現。

### B3

**不同 `LIANTAI_DATA` 誤共用伺服器**（fork）

- 位置：`desktop.py:101-102`、`:311-313`；`leihu/web/system.py:48`
- 影響：開第二個資料夾時連到第一個，操作改到別的歌曲庫。變數只給測試和開發用。
- 修法：實例身分納入解析後的 DATA。
- 嚴重度歧異：Codex 評中。
- 驗證：記憶體重現。

### B6

**安裝檢查失敗仍回成功**（上游）

- 位置：`installer.py:603-611`、`:723-734`；`installer/leihu.nsi:125-128`
- 影響：仍寫 `installed.json` 並回傳 0。訊息寫明是刻意放行，但安靜更新看不到。
- 修法：必要元件失敗回非零；可選元件才警告後完成。
- 嚴重度歧異：Codex 評中。
- 驗證：記憶體重現。

### L1

**排隊中的匯出撞同一檔名**（上游）

- 位置：`leihu/web/library.py:232`；`leihu/web/takes.py:219-229`
- 觸發：需兩個同時未完成的請求，例如兩個視窗。
- 影響：只剩最後一份，兩次回應都說有檔案。
- 修法：排隊時就預留檔名。
- 驗證：mixdown 實跑重現；`take_export` 只讀碼。

### L2

**Claude 建議回寫蓋掉重新評分**（上游）

- 位置：`leihu/web/takes.py:256-274`
- 觸發：等建議時按「重新評分」且評分先完成。
- 影響：分數、`algo`、`offset`、音高曲線退回舊值。
- 修法：取得建議後重新讀檔，只寫建議欄位。
- 驗證：用假函式代替 Claude 實跑重現。

### L3

**CSV 歌單公式注入**（上游）

- 位置：`exporter.py:208-216`
- 觸發：歌名以 `=`、`+`、`-`、`@` 開頭，匯出後用 Excel 開。
- 修法：只處理歌手、曲名等外部字串。`KEY` 欄是 `+2`、`-3`，不可加 `'`，否則匯回時 `parse_key` 讀成空值。CSV 會用「批次加入」匯回，匯入端也要去掉加上的 `'`。
- 驗證：輸出內容實跑重現；`parse_key("'+2")` 回 `None` 實跑確認；沒用 Excel 開。

### L5

**Windows 上 ffmpeg 錯誤訊息遺失**（上游）

- 位置：`share.py:526-534`
- 觸發：ffmpeg 中途結束。
- 影響：使用者看到 `OSError: [Errno 22] Invalid argument`，看不到 ffmpeg 的 stderr。
- 修法：一併接 `OSError`。
- 驗證：例外型別實跑重現；沒用真的 ffmpeg。

### L7

**安裝路徑含 `[ ]` 時 `install.ps1` 失效**（上游）

- 位置：`setup/install.ps1:10`、`:52`、`:55`、`:60`、`:63`、`:68`、`:71`、`:73`、`:76`、`:78`、`:88`
- 影響：安裝或「修復與更新」會失敗；log 寫不進去。
- 修法：`Add-Content`、`Set-Content`、`Test-Path`、`Remove-Item` 用 `-LiteralPath`；`-like` 改 `StartsWith`。`Expand-Archive` 的 `-DestinationPath` 沒有 literal 版本，改用 .NET 解壓或跳脫路徑。
- 嚴重度歧異：Codex 評中。
- 驗證：在 Windows PowerShell 5.1 對含 `[ ]` 的路徑實跑：`Add-Content`、`Set-Content` 丟錯，`Test-Path` 對存在的檔案回 `False`，`Expand-Archive` 丟 `IOException`，`Remove-Item` 沒刪也不報錯；`:8` 的 `New-Item` 正常。不含 `[ ]` 的對照組全部正常。沒跑整支安裝腳本。

### L8

**契約快照測試在 CI 不跑**（refactor）

- 位置：`pyproject.toml:43`；`tests/contract/test_contract.py:195`
- 影響：路由回應格式改壞，CI 仍是綠燈。就算啟用也抓不到 H1，因為案例用 `start="0.5"`。
- 修法：CI 跑 `tests/contract/check_snapshot.py`，或文件寫明要手動跑。
- 驗證：`pytest` 顯示 1 deselected；沒跑 `check_snapshot.py`。

### N2

**換歌曲庫後，排隊工作跑到新庫**（refactor：錄音與匯出路徑）

- 位置：`leihu/web/storage.py:105-114`；`leihu/web/takes.py:48`、`:99`、`:230`
- 觸發：暫停中有排隊的錄音評分或匯出，此時改用另一個歌曲庫。
- 影響：工作在新庫執行，可能失敗或處理到另一版本的同 ID 錄音。
- 修法：工作排入時綁定歌曲庫；換庫時清掉舊工作。
- 嚴重度歧異：Codex 評中。
- 驗證：局部組合路由函式重現。

### N3

**`shutdown` 漏掉啟動中的子程序**（上游）

- 位置：`gpu_worker.py:578-587`、`:623-627`
- 觸發：子程序啟動中呼叫 `shutdown()`。
- 影響：子程序之後又加回池中，可能仍用舊的模型位置。
- 修法：`shutdown` 涵蓋啟動中的程序，或啟動完成後丟棄。
- 嚴重度歧異：Codex 評中。
- 驗證：替身控制時序重現。

### R3

**壞掉的歷史歌單或 `.xlsx` 回 500**（上游）

- 位置：`leihu/web/live.py:157`、`:221-223`；`leihu/core/batch_import.py:193`、`:201`
- 觸發：`setlists/*.json` 內容不是物件；`.xlsx` 的共用字串索引超出範圍，或列號不是數字。
- 影響：
  - 一個壞的歷史檔就讓整份歷史清單 `/api/setlist/history` 回 500，匯出該場也回 500。讀單場回 200，內容是 `[]`。
  - 壞的 `.xlsx` 回 500，不是 400 的 `UserError`。
- 修法：讀到的歷史檔不是物件就跳過或回 `UserError`（和 F3 一起修）；`batch_import` 接 `ValueError`、`IndexError` 轉成 `UserError`。
- 驗證：用測試用戶端實跑重現。

## 查過不成立的主張

使用者提供的覆核裡，以下主張和 224355d 不符，不要照著改：

- 「`openSong` 沒停 `S.rec`」：`openSong` 呼叫 `pause()`（`static/app.js:1354`），`pause()` 在 `:1714` 會 `stopRecording()`。
- 「`setlist_add` 搬移中仍寫歌曲庫」：`leihu/web/live.py:298` 已用 `P.library_write_slot()`，搬移中只記歌單。
- 「`install.ps1:8` 的 `New-Item` 遇 `[ ]` 失敗」：實跑正常。
- 「讀壞掉的單場歷史歌單回 500」：實跑回 200；回 500 的是歷史清單和匯出（見 R3）。

## 設計風險（沒有重現出具體故障，不列入總表）

- 程式內更新只核對同一來源的 SHA-256；建置流程沒有簽章步驟。
- 執行期 `pip install -U yt-dlp` 沒釘版本。
- `gpu_worker` 的 `authkey` 放在命令列。
- 安裝沒有用完整 lock 或 `--require-hashes`（`installer.py:515-519`，上游）。
- `choco install nsis` 沒釘版（`.github/workflows/installer.yml:49`，refactor）。

## 沒驗證的範圍

- 真實麥克風、分離與辨識模型、顯示卡、CPU 耗時。
- 安裝檔建置、實際安裝與更新、發佈檔簽章。
- GitHub Actions、YouTube、歌詞服務、Claude API。
- `static/app.js` 沒有逐行讀完；大型歌曲庫效能沒量；沒查第三方套件漏洞庫。
