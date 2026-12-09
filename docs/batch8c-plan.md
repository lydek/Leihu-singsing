# 第 8 批 8c：AMD 顯示卡實驗，第二步實作計畫（PyTorch ROCm＋CTranslate2 ROCm）（2026-12-08，已實作：`b87a218`、`173be3f`；驗收結果見第 7.1 節）

`batch8b-plan.md` 量完 P0～P3：AMD 顯示卡用 PyTorch ROCm 可以跑高品質分軌、`full` 旋律模型；CTranslate2 ROCm 可以讓歌詞辨識在顯示卡上跑。這份是把它做成實驗功能的計畫。量測數字、路線比較都在 8b，這裡只寫怎麼做、怎麼驗收。

## 1. 結論

- **開關在安裝時決定**：用 `install.ps1 -Repair -Gpu rocm` 安裝 ROCm 版 PyTorch 和 CTranslate2，記在 `installed.json`，之後的更新、修復沿用；用 `-Gpu cpu` 換回來。預設的安裝流程不變（第 8 節決定 1）。
- **程式不另外設開關**：裝了 ROCm 版 torch，`cuda_ok()` 自然變成 True，高品質分軌、`full` 旋律、混合精度都直接打開，不用改（8b 第 5.3 節）。karaoke 照樣開 autocast（8b 第 7 節決定 4）。
- **要改的地方**（8b 第 5.5 節）：
  - OpenMP 衝突：ROCm 環境裡，CPU 的歌詞辨識改在不載 torch 的子程式做，用一般的 CTranslate2 4.8.2。
  - 顯示卡子程式用另外資料夾裡的 ROCm 版 CTranslate2 4.9.2，`CT2_CUDA_ALLOCATOR` 不設 `cuda_malloc_async`。
  - 標準 `.onnx` 的 DirectML 開關要認 `None`。
  - ROCm 不開兩首同時分離。
  - 安裝程式：釘住 sha256 的下載、換回 CPU 時清乾淨。
- **NVIDIA、CPU 使用者的行為不變**：所有改動都以「裝的是 ROCm 版 torch」為條件（`leihu/rocm.py` 的 `active()`），開關關著的 CPU 數值基準要和開工前逐檔相同。

## 2. 怎麼判斷是 ROCm 環境

`leihu/rocm.py`（新）的 `active()`：用 `importlib.metadata.version("torch")` 看版本字串有沒有 `+rocm`，結果存起來。不 import torch，主程式、安裝程式、子程式都能用（主程式本來就不載 torch，`pipeline._torch_version()` 也是這樣讀）。

## 3. 執行時的改動

### 3.1 顯示卡子程式

- `gpu_worker.serve` 一開始呼叫 `rocm.worker_setup()`，放在現有的 `os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")` 之前。`worker_setup()` 可以重複呼叫，第二次什麼都不改（數值基準的沙盒會在 `serve` 之前先呼叫一次，第 5 節）。`active()` 時：
  - 先設 `CT2_CUDA_ALLOCATOR=cub_caching`（CTranslate2 的預設），後面那行 `setdefault` 就不會改成 `cuda_malloc_async`。ROCm 版遇到 `cuda_malloc_async` 會丟 `RuntimeError: The asynchronous CUDA allocator requires CUDA >= 11.2`（8b 第 5.4 節）。
  - 不是 CPU 處理程式時，ROCm 版 CTranslate2 的資料夾（`rocm.CT2_DIR`，第 4.3 節）存在就放到 `sys.path` 最前面。CPU 處理程式（`LEIHU_CPU_WORKER`）不放，用 `site-packages` 的 4.8.2。
  - `LEIHU_NO_TORCH=1` 時擋掉 torch（第 3.2 節）。
- `CT2_DIR` 是 `Path(sys.prefix) / "rocm-ct2"`，放在內嵌 Python 的資料夾裡，不放在 `ROOT`：數值、效能基準的沙盒只把程式碼複製到暫存的 `app/` 當 `ROOT`（`tests/numeric/sandbox.py` 第 314 行），`ROOT / "rocm-ct2"` 在沙盒裡不存在，歌詞辨識會全部改派到 CPU。放在 `sys.prefix` 底下，和 `Lib/site-packages` 裡的 ROCm 版 torch 跟著同一個 Python；`setup/install.ps1` 重建 `python` 資料夾時（第 84 行）兩者一起消失，安裝程式會一起重裝。
- 載入順序不用改：`_whisper_model` 本來就先 `import torch` 再載 `faster_whisper`，ROCm 版 CTranslate2 靠 torch 的 `rocm_sdk` 把 HIP 的 DLL 放進搜尋路徑。
- `_sep_diag` 的版本行加上 `torch.version.hip`（有的話）。

### 3.2 歌詞辨識：CPU 改在不載 torch 的子程式

規則：**ROCm 環境裡，載過 torch 的行程不在 CPU 上跑 CTranslate2**。載過 torch 之後 CTranslate2 一用 CPU 運算，整個行程就被 `OMP: Error #15` 中止（8b 第 5.4 節）。

- 新的處理程式：`gpu_worker.Pool` 加 `notorch` 參數，`WHISPER_CPU_POOL = Pool(cpu=True, notorch=True)`。開子程式時多設 `LEIHU_NO_TORCH=1`。
  - `worker_setup()` 看到它就設 `sys.modules["torch"] = None`（`serve` 一開始，在 import `pipeline` 之前；`gpu_worker` 模組本身不 import torch），`serve` 跳過 CPU 處理程式的 `torch.set_num_threads`。這樣意外的 `import torch` 會變成 `ImportError`，不會等到運算時才中止整個行程。
  - 已確認在 `py-rocm` 裡擋掉 torch 時，`pipeline`、`gpu_worker`、`faster_whisper` 都能 import；`_whisper_model` 的 `import torch` 包在 `try` 裡，會略過。
  - `CUDA_VISIBLE_DEVICES=-1` 照 CPU 處理程式設，所以 `device="auto"` 一定選 CPU；用 `site-packages` 的 4.8.2，結果和現在的 CPU 相同（8b 第 5.4 節：字相同、時間最多差 0.02 秒）。
- 只有 `active()` 時才用到這個處理程式，其他情況不會開。
- `rocm.guard_cpu_whisper()`：`active()` 而且 `sys.modules.get("torch") is not None` 時丟（不能用 `"torch" in sys.modules`：`WHISPER_CPU_POOL` 擋 torch 的方式是設成 `None`，鍵還在，會把該跑的 CPU 辨識也擋掉；下面 `if not lean:` 之前的 `get_cuda_device_count() == 0` 判斷同樣用這個寫法） `CpuWhisperNeeded`（直接繼承 `Exception`，不繼承 `RuntimeError`，避免被 `except RuntimeError` 的退回吃掉），否則什麼都不做。在每個「要在這個行程裡建 CPU 的 `WhisperModel`」的地方先呼叫：
  - `pipeline._whisper_model`：`device="cpu", compute_type="int8"` 那個 `try` 之前（第 1366 行）。省記憶體模式、顯示卡試算失敗、載入失敗三條路都會走到這裡。
  - `gpu_worker.t_whisper`：辨識時 `RuntimeError` 改用 CPU 重跑、建 `WhisperModel(..., device="cpu")` 之前（第 300 行附近）。在 `except` 區塊裡丟出的例外會直接往外傳。
  - 顯示卡子程式沒載到 ROCm 版 CTranslate2 時（資料夾不見），`get_cuda_device_count()` 是 0，`device="auto"` 選 CPU，`_whisper_model` 第一個 `WhisperModel` 就在 CPU 上建、直接回傳，之後辨識時才中止。所以 `if not lean:` 之前也要判斷：`active()`、載過 torch、`ctranslate2.get_cuda_device_count() == 0` 時丟 `NoGpuCt2`（`rocm.guard_gpu_ct2()`，`CpuWhisperNeeded` 的子類別）。這個判斷要放在第 1348 行的 `try` 外面，不然會被那裡的 `except Exception` 吃掉，印一次 traceback 才走到上一項。
- 主程式的改派（只在 `name == "whisper"` 而且 `active()` 時）：
  - `_cpu_call` 和 `_cpu_fallback` 不直接用 `CPU_POOL`，改用同一個選擇：`whisper` 而且 `active()` 時是 `WHISPER_CPU_POOL`，其他是 `CPU_POOL`（它啟動時會 `import torch`）。這樣三條路都涵蓋：`cpu=True`、顯示卡處理程式開不起來的那 10 分鐘（`_BROKEN`），以及第一次開不起來、`call` 在第 909 行直接呼叫 `_cpu_fallback` 的那次。開不起來時的 `_unavailable()` 錯誤照舊。
  - 顯示卡處理程式回 `RemoteError`、種類是 `CpuWhisperNeeded`：記一行 log，交給 `_cpu_call`（也就是 `WHISPER_CPU_POOL`）重跑，多帶 `cpu_int8=True`。
    - 原因：原本在顯示卡上載入或試算失敗後，退回的是 CPU `int8`（`pipeline.py:1367`）；`WHISPER_CPU_POOL` 照一般流程走 `device="auto", compute_type="default"`，在 CPU 上峰值記憶體比 `int8` 多約 1.6 GB（`pipeline.py:1344` 的註解）。`t_whisper` 加 `cpu_int8: bool = False` 參數傳給 `_whisper_model`，為真時直接走第 1366 行的 CPU `int8`。
    - `cpu=True`、`_BROKEN`、第一次開不起來不帶 `cpu_int8`：和現在 `CPU_POOL` 的一般流程相同。
    - 接受的差異：辨識途中失敗時（第 300 行那條），原本在同一個行程用 CPU 重跑，沿用已判斷的語言，`vad_parameters`、`beam_size` 用 faster-whisper 的預設值；改派後整個 `t_whisper` 重跑，語言重新判斷（同一段音訊），參數用正常路徑的（`min_silence_duration_ms=500`、`beam_size=5`）。這條路只在 ROCm 版 CTranslate2 辨識到一半失敗時才會走到，歌詞可能和原本的退回略有不同。
  - 種類是 `NoGpuCt2`（上一節，顯示卡子程式的 CTranslate2 看不到顯示卡）：同樣交給 `_cpu_call`，但**不帶** `cpu_int8`，照一般 CPU 流程（`device="auto"`、預設精度）。這時顯示卡從頭就沒用到，不是「顯示卡失敗後的退回」，和沒有 ROCm 的電腦選到 CPU 時相同（`173be3f`：第一版帶了 `cpu_int8`，`--device=cpu` 的基準變成 `int8_float32`）。
  - 子程式的 `serve` 遇到 `CpuWhisperNeeded`（含 `NoGpuCt2`）不印 traceback：這是預期中的改派，主程式會記一行 log；印 traceback 的話數值基準會把它當成異常。
  - 其他錯誤照舊：`raise_oom` 的 OOM 往外丟給佇列，`GpuStalled` 照現在的處理。
- 列出處理程式的地方都加上 `WHISPER_CPU_POOL`：
  - `leihu/web/storage.py` 的兩處 `G.POOL.shutdown(); G.CPU_POOL.shutdown()`：搬模型位置後要重開。
  - `tests/numeric/sandbox.py` 的 `cleanup()`（第 489 行）：沒關掉的話，Windows 上活著的子程式會鎖住沙盒暫存資料夾，刪不掉。用 `getattr(G, "WHISPER_CPU_POOL", None)`，上游版本沒有這個名稱。
  - `tests/perf/run_perf.py` 第 123 行「閒置後子程式都結束了」的檢查：沒加的話，它沒結束也不會報，`idle_after` 的記憶體會包含它。同樣用 `getattr`。

### 3.3 其他

- `leihu/directml.py` 的 `providers(current)`：`active()` 時 `current` 是 `None` 也當成 CPU，換成 DirectML。ROCm 下 audio-separator 的 `configure_cuda` 找不到 `CUDAExecutionProvider`，傳進來的是 `None`（8b 第 5.3 節）。`LEIHU_DIRECTML=1` 才會用，和第 8 批相同。
- `leihu/core/jobs.py` 的 `parallel_ok()`：`active()` 時回傳 False。兩首同時分離在 ROCm 上沒有變快（8b 第 5.3 節）。這也會讓 `gpu_worker._gate` 照 10 GB 以下的卡處理：分離和上一首的旋律分析不同時用顯示卡。
- `t_probe` 多記一份所有顯示卡的清單（名稱、記憶體），寫進 log。device 0 不是記憶體最大的那張時，log 提示可以設 `HIP_VISIBLE_DEVICES`（第 8 節決定 4）。`t_probe`、`cuda_ok()`、旋律分析的 `cuda:0` 都不改。
- 不改：
  - 顯示卡忙碌判斷（`_sample_gpu_load` 靠 `nvidia-smi`，AMD 上會記一行讀不到）。
  - 每次分軌的 `onnxruntime-directml is not built with CUDA 12.x support` 警告：audio-separator 的 `configure_cuda` 呼叫 `ort.preload_dlls()` 印的，不影響結果。
  - OOM 判斷字串「out of memory」：torch 在 ROCm 上的訊息預期是「HIP out of memory」，沒有實測過（第 7 節）。

### 3.4 數值基準的沙盒

`tests/numeric/sandbox.py` 用 `--deterministic` 時，在每個子程式的 `-c` 前面加一段 `nodither`（第 353～364 行），比 `gpu_worker.serve()` 早執行：`import torchcrepe.convert`（會連帶 `import torch`）、`import ctranslate2` 設亂數種子。ROCm 環境裡這會壞兩處：

- `WHISPER_CPU_POOL` 的子程式在 `LEIHU_NO_TORCH` 生效前就載了 torch，`--device=cpu` 的驗收一樣會撞 `OMP: Error #15`。
- 顯示卡子程式在 `worker_setup()` 把 `CT2_DIR` 放進 `sys.path` 之前，就從 `site-packages` 載了 4.8.2，之後再放已經太晚，歌詞辨識不會用顯示卡。

改法：`nodither` 改成 `import child_det; `，新的 `tests/numeric/child_det.py`（和 `child_hook.py` 同資料夾，已在子程式的 `sys.path` 裡）依序做：

1. `leihu.rocm` 存在就呼叫 `worker_setup()`（上游、舊版本沒有就略過）：設好 allocator、`sys.path`，`LEIHU_NO_TORCH` 時擋掉 torch。
2. `LEIHU_NO_TORCH` 不是 `1` 才 `import torchcrepe.convert` 關抖動。這也讓 torch 比 ROCm 版 ctranslate2 先載入（它靠 torch 的 `rocm_sdk` 找 HIP 的 DLL）。
3. 最後 `import ctranslate2`、`set_random_seed(0)`。

主程式那段（第 355～363 行）不改：主程式不跑 CTranslate2 的運算，用哪一版都不影響結果。

## 4. 安裝程式

### 4.1 選擇 ROCm

- `detect_gpu()`：
  - `--gpu=rocm` 時檢查顯示卡（第 4.2 節），通過就回傳 `"rocm"`。
  - 沒有 `--gpu=` 時：選擇檔說上次選了 `rocm`，就照樣走 `rocm`（一樣檢查顯示卡）。不然維持現在的偵測。
  - 顯示卡檢查不通過時，說明原因，回傳 `"cpu"`。
- 選擇另外記在 `rocm.CHOICE_FILE`（`Path(sys.prefix) / "leihu-gpu.json"`，內容 `{"gpu": "rocm"}`），不靠 `installed.json` 或已安裝的 torch：
  - `installed.json` 不行：`main` 在第 707 行先刪掉它（安裝中的標記），第 712 行才呼叫 `detect_gpu()`；第 700 行的 `prev` 只有檔案存在、JSON 正確時才有值。
  - 已安裝的 torch 也不行：ROCm 安裝流程會先移除 torch（第 4.3 節步驟 2），這時中斷，下次既沒有 `installed.json` 也沒有 `+rocm` 的 torch，不帶 `-Gpu` 的修復會在 AMD 電腦上改裝 CPU。
  - 寫入：`--gpu=rocm` 通過顯示卡檢查後、任何移除或安裝之前。
  - 刪除：決定裝 ROCm 以外的版本時（帶 `--gpu=` 其他值、顯示卡檢查不通過、顯示卡運算測試失敗改裝 CPU）。
  - 放在 `sys.prefix` 底下：解除安裝刪 `python` 資料夾時一起消失，不用改 `installer/leihu.nsi`（它逐一刪 `ROOT` 的檔案，屬於 `FRONT`）。`setup/install.ps1` 重建壞掉的 `python` 資料夾時也會消失，這時 ROCm 套件本來就沒了，要重新帶 `-Gpu rocm`。
- `install.ps1` 的 `-Gpu` 已經會原樣傳成 `--gpu=`，不用改。開始選單不加捷徑（第 8 節決定 1）。

### 4.2 支援的顯示卡

用 WMI（`Win32_VideoController`，同 `_wmi_nvidia`）找 AMD 顯示卡的名稱，對照 `leihu/rocm_install.py` 的清單。實驗階段只列量過的 gfx1201（Radeon RX 9070 系列）；清單外的卡說明「實驗只支援 RX 9070 系列」，改裝 CPU 版（第 8 節決定 2）。驅動版本不另外判斷，交給下面的顯示卡運算測試。

### 4.3 下載與安裝

`leihu/rocm_install.py`（新）放釘好的清單：檔名、網址、大小、sha256。`installer.py` 在 `ROOT` 執行，`sys.path[0]` 就是 `ROOT`，可以 `import leihu.rocm_install`（`leihu/__init__.py` 只有一行說明，不會帶進別的東西）。

- PyTorch（AMD 索引 `https://stable.repo.amd.com/rocm/whl-next/` 沒有 `#sha256=`，fork 自己釘；下面是 2026-12-08 從 AMD 索引以 HTTPS 下載後算的，等於第一次下載時信任）：

| 檔案 | 位元組 | sha256 |
|---|---|---|
| `torch-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl` | 117,599,396 | `999db5fc31cfcaca237d17252cfc8e14201b69c73bea9dbe225cd2c8e39176ad` |
| `torchvision-0.29.2+rocm10.2.0-py3-none-win_amd64.whl` | 860,424 | `b779886d8fc9962839e68618a62d01fedbbe54c45d975fb0059d6547349cfc93` |
| `torchaudio-2.11.1+rocm10.2.0-py3-none-win_amd64.whl` | 2,097,480 | `e12d026782b1ce67292a8001dcbbb6b6789e8e705f8dcec2e188516dfe4dc726` |
| `amd_torch_device_gfx1201-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl` | 50,744,361 | `e9e49eac5d961b85861e7cd4723a2cf5d3e852f85802dbd1d6140cbe10423faf` |
| `amd_torch_device_gfx12_0-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl` | 171,974,544 | `4d509a814dcb6ed57f551439f64a4028046f0703238058cbe977742a2bb1f6a2` |
| `amd_torchvision_device_gfx1201-0.29.2+rocm10.2.0-py3-none-win_amd64.whl` | 129,969 | `e351bce951f979066ab8b173f951c09ddd115e5392e1660563bca845f4014d2a` |
| `rocm_sdk_core-10.2.0-py3-none-win_amd64.whl` | 829,862,637 | `29bee175603f9fee6824027adf227a994be77e34d398f1700a817cbd17aa722f` |
| `rocm_sdk_device_gfx1201-10.2.0-py3-none-win_amd64.whl` | 322,351,969 | `1a002f3552287c49886f57afc8868db34603cd7189fd3431256dc7c724e57577` |
| `rocm_sdk_libraries-10.2.0-py3-none-win_amd64.whl` | 124,764,403 | `68371e193500750f3b6b5f441097457c15204dc6edccd6dc808e8aa40c9d0ca6` |
| `rocm_bootstrap-0.3.0-py3-none-any.whl` | 30,532 | `62d0160ecdd86f7132dbab9aec257cb2c96327df2592b0633aa6bb56399cc095` |
| `rocm-10.2.0.tar.gz`（只有 sdist，提供 `rocm_sdk` 模組，torch 的 `_rocm_init` 會用到） | 29,416 | `1ed367cf6fcaeb183ac2cb930605320c6486888881b7d523c998f521f328f027` |

- CTranslate2：`ctranslate2-4.9.2-cp311-cp311-win_amd64.whl`（21,887,133 位元組，sha256 `2fc7e3a5d21140a6871f19c68705eaa7b252b91c24bc2db4f57cd813e1c2e3db`）。官方只放在 v4.9.2 release 的 `rocm-python-wheels-Windows.zip`（193,976,433 位元組，GitHub 列的 sha256 `7fcd67104e0d36fff10f94cd145af5c686fb6943b1c562173a96c4346cd46b7c`）。來源看第 8 節決定 3。
- 流程（`install_torch` 的 `rocm` 分支交給 `rocm_install.install()`）：
  1. 用現有的 `download()` 逐個下載、核對 sha256（可續傳）。CTranslate2 的 zip 也在這一步下載、解出 wheel、兩層都核對（`_fetch_ct2()`）：任何一個失敗都在移除現有的 torch 之前停止，原本的環境不變（Codex 審查 2026-12-08）。
  2. `pip uninstall -y torch torchvision torchaudio` 和其他版本留下的 ROCm 套件。
  3. 先 `pip install setuptools wheel`，再 `pip install --force-reinstall --no-deps --no-build-isolation <檔案>`。`rocm` 的 sdist 要現場建置；內嵌 Python 會忽略 `PYTHONPATH`，所以要 `--no-build-isolation`，同 `install_packages` 對 `proxy_tools` 的處理。
  4. 補裝 torch 需要的一般套件時，不能照現在第 483 行 `pip install torch==2.15.0+rocm10.2.0 ...`：PyPI 沒有這個版本。改成從 PyPI 裝 `filelock fsspec jinja2 networkx sympy typing-extensions numpy pillow`（numpy、pillow 是 torchvision 要的，少了 `torch_ok()` 不過，中斷後重跑會重新下載整套；版本照 `requirements-win.txt` 釘住，`_pinned()`），不經過 AMD 索引，避免用到它鏡像的舊 numpy（8b 第 5.3 節）。
  5. 從 wheel 解出 CTranslate2 到 `rocm.CT2_DIR`（`Path(sys.prefix) / "rocm-ct2"`，第 3.1 節），`rocm_install.install_ct2()`：
     1. `pip install --no-deps --target <CT2_DIR>.new`，裝完用 `ct2_ok()`（下一項）檢查新資料夾。
     2. 舊的 `CT2_DIR` 存在就改名成 `<CT2_DIR>.old`，`.new` 改名成 `CT2_DIR`，再刪 `.old`。Windows 不能把資料夾改名蓋過非空的資料夾，所以要先移開舊的。
     3. 一開始先處理上次中斷留下的：`CT2_DIR` 不在、`.old` 在就改回來；`.new` 一律刪掉重裝。
  6. 刪掉下載的檔案。
- `ct2_ok()`：在子程序（`probe`）裡先 `import torch`，把 `CT2_DIR` 放到 `sys.path` 最前面再載入 ctranslate2，**不符合就以非 0 結束**：`__version__` 是 `4.9.2`、`__file__` 在 `CT2_DIR` 底下（資料夾是空的時候會默默載入 `site-packages` 的 4.8.2）、`get_cuda_device_count() > 0`。`probe()` 只看結束代碼，只印出來不會失敗。路徑用 `os.path.normcase` 比。
  - 顯示卡數只在 `verify` 檢查（`ct2_check(gpu=True)`）。安裝時（`install_ct2()` 檢查新資料夾、已安裝的判斷）用 `gpu=False`，只看版本和載入位置：舊驅動看不到顯示卡時，要讓 `install_torch("rocm")` 成功、交給接著的 `check_gpu_kernels` 改裝 CPU 版並刪掉選擇檔；在這裡先失敗的話 `main` 直接中止，選擇檔還是 `rocm`，每次修復都卡在同一步（審查 2026-12-08）。
- 已安裝的判斷：`rocm` 時要 torch 等套件的版本都對、`torch_ok()`，**而且 `ct2_ok()`**，才算裝好、跳過下載。只看版本的話，`rocm-ct2` 不見時「修復與更新」會誤判已裝好；只有 `ct2_ok()` 不過時，只重跑 `install_ct2()`。
- `install_packages`：約束檔照現在從已安裝的版本產生，會是 `torch==2.15.0+rocm10.2.0` 等，不用改。`requirements-win.txt` 的 `ctranslate2==4.8.2` 照裝，給 CPU 用。
- `check_gpu_kernels`：`GPU_TEST` 在 ROCm 上可以用（`device='cuda'`）。`rocm` 失敗時的下一步本來就是 `cpu`；移除 ROCm 套件由 `install_torch("cpu")` 一開始處理（見下面「換回 CPU」），改裝 CPU 前刪掉選擇檔。
  - 現有的 bug 要一起修（NVIDIA 也會碰到）：測試失敗後先移除 torch，改裝下一個版本也失敗時，第 416 行回傳原本的 tag，`main` 照樣裝其他套件、檢查，可能寫入錯誤的 `installed.json`。改成回傳失敗，`main` 和 `install_torch` 失敗時一樣停止（說明、`return 1`），不寫完成標記。加回歸測試。
- `install_ort`：選套件那行現在是 `tag != "cpu"` 就裝 `onnxruntime-gpu`，`rocm` 要改成 `onnxruntime-directml`。
- `verify`：
  - 「人聲分離使用」那段只在 `cu128`、`cu126` 檢查 `CUDAExecutionProvider`。
  - `rocm` 時多一項「歌詞辨識（顯示卡）」：跑 `ct2_ok()` 的檢查，通過時印版本、路徑和 `get_cuda_device_count()`。自動修復是 `install_ct2()`，不是現在 `CHECKS` 的 `pip install --force-reinstall ctranslate2`（那只會重裝 CPU 用的 4.8.2）。
  - 已確認 `import torch, ctranslate2`（4.8.2）只 import、不跑 CPU 運算時不會觸發 OpenMP 的錯誤，所以現在的「歌詞辨識」檢查和模型下載（第 681 行，沒有載 torch）都不用改。
- 換回 CPU（`-Gpu cpu`，或顯示卡運算測試失敗）：`rocm_install.uninstall()` 移除 `rocm`、`rocm-bootstrap`、`rocm-sdk-*`、`amd-torch*`、`amd-torchvision*`，刪掉 `rocm-ct2`，再照現在的流程裝 CPU 版。移除後重新看 `leftovers()`，還有殘留（pip 失敗、檔案被鎖住）就回傳失敗，`install_torch` 停止、不寫完成標記（Codex 審查 2026-12-08）。
  - 呼叫的位置放在 `install_torch()` 一開始：目標 `tag != "rocm"`，而且 `rocm_install.leftovers()` 不是空的，就先 `uninstall()`。`-Gpu cpu` 換回時不會經過 `check_gpu_kernels`，只放在那裡會漏。
  - `leftovers()` 不能只看幾個代表：`check_gpu_kernels` 換成 CPU 時先移除 torch 再呼叫 `install_torch("cpu")`，中斷的安裝也可能只剩其中一兩個套件；現在的 `installed_versions()` 也不列 ROCm 的套件。改成用 `importlib.metadata.distributions()` 列出名稱是 `rocm`、`rocm-bootstrap`、`rocm-sdk-*`、`amd-torch*`、`amd-torchvision*` 的套件，加上版本有 `+rocm` 的 torch 系列，再加上存在的 `CT2_DIR`、`.new`、`.old` 和下面那些沒有 metadata 的 ROCm 頂層資料夾。任何一項存在就清。
  - `clean_stale` 現在只清 `torch`、`torchvision`、`torchaudio`、`onnxruntime`、`nvidia` 底下的殘留檔案，而且除了 `nvidia`，資料夾裡沒有任何已安裝套件的檔案時會跳過（第 549 行）。ROCm 的頂層資料夾（`_rocm_sdk_core`、`_rocm_sdk_libraries`、`rocm_sdk`、`rocm_sdk_core`、`rocm_sdk_libraries`、`rocm_bootstrap`，在 `py-rocm` 的 `site-packages` 對過）換回 CPU 後就沒有套件擁有，要和 `nvidia` 一樣照清。`amd-torch*` 的檔案裝在 `torch/`、`torchvision/` 底下，原本的規則就會清。
- 進度條：`install_torch` 的「約 2.8 GB／約 200 MB」說明，`rocm` 是「約 1.7 GB」。

## 5. 要改的檔案

| 檔案 | 改動 | 上游檔案 |
|---|---|---|
| `leihu/rocm.py`（新） | `active()`、`IDLE_EXIT`、`idle_exit()`（決定 5）、`CT2_DIR`（`Path(sys.prefix) / "rocm-ct2"`）、`CHOICE_FILE`、`worker_setup()`（可重複呼叫，含 `LEIHU_NO_TORCH` 擋 torch）、`guard_cpu_whisper()`、`guard_gpu_ct2()`、`CpuWhisperNeeded`、`NoGpuCt2`、`log_devices()` | 否 |
| `leihu/rocm_install.py`（新） | 支援的顯示卡清單、釘好的下載清單、`install()`、`install_ct2()`、`ct2_ok()`、`leftovers()`、`uninstall()`、已安裝的判斷 | 否 |
| `gpu_worker.py` | `serve` 呼叫 `worker_setup()`；`Pool` 的 `notorch` 參數和 `WHISPER_CPU_POOL`；`_cpu_call`、`_cpu_fallback` 選處理程式；`call` 對 `CpuWhisperNeeded` 的改派（帶 `cpu_int8=True`）；`t_whisper` 的 `cpu_int8` 參數、重跑前的 `guard_cpu_whisper()`；`t_probe` 記顯示卡清單；`_sep_diag` 記 HIP 版本。估計 15～20 行 | 是 |
| `pipeline.py` | `_whisper_model` 的兩處判斷（第一個 `WhisperModel` 之前、CPU int8 之前），各 1～2 行；`cpu_int8` 參數直接走 CPU int8 | 是 |
| `installer.py` | `detect_gpu` 認 `rocm`、讀寫選擇檔；`install_torch` 一開始移除 ROCm、`rocm` 交給 `rocm_install`；`check_gpu_kernels` 改裝失敗時回傳失敗、`main` 停止（現有 bug）；`install_ort` 選套件；`verify` 的兩處；`clean_stale` 的 ROCm 頂層資料夾 | 是（不在 `--leak` 的 `FRONT` 清單裡） |
| `leihu/directml.py` | `providers()` 在 `active()` 時認 `None` | 否 |
| `leihu/core/jobs.py` | `parallel_ok()` 在 `active()` 時回傳 False | 否 |
| `leihu/web/storage.py` | 兩處 shutdown 加 `WHISPER_CPU_POOL` | 否 |
| `tests/test_rocm.py`（新） | 見第 6 節 | — |
| `tests/numeric/sandbox.py` | 子程式的 `nodither` 改成 `import child_det`（第 3.4 節）；`cleanup()` 關 `WHISPER_CPU_POOL`；`environment()` 記 `torch.version.hip`（主程式讀得到；CPU 環境沒有就不記，`--against` 比的 `environment` 不變） |
| `tests/numeric/child_hook.py` | `whisper 模型` 那行 `[device]` 加上子程式實際載入的 ctranslate2 版本和 `__file__`。`environment()` 在主程式執行，主程式載的是 `site-packages` 的 4.8.2，看不到子程式用哪一版 | — |
| `tests/numeric/child_det.py`（新） | 子程式的固定亂數設定，第 3.4 節 | — |
| `tests/perf/run_perf.py` | 閒置檢查加 `WHISPER_CPU_POOL` | — |
| `docs/next-version-plan.md`、`docs/batch8b-plan.md` | 第 8 批 8b、8c 的連結和結果 | — |

前端（`static/*`）、`setup/install.ps1`、`installer/leihu.nsi`、`requirements-win.txt` 都不改。

## 6. 測試

先寫 `tests/test_rocm.py`，確認失敗後再改程式。照 `tests/test_properties.py` 的做法，能用 Hypothesis 的用性質測試，原本想到的案例留成 `@example`。

- `active()`：torch 版本字串各種形式（`2.15.0+rocm10.2.0`、`2.11.0+cu128`、`2.11.0+cpu`、沒裝 torch）。
- `worker_setup()`：`active()` 時 `CT2_CUDA_ALLOCATOR` 是 `cub_caching`、之後 `serve` 的 `setdefault` 不改；不是 CPU 處理程式而且資料夾存在才放進 `sys.path`；呼叫兩次 `sys.path` 只多一筆；不是 `active()` 時什麼都不改。
- `CT2_DIR` 在 `sys.prefix` 底下，不在 `ROOT` 底下。
- `child_det`：`LEIHU_NO_TORCH=1` 時不會載入 torch；`import ctranslate2` 發生在 `worker_setup()` 之後；沒有 `leihu.rocm` 時照樣設種子。
- `guard_cpu_whisper()`：只有 `active()` 而且 torch 已載入才丟例外；`sys.modules["torch"] = None`（擋掉）時不丟。
- 串接：先 `worker_setup()`（`LEIHU_NO_TORCH=1`）擋掉 torch，再走 `_whisper_model()` 的 CPU 路徑（假的 `WhisperModel`），確認建得出模型、沒有丟 `CpuWhisperNeeded`。
- 主程式改派（假的 `POOL`、`CPU_POOL`、`WHISPER_CPU_POOL`）：
  - `cpu=True`、`_BROKEN` 期間、第一次 `WorkerFailed`（還沒有 `_BROKEN`）、`RemoteError("CpuWhisperNeeded", …)` 都交給 `WHISPER_CPU_POOL`。
  - OOM、`GpuStalled`、其他 `RemoteError` 照舊。
  - 只有 `CpuWhisperNeeded` 的改派帶 `cpu_int8=True`；`_whisper_model(cpu_int8=True)` 直接建 CPU int8。
  - 不是 `active()` 時完全照舊，不會碰 `WHISPER_CPU_POOL`。
  - 非 whisper 的工作不受影響。
- `t_whisper`：`CpuWhisperNeeded` 不會被 `except RuntimeError` 吃掉。
- `_whisper_model`：假的 `WhisperModel`、`ctranslate2`，兩個判斷點在 `active()`＋torch 已載入時都丟 `CpuWhisperNeeded`、不建 CPU 模型；不是 `active()` 時照舊建。
- `serve` 的 `LEIHU_NO_TORCH`：`sys.modules["torch"]` 是 `None`，不會呼叫 `torch.set_num_threads`。
- `providers()`：`None` 只在 `active()` 時換成 DirectML。
- `parallel_ok()`：`active()` 時一律 False。
- 安裝程式（假的 `pip`、`download`、WMI、`installed.json`）：
  - `--gpu=rocm`、沿用上次的 `rocm`、`--gpu=cpu` 換回。
  - 選擇檔：`--gpu=rocm` 通過檢查後、移除套件之前寫入；`installed.json` 不存在、torch 也已移除（模擬安裝到一半中斷）時，不帶 `--gpu=` 仍沿用 `rocm`；帶 `--gpu=cpu`、顯示卡檢查不通過、運算測試失敗時刪除。
  - `installed.json` 不存在、JSON 壞掉、內容不是物件時，`main` 都不會出錯（一般首次安裝的路徑）。
  - `leftovers()`：只剩任何一個 ROCm 套件（`rocm-sdk-libraries`、`rocm-bootstrap`、`amd-torch*` 等）、只剩 `CT2_DIR` 或 `.new`／`.old`、只剩沒有 metadata 的頂層資料夾，都會讓 `install_torch("cpu")` 先 `uninstall()`。
  - `check_gpu_kernels`：運算測試失敗、改裝下一個版本也失敗時回傳失敗，`main` 回傳 1、不寫 `installed.json`（`cu128`、`rocm` 各一）。
  - `ct2_ok()`：版本不是 4.9.2、`__file__` 不在 `CT2_DIR`、顯示卡數是 0（`gpu=True` 時），都以非 0 結束。
  - 舊驅動（CTranslate2 看不到顯示卡）：`install_torch("rocm")` 成功，`check_gpu_kernels("rocm")` 改裝 CPU 版、選擇檔刪掉。
  - `rocm` 版本都對但 `ct2_ok()` 不過時，不算已安裝，只重跑 `install_ct2()`。
  - `clean_stale` 清掉沒有套件擁有的 ROCm 頂層資料夾裡的殘留檔案。
  - 清單外的顯示卡改裝 CPU 版。
  - `install_ort` 在 `rocm` 裝 DirectML 版。
  - 下載的檔案都核對 sha256，有一個不符就停止、不安裝。
  - 換回 CPU 時移除 ROCm 套件、刪掉 `rocm-ct2`。
  - `install_ct2()`：先裝到 `.new` 再換入；`CT2_DIR` 已經存在（內容壞掉）時照樣換得進去；上次中斷留下 `.old`、`.new` 時能復原。

## 7. 驗收

| 項目 | 怎麼做 | 標準 |
|---|---|---|
| 開關關著（CPU 使用者） | 已安裝版本的內嵌 Python：`tests/numeric/baseline.py <commit> --label=desktop-9900x3d-cpu --plan=tests/private/plans/refactor.json --against=<開工前的 commit>` | 38／38 逐檔相同，異常「無」 |
| 安裝 ROCm | 桌機用 CI 的測試版安裝檔：先裝好，再從 PowerShell 執行 `install.ps1 -AppDir <安裝資料夾> -Repair -Gpu rocm` | `install.log`：每個檔案核對 sha256、顯示卡運算測試通過、`verify` 全部通過（含歌詞辨識（顯示卡））；記下實際下載量和安裝後的大小 |
| 更新沿用 | 再跑一次「修復與更新」（不帶 `-Gpu`）；再 `pip uninstall -y torch` 並把 `installed.json` 改名，模擬 ROCm 安裝移除 torch 後中斷，跑一次 | 第一次偵測到上次是 `rocm`、不重新下載（已是正確版本）；第二次照樣裝回 ROCm 版；兩次 `verify` 都通過 |
| 換回 CPU | `-Gpu cpu` | ROCm 套件和 `python\rocm-ct2` 都移除，`site-packages` 沒有 ROCm 的頂層資料夾，大小回到換之前的量級，CPU 版 `verify` 通過 |
| ROCm 數值基準 | ROCm 環境：`baseline.py <commit> --label=desktop-9070xt-rocm --plan=tests/private/plans/refactor.json`（計畫是 1 次，不走相似度下限），再用 `--label=desktop-9070xt-rocm-2` 跑一次，`compare.py` 比兩次的 run1 | 兩次逐檔相同。`[device]` 的 `whisper 模型` 行：顯示卡子程式的 ctranslate2 是 4.9.2、路徑在 `python\rocm-ct2`。`[device]`：分離（BS-RoFormer、MelBand）、旋律（`full`）、歌詞辨識都在 `cuda`；和第 1 列的 CPU 比的差距表附在報告，超過固定門檻的逐項說明 |
| ROCm 環境的 CPU | ROCm 環境：`baseline.py <commit> --label=desktop-9070xt-rocm-cpu --device=cpu ...` | 跑完、沒有 OMP 錯誤；歌詞辨識交給不載 torch 的處理程式（log 有改派的那一行，`[device]` 的 ctranslate2 是 `site-packages` 的 4.8.2）。和第 1 列比：歌詞預期相同；分離、旋律用的是 torch 2.15 的 CPU，差距附在報告 |
| 顯示卡子程式沒有 ROCm 版 CTranslate2 | 暫時把 `python\rocm-ct2` 改名，匯入一首；再跑一次「修復與更新」 | 顯示卡子程式丟 `CpuWhisperNeeded`，（`NoGpuCt2`）改派給不載 torch 的處理程式（`[device]` 是 `compute_type=float32`，一般 CPU 流程，見第 3.2 節），歌詞完成，沒有行程中止；修復時判斷沒裝好，重新解出 `rocm-ct2` |
| 直播中 | 開著 OBS 匯入一首 | 走 CPU 輕量處理，分離完成；工作管理員看不到練唱台的處理程式用顯示卡 |
| 錄音評分的暖機 | app 開著，唱完一首、等子程式閒置結束後評分；再連續評分第二次 | 記下兩次從送出到出分數的時間，回頭決定第 8 節決定 5 |
| 顯示卡記憶體會還 | 連續匯入 2 首，看 `app.log` 的 `[gpu] … 記憶體可用`（`_vram` 用 `torch.cuda.mem_get_info()`，ROCm 讀得到） | 每首結束後可用記憶體回到開始時的量級，不會一首一首減少 |
| 效能 | `tests/perf/baseline.py` CPU 環境、ROCm 環境各一次（計畫 `refactor`，3 次取中位數） | 分離、旋律、歌詞的時間寫進報告 |
| 一般檢查 | `uv run pytest`、`uvx ruff@0.17.6 check --select E9,F .`、`uvx ruff@0.17.6 check tests`、`tests/contract/check_snapshot.py`（內嵌 Python）、`compare_upstream.py <上游版本> --leak` | 全過；漏移檢查沒有新差異 |

量 CPU 時間前，先確認沒有別的行程佔著 CPU（8b 量測時有一個 MCP 伺服器一直佔滿一個核心）。

### 7.1 驗收結果（2026-12-08）

ROCm 環境用的是 8b 的實驗環境 `D:\tmp\amd2\py-rocm`（內嵌 Python 3.11＋ROCm 版 torch 2.15.0、`python\rocm-ct2` 從 P3 的 4.9.2 複製；`onnxruntime-directml` 1.22.0），程式是 `git archive` 出來的副本，不是安裝程式裝出來的。基準摘要在 `tests/numeric/baselines/`，報告在 `tests/private/upstream/<commit>/numeric/`。

| 項目 | 結果 |
|---|---|
| 開關關著（CPU 使用者） | **通過**。`b87a218` 對 `ce62bd5`：38／38 逐檔相同，異常「無」。`173be3f` 只改 ROCm 的改派，沒有重跑 |
| ROCm 數值基準 | **部分通過**。`b87a218` 跑兩次（`desktop-9070xt-rocm`、`-2`）：異常「無」，`compare.py` 兩次全部相同。`[device]`：歌詞辨識 `cuda`、`float16`、ctranslate2 4.9.2 在 `python\rocm-ct2`；旋律 torchcrepe `full` 在 `cuda:0`。**分離沒有驗到顯示卡**：`refactor` 計畫指定的是標準 `.onnx`，在 CPU 上跑，BS-RoFormer、MelBand 的顯示卡路徑沒有量（8b 第 5.3 節量過，這次沒有重量）。探測列出 RX 9070 XT；CTranslate2 看到 2 張（1 號是內顯），0 號記憶體最大，沒有印提示。和第 1 列 CPU 比：52 項超過固定門檻，都是預期中的差距：旋律是 `full` 對 CPU 的 `tiny`（有聲判斷一致率 0.92～0.97、音符有差），歌詞是 `float16` 對 CPU（real09 字元錯誤率 0.020，其他 ≤ 0.005，起點差中位數都是 0 ms），分離的三軌是 torch 2.15 對 CPU 版 torch 的前後處理 |
| ROCm 環境的 CPU | **通過**（`173be3f`）。跑完、沒有 OMP 錯誤、異常「無」；`[device]` 的歌詞辨識是 `device=cpu`、`float32`、ctranslate2 4.8.2 在 `site-packages`，log 有 6 行 `[gpu] whisper：` 的改派、沒有 traceback。和第 1 列比：歌詞、旋律逐檔相同；19 項分離的三軌最多差 1～2 個 16 位元取樣單位（6.1e-05），推定是 torch 2.15 的 CPU 前後處理（DirectML 版 onnxruntime 的 CPU 輸出在第 8 批量過和 CPU 版逐位元相同）。`b87a218` 的第一次（改派帶了 `int8`、子程式印 traceback）在 `173be3f` 修掉 |
| 顯示卡子程式沒有 ROCm 版 CTranslate2 | **通過**。`py-rocm` 裡把 `rocm-ct2` 改名、用真的子程式跑一段 30 秒的歌詞辨識：改派到 `WHISPER_CPU_POOL`、辨識完成、沒有行程中止。實機安裝（下一列）把 `python\rocm-ct2` 移走後修復：印「ROCm 版 CTranslate2 不完整，重新安裝…」，只重裝 CTranslate2、不重裝 PyTorch，`verify` 的「歌詞辨識（顯示卡）」通過。匯入一首完整的歌沒有在實機安裝上做 |
| 一般檢查 | **通過**。`uv run pytest` 747 passed（兩次審查修正後）；兩個 ruff 檢查通過；`check_snapshot.py` 144 個案例兩次相同、94 個路由；`compare_upstream.py v2.4.0 --leak` 0 項。`v2.4.1` 有 53 項，都是還沒同步的上游 2.4.1 前後端，和這次改動無關 |
| 安裝 ROCm、更新沿用、換回 CPU | **通過**（`0b1bb5b`，2026-12-08）。沒有用 CI 的安裝檔：`git archive` 放到 `D:\tmp\amd2\app-rocm`，`config.json` 的 `models_dir` 指到既有的模型資料夾，用這個分支的 `setup/install.ps1 -AppDir` 安裝。依序：<br>1. 一般安裝：CPU 版，`verify` 全部通過，`python` 1,738,196,693 位元組。<br>2. `-Repair -Gpu rocm`：11 個檔案和 CTranslate2 的 zip、wheel 都核對 sha256（URL 都還在），顯示卡運算測試通過（RX 9070 XT），`verify` 全部通過，含「歌詞辨識（顯示卡）：4.9.2 顯示卡 2」。下載 1,814,421,564 位元組（PyTorch 等 1,620,445,131＋zip 193,976,433），`python` 變成 5,953,015,583 位元組（多 4.2 GB）。`-Repair` 帶的 `--launch` 開起來的練唱台探測到兩張卡（0 號 RX 9070 XT 17.1 GB、1 號內顯），閒置結束後釋放顯示卡記憶體。<br>3. 不帶 `-Gpu` 再修復（`installed.json` 剛好因為前一次中斷而不在）：沿用 `rocm`、「PyTorch 已是正確版本」、不重新下載，`verify` 通過。<br>4. `pip uninstall -y torch`、`installed.json` 改名後修復：照樣認出 `rocm`，重新下載、裝回 ROCm 版，`verify` 通過。<br>5. 移走 `rocm-ct2` 後修復：上一列。<br>6. `--gpu=cpu`：印「已移除 AMD 顯示卡實驗（ROCm）的套件」，ROCm 套件、`rocm-ct2`、`leihu-gpu.json` 都沒了，`python` 回到 1,738,196,693 位元組（和第 1 步逐位元組相同），CPU 版 `verify` 通過。<br>`-Repair` 的 `--pause` 在背景執行（沒有主控台輸入）會在最後丟 `EOFError`；直接呼叫 `installer.py`、輸出被導向時，進度列在 cp950 會 `UnicodeEncodeError`（`0b1bb5b` 當時；第 8 節決定 1 給的指令正是直接呼叫 `installer.py`，`9adb3d7` 修正：stdout、stderr 改成 `errors="replace"`）。`EOFError` 是測試的執行方式造成的，使用者從開始選單執行不會遇到 |
| 高品質分軌在顯示卡、顯示卡記憶體會還 | **通過**（`9adb3d7` 的實機安裝，`--gpu=rocm`，2026-12-08）。測試資料夾的練唱台（port 8799，打開自動辨識歌詞）連續匯入 2 首（`kxs9Su_mbpU` 日文、`XIYTWH_iUqU` 中文），同一個顯示卡子程式：BS-RoFormer 43.7／28.3 秒、MelBand karaoke 14.1／15.7 秒（audio-separator「setting Torch device to CUDA」）、旋律 36.2／20.1 秒、歌詞辨識 9.3／8.2 秒（顯示卡；CPU 要幾分鐘）。沒有 traceback、OMP 錯誤、改派。可用記憶體：開始 16.9 GB → 第 1 首後 16.2 → 第 2 首後 16.2（不會一首一首減少）；閒置 30 秒子程式結束、印「顯示卡記憶體已釋放」，下一個子程式開始時回到 16.9 GB |
| 錄音評分的暖機 | **量了**：第 2 首主唱軌切 30 秒當錄音，用 `/api/songs/<id>/takes` 送評分。子程式閒置結束後的第一次 **44.6 秒**（新開子程式，旋律 43.5 秒），緊接著第二次 **3.9 秒**（旋律 2.8 秒）。唱一首歌的時間一定超過 30 秒的閒置限制，所以唱完再評分幾乎都是冷的，每次多等約 40 秒。決定 5 改成 B：ROCm 的顯示卡處理程式閒置 10 分鐘才結束（第 8 節）。改完（`b861c0e`）重量：第一次（新子程式）24.4 秒（冷的時間會變動，這次旋律 23.5 秒），閒置 60 秒後再評分是同一個子程式、3.0 秒（改之前這時子程式已經結束） |
| 效能 | **通過**。`57e7557`，計畫 `refactor`，每首 3 次取中位數，關掉佔 CPU 的背景程式後量。CPU 環境（`desktop-9900x3d-cpu`）與 ROCm 環境（`desktop-9070xt-rocm`，測試工具 `8d453de`）異常都是「無」。ROCm 第一次跑時合成歌 3 次都失敗：BS-RoFormer 把 `make_inputs` 產生的人聲整首歸成伴奏（伴奏 rms 0.2282、原曲 0.2283），評分沒有歌聲、匯出失敗；同一段改在 CPU 上跑結果一樣，是模型認不出合成人聲，不是 ROCm 的問題。`8d453de` 讓 `baseline.py` 在 auto 時合成歌固定用標準品質（沒有顯示卡時本來就是），重跑通過。各階段（秒，CPU／ROCm）：合成歌（兩邊都是標準 `.onnx` 在 CPU）分離 80.7／89.9、旋律 6.9／29.7、歌詞 11.2／3.6、評分 10.8／16.7；real01（263 秒）分離 94.9／77.1、旋律 8.5／33.2、歌詞 49.7／8.7、評分 13.5／20.3；real02（359 秒）分離 130.1／103.7、旋律 11.4／43.6、歌詞 28.3／7.8、評分 17.9／27.6。ROCm 的真實歌曲分離用高品質 BS-RoFormer 在顯示卡上（CPU 環境用標準 `.onnx`），模型較好也較快；歌詞辨識快 3～6 倍；旋律和評分較慢，因為有顯示卡時用 torchcrepe `full`（CPU 用 `tiny`，見 8b 第 1 節），品質較好、多花時間是原本就有的取捨。ROCm 的被測程式顯示卡專用記憶體最多約 5.1 GB（歌詞辨識時），閒置後回到 0 |
| 直播中 | **通過**（2026-12-09，`D:\tmp\amd2\app-rocm` 換成 `f920f6b` 的程式）。① 沒開 OBS 時重做一首的歌詞：顯示卡處理程式做完後閒置 3 分鐘還在（照 10 分鐘）；開 OBS 後 10 秒偵測到直播，同一秒這個處理程式閒置結束、記憶體釋放。② 開著 OBS 處理 real02（分離、旋律、歌詞）：兩次分離（162、121 秒，標準模型 `UVR-MDX-NET-Inst_HQ_3`、`UVR_MDXNET_KARA_2`）和旋律（16 秒）都交給 CPU 處理程式（直播中、低優先順序），完成。歌詞辨識照樣用顯示卡處理程式（低優先順序、11 秒）：上游呼叫 whisper 時本來就不帶 `cpu`，直播中只有分離和音高分析改用 CPU（狀態訊息也這樣寫），不是這版改的。所以上面「看不到練唱台的處理程式用顯示卡」只對分離和旋律成立。辨識完 31 秒後顯示卡處理程式結束（直播中照 30 秒） |

## 8. 決定

**初次決定（2026-12-08）：五項都照建議，A／A／A／A／A。目前：A／A／A／A／B**（決定 5 量完暖機後改 B，見下面）。

1. **開關的形式**：
   - A（建議）：安裝時 `-Gpu rocm`，記在 `installed.json`，更新沿用，`-Gpu cpu` 換回。不改前端、安裝檔，只有自己打開的人受影響。要試的人從 PowerShell 執行：
     ```powershell
     & "$env:LOCALAPPDATA\LeihuLiantai\python\python.exe" "$env:LOCALAPPDATA\LeihuLiantai\installer.py" --repair --gpu=rocm
     ```
   - B：偵測到支援的 AMD 顯示卡就自動裝 ROCm 版。沒有自己選，但頻道還很新（`whl-next`、驅動要求高），出問題時影響所有 AMD 使用者。
   - C：A 加上開始選單捷徑「修復（AMD 顯示卡實驗）」。要改 `installer/leihu.nsi`，屬於 `--leak` 的 `FRONT`，要登記 `OWN_CHANGES`。
2. **支援哪些顯示卡**：
   - A（建議）：只有量過的 gfx1201（RX 9070 系列）。
   - B：照 AMD 的支援表列 gfx1100～1103、gfx1150～1153、gfx1200，各自的 `device-gfx*` 套件要另外查檔名、大小、sha256，都沒有量過。
3. **ROCm 版 CTranslate2 的來源**：
   - A（建議）：從官方 release 下載 194 MB 的 zip，核對 zip 的 sha256，解出 cp311 的 wheel 再核對 wheel 的 sha256。來源是官方，但為了 21.9 MB 多下載約 172 MB。
   - B：fork 把 cp311 的 wheel 放到自己的 GitHub release，安裝程式只下載 21.9 MB。要維護一份轉存，升級時要記得換。
4. **多張顯示卡**：
   - A（建議）：只在 log 列出所有顯示卡；device 0 不是記憶體最大的那張時提示設 `HIP_VISIBLE_DEVICES`（同第 8 批決定 3）。
   - B：自動選記憶體最大的那張，在開顯示卡子程式時設 `HIP_VISIBLE_DEVICES`。要先探測過才知道，第一次探測用的子程式要重開。
5. **錄音評分的暖機**（每個新的顯示卡子程式第一次跑 crepe 多約 27 秒，子程式閒置 30 秒就結束，8b 第 5.5 節）：
   - A（建議）：先不改，驗收時量實際的評分等待時間再決定。
   - B：ROCm 時延長 `IDLE_EXIT`（例如 5 分鐘），代價是顯示卡記憶體晚一點還。
   - C：評分前先叫子程式暖機，或短錄音改走 CPU。
   - **改決定（2026-12-08，量完暖機後）：B。** 冷的評分 44.6 秒、熱的 3.9 秒（第 7.1 節）；留著子程式只多佔約 0.7 GB。做法：
     - `rocm.IDLE_EXIT = 600`（10 分鐘，涵蓋唱完一首 3～6 分鐘的歌和中間的空檔）；`rocm.idle_exit()` 只在 `active()`、而且不是直播中（`live_status()["hold"]`）時回傳它，其他照 `gpu_worker.IDLE_EXIT`（30 秒）。直播中照 30 秒，把記憶體還給直播。
     - `gpu_worker.Pool._reaper`：顯示卡處理程式閒置超過 30 秒時才問 `idle_exit()`，而且在 pool 的鎖外面問（`live_status()` 可能要掃描程式清單好幾秒，鎖著會擋住派工和 `shutdown`，Codex 審查）。問之前先把死掉的子程式移出名單（查詢慢時派工才看得到空位）；只回收第一次看就閒置超過 30 秒的那幾個，兩次之間才跨過 30 秒的留到下一輪（否則沒問直播狀態就照 30 秒收掉，Codex 第二次審查）；CPU 處理程式（`CPU_POOL`、`WHISPER_CPU_POOL`）一律 30 秒。
     - `idle_exit()` 用 `sys.modules.get("pipeline")`，不在回收執行緒裡 import `pipeline`。
     - `tests/perf/run_perf.py`：ROCm 而且有 `rocm.IDLE_EXIT`（回測決定 5 之前的版本時沒有）時，把它設回 30 秒並記在條件，「閒置後子程式都結束了」的檢查才量得到、不用每次多等 10 分鐘，結果也和之前的可比。
     - C 不採用：改走 CPU 的旋律不是準度降（`tiny`）就是整首錄音太慢；預先暖機要多一層狀態。

## 9. 風險

- **只有一張卡、一個驅動**：只在 RX 9070 XT、Adrenalin 26.11.2 上量過。其他卡、舊驅動可能裝得起來但跑不動；顯示卡運算測試失敗會換回 CPU，但比較難的情況（例如跑到一半當掉）測不到。
- **釘住的版本會舊**：AMD 的 `whl-next` 變得快，舊檔案可能被移走。下載失敗時安裝程式要說明，維持現在的 CPU 版，不會裝一半。
- **OpenMP 的規則靠紀律**：以後新增任何會在 CPU 上跑 CTranslate2 的地方，都要先呼叫 `guard_cpu_whisper()`。測試只涵蓋現在的三個入口。
- **上游檔案的改動**：`gpu_worker.py`、`pipeline.py`、`installer.py` 都會改，同步上游時要多看這幾段。判斷都放在 `leihu/rocm.py`，上游檔案只留呼叫。
- **ROCm 的 OOM 訊息**：`_overlap_oom` 等判斷靠「out of memory」字串，ROCm 的訊息格式沒有實測。判斷不到時，重疊處理的 OOM 會變成一般錯誤，不會交給佇列重做。
- **CTranslate2 不在 PyPI**：ROCm 版只在 GitHub release，`requirements-win.txt` 管不到；升級要手動改 `rocm_install.py` 的清單。
