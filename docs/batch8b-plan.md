# 第 8 批 8b：AMD 顯示卡實驗，第二步（高品質分軌、旋律、歌詞辨識）評估計畫（2026-12-07；P0、P2 已量，結果見第 5 節；未實作）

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

環境：開發機（Ryzen 9 9900X3D、RX 9070 XT 16 GB，驅動 32.0.32029.2010）。兩份暫存環境都是已安裝版本的內嵌 Python 3.11.9 複製來的：`D:\tmp\leihu-cpu`（原樣，torch 2.11.0+cpu）、`D:\tmp\leihu-dml`（第 8 批換成 `onnxruntime-directml` 1.22.0）。腳本在 `D:\tmp\amd2\scripts`，輸出在 `D:\tmp\amd2\p0`、`p2`（不進 git）。只讀 `Leihu-singsing-private` 的歌曲和模型，沒有寫入。

### 5.1 P2：CREPE 的網路換成 ONNX（2026-12-07，已完成）

做法（`p2_crepe.py`）：用已安裝的 torchcrepe 0.0.24 權重匯出 `full`、`tiny` 的 ONNX（`torch.onnx.export`，opset 17、`dynamo=False`、batch 維度可變），把 `torchcrepe.core.infer` 換成跑 ONNX Runtime 的函式，其餘照舊：直接呼叫 worktree 的 `pipeline._track_pitch_local`（切窗、`viterbi` 解碼、`median` 濾波、有聲判斷、`bridge_gaps`、`fix_octaves` 都是現在的程式）。輸入是 `8810054` 數值基準的 real01、real02、real04、real09 主唱軌，用 `read_audio(sr=16000, mono=True)` 讀，和 `analysis_vocal` 相同。torch 12 個執行緒。

比較時關掉 torchcrepe 的隨機 dither（`torchcrepe.convert.dither`，同 `tests/numeric/sandbox.py`）。第一次沒關：同一個 DirectML 跑兩次中位數也差約 8 cents、最多約 37 cents，全是 dither（每次把音高加上 ±10 cents 內的亂數），不是 ONNX 造成的。平常使用時 dither 是開著的，所以 app 的旋律本來就每次略有不同。

**輸出：** 關掉 dither 後，四首歌的最終音高（`_track_pitch_local` 的輸出）在下面每一組比較都**逐位元相同**，有聲幀數也完全相同：

| 比較 | `full` | `tiny` |
|---|---|---|
| ONNX（CPU）vs torchcrepe（CPU） | 4／4 首相同 | 4／4 首相同 |
| ONNX（DirectML）vs torchcrepe（CPU） | 4／4 首相同 | 4／4 首相同 |
| DirectML 第 1 次 vs 第 2 次 | 4／4 首相同 | 4／4 首相同 |

網路輸出的機率值在浮點尾數上應該有差（卷積實作不同），但 `viterbi` 選的音高格、有聲判斷的門檻都沒有被改變，所以最終結果相同。只看過這四首；數值基準開關打開時的「逐檔相同」要正式錄過才算。

**現在 AMD 用的 `tiny` 和 `full` 差多少**（torchcrepe CPU，關掉 dither）：有聲判斷一致率 92.0～96.9%；兩邊都有聲的幀中，2.0～9.8% 差超過 50 cents，最大 680～1970 cents（八度、半音級的錯）。real09 的 p95 是 1180 cents。

**耗時**（秒，一首一次；DirectML 跑兩次）：

| 歌（長度） | torchcrepe `full`（CPU） | ONNX `full`（CPU） | ONNX `full`（DirectML） | torchcrepe `tiny`（CPU，現在 AMD 用的） | ONNX `tiny`（DirectML） |
|---|---|---|---|---|---|
| real01（263 秒） | 117.7 | 59.2 | 16.3／16.5 | 8.4 | 4.4／4.2 |
| real02（359 秒） | 145.6 | 78.4 | 24.3／24.2 | 12.3 | 5.5／5.6 |
| real04（221 秒） | 124.8 | 67.8 | 16.2／15.7 | 7.5 | 3.5／3.7 |
| real09（254 秒） | 114.9 | 55.4 | 17.1／16.9 | 8.6 | 3.9／4.1 |

- DirectML 跑 `full` 比 CPU 上的 torchcrepe `full` 快約 6～7.7 倍，比現在 AMD 用的 `tiny` 多 8～12 秒。
- 只換成 ONNX、留在 CPU 上，`full` 也快約一倍（ONNX Runtime 的卷積比 PyTorch CPU 快），`tiny` 快約 15%。
- 第一次（沒關 dither）那輪的時間和這輪接近，範圍重疊。

**錄音評分的短音檔**（`strict=True`，`full`，從 real01 第 60 秒起切 5 秒、12 秒、30.3 秒；30.3 秒那段的幀數不是 512 的倍數，最後一批比較小）：三段都和 torchcrepe 逐位元相同，沒有錯誤。同一個 DirectML session 連跑 3 次：5 秒 0.43／0.34／0.34 秒、12 秒 0.84／0.81／0.81 秒、30.3 秒 2.04／2.03／2.03 秒。第一次只多約 0.09 秒，換 batch 大小沒有看到重新編譯的延遲。torchcrepe `full`（CPU）同三段是 2.5、5.6、13.7 秒。

**顯示卡記憶體**（`gpu_watch.ps1`，每 0.5 秒讀 `GPU Process Memory`，整個行程的峰值）：專用 1990 MB、共用 8 MB，引擎使用率峰值 60%。這個行程依序建了很多個 DirectML session（四首 × `full`、`tiny` × 兩次，加短音檔），舊的沒有明確釋放，所以是上限；單一 session 的用量沒有分開量。

### 5.2 P0：高品質分軌在 CPU 上（2026-12-07，已完成）

做法（`p0_sep.py`）：`D:\tmp\leihu-cpu`（torch 2.11.0+cpu），參數照 `gpu_worker.t_separate`（WAV、44100 Hz、`segment_size` 256、`overlap` 2、autocast 關）。先用 BS-RoFormer 分混音，再拿它的人聲用 MelBand karaoke 分主唱／合音，和 app 的流程相同。MelBand karaoke 模型（913,096,801 位元組）和設定檔從 `MODEL_FILES` 的第一個來源下載到 `D:\tmp\amd2\models\uvr`，大小和 sha256 都和程式釘的值相同；BS-RoFormer 從私有素材複製過去。

| 歌（長度） | BS-RoFormer 人聲 | MelBand karaoke | 合計 | 標準模型（CPU，第 8 批效能基準的分離階段） |
|---|---|---|---|---|
| real01（4 分 23 秒） | 957.6 秒 | 392.6 秒 | 約 22.5 分鐘 | 100.5 秒 |
| real02（約 6 分鐘） | 1530.5 秒 | 588.8 秒 | 約 35.3 分鐘 | 135.4 秒 |

- 比標準模型慢約 13.5～15.5 倍，一首 20～35 分鐘。沒有顯示卡時開放高品質不可行（第 4 節那一列不成立），AMD 要用高品質只能靠顯示卡（P1 或 P4）。
- 只跑 1 次。分好的檔案留在 `D:\tmp\amd2\p0`，P1、P4 拿來比 SNR。

### 5.3 量完的判斷

- **旋律（P2）可以直接做**：DirectML 跑 `full` 和現在 CPU 的 torchcrepe `full` 結果逐位元相同（關掉 dither），每首 16～24 秒，不用換 PyTorch、不用更新驅動、不用另外下載模型（ONNX 由已安裝的權重匯出）。這是第 4 節「P1 不能跑，P2 可以」那一列的做法，但不用等 P1：P2 自己就成立。另外寫實作計畫（匯出的 ONNX 怎麼產生與核對、放在哪、開關、`_track_pitch_local` 裡換掉 `infer` 的位置、`tiny`／`full` 怎麼選、DirectML 失敗時退回）。
  - 要不要現在就寫：P1 如果能跑，ROCm 版 torch 會讓 torchcrepe 直接在顯示卡上跑 `full`，P2 的 ONNX 路線只剩給 ROCm 不支援的卡（RDNA2 以前、Intel 內顯）用。審查建議先量完 P1 再決定，避免多維護一條推論路徑（2026-12-08）。
  - 實作計畫要涵蓋（2026-12-08 審查）：
    - session 釋放：`gpu_worker._cleanup()` 現在只清 `torchcrepe.infer.model`，要一併刪掉 ONNX Runtime 的 session；量測時沒清，整個行程的專用記憶體峰值到 1990 MB。
    - 匯出檔：放在 `MODELS` 底下時要加鎖、先寫暫存檔再改名（兩首同時分析旋律時不會互寫壞檔）；檔名或旁邊的紀錄帶 torchcrepe 版本與權重的 sha256，升級後不會沿用舊檔。也可以考慮不在使用者電腦上匯出，改成隨安裝檔附上匯出好的檔案並核對 sha256。
    - 相依套件：`torch.onnx.export(..., dynamo=False)` 在 `D:	mp\leihu-dml` 可以跑；要確認乾淨的安裝環境（`requirements-win.txt`）不需要額外的套件（例如 `onnx`）。
- **高品質分軌**：CPU 不可行，要等 P1（或 P4）。
- **歌詞辨識**：還沒量（P3）。

## 6. 風險

- **只有一張卡**：只能在 RX 9070 XT（gfx1201）上量。RDNA3、RDNA2 的卡、其他驅動版本沒辦法驗證；ROCm 的支援清單本來就不含 RDNA2 以前的卡。
- **頻道還很新**：PyTorch ROCm 用的是 `whl-next`，版本變得快、驅動要求高（Adrenalin 26.11.2）。使用者的驅動舊一點就可能不能用，安裝程式要能退回現在的做法。
- **安裝大小與時間**：ROCm 版 torch 加顯示卡套件的總大小還不知道（P1 記下來）。CUDA 版本來就很大，可能差不多，但要確認。
- **同步成本**：`gpu_worker.py`、`installer.py`、`pipeline.py` 都是上游的檔案。改動盡量放在 fork 自己的檔案（`leihu/core/separation.py` 等），上游檔只留一行呼叫。
- **DirectML 前景**：DirectML 進入維護模式。P2、P4 走的 DirectML 之後可能要換成 Windows ML，第 8 批的開關也一樣。

## 7. 要你決定的

1. **P2、P0 先做**（建議，P2 先）：只用已安裝的套件；P0 另外要下載 MelBand RoFormer karaoke（913 MB，練唱台有 NVIDIA 時本來就會從同樣的來源下載，核對 sha256）。量完就知道 CPU 跑高品質要多久、CREPE ONNX 可不可行。
2. **P1、P3 的下載**：P1 要從 AMD 官方的 `stable.repo.amd.com` 下載 ROCm 版 PyTorch，P3 要從 OpenNMT 官方 GitHub release 下載約 185 MB 的 zip。做到那一步時，我會先列出檔名、來源、大小再問你。
   - P1 的檔案（2026-12-08 讀 `https://stable.repo.amd.com/rocm/whl-next/` 的索引與 HEAD，沒有下載）：`torch-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（117,599,396 位元組）、`torchvision-0.29.2+rocm10.2.0-py3-none-win_amd64.whl`（860,424）、`torchaudio-2.11.1+rocm10.2.0-py3-none-win_amd64.whl`（2,097,480）、`amd_torch_device_gfx1201-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（50,744,361）、`amd_torch_device_gfx12_0-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（171,974,544），合計約 343 MB；pip 解析時可能再拉 ROCm 執行環境的套件（索引沒有提供套件的中繼資料，要裝的時候才知道）。
   - **索引沒有檢查碼**：連結後面沒有 `#sha256=`。安裝程式現在規定 PyTorch 的 wheel 一定要有檢查碼才裝（O13，`installer.py` 的 `NoChecksum`），所以就算 P1 可行，正式安裝也要另外想辦法核對（例如 fork 自己釘 sha256）。實驗用的暫存環境不受影響。
3. **驅動**：~~P1 可能要先更新 Adrenalin~~ 不用：開發機是 Adrenalin 26.11.2（登錄檔 `HKLM\SOFTWARE\ATI Technologies\Install` 的 `ExternalReleaseVersion`，2026-12-08 查），正好是 ROCm 10.2.0 相容表列的版本。
