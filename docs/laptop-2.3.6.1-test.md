# 2.3.6.1 發版前的實測（桌機）

2.3.6.1 從 `refactor` 的 `e0101bb` 發。2.3.5.2 之後多了：
- 上游 2.3.6 的同步（6 個同步 commit）和三批 fork 修正（同步審查 7 項、同步後審查兩輪 18 項）；
- `3abf379` 的三項修正（LRC 60 秒、檔名、0 秒分軌移調）；
- 第 8 批（標準分軌走 DirectML 的實驗開關，沒有 NVIDIA 時改裝 `onnxruntime-directml`）；
- 降記憶體第 1 批；
- 省記憶體模式（設定 `low_memory`，預設關）。

這份文件列出發版前要做的事。

安裝檔的改動：
- 版號；
- 解除安裝時多刪兩個記號檔（`.hui_fixed`、`.twp_fixed.json`）；
- `installer.py` 的 `install_ort`：更新時也會跑，沒有 NVIDIA 的電腦會換成 `onnxruntime-directml`。

比照 2.3.5.2 在桌機用 CI 的測試版做。桌機是 AMD 顯示卡，正好走 `onnxruntime-directml` 那條路。不另外在筆電測，因為 NVIDIA 顯示卡上的高品質模型路徑這次沒改。

## 一、CPU 數值基準（已完成，不用重錄）

`v2.3.6` 到 `e0101bb` 每一步都錄過，和前一步比都是 38／38 個檔案完全相同、異常「無」（CPU、refactor 計畫、標準模型）：

| 這次 | 和誰比 | 結果 | 涵蓋的改動 |
|---|---|---|---|
| `a7c00f9` | `v2.3.6` | 38／38 | 同步審查、同步後審查兩輪 |
| `c5b673f` | `a7c00f9` | 38／38 | `3abf379` 的修正、測試 |
| `3679a02`（rebase 後是 `27c0ecd`） | `c5b673f` | 38／38 | 第 8 批（開關關、CPU 版 onnxruntime） |
| `184aee1`（`c77f2ff`） | `3679a02` | 38／38 | 降記憶體第 1 批 |
| `6272b6a`（`2f08f3f`） | `184aee1` | 38／38 | 省記憶體模式（關著） |

說明：
- 括號裡是 rebase 到 `refactor` 後的 commit，tree 和錄的那個 commit 相同。
- `2f08f3f` 之後到 `e0101bb` 只有文件和測試。
- `c5b673f` 錄的時候，那個 worktree 沒有 `a7c00f9` 的輸出，所以沒有自動比對。後來用 `tests/numeric/compare.py` 直接比兩份輸出：38／38 相同，素材、模型、歌曲、套件也都相同。
- 第 8 批另外驗過 `onnxruntime-directml` 在 CPU 上和 CPU 版逐檔相同（`3679a02-desktop-9900x3d-cpu-ortdml`）。

私有素材在 worktree 外的 `D:\code\lydek\Leihu-singsing-private`，各 worktree 的 `tests/private/*` 用 junction 指過去。2026-12-02 原本放在 worktree 裡的那份被 worktree 清理刪掉，重建後歌曲、模型、合成素材都照 sha256 核對過，和 `v2.3.6` 那次相同。

## 二、安裝檔實測（桌機，CI 的測試版）

用 `refactor` 最新 commit 的 installer workflow 建的 `installer-test`（`LeihuLiantai-Test-2.3.6.1.exe`）。桌機的 PC-cillin 會擋未簽章的安裝檔，要先允許。

| 項目 | 做法 | 要看到的 |
|---|---|---|
| 覆蓋安裝「更新」 | 2.3.5.2 測試版上直接裝，問「更新／全新重裝」選「是」 | 版本 2.3.6.1；安裝資料夾裡自己放的檔案、歌曲庫、設定都在 |
| ONNX Runtime | 看 `logs\install.log` 的「檢查」段落 | 裝的是 `onnxruntime-directml`；「人聲分離」那項通過，provider 是 `DmlExecutionProvider` |
| 匯入、錄音評分 | 匯入一首歌、錄一段 | 分離、旋律、歌詞都完成，評分出來 |
| 省記憶體模式 | 設定頁「處理」勾「省記憶體模式」，存檔後再匯入一首 | 勾選框在、重開後還是勾著；分離、歌詞都完成。最後把它取消勾選，回到預設 |
| app.log | `laptop_release_2.3.5.2.ps1 -Phase collect`（版號參數改 2.3.6.1） | 沒有 Traceback、交給 CPU 處理程式、評分沒有完成；`[lyrics]` 的背景修正沒有錯誤 |
| 解除安裝「一併刪除」 | 解除安裝，問要不要刪歌曲庫選「是」 | 程式、歌曲庫、設定、`.hui_fixed`、`.twp_fixed.json` 都刪掉；資料夾裡自己放的檔案還在（所以資料夾留著） |

## 三、發版

1. 這份文件和 `docs/release-notes-2.3.6.1.md` 合併、實測通過後，在 `refactor` 上打 `v2.3.6.1` tag 並推送（要你同意）。CI 會建 draft release。
2. 用 `gh release edit v2.3.6.1 --notes-file <說明> --draft=false --latest` 貼說明並發佈（要你同意），再確認 `releases/latest`、附件、授權段落。
