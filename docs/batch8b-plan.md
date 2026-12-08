# 第 8 批 8b：AMD 顯示卡實驗，第二步（高品質分軌、旋律、歌詞辨識）評估計畫（2026-12-07；P0～P3 已量，結果見第 5 節；實作計畫與結果在 `batch8c-plan.md`）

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

環境：開發機（Ryzen 9 9900X3D、RX 9070 XT 16 GB，驅動 32.0.32029.2010）。兩份暫存環境都是已安裝版本的內嵌 Python 3.11.9 複製來的：`D:\tmp\leihu-cpu`（原樣，torch 2.11.0+cpu）、`D:\tmp\leihu-dml`（第 8 批換成 `onnxruntime-directml` 1.22.0）。P1 另外複製一份 `D:\tmp\leihu-dml` 到 `D:\tmp\amd2\py-rocm`，換成 ROCm 版 torch。腳本在 `D:\tmp\amd2\scripts`，輸出在 `D:\tmp\amd2\p0`、`p1`、`p2`、`p3`（不進 git）。只讀 `Leihu-singsing-private` 的歌曲和模型，沒有寫入。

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

### 5.3 P1：PyTorch ROCm（2026-12-08，已完成）

**環境**：驅動 Adrenalin 26.11.2。`D:\tmp\amd2\py-rocm`（內嵌 Python 3.11.9，從 `D:\tmp\leihu-dml` 複製，所以裝著 `onnxruntime-directml` 1.22.0）換成 torch 2.15.0+rocm10.2.0、torchvision 0.29.2+rocm10.2.0、torchaudio 2.11.1+rocm10.2.0（HIP 7.17.26434）；audio-separator 0.47.0、torchcrepe 0.0.24 不變。

**下載與安裝**：先用 `pip download --index-url https://stable.repo.amd.com/rocm/whl-next/` 下載到空資料夾（`rocm` 只有 sdist，要另外允許），再用 `--no-index --find-links` 從那個資料夾裝。
- 下載了 22 個檔案，共 1,651,079,265 位元組。實際裝上的是其中 11 個，共 1,620,445,131 位元組：
  - `rocm_sdk_core-10.2.0`（829,862,637）
  - `rocm_sdk_device_gfx1201-10.2.0`（322,351,969）
  - `amd_torch_device_gfx12_0`（171,974,544）
  - `rocm_sdk_libraries-10.2.0`（124,764,403）
  - `torch`（117,599,396）
  - `amd_torch_device_gfx1201`（50,744,361）
  - `torchaudio`（2,097,480）
  - `torchvision`（860,424）
  - `amd_torchvision_device_gfx1201`（129,969）
  - `rocm_bootstrap-0.3.0`（30,532）
  - `rocm-10.2.0.tar.gz`（29,416）
- 另外 11 個是 AMD 索引自己鏡像的一般相依套件：filelock、fsspec、jinja2、markupsafe、mpmath、networkx、numpy 2.2.6、pillow、setuptools、sympy、typing_extensions。環境裡本來就有，沒有換掉。
- `site-packages` 從 1,707,765,321 變成 5,798,425,130 位元組，多約 4.09 GB（已扣掉移除的 CPU 版 torch 2.11.0）。
- numpy 2.2.6 的來源：AMD 索引的 numpy 鏡像最新只到 2.2.6，torchvision 只寫 `numpy`、沒有版本上限。裝好的仍是 2.4.6，`pip check` 沒有衝突；唯一的訊息是 faster-whisper 要 `onnxruntime`，第 8 批換成 directml 版後本來就有。看不出 ABI 綁定。正式安裝時如果直接用 AMD 索引解析相依套件，一般套件會從 AMD 的鏡像下載。所以 ROCm 套件要用 `--no-deps` 裝，或另外釘版本。

**基本檢查**：
- `torch.cuda.is_available()` 是 True。`device_count()` 是 2：device 0 是 RX 9070 XT（gfx1201），1 是 CPU 內顯。這台的 device 0 剛好是獨顯，別台的順序沒有驗證。
- capability (12, 0)，`total_memory` 17,095,983,104。`torch.stft`、fp16 運算都正常。`import torch` 2.03 秒。
- `gpu_worker.t_probe`：`ok` True、`cc` 12、`vram` 17.1 GB。`cuda_ok()`、`_autocast_ok()` 都是 True。
- 遮掉顯示卡：`CUDA_VISIBLE_DEVICES=-1` 時 `is_available()` False、`device_count()` 0；`HIP_VISIBLE_DEVICES=-1` 也一樣；`ROCR_VISIBLE_DEVICES=-1` 沒效果（仍是 True、2）。`CPU_POOL`、數值基準的 `--device=cpu` 用的是 `CUDA_VISIBLE_DEVICES`，不用改。
- 每次分軌都會印 `WARNING: onnxruntime-directml is not built with CUDA 12.x support. Please install a version that supports CUDA 12.x, or call preload_dlls with cuda=False and cudnn=False.`，輸出不受影響。

**高品質分軌**（`p1_sep.py`）：用 worktree 的 `gpu_worker.t_separate`，`P.IN_WORKER = True`，流程和 P0 相同（BS-RoFormer 人聲，再用它的人聲跑 MelBand karaoke）。每一步都重新建 `Separator`，所以時間含模型載入。

| 歌 | autocast 關 | autocast 開 | autocast 開第二次 | P0（CPU） | 標準模型（CPU） |
|---|---|---|---|---|---|
| real01（4 分 23 秒） | 76.9＋32.6＝109.5 秒 | 30.5＋15.3＝45.8 秒 | 29.9＋15.5＝45.4 秒 | 1350.2 秒 | 100.5 秒 |
| real02（約 6 分鐘） | 89.3＋43.9＝133.2 秒 | 39.7＋20.3＝60.0 秒 | 40.4＋21.1＝61.5 秒 | 2119.3 秒 | 135.4 秒 |

- autocast 開比 CPU 高品質快約 29～35 倍，也比 CPU 標準模型快一倍以上。autocast 開的兩次，8 個檔案**逐位元相同**。
- 和 P0 比 SNR（dB；人聲＝BS-RoFormer 的人聲／伴奏，karaoke＝MelBand 的主唱／合音）：

| | real01 人聲 | real01 karaoke | real02 人聲 | real02 karaoke |
|---|---|---|---|---|
| autocast 關 | 74.9／75.4 | 51.5／43.2 | 95.9／99.5 | 50.9／57.6 |
| autocast 開 | 69.6／69.7 | 49.2／40.9 | 63.3／67.1 | 26.2／32.9 |

- real02 karaoke 在 autocast 開時偏低，主唱軌只有 26.2 dB；autocast 關 vs 開也是 26.6 dB，所以是 fp16 造成的。逐秒看（`p1_kara.py`，autocast 關 vs 開）：
  - 誤差集中在 135～144 秒，這 10 秒佔誤差能量的 94%。第 137 秒的局部 SNR 約 7 dB：主唱 -29 dBFS，差 -36 dBFS。主唱和合音的差大小相同、方向相反，代表那幾秒有一部分聲音在主唱和合音之間分錯邊。
  - 其他時間正常：-40 dBFS 以上的秒，局部 SNR 中位數 64 dB。real02 的主唱整首只有 -30 dBFS，偏小聲，所以整首的 SNR 被這一段拉低。
  - real01 沒有這種情形：誤差最大的 10 秒只佔 66%，主唱沒有任何一秒低於 20 dB。
  - 對旋律的影響：兩邊的主唱軌各跑一次 `_track_pitch_local`（`full`、CPU、關 dither），有聲幀 12,746 vs 12,798，一致率 99.76%。兩邊都有聲的幀，差超過 50 cents 的只有 0.01%，最大 60 cents。
  - 試聽檔（132～147 秒，16 位元）：`D:\tmp\amd2\p1\clip-real02-{lead,back}-{ac0,ac1}-132s.wav`。
  - 只看了兩首。NVIDIA 上同樣開著 autocast，有沒有同樣的情形沒辦法在這台驗證。

**標準 `.onnx`**（`UVR-MDX-NET-Inst_HQ_3.onnx`，real01）：audio-separator 傳給 `ort.InferenceSession` 的 providers 是 `None`。沒有丟 `ValueError`，ONNX Runtime 用了 `CPUExecutionProvider`（69.9 秒）。`LEIHU_DIRECTML=1` 時一樣是 `None`、CPU（58.0 秒）。也就是第 2.1 節預測的情形：`leihu/directml.py` 的 `providers()` 只在收到 `["CPUExecutionProvider"]` 時換成 DirectML，收到 `None` 就照原本的，開關默默失效。走 ROCm 時要讓它也認 `None`。

**旋律**（`p1_crepe.py`，torchcrepe `full`，關 dither，同 P2 的四首。同一行程依序跑 CPU、顯示卡、顯示卡）：

| 歌 | CPU | 顯示卡第 1 次 | 顯示卡第 2 次 |
|---|---|---|---|
| real01 | 111.8 秒 | 82.0 秒 | 18.8 秒 |
| real02 | 153.6 秒 | 30.0 秒 | 25.4 秒 |
| real04 | 90.5 秒 | 19.9 秒 | 15.5 秒 |
| real09 | 107.0 秒 | 32.4 秒 | 17.9 秒 |

- 顯示卡 vs CPU：不是逐位元相同，但兩邊都有聲的幀最大只差 0.00076 cents。real01、real02、real04 的有聲判斷完全相同；real09 差 24 幀（約 0.13%，只有 CPU 有聲 16 幀、只有顯示卡有聲 8 幀）。顯示卡兩次之間逐位元相同。
- 暖機到熱之後 15.5～25.4 秒，和 P2 的 DirectML ONNX（15.7～24.3 秒）差不多。
- 暖機：這個環境第一次用顯示卡跑 crepe 的 real01 要 82.0 秒。之後換新行程再跑，第一次 47.2 秒、第二次 20.7 秒。MIOpen 的快取（`%USERPROFILE%\.miopen\cache\3.6.2.8faffed0f\gfx1201_32.ukdb`，301 KB）只省掉一部分，每個新行程第一次仍多約 27 秒；設 `MIOPEN_FIND_MODE=FAST` 沒有差別（46.7／20.7 秒）。四首的「第 1 次」都比第 2 次慢，可能是每首最後一批的大小不同，換了新的卷積形狀。原因沒有再查。
- `torch.cuda.max_memory_reserved()`：1,644～1,740 MB。

**兩首同時分離**（`p1_par.py`，兩個行程同時開始，各跑一首高品質分軌、autocast 開）：

| 歌 | 同時跑 | 單獨跑（上表） |
|---|---|---|
| real01 | 67.9＋26.4＝94.3 秒 | 45.8 秒 |
| real02 | 83.3＋24.6＝107.9 秒 | 60.0 秒 |

- 沒有 OOM，輸出和單獨跑的 8 個檔案逐位元相同。每個行程 `max_memory_reserved` 2,796 MB。
- 兩首都做完要 107.9 秒，依序跑是 105.8 秒：同時跑沒有變快，每首各慢約一倍，和 2.3.1 在 8 GB 卡上看到的一樣。

**顯示卡計數器不準**：`gpu_watch.ps1` 讀到的 `GPU Process Memory` 專用記憶體峰值：
- 分軌那個行程 1,515 MB，引擎使用率峰值 7%；同時分離時每個行程 1,683～1,722 MB、19～20%。可是同時分離時 torch 自己記的保留量是 2,796 MB。
- crepe 的行程是 2,043 MB、90%。

看起來 Windows 的計數器沒有完整算到 HIP 的配置與運算，ROCm 的記憶體以 torch 的統計為準。

### 5.4 P3：CTranslate2 ROCm（2026-12-08，已完成）

**下載與安裝**：`rocm-python-wheels-Windows.zip`（OpenNMT/CTranslate2 v4.9.2 release，193,976,433 位元組）下載到 `D:\tmp\amd2\dl-ct2`。sha256 `7fcd6710…cd46b7c` 和 GitHub 列的相同。
- zip 裡是 cp39～cp315（含 cp314t、cp315t）的 `ctranslate2-4.9.2` wheel。cp311 那個是 21,887,133 位元組，裝完 118 MB。
- wheel 只附 `ctranslate2.dll` 和 `libiomp5md.dll`，HIP 和 hipBLAS 用環境裡的。它是用 ROCm 10.0.0 建的（`prepare_build_environment_windows_rocm.sh`），配 P1 的 ROCm 10.2.0 可以載入，沒有遇到 issue #2016 的 `hipblas.dll` 問題。
- 用 `pip install --no-deps --target D:\tmp\amd2\ct2-rocm` 裝在另外的資料夾，`py-rocm` 原本的 4.8.2 不動，量測腳本用 `sys.path.insert` 指過去。嵌入式 Python 的 `._pth` 不認 `PYTHONPATH`，第一次試的時候載到的還是 4.8.2。

**載入**：
- 先 `import torch` 再載 `ctranslate2`：`get_cuda_device_count()` 是 2，支援的 compute type 有 float16、bfloat16、int8 系列。
- 沒有先載 torch：`FileNotFoundError: Could not find module '...\ctranslate2.dll' (or one of its dependencies)`。HIP 的 DLL 要靠 torch 的 `rocm_sdk` 放進搜尋路徑，和 `_whisper_model` 先 `import torch` 的順序相同。
- `installer.py` 第 681 行的模型檢查只 import `faster_whisper.utils`、沒有先載 torch，換成 ROCm 版後會失敗。

**`CT2_CUDA_ALLOCATOR=cuda_malloc_async`**（`gpu_worker.serve` 會設）：ROCm 版載入模型時丟 `RuntimeError: The asynchronous CUDA allocator requires CUDA >= 11.2`。`_whisper_model` 接著改用 CPU，而改用 CPU 時整個行程當掉（見下面的 OpenMP）。ROCm 時要改設 `cub_caching`（CTranslate2 的預設）或不設。下面的顯示卡數字都是 `cub_caching`。

**辨識**（`p3_whisper.py`：用 worktree 的 `gpu_worker.t_whisper`，參數同 app，語言自動。輸入是 `8810054` 數值基準的主唱軌，16 kHz 單聲道）：

| 歌 | 現在的 CPU（4.8.2，`D:\tmp\leihu-dml`） | ROCm 顯示卡第 1 次 | 第 2 次 |
|---|---|---|---|
| real01（中文） | 69.2 秒（偵測語言 5.9 秒） | 9.3 秒 | 7.1 秒 |
| real02（英文） | 37.7 秒（5.7 秒） | 4.8 秒 | 4.7 秒 |

- 快約 7.5～8 倍。同一個行程跑兩次，字和時間逐位元相同。
- 和 CPU 比：
  - real01：366 個字裡有 2 個詞不同（`无话`→`捂唤`、`实陷`→`设想`），時間最多差 1.06 秒，超過 0.1 秒的有 5 個字。
  - real02：151 個字裡有 1 個不同（`silhouette`→`silhouetto`），時間最多差 0.12 秒。
  - 不是一邊比較準：兩首的差異都落在本來就容易辨識錯的地方。
- 顯示卡記憶體沒有量：CTranslate2 沒有 torch 的統計，Windows 的計數器也不準（第 5.3 節）。

**OpenMP 衝突（P1 本身就會撞到）**：
- ROCm 版 torch 帶 `torch\lib\libomp140.x86_64.dll`（LLVM 的 OpenMP）。CTranslate2 的 wheel（現在的 4.8.2 和 ROCm 版 4.9.2 都是）帶 `libiomp5md.dll`（Intel 的 OpenMP）。
- 同一個行程載過 torch 之後，CTranslate2 只要走 CPU，就會在初始化時中止整個行程（exit 3）：`OMP: Error #15: Initializing libiomp5md.dll, but found libomp140.x86_64.dll already initialized.`
- 觸發條件：只要 `import torch` 就會，不用跑任何 torch 運算；不載 torch 就可以跑（`p3_omp.py`，real01 第 60～90 秒）。
- **只換 ROCm 版 torch、不做 P3 時，現在 AMD 走 CPU 的歌詞辨識會全部失敗**（`py-rocm` 加原本的 4.8.2：real01 一樣 exit 3）。做 P3 之後，顯示卡跑不了而改用 CPU 的退回路徑也一樣會當掉。顯示卡處理程式當掉後改交給 CPU 處理程式（`CPU_POOL`），也是同一套環境、同樣會先載 torch。
- 設 `KMP_DUPLICATE_LIB_OK=TRUE` 可以跑：`py-rocm` 加 4.8.2 在 CPU 上辨識 real01、real02，結果和 `D:\tmp\leihu-dml` 的現在的 CPU **逐位元相同**（68.0、37.2 秒）。不過 Intel 的訊息自己說這是「不安全、不受支援」的做法，可能當掉或默默算錯。只驗了這兩首。

**不載 torch 的行程**（2026-12-08，審查建議先驗）：
- `libomp140.x86_64.dll` 只在 `torch\lib`；`rocm_sdk` 的 DLL 在 `_rocm_sdk_core\bin`（`amdhip64_7.dll`）和 `_rocm_sdk_libraries\bin`（`hipblas.dll`、`rocblas.dll`），那兩處沒有 OpenMP。
- 不 `import torch`、只用 `os.add_dll_directory` 加這兩個資料夾，ROCm 版 4.9.2 就載得起來（`p3_notorch.py`，real01 第 60～90 秒）。CPU、顯示卡、`CUDA_VISIBLE_DEVICES=-1` 的 CPU 三種都跑完，沒有 OMP #15，辨識出的字三者相同。
- 用 `EnumProcessModules` 看行程載入的 DLL：只有 `libiomp5md.dll`，沒有 `libomp140`，也沒有 torch 的 DLL。
- 用 app 的流程驗整首（`p3_whisper.py` 加 `P3_NOTORCH=1`：擋掉 `import torch`，`_whisper_model` 的 `try` 會略過，再自己加上面兩個 DLL 資料夾，並設 `CUDA_VISIBLE_DEVICES=-1`）：
  - 字和現在的 4.8.2 CPU 完全相同，時間最多差 0.02 秒。
  - 但 ROCm 版走 CPU 很慢：real02 連續量兩輪，4.8.2 是 40.1／39.8 秒，ROCm 版 4.9.2 是 182.1／169.9 秒，慢約 4 倍。原因沒有查（可能是 ROCm 版建置時沒有用 MKL）。
  - 前一輪 real01、real02 是 114.7、54.3 秒，CPU 計時起伏很大。
- 不載 torch 的行程裡，現在的 4.8.2 可以正常跑（`p3_omp.py` 的 `none`）。
- 量 P3 時發現另一個 MCP 伺服器的 python 行程從 2026-12-06 起一直佔滿一個 CPU 核心（不是量測開的，沒有動它）。P0～P3 的 CPU 計時都是在這個情況下量的。

### 5.5 量完的判斷

- **ROCm 版 torch 有一個必須先解決的問題：OpenMP 衝突**（第 5.4 節）。不解決的話，換成 ROCm 版 torch 後歌詞辨識只要走 CPU 就會讓處理程式當掉。建議的做法（2026-12-08 審查與驗證）：
  - 平常走 P3：歌詞辨識在顯示卡子程式（已經載了 torch）裡用 ROCm 版 CTranslate2。
  - 要用 CPU 辨識時（顯示卡失敗的退回、`CPU_POOL`、數值基準的 `--device=cpu`），改送到**不載 torch 的專用子程式**，用一般的 CTranslate2 4.8.2。這個子程式不會載 `libomp140`，也就沒有衝突；用 4.8.2 是因為 ROCm 版走 CPU 慢約 4 倍。
  - 所以 ROCm 版 CTranslate2 要裝在另外的資料夾（同量測時的 `--target`），只有顯示卡子程式把它放到 `sys.path` 前面；`site-packages` 裡留 4.8.2。
  - `CPU_POOL` 啟動時會 `import torch`，而且同一個行程也跑分軌、旋律，所以不能直接在 `CPU_POOL` 裡辨識。
  - 備案：`KMP_DUPLICATE_LIB_OK=TRUE`（兩首結果和現在相同，但不受支援），只在專用子程式做不出來時才用。

  實作計畫要把「ROCm 環境裡 CPU 歌詞辨識」列進驗收。
- **高品質分軌（P1）可行**：第 4 節「P1 全部能跑」那一列成立。ROCm 版 torch 不用改程式就走進高品質分支，autocast 開一首 45～62 秒，同一版跑兩次逐位元相同，`CUDA_VISIBLE_DEVICES=-1` 遮得掉顯示卡。下一步是寫實作計畫（實驗開關，偵測到支援的 AMD 顯示卡才裝 ROCm 版 torch）。量到的事項要涵蓋：
  - `leihu/directml.py` 的 `providers()` 要認 `None`（不然 ROCm 下標準 `.onnx` 一律 CPU）。
  - `parallel_ok()`：ROCm 上兩首同時分離沒有變快，建議 ROCm 時不開，或維持預設不勾。
  - autocast：real02 的 karaoke 有一段 fp16 分錯邊，對旋律的影響很小（見上）。可以照 NVIDIA 一樣開著；也可以只在 ROCm 的 karaoke 那一步關掉，一首多約 17～24 秒。要先試聽再決定（第 7 節第 4 項）。
  - 安裝程式：判斷 gfx 架構、選 `device-gfx*`。AMD 索引沒有 sha256，要 fork 自己釘（O13）。ROCm 套件用 `--no-deps`，避免從 AMD 的鏡像拉一般套件。下載約 1.62 GB，安裝後多約 4.1 GB。
  - 暖機：每個顯示卡子程式第一次跑 crepe 多約 27 秒（分軌有沒有同樣的暖機沒有分開量）。子程式閒置 30 秒就結束（`gpu_worker.IDLE_EXIT`），錄音評分也是送給顯示卡子程式（`track_pitch(..., strict=True)` → `G.call("pitch", ...)`）。所以唱完一首再評分，很可能每次都開新子程式、多等這段暖機。要評估的做法：
    - 延長閒置時間。
    - 把最後一批補到固定大小，避免換卷積形狀；量測時每首的第 1 次都比較慢，原因沒有查證。
    - 短錄音改走 CPU 或 DirectML。
    - 評分前先叫子程式暖機。
  - 多張顯示卡：`t_probe`、`cuda_ok()` 的小運算、旋律分析的裝置都寫死 device 0（`get_device_*(0)`、`cuda:0`）。這台的 device 0 剛好是 RX 9070 XT，內顯是 1；別台的 device 0 可能是內顯。要決定怎麼選卡（例如在顯示卡子程式設 `HIP_VISIBLE_DEVICES`），並列進確認清單。
  - 每次分軌都會出現 `preload_dlls` 警告，要決定要不要壓掉。
  - 顯示卡忙碌判斷靠 `nvidia-smi`，AMD 上讀不到（第 2.1 節），要決定要不要補。
- **旋律**：ROCm 版 torch 直接讓 torchcrepe `full` 在顯示卡上跑，和 CPU 的差距可以忽略，熱的時候和 P2 一樣快。所以 P2 的 ONNX 路線先不做，留給 ROCm 不支援的卡（RDNA2 以前、Intel 內顯）再評估。當初 P2 的判斷：DirectML 跑 `full` 和 CPU 的 torchcrepe `full` 逐位元相同（關掉 dither），每首 16～24 秒，不用換 PyTorch、不用另外下載模型。如果之後要做，實作計畫要涵蓋：
  - session 釋放：`gpu_worker._cleanup()` 現在只清 `torchcrepe.infer.model`，要一併刪掉 ONNX Runtime 的 session；量測時沒清，整個行程的專用記憶體峰值到 1990 MB。
  - 匯出檔：放在 `MODELS` 底下時要加鎖、先寫暫存檔再改名（兩首同時分析旋律時不會互寫壞檔）；檔名或旁邊的紀錄帶 torchcrepe 版本與權重的 sha256，升級後不會沿用舊檔。也可以考慮不在使用者電腦上匯出，改成隨安裝檔附上匯出好的檔案並核對 sha256。
  - 相依套件：`torch.onnx.export(..., dynamo=False)` 在 `D:\tmp\leihu-dml` 可以跑；要確認乾淨的安裝環境（`requirements-win.txt`）不需要額外的套件（例如 `onnx`）。
- **P4**（RoFormer ONNX）：P1 可行，不做。
- **歌詞辨識（P3）可行**：ROCm 版 CTranslate2 4.9.2 配 P1 的環境，在顯示卡上快約 7.5～8 倍，跑兩次逐位元相同，和 CPU 只差幾個詞。它和 P1 綁在一起：要靠 ROCm 版 torch 提供 HIP 的 DLL，也一樣有 OpenMP 衝突。所以第 4 節「P3 可以，單獨做成開關」那一列不成立，改成和 P1 一起做。實作計畫要涵蓋：
  - ROCm 時 `CT2_CUDA_ALLOCATOR` 不能設 `cuda_malloc_async`。
  - 載入 `ctranslate2`／`faster_whisper` 前一定要先 `import torch`，包括 `installer.py` 第 681 行的模型檢查。
  - 安裝：wheel 不在 PyPI，要從 GitHub release 的 zip 取出 cp311 那個。fork 釘 zip 或 wheel 的 sha256（O13）；zip 194 MB，wheel 只有 21.9 MB，可以考慮 fork 自己轉存 wheel。ROCm 版 4.9.2 裝在另外的資料夾，`site-packages` 留 4.8.2（第 5.5 節第一項）；faster-whisper 1.2.1 配 4.9.2 在這兩首上沒有問題。
  - 同一個行程裡的 CPU 退回：顯示卡辨識失敗時，現在會在**同一個行程**裡直接改用 `WhisperModel(..., device="cpu")`，ROCm 的顯示卡子程式已經載過 torch，這樣退回一樣會撞 OMP #15。這樣的地方有三處：
    - `_whisper_model` 試算失敗、載入失敗後的 `device="cpu", compute_type="int8"`（`pipeline.py` 第 1367 行）。
    - `t_whisper` 辨識時 `RuntimeError` 的重跑（`gpu_worker.py` 第 305 行）。
    - 省記憶體模式的 CPU int8：`get_cuda_device_count()` 在 ROCm 版是 2，平常不會走到；ROCm 版沒有載入時就會走到。

    ROCm 時這些都要改成丟錯回主程式，由主程式改派給不載 torch 的 CPU 辨識子程式（2026-12-08 審查）。
  - 顯示卡記憶體要另外找方法量（例如 `hipMemGetInfo`），才能判斷和分軌、旋律同時用顯示卡時夠不夠。

## 6. 風險

- **只有一張卡**：只能在 RX 9070 XT（gfx1201）上量。RDNA3、RDNA2 的卡、其他驅動版本沒辦法驗證；ROCm 的支援清單本來就不含 RDNA2 以前的卡。
- **頻道還很新**：PyTorch ROCm 用的是 `whl-next`，版本變得快、驅動要求高（Adrenalin 26.11.2）。使用者的驅動舊一點就可能不能用，安裝程式要能退回現在的做法。
- **安裝大小與時間**：P1 量到 gfx1201 要下載約 1.62 GB，裝完 `site-packages` 多約 4.1 GB（第 5.3 節），和 CUDA 版同一個量級。其他 gfx 架構的顯示卡套件大小沒有量。
- **同步成本**：`gpu_worker.py`、`installer.py`、`pipeline.py` 都是上游的檔案。改動盡量放在 fork 自己的檔案（`leihu/core/separation.py` 等），上游檔只留一行呼叫。
- **DirectML 前景**：DirectML 進入維護模式。P2、P4 走的 DirectML 之後可能要換成 Windows ML，第 8 批的開關也一樣。

## 7. 要你決定的

1. **P2、P0 先做**（建議，P2 先）：只用已安裝的套件；P0 另外要下載 MelBand RoFormer karaoke（913 MB，練唱台有 NVIDIA 時本來就會從同樣的來源下載，核對 sha256）。量完就知道 CPU 跑高品質要多久、CREPE ONNX 可不可行。
2. **P1、P3 的下載**：P1 要從 AMD 官方的 `stable.repo.amd.com` 下載 ROCm 版 PyTorch，P3 要從 OpenNMT 官方 GitHub release 下載約 185 MB 的 zip。做到那一步時，我會先列出檔名、來源、大小再問你。
   - P1 的檔案（2026-12-08 讀 `https://stable.repo.amd.com/rocm/whl-next/` 的索引與 HEAD，沒有下載）：`torch-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（117,599,396 位元組）、`torchvision-0.29.2+rocm10.2.0-py3-none-win_amd64.whl`（860,424）、`torchaudio-2.11.1+rocm10.2.0-py3-none-win_amd64.whl`（2,097,480）、`amd_torch_device_gfx1201-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（50,744,361）、`amd_torch_device_gfx12_0-2.15.0+rocm10.2.0-cp311-cp311-win_amd64.whl`（171,974,544），合計約 343 MB；pip 解析時可能再拉 ROCm 執行環境的套件（索引沒有提供套件的中繼資料，要裝的時候才知道）。實際下載（2026-12-08，使用者同意後）：連同 `rocm_sdk_*` 等共 22 個檔案、1,651,079,265 位元組，清單見第 5.3 節。
   - **索引沒有檢查碼**：連結後面沒有 `#sha256=`。安裝程式現在規定 PyTorch 的 wheel 一定要有檢查碼才裝（O13，`installer.py` 的 `NoChecksum`），所以就算 P1 可行，正式安裝也要另外想辦法核對（例如 fork 自己釘 sha256）。實驗用的暫存環境不受影響。
3. **驅動**：~~P1 可能要先更新 Adrenalin~~ 不用：開發機是 Adrenalin 26.11.2（登錄檔 `HKLM\SOFTWARE\ATI Technologies\Install` 的 `ExternalReleaseVersion`，2026-12-08 查），正好是 ROCm 10.2.0 相容表列的版本。
4. **ROCm 的 karaoke 要不要開 autocast**：real02 在 autocast 開時有約 10 秒的聲音在主唱和合音之間分錯邊（第 5.3 節），旋律幾乎不受影響。先聽 `D:\tmp\amd2\p1\clip-real02-lead-ac0-132s.wav`（autocast 關）和 `clip-real02-lead-ac1-132s.wav`（開），聽不出差別就照 NVIDIA 一樣開著；聽得出來就只在 ROCm 的 karaoke 那一步關掉（一首多約 17～24 秒）。**決定（2026-12-08）**：試聽聽不出差別，karaoke 照樣開 autocast。
5. **下一步**：P0～P3 都量完了（P3 的 zip 2026-12-08 經使用者同意下載）。下一步是寫 PyTorch ROCm＋CTranslate2 ROCm 的實作計畫（第 5.5 節），OpenMP 衝突照第 5.5 節的做法（CPU 辨識改在不載 torch 的子程式）。**已寫成 `batch8c-plan.md` 並實作**（2026-12-08，`b87a218`、`173be3f`）。
