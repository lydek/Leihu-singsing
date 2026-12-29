# 同步上游、比對與發版的規則

程式碼和測試的註解用節號指到這份文件，所以節號不變、會跳號：重構搬移的計畫和進度都已完成，刪掉了。
下面的紀錄提到的其他章節、其他計畫文件、效能基準（`tests/perf`）和相似度基準（一份都沒錄過）也已經移除。
註解和測試裡寫的審查報告（例如 `project-audit-2.4.4.2.md`、`review-refactor-dimensions.md`）不在這個 repo，原因看註解本身就夠。

### 3.4 評估更好的做法
舊 commit 是在 2.0.0 上、還不知道後來會發生什麼的情況下寫的。現在多了兩樣東西可以參考：上游 2.1–2.3.2 的做法，以及後來的審查修正。review 每個 commit 時，依序問下面四個問題：

1. **上游有沒有已經解決了？** 有的話優先沿用上游的寫法，只補不足的地方。這樣跟上游的差異小，以後同步比較容易。
2. **後來有沒有修正這個 commit？** 舊分支有不少審查修正是在修重構時產生的問題，例如 28 的並行和輸入驗證、36。重做時要一開始就寫對，不要先重現問題再修。
3. **以後同步上游要花多少成本？** 搬動或改名越多，每次上游更新時要對應的地方就越多。如果效益不夠大，就不要搬動。**2026-11-24 起放寬**：同步改用 `tests/tools/defmerge.py`，以定義為單位三方合併，搬到別的檔案的定義照樣找得到，手動合併只剩兩邊改到同一段的地方。搬動仍要守住：名稱不變（`pipeline` 照樣提供，改名登記 `RENAMES`）、定義內容逐字不變、不為了排版或包條件縮排上游的定義、上游新增定義的位置登記 `PLACE`。
4. **有沒有更小的改法？** 優先用現成的程式、標準函式庫、已安裝的套件，不加沒人要求的抽象。

評估結果有三種，寫在第 2 節的備註：
- **照舊**：舊做法仍然最好。
- **改用**：寫明新做法和原因。
- **不做**：目的已經不成立，或同步上游的成本大於效益（3.4 第 3 點），寫明原因。

如果評估結果改變了某一步的範圍（例如步驟 3 不做了），先更新 3.2 的表格，再開始實作。

### 3.7 安全網：用舊分支的上游比對工具，不重做行為比對計畫（2026-11-21 評估）
舊的「原版與重構版行為比對計畫」（分支 `claude/original-refactor-behavior-comparison-d469de` 的 `30a4774`，`docs/behavior-comparison-plan.md`，基準 2.0.0）不改成 2.3.2 基準再做一次。原因是它的核心已經在舊分支實作，而且對 2.3.2 跑過：

- 計畫的主體是用外掛 shim 幫原版補測試接縫。舊分支的 `tests/contract/serve_upstream.py`（92 行）就是這個 shim：擋對外連線、佇列只排隊不執行、關掉啟動時的背景執行緒、開外部程式改寫進 `spawn.log`、下載資料夾導到 `LIANTAI_DOWNLOADS`、直播偵測固定回傳沒有。
- 舊分支 `docs/upstream-sync-2.3.2.md` 5.4 節：`compare_upstream.py v2.3.2` 跑了 141 個契約案例，117 個相同，24 個有差異且都已登記（S15、D1、D2/D4），沒有未預期的差異。
- 2.3.2 仍然只有 `LIANTAI_PORT`，沒有其他測試接縫，所以 shim 仍然必要。

做法：
1. 搬 `tests/contract/`：`test_contract.py`（`CASES`、`Normalizer`、`run_contract`）、`fixture_library.py`、`netblock.py`、`serve_upstream.py`、`compare_upstream.py`、`serve.py`（步驟 1 之後才用；`--fake` 段依賴假推論，先拿掉）、`snapshots/contract.json`（在原版上重錄）。`contract_jobs.json`、`test_contract_jobs.py`、`fake_net.py` 依賴假推論，先不搬，等 3.6 的背景工作契約快照評估。`run_contract` 的環境要排除 `ANTHROPIC_API_KEY`（2.3.2 的 `app.py:89`、`app.py:181` 會讀它，開發機有設就會換一台機器出現差異）。
2. 基準就是 `compare_upstream.py v2.3.2` 現場在原版上跑出來的結果，不另存；`contract.json` 是「目前這一邊」的紀錄。
   - 舊分支沒有指令能用 `serve_upstream.py` 錄 `contract.json`：`LIANTAI_SNAPSHOT_UPDATE=1` 只有 `test_contract.py` 的 `compare_snapshot` 會讀，而它只在 `test_contract_snapshot` 裡呼叫，那個測試用 `serve.py` 加 `conftest` 的 S28 環境變數。
   - 所以 D 組要在 `compare_upstream.py` 補 `--record`：匯出指定的 git 參照，用 `serve_upstream.py` 跑 `CASES`，在 `LIANTAI_SNAPSHOT_UPDATE=1` 下呼叫 `compare_snapshot(result, SNAPSHOT)` 寫出 `contract.json`。
   - D 組完成時跑 `compare_upstream.py v2.3.2 --record` 錄一次，這時兩邊相同。舊的 `contract.json` 是重構版的輸出，不能沿用。
   - `RULES` 要先清成空 list：舊的 S15、D1、R2、D2/D4 是 2.0.0 重構版的差異，其中 D1 用案例名稱的字首整個放行，留著會讓未登記的差異被當成預期。
   - 之後 C 組、E 組除了安全修正都不改行為（3.1）；出現差異時（例如安全修正、沙盒要替換的名稱變了），先在 `RULES` 登記並寫原因，再更新快照。除了第一次建立基準，更新都要先寫出候選結果，確認案例集合一致，並和現場跑的 `v2.3.2` 比對；所有差異都符合 `RULES` 才覆寫 `contract.json`，否則 exit 1、保留原快照。
3. 步驟 1 之前，`refactor` 這邊用 `compare_upstream.py <已 commit 的參照> --record`，以 `serve_upstream.py` 執行匯出的程式，兩邊只要一個啟動器。步驟 1 之後改用 `serve.py` 比對目前工作樹（內嵌 Python 跑 `tests/contract/check_snapshot.py`，見 3.12），更新快照的指令到時再補，不再用 `--record`；`serve.py` 的 `ROOT` 固定是 repo 本身，如果要錄重構後的任意參照，要先讓它接受程式碼資料夾參數。上一點「先比對、全部登記才覆寫」的規則兩種錄法都要做到。`test_contract.py` 同時是工具庫和唯一的 pytest 測試，所以 B 組讓 CI 不收集 `test_contract_snapshot`（3.11 的 `addopts`）；S28 完成後仍不收集，原因見 3.12。
4. 步驟 1 會把 `prefetcher`、`lead_fix_sweep` 等背景函式從 `app` 搬走，`serve_upstream.py` 的 `hasattr(app, name)` 找不到就靜默略過，背景執行緒會真的啟動。所以 S28 要在步驟 1 之前完成，之後 `refactor` 這邊改用 `serve.py`。（步驟 1 實際完成時，`app.py` 仍轉出這些名稱，`serve_upstream.py` 仍然有效，見 3.19）

從行為比對計畫補過來的做法：
- 穩定性檢查：每個版本先自己跑兩次，兩次 `run_contract` 的結果要完全相同。
- `spawn.log` 只記這個請求新增的行，不累積整份內容。
- 路由涵蓋：舊分支已有 `endpoint` 加方法的檢查（`test_contract.py` 的 `test_contract_snapshot`），但只查重構版。補的是上游這一側：`serve_upstream.py` 在 `app.main()` 之前把 `app.app.url_map`（Flask 物件）寫進 `<DATA>/routes.json`，兩邊改成比對「路由規則字串加 HTTP 方法」，都排除 `/static/<path:filename>` 和 `/api/debug/stacks`。上游的 `@app.get`、`@app.post` 等裝飾器在 2.0.0 有 78 個、2.3.2 有 93 個，扣掉 `/api/debug/stacks` 是 77 和 92 條，每條都要有案例。
- 不直接覆寫快照：先登記，才能更新。舊分支的 `compare_upstream.py` 已經對未登記差異 exit 1，但 `LIANTAI_SNAPSHOT_UPDATE=1` 會直接覆寫、不先分類差異；補的是「先寫候選結果、比對通過才覆寫」（上面第 2 點）。

shim 要補的地方：
- 2.3.2 的 `main()` 會啟動 `lead_fix_sweep` 和 `P.clear_false_recheck`，`serve_upstream.py` 沒有關掉。
- `gpu_info(block=False)`（`pipeline.py:170`）在裝了 torch、`models/gpu_probe.json` 不存在時，會在背景經 `pipeline.py:177` 開 `gpu_worker`，要換掉 `gpu_worker.POOL`（3.6）。
- `pipeline.py:3285` 的 `_sample_gpu_load` 會跑 `nvidia-smi`，要換成 `lambda: None`（舊分支 `serve.py:70` 已有）。
- 這幾項會不會讓結果每次不一樣，用穩定性檢查確認。

測不到的部分：
- 背景工作跑完的結果：上游沒有可以替換的假推論。改用 `gpu_worker` 後可以替換 `gpu_worker.call`，有機會補上。
- 前端：契約快照不看頁面內容。
- 顯示卡路徑：開發機沒有 NVIDIA 顯示卡。
- 數值比對：舊分支沒有在 2.3.2 上跑過，要有模型和素材的電腦。

### 3.8 三種基準與兩個階段（2026-11-21 決定）
**原則：先證明功能和上游沒有差異，再調整效能。** 調整效能（換模型精度、平行處理、改演算法）一定會讓輸出不同，最多只能做到相似。兩者混在一起的話，看到差異時分不出是 bug 還是效能調整造成的。

- **第一階段（行為等價）**：B、A、D 組，C 組不改行為的部分和安全修正（3.1），E 組。只允許 `RULES` 登記過的差異，不做任何會改變輸出數值的效能調整。
- **第二階段（效能調整）**：延到後面的版本（3.1），第一階段完成後才開始。每項調整都要對照效能基準和差距表（`compare.pair`），寫明快了多少、輸出差多少。

工作分支：`test/upstream-baseline`（從 `refactor` 開），先放 D 組的測試和基準，暫不發 PR。

**兩種基準，都在原版 `v2.3.2` 上錄：**

| 基準 | 內容 | 比對方式 | 用在哪個階段 |
|---|---|---|---|
| 功能基準 | 契約快照（3.7）；數值參考輸出：分離三軌、`pitch.json`、評分 JSON、歌詞、`export.wav` | 契約快照：只允許已登記的差異。數值：CPU 路徑、固定執行緒數、關掉 dither，逐位元組相同（`tests/numeric/baseline.py`）；另外記錄和合成素材標準答案的差距 | 第一階段 |
| 效能基準 | 每個步驟（分離、音高、歌詞辨識、移調）的時間；伺服器和 worker 的尖峰記憶體、閒置記憶體；顯示卡記憶體尖峰；啟動時間 | 同一台電腦、同一組歌曲、同一版套件，每項跑多次取中位數，記下變異 | 第一階段當回歸檢查（不能明顯變慢）；第二階段當改善的依據 |

**CPU 和顯示卡要分開錄：**
- CPU 路徑可以做到逐位元組相同，是第一階段的主要依據。
- 顯示卡路徑就算是上游自己連跑兩次也不一定逐位元組相同（浮點運算順序、混合精度），所以同一版跑兩次以上時，看差距表（`compare.pair`）每一項的固定門檻，不要求逐檔相同。
- **比對規則（2026-11-22 決定）：顯示卡對顯示卡、CPU 對 CPU。** 之後每個步驟的結果只和同一台電腦、同一種路徑的基準比（開發機 CPU 對開發機 CPU 基準，筆電顯示卡對筆電顯示卡基準），不拿 CPU 和顯示卡的數字互比，也不拿兩台電腦的時間互比；差異是否太大，只看同一條路徑上和基準的差距。
- 上游 2.3.2 只支援 NVIDIA（CUDA）。這台開發機是 AMD Radeon RX 9070 XT，所有推論都會走 CPU；顯示卡基準在筆電錄（3.10）。

**錄基準的電腦：**

| 用途 | CPU | 顯示卡 | 記憶體 |
|---|---|---|---|
| CPU 基準（開發機） | AMD Ryzen 9 9900X3D（12 核） | AMD Radeon RX 9070 XT（上游不支援，推論走 CPU） | 31 GB |

**每份基準都要記錄：** 程式的 commit、測試工具的 commit、電腦規格（CPU、記憶體、顯示卡、驅動）、Python 和主要套件版本（torch、onnxruntime、faster-whisper、audio-separator）、模型檔的 sha256、歌曲清單和 sha256、執行次數。基準結果和本機素材放 `tests/private/`，不進 git；git 裡只放工具、歌曲清單和錄製方法。

**記錄規則：執行條件和平常不同的地方，一律寫進輸出紀錄。** 例如顯示卡探測失敗、改用 CPU、改在主程式裡做、退回標準模型、記憶體不足、逾時、沙盒替換了什麼、哪些替換目標找不到、對外連線、兩次結果不同。沒有就寫「無」，不能省略，否則數字會被誤解。

**測試音檔分三層：**

| 層 | 來源 | 放哪裡 | 用在 |
|---|---|---|---|
| 1 合成 | `tests/numeric/make_inputs.py`（從舊分支搬來） 用程式產生：已知旋律的合成人聲加和弦伴奏、偏高 30 音分且晚 0.2 秒的錄音、Windows 語音合成唸的中文句子 | git 只放產生程式，產生的檔案放 `tests/private/` | 功能基準的數值比對（逐位元組）；音高有標準答案 |
| 2 真實歌曲 | 自己擁有的音檔：自己錄的歌、自己買的音樂轉檔 | 只放 `tests/private/songs/`，**不進 git** | 效能基準、數值基準（真實長度、合音、對唱） |
| 3 開放授權（可選） | 允許再散布的有人聲歌曲（CC0、CC BY；CC BY-NC 只限非商業） | 不放音檔，git 放下載網址、授權、sha256 | 讓別人也能重現第 2 層的結果 |

- 測試計畫（格式見 `tests/numeric/plan.py`，2026-11-22）：每種基準（數值、效能）跑幾次、跑哪幾首真實歌曲。歌曲用路徑（相對於計畫檔）和 sha256 指定，工具不掃描資料夾；編號同時是被測程式裡的歌曲編號和輸出資料夾名稱，要符合 `[a-z0-9]{6,16}`。計畫檔列的是自己的歌，放 `tests/private/plans/`，**不進 git**；git 裡的摘要只留合成素材的結果、計畫名稱、次數和真實歌曲的首數；逐首結果、編號、sha256 只在 `tests/private/baselines/` 的完整版（`write_summary` 分兩份寫）。
  - `refactor.json`：E 組每一步用。數值挑少數幾首會走不同程式路徑的歌跑 1 次，效能挑 2 首跑 3 次。
  - `full.json`：全部的真實歌曲，數值、效能各 3 次；E 組全部完成後、發版前跑。
- 每次錄基準都核對 sha256（`plan.load` 不符就不開始），兩台電腦必須用同一批檔案。
- 從 YouTube 下載的歌只能自己留著測試，不能放進 repo 或分享。

### 3.15 fork 的版號與更新來源（2026-11-22 決定）
這是使用者決定的刻意差異（不是 3.1 的行為等價）：fork 自己發版，程式內更新改查 fork。
- 版號：上游版本加第 4 段 fork 序號，例如 `2.4.4.1`（目前的版號看 `VERSION`）。改了 `VERSION`、`app.VERSION`、`leihu.nsi` 的 `VERSION`／`VIProductVersion`、`pipeline.USER_AGENT`、說明頁與標題列的初始值。
- `app._ver` 改成看 4 段數字：只看前 3 段的話，fork 的新版（`2.3.2.2`）會被當成和 `2.3.2` 一樣、不提示更新。
- 更新來源與連結改成 `lydek/Leihu-singsing`：查最新版本的 API、`ASSET_PREFIX`（只接受 fork 的安裝檔）、`RELEASES_URL`、開啟網址白名單裡的專案網址、前端的更新提示連結。
- 保留原專案網址：`LICENSE.md`、`installer/license.txt`、說明頁的授權說明。授權（附加許可第 2 點）要求散布修改版時註明原作來源並保留授權檔。
- 發版時：tag 用 `v2.3.2.1` 這種格式；安裝檔名稱要以 `-Setup.exe` 結尾（例如 `LeihuLiantai-2.3.2.1-Setup.exe`，`build.sh` 產生的 `雷虎練唱台2.3.2.1.exe` 上傳時改名）；GitHub 會自動提供 SHA-256，程式內更新靠它核對。
- 契約快照：`open_url` 案例送的是上游專案網址，現在不在白名單裡（200 → 400），登記成 `RULES` 的 `F1` 後用 `--record` 重錄。前端與安裝檔的改動登記在 `OWN_CHANGES`（`--leak` 檢查為空；2026-12-27 起不用登記，見 3.21）。
- 測試：`tests/test_fork_update.py`（版號、4 段比較、只查 fork 的 release、不接受上游的安裝檔、白名單、授權檔仍指向原專案）。

### 3.16 安裝檔的建置與發版（2026-11-22）
- `.github/workflows/installer.yml`：
  - `refactor` 有新 commit（只改文件時不建）、PR 改到會打包的檔案、或手動觸發：在 `windows-latest` 建正式版和測試版，存成 artifact（保留 30 天）。runner 沒有 NSIS 就用 `choco install nsis` 安裝（版本釘在 `installer.yml`），log 會印出 `makensis -VERSION`。
  - 在 `refactor` 上打 `v<版號>` tag：另外建 draft release，附正式版安裝檔和 `.sha256`，由人確認後才發佈。release job 先檢查 tag 等於 `v` 加上 `VERSION`、tag 指到的 commit 在 `refactor` 上，否則不發。只有這個 job 有 `contents: write`。
  - 正式版改名成 `LeihuLiantai-<版號>-Setup.exe`（程式內更新只接受 `-Setup.exe` 結尾）；測試版叫 `LeihuLiantai-Test-<版號>.exe`，萬一被放進 release，程式內更新也不會選到它。
  - release 說明寫明原作來源（授權要求）。
- `.gitattributes`：`*.sh` 一律 LF。Windows 上 `core.autocrlf` 會把 `build.sh` 轉成 CRLF，`sh` 執行時會因為 `\r` 失敗。
- 本機跑過 `sh installer/build.sh`：複製檔案的步驟正常，停在沒有 makensis；`leihu.nsi` 能不能編譯，要看這個 workflow 第一次跑的結果。

### 3.19 E 組進度（2026-11-22）
本文其他章節的 `app.py:`、`pipeline.py:` 行號是 v2.3.2 的；步驟 1 之後 `app.py` 的程式在 `leihu/web/`。`pipeline.py` 從 C 組起行號就和 v2.3.2 不同，步驟 4 搬走函式後又再變，查程式請用函式名稱。這一節的行號是步驟 4 之後的。

- **步驟 1（`app.py` 拆成 `leihu/web` Blueprint）**：完成。路由依功能分成 8 個 Blueprint，共用狀態在 `leihu/web/common.py`，啟動時的背景工作在 `leihu/web/background.py`；程式原封搬移，只把 `@app.X` 改成 `@bp.X`（錯誤處理用 `app_errorhandler`，`before_request` 用 `before_app_request`），`app.static_folder`、`app.response_class` 改用 `current_app`。`app.py` 只建立 app 和 `main()`，`main()` 照舊用 `app` 模組裡的名稱呼叫背景工作（契約沙盒從這裡替換），測試用到的 `app.<名稱>` 由 `app.py` 轉出。
  - 驗證：93 條路由（加 `/static/<path:filename>` 共 94 條規則）的網址、方法、函式名稱和拆檔前相同；`uv run pytest` 通過；契約比對（`compare_upstream.py`，1 次）141 個案例和快照相同、異常「無」，沙盒的 8 個背景工作都有替換到。數值、效能基準沒有重跑：這一步不碰 `pipeline.py`。
  - 拆檔的風險逐項查過：`leihu/web` 沒有 `global` 重新指派（跨檔共用的都是同一個物件）；`current_app` 只在路由裡用；沒有用到 `url_for`、`request.endpoint`（Blueprint 會改 endpoint 名稱）。
  - 同步成本：以後同步上游時，`app.py` 的改動要對應到 `leihu/web/*.py`，看路由在哪個檔案就改哪個（v2.0.0～v2.3.2 上游改了 `app.py` 19 次）。
- **步驟 2（值物件、`update_song`、背景工作佇列）**：不做。
  - 上游 2.3.2 已有：`meta.json` 讀寫共用 `_META_LOCK`、先寫暫存檔再取代、鎖內讀改寫的 `update_meta`；`Jobs` 的 Condition、取消、優先處理、全部暫停。
  - 延後（會改變行為）：舊 commit 的 API 變更（D1–D6；例如 KEY 不合法回 400、刪除處理中的歌回 400）；`step_import`（`pipeline.py:1419`，v2.3.2 是 1342）在鎖外讀出 `steps` 再交給 `update_meta`，是上游既有的並行問題。只有 `steps` 欄位可能被舊值蓋掉（其他欄位在 `update_meta` 的鎖內合併），蓋掉的是處理狀態、不是使用者資料，所以不列為防止資料遺失的修正。
  - 不做：值物件、把 `Jobs` 搬出 `pipeline`。不改行為，但要動 `pipeline.py`，以後同步上游要對應的地方變多（3.4 第 3 點），效益不夠。**2026-11-24 改變**：`Jobs` 照方式一（分檔、共用 `pipeline` 的命名空間）搬到 `leihu/core/jobs.py`，是拆檔的步驟 1；值物件仍不做。
- **步驟 3 的非 ml-worker 部分**：這個版本不實作。
  - 已做：`LIANTAI_NO_JOBS` 從 `LIANTAI_NO_BACKGROUND` 拆出（C 組 S28）；數值比對工具（D 組，改成配合 `gpu_worker`，`child_hook.py` 取代舊分支的 `worker_nodither.py`；`measure_r4.py` 不搬）。
  - 延後（效能調整，3.8 第二階段）：伺服器不載入 librosa、scipy、numba（舊分支的 `leihu/dsp.py`、soxr）。伺服器行程的 `read_audio`、`_block_power`、`separate_dsp`、`shift_audio`、`share._resample`、`share.peak_limit` 會載入它們；改用 soxr 重新取樣的結果不同（舊 commit 寫人聲頻段差 < −50 dB），不是行為等價。舊分支的 `test_server_memory` 一起延後。
  - 不做：舊分支的 `LIANTAI_URL_BASE` 與背景工作契約快照（`fake_net.py`、`contract_jobs.json`）。沒設定時行為不變，但要改 `pipeline.py` 的歌詞搜尋網址（LRCLIB、網易雲、酷狗）和 `leihu/web/update.py` 的 GitHub 更新檢查，約 12 處；同步上游的成本大於讓測試離線跑歌詞搜尋、更新檢查的好處（3.4 第 3 點）。
- **步驟 4（拆 `pipeline.py`）**：改用只拆穩定區塊。**2026-11-24 起**上游常改的區塊也可以拆，（常改的區塊用方式一，相依少的穩定區塊照這裡的做法用方式二）。
  - 依據：`v2.0.0`～`v2.3.2`（10 天）上游有 25 個 commit 改 `pipeline.py`；從 `v1.6` 算起 40 個 commit，沒改過的定義，行數只占 26%。最常改的是 `Jobs`、`USER_AGENT`、`process_song`、`DEFAULT_CONFIG`、`separate_uvr`，舊步驟 4 的 config、dsp、media、lyrics 每一類都有。
  - 搬出去的（`v1.6` 以來沒改過、只依賴標準函式庫和 numpy；`to_simplified` 會選用 `opencc`，沒裝就原樣回傳）：`leihu/pitch.py`（`bridge_gaps`、`octave_low_score`、`fix_octaves`、`trim_glides`、`clean_pitch`、`segment_notes`，連同 `PITCH_SR`、`HOP`、`HOP_S`）；`leihu/lyrics_text.py`（`fmt_lrc_time`、`parse_lrc`、`to_lrc`、`lyric_queries`、`to_simplified`、`clean_lrc`、`_norm`、`similarity`、`srt_to_lrc`、`align_to_recognized`，連同 `_NOISE`、`_CREDIT`）。21 個定義的 AST 和搬移前相同，`pipeline` 只多了轉出這些名稱的 import，`P.<名稱>` 拿到的是同一個物件。
  - 沒搬的：假名（`tw_to_ja` 用 `log_error`，`furigana` 用安裝狀態 `_kana_lock`、`_KANA_TK`）、`align_by_voice`（用上游常改的 `voice_phrases`）、線上歌詞搜尋（呼叫 `P._http_json`，`tests/test_fork_update.py` 會替換它）、`gpu_worker` 用到的名稱（`PITCH_SR` 除外：搬到 `leihu/pitch.py`，`pipeline` 轉出同一個值，`P.PITCH_SR` 不變）。測試或沙盒會替換的 `P.<名稱>` 都留在 `pipeline`：搬走的話，搬過去的模組直接呼叫它，替換就會靜默失效。
  - 安裝檔：`build.sh` 複製 `leihu/*.py` 和 `leihu/web/*.py`（不遞迴，新增子資料夾要在 `build.sh` 加一行）；`leihu.nsi` 修復與解除安裝時清掉 `$INSTDIR\leihu`；`installer.yml` 的路徑篩選加 `leihu/**`。
  - 驗證：`uv run pytest` 通過，ruff 違規數和步驟 1 後相同；契約比對 141 個案例和快照相同、異常「無」。數值基準（CPU）各跑 1 次、和 `f3bf3df` 逐檔核對：只有合成素材時 14／14，加一首真實歌曲時 20／20 個檔案完全相同，異常都是「無」。真實歌曲只和 `f3bf3df` 比；`v2.3.2` 的真實歌曲基準已在開發機用測試計畫錄好（3.9）。
  - **偏離 3.1 第 5 點**：步驟 4 動到 `pipeline.py`，本來要加跑 `tests/perf/baseline.py`，這一步沒跑。理由：搬的是同一份程式碼（AST 相同），只多一層 import，預期不會變慢；之後補量了啟動時間（2026-11-22，只量 import）：`refactor`（98aa307）和 v2.3.4 各交錯跑 15 次，`import pipeline, share` 中位數 0.253 秒對 0.249 秒，`import app` 0.277 秒對 0.276 秒，合計 0.536 秒對 0.526 秒，範圍重疊；`-X importtime` 看 `leihu.pitch`、`leihu.lyrics_text` 本身各約 3 毫秒，步驟 1 的 `leihu/web/` 各模組本身合計約 30 毫秒（程式原本就在 `app.py` 裡）。

### 3.21 同步上游的流程（2026-11-22）
**2026-12-13 起舊前端凍結**：上游對 `static/index.html`、`static/app.js` 的改動不再同步進來。2026-12-14 第 4 階段把這兩個檔案從 fork 刪除，下面的工具照樣不合併它們。
- `defmerge.py` 碰到這兩個檔案只列為「手動」，附上要看的 `git diff`，不寫回。只改了這兩個檔案的上游 commit，`--next` 印的是 `--allow-empty` 的同步 commit。
- 建置產生的 `static/help.html` 也一樣不合併（`defmerge.py` 的 `FROZEN`），上游改了說明頁照 `frontend/UPSTREAM-SYNC.md` 第 5 節移植到 `.vue`。
- 漏移檢查不逐行比這兩個檔案、`help.html` 和 `style.css`（`style.css` 照常三方合併），報告另外列出。改成檢查 `frontend/UPSTREAM`：上游在它和新版本之間改了這些檔案，算一項漏移，看完、移植完改 `frontend/UPSTREAM` 才會過。
- 上游前端改了什麼照樣要看：照 `frontend/UPSTREAM-SYNC.md` 逐個上游 commit 判斷，要的移植到 `frontend/src`，結論記在 `frontend/UPSTREAM-LOG.md`。
- 主畫面左上角的初始版號改在 `frontend/src/lib/jobs.ts`（`version` 預設值），照 3.15 手動改，`test_fork_update.py` 會檢查。下面提到 `static/` 合併的地方，都不含這兩個檔案和 `help.html`。

工具是 `tests/tools/defmerge.py`（2026-11-24 起）。之前依 hunk 改寫 patch 路徑的 `upstream_map.py` 已經刪除，下面的同步紀錄裡還看得到它。

**`defmerge.py --next`（2026-11-28）**：一個上游 commit 一個同步 commit。從同步分支（工作目錄不能有還沒 commit 的修改）重複：
1. `python tests/tools/defmerge.py <上次同步的版本> <新版本> --next`：從 HEAD 的 `Upstream-commit:` trailer 找出第一個還沒同步的上游 commit，合併它和它的前一個 commit 之間的改動（app.py、pipeline.py 以定義為單位，其他檔案整個檔案三方合併），直接寫回工作目錄。只動 git 追蹤的檔案：沒追蹤的檔案寫壞了沒辦法 `git checkout` 還原，碰到時列為「手動」。
2. 照報告解決衝突和「手動」，改版號測試，跑步驟 4 的檢查。上游換版號時，`help.html` 不會被合併：
   - `frontend/src/lib/jobs.ts` 的 `version` 預設值照 3.15 手動改。
   - `frontend/src/help/Changelog.vue` 補上新上游版本那一節，在 `frontend/` 執行 `npm ci`（第一次）和 `npm run build`，重建 `static/help.html`（版號從 `VERSION` 讀）。
   - 兩個檔案都要 add，`test_fork_update.py` 會檢查。
3. 照它印出的指令 `git add`，再 `git commit -c <sha> --trailer "Upstream-commit: <sha>"`：沿用上游的作者、日期和說明，在編輯器裡補兩段（放進現在的結構、fork 的調整）。上游 commit 對 fork 沒有改動時（例如上游刪掉的定義 fork 早就刪了），它印的是 `--allow-empty` 的指令：還是要留一個帶 trailer 的 commit，下一次才會換下一個。
4. 再跑一次第 1 步，直到印出「都同步過了」。要把幾個上游 commit 合成一個時，commit 完再 squash，每個來源各留一行 trailer。

演練（`v2.3.4..v2.3.5`，從 `263833a` 開始，每一步用 `--expect` 和當時手動同步的 commit 比）：5 個上游 commit 依序合併，「不同的定義」每一步都是無；照手動同步的結果解決之後，最後的檔案和 `43ddbb0` 完全相同，5 個 commit 的作者、日期是上游的。要手動處理的和一次合併時一樣：
- 第 1 個（換版號）：`leihu.nsi`、`help.html`、`index.html` 整個檔案合併，版號那幾行衝突（7 處，都只有版號；這幾個檔案不套版號記號，`help.html` 的更新紀錄標題 `<h3>2.3.5</h3>` 套了會被換成 2.3.5.1）。版號測試（`test_fork_update.py`、`test_installer_identity.py`、`compare_upstream.py`）照 3.15 自己改。
- 第 4 個：`submit_unfinished` 放進 `leihu/web/common.py`，3 個檔案要加 import（報告列出來）；手動同步放在 `queue_fine` 後面，工具放在檔案裡前一個鄰居 `_key_speed` 後面。
- 第 5 個：連續新增的 5 個定義之間的空行和上游不同（工具每個定義前面固定空兩行）。
- 沒有演練：拆檔後的結構（方式一的 7 個檔案）。`--next` 和一次合併用同一套合併程式，拆檔後一次合併 2.3.5 的模擬也通過。

`refactor` 要求線性歷史，不能 merge 上游，只能把上游的 commit 逐一套進來：

1. `git fetch upstream --tags`，從 `refactor` 開同步分支。
2. 照上面用 `defmerge.py --next` 逐個 commit 合併。
3. 每個同步 commit：
   - 版號照 3.15 改成「上游版本＋.1」（`VERSION`、`leihu.nsi`、`frontend/src/lib/jobs.ts`、`leihu/web/common.py`、`pipeline.USER_AGENT`；`help.html` 改完 `VERSION` 後重新建置），版號測試（`test_fork_update.py`、`test_installer_identity.py`）一起改。
   - commit 沿用上游的作者和日期（`--author`、`--date` 取自上游 commit），說明保留上游原文，後面補兩段：放進現在的結構、fork 的調整，最後加 `Upstream-commit: <sha>` trailer（trailer 的 key 要用英文）。連續幾個上游 commit 改同一個功能、中間狀態馬上被換掉時，可以合成一個，每個來源各寫一行 trailer。
4. 套完後檢查：
   - `uv run pytest`。
   - `compare_upstream.py <新版本> --leak`：前端和安裝檔（`FRONT`：`static`、`hotkeys.py`、`VERSION`、`installer/leihu.nsi`、`setup/install.ps1`、`installer/build.sh`、兩份 `requirements`），上游從上次同步到新版本新增的行都要有、刪掉的行不能還在，自己的改動不用登記；帶新版號的行不看。上游新增的名稱都要找得到（它會搜尋包含 `leihu/` 的所有程式）。確認過不要的名稱和行寫進 `NOT_PORTED`。範圍從 `git merge-base HEAD <新版本>` 開始，已經 merge 過新版本的話要自己給 `--since=<上次同步的版本>`。報告另外列出 fork 改過、沒有逐行檢查的上游檔案（後端程式靠 defmerge 和測試）。
   - 契約：上游行為改變時，用 `compare_upstream.py <同步後的 commit> --record --base=<新版本>` 重錄快照（fork 和上游的差異都要符合 `RULES` 才寫入），再跑 `check_snapshot.py`。`compare_upstream.py`、`check_snapshot.py` 要用內嵌的 Python（`%LOCALAPPDATA%\LeihuLiantai\python\python.exe`）執行：快照是用它錄的，`.venv` 沒裝分離、音高、辨識的套件，`/api/status` 的 `modules` 會全部變成差異。上游新增路由時，`test_contract.py` 的 `CASES` 要補案例，`test_smoke.py` 的路由數一起改。
   - 數值：動到分離、音高、歌詞、評分時，挑合成素材或一首歌跑 `baseline.py <新版本>` 和 `baseline.py <同步後的 commit> --against=<新版本>`（3.8）。
   - 上游每個最上層定義都和現在的程式比對一次，比對時套用步驟 1 的改寫規則。確認沒有漏掉，fork 原本的修改也沒有被蓋掉。

**v2.3.3 同步（2026-11-22）**：上游 5 個 commit 變成 3 個同步 commit（佇列保存的 3 個合成 1 個），版號 2.3.3.1。
- 錄音位置改用開口瞬間對齊（`score_take`、`onset_offset`，`TAKE_ALGO` 4 → 5：舊錄音會自動重新評分，錄音的 `offset` 和匯出的音訊會和 2.3.2 不同）。
- 處理佇列跨重開保存：佇列保存的程式放在 `leihu/web/background.py`，和上游逐字相同。fork 的調整：`queue.json` 放 `P.DATA`（S28；沒設 `LIANTAI_DATA` 時和上游一樣是程式資料夾）；`restore_queue`、`queue_saver` 放在 `main()` 的 `if not P.NO_BACKGROUND` 裡；契約沙盒替換這兩個名稱；`conftest` 的使用者資料清單、`.gitignore` 加 `queue.json`。
- 匯出同名自動加編號：`unique_path` 照上游。上游 `take_export` 加的是「同一次錄音匯出過就加編號」，和 C 組 M4 是兩個問題（M4 是歌名有「.」時 `with_suffix` 截斷檔名、不同的歌撞名），兩個都要：編號邏輯改用 `SH.out_path` 檢查和產生檔名，`test_security.py` 加回歸測試（換回上游用 `with_suffix` 檢查的寫法會失敗）。`unique_path` 遇到歌名有「.」時編號位置不理想，但不會蓋掉檔案，照上游。
- 驗證：v2.3.3 `app.py`、`pipeline.py` 的 467 個最上層定義都找得到；同步只改到上游 2.3.3 也改過的 13 個定義，fork 原本的修改沒有被蓋掉。漏移檢查 0 項（補登記步驟 1 的 `leihu.nsi` 清除 `leihu`）。契約快照以 v2.3.3 重錄：141 個案例 140 個相同、1 個是已登記的 F1，`check_snapshot.py` 兩次都和快照相同、92 條路由都有案例。數值（合成素材 1 次）和 v2.3.3 逐檔 14／14 相同、異常「無」。`uv run pytest` 97 passed。
- 沒有驗證：真實歌曲的數值、效能基準、顯示卡路徑。之後重構的比對對象改成 v2.3.3，還沒用測試計畫錄 v2.3.3 的正式基準。

**v2.3.4 同步（2026-11-22）**：上游 2 個 commit 各一個同步 commit，版號 2.3.4.1。
- 歌詞移動不推擠相鄰句、九宮格 1／2／3 一句一句移動：只改前端（`app.js`、`help.html`），版號照 3.15 改。
- 新圖示、開程式時沿用上次的音量：`/api/ui-prefs` 的 GET、POST 放 `leihu/web/system.py`（和 `/api/config` 同一個 Blueprint），程式和上游逐字相同。fork 的調整：`ui_prefs.json` 放 `P.DATA`（S28）；`conftest` 的使用者資料清單、`.gitignore` 加 `ui_prefs.json`；`build.sh` 的 `icon.png` 加在 fork 的那一行。`desktop.py` 的工作列圖示照上游，fork 原本的修改沒變。
- 驗證：v2.3.4 的最上層定義都找得到；和上游不同的定義，同步前後只多了 `UI_PREFS`（放 `P.DATA`）。漏移檢查 0 項。契約加 3 個 `ui-prefs` 案例（路由 92 → 94），快照以 v2.3.4 重錄：144 個案例 143 個相同、1 個是已登記的 F1，原本的 141 個沒有變；`check_snapshot.py` 兩次都和快照相同、94 條路由都有案例。`uv run pytest` 97 passed。沒有改到分離、音高、歌詞、評分，數值沒有跑。
- 沒有驗證：新圖示與工作列圖示要裝起來看（只在 Windows 的桌面視窗有作用）、安裝檔建置交給 CI。

**v2.3.5 同步（2026-11-23）**：上游 5 個 commit 各一個同步 commit，版號 2.3.5.1。`refactor` 已經有下一版第 1～4、6 批（2.3.4.2），這是第一次在 fork 的行為修正之上同步。
- 線上歌詞自動對時間（`voice_fit`）、跳過前奏略過標題行（`clean_lrc`，在 `leihu/lyrics_text.py`）、羅馬拼音點詞改讀音（只改前端）：`upstream_map.py` 都自動對應，程式和上游逐字相同。
- 重做全部歌曲也補做沒處理完的歌：上游新增的 `submit_unfinished` 放 `leihu/web/common.py`（和 `queue_fine`、`queue_max` 一起，背景 `_resubmit`、`system.py` 的 `prioritize`、`library.py` 的 `upgrade_separation` 共用）。`upgrade_separation` 的 hunk 因工作目錄是 CRLF 套不上，照上游內容手動改。
- 高品質人聲模型失敗改用標準模型、損壞的模型檔自動重新下載：`separate_uvr`、`vocal_model`、`karaoke_model`、`gpu_worker.t_separate` 自動套上。這個 commit 做了下一版第 5 批「第一段分離兩層退回」的大部分，第 5 批（PR #17，草稿）之後 rebase 到這裡、改用上游的寫法。
- 版號：照 3.15 改成 2.3.5.1，`OWN_CHANGES` 的 `VERSION`、`help.html`、`index.html` 規則改成 2.3.5；`leihu.nsi` 保留測試版開關。
- 驗證：v2.3.5 `app.py`、`pipeline.py` 的 477 個最上層定義都找得到；上游這次改的 14 個和上游相同，fork 也改過的只有 `VERSION`、`USER_AGENT`（版號）；上游沒改的定義同步前後都沒變（用暫時的比對腳本，註解不算）。漏移檢查（`--since=v2.3.4`）0 項。契約快照以 v2.3.5 重錄：144 個案例 119 個相同、25 個是已登記的 F1、D4、S15、D1、D1-後續，快照檔沒有變；`check_snapshot.py` 兩次都和快照相同、94 條路由都有案例。`uv run pytest` 247 passed。數值基準（CPU，測試計畫）`v2.3.5`、`43ddbb0` 各跑 1 次：異常都是「無」，`43ddbb0` 和 `v2.3.5` 逐檔核對 38／38 個檔案完全相同（這組素材的分離都沒有走到失敗退回）。

**v2.3.6 同步（2026-12-01）**：上游 6 個 commit 各一個同步 commit（`defmerge.py v2.3.5 v2.3.6 --next`，第一次正式用），版號 2.3.6.1，之後一個 fork 修正 commit。
- 開程式後自動補排沒處理完的歌（`unfinished_sweep`、`_unfinished_scan`）、補排改成背景工作 `resume`：放 `leihu/web/background.py`；`submit_unfinished` 沿用 fork 在 2.3.5 加的 `label`（Codex r5-5 的 `unfinished`），`LIVE_BACKGROUND`、`_resubmit`、`_restorable`、`_lead_fix_scan`、「優先處理」都同時處理 `resume` 和 `unfinished`。fork 的調整：搬移歌曲庫中不排新工作。
- 轉繁體只轉有簡體字的行、「回」不再被改成「迴」（`_has_simplified`、`fix_hui`、`fix_hui_text`，在 `pipeline.py`），背景修正舊歌詞（`fix_hui_library`）；修正舊版 s2twp 改壞的用詞（`twp_fix_pairs` 等放 `leihu/core/lyrics_search.py`，`twp_fix_library` 放 `background.py`）。fork 的調整：記號 `.hui_fixed`、`.twp_fixed.json` 放 `P.DATA`（S28），每首歌在 `library_writer` 裡（69），解除安裝的刪除清單、`.gitignore`、conftest 一起加。
- 主唱補回只搬有歌詞的地方、把誤搬的間奏搬回合音（`LEAD_FIX_V = 3`、`_span_mask`、`undo_misplaced_lead`，在 `leihu/core/separation.py`）。fork 的調整：`undo_misplaced_lead` 和 `fix_lead_gaps` 一樣先 `invalidate_variants`、標記 `pitch_stale`，用 `_replace_stems` 兩軌一起換（69、70）；`lead_fix_job` 合併 `stems_done`、`pitch_stale`。
- defmerge 新增的定義有兩處漏了上游的註解、空行不同（`_HUI_KEEP` 前、`lyrics_search.py` 的段落開頭、`LEAD_FIX_V` 後一行），換成上游原文。拆檔後 `app.py` 的 `main()` 每次都衝突，照 fork 的 `if not P.NO_BACKGROUND` 寫法加執行緒和 import。契約沙盒（`serve_upstream.py`）替換三個新的背景工作。
- 審查（Codex CLI 一輪、另開 session 驗證）：沒有漏搬；上游這次帶進來的邏輯有 7 項問題，都修了（fork 修正 commit）：背景修正歌詞會蓋掉連網期間存的歌詞（P1，寫回時 `_META_LOCK` 裡重讀）、網路暫時失敗也記完成（P2，上游也是）、`fix_hui_library` 先跑把「迴圈」「遞迴」改壞讓 twp 修不回來（P2，上游的錯誤，`_HUI_KEEP` 加兩個詞）、`resume` 沒進佇列保存、直播中優先處理 `resume` 仍暫停、記號檔沒進 `.gitignore`／conftest、測試假通過（P3）。
- 驗證：上游 v2.3.6 `app.py`、`pipeline.py` 的 496 個最上層定義都找得到；上游這次改的定義 20 個和上游逐字相同，其餘是 fork 的調整或版號。漏移檢查（`--since=v2.3.5`）0 項；契約比對 144 個案例 119 個相同、25 個已登記，`check_snapshot.py` 兩次相同、94 條路由都有案例，快照不用重錄。CPU 數值基準（測試計畫 refactor，真實歌曲 4 首）：`d86a51e` 和 `v2.3.6` 38／38 相同，異常「無」（修正 commit 只改背景工作、佇列、優先處理，不影響輸出）。`uv run pytest` 574 passed。
- 沒有驗證：顯示卡上的數值基準、效能基準；twp 實際連 lrclib、網易、酷狗（測試用假的抓取）；直播偵測與安裝的實機測試。

**v2.4.0 同步（2026-12-04）**：上游 5 個 commit 各一個同步 commit（`defmerge.py v2.3.6 v2.4.0 --next`），版號 2.4.0.1。
- 介面精簡、歌曲庫按鈕、歌詞待修位置：只改前端，照上游。上游把歌曲卡的刪除改成 `delSong`（DELETE 失敗時顯示錯誤、不清掉畫面），fork 原本在刪除按鈕上的同樣修正拿掉。
- 分離品質自動（`load_config` 固定 `auto`、`NO_GPU_NOTE`、`separate_uvr` 沒有顯示卡時寫說明）：和上游相同。開了實驗的 DirectML（`LEIHU_DIRECTML=1`）時 `cuda_ok()` 是 False，也會顯示「沒有偵測到顯示卡」；文字寫「高品質模式需要 NVIDIA 顯示卡」，照上游不改。
- 只開一個練唱台（`desktop.app_title`、`already_running`）：和上游逐字相同。互斥鎖用程式資料夾當名字，和 fork 的 `find_instance`（3.18）並存：鎖先擋第二份，第一份照舊找已在跑的伺服器埠。`run_dev.py` 從 worktree 啟動，鎖的名字和安裝版不同，不會互相擋。
- 自動合唱模式（`_split_text`、`_split_note`、`auto_group_old`，在 `leihu/core/separation.py`）：和上游相同。fork 的調整：`lead_fix_job` 合併上游的 `group_auto_pending` 和 fork 的 `stems_done`、`pitch_stale`（69）。`_lead_fix_scan` 的「舊歌改用合唱模式」照 fork 的掃描結構：旋律要補做的歌先走補做；等直播、搬移後歌曲庫換了就結束這一輪；用 `_busy` 判斷任何標籤（上游列標籤）；改 meta、排工作放在新的 `_submit_auto_group`，和 `_submit_leadfix` 一樣登記成寫入者。上游在掃描裡讀分軌、切合唱模式後排旋律的那段，fork 本來就在 `_lead_gap`，切換時在那裡排。測試：`tests/test_upstream_240.py`（4 個）。
- `search_lyrics_later` 兩個 commit 都衝突：保留 fork 的 `library_writer` 和搬移後的新位置，只換上游的提示文字。
- 驗證：上游 v2.4.0 `app.py`、`pipeline.py` 的 499 個最上層定義都找得到；上游新增的程式行只有 10 行和現在不同，都是上面的 fork 調整或版號（用暫時的比對腳本）。漏移檢查（`compare_upstream.py v2.4.0 --leak`）0 項。契約（內嵌 Python）144 個案例 111 個相同、33 個已登記、未預期 0、異常 0；`check_snapshot.py` 兩次相同、94 條路由都有案例，快照不用重錄。`uv run pytest` 666 passed，`-m upstream` 13 passed，`ruff`（CI 的兩條）通過。
- 審查（Codex CLI 一輪、另一個 Opus 審查者一輪）：沒有漏移，fork 的寫入者登記、`_busy`、`pitch_stale`、`P.DATA` 沒有被蓋掉。修了 5 項（fork 修正 commit）：
  - A（P2，上游的錯誤）：自動切成合唱模式後，「要重新分析旋律」只靠 `group_auto_pending` 和不進佇列保存的 `leadfix`，`step_pitch` 又在分析前就清掉標記：關程式、分析失敗或讓位重做後，meta 是合唱模式、旋律卻還是只用主唱，之後不會補。改成切換時已經有旋律就標 `pitch_stale`（走 fork 的補做旋律），`group_auto_pending` 和 `pitch_stale` 一樣在旋律寫好之後才清。
  - B（P2，上游的錯誤）：2.3.x 按過「改回只用主唱」的歌只留下 `"vocal_mode": null`、沒有 `vocal_mode_user`，升級後會被 `auto_group_old` 改成合唱模式。新增 `user_vocal_mode(meta)`：有 `vocal_mode` 這個 key、又不是自動切換的也算使用者選過；`_split_note` 和掃描的預篩都用它。
  - C（P2，和 fork 22 衝突）：上游 `load_config` 把分離品質固定成 `auto`，fork 22「選高品質照用」的出口跟著沒了；上游前端的選單也只剩 `auto`（`high` 存著也會在下次儲存設定時被洗掉），所以照上游一律 `auto`。顯示卡記憶體不到 `HQ_MIN_VRAM`（6 GB）改用標準模型時，進度加 `LOW_VRAM_NOTE`、歌曲下方寫原因（含「分離」，重新分離時會清掉）；「用高品質人聲模型重做全部歌曲」的錯誤訊息一起改。設定頁的說明沒改（要加 `OWN_CHANGES`）。
  - D（P2，fork 測試）：`test_upstream_240.py` 改成記下事件順序，斷言改 meta、排工作時在寫入者登記裡；補拿不到登記、等待中歌曲庫換了的案例。
  - E（P3，上游也有）：等直播的期間歌被刪了，`P.song_dir` 丟 `UserError` 讓整輪掃描中斷；`_submit_auto_group` 接住、跳過這首。另外把條件式換回括號斷行（同步時手動解衝突把 `\` 續行弄掉了）。
  - 記下沒改的（上游的前端與細節）：說明頁還寫著已移除的「用最高品質人聲分離重新辨識」「合唱模式」；自動切成合唱後重新分離、不再判定主唱太小時，提醒被拿掉但仍是合唱模式；正式版和測試版同時開著時，視窗標題相同，`already_running` 可能把測試版的視窗帶到最前面（fork 特有）。
  - 前端 2 項（上游的錯誤，之後補修，`OWN_CHANGES` 登記 8 條）：全部暫停時 `#jobs-bar` 整條藏掉，連「展開排隊清單」也看不到，要先恢復處理才能整理佇列，改成暫停時留著、只藏「全部暫停」；「顯示」「⋯」選單點按鈕打開後焦點在按鈕上，Esc 掛在選單上收不到，改掛在 document（關掉後焦點回按鈕）。瀏覽器實測：Esc 關選單、暫停時展開按鈕與「繼續處理」都在，沒有 console 錯誤（暫停列用假的 `/api/status` 資料呼叫 `syncPauseBar`，沒有真的排隊工作）。
  - 修正後：`uv run pytest` 671 passed（`test_upstream_240.py` 9 個；拿掉程式修正時 5 個失敗），`-m upstream` 13 passed，漏移 0 項，契約未預期 0、異常 0、快照兩次相同。
- 合併後再審（另一個 Opus 審查者，範圍 `b2f04aa..8810054`）：沒有 P1、P2；修了 6 項 P3：
  - 測試沒守住：e2e 的 Esc 測試「焦點回按鈕」沒作用（點按鈕後焦點本來就在按鈕上），加「焦點在選單裡」的案例；低記憶體測試分不出是哪一段進度，改成兩段分別斷言；e2e 測試失敗時攔截中的 `/api/status` 在關分頁時才回來，錯誤算到下一個測試的 setup，`page` fixture 關掉前先 `unroute_all`；e2e 測試說明的 commit 改成合併後的 `09911c2`。
  - 訊息不準：「高品質分離」只把主唱那段改成高品質，低記憶體說明原本寫「這首用標準模式」，改成「人聲與伴奏用標準模式」（`LOW_VRAM_NOTE` 改成「用標準模型」，兩段各自標）；「用高品質人聲模型重做全部歌曲」依實際原因回錯誤（沒有顯示卡、記憶體不到 `HQ_MIN_VRAM`、這次開程式連續失敗先停用）。
- 2.4.0.1 發版後（發版前 Codex 審查發現，`laptop-2.4.0.1-test.md` 寫「不要按」）：「用高品質人聲模型重做全部歌曲」（`upgrade_separation`）原本先看 `hqv_ready()`、沒下載就開始下載約 640 MB 的模型，之後才看顯示卡；沒有 NVIDIA 或記憶體不到 `HQ_MIN_VRAM` 的電腦永遠不會用高品質，是白下載（上游從 2.1.0 就是這個順序）。改成先看 `cuda_ok()`、`hq_vram_ok()`，不符合直接回原因、不下載；`load_config` 固定 `auto`，`_uses_hq` 只看這兩項，判斷和 `vocal_model` 一致。回歸測試 `test_upgrade_separation_no_download_without_gpu`（拿掉修正時 2 個失敗）；`test_upstream_235.py` 重做全部歌曲的 fixture 補上有顯示卡。契約案例 `upgrade_separation_not_ready` 在沙盒（沒有顯示卡）改回「沒有偵測到顯示卡」，`RULES` 登記 F2，以 `compare_upstream.py <工作樹的 git stash create> --record --base=v2.4.0` 重錄（相同 110、有差異 34，未預期 0、異常 0，快照只改這一行），`check_snapshot.py` 兩次相同、94 條路由都有案例。
- 沒有驗證：數值基準、效能基準（這個 worktree 沒有接 `Leihu-singsing-private`；自動合唱模式、分離品質固定 `auto` 會改變部分歌曲的旋律與分離模型，和上游相同）；`already_running` 的實機測試（第二次開啟的訊息框、把視窗帶到最前面）；前端改版的畫面；6 GB 門檻的說明在真的顯示卡上的樣子。

**v2.4.1、v2.4.2 同步（2026-12-12）**：上游 12 個 commit（2.4.1 的 2 個、2.4.2 的 10 個）各一個同步 commit（`defmerge.py v2.4.0 v2.4.2 --next`，`6714b90..bfb5c7e`），版號中間是 2.4.1.1、最後 2.4.2.1。之後另開一個 fork 修正 commit（`8462af6`），避免後面的 `--next` 再衝突。
- 歌曲說明收掉（2.4.1：`is_info_note`、`dismiss_notes` 放 `leihu/core/lyrics_search.py`，兩條 `/api/notes` 路由放 `leihu/web/library.py`）：開歌曲時自動收掉「已自動…」的說明，放進 fork 的 `library_write_slot` 的 `if w`（搬移中不寫）；`security.MOVE_BLOCK` 加 `/api/notes`（搬移中按「清除所有說明」會寫到舊歌曲庫）。`index.html` 的更新連結保留 fork 的，`claude-chip` 照上游加 `hidden`。
- 本機對齊（2.4.2：`leihu/core/voice_align.py` 新增 10 個定義、`leihu/web/lyrics.py` 的 `local_align`）：`jobs` 從 `.common` 取；`local_align_job` 寫回改用 `mutate_meta`（A2），meta 已刪不重建。Claude 對齊換成上游的 `match_lines` 流程，保留 fork 的 `library_writer_since(gen)`、刪歌不回 500、`_save_aligned`（加 `align_ratio`），送出前先讀好逐字時間。`step_lyrics` 保留 fork 的手動版保護（`_keep_manual`），只把 `"aligned"` 加進保留的來源。
- 對齊精準度（`_global_align` 等 3 個 commit）：和上游相同；各補一個測試（副歌重複、對上的字不到七成不寫逐字時間、聽錯但旁邊有對上的字）。
- 前端 5 個 commit（逐字調整、歌詞文字框搜尋、逐字微調視窗等）：照上游，`+`／`-` 行和上游 commit 逐行相同。Claude 對齊的 `afterAlign` 保留 fork 的 `libGen`、歌曲編號檢查。
- 契約：3 條新路由加案例（`notes_dismiss`、`notes_dismiss_all`、`align_local_empty`：空的歌詞回 400、不排工作），路由數 94→97（`test_smoke` 98）。既有測試改用新的 Claude 回覆格式（`times` → `matches`）、fixture 補逐字時間，斷言不變。
- 審查：計畫階段 Codex CLI 一輪、sub agent 四輪。
- 驗證：`pytest` 1196 passed（exit 0；`test_upstream_242.py` 36 個）、`-m upstream` 13 passed、`ruff check --select E9,F .` 和 `ruff check tests` 都過；漏移檢查（`compare_upstream.py v2.4.2 --leak`）0 項。契約（內嵌 Python，`--record --base=v2.4.2 --twice`）147 個案例 112 個相同、35 個已登記、未預期 0、異常 0，兩次相同；`check_snapshot.py` 兩次相同、97 條路由都有案例。
- 沒有驗證：數值基準、效能基準（這個 worktree 沒有接 `Leihu-singsing-private`）；本機對齊實際跑 faster-whisper、Claude 對齊實際連線（測試用假的辨識結果和回覆）；逐字微調視窗在瀏覽器裡的操作（只有 node 測試切出來的函式）；直播與安裝的實機測試。

**v2.4.3 同步（2026-12-21）**：上游 12 個 commit 各一個同步 commit（`defmerge.py v2.4.2 v2.4.3 --next`，`9898076..dfa9eeb`；3 個只改舊前端的是空 commit），新前端另一個移植 commit，版號 2.4.3.1。

- 和上游改法不同的地方：手動版歌詞保護併上 fork 的「清空也算」規則（`_keep_manual`、`RESTORING` 從此沒有作用，已刪除）；`back_ranges` 改分軌走 `invalidate_variants`、`pitch_stale`、`_replace_stems`，工作標籤 `back`、輸入驗證；本機對齊、Claude 對齊保留取消、`library_writer_since`、`mutate_meta`。
- 行為改變：自己調整過的歌詞重新辨識不再覆蓋（`test_review_issues.py` 原本要求覆蓋的測試改成保留）。
- Codex CLI 審查一輪，7 項都是上游就有的，修了 6 項（另一個 fork commit）：主唱補回不動指定合音段落、合唱模式的強制對齊用主唱＋合音、韓文不走強制對齊、沒唱的句子用內插時間、需檢查標記只拿掉處理的那一句、Claude 對齊缺逐字辨識時的提示。沒修：改小或清掉 `back_ranges` 不會把已搬到合音的聲音搬回來（要留原始分軌；重新分離即可還原）。
- sub agent 審查兩輪（Sonnet、high）：合音段落的需檢查判斷用主唱＋合音、歌詞備份只有連續手動儲存才節流（契約 `L1`）、對齊完放掉 MMS 模型、沒時間的句子從前一句最後一個字起算、需檢查標記在全形空白與移字到別句時的處理。沒修：`_romanize`／`force_align` 沒有測試（要 `pypinyin`、torch）。
- 再審一輪（Opus、high，review-hub）：沒有必改。修了 `fix_lead_gaps` 歸零 `back_ranges` 後剩不到 1 秒仍照搬、契約 `L1` 也放行「-」（漏移）、同名備份遮罩後撞 key（加 `#2`）、帶重音符號和西里爾字母的歌詞改走舊對齊（`can_align`）、切換／匯入／套用歌詞時清掉 `lyrics_check.json`。審查說註解「2.4.2.1 實測」被改成「2.4.2」是誤判：`test_version_matches_everywhere` 不允許前端原始碼有非目前版本的 4 段版號。契約快照重錄後內容不變，`check_snapshot.py` 150 案例兩次相同，`--leak` 0 項。
- Codex 深度審查（high）：修了同一毫秒的歌詞備份互蓋（檔名加序號）、需檢查清單裡副歌重複的句子插入歌詞後配到同一句（一對一配對）、`back_ranges` 重疊時合音被加兩次（`mms_align.mix_back` 取聯集）、`fix_lead_gaps` 剩 0.96 秒四捨五入成 1.0 仍照搬（先比較再進位）。沒修：兩個字的句子句首黏字修正（`voice_align` 前綴過濾，上游 3f293da 刻意如此，兩個字分不出哪個錯）。
- 整個分支審查（Opus、high，分兩批，review-hub）：沒有必改，建議 5 項、可選 9 項都修了。主唱補回判斷前先把 `back_ranges` 在兩軌當成沒聲音，背景掃描（原本沒看 `back_ranges`）和實際搬移共用 `lead_gap`；副歌的需檢查照「第幾次出現」配對；`clear_check` 刪不掉清單檔時改寫成空清單、不回 500；重新辨識換掉歌詞、復原到對齊前（`PUT lyrics` 的 `clear_check`）也清清單；Claude 對齊途中換歌，失敗訊息不寫進別首；逐字調整中拉字級，關掉後回到原本的顯示方式；`back_ranges` 型別不對的段落略過；`requirements.txt` 補 `pypinyin`；契約遮罩認得同毫秒備份的序號。驗證：`pytest` 1358 passed、`-m e2e` 25 passed、`npm run build`、`npm test`、`ruff`、契約未預期 0／異常 0（快照不變）、`check_snapshot.py` 150 案例兩次相同、漏移檢查 0 項。
- 再審一輪（使用者提供的報告，5 項都成立、都修了）：`save_check` 寫入失敗只記錄，Claude、本機對齊照樣存歌詞和來源（原本付費後回 500）；已套用的合音段落記在 `back_ranges_done`，重跑不會把淡入淡出處再搬一次，新分軌換上前清掉（剩一個空檔：換完分軌、還沒記下之前被強制關閉）；貼上框帶入歌詞時展開一行多個時間的副歌；句子開頭跟著第一個字時不越過下一句；`back_ranges` 的 API 和讀檔共用 `range_num`，布林值回 400。驗證：`pytest` 1368 passed、`-m e2e` 25 passed、`npm run build`、`npm test`、`ruff`、契約未預期 0／異常 0（快照不變）、`check_snapshot.py` 150 案例兩次相同、漏移檢查 0 項。
- 契約：3 條新路由加案例，路由數 97→100；匯出放一頁空殼新前端（舊前端刪除後 `page_index` 是 503）；`lyrics_history` 檔名遮罩。
- 逐行核對：上游 diff 的後端行只缺改寫過的行和版號；`app.js`、`index.html`、`help.html` 的中文字串都在 `frontend/src`（除了本次改過的韓文說明）。
- 驗證：`pytest` 1336 passed、`-m e2e` 24 passed、`npm ci && npm run build && npm test`、`ruff`、`check_snapshot.py`（150 個案例兩次相同、100 條路由）、漏移檢查 0 項。
- 沒有驗證：MMS 模型下載與實際對齊、顯示卡路徑、Claude 實際呼叫、安裝檔打包、數值基準、瀏覽器裡手動操作。MMS 模型下載沒有核對 SHA-256（同上游）。

**v2.4.4 同步（2026-12-22）**：上游 4 個 commit 各一個同步 commit（`defmerge.py v2.4.3 upstream/main --next`，`3911d83..2a357d5`），舊前端的改動在同一個 commit 移植到 `frontend/src`，版號 2.4.4.1；fork 的修正另開 commit。

上游這版修的很多是 fork 也處理過的地方，逐項比較後決定：

| 項目 | 採用 | 理由 |
|---|---|---|
| 主唱補回不動指定合音段落 | fork 的判斷，加上游的重新套用一次 | fork 的背景掃描和實際搬移共用 `lead_gap_check`（原 `lead_gap`）；上游的 `back_ranges_v` 能救回以前被搬錯的歌。已在 `back_ranges_done` 的只補記版本，不再搬一次 |
| 失敗的檢查不重讀、歌詞改過先等 10 分鐘 | 上游，加 fork 的條件 | fork 原本每 5 分鐘重讀。真的排進佇列才記成試過：搬移中沒排成的下一輪再來 |
| 「需檢查」清單 | 合併 | 標準和重篩用上游；寫入失敗不擋存歌詞、副歌一對一配對留 fork |
| 分離暫存 `_sep` | fork | `separate_uvr` 的 `finally` 已經會清，不加上游的 `_step_separate`；強制關閉留下的由上游的 `clean_song` 清 |
| 自動清理 | 上游的規則，fork 的寫入隔離 | 移調版本先整個改名移走再刪，移不走就留著。每首各自登記成寫入者（69）；搬移中、換庫、外接硬碟沒接上就停；有工作在排或在跑的歌不碰。錄音、`original.*`、`.bak`、`lyrics_history` 不在清單內 |
| 移調 | 合併 | 上游三軌平行讀取，fork 邊做邊存（記憶體較少）和 `.stale` |
| 找已開啟的練唱台 | 合併 | 上游 `port_busy` 先略過空埠，剩下的用 fork 的平行連線（Windows 保留的埠也綁不了） |
| 啟動畫面 | 上游，改換頁方式 | `load_url` 會把「啟動中」留在上一頁，按上一頁就出不來；改用 `location.replace` |
| 各軌組合響度 | 上游的算法，改成分段 | 上游只濾波一次，但整首三軌的 float64 一起放。4 分鐘的合成歌，7 個數值三種做法都相同；多用的記憶體：舊版 808 MB、上游 1553 MB、分段 294 MB |
| 排回佇列放背景 | 上游，加 `library_writer` | 排到一半時不會開始搬移歌曲庫 |
| 錯誤紀錄換檔 | 上游，放 `DATA/logs` | 換名失敗照樣寫這一筆 |

- 只有 fork 才有的問題：移調版本閒置會被清掉，但音訊還在瀏覽器裡能播，按「匯出」會說還沒準備好；匯出前先備妥。
- 接受不改：直播中按「照常處理」時閒置門檻是 30 分鐘。
- 契約：`/api/ping` 加案例，路由數 100→101。
- Codex 審查一輪（整個分支），11 項都成立、都修了。3 項高：清理會碰到使用者自己放在歌曲庫裡的資料夾；剛回報準備好的移調版本可能被清掉；清到一半失敗可能只刪掉 `.stale`，讓過期分軌變成有效（只有 fork 有）。其他：`original.tmp` 會被當成暫存、快取內容不對會讓整份清單打不開、換歌曲庫時快取和「已檢查過」的記號沒有分開、排回下載會重複排、重新分離中斷後合音段落不補做、響度重算會重複跑。匯出準備期間換 KEY 會取消這次匯出，只改了訊息，沒有另外排一份工作。
- 整個分支再審一輪（Opus、high，review-hub），7 項都修了：清理 `_old_v*` 和 `v2_k*` 裡的暫存檔時也比對完整名稱（使用者放的 `_old_vocals` 會被刪掉）；大寫的歌曲資料夾用小寫編號查佇列和使用時間；啟動畫面換頁逾時退回 `load_url`，不當成伺服器啟動失敗；試聽檔改不了時間照樣能聽；同一首歌的下載只排一份；兩個測試沒測到或可能偶爾失敗。這些修正沒有再審。
- 合併（PR #92）前再審一輪（Opus、high，review-hub）：沒有必改和建議，5 個可選另開分支修：排回佇列時，使用者先排的工作已經包含同樣步驟就不再排舊的（只包含一部分的照排，例如上次是整首處理、使用者只排分離，會重做一次分離，不漏歌詞）；`yt_submit` 查和排在同一把鎖內；啟動畫面換頁抽成 `leave_splash`，測得到逾時退回；重篩條件改用 `CHECK_V`；響度說明更正。
- 上面 5 項的修正再審一輪（Opus、high，review-hub）：沒有必改，排回佇列那段 4 項都修了：取消了的工作不算使用者排過（原本會讓上次的工作永久不見）；使用者先排的最高品質、精細處理不再被舊的一般分離蓋掉；`resume`／`unfinished` 只當成會補旋律；逐項檢查，排回途中才排的也看得到。沒改：沒有歌詞的歌可能少搜尋一次線上歌詞；上次是整首處理（`all`）的一律照排。這些修正沒有再審。
- 驗證：`pytest` 1399 passed、`-m e2e` 25 passed、`npm run build`、`npm test`、`ruff`、契約未預期 0／異常 0（快照重錄：音檔改 `no-store`、新增 `ping`）、`check_snapshot.py` 151 案例兩次相同、漏移檢查 0 項（`_step_separate` 登記為刻意不移植）；瀏覽器（Playwright）：歌曲選單沒被裁切、導引音 440／880 Hz 且間隔靜音、匯出先備妥版本；啟動畫面用內嵌 Python 開 WebView2 小視窗確認。
- 沒有驗證：真實歌曲庫上的自動清理、打包後的安裝檔、`tests/numeric` 和 `tests/perf` 基準。

**v2.4.5 同步（2026-12-28）**：上游 7 個 commit 各一個同步 commit（`defmerge.py v2.4.4 v2.4.5 --next`），前端的改動在同一個 commit 移植到 `frontend/src`，版號 2.4.5.1。

| 項目 | 採用 | 理由 |
|---|---|---|
| 「這首的辨識語言」「重新辨識歌詞」 | fork（保留） | 上游拿掉了。語言也決定日文讀音要不要顯示；判斷錯時要能改，改完要能只重新辨識、不用連人聲一起重新分離 |
| 拿掉「逐句調整開始時間」和 `/timing` 視窗 | 上游 | fork 對這些功能的修正一起刪除；舊說明裡的名稱在 `SongRow.vue` 換掉 |
| 沒有歌詞可以參考時，用聲音找分到合音的主唱 | 上游 | 主唱、合音搬動後先重新量響度，再回報分軌完成 |
| 背景補量響度 | 上游，加 `library_writer` | 量不出來的歌不會每 10 分鐘重算 |
| 音量標準化用哪一種音軌組合 | fork（`_combo_key`、`comboKey`） | 上游只看拉桿有沒有到 50%：上限改成 24 dB 後，把伴奏拉到 45% 會照很小聲的合音加到上限 |
| 「已對齊」提醒 | 上游，不用 `aligned` 參數 | fork 對齊後畫面不會自己再存一次；復原到對齊前會一起清掉 |
| 主唱＋合音一起聽、沒有人聲的地方扣分、小聲的歌降低門檻 | fork | 早就有，門檻是 66 首實測的 |
| 用線上歌詞的句子時間防止跑掉 | 上游，配合 fork 的多種讀音 | 先選分數最高的讀音，再用同一種讀音限制範圍重對；自動對齊的歌詞本來沒有時間，不當參考 |
| `undo_misplaced_lead` 和 `_lead_fix_scan` 裡用到它的部分 | 上游（刪除） | 它把 2.3.5 以前誤搬到主唱的間奏搬回合音，2.3.6 起的版本打開歌曲庫時就會做完。從 2.3.5 或更早直接更新到這一版的歌，不會再自動搬回，要重新分離 |
| `align/local` 的 `dry` 參數 | 不移植 | 畫面用不到，而且會繞過處理佇列占用顯示卡 |

- 真模型（CPU，4 首）：改寫的 `viterbi` 不限制範圍時和 torchaudio 逐字相同；版本不同的〈知足〉（37% 一致）不套用參考；〈我懷念的〉跑掉的 1 句拉回來，需檢查 11 → 4 句，〈寧夏〉6 → 0 句；〈大火〉有 1 句和線上歌詞差 1 秒以上，照聲音維持原位。
- 漏移檢查 1 項是誤報：上游 `build.sh` 的複製清單拿掉 `timing.html`，fork 的清單本來就不同，已經拿掉。
- Codex 審查一輪（整個分支），6 項都成立、都修了：開歌和背景重算交錯時會整首用舊響度；背景掃描在搬移中可能修檔寫到舊位置；粗略分配的時間被當成對齊參考；負數的合音段落會排除大半首歌；自動對齊的歌沒有顯示「已對齊」；直播模式的提示還寫著「重新辨識」。這些修正沒有再審。
- 限制：這一版以前套用、原本沒有時間的線上歌詞沒有「時間是估的」記號，手動按本機對齊時仍可能拿來參考（七成以上句子一致才會用）。
- 驗證：`pytest` 2409 passed、安裝檔測試 67 passed（2 skipped）、`-m upstream` 13 passed、`-m e2e` 223 passed（審查修正後只重跑歌詞和播放相關的）、`npm test`、`npm run build`、`ruff`、契約未預期 0／異常 0（快照重錄）、`check_snapshot.py` 146 案例兩次相同。
- 沒有驗證：打包後的安裝檔、真實歌曲庫上的主唱補回和背景補量響度、`tests/numeric` 和 `tests/perf` 基準。
