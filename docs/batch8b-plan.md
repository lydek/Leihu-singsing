# 第 8 批 8b：AMD 顯示卡實驗，第二步（高品質分軌、旋律、歌詞辨識）評估計畫（2026-12-07，未實作）

第 8 批（`batch8-plan.md`）讓標準分軌的兩個 ONNX 模型在 AMD 顯示卡上走 ONNX Runtime DirectML（實驗開關 `LEIHU_DIRECTML=1`），第 6 節把其他三項列為範圍外。這份文件評估那三項：高品質分軌（BS-RoFormer、MelBand RoFormer）、旋律（torchcrepe）、歌詞辨識（faster-whisper／CTranslate2）。

這份只是評估和量測計畫：先在暫存環境量，量完再決定做哪一項、怎麼做。量測前都不動已安裝的練唱台環境，也不改程式。

## 1. 現況：AMD 顯示卡的電腦少了什麼

對照 `refactor`（`b5060fc`）的程式：

| 元件 | 有 NVIDIA（CUDA） | AMD（現在） | 差別 |
|---|---|---|---|
| 分軌 | 高品質：`model_bs_roformer_ep_317_sdr_12.9755.ckpt`（人聲）、`mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt`（主唱／合音），PyTorch | 標準：`UVR-MDX-NET-Inst_HQ_3.onnx`、`UVR_MDXNET_KARA_2.onnx`；開關打開時走 DirectML | **品質**：上游 2.4.0 起沒有 CUDA 一律標準模式（`cuda_ok()` 是 False），AMD 的電腦用不到高品質 |
| 旋律 | torchcrepe `full`，在顯示卡上 | torchcrepe `tiny`，在 CPU 上（`_track_pitch_local`：「CPU 跑 full 太慢」） | **品質與速度**：`tiny` 的音高比較不準；CPU 上第一次音高分析 7.9～12.1 秒（第 8 批效能基準） |
| 歌詞辨識 | large-v3-turbo，CTranslate2 CUDA | 同一個模型，CTranslate2 CPU | **速度**：一首 15～68 秒（同上），辨識出的字相同 |

所以這一步的主要價值是讓 AMD 使用者用得到高品質分軌和 `full` 旋律模型（品質），其次才是歌詞辨識的速度。

## 2. 可以走的路（2026-12-07 查詢）

以下是網路上查到的現況，**都還沒有在開發機上跑過**。標「未確認」的是只看到搜尋摘要、沒有讀到原始頁面或沒有實際檢查檔案。

### 2.1 PyTorch ROCm on Windows（一次涵蓋分軌和旋律）

- AMD 的 ROCm 10.2.0（2026-11-18）在 Windows 原生（不用 WSL）提供 PyTorch 2.15.0，支援 gfx1100～1103、gfx1150～1153、gfx1200、gfx1201（RX 9070 XT 是 gfx1201）。來源：https://rocm.docs.amd.com/en/latest/about/release-notes.html （未確認：只看到搜尋摘要）。
- 有 cp311（內嵌 Python 3.11）的 wheel：`torch-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`，約 112 MB，在 https://stable.repo.amd.com/rocm/whl-next/torch/ （已確認檔案存在，沒有下載）。
- 安裝方式（AMD 文件 https://rocm.docs.amd.com/projects/ai-ecosystem/en/latest/frameworks/pytorch/install.html ）：
  `pip install --index-url https://stable.repo.amd.com/rocm/whl-next/ "torch[device-gfx1201]==2.15.0+rocm10.2.0" "torchvision[device-gfx1201]==0.29.2+rocm10.2.0" "torchaudio==2.11.1+rocm10.2.0"`。
  `[device-gfx1201]` 會再裝 `amd-torch-device-gfx1201` 等顯示卡專用套件，大小沒有查到。不能用 `device-all`（會下載所有顯示卡的函式庫）。
- 驅動：相容表列 Adrenalin 26.11.2（另一份 AMD 文件寫 26.6.4，看起來是舊的）。最低版本未確認。
- 成熟度：用的是 `whl-next` 頻道。7.14.0（2026-07）拿掉了 Preview 標籤，10.x 沒有查到 AMD 說它是 stable 還是 preview。
- HIP 會假裝成 CUDA：`torch.cuda.is_available()` 預期是 True，沒有實際確認。CPU 有內顯時 device 0 可能是內顯，要用 `HIP_VISIBLE_DEVICES` 選。
- 沒有查到 `torch.stft`／FFT、fp16 autocast、記憶體在 Windows ROCm 上的問題報告，也沒有查到沒問題的證據。

對這個專案的影響：
- **torch 版本分家**：NVIDIA、CPU 使用者是 torch 2.11.0（`installer.TORCH`），AMD 會是 2.15.0、torchaudio 2.11.1。audio-separator 0.47.0、torchcrepe 0.0.24 在 2.15 上能不能跑，要量。
- **`cuda_ok()` 會變成 True**：程式裡所有「有顯示卡」的分支都會打開，包括高品質模型、`full` 旋律模型、OOM 判斷（字串是「out of memory」）。Whisper 不受影響：`_whisper_model` 看的是 CTranslate2 自己的偵測，不看 `cuda_ok()`。混合精度由 `_autocast_ok()` 依 `torch.cuda.get_device_capability(0)[0] >= 7` 判斷，ROCm 回報的是 gfx 架構的主版號（gfx1201 預期是 12），所以也會打開。好處是幾乎不用改程式就能用；壞處是每個分支都要確認在 ROCm 上行為正確。
- **顯示卡資訊**：記憶體總量來自顯示卡子程式的 `torch.cuda.get_device_properties(0).total_memory`（`t_probe`），ROCm 預期讀得到，`HQ_MIN_VRAM` 門檻照常作用。顯示卡忙碌判斷（`leihu/core/jobs.py` 的 `_sample_gpu_load`）靠 `nvidia-smi`，AMD 上讀不到，會記「讀不到顯示卡用量，不依顯示卡用量暫停」，忙碌判斷永遠不成立。
- **安裝程式**：要能判斷顯示卡是哪個 gfx 架構，才知道裝哪個 `device-gfx*`，也要處理只支援 RDNA3 以後的卡。
- **兩首同時分離**：`parallel_ok()`（`leihu/core/jobs.py`）看 `gpu_info` 的 `ok` 和記憶體至少 10 GB。RX 9070 XT 有 16 GB，`cuda_ok()` 變成 True 之後，設定勾了「閒置時兩首同時分離」就會兩個子程式同時用顯示卡。ROCm 上兩個行程同時跑行不行、會不會互搶到更慢，要量或先關掉。
- **標準 `.onnx` 模型（直播輕量處理、高品質失敗退回）**：`torch.cuda.is_available()` 是 True 時，audio-separator 0.47.0 的 `setup_torch_device` 走 `configure_cuda`：torch 裝置改成 `cuda`（MDX 的 STFT 會在顯示卡上算），而 `onnxruntime-directml` 沒有 `CUDAExecutionProvider`，所以 `onnx_execution_provider` 不會被設定，停在 `None`。後果有兩個：
  - fork 的 `leihu/directml.py` 的 `providers()` 只在 audio-separator 選的是 `["CPUExecutionProvider"]` 時才換成 DirectML，`None` 時照原本的，`LEIHU_DIRECTML` 會默默失效。
  - `providers=None` 傳給 `ort.InferenceSession` 時，裝了不只一個 provider 的 ONNX Runtime（DirectML 版就是）可能直接丟 `ValueError`（要求明確指定 providers）。要在 P1 實際確認，必要時 fork 在 `t_separate` 補上 provider 清單。
- **強制只用 CPU**：直播中的輕量處理、顯示卡卡住後的重做走 `CPU_POOL`（`gpu_worker.py` 的子程式環境設 `CUDA_VISIBLE_DEVICES=-1`），數值基準的 `--device=cpu`（`tests/numeric/sandbox.py`）也一樣。ROCm 版 torch 不一定認 `CUDA_VISIBLE_DEVICES`（HIP 用 `HIP_VISIBLE_DEVICES`、`ROCR_VISIBLE_DEVICES`）；不認的話直播中會佔用顯示卡，`--device=cpu` 的基準也不準。
- 這條路不用改歌詞辨識：CTranslate2 不經過 PyTorch，見 2.3。

### 2.2 ONNX Runtime DirectML（逐個元件換成 ONNX）

- `torch-directml` 實際上沒人維護了：最新 0.2.5.dev240914（2024-09），綁 torch 2.4.1。DirectML 本身也進入維護模式，ONNX Runtime 文件建議新專案改用 Windows ML（https://onnxruntime.ai/docs/install/ ）。`onnxruntime-directml` 最新 1.24.4（2026-03），有 cp311。第 8 批用的是 1.22.0。
- **旋律**：CREPE 有現成的 ONNX 轉換（https://github.com/yqzhishen/onnxcrepe ，`full`、`tiny` 由 torchcrepe 轉來，示範用 `DmlExecutionProvider`）。比較好的做法是用已安裝的 torchcrepe 權重**自己匯出** ONNX，只把神經網路那一段換成 ONNX Runtime，前後處理（切窗、`viterbi` 解碼、`median` 濾波）照舊用 torchcrepe。這樣不用下載第三方模型，CPU 和 DirectML 的差距也只來自網路那一段。
- **高品質分軌**：RoFormer 可以匯出 ONNX，但 STFT／iSTFT 要拿到圖外面、在主程式算，複數改成實數張量，時間軸長度固定（旋轉位置編碼），要自己切段、重疊相加。匯出工具：https://github.com/ZFTurbo/MSS_ONNX_TensorRT 。等於要在 fork 裡重寫 audio-separator 的 RoFormer 推論流程，程式量大，輸出和 NVIDIA 用的 `.ckpt` 路徑也不會逐位元相同。HuggingFace 上別人轉好的 RoFormer ONNX 是別的模型，不用。

### 2.3 歌詞辨識

- **CTranslate2 ROCm**：官方 release 有 Windows 的 ROCm wheel（`rocm-python-wheels-Windows.zip`，v4.9.2，2026-12-04，約 185 MB；https://github.com/OpenNMT/CTranslate2/releases ），不在 PyPI。v4.8.x 列的支援架構含 gfx1200、gfx1201（未確認：搜尋摘要）。**zip 裡有沒有 cp311 未確認**（第三方的 4.8.4 版只有 cp312～cp314）。issue #2016：wheel 用 ROCm 7.2 建置、HIP SDK 只到 7.1.1 時會因為 `hipblas.dll` 改名當掉。現在釘的是 `ctranslate2==4.8.2`，換成 4.9.2 要確認 faster-whisper 1.2.1 相容。
- **whisper.cpp Vulkan**：上游只發 CUDA、CPU 版，Vulkan 版是社群建置；有人報告 RX 9070 XT 上大模型約 7.5～8 倍即時（未確認：沒讀到原始頁面）。Python 綁定 pywhispercpp 的 Windows wheel 是 CPU 版，Vulkan 版要自己編譯。換引擎後解碼、VAD 都不同，辨識出的字會和現在不同，評分、歌詞對時都要重新驗證。
- **ONNX Runtime GenAI DirectML**：`onnxruntime-genai-directml` 0.14.1 有 cp311，model builder 支援 Whisper（第三方說明）。和 faster-whisper 是不同的流程，一樣要重新驗證辨識結果。

## 3. 量測計畫

都在 `D:\tmp\amd2\` 底下的暫存環境做（已安裝版本的內嵌 Python 複製一份，同第 8 批的 `D:\tmp\leihu-dml`）。下載的套件各自放在新的空資料夾，量測腳本放在另一個資料夾。不寫入 `Leihu-singsing-private`（只讀歌曲和模型）。

| 步驟 | 內容 | 要下載的 | 看什麼 |
|---|---|---|---|
| P0：CPU 參考 | 現在的 torch 2.11.0 CPU，照 `t_separate` 的參數用 BS-RoFormer、MelBand RoFormer 分 real01、real02；torchcrepe `full` 在 CPU 上分析同兩首的人聲 | BS-RoFormer 已在 `tests/private/models/uvr`。MelBand RoFormer karaoke（913 MB）和它的設定檔沒有，要用練唱台自己的下載來源（`leihu/core/separation.py` 的 `MODEL_FILES`，核對 sha256）下載到暫存環境 | 高品質分軌、`full` 旋律在 CPU 上要多久：如果只是慢幾倍、還能接受，CPU 也可以用高品質，就不一定要顯示卡 |
| P1：PyTorch ROCm | 暫存環境換成 torch 2.15.0+rocm10.2.0（`device-gfx1201`），同 P0 再跑一次，混合精度（`t_separate` 的 `autocast` 參數）開、關各一次。另外確認：`CUDA_VISIBLE_DEVICES=-1`（不行再試 `HIP_VISIBLE_DEVICES=-1`、`ROCR_VISIBLE_DEVICES=-1`）時 `torch.cuda.is_available()` 是 False；裝著 `onnxruntime-directml` 時，用 `t_separate` 跑兩個標準 `.onnx` 模型不會出錯，`LEIHU_DIRECTML=1` 時實際的 provider 是什麼（第 2.1 節） | AMD 官方 index 的 torch、torchvision、torchaudio 和顯示卡套件（大小先記下來） | `torch.cuda.is_available()`、`cuda_ok()` 的小運算；audio-separator 0.47.0 能不能載入 `.ckpt`；耗時、顯示卡記憶體峰值（`GPU Process Memory` 計數器，第 8 批的工具）；和 P0 的輸出比 SNR；同一版跑兩次是否逐位元相同；torchcrepe `full` 的音高和 P0 的差距 |
| P2：CREPE ONNX | 用已安裝的 torchcrepe 權重匯出 `full`、`tiny` 的 ONNX，在 `onnxruntime-directml` 1.22.0（第 8 批的版本）上跑，前後處理照舊 | 不用 | 和 torchcrepe（CPU）逐幀比音高、有聲判斷；DirectML 的耗時；`tiny` 換成 ONNX 在 CPU 上跑，和現在的 torchcrepe 比差距。判斷用音高差距（有聲幀的 cents 誤差）和有聲判斷的一致率，不要求逐位元相同（PyTorch 和 ONNX Runtime 的卷積實作不同，浮點尾數本來就會差，`viterbi` 偶爾差一幀） |
| P3：CTranslate2 ROCm | 下載官方 v4.9.2 的 Windows ROCm zip，先看有沒有 cp311；有的話裝進暫存環境，用 faster-whisper 1.2.1 辨識 real01、real02 | 官方 release 的 zip（約 185 MB） | 能不能載入、要不要另外裝 HIP SDK；耗時；和 CPU 的辨識結果比字和時間 |
| P4：RoFormer ONNX（P1 不行才做） | 用 `MSS_ONNX_TensorRT` 匯出我們自己的兩個 `.ckpt`，在 DirectML 上跑，主程式算 STFT | 匯出工具的原始碼 | 能不能匯出、DirectML 的耗時和記憶體、和 P0 的 SNR |

順序：P2 → P0 → P1 → P3，P4 只在 P1 失敗時做。P2 不用下載、幾分鐘就有結果，先做；P0 只要下載練唱台本來就會下載的 MelBand 模型，接著做。P1 要等驅動版本確認（第 7 節第 3 項）。

每一步記在這份文件的第 5 節：環境（驅動版本、套件版本）、耗時、顯示卡記憶體、和 CPU 的差距、遇到的錯誤。

## 4. 量完之後的判斷方式

| 情況 | 做法 |
|---|---|
| P1 全部能跑、差距小 | 走 PyTorch ROCm：做成實驗開關（同 `LEIHU_DIRECTML`），安裝程式偵測到支援的 AMD 顯示卡才裝 ROCm 版 torch；預設行為不變。另外寫一份實作計畫，列出 `cuda_ok()` 為 True 之後要確認的每個分支（第 2.1 節的影響） |
| P1 的分軌能跑、旋律不行（或反過來） | 能跑的走 ROCm，不行的看 P2 |
| P1 不能跑，P2 可以 | 只做旋律的 ONNX（改動小，fork 自己的檔案）；高品質分軌看 P4 的結果另外決定 |
| P0 顯示 CPU 跑高品質的時間可以接受 | 另外評估「沒有顯示卡也能選高品質」（改上游 2.4.0 的行為，要和上游的方向一起考慮） |
| P3 可以 | 歌詞辨識單獨做成開關，和分軌、旋律的路線無關 |

不論哪條路：開關關著時 CPU 數值基準要和開工前逐檔相同；開關打開要錄 `desktop-9070xt-*` 數值基準（同一版跑兩次比穩定性）和效能基準，同第 8 批第 5 節。

## 5. 量測結果

（還沒量）

## 6. 風險

- **只有一張卡**：只能在 RX 9070 XT（gfx1201）上量。RDNA3、RDNA2 的卡、其他驅動版本沒辦法驗證；ROCm 的支援清單本來就不含 RDNA2 以前的卡。
- **頻道還很新**：PyTorch ROCm 用的是 `whl-next`，版本變得快、驅動要求高（Adrenalin 26.11.2）。使用者的驅動舊一點就可能不能用，安裝程式要能退回現在的做法。
- **安裝大小與時間**：ROCm 版 torch 加顯示卡套件的總大小還不知道（P1 記下來）。CUDA 版本來就很大，可能差不多，但要確認。
- **同步成本**：`gpu_worker.py`、`installer.py`、`pipeline.py` 都是上游的檔案。改動盡量放在 fork 自己的檔案（`leihu/core/separation.py` 等），上游檔只留一行呼叫。
- **DirectML 前景**：DirectML 進入維護模式。P2、P4 走的 DirectML 之後可能要換成 Windows ML，第 8 批的開關也一樣。

## 7. 要你決定的

1. **P2、P0 先做**（建議，P2 先）：只用已安裝的套件；P0 另外要下載 MelBand RoFormer karaoke（913 MB，練唱台有 NVIDIA 時本來就會從同樣的來源下載，核對 sha256）。量完就知道 CPU 跑高品質要多久、CREPE ONNX 可不可行。
2. **P1、P3 的下載**：P1 要從 AMD 官方的 `stable.repo.amd.com` 下載 ROCm 版 PyTorch，P3 要從 OpenNMT 官方 GitHub release 下載約 185 MB 的 zip。做到那一步時，我會先列出檔名、來源、大小再問你。
3. **驅動**：P1 可能要先把 Adrenalin 更新到 26.11.2 以上（開發機現在的驅動是 32.0.32029.2010，對應的 Adrenalin 版本要在 AMD Software 裡看）。要不要為了實驗更新驅動，由你決定。
