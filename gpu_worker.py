"""雷虎練唱台：用顯示卡的工作（人聲分離、音高分析、歌詞辨識）在獨立的子程式裡執行（2.1.1）。

為什麼要分出來：
  PyTorch、ONNX Runtime、faster-whisper（CTranslate2）各有自己的顯示卡記憶體快取，
  torchcrepe 還會把模型存在全域變數裡，CUDA 執行環境本身也要 0.5～1 GB。
  這些在同一個程式裡就算清了也還不乾淨，只有程式結束才會全部還給系統。
  所以主程式（介面、播放、KEY 轉換）完全不載入 CUDA；要用顯示卡時才開子程式，
  子程式閒置 30 秒就結束，顯示卡記憶體回到開練唱台之前的水準，直播和 VTube Studio 不會被擠到。

做法：主程式用 subprocess 開 `python -c "import gpu_worker; gpu_worker.serve(...)"`，
  再用 multiprocessing.connection 互傳工作與結果。不用 multiprocessing.Process(spawn) 是因為
  spawn 會在子程式裡重新執行主程式的模組（介面、伺服器），又慢又容易出錯。
  按「停止」或「全部暫停」時直接結束子程式，顯示卡馬上釋放。
"""
from __future__ import annotations

import atexit
import contextlib
import gc
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

IDLE_EXIT = 30.0      # 子程式閒置幾秒後結束（把顯示卡記憶體全部還回去）
SPAWN_TIMEOUT = 90.0  # 子程式這麼久還沒連上就放棄（顯示卡處理程式改交給 CPU 處理程式，fork 第 7 批）
# 子程式多久沒有任何回報就當作卡住（結束它，GpuStalled 交給呼叫的人改用 CPU）。分離每一小段都會回報進度；
# 旋律分析中途沒有進度，用整體時間判斷
STALL = {"separate": 120.0, "whisper": 900.0, "pitch": 600.0, "probe": 180.0}


def _stall(name: str, args: tuple) -> float:
    """fork（3.6）：旋律分析中途沒有進度，固定 600 秒時長歌在 CPU 上會被當成卡住；放寬成音訊長度的 3 倍。
    args[0] 是 16 kHz 的單聲道音訊（pipeline.track_pitch 傳的 y16）。"""
    s = STALL.get(name, 600.0)
    if name == "pitch" and args and hasattr(args[0], "__len__"):
        s = max(s, 3 * len(args[0]) / 16000)
    if name == "whisper" and len(args) > 1:   # 模型還沒下載（約 1.6 GB，在子程式裡下載，中途沒有進度）：和安裝時一樣給 1 小時
        import pipeline as P
        end = f"--faster-whisper-{args[1].get('whisper_model') or 'large-v3-turbo'}"   # 設定檔手動填的可能有 *，不放進 glob
        if not any(d.name.endswith(end) and any(d.glob("snapshots/*/model.bin")) for d in (P.MODELS / "whisper").glob("models--*")):
            s = 3600.0
    return s


CURRENT = threading.local()   # 目前這個執行緒的工作：check() 會在按停止／暫停時丟出例外
MAX_WORKERS = 3       # 最多同時幾個子程式（兩首同時分離＋一首分析旋律）
ROOT = Path(__file__).resolve().parent

BELOW_NORMAL, NORMAL = 0x00004000, 0x00000020   # Windows 程式優先順序


# ================================================================ 子程式

def _set_priority(low: bool) -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            # fork：GetCurrentProcess 回傳虛擬控制代碼 -1，沒設型別時 ctypes 當 32 位元整數傳，64 位元上變成
            # 0xFFFFFFFF，SetPriorityClass 失敗（錯誤 6）。用自己的實例設型別，不改到共用的 windll.kernel32
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentProcess.restype = wintypes.HANDLE
            k.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            k.SetPriorityClass(k.GetCurrentProcess(), BELOW_NORMAL if low else NORMAL)
        except Exception:
            pass
    else:
        try:
            cur = os.getpriority(os.PRIO_PROCESS, 0)
            if low and cur < 10:
                os.setpriority(os.PRIO_PROCESS, 0, 10)
        except Exception:
            pass


def _parent_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) != 0   # 0 = 已結束
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _watch_parent(pid: int) -> None:
    """主程式被強制關掉時，子程式也跟著結束（不要留著佔顯示卡）。"""
    while True:
        time.sleep(3)
        if not _parent_alive(pid):
            os._exit(0)


def _cleanup() -> None:
    """每個工作做完：清掉 torchcrepe 的全域模型、PyTorch 的暫存。分離器、ONNX session、Whisper 模型
    在各工作裡已經刪掉；CUDA 執行環境本身要等子程式結束才會還。"""
    tc = sys.modules.get("torchcrepe.infer") or sys.modules.get("torchcrepe")
    if tc is not None:
        try:
            import torchcrepe
            torchcrepe.infer.model = None
            torchcrepe.infer.capacity = None
        except Exception:
            pass
    gc.collect()
    if "torch" in sys.modules:
        try:
            import torch
            if torch.cuda.is_available() and torch.cuda.is_initialized():
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass


def _vram(tag: str) -> None:
    """記下顯示卡記憶體剩多少（logs/app.log）。其他程式把顯示卡記憶體用滿時，Windows 會改用很慢的
    共用記憶體，分離看起來就像卡住；有這行才分得出來。"""
    try:
        import torch
        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            warn = "（不足：其他程式佔用太多，處理會非常慢）" if free < 1.5e9 else ""
            print(f"[gpu] {tag}：{torch.cuda.get_device_name()} 記憶體可用 {free / 1e9:.1f}／{total / 1e9:.1f} GB{warn}", flush=True)
    except Exception:
        pass


def _sep_diag(P, model: str) -> None:
    """fork（移植自 9e53d67）：分離失敗時把找原因需要的資訊寫進 logs/app.log：用哪張顯示卡、各卡的
    運算能力與記憶體、CUDA 環境變數、套件版本、模型檔大小。模型檔的檢查碼由 pipeline._check_model_file 核對，這裡不重算。"""
    lines = [f"[gpu] 分離失敗診斷（{model}）"]
    try:
        import contextlib
        from importlib.metadata import PackageNotFoundError, version

        import torch
        hip = getattr(torch.version, "hip", None)   # fork（8c）：ROCm 版
        vers = [f"torch {torch.__version__}（CUDA {torch.version.cuda}{f'、HIP {hip}' if hip else ''}）"]
        for n in ("audio-separator", "onnxruntime-gpu", "onnxruntime", "onnxruntime-directml"):
            with contextlib.suppress(PackageNotFoundError):
                vers.append(f"{n} {version(n)}")
        lines.append("  " + "、".join(vers))
        lines.append(f"  CUDA_DEVICE_ORDER={os.environ.get('CUDA_DEVICE_ORDER', '')} "
                     f"CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES', '')}")
        if torch.cuda.is_available():
            cur = torch.cuda.current_device()
            for i in range(torch.cuda.device_count()):
                free, total = torch.cuda.mem_get_info(i)
                sm = "sm_{}{}".format(*torch.cuda.get_device_capability(i))
                lines.append(f"  cuda:{i}{'（分離用這張）' if i == cur else ''} {torch.cuda.get_device_name(i)} "
                             f"{sm} 可用 {free / 1e9:.1f}／{total / 1e9:.1f} GB")
        else:
            lines.append("  torch.cuda.is_available() = False")
    except Exception as e:
        lines.append(f"  讀不到顯示卡／版本資訊：{type(e).__name__}: {e}")
    try:
        mp = P.MODELS / "uvr" / model
        size = (P.MODEL_FILES.get(model) or (None,))[0]
        if not mp.exists():
            lines.append(f"  模型檔不存在：{mp}")
        else:
            got = mp.stat().st_size
            ok = "" if not size else ("（大小正確）" if got == size else f"（大小不符，應為 {size}）")
            lines.append(f"  模型檔 {mp}：{got} bytes{ok}")
    except Exception as e:
        lines.append(f"  檢查模型檔失敗：{type(e).__name__}: {e}")
    print("\n".join(lines), flush=True)


def t_probe(P, progress):
    ok = P.cuda_ok()
    info = {"ok": bool(ok), "note": P.CUDA_NOTE, "cc": None, "name": ""}
    if ok:
        try:
            import torch
            info["cc"] = torch.cuda.get_device_capability(0)[0]
            info["name"] = torch.cuda.get_device_name(0)
            info["vram"] = int(torch.cuda.get_device_properties(0).total_memory)   # 顯示卡記憶體總量（位元組）
            from leihu import rocm
            rocm.log_devices(torch)   # fork（8c）：ROCm 時列出所有顯示卡
        except Exception:
            pass
    return info


@contextlib.contextmanager
def _no_ort_arena(on: bool):
    """fork（省記憶體模式）：載入模型的這段期間，ONNX Runtime 的 session 不用 CPU 記憶體池。audio-separator 沒有開放
    SessionOptions，只能在它建 session 時代入。記憶體池會照用過的峰值留著不還；關掉後分離結果逐位元相同，
    實測峰值少 1.2～1.6 GB、標準分軌慢約 6%。"""
    if not on:
        yield
        return
    import onnxruntime as ort
    orig = ort.InferenceSession

    def session(path, *a, sess_options=None, **kw):
        so = sess_options or ort.SessionOptions()
        so.enable_cpu_mem_arena = False
        return orig(path, *a, sess_options=so, **kw)

    ort.InferenceSession = session
    try:
        yield
    finally:
        ort.InferenceSession = orig   # 子程式還會處理別的工作：只影響這次載入的模型


def _tap_demix(mi, tap) -> None:
    """fork（兩模型平均）：寫檔前經手模型算出的（人聲, 伴奏）。audio-separator 寫檔時才把每一軌各自壓到峰值 0.9，
    在這裡平均，音量處理就和單一模型完全一樣。"""
    if mi.primary_stem_name.lower() != "vocals":
        raise RuntimeError(f"分離模型的主要分軌不是人聲：{mi.primary_stem_name}")
    demix = mi.demix

    def tapped(*a, **kw):
        d = demix(*a, **kw)
        v, i = mi.primary_stem_name, mi.secondary_stem_name
        d[v], d[i] = tap(d[v], d[i])
        return d
    mi.demix = tapped


def t_separate(P, progress, model: str, inp: str, out: str, overlap: int, autocast: bool,
               label: str, start: float, span: float, lean: bool = False) -> list[str]:
    parts = getattr(P, "HQV_PARTS", {}).get(model)
    if not parts:
        return _separate_one(P, progress, model, inp, out, overlap, autocast, label, start, span, lean)
    # fork：兩個模型依序各分一次（前一個放掉才載入下一個，顯示卡記憶體峰值不變），第二個寫出兩者平均。
    # 進度分配照實測時間（ep317 約六成）
    first: list = []

    def keep(vocals, inst):
        first.extend((vocals.copy(), inst.copy()))   # 寫檔時的壓音量會就地改陣列
        return vocals, inst

    def mean(vocals, inst):   # 就地算、算完就放掉：5 分鐘的歌一份 212 MB，寫檔時不用再多留一份
        v, i = first
        first.clear()
        v += vocals
        v *= 0.5
        i += inst
        i *= 0.5
        return v, i
    for p in _separate_one(P, progress, parts[0], inp, out, overlap, autocast, f"{label}（1／2）", start, span * 0.6, lean, keep):
        Path(p).unlink(missing_ok=True)   # 第一個模型寫出的分軌用不到，長歌一對好幾百 MB
    return _separate_one(P, progress, parts[1], inp, out, overlap, autocast, f"{label}（2／2）",
                         start + span * 0.6, span * 0.4, lean, mean)


def _separate_one(P, progress, model: str, inp: str, out: str, overlap: int, autocast: bool,
                  label: str, start: float, span: float, lean: bool = False, tap=None) -> list[str]:
    try:
        import torch  # noqa: F401  先載入 PyTorch 的 CUDA 函式庫，ONNX 會沿用同一份
    except Exception:
        pass
    from audio_separator.separator import Separator
    sep = Separator(output_dir=out, model_file_dir=str(P.MODELS / "uvr"),
                    output_format="WAV", sample_rate=P.SR, use_autocast=autocast,
                    # 高品質模型（Roformer）每一段音訊預設重複算 4 次再平均；2 次的結果幾乎一樣，時間約省一半
                    mdxc_params={"segment_size": 256, "override_model_segment_size": False, "batch_size": None,
                                 "overlap": overlap, "pitch_shift": 0})
    from leihu import directml   # fork（第 8 批）：DirectML 實驗開關，預設關
    if model.lower().endswith(".onnx") and (prov := directml.providers(getattr(sep, "onnx_execution_provider", None))):
        sep.onnx_execution_provider = prov
    # 2.3.5：audio-separator 模型載入失敗時會直接 sys.exit(1)，錯誤只剩「SystemExit: 1」看不出原因。
    # 把它的錯誤訊息收起來，改丟一般的錯誤，主程式才能改用標準模型、也能在歌曲清單上顯示真正的原因
    import logging
    errs: list[str] = []

    class _Grab(logging.Handler):
        def emit(self, rec):
            if rec.levelno >= logging.ERROR:
                errs.append(rec.getMessage())
    grab = _Grab()
    logging.getLogger("audio_separator").addHandler(grab)
    try:
        try:
            if model == P.HQ_VOCAL_ANVUEW:   # audio-separator 的名單裡沒有這個模型：直接給檔案和設定檔（pipeline.ensure_model 已經下載、核對過）
                sep.download_model_files = lambda name: (name, "MDXC", name, str(P.MODELS / "uvr" / name), P._HQ_VOCAL_ANVUEW_YAML)
            with _no_ort_arena(lean):
                sep.load_model(model_filename=model)
        except SystemExit:
            why = next((e for e in errs if e.startswith("Error:") or "Failed" in e), errs[0] if errs else "")
            raise RuntimeError(f"模型載入失敗（{model}）：{why[:300] or '原因不明'}") from None
        if tap:
            _tap_demix(sep.model_instance, tap)
        with P._sep_progress(label, progress, start, span):
            outs = sep.separate(inp)
        return [str(p) for p in P._outputs(outs, Path(out))]
    except SystemExit as e:
        # fork（9e53d67）：分離途中（不是載入模型）又被 sys.exit 時，真正的錯誤留在 __context__
        cause = e.__context__ or e
        _sep_diag(P, model)
        raise RuntimeError(f"{type(cause).__name__}: {cause}") from cause
    except Exception:
        _sep_diag(P, model)   # fork（9e53d67）
        raise
    finally:
        logging.getLogger("audio_separator").removeHandler(grab)
        # 確實刪掉模型與 ONNX session（ONNX Runtime 的顯示卡記憶體池要 session 被刪掉才會還）
        mi = getattr(sep, "model_instance", None)
        if mi is not None:
            if tap:
                vars(mi).pop("demix", None)   # _tap_demix 掛上的函式指回 mi，不拿掉要等 gc 才放掉
            for a in ("model_run", "model", "model_instance"):
                try:
                    setattr(mi, a, None)
                except Exception:
                    pass
        sep.model_instance = None
        del sep, mi


def t_pitch(P, progress, y16, cfg: dict, strict: bool):
    return P._track_pitch_local(y16, cfg, strict)


def t_whisper(P, progress, y16, cfg: dict, want: str, per_song: bool, raise_oom: bool = False,
              cpu_int8: bool = False) -> dict:
    """raise_oom（fork，Codex r2-3）：主程式正和別首重疊處理時為真：顯示卡記憶體不夠直接丟出去，交給佇列一次一首重做，
    不在這裡改用 CPU 重跑（佇列才知道要降低同時處理的數量）。其他 CUDA 錯誤照舊改用 CPU。
    cpu_int8（fork，8c）：ROCm 的顯示卡子程式丟 CpuWhisperNeeded、改派過來時直接用 CPU int8（同原本的退回）。"""
    progress("載入語音辨識模型（第一次會下載）", 0.7)
    model = P._whisper_model(cfg, raise_oom=raise_oom, cpu_int8=cpu_int8)
    try:
        progress("判斷歌詞語言", 0.74)
        lang, lang_note = P.pick_language(model, y16, want, per_song)
        progress("辨識歌詞", 0.75)
        stats: list = []
        # 顯示卡和退回 CPU 用同一組參數：不然同一首歌會切出不同的句子與時間（faster-whisper 預設靜音 2000 ms）
        kw = dict(language=lang, vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
                  word_timestamps=True, condition_on_previous_text=False, beam_size=5)
        try:
            segs, info = model.transcribe(y16, **kw)
            words = P._collect_words(segs, len(y16) / P.PITCH_SR, progress, stats)
        except RuntimeError as e:
            msg = str(e).lower()
            if raise_oom and "out of memory" in msg:
                raise
            m = model.model
            if getattr(m, "device", None) == "cpu" and str(getattr(m, "compute_type", "")).startswith("int8"):
                raise   # 本來就是 CPU int8：重載同一個模型再跑也不會好（CPU 預設精度照舊退回 int8 再試）
            if not any(k in msg for k in ("cuda", "cublas", "cudnn", "hip", "rocm", "rocblas", "miopen", ".dll", "out of memory")):
                raise   # 不是顯示卡的問題：用 CPU 重跑一次 large-v3-turbo 也不會好，只是多等
            # 例如有顯示卡但缺 CUDA 函式庫：改用 CPU 重跑
            traceback.print_exc()
            from leihu import rocm
            rocm.guard_cpu_whisper()   # fork（8c）：ROCm 時不在載過 torch 的行程裡用 CPU，丟出去由主程式改派
            from faster_whisper import WhisperModel
            try:
                model.model.unload_model()
            except Exception:
                pass
            model = WhisperModel(cfg.get("whisper_model") or "large-v3-turbo", device="cpu",
                                 compute_type="int8", download_root=str(P.MODELS / "whisper"))
            segs, info = model.transcribe(y16, **kw)
            stats = []
            words = P._collect_words(segs, len(y16) / P.PITCH_SR, progress, stats)
        return {"words": [{"word": w.word, "start": w.start, "end": w.end,
                           "probability": getattr(w, "probability", None)} for w in words],
                "stats": stats, "language": getattr(info, "language", lang) or "",
                "lang": lang, "lang_note": lang_note}
    finally:
        try:
            model.model.unload_model()   # CTranslate2：模型與它的顯示卡記憶體一起放掉
        except Exception:
            pass
        del model


def t_mms(P, progress, song_dir: str, lines: list, skip: list, back_ranges, cpu: bool = False, hints=None) -> list:
    """2.5.0 歌詞逐字強制對齊（MMS）。"""
    import mms_align as M
    d = Path(song_dir)
    notes = []
    try:
        import json
        pj = json.loads((d / "pitch.json").read_text("utf-8"))
        notes = [(float(a), float(b), float(m)) for a, b, m in pj.get("notes", [])]
    except Exception:
        pass
    import faulthandler
    with contextlib.suppress(Exception):   # 平常 5～40 秒；卡住時把停在哪一行寫進 app.log，才查得到原因
        faulthandler.dump_traceback_later(45, repeat=True, file=sys.stdout)
    try:
        return M.align(d, lines, P.MODELS, notes, back_ranges=back_ranges, skip=skip, progress=progress,
                       # fork：不看 is_available()：裝的 PyTorch 不支援這張卡時它也是真的，跑下去才失敗
                       device="cpu" if cpu or not P.cuda_ok() else None, furigana=P.furigana, hints=hints)
    finally:
        faulthandler.cancel_dump_traceback_later()
        M._MODEL.clear()   # fork：和其他工作一樣做完就放掉模型（1.2 GB），不然接著分離可能顯示卡記憶體不夠


TASKS = {"probe": t_probe, "separate": t_separate, "pitch": t_pitch, "whisper": t_whisper, "mms": t_mms}


def serve(address, authkey_hex: str | None, parent_pid: int, token: str = "") -> None:
    """子程式進入點。authkey_hex 是 None 時從標準輸入讀第一行（fork：不放在命令列）。"""
    if authkey_hex is None:
        authkey_hex = sys.stdin.readline().strip()   # fork（review-refactor-dimensions.md S8）
    from leihu import rocm
    rocm.worker_setup()   # fork（8c）：ROCm 的 CTranslate2 設定、不載 torch 的子程式擋掉 torch；要在下一行之前
    # CTranslate2 預設會把用過的顯示卡記憶體留著重複用；改成用完就還（要在載入 ctranslate2 之前設定）
    os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")
    from multiprocessing.connection import Client
    conn = Client(address, authkey=bytes.fromhex(authkey_hex))
    threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True).start()
    sys.path.insert(0, str(ROOT))
    from leihu import logstamp
    logstamp.install()   # fork：子程式直接寫 app.log，不經過伺服器的 sys.stdout，要自己加時間
    import pipeline as P
    P.IN_WORKER = True
    # import 成功才報到：失敗的子程式要讓主程式當成啟動失敗（有原因、會改用 CPU 備援）
    conn.send(("hello", os.getpid(), token))
    if os.environ.get("LEIHU_CPU_WORKER"):
        try:
            import torch
            torch.set_num_threads(max(1, (os.cpu_count() or 2) // 2))
        except Exception:
            pass
        _set_priority(True)
    print(f"[gpu] 子程式 {os.getpid()} 啟動" + ("（只用 CPU）" if os.environ.get("LEIHU_CPU_WORKER") else ""), flush=True)
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if not msg or msg[0] == "exit":
            break
        _, name, args, kw, low = msg
        _set_priority(low)

        def progress(step, p):
            conn.send(("p", step, p))
        try:
            if name != "probe":
                _vram(f"{name} 開始")
            res = TASKS[name](P, progress, *args, **kw)
            out = ("ok", res)
        except BaseException as e:   # noqa: BLE001  任何錯誤都要回報給主程式
            if not isinstance(e, rocm.CpuWhisperNeeded):   # fork（8c）：改派的訊號，主程式會記一行，不是錯誤
                traceback.print_exc()
            out = ("err", type(e).__name__, str(e))
        finally:
            _cleanup()
            if name != "probe":
                _vram(f"{name} 結束、清理後")
        try:
            conn.send(out)
        except Exception as e:
            conn.send(("err", type(e).__name__, f"結果傳不回主程式：{e}"))
    print(f"[gpu] 子程式 {os.getpid()} 閒置結束，顯示卡記憶體已釋放", flush=True)
    os._exit(0)


# ================================================================ 主程式這一端

class WorkerFailed(RuntimeError):
    """子程式開不起來或卡住。顯示卡處理程式開不起來時交給 CPU 處理程式（fork 第 7 批：原本改在主程式裡做，
    伺服器會載入 torch、CUDA）。"""


class GpuStalled(WorkerFailed):
    """顯示卡處理程式做到一半沒有進度：幾乎都是顯示卡被其他程式（直播軟體、VTube Studio、遊戲）佔滿。
    這時改在主程式裡用顯示卡做只會一樣卡、還會拖慢整台電腦，所以不改到主程式，交給呼叫的人改用 CPU。"""


class RemoteError(RuntimeError):
    def __init__(self, kind: str, msg: str):
        super().__init__(f"{kind}: {msg}" if kind not in ("RuntimeError",) else msg)
        self.kind, self.msg = kind, msg


# cuda 要是字的開頭、hip 後面要接 error：訊息裡可能有路徑（D:\Barracuda\…、D:\Hip Hop\…）
_GPU_ERROR = re.compile(r"\b(?:nv)?cuda|cublas|cudnn|\bhip error|rocblas|miopen|\bhsa\b", re.I)


def _gpu_error(e: RemoteError) -> bool:
    """fork：顯示卡本身的錯誤。驅動重設（遊戲、直播軟體弄當了）之後，同一個程式裡的 CUDA 不會恢復。
    記憶體不足不算：做完會釋放，別處有自己的處理。"""
    return e.kind not in ("UserError", "CpuWhisperNeeded", "NoGpuCt2") and bool(_GPU_ERROR.search(str(e))) \
        and "out of memory" not in str(e).lower()


def _exit_reason(err: Path | None) -> str:
    """子程式寫下的 traceback 的最後一行（真正的原因）；沒有（例如原生程式當掉）時請看 app.log。讀完刪掉暫存檔。"""
    text = ""
    if err:
        try:
            text = err.read_text("utf-8", errors="replace")
            err.unlink(missing_ok=True)
        except OSError:   # 沒有寫（正常結束、原生程式當掉）
            pass
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[-1][:300] if lines else "沒有留下原因，詳細情形在 logs/app.log"


class _Worker:
    def __init__(self, proc, conn, pid):
        self.proc, self.conn, self.pid = proc, conn, pid
        self.busy = True
        self.stale = False   # fork：開著的時候別的子程式顯示卡出錯：做完手上的就結束，不拿來重試
        self.last = time.time()
        self.err: Path | None = None   # 子程式結束時寫 traceback 的暫存檔（_exit_reason）

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        for fn in (lambda: os.kill(self.pid, 9) if sys.platform != "win32" else _win_kill(self.pid),
                   lambda: _kill_tree(self.proc), self.proc.kill):
            try:
                fn()
            except Exception:
                pass
        try:
            self.conn.close()
        except Exception:
            pass
        try:
            self.proc.wait(5)
        except Exception:
            pass


_JOB = {"h": None}
_JOB_LOCK = threading.Lock()   # 同時開兩個子程式時只建一個工作物件


def _bind_to_job(proc) -> None:
    """Windows：把子程式放進「練唱台關掉就一起結束」的工作物件（Job Object）。
    就算子程式卡在顯示卡運算裡、自己的檢查跑不動，練唱台一關，系統也會把它（和它開的 Python）一起結束。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)   # 自己的實例：設型別不改到共用的 windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        with _JOB_LOCK:
            if _JOB["h"] is None:
                class BASIC(ctypes.Structure):
                    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                                ("SchedulingClass", wintypes.DWORD)]

                class IO(ctypes.Structure):
                    _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

                class EXT(ctypes.Structure):
                    _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                                ("PeakJobMemoryUsed", ctypes.c_size_t)]
                h = k.CreateJobObjectW(None, None)
                info = EXT()
                info.Basic.LimitFlags = 0x2000   # KILL_ON_JOB_CLOSE
                if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
                    print(f"[gpu] 無法設定工作物件（{ctypes.get_last_error()}）", flush=True)
                _JOB["h"] = h
            if not k.AssignProcessToJobObject(_JOB["h"], int(proc._handle)):
                print(f"[gpu] 無法把處理程式放進工作物件（{ctypes.get_last_error()}）", flush=True)
    except Exception as e:
        print(f"[gpu] 工作物件設定失敗：{e}", flush=True)


def _kill_tree(proc) -> None:
    """Windows 虛擬環境的 python.exe 只是啟動器，真正的 Python 是它開出來的：要連同它開的程式一起結束，
    不然真正在用顯示卡的那個會留在背景。"""
    if sys.platform == "win32" and proc.poll() is None:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=0x08000000, timeout=15)


def _win_kill(pid: int) -> None:
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
    if h:
        k.TerminateProcess(h, 1)
        k.CloseHandle(h)


class Pool:
    notorch = False   # 類別預設值：測試用 Pool.__new__ 建的也有

    def __init__(self, cpu: bool = False, notorch: bool = False):
        self.cpu = cpu   # True：只用 CPU 的處理程式（直播中用，完全不碰顯示卡）
        self.notorch = notorch   # fork（8c）：子程式不載 torch（ROCm 時 CPU 的歌詞辨識，見 leihu/rocm.py）
        self.label = "CPU 處理程式" if cpu else "顯示卡處理程式"   # fork（第 7 批）：log、錯誤訊息分得出是哪一種
        self.cv = threading.Condition()
        self.workers: list[_Worker] = []
        self.starting = 0
        self.listener = None
        self.hello: dict[str, tuple[int, object]] = {}   # 啟動編號 → (pid, 連線)
        self.waiting: set[str] = set()   # fork（2.3.6 審查）：還在等報到的啟動編號；不在裡面的報到（取消、逾時之後才來）直接關掉
        self.authkey = secrets.token_bytes(16)
        self.started = False
        self.no_retry: set[str] = set()   # fork：換了新的子程式還是顯示卡出錯的工作
        self.generation = 0   # shutdown() 加一：啟動途中的子程式用的是舊設定，啟動完丟掉

    # -- 子程式管理
    def _start(self) -> None:
        if self.started:
            return
        from multiprocessing.connection import Listener
        self.listener = Listener(authkey=self.authkey)
        threading.Thread(target=self._accept, daemon=True, name="gpu-accept").start()
        threading.Thread(target=self._reaper, daemon=True, name="gpu-reaper").start()
        atexit.register(self.shutdown)
        self.started = True

    def _accept(self) -> None:
        while True:
            try:
                c = self.listener.accept()
                # 子程式 import 完才報到：每個連線各自等，不擋住別個子程式
                threading.Thread(target=self._hello, args=(c,), daemon=True, name="gpu-hello").start()
            except Exception:
                time.sleep(0.5)

    def _hello(self, c) -> None:
        try:
            msg = c.recv()
        except Exception:
            c.close()
            return   # 子程式沒報到就結束了：_spawn 看結束代碼
        with self.cv:
            if isinstance(msg, tuple) and len(msg) >= 3 and msg[0] == "hello" and msg[2] in self.waiting:
                self.hello[msg[2]] = (msg[1], c)
                self.cv.notify_all()
                return
        c.close()   # fork（2.3.6 審查）：格式不對，或那次啟動已經取消、逾時：沒人會領，不關會一直佔著連線

    def _spawn(self) -> _Worker:
        # fork（第 7 批）：子程式開不起來（例如 import 失敗）時把 traceback 寫到暫存檔，錯誤訊息才有真正的原因，
        # 不是只有「代碼 1」
        err = Path(tempfile.gettempdir()) / f"leihu-spawn-{os.getpid()}-{secrets.token_hex(4)}.txt"
        token = secrets.token_hex(8)   # 只認這次啟動的子程式報到，不會接到先前取消掉的那個
        code = ("import traceback\n"
                "try:\n"
                "    import gpu_worker\n"
                f"    gpu_worker.serve({self.listener.address!r}, None, {os.getpid()}, {token!r})\n"
                "except BaseException as e:\n"
                "    if not isinstance(e, SystemExit) or e.code not in (0, None):\n"
                f"        open({str(err)!r}, 'w', encoding='utf-8').write(traceback.format_exc())\n"
                "    raise\n")
        cmd = [sys.executable, "-c", code]
        flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        if self.cpu:   # 看不到顯示卡：PyTorch、ONNX 都改用 CPU；只用一半的核心，留給直播軟體
            half = str(max(1, (os.cpu_count() or 2) // 2))
            env.update(CUDA_VISIBLE_DEVICES="-1", OMP_NUM_THREADS=half, MKL_NUM_THREADS=half, LEIHU_CPU_WORKER="1")
        if self.notorch:
            env["LEIHU_NO_TORCH"] = "1"
        out = None
        try:
            sys.stdout.flush()
            sys.stdout.fileno()
            out = sys.stdout   # 子程式的訊息也寫進 logs/app.log（沒指定的話 Windows 會寫到看不見的主控台）
        except Exception:
            out = None
        t0 = time.time()
        print(f"[gpu] 開啟{self.label}…", flush=True)
        if sys.platform == "win32":
            flags |= 0x00000004   # CREATE_SUSPENDED：先放進工作物件再開始跑，它開出的 Python 才會一起被管到
        with self.cv:
            self.waiting.add(token)   # fork（2.3.6 審查）：開子程式之前就登記，報到得快也不會被 _hello 當成沒人要的關掉
        try:
            # fork（review-refactor-dimensions.md S8）：authkey 從標準輸入傳，不放在命令列（同一使用者的其他程式讀得到命令列）
            proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, creationflags=flags, stdin=subprocess.PIPE,
                                    stdout=out, stderr=subprocess.STDOUT if out else None)
        except BaseException:
            with self.cv:
                self.waiting.discard(token)
            raise
        try:
            proc.stdin.write(self.authkey.hex().encode() + b"\n")   # 幾十個位元組，管道放得下，子程式還沒開始跑也不會卡住
            proc.stdin.close()
        except OSError:
            pass   # 子程式已經結束：下面等報到時看結束代碼
        _bind_to_job(proc)
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle)))
            except Exception as e:
                print(f"[gpu] 無法啟動處理程式：{e}", flush=True)
        end = time.time() + SPAWN_TIMEOUT
        check = getattr(CURRENT, "check", None)
        try:
            while True:
                if check:
                    check()   # 停止、全部暫停：不等到啟動完（鎖外呼叫）
                with self.cv:
                    # Windows 的虛擬環境 python.exe 會再開一個真正的 Python，回報的 pid 是那一個（不是 proc.pid）
                    got = self.hello.pop(token, None)
                    if got:
                        self.waiting.discard(token)
                        print(f"[gpu] {self.label} {got[0]} 已連上（{time.time() - t0:.1f} 秒）", flush=True)
                        w = _Worker(proc, got[1], got[0])
                        w.err = err
                        return w
                    if proc.poll() is not None:
                        raise WorkerFailed(f"{self.label}啟動失敗（代碼 {proc.returncode}）：{_exit_reason(err)}")
                    if time.time() > end:
                        raise WorkerFailed(f"{self.label}啟動逾時（{SPAWN_TIMEOUT:.0f} 秒還沒連上）")
                    self.cv.wait(0.5)
        except BaseException:
            with self.cv:
                self.waiting.discard(token)
                got = self.hello.pop(token, None)
            if got:   # fork（2.3.6 審查）：已經報到、但這次放棄了：連線要關
                with contextlib.suppress(Exception):
                    got[1].close()
            try:
                _kill_tree(proc)
            except Exception:
                pass
            proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(5)
            err.unlink(missing_ok=True)   # 錯誤訊息已經讀進例外了
            raise

    def _acquire(self) -> _Worker:
        check = getattr(CURRENT, "check", None)
        while True:
            generation = None
            while generation is None:
                if check:
                    check()   # 等空位時也要能停止（鎖外呼叫）
                with self.cv:
                    self._start()
                    for w in self.workers:
                        if not w.busy and w.alive():
                            w.busy = True
                            return w
                    if len(self.workers) + self.starting < MAX_WORKERS:
                        self.starting += 1
                        generation = self.generation
                    else:
                        self.cv.wait(1)
            try:
                w = self._spawn()
            except BaseException:
                with self.cv:
                    self.starting -= 1
                raise
            with self.cv:
                self.starting -= 1   # fork：和登記在同一把鎖裡：中間放開的話，別的工作會以為還有名額，多開一個
                if generation == self.generation:
                    self.workers.append(w)
                    return w
            w.kill()   # 啟動途中 shutdown()（例如搬移歌曲庫）：重開一個

    def _release(self, w: _Worker) -> None:
        with self.cv:
            if not w.stale:   # fork：在鎖裡看：call() 可能剛好這時標上，放回去會被拿來重試
                w.busy = False
                w.last = time.time()
                self.cv.notify_all()
                return
        self._drop(w)

    def _drop(self, w: _Worker) -> None:
        w.kill()
        with self.cv:
            if w in self.workers:
                self.workers.remove(w)
            self.cv.notify_all()

    def _reaper(self) -> None:
        from leihu import rocm
        while True:
            time.sleep(3)
            old = []
            # fork（8c 決定 5）：ROCm 的顯示卡處理程式閒置 3 分鐘才結束（直播中照 30 秒）。在鎖外問：
            # live_status 可能要掃描程式清單好幾秒，鎖著會擋住派工和 shutdown。死掉的先移出名單（查詢時派工才看得到空位）；
            # 只回收第一次就閒置超過 30 秒的（兩次之間才跨過的留到下一輪，否則沒問過直播狀態就用 30 秒收掉）
            with self.cv:
                alive = [w for w in self.workers if w.alive()]
                if len(alive) < len(self.workers):
                    self.workers = alive
                    self.cv.notify_all()   # 等空位的派工不用等到下一次每秒重查
                now = time.time()
                due = [w for w in self.workers if not w.busy and now - w.last > IDLE_EXIT]
            limit = IDLE_EXIT if self.cpu or not due else max(IDLE_EXIT, rocm.idle_exit(IDLE_EXIT))
            with self.cv:
                for w in due:
                    if w in self.workers and not w.busy and time.time() - w.last > limit:
                        self.workers.remove(w)
                        old.append(w)
            for w in old:
                try:
                    w.conn.send(("exit",))
                    w.proc.wait(10)
                except Exception:
                    pass
                if w.alive():
                    w.kill()

    def shutdown(self) -> None:
        with self.cv:
            self.generation += 1
            ws, self.workers = list(self.workers), []
        for w in ws:
            w.kill()

    def count(self) -> int:
        with self.cv:
            return len(self.workers)

    # -- 呼叫
    def call(self, name: str, *args, **kw):
        """fork：顯示卡出錯時換一個新的子程式再做一次（_call 已經把出錯的那個結束掉），不然後面排隊的歌會一直用到壞的那個。
        換了還是一樣的工作，之後不再多試，照原本的方式退回。"""
        try:
            return self._call(name, *args, **kw)
        except RemoteError as e:
            if self.cpu or not _gpu_error(e) or name in self.no_retry:
                raise
            print(f"[gpu] {name} 顯示卡出錯，換一個處理程式再試一次：{e}", flush=True)
            with self.cv:   # 閒著的也是出錯之前開的：不能拿來重試
                idle = [w for w in self.workers if not w.busy]
                self.workers = [w for w in self.workers if w.busy]
                for w in self.workers:
                    w.stale = True
                # 先全部移出名單再結束：結束一個要好幾秒，別的工作會拿到還沒輪到的
                self.cv.notify_all()
            for w in idle:
                w.kill()
        try:
            return self._call(name, *args, **kw)
        except RemoteError as e:
            if _gpu_error(e):
                self.no_retry.add(name)
            raise

    def _call(self, name: str, *args, progress=None, low: bool = False, **kw):
        """在子程式裡執行 TASKS[name]。progress(step, p) 由主程式這邊呼叫；它或 CURRENT.check() 丟出例外
        （停止、暫停）時直接結束子程式，顯示卡馬上釋放。子程式太久沒回報就當作卡住（WorkerFailed）。"""
        stall = _stall(name, args)   # 在 _acquire 前面：丟例外時不會一直占著處理程式
        w = self._acquire()
        ok = False
        check = getattr(CURRENT, "check", None)
        t0 = last = time.time()
        print(f"[gpu] {name} 交給{'CPU ' if self.cpu else ''}處理程式 {w.pid}" + ("（低優先順序）" if low else ""),
              flush=True)

        def died() -> RuntimeError:
            try:
                w.proc.wait(2)
            except Exception:
                pass
            return RuntimeError(f"{self.label}意外結束（代碼 {w.proc.returncode}）：{_exit_reason(w.err)}")
        try:
            try:
                w.conn.send(("task", name, args, kw, low))
            except (EOFError, OSError) as e:
                raise died() from e
            while True:
                # 子程式死掉時管線關閉，poll／recv 直接丟例外，走不到下面的 alive() 檢查
                try:
                    ready = w.conn.poll(0.5)
                    msg = w.conn.recv() if ready else None
                except (EOFError, OSError) as e:
                    raise died() from e
                if ready:
                    last = time.time()
                    if msg[0] == "p":
                        if progress:
                            progress(msg[1], msg[2])
                        continue
                    ok = True   # 子程式正常回覆（成功或一般錯誤）：可以繼續用
                    print(f"[gpu] {name} {'完成' if msg[0] == 'ok' else '失敗'}（{time.time() - t0:.1f} 秒）", flush=True)
                    if msg[0] == "ok":
                        return msg[1]
                    if msg[1] == "UserError":
                        import pipeline as P
                        raise P.UserError(msg[2])
                    err = RemoteError(msg[1], msg[2])
                    ok = self.cpu or not _gpu_error(err)
                    raise err
                if check:
                    check()
                if not w.alive():
                    raise died()
                if time.time() - last > stall:
                    raise GpuStalled(f"{self.label} {stall:.0f} 秒沒有回應（{name}）")
        finally:
            if ok and w.alive():
                self._release(w)
            else:
                self._drop(w)


POOL = Pool()
CPU_POOL = Pool(cpu=True)   # 2.3.2：直播中用的 CPU 處理程式
WHISPER_CPU_POOL = Pool(cpu=True, notorch=True)   # fork（8c）：ROCm 時 CPU 的歌詞辨識（不載 torch，避開 OpenMP 衝突）


def shutdown_all() -> None:
    """fork（A3）：關掉這個模組裡的每一個處理程式池；搬移歌曲庫或模型後重開，才會用新的位置。
    新增的池只要放在模組層級就會一起關（原本每加一個池要記得改兩處）；一個池關不掉不影響其他池，原因印出來。"""
    for name, pool in list(globals().items()):
        if isinstance(pool, Pool):
            try:
                pool.shutdown()
            except Exception as e:
                print(f"[gpu_worker] 關閉 {name} 失敗：{e!r}", flush=True)


def _cpu_pool(name: str) -> Pool:
    from leihu import rocm
    return WHISPER_CPU_POOL if name == "whisper" and rocm.active() else CPU_POOL


_BROKEN = {"until": 0.0, "why": ""}
# 2.3.2：顯示卡記憶體不到 10 GB 時，一次只讓一個工作用顯示卡。
# 實測 8 GB 卡上「分離（BS-Roformer）」和「上一首的音高分析」同時跑，分離會卡在 2% 不動。
_GPU_GATE = threading.Lock()


class _gate:
    def __init__(self, progress):
        self.on, self.progress = False, progress

    def __enter__(self):
        try:
            import pipeline as P
            if P.parallel_ok():
                return self
        except Exception:
            pass
        check = getattr(CURRENT, "check", None)
        waited = False
        while not _GPU_GATE.acquire(timeout=0.5):
            if not waited:
                waited = True
                print("[gpu] 顯示卡正在處理另一個工作，等它做完", flush=True)
            if check:
                check()   # 等的時候也能停止、暫停
        self.on = True
        return self

    def __exit__(self, *exc):
        if self.on:
            _GPU_GATE.release()
        return False


def broken_info() -> dict | None:
    """fork（第 7 批）：顯示卡處理程式開不起來、暫時改用 CPU 處理程式的期間（到什麼時候、原因）；不在期間是 None。
    /api/status 用，狀態列顯示。"""
    if time.time() < _BROKEN["until"]:
        return {"until": _BROKEN["until"], "why": _BROKEN["why"]}
    return None


def _cpu_fallback(name: str, args: tuple, progress, kw: dict, why: str):
    """fork（第 7 批）：顯示卡處理程式開不起來時交給 CPU 處理程式，不在伺服器裡做
    （原本的 _local 會讓伺服器載入 torch、CUDA）。CPU 處理程式也開不起來就讓這首失敗，錯誤訊息是真正的原因。
    CURRENT.cpu_fallback 記下原因，佇列做完這首後寫進歌曲的說明（Jobs._work）。
    why 由呼叫端傳入（fork，2.3.6 審查：在這裡重讀 _BROKEN，10 分鐘到期那一刻別的執行緒剛好清掉，會讀到空的）。"""
    print(f"[gpu] {name} 交給 CPU 處理程式（顯示卡處理程式無法啟動：{why}）", flush=True)
    try:
        res = _cpu_pool(name).call(name, *args, progress=progress, low=True, **kw)
    except GpuStalled:
        raise   # CPU 處理程式開起來了、只是沒有回應：照一般的卡住處理
    except WorkerFailed as e:
        traceback.print_exc()
        raise _unavailable(f"顯示卡和 CPU 處理程式都無法啟動：{e}（顯示卡處理程式：{why}）") from e
    CURRENT.cpu_fallback = why   # Agy 審查 2：CPU 真的做完才記（失敗的那首不寫「改用 CPU 處理」）
    return res


def _cpu_call(name: str, args: tuple, progress, kw: dict):
    """直播中直接用 CPU 處理程式（call 的 cpu=True）。開不起來也是處理程式開不起來的錯誤（第 7 批），這首直接失敗、
    顯示原因；開起來但沒有回應照一般的卡住處理。"""
    try:
        return _cpu_pool(name).call(name, *args, progress=progress, low=True, **kw)
    except GpuStalled:
        raise
    except WorkerFailed as e:
        traceback.print_exc()
        raise _unavailable(f"CPU 處理程式無法啟動：{e}") from e


def _unavailable(msg: str):
    """處理程式開不起來的錯誤：UserError（佇列直接顯示訊息），標 worker_unavailable，分離不會當成模型或精度的
    問題去重試、退回聲像分離（jobs._no_worker）。"""
    import pipeline as P
    err = P.UserError(msg)
    err.worker_unavailable = True
    return err


def call(name: str, *args, progress=None, cpu: bool = False, **kw):
    """主程式呼叫：直播中（偵測到直播軟體）子程式用較低的優先順序跑。
    cpu=True：在完全不碰顯示卡的處理程式裡跑（直播中用：直播軟體和 VTube Studio 佔著顯示卡時，
    顯示卡運算會被擠到幾乎停住，實測分離一首卡在 2% 好幾分鐘）。
    顯示卡處理程式開不起來時交給 CPU 處理程式（fork，第 7 批），接下來 10 分鐘也先不開，避免每首都等一次。"""
    if cpu:
        return _cpu_call(name, args, progress, kw)
    low = False
    try:
        import pipeline as P
        low = bool(P.live_status()["hold"])
    except Exception:
        pass
    until, why = _BROKEN["until"], _BROKEN["why"]   # fork（2.3.6 審查）：一次讀出來，下面判斷和原因用同一份
    if until and time.time() >= until:
        print("[gpu] 10 分鐘到了，重新試著開顯示卡處理程式", flush=True)
        _BROKEN.update(until=0.0, why="")
    elif time.time() < until:
        return _cpu_fallback(name, args, progress, kw, why)
    try:
        with _gate(progress):
            return POOL.call(name, *args, progress=progress, low=low, **kw)
    except RemoteError as e:
        if name != "whisper" or e.kind not in ("CpuWhisperNeeded", "NoGpuCt2"):
            raise
        # fork（8c）：ROCm 的顯示卡子程式不能在 CPU 上辨識（leihu/rocm.py）：交給不載 PyTorch 的處理程式。
        # 顯示卡失敗後的退回用 CPU int8（同原本）；看不到顯示卡（NoGpuCt2）照一般 CPU 流程
        print(f"[gpu] {name}：{e.msg}", flush=True)
        return _cpu_call(name, args, progress, {**kw, "cpu_int8": True} if e.kind == "CpuWhisperNeeded" else kw)
    except GpuStalled as e:
        print(f"[gpu] {e}", flush=True)
        try:
            import pipeline as P
            P.gpu_stalled_mark()   # 接下來一段時間先當作顯示卡很忙：新工作直接用 CPU
        except Exception:
            pass
        if name == "pitch":
            print("[gpu] 顯示卡太忙，音高分析改用 CPU 處理", flush=True)
            return _cpu_call(name, args, progress, kw)   # fork（2.3.6 審查）：CPU 處理程式也開不起來時用統一的錯誤
        raise   # separate：由 pipeline 改用 CPU＋標準模型重做；其他工作直接回報失敗
    except WorkerFailed as e:   # 子程式根本開不起來：交給 CPU 處理程式
        traceback.print_exc()
        _BROKEN.update(until=time.time() + 600, why=str(e))
        print(f"[gpu] 顯示卡處理程式無法啟動，接下來 10 分鐘的工作改交給 CPU 處理程式：{e}", flush=True)
        return _cpu_fallback(name, args, progress, kw, str(e))
