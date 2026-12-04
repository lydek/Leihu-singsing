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

## 實測結果（2026-12-04，桌機）

在桌機做（Ryzen 9 9900X3D、Radeon RX 9070 XT、沒有 NVIDIA）。安裝檔用 CI run `47163308458` 建的測試版，對應 `e0101bb`；PR #49 只改文件，不另建安裝檔。sha256 `a0ce5c43…e433a3`，和 CI 附的 `.sha256` 相同。

| 項目 | 結果 |
|---|---|
| 覆蓋安裝「更新」 | 通過。偵測到已安裝 2.3.5.2（cpu），照更新流程走；裝完版本 2.3.6.1；安裝資料夾裡自己放的 `my.txt`、`my-folder` 都在 |
| ONNX Runtime | 通過。`install_ort` 先移除 `onnxruntime 1.22.0`，再裝 `onnxruntime-directml==1.22.0`；「檢查」段落「人聲分離：1.22.0 DmlExecutionProvider」；分離時 audio-separator 記 ONNX Runtime DirectML package、用 CPU（開關沒打開） |
| 匯入、錄音評分 | 通過。關掉 OBS、重開程式後匯入一首，兩次分離（67.1、35.0 秒）、旋律都完成；錄一段（`POST …/takes` 200）評分出來 |
| app.log | 2.3.6.1 啟動之後 734 行，Traceback 0 |
| 省記憶體模式 | 部分。勾選、存檔（`POST /api/config`）後匯入一首，分離、旋律都完成，最後取消勾選（`config.json` 的 `low_memory` 是 `false`）。但當時 OBS 開著，走的是直播中的 CPU 輕量處理：輕量處理不辨識歌詞，所以 Whisper 那部分沒跑到；log 裡也沒有勾選後重開程式的紀錄。存設定有 `tests/test_low_memory.py`，這台的效能基準也用省記憶體模式跑過分離和歌詞辨識（`6272b6a-desktop-9900x3d-cpu-lowmem`），所以不重測 |
| 解除安裝「一併刪除」 | 通過。程式、`library`、`setlists`、設定檔、`.hui_fixed`、`.twp_fixed.json`、測試版的登錄項都刪掉；`my.txt`、`my-folder` 留著（所以資料夾留著）；正式版 `LeihuLiantai`（2.1.0）沒受影響 |

另外發現：
- 開程式時 OBS（`obs64.exe`）在執行，「直播中暫停背景處理」又是預設開著，所以匯入的歌照設計走「直播中：CPU 輕量處理」。這是預期行為，不是這版造成的。不過標籤寫「下播後自動補做高品質」，在沒有 NVIDIA 的電腦上只能用標準模型，這句會讓人誤會；這是上游的文字，這版沒改。
- `lyrics.log` 有一筆 `lead_fix_sweep: UserError: 找不到這首歌`：刪掉一首歌時，背景的主唱補回剛好處理到它。只記錯誤，沒有中斷處理。

沒測：NVIDIA 顯示卡上的完整流程（這版沒改高品質模型路徑）、DirectML 開關打開（第 8 批在這台錄過數值、效能基準）、覆蓋安裝「全新重裝」（安裝檔的這段這版沒改）。

## 三、發版

1. 這份文件和 `docs/release-notes-2.3.6.1.md` 合併、實測通過後，在 `refactor` 上打 `v2.3.6.1` tag 並推送（要你同意）。CI 會建 draft release。
2. 用 `gh release edit v2.3.6.1 --notes-file <說明> --draft=false --latest` 貼說明並發佈（要你同意），再確認 `releases/latest`、附件、授權段落。
