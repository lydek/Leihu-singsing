# 雷虎練唱台 Fork

這是[雷虎練唱台](https://github.com/LeihuTW/Leihu-singsing)（雷虎肯茲 Leihustore 製作）的修改版，不是原版。功能和預設值與原版不同的地方，見各版本的 [release 說明](../../releases)。

在自己電腦上跑的 Windows 練歌工具。匯入一首歌（音訊檔或 YouTube 網址），它會：

- 用 AI 模型把歌拆成**主唱、合音、伴奏**三軌（有顯示卡時用高品質 Roformer 模型）
- 分析主唱的**旋律**，可切換「原聲曲線」或「音符區塊」顯示
- 到 LRCLIB、網易雲、酷狗**搜尋歌詞**並套用相符的版本，也可以匯入 LRC／SRT／TXT 歌詞檔；沒有時間的歌詞可以**自動對齊**到每個字
- 找不到歌詞時可以用 Whisper **辨識歌詞**，中文轉成台灣繁體（匯入時自動辨識預設關閉）
- **升降 KEY、調整速度**練唱（用所有 CPU 核心轉換）；唱的時候會依你的音域**建議適合的 KEY**
- 可以關掉旋律只看歌詞（五行）；也有給 OBS 用的**去背直播歌詞**畫面，跟著播放同步上色
- 開麥克風時即時顯示你的音高，有音量表、增益與自動調整、防爆音；錄音後在本機**自動評分**，標出最需要練的句子
- 把你的錄音和合音、伴奏混音後**匯出 MP3／WAV、直式影片（旋律線條＋歌詞）或成績卡圖片**，一鍵開啟 FB、IG、X、Threads 分享
- 播放時自動**音量標準化**（LUFS），每首歌差不多大聲
- **批次加入**：多個 YouTube 網址、歌單網址、「歌手 歌名」搜尋或 Excel／CSV 歌單，依序排隊下載處理，可調整順序
- 歌曲庫可自訂分類（例如中文歌、日文歌）並用關鍵字搜尋

歌曲處理都在本機完成（有 NVIDIA 或支援的 AMD 顯示卡時用顯示卡加速）。只有兩個功能會連網使用 Claude，而且需要自己的 Anthropic API 金鑰：「Claude 精準對齊歌詞」和「練習建議」。

## 安裝

到 [Releases](../../releases) 下載最新版的 `LeihuLiantai-<版本>-Setup.exe`（雷虎練唱台安裝檔），雙擊安裝。安裝程式會自動：

1. 下載內嵌版 Python 3.11（不影響電腦上原本的 Python）
2. 偵測顯示卡，安裝對應的 PyTorch（NVIDIA 的 CUDA 12.8／12.6、AMD 的 ROCm，或 CPU 版）
3. 下載分離與辨識模型（約 2 GB；顯示卡記憶體 6 GB 以上時，可以選擇先多下載約 1.5 GB 的高品質分離模型）
4. 建立桌面與開始選單捷徑

安裝視窗會顯示總進度和下載速度。第一次安裝需要連網，約 15–40 分鐘，之後可以離線使用。安裝中斷時重新執行安裝檔即可，會接著下載並自動修復不完整的檔案。裝好後，詳細操作見開始功能表的「使用說明」。

系統需求：Windows 10/11 64 位元、約 8 GB 磁碟空間；建議 NVIDIA 顯示卡（驅動支援 CUDA 12.6 以上），或 Radeon RX 7000、9000 系列等支援的 AMD 獨立顯示卡。

## 從原始碼建置安裝檔

需要 [NSIS](https://nsis.sourceforge.io/) 和 [Node.js](https://nodejs.org/) 24（建置介面用，安裝的人不需要）：

```sh
sh installer/build.sh
```

產生的安裝檔在 `installer/out/`。

## 檔案結構

| 檔案 | 用途 |
| --- | --- |
| `app.py` | 本機伺服器的入口（建立 app、啟動背景工作） |
| `leihu/web/` | 本機伺服器的路由（Flask Blueprint，依功能分檔）與共用狀態 |
| `desktop.py` | 桌面視窗（pywebview），伺服器在另一個行程執行 |
| `pipeline.py` | 分軌、音高、歌詞辨識、線上歌詞搜尋、歌曲庫 |
| `leihu/core/` | `pipeline.py` 拆出來的部分：處理佇列、分離、旋律、歌詞、對齊、下載、批次匯入 |
| `gpu_worker.py` | 模型推論的子程式（顯示卡、CPU），伺服器本身不載入 PyTorch |
| `mms_align.py` | 歌詞強制對齊（Meta MMS） |
| `leihu/pitch.py`、`leihu/lyrics_text.py` | 音高曲線後處理；LRC／SRT 轉換、歌詞清理與比對（`pipeline.py` 轉出同樣的名稱） |
| `leihu/audio_io.py`、`leihu/sound.py` | 讀取、轉換音訊檔 |
| `leihu/rocm.py`、`leihu/rocm_install.py`、`leihu/directml.py` | AMD 顯示卡加速（ROCm）和它的安裝；DirectML（實驗，預設關閉） |
| `claude_api.py` | 呼叫 Claude 並記錄 token 用量與費用 |
| `share.py` | 錄音混音、匯出音訊、直式影片與成績卡 |
| `score_sheet.py` | 旋律譜 |
| `exporter.py` | 匯出歌單、歌曲庫清單 |
| `hotkeys.py` | 全域快捷鍵 |
| `installer.py` | 安裝時偵測顯示卡、安裝套件、下載模型 |
| `setup/install.ps1` | 安裝檔呼叫的 PowerShell 安裝腳本 |
| `installer/leihu.nsi` | NSIS 安裝檔腳本 |
| `frontend/` | 介面（Vue 3 + TypeScript），建置到 `static/v2` |
| `static/` | 共用樣式、使用說明、直播歌詞頁、歌單範本、圖示和字型 |

API 金鑰、歌曲庫、用量紀錄都存在安裝資料夾裡的 `config.json`、`library/`、`usage.json`，不會被提交到這個 repo（見 `.gitignore`）。

## 使用的開源專案

[audio-separator](https://github.com/nomadkaraoke/python-audio-separator)（UVR MDX-Net 模型）、[anvuew BS-RoFormer](https://huggingface.co/anvuew/BS-RoFormer)（可選的人聲分離模型，GPL-3.0）、[urktv-pitch](https://huggingface.co/urktv/urktv-pitch)（可選的旋律分析模型，微調自 [FCPE](https://github.com/CNChTu/FCPE)，MIT）、[torchcrepe](https://github.com/maxrporter/torchcrepe)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper)、[Meta MMS](https://github.com/facebookresearch/fairseq/tree/main/examples/mms)（歌詞強制對齊模型，CC BY-NC 4.0，只能非商業使用）、[OpenCC](https://github.com/BYVoid/OpenCC)、[taibun](https://github.com/andreihar/taibun)（字典資料來自 [ChhoeTaigi](https://github.com/ChhoeTaigi/ChhoeTaigiDatabase)，CC BY-SA 4.0）、[pypinyin](https://github.com/mozillazg/python-pinyin)、[SudachiPy](https://github.com/WorksApplications/SudachiPy)、[pedalboard](https://github.com/spotify/pedalboard)、[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[pywebview](https://github.com/r0x0r/pywebview)、[Vue](https://github.com/vuejs/core)、[jf open 粉圓](https://github.com/justfont/open-huninn-font)（字型，SIL OFL 1.1）、[LRCLIB](https://lrclib.net/)。

## 授權

雷虎練唱台 © 2026 雷虎肯茲（Leihustore），原作在 https://github.com/LeihuTW/Leihu-singsing 。這個 Fork 沿用同一份授權，授權條款見 [LICENSE.md](LICENSE.md)（PolyForm Noncommercial 1.0.0，加上作者的附加許可）：

- **可以**：個人練唱、學習，以及實況直播使用（包含有訂閱、贊助收入的實況）
- **可以**：修改並免費分享原版或修改版，但須註明來源（雷虎練唱台／雷虎肯茲 Leihustore，附上原作網址 https://github.com/LeihuTW/Leihu-singsing ）並保留 LICENSE.md
- **不可以**：把本工具或修改後的版本打包販售、收費散布，或做成付費商品、付費服務

本工具使用 AI 開發，並調度多項 AI 工具協作，可能發生不明狀況。免費提供，安裝或使用即視同同意：使用過程中發生的任何狀況與損害由使用者自行承擔，開發者不負損害賠償責任。

使用的第三方套件和模型各有自己的授權。匯入的歌曲與歌詞版權屬於原權利人，請只匯入你有權使用的音樂。
