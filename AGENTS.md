# 專案說明（給 AI 助手）

Codex、Antigravity 等工具直接讀這個檔案；Claude Code 由 `CLAUDE.md` 匯入。只改這個檔案，不要在 `CLAUDE.md` 另外寫一份。

## 環境與檢查

只支援 Windows、Python 3.11。指令在 repo 根目錄執行，和 `.github/workflows/test.yml` 相同：

```powershell
uv sync --locked --group test
uv run pytest
uvx ruff@0.17.6 check --select E9,F .
uvx ruff@0.17.6 check tests
```

- 前端（在 `frontend/`）：`npm ci`、`npm run build`（含型別檢查）、`npm test`。
- 前端煙霧測試（要先建置前端）：`uv run --group e2e playwright install chromium`，再 `uv run --group e2e pytest -m e2e`。
- uv 環境沒有推論套件（torch、audio-separator 等），測試不跑真的模型。要實際操作程式，用已安裝的內嵌 Python 執行 `tests/tools/run_dev.py`，用法見檔案開頭。
- 使用者資料（歌曲庫、設定、API 金鑰）預設放在程式資料夾。手動啟動程式來測試時，設 `LIANTAI_DATA` 指到暫存資料夾。

## 後端

- 檔案結構見 `README.md`。路由在 `leihu/web/`（Blueprint），`app.py` 只建立 app 和啟動伺服器。
- `leihu/core/*.py` 由 `pipeline.py` 的 `_load_part` 載入，和 `pipeline` 共用同一個命名空間：不要直接 import，也不要另外定義同名的函式或常數。
- fork 會持續同步上游：上游的函式盡量少改，註解寫明 fork 改了什麼。同步、比對、發版的規則見 `docs/refactor-port-plan.md`。
- 套件版本改在 `requirements-win.txt`（使用者端安裝用），`pyproject.toml` 同名的套件要一起改；`tests/test_requirements_sync.py` 會檢查。

## 前端：改 `frontend/src`

- 主畫面是新前端 `frontend/src`（Vue 3 + TypeScript），用 `npm run build`（在 `frontend/`）建置到 `static/v2`。`/` 預設開新前端（`leihu/web/system.py` 的 `index`）。
- 舊前端（`static/index.html`、`static/app.js`）已經刪除，`?classic=1` 也拿掉了。
  - 從原始碼直接跑 `app.py` 而沒建置時，`/` 回 503 和建置說明。先在 `frontend/` 執行 `npm ci && npm run build`。
- 還在使用、可以改的 `static/` 檔案：
  - `static/style.css`：新前端也直接 import。
  - `static/help.html`：由 `frontend/src/help` 建置產生。要改說明頁，改原始檔再建置。
  - `static/overlay.html`（直播歌詞）、`static/song-list-template.csv`（批次加入的歌單範本）、圖示和字型。
- 跟進上游的前端改動：見 `frontend/UPSTREAM-SYNC.md`。
- 新前端的測試：`frontend/scripts/check-*.mts`（`npm test`）和 `tests/e2e`（Playwright，要先建置）。
