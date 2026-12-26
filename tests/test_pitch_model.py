"""fork：旋律分析可以選用 urktv（ONNX，CPU）＋連貫解碼，預設仍是 CREPE。模型和 onnxruntime 都用假的，不連網路、不跑真模型。"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest

import pipeline as P
from leihu import pitch as PT

ROOT = Path(__file__).resolve().parent.parent
GOOD = bytes(range(256)) * 4097   # 大於 1 MB：走大檔的核對
URKTV = {"pitch_model": "urktv"}


@pytest.fixture
def model(tmp_path, monkeypatch):
    """模型檔還沒下載；onnxruntime 當成裝了。"""
    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "_VERIFIED", {})
    monkeypatch.setattr(P, "_PITCH_BAD", {"on": False, "why": ""})
    monkeypatch.setitem(P.MODEL_FILES, P.PITCH_ONNX, (len(GOOD), hashlib.sha256(GOOD).hexdigest(), ["https://example.invalid/m"]))
    # 旋律分析模型不需要分離模型的設定檔：那邊下載不到時不能受影響
    monkeypatch.setattr(P, "ensure_model_data", lambda: pytest.fail("不該去抓分離模型的設定檔"))
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: object() if n == "onnxruntime" else real(n, *a))
    m = types.SimpleNamespace(path=tmp_path / "uvr" / P.PITCH_ONNX, calls=[], error=None, logged=[])

    def fetch_file(urls, dst, size=None, sha256=None, progress=None, conns=4):
        m.calls.append(dst.name)
        if m.error:
            raise m.error
        progress(1, size, 1.0)   # 真的下載器每半秒呼叫一次；它丟出例外就中止
        dst.write_bytes(GOOD)
    monkeypatch.setattr(P, "fetch_file", fetch_file)
    monkeypatch.setattr(P, "log_error", lambda what, e: m.logged.append(what))
    (tmp_path / "uvr").mkdir()
    return m


@pytest.fixture
def ort(model, monkeypatch):
    """假的 onnxruntime：每一格回報「這一格是第幾個取樣」，看得出分段有沒有接錯。"""
    model.path.write_bytes(GOOD)
    seen = types.SimpleNamespace(lengths=[], providers=None, threads=None)

    class Session:
        def __init__(self, path, opt, providers):
            seen.providers, seen.threads = providers, opt.intra_op_num_threads

        def run(self, _, feed):
            y = feed["audio"][0]
            seen.lengths.append(len(y))
            assert len(y) >= 1024
            return [y[np.minimum(np.arange(1 + len(y) // PT.HOP) * PT.HOP, len(y) - 1)][None]]   # 音訊本身就是「第幾個取樣」
    monkeypatch.setitem(sys.modules, "onnxruntime",
                        types.SimpleNamespace(InferenceSession=Session, SessionOptions=types.SimpleNamespace))
    monkeypatch.setattr(P, "decode_salience", lambda s: (s, s + 0.5))
    return seen


@pytest.fixture
def worker(monkeypatch):
    """假的處理程式：記下交過去的工作；fail 是用 urktv 時丟出的例外。"""
    w = types.SimpleNamespace(calls=[], fail=None)

    def call(name, y, cfg, strict, cpu=False):
        onnx = bool(cfg.get("_onnx"))
        w.calls.append(("urktv" if onnx else "crepe", strict, cpu))
        if onnx and w.fail:
            raise w.fail
        return np.full(1 + len(y) // PT.HOP, 60.0, np.float32)
    monkeypatch.setitem(sys.modules, "gpu_worker", types.SimpleNamespace(call=call, _GPU_GATE=threading.Lock()))
    monkeypatch.setattr(P, "live_status", lambda cfg=None: {"hold": False})
    monkeypatch.setattr(P, "module_status", lambda: {"crepe": True})
    return w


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


@pytest.mark.parametrize(("outside", "inside"), [(59, 61), (309, 307)])
def test_decode_salience_ignores_peak_just_outside_range(outside, inside):
    """範圍（65–1100 Hz）外一格的大峰值，不能把音高拉出去，也不能讓把握度變高。"""
    s = np.zeros((10, 360), np.float32)
    s[:, outside], s[:, inside] = 0.9, 0.02
    f0, conf = PT.decode_salience(s)
    assert ((f0 > 65) & (f0 < 1100)).all() and (conf < 0.05).all()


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


# ---------------------------------------------------------------- 下載、用不用 urktv


def fetch(cfg=URKTV, report=lambda *a: None):
    P._fetch_pitch_model(cfg, report)
    return P._pitch_onnx_ready(cfg)


def test_downloads_once(model):
    assert P._pitch_onnx_ready(URKTV) is False and model.calls == []   # 只是問一下不會下載
    assert fetch() is True
    assert fetch() is True
    assert model.calls == [P.PITCH_ONNX] and model.logged == []


def test_download_failure_is_not_retried_for_every_song(model):
    model.error = OSError("連線失敗")
    assert fetch() is False and fetch() is False
    assert model.calls == [P.PITCH_ONNX] and len(model.logged) == 1


@pytest.mark.parametrize("stop", [P.JobCancelled(), P.JobDeferred("paused")])
def test_stop_and_pause_work_while_downloading(model, stop):
    """按停止、全部暫停：下載中止、往上傳，不算下載失敗（下次還會再下載）。"""
    def report(*a):
        raise stop
    with pytest.raises(type(stop)):
        P._fetch_pitch_model(URKTV, report)
    assert not model.path.exists() and model.logged == []
    assert fetch() is True


def test_download_does_not_hold_the_pitch_lock(model, monkeypatch, tmp_path):
    """第一首在下載時，另一首不用等它。"""
    held = []
    P.write_meta(tmp_path, {"id": "x", "steps": {}})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    monkeypatch.setattr(P, "track_pitch", lambda y, cfg: np.full(11, 60.0, np.float32))
    P.step_pitch(tmp_path, URKTV, lambda step, p: held.append((step, P._PITCH_LOCK.locked())))
    assert [h for step, h in held if "下載旋律分析模型" in step] == [False]


@pytest.mark.parametrize("cfg", [{}, P.DEFAULT_CONFIG, {"pitch_model": "full"}, {"pitch_model": "tiny"}])
def test_crepe_unless_urktv_is_chosen(model, worker, cfg):
    """沒有選 urktv：不下載；下載過也不用。"""
    assert fetch(cfg) is False and model.calls == []
    model.path.write_bytes(GOOD)
    assert fetch(cfg) is False
    P.track_pitch(np.zeros(1600, np.float32), cfg)
    assert [c[0] for c in worker.calls] == ["crepe"]


def test_wrong_file_is_not_used(model):
    model.path.write_bytes(b"\0" * len(GOOD))   # 大小一樣、內容不同
    assert P._pitch_onnx_ready(URKTV) is False
    assert fetch() is True and model.path.read_bytes() == GOOD


def test_without_onnxruntime_nothing_is_downloaded(model, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None)
    assert fetch() is False and model.calls == []


# ---------------------------------------------------------------- 分析


@pytest.mark.parametrize("n", [0, 100, 1600, 30 * 16000 - 1, 30 * 16000, 30 * 16000 + 1, 61 * 16000 + 77, 90 * 16000])
def test_chunks_join_without_gap_or_shift(ort, monkeypatch, n):
    monkeypatch.setenv("OMP_NUM_THREADS", "3")
    f0, conf = P._pitch_onnx(np.arange(n, dtype=np.float32))
    assert len(f0) == len(conf) == 1 + n // PT.HOP   # 最後一格也要有
    at = np.arange(len(f0)) * PT.HOP
    real = at < n   # 剛好整除時，最後一格的中心在音訊結尾
    assert np.array_equal(f0[real], at[real]) and np.array_equal(conf[real], at[real] + 0.5)   # 段落交界也一樣
    assert max(ort.lengths) <= 32 * PT.PITCH_SR   # 一次最多 30 秒加前後各 1 秒
    assert ort.providers == ["CPUExecutionProvider"] and ort.threads == 3


@pytest.mark.parametrize(("env", "want"), [("12", 4), ("4", 4), ("1", 1), (None, 4)])
def test_uses_at_most_four_threads(ort, monkeypatch, env, want):
    """12 條和 4 條一樣快：不要把 CPU 佔滿（使用者可能正在直播或玩遊戲）。"""
    monkeypatch.setenv("OMP_NUM_THREADS", env) if env else monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    P._pitch_onnx(np.zeros(1600, np.float32))
    assert ort.threads == want


def test_song_and_take_go_to_cpu_worker(model, worker, monkeypatch):
    model.path.write_bytes(GOOD)
    monkeypatch.setattr(P, "module_status", lambda: {"crepe": False})   # 沒裝 torchcrepe 也能用
    P.track_pitch(np.zeros(1600, np.float32), URKTV)
    P.track_pitch(np.zeros(1600, np.float32), URKTV, strict=True)
    assert worker.calls == [("urktv", False, True), ("urktv", True, True)]


@pytest.mark.parametrize("error", [RuntimeError("CPU 處理程式意外結束"), P.UserError("CPU 處理程式無法啟動")])
def test_model_failure_uses_crepe_for_the_rest_of_the_run(model, worker, error):
    """模型在這台電腦跑不起來：改用原本的 CREPE 流程（有顯示卡就用顯示卡），之後的歌不再每首都試一次。"""
    model.path.write_bytes(GOOD)
    worker.fail = error
    for _ in range(2):
        assert np.isfinite(P.track_pitch(np.zeros(1600, np.float32), URKTV)).all()
    assert worker.calls == [("urktv", False, True), ("crepe", False, False), ("crepe", False, False)]
    assert len(model.logged) == 1 and "CREPE" in model.logged[0]


@pytest.mark.parametrize("stop", [P.JobCancelled(), P.JobDeferred()])
def test_stop_while_analysing_is_not_a_failure(model, worker, stop):
    model.path.write_bytes(GOOD)
    worker.fail = stop
    with pytest.raises(type(stop)):
        P.track_pitch(np.zeros(1600, np.float32), URKTV)
    assert len(worker.calls) == 1 and P._pitch_onnx_ready(URKTV)


def sung(midi: float, seconds: float = 2.0) -> np.ndarray:
    t = np.arange(int(seconds * PT.PITCH_SR)) / PT.PITCH_SR
    y = 0.3 * np.sin(2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t)
    return np.pad(y, PT.PITCH_SR).astype(np.float32)   # 前後各 1 秒安靜：錄音模式要靠它估底噪


@pytest.mark.parametrize("strict", [False, True])
def test_pyin_still_works_without_either_model(monkeypatch, strict):
    monkeypatch.setattr(P, "module_status", lambda: {"crepe": False})
    midi = P._track_pitch_local(sung(60), {}, strict=strict)
    assert abs(np.nanmedian(midi) - 60) < 0.3


@pytest.mark.parametrize(("conf", "song", "take"), [(0.15, True, False), (0.3, True, True), (0.05, False, False)])
def test_confidence_threshold_is_stricter_for_recordings(monkeypatch, conf, song, take):
    y = sung(60)
    n = 1 + len(y) // PT.HOP
    monkeypatch.setattr(P, "_pitch_onnx", lambda y: (np.full(n, 261.63), np.full(n, conf)))
    for strict, want in ((False, song), (True, take)):
        midi = P._track_pitch_local(y, {"_onnx": True}, strict=strict)
        assert bool(np.isfinite(midi).any()) is want
        assert not want or abs(np.nanmedian(midi) - 60) < 0.01


# ---------------------------------------------------------------- 版本


@pytest.mark.parametrize(("cfg", "case", "algo"), [
    (URKTV, "ok", P.PITCH_ALGO_ONNX),
    ({}, "ok", P.PITCH_ALGO),
    (URKTV, "offline", P.PITCH_ALGO),
    (URKTV, "broken", P.PITCH_ALGO),   # 模型檔在、但跑不起來，實際用的是 CREPE
])
def test_song_analysed_without_the_model_can_be_updated_later(model, worker, tmp_path, monkeypatch, cfg, case, algo):
    """選了 urktv、實際用 CREPE 分析的歌要記成舊版，歌曲庫才會繼續提示可以更新。"""
    if case == "offline":
        model.error = OSError("連線失敗")
    if case == "broken":
        worker.fail = RuntimeError("不支援的指令")
    P.write_meta(tmp_path, {"id": "x", "steps": {}, "notes": ["別的提醒", P.PITCH_NOTE + "（上次的）"]})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    P.step_pitch(tmp_path, cfg, lambda *a: None)
    assert P.read_meta(tmp_path)["pitch_algo"] == algo
    why = {"offline": "（下載失敗）", "broken": "（在這台電腦跑不起來）"}.get(case)   # 要說明，不然「更新旋律分析」按幾次都還在
    first, *notes = P.read_meta(tmp_path)["notes"]
    assert first == "別的提醒" and [P.PITCH_NOTE + why in n for n in notes] == ([True] if why else [])
    assert worker.calls[-1][0] == ("urktv" if case == "ok" and cfg else "crepe")


def test_song_says_why_urktv_was_not_used_without_onnxruntime(model, worker, tmp_path, monkeypatch):
    """沒有 onnxruntime：不提示更新（再按也一樣），但歌曲上要寫出原因，不能悄悄換成別的方法。"""
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None)
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    P.write_meta(tmp_path, {"id": "x", "steps": {}})
    P.step_pitch(tmp_path, URKTV, lambda *a: None)
    meta = P.read_meta(tmp_path)
    assert meta["pitch_algo"] == P.pitch_algo(URKTV) and [P.PITCH_NOTE + "（沒有安裝 onnxruntime）" in n for n in meta["notes"]] == [True]


def test_version_follows_what_was_used_even_if_the_setting_is_saved_meanwhile(model, worker, tmp_path, monkeypatch):
    """urktv 跑不起來、改用 CREPE 分析的途中又存了一次設定（失敗記號清掉）：這首仍是 CREPE 分析的。"""
    model.path.write_bytes(GOOD)
    worker.fail = RuntimeError("不支援的指令")
    G = sys.modules["gpu_worker"]
    call = G.call

    def saved_meanwhile(*a, **k):
        r = call(*a, **k)   # urktv 那次在這裡就失敗
        P._PITCH_BAD["on"] = False
        return r
    monkeypatch.setattr(G, "call", saved_meanwhile)
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    P.write_meta(tmp_path, {"id": "x", "steps": {}})
    P.step_pitch(tmp_path, URKTV, lambda *a: None)
    meta = P.read_meta(tmp_path)
    assert P._pitch_onnx_ready(URKTV) and meta["pitch_algo"] == P.PITCH_ALGO and P.PITCH_NOTE in meta["notes"][0]


@pytest.mark.parametrize(("cfg", "algo"), [({}, 2), (P.DEFAULT_CONFIG, 2), ({"pitch_model": "tiny"}, 2), (URKTV, P.PITCH_ALGO_ONNX)])
def test_old_songs_are_marked_only_after_choosing_urktv(model, cfg, algo):
    """歌曲庫拿這個版本決定要不要標「更新旋律分析」：預設的模型沒換，2.4.4.1 分析的歌（2）不能全部被標。"""
    assert P.pitch_algo(cfg) == algo


@pytest.mark.parametrize(("before", "after", "again"), [("auto", "urktv", True), ("urktv", "urktv", False)])
def test_choosing_urktv_again_retries_a_failed_model(model, app_module, before, after, again):
    P.save_config({**P.DEFAULT_CONFIG, "pitch_model": before})
    P._PITCH_BAD["on"] = True
    assert app_module.app.test_client().post("/api/config", json={"pitch_model": after}).status_code == 200
    assert P._PITCH_BAD["on"] is not again


def test_urktv_version_leaves_room_for_upstream():
    """上游之後的旋律版本是 3、4…：不能和 urktv 的撞在一起。"""
    assert P.PITCH_ALGO < 50 <= P.PITCH_ALGO_ONNX
    src = (ROOT / "frontend" / "src" / "lib" / "state.ts").read_text("utf-8")   # 前端靠這個數字認出 urktv 分析的歌
    assert re.findall(r"algo >= (\d+) && app\.pitchAlgo < (\d+)", src) == [(str(P.PITCH_ALGO_ONNX),) * 2]


def test_take_scoring_downloads_and_uses_the_chosen_model(model, monkeypatch, tmp_path):
    """錄音評分和歌曲用同一個設定。"""
    class Stop(Exception):
        pass

    def track(y, cfg, strict):
        assert strict and P._pitch_onnx_ready(cfg)
        raise Stop
    (tmp_path / "takes").mkdir()
    (tmp_path / "takes" / "t.json").write_text("{}", "utf-8")
    monkeypatch.setattr(P, "load_config", lambda: URKTV)
    monkeypatch.setattr(P, "read_audio", lambda *a, **k: np.zeros(1600, np.float32))
    monkeypatch.setattr(P, "track_pitch", track)
    with pytest.raises(Stop):
        P.score_take(tmp_path, "t", lambda *a: None)
    assert model.calls == [P.PITCH_ONNX]


def test_frontend_rescores_takes_older_than_the_current_version():
    """前端用寫死的數字判斷要不要自動重新評分：後端改版時要一起改。"""
    src = (ROOT / "frontend" / "src" / "practice" / "mic.ts").read_text("utf-8")
    assert re.findall(r"\(t\.algo \|\| 1\) < (\d+)", src) == [str(P.TAKE_ALGO)]
