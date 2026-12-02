# 第 8 批：AMD 顯示卡實驗，第一步（標準分軌走 DirectML）計畫（2026-12-02，已實作，驗收結果見第 5.1 節）

`next-version-plan.md` 第 2 節第 8 批：先讓標準分軌的兩個 ONNX 模型（`UVR-MDX-NET-Inst_HQ_3.onnx`、`UVR_MDXNET_KARA_2.onnx`）在 AMD 顯示卡上改走 ONNX Runtime DirectML，做成實驗開關，預設行為不變。高品質分軌、torchcrepe、歌詞辨識這次不做，只記評估結果（第 6 節）。

這份文件原本對照 `refactor`（`cdfab9a`，2.3.6.1）寫成；實作之後 rebase 到 `c5b673f`，驗收重錄（第 5.1 節）。量測都在暫存環境做，沒有動已安裝的練唱台環境。

## 1. 結論

可行，而且差異比預期小很多：

- DirectML 下兩個模型的 ONNX session 實際都用 `DmlExecutionProvider`，沒有退回 CPU。
- 一首歌的標準分軌從 99～132 秒降到 24～31 秒（約 4 倍）。
- 三軌和 CPU 的差距只有 24 位元 WAV 的最後幾個位元（SNR 80～98 dB，最大差 3～6×10⁻⁵）。主唱分到合音這類分離結果的差異不會發生。
- `onnxruntime-directml` 的 CPU provider 和現在的 `onnxruntime`（CPU 版）輸出逐位元相同。只換套件、開關關著時，數值不變。

## 2. 現在的程式怎麼選 provider

- `separate_uvr`（`leihu/core/separation.py`）→ `_separate` → `gpu_worker.call("separate", …)` → 子程式的 `t_separate` 建 `Separator`、`load_model`、`separate`。
- 直播中（`cfg["_cpu"]`）走 `CPU_POOL`，子程式有 `LEIHU_CPU_WORKER=1`、`CUDA_VISIBLE_DEVICES=-1`。顯示卡卡住（`GpuStalled`）時，`step_separate` 也改用這條路重做。
- audio-separator 0.47.0 的 `Separator.setup_torch_device` 決定 `onnx_execution_provider`：
  - 有 CUDA → `["CUDAExecutionProvider"]`。
  - `use_directml=True` **而且**裝了 `torch_directml` → `configure_dml`，torch 裝置改成 DirectML，ONNX 用 `["DmlExecutionProvider"]`。
  - 其他情況 → `["CPUExecutionProvider"]`。
- `torch-directml` 最新版是 0.2.5.dev240914，要求 `torch==2.4.1`、`torchvision==0.19.1`，和現在的 torch 2.11.0 衝突。所以不能用 `use_directml=True`。
- MDX 模型（兩個標準模型）在 `segment_size == dim_t` 時走 `ort.InferenceSession(model, providers=self.onnx_execution_provider)`。STFT 在 torch 裝置上算，維持 CPU 就好。現在的設定兩個模型都走這條路（量測時 session 都建起來了）。
- 做法：在 `Separator(...)` 建好之後、`load_model` 之前，把 `sep.onnx_execution_provider` 改成 `["DmlExecutionProvider", "CPUExecutionProvider"]`。torch 裝置仍是 CPU。RoFormer（`.ckpt`，PyTorch）不讀這個欄位，不受影響。

## 3. 量測（2026-12-02）

環境：開發機（Ryzen 9 9900X3D、RX 9070 XT 16 GB，驅動 32.0.32029.2010；另有 CPU 內顯 AMD Radeon Graphics）。已安裝版本的內嵌 Python 複製兩份到 `D:\tmp`：

- `leihu-cpu`：原樣（`onnxruntime` 1.22.0，provider 只有 Azure、CPU）。
- `leihu-dml`：`pip uninstall onnxruntime`，`pip install --no-deps onnxruntime-directml==1.22.0`（和 `installer.ORT_VERSION` 同版）。provider 是 `DmlExecutionProvider`、`CPUExecutionProvider`。

腳本在 `D:\tmp\leihu-dml\scripts`（不進 git）：`sep_bench.py` 照 `t_separate` 的參數建 `Separator`（WAV、44100 Hz、不開 autocast），先跑 HQ_3（混音 → 人聲／伴奏），再拿 HQ_3 的人聲跑 KARA_2（人聲 → 主唱／合音）。和 app 的分離流程相同。從 session 讀實際 provider。`run_bench.ps1` 同時每 0.5 秒讀 Windows 的 `GPU Process Memory`、`GPU Engine` 計數器記峰值。`compare.py` 逐軌比 SNR（以前者為參考）、最大絕對差、相關係數。

### 3.1 耗時與顯示卡記憶體

| 歌 | 後端 | HQ_3 載入／分離 | KARA_2 載入／分離 | 總計 | 顯示卡專用記憶體峰值 | 共用記憶體峰值 |
|---|---|---|---|---|---|---|
| real01（一般女聲，4 分 23 秒） | CPU（`onnxruntime`） | 2.7／58.6 秒 | 0.2／39.7 秒 | 101.3 秒 | 0 | 0 |
| real01 | CPU（`onnxruntime-directml` 的 CPU provider） | 1.6／58.6 秒 | 0.1／38.2 秒 | 98.8 秒 | 0 | 0 |
| real01 | DirectML（第 1 次） | 3.2／14.0 秒 | 0.2／9.9 秒 | 27.5 秒 | 1845 MB | 31 MB |
| real01 | DirectML（第 2 次） | 1.8／12.7 秒 | 0.2／9.4 秒 | 24.3 秒 | 1845 MB | 31 MB |
| real02（多層合音，約 6 分） | CPU（`onnxruntime-directml` 的 CPU provider） | 1.6／77.8 秒 | 0.1／52.3 秒 | 132.0 秒 | 0 | 0 |
| real02 | DirectML | 1.6／16.7 秒 | 0.2／11.9 秒 | 30.6 秒 | 1845 MB | 31 MB |

- 各組只跑 1 次（DirectML real01 跑 2 次），沒有取中位數。正式數字等效能基準（第 5 節）。
- CPU 的時間和平常 app 裡的 90～140 秒一致。app 的一般子程式沒有限制 ONNX 的執行緒數，這裡也沒有限制。
- 顯示卡引擎使用率峰值 37～42%：瓶頸在 CPU 上的 STFT 和前後處理，不在顯示卡。

### 3.2 輸出差異

輸出是 24 位元 WAV（`PCM_24`）。

| 比較 | 歌 | 人聲 | 伴奏 | 主唱 | 合音 |
|---|---|---|---|---|---|
| CPU vs DirectML | real01 | 97.16 dB | 97.55 dB | 90.99 dB | 80.05 dB |
| CPU vs DirectML | real02 | 94.33 dB | 98.23 dB | 82.13 dB | 85.30 dB |
| DirectML 第 1 次 vs 第 2 次 | real01 | 353.61 dB | 353.76 dB | 353.09 dB | 341.12 dB |
| `onnxruntime` vs `onnxruntime-directml`（都用 CPU provider） | real01 | 353.61 dB | 353.76 dB | 353.09 dB | 341.12 dB |

- 數值是 SNR；所有比較的相關係數都是 1.000000，能量比都是 1.0000。
- CPU vs DirectML 的最大絕對差 3×10⁻⁵（real02 主唱 6×10⁻⁵），只有 24 位元的最後幾個位元。主唱、合音的差距是人聲軌的差距再經過 KARA_2 放大後的結果，還是在聽不出來的範圍。
- 最後兩列的「353 dB」是浮點計算的極限，代表檔案相同。主唱、合音兩個檔的 SHA-256 已核對相同。
  - DirectML 同一台跑兩次結果相同：數值基準的「同一版逐檔相同」在 DirectML 下也可能成立。目前只看過這一首。
  - 只換套件、開關關著時，輸出逐位元相同。

### 3.3 其他檢查

- **相依性**：`onnxruntime-directml` 和 `onnxruntime` 都裝在同一個 `onnxruntime` 資料夾，不能並存，要先移除 CPU 版。`pip check` 只多一行「faster-whisper 1.2.1 requires onnxruntime, which is not installed」。NVIDIA 使用者現在裝的 `onnxruntime-gpu` 也有同樣的情況。faster-whisper 的 Silero VAD（`get_vad_model()`）在 DirectML 版下載入正常。
- **選哪張顯示卡**：DirectML 預設用 `device_id=0`。開發機上 `device_id=0` 是 RX 9070 XT（同一個模型跑 20 次 0.93 秒）；`device_id=1` 是內顯（28.97 秒，慢約 30 倍）。`device_id=0` 是 DXGI 列出的第一張卡，通常是接螢幕的那張。螢幕接在主機板（內顯）上的電腦可能會選到內顯。`performance_preference`、`device_filter` 這兩個選項在 1.22.0 測不出效果：`minimum_power` 也選到 9070 XT。
- **套件大小**：`onnxruntime-directml` 1.22.0 的 cp311 wheel 23 MB，CPU 版 12 MB。

## 4. 做法

### 4.1 開關

- 環境變數 `LEIHU_DIRECTML=1` 才啟用，預設關（要使用者決定的事 1）。主程式的環境會傳給子程式（`Pool._spawn` 用 `dict(os.environ, …)`）。
- 啟用的條件全部成立才改 provider：
  1. `LEIHU_DIRECTML=1`。
  2. 不是 CPU 處理程式（沒有 `LEIHU_CPU_WORKER`）。直播中、顯示卡卡住後的重做都維持 CPU，不佔顯示卡。
  3. audio-separator 自己選的是 `["CPUExecutionProvider"]`。有 NVIDIA 時照舊用 CUDA。
  4. `onnxruntime.get_available_providers()` 裡有 `DmlExecutionProvider`。
- 開關打開但條件 4 不成立（套件不是 DirectML 版）時，記一行 log 說明原因，照 CPU 跑。
- 開關打開而且有 DirectML 時，記一行 log：「標準分軌改用 DirectML（實驗）」。實際 provider 由 `child_hook` 的 `[device]` 記錄（已支援 `dml`）。

### 4.2 要改的檔案

| 檔案 | 改動 | 上游檔案 |
|---|---|---|
| `leihu/directml.py`（新） | `providers(current)`（原本打算放在 `leihu/core/separation.py`，但那個檔案由 `pipeline._load_part` 載入、不能單獨 import，`t_separate` 拿到的 `P` 在測試裡也是假的，所以獨立成一個模組）：條件成立時回傳 `["DmlExecutionProvider", "CPUExecutionProvider"]`，否則回傳 `None`，並記 log | 否 |
| `gpu_worker.py` | `t_separate` 在 `Separator(...)` 之後加 2 行：有回傳值就設定 `sep.onnx_execution_provider`。`_sep_diag` 的套件清單加上 `onnxruntime-directml` | 是，3 行 |
| `installer.py` | `install_packages` 結尾（第 524～527 行）和 `verify()` 的自動修復（第 600～602 行）都在裝 ONNX Runtime，收成一個小函式：先 `pip uninstall -y onnxruntime onnxruntime-gpu onnxruntime-directml`，再 `--force-reinstall --no-deps` 裝目標套件。目標套件看要使用者決定的事 2。三個套件都裝在同一個 `onnxruntime` 資料夾：`verify()` 現在沒有先移除就重裝，原本是另一個套件時會混裝；每次更新，`requirements-win.txt` 的 faster-whisper 也會把 CPU 版裝回來疊在上面，要靠這一步清乾淨。`installed_versions()`（第 295 行）的 `onnxruntime*` 項目沒有人讀（只有 `TORCH` 的版本會被比對），不改 | 是（不在 `--leak` 的 `FRONT` 清單裡，不用登記 `OWN_CHANGES`） |
| `tests/test_directml.py`（新） | `directml_providers` 的 4 個條件各一個案例（`monkeypatch` 環境變數與 `ort.get_available_providers`）；開關關著時 `t_separate` 不改 `onnx_execution_provider`（假的 `Separator`）。rebase 到 `c5b673f` 後照 `tests/test_properties.py` 改成 Hypothesis 性質測試：開關的條件、只有 `.onnx` 模型才換 provider 都用隨機輸入對照規格，原本的案例留成 `@example`；`tests/test_perf_gpu.py` 同樣測 `GPU Process Memory` 的加總；安裝 ONNX Runtime 的函式先移除三個套件再裝目標套件（假的 `pip`，`install_packages`、`verify()` 兩條路都測） | — |
| `tests/numeric/sandbox.py` | `environment()` 的套件清單加上 `onnxruntime-directml`（CPU 版環境沒裝它就不會記，`--against=cdfab9a` 比的整份 `environment` 不變）。有 `LEIHU_DIRECTML` 時用 `self.cond(...)` 記在條件裡，照 `OPENBLAS_NUM_THREADS` 的做法（不放進 `environment()`） | — |
| `tests/numeric/baseline.py` | `FLOOR_PACKAGES` 加上 `onnxruntime-directml`。`gpu_used()` 不改：第 3.2 節同一台跑兩次逐位元相同，DirectML 先照 CPU 的標準要求同一版逐檔相同（比相似度下限更嚴）。如果它把 `dml` 也算顯示卡，跑 2 次以上時會去找 `v2.3.2-<標籤>-similarity-fixed.json`；`v2.3.2` 沒有 DirectML，這個下限錄不出來，報告一定會列異常。之後真的遇到 DirectML 不穩定，再另外決定判定方式 | — |
| `docs/next-version-plan.md` | 第 8 批那一列補上這份文件的連結和結果 | — |

前端（`static/*`）、`setup/install.ps1`、`installer/leihu.nsi` 都不改。

### 4.3 測試順序

先寫 `tests/test_directml.py`，確認失敗後再改程式。

## 5. 驗收

| 項目 | 怎麼做 | 標準 |
|---|---|---|
| 開關關著、套件不變 | 已安裝版本的內嵌 Python：`tests/numeric/baseline.py <commit> --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json --against=cdfab9a` | 38／38 逐檔相同，異常「無」 |
| 開關關著、換成 DirectML 版套件（決定 2 選 B 時必做） | `D:\tmp\leihu-dml` 的 Python：`baseline.py <commit> --label=desktop-9900x3d-cpu-ortdml --plan=tests/private/plans/refactor.json`（**不加** `--against`：它用同一個標籤找對照，而且會比整份 `environment`，套件不同一定報異常）。再用 `tests/numeric/compare.py <第 1 列的 run1> <這一列的 run1>` 逐檔核對（輸出在 `tests/private/upstream/<版本>/numeric/<標籤>-refactor/run1`） | `compare.py` 的逐檔核對 38／38 相同，`baseline.py` 異常「無」。證明 CPU 使用者換套件後輸出不變 |
| 開關打開 | `D:\tmp\leihu-dml` 的 Python，`LEIHU_DIRECTML=1`：`baseline.py <commit> --label=desktop-9070xt-dml --plan=tests/private/plans/refactor.json`（不加 `--against`，計畫的數值段落是 1 次，不會走相似度下限）。再用 `compare.py <第 1 列的 run1> <這一列的 run1>` 印逐檔核對和差距表 | 報告的 `[device] separate onnx …` 兩個模型都是 `實際=dml`；其他步驟照舊是 `cpu`。`baseline.py` 異常「無」。`compare.py` 的逐檔核對預期不同（結束代碼 1 是正常的）。差距表全部附在報告；分軌三軌的 SNR 另外算；超過固定門檻的項目（旋律、歌詞、評分可能被分軌的小差異放大）逐項說明原因 |
| 開關打開、同一版跑兩次 | 上一列換一個標籤（`--label=desktop-9070xt-dml-2`）再跑 1 次，`compare.py <上一列的 run1> <這次的 run1>` | 逐檔核對相同。不同時列出差距表，回頭決定 DirectML 的穩定性判定（第 4.2 節 `gpu_used()` 那一列） |
| 效能 | `tests/perf/baseline.py` 開關關、開各一次（計畫 `refactor`，3 次取中位數） | 分離步驟的時間寫進報告 |
| 顯示卡記憶體會還 | app 開著，開關打開，連續匯入 2 首，看工作管理員（或 `GPU Process Memory` 計數器）子程式的專用記憶體 | 每首結束後降回接近 0，不會一首一首累加 |
| 聽 | 開關打開分 real02（多層合音），和 CPU 版比副歌的主唱軌、合音軌 | 主唱沒有被分到合音 |
| 一般檢查 | `uv run pytest`、`uvx ruff@0.17.6 check --select E9,F .`、`tests/contract/check_snapshot.py`（內嵌 Python）、`compare_upstream.py v2.3.6 --leak --since=v2.3.5` | 全過；漏移檢查沒有新差異 |

### 5.1 驗收結果（2026-12-03，rebase 到 `refactor` 的 `c5b673f` 之後重錄，程式 `3679a02`）

2026-12-02 第一次驗收是在 `cdfab9a` 上做的（程式 `df7d70a`）。之後 `refactor` 前進到 `c5b673f`（2.3.6 同步後審查的修正、Hypothesis 性質測試、`tests/` 的 ruff 清理），分支 rebase 上去，下面全部重錄；舊的 `df7d70a-*` 摘要已經刪掉，結果寫在這一節。rebase 前後 DirectML 的輸出逐位元相同（第 3 列）。

`c5b673f` 之前沒有 CPU 數值基準，先用同一個標籤、計畫錄一份當第 1、2 列的對照：異常只有 `--against=a7c00f9` 找不到 a7c00f9 的完整輸出（這個 worktree 沒有，只有進 git 的摘要），另外用 `compare.py` 和主 worktree 裡 a7c00f9 的輸出逐檔核對，38／38 相同。摘要在 `tests/numeric/baselines/`、`tests/perf/baselines/`（`c5b673f-desktop-9900x3d-cpu-refactor.json`、`3679a02-*-refactor.json`）。

| 項目 | 結果 |
|---|---|
| 開關關著、套件不變（`desktop-9900x3d-cpu`） | `--against=c5b673f` 38／38 個檔案完全相同，異常「無」，1065.2 秒 |
| 開關關著、換成 DirectML 版套件（`desktop-9900x3d-cpu-ortdml`） | `compare.py` 和 `c5b673f` 逐檔核對 38／38 相同，異常「無」，1126.5 秒。兩個分離模型都是 `實際=cpu` |
| 開關打開（`desktop-9070xt-dml`） | 異常「無」，746.1 秒（同一個計畫，開關關著是 1065.2 秒）。兩個分離模型都是 `實際=dml`；旋律、歌詞（含 Silero VAD）照舊是 `cpu`。和第 1 列比：差距表 98 項全部在固定門檻內，分離 SDR 71.4～98.6 dB，匯出檔 96.1 dB。逐檔核對 17 個相同、21 個不同：分軌 18 個檔每個取樣最大差 3.05×10⁻⁵～6.1×10⁻⁵，`songsing01/export.wav` 最大差 3.67×10⁻⁵，real02 的 `lyrics_auto.lrc` 有 1 行時間差 60 毫秒（01:40.83 → 01:40.89），real02 `meta.json` 的歌詞涵蓋率 `cover` 0.452 → 0.451。和 rebase 前（`df7d70a`）開關打開的輸出逐檔核對 38／38 相同 |
| 開關打開、同一版跑兩次（`desktop-9070xt-dml-2`） | 744.2 秒，和上一列逐檔核對 38／38 相同。DirectML 在這張卡上同一版逐位元相同，`gpu_used()` 不改的判斷成立 |
| 一般檢查 | `uv run pytest` 623 個通過（`uv sync --locked --group test` 的環境，和 CI 相同）；`uvx ruff@0.17.6 check --select E9,F .`、`uvx ruff@0.17.6 check tests` 通過；`check_snapshot.py`（內嵌 Python）兩次都是 144 個案例和快照相同、94 條路由都有案例；`compare_upstream.py v2.3.6 --leak --since=v2.3.5` 漏移檢查 0 項。測試改成 Hypothesis 性質測試後，故意改壞程式 9 處（開關的值、CPU 處理程式、CUDA、回傳共用串列、`.onnx` 大小寫、PDH 狀態、instance 名稱兩種、`close()` 後沒清掉 handle）都會失敗 |
| 效能基準（`tests/perf/baseline.py 3679a02`，計畫 `refactor`，各 3 次取中位數，異常都是「無」） | 開關關著用已安裝版本的內嵌 Python（`desktop-9900x3d-cpu`），開關打開用 DirectML 版套件（`desktop-9070xt-dml`）。分離（`separate` 階段，含兩個模型與前後處理）：synth 84.13 → 23.63 秒、real01 100.5 → 27.15 秒、real02 135.43 → 35.1 秒，約快 3.6～3.9 倍。子程式裡兩個模型各自的時間：real01 HQ_3 57.5～57.7 → 13.3～13.5 秒、KARA_2 38.0～38.2 → 8.8～9.2 秒；real02 HQ_3 78.2～78.6 → 17.0～17.1 秒、KARA_2 50.8～51.2 → 12.1～12.2 秒。分離時子程式的 private bytes 從約 6.8～7.0 GB 降到 4.3～4.5 GB。旋律、移調、評分、匯出的中位數差距都在 0.3 秒內，範圍重疊。歌詞三首開關打開都慢一點：synth 15.17 → 15.72 秒（3 次的範圍不重疊）、real01 67.85 → 68.66 秒、real02 38.18 → 39.29 秒（範圍重疊），約 3%；子程式的 whisper 工作也是一樣慢 0.5～1 秒。原因沒有查：可能是 Silero VAD 改用 DirectML 版套件裡的 CPU provider，或分離後顯示卡驅動還佔著 CPU。和分離省下的 60～100 秒相比很小，先記下來 |
| 顯示卡記憶體（效能基準裡量的） | 補上的工具這次量得到 AMD 顯示卡：每秒讀 `GPU Process Memory` 計數器，只算被測程式和子程式。開關打開：三首的分離階段都是 1845 MiB，之後的旋律、歌詞、移調、評分、匯出階段都是 73 MiB（子程式還在、模型已經釋放），`idle_after` 0；9 次都一樣，不會一首一首累加。開關關著全部是 0。這是 `run_perf.py` 一首歌一個新的被測程式量的；沒有驗證 app 開著連續匯入很多首時的情況 |
| 顯示卡記憶體會還（2026-12-02 手動量） | 用 `D:\tmp\leihu-dml\scripts\vram_release.py` 在同一個行程裡用真正的 `gpu_worker.t_separate`（開關打開）連續分 real01、real02，外面每 0.4 秒讀這個行程的 `GPU Process Memory`。HQ_3 峰值 1845～1848 MB、KARA_2 1039 MB，每首分完降到 73 MB，第二首結束後也是 73 MB，和上一列相同 |
| 聽 | **略過，依數值判斷**（2026-12-02 使用者決定）：real02 的主唱、合音和 CPU 版的 SDR 是 82.0、85.1 dB，音符完全相同；每個取樣最大差 6.1×10⁻⁵（約 -84 dBFS），遠低於聽得出來的程度。分好的檔案留在 `D:\tmp\leihu-dml\out\real02-dml`、`real02-cpu`，之後要聽可以直接比 |

## 6. 範圍外與評估

| 項目 | 評估 | 這次 |
|---|---|---|
| 高品質分軌（BS-RoFormer、MelBand RoFormer） | PyTorch 模型。要走 DirectML 需要 `torch-directml`，它要求 torch 2.4.1，和現在的 2.11.0 衝突，得另外維護一套 torch。audio-separator 0.47.0 在 `mdxc_separator.py` 寫明 RoFormer 在 DirectML 下預設回 CPU：torch-directml 的記憶體配置撐不住分段推論，會出現「DML allocator out of memory」。可以用 `AUDIO_SEPARATOR_FORCE_DML_MDXC=1` 強制試，但它自己說會用光顯示卡記憶體。另一條路是 PyTorch ROCm on Windows（RX 9070 XT 是 RDNA4），要另外評估套件來源與安裝大小 | 不做 |
| torchcrepe（旋律） | 同上，要 `torch-directml` 或 ROCm 版 torch | 不做 |
| 歌詞辨識（faster-whisper／CTranslate2） | CTranslate2 沒有 DirectML。可能的路是 CTranslate2 ROCm 版或 whisper.cpp（Vulkan），都要換後端 | 不做 |
| 選顯示卡 | 第 3.3 節：預設 `device_id=0`，螢幕接內顯的電腦可能選到內顯 | 只記 log，不加選項（決定 3） |
| `/api/status`、設定頁顯示 DirectML | 實驗階段看 log 就夠 | 不做 |

## 7. 風險

- **audio-separator 的內部欄位**：直接改 `sep.onnx_execution_provider` 依賴 0.47.0 的內部欄位。升級 audio-separator 時，要確認 `MDXSeparator.load_model` 還是讀這個欄位。開關打開時，`child_hook` 的 `[device]` 會顯示實際 provider。測試用假的 `Separator`，抓不到這種改變，靠開關打開的數值基準驗收。
- **只在一張卡上試過**：只量了 RX 9070 XT。舊的 AMD 卡、Intel 內顯、驅動版本不同時，速度和數值差距可能不同。實驗開關不影響預設，影響限於自己打開的人。
- **退回 CPU 不會出錯**：session 建不起來時，ORT 會照 provider 清單改用 CPU。開關打開也不會比現在差，只是慢。執行中改用 CPU 會被 `child_hook` 記錄。
- **顯示卡記憶體**：一次分離約 1.8 GB。和別首重疊處理時是兩倍。16 GB 的卡沒有問題，4 GB 以下的卡可能不夠。不夠時 ORT 會丟錯誤，現有的 `_overlap_oom` 判斷字串是「out of memory」，DirectML 的訊息格式還沒確認。
- **安裝程式**：決定 2 選 B 時，所有沒有 NVIDIA 的 Windows 使用者都會換成 DirectML 版套件（行為不變，但套件不同）。驗收的第 2 列就是為了確認這件事。

## 8. 要你決定的

計畫審查（2026-12-02）同意下面三項的建議；審查指出的驗收流程和安裝程式問題已經改進第 4.2、5 節。

1. **開關的形式**：
   - A（建議）：環境變數 `LEIHU_DIRECTML=1`。不改前端和設定檔，只有打開的人受影響。
   - B：設定頁加選項。要改 `static/*`、設定的預設值，並把設定傳到子程式（`t_separate` 現在拿不到 `cfg`）。適合實驗結束、要讓一般使用者選的時候。
2. **安裝程式怎麼裝 DirectML 版**：
   - A：只讓安裝程式認得 DirectML 版（移除清單加上它，避免混裝）。要試的人自己換套件：
     ```powershell
     & "$env:LOCALAPPDATA\LeihuLiantai\python\python.exe" -m pip uninstall -y onnxruntime
     ```
     ```powershell
     & "$env:LOCALAPPDATA\LeihuLiantai\python\python.exe" -m pip install --no-deps onnxruntime-directml==1.22.0
     ```
     缺點是每次更新都會換回 CPU 版。開關打開時，log 會說找不到 DirectML。
   - B（建議）：沒有 NVIDIA 的 Windows（`tag == "cpu"`）一律裝 `onnxruntime-directml`。CPU provider 的輸出逐位元相同（第 3.2 節，驗收第 2 列再用完整計畫確認）。套件大 11 MB。開關只決定用不用，更新也會保留。改動是第 4.2 節那個安裝 ONNX Runtime 的函式裡選套件的那一行。
   - C：偵測到 AMD／Intel 的顯示卡才裝 DirectML 版。比 B 多一段偵測程式，好處不大。
3. **多張顯示卡**：先固定 `device_id=0`，只在 log 記下來（建議）；或現在就加 `LEIHU_DML_DEVICE` 讓使用者指定。
