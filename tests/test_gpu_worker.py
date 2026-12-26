"""gpu_worker.py 的修正（第 1 批）。"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "win32", reason="SetPriorityClass 只有 Windows")
def test_set_priority_really_changes_priority_class():
    """GetCurrentProcess 回傳的虛擬控制代碼是 -1：沒設型別時 ctypes 當 32 位元整數傳，64 位元 Windows 上變成
    0xFFFFFFFF，SetPriorityClass 失敗、又沒檢查回傳值，低優先順序從來沒生效。在子行程裡改，不影響跑測試的行程。"""
    code = (
        "import ctypes, sys; from ctypes import wintypes; sys.path.insert(0, '.'); import gpu_worker as G\n"
        "k = ctypes.WinDLL('kernel32')\n"  # 另一個實例：不改到受測程式用的 windll.kernel32
        "k.GetCurrentProcess.restype = wintypes.HANDLE\n"
        "k.GetPriorityClass.argtypes = (wintypes.HANDLE,)\n"
        "G._set_priority(True); low = k.GetPriorityClass(k.GetCurrentProcess())\n"
        "G._set_priority(False); normal = k.GetPriorityClass(k.GetCurrentProcess())\n"
        "print(hex(low), hex(normal))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["0x4000", "0x20"]  # BELOW_NORMAL、NORMAL


@pytest.mark.skipif(sys.platform != "win32", reason="工作物件只有 Windows")
def test_export_ffmpeg_ends_with_the_server(tmp_path):
    """關視窗時伺服器是直接被結束的：它開的 ffmpeg 要跟著結束，不會留在背景繼續轉檔、占住檔案（M18）。"""
    import ctypes

    code = ("import subprocess, sys, time; sys.path.insert(0, '.'); import share\n"
            "p = share._start([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "print(p.pid, flush=True); time.sleep(120)\n")
    env = {**os.environ, "LIANTAI_DATA": str(tmp_path)}
    server = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    child = None
    try:
        try:
            child = k.OpenProcess(0x00100000, False, int(server.stdout.readline()))   # SYNCHRONIZE
            assert child and k.WaitForSingleObject(child, 0) == 258   # WAIT_TIMEOUT：還在跑
        finally:
            server.kill()
            server.wait(10)
        assert k.WaitForSingleObject(child, 10_000) == 0   # 伺服器一結束就跟著結束
    finally:
        if child:
            k.CloseHandle(child)


# ---- 分離失敗診斷（移植自 9e53d67）：替換 audio_separator，看 t_separate 失敗時的訊息與丟出的錯誤

class _FakeSeparator:
    load_error: BaseException | None = None
    separate_error: BaseException | None = None

    def __init__(self, **kw):
        self.model_instance = None

    def load_model(self, model_filename):
        if self.load_error is not None:
            import logging
            logging.getLogger("audio_separator").error("Error: 載入失敗的原因")
            raise self.load_error

    def separate(self, inp):
        raise self.separate_error


def _run_separate(monkeypatch, tmp_path, **errors):
    import contextlib
    import types

    import gpu_worker as G

    mod = types.ModuleType("audio_separator.separator")
    sep_cls = type("Sep", (_FakeSeparator,), errors)
    mod.Separator = sep_cls
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", mod)
    (tmp_path / "uvr").mkdir()
    (tmp_path / "uvr" / "m.ckpt").write_bytes(b"x" * 10)
    P = types.SimpleNamespace(MODELS=tmp_path, SR=44100, MODEL_FILES={"m.ckpt": (99, "sha", "url")}, HQ_VOCAL_ANVUEW="hq.ckpt",
                              _sep_progress=lambda *a: contextlib.nullcontext(), _outputs=lambda o, d: o)
    return G.t_separate(P, lambda *a: None, "m.ckpt", "in.wav", str(tmp_path), 2, True, "分離", 0.0, 1.0)


def test_vocal_model_outside_the_library_list_gets_its_files_directly(monkeypatch, tmp_path):
    """anvuew 不在 audio-separator 的名單裡，查名單會失敗：直接給模型和設定檔；其他模型照舊查名單。"""
    import types

    import gpu_worker as G

    got = {}

    class Sep(_FakeSeparator):
        def download_model_files(self, name):
            return "名單"

        def load_model(self, model_filename):
            got[model_filename] = self.download_model_files(model_filename)

        def separate(self, inp):
            return []

    mod = types.ModuleType("audio_separator.separator")
    mod.Separator = Sep
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", mod)
    P = types.SimpleNamespace(MODELS=tmp_path, SR=44100, MODEL_FILES={}, HQ_VOCAL_ANVUEW="hq.ckpt", _HQ_VOCAL_ANVUEW_YAML="hq.yaml",
                              _sep_progress=lambda *a: contextlib.nullcontext(), _outputs=lambda o, d: o)
    for m in ("hq.ckpt", "ep317.ckpt"):
        G.t_separate(P, lambda *a: None, m, "in.wav", str(tmp_path), 2, True, "分離", 0.0, 1.0)
    assert got == {"hq.ckpt": ("hq.ckpt", "MDXC", "hq.ckpt", str(tmp_path / "uvr" / "hq.ckpt"), "hq.yaml"), "ep317.ckpt": "名單"}


def test_separate_failure_prints_diagnosis(monkeypatch, tmp_path, capsys):
    """分離途中的錯誤照原樣丟出，app.log 多一段診斷（顯示卡、套件版本、模型檔大小）。"""
    boom = RuntimeError("CUDA error: no kernel image is available")
    with pytest.raises(RuntimeError) as ei:
        _run_separate(monkeypatch, tmp_path, separate_error=boom)
    assert ei.value is boom
    out = capsys.readouterr().out
    assert "[gpu] 分離失敗診斷（m.ckpt）" in out
    assert "10 bytes（大小不符，應為 99）" in out


def test_separate_systemexit_keeps_real_cause(monkeypatch, tmp_path, capsys):
    """分離途中被 sys.exit：改丟 RuntimeError，訊息是 __context__ 裡真正的錯誤，不再只有 SystemExit: 1。"""
    exit_ = SystemExit(1)
    exit_.__context__ = ValueError("bad shape")
    with pytest.raises(RuntimeError, match="ValueError: bad shape") as ei:
        _run_separate(monkeypatch, tmp_path, separate_error=exit_)
    assert isinstance(ei.value.__cause__, ValueError)
    assert "分離失敗診斷" in capsys.readouterr().out


def test_load_model_systemexit_still_upstream_message(monkeypatch, tmp_path, capsys):
    """載入模型時的 sys.exit 照 2.3.5 改成「模型載入失敗」，也會印診斷。"""
    with pytest.raises(RuntimeError, match=r"模型載入失敗（m\.ckpt）：Error: 載入失敗的原因"):
        _run_separate(monkeypatch, tmp_path, load_error=SystemExit(1))
    assert "分離失敗診斷" in capsys.readouterr().out


def test_average_runs_both_models_and_writes_the_mean(monkeypatch, tmp_path):
    """兩模型平均：兩個依序各分一次，第二個寫檔前和第一個平均。audio-separator 寫檔時會就地壓音量
    （spec_utils.normalize），第一個的結果要在那之前複製。第一個模型要在載入第二個之前放掉、它寫出的檔案刪掉。"""
    import gc
    import types
    import weakref

    import numpy as np

    import gpu_worker as G

    written, loaded = {}, []

    class Model:   # 和 audio-separator 一樣：demix 是類別上的方法
        primary_stem_name, secondary_stem_name = "vocals", "instrument"

        def __init__(self, level):
            self.level = level

        def demix(self):
            return {"vocals": np.full(3, self.level), "instrument": np.full(3, -self.level)}

    class Sep(_FakeSeparator):
        def load_model(self, model_filename):
            assert all(ref() is None for ref in loaded), "上一個模型還沒放掉"
            self.model_instance = Model({"a.ckpt": 2.0, "b.ckpt": 4.0}[model_filename])
            loaded.append(weakref.ref(self.model_instance))
            self.name = model_filename

        def separate(self, inp):
            d = self.model_instance.demix()
            for v in d.values():
                v *= 0.5   # 就地壓音量
            written[self.name] = (d["vocals"].tolist(), d["instrument"].tolist())
            (tmp_path / f"{self.name}.wav").write_bytes(b"x")
            return [str(tmp_path / f"{self.name}.wav")]

    mod = types.ModuleType("audio_separator.separator")
    mod.Separator = Sep
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", mod)
    spans = []
    P = types.SimpleNamespace(MODELS=tmp_path, SR=44100, MODEL_FILES={}, HQ_VOCAL_ANVUEW="x",
                              HQV_PARTS={"average": ("a.ckpt", "b.ckpt")},
                              _sep_progress=lambda label, progress, start, span: spans.append((start, span)) or contextlib.nullcontext(),
                              _outputs=lambda o, d: o)
    gc.disable()   # 靠參照計數就要放得掉
    try:
        out = G.t_separate(P, lambda *a: None, "average", "in.wav", str(tmp_path), 2, True, "分離", 0.1, 1.0)
    finally:
        gc.enable()
    assert out == [str(tmp_path / "b.ckpt.wav")]
    assert [p.name for p in tmp_path.glob("*.wav")] == ["b.ckpt.wav"]
    assert written["b.ckpt"] == ([1.5] * 3, [-1.5] * 3)   # (2 + 4) / 2，再壓 0.5
    assert spans == [(0.1, 0.6), (pytest.approx(0.7), pytest.approx(0.4))]
