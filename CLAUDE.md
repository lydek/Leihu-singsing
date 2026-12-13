# 專案說明（給 AI 助手）

## 前端：改 `frontend/src`，不要改舊前端

- 主畫面是新前端 `frontend/src`（Vue 3 + TypeScript），用 `npm run build`（在 `frontend/`）建置到 `static/v2`。`/` 預設開新前端（`leihu/web/system.py` 的 `index`）。
- **舊前端已廢棄**：`static/index.html` 和 `static/app.js`。只有兩種情況才會開到它：網址加 `?classic=1`，或還沒建置過 `static/v2`。
  - 介面的 bug 修正和新功能都改在 `frontend/src`，不要改舊前端。
  - 從原始碼直接跑 `app.py` 而沒建置時，開到的是舊前端。測新前端前先建置。
- 還在使用、可以改的 `static/` 檔案：
  - `static/style.css`：新前端也直接 import。
  - `static/help.html`：由 `frontend/src/help` 建置產生。要改說明頁，改原始檔再建置。
  - `static/timing.html`（`/timing`）、`static/overlay.html`（直播歌詞）、圖示和字型。
- 跟進上游的前端改動：見 `frontend/UPSTREAM-SYNC.md`。
- `tests/` 裡還有直接切 `static/app.js` 在測的測試，照常要通過。只改新前端時，不需要同步改舊前端。
