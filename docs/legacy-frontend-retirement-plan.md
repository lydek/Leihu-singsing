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
  - `tests/e2e/test_frontend.py`：Playwright 煙霧測試，開 `/`，`-m e2e` 才跑。

### 功能對照（初步）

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
2. **舊前端測試的處理。**
   - 建議：每個測試先在新前端找到對應的檢查，或確認已不適用，舊測試才刪。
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

### 第 3 階段：測試移到新前端

- 逐個看舊前端的約 110 個行為測試，在新前端找對應：
  - **純邏輯**（例如 `roma2hira`、歌詞處理、時間計算）：寫進 `frontend/scripts/check-*.mts`，直接 import `frontend/src` 的函式。
    - 不需要瀏覽器。
    - 有些邏輯現在寫在元件裡，要先抽成 `lib/` 或 `practice/` 的函式。
  - **DOM 與鍵盤行為**（對話框、快捷鍵、toast、焦點）：寫進 `tests/e2e/`（Playwright）。
    - 現在 e2e 預設不跑，要決定是否進 CI。
  - **已不適用**（例如舊前端特有的 DOM 搬移）：記理由，不移植。
- 每個測試記一行：舊測試名稱、新檢查位置。
- 完成條件：每個舊測試都有對應的新檢查，或記好不適用的理由。

### 第 4 階段：刪除舊前端

- 刪 `static/index.html`、`static/app.js`。
- 第 3 階段已有對應的舊測試一起刪；沒人用的 `tests/jsslice.py` 也刪。
- `leihu/web/system.py`：
  - 拿掉 `?classic=1`。
  - 沒建置時照第 1 項決定處理。
  - 改寫 `test_default_frontend.py`。
- `installer/build.sh` 第 8 行：不再複製 `index.html`、`app.js`。
- `test_fork_update.py`：
  - 版號檢查改看新前端。版號由 `/api/status` 帶，確認沒有寫死在 `frontend/` 裡的版號要檢查。
  - 「下載連結指向 fork 的 releases」改查 `frontend/src`。
- 修改這些文件與註解：
  - `CLAUDE.md`、`README.md`：舊前端已移除。
  - `frontend/vite.config.ts` 的註解。
  - `frontend/UPSTREAM-SYNC.md`。
- 完成條件：
  - `pytest`、`npm test`、`npm run build` 都通過。
  - `-m e2e` 通過。
  - 安裝檔建置成功。
  - 實機開啟安裝版確認畫面。

### 第 5 階段（可選）：清 `static/style.css`

- 找出只給舊前端用的規則，例如 `.modal` 外框。
- 確認新前端沒用到才刪。
- 只做刪除，不改樣式。

## 風險

- **從原始碼跑的開發者**：沒建置時不再有可用的畫面，要先裝 Node.js 並建置。測試環境要確認 e2e 和 CI 會先建置。
- **對照遺漏**：舊前端的 fork 修正散在註解裡，第 2 階段只靠人工對照可能漏項。第 3 階段的測試對應是第二道檢查。
- **上游同步**：上游仍只改它自己的 `static/app.js`。
  - 凍結後，上游的改動不會自動進到任何地方，要照 `UPSTREAM-SYNC.md` 看 diff、判斷、移植到新前端。
  - `defmerge.py` 的「手動」會提醒，漏移檢查會擋住還沒看過的版本，但判斷要人做。
