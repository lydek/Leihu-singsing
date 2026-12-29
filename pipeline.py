"""練唱台：音訊處理流程。

每首歌存在 library/<id>/：
  original.*        還沒匯入的原始檔
  source.*          匯入後保留的原檔（YouTube、MP3 等壓縮過的），重新分離時才解碼；這時沒有 mix
  mix.flac          44.1kHz 立體聲（舊版是 .wav，照樣讀得到）：以前的歌，和匯入 WAV、FLAC 的歌
  lead.flac         主唱
  back.flac         合音
  inst.flac         伴奏
  pitch.json        主唱音高曲線與音符
  lyrics.lrc        歌詞（含時間）
  v2_k+2_s100/      移調／變速後的分軌快取
  takes/            你的錄音與評分
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import numpy as np
from leihu import sound as sf   # fork：讀檔前先看格式，其他和 soundfile 一樣

# 不常改的純運算搬到 leihu/（E 組步驟 4）；這裡轉出同樣的名稱，P.<名稱> 和 gpu_worker 的用法不變
from leihu.lyrics_text import (  # noqa: F401
    _CREDIT,
    _NOISE,
    LRC_HEAD,
    _norm,
    align_to_recognized,
    clean_lrc,
    fmt_lrc_time,
    half_width_times,
    lrc_times,
    lyric_queries,
    parse_lrc,
    similarity,
    srt_to_lrc,
    to_lrc,
    to_simplified,
)
from leihu.pitch import (  # noqa: F401
    HOP,
    HOP_S,
    PITCH_SR,
    bridge_gaps,
    clean_pitch,
    decode_salience,
    fix_octaves,
    grow_voiced,
    octave_low_score,
    segment_notes,
    trim_glides,
)

APP_NAME = "雷虎練唱台"
ROOT = Path(__file__).resolve().parent
PARTS_DIR = ROOT / "leihu" / "core"   # fork（拆檔）：分出去的檔案
_PARTS: list[str] = []                # 已載入的分出去的檔案（依載入順序）


def _load_part(name: str) -> None:
    """fork（拆檔）：把 PARTS_DIR/<name>.py 載入這個模組的命名空間，等於那段程式
    寫在呼叫的位置：P.<名稱> 是同一個物件，測試的替換、global 重新指派照常有效。呼叫要放在那段程式原本的位置
    （模組層級有載入時就執行的敘述）。__future__ 的 annotations 明確指定、不靠繼承，型別註記和原本一樣不在載入時執行。"""
    import __future__

    p = PARTS_DIR / f"{name}.py"
    code = compile(p.read_bytes(), str(p), "exec",   # 給 bytes：和 import 一樣處理 BOM、編碼宣告
                   flags=__future__.annotations.compiler_flag, dont_inherit=True)
    exec(code, globals())   # noqa: S102  內容是 repo 裡的程式，和寫在這裡相同
    _PARTS.append(name)

# S28：使用者資料（歌曲庫、設定、用量、歌單、logs）的根目錄。測試用 LIANTAI_DATA 指到暫存資料夾；沒設時就是程式資料夾。
# 給測試用：桌面版也讀得到，但 logs/desktop.log、logs/app.log、.webview 仍在程式資料夾；安裝程式不支援。相對路徑先轉成絕對路徑寫回環境變數，
# gpu_worker 子程式（cwd 是 ROOT）繼承後才會指到同一個地方
for _k in ("LIANTAI_DATA", "LIANTAI_DOWNLOADS"):
    if os.environ.get(_k):
        os.environ[_k] = str(Path(os.environ[_k]).resolve())
DATA = Path(os.environ["LIANTAI_DATA"]) if os.environ.get("LIANTAI_DATA") else ROOT
if DATA != ROOT:
    DATA.mkdir(parents=True, exist_ok=True)  # 指到還不存在的資料夾也能啟動
LIB = DATA / "library"
MODELS = ROOT / "models"
CONFIG_PATH = DATA / "config.json"
# S28：測試與契約快照用，沒設時和原本相同。NO_BACKGROUND：不跑啟動時的背景工作、不在背景下載高品質模型、
# 不裝套件、不升級 yt-dlp、不在背景探測顯示卡（佇列工作裡的模型下載由 NO_JOBS 一起關掉）；
# NO_JOBS：佇列只排隊不執行；NO_SPAWN：不開瀏覽器、檔案總管、安裝檔，改記到 DATA/spawn.log
NO_BACKGROUND = os.environ.get("LIANTAI_NO_BACKGROUND") == "1"
NO_JOBS = os.environ.get("LIANTAI_NO_JOBS") == "1"
NO_SPAWN = os.environ.get("LIANTAI_NO_SPAWN") == "1"
DEFAULT_LIB, DEFAULT_MODELS = LIB, MODELS


_CONFIG_SEEN: dict = {}   # fork：設定檔路徑 → 上次讀到、存進去的內容
_SEEN_LOCK = threading.Lock()
CONFIG_WAIT = 60.0   # 秒。桌面版等伺服器、等顯示卡處理程式都是 90 秒，要比它們短


def _config_text() -> str:
    """fork：設定檔暫時讀不到（防毒、備份程式鎖住）：用上次的內容，不要突然變回預設值、換了歌曲庫位置。
    啟動時還沒讀到過：等到讀得到，一直讀不到就不啟動。拿預設值跑的話，存設定會蓋掉金鑰和歌曲庫位置，背景工作會去動預設位置的歌曲庫。
    下面載入模組時就讀一次，所以之後一定有上次的內容。"""
    end = time.monotonic() + CONFIG_WAIT
    while True:
        seen = _CONFIG_SEEN.get(CONFIG_PATH)
        try:
            text = CONFIG_PATH.read_text("utf-8")
        except FileNotFoundError:
            with _SEEN_LOCK:
                _CONFIG_SEEN.setdefault(CONFIG_PATH, "{}")
            return "{}"
        except OSError as e:
            if seen is not None:
                return _CONFIG_SEEN[CONFIG_PATH]
            if time.monotonic() >= end:
                raise SystemExit(f"設定檔 {CONFIG_PATH} 一直讀不到，沒有啟動（{e}）。可能被防毒或備份程式鎖住：稍後再開一次") from e
            time.sleep(0.2)
            continue
        with _SEEN_LOCK:
            if _CONFIG_SEEN.get(CONFIG_PATH) is seen:   # 讀的時候剛好存了新的：讀到的可能是舊的，不要蓋掉
                _CONFIG_SEEN[CONFIG_PATH] = text
        return text


def _apply_storage() -> None:
    """2.3.0：歌曲庫、模型可以搬到別的位置（設定裡的 library_dir／models_dir；空的＝程式資料夾裡）。"""
    global LIB, MODELS
    try:
        c = json.loads(_config_text())
    except Exception:
        c = {}
    if not isinstance(c, dict):   # 手改成 [] 或 null：模組載入時就丟例外，伺服器起不來、也進不了設定修正
        c = {}
    LIB = Path(c["library_dir"]) if isinstance(c.get("library_dir"), str) and c["library_dir"] else DEFAULT_LIB
    MODELS = Path(c["models_dir"]) if isinstance(c.get("models_dir"), str) and c["models_dir"] else DEFAULT_MODELS


_apply_storage()


def library_ready() -> bool:
    """fork：歌曲庫的資料夾現在讀得到。不用 Path.is_dir()、exists()：BitLocker 還沒解鎖、外接硬碟讀寫出錯時會丟例外。"""
    return os.path.isdir(LIB)


def ensure_lib() -> None:
    """寫進歌曲庫前確認資料夾在。預設位置不在就建；自訂位置（例如外接硬碟）不在就報錯，
    不悄悄建出空的歌曲庫，設定畫面的 library_missing 會提示接上磁碟或換位置。"""
    if library_ready():
        return
    if LIB != DEFAULT_LIB:
        raise UserError(_lib_missing())
    LIB.mkdir(parents=True, exist_ok=True)


def _lib_missing() -> str:
    return f"找不到歌曲庫資料夾 {LIB}：外接硬碟請先接上，或到設定換位置"


def spawned(kind: str, target: str) -> bool:
    """LIANTAI_NO_SPAWN=1 時，把要開的外部程式記到 DATA/spawn.log 並回傳 True，呼叫端就不真的開。"""
    if not NO_SPAWN:
        return False
    with open(DATA / "spawn.log", "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": kind, "target": target}, ensure_ascii=False) + "\n")
    return True

SR = 44100
STEMS = ("lead", "back", "inst")

DEFAULT_CONFIG = {
    "separation_model": "UVR-MDX-NET-Inst_HQ_3.onnx",
    "hq_vocal_model": "ep317",   # fork：高品質人聲分離用哪個模型：ep317（BS-Roformer）；anvuew（較小、較快）；average（兩個平均，較乾淨較慢），見 leihu/core/separation.py 的 HQ_VOCALS
    "vocal_quality": "auto",   # 人聲／伴奏分離：有顯示卡用高品質（BS-Roformer，乾淨很多但慢一倍）。使用者不能選（load_config 一律改成 auto）；standard、high 只給程式內部覆寫
    "pause_while_streaming": True,   # 偵測到直播軟體（OBS、VTube Studio…）或直播模式開著時，暫停背景的分離、辨識
    "parallel_separation": False,
    "low_memory": False,   # fork：省記憶體模式：分離時 ONNX Runtime 不留記憶體池；沒有 NVIDIA 時歌詞辨識用 int8
    "compress_stems": False,   # fork：新歌的主唱、合音、伴奏降位元再存 FLAC（檔案約小四成，有損）；舊歌不受影響（_new_mark）
    "yt_enabled": False,     # 2.3.1：YouTube 下載與歌單批次匯入預設隱藏；點左上標題五下開啟後一直保持開啟（更新也不會關）
    "queue_paused": False,   # 2.1.1：使用者按了「全部暫停」（重開程式後仍維持暫停）   # 2.1.1：沒在直播時兩首同時分離（顯示卡記憶體 10 GB 以上建議）
    "streaming_apps": ["obs64.exe", "obs32.exe", "VTube Studio.exe", "Streamlabs OBS.exe", "XSplit.Core.exe", "vMix64.exe"],
    "karaoke_model": "UVR_MDXNET_KARA_2.onnx",
    "karaoke_quality": "auto",   # 主唱／合音分離（Roformer），同 vocal_quality
    "karaoke_overlap": 2,
    "auto_fine": True,   # 合音多的歌，處理完自動排一次最精細的主唱分離（排在佇列最後）   # 高品質主唱分離的重疊次數：2＝快（建議），4＝模型預設、約慢一倍
    "whisper_model": "large-v3-turbo",
    "lyrics_language": "",   # 空字串＝自動判斷
    "convert_to_taiwan": True,
    "auto_recognize_lyrics": False,
    "lyrics_netease": True,   # fork：線上歌詞也到網易雲音樂找；關掉就完全不連（LRCLIB 一直都找）
    "lyrics_kugou": True,   # fork：同上，酷狗音樂
    "global_hotkeys": True,   # 1.7：Ctrl+Alt 全域快捷鍵（重開練唱台後生效）   # 匯入時自動辨識歌詞（關閉時直接套用線上搜尋到的第一個版本）
    "audio_out": "",   # 音樂輸出裝置名稱；空字串＝系統預設
    "monitor_out": "",   # 「原唱只給我聽」時，自己聽的裝置（耳機）名稱
    "font": "huninn",   # 介面與歌詞字體：huninn（內建 jf open 粉圓）／kai（楷書）／sans（黑體）
    "pitch_model": "auto",   # 旋律分析：auto：CREPE（有顯示卡用 full，沒有用 tiny）；full；tiny；urktv（fork）：ONNX，只用 CPU
    "claude_model": "claude-sonnet-5-5",
    "anthropic_api_key": "",
    "balance_usd": None,
    "balance_set_at": None,
}


if sys.platform == "win32":
    # DLL 載入失敗時不要跳出需要按「確定」的視窗（會讓背景處理卡住），改成一般錯誤；子程序也會沿用
    try:
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    except Exception:
        pass


class UserError(Exception):
    """可直接顯示給使用者的錯誤。"""


class LibraryMissing(UserError):
    """fork：歌曲庫的資料夾現在不在（外接硬碟沒接上）或一時讀不到。HTTP 回 503：接回來就好，畫面會留著沒存到的內容再送。"""


# ---------------------------------------------------------------- 設定

# config.json 的讀→改→存都要拿這把鎖（HTTP、佇列、搬移歌曲庫各自讀改寫，會互相蓋掉）
CONFIG_LOCK = threading.RLock()

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(_config_text()))
    except Exception:
        pass
    # 2.3.7：分離品質不再讓使用者選：有顯示卡用高品質，沒有顯示卡自動用標準（分離時會顯示原因）。
    # 舊設定存的「標準」「高品質」一律當「自動」；直播輕量、高品質分離這些程式內部的覆寫不受影響
    cfg["vocal_quality"] = cfg["karaoke_quality"] = "auto"
    return cfg


def keep_corrupt(path: Path, valid) -> None:
    """要覆寫 path 之前呼叫（防止資料遺失）：內容壞掉時改名成 <檔名>.<時間>.bad 保留；
    檔案在但讀不到（例如被其他程式鎖住）時丟 UserError，不覆寫。不存在就什麼都不做。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    except OSError as e:
        raise UserError(f"{path.name} 讀不到，這次沒有存檔（{e}）") from e
    try:
        ok = valid(json.loads(raw.decode("utf-8")))   # UnicodeDecodeError、JSONDecodeError 都是 ValueError
    except ValueError:
        ok = False
    if not ok:
        bad = path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.bad")
        try:
            path.replace(bad)
        except OSError as e:
            raise UserError(f"{path.name} 內容壞掉、無法改名保留，這次沒有存檔（{e}）") from e
        # 不記內容：config.json 裡有 API 金鑰
        log_error(f"{path.name} 內容壞掉，已改名保留成 {bad.name}", ValueError("內容不是有效的 JSON 或格式不對"))


def save_config(cfg: dict) -> None:
    # 壞掉的 config.json 讀起來是預設值，直接存會蓋掉原本的金鑰與設定：先改名保留
    keep_corrupt(CONFIG_PATH, lambda d: isinstance(d, dict))
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    atomic_write_text(CONFIG_PATH, text)
    with _SEEN_LOCK:
        _CONFIG_SEEN[CONFIG_PATH] = text   # fork：不然下次讀不到時會拿到清除金鑰、搬移歌曲庫之前的設定


def module_status() -> dict:
    """哪些離線功能已安裝。"""
    import importlib.util as u
    has = lambda m: u.find_spec(m) is not None
    return {
        "uvr": has("audio_separator"),
        "crepe": has("torchcrepe"),
        "whisper": has("faster_whisper"),
        "pedalboard": has("pedalboard"),
        "opencc": has("opencc"),
        "anthropic": has("anthropic"),
        "kana": has("sudachipy") and has("sudachidict_small"),
        "cuda": cuda_ok() if IN_WORKER else (gpu_info(block=False) or {}).get("ok", False),
    }


_CUDA_OK = None
CUDA_NOTE = ""
IN_WORKER = False   # True：這裡是顯示卡子程式（gpu_worker.py），可以載入 PyTorch／CUDA
_GPU_INFO: dict | None = None
_GPU_INFO_LOCK = threading.Lock()
_GPU_PROBING = {"on": False}


def _torch_version() -> str:
    try:
        from importlib.metadata import version
        return version("torch")
    except Exception:
        return ""


def _gpu_cards() -> list[str]:
    """fork：這台電腦有哪些顯示卡（硬體編號），用來看有沒有換過卡。不載入 CUDA、不開子程式。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as w

    class Device(ctypes.Structure):   # DISPLAY_DEVICEW
        _fields_ = [("cb", w.DWORD), ("name", w.WCHAR * 32), ("string", w.WCHAR * 128), ("flags", w.DWORD),
                    ("id", w.WCHAR * 128), ("key", w.WCHAR * 128)]
    out, dev, n = set(), Device(), 0
    dev.cb = ctypes.sizeof(Device)
    while ctypes.windll.user32.EnumDisplayDevicesW(None, n, ctypes.byref(dev), 0):
        if dev.id.startswith("PCI"):   # 遠端桌面、虛擬螢幕不算
            out.add(dev.id)
        n += 1
    return sorted(out)


def gpu_info(block: bool = True) -> dict | None:
    """顯示卡能不能用（主程式不載入 CUDA，所以由子程式檢查一次，結果存在 models/gpu_probe.json；
    換了 PyTorch 版本或顯示卡才重新檢查）。block=False：還不知道時回傳 None，並在背景開始檢查。
    fork：裝了顯示卡版的 PyTorch 卻「不能用」，可能只是這次獨顯剛好關著、驅動正在更新：不沿用，下次開程式再檢查。"""
    global _GPU_INFO, CUDA_NOTE
    if _GPU_INFO is not None:
        return _GPU_INFO
    tv = _torch_version()
    if not tv:
        _GPU_INFO = {"ok": False, "note": "", "cc": None, "torch": ""}
        return _GPU_INFO
    cache, cards, cpu_only = MODELS / "gpu_probe.json", _gpu_cards(), "+cpu" in tv
    try:
        c = json.loads(cache.read_text("utf-8"))
        # 舊的紀錄沒有記憶體大小、沒有顯示卡：重新檢查一次
        if c.get("torch") == tv and ("vram" in c and c.get("cards") == cards if c.get("ok") else cpu_only):
            _GPU_INFO = c
            CUDA_NOTE = c.get("note") or ""
            return c
    except Exception:
        pass
    if not block:
        # fork（Codex 再審）：探測中（背景執行緒拿著鎖等子程式）不等：狀態輪詢會卡到探測完（最久 3 分鐘）
        if _GPU_INFO_LOCK.acquire(blocking=False):
            try:
                if not _GPU_PROBING["on"] and not NO_BACKGROUND:   # S28：測試時不開 gpu_worker 子程式探測顯示卡
                    _GPU_PROBING["on"] = True
                    threading.Thread(target=gpu_info, daemon=True, name="gpu-probe").start()
            finally:
                _GPU_INFO_LOCK.release()
        return None
    with _GPU_INFO_LOCK:
        if _GPU_INFO is not None:
            return _GPU_INFO
        import gpu_worker as G
        try:
            info = G.POOL.call("probe")
        except JobCancelled:   # 含 JobDeferred：是工作被停止／延後，不是顯示卡不能用；不記結果，下次再探測
            raise
        except Exception as e:
            log_error("gpu probe", e)
            # fork：逾時、子程式掛掉不寫 gpu_probe.json，只記在這次執行；寫了之後同一版 torch 永遠不再探測
            CUDA_NOTE = ""
            _GPU_INFO = {"ok": False, "note": "", "cc": None, "torch": tv}
            return _GPU_INFO
        info["torch"], info["cards"] = tv, cards
        try:
            MODELS.mkdir(parents=True, exist_ok=True)
            atomic_write_text(cache, json.dumps(info, ensure_ascii=False))
        except Exception:
            pass
        CUDA_NOTE = info.get("note") or ""
        _GPU_INFO = info
        return info


def cuda_ok() -> bool:
    """顯示卡能不能真的跑 PyTorch。

    torch.cuda.is_available() 只代表「有卡、有驅動」；如果裝的 PyTorch 不支援這張卡的架構
    （例如 GTX 10 系列配上 CUDA 12.8 版），實際運算時才會出現「no kernel image is available」。
    所以實際跑一個小運算確認，失敗就改用 CPU。結果只算一次。"""
    global _CUDA_OK, CUDA_NOTE
    if not IN_WORKER:   # 主程式不載入 CUDA：問顯示卡子程式（結果會存起來）
        return bool((gpu_info() or {}).get("ok"))
    if _CUDA_OK is not None:
        return _CUDA_OK
    try:
        import torch
        if not torch.cuda.is_available():
            _CUDA_OK = False
            return False
        x = torch.ones(64, device="cuda:0")
        _CUDA_OK = float((x * 2).sum().item()) == 128.0
    except Exception as e:
        _CUDA_OK = False
        try:
            import torch
            name = torch.cuda.get_device_name(0)
        except Exception:
            name = "顯示卡"
        CUDA_NOTE = (f"{name} 和目前安裝的 PyTorch 版本不相容，已改用 CPU 處理（比較慢）。"
                     "執行開始選單的「雷虎練唱台 Fork 版 修復與更新」可改裝相容的版本。")
        print(f"[cuda] 顯示卡無法使用，改用 CPU：{type(e).__name__}: {str(e)[:300]}", flush=True)
    return _CUDA_OK


# ---------------------------------------------------------------- 檔案

# 已經排進佇列、檔案還沒寫出來的匯出檔名：排隊可能很久，同名的第二個匯出不能拿到同一個名字
EXPORT_LOCK = threading.Lock()
RESERVED_EXPORTS: set[Path] = set()


def unique_path(p: Path, siblings: tuple[str, ...] = ()) -> Path:
    """2.3.3：下載資料夾裡已經有同名的檔案（或資料夾）時，改成「名稱 (2)」「名稱 (3)」…，不覆蓋、也不會因為
    舊檔正被播放器開著而匯出失敗。siblings：同一次匯出會一起產生的其他副檔名（例如 .mp3、.mp4），一起避開。"""
    def used(q: Path) -> bool:
        return q.exists() or q in RESERVED_EXPORTS

    def taken(q: Path) -> bool:
        return used(q) or any(used(q.with_name(q.name + s) if s.startswith("_") else q.with_suffix(s))
                              for s in siblings)
    if not taken(p):
        return p
    stem, suf = (p.stem, p.suffix) if p.suffix and not p.is_dir() else (p.name, "")
    n = 2
    while True:
        q = p.with_name(f"{stem} ({n}){suf}")
        if not taken(q):
            return q
        n += 1


def downloads_dir() -> Path:
    """使用者的「下載」資料夾（Windows 會讀系統設定，處理被搬到其他磁碟的情況）。"""
    if os.environ.get("LIANTAI_DOWNLOADS"):
        return Path(os.environ["LIANTAI_DOWNLOADS"])
    if sys.platform == "win32":
        try:
            import ctypes
            guid = ctypes.c_byte * 16
            # FOLDERID_Downloads = {374DE290-123F-4565-9164-39C4925E467B}
            import uuid as _uuid
            raw = _uuid.UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le
            fid = guid(*raw)
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
                path = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
                return path
        except Exception:
            pass
    d = Path.home() / "Downloads"
    return d if d.exists() else Path.home()

_SONG_ID_RE = re.compile(r"[a-z0-9]{6,16}")


def song_dir(song_id: str) -> Path:
    if not _SONG_ID_RE.fullmatch(song_id or ""):
        raise UserError("歌曲編號不正確")
    d = LIB / song_id
    if os.path.exists(d):   # fork：Path.exists() 在硬碟出錯時會丟例外，到不了下面的 LibraryMissing
        return d
    if LIB != DEFAULT_LIB and not library_ready():
        raise LibraryMissing(_lib_missing())
    try:   # fork：可能只錯一次（網路磁碟閒置後剛重新連上）：歌曲庫讀得到了再看一次。說成沒有這首歌的話，畫面會丟掉還沒存到的歌詞
        os.stat(d)
    except (FileNotFoundError, NotADirectoryError):
        raise UserError("找不到這首歌")
    except OSError as e:
        raise LibraryMissing(f"讀不到這首歌的資料夾，請稍後再試（{e}）") from e
    return d


# meta.json 會被好幾個執行緒同時讀寫（處理佇列、預先下載、背景歌詞搜尋、網頁請求）。
# 同時寫入同一個暫存檔會把兩份內容疊在一起，留下壞掉的 JSON，整個歌曲庫就讀不出來；
# 所以讀寫都排隊進行，每次寫入也用自己的暫存檔。
# fork（review-refactor-dimensions.md A2）鎖序：library_writer()／library_write_slot() 在外，_META_LOCK、_TAKE_LOCK 在內。
# 反過來（拿著這兩把等登記成寫入者）會和搬移、接用互等。pipeline 以外用 mutate_meta、rewrite_text、update_take_info，不直接拿
_META_LOCK = threading.RLock()


def _retry_locked(fn) -> None:
    """Windows 上檔案剛好被別的程式（防毒、雲端同步、其他讀取）開著時，取代、重新開檔會失敗；稍等重試幾次。"""
    for i in range(6):
        try:
            fn()
            return
        except PermissionError:
            if i == 5:
                raise
            time.sleep(0.05 * (i + 1))


def _replace_retry(src: Path, dst: Path) -> None:
    _retry_locked(lambda: src.replace(dst))


_MANUAL_LRC: set[Path] = set()   # fork：目前內容是手動儲存寫的歌詞檔


def _lyrics_backup(path: Path, text: str, throttle: bool) -> None:
    """2.4.3：歌詞被改寫前先留一份舊的在 lyrics_history/（保留最近 40 份），
    不管是誰改的（手動調整、重新處理、對齊），都能找回來。
    fork：只有連續手動儲存（throttle）每 2 分鐘最多一份；對齊、切換、匯入一定留，不然剛調好的版本會不見；
    它們寫進來的內容在第一次手動儲存時也一定留。"""
    try:
        if not path.exists():
            return
        old = path.read_text("utf-8")
        if not old.strip() or old == text:
            return
        h = path.parent / "lyrics_history"
        h.mkdir(exist_ok=True)
        prev = sorted(h.glob("lyrics_*.lrc"))
        now = time.time()
        if throttle and path in _MANUAL_LRC and prev and now - prev[-1].stat().st_mtime < 120 and text.strip():
            return   # 連續調整中：2 分鐘內已經留過一份
        stem = time.strftime("lyrics_%Y%m%d_%H%M%S", time.localtime(now)) + f"_{int(now * 1000) % 1000:03d}"
        dst, i = h / f"{stem}.lrc", 1
        while dst.exists():   # fork：同一毫秒的第二份備份不蓋掉前一份
            i += 1
            dst = h / f"{stem}_{i}.lrc"
        dst.write_text(old, "utf-8")
        for f in prev[:-39]:
            f.unlink(missing_ok=True)
    except Exception as e:
        print(f"[lyrics] 備份舊歌詞失敗：{e}", flush=True)


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8", throttle: bool = False) -> None:
    """先寫到自己專用的暫存檔，再一次取代正式檔：寫到一半當機或同時寫入，都不會留下壞掉的檔案。"""
    if path.name == "lyrics.lrc":
        _lyrics_backup(path, text, throttle)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())   # fork：取代之前內容先真的寫進磁碟，剛存完就斷電才不會變成空檔
        _replace_retry(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    if path.name == "lyrics.lrc":
        (_MANUAL_LRC.add if throttle else _MANUAL_LRC.discard)(path)


def _finite_or_none(s: str):
    """fork（Codex 審查）：1e309 這種溢位的數字不經過 parse_constant，json.loads 直接變成 inf，一樣轉成 None。"""
    v = float(s)
    return v if math.isfinite(v) else None


def loads_untrusted(text: str):
    """fork（S3 審查第 2 輪）：接用的歌曲庫裡的 JSON。NaN、Infinity 轉成 None：jsonify 會原樣輸出，
    前端 JSON.parse 不接受，一首歌就讓整個歌曲庫列不出來。本程式自己不會寫出這些值。"""
    return json.loads(text, parse_constant=lambda c: None, parse_float=_finite_or_none)


_META_NUMS = ("created", "last_opened", "last_sung", "sung", "lufs")


def _clean_meta(meta: dict) -> None:
    """fork（S3 審查第 2 輪）：接用的歌曲庫裡型別不對的欄位，一首就讓清單、大量重新處理的排序或開歌丟例外；讀進來時先整理。
    只改已經有的欄位，正常的資料不變。"""
    for k in ("title", "artist"):
        if meta.get(k) is not None and not isinstance(meta[k], str):
            meta[k] = str(meta[k])
    for k in _META_NUMS:
        if k in meta and not isinstance(meta[k], (int, float)):
            meta[k] = None
    if not isinstance(meta.get("steps", {}), dict):
        meta["steps"] = {}
    if "notes" in meta:
        meta["notes"] = [n for n in meta["notes"] if isinstance(n, str)] if isinstance(meta["notes"], list) else []
        # 舊版只在說明裡寫這份線上歌詞的時間是估的：記到 rough，之後不管哪裡把說明收掉都還在（align_hints 不能當參考）
        if isinstance(meta.get("lyrics_online"), dict) and rough_noted(meta):
            meta["lyrics_online"]["rough"] = True
    # 原版 2.4.5 對齊後改用線上歌詞、辨識結果、匯入時，對齊紀錄還留著：這些只有自動對齊過（align_auto）的才是真的對齊過
    if meta.get("lyrics_source") in NOT_ALIGNED and meta.get("aligned_at") and not meta.get("align_auto"):
        forget_align(meta)
    # 自動對齊只對沒有時間的歌詞做：記到 rough，切換到別份、對齊紀錄清掉之後都還在（同上，align_hints 不能當參考）
    if meta.get("lyrics_source") == "online" and meta.get("align_method") and isinstance(meta.get("lyrics_online"), dict):
        meta["lyrics_online"]["rough"] = True


def read_meta(d: Path) -> dict:
    p = d / "meta.json"
    with _META_LOCK:
        if not p.exists():
            return {}
        text = p.read_text("utf-8", errors="replace")
        try:
            meta = loads_untrusted(text)
            if not isinstance(meta, dict):   # fork（S3 審查）：[]、null 原本在清單裡丟例外，整個歌曲庫打不開
                raise json.JSONDecodeError("meta.json 不是物件", text, 0)
        except json.JSONDecodeError as e:
            meta = _repair_meta(d, text, e)
            write_meta(d, meta)   # 修好後存回去，下次就正常了
    # fork（S3）：接用的歌曲庫裡 id 不可信，會被拿來拼 API 網址、找資料夾；一律用資料夾名
    # （小寫：手動改成大寫的資料夾，不分大小寫的檔案系統照樣開得了）
    meta["id"] = d.name.lower()
    _clean_meta(meta)
    return meta


def _repair_meta(d: Path, text: str, err: Exception) -> dict:
    """1.6.1 以前同時寫入可能留下壞掉的 meta.json（兩份內容疊在一起）。
    先試著取出第一份完整的內容；完全讀不出來時，依資料夾裡的檔案重建基本資料，歌曲和錄音都不會不見。"""
    log_error(f"meta.json 壞掉，自動修復：{d.name}", err)
    try:
        meta, _ = json.JSONDecoder(parse_constant=lambda c: None, parse_float=_finite_or_none).raw_decode(
            text.lstrip())   # fork：NaN、溢位的數字同 loads_untrusted
        if isinstance(meta, dict) and meta.get("id"):
            return meta
    except Exception:
        pass
    def jstr(raw: str) -> str:   # 撈到的字串裡有沒跳脫的換行、錯的反斜線時 json.loads 會失敗：用原字
        try:
            return str(json.loads(f'"{raw}"'))
        except ValueError:
            return raw
    m = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    title = jstr(m.group(1)) if m else f"（資料損壞的歌曲 {d.name}）"
    has = lambda n: any((d / f"{n}{e}").exists() for e in (".flac", ".wav"))
    meta = {"id": d.name, "title": title[:120], "created": d.stat().st_mtime, "duration": None,
            "steps": {"import": mix_path(d).exists(), "separate": has("lead") and has("back") and has("inst"),
                      "pitch": (d / "pitch.json").exists(), "lyrics": (d / "lyrics.lrc").exists()},
            "separation": "uvr" if has("lead") else None, "lyrics_source": None,
            "notes": ["這首歌的資料檔曾經損壞，已自動修復；如果歌名或設定不對，可以用「編輯資訊」修改。"]}
    for key in ("source_url", "artist"):   # 能找到的欄位盡量救回來（還沒下載的歌靠 source_url 才能接著下載）
        m = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if m:
            meta[key] = jstr(m.group(1))
    m = re.search(r'"key"\s*:\s*(-?\d+)', text)
    if m and -6 <= int(m.group(1)) <= 6:
        meta["key"] = int(m.group(1))
    if meta.get("source_url") and not meta["steps"]["import"]:
        meta["dl_state"] = "failed"   # 還沒下載的歌：標成下載失敗，按「重新下載」就能接著下載
        meta["title"] = _DL_RE.sub("", meta["title"]) + "（下載失敗）"
    return meta


def write_meta(d: Path, meta: dict) -> None:
    with _META_LOCK:
        atomic_write_text(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))


def update_meta(d: Path, **kw) -> dict:
    with _META_LOCK:   # 讀出、修改、寫回之間不讓別的執行緒插進來，免得蓋掉對方的修改
        meta = read_meta(d)
        meta.update(kw)
        write_meta(d, meta)
        return meta


def mutate_meta(d: Path, fn) -> dict:
    """fork（A2）：在 _META_LOCK 裡讀出 meta、交給 fn 就地修改再寫回；fn 回傳 False 就不寫。
    fn 也在鎖裡，可以順便寫這首歌的其他檔案（例如歌詞和來源一起換）。meta.json 不在（歌剛被刪）時 fn 收到 {}。"""
    with _META_LOCK:
        meta = read_meta(d)
        if fn(meta) is not False:
            write_meta(d, meta)
        return meta


def rewrite_text(path: Path, fn) -> bool:
    """fork（A2）：在 _META_LOCK 裡讀出這首歌的文字檔（歌詞、候選），fn 回傳新內容；有變才寫回，回傳有沒有寫。
    和存歌詞的請求同一把鎖，不會蓋掉剛存的。檔案不在回傳 False。"""
    with _META_LOCK:
        if not path.exists():
            return False
        t = path.read_text("utf-8")
        t2 = fn(t)
        if t2 == t:
            return False
        atomic_write_text(path, t2)
        return True


def read_song(fn):
    """fork（A2）：在 _META_LOCK 裡執行 fn：要讀這首歌的好幾個檔案時，不會讀到別的請求換到一半的。"""
    with _META_LOCK:
        return fn()


_SONG_CACHE: dict = {}   # 歌曲編號 → (檔案時間, 整理好的資料)


SONG_CACHE_FILE = DATA / ".song_cache.json"   # fork（S28）：使用者資料放 DATA
_SONG_CACHE_NEW = 0   # 上次存檔後重新整理過幾首


def _song_cache_tag() -> str:
    try:
        return f"{LIB}|{Path(__file__).stat().st_mtime_ns}"   # 換歌曲庫位置、更新程式後不沿用
    except OSError:
        return str(LIB)


def load_song_cache() -> None:
    """2.4.4：開程式時先載入上次整理好的歌曲清單，只有檔案時間變過的歌才重新讀（不用每次把幾百首的資料、歌詞、錄音全讀一遍）。"""
    try:
        c = json.loads(SONG_CACHE_FILE.read_text("utf-8"))
        if c.get("tag") == _song_cache_tag():
            for k, (stamp, m) in c["songs"].items():
                if isinstance(m, dict) and m.get("id") == k.lower():   # fork：內容不對的那筆不用，重讀就好
                    _SONG_CACHE.setdefault(k, (tuple(stamp), m))
    except Exception:
        pass


def save_song_cache(min_new: int = 30) -> bool:
    """變動累積到 min_new 首才存一次（檔案約 3 MB，不要為了改一首歌就重寫）；沒存到的歌下次開程式重讀就好。"""
    global _SONG_CACHE_NEW
    if _SONG_CACHE_NEW < min_new:
        return False
    _SONG_CACHE_NEW = 0
    songs = {k: v for k, v in list(_SONG_CACHE.items()) if (LIB / k).is_dir()}
    atomic_write_text(SONG_CACHE_FILE, json.dumps({"tag": _song_cache_tag(), "songs": songs}, ensure_ascii=False, separators=(",", ":")))
    return True


def _num(v) -> float:
    """fork（S3 審查）：排序用。接用的歌曲庫裡 created 可能是字串或 null，混著比較會丟例外，整個清單出不來。"""
    return v if isinstance(v, (int, float)) else 0


def _song_entry(d: Path) -> dict | None:
    """一首歌在歌曲庫清單裡的資料。資料檔、歌詞、錄音都沒變時直接用上次整理好的（幾百首歌時差很多）。"""
    def mt(p: Path) -> int:
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0
    stamp = (mt(d / "meta.json"), mt(d / "lyrics.lrc"), mt(d / "takes"))
    hit = _SONG_CACHE.get(d.name)
    if hit and hit[0] == stamp:
        return dict(hit[1])
    try:
        m = read_meta(d)
    except Exception as e:   # 一首歌的資料讀不出來，不要讓整個歌曲庫打不開
        log_error(f"list_songs {d.name}", e)
        return None
    if not m:   # fork（S3 審查第 2 輪）：確認有 meta.json 之後歌剛好被刪掉，不要列出沒有編號的空白歌
        return None
    rc = m.get("lyrics_recheck")
    if isinstance(rc, dict):
        try:
            if (d / "lyrics.lrc").stat().st_mtime_ns != rc.get("mtime"):
                m["lyrics_recheck"] = None   # 歌詞改過了
        except OSError:
            m["lyrics_recheck"] = None
    takes = list_takes(d)
    m["takes"] = len(takes)
    scored = [t["acc"] for t in takes if isinstance(t.get("acc"), (int, float))]   # fork（S3 審查）：接用的資料可能不是數字
    m["best"] = max(scored) if scored else None
    lp = d / "lyrics.lrc"
    if lp.exists():
        try:
            m["lyrics_text"] = " ".join(l["text"] for l in parse_lrc(lp.read_text("utf-8")))[:3000]
        except Exception:
            pass
    global _SONG_CACHE_NEW
    _SONG_CACHE[d.name] = (stamp, m)
    _SONG_CACHE_NEW += 1
    return dict(m)


def usage_score(m: dict, setlist_ids: set | None = None) -> float:
    """這首歌常不常唱（2.1.1）：大量重新處理時，常唱的排前面。
    看最近開過／直播唱過的時間、直播唱過幾次、錄音幾次、有沒有自己整理過歌詞或分類。"""
    now = time.time()
    score = 0.0
    t = max(m.get("last_opened") or 0, m.get("last_sung") or 0)
    if t:
        score += 1000 + max(0.0, 180 - (now - t) / 86400)   # 最近半年內開過，越近越前面
    if setlist_ids and m.get("id") in setlist_ids:
        score += 500
    score += 20 * (m.get("sung") or 0) + 10 * min(20, m.get("takes") or 0)
    if m.get("key"):
        score += 30   # 設過自己的 KEY：一定是會唱的歌
    if m.get("lyrics_source") in ("online", "import", "claude", "aligned"):
        score += 5
    if m.get("category"):
        score += 2
    return score


def list_songs(failed: list | None = None) -> list[dict]:
    """failed（fork）：讀不到的歌記在這裡，其他首照列。沒給就照舊：資料夾讀不到丟例外；只有 meta.json 的內容讀不到，
    記進記錄檔、不列那首（_song_entry：一首歌不能讓整個歌曲庫打不開）。"""
    if not library_ready():   # 歌曲庫在沒接上的外接硬碟：讀取時不建資料夾，回空清單
        return []
    out = []
    for d in LIB.iterdir():
        # fork（S3）：資料夾名不是合法編號的歌本來就開不了（song_dir 擋掉），也不列出來
        try:
            if not (d.is_dir() and _SONG_ID_RE.fullmatch(d.name.lower()) and (d / "meta.json").exists()):
                continue
            m = _song_entry(d)
        except OSError:
            if failed is None:
                raise
            m = None
        if m is not None:
            out.append(m)
        elif failed is not None:
            failed.append(d.name)
    out.sort(key=lambda m: _num(m.get("created")), reverse=True)
    return out


# ---------------------------------------------------------------- 歌曲庫搜尋（繁簡互通＋相近歌名）

_T2S = None
SKEY_MAX = 20000   # fork：每首歌約用 4 筆；5000 時超過 1,250 首歌，每次搜尋都會整個清空重算
_SKEY_CACHE: dict = {}


def search_key(text: str) -> str:
    """搜尋用的正規化：全形半形統一、轉小寫、繁體一律轉成簡體（繁簡多對一，兩邊都會對到同一個字）。"""
    global _T2S
    import unicodedata
    t = unicodedata.normalize("NFKC", text or "").lower()
    if re.search(r"[\u3400-\u9fff]", t):
        if _T2S is None:
            try:
                from opencc import OpenCC
                _T2S = OpenCC("t2s")
            except Exception:
                _T2S = False
        if _T2S:
            t = _T2S.convert(t)
    return t


def _song_search_key(m: dict) -> str:
    hay = " ".join(str(x) for x in (m.get("title"), m.get("artist"), m.get("yt_title"), m.get("yt_artist"), m.get("yt_track"), m.get("yt_uploader"),
                                    m.get("category"), m.get("lyrics_text"),
                                    (m.get("lyrics_online") or {}).get("artist") if isinstance(m.get("lyrics_online"), dict) else None)
                   if x)
    k = _SKEY_CACHE.get(hay)
    if k is None:
        k = _SKEY_CACHE[hay] = search_key(hay)
        if len(_SKEY_CACHE) > SKEY_MAX:
            _SKEY_CACHE.clear()
    return k


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _skey(*parts) -> str:
    hay = " ".join(str(x) for x in parts if x)
    k = _SKEY_CACHE.get(hay)
    if k is None:
        k = _SKEY_CACHE[hay] = search_key(hay)
        if len(_SKEY_CACHE) > SKEY_MAX:
            _SKEY_CACHE.clear()
    return k


def _lyric_snip(text: str, words: list[str]) -> str:
    """歌詞裡符合的那一句（給搜尋結果顯示）。"""
    if not text:
        return ""
    norm = search_key(text)
    pos = norm.find(words[0]) if words else -1
    if pos < 0:
        return ""
    src = text if len(text) == len(norm) else norm   # 繁簡轉換長度不同時，退回顯示轉換後的文字
    a = src.rfind(" ", 0, pos) + 1
    b = src.find(" ", pos + len(words[0]))
    b = len(src) if b < 0 else b
    a, b = max(a, pos - 14), min(b, pos + len(words[0]) + 14)
    return ("…" if a > 0 else "") + src[a:b].strip() + ("…" if b < len(src) else "")


def search_songs(q: str, scope: str = "all") -> dict:
    """回傳符合的歌曲（每個關鍵字都要出現，繁簡互通），依符合的地方排序：
    歌名 → 歌手 → 歌名＋歌手 → 其他資訊 → 只有歌詞裡有（另外附上符合的那句歌詞），以及歌名相近的推薦。
    scope：name＝只找歌名、歌手；lyrics＝只找歌詞；all＝都找（歌詞符合的排最後）。"""
    from difflib import SequenceMatcher
    nq = search_key(q).strip()
    if not nq:
        return {"match": [], "similar": [], "kind": {}, "snip": {}}
    words = nq.split()
    squash = lambda s: re.sub(r"[\W_]+", "", s)
    qq = squash(nq)

    def has(key: str) -> bool:
        # 也比對去掉空白、標點後的版本（「牛仔很忙cowboy」找得到「牛仔很忙 Cowboy on the Run」）
        return all(w in key for w in words) or (len(qq) >= 2 and qq in squash(key))
    ranked, sim, kind, snip = [], [], {}, {}
    for n, m in enumerate(list_songs()):
        lo = m.get("lyrics_online") if isinstance(m.get("lyrics_online"), dict) else {}
        tkey = _skey(m.get("title"), m.get("yt_track"))
        akey = _skey(m.get("artist"), m.get("yt_artist"), lo.get("artist"), m.get("yt_uploader"))
        r = None
        if scope == "lyrics":
            lyr = _skey(m.get("lyrics_text"))
            if has(lyr):
                ranked.append((5, n, m["id"]))
                kind[m["id"]] = "lyrics"
                snip[m["id"]] = _lyric_snip(m.get("lyrics_text") or "", words)
            continue
        if has(tkey):
            r = 0 if squash(tkey) == qq else 1
        elif has(akey):
            r = 2
        elif has(tkey + " " + akey):
            r = 3
        elif has(_skey(m.get("title"), m.get("yt_track"), m.get("artist"), m.get("yt_artist"), lo.get("artist"),
                       m.get("yt_uploader"), m.get("yt_title"), m.get("category"))):
            r = 4
        elif scope != "name" and has(_song_search_key(m)):
            r = 5
            kind[m["id"]] = "lyrics"
            snip[m["id"]] = _lyric_snip(m.get("lyrics_text") or "", words)
        if r is not None:
            ranked.append((r, n, m["id"]))
            continue
        if len(qq) < 2:
            continue
        best = 0.0
        for name in (m.get("title"), m.get("yt_track")):
            tk = squash(search_key(name or ""))
            if not tk:
                continue
            ratio = SequenceMatcher(None, qq, tk).ratio()
            cover = len(_bigrams(qq) & _bigrams(tk)) / len(_bigrams(qq))   # 輸入的字有多少出現在歌名裡
            best = max(best, ratio, cover * 0.9)
        if best >= 0.45:
            sim.append((best, m["id"]))
    ranked.sort()
    sim.sort(reverse=True)
    return {"match": [i for _, _, i in ranked], "similar": [i for _, i in sim[:6]], "kind": kind, "snip": snip}


def _blank_song(title: str, **extra) -> str:
    ensure_lib()
    sid = uuid.uuid4().hex[:10]
    d = LIB / sid
    d.mkdir()
    write_meta(d, {
        "id": sid, "title": title, "created": time.time(), "duration": None,
        "steps": {"import": False, "separate": False, "pitch": False, "lyrics": False},
        "separation": None, "lyrics_source": None, "notes": [], **extra,
    })
    return sid


def new_song(filename: str, data_path: Path) -> str:
    sid = _blank_song(Path(filename).stem)
    ext = Path(filename).suffix.lower() or ".wav"
    shutil.move(str(data_path), LIB / sid / f"original{ext}")
    return sid


# ---------------------------------------------------------------- ffmpeg 與 YouTube

_load_part("batch_import")


# ---------------------------------------------------------------- 曲名／歌手／預設 KEY

LANG_FROM_SHEET = [   # 表單「語言」欄 → 歌詞辨識語言、分類名稱
    (("國語", "華語", "中文", "普通話", "mandarin", "chinese"), "zh", "中文歌"),
    (("台語", "閩南語", "台灣話", "taiwanese", "hokkien"), "zh", "台語歌"),
    (("粵語", "廣東話", "cantonese"), "yue", "粵語歌"),
    (("日語", "日文", "日本", "japanese"), "ja", "日文歌"),
    (("英語", "英文", "english"), "en", "英文歌"),
    (("韓語", "韓文", "韓國", "korean"), "ko", "韓文歌"),
]


def sheet_language(text: str) -> tuple[str, str] | None:
    t = (text or "").strip().lower()
    for words, code, cat in LANG_FROM_SHEET:
        if t and any(w in t for w in words):
            return code, cat
    return None


def parse_key(text) -> int | None:
    """表單裡的 KEY：-4、+2、4、＋３、=4（＝升 4）這類純數字才算，超過 ±6 的不採用。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(text or "")).strip().replace("−", "-")
    if t.startswith("="):
        t = t[1:].strip()
    if not re.fullmatch(r"[+-]?\d{1,2}(?:\.0+)?", t):
        return None
    k = int(float(t))
    return k if -6 <= k <= 6 else None


_NOISE_RE = re.compile(r"\s*[\(（\[【「]?\s*(?:official\s*(?:music\s*)?(?:video|mv|audio|lyric(?:s)?\s*video)|"
                       r"music\s*video|lyric(?:s)?\s*video|官方\s*(?:完整版\s*)?(?:mv|音樂錄影帶|版)?|完整版|"
                       r"動態歌詞(?:版)?|歌詞版|高音質|hd|4k|mv|audio)\s*[\)）\]】」]?\s*", re.I)


def split_artist_title(yt_title: str, track: str = "", artist: str = "") -> tuple[str, str]:
    """從 YouTube 的資訊拆出（歌手, 曲名）。YouTube 有提供曲名就用；沒有就從標題常見寫法拆，拆不出來歌手留空。"""
    if track:
        return (artist or "").split(",")[0].strip(), track.strip()
    t = (yt_title or "").strip()
    m = re.match(r"^(.+?)\s*[【《「『〈]([^】》」』〉]+)[】》」』〉](.*)$", t)
    if m and not _NOISE_RE.fullmatch(m.group(2)):
        return m.group(1).strip(" -｜|/"), m.group(2).strip()
    clean = _NOISE_RE.sub(" ", t).strip()
    m = re.match(r"^(.+?)\s+[-–—｜|]\s+(.+)$", clean)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", re.sub(r"\s+", " ", clean).strip() or t


# YouTube 下載的狀態：排隊中／失敗／取消。寫在 meta 的 dl_state，歌名後面也標出來；下載成功就拿掉
_load_part("youtube")


def read_audio(path: Path, sr: int = SR, mono: bool = False, fallback: bool = True) -> np.ndarray:
    """回傳 (ch, n) 或 mono 時 (n,) 的 float32。
    fallback=False（fork）：讀自己的分軌時，soundfile 讀不了就報錯，不改用 ffmpeg（可能讀出殘缺的音訊又不報錯）。
    fork（7b-1）：不看副檔名一律先用 leihu.audio_io（不載入 librosa，數值和 librosa.load 相同）；soundfile 讀不了時
    （m4a、aac 這類），fallback=True 才改用 ffmpeg，只准用音訊的解碼器。"""
    from leihu.audio_io import TooLong, load_audio, load_ffmpeg
    try:
        y = load_audio(path, sr, mono)
    except TooLong:
        raise
    except sf.SoundFileRuntimeError:
        exe = ffmpeg_path() if fallback else None
        if not exe:
            raise
        y = load_ffmpeg(exe, path, sr, mono)
    y = np.asarray(y, dtype=np.float32)
    if mono:
        return y
    if y.ndim == 1:
        y = np.stack([y, y])
    return y[:2]


def write_wav(path: Path, y: np.ndarray, sr: int = SR, mark: str = "") -> None:
    """寫成 16 位元音訊；副檔名是 .flac 就存成 FLAC（無損壓縮，大小約 WAV 的一半，音質完全相同）。
    fork：mark 是分軌的標記（_new_mark），寫進 FLAC 的 comment；STEM_REDUCED 時先降位元。"""
    data = y.T if y.ndim == 2 else y
    # 分塊截斷再寫：整首 np.clip 加上 soundfile 轉成連續記憶體，立體聲會多出兩份整首大小的暫存
    with sf.SoundFile(str(path), "w", sr, 1 if data.ndim == 1 else data.shape[1], subtype="PCM_16") as f:
        if mark:
            f.comment = mark   # 要在寫入資料之前設定
        for i in range(0, len(data), WAV_CHUNK):
            y = np.clip(data[i:i + WAV_CHUNK], -1.0, 1.0)
            f.write(reduce_bits(to_pcm16(y)) if mark == STEM_REDUCED else y)


WAV_CHUNK = 1 << 18   # write_wav 每次寫入的取樣數（約 6 秒）；要是 STEM_BLOCK 的倍數


# ---- fork：分軌降位元（docs/stem-compression-plan.md 第 3 節）。FLAC 會自動省掉每塊共同為零的低位元
STEM_REDUCED = "leihu-stem-1"             # 降過位元
STEM_LOSSLESS = "leihu-stem-1-lossless"   # 轉換過、但縮不到一成，保留原本的取樣
STEM_BLOCK = 4096                         # libsndfile 寫 FLAC 的區塊大小
# 可丟的位元數＝floor(log2(音量 × 這個值))：捨入雜訊大約比音樂低 45 dB 以上。
# shortcut: 只看音量、不看頻譜；有人聽得到高頻很弱的段落有底噪時，再依頻譜決定
_STEM_STEP = 10 ** (-45 / 20) * 12 ** 0.5


def to_pcm16(y: np.ndarray) -> np.ndarray:
    """浮點轉 16 位元，和 libsndfile 寫 PCM_16 的結果逐一相同。"""
    return np.minimum(np.rint(np.clip(y, -1.0, 1.0) * 32768.0), 32767).astype(np.int16)


def reduce_bits(pcm: np.ndarray) -> np.ndarray:
    """(n,) 或 (n, 聲道) 的 int16，每個聲道每 4096 個取樣依音量捨入掉低位元。重做一次結果相同。"""
    if pcm.dtype != np.int16:
        raise TypeError(f"reduce_bits 只收 int16，收到 {pcm.dtype}")   # 浮點混進來會整軌變成雜訊
    out = pcm.copy()
    cols = out[:, None] if out.ndim == 1 else out
    for i in range(0, len(cols), STEM_BLOCK):
        block = cols[i:i + STEM_BLOCK]
        rms = np.sqrt(np.mean(block.astype(np.float64) ** 2, axis=0))
        used = np.bitwise_or.reduce(block.view(np.uint16), axis=0)
        for ch, level in enumerate(rms * _STEM_STEP):
            n = int(np.log2(level)) if level >= 2 else 0   # 滿刻度也只到 9
            if n and int(block[:, ch].max()) > 32767 - (1 << n - 1):
                n -= 1   # 捨入後會超過滿刻度、只能往下截：少丟一個位元，誤差才不會加倍
            if not n:
                continue
            low = int(used[ch])
            zeros = (low & -low).bit_length() - 1
            if zeros >= max(n - 1, 1):
                continue   # 已經降過：捨入後音量微增，n 可能多 1，再捨入一次又會失真
            step = 1 << n
            block[:, ch] = np.minimum(np.rint(block[:, ch] / step) * step, 32768 - step)
    return out


def stem_mark(path: Path) -> str | None:
    """分軌檔的標記；沒有標記是空字串。讀不到，或不是 16 位元（使用者自己換的檔案，壓縮會失真）是 None。"""
    try:
        with sf.SoundFile(str(path)) as f:
            return f.comment if f.subtype == "PCM_16" else None
    except (OSError, sf.SoundFileError):
        return None


def _new_mark(base: Path, name: str) -> str:
    """這個分軌要用哪種標記寫入。已經有的檔案沿用原本的格式：背景的主唱、合音修正會重寫舊歌，不能讓它悄悄變成有損。"""
    if name not in STEMS:
        return ""   # mix 是重新分離的來源，一律無損
    p = stem_path(base, name)
    old = stem_mark(p) if p.exists() else STEM_REDUCED
    # STEM_LOSSLESS 也回到沒有標記（取樣仍是無損）：內容換了，例如重新分離後合音變大聲，下次按「壓縮分軌」要重新評估
    return STEM_REDUCED if old == STEM_REDUCED and load_config().get("compress_stems") else ""


# 分軌（mix／lead／back／inst，含移調版本）存成 FLAC；舊的 WAV 照樣讀得到，可以在設定裡一次壓縮。
STEM_EXT = ".flac"


def stem_path(base: Path, name: str) -> Path:
    """某個分軌的檔案：有 FLAC 用 FLAC，沒有再找舊的 WAV；都沒有時回傳要寫入的 FLAC 路徑。"""
    for ext in (".flac", ".wav"):
        p = base / f"{name}{ext}"
        if p.exists():
            return p
    return base / f"{name}{STEM_EXT}"


def mix_path(d: Path) -> Path:
    """fork：原曲：mix.flac、mix.wav，或匯入時保留的原檔 source.*；都沒有時回傳不存在的 mix.flac。"""
    p = stem_path(d, "mix")
    return p if p.exists() else next(d.glob("source.*"), p)


def read_mix(d: Path) -> np.ndarray:
    """fork：重新分離用的原曲。ffmpeg 解碼到一半失敗時不會報錯，只會變短：不能拿去蓋掉完整的分軌。"""
    src = mix_path(d)
    y = _read_original(src)
    got, want = y.shape[1] / SR, read_meta(d).get("duration")
    if want and got < want - 1:
        raise UserError(f"原曲只讀到 {got:.0f} 秒（全長 {want:.0f} 秒），沒有重新分離")
    if want and abs(got - want) > 0.05:   # 解碼器更新後開頭的處理可能不同，分軌會和歌詞對不齊
        log_error(f"read_mix {d.name}", IOError(f"{src.name} 解碼後 {got:.3f} 秒，匯入時是 {want} 秒"))
    return y


def decode_mix(d: Path, tmp: Path) -> Path:
    """fork：分離用的原曲。保留原檔的歌（source.*）解碼成 tmp 裡的 mix.flac，和匯入時另存一份的做法相同。
    分離套件自己開檔、不看格式：不是可以直接讀取的 mix（接用的歌曲庫可能有）也先解碼。"""
    src = mix_path(d)
    if not src.name.startswith("source.") and sf.direct(src, SR):
        return src
    out = tmp / "mix.flac"
    write_wav(out, read_mix(d))
    return out


# fork：三軌降位元後大約省下的比例（22 首實測，docs/stem-compression-plan.md 2.1 節）
_STEM_SAVING = {"lead": 0.45, "back": 0.15, "inst": 0.5}


def _own_dir(p: Path) -> bool:
    """真的在上一層裡面的資料夾，不是連到別處的 junction、symlink（那裡可能是備份，或原版的歌曲庫）。"""
    return p.resolve() == p.parent.resolve() / p.name


def _compact_bases(d: Path) -> list[Path]:
    """「壓縮分軌」會處理的資料夾：原調，和沒有作廢、不是正在產生（有暫存檔）的移調版本。
    不是歌曲編號的資料夾、名稱不符的子資料夾（使用者自己放的備份）不碰，和 list_songs、clean_song 一樣：壓縮不能復原。"""
    if not _SONG_ID_RE.fullmatch(d.name.lower()) or not (d / "meta.json").exists() or not _own_dir(d):
        return []
    if (d / SWAP_FILE).exists():   # 分軌換到一半：壓縮會動到還沒換上的新檔
        return []
    return [d, *(v for v in _variant_dirs(d) if v.name.startswith("v2_") and _own_dir(v) and not variant_stale(v) and not any(v.glob("*.tmp.*")))]


def _probe(path: Path) -> tuple[int, int, str, int] | None:
    """（取樣率、聲道數、位元格式、取樣數）；讀不到是 None。只讀檔頭和最後一個取樣：複製到一半的檔案，檔頭是好的。
    shortcut: 只有中間壞掉的檔案查不出來，刪檔案之前還要用 _readable 整個解碼；估算不做，開設定才不會等很久。"""
    try:
        with sf.SoundFile(str(path)) as f:
            f.seek(f.frames - 1)
            return (f.samplerate, f.channels, f.subtype, f.frames) if len(f.read(1)) else None
    except (OSError, sf.SoundFileError):
        return None


def _wav_ok(base: Path, name: str) -> bool:
    """舊 WAV 可以轉成 FLAC，或已經有同名的 FLAC、可以刪掉。估算和壓縮都用它，保留下來的檔案才不會一直列為可壓縮。
    不是 16 位元的（程式沒有寫過，是使用者自己換的）轉了會失真；有 FLAC 時，格式要相同才能比長度。
    WAV 比 FLAC 新也是使用者自己放的：程式留下的舊 WAV 一定比較舊，壓縮後刪不掉的則是修改時間相同、比 FLAC 早建立。
    複製檔案會保留原本的修改時間，所以建立時間（Windows 的 st_ctime）也要看：壓縮前備份的 WAV 放回來，修改時間也和 FLAC 相同。
    整個歌曲庫複製過的，舊 WAV 可能留著不刪，只佔空間。"""
    src, out = base / f"{name}.wav", base / f"{name}.flac"
    wav = _probe(src)
    if not wav or wav[2] != "PCM_16":
        return False
    if not out.exists():
        return True
    try:
        w, f = src.stat(), out.stat()
        made = max(f.st_mtime_ns, f.st_ctime_ns) if w.st_mtime_ns == f.st_mtime_ns else f.st_mtime_ns
        if max(w.st_mtime_ns, w.st_ctime_ns) > made:
            return False
    except OSError:   # 剛好被刪掉
        return False
    flac = _probe(out)
    return flac is not None and flac[:3] == wav[:3] and flac[3] >= wav[3]


def _compactable(f: Path) -> bool:
    """這個分軌檔（在 _compact_bases 的資料夾裡）按「壓縮分軌」會處理。"""
    if f.suffix == ".wav":
        return f.stem in ("mix", *STEMS) and _wav_ok(f.parent, f.stem)
    return f.suffix == ".flac" and f.stem in STEMS and stem_mark(f) == "" and _probe(f) is not None \
        and (not f.with_suffix(".wav").exists() or _wav_ok(f.parent, f.stem))   # WAV 要保留時，FLAC 也不動


def _stems_complete(d: Path) -> bool:
    """匯入完成、mix 和三軌都在，長度也和匯入時記下的一樣，原始檔才是多餘的。後半段不見的 WAV 照樣能從頭讀到尾，
    只有長度看得出來；沒有記下長度就不能確認。"""
    try:
        meta = read_meta(d)
    except (OSError, ValueError):
        return False
    want = meta.get("duration")
    # 沒有長度時不能當成 0 秒去比：壞到只剩幾毫秒的分軌會通過。型別不對的（true、"false"、超大的整數）也不能相信
    if type(want) not in (int, float) or not 0 < want < 1e6 or (meta.get("steps") or {}).get("import") is not True:
        return False
    # fork：保留的原檔（source.*）只看有沒有：m4a 要 ffmpeg 才讀得了，刪原始檔之前 compact_song 會整個解碼
    kept = mix_path(d).name.startswith("source.")
    stems = [_probe(stem_path(d, s)) for s in (STEMS if kept else ("mix", *STEMS))]
    return all(p and abs(p[3] / p[0] - want) < 0.01 for p in stems)


def _mix_readable(d: Path) -> bool:
    src = mix_path(d)
    if not src.name.startswith("source."):
        return _readable(src)
    try:
        read_mix(d)
        return True
    except UserError:
        return False


def storage_report() -> dict:
    """歌曲庫佔用的空間，以及壓縮分軌、刪掉原始檔後大約可以省多少。"""
    total = convertible = removable = 0
    songs = 0
    saving = 0.0
    for d in LIB.iterdir() if library_ready() else []:
        if not d.is_dir() or d.name.startswith("."):   # fork（複審 P3-1）：.trash 不是歌
            continue
        songs += 1
        try:
            bases = _compact_bases(d)
            old = [v for v in _variant_dirs(d) if v.name.startswith("v_k") and _own_dir(v)] if bases else []
        except OSError:   # 沒有權限的資料夾：只跳過它，其他歌照樣估算
            bases = old = []
        # os.walk：列到一半被背景清理刪掉的資料夾會自己略過（rglob 會丟 FileNotFoundError）
        for f in (Path(root, name) for root, _, names in os.walk(d) for name in names):
            try:
                sz = f.stat().st_size
            except OSError:   # 剛好被刪掉，或沒有權限
                continue
            total += sz
            if not bases:
                continue
            if f.parent in bases and _compactable(f):
                convertible += sz
                rate = _STEM_SAVING.get(f.stem, 0)
                if f.suffix == ".wav":   # 已經有同名的 FLAC：整個 WAV 會刪掉。沒有的話 FLAC 通常是 WAV 的 40～60%，用 50% 估
                    rate = 1 if f.with_suffix(".flac").exists() else 1 - 0.5 * (1 - rate)
                saving += sz * rate
            elif f.parent == d and f.name.startswith("original.") and _stems_complete(d):
                removable += sz
            elif f.parent in old:
                removable += sz
    return {"songs": songs, "bytes": total, "convertible": convertible, "removable": removable,
            "saving": int(saving) + removable}


def _readable(path: Path) -> bool:
    """整個檔案都能解碼（只看檔頭不夠：複製到一半的檔案檔頭是好的）。"""
    try:
        with sf.SoundFile(str(path)) as f:
            return sum(len(b) for b in f.blocks(WAV_CHUNK, dtype="int16")) == f.frames > 0
    except (OSError, sf.SoundFileError):
        return False


def _flush_to_disk(path: Path) -> None:
    """刪掉另一份之前先呼叫：剛寫好的內容可能還在系統快取（讀回比對也是讀快取），這時斷電會新檔壞、舊檔也沒了。"""
    def flush():
        with open(path, "rb+") as f:
            os.fsync(f.fileno())
    _retry_locked(flush)


def _flush_if_possible(path: Path) -> None:
    """fork：同上，但磁碟不支援、檔案一直被佔住時照常繼續：只是少一層斷電的保護，不能讓匯入、分離失敗。"""
    try:
        _flush_to_disk(path)
    except OSError as e:
        log_error("flush", e)


def _write_pcm(path: Path, pcm: np.ndarray, sr: int, mark: str) -> int:
    """寫成 FLAC（STEM_REDUCED 時先降位元）再讀回來逐一比對，不同就報錯。回傳檔案大小。
    分塊處理：一小時的音檔每多一份就是 600 MB。"""
    def block(i):
        c = pcm[i:i + WAV_CHUNK]
        return reduce_bits(c) if mark == STEM_REDUCED else c

    at = range(0, len(pcm), WAV_CHUNK)
    with sf.SoundFile(str(path), "w", sr, pcm.shape[1], subtype="PCM_16") as f:
        if mark:
            f.comment = mark
        for i in at:
            f.write(block(i))
    with sf.SoundFile(str(path)) as f:
        same = (f.samplerate, f.comment, f.frames) == (sr, mark, len(pcm)) \
            and all(np.array_equal(f.read(WAV_CHUNK, dtype="int16", always_2d=True), block(i)) for i in at)
    if not same:
        raise IOError(f"{path.name} 寫出的內容不符，保留原檔")
    return path.stat().st_size


def _compact_stem(base: Path, name: str) -> int:
    """壓縮一個分軌：mix 的舊 WAV 轉成無損 FLAC；其他三軌降位元。回傳省下的位元組。
    先寫暫存檔、確認內容才取代原檔；三軌縮不到一成的（多半是很小聲的合音）保留原本的取樣，不白白失真。"""
    wav, out = base / f"{name}.wav", base / f"{name}.flac"
    saved = 0
    if wav.exists() and not (_wav_ok(base, name) and (not out.exists() or _readable(out))):
        log_error(f"compact {base.name}", IOError(f"{wav.name} 不是 16 位元、比 {out.name} 新，或和它對不起來，保留不動"))
        return 0
    if out.exists():
        if wav.exists():   # fork：已經有 FLAC（新的分軌，舊 WAV 當時刪不掉）：以 FLAC 為準，不能拿舊 WAV 蓋掉
            saved = wav.stat().st_size
            _flush_to_disk(out)
            wav.unlink()
        if name == "mix" or stem_mark(out) != "":   # 轉換過，或讀不到
            return saved
    src = out if out.exists() else wav
    if not src.exists():
        return 0
    st = src.stat()
    pcm, sr = sf.read(str(src), dtype="int16", always_2d=True)   # 只會是 16 位元：stem_mark、_wav_ok 都檢查過
    tmp = base / f"{name}.tmp.flac"
    try:
        size = st.st_size if src == out else _write_pcm(tmp, pcm, sr, "" if name == "mix" else STEM_LOSSLESS)
        if name != "mix" and _write_pcm(tmp, pcm, sr, STEM_REDUCED) > size * 0.9:
            _write_pcm(tmp, pcm, sr, STEM_LOSSLESS)
        # 修改時間照舊（到奈秒）：_stems_sig 用它判斷分軌換過沒有，變了會重量響度、讓正在做的移調版本作廢
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        _flush_to_disk(tmp)
        _replace_retry(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    if src == wav:
        wav.unlink()
    return saved + st.st_size - out.stat().st_size


def compact_song(d: Path, busy=lambda: False, on_fail=lambda e: None) -> int:
    """壓縮一首歌的分軌（含移調版本）、刪掉已經不需要的原始檔。回傳省下的位元組。
    一軌壞掉或正在播放時只跳過那一軌（on_fail），其他的照樣做：不然同一首歌的好檔永遠壓不到。"""
    bases = _compact_bases(d)
    if not bases:
        return 0
    saved = 0
    meta = read_meta(d)

    def fail(what, e):
        log_error(f"compact {d.name} {what}", e)
        on_fail(e)

    for base in bases:   # 原調資料夾的暫存檔是上次中途關閉留下的（壓縮時沒有別的工作會寫），會直接蓋掉
        if busy():
            continue
        for name in ("mix", *STEMS):
            try:
                saved += _compact_stem(base, name)
            except Exception as e:
                fail(f"{base.name}/{name}", e)
    for v in [v for v in _variant_dirs(d) if v.name.startswith("v_k") and _own_dir(v)]:   # 1.3 以前的移調版本，已經用不到
        saved += _tree_info(v)[0]
        shutil.rmtree(v, ignore_errors=True)
        if v.exists():   # 有檔案正在用：只算真的刪掉的
            saved -= _tree_info(v)[0]
            fail(v.name, IOError("舊的移調版本沒有全部刪掉"))
    originals = list(d.glob("original.*")) if (meta.get("steps") or {}).get("import") else []
    if originals and not (_stems_complete(d) and _mix_readable(d)):   # 原始檔可能是唯一能重新分離的來源
        log_error(f"compact {d.name}", IOError("分軌不完整或 mix 讀不到，保留原始檔"))
    else:
        for f in originals:
            try:
                size = f.stat().st_size
                _flush_to_disk(mix_path(d))
                f.unlink()
                saved += size
            except OSError as e:
                fail(f.name, e)
    return saved


COMPACTING: set[str] = set()   # fork：正在壓縮的歌：KEY 轉換要等，不然讀到一半檔案會從 WAV 換成 FLAC
COMPACT_LOCK = threading.Lock()   # fork：壓縮一首、清理一首不同時做：壓縮的暫存檔沿用舊的修改時間，會被清理當成過期的刪掉


def compact_library(report, busy_song=lambda sid: False, before: dict | None = None) -> None:
    """有別的工作在排隊時，每壓縮完一首就讓位（幾百首要半小時以上，錄音評分、匯入不能等那麼久），之後從頭再跑，
    壓縮過的很快跳過。before：讓位前省下多少，接著加。"""
    ensure_lib()
    before = {} if before is None else before
    dirs = [d for d in LIB.iterdir() if _SONG_ID_RE.fullmatch(d.name.lower())]   # 其他條件由 compact_song 檢查：讀不到時只影響那一首
    saved, errors, later = before.get("saved", 0), 0, 0

    def size() -> str:   # 縮不到一成的軌加了標記會多幾十個位元組：不顯示負數
        return f"{saved / 1e9:.1f} GB" if saved >= 1e8 else f"{max(saved, 0) / 1e6:.0f} MB"

    for i, d in enumerate(dirs):
        report(f"壓縮分軌 {i + 1}/{len(dirs)}（已省 {size()}）", i / max(1, len(dirs)))
        got = 0
        failed: list[Exception] = []
        waiting: list[bool] = []

        def busy(sid=d.name.lower(), waiting=waiting) -> bool:   # fork（S3 審查第 2 輪）：佇列用小寫編號登記
            waiting.append(busy_song(sid))
            return waiting[-1]
        COMPACTING.add(d.name.lower())   # 要在第一次問 busy 之前：之後才來的 KEY 轉換會看到它
        try:
            with COMPACT_LOCK:
                got = compact_song(d, busy, failed.append)
            before["saved"] = saved = saved + got   # 每首都記：全部暫停、開播也會從頭再跑
            later += any(waiting) and any(_compactable(f) for b in _compact_bases(d) for f in b.iterdir())
        except Exception as e:
            failed.append(e)
            log_error(f"compact {d.name}", e)
        finally:
            COMPACTING.discard(d.name.lower())
        errors += bool(failed)
        if got > 0 and getattr(report, "others_waiting", bool)():   # 有進展才讓位，不會一直重來
            raise JobDeferred("waiting")
    report(f"完成：省下 {size()}" + (f"，{later} 首正在轉換 KEY，請稍後再壓縮一次" if later else "") + (f"，{errors} 首沒有全部轉換（詳見紀錄）" if errors else ""), 1.0)


def save_stem(base: Path, name: str, y: np.ndarray, sr: int = SR) -> Path:
    """寫入分軌（先寫暫存檔再改名，中途中斷不會留下壞檔），並刪掉同名的舊 WAV。"""
    out = base / f"{name}{STEM_EXT}"
    tmp = base / f"{name}.tmp{STEM_EXT}"
    try:
        write_wav(tmp, y, sr, _new_mark(base, name))
        _flush_if_possible(tmp)   # fork：改完名就斷電的話，會是壞檔、舊的也沒了
        _replace_retry(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)   # fork：磁碟滿了留下的半個檔案會讓「壓縮分軌」跳過整首；換成功的已經不在了
    if STEM_EXT != ".wav":
        (base / f"{name}.wav").unlink(missing_ok=True)
    return out


def _replace_stems(base: Path, stems: dict, sr: int = SR) -> None:
    """fork（70）：幾軌一起換（主唱補回同時改主唱、合音）。全部先寫好暫存檔才換；換之前複製一份原檔，
    換到一半失敗就換回原本的，不會留下一新一舊。用複製不用改名：程式在任何時間點被關掉，分軌檔都還在。
    兩次改名之間被強制關閉、或換回也失敗的，下次開程式或要改這首的分軌之前，由 finish_stem_swap 照 SWAP_FILE 處理完。"""
    tmps: dict[str, Path] = {}
    mixed = False
    try:
        for name, y in stems.items():
            tmps[name] = base / f"{name}.tmp{STEM_EXT}"
            write_wav(tmps[name], y, sr, _new_mark(base, name))
            _flush_if_possible(tmps[name])
        _swap_stems(base, tmps)
    except BaseException as e:
        mixed = getattr(e, "mixed", False)
        raise
    finally:
        if not mixed:   # 一新一舊時，紀錄和還沒換上的新檔都要留著，之後才換得完
            with contextlib.suppress(OSError):   # 換好了，或已經換回原本的
                (base / SWAP_FILE).unlink(missing_ok=True)
            for t in tmps.values():   # 換成功的已經不在了
                t.unlink(missing_ok=True)
    if STEM_EXT != ".wav":
        for name in stems:
            try:   # 新的 FLAC 已經生效（stem_path 先找 FLAC）；舊 WAV 刪不掉只是佔空間，不能讓呼叫端以為沒換成
                (base / f"{name}.wav").unlink(missing_ok=True)
            except OSError as e:
                log_error(f"replace_stems {name}.wav", e)


SWAP_FILE = "stem_swap.json"   # 正在換的分軌：{哪一軌: 新檔的 [大小, 修改時間]}。只在新檔都寫好、還沒全部換完時存在


def _file_id(p: Path) -> list[int]:
    st = p.stat()
    return [st.st_size, st.st_mtime_ns]


def finish_stem_swaps() -> None:
    """fork：上次換分軌換到一半程式被關掉的，把剩下的換完。只換一軌的話，搬動的那段主唱兩軌都有，之後的檢查也看不出來。
    開程式時、排回佇列之前做：還沒有別的工作會寫分軌。"""
    try:
        songs = [d for d in LIB.iterdir() if _SONG_ID_RE.fullmatch(d.name.lower())]
    except OSError as e:   # 不能丟出去：之後還要接著下載、排回佇列
        return log_error("finish_stem_swaps", e)
    for d in songs:
        try:
            if (d / SWAP_FILE).exists() and _own_dir(d):   # 使用者自己放的備份、連到別處的，不碰
                finish_stem_swap(d)
        except Exception as e:   # 被鎖住、硬碟壞軌：紀錄還在，下次開程式、或要改這首的分軌之前再換。別的錯也不能擋住別首和佇列
            log_error(f"finish_stem_swaps {d.name}", e)


def finish_stem_swap(d: Path) -> None:
    """一首歌上次換到一半的分軌：每一軌都還是那時的新檔（還沒換的在暫存檔，換好的在正式檔）就把剩下的換完。
    少了一軌，是換失敗、正在換回原本的時候被關掉：全部換回原本的。照著往前換會變成一新一舊。沒有紀錄就不做。"""
    f = d / SWAP_FILE
    if not f.exists():
        return
    try:
        todo = loads_untrusted(f.read_text("utf-8"))
        todo = {n: (int(todo[n][0]), int(todo[n][1])) for n in STEMS if n in todo}
    except (ValueError, TypeError, LookupError, RecursionError):   # 紀錄壞掉
        todo = {}
    tmps, outs = ({n: d / f"{n}{x}{STEM_EXT}" for n in todo} for x in (".tmp", ""))

    def same(p: Path, name: str) -> bool:
        if not p.exists():
            return False
        (size, at), (want, was) = _file_id(p), todo[name]
        # 歌曲庫複製到隨身碟：時間被取整（exFAT 10 毫秒、FAT 2 秒）
        return size == want and (at == was or at % 10_000_000 == 0 and abs(at - was) <= 2_000_000_000)
    left = [n for n in todo if same(tmps[n], n)]
    invalidate_variants(d)   # 換到一半時做的 KEY 版本是一新一舊的；清不掉、記號也寫不進去就先不換
    if all(n in left or same(outs[n], n) for n in todo):
        for n in left:
            _replace_retry(tmps[n], outs[n])
            print(f"[separate] {d.name}：上次換到一半的 {n} 已換好", flush=True)
        for n in todo:
            if STEM_EXT != ".wav":
                outs[n].with_suffix(".wav").unlink(missing_ok=True)   # 同 _replace_stems
    else:
        for n in todo:
            bak = outs[n].with_name(outs[n].name + ".bak")
            if same(outs[n], n) and bak.exists():
                _replace_retry(bak, outs[n])
            elif same(outs[n], n) and outs[n].with_suffix(".wav").exists():
                outs[n].unlink()   # 原本是舊的 WAV
        for n in left:
            tmps[n].unlink()
    for n in STEMS:
        (d / f"{n}{STEM_EXT}.bak").unlink(missing_ok=True)
    f.unlink()


def _swap_stems(base: Path, tmps: dict) -> None:
    """暫存檔換成正式檔；換到一半失敗就把已經換掉的換回原本的。"""
    baks: dict[str, Path] = {}
    done: list[str] = []
    try:
        for name in tmps:   # 先全部備份再換：兩次改名之間不夾著複製大檔
            out = base / f"{name}{STEM_EXT}"
            if out.exists():   # 原本是舊的 WAV 時新檔寫到 FLAC，不會蓋到它，不用備份
                baks[name] = out.with_name(out.name + ".bak")
                shutil.copy2(out, baks[name])
        if len(tmps) > 1:
            atomic_write_text(base / SWAP_FILE, json.dumps({name: _file_id(t) for name, t in tmps.items()}))
        for name, t in tmps.items():
            _replace_retry(t, base / f"{name}{STEM_EXT}")
            done.append(name)
    except BaseException as failed:
        for name in done:   # 每一軌各自盡力換回；換不回的備份檔留在磁碟上（不在 baks 裡，下面不會刪）
            out = base / f"{name}{STEM_EXT}"
            try:
                if name in baks:
                    _replace_retry(baks.pop(name), out)
                else:
                    out.unlink(missing_ok=True)   # 舊的 WAV 還在，stem_path 會再用它
            except OSError as e:
                failed.mixed = True   # _replace_stems 要留著紀錄
                log_error(f"replace_stems 換回 {name}", e)
        raise
    finally:
        for p in baks.values():
            try:   # 已經換好（或換回）了，備份刪不掉只是佔空間，不能改變結果
                p.unlink(missing_ok=True)
            except OSError as e:
                log_error(f"replace_stems 刪備份 {p.name}", e)


def fit_length(y: np.ndarray, n: int) -> np.ndarray:
    if y.ndim == 1:
        y = np.stack([y, y])
    if y.shape[1] >= n:
        return y[:, :n]
    return np.pad(y, ((0, 0), (0, n - y.shape[1])))


# ---------------------------------------------------------------- 匯入

# ---------------------------------------------------------------- 音量標準化
# 每首歌的響度差很多（YouTube 抓下來的歌常常一首很大聲、一首很小聲）。
# 匯入時用 ITU-R BS.1770（和 YouTube、Spotify 相同的響度標準）量出整首歌的響度，
# 播放時把主唱／合音／伴奏一起調到目標響度。不改動原始檔，關掉「音量標準化」就是原本的音量。
TARGET_LUFS = -16.0


def _biquad(b0, b1, b2, a0, a1, a2):
    return np.array([b0, b1, b2]) / a0, np.array([a0, a1, a2]) / a0


def _k_weight(sr: int):
    """BS.1770 的 K 加權濾波器（高架＋高通），依取樣率計算係數。"""
    import math
    # 第一段：高架濾波器（模擬頭部對高頻的影響）
    G, Q, fc = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    A = 10 ** (G / 40)
    w0 = 2 * math.pi * fc / sr
    alpha = math.sin(w0) / (2 * Q)
    sh = _biquad(A * ((A + 1) + (A - 1) * math.cos(w0) + 2 * math.sqrt(A) * alpha),
                 -2 * A * ((A - 1) + (A + 1) * math.cos(w0)),
                 A * ((A + 1) + (A - 1) * math.cos(w0) - 2 * math.sqrt(A) * alpha),
                 (A + 1) - (A - 1) * math.cos(w0) + 2 * math.sqrt(A) * alpha,
                 2 * ((A - 1) - (A + 1) * math.cos(w0)),
                 (A + 1) - (A - 1) * math.cos(w0) - 2 * math.sqrt(A) * alpha)
    # 第二段：高通濾波器（去掉極低頻）
    Q, fc = 0.5003270373238773, 38.13547087602444
    w0 = 2 * math.pi * fc / sr
    alpha = math.sin(w0) / (2 * Q)
    hp = _biquad((1 + math.cos(w0)) / 2, -(1 + math.cos(w0)), (1 + math.cos(w0)) / 2,
                 1 + alpha, -2 * math.cos(w0), 1 - alpha)
    return sh, hp


def _block_cross(ys: list, sr: int) -> np.ndarray | None:
    """各軌 K 加權後，每個 400 ms 區塊兩兩的內積平均（區塊, 軌, 軌），左右聲道相加；對角線就是功率。
    fork（2.4.4）：分段濾波（每段 10 秒，濾波狀態接著用，數值和整首一次算相同）；整首三軌的 float64 一起放會多用約 1.5 GB。"""
    from scipy.signal import lfilter
    step = int(0.1 * sr)
    n = min(y.shape[1] for y in ys) // step
    if n < 4:
        return None
    zi = [np.zeros((len(ys), ys[0].shape[0], 2)) for _ in range(2)]
    q = [np.zeros((1, len(ys), len(ys)))]
    for i in range(0, n, 100):
        x = np.stack([y[:, i * step:min(i + 100, n) * step] for y in ys]).astype(np.float64)
        for k, (b, a) in enumerate(_k_weight(sr)):
            x, zi[k] = lfilter(b, a, x, axis=2, zi=zi[k])
        x = x.reshape(len(ys), -1, x.shape[2] // step, step).transpose(2, 0, 1, 3).reshape(-1, len(ys), x.shape[1] * step)
        q.append(x @ x.transpose(0, 2, 1))
    c = np.cumsum(np.concatenate(q), axis=0)
    return (c[4:] - c[:-4]) / (4 * step)


def _block_power(y: np.ndarray, sr: int) -> np.ndarray | None:
    """K 加權後每個 400 ms 區塊（重疊 75%）的功率，左右聲道相加。"""
    z = _block_cross([np.atleast_2d(y)], sr)   # fork：分段濾波，整首的 float64 不會一起放在記憶體
    return None if z is None else z[:, 0, 0]


def integrated_loudness(y: np.ndarray, sr: int) -> float | None:
    """整首歌的響度（LUFS）。y 為 (聲道, 取樣) 或單聲道。太安靜量不到時回傳 None。"""
    return _loudness_of(_block_power(y, sr))


def _loudness_of(zsum: np.ndarray | None) -> float | None:
    if zsum is None:
        return None
    lk = -0.691 + 10 * np.log10(np.maximum(zsum, 1e-12))
    keep = lk > -70                                         # 絕對門檻：去掉靜音
    if not keep.any():
        return None
    rel = -0.691 + 10 * np.log10(zsum[keep].mean()) - 10    # 相對門檻：去掉比平均小 10 LU 的段落
    keep &= lk > rel
    if not keep.any():
        return None
    return round(float(-0.691 + 10 * np.log10(zsum[keep].mean())), 2)


def measure_loudness(d: Path) -> dict:
    """量原曲的響度與峰值，記在 meta（只算一次）。"""
    meta = read_meta(d)
    if meta.get("lufs") is not None or not mix_path(d).exists():
        return meta
    try:
        y = read_audio(mix_path(d))
        lufs = integrated_loudness(y, SR)
        peak = float(np.max(np.abs(y))) if y.size else 0.0
        return update_meta(d, lufs=lufs, peak_db=round(20 * np.log10(max(peak, 1e-6)), 2))
    except Exception:
        traceback.print_exc()
        return meta


NORM_MIN_DB, NORM_MAX_DB = -15.0, 24.0   # 2.4.5：上限 12 → 24；早期專輯音量很小（〈天黑黑〉-38 LUFS），12 dB 補不滿


def _stems_sig(d: Path) -> str:
    try:
        return "|".join(str(p.stat().st_mtime_ns) for p in (mix_path(d), *(stem_path(d, k) for k in STEMS)))
    except OSError:
        return ""


def measure_stem_loudness(d: Path) -> dict:
    """1.6.5：量「主唱／合音／伴奏」每一種開關組合的響度（共 7 種）。
    只用整首歌的響度來調音量時，關掉原唱（卡拉OK）後的音量會差很多：
    人聲很突出的歌，拿掉人聲後伴奏會小聲很多。分軌之間有相關性，不能把各軌響度直接相加，
    所以連同兩兩的內積一起算，和實際混起來量相同。分軌重新處理過（例如精細分離）會自動重算。"""
    meta = read_meta(d)
    sig = _stems_sig(d)
    if not sig or (meta.get("combo_lufs") and meta.get("combo_lufs_sig") == sig):
        return meta
    try:
        from concurrent.futures import ThreadPoolExecutor
        # 濾波是線性的：每軌只要讀取、濾波一次；混起來的功率＝各軌功率＋兩兩內積的兩倍，不用真的混 7 次
        with ThreadPoolExecutor(3) as ex:
            z = _block_cross(list(ex.map(lambda k: read_audio(stem_path(d, k)), STEMS)), SR)
        out = {}
        for mask in range(1, 8):
            key = "".join("1" if mask >> (2 - i) & 1 else "0" for i in range(3))   # 順序：主唱、合音、伴奏
            on = [i for i in range(3) if key[i] == "1"]
            tot = None if z is None else z[:, on][:, :, on].sum(axis=(1, 2))
            v = _loudness_of(tot)
            out[key] = None if v is None else round(float(v), 2)
        return update_meta(d, combo_lufs=out, combo_lufs_sig=sig)
    except Exception:
        traceback.print_exc()
        return meta


def _combo_key(combo: dict, gains: dict) -> str:
    """算響度用的音軌組合：音量 ≥ 0.5 的軌。fork：低於 0.5、但實際上比那些軌加起來還大聲的也算：
    不然卡拉OK 時把伴奏拉到 45%，會照幾乎沒聲音的合音軌加到上限，一下子變得很大聲。伴奏只要有開就當成 50% 來比：
    照實際音量比的話，拉到更低時又會換成照合音，反而變大聲。和 engine.ts 的 comboKey 相同。"""
    vol = {k: gains.get(k, 1) or 0 for k in STEMS}
    power = {k: 0.0 if (v := combo.get("".join("1" if x == k else "0" for x in STEMS))) is None
             else (max(vol[k], 0.5) if k == "inst" and vol[k] else vol[k]) ** 2 * 10 ** (v / 10) for k in STEMS}
    on = {k for k in STEMS if vol[k] >= 0.5}
    if on:
        for k in sorted((k for k in STEMS if k not in on), key=lambda k: -power[k]):
            if power[k] > sum(power[x] for x in on):
                on.add(k)
    return "".join("1" if k in on else "0" for k in STEMS)


def norm_gain_db(meta: dict, gains: dict | None = None) -> float:
    """播放時要加減幾 dB 才會到目標響度。小聲的歌最多加 24 dB（超過的部分由播放端的限幅器處理）。
    gains 是各音軌的音量：有組合響度時，用開著的音軌（見 _combo_key）那一種組合的響度計算，
    所以卡拉OK（關掉原唱）時伴奏也會調到一致的大小；拉桿的細部調整仍然照你設的比例。"""
    combo = meta.get("combo_lufs") or {}
    if gains is not None and combo:
        key = _combo_key(combo, gains)
        if combo.get(key) is not None:
            return round(float(np.clip(TARGET_LUFS - combo[key], NORM_MIN_DB, NORM_MAX_DB)), 2)
    lufs = meta.get("lufs")
    if lufs is None:
        return 0.0
    return round(float(np.clip(TARGET_LUFS - lufs, NORM_MIN_DB, NORM_MAX_DB)), 2)


def _keep_source(d: Path, src: Path, n: int) -> bool:
    """fork：匯入的檔案留著當原曲（source.*），不另存 mix.flac。回傳有沒有留；沒留時照舊存 mix.flac。n：解碼後的取樣數。
    不到 16 位元 PCM 的 25% 才留（docs/stem-compression-plan.md 第 5 節）：YouTube 約 10%、MP3 320k 約 23%；一般的 FLAC、
    影片檔比較大。WAV 沒有壓縮過，低取樣率的也不留；叫 .tmp、.part 的，搬移歌曲庫、定期清理會當成暫存檔。"""
    if src.name.startswith("source."):   # 上次改名後、記下「已匯入」之前程式關閉：這是唯一的一份，不能動
        return True
    if re.fullmatch(r"\.(wav|tmp|part.*)", src.suffix.lower()) or src.stat().st_size > 0.25 * 4 * n:
        return False
    try:
        _flush_to_disk(src)   # 之後只剩這一份
        for f in (*d.glob("source.*"), *d.glob("mix.flac"), *d.glob("mix.wav")):   # 先刪：mix_path 會先用舊的 mix
            f.unlink()
        _replace_retry(src, d / f"source{src.suffix}")
        return True
    except OSError as e:
        log_error("import: keep source", e)
        return False


def _read_original(src: Path) -> np.ndarray:
    from leihu.audio_io import TooLong
    try:
        return read_audio(src)
    except TooLong as e:
        raise UserError("這個檔案太長，沒辦法匯入。請先剪成一首一首的檔案") from e
    except Exception as e:
        raise UserError(
            f"無法讀取這個音訊檔（{src.suffix}）。wav、mp3、flac、ogg 可直接讀；"
            "m4a/aac 需要先安裝 ffmpeg。") from e


def step_import(d: Path, report) -> None:
    report("讀取音訊", 0.02)
    meta = read_meta(d)
    # fork：還沒下載完（下載成功才清掉 dl_state），資料夾裡可能是半個檔案，檔名看不出來。預先下載好的除外
    if meta.get("dl_state") and not meta.get("prefetched"):
        raise UserError("這首歌還沒從 YouTube 下載完。排隊中的會自動處理，取消或失敗的請按「重新下載」")
    src = _find_original(d) or next(d.glob("source.*"), None)
    if src is None:
        raise UserError("找不到這首歌的原始音訊檔，請重新匯入")
    y = _read_original(src)
    mix = None if _keep_source(d, src, y.shape[1]) else save_stem(d, "mix", y)
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    lufs = integrated_loudness(y, SR)
    with _META_LOCK:   # fork：讀出 steps 到寫回之間不讓別的執行緒改，免得蓋掉別人剛記下的步驟
        steps = read_meta(d).get("steps", {})
        steps["import"] = True
        update_meta(d, duration=round(y.shape[1] / SR, 3), steps=steps,
                    lufs=lufs, peak_db=round(20 * np.log10(max(peak, 1e-6)), 2))
        if meta.get("dl_state"):   # fork：預先下載好、還沒輪到就先處理：歌名不再標「排隊下載」，重開也不會再下載
            update_meta(d, prefetched=False)
            set_dl_state(d, None)
    # 記好「已匯入」才刪原始檔：中途失敗時原始檔還在，重做匯入讀得到（mix 已經是同一首歌，統一成 44.1 kHz）
    try:
        if mix:
            _flush_to_disk(mix)
        for f in (*d.glob("original.*"), *(d.glob("source.*") if mix else ())):
            f.unlink(missing_ok=True)
    except OSError as e:   # fork：磁碟不支援，或檔案一直被佔住：先留著原始檔，「壓縮分軌」會再確認並刪掉，不能讓匯入失敗
        log_error("import: keep original", e)


# ---------------------------------------------------------------- 分離

_load_part("separation")


# ---------------------------------------------------------------- 音高

PITCH_NOTE = "旋律分析模型 urktv 無法使用"
_PITCH_BAD = {"on": False, "why": ""}   # 這次執行 urktv 下載失敗或跑不起來：先用 CREPE，不要每首歌都再試一次（重開練唱台再試）


def _pitch_onnx_wanted(cfg: dict) -> bool:
    """fork：旋律分析該不該用 urktv（ONNX，只用 CPU，一首約 3 秒）。設定選了、而且有 onnxruntime 才用。"""
    import importlib.util
    return cfg.get("pitch_model") == "urktv" and importlib.util.find_spec("onnxruntime") is not None


def _pitch_onnx_ready(cfg: dict) -> bool:
    size, sha, _ = MODEL_FILES[PITCH_ONNX]
    return _pitch_onnx_wanted(cfg) and not _PITCH_BAD["on"] and _model_file_ok(MODELS / "uvr" / PITCH_ONNX, size, sha)


def _fetch_pitch_model(cfg: dict, report) -> None:
    """還沒有 urktv 模型就先下載（48 MB），失敗時這次執行改用 CREPE。report 讓下載中也能停止、暫停。"""
    if _PITCH_BAD["on"] or not _pitch_onnx_wanted(cfg) or _pitch_onnx_ready(cfg):
        return
    try:
        ensure_model(PITCH_ONNX, _dl_report(report, "旋律分析模型", 0.55))
    except JobCancelled:   # 停止、暫停、開播延後：不是下載失敗
        raise
    except Exception as e:
        _PITCH_BAD.update(on=True, why="下載失敗")
        log_error("下載旋律分析模型失敗，改用 CREPE", e)


def _pitch_onnx(y16: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """用 urktv 分析，回傳每 10 ms 的（f0, 把握度）。30 秒一段、前後多聽 1 秒，每段各自解碼，記憶體不會隨歌長增加。"""
    import onnxruntime as ort
    opt = ort.SessionOptions()
    # 最多 4 條執行緒：實測 12 條沒有更快，只會多佔 CPU。核心少的電腦照 CPU 處理程式的上限（一半的核心）
    opt.intra_op_num_threads = min(4, int(os.environ.get("OMP_NUM_THREADS") or 4))
    sess = ort.InferenceSession(str(MODELS / "uvr" / PITCH_ONNX), opt, providers=["CPUExecutionProvider"])
    chunk, ctx, parts = 30 * PITCH_SR, PITCH_SR, []
    for a in range(0, max(len(y16), 1), chunk):
        lo, end = max(0, a - ctx), min(a + chunk, len(y16))
        n = (end - a) // HOP + (end == len(y16))   # 最後一段多一格（1 + 長度 // HOP）
        seg = np.asarray(y16[lo:a + chunk + ctx], dtype=np.float32)
        seg = np.pad(seg, (0, max(0, 2048 - len(seg))))   # 模型的一個視窗是 1024 點，太短會失敗
        got = decode_salience(sess.run(None, {"audio": seg[None]})[0][0])
        parts.append([v[(a - lo) // HOP:][:n] for v in got])
    f0, conf = (np.concatenate(v) for v in zip(*parts, strict=True))
    return f0, conf


def track_pitch(y16: np.ndarray, cfg: dict | None = None, strict: bool = False) -> np.ndarray:
    """16 kHz 單聲道 → 每 10 ms 一個 MIDI 音高（無聲為 NaN）。
    2.1.1：用 torchcrepe（顯示卡）時在子程式裡跑，主程式不載入 CUDA。"""
    cfg = cfg or load_config()
    if not IN_WORKER and _pitch_onnx_ready(cfg):
        import gpu_worker as G
        try:
            midi = G.call("pitch", np.ascontiguousarray(y16, dtype=np.float32), {**cfg, "_onnx": True}, strict, cpu=True)
            if "_used_onnx" in cfg:
                cfg["_used_onnx"] = True
            return midi
        except (RuntimeError, UserError) as e:   # 模型在這台電腦跑不起來、CPU 處理程式開不起來：照舊用 CREPE
            _PITCH_BAD.update(on=True, why="在這台電腦跑不起來")
            log_error("urktv 旋律分析失敗，改用 CREPE", e)
    if not IN_WORKER and module_status()["crepe"]:
        import gpu_worker as G
        # 直播中（含錄音評分）：在只用 CPU 的處理程式裡分析，不跟直播軟體、VTube Studio 搶顯示卡
        cpu = bool(cfg.get("_cpu")) or bool(live_status(cfg)["hold"])
        if strict and not cpu and not parallel_ok() and G._GPU_GATE.locked():
            cpu = True   # 錄音評分不要等顯示卡上的分離做完：先用 CPU 分析
        return G.call("pitch", np.ascontiguousarray(y16, dtype=np.float32), cfg, strict, cpu=cpu)
    return _track_pitch_local(y16, cfg, strict)


def _track_pitch_local(y16: np.ndarray, cfg: dict | None = None, strict: bool = False) -> np.ndarray:
    """16 kHz 單聲道 → 每 10 ms 一個 MIDI 音高（無聲為 NaN）。

    strict=True 用於麥克風錄音：門檻較嚴、依背景噪音決定靜音門檻，並去掉每個音頭尾的滑落／滑入
    （聲音變弱時音高分析會往下掉，畫出來像垂直往下的線，也會拉低評分）。"""
    import librosa
    cfg = cfg or load_config()
    n_frames = 1 + len(y16) // HOP
    f0 = per = None
    if cfg.get("_onnx"):   # track_pitch 確認過模型；失敗時由它改用 CREPE
        f0, per = _pitch_onnx(y16)
        voiced = per > 0.2 if strict else grow_voiced(per, 0.1, 0.05)
    elif module_status()["crepe"]:
        import torch
        import torchcrepe
        dev = "cuda:0" if cuda_ok() else "cpu"
        model = cfg.get("pitch_model", "auto")
        if model not in ("full", "tiny"):
            model = "full" if dev != "cpu" else "tiny"   # CPU 跑 full 太慢
        x = torch.from_numpy(np.ascontiguousarray(y16)).unsqueeze(0)
        with torch.no_grad():
            f, p = torchcrepe.predict(
                x, PITCH_SR, HOP, 65.0, 1100.0, model,
                decoder=torchcrepe.decode.viterbi, return_periodicity=True,
                batch_size=512, device=dev)
            p = torchcrepe.filter.median(p, 3)
        f0 = f[0].cpu().numpy()
        per = p[0].cpu().numpy()
        # 原唱：把「確定有聲音」的段落往前後延伸到中等把握的影格（氣音、咬字、尾音），減少旋律斷斷續續
        voiced = per > 0.6 if strict else grow_voiced(per, 0.45, 0.22)
    else:
        f0, voiced, _ = librosa.pyin(y16, fmin=65, fmax=1100, sr=PITCH_SR,
                                     frame_length=1024, hop_length=HOP)
    rms = librosa.feature.rms(y=y16, frame_length=1024, hop_length=HOP)[0]
    m = min(len(f0), len(rms), n_frames)
    f0, voiced, rms = f0[:m], voiced[:m], rms[:m]
    gate = rms < max(float(rms.max(initial=0.0)) * 0.03, 1e-4)   # 空音訊（m == 0）時 max() 會丟 ValueError
    if strict and m:
        floor = float(np.percentile(rms, 10))   # 背景噪音
        gate |= rms < max(floor * 4, float(np.percentile(rms, 95)) * 0.06)
    midi = np.full(m, np.nan, dtype=np.float32)
    ok = voiced & ~gate & np.isfinite(f0) & (f0 > 0)
    midi[ok] = 69 + 12 * np.log2(f0[ok] / 440.0)
    if strict:
        midi[midi < 36] = np.nan   # 低於 C2 不可能是歌聲
        midi = trim_glides(midi)
        return clean_pitch(midi)
    return fix_octaves(bridge_gaps(clean_pitch(midi)), rms, y16)


PITCH_ALGO = 2   # 1.4.2：旋律分析改良（補斷點、修八度）；舊的歌可以重新分析旋律
PITCH_ALGO_ONNX = 100   # fork：用 urktv 分析的。從 100 開始，上游之後的 3、4… 才不會和它混在一起（寫進 meta.json 後不好改）


def pitch_algo(cfg: dict) -> int:
    """照目前的設定，歌的旋律該是第幾版；比它舊的歌會提示可以重新分析。"""
    return PITCH_ALGO_ONNX if _pitch_onnx_wanted(cfg) else PITCH_ALGO


def analysis_vocal(d: Path) -> np.ndarray:
    """旋律分析與歌詞辨識用的人聲（16 kHz 單聲道）。
    1.6.5：多人輪流唱的歌（例如 S.H.E），分離模型常把某位成員唱的整句歸到「合音」，主唱軌就斷斷續續；
    這種歌設定成「合唱模式」後，改用主唱＋合音一起分析，音高追蹤會跟著當下最大聲（通常就是旋律）的那個人。"""
    lead = read_audio(stem_path(d, "lead"), sr=PITCH_SR, mono=True, fallback=False)
    if read_meta(d).get("vocal_mode") == "all" and stem_path(d, "back").exists():
        back = read_audio(stem_path(d, "back"), sr=PITCH_SR, mono=True, fallback=False)
        n = min(len(lead), len(back))
        lead = lead[:n] + back[:n]
    return lead


_PITCH_LOCK = threading.Lock()


def step_pitch(d: Path, cfg: dict, report) -> None:
    report("分析主唱旋律" if read_meta(d).get("vocal_mode") != "all" else "分析旋律（合唱模式：主唱＋合音）", 0.55)
    y16 = analysis_vocal(d)
    _fetch_pitch_model(cfg, report)   # 在鎖外面：下載時不擋住另一首
    cfg = {**cfg, "_used_onnx": False}   # track_pitch 真的用 urktv 分析出來才會改成 True
    with _PITCH_LOCK:   # 重疊處理時一次只分析一首的旋律（模型共用、也比較省顯示卡記憶體）
        midi = track_pitch(y16, cfg)
    notes = segment_notes(midi)
    data = {
        "hop": HOP_S,
        "midi": [None if np.isnan(v) else round(float(v), 2) for v in midi],
        "notes": notes,
    }
    atomic_write_text(d / "pitch.json", json.dumps(data, separators=(",", ":")))
    free_gpu()
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        meta = read_meta(d)
        meta["steps"]["pitch"] = True
        # 該用 urktv 卻用了 CREPE（下載失敗、跑不起來）：記成舊版，之後仍會提示可以重新分析
        meta["pitch_algo"] = PITCH_ALGO_ONNX if cfg["_used_onnx"] else PITCH_ALGO
        notes = [x for x in meta.get("notes", []) if not x.startswith(PITCH_NOTE)]
        if meta["pitch_algo"] < pitch_algo(cfg):   # fork：選了 urktv 卻用不了：不說的話「更新旋律分析」按幾次都還在
            notes.append(f"{PITCH_NOTE}（{_PITCH_BAD['why']}），這首先用 CREPE 分析。重開練唱台後，按「更新旋律分析」會再試一次")
        elif cfg.get("pitch_model") == "urktv" and not cfg["_used_onnx"]:   # 再試也沒用：不提示更新，只說原因
            notes.append(f"{PITCH_NOTE}（沒有安裝 onnxruntime），這首用原本的方法分析")
        if notes != meta.get("notes", []):
            meta["notes"] = notes
        meta.pop("pitch_stale", None)   # fork（69、70）：分軌改過之後的旋律已經重新分析
        meta.pop("group_auto_pending", None)   # fork（2.4.0 審查 A）：旋律寫好才清，分析失敗時下次仍用合唱模式重做
        write_meta(d, meta)


def load_pitch(d: Path) -> tuple[np.ndarray, list]:
    data = json.loads((d / "pitch.json").read_text("utf-8"))
    midi = np.array([np.nan if v is None else v for v in data["midi"]], dtype=np.float32)
    return midi, data["notes"]


# ---------------------------------------------------------------- 歌詞

# Whisper 在間奏、沒有人聲的地方常會「聽到」訓練資料裡影片字幕的片頭片尾字樣，這些句子直接丟掉
HALLUCINATION = re.compile(
    r"字幕|訂閱|订阅|點贊|点赞|感謝觀看|感谢观看|Amara|請不吝|请不吝|明鏡|明镜"
    r"|優優獨播|优优独播|獨播劇場|独播剧场|YoYo\s*Television|Television\s*Series|Series\s*Exclusive"
    r"|ご視聴|チャンネル登録|시청해\s*주셔서|구독"
    r"|thanks?\s+(you\s+)?for\s+watching|please\s+subscribe|subtitles?\s+by", re.I)


def strip_hallucinations(lrc: str) -> str:
    """把辨識結果裡的幻覺句子拿掉（1.6.5 以前辨識的歌，開啟時順便清理）。"""
    out = [l for l in lrc.splitlines() if not HALLUCINATION.search(re.sub(r"^(\[[^\]]*\])+", "", l))]
    return "\n".join(out) + ("\n" if lrc.endswith("\n") and out else "")
PUNCT_END = "，。！？、,.!?;；：:…"


def is_japanese(text: str) -> bool:
    """文字裡有一定比例的平假名／片假名 → 日文（日文的漢字不能轉成台灣繁體，例如「来」會被改成「來」）。"""
    kana = len(re.findall(r"[\u3040-\u30fa\u30fc-\u30ff]", text or ""))   # fork：不含「・」，中文也用它隔開人名
    han = len(re.findall(r"[\u3400-\u9fff]", text or ""))
    return kana >= 3 and kana >= 0.15 * (kana + han)


_S2TW = None
_SIMP_CACHE: dict = {}
# 「回」在台灣幾乎都寫「回」；OpenCC 會把「回路」「回响」等詞換成「迴」，連「擠回路邊」也被斷成「擠／迴路／邊」。
# 只有這些詞照慣例保留「迴」，其他一律改回原本的「回」
_HUI_KEEP = ("輪迴", "巡迴", "迂迴", "迴旋", "迴盪", "迴蕩", "迴響", "迴廊", "迴避", "迴轉", "迴紋", "迴腸",
             "千迴百轉", "百轉千迴", "峰迴路轉", "迴光返照", "迴音")
# fork（2.3.6 同步審查）：「迴圈」「遞迴」是舊版 s2twp 把「循環」「遞歸」換成的電腦用語，不是「回」被改錯。
# fix_hui_library 開程式就先跑，改成「回圈」「遞回」之後 twp_fix_library 就對不到原文、修不回「循環」
_HUI_KEEP += ("迴圈", "遞迴")


def _s2tw():
    global _S2TW
    if _S2TW is None:
        from opencc import OpenCC
        for conf in ("s2tw", "s2tw.json"):
            try:
                _S2TW = OpenCC(conf)
                break
            except Exception:
                continue
    return _S2TW


def _has_simplified(line: str, cc) -> bool:
    """這一行有沒有簡體字（單一個字轉換後會變的字，例如「说」「们」）。全是繁體或中簡共用字的行就不轉。"""
    for ch in line:
        if not ("\u3400" <= ch <= "\u9fff"):
            continue
        v = _SIMP_CACHE.get(ch)
        if v is None:
            v = _SIMP_CACHE[ch] = cc.convert(ch) != ch
        if v:
            return True
    return False


def fix_hui(src: str, out: str) -> str:
    """轉換前是「回」、轉換後變成「迴」的地方改回「回」（保留「輪迴」「巡迴」這類慣用「迴」的詞）。"""
    if "迴" not in out or len(src) != len(out):
        return out
    keep = set()
    for w in _HUI_KEEP:
        for m in re.finditer(w, out):
            keep.update(range(m.start(), m.end()))
    return "".join("回" if (c == "迴" and src[i] == "回" and i not in keep) else c for i, c in enumerate(out))


def to_taiwan(text: str) -> str:
    if is_japanese(text):
        return text
    try:
        cc = _s2tw()
    except ImportError:
        return text
    if cc is None:
        return text
    # 只做簡體→繁體的字形轉換（s2tw）。以前用的 s2twp 還會把詞換成台灣慣用語
    # （例如「信息→資訊」「出租車→計程車」），會改到歌詞原本的用字，所以不用。
    # 2.3.6：一行一行看，本來就是繁體的行完全不動（線上歌詞很多已經是繁體，
    # 再轉一次反而會被詞庫改字，例如「擠回路邊」→「擠迴路邊」）；有簡體字的行才轉
    out = []
    for line in text.split("\n"):
        if not _has_simplified(line, cc):
            out.append(line)
            continue
        try:
            out.append(fix_hui(line, cc.convert(line)))
        except Exception:
            out.append(line)
    return "\n".join(out)


def fix_hui_text(text: str) -> str:
    """修正舊版已經存下來的「迴」（2.3.6 以前轉換時誤改的）：沒有對照的原文，只能看詞。"""
    if "迴" not in text:
        return text
    keep = set()
    for w in _HUI_KEEP:
        for m in re.finditer(w, text):
            keep.update(range(m.start(), m.end()))
    return "".join("回" if (c == "迴" and i not in keep) else c for i, c in enumerate(text))


def _whisper_model(cfg, raise_oom: bool = False, cpu_int8: bool = False):
    """raise_oom（fork，Codex r2-3）：顯示卡記憶體不夠時直接丟出去，不改用 CPU（重疊處理時交給佇列）。
    cpu_int8（fork，8c）：直接用 CPU int8（ROCm 的顯示卡子程式改派過來時，同原本顯示卡失敗後的退回）。"""
    try:
        import torch  # noqa: F401  Whisper 需要的 cublas64_12.dll 由 PyTorch 提供
    except Exception:
        pass
    from faster_whisper import WhisperModel

    from leihu import rocm
    root = str(MODELS / "whisper")
    name = cfg.get("whisper_model") or "large-v3-turbo"
    lean = cpu_int8
    if cfg.get("low_memory") and not lean:   # fork：省記憶體模式：沒有 NVIDIA 時直接用 int8（峰值少約 1.6 GB、快約四成，難唱的歌可能漏幾句）
        import ctranslate2
        lean = not ctranslate2.get_cuda_device_count()
    if not lean:   # fork：省記憶體模式直接走下面的 CPU int8，失敗時不必重試一次一樣的載入
        rocm.guard_gpu_ct2()   # fork（8c）：放在 try 外面，不會被下面的 except Exception 吃掉
        try:
            model = WhisperModel(name, device="auto", compute_type="default", download_root=root)
            if model.model.device != "cuda":
                return model
            try:
                # 有 NVIDIA 顯示卡時 device="auto" 一定選顯示卡，但裝的是 CPU 版 PyTorch 時沒有 cublas64_12.dll。
                # 這時第一次運算會出錯，之後的 transcribe 卻會一直卡住、按停止也沒用，所以先試算一小段確認
                model.detect_language(np.zeros(16000, dtype=np.float32), vad_filter=False)
                return model
            except RuntimeError as e:
                if raise_oom and "out of memory" in str(e).lower():
                    raise
                print(f"[lyrics] 顯示卡無法執行語音辨識，改用 CPU（比較慢）：{e}", flush=True)
                del model
        except Exception as e:
            if raise_oom and "out of memory" in str(e).lower():
                raise
            traceback.print_exc()
    rocm.guard_cpu_whisper()   # fork（8c）：ROCm 時載過 torch 的行程不建 CPU 模型
    try:
        return WhisperModel(name, device="cpu", compute_type="int8", download_root=root)
    except Exception as e:
        raise UserError(f"載入語音辨識模型 {name} 失敗（第一次使用需要連網下載）：{e}") from e


def _collect_words(segs, dur: float, report, stats: list | None = None) -> list:
    """逐段取出辨識結果，同時更新進度；使用者按「停止」時在這裡停下。stats 會收到每段的可信度資料。"""
    words = []
    for s in segs:
        done = min(1.0, (s.end or 0) / max(dur, 1))
        report(f"辨識歌詞 {int(s.end // 60)}:{int(s.end % 60):02d} / {int(dur // 60)}:{int(dur % 60):02d}",
               0.75 + 0.19 * done)
        words.extend(s.words or [])
        if stats is not None:
            stats.append({"start": s.start, "end": s.end, "lp": getattr(s, "avg_logprob", 0.0),
                          "cr": getattr(s, "compression_ratio", 1.0), "ns": getattr(s, "no_speech_prob", 0.0),
                          "text": s.text or ""})
    return words


LANG_NAMES = {"zh": "中文", "ja": "日文", "en": "英文", "ko": "韓文", "yue": "粵語"}


def _sung_windows(y16: np.ndarray, n: int = 3, win: float = 30.0) -> np.ndarray:
    """主唱聲音最多的幾段（每段 30 秒）接起來，用來判斷語言。
    以前先對整首歌跑一次語音偵測（VAD）再判斷，比較慢；主唱軌本來就只有人聲，直接挑最大聲的段落即可。"""
    sr = PITCH_SR
    W = int(win * sr)
    if len(y16) <= W:
        return y16.astype(np.float32)
    hop = sr // 2
    e = np.array([float(np.sqrt(np.mean(y16[i:i + hop] ** 2))) for i in range(0, len(y16) - hop + 1, hop)])
    k = W // hop
    sums = np.convolve((e > max(1e-4, np.median(e) * 0.5)).astype(np.float32) * e, np.ones(k), "valid")
    picks: list[int] = []
    for i in np.argsort(-sums):
        if all(abs(int(i) - j) >= k for j in picks):
            picks.append(int(i))
        if len(picks) >= n:
            break
    return np.concatenate([y16[j * hop:j * hop + W] for j in sorted(picks)]).astype(np.float32)


def pick_language(model, y16: np.ndarray, want: str, per_song: bool) -> tuple[str | None, str]:
    """決定辨識語言。回傳 (語言, 說明)。

    每首歌個別指定的語言一定照用。全域設定是某個語言（例如中文）時，如果偵測到明顯是別的語言
    （例如日文歌），改用偵測到的語言，避免把日文硬辨識成中文。設定是自動時直接用偵測結果。"""
    if per_song and want:
        return want, ""
    t0 = time.time()
    try:
        det, prob, _ = model.detect_language(_sung_windows(y16), vad_filter=False, language_detection_segments=3)
    except Exception:
        traceback.print_exc()
        return (want or None), ""
    print(f"[lyrics] 偵測語言 {det} {prob:.2f}（設定 {want or '自動'}，{time.time() - t0:.1f} 秒）", flush=True)
    if want and det != want and prob >= 0.7:
        return det, f"偵測到這首是{LANG_NAMES.get(det, det)}歌，改用{LANG_NAMES.get(det, det)}辨識"
    if want:
        return want, ""
    return (det if prob >= 0.5 else None), ""


def lyric_quality(stats: list, words: list, d: Path, lines: list) -> dict:
    """判斷辨識結果可不可靠（Whisper 的可信度指標＋和主唱有聲音的時間對不對得上）。"""
    total = sum(max(0.0, s["end"] - s["start"]) for s in stats) or 0.0
    bad = sum(max(0.0, s["end"] - s["start"]) for s in stats if s["lp"] < -1.0 or s["cr"] > 2.4)
    lp = (sum(s["lp"] * max(0.0, s["end"] - s["start"]) for s in stats) / total) if total else -9.0
    chars = sum(len(re.sub(r"\s", "", l["text"])) for l in lines)
    texts = [_norm(l["text"]) for l in lines if _norm(l["text"])]
    loop, run = 0, 1   # 同一句「連續」重複很多次：Whisper 卡住的典型症狀（副歌隔一段重複不算）
    for a, b in zip(texts, texts[1:]):
        run = run + 1 if a == b else 1
        loop = max(loop, run)
    sung = 0.0
    try:   # 主唱有聲音（有旋律）的總時間
        pj = json.loads((d / "pitch.json").read_text("utf-8"))
        sung = sum(1 for v in pj["midi"] if v is not None) * pj.get("hop", HOP_S)
    except Exception:
        pass
    spoken = sum(max(0.0, (w.end or 0) - (w.start or 0)) for w in words)
    cover = min(1.0, spoken / sung) if sung > 5 else None
    q = {"lp": round(lp, 3), "bad": round(bad / total, 3) if total else 1.0, "chars": chars,
         "loop": loop, "cover": None if cover is None else round(cover, 3)}
    reasons = []
    if chars < 15:
        reasons.append("幾乎沒有辨識出文字")
    if q["bad"] > 0.5:
        reasons.append("大部分段落的辨識把握很低")
    if lp < -1.1:
        reasons.append("整體辨識把握很低")
    if loop >= 5:
        reasons.append("同一句連續重複太多次")
    if cover is not None and cover < 0.25:
        reasons.append("有唱歌的地方大多沒有辨識出字")
    q["ok"] = not reasons
    q["reasons"] = reasons
    return q


# 這次執行裡每首歌手動儲存歌詞的次數：內容和原本一樣的儲存也要分得出來
MANUAL_SAVES: dict[str, int] = {}


def _read_lyrics(d: Path) -> str:
    try:
        return (d / "lyrics.lrc").read_text("utf-8")
    except FileNotFoundError:
        return ""


def step_lyrics(d: Path, cfg: dict, report) -> None:
    if not module_status()["whisper"]:
        raise UserError("沒有安裝 faster-whisper，無法辨識歌詞")
    from types import SimpleNamespace
    import gpu_worker as G
    # 工作排入時的歌詞（process_song 帶進來；直接呼叫時看現在）：之後手動儲存過就不覆蓋
    lrc_before = cfg.get("_lrc_before")
    if lrc_before is None:
        lrc_before = _read_lyrics(d)
    saves_before = cfg.get("_manual_saves")
    if saves_before is None:
        saves_before = MANUAL_SAVES.get(d.name, 0)
    report("載入語音辨識模型（第一次會下載）", 0.7)
    y16 = analysis_vocal(d)
    meta0 = read_meta(d)
    song_lang = meta0.get("lyrics_language")          # 這首歌個別指定的語言（None＝依設定）
    want = song_lang if song_lang is not None else (cfg.get("lyrics_language") or "")
    # 2.1.1：載入模型、判斷語言、辨識都在顯示卡子程式裡跑（CTranslate2 的顯示卡記憶體才放得乾淨）
    overlapping = getattr(G.CURRENT, "overlapping", None)   # fork（36、Codex r2-3）：重疊處理時 OOM 交給佇列
    r = G.call("whisper", np.ascontiguousarray(y16, dtype=np.float32), cfg, want, song_lang is not None,
               raise_oom=bool(overlapping and overlapping()), progress=report)
    words = [SimpleNamespace(**w) for w in r["words"]]
    stats = r["stats"]
    lang, lang_note = r["lang"], r["lang_note"]
    info = SimpleNamespace(language=r["language"])

    lines, cur = [], []

    def flush():
        if not cur:
            return
        text = "".join(w.word for w in cur).strip()
        text = re.sub(f"[{re.escape(PUNCT_END)}]", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        if text and not HALLUCINATION.search(text):
            lines.append({"t": round(cur[0].start, 2), "end": round(cur[-1].end, 2), "text": text})
        cur.clear()

    for w in words:
        if not w.word.strip():
            continue
        if cur:
            gap = w.start - cur[-1].end
            length = len("".join(x.word for x in cur).strip())
            if gap > 0.5 or length >= 18:
                flush()
        cur.append(w)
        if w.word.strip()[-1] in PUNCT_END:
            flush()
    flush()

    language = getattr(info, "language", lang) or ""
    if cfg.get("convert_to_taiwan", True) and language.startswith("zh"):
        for l in lines:
            l["text"] = to_taiwan(l["text"])

    save_words(d, words)   # 2.4.2：逐字時間存起來，對齊歌詞用
    lrc = to_lrc(lines)
    q = lyric_quality(stats, words, d, lines)
    print(f"[lyrics] 辨識可信度 {q}", flush=True)
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        # 辨識結果一律保留，之後可以叫出來看。fork：在鎖裡寫：開歌時正在修正上一次的辨識結果的話，會把它寫回來、蓋掉這次的
        atomic_write_text(d / "lyrics_auto.lrc", lrc)
        meta = read_meta(d)
        current = _read_lyrics(d)
        source = meta.get("lyrics_source")
        # 2.4.3：除了「辨識結果」以外的歌詞都是使用者的（含自己調整過的 manual）：重新辨識絕不覆蓋。
        # fork：等待期間手動儲存成空的（清空）也算使用者的
        edited = source == "manual" and (current != lrc_before or MANUAL_SAVES.get(d.name, 0) != saves_before)
        keep_user = edited or (source not in (None, "whisper") and current.strip())
        notes = [x for x in meta.get("notes", []) if "歌詞" not in x and "辨識" not in x]
        if lang_note:
            notes.append(lang_note + "。")
        if not keep_user:   # fork：歌詞換掉了，上一份的「需檢查」清單不算數
            clear_check(d)
            forget_align(meta)
        if q["ok"]:
            if not keep_user:   # 使用者已經換成線上／匯入的歌詞時，重新辨識不覆蓋
                atomic_write_text(d / "lyrics.lrc", lrc)
                meta["lyrics_source"] = "whisper"
            meta["lyrics_unreliable"] = False
        else:
            # 辨識不可靠：不要把錯的歌詞放上去，留白並建議找線上歌詞
            if not keep_user:
                atomic_write_text(d / "lyrics.lrc", "")
                meta["lyrics_source"] = None
            meta["lyrics_unreliable"] = True
            notes.append("自動辨識的歌詞不夠準確（" + "、".join(q["reasons"])
                         + ("），目前的歌詞沒有變。" if keep_user else "），已先留白。建議用練唱畫面的「換歌詞」找線上歌詞或匯入歌詞檔。"))
        if not keep_user:   # fork：歌詞寫好了才收，寫不進去時留著的對齊結果還在
            drop_aligned(d)
        meta["notes"] = notes
        meta["steps"]["lyrics"] = True
        meta["language"] = language
        meta["lyrics_quality"] = q
        write_meta(d, meta)


# ---------------------------------------------------------------- 移調／變速

def variant_dir(d: Path, key: int, speed: float) -> Path:
    if key == 0 and abs(speed - 1) < 1e-3:
        return d
    # v2：1.3 起分段處理（時間不漂移）；舊版的 v_k… 資料夾會在產生新版本時清掉
    return d / f"v2_k{key:+d}_s{int(round(speed * 100))}"


VARIANT_STALE = ".stale"   # fork（70）：原調分軌改過、這個 KEY 版本還沒重做（資料夾刪不掉時留下的記號）


def variant_stale(vd: Path) -> bool:
    return (vd / VARIANT_STALE).exists()


def _variant_dirs(d: Path) -> list[Path]:
    """這首歌的移調版本（v2_k+2_s100，和 1.3 以前的 v_k+2_s100）。使用者自己放的 v_keep、v2_backup 不算，不能刪也不能改。"""
    return [v for v in d.iterdir() if v.is_dir() and _VARIANT_NAME_RE.fullmatch(v.name)]


def invalidate_variants(d: Path) -> None:
    """fork（70）：原調分軌要改了，KEY 版本都要重做。Windows 上檔案正在被讀（例如畫面正在播放）時資料夾刪不掉，
    就在裡面留記號：variant_ready、音訊路由不再把它當成有效版本，step_variant 會整份重做。
    刪不掉、記號也寫不進去時丟出 OSError：呼叫端要在改分軌之前呼叫，這時就停下、不改分軌。"""
    for old in _variant_dirs(d):
        shutil.rmtree(old, ignore_errors=True)
        if old.exists():
            (old / VARIANT_STALE).write_text("1", "utf-8")


def shift_audio(y: np.ndarray, sr: int, semis: int, speed: float) -> np.ndarray:
    try:
        from pedalboard import time_stretch
        return time_stretch(np.ascontiguousarray(y, dtype=np.float32), sr,
                            stretch_factor=float(speed),
                            pitch_shift_in_semitones=float(semis))
    except ImportError:
        import librosa
        out = []
        for ch in y:
            z = ch
            if abs(speed - 1) > 1e-3:
                z = librosa.effects.time_stretch(z, rate=speed)
            if semis:
                z = librosa.effects.pitch_shift(z, sr=sr, n_steps=semis)
            out.append(z)
        return np.stack(out)


def shift_parts(n: int, sr: int, cpus: int = 0) -> list[tuple[int, int]]:
    """把一軌切成約 6 秒一段。

    好處有兩個：所有 CPU 核心可以一起算；而且移調演算法處理長音檔時時間會慢慢漂移
    （實測 40 秒累積約 45 毫秒），切短後每段重新對齊，伴奏和旋律線、歌詞不會越來越不同步。"""
    if n <= 0:   # 0 秒的分軌切不出段落，join_pieces 也接不回去
        raise UserError("分軌檔是空的（0 秒），請重新分離這首歌再移調")
    parts = max(1, -(-n // (6 * sr)))
    step = -(-n // parts)
    return [(a, min(n, a + step)) for a in range(0, n, step)]


def shift_piece(y: np.ndarray, sr: int, semis: int, speed: float, a: int, b: int) -> np.ndarray:
    """處理 [a, b) 這一段，前後多帶 1 秒讓接縫處的聲音和整段處理時一樣。"""
    pad = sr
    sa, sb = max(0, a - pad), min(y.shape[1], b + pad)
    return shift_audio(y[:, sa:sb], sr, semis, speed), sa


def join_pieces(pieces: list, bounds: list[tuple[int, int]], n: int, sr: int, speed: float) -> np.ndarray:
    """把各段接回去：交界處用 40 ms 交叉淡化。

    fork：各段是分開移調的，重疊處的相位對不上，直接線性淡化音量會凹下去。所以：
    1. 下一段在原本時間點的前後 5 ms 內找和上一段尾巴最吻合的位置。位移每段都從原本的時間點算，
       不會累積，伴奏和旋律線、歌詞不會越來越不同步。
    2. 依兩邊的相關程度調整淡化音量：不相關時保持功率，完全同相時就是線性（不會凸起來）；
       會超過滿刻度時少加一點，不削波。"""
    total = int(round(n / speed))
    ch = pieces[0][0].shape[0]
    out = np.zeros((ch, total), dtype=np.float32)
    xf = int(0.04 * sr)
    reach = int(0.005 * sr)
    t = np.linspace(0, 1, xf, dtype=np.float32)
    for i, ((seg, sa), (a, b)) in enumerate(zip(pieces, bounds)):
        g0 = int(round(a / speed)) - (xf // 2 if i else 0)
        g1 = int(round(b / speed)) + (xf - xf // 2 if i < len(bounds) - 1 else 0)
        g1 = min(g1, total)
        off = int(round(sa / speed))
        l0, l1 = g0 - off, g1 - off
        l1 = min(l1, seg.shape[1])
        if not i:
            out[:, g0:g0 + l1 - l0] = seg[:, l0:l1]
            continue
        if i == len(bounds) - 1:   # 最後一段後面沒有多帶的聲音：用尾端反折補上，才能往後找
            seg = np.pad(seg, ((0, 0), (0, reach)), "reflect")
        tail = out[:, g0:g0 + xf]   # 上一段的尾巴（還沒淡出），下面直接改 out
        lo, hi = min(reach, l0), min(reach, seg.shape[1] - l1)
        near = seg[:, l0 - lo:l0 + xf + hi].astype(np.float64)
        match = sum(np.correlate(y, x, "valid") for y, x in zip(near, tail.astype(np.float64)))
        power = np.cumsum(np.concatenate([[0.0], (near ** 2).sum(0)]))
        score = match / np.sqrt(power[xf:] - power[:-xf] + 1e-30)
        lag = 0
        if score.max() > 0:   # 沒有正相關的位置（例如靜音）就不動
            best = np.flatnonzero(score >= score.max() * (1 - 1e-6)) - lo   # 週期性的聲音有好幾個一樣好的位置
            lag = int(best[np.argmin(np.abs(best))])   # 挑移動最少的
        l0, l1 = l0 + lag, l1 + lag
        head = seg[:, l0:l0 + xf]
        energy = math.sqrt(float(np.vdot(tail, tail)) * float(np.vdot(head, head)))
        rho = min(max(float(np.vdot(tail, head)) / energy, 0.0), 1.0) if energy else 0.0   # 負相關不再加大
        gain = 1 / np.sqrt(t * t + (1 - t) ** 2 + 2 * rho * t * (1 - t))
        limit = max(1.0, float(np.abs(tail).max()), float(np.abs(head).max()))   # 滿刻度（兩段本來就超過時用它們的峰值）
        mix = tail * (1 - t) + head * t
        extra = mix * (gain - 1)   # 比線性多加的音量；兩端是 0，整段乘上同一個比例不會有斷點
        over = (np.abs(mix + extra) > limit) & (extra != 0)   # 兩段相同時 extra 是 0，mix 卻會因為捨入超過一點點
        keep = max(0.0, float(((limit - np.abs(mix[over])) / np.abs(extra[over])).min())) if over.any() else 1.0
        tail[:] = mix + extra * keep
        out[:, g0 + xf:g0 + l1 - l0] = seg[:, l0 + xf:l1]
    return out


def step_variant(d: Path, key: int, speed: float, report) -> None:
    """產生移調／變速版本。三軌各切成多段，用所有 CPU 核心同時處理。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    vd = variant_dir(d, key, speed)
    if vd == d:
        return
    vd.mkdir(exist_ok=True)
    for old in _variant_dirs(d):
        if old.name.startswith("v_k"):   # 1.3 以前產生的版本（時間會漂移），用不到了
            shutil.rmtree(old, ignore_errors=True)
    stale = variant_stale(vd)   # fork（70）：原調分軌改過，已經在的檔案也是舊的，整份重做
    todo = [s for s in STEMS if stale or not stem_path(vd, s).exists()]
    if not todo:
        return
    src = _stems_sig(d)   # fork：算到一半原調分軌被換掉的話，做出來的是舊的，結束時不能當成有效
    label = f"移調 {key:+d}、速度 {int(speed * 100)}%"
    cpus = max(1, os.cpu_count() or 1)
    try:
        if live_status()["hold"]:   # 2.1.1 直播中：只用一半的 CPU 核心，留給直播軟體和 VTube Studio
            cpus = max(1, cpus // 2)
    except Exception:
        pass
    report(f"{label}：讀取音軌", 0.02)

    def load(stem):
        y, sr = sf.read(str(stem_path(d, stem)), dtype="float32", always_2d=True)
        y = np.ascontiguousarray(y.T)
        return y, sr, shift_parts(y.shape[1], sr, cpus)
    with ThreadPoolExecutor(3) as ex:
        data = dict(zip(todo, ex.map(load, todo)))
    total = sum(len(v[2]) for v in data.values())
    report(f"{label}：用 {min(cpus, total)} 個 CPU 核心同時處理", 0.05)
    results = {stem: [None] * len(v[2]) for stem, v in data.items()}
    left = {stem: len(v[2]) for stem, v in data.items()}
    done = 0
    ex = ThreadPoolExecutor(max_workers=cpus)
    try:
        # 照軌的順序送出，前面的軌會先做完
        futs = {ex.submit(shift_piece, y, sr, key, speed, a, b): (stem, i)
                for stem, (y, sr, parts) in data.items() for i, (a, b) in enumerate(parts)}
        for f in as_completed(futs):
            stem, i = futs.pop(f)   # 不留著 future：它抓著這段的結果，接回之後才放得掉
            results[stem][i] = f.result()
            done += 1
            report(f"{label}：{done}/{total} 段（{min(cpus, total)} 核心同時處理）", 0.05 + 0.9 * done / total)
            left[stem] -= 1
            if not left[stem]:
                # 這一軌的段落都好了：先接回、寫檔、放掉原音和各段，不等另外兩軌（其他段落照樣在背景處理）
                if _stems_sig(d) != src:   # 原調分軌換過（重新分離、主唱補回）：做出來的是舊的，不寫了，結束時留記號
                    break
                y, sr, parts = data.pop(stem)
                n = y.shape[1]
                del y   # 接回只需要長度：原音先放掉，不和接回的整首重疊
                vd.mkdir(exist_ok=True)   # 同時跑的重新分離 invalidate_variants 可能把整個資料夾刪掉了
                try:
                    save_stem(vd, stem, join_pieces(results.pop(stem), parts, n, sr, speed), sr)
                except (FileNotFoundError, sf.LibsndfileError) as e:
                    if isinstance(e, sf.LibsndfileError) and vd.exists():
                        raise   # 磁碟滿等真的寫不進去
                    break   # 寫到一半資料夾才被 invalidate_variants 刪掉：做出來的本來就不要了
    finally:
        ex.shutdown(wait=True, cancel_futures=True)   # 取消時，還沒開始的段落直接丟掉
    if _stems_sig(d) == src:
        (vd / VARIANT_STALE).unlink(missing_ok=True)
    elif vd.exists():   # 期間原調分軌換過（重新分離、主唱補回）：留記號，下次整份重做（資料夾已經被刪掉就不用）
        (vd / VARIANT_STALE).write_text("1", "utf-8")
    report(f"{label}：完成", 1.0)


def variant_ready(d: Path, key: int, speed: float) -> bool:
    vd = variant_dir(d, key, speed)
    return all(stem_path(vd, s).exists() for s in STEMS) and (vd == d or not variant_stale(vd))


TEMP_KEEP_S = 2 * 3600       # 分離、寫檔的暫存：超過 2 小時沒動＝中斷留下來的
PREVIEW_KEEP_S = 24 * 3600   # 錄音試聽用的暫存 WAV：放一天，要再聽會自動重做


def _tree_info(p: Path) -> tuple[int, float]:
    """資料夾裡檔案的總大小、最後修改時間。"""
    size, last = 0, p.stat().st_mtime
    for f in p.rglob("*"):
        try:
            st = f.stat()
        except OSError:
            continue
        last = max(last, st.st_mtime)
        if f.is_file():
            size += st.st_size
    return size, last


VARIANT_LOCK = threading.Lock()   # fork：「記下用過」和「確認沒人用、移走」互斥，不會剛回報準備好就被清掉
_VARIANT_NAME_RE = re.compile(r"v2?_k[+-]?\d+_s\d+")


def clean_song(d: Path, used=lambda: 0.0, variant_idle: float = 1800.0) -> int:
    """2.4.4：清掉一首歌用不到的檔案，回傳釋放的位元組。
    - 移調／變速版本只留「預設 KEY」（原 KEY 就是分軌本身，不在這裡）；其他的閒置 variant_idle 秒後刪掉，要用會自動重做。
      used()：這首最近一次用到移調版本的時間（fork：移走的那一刻才問）。
    - 中斷留下來的分離暫存、寫到一半的 .tmp。
    - 錄音試聽的暫存 WAV（*.vocal_*.wav、*.preview.wav）。錄音本身（takes/編號.wav）絕對不碰。"""
    now, freed = time.time(), 0
    meta = read_meta(d)
    if not meta.get("id"):
        return 0   # 資料讀不到：什麼都不動
    try:
        key = int(meta.get("key") or 0)
    except (TypeError, ValueError):
        return 0
    keep = f"v2_k{key:+d}_s100" if key else None
    for v in d.glob("_old_v*"):   # fork：上次移走了但沒刪完的
        if _VARIANT_NAME_RE.fullmatch(v.name.removeprefix("_old_")):   # 使用者自己放的 _old_vocals 之類不碰
            shutil.rmtree(v, ignore_errors=True)
    for v in [*d.glob("v_k*"), *d.glob("v2_k*")]:
        if not v.is_dir() or v.name == keep or not _VARIANT_NAME_RE.fullmatch(v.name):
            continue
        size, last = _tree_info(v)
        # fork：先整個改名移走再刪。有檔案正在讀時改不了名，就原樣留著；直接刪會只刪掉一部分，
        # 剛好刪到 .stale 的話，剩下的舊音軌會被當成有效的
        old = v.with_name(f"_old_{v.name}")
        with VARIANT_LOCK:
            if now - max(last, used()) < variant_idle:
                continue
            try:
                v.rename(old)
            except OSError:
                continue
        shutil.rmtree(old, ignore_errors=True)
        freed += size if not old.exists() else 0
    sep = d / "_sep"
    if sep.is_dir():
        size, last = _tree_info(sep)
        if now - last > TEMP_KEEP_S:
            shutil.rmtree(sep, ignore_errors=True)
            freed += size if not sep.exists() else 0
    swap = (d / SWAP_FILE).exists()   # fork：分軌換到一半，還沒換上的新檔在暫存檔裡
    old = [(f, TEMP_KEEP_S) for f in (*d.glob("*.tmp"), *(() if swap else d.glob("*.tmp.*")),
                                    *(f for f in d.glob("v2_k*/*.tmp.*") if _VARIANT_NAME_RE.fullmatch(f.parent.name)))]
    td = d / "takes"
    if td.is_dir():
        old += [(f, PREVIEW_KEEP_S) for f in (*td.glob("*.vocal_*.wav"), *td.glob("*.preview.wav"))]
    if not swap:   # fork：換分軌時的備份，換好後刪不掉的、或剛備份就被關掉的
        old += [(f, TEMP_KEEP_S) for n in STEMS for f in d.glob(f"{n}{STEM_EXT}.bak")]
    for f, age in old:
        if f.name.startswith("original."):
            continue   # fork：匯入的原始檔（使用者選的檔案可能就叫 .tmp）
        try:
            st = f.stat()
            made = max(st.st_mtime, st.st_ctime) if f.suffix == ".bak" else st.st_mtime   # 備份的修改時間是原檔的
            if f.is_file() and now - made > age:
                f.unlink()
                freed += st.st_size
        except OSError:
            pass   # 正在用：下次再清
    return freed


# ---------------------------------------------------------------- 錄音評分

def list_takes(d: Path, scoring=lambda tid: False) -> list[dict]:
    """scoring(錄音編號)：這次執行的佇列裡還有沒有它的評分工作。"""
    td = d / "takes"
    if not td.exists():
        return []
    out = []
    for p in td.glob("*.json"):
        if not all(c.isalnum() or c == "-" for c in p.stem):   # fork（S3）：和 _take_paths 一樣的規則，不合法的開不了
            continue
        try:
            t = loads_untrusted(p.read_text("utf-8"))
            t["id"] = p.stem   # fork（S3）：id 會被拿來拼 API 網址，用檔名，不用 JSON 裡的
            t.pop("pitch", None)
            # 評分中途程式被關掉：超過 5 分鐘還在「評分中」就標成失敗，讓使用者可以重新評分或刪除
            # 佇列很長時評分可能排好幾個小時，還在佇列裡的不算失敗
            if t.get("status") == "scoring" and time.time() - _num(t.get("created")) > 300 and not scoring(p.stem):
                t["status"], t["error"] = "error", "評分沒有完成（可能是程式被關掉），可以按「重新評分」"
            out.append(t)
        except Exception:
            pass
    out.sort(key=lambda t: _num(t.get("created")), reverse=True)
    return out


# ---------------------------------------------------------------- 日文假名標音（ふりがな）

# 用 SudachiPy（Apache-2.0）的小型字典判斷漢字讀音。第一次用到時才在背景安裝（約 45 MB），安裝檔也會先裝好。
KANA_PKGS = ["sudachipy==0.7.0", "sudachidict_small==20261015"]
KANA = {"state": "idle", "error": ""}
_kana_lock = threading.Lock()
_KANA_TK = None
_KANJI = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々〆ヶ"
_KANJI_RE = re.compile(f"[{_KANJI}]")
_PARTS_RE = re.compile(f"[{_KANJI}]+|[^{_KANJI}]+")


def kana_ready() -> bool:
    import importlib.util as u
    return u.find_spec("sudachipy") is not None and u.find_spec("sudachidict_small") is not None


def kana_status() -> dict:
    return {"state": "ready"} if kana_ready() else dict(KANA)


def start_kana_install() -> None:
    """在背景用 pip 安裝日文讀音字典（舊版升級上來的使用者沒有，不用重跑安裝）。"""
    if NO_BACKGROUND:
        return
    with _kana_lock:
        if KANA["state"] == "installing" or kana_ready():
            return
        KANA.update(state="installing", error="")

    def run():
        import importlib
        import subprocess
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
            exe = exe.parent / "python.exe"
        try:
            r = subprocess.run([str(exe), "-m", "pip", "install", "--only-binary=:all:", "--disable-pip-version-check", *KANA_PKGS],
                               capture_output=True, text=True, timeout=1800,
                               creationflags=0x08000000 if sys.platform == "win32" else 0)
            importlib.invalidate_caches()
            if r.returncode != 0 or not kana_ready():
                raise RuntimeError((r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["安裝失敗"])
            KANA.update(state="done")
        except Exception as e:
            log_error("kana install", e)
            KANA.update(state="error", error=f"{type(e).__name__}: {e}")
    threading.Thread(target=run, daemon=True).start()


def _kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def _hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def _ruby_word(surface: str, reading: str) -> list[list[str]]:
    """一個詞拆成「漢字＋讀音」與「假名」：沈む／シズム → [["沈","しず"],["む",""]]"""
    if not _KANJI_RE.search(surface) or not reading or reading == "*" or _KANJI_RE.search(reading):
        return [[surface, ""]]   # 字典查不到讀音（讀音還是漢字）：不標
    parts = _PARTS_RE.findall(surface)
    pat = "".join("(.+?)" if _KANJI_RE.match(p) else re.escape(_kata(p)) for p in parts)
    m = re.fullmatch(pat, _kata(reading))
    if not m:
        return [[surface, _hira(reading)]]
    out, g = [], iter(m.groups())
    for p in parts:
        out.append([p, _hira(next(g))] if _KANJI_RE.match(p) else [p, ""])
    return out


_JA_RE = re.compile(f"[\u3040-\u30ff{_KANJI}]")


_TW2JA: dict | None = None


def tw_to_ja(text: str) -> str:
    """把被轉成台灣繁體的日文字改回日文字形（1.5 以前的線上歌詞／匯入歌詞會把「来」改成「來」、「会」改成「會」）。
    對照表：日本常用漢字（JIS 第一水準）經過簡轉繁後變成的字 → 原本的日文字；只換逐字對應、不影響日文本來就用的字。"""
    global _TW2JA
    if _TW2JA is None:
        table: dict = {}
        try:
            from opencc import OpenCC
            cc = OpenCC("s2twp")
            level1 = []
            for hi in range(0x88, 0x99):
                for lo in list(range(0x40, 0x7F)) + list(range(0x80, 0xFD)):
                    if (hi, lo) < (0x88, 0x9F) or (hi, lo) > (0x98, 0x72):
                        continue
                    try:
                        level1.append(bytes([hi, lo]).decode("shift_jis"))
                    except UnicodeDecodeError:
                        pass
            jp = set(level1)
            for j in level1:
                c = cc.convert(j)
                if len(c) == 1 and c != j and c not in jp:
                    table.setdefault(c, j)
        except Exception as e:
            log_error("tw_to_ja", e)
        _TW2JA = table
    return "".join(_TW2JA.get(c, c) for c in text) if _TW2JA else text


def furigana(text: str) -> list[dict] | None:
    """一句日文歌詞拆成詞：[{"p": [[字, 讀音], …], "pt": 是否助詞}, …]。
    讀音只標在漢字上（空字串＝不用標）；羅馬拼音由前端依每個詞的讀音換算（助詞は／へ／を 念 wa／e／o）。
    沒有假名也沒有漢字的句子回傳 None。"""
    global _KANA_TK
    if not text or not _JA_RE.search(text):
        return None
    with _kana_lock:
        if _KANA_TK is None:
            from sudachipy import dictionary
            _KANA_TK = dictionary.Dictionary(dict="small").create()
        from sudachipy import tokenizer
        norm = tw_to_ja(text)
        toks = _KANA_TK.tokenize(norm, tokenizer.Tokenizer.SplitMode.C)
    out: list[dict] = []
    for t in toks:
        parts: list[list[str]] = []
        pos = t.begin()
        for b, r in _ruby_word(t.surface(), t.reading_form()):
            b, pos = text[pos:pos + len(b)], pos + len(b)   # 顯示原本的字
            if not r and parts and not parts[-1][1]:
                parts[-1][0] += b
            else:
                parts.append([b, r])
        tok = {"p": parts}
        if t.part_of_speech()[0] == "助詞":
            tok["pt"] = 1
        out.append(tok)
    if "".join(b for t in out for b, _ in t["p"]) != text:
        return None
    return out


def lyric_lines(d: Path) -> list[dict]:
    p = d / "lyrics.lrc"
    if not p.exists():
        return []
    return [l for l in parse_lrc(p.read_text("utf-8")) if l["t"] is not None]


def suggest_key(dd: np.ndarray, key: int) -> dict | None:
    """依你和原唱的音高差（已去掉八度差，-6～+6 半音）找出最常見的偏移，推算適合你的 KEY。

    大多數音都固定差同樣幾個半音，代表你習慣的音域和目前的 KEY 不合，而不是單純唱不準。"""
    v = dd[~np.isnan(dd)]
    if v.size < 150:
        return None
    b = np.round(v).astype(int)
    b[b == -6] = 6   # -6 和 +6 是同一個音
    vals, counts = np.unique(b, return_counts=True)
    i = int(np.argmax(counts))
    shift, share = int(vals[i]), float(counts[i] / b.size)
    # 只差 0～1 個半音多半是音準問題；差 2 個以上而且有一定比例的音都這樣，才建議換 KEY
    if abs(shift) < 2 or share < 0.3:
        return {"shift": 0, "share": round(share, 2), "suggest": key}
    return {"shift": shift, "share": round(share, 2), "suggest": (key + shift + 6) % 12 - 6}   # 保持在 ±6


TAKE_ALGO = 5   # 錄音分析方式的版本；舊版分析的錄音會自動重新評分（5：用開口瞬間對齊時間）


def _onset_env(y: np.ndarray, H: int) -> np.ndarray:
    """每 10 ms 的「開口力道」：音量（對數）往上跳多少。每個字開口的瞬間會是一個尖峰。"""
    n = len(y) // H * H
    if n < H * 10:
        return np.zeros(0, dtype=np.float32)
    e = np.log(np.sqrt(np.mean(y[:n].reshape(-1, H) ** 2, axis=1)) + 1e-4)
    return np.maximum(0, np.diff(e, prepend=e[0])).astype(np.float32)


def onset_offset(d: Path, y16: np.ndarray, start: float, speed: float,
                 lo: float = -0.5, hi: float = 1.0) -> float | None:
    """2.3.3：用「每個字開口的瞬間」對齊錄音和原唱，回傳 offset（歌曲時間 = start + offset + τ×speed）。
    以前只用音高對齊：長音只要音高對，早晚 0.1 秒都一樣吻合，實測會把人聲放晚約 0.1 秒，聽起來拖拍。
    開口瞬間對時間很敏感。找不到明顯的最佳位置（例如幾乎沒唱）時回傳 None，改用音高對齊。"""
    lp = stem_path(d, "lead")
    if not lp.exists():
        return None
    try:
        ref = _onset_env(read_audio(lp, sr=PITCH_SR, mono=True), PITCH_SR // 100)
    except Exception:
        return None
    try:
        # fork：合唱模式也看合音軌，被分到那裡的句子才對得到。兩軌各自找開口再相加：先混音的話，大聲的合音會蓋掉主唱的開口
        bp = stem_path(d, "back")
        if read_meta(d).get("vocal_mode") == "all" and bp.exists():
            back = _onset_env(read_audio(bp, sr=PITCH_SR, mono=True, fallback=False), PITCH_SR // 100)
            n = min(len(ref), len(back))
            ref[:n] += back[:n]
    except Exception as e:   # 合音軌讀不了：只用主唱軌
        log_error("onset_offset back", e)
    mine = _onset_env(y16, PITCH_SR // 100)
    if len(mine) < 500 or len(ref) < 500:
        return None
    tau = np.arange(len(mine)) * 0.01
    mine = mine - mine.mean()
    offs = np.arange(lo, hi + 1e-9, 0.01)
    score = np.full(len(offs), np.nan)
    for i, off in enumerate(offs):
        idx = np.round((start + off + tau * speed) / 0.01).astype(int)
        ok = (idx >= 0) & (idx < len(ref))
        if ok.sum() < 500:
            continue
        r = ref[idx[ok]]
        score[i] = float(np.dot(mine[ok], r - r.mean()) / ok.sum())
    if np.all(np.isnan(score)):
        return None
    k = int(np.nanargmax(score))
    s = score[~np.isnan(score)]
    if s.std() <= 0 or (score[k] - np.median(s)) / s.std() < 3:   # 最佳位置不夠突出：不可靠
        return None
    return float(offs[k])
TOL_FRAMES = 10   # 評分的時間容錯：±0.1 秒


# fork（M7）：錄音的寫入和刪除共用一把鎖。評分、Claude 建議、試聽處理期間錄音被刪掉時，
# 寫回會留下孤兒檔（錄音清單裡出現沒有錄音檔的紀錄）。運算在鎖外做完，鎖內只確認錄音還在、寫檔。
_TAKE_LOCK = threading.RLock()


def write_take_info(td: Path, take_id: str, info: dict) -> bool:
    """寫回錄音資料；錄音已經被刪掉就不寫，回傳 False。"""
    with _TAKE_LOCK:
        if not (td / f"{take_id}.wav").exists():
            return False
        atomic_write_text(td / f"{take_id}.json", json.dumps(info, ensure_ascii=False))
        return True


def update_take_info(td: Path, take_id: str, fn, default: dict | None) -> bool:
    """fork（A2）：在 _TAKE_LOCK 裡重讀錄音資料、交給 fn 就地修改再寫回（期間可能重新評分過，不用舊資料蓋掉）；
    讀不到就改用 default。錄音已經被刪掉就不寫，回傳 False。"""
    with _TAKE_LOCK:
        try:
            info = json.loads((td / f"{take_id}.json").read_text("utf-8"))
        except (OSError, ValueError):
            info = default
        fn(info)
        return write_take_info(td, take_id, info)


def write_take_audio(td: Path, take_id: str, path: Path, y, sr: int) -> bool:
    """寫試聽用的暫存人聲或混音；錄音已經被刪掉就不寫，回傳 False。"""
    with _TAKE_LOCK:
        if not (td / f"{take_id}.wav").exists():
            return False
        try:
            write_wav(path, y, sr)
        except BaseException:   # fork：磁碟滿了寫到一半：不留半截的檔案，下次會被當成做好的拿來試聽
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            raise
        return True


def delete_take_files(td: Path, take_id: str) -> None:
    """刪除一次錄音的資料、錄音檔和試聽用的暫存人聲、混音。"""
    with _TAKE_LOCK:
        for f in [td / f"{take_id}.json", td / f"{take_id}.wav", *td.glob(f"{take_id}.*.wav")]:
            f.unlink(missing_ok=True)


_SCORE_KEEP = ("coach",)   # 評分期間別的工作寫進去的欄位（Claude 練唱建議）：寫回成績時保留最新的


def _save_score(td: Path, take_id: str, info: dict, drop: tuple = ()) -> bool:
    """寫回評分結果：在 _TAKE_LOCK 裡重讀錄音資料，只換掉評分算出來的欄位，評分期間寫進去的建議不被開始時讀的舊資料蓋掉。"""
    def fn(cur: dict) -> None:
        keep = {k: cur[k] for k in _SCORE_KEEP if k in cur}
        cur.update(info, **keep)
        for k in drop:
            cur.pop(k, None)
    return update_take_info(td, take_id, fn, dict(info))


def score_take(d: Path, take_id: str, report) -> None:
    td = d / "takes"
    info = json.loads((td / f"{take_id}.json").read_text("utf-8"))
    report("分析你的錄音", 0.2)
    y16 = read_audio(td / f"{take_id}.wav", sr=PITCH_SR, mono=True)
    cfg = load_config()
    _fetch_pitch_model(cfg, report)
    mine = track_pitch(y16, cfg, strict=True)
    ref, _ = load_pitch(d)
    key = int(info.get("key", 0))
    speed = float(info.get("speed", 1.0))
    start = float(info.get("start", 0.0))
    ref_shifted = ref + key

    # 每一個錄音影格對應的歌曲時間 = start + τ*speed + offset
    tau = np.arange(len(mine)) * HOP_S
    voiced = ~np.isnan(mine)

    def diffs(offset):
        ts = start + tau * speed + offset
        idx = np.round(ts / HOP_S).astype(int)
        ok = voiced & (idx >= 0) & (idx < len(ref_shifted))
        r = np.full(len(mine), np.nan, dtype=np.float32)
        r[ok] = ref_shifted[idx[ok]]
        dd = mine - r
        dd = dd - 12 * np.round(dd / 12)
        return ts, dd, r

    report("對齊時間", 0.7)
    best, best_off = -1, 0.0
    for off in np.arange(-0.5, 1.0001, 0.01):
        _, dd, _ = diffs(off)
        m = int(np.sum(np.abs(dd[~np.isnan(dd)]) < 0.5))
        if m > best:
            best, best_off = m, float(off)
    # 錄音放回伴奏上的位置（播放、合成成品）：用開口瞬間對齊，找不到時才用音高對齊。
    # 評分仍用音高對齊（換音早晚 0.1 秒內本來就算對），分數不會因為這次修正改變
    on_off = onset_offset(d, y16, start, speed)
    place_off = on_off if on_off is not None else best_off
    # 建議 KEY 用另一種對齊：找「最多音都差同樣幾個半音」的位置（整首唱在別的 KEY 時，
    # 上面「最準」的對齊會找錯位置）
    kbest, koff = -1, best_off
    for off in np.arange(-0.5, 1.0001, 0.02):
        _, dk, _ = diffs(off)
        b = np.round(dk[~np.isnan(dk)]).astype(int) % 12
        c = int(np.bincount(b, minlength=12).max()) if b.size else 0
        if c > kbest:
            kbest, koff = c, float(off)
    key_hint = suggest_key(diffs(koff)[1], key)
    ts, dd, r = diffs(best_off)
    # 時間容錯：每一格取前後 0.1 秒內最接近的原唱音高（換音稍早或稍晚不算走音）
    for k in list(range(-TOL_FRAMES, 0)) + list(range(1, TOL_FRAMES + 1)):
        _, d2, _ = diffs(best_off + k * HOP_S)
        better = np.isnan(dd) & ~np.isnan(d2) | (~np.isnan(d2) & (np.abs(d2) < np.abs(dd)))
        dd = np.where(better, d2, dd)
    valid = ~np.isnan(dd)
    cents = dd[valid] * 100
    octave = 0
    raw = (mine - r)[~np.isnan(mine - r)]
    if raw.size:
        octave = int(np.median(np.round(raw / 12)))

    per_line = []
    lines = lyric_lines(d)
    for i, l in enumerate(lines):
        end = lines[i + 1]["t"] if i + 1 < len(lines) else l["t"] + 8
        sel = valid & (ts >= l["t"]) & (ts < end)
        c = dd[sel] * 100
        if c.size < 10:
            continue
        per_line.append({
            "t": l["t"], "text": l["text"],
            "acc": round(float(np.mean(np.abs(c) <= 50)), 3),
            "mean": round(float(np.mean(c)), 1),
            "n": int(c.size),
        })

    if not cents.size:
        # 沒有偵測到歌聲：通常是麥克風沒收到音（音量太小、選錯裝置）或這段沒有唱
        peak = float(np.max(np.abs(y16))) if y16.size else 0.0
        info.update({"status": "empty", "acc": None, "mean": None, "frames": 0, "algo": TAKE_ALGO,
                     "error": "沒有偵測到歌聲" + ("：錄音幾乎沒有聲音，請確認麥克風選對、音量表有動" if peak < 0.02
                                                else "：這段時間原唱沒有旋律，或沒有唱到")})
        info.pop("pitch", None)
        _save_score(td, take_id, info, drop=("pitch",))
        return
    info.update({
        "offset": round(place_off, 2),
        "score_offset": round(best_off, 2),
        "acc": round(float(np.mean(np.abs(cents) <= 50)), 3) if cents.size else None,
        "mean": round(float(np.mean(cents)), 1) if cents.size else None,
        "spread": round(float(np.mean(np.abs(cents))), 1) if cents.size else None,
        "frames": int(cents.size),
        "octave": octave,
        "lines": per_line,
        "pitch": {
            "t0": round(start + place_off, 3), "hop": round(HOP_S * speed, 5),
            "midi": [None if np.isnan(v) else round(float(v), 2) for v in mine],
        },
        "status": "done",
        "algo": TAKE_ALGO,
        "key_hint": key_hint,
    })
    if not _save_score(td, take_id, info):
        return   # 評分期間錄音被刪掉了
    # 對齊位置可能變了：先前做好的人聲暫存（試聽、成品用）要重做
    for old in list(td.glob(f"{take_id}.vocal_*.wav")) + list(td.glob(f"{take_id}.preview.wav")):
        old.unlink(missing_ok=True)


# ---------------------------------------------------------------- 背景工作

_load_part("jobs")


_load_part("process")


# 啟動時就把 ffmpeg 放進 PATH：AI 分離（audio-separator）與 m4a/mp3 讀取都需要
try:
    ffmpeg_path()
except Exception:
    traceback.print_exc()


# ---------------------------------------------------------------- 線上歌詞搜尋（LRCLIB）

USER_AGENT = "LeihuLiantai/2.4.5.1 (+https://github.com/lydek/Leihu-singsing)"   # HTTP 標頭只能用英文字


HTTP_JSON_MAX = 8 << 20   # fork（review-refactor-dimensions.md S7）：線上歌詞、更新資訊的回應最多讀 8 MB，回超大的不會吃光記憶體


def _http_json(url: str, headers: dict | None = None, timeout: int = 8):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(HTTP_JSON_MAX + 1)   # fork（S7）
    if len(raw) > HTTP_JSON_MAX:
        raise ValueError(f"回應太大（超過 {HTTP_JSON_MAX >> 20} MB）")
    return json.loads(raw.decode("utf-8", "replace"))


def log_error(where: str, err: Exception) -> None:
    """把連線等錯誤寫進 logs/lyrics.log，方便之後查原因。"""
    import urllib.error
    try:
        (DATA / "logs").mkdir(exist_ok=True)
        lp = DATA / "logs" / "lyrics.log"
        if lp.exists() and lp.stat().st_size > 2 * 1024 * 1024:   # 超過 2 MB 換新的，只留一份舊的
            with contextlib.suppress(OSError):   # fork：檔案被別的程式開著換不了名時照樣記，不能連這筆都丟掉
                os.replace(lp, lp.with_name("lyrics.log.old"))
        with open(lp, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {where}: {type(err).__name__}: {err}\n")
            # fork：程式錯誤附上發生的位置；給使用者看的錯誤和連線錯誤很多，附了只會擠掉別的
            if err.__traceback__ and not isinstance(err, (UserError, urllib.error.URLError, TimeoutError, ConnectionError)):
                f.write("".join(traceback.format_tb(err.__traceback__)[-6:]))
    except Exception:
        pass


_load_part("lyrics_search")


# ---------------------------------------------------------------- 依主唱聲音對時間（不需要辨識結果，任何語言都可以）

_load_part("voice_align")


# ---------------------------------------------------------------- 分類

def _cats_path() -> Path:
    return LIB / "categories.json"   # 歌曲庫可以搬家：每次用目前的位置


def load_categories(strict: bool = False) -> list[str]:
    """strict：要改完存回去的用。檔案在但讀不到時報錯，不能當成空的。"""
    try:
        return [c for c in json.loads(_cats_path().read_text("utf-8")) if isinstance(c, str)]
    except Exception as e:
        if strict and isinstance(e, OSError) and not isinstance(e, FileNotFoundError):
            raise UserError(f"{_cats_path().name} 讀不到（{e}）") from e
        return []


def save_categories(cats: list[str]) -> None:
    ensure_lib()
    # 壞掉的 categories.json 讀起來是空清單，直接存會蓋掉原本的分類：先改名保留
    keep_corrupt(_cats_path(), lambda d: isinstance(d, list))
    atomic_write_text(_cats_path(), json.dumps(cats, ensure_ascii=False))


# ---------------------------------------------------------------- 歌曲庫／模型搬移（2.3.0）
# moving：搬移中，擋住會寫進歌曲庫的操作。closing：要裝更新了，預先下載停下來。
# installing：都寫完、程式隨時會被關掉，不收新的錄音
# adopt_gen：見 library_gen；從亂數開始算，重開之後不會又和重開前畫面上記的一樣（畫面會送回來：不超過 JavaScript 的整數範圍）
STORAGE = {"moving": False, "adopt_gen": uuid.uuid4().int >> 76}

# fork（69）：寫進歌曲庫的人（HTTP 寫入請求、背景歌詞搜尋、預先下載、補量響度、主唱補回檢查）先登記。
# 搬移開始後不再有新的寫入者，搬移等目前的寫完才複製；不然複製途中寫進舊位置的東西，搬完就不見了
_LIB_CV = threading.Condition()
_LIB_WRITERS = [0]


@contextlib.contextmanager
def library_writer(wait: bool = True):
    """寫進歌曲庫前用 with 包起來。搬移中：wait=True 等搬完（之後要用 LIB 重新取路徑），wait=False 丟 UserError。"""
    with _LIB_CV:
        while STORAGE["moving"]:
            if not wait:
                raise UserError("正在搬移歌曲庫，搬完才能操作歌曲（大約幾分鐘，進度在處理清單）")
            _LIB_CV.wait(1)
        _LIB_WRITERS[0] += 1
    try:
        yield
    finally:
        with _LIB_CV:
            _LIB_WRITERS[0] -= 1
            _LIB_CV.notify_all()


@contextlib.contextmanager
def library_write_slot():
    """順手補寫用（開歌曲時補量響度、記演唱次數）：搬移中回傳 False（這次只讀，下次再補），
    否則登記成寫入者、回傳 True。檢查和登記在同一把鎖內，不會看到「沒在搬移」之後搬移才開始。"""
    cm = library_writer(wait=False)
    try:
        cm.__enter__()
    except UserError:
        yield False
        return
    try:
        yield True
    finally:
        cm.__exit__(None, None, None)


def library_gen() -> int:
    """fork（A1）：換成另一個歌曲庫的次數。要等一陣子（連網、Claude 回覆、等搬移結束）才寫回的，等之前取一次，
    寫回時用 library_writer_since 確認還是同一個歌曲庫：換了的話同編號的不是這首。搬移不算換，歌還是那些歌，搬完寫到新的位置。
    背景掃描另外比對 LIB 的路徑：手上是舊位置列出的清單，搬移也要停下、下一輪重新掃。"""
    return STORAGE.get("adopt_gen", 0)


def new_library_gen() -> None:
    """fork（A1）：接用了另一個歌曲庫，之前取的 library_gen() 都作廢。"""
    STORAGE["adopt_gen"] = library_gen() + 1


@contextlib.contextmanager
def library_writer_since(gen: int):
    """fork（A1）：library_writer() 加上「還是 gen 那個歌曲庫」的檢查：with library_writer_since(gen) as same，same 為 False 就不寫。
    登記成寫入者之後才比：接用要等寫入者都結束，不會插在比完和寫入之間。"""
    with library_writer():
        yield library_gen() == gen


def write_after_move(gen: int, fn) -> None:
    """fork：取消工作的收尾（停止的路由搬移中也能按，接用別的歌曲庫時會自己取消）。沒在搬移就現在寫；搬移中不能改舊位置的檔案
    （複製後大小對不起來，整次搬移會失敗），也不能在這裡等（接用時叫的人就是搬移的那個），另開執行緒等搬完。換了歌曲庫就不寫。"""
    with library_write_slot() as w:
        if w and library_gen() == gen:
            fn()
    if not w:
        def later():
            with library_writer_since(gen) as same:
                if same:
                    fn()
        threading.Thread(target=later, daemon=True, name="write-after-move").start()


def set_moving(on: bool) -> None:
    with _LIB_CV:
        STORAGE["moving"] = on
        _LIB_CV.notify_all()


def wait_library_idle(timeout: float) -> bool:
    """等目前的寫入者都寫完；timeout 秒內沒等到回傳 False。"""
    with _LIB_CV:
        return _LIB_CV.wait_for(lambda: _LIB_WRITERS[0] == 0, timeout)


def dir_size(p: Path) -> tuple[int, int]:
    """資料夾大小（位元組、檔案數）。"""
    total = n = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return total, n


def drives() -> list[dict]:
    """可以搬過去的磁碟（Windows：每個磁碟機代號的剩餘空間）。"""
    out = []
    if sys.platform == "win32":
        import string
        for L in string.ascii_uppercase:
            r = f"{L}:\\"
            if os.path.exists(r):
                try:
                    u = shutil.disk_usage(r)
                    out.append({"path": r, "free": u.free, "total": u.total})
                except OSError:
                    pass
    else:
        u = shutil.disk_usage("/")
        out.append({"path": "/", "free": u.free, "total": u.total})
    return out


def _other_install(p: Path) -> bool:
    """fork：這個歌曲庫（或模型）放在另一份練唱台的程式資料夾裡（原版、還沒解除安裝的舊版 fork）：那一份還在用它。"""
    return (p.parent / "desktop.py").exists() and not _inside(p, ROOT)


def _same_place(a: Path, b: Path) -> bool:
    """fork：a、b 是不是同一個位置，還不存在的也算（搬移目的地）：往上找到存在的那一層用 samefile 比，底下的名稱不分大小寫比。"""
    def split(p: Path):
        tail = []
        while not p.exists() and p != p.parent:
            tail.append(p.name.rstrip(". ").lower())   # Windows 寫檔時會去掉名稱結尾的點和空白
            p = p.parent
        return p, tail

    try:
        (a, tail_a), (b, tail_b) = split(a), split(b)
        return tail_a == tail_b and a.samefile(b)
    except (OSError, ValueError):   # 磁碟不在、沒有權限：當成不是同一個
        return False


def _resolved(p: Path) -> Path:
    """fork：連結實際指到的位置；看不出來（連結互相指來指去）就用原本的路徑。"""
    try:
        return p.resolve()
    except (OSError, RuntimeError, ValueError):
        return p


def _read_theirs(p: Path) -> str | None:
    """fork：讀原版的檔案；不在、不是文字回傳 None。被鎖住就等一下再讀，還是讀不到就丟 UserError：
    不知道原版用哪個資料夾，不能當成沒有重疊（會刪到它的歌曲庫）。"""
    got: list[str] = []
    try:
        _retry_locked(lambda: got.append(p.read_text("utf-8")))
    except (FileNotFoundError, UnicodeDecodeError):
        return None
    except OSError as e:
        raise UserError("讀不到原版練唱台的設定（可能正被其他程式使用），沒辦法確認會不會動到它的歌曲庫，所以先不做。請稍後再試一次") from e
    return got[0]


def _original_uses(p: Path) -> bool:
    """fork：p 和原版在用的歌曲庫、模型有沒有重疊（同一個、在它裡面、或包住它），或在原版的程式資料夾裡。
    接用、搬進去會讓兩邊改同一批檔案；當成搬移前的舊位置刪掉，會刪到原版的。
    fork 的 VERSION 是 4 段，不是 4 段的就是原版（3 段；上游 1.1～1.6 是 2 段）：早期 fork 的資料夾照樣可以接用。
    沒有 VERSION 的不擋（installer/fork.nsh 的 FolderKind 則把有程式、沒 VERSION 的當成看不出來、不給裝）。
    原版的檔案暫時讀不到時丟 UserError。"""
    def original(d: Path) -> bool:
        try:
            if not (d / "desktop.py").exists():
                return False
        except (OSError, ValueError):
            return False
        v = _read_theirs(d / "VERSION")
        return v is not None and len(v.strip().split(".")) != 4

    p = Path(os.path.normpath(p))   # 「..」先收掉：Windows 寫檔照收掉後的路徑，還不存在的部分卻是逐層比名稱
    r = _resolved(p)
    chain = {p, *p.parents, r, *r.parents}
    # shortcut: 搬到別處的歌曲庫、模型只認得裝在預設位置的原版；裝在別處的要從登錄檔找安裝資料夾
    appdata = os.environ.get("LOCALAPPDATA")
    if appdata and original(home := Path(appdata) / "LeihuLiantai"):
        try:   # 原版的設定檔裡有 API 金鑰：只取這兩欄，不記 log
            cfg = json.loads(_read_theirs(home / "config.json") or "{}")
        except ValueError:   # 內容壞掉：原版自己也讀不到，用的是預設位置
            cfg = {}
        for kind in ("library", "models"):
            moved = cfg.get(f"{kind}_dir") if isinstance(cfg, dict) else None
            # 原版實際用的那一個（相對路徑以它的資料夾為準）
            q = Path(os.path.normpath(home / (moved if isinstance(moved, str) and moved else kind)))
            s = _resolved(q)
            # 重疊：p 是它或在它裡面（p 的各層對它），或包住它（它的各層對 p）。
            # 兩邊都要拿連結本身和指到的位置來比：指到的資料夾還不存在時，_same_place 看不出連結和它是同一個。
            # 要在下面排除自己的預設位置之前比：原版也可能搬進這裡
            if (any(_same_place(d, x) for d in chain for x in {q, s})
                    or any(_same_place(x, d) for x in {p, r} for d in {*q.parents, *s.parents})):
                return True
    # 只豁免自己的預設資料夾本身：原版也可能裝在這份的資料夾底下，連預設歌曲庫、模型裡面也算
    if _same_place(p, DEFAULT_LIB) or _same_place(p, DEFAULT_MODELS):
        return False
    return any(original(d) for d in chain)


def _dir_id(p: Path) -> str:
    """fork：哪一份練唱台的哪一個資料夾。刪掉或搬走後在原處重新建的，檔案編號不一樣。"""
    return f"{ROOT}|{p.stat().st_ino}"


def _own_storage(p: Path, cfg: dict) -> bool:
    """fork：這個歌曲庫（或模型）是這份練唱台自己建的：預設位置，或自己搬過去的（storage_own）。
    接用來的、從別份複製來的設定裡寫的、沒有紀錄的都不算：別的練唱台可能還在用。"""
    return p in (DEFAULT_LIB, DEFAULT_MODELS) or cfg.get("storage_own", {}).get(str(p)) == _dir_id(p)


def _storage_print(p: Path) -> str:
    """fork：舊位置現在的樣子（哪一個資料夾、每個檔案的大小和修改時間）。和搬走當時一樣才能刪；讀不到就是空的。"""
    def fail(e: OSError):
        raise e

    try:
        h = hashlib.sha256(_dir_id(p).encode("utf-8", "surrogatepass"))
        for root, dirs, files in os.walk(p, onerror=fail):
            dirs.sort()
            for f in sorted(files):
                full = os.path.join(root, f)
                st = os.stat(full)
                h.update(f"{os.path.relpath(full, p)}|{st.st_size}|{st.st_mtime_ns}\n".encode("utf-8", "surrogatepass"))
        return h.hexdigest()
    except OSError:
        return ""


def storage_info() -> dict:
    cfg = load_config()

    def theirs(p: Path) -> bool:   # fork：原版指到舊位置時不給刪；暫時看不出來也一樣
        try:
            return _other_install(p) or _original_uses(p)
        except UserError:
            return True
    info = {"library": str(LIB), "models": str(MODELS),
            "library_default": LIB == DEFAULT_LIB, "models_default": MODELS == DEFAULT_MODELS,
            "library_missing": not library_ready(), "drives": drives(),
            "old": [p for p in cfg.get("storage_old", []) if cfg.get("storage_print", {}).get(p) and os.path.exists(p) and not theirs(Path(p))],
            "moving": STORAGE["moving"]}
    for k, p in (("library", LIB), ("models", MODELS)):
        there = os.path.exists(p)   # fork：Path.exists() 在硬碟出錯時會丟例外，設定畫面就打不開、不能換位置
        info[k + "_size"] = dir_size(p)[0] if there else 0
        try:
            info[k + "_free"] = shutil.disk_usage(p if there else p.anchor).free
        except OSError:
            info[k + "_free"] = None
    return info


def _inside(a: Path, b: Path) -> bool:
    """a 是不是 b 本身或在 b 裡面。"""
    a, b = _resolved(a), _resolved(b)
    try:
        a.relative_to(b)
        return True
    except ValueError:   # fork：同一個位置的不同寫法（\\?\ 開頭、網路分享的路徑）比字串看不出來
        return any(_same_place(x, b) for x in (a, *a.parents))


def move_storage(target: str, what: list[str], report) -> dict:
    """把歌曲庫（library）和／或模型（models）複製到 target 底下，逐檔核對大小後才改用新位置。
    舊的那份不刪，記在設定的 storage_old，使用者確認新位置正常後再刪。中途停止：設定不變，照常用舊的。"""
    global LIB, MODELS
    tgt = Path(target.strip().strip('"'))
    if not tgt.is_absolute():
        raise UserError("請輸入完整的資料夾位置，例如 D:\\雷虎練唱台資料")
    if not os.path.exists(tgt.anchor):
        raise UserError(f"找不到磁碟 {tgt.anchor}")
    srcs = [(k, LIB if k == "library" else MODELS) for k in ("library", "models") if k in what]
    if not srcs:
        raise UserError("請至少選一項要搬移的東西")
    plan = []
    for k, src in srcs:
        dst = tgt / k
        if _inside(dst, src) or _inside(src, dst):
            raise UserError("新位置不能在原本的資料夾裡面（或包含原本的資料夾）")
        # fork：程式資料夾裡面，解除安裝（選「保留歌曲庫」也一樣）、全新重裝會整個刪掉 static、models 這些資料夾
        if _inside(dst, ROOT) and not _same_place(dst, DEFAULT_LIB if k == "library" else DEFAULT_MODELS):
            raise UserError("新位置不能在練唱台的程式資料夾裡面，解除安裝時會一起刪掉。請換一個位置")
        if _original_uses(dst):   # fork：原版的歌曲庫、模型位置就算是空的、還不存在也不能搬進去
            raise UserError(f"{'歌曲庫' if k == 'library' else '模型'}的新位置和原版雷虎練唱台正在用的資料夾重疊，請換一個位置")
        if dst.exists() and any(dst.iterdir()):
            raise UserError(f"{dst} 已經有檔案，請換一個空的資料夾")
        if not src.exists():
            raise UserError(f"找不到目前的{'歌曲庫' if k == 'library' else '模型'}資料夾：{src}")
        plan.append((k, src, dst))
    report("計算大小", 0.01)
    prints = {src: _storage_print(src) for _k, src, _dst in plan}   # fork：要在列檔案之前：之後才多出來、改過的沒有複製到，不能刪
    need = 0
    files: list[tuple[Path, Path, int]] = []

    def unreadable(e: OSError):
        # 漏掉讀不到的檔案還回報成功的話，使用者刪舊位置就永久遺失
        raise UserError(f"讀不到「{e.filename}」，已停止搬移（仍使用原本的位置）") from e

    for k, src, dst in plan:
        for root, _dirs, fs in os.walk(src, onerror=unreadable):
            for f in fs:
                s = Path(root) / f
                # fork：只看結尾。「歌詞.part2.lrc」、匯入的檔案就叫 .tmp、.part 的（original.tmp）是使用者的，漏掉的話刪舊位置就永久遺失
                if re.search(r"\.(tmp|part(-Frag\d+)?)$", f) and not re.fullmatch(r"original\.(tmp|part)", f):
                    continue   # 下載到一半的暫存檔不搬
                try:
                    size = s.stat().st_size
                except OSError as e:
                    unreadable(e)
                files.append((s, dst / s.relative_to(src), size))
                need += size
    free = shutil.disk_usage(tgt.anchor).free
    if need > free - (1 << 30):   # 至少多留 1 GB
        raise UserError(f"空間不夠：需要 {need / 1e9:.1f} GB，{tgt.anchor} 只剩 {free / 1e9:.1f} GB")
    done, t0, last = 0, time.time(), 0.0
    try:
        for _k, _src, dst in plan:   # 空的歌曲庫／模型資料夾也要建：不然搬完自訂位置不存在，之後匯入一律「找不到歌曲庫資料夾」
            dst.mkdir(parents=True, exist_ok=True)
        for s, d, size in files:
            d.parent.mkdir(parents=True, exist_ok=True)
            with open(s, "rb") as fi, open(d, "wb") as fo:
                while True:
                    b = fi.read(8 << 20)
                    if not b:
                        break
                    fo.write(b)
                    done += len(b)
                    if time.time() - last > 0.5:
                        last = time.time()
                        sp = done / max(1e-3, last - t0)
                        left = (need - done) / sp if sp > 0 else 0
                        eta = f"（約剩 {left / 60:.0f} 分鐘）" if left >= 90 else ""
                        report(f"搬移中 {done / 1e9:.1f}／{need / 1e9:.1f} GB{eta}", 0.02 + 0.93 * done / max(1, need))
            shutil.copystat(s, d)
            if d.stat().st_size != size:
                raise UserError(f"複製後大小不符：{s.name}，已停止搬移（仍使用原本的位置）")
    except BaseException:
        for _k, _src, dst in plan:   # 沒搬完：清掉新位置的半成品，繼續用舊的
            shutil.rmtree(dst, ignore_errors=True)
        raise
    report("核對檔案", 0.96)
    for k, src, dst in plan:
        a, b = dir_size(dst)
        exp = sum(sz for s, d, sz in files if d.is_relative_to(dst))
        if a != exp:
            for _k, _src, dst2 in plan:   # fork：先複製好的那一項也要清，不然重試同一個位置會被擋（已經有檔案）
                shutil.rmtree(dst2, ignore_errors=True)
            raise UserError("核對失敗：新位置的檔案總大小不符，已停止搬移（仍使用原本的位置）")
    with CONFIG_LOCK:
        cfg = load_config()
        old = list(cfg.get("storage_old", []))
        for k, src, dst in plan:
            cfg[k + "_dir"] = str(dst)
            cfg["storage_print"] = {**cfg.get("storage_print", {}), str(src): prints[src] if _own_storage(src, cfg) else ""}
            cfg["storage_own"] = {**cfg.get("storage_own", {}), str(dst): _dir_id(dst)}
            if str(src) not in old:
                old.append(str(src))
        cfg["storage_old"] = old
        save_config(cfg)
    _apply_storage()
    try:
        _SONG_CACHE.clear()
    except Exception:
        pass
    report("完成", 1.0)
    return {k: str(dst) for k, _src, dst in plan}


def delete_old_storage(path: str) -> None:
    """刪除搬移前的舊位置（只能刪設定裡記下來的舊位置，而且不能是目前正在用的）。"""
    cfg = load_config()
    old = cfg.get("storage_old", [])
    if path not in old:
        raise UserError("只能刪除搬移前的舊位置")
    p = Path(path)
    if _inside(LIB, p) or _inside(MODELS, p) or _inside(p, LIB) or _inside(p, MODELS):
        raise UserError("這是目前正在使用的位置，不能刪除")
    known = cfg.get("storage_print", {}).get(path)
    not_ours = UserError("這裡不是這份練唱台自己建的，或搬走之後內容有變動，別的練唱台可能還在用，不能刪除。確定不要的話，請自己刪除資料夾")
    if not known or known != _storage_print(p):
        raise not_ours
    # 例如搬走後又在原處（或它裡面）裝了原版：裡面已經是原版的檔案
    # fork：原版的設定指到這裡時，檔案可能一個都沒變，上面的比對擋不到
    if _other_install(p) or _original_uses(p) or any("desktop.py" in files for _root, _dirs, files in os.walk(p)):
        raise UserError("另一份練唱台還在用這裡的檔案，不能刪除")
    # fork：先改名再刪。有檔案開著就改不了名，不會刪到一半；改名後別的程式也不會再寫進來，這時比對的才算數
    tmp = p.with_name(f"{p.name}.deleting-{uuid.uuid4().hex[:8]}")
    stuck = "有些檔案刪不掉（可能被其他程式開著），關掉相關程式後再試一次"
    try:
        p.rename(tmp)
    except OSError as e:
        raise UserError(f"舊位置 {p} {stuck}") from e
    same = known == _storage_print(tmp)
    if same:
        shutil.rmtree(tmp, ignore_errors=True)
    if tmp.exists():   # 放回原處：舊位置留在清單上，剩下的檔案才有人管
        with contextlib.suppress(OSError):
            tmp.rename(p)
        raise UserError(f"舊位置 {tmp if tmp.exists() else p} {stuck}") if same else not_ours
    with CONFIG_LOCK:   # 刪很久：重新讀一次再改
        cfg = load_config()
        cfg["storage_old"] = [x for x in cfg.get("storage_old", []) if x != path]
        for k in ("storage_own", "storage_print"):   # 別的練唱台之後可能用同一個位置
            cfg.get(k, {}).pop(path, None)
        save_config(cfg)


def adopt_storage(path: str) -> dict:
    """換電腦、外接硬碟：直接改用一個已經有歌曲庫的資料夾（例如從舊電腦整個複製過來的），不複製檔案。
    path 可以是含有 library／models 的資料夾，或 library 資料夾本身。"""
    global LIB, MODELS, _GPU_INFO
    p = Path(path.strip().strip('"'))
    if not p.is_absolute() or not os.path.exists(p):
        raise UserError("找不到這個資料夾")
    lib = p / "library" if (p / "library").is_dir() else p
    # fork（S3 審查）：和 list_songs 一樣只算資料夾名是合法編號的，不然接用成功卻是空的歌曲庫
    n = sum(1 for d in lib.iterdir() if _SONG_ID_RE.fullmatch(d.name.lower()) and (d / "meta.json").exists()) if lib.is_dir() else 0
    if not n:
        raise UserError("這個資料夾裡沒有練唱台的歌曲庫（找不到任何歌曲）")
    if _original_uses(lib):   # fork
        # 複製到這份正在用的歌曲庫才看得到；這份正在用的就是原版的（以前接用過），改用預設位置再接用回來
        to, then = (DEFAULT_LIB, "，再到「儲存位置」接用它") if _original_uses(LIB) else (LIB, "")
        raise UserError("這是原版雷虎練唱台正在用的歌曲庫，接用會變成兩邊改同一批檔案。請先關掉兩邊，"
                        f"把裡面的歌曲資料夾複製到 {to}，同名的資料夾不要覆蓋{then}。做法見說明頁「可以和原版一起裝嗎？」")
    # fork：同 move_storage；更新也會把程式碼資料夾整個換掉
    if _inside(lib, ROOT) and not _same_place(lib, DEFAULT_LIB):
        raise UserError("這個歌曲庫在練唱台的程式資料夾裡面，更新或解除安裝時可能一起刪掉。請先把它搬到別的位置，再接用")
    out = {"library": str(lib), "songs": n}
    models = lib.parent / "models"
    # fork：別份安裝的模型不接（那一份解除安裝時會刪掉），原版搬到別處、正在用的也不接。先看好再鎖設定：原版的檔案被鎖住時要等
    take = lib.name == "library" and (models / "uvr").is_dir() and not _other_install(models) and not _original_uses(models)
    with CONFIG_LOCK:
        cfg = load_config()
        cfg["library_dir"] = str(lib)
        if take:
            cfg["models_dir"] = str(models)
            out["models"] = str(models)
        for q in (lib, models):   # fork：接用來的不算自己的
            cfg.get("storage_own", {}).pop(str(q), None)
        save_config(cfg)
    _apply_storage()
    if "models" in out:   # 別台電腦複製來的模型資料夾：顯示卡探測結果是那台的，重新探測
        try:
            (MODELS / "gpu_probe.json").unlink(missing_ok=True)
        except OSError:
            pass
        _GPU_INFO = None
        _GPU_PROBING["on"] = False   # 這次開程式已經在背景探測過的話，不重設就不會再探測，狀態一直是「不知道」
    try:
        _SONG_CACHE.clear()
    except Exception:
        pass
    return out
