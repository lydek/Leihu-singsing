# 第 8 批 8d：AMD 顯示卡（ROCm）轉正式功能計畫（2026-12-11；已實作，開發機驗收見第 7.1 節）

`batch8c-plan.md` 把 PyTorch ROCm＋CTranslate2 ROCm 做成實驗功能：只支援 RX 9070 系列，要自己執行 `installer.py --repair --gpu=rocm`。這份是把它轉成正式功能的計畫。

已決定（2026-12-11）：
- 偵測到支援的 AMD 顯示卡就自動安裝 ROCm 版。
- 支援範圍照 AMD 的支援表擴大。
- DirectML 實驗（`LEIHU_DIRECTML=1`）維持實驗，不動。

## 1. 結論

- **用驅動附的 HIP 判斷顯示卡架構**：安裝程式在子程式裡用 `ctypes` 載入驅動裝在 `System32` 的 `amdhip64_7.dll`（沒有就試 `amdhip64_6.dll`），對每張卡讀架構（`gfx1201` 等）和「是不是內顯」。不用先下載任何東西，也不靠顯示卡名稱（內顯在 Windows 的名稱常常只是「AMD Radeon(TM) Graphics」，看不出型號）。
- **支援的架構照 torch 2.15.0+rocm10.2.0 的 wheel 列出的 `device-gfx*`**：gfx1100～1103、gfx1150～1153、gfx1200、gfx1201。每個架構要裝的套件也照 wheel 的 METADATA，見第 3 節。
- **哪些情況自動裝**：有支援架構的**獨立顯示卡**，見第 8 節決定 1。只有內顯（780M、890M、8060S 等）的電腦要自己加 `--gpu=rocm`。
- **失敗後不重試**：顯示卡運算測試沒過就裝回 CPU 版，記下來，之後的修復、更新不再自動試；自己加 `--gpu=rocm` 才會再試。
- **CTranslate2 沒有支援的架構**：歌詞辨識在 CPU 跑。官方 ROCm 版只編了 gfx1030～1035、gfx1100～1103、gfx1150、gfx1151、gfx1200、gfx1201，沒有 gfx1152、gfx1153。這兩個架構不裝 `rocm-ct2`，沿用 8c 的 `NoGpuCt2` 改派。
- **NVIDIA、CPU 使用者的行為不變**。

## 2. 偵測（已在開發機確認）

開發機是 RX 9070 XT 加 Ryzen 內顯，Adrenalin 26.11.2，`System32` 有 `amdhip64_6.dll`、`amdhip64_7.dll`。兩個 DLL 結果相同：

| 編號 | `hipGetDevicePropertiesR0600` 的名稱 | 架構（從結構裡找 `gfx…`） | 記憶體（位移 288） | `hipDeviceGetAttribute(16)`（Integrated） |
|---|---|---|---|---|
| 0 | AMD Radeon RX 9070 XT | gfx1201 | 17.1 GB | 0 |
| 1 | AMD Radeon(TM) Graphics | gfx1036 | 13.06 GB（共用記憶體） | 1 |

- 內顯回報的記憶體是和系統共用的，不能用記憶體大小區分內顯和獨立顯示卡，要用 Integrated 屬性。
- 架構用 regex 在整個結構裡找 `gfx[0-9a-f]+`，不寫死位移：`hipDeviceProp_t` 的版面會隨 HIP 版本改，名稱固定在開頭。
- 編號 16 是照 HIP 標頭 `hipDeviceAttribute_t` 的順序推的，只在這兩張卡上確認過。讀不到（回傳碼不是 0）時當成內顯，不自動裝。
- 偵測放在子程式（`I.probe`）裡：驅動有問題時當掉的是子程式，安裝程式照常裝 CPU 版。結果和每張卡的資料寫進 `install.log`。

## 3. 要下載的套件

每個架構都要的（8c 已有）：`torch`、`torchvision`、`torchaudio`、`rocm_sdk_core`、`rocm_sdk_libraries`、`rocm_bootstrap`、`rocm` sdist。

依架構的（從 torch wheel 的 METADATA 與 `amd_torch_device_gfx1201` 的 METADATA 確認）：

| 架構 | `amd-torch-device-*` | 系列套件 | `amd-torchvision-device-*` | `rocm-sdk-device-*` | CTranslate2 ROCm |
|---|---|---|---|---|---|
| gfx1100～1103 | 各自一個，約 50 MB | `gfx110x`，307 MB | 各自一個，約 0.14 MB | 各自一個，62～214 MB | 有 |
| gfx1150、1151 | 同上 | `gfx115x`，232 MB | 同上 | 152～155 MB | 有 |
| gfx1152、1153 | 同上 | `gfx115x` | 同上 | 約 150 MB | **沒有** |
| gfx1200、1201 | 同上 | `gfx12-0`，172 MB | 同上 | 322～391 MB | 有 |

- 大小是 2026-12-11 對 AMD 索引發 HEAD 請求讀到的 `Content-Length`。AMD 的索引沒有 sha256，要下載一次算（同 8c，第一次下載時信任）。新增的檔案共約 2.7 GB。
- `WHEELS` 改成共用清單，依架構的放 `ARCH_FILES`、`FAMILY`，`wheels(arch)` 合起來。只裝選到的那張卡的架構：選的卡不是 0 號時設 `HIP_VISIBLE_DEVICES`，子程式只看得到它（第 4 節）。

## 4. 安裝流程的改動

- `detect_gpu()`：沒有 `--gpu=`、沒有選擇檔時，先照舊找 NVIDIA；沒有 NVIDIA 才做第 2 節的偵測。
  - 有支援架構的獨立顯示卡、而且之前沒有失敗紀錄：回傳 `rocm`。
  - 其他情況：照舊回傳 `cpu`，說明裡寫偵測到的卡和原因（架構不支援、只有內顯、上次測試失敗）。
- `--gpu=rocm`：內顯也裝；忽略失敗紀錄。沒有支援的架構時照舊裝 CPU 版。
- `--gpu=cpu`：記成 `{"gpu": "cpu"}`，之後的修復、更新不自動裝 ROCm 版。
- 選擇檔 `leihu-gpu.json` 多記：架構、要用的顯示卡編號（`{"gpu": "rocm", "arch": "gfx1201", "device": 0}`）、失敗紀錄（`{"gpu": "cpu", "rocm_failed": "<架構>"}`）。8c 的選擇檔只有 `{"gpu": "rocm"}`，當成 gfx1201。
- 多張卡：記下要用哪一張（第一張支援架構的獨立顯示卡；`--gpu=rocm` 而且只有內顯支援時用內顯）。不是 0 號時，安裝程式的檢查子程式（`probe`）和練唱台的顯示卡子程式（`worker_setup`）設 `HIP_VISIBLE_DEVICES`（`rocm.visible_env()`，取代 8c 第 8 節決定 4 的提示）。偵測子程式不設，編號才和選擇檔一致；也不寫進安裝程式、練唱台主程式的環境：`--launch` 開的練唱台、它再開的安裝程式會繼承，偵測到的就變成遮罩後的編號。使用者自己設了就照使用者的。只用 CPU 的處理程式（`LEIHU_CPU_WORKER`）一律設 `HIP_VISIBLE_DEVICES=-1`：HIP 優先看它，有值時 `CUDA_VISIBLE_DEVICES=-1` 藏不住顯示卡（開發機實測：`CUDA_VISIBLE_DEVICES=-1` 加 `HIP_VISIBLE_DEVICES=1` 仍看得到 1 號）。
- 訊息拿掉「實驗」字樣：`rocm_install.py` 的安裝、移除、不支援訊息，`rocm.py`、`installer.py` 的註解。
- 已經是 CPU 版的 AMD 使用者：下一次「修復與更新」或程式內更新就會自動下載約 1.8～1.9 GB、`python` 資料夾多約 4.2 GB（RX 9070 XT 實測）。更新紀錄要寫清楚，並寫怎麼換回 CPU 版。

## 5. 要改的檔案

- `leihu/rocm_install.py`：架構偵測（`HIP_PROBE` 子程式碼）、依架構的 `WHEELS`、`select()`、選擇檔格式、失敗紀錄、`gfx1152`／`gfx1153` 不裝 CTranslate2。
- `leihu/rocm.py`：讀選擇檔的顯示卡編號、`worker_setup()` 設 `HIP_VISIBLE_DEVICES`。
- `installer.py`：`detect_gpu()` 的自動判斷、`check_gpu_kernels` 寫失敗紀錄（取代 `remember(False)`）。
- `static/help.html`：顯示卡支援的段落加上 AMD。
- 更新紀錄、`docs/next-version-plan.md`。

## 6. 測試

- `tests/test_rocm.py`：
  - 偵測：假的 HIP 結果（獨立卡、只有內顯、兩張支援架構、不支援的架構、讀不到 DLL、子程式當掉）→ `detect_gpu()` 的結果與說明。
  - 失敗紀錄：自動不重試、`--gpu=rocm` 會重試、裝回 CPU 後選擇檔內容。
  - 依架構的套件清單：每個架構的檔名、大小、sha256 都在，gfx1152／1153 不裝 CTranslate2。
  - `HIP_VISIBLE_DEVICES`：編號不是 0 時設、是 0 或沒有選擇檔時不設。
- NVIDIA 路徑：既有測試不改，加一個「有 NVIDIA 也有 AMD 時照舊選 NVIDIA」。

## 7. 驗收

- 開發機（RX 9070 XT＋內顯 gfx1036）：
  - 全新安裝不帶 `--gpu`，自動裝 ROCm、`verify` 通過。
  - 把選擇檔改成失敗紀錄後修復，維持 CPU 版、不下載。
- 其他架構**沒有實機可以測**：只驗證套件清單的 sha256 和偵測邏輯（假資料）。這是正式支援的最大風險，第 8 節決定 2。
- `pytest`、`-m upstream`、`--leak` 0 項。

### 7.1 驗收結果（2026-12-12，`2289c1c`）

`git archive` 出來的副本放在 `D:\tmp\amd2\app-8d`，`config.json` 的 `models_dir` 指到已安裝練唱台的模型資料夾（模型都在，沒有改到裡面的檔案）。偵測子程式每次都列出 0 號 RX 9070 XT（gfx1201，獨立）、1 號 AMD Radeon(TM) Graphics（gfx1036，內顯）。

| 項目 | 結果 |
|---|---|
| 全新安裝，不帶 `--gpu`（`setup/install.ps1 -AppDir`） | **通過**。印「AMD Radeon RX 9070 XT（gfx1201）：安裝 AMD 顯示卡加速版」，選擇檔 `{"gpu": "rocm", "arch": "gfx1201", "device": 0}`；顯示卡運算測試通過，`verify` 全部通過，含「歌詞辨識（顯示卡）：4.9.2 顯示卡 2」，`installed.json` 的 `torch` 是 `rocm`。gfx1201 的套件先放進 `downloads`，`download()` 核對 sha256 後沿用，其他套件從 PyPI 下載 |
| 選擇檔改成失敗紀錄後修復 | **通過**。印「上次顯示卡運算測試沒有通過，安裝 CPU 版…」，移除 ROCm 套件與 `rocm-ct2`，只下載 CPU 版 PyTorch（約 200 MB），沒有下載 ROCm；失敗紀錄留著，`verify` 全部通過 |
| `--gpu=cpu` 後不帶 `--gpu` 修復 | **通過**。選擇檔變成 `{"gpu": "cpu"}`；之後的修復印「依先前的選擇（--gpu=cpu）安裝 CPU 版」，不下載 |
| `--gpu=rocm` 再試 | **通過**。忽略選擇檔裡的 CPU，選回 gfx1201、從 AMD 索引實際下載約 1.8 GB（安裝後 `downloads` 已清掉，預先放的檔案沒有作用），sha256 都相符；顯示卡運算測試與「歌詞辨識（顯示卡）」通過 |

沒有驗到：除了 gfx1201 都沒有實機；內顯排在 0 號（要設 `HIP_VISIBLE_DEVICES`）只有測試；練唱台實際匯入歌曲（8c 第 7.1 節驗過，這次的執行時改動只有 `HIP_VISIBLE_DEVICES`，開發機是 0 號、不會設）。

## 8. 決定（2026-12-11：A／A／A）

1. **內顯要不要自動裝**：
   - A（建議）：不自動裝，要自己加 `--gpu=rocm`。內顯和系統共用記憶體，高品質分軌、`full` 旋律都沒量過，自動多裝 4.2 GB 不一定划算。
   - B：照支援表一律自動裝。
2. **沒實測的架構**：
   - A（建議）：照樣自動裝，靠顯示卡運算測試和失敗紀錄兜底；更新紀錄寫「只在 RX 9070 XT 實測過」。
   - B：沒實測的架構只能用 `--gpu=rocm`，自動只裝 gfx1201，等有人回報再加。
3. **sha256 怎麼取得**：要下載第 3 節新增的約 2.7 GB 算一次。
   - A（建議）：串流下載、邊下載邊算，不存檔。
   - B：存到 `D:\tmp\amd2\dl-rocm`，之後實機測試可以直接用。
