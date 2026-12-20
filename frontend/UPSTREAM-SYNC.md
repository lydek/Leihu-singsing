# 新前端（static/v2）跟進上游前端改動的做法

## 1. 前提

- 這個 fork 不求和上游完全一致：上游的 bug 修正、我們自己的修正與新功能都會放進來，兩邊會越差越多。
- 跟進上游的目的只有一個：上游每個版本新增的功能、修掉的 bug，逐項確認我們有沒有，要不要拿進來。
  - 每一項的結論只有三種：**已有**（我們早就有，或修法不同但已修）、**移植**、**不要**（附理由）。
  - 結論記在 `frontend/UPSTREAM-LOG.md`（見 2.6），下次不必重看。
- 上游的版本用上游的 tag 看（例如 `v2.3.5`、`v2.4.2`），不依賴這個分支的 `static/` 是否和上游一致。
  - 新前端 `frontend/src` 是 `static/app.js` 的移植，起點是上游 **v2.3.5**。
  - 這個分支從 `origin/refactor` 開：後端與 `static/`（舊前端）已同步到上游 2.4.2，再加上 fork 的修正。
  - **2026-12-13 起舊前端（`static/index.html`、`static/app.js`）凍結，不再同步上游**（`docs/legacy-frontend-retirement-plan.md` 第 1 階段）；2026-12-14 第 4 階段從這個分支刪除。
    - 上游前端改了什麼，一律用 2.2 的指令看上游 tag 之間的差異。這是上游自己的檔案，這個分支刪掉了也照樣看得到。
    - 判斷後直接移植到 `frontend/src`。
    - 同步時 `defmerge.py --next`（或單次合併加 `--all`）會把這兩個檔案列為「手動」並附上同一個 `git diff`，`upstream_map.py` 的報告也會列出，提醒回來這裡處理。`defmerge.py` 單次合併不加 `--all` 時只處理後端，不會提醒。
    - `compare_upstream.py <新版本> --leak` 在 `frontend/UPSTREAM` 還沒看到新版本、上游又改了這些檔案時算一項漏移。看完改 `frontend/UPSTREAM`（2.1）才會過。
  - 2.4.2 以前的移植照的是這個分支的 `static/app.js`，fork 的修正已經一起帶過來；之後 fork 的修正只改 `frontend/src`。要看刪除前的舊前端：`git show cd3f500:static/app.js`。
  - 後端的同步流程在 `docs/refactor-port-plan.md` 3.21，工具是 `tests/tools/defmerge.py`、`tests/contract/compare_upstream.py`。
- 新前端需要的後端改動：`leihu/web/__init__.py` 的 `create_app()` 裡的 `mimetypes.add_type("text/javascript", ".js")`（ES module 在 Windows 登錄檔把 `.js` 設成 `text/plain` 時會被拒絕執行）。同步上游時不要蓋掉這行。
- 樣式：`main.ts` 直接 `import "../../static/style.css"`。上游改了 `style.css`，`defmerge.py` 照常三方合併進 `static/style.css`（沒凍結），重新建置就生效。
  - 給新元素用的規則，要等那個元素移植過來才會套用。
- 新前端保留原版的元素 id，每個模組開頭都寫「移植自 static/app.js 的「○○」段」。這兩點就是找對應位置的線索。

## 2. 每次跟進的流程

### 2.1 記錄看到哪一版

`frontend/UPSTREAM`（目前是 `v2.4.3`）只寫一行：上游最後**看過**的版本（不是「完全同步到」的版本）。

- 每看完一版就改這一行。
- 下一次的範圍是 `"$(cat frontend/UPSTREAM)..<新版本>"`，不依賴記憶或 commit 訊息。

### 2.2 列出上游的改動

```bash
git log --reverse --format="%h %s" "$(cat frontend/UPSTREAM)..<新版本>" -- static/
git diff "$(cat frontend/UPSTREAM)..<新版本>" -- static/index.html static/app.js static/help.html
```

範圍要加引號：PowerShell 不加引號時會把它拆成兩個參數，`git diff` 以 exit 129 失敗。

以「上游 commit」為單位逐個看，不要一次看整包 diff。同一功能連續幾個 commit 時，以最後的狀態為準。每個 commit 先判斷是新功能、bug 修正還是只改版號／文案，再決定「已有／移植／不要」。

### 2.3 找到新前端的對應位置

建議寫一支小工具 `frontend/scripts/upstream_map.py`（想法同 `tests/tools/upstream_map.py`），對每個 hunk 輸出「該看哪個檔」。

| 上游檔案 | hunk 的定位方式 | 對到新前端 |
|---|---|---|
| `app.js` | hunk 所在的最上層 `function` 名稱；沒有的話，往上找最近的 `/* ---- 段名 */` 或 `/* x.y.z ... */` 註解 | 在 `frontend/src` 搜尋同名函式或同一段名（模組開頭的「移植自…段」） |
| `app.js` 的 `$("#id").onclick = …` | `#id` | 搜尋 `id="id"`：對應的元件就是事件處理的位置 |
| `index.html` | hunk 往上最近的 `id="…"` 元素 | 搜尋 `id="…"` 所在的 `.vue` |

工具判斷不出來的情況標「手動」：

- 新增的段落或函式：依功能放進現有模組；功能獨立就開新模組或新元件。
- 頂層的 `$(…)` 綁定。
- 橫跨兩段的 hunk。

新前端改寫過、名稱已經消失的函式（例如 `renderBatch`、`renderTakeDetail` 改成元件的模板），工具裡要放一張對照表：

```
renderBatch      → components/dialogs/BatchDialog.vue
renderTakeDetail → components/SingPanel.vue
renderQueue      → views/LibView.vue（#live-queue）
...
```

這張表用 2.6 的檢查產生初稿：列出上游 `app.js` 裡在新前端找不到同名的函式，再手動補上對應檔案。

### 2.4 判斷「已有」

- 上游修的 bug，先看新前端有沒有同樣的問題。新前端常在移植或審查時已經修過：
  - 修法相同：記「已有」。
  - 修法不同：記「已有」，並寫清楚兩邊的差別；上游的修法比較好才改。
  - 例：上游 `bf19b65` 修了拖曳一句的第一個／最後一個字，新前端移植時已經改成用 `S.lines.indexOf(l)`。
- 上游的新功能，如果和我們自己加的功能衝突或重複，記「不要」或改成合併後的做法，理由寫進紀錄。

### 2.5 移植

- 照上游的行為改。文案逐字照抄（繁中），id 照抄。
- 原版用 `innerHTML` 組字串的地方，改成模板或 `textContent`，不要用 `v-html`。
- 輸入框用 `:value` 綁狀態時，`@input` 要把草稿寫回狀態。
  - 原因：Vue 每次重繪都會套用 `value`，不寫回會蓋掉正在打的字。
  - 原版用「焦點在這裡就不更新」擋，這招在 Vue 不夠。
- 原版字串裡的 Unicode 範圍（例如 `豈`）用跳脫寫法，不要貼字元。
  - 原因：相容漢字貼上時會被正規化成別的碼位。
- 模組載入時不要讀別的模組的匯出（循環 import），要在啟動後才做的事放進 `initXxx()`，由 `App.vue` 呼叫。
- await 之後要寫回畫面或狀態的地方，確認回應時還是同一首歌（`S.song?.id`／`S.openReq`）或同一次請求（序號）。
- commit 說明寫上「上游版本」，每個來源加一行 `Upstream-frontend: <sha>`。
  - 不要用 `Upstream-commit:`：`defmerge.py --next` 把帶這個 trailer 的上游 commit 當成後端已同步，會跳過它的後端合併。
  - 移植和 `defmerge.py --next` 的同步 commit 放在一起時，用那個同步 commit 的 `Upstream-commit:` 就好。

### 2.6 紀錄與檢查

`frontend/UPSTREAM-LOG.md` 每個上游 commit 一列：

| 上游版本 | 上游 commit | 內容 | 結論 | 我們的 commit／理由 |
|---|---|---|---|---|

檢查：

1. `cd frontend && npm run build`（vue-tsc + vite）exit 0。
2. **id 對照**：上游新版本的 `index.html`（`git show <新版本>:static/index.html`）的每個 `id`，要嗎出現在 `frontend/src`，要嗎屬於紀錄裡「不要」的項目。
   - 動態組出來的 id 列為例外，例如 `sh-vocal-v`。
3. **函式對照**：上游新版本 `app.js` 的每個最上層函式，要嗎在 `frontend/src` 找得到同名函式，要嗎在 2.3 的對照表裡，要嗎屬於「不要」的項目。
4. **API 對照**：上游新版本 `app.js` 裡所有 `api("/api/…")`、`fetch("/api/…")` 的路徑和方法，在 `frontend/src` 都要找得到，或屬於「不要」的項目。
5. 在瀏覽器實際操作這次移植的功能。
6. 把 `frontend/UPSTREAM` 改成新版本。

第 2～4 項建議寫成一支 `frontend/scripts/check_parity.py`：

- 參數是上游版本，列出缺的 id、函式、API。
- 讀 `UPSTREAM-LOG.md` 的「不要」項目當例外；有未登記的缺漏就 exit 1。

## 3. 版號

- `lib/jobs.ts` 的 `pollJobs` 已從 `/api/status` 的 `version` 更新 `JOBS.version` 和頁面標題，`App.vue` 掛載時就開始輪詢，不必另外實作。
- `JOBS.version` 的 `"2.4.3.1"` 只是第一次輪詢回來前顯示的初始值。

## 4. 第一次跟進：v2.3.5 → v2.4.2

上游改 `static/` 的 commit 有 16 個，`app.js` 29 個 hunk、`index.html` 14 個 hunk，`style.css` 65 行。主要內容：

| 上游版本 | 前端改動 | 新前端大概要看的地方 |
|---|---|---|
| 2.3.6 | 前端只改版號（其餘是後端與 `help.html`） | 不必動 |
| 2.4.0 | 介面精簡：播放列分兩排、「顯示」「更多」選單、歌詞微調列重排、歌曲庫「更多」選單、編輯／刪除獨立按鈕、重新分離選單只留兩項、歌詞待修移位、自動合唱模式、只開一個練唱台 | `PracticeView.vue` 的播放列和選單、`LibView.vue` 的歌曲操作 |
| 2.4.1 | 歌曲說明可關閉、一次清除，告知類說明自動收掉；修正 Claude 未設定仍顯示 | `LibView.vue` 的歌曲說明、`App.vue` 的 Claude chip |
| 2.4.2 | 本機逐字對齊、Claude 只判斷每句位置、字太擠時往下放、逐字拖曳修正、調整提示 6 秒自動收、歌詞文字框搜尋與隱藏逐字時間、**新的逐字微調視窗**、「這個字對準」 | `lyricsPanel.ts`、`LyricsPanel.vue`、`engine.ts` 的繪圖與拖曳；逐字微調視窗是新元件 |

建議順序：

1. 照上游版本順序看：2.3.6 → 2.4.0 → 2.4.1 → 2.4.2，每個版本的結論和移植各一個 commit。
2. 2.4.0 的介面精簡會重排播放列，要拿的話最好先做，後面 2.4.2 的歌詞功能才不會改兩次。
3. 上游 tag 是 `v2.4.2`；fork 的版號 `2.4.2.1` 不是上游的 tag，`frontend/UPSTREAM` 寫 `v2.4.2`。

## 5. 沒有涵蓋的部分

- `static/help.html` 由 `frontend/src/help/*.vue` 建置產生（`npm run build`，產物要 commit）。上游改了說明頁，照同樣的「已有／移植／不要」判斷，移植到 `.vue` 再重新建置；`compare_upstream.py --leak` 不逐行比這個檔，改成檢查 `frontend/UPSTREAM` 有沒有看到新版本（第 1 節）。`defmerge.py`、`upstream_map.py` 也不合併它（列為手動），不然衝突標記會寫進建置產物。
- `/overlay`、`/timing` 這類伺服器頁面不屬於新前端。
- 第 2 節建議的兩支工具（`frontend/scripts/upstream_map.py`、`check_parity.py`）還沒有建立；id 對照這次是用一次性的指令跑的。
