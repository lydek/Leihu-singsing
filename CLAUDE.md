# 專案說明（給 AI 助手）

## 前端：改 `frontend/src`

- 主畫面是新前端 `frontend/src`（Vue 3 + TypeScript），用 `npm run build`（在 `frontend/`）建置到 `static/v2`。`/` 預設開新前端（`leihu/web/system.py` 的 `index`）。
- 舊前端（`static/index.html`、`static/app.js`）已經刪除（`docs/legacy-frontend-retirement-plan.md` 第 4 階段），`?classic=1` 也拿掉了。
  - 從原始碼直接跑 `app.py` 而沒建置時，`/` 回 503 和建置說明。先在 `frontend/` 執行 `npm ci && npm run build`。
- 還在使用、可以改的 `static/` 檔案：
  - `static/style.css`：新前端也直接 import。
  - `static/help.html`：由 `frontend/src/help` 建置產生。要改說明頁，改原始檔再建置。
  - `static/timing.html`（`/timing`）、`static/overlay.html`（直播歌詞）、圖示和字型。
- 跟進上游的前端改動：見 `frontend/UPSTREAM-SYNC.md`。
- 新前端的測試：`frontend/scripts/check-*.mts`（`npm test`）和 `tests/e2e`（Playwright，要先建置）。
