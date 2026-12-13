# 舊前端廢棄計畫

## 目標

刪除舊前端 `static/index.html`、`static/app.js`，只留新前端 `frontend/src`（建置到 `static/v2`）。刪除前要先確認兩件事：

- 新前端的行為不少於舊前端。
- 舊前端測試守住的行為，新前端都有測試守住。

範圍外，照常保留：

- `static/style.css`：新前端也直接 import。
- `static/help.html`：由 `frontend/src/help` 產生。
- `static/timing.html`（`/timing`）、`static/overlay.html`（直播歌詞）。
- 圖示、字型、`song-list-template.csv`。

## 現況盤點（2026-12-13，`origin/refactor` 8d6da54）

### 執行路徑

- `leihu/web/system.py` 的 `index`：`/` 預設開 `static/v2/index.html`，以下兩種情況開舊前端：
  - 網址加 `?classic=1`。
  - 沒建置過 `static/v2`。
- `static/v2/` 在 `.gitignore` 裡，從原始碼直接跑而沒建置時，開到的就是舊前端。
- 安裝版：`installer/build.sh` 會先 `npm ci && npm run build`，再把 `static/v2` 放進安裝檔。第 8 行也還在複製 `index.html`、`app.js`。
- 自動更新：下載 Releases 的 `-Setup.exe`（`leihu/web/update.py`），安裝檔裡有 `static/v2`。安裝的人不需要 Node.js。

### 程式與工具

| 位置 | 依賴舊前端的地方 |
|---|---|
| `leihu/web/system.py` | `index` 的 `?classic=1` 和沒建置時的退路 |
| `installer/build.sh` | 第 8 行複製 `index.html`、`app.js` |
| `frontend/vite.config.ts` | 開頭註解寫舊前端在 `/?classic=1` |
| `tests/contract/compare_upstream.py` | `FRONT` 含 `static`。漏移檢查比對舊前端和上游，`OWN_CHANGES` 登記了大量 `static/app.js` 的 fork 修改 |
| `docs/refactor-port-plan.md` 3.21 | 同步上游時，前端改動要先進 `static/` |
| `frontend/UPSTREAM-SYNC.md` | 第 1 節「前提」提到舊前端和它的同步流程；2.2 的 `git diff` 範例列的是舊前端的檔名（上游的檔案，刪檔後照用） |
| `CLAUDE.md`、`README.md` | 已寫明舊前端廢棄（lydek/Leihu-singsing#75） |

### 測試

直接讀或切 `static/app.js`、`static/index.html` 的測試檔：

| 測試檔 | 測試數 | 內容 |
|---|---|---|
| `test_frontend_live.py` | 35 | 對話框、Esc、toast、直播、錄音、搜尋等 fork 修正 |
| `test_upstream_242.py` | 33 | 上游 2.4.2 同步後的前端行為（逐字微調、歌詞） |
| `test_review_perf.py` | 19 | 效能審查的前端修正 |
| `test_contract_rules.py` | 15 | `OWN_CHANGES` 規則；其中幾個讀 `static/app.js` |
| `test_fork_update.py` | 15 | 兩處讀 `static/index.html`：第 30 行檢查版號，第 256 行檢查下載連結指向 fork 的 releases |
| `test_frontend_raf.py` | 13 | 動畫迴圈 |
| `test_review_dimensions.py` | 12 | 審查修正（XSS、錄音清單等） |
| `test_romaji.py` | 1 | `roma2hira` |
| `test_default_frontend.py` | 2 | `/` 與 `?classic=1` 的選擇 |

- 上表共 145 個測試函式（`def test_` 的數量），其中測前端行為的約 110 個。大多用 `tests/jsslice.py` 切出 `app.js` 的函式，再用 node 執行。
- 新前端目前只有：
  - `frontend/scripts/check-lyrics.mts`、`check-keys.mts`（`npm test`）。
  - `tests/e2e/test_frontend.py`：Playwright 煙霧測試，開 `/`，`-m e2e` 才跑（CI 的 e2e job 會跑）。

### 功能對照（初步；第 2 階段的結果見附錄）

- 舊前端有 395 個元素 id（`index.html` 的 `id="…"` 加上 `app.js` 的 `.id = "…"`），其中 390 個在 `frontend/src` 找得到。
- 找不到的 5 個要逐一確認：
  - `judge-btn`：每句評分。新前端在 `SingPanel.vue` 改成核取方塊，要確認行為相同。
  - `lyr-rp`：歌詞面板的「重新分離…」。新前端有 `ReprocessDialog.vue`，要確認歌詞面板有沒有入口。
  - `sh-vocal-v`、`sh-back-v`、`sh-inst-v`：分享視窗音量滑桿旁的 dB 數字。
- `.kana-pop` 是 class，不是 id，新前端要另外確認。
- 含「fork（」或「fork：」的行：`app.js` 61 行（其中 14 個不同的 `Fxx` 編號），`frontend/src` 65 行。數量接近不代表一一對應，要逐條對照。

## 要先決定的事

1. **從原始碼跑、沒建置時要開什麼。**
   - 建議：回一頁純文字說明，寫「先在 `frontend/` 執行 `npm ci && npm run build`」，HTTP 503。
   - 替代：把 `static/v2` 建置結果 commit 進 repo（像 `help.html`）。缺點是每次改前端都有一包 hash 檔名的改動。
   - 安裝版不受影響。
2. **舊前端測試的處理**（已決定，2026-12-13）：
   - 每個測試先在新前端找到對應的檢查，或確認已不適用，舊測試才刪。
   - 不能只刪測試（全域規則）。
3. **上游前端改動怎麼跟進**（已決定，2026-12-13）：
   - 舊前端凍結，不再把上游的改動合併進 `static/index.html`、`static/app.js`。
   - 上游前端改了什麼照樣要看，才知道新前端要怎麼改：
     - 照 `frontend/UPSTREAM-SYNC.md` 2.2，用上游 tag 之間的 `git diff` 列出改動，逐個上游 commit 判斷。
     - 要的移植到 `frontend/src`，結論記在 `frontend/UPSTREAM-LOG.md`。
   - 同步時不會漏看：`defmerge.py` 碰到這兩個檔案列為「手動」並附上 `git diff` 指令；漏移檢查（`--leak`）在 `frontend/UPSTREAM` 還沒看到這一版、上游又改了這些檔案時算一項漏移。

## 階段

### 第 1 階段：凍結舊前端

- `tests/contract/compare_upstream.py`：
  - `static/app.js`、`static/index.html` 加進 `FRONT_SKIP`，跟 `help.html` 一樣不逐行比，報告另外列出。
  - 新增 `front_unseen`：上游在 `frontend/UPSTREAM`..新版本之間改了 `FRONT_SKIP` 的檔案，算一項漏移（取代原本逐行比的檢查）。
  - `OWN_CHANGES` 裡這兩個檔案的規則留著當紀錄，第 4 階段再刪。
- `tests/tools/defmerge.py`：新增 `FROZEN`。上游改了這兩個檔案時不合併，列為「手動」，並附上要看的 `git diff`。
  - `--next` 碰到只改了這兩個檔案的上游 commit，印 `--allow-empty` 的同步 commit，並提醒移植到 `frontend/src` 的檔案要一起 add。
- `tests/tools/upstream_map.py`：`.other.patch` 不含這兩個檔案，報告裡列出來。
- 兩支工具的 `FROZEN` 也包含 `static/help.html`（建置產生，原本會把衝突標記寫進去）；`test_frozen_lists_agree_across_tools` 檢查兩份清單一致，且都在 `compare_upstream.FRONT_SKIP` 裡。
- 文件：
  - `docs/refactor-port-plan.md` 3.21、`frontend/UPSTREAM-SYNC.md`：寫明凍結，上游前端改動照 UPSTREAM-SYNC 判斷後移植到 `frontend/src`。
- fork 的版號照 3.15 仍要手動改舊前端的 `index.html`，直到第 4 階段刪除。
- 不刪任何行為測試。
- 完成條件：`pytest` 通過，`test_defmerge.py`、`test_contract_rules.py` 有涵蓋凍結的測試。

### 第 2 階段：功能對照

- 逐條看 `app.js` 的 fork 修正註解和上面 5 個 id，每條記一行：
  - 新前端的位置。
  - 結論：已有、要補、不要（附理由）。
- 結果寫進本文件附錄，或另開 `frontend/LEGACY-PARITY.md`。
- 「要補」的項目在新前端補上，每項附測試。
- 完成條件：沒有「要補」的項目。
- **2026-12-13 完成**，結果見附錄。要補的 2 項已補上，各附一個 e2e 測試；第 3 階段盤點測試時又找到 1 項，也已補上（附錄第三列）。

### 第 3 階段：測試移到新前端

- 逐個看舊前端的約 110 個行為測試，在新前端找對應：
  - **純邏輯**（例如 `roma2hira`、歌詞處理、時間計算）：寫進 `frontend/scripts/check-*.mts`，直接 import `frontend/src` 的函式。
    - 不需要瀏覽器。
    - 有些邏輯現在寫在元件裡，要先抽成 `lib/` 或 `practice/` 的函式。
  - **DOM 與鍵盤行為**（對話框、快捷鍵、toast、焦點）：寫進 `tests/e2e/`（Playwright）。
    - 2026-12-13：e2e 改測新前端。CI 的 e2e job 先建置 `static/v2`，`conftest.py` 在沒建置時直接失敗；測試只用畫面上的元素和 HTTP API（開歌按「練唱」、換歌用 `/api/remote/open`），不再呼叫舊前端的全域函式。
  - **已不適用**（例如舊前端特有的 DOM 搬移）：記理由，不移植。
- 每個測試記一行：舊測試名稱、新檢查位置。
- 完成條件：每個舊測試都有對應的新檢查，或記好不適用的理由。
- **2026-12-13 開始**：e2e 改測新前端；盤點結果和各測試的狀態見附錄。盤點時找到一個第 2 階段漏掉的 fork 修正（逐句調整視窗的輪詢），已補上。
- **純邏輯這批已移植**：`frontend/scripts/check-*.mts` 共用 `stub-dom.mts`（假的 `document`、`localStorage`、記下顯示過的 toast），各檔自己換 `fetch`、計時器、`getUserMedia`、`AudioContext`。要測的函式在原檔加 `export`；播放判斷抽成 `playbackStep`。
- **e2e 這批已移植**：鍵盤、焦點、對話框、直播清單寫進 `tests/e2e/test_frontend.py`；其中只測邏輯的（畫面迴圈、本機對齊、換歌關微調視窗）改放 mts，比 e2e 好測。附錄的「部分移植」「待移植」都清空了，第 3 階段完成。
  - 移植時找到 fork（F3）在 Chromium 沒生效：「滑鼠點過的按鈕按 Space 照舊播放」靠 `:focus-visible` 分辨，但 Chromium 在按鍵的當下就讓滑鼠點過的按鈕也變成 `:focus-visible`，結果一律變成按那個按鈕。新前端改用 `lib/dialogs.ts` 的 `spaceForButton()`：記下滑鼠最後按的按鈕；`static/timing.html` 照同樣做法改，e2e 加 `test_timing_window_space_on_buttons`（「照留」的 node 測試模擬不到這個瀏覽器行為）。

### 第 4 階段：刪除舊前端

- 刪 `static/index.html`、`static/app.js`。
- 第 3 階段已有對應的舊測試一起刪，刪完跑 `ruff check tests` 清掉用不到的 import（CI 的 ruff 開了 `F`）。`tests/jsslice.py` 要留：測 `timing.html`、`overlay.html` 的測試還在用（見附錄「照留：和舊前端測試同檔」）。
- `leihu/web/system.py`：
  - 拿掉 `?classic=1`。
  - 沒建置時照第 1 項決定處理。
  - 改寫 `test_default_frontend.py`。
- `installer/build.sh` 第 8 行：不再複製 `index.html`、`app.js`。
- `test_fork_update.py`：
  - 版號檢查改讀 `frontend/src/lib/jobs.ts` 的預設版號（`/api/status` 回來之前顯示的那個）。
  - repo 網址的檢查改掃 `frontend/src`；`index.html` 的下載連結那兩行拿掉，新前端的更新連結由 `/api/update` 回傳。
  - 細節見附錄「第 3 階段測試對照」的「改讀新檔」。
- 修改這些文件與註解：
  - `CLAUDE.md`、`README.md`：舊前端已移除。
  - `frontend/vite.config.ts` 的註解。
  - `frontend/UPSTREAM-SYNC.md`。
- 完成條件：
  - `pytest`、`npm test`、`npm run build` 都通過。
  - `-m e2e` 通過。
  - 安裝檔建置成功。
  - 實機開啟安裝版確認畫面。
- **2026-12-14 程式部分完成**：
  - 刪了 `static/index.html`、`static/app.js` 和附錄裡「已移植」「不適用」的 50 個舊測試（`test_romaji.py` 整個檔案），連同只有它們用的 helper；`jsslice.py` 的 `js_span` 沒人用了，一起刪，`where` 改成必填。
  - 沒建置時 `/` 回 503 純文字，寫明在 `frontend/` 執行 `npm ci && npm run build`（第 1 項的決定）；`?classic=1` 也開新前端。
  - `compare_upstream.py` 的 `OWN_CHANGES` 刪掉這兩個檔案的規則。`FRONT_SKIP`、`defmerge.FROZEN`、`upstream_map.FROZEN` 照留：上游還在改這兩個檔，同步時照樣要列出來、提醒看 `frontend/UPSTREAM-SYNC.md`。
  - `test_contract_rules.py::test_leak_front_s1_rules_do_not_swallow_other_changes_on_the_line` 刪掉，沒有照附錄寫成常數：它測的 S1 規則是 `app.js` 的，規則刪了就沒東西可測。「規則只放行登記時的整行」由 8d 的兩個測試（`help.html` 的新增、刪除側）涵蓋。
  - 安裝檔：`build.sh` 不再打包這兩個檔。Codex 審查找到「更新」（含程式內更新的 `/S`）走 `keep`、不清 `static`，舊版留下的檔案還開得到；`leihu.nsi` 在複製 payload 前另外刪這兩個檔（`test_default_frontend.py` 檢查）。
  - 主畫面初始版號改在 `frontend/src/lib/jobs.ts`，`refactor-port-plan.md` 3.21 的版號步驟跟著改。
  - 還沒驗證：安裝檔建置（本機沒有 makensis，看 CI 的 installer workflow）、實機開啟安裝版。

### 第 5 階段（可選）：清 `static/style.css`

- 找出只給舊前端用的規則，例如 `.modal` 外框。
- 確認新前端沒用到才刪。
- 只做刪除，不改樣式。
- **2026-12-14 完成**：
  - `style.css` 現在只有新前端（`main.ts` import）和 `static/timing.html` 在用。每條規則的 class、id 拿去比對 `frontend/src`、`timing.html` 的字串（模板屬性、`classList`、選擇器）。
  - 只給舊前端用的是 `.modal`、`.modal:not([open])`、`.modal::backdrop`（舊前端的 `<dialog class="modal">` 外框），已刪。新前端的對話框是 `<dialog class="sheet">`。第一次比對把 `aria-modal`、`dialog:modal` 當成用到 `.modal`，結論寫錯；Codex 審查找到後改正。這幾行 fork 原本就把上游的 1 行改成 4 行，刪掉後和上游的差異只剩 1 行。
  - 沒人用的還有 `.keyval`、`#sh-audio`、`.set-adv summary`、`.set-adv > .field`：刪除前的舊前端也沒用，是上游 `style.css` 原樣的規則。不刪：對畫面沒影響，刪了上游改到這幾行時會變成三方合併衝突、漏移檢查也要多登記。
  - 比對看的是字詞：class 名稱剛好是常見字、在別的字串出現過，會被當成有用到。Codex 另外逐條核對過，除了 `.modal` 沒有別的舊前端專用規則（`.row`、`.file` 有實際用途；`.hi`、`.mid`、`.lo` 等是動態產生的）。

## 風險

- **從原始碼跑的開發者**：沒建置時不再有可用的畫面，要先裝 Node.js 並建置。測試環境要確認 e2e 和 CI 會先建置。
- **對照遺漏**：舊前端的 fork 修正散在註解裡，第 2 階段只靠人工對照可能漏項。第 3 階段的測試對應是第二道檢查。
- **上游同步**：上游仍只改它自己的 `static/app.js`。
  - 凍結後，上游的改動不會自動進到任何地方，要照 `UPSTREAM-SYNC.md` 看 diff、判斷、移植到新前端。
  - `defmerge.py` 的「手動」會提醒，漏移檢查會擋住還沒看過的版本，但判斷要人做。
- **CI 的 e2e 原本測的是舊前端**（e2e job 沒有建置 `static/v2`）。第 3 階段已改成先建置、只測新前端，見上面第 3 階段。

## 附錄：第 2 階段功能對照（2026-12-13，`origin/refactor` e80d451）

範圍：`app.js` 含「fork（」或「fork：」的 61 行（寫成「（fork）」的 4400 行沒搜到，第 3 階段才補上，見下表），以及新前端找不到的 5 個 id 和 `.kana-pop`。方法：讀舊程式保護的行為，再讀新前端實際的邏輯比對，不只比函式名稱。沒有逐項實機操作。

**要補（已補）**

| 舊前端 | 內容 | 新前端 | 測試 |
|---|---|---|---|
| `index.html` `#judge-btn`（`app.js` 3447、3452） | 「顯示 ▾」裡的「每句評分」開關，和「我的演唱」的勾選框是同一個設定。上游 v2.4.2 還在，`Changelog.vue` 也寫它在「顯示 ▾」裡；新前端移植時漏掉。 | `PracticeView.vue` 的 `#disp-pop` | `test_judge_toggle_in_display_menu` |
| `app.js` 1498（F4 審查） | 排隊清單重排時，被搬動那列裡的焦點放回去。新前端靠 Vue 的 keyed `v-for` 重排，Chrome 搬動帶焦點的節點時焦點掉回 body，鍵盤按 ▲▼⤒ 後要從頭 Tab。 | `JobsList.vue` 的 `onBeforeUpdate`／`onUpdated` | `test_queue_reorder_keeps_focus`（拿掉 `focus()` 會失敗） |
| `app.js` 4400（fork，第 3 階段盤點測試時才發現） | 逐句調整視窗關掉一分半鐘左右後清掉 `TP.owner`，`tpSync` 跟著停；重開時 `TP.idle` 歸零。新前端只停輪詢、沒清 owner，視窗關掉後仍定時 POST `/api/timing/state`；`idle` 是區域變數，重開也不歸零。 | `practice/lyricsPanel.ts` 的 `TP.idle`、`tpPoll` | `test_timing_window_poll_stops_and_reopen_restarts_count`（拿掉任一半都會失敗） |

**不要**

| 舊前端 | 理由 |
|---|---|
| `app.js` 362（2.4.0 審查）：小選單 Esc 掛在 document、焦點還給按鈕 | 新前端用原生 `popover="auto"`＋`popovertarget`，瀏覽器自己處理 Esc、點外面和焦點歸還（`lib/pops.ts`）。 |
| `#lyr-rp`：歌詞面板的「重新分離…」 | 和「⋯ › 重新分離…」（`#more-reprocess`）重複；新前端保留後者，開同一個 `ReprocessDialog.vue`。 |

**已有**（新前端位置）

| `app.js` 行 | 標記 | 新前端 |
|---|---|---|
| 59 | F5 | `lib/api.ts:14` |
| 177 | F8 | `lib/library.ts:33-37` |
| 486、601 | 2.4.2 同步 | `practice/fineTune.ts:36、41、150` |
| 574 | F1 | `practice/fineTune.ts:124` |
| 642、649 | 2.4.2 同步、fork | `practice/fineTune.ts:192-202` |
| 692 | F3 | `practice/fineTune.ts:239` |
| 917 | Codex 全面審查 | `practice/engine.ts:880-882` |
| 1099、1142、1152、1285 | F15 | `practice/live.ts:199`、`views/LibView.vue:111、273-279`、`components/SongRow.vue:140` |
| 1495、1526、1546、1602 | F4 | `components/JobsList.vue`（`:key="j.id"` 沿用同一列） |
| 1675、1683 | 2.4.0 審查、第 7 批 | `components/JobsList.vue`（`showBar`、`fb`）、`lib/jobs.ts:35-38` |
| 1702 | 複審 P3-5 | `lib/jobs.ts:148-149` |
| 1801、1802、2425、2442 | F7 | `practice/engine.ts:97-100`、`practice/lyricsPanel.ts:45-74` |
| 1810、2399 | 2.4.2 同步 | `practice/engine.ts:107、491`、`practice/fineTune.ts:145-151` |
| 2563 | 2.3.6 審查 | `practice/lyricsPanel.ts:135-141` |
| 2783 | Codex r5-7 | `practice/kana.ts:91-92` |
| 2886、2898 | F6 | `practice/kana.ts:12、174、186` |
| 3264、3278 | Codex 全面審查、2.4.2 同步 | `practice/lyricsPanel.ts:513-540` |
| 3309、3312 | F10 | `practice/mic.ts:30-44` |
| 3359-3407 | F12 | `practice/mic.ts:73-127` |
| 3695-3730 | F5、Codex 審查 | `practice/mic.ts:403-441`、`lib/library.ts:14-15` |
| 3997、4036 | F11 | `practice/share.ts:120、156` |
| 4240 | F9 | `practice/engine.ts:897-906` |
| 4435、4456 | F14 | `practice/lyricsPanel.ts:614-615`、`practice/overlay.ts:30-33` |
| 4489、4840 | F2 | `practice/engine.ts:555、910-920` |
| 4502 | F1 | `practice/engine.ts:921-923` |
| 4633 | F3 | `practice/engine.ts:1051` |
| 4712 | Codex 審查 | `components/dialogs/StorageDialog.vue:42` |
| 4766、4797 | 省記憶體模式 | `components/dialogs/SettingsDialog.vue:28、77、204、297` |
| `#sh-vocal-v`、`#sh-back-v`、`#sh-inst-v` | — | `components/dialogs/ShareDialog.vue:24`（`:id="id + '-v'"` 動態產生，所以 grep 不到） |
| `.kana-pop` | — | `practice/kana.ts:198-202`（執行期建立） |

## 附錄：第 3 階段測試對照（2026-12-13 盤點）

只列碰舊前端（讀 `static/app.js`、`index.html` 或用 `tests/jsslice.py` 切 `app.js`）的測試；其他測試測的是後端或還在用的檔案（`overlay.html`、`timing.html`、`style.css`），照留。「mts」是 `frontend/scripts/check-*.mts`，「e2e」是 `tests/e2e/test_frontend.py`。

狀態：**已移植**＝新前端已有對應檢查，舊測試可以刪（第 4 階段一起刪）；**部分移植**＝只涵蓋一部分，補完才能刪；**待移植**＝還沒寫；**不適用**＝記理由，不移植；**改讀新檔**＝測的是檔案內容，第 4 階段改成讀新前端的檔案。

**已移植**

| 舊測試 | 新檢查 |
|---|---|
| `test_review_perf.py::test_timing_poll_stops_sync_after_window_closed`、`::test_timing_reopen_resets_idle_count` | e2e `test_timing_window_poll_stops_and_reopen_restarts_count` |
| `test_frontend_live.py::test_escape_clicks_the_dialog_close_button`、`::test_escape_while_composing_keeps_the_dialog_open` | `check-keys.mts` 的 `escKey` |
| `test_romaji.py::test_nn_before_vowel_keeps_next_syllable` | `check-kana.mts`（`roma2hira`） |
| `test_frontend_live.py::test_furigana_request_runs_again_after_a_busy_one` | `check-kana.mts`（`requestFuri`） |
| （新增，舊測試沒有）歌詞的 XSS | `check-kana.mts`（`furiHTML` 的跳脫）、`check-sources.mts`（`engine.ts` 寫進 `innerHTML` 的只有 `furiHTML` 的結果） |
| `::test_api_errors_carry_the_status_code`、`::test_slow_old_song_list_does_not_overwrite_a_newer_one` | `check-lib.mts`（`api`、`loadSongs`） |
| `::test_pitch_detection_matches_the_direct_formula` | `check-mic.mts`（`detect`、`nsdf`） |
| `::test_take_upload_retries_until_the_server_answers`、`::test_take_upload_stops_retrying_after_switching_library` | `check-mic.mts`（`uploadTake`） |
| `::test_mic_is_opened_once_while_starting`、`::test_mic_fallback_keeps_the_device_picked_while_starting`、`::test_mic_device_change_while_starting_reopens_with_the_new_device`、`::test_mic_button_does_nothing_while_starting` | `check-mic.mts`（`toggleMic`、`setMicDev`，假的 `getUserMedia`、`AudioContext`） |
| `::test_playback_checks_run_on_a_timer_too`、`::test_playback_tick_ends_the_song_and_loops` | `check-engine.mts`（`bindEls` 的原始碼、抽出來的 `playbackStep`、實際跑 `playbackTick`） |
| `::test_setlist_counts_play_time_when_timers_are_throttled` | `check-engine.mts`（`setlistTick`，每種情況載入一份新的 `engine.ts`） |
| `::test_canvas_fonts_are_read_only_when_the_font_changes`、`::test_per_frame_drawing_uses_the_cached_fonts` | `check-engine.mts`（`fonts`、`draw`／`drawCharLyrics` 的原始碼） |
| `::test_open_song_does_not_wait_forever_for_a_stuck_lyrics_save`、`::test_reopening_a_song_waits_for_its_own_lyrics_save` | `check-engine.mts`（`openSong`） |
| `::test_lyrics_save_counts_queued_saves_of_the_same_song`、`::test_lyrics_save_gives_up_after_15_seconds_and_tracks_songs_being_saved` | `check-lyrics-panel.mts`（`saveLyricsSoon`、`flushLyrics`） |
| `::test_claude_align_result_is_applied_only_to_the_song_it_was_for` | `check-lyrics-panel.mts`（`align`） |
| `test_frontend_raf.py::test_overlay_and_timing_sync_requests_time_out`、`::test_sync_requests_still_send_without_abortsignal_timeout` | `check-lyrics-panel.mts`（`tpSync`、`overlaySync`） |
| `test_frontend_live.py::test_share_preview_keeps_a_single_tick_loop` | `check-share.mts`（`shToggle`、`shJump`） |
| `test_upstream_242.py::test_fine_tune_voice_envelope_follows_the_audio_buffer`、`::test_closing_fine_tune_releases_the_audio_buffer` | `check-fine-tune.mts`（`ftEnv`、`closeFineTune`） |
| `::test_fine_tune_move_across_keeps_word_spaces` | `check-fine-tune.mts`（`ftMoveAcross`） |
| `test_frontend_live.py::test_every_dialog_has_the_button_escape_clicks` | `check-sources.mts`（每個 `<ModalDialog>` 有一個 `-close` 或 `ytn-ok` 按鈕） |
| `::test_adopting_a_library_marks_pending_uploads_stale` | `check-sources.mts`（`StorageDialog.vue` 接用成功後才 `bumpLibGen()`） |
| `::test_job_row_keeps_keyboard_focus_when_it_moves` | e2e `test_queue_reorder_keeps_focus`（搬動後焦點還在；那列消失時焦點回到 body） |
| `::test_toast_already_shown_moves_above_a_dialog_opened_later` | `check-keys.mts` 的 `restackToast`；e2e `test_toast_shown_before_a_dialog_stays_on_top`（`ModalDialog` 打開時重新顯示 toast） |
| `::test_space_on_a_keyboard_focused_button_presses_the_button` | e2e `test_practice_keys_respect_keyboard_focus_and_dialogs` |
| `::test_fine_tune_keys_yield_to_a_dialog_on_top`、`test_upstream_242.py::test_fine_tune_space_on_a_keyboard_focused_button` | e2e `test_fine_tune_keys_yield_to_focused_buttons_and_dialogs` |
| `test_frontend_live.py::test_live_list_add_is_its_own_button_and_open_errors_are_shown` | e2e `test_live_list_add_button_and_open_errors` |
| `test_upstream_242.py::test_fine_tune_closes_when_song_or_lyrics_change`、`::test_fine_tune_frame_keeps_scheduling_after_an_error` | `check-fine-tune.mts`（`setLines`、`openSong` 之後視窗關掉、循環點清掉；`ftLoopFrame`） |
| `::test_local_align_applies_only_to_the_same_song_and_library`、`::test_reload_lyr_state_skips_after_library_swap` | `check-lyrics-panel.mts`（`alignLocal`；換庫時 `reloadLyrState` 照樣回傳、不套用） |
| `test_frontend_raf.py::test_frame_keeps_scheduling_after_an_error`、`::test_frame_schedules_exactly_one_next_frame_per_call`、`::test_frame_runs_playback_checks_every_frame` | `check-engine.mts`（`frame`） |

**不適用**

| 舊測試 | 理由 |
|---|---|
| `test_frontend_live.py::test_job_rows_are_updated_in_place` | 測舊前端手寫的 DOM 差異更新；新前端由 Vue 的 keyed `v-for` 負責。 |
| `::test_toast_shown_in_a_dialog_survives_closing_it` | 新前端的 toast 是 body 層的 popover，不會搬進對話框。 |
| `::test_fake_dom_finds_only_what_the_template_has` | 舊測試用的假 DOM 工具的自我測試，跟著上面的舊測試刪。 |
| `test_review_dimensions.py::test_take_key_and_offset_are_not_html` | 錄音的 KEY、偏移：舊前端用字串拼 HTML；新前端用 Vue 的 `{{ }}`，`frontend/src`（說明頁以外）沒有 `v-html`。新前端仍用 `innerHTML` 的歌詞路徑由 `check-kana.mts`、`check-sources.mts` 檢查（見「已移植」）。 |

**照留：和舊前端測試同檔**（測的是還在用的 `timing.html`、`overlay.html`，第 4 階段不刪；`jsslice.py` 也要跟著留）

| 測試 | 切的檔 |
|---|---|
| `test_frontend_live.py::test_timing_window_space_on_a_keyboard_focused_button` | `static/timing.html`（`js_listener`） |
| `test_frontend_raf.py::test_overlay_render_keeps_scheduling_after_an_error`、`::test_overlay_render_writes_progress_only_when_it_changes`、`::test_overlay_render_schedules_exactly_one_next_frame_per_call`、`::test_overlay_row_redraws_after_a_failed_render`、`::test_overlay_render_redraws_a_sentence_only_when_it_changes`、`::test_overlay_poll_times_out_and_keeps_polling`、`::test_overlay_poll_without_abortsignal_timeout_still_fetches` | `static/overlay.html`（`js_fn`） |
| `test_frontend_raf.py::test_overlay_script_avoids_syntax_old_obs_cannot_parse` | `static/overlay.html`（直接讀檔，沒用 `jsslice.py`） |

這兩個檔裡其他切 `app.js` 的測試照上面的對照刪，刪的時候：
- 檔頭的 `APP = …` 讀檔要拿掉，不然 `static/app.js` 刪掉後整個檔收集失敗。
- `test_frontend_raf.py` 的 `_fn` 用 `src is APP` 決定檔名：改成固定 `"static/overlay.html"`，不然 `APP` 拿掉後執行時 `NameError`。
- `test_frontend_live.py` 的 `_keys` 留著（timing 的測試也用）；呼叫 `js_listener(APP, …)` 的測試照對照刪。
- 刪完跑 `ruff check tests`：例如 `test_frontend_live.py` 的 `from jsslice import js_fn, js_listener, js_span` 只剩 `js_listener` 有用到，留著其他的 CI 會報 F401。

**改讀新檔**（第 4 階段）

| 舊測試 | 改成 |
|---|---|
| `test_frontend_live.py::test_take_upload_recognises_the_servers_moving_message` | 讀 `frontend/src/practice/mic.ts` |
| `test_fork_update.py::test_version_matches_everywhere` | 讀 `frontend/src/lib/jobs.ts` 的預設版號 |
| `test_fork_update.py::test_repo_urls_point_to_fork` | 改掃 `frontend/src`（說明頁另有檢查） |
| `test_fork_update.py::test_open_url_whitelist_points_to_fork` | 拿掉 `index.html` 那兩行；更新連結由 `/api/update` 回傳 |
| `test_contract_rules.py::test_leak_front_s1_rules_do_not_swallow_other_changes_on_the_line` | 原本打算寫成常數；第 4 階段刪 `app.js` 的 S1 規則後沒東西可測，改成刪掉（見第 4 階段的完成紀錄） |
| `test_contract_rules.py::test_leak_front_caps_generic_lines` | 改用 `setup/install.ps1` 的 `+}` 規則（`app.js` 的規則第 4 階段刪了） |
