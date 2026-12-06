# 第 7 批 7b：效能調整計畫（2026-11-28；7b-1 已實作，7b-2 不做，2026-12-07 決定）

`next-version-plan.md` 第 2 節第 7 批列了 6 項。7a（`_local` 改成交給 `CPU_POOL`）已經在 2.3.5.1 發佈。這份文件對照 `refactor`（`9bb170e`）現在的程式，重新判斷剩下 5 項要不要做、怎麼做，並列出開工前要錄的基準。

## 1. 各項的判斷

| 項目 | 來源 | 現在的程式 | 判斷 |
|---|---|---|---|
| R2：`/api/status` 不 import torch | 舊分支 `7ee7791` | 主程式本來就不載入 torch：`module_status()` 的 `cuda` 在主程式走 `gpu_info(block=False)`，讀 `models/gpu_probe.json`，沒有紀錄時在背景開顯示卡子程式檢查。7a 拿掉 `_local` 之後，主程式也不會再因為備援載入 torch（`tests/test_cpu_fallback.py` 有檢查） | **不用做**，上游已經解決 |
| R3：`OPENBLAS_NUM_THREADS` | 舊分支 `7ee7791` | 沒有設。實測見第 2 節 | **做**（7b-1）。一度因為效能基準的歌詞、評分變慢決定不做，重新量過確認變慢和它無關（第 6 節開工前的結果） |
| 伺服器不載入 librosa／numba | 3.19、舊分支 `c84046a` | 伺服器行程只剩 `read_audio` 會載入 librosa（連帶 numba、llvmlite）。旋律分析的 `librosa.feature.rms` 已經在子程式裡跑（`track_pitch` 交給 `gpu_worker`）。沒有 torchcrepe 時的 `pyin`、沒有 pedalboard 時的移調、聲像分離是備援路徑，已安裝版本平常走不到 | **做**（7b-1），逐值相同 |
| 伺服器不載入 scipy | 同上 | `_block_power`（響度的 K 加權，`scipy.signal.lfilter`）、`share._resample`（`resample_poly`）、`share.peak_limit`（`minimum_filter1d`、`uniform_filter1d`） | **不做**（2026-12-07 決定，第 4 節）：可以分成 `scipy.signal`（響度、重新取樣）和 `scipy.ndimage`（限幅）兩半各自評估，但哪一半都會改變輸出 |
| 38：濾波分段 | 舊分支 `73590fd` | 舊分支是把 scipy 的濾波換成 numpy 寫法之後，再分段算來壓低記憶體尖峰。現在用的是 scipy 的濾波，本來就沒有那份整首大小的暫存 | 只有做 scipy 那一半才需要；第 4 節不做，這項也不做 |
| S31：`SetErrorMode`、`ffmpeg_path()` 從 import 搬到 `init_runtime()` | 舊分支 `a142c98` | `pipeline.py` import 時就執行（`SetErrorMode` 在檔案前段，`ffmpeg_path()` 在 `_load_part("process")` 後面） | **建議不做**（第 5 節）：不是效能問題 |

## 2. 量測（2026-11-28）

開發機（Ryzen 9 9900X3D，24 個邏輯核心），已安裝版本的內嵌 Python 3.11.9（librosa 0.11.0、scipy 1.17.1、numpy 2.4.6、soxr 1.1.0、soundfile 0.14.0）。程式是 `9bb170e`，`LIANTAI_NO_BACKGROUND=1`。在同一個行程裡 `import app` 之後依序載入，每一列是比上一列多出的量。各跑 2 次，差距在 2 MB 內。

| 步驟 | 時間 | working set | private（沒設 `OPENBLAS_NUM_THREADS`） | private（設成 4） | 模組數 |
|---|---|---|---|---|---|
| `import app` | 0.30 秒 | +30 MB | +765 MB | +122 MB | 438 |
| soundfile 讀 `sing.flac`＋soxr 重新取樣 | 0.03 秒 | +3 MB | +3 MB | +1 MB | 446 |
| `import scipy.signal`＋`lfilter` | 0.60 秒 | +62 MB | +793 MB | +151 MB | 1082 |
| `scipy.ndimage` 的濾波（已經載入 `scipy.signal` 之後） | 0 | 0 | 0 | 0 | 1082 |
| `import librosa`＋`librosa.load` | 0.9 秒 | +86 MB | +57 MB | +56 MB | 1525 |

另外照實際的順序量：第一次 `read_audio`（44.1 kHz 立體聲）0.9～1.6 秒，之後的 `read_audio`、`integrated_loudness`、`peak_limit`、`_resample` 都不到 0.1 秒、不再增加記憶體。電腦剛開機、檔案還沒進快取時，第一次 `read_audio` 要 4.0 秒。

怎麼解讀：
- private bytes 是程式向系統要了、但不一定真的用到的記憶體，算在系統的「認可大小」裡。OpenBLAS 預設替每個邏輯核心預先配一塊緩衝區，numpy 一份、scipy 自帶一份。24 核心時兩份合計約 1.3 GB，設成 4 之後剩約 270 MB。
- 工作管理員預設的「記憶體」欄比較接近 working set。R3 幾乎不影響 working set。librosa 和 scipy 才是 working set 增加的來源：分別是 +86、+62 MB，第一次使用時也分別多花 0.9、0.6 秒。
- 換個順序，先載入 `scipy.ndimage` 再載入 `scipy.signal`（設成 4，跑 2 次）：ndimage 0.18 秒、working set +17 MB、private +112 MB（scipy 那份 OpenBLAS 在這時配）；之後 signal 0.43 秒、working set +44 MB、private +39 MB。兩個子模組的成本可以分開算（Codex 審查）。
- 筆電（核心數較少）OpenBLAS 的份量會比較小，沒有量。

## 3. 7b-1：不改輸出（一個 PR）

### 3.1 R3：伺服器限制 OpenBLAS 的執行緒數
- `desktop.py` 的 `start_server`：`env.setdefault("OPENBLAS_NUM_THREADS", "4")`。使用者自己設過的值優先。安裝版的捷徑都是 `pythonw.exe desktop.py`，伺服器都由這裡啟動。直接執行 `python app.py`（開發時）不受影響。
- 顯示卡子程式和 CPU 處理程式由伺服器開，會繼承這個設定。它們的分離、音高、辨識用的是 ONNX Runtime、PyTorch、CTranslate2 自己的執行緒池（CPU 處理程式另外設了 `OMP_NUM_THREADS`、`MKL_NUM_THREADS`），不用 OpenBLAS。只有 numpy 的矩陣運算會受限，用 CPU 效能基準確認分離、音高的時間沒有變慢。
- 風險：OpenBLAS 的執行緒數不同時，大矩陣運算的加總順序可能不同，最後幾位數可能不一樣。用數值基準確認（第 6 節）。
- `desktop.py` 是上游的檔案，多一處 fork 修改；`defmerge.py` 整個檔案三方合併，只有上游也改 `start_server` 的同一段才會衝突。

### 3.2 伺服器讀音訊不載入 librosa
- 新增 `leihu/audio_io.py`（fork 的檔案，只 import numpy、soundfile、soxr）：`load_audio(path, sr, mono)`，寫法照 librosa 0.11 用 soundfile 讀檔時的做法。
  1. `sf.SoundFile` 讀成 float32。
  2. 單聲道時各聲道取平均（`librosa.to_mono`）。
  3. 取樣率不同時，逐聲道用 `soxr.resample(..., quality="soxr_hq")`（librosa 預設的 `res_type`）。
  4. 長度補 0 或截到 `int(np.ceil(n * (float(sr) / 原取樣率)))`。要用 librosa 的浮點算法，整數運算偶爾差 1 個取樣（舊分支實測）。
  5. 檢查值都是有限的：librosa 的 `resample` 不管取樣率同不同都會先呼叫 `valid_audio`（`mono` 時 `to_mono` 也會），有 NaN、Inf 就丟 `ParameterError`。`read_audio` 一定會給 `sr`，所以現在含 NaN 的浮點 WAV 一定讀不了。照樣檢查、丟錯，而且這個錯不算「soundfile 讀不了」，不退回 audioread（Codex 審查）。
- `pipeline.read_audio`：不看副檔名，一律先用 `load_audio`。這和 `librosa.load` 原本的順序相同：它也是先用 soundfile 讀，丟 `sf.SoundFileRuntimeError` 才退回 audioread。已安裝的 soundfile 0.14.0（libsndfile 1.2.2）讀得了 wav、flac、ogg、mp3，所以匯入 mp3 也不會載入 librosa（Agy 審查）。
  - soundfile 讀不了（`sf.SoundFileRuntimeError`）時：`fallback=False`（自己的分軌，第 6a 批）照樣報錯；`fallback=True` 才呼叫 `ffmpeg_path()`、退回 `librosa.load`，和現在一樣用 audioread 讀。只有 m4a、aac 這類 libsndfile 不支援的格式會走到。
  - 回傳的形狀、型別（float32，立體聲取前兩軌，單聲道複製成兩軌）不變。
- `read_audio` 是上游的定義，多一處 fork 修改。上游改 `read_audio` 時由 `defmerge.py` 三方合併。
- 依賴：soxr 現在是 librosa 帶進來的，沒有寫在依賴裡。直接 import 它，就在 `pyproject.toml`、`requirements-win.txt` 寫明 `soxr==1.1.0`（和已安裝的相同，不用重裝）；`requirements.txt` 照它原本不釘版的慣例，只列 `soxr`。`requirements-win.txt` 是上游的檔案。
- 備援路徑（`pyin`、librosa 移調、聲像分離）不改。

### 3.3 測試
- `tests/test_audio_io.py`：和 `librosa.load` 比，要 `np.array_equal`。
  - wav、flac、ogg、mp3（soundfile 寫得出 mp3）；單聲道、立體聲、3 聲道。
  - 原取樣率 22.05k、44.1k、48k，讀成 16k、44.1k。
  - `mono` 兩種；`fallback` 兩種。
  - `.venv` 也裝了 librosa 0.11.0、soxr。
- `read_audio` 的行為：讀不了的檔案 `fallback=False` 照樣丟 soundfile 的錯；`fallback=True` 改用 librosa（用替換確認有走到）。含 NaN、Inf 的浮點 WAV（取樣率相同、不同，`mono` 兩種）要報錯，而且不走 audioread；`step_import` 因此回 UserError、不會刪掉原始檔。
- 防止退步：子行程 `import app`，讀 flac、wav、mp3，做 `integrated_loudness`、`share.peak_limit`、`share._resample`、`shift_audio`，結束時 `sys.modules` 裡不能有 librosa、numba、llvmlite。先把 `read_audio` 改回原本的寫法，確認這個測試會失敗。
- R3：`start_server` 的環境變數有 `OPENBLAS_NUM_THREADS=4`；殼層已經設了別的值時保留。

### 3.4 範圍外
- 伺服器其他會變大的地方（日文讀音的 sudachipy 字典、匯出影片的 Pillow）只有特定功能會用到，這次不量。
- 顯示卡子程式、CPU 處理程式裡的記憶體：7b 不動。

## 4. 7b-2：伺服器不載入 scipy（不做，2026-12-07 決定）

做法照舊分支 `c84046a`、`73590fd`：
- `_block_power` 的 K 加權：先算出前 1 秒的脈衝響應，再用 numpy FFT 分段重疊相加。和 `lfilter` 的相對誤差約 1e-13，響度相同。
- `share.peak_limit`：移動最小值用 van Herk／Gil-Werman，逐值相同；移動平均用累加和，只到 `allclose`（rtol 1e-6）；再加 38 的分段計算。
- `share._resample`：改用 soxr。48 kHz 歌聲轉 44.1 kHz 時 SNR 53～67 dB，響度相同，但取樣值不同。

| | 內容 |
|---|---|
| 省下的 | 伺服器 working set −62 MB；第一次算響度少 0.6 秒；private −151 MB（已設 R3 時） |
| 代價 | 匯出的取樣值會變：錄音取樣率和歌曲不同時（瀏覽器常錄成 48 kHz）一定會變，平均值濾波也只到 `allclose`。要先錄相似度基準（3.8，上游 v2.3.5 平常條件跑 3 次，約 1.5 小時），再判斷差距可不可以接受 |
| 同步成本 | `share.py`、`pipeline.py` 多約 120 行 fork 的程式，取代上游的寫法 |

可以分兩半看（第 2 節）：只換 `_block_power`、`_resample`（不載入 `scipy.signal`）省 working set 約 44 MB、0.4 秒，匯出的取樣值會變；只換 `peak_limit`（不載入 `scipy.ndimage`）在 signal 也不載入時才省得到那 17 MB、private 112 MB。不管哪一半，都會改變輸出、都要相似度基準。建議 7b-1 做完、看過效能基準後再決定。到時候伺服器處理完歌曲的閒置 working set 如果還明顯比剛啟動時高，再做。

**決定（2026-12-07）：不做。** 7b-1 的效能基準（第 6 節）出來之後再看：
- 7b-1 已經拿到大部分的效益：處理完閒置的主程式 private 比沒設 `OPENBLAS_NUM_THREADS` 少約 1.33 GB，working set 降到 209～250 MB。
- 7b-2 最多再省 working set 約 62 MB、第一次算響度 0.6 秒（只發生一次）、private 約 151 MB。
- 代價不變：匯出的取樣值會變，要先錄相似度基準才能判斷；數值基準和上游逐檔相同的保證也沒了。另外 `share.py`、`pipeline.py` 要多約 120 行取代上游寫法的 fork 程式，每次同步都要合併。
- 記憶體真的不夠的電腦，現在有設定頁的「省記憶體模式」可以開。
- 之後有其他會改變輸出的調整、本來就要錄相似度基準時，再一起重新評估。38 的濾波分段跟著這項，也不做。

## 5. S31：建議不做

- 搬走的是 import 時的兩個副作用：`SetErrorMode`（DLL 載入失敗時不跳出要按「確定」的視窗），還有 `ffmpeg_path()`（把 imageio 的 ffmpeg 複製到 `bin/`、加進 `PATH`）。兩者都很快，`import app` 總共 0.30 秒，搬走省不到可以量到的時間。
- 舊分支搬它是為了讓測試 import 時不碰安裝資料夾。現在的測試沒有因為它出問題（`bin/` 在 `.gitignore` 裡）。
- 搬走之後，每個 import `pipeline` 的程式都要記得先呼叫 `init_runtime()`：顯示卡子程式、CPU 處理程式、`installer.py` 的備援下載、數值和效能基準的沙盒。漏掉一個，那個行程就沒有 ffmpeg，或 DLL 錯誤會跳出視窗卡住背景處理。行為風險比好處大。
- 之後真的有測試因為 import 的副作用出問題，再做。

## 6. 順序與要錄的基準

**開工前（基準都錄 `9bb170e` 的程式）：**
1. 先在 `claude/batch7b` 補測試工具：殼層設了 `OPENBLAS_NUM_THREADS` 時，沙盒用 `cond()` 記進報告的「執行條件」。不放進 `environment()`：數值基準的 `--against` 會比較整份 `environment`，舊的基準（例如 `f7a57d4`）沒有這個欄位，多一個欄位就會被判成「套件不同」，38／38 相同也算異常（Codex 第 2 輪）。基準用的是目前資料夾的工具、跑的是參照的程式，所以先補好再錄。這個修改和 7b-1 同一個 PR。
2. CPU 效能基準跑 2 次，條件分別是沒設 `OPENBLAS_NUM_THREADS`、設成 4，用來分開看 R3 的效果。
   - 效能基準在同一個行程裡 `import app`，不經過 `desktop.py`，所以 R3 要在殼層設環境變數；子程式會繼承。
   - 兩次要用不同的標籤：輸出資料夾和摘要是依「版本＋標籤＋計畫」命名的，標籤相同時第二次會刪掉、蓋掉第一次（Codex 審查）。
   - 指令：`<內嵌 python> tests/perf/baseline.py 9bb170e --label=desktop-9900x3d-cpu-blas-default --plan=tests/private/plans/refactor.json`，設成 4 的那次用 `--label=desktop-9900x3d-cpu-blas4`。
   - 每次約 30～45 分鐘，錄的時候電腦不要做別的事。
3. 相似度基準：7b-1 不改輸出，不用錄。決定做 7b-2 時再錄。

**開工前的結果（2026-11-29）：**
- CPU 效能基準兩次都完成，各 3 次，報告沒有異常。摘要在 `tests/perf/baselines/9bb170e-desktop-9900x3d-cpu-{blas-default,blas4}-refactor.json`。中位數，左邊沒設、右邊設成 4：

  | 項目 | 沒設 | 設成 4 |
  |---|---|---|
  | 主程式閒置 private（開始前） | 780 MB | 137 MB |
  | 主程式閒置 private（處理完） | 1744 MB | 464 MB |
  | 分離時主程式＋子程式合計 private | 8521 MB | 5899 MB |
  | 主程式 working set | 大致相同 | 大致相同 |
  | 分離 | 差不多 | 差不多 |
  | real01 歌詞 | 54.3 秒 | 70.5 秒 |
  | real02 歌詞 | 29.4 秒 | 39.0 秒 |
  | real01 錄音評分 | 13.4 秒 | 16.6 秒 |
  | real02 錄音評分 | 18.1 秒 | 22.5 秒 |

  - 歌詞看起來變慢的是子程式裡的 whisper（real01 三次 69.2、53.4、52.3 秒變成 68.3、69.4、69.7 秒；real02 28.4～29.1 秒變成 38.2～39.0 秒）。錄音評分看起來變慢的是第二次音高分析（錄音那一軌）。
  - 合成歌的歌詞、評分反而變快，但合成歌沒有真的歌詞，辨識時間不具代表性。
- 一度因此決定 R3 不做。之後確認變慢和 R3 無關：
  - whisper 的特徵擷取（numpy）：單獨量，不管設不設都是 0.08～0.09 秒。
  - 辨識結果沒變（例如沒有多做溫度取樣重試）：在 `9bb170e` 殼層設成 4 錄 CPU 數值基準，和 `f7a57d4` 比 38／38 相同，歌詞逐位元組相同。
  - 7b-1 的讀音訊（`ee35f84`）**沒設** `OPENBLAS_NUM_THREADS` 錄效能基準，歌詞、評分和設成 4 那次一樣慢：real01 歌詞 71.9 秒、real02 39.0 秒，real01 評分 16.9 秒、real02 22.5 秒。7b-1 只改伺服器讀檔，不會讓 whisper 慢十幾秒。
  - 交錯量 whisper（real01 人聲軌、和子程式相同的設定、每次開新行程，沒設和設成 4 交錯各 4 次，`D:\tmp\7b\probe\whisper_ab.py`）：沒設 59.5～63.8 秒，設成 4 是 47.2、60.1、62.1、94.0 秒，中位數都約 61 秒，8 次辨識出的字都是 366 個。CTranslate2 固定用 4 個執行緒（CPU 時間除以耗時一直約 3.95），和 OpenBLAS 無關。47 秒那次 CPU 時間少了約 23%、同時用的核心數不變，是每個核心跑得比較快；94 秒那次同時用的核心數降到 2.89，像是有別的程式在搶 CPU。
  - 所以 whisper 的時間在這台電腦上有兩種狀態（real01 約 53 或 69 秒，real02 約 29 或 39 秒），開工前沒設的那次剛好多半落在快的那邊。原因推測是 9900X3D 兩組核心的速度不同、執行緒排到哪一組，沒有查證。錄音評分的音高分析用 torchcrepe（PyTorch 自己的執行緒池），也不經過 OpenBLAS，變化和這個一致。
- 結論：R3 做（第 1 節、3.1）。省下的是認可大小：主程式閒置少約 640 MB～1.3 GB，分離時主程式＋子程式合計少約 2.6 GB；working set 幾乎不變。歌詞、評分的時間在兩種狀態之間跳，差約 30%，不能拿來判斷有沒有變慢；驗收改看分離和第一次音高分析（三次之間很穩定）。

**實作（`claude/batch7b-1`）：**
1. 3.3 的測試先寫，確認失敗。
2. 3.2、3.1。
3. `uv run pytest`、ruff（不能比 311 多）。

**7b-1 的讀音訊先錄的結果（`ee35f84`，2026-11-29，沒設 `OPENBLAS_NUM_THREADS`）：**
- CPU 數值基準和 `f7a57d4` 38／38 相同，沒有異常。
- CPU 效能基準（各 3 次、沒有異常），和開工前沒設的那次比，中位數依序是合成歌、real01、real02：處理完閒置的主程式 working set 294／314／345 MB 變 211／233／263 MB，private 1720／1744／1773 MB 變 1668／1690／1720 MB；`import` 階段 2.87／3.07／3.46 秒變 1.68／2.37／2.86 秒；分離 90／112／138 秒變 88／110／139 秒，音高 7.7／9.0／11.8 秒變 7.5／9.2／12.1 秒。和第 2 節預估的 working set −86 MB、private −57 MB、第一次讀音訊少 0.9 秒相符。
- 這兩次錄的是 rebase 到審查修正（`c11c559`）之前的 commit；PR 要以 rebase 之後、加上 R3 的 commit 重錄的為準（下面的驗證）。

**驗證（在 7b-1 最後的 commit）：**
效能、數值基準都在同一個行程裡 `import app`，不經過 `desktop.py`，所以殼層要先設 `$env:OPENBLAS_NUM_THREADS = "4"`，模擬 R3 之後的實際狀態；報告的「執行條件」要看得到它。
1. CPU 數值基準：`baseline.py <7b-1> --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json --against=f7a57d4`。
   - `f7a57d4` 是 7a 錄過的那次；之後到 `c11c559` 是審查修正和文件、工具，正常處理的輸出應該不變。
   - 要 38／38 相同。不同時，在 `c11c559` 也錄一次（同樣設 4），分開看是審查修正還是 7b-1 造成的。
2. CPU 效能基準：在 7b-1 的 commit 跑一次（`--label=desktop-9900x3d-cpu-blas4`），和開工前那兩次比。
   - 預期：和開工前沒設的那次比，主程式閒置 private 少約 640 MB～1.3 GB、處理完的閒置 working set 少約 80 MB；和開工前設成 4 的那次比，working set 一樣少約 80 MB。
   - 分離、第一次音高分析的時間不能變慢。歌詞、評分的時間在前面說的兩種狀態之間，不算變慢。
3. 契約快照：`check_snapshot.py` 兩次都相同。只改讀檔，API 沒變。

驗證 1～3 的結果（`4a5d517`，2026-11-29，殼層設 4，報告的執行條件有記到）：
- CPU 數值基準：和 `f7a57d4` 38／38 相同，沒有異常。
- CPU 效能基準：各 3 次、沒有異常。中位數依序是合成歌、real01、real02：

  | 項目 | 開工前沒設 | 開工前設成 4 | 7b-1 |
  |---|---|---|---|
  | 主程式閒置 private（開始前） | 780 MB | 137 MB | 137 MB |
  | 主程式閒置 private（處理完） | 1720／1744／1773 MB | 443／464／488 MB | 386／411／421 MB |
  | 主程式閒置 working set（處理完） | 294／314／345 MB | 289／314／341 MB | 209／229／250 MB |
  | 分離時主程式＋子程式合計 private | 8396／8521／8603 MB | 5830／5899／6035 MB | 5765／5841／6018 MB |
  | 分離 | 90.1／111.6／137.6 秒 | 82.9／104.5／138.9 秒 | 90.3／107.9／143.7 秒 |
  | 第一次音高分析 | 7.7／9.0／11.8 秒 | 7.2／9.2／12.0 秒 | 7.9／9.3／12.1 秒 |
  | 歌詞（參考） | 15.9／54.3／29.4 秒 | 11.1／70.5／39.0 秒 | 15.2／64.1／37.8 秒 |
  | 錄音評分（參考） | 13.7／13.4／18.1 秒 | 10.9／16.6／22.5 秒 | 12.2／15.9／19.5 秒 |

  - 分離：real02 的 143.7 秒落在開工前沒設那次的範圍（131.8～150.2 秒）裡；子程式的分離時間三次都和開工前相同（real02 第一段 76.5～83.8 秒，開工前 76.6～93.0 秒）。
  - 第一次音高分析多 2～4%。`ee35f84`（沒設）也是 7.5／9.2／12.1 秒，和這次相同，是同一天的機器狀態，不是 R3 或讀音訊造成的。
  - 記憶體符合預期：處理完閒置的 private 比沒設少約 1.33 GB，working set 少約 85～95 MB；比開工前設成 4 再少約 60 MB private、80～90 MB working set（讀音訊不載入 librosa）。
4. 筆電（發版前，和發版前的筆電實測一起做）：R3 會傳到顯示卡子程式，開發機的 CPU 基準又只走標準模型，顯示卡上的高品質模型路徑沒有涵蓋（Codex 審查）。
   - 殼層設 `$env:OPENBLAS_NUM_THREADS = "4"`，錄筆電顯示卡數值基準：`baseline.py <7b-1> --label=laptop-3060-gpu --plan=tests/private/plans/refactor.json --against=7a97899`。
   - `7a97899` 是 2.3.5.1 發版前在筆電錄的那次，和 `cbfd6a1` 38／38 相同。這次也要 38／38 相同。
   - 數值基準固定用標準模型、單執行緒，測不到高品質模型，耗時也不是效能基準（Codex 第 2 輪）。所以另外錄筆電效能基準（預設 `--quality=auto`，顯示卡 6 GB 會用高品質模型）：
     1. 先清掉環境變數（上面設過 4，不清的話兩次都是 4，量不到 R3，Codex 第 3 輪）：`Remove-Item Env:OPENBLAS_NUM_THREADS -ErrorAction SilentlyContinue`，再錄 `tests/perf/baseline.py 7a97899 --label=laptop-3060-gpu-blas-default --plan=tests/private/plans/refactor.json`。
     2. `$env:OPENBLAS_NUM_THREADS = "4"`，在 7b-1 的 commit 錄 `--label=laptop-3060-gpu-blas4`。
     3. 以兩首真實歌曲驗收：每次都要成功，報告的「實際使用的裝置與模型」要是 `cuda` 和高品質模型，分離、第一次音高分析的時間不能明顯變慢（歌詞、評分在筆電上可能也有兩種狀態，只當參考）。合成歌在顯示卡上本來就會在匯出失敗（高品質模型濾掉合成人聲，`refactor-port-plan.md` 3.10），兩次都失敗、原因相同時不算 7b 造成的；結束代碼因此是 1 也一樣。

驗證 4 的結果（筆電 RTX 3060 6 GB，2026-11-29，程式 `9c1a824`）：
- 顯示卡數值基準（`4a5d517`，設 4）：和 `7a97899` 38／38 相同，沒有異常；分離、音高、辨識都是 `cuda`（whisper 前的人聲偵測 silero_vad 本來就用 CPU）。
- 效能基準：兩次的 real01、real02 每次都成功，都是 `cuda`、高品質模型（`bs_roformer`）。合成歌兩次都在匯出失敗（「沒有偵測到歌聲」），是已知的。中位數依序是 real01、real02：

  | 項目 | `7a97899` 沒設 | `4a5d517` 設成 4 |
  |---|---|---|
  | 主程式閒置 private（開始前） | 262 MB | 133 MB |
  | 主程式閒置 private（處理完） | 706／734 MB | 394／413 MB |
  | 主程式閒置 working set（處理完） | 302／329 MB | 219／242 MB |
  | 分離時主程式＋子程式合計 private | 6716／6808 MB | 6057／6490 MB |
  | `import` 階段 | 6.4／7.5 秒 | 4.1／5.2 秒 |
  | 子程式第一段分離（高品質模型，3 次） | 171.0、164.4、164.9／227.2、227.9、229.3 秒 | 184.8、176.2、174.8／240.6、241.4、242.5 秒 |
  | 子程式第二段分離（伴唱） | 23.4／31.9 秒 | 23.8／32.3 秒 |
  | 第一次音高分析 | 36.0／48.8 秒 | 36.2～36.5／49.2 秒 |

  - 高品質模型的分離慢了約 6%，但兩次是先後跑的（設成 4 的在後）。沒設那次合成歌的分離就一次比一次慢（84.9、110.6、139.2 秒），設成 4 那次是 140.3～153.5 秒，像是筆電越跑越熱。
- 交錯量分離確認（real02、高品質模型、和子程式相同的設定，每次開新行程，沒設和設成 4 交錯各 3 次，`sep_ab.py`）：依序 127.5（沒設）、197.0（4）、230.7（4）、238.6（沒設）、244.3（沒設）、249.8 秒（4），顯示卡溫度從 54 °C 升到 80 °C。時間跟著跑的先後、溫度一路變長，和設定無關：第 2 輪設成 4 在前、反而比後面沒設的快。CPU 時間也一起變長（134 → 208 秒），是筆電變熱降頻。所以效能基準的 6% 是先後順序造成的，不是 R3。
- 結論：R3 在筆電顯示卡上也沒有讓分離、音高、歌詞變慢，記憶體省下的量和開發機一致。

## 7. 要你決定的

1. R3 的值用 4（舊分支的值），還是依核心數算（例如 `min(4, os.cpu_count())`）。建議 4：核心數少於 4 時 OpenBLAS 本來就不會開更多執行緒。**已決定（2026-11-29）：用 4。**一度決定不做，重新量過之後改回要做（第 6 節開工前的結果）。
2. 7b-2（scipy）先不做，等 7b-1 的效能基準出來再決定。**已決定（2026-12-07）：不做**，理由見第 4 節最後。
3. S31 不做。
4. soxr 寫進 `requirements-win.txt`（上游的檔案），還是只寫在 `pyproject.toml`、`requirements.txt`。建議三個都寫：已安裝的環境本來就有，寫明之後 librosa 哪天不再依賴 soxr 也不會壞。

Agy 審查（2026-11-28）：4 項都同意建議。另外指出原本的計畫只讓 `.wav`、`.flac`、`.ogg` 走 soundfile，匯入 mp3 就會把 librosa 載回伺服器，已改成不看副檔名、一律先用 soundfile（3.2）。已確認測試環境的 soundfile 寫得出 mp3，`librosa.load` 讀 mp3 時走的是 soundfile、沒有退回 audioread。

Codex CLI 審查（2026-11-29，`codex exec -s read-only`）提出 3 項 P2、1 項 P3，都已改進計畫：新的讀檔漏了 librosa 的 NaN／Inf 檢查（3.2、3.3）；兩次效能基準標籤相同會互相覆蓋（第 6 節）；R3 會傳到顯示卡子程式，筆電不能免跑（第 6 節驗證 4）；scipy 的 signal、ndimage 成本可以分開算，「三處一起換才有收益」不對（第 2、4 節，補量了先載入 ndimage 的順序）。它另外用 192 組正常音訊對照 librosa 原本的函式，照計畫的寫法都逐值相同。

Codex CLI 第 2 輪（2026-11-29）：確認 NaN／Inf 檢查、效能基準標籤兩項改得完整。另提 2 項 P2、1 項 P3，都已改進計畫：`OPENBLAS_NUM_THREADS` 放進 `environment()` 會讓 `--against` 比對必定報異常，改記在執行條件（第 6 節開工前 1）；筆電的數值基準測不到高品質模型，補筆電效能基準（驗證 4）；第 1 節總表還寫著「三處都換掉才省得到」，已同步。它另外用 198 組音訊（含 NaN／Inf）對照 librosa，照計畫的寫法逐值相同、例外檢查也相同。

Codex CLI 第 3 輪（2026-11-29）：確認第 2 輪 3 項改得正確（`cond()` 不參與任何比對，效能基準也沒有跨版本自動比對；筆電效能指令在 `7a97899` 跑得起來）。另提 1 項 P2、1 項 P3，都已改進計畫：筆電錄 `blas-default` 前要先清掉環境變數；筆電效能以兩首真實歌曲驗收，合成歌在顯示卡上匯出失敗是已知的（驗證 4）。
