# 2.3.6.1 發版前的實測（桌機）

`refactor` 從 2.3.5.2 之後多了上游 2.3.6 的同步（6 個同步 commit）和三批 fork 修正（同步審查 7 項、同步後審查兩輪 18 項）。同步時已經驗證過 `d86a51e` 和 `v2.3.6` 的 CPU 數值基準 38／38 相同；之後的修正改了分離寫 meta 的時機、佇列、背景工作，在 `a7c00f9` 重錄確認處理結果沒變（見一）。這份文件列出發版前要做的事。

安裝檔的改動只有版號和解除安裝時多刪兩個記號檔（`.hui_fixed`、`.twp_fixed.json`），比照 2.3.5.2 在桌機用 CI 的測試版做，不另外在筆電測（顯示卡上的高品質模型路徑這次沒改）。

## 一、CPU 數值基準（已完成）

2026-12-02 在 `refactor` 最新的 `a7c00f9` 錄，和 `v2.3.6` 比：38／38 個檔案完全相同，異常「無」，1022.8 秒。摘要在 `tests/numeric/baselines/a7c00f9-desktop-9900x3d-cpu-refactor.json`。

```powershell
& "$env:LOCALAPPDATA\LeihuLiantai\python\python.exe" tests\numeric\baseline.py a7c00f9 --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json --against=v2.3.6
```

錄之前 `tests/private` 的私有素材被 worktree 清理刪掉過，改放在 worktree 外的 `D:\code\lydek\Leihu-singsing-private`（各 worktree 的 `tests/private/*` 用 junction 指過去）；歌曲、模型、合成素材都照 sha256 核對過，和 `v2.3.6` 那次相同。

## 二、安裝檔實測（桌機，CI 的測試版）

用 `refactor` 最新 commit 的 installer workflow 建的 `installer-test`（`LeihuLiantai-Test-2.3.6.1.exe`）。桌機的 PC-cillin 會擋未簽章的安裝檔，要先允許。

| 項目 | 做法 | 要看到的 |
|---|---|---|
| 覆蓋安裝「更新」 | 2.3.5.2 測試版上直接裝，問「更新／全新重裝」選「是」 | 版本 2.3.6.1；安裝資料夾裡自己放的檔案、歌曲庫、設定都在 |
| 匯入、錄音評分 | 匯入一首歌、錄一段 | 分離、旋律、歌詞都完成，評分出來 |
| app.log | `laptop_release_2.3.5.2.ps1 -Phase collect`（版號參數改 2.3.6.1） | 沒有 Traceback、交給 CPU 處理程式、評分沒有完成；`[lyrics]` 的背景修正沒有錯誤 |
| 解除安裝「一併刪除」 | 解除安裝，問要不要刪歌曲庫選「是」 | 程式、歌曲庫、設定、`.hui_fixed`、`.twp_fixed.json` 都刪掉；資料夾裡自己放的檔案還在（所以資料夾留著） |

## 三、發版

1. 這份文件和 `docs/release-notes-2.3.6.1.md` 合併後，在 `refactor` 上打 `v2.3.6.1` tag 並推送（要你同意）。CI 會建 draft release。
2. 用 `gh release edit v2.3.6.1 --notes-file <說明> --draft=false --latest` 貼說明並發佈（要你同意），再確認 `releases/latest`、附件、授權段落。
