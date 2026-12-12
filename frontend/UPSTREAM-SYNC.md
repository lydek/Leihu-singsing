# 新前端（static/v2）跟上游前端改動同步的做法

## 1. 前提

- `static/index.html`、`static/app.js`、`static/style.css` 是上游前端的鏡像。
  - 它們照 `docs/refactor-port-plan.md` 3.21 的流程跟上游同步。
  - 和上游比只能剩 `OWN_CHANGES`（`tests/contract/compare_upstream.py --leak` 檢查）。
  - 這份流程文件和下面提到的 `tests/contract/compare_upstream.py`、`tests/tools/upstream_map.py` 目前只在 `claude/sync-upstream-2.4.2` 分支，這個分支還沒有；同步前先合併那個分支，或用 `git show claude/sync-upstream-2.4.2:<路徑>` 讀。
  - 新前端不改這三個檔。
- 新前端 `frontend/src` 是 `static/app.js` 的移植，移植基準是上游 **v2.3.5**：`git diff v2.3.5 HEAD -- static/` 沒有差異。
- 新前端唯一需要的後端改動：`leihu/web/__init__.py` 的 `create_app()` 裡的 `mimetypes.add_type("text/javascript", ".js")`（ES module 在 Windows 登錄檔把 `.js` 設成 `text/plain` 時會被拒絕執行）。這是 fork 自己的改動，同步上游時要保留，並登記進 `OWN_CHANGES`。
- 樣式不必移植：`main.ts` 直接 `import "../../static/style.css"`，`static/style.css` 同步後重新建置就生效。
  - 上游新增的 CSS 規則如果是給新元素用的，要等那個元素移植過來才會套用。
- 新前端保留原版的元素 id，每個模組開頭都寫「移植自 static/app.js 的「○○」段」。這兩點就是找對應位置的線索。

## 2. 每次同步的流程

舊前端照 3.21 同步完之後，接著做新前端。新前端單獨成一個 commit，同步 commit 和新前端 commit 分開，方便 review 和回退。

### 2.1 記錄移植基準

`frontend/UPSTREAM`（已建立，目前是 `v2.3.5`）只寫一行：新前端最後移植到的上游版本，例如 `v2.3.5`。

- 每次新前端同步完就改這一行。
- 下一次的範圍是 `"$(cat frontend/UPSTREAM)..<新版本>"`，不依賴記憶或 commit 訊息。

### 2.2 列出要移植的改動

```bash
git diff "$(cat frontend/UPSTREAM)..<新版本>" -- static/index.html static/app.js
git log --reverse --format="%h %s" "$(cat frontend/UPSTREAM)..<新版本>" -- static/
```

範圍要加引號：PowerShell 不加引號時會把它拆成兩個參數，`git diff` 以 exit 129 失敗。

以「上游 commit」為單位逐個處理，不要一次看整包 diff。同一功能連續幾個 commit 時，以最後的狀態為準。

### 2.3 找到新前端的對應位置

建議寫一支小工具 `frontend/scripts/upstream_map.py`，和 `tests/tools/upstream_map.py` 同樣的想法，對每個 hunk 輸出「該改哪個檔」。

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

這張表用第 3 節的檢查產生初稿：列出 `app.js` 裡在新前端找不到同名的函式，再手動補上對應檔案。

### 2.4 移植

- 照原版的行為改。文案逐字照抄（繁中），id 照抄。
- 原版用 `innerHTML` 組字串的地方，改成模板或 `textContent`，不要用 `v-html`。
- 上游修的 bug 如果新前端移植時已經順手修過，對照上游的修法：
  - 修法相同：只要確認一次。
  - 修法不同：在 commit 說明寫清楚兩邊的差別。
  - 例：上游 `bf19b65` 修了拖曳一句的第一個／最後一個字，新前端移植時已經改成用 `S.lines.indexOf(l)`。
- 輸入框用 `:value` 綁狀態時，`@input` 要把草稿寫回狀態。
  - 原因：Vue 每次重繪都會套用 `value`，不寫回會蓋掉正在打的字。
  - 原版用「焦點在這裡就不更新」擋，這招在 Vue 不夠。
- 原版字串裡的 Unicode 範圍（例如 `豈`）用跳脫寫法，不要貼字元。
  - 原因：相容漢字貼上時會被正規化成別的碼位。
- 模組載入時不要讀別的模組的匯出（循環 import），要在啟動後才做的事放進 `initXxx()`，由 `App.vue` 呼叫。
- commit 說明比照 3.21：寫上「上游版本」，每個來源加一行 `Upstream-commit: <sha>`。

### 2.5 檢查

1. `cd frontend && npm run build`（vue-tsc + vite）exit 0。
2. **id 對照**：`static/index.html` 的每個 `id` 都要出現在 `frontend/src`。
   - 動態組出來的 id 列為例外，例如 `sh-vocal-v`。
   - 這次移植完時跑過一次，只剩這類例外。
3. **函式對照**：`static/app.js` 的每個最上層函式，要嗎在 `frontend/src` 找得到同名函式，要嗎在 2.3 的對照表裡。
   - 新增的函式兩邊都找不到，就是漏移。
4. **API 對照**：比對 `app.js` 裡所有 `api("/api/…")`、`fetch("/api/…")` 的路徑和方法，在 `frontend/src` 都要找得到。
5. 在瀏覽器實際操作上游這次改到的功能，並開 `static/index.html`（舊前端）對照行為。
6. 把 `frontend/UPSTREAM` 改成新版本。

第 2～4 項建議寫成一支 `frontend/scripts/check_parity.py`，接進 `tests/`，CI 也能跑：

- 列出缺的 id、函式、API。
- 有未登記的缺漏就 exit 1。
- 例外清單放在同一個檔案裡。

## 3. 版號

- `lib/jobs.ts` 的 `pollJobs` 已從 `/api/status` 的 `version` 更新 `JOBS.version` 和頁面標題，`App.vue` 掛載時就開始輪詢，不必另外實作。
- `JOBS.version` 的 `"2.3.5"` 只是第一次輪詢回來前顯示的初始值；同步時順手改成新版本即可。

## 4. 第一次同步：v2.3.5 → v2.4.2

上游改 `static/` 的 commit 有 16 個，`app.js` 29 個 hunk、`index.html` 14 個 hunk，`style.css` 65 行。主要內容：

| 上游版本 | 前端改動 | 新前端大概要動的地方 |
|---|---|---|
| 2.3.6 | 前端只改版號（其餘是後端與 `help.html`） | `JOBS.version` |
| 2.4.0 | 介面精簡：播放列分兩排、「顯示」「更多」選單、歌詞微調列重排、歌曲庫「更多」選單、編輯／刪除獨立按鈕、重新分離選單只留兩項、歌詞待修移位、自動合唱模式、只開一個練唱台 | `PracticeView.vue` 的播放列和選單、`LibView.vue` 的歌曲操作 |
| 2.4.1 | 歌曲說明可關閉、一次清除，告知類說明自動收掉；修正 Claude 未設定仍顯示 | `LibView.vue` 的歌曲說明、`App.vue` 的 Claude chip |
| 2.4.2 | 本機逐字對齊、Claude 只判斷每句位置、字太擠時往下放、逐字拖曳修正、調整提示 6 秒自動收、歌詞文字框搜尋與隱藏逐字時間、**新的逐字微調視窗**、「這個字對準」 | `lyricsPanel.ts`、`LyricsPanel.vue`、`engine.ts` 的繪圖與拖曳；逐字微調視窗是新元件 |

建議順序：

1. 先同步舊前端（3.21），讓 `static/` 跟上游 `v2.4.2` 一致（fork 的版號是 `2.4.2.1`，上游沒有這個 tag；`frontend/UPSTREAM` 寫上游的 `v2.4.2`）。
2. 新前端照上游的 commit 順序做，每個版本一個 commit：2.3.6 → 2.4.0 → 2.4.1 → 2.4.2。
3. 2.4.0 的介面精簡會重排播放列，最好先做，後面 2.4.2 的歌詞功能才不會改兩次。

## 5. 沒有涵蓋的部分

- `static/help.html` 兩邊共用，不在新前端裡，照 3.21 同步即可。
- `/overlay`、`/timing` 這類伺服器頁面不屬於新前端。
- 第 2 節建議的兩支工具（`upstream_map.py`、`check_parity.py`）還沒有寫；id 對照這次是用一次性的指令跑的。
