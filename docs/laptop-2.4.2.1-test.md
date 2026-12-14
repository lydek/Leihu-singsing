# 2.4.2.1 發版前的實測（桌機）

2.4.2.1 從 `refactor` 的 `245847e` 發（之後只合併這份文件和 release 說明的話，程式相同）。2.4.0.1（`ce62bd5`）之後多了：
- 上游 2.4.1、2.4.2 的同步：歌詞本機對齊、逐字微調視窗、這個字對準、歌詞文字框搜尋、歌曲說明可關閉；
- AMD 顯示卡加速（ROCm）轉正式（第 8 批 8c、8d）：支援的獨立顯示卡自動安裝；
- 維度審查、效能審查的穩定性與安全修正（接用歌曲庫、錄音重傳、直播中的畫面更新、模型檔 SHA-256 核對等）；
- 新介面（`frontend/src`，Vue）成為主畫面，加上 2.4.2.1 的介面改動（歌詞自動儲存與復原、循環這一句、歌曲庫多選、快捷鍵一覽、待唱清單與直播歌詞樣式存伺服器、說明頁重新編排等）；
- 舊介面刪除（`docs/legacy-frontend-retirement-plan.md` 第 4、5 階段）。

這份文件列出發版前要做的事。

安裝檔的改動：
- 版號；
- `build.sh`：打包前在 `frontend/` 執行 `npm ci && npm run build`，帶 `static/v2`；不再帶 `static/index.html`、`static/app.js`；
- `leihu.nsi`：「更新」時刪掉舊版留下的 `static/index.html`、`static/app.js`；
- `installer.py`、`leihu/rocm_install.py`：偵測 AMD 顯示卡架構，支援的獨立顯示卡自動安裝 ROCm 版。

在桌機（Ryzen 9 9900X3D、Radeon RX 9070 XT、沒有 NVIDIA）用 CI 的測試版做。這版第一次讓 AMD 使用者「更新」時自動改裝加速版，桌機正好走這條路。

## 一、CPU 數值基準（已錄，2026-12-14）

上次錄的是 `v2.4.0` 和 `ce62bd5`。這版的分析流程有改：上游 2.4.2 的逐字對齊，fork 的模型檔核對、讓位重跑。所以要錄 `v2.4.2`，再拿 `245847e` 和它比。

錄之前確認沒有其他 `baseline.py` 在跑（`Leihu-singsing-private` 是共用的，同時間只能錄一份）。在要錄的 worktree 裡，把 `tests/private` 的 `baselines`、`models`、`numeric`、`plans`、`songs` 用 junction 指到 `D:\code\lydek\Leihu-singsing-private`。

```
<內嵌 python> tests/numeric/baseline.py v2.4.2 --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json
<內嵌 python> tests/numeric/baseline.py 245847e --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json --against=v2.4.2
```

`<內嵌 python>` 是 `%LOCALAPPDATA%\LeihuLiantai\python\python.exe`。

| 這次 | 和誰比 | 結果 |
|---|---|---|
| `v2.4.2` | （不比） | 異常：無。1033 秒 |
| `245847e` | `v2.4.2` | 32／38 個檔案完全相同（分離的音軌、匯出、歌詞、音高全部相同）。不同的 6 個都是 `meta.json` 的 `notes`：fork 多了「沒有偵測到顯示卡，這首用標準模式分離」的說明（`leihu/core/separation.py`），和 2.4.0.1 那次（`ce62bd5` 對 `v2.4.0`）同樣的 6 條 |

`245847e` 的報告另外列「和 v2.4.2 的套件不同」：套件版本完全相同，差的是顯示卡探測結果多了 `probed` 標記（fork `343b32c`：舊版留下的負紀錄重新探測，`pipeline.py`）。兩項都是 fork 刻意的改動，判定等價。

摘要：`tests/numeric/baselines/v2.4.2-desktop-9900x3d-cpu-refactor.json`、`245847e-desktop-9900x3d-cpu-refactor.json`；完整版在 `Leihu-singsing-private/baselines/numeric/`。

## 二、安裝檔實測（桌機，CI 的測試版）

用 CI 在 `refactor` 的 `245847e` 建的 `installer-test`（`LeihuLiantai-Test-2.4.2.1.exe`）。下載後先和附的 `.sha256` 核對。安裝檔沒有簽章，桌機的 PC-cillin 會擋，要先允許。

桌機現在裝著 2.4.0.1 的測試版（`%LOCALAPPDATA%\LeihuLiantaiTest`，`static` 裡還有舊介面的 `index.html`、`app.js`），直接在上面覆蓋安裝。OBS 開著時，匯入的歌會走直播中的 CPU 輕量處理；測處理流程時先關掉 OBS，測直播項目時再開。

| 項目 | 做法 | 要看到的 |
|---|---|---|
| 覆蓋安裝「更新」 | 2.4.0.1 測試版上直接裝，問「更新／全新重裝」選「是」 | 版本 2.4.2.1；歌曲庫、錄音、設定都在；`static` 裡沒有 `index.html`、`app.js`，有 `v2` |
| AMD 加速自動安裝 | 看上一項的安裝進度和 `logs\install.log` | 印出偵測到 RX 9070 XT（gfx1201），自動安裝 AMD 顯示卡加速版，多下載約 1.8 GB；顯示卡測試通過 |
| 主畫面 | 開練唱台；瀏覽器另外開 `http://127.0.0.1:<埠>/?classic=1` 和 `/static/index.html` | 開的是新介面，沒有空白頁；`?classic=1` 也是新介面；`/static/index.html` 是 404 |
| 分離與評分走顯示卡 | 匯入一首歌，做完後錄一段 | 分離、旋律、歌詞完成；處理進度沒有「沒有偵測到顯示卡」；評分出來 |
| 歌詞自動儲存與復原 | 逐句清單按「對準」、文字框改一個字，等 2 秒後換歌再換回來；再按 Ctrl+Z | 改動都還在；Ctrl+Z 一步一步退回 |
| 逐字微調、本機對齊 | 「調整歌詞」那排的「⋯ › 逐字微調視窗」；歌詞面板按「本機對齊（免費）」 | 視窗一次三句、拖得動字；對齊完成、時間合理 |
| 循環這一句、快捷鍵一覽 | 播放中按 L；按 ? | 反覆播放目前這一句，再按 L 取消；跳出快捷鍵一覽 |
| 歌曲庫多選 | 勾兩首，移到一個分類；排序選「最近練過」 | 兩首都移過去；剛練的歌排最前面 |
| 按兩次確認 | 刪一首測試用的歌：「⋯ › 刪除」按一次、等 3 秒、再按一次；再試 3 秒內連按 | 第一次按鈕變「確定刪除？」、等太久會變回去；3 秒內再按才刪 |
| 對話框 | 打開設定，按 Esc；在編輯資訊的歌名欄用注音打字，選字時按 Enter、Esc | Esc 關掉；選字時不會送出或關掉對話框 |
| 空白鍵 | 滑鼠點一下「循環 A–B」後按空白鍵；再用 Tab 移到別的按鈕按空白鍵 | 滑鼠點過的照樣播放／暫停；Tab 移到的是按那個按鈕 |
| 直播歌詞與待唱清單 | 開 OBS，加直播歌詞（網址不帶參數），在練唱台改直播歌詞樣式；把兩首加進待唱清單，開直播分享用的視窗 | OBS 幾秒內套用新樣式；分享用視窗看到同一份待唱清單、順序一樣 |
| 說明頁 | 上方的「說明」分頁，和開始功能表的「使用說明」 | 六個分頁、左邊有目錄；版本是 2.4.2.1 |
| app.log | `laptop_release_2.3.5.2.ps1 -Phase collect`（版號參數改 2.4.2.1） | 沒有 Traceback、交給 CPU 處理程式、評分沒有完成；`[lyrics]`、`[separate]` 的背景工作沒有錯誤 |

說明：
- 「更新」會自動下載約 1.8 GB 的加速套件，網路慢時要等比較久。顯示卡測試沒過時會自動改裝 CPU 版，記下失敗，之後不再自動試；這時記下 `install.log` 的原因，不算發版擋住的問題，但要寫進結果。
- 不要按「用高品質人聲模型重做全部歌曲」：會重做歌曲庫裡每一首，很花時間。
- 不做「解除安裝」：解除安裝的清單這版沒改，2.3.6.1 測過。實測完再自己解除安裝測試版。

## 三、發版

1. 這份文件和 `docs/release-notes-2.4.2.1.md` 合併、實測通過後，在 `refactor` 上打 `v2.4.2.1` tag 並推送（要你同意）。CI 會建 draft release。
2. 用 `gh release edit v2.4.2.1 -R lydek/Leihu-singsing --notes-file <說明> --draft=false --latest` 貼說明並發佈（要你同意），再確認 `releases/latest`、附件、授權段落。
