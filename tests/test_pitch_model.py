"""fork：旋律分析改用 urktv（ONNX，CPU）＋連貫解碼。模型和 onnxruntime 都用假的，不連網路、不跑真模型。"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest

import pipeline as P
from leihu import pitch as PT

ROOT = Path(__file__).resolve().parent.parent
GOOD = bytes(range(256)) * 4097   # 大於 1 MB：走大檔的核對


@pytest.fixture
def model(tmp_path, monkeypatch):
    """模型檔還沒下載；onnxruntime 當成裝了。"""
    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "_VERIFIED", {})
    monkeypatch.setattr(P, "_PITCH_DL", {"failed": False})
    monkeypatch.setitem(P.MODEL_FILES, P.PITCH_ONNX, (len(GOOD), hashlib.sha256(GOOD).hexdigest(), ["https://example.invalid/m"]))
    monkeypatch.setattr(P, "ensure_model_data", lambda: None)
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: object() if n == "onnxruntime" else real(n, *a))
    calls = []
    monkeypatch.setattr(P, "fetch_file", lambda urls, dst, *a, **k: (calls.append(dst.name), dst.write_bytes(GOOD)))
    (tmp_path / "uvr").mkdir()
    return types.SimpleNamespace(path=tmp_path / "uvr" / P.PITCH_ONNX, calls=calls)


@pytest.fixture
def ort(model, monkeypatch):
    """假的 onnxruntime：每一格回報「這一格的音高」，看得出分段有沒有接錯。"""
    model.path.write_bytes(GOOD)
    seen = types.SimpleNamespace(lengths=[], providers=None, threads=None)

    class Session:
        def __init__(self, path, opt, providers):
            seen.providers, seen.threads = providers, opt.intra_op_num_threads

        def run(self, _, feed):
            y = feed["audio"][0]
            seen.lengths.append(len(y))
            assert len(y) >= 1024
            out = np.zeros((1, 1 + len(y) // PT.HOP, 360), np.float32)
            n = np.arange(out.shape[1]) * PT.HOP
            out[0, :, 0] = np.append(y, 0)[np.minimum(n, len(y))]   # 音訊本身就是「第幾個取樣」
            return [out]
    monkeypatch.setitem(sys.modules, "onnxruntime",
                        types.SimpleNamespace(InferenceSession=Session, SessionOptions=types.SimpleNamespace))
    return seen


# ---------------------------------------------------------------- decode_salience、grow_voiced（fork：urktv 的輸出）


def salience(*notes, width=1.0) -> np.ndarray:
    """salience((60, 5), ...)：每段 n 格、峰值在這個 MIDI 音高、最高 0.9 的把握度。"""
    midi = np.concatenate([np.full(n, m, float) for m, n in notes])
    cents = 1200 * np.log2(440 * 2 ** ((midi - 69) / 12) / 10)
    step = PT.SAL_CENTS[1] - PT.SAL_CENTS[0]
    return (0.9 * np.exp(-0.5 * ((PT.SAL_CENTS - cents[:, None]) / (step * width)) ** 2)).astype(np.float32)


def test_decode_salience_reads_pitch_between_bins():
    for midi in (40.0, 57.3, 69.0, 80.6):   # 一格約 20 音分，加權平均後誤差要遠小於一格
        f0, conf = PT.decode_salience(salience((midi, 20)))
        assert np.allclose(69 + 12 * np.log2(f0 / 440), midi, atol=0.02)
        assert (conf > 0.8).all()


def test_decode_salience_ignores_single_octave_spike_but_follows_real_leap():
    s = salience((60, 30), (72, 1), (60, 30))
    s[30] += salience((60, 1))[0] * 0.6   # 這一格把握度最高的是高八度，本來的音也還在
    assert PT.SAL_CENTS[s[30].argmax()] > PT.SAL_CENTS[s[29].argmax()] + 1100
    f0, _ = PT.decode_salience(s)
    assert np.allclose(f0, f0[0], rtol=0.01)
    f0, _ = PT.decode_salience(salience((60, 30), (72, 30)))   # 真的唱高八度：要跟上去
    assert np.allclose(69 + 12 * np.log2(f0[[5, 55]] / 440), [60, 72], atol=0.05)


def test_decode_salience_out_of_range_and_tiny_input():
    _, conf = PT.decode_salience(salience((25, 10)))   # 34.6 Hz：在 65 Hz 以下，當成沒有聲音
    assert (conf < 0.01).all()
    for n in (1, 2):
        f0, conf = PT.decode_salience(np.zeros((n, 360), np.float32))   # 完全沒聲音、只有一格：不能出錯
        assert len(f0) == len(conf) == n and np.isfinite(f0).all() and (conf == 0).all()


def test_grow_voiced_extends_only_next_to_sure_frames():
    c = np.zeros(200, np.float32)
    c[100:110] = 0.5
    c[60:150] = np.maximum(c[60:150], 0.07)   # 中等把握：前後都只延伸 25 格
    c[180:190] = 0.07   # 旁邊沒有確定的段落：不算
    assert np.flatnonzero(PT.grow_voiced(c, 0.1, 0.05)).tolist() == list(range(75, 135))


def test_grow_voiced_does_not_wrap_around():
    c = np.full(50, 0.07, np.float32)
    c[0] = 0.5
    c[30:] = 0.0
    c[-1] = 0.07   # 最後一格不能因為第一格有聲音就算進來
    assert np.flatnonzero(PT.grow_voiced(c, 0.1, 0.05)).tolist() == list(range(26))


# ---------------------------------------------------------------- 用不用 urktv


def test_downloads_once_only_when_asked(model):
    assert P._pitch_onnx_ready({}) is False and model.calls == []   # 錄音評分：不等下載
    assert P._pitch_onnx_ready({}, fetch=True) is True
    assert P._pitch_onnx_ready({"pitch_model": "auto"}, fetch=True) is True
    assert model.calls == [P.PITCH_ONNX]


def test_download_failure_is_not_retried_for_every_song(model, monkeypatch):
    def fail(*a, **k):
        model.calls.append("x")
        raise OSError("連線失敗")
    monkeypatch.setattr(P, "fetch_file", fail)
    assert P._pitch_onnx_ready({}, fetch=True) is False
    assert P._pitch_onnx_ready({}, fetch=True) is False
    assert model.calls == ["x"]


@pytest.mark.parametrize("choice", ["full", "tiny"])
def test_setting_can_still_choose_crepe(model, choice):
    model.path.write_bytes(GOOD)
    assert P._pitch_onnx_ready({"pitch_model": choice}, fetch=True) is False


def test_wrong_file_is_not_used(model):
    model.path.write_bytes(b"\0" * len(GOOD))   # 大小一樣、內容不同
    assert P._pitch_onnx_ready({}) is False


def test_without_onnxruntime_nothing_is_downloaded(model, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None)
    assert P._pitch_onnx_ready({}, fetch=True) is False and model.calls == []


# ---------------------------------------------------------------- 分析


@pytest.mark.parametrize("n", [0, 100, 1600, 30 * 16000, 30 * 16000 + 1, 61 * 16000 + 77, 90 * 16000])
def test_chunks_join_without_gap_or_shift(ort, monkeypatch, n):
    monkeypatch.setenv("OMP_NUM_THREADS", "3")
    out = P._pitch_onnx(np.arange(n, dtype=np.float32))
    assert out.shape == (1 + n // PT.HOP, 360)
    whole = np.arange(n // PT.HOP) * PT.HOP
    assert np.array_equal(out[: len(whole), 0], whole)   # 第 i 格就是第 i×160 個取樣，段落交界也一樣
    assert max(ort.lengths, default=0) <= 32 * PT.PITCH_SR   # 一次最多 30 秒加前後各 1 秒
    assert ort.providers == ["CPUExecutionProvider"] and ort.threads == 3


@pytest.mark.parametrize(("env", "want"), [("12", 4), ("4", 4), ("1", 1), (None, 4)])
def test_uses_at_most_four_threads(ort, monkeypatch, env, want):
    """12 條和 4 條一樣快：不要把 CPU 佔滿（使用者可能正在直播或玩遊戲）。"""
    monkeypatch.setenv("OMP_NUM_THREADS", env) if env else monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    P._pitch_onnx(np.zeros(1600, np.float32))
    assert ort.threads == want


def test_song_goes_to_cpu_worker(model, monkeypatch):
    model.path.write_bytes(GOOD)
    got = []
    monkeypatch.setitem(sys.modules, "gpu_worker", types.SimpleNamespace(
        call=lambda name, y, cfg, strict, cpu=False: got.append((name, strict, cpu))))
    monkeypatch.setattr(P, "module_status", lambda: {"crepe": False})   # 沒裝 torchcrepe 也能用
    P.track_pitch(np.zeros(1600, np.float32), {})
    P.track_pitch(np.zeros(1600, np.float32), {}, strict=True)
    assert got == [("pitch", False, True), ("pitch", True, True)]


def sung(midi: float, seconds: float = 2.0) -> np.ndarray:
    t = np.arange(int(seconds * PT.PITCH_SR)) / PT.PITCH_SR
    y = 0.3 * np.sin(2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t)
    return np.pad(y, PT.PITCH_SR).astype(np.float32)   # 前後各 1 秒安靜：錄音模式要靠它估底噪


@pytest.mark.parametrize("strict", [False, True])
def test_model_failure_falls_back(model, monkeypatch, strict):
    """模型在這台電腦跑不起來：照舊用 CREPE；CREPE 也沒有就用 pYIN。都要分析得出來。"""
    model.path.write_bytes(GOOD)
    logged = []
    monkeypatch.setattr(P, "log_error", lambda what, e: logged.append(what))
    monkeypatch.setattr(P, "module_status", lambda: {"crepe": False})
    monkeypatch.setattr(P, "_pitch_onnx", lambda y: (_ for _ in ()).throw(RuntimeError("不支援的指令")))
    midi = P._track_pitch_local(sung(60), {}, strict=strict)
    assert len(logged) == 1 and "CREPE" in logged[0]
    assert abs(np.nanmedian(midi) - 60) < 0.3


@pytest.mark.parametrize(("conf", "song", "take"), [(0.15, True, False), (0.3, True, True), (0.05, False, False)])
def test_confidence_threshold_is_stricter_for_recordings(model, monkeypatch, conf, song, take):
    model.path.write_bytes(GOOD)
    y = sung(60)
    n = 1 + len(y) // PT.HOP
    monkeypatch.setattr(P, "_pitch_onnx", lambda y: None)
    monkeypatch.setattr(P, "decode_salience", lambda s: (np.full(n, 261.63), np.full(n, conf)))
    for strict, want in ((False, song), (True, take)):
        midi = P._track_pitch_local(y, {}, strict=strict)
        assert bool(np.isfinite(midi).any()) is want
        assert not want or abs(np.nanmedian(midi) - 60) < 0.01


# ---------------------------------------------------------------- 版本


@pytest.mark.parametrize(("cfg", "ready", "algo"), [({}, True, P.PITCH_ALGO), ({}, False, 2), ({"pitch_model": "full"}, False, P.PITCH_ALGO)])
def test_song_analysed_without_the_model_can_be_updated_later(tmp_path, monkeypatch, cfg, ready, algo):
    """下載失敗、先用 CREPE 分析的歌要記成舊版，歌曲庫才會繼續提示可以更新。"""
    P.write_meta(tmp_path, {"id": "x", "steps": {}})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    monkeypatch.setattr(P, "track_pitch", lambda y, cfg: np.full(11, 60.0, np.float32))
    monkeypatch.setattr(P, "_pitch_onnx_ready", lambda cfg, fetch=False: ready)
    P.step_pitch(tmp_path, cfg, lambda *a: None)
    assert P.read_meta(tmp_path)["pitch_algo"] == algo


def test_frontend_asks_for_the_current_version():
    """前端用寫死的數字判斷要不要提示更新：後端改版時要一起改。"""
    src = ROOT / "frontend" / "src"
    for f in ("components/SongRow.vue", "views/PracticeView.vue"):
        assert re.findall(r"pitch_algo >= (\d+)", (src / f).read_text("utf-8")) == [str(P.PITCH_ALGO)], f
    assert re.findall(r"\(t\.algo \|\| 1\) < (\d+)", (src / "practice/mic.ts").read_text("utf-8")) == [str(P.TAKE_ALGO)]


def test_installer_uses_the_same_file_name():
    assert f'PITCH_MODEL = "{P.PITCH_ONNX}"' in (ROOT / "installer.py").read_text("utf-8")
