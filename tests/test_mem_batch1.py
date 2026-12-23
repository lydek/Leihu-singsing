"""降記憶體第 1 批：只改記憶體用法，輸出要和改之前逐位元相同。

- write_wav 分塊截斷寫入：和原本整首 np.clip 再 sf.write 寫出的檔案逐位元組相同；
- 主唱補回（fix_lead_gaps、undo_misplaced_lead）原地運算：和原本的 lead + back * g、back * (1 - g) 逐位元相同；
- step_variant 哪一軌先做完就先接回、寫檔：和全部做完再一起接回寫出的檔案逐位元組相同；
  第一軌不等另外兩軌就寫檔；中途停止或某段出錯時版本不算完成，下次只補沒寫到的軌。
"""

from __future__ import annotations

import json
import random
import shutil
import threading
import time

import numpy as np
import pytest
import soundfile as sf


def _old_write_wav(path, y, sr):
    """改之前的 write_wav。"""
    data = y.T if y.ndim == 2 else y
    sf.write(str(path), np.clip(data, -1.0, 1.0), sr, subtype="PCM_16")


# ---------------------------------------------------------------- write_wav


@pytest.mark.parametrize("ext", [".flac", ".wav"])
@pytest.mark.parametrize("mono", [False, True])
@pytest.mark.parametrize("n", [0, 1000, 3 * 4410 + 7])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_write_wav_same_bytes_as_before(app_module, tmp_path, monkeypatch, ext, mono, n, dtype):
    import pipeline as P

    monkeypatch.setattr(P, "WAV_CHUNK", 1000)   # 分成好幾塊，最後一塊不滿
    y = (0.8 * np.random.default_rng(1).standard_normal((2, n))).astype(dtype)   # 有超過 ±1、要截斷的取樣
    if mono:
        y = y[0]
    a, b = tmp_path / f"old{ext}", tmp_path / f"new{ext}"
    _old_write_wav(a, y, P.SR)
    rows = []
    write = sf.SoundFile.write
    monkeypatch.setattr(sf.SoundFile, "write", lambda self, data: rows.append(len(data)) or write(self, data))
    P.write_wav(b, y, P.SR)
    assert a.read_bytes() == b.read_bytes()
    assert sum(rows) == n and max(rows, default=0) <= 1000   # 分塊寫入：改回整首 np.clip 一次寫就抓得到


# ---------------------------------------------------------------- 主唱補回

N = 8 * 44100   # undo_misplaced_lead 至少要 5 秒


@pytest.fixture
def lead_back(app_module, tmp_path):
    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    rng = np.random.default_rng(0)
    lead = (0.3 * rng.standard_normal((2, N))).astype(np.float32)
    back = (0.2 * rng.standard_normal((2, N))).astype(np.float32)
    back[:, 2 * 44100:5 * 44100] = 0.0   # undo_misplaced_lead：合音完全無聲、又不在歌詞裡的 3 秒
    P.save_stem(d, "lead", lead)
    P.save_stem(d, "back", back)
    return d


def _capture(monkeypatch, P):
    got = {}
    monkeypatch.setattr(P, "invalidate_variants", lambda d: None)
    monkeypatch.setattr(P, "update_meta", lambda d, **kw: None)
    monkeypatch.setattr(P, "_split_note", lambda d, stats: None)
    monkeypatch.setattr(P, "_replace_stems", lambda d, stems: got.update({k: v.copy() for k, v in stems.items()}))
    return got


def _same_bits(a, b):
    return a.dtype == b.dtype and a.shape == b.shape and np.array_equal(a.view(np.uint32), b.view(np.uint32))


def test_fix_lead_gaps_in_place_matches_old_formula(lead_back, monkeypatch):
    import pipeline as P

    g = np.linspace(0, 1, N, dtype=np.float32) ** 0.7   # 各種中間值，捨入才會有差別
    monkeypatch.setattr(P, "_lead_gap_gain", lambda lead, back, sr, spans: (g, 3.0, {"moved_lines": 1, "weak": 0}))
    got = _capture(monkeypatch, P)
    lead = P.read_audio(P.stem_path(lead_back, "lead"), fallback=False)
    back = P.read_audio(P.stem_path(lead_back, "back"), fallback=False)
    assert P.fix_lead_gaps(lead_back) == 3.0
    assert _same_bits(got["lead"], lead + back * g)
    assert _same_bits(got["back"], back * (1 - g))
    assert not _same_bits(back * (1 - g), back - back * g)   # 用 back -= back * g 就不會逐位元相同


def test_undo_misplaced_lead_in_place_matches_old_formula(lead_back, monkeypatch):
    import pipeline as P

    seen = []
    interp = np.interp
    monkeypatch.setattr(np, "interp", lambda *a, **k: seen.append(interp(*a, **k)) or seen[-1])   # 記下函式裡算出的 g
    got = _capture(monkeypatch, P)
    lead = P.read_audio(P.stem_path(lead_back, "lead"), fallback=False)
    back = P.read_audio(P.stem_path(lead_back, "back"), fallback=False)
    assert P.undo_misplaced_lead(lead_back) >= 1.0
    g = seen[-1].astype(np.float32)
    assert _same_bits(got["back"], back + lead * g)
    assert _same_bits(got["lead"], lead * (1 - g))


# ---------------------------------------------------------------- step_variant

SID = "membatch1"


@pytest.fixture
def song(app_module, monkeypatch):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True, "separate": True}}), "utf-8")
    rng = np.random.default_rng(2)
    for name in ("lead", "back", "inst", "mix"):
        P.save_stem(d, name, (0.3 * rng.standard_normal((2, 20 * P.SR + 123))).astype(np.float32))   # 每軌 4 段
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _fake_piece(y, sr, key, speed, a, b):
    """代替移調：結果只跟輸入有關；隨機等一下，讓各段完成的順序打亂。"""
    time.sleep(random.random() * 0.02)  # noqa: S311  只用來打亂完成順序，和加密無關
    sa, sb = max(0, a - sr), min(y.shape[1], b + sr)
    return y[:, sa:sb] * np.float32(0.9) + np.float32(key * 1e-3), sa


def test_step_variant_same_files_as_join_all_at_end(song, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "shift_piece", _fake_piece)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    vd = P.variant_dir(song, 2, 1.0)
    assert P.variant_ready(song, 2, 1.0)
    for stem in P.STEMS:   # 改之前：全部段落做完，再依序接回、寫檔
        y, sr = sf.read(str(P.stem_path(song, stem)), dtype="float32", always_2d=True)
        y = np.ascontiguousarray(y.T)
        parts = P.shift_parts(y.shape[1], sr)
        want = tmp_path / f"{stem}{P.STEM_EXT}"
        P.write_wav(want, P.join_pieces([_fake_piece(y, sr, 2, 1.0, a, b) for a, b in parts], parts, y.shape[1], sr, 1.0), sr,
                    P.STEM_REDUCED)
        assert P.stem_path(vd, stem).read_bytes() == want.read_bytes(), stem


def test_step_variant_stopped_midway_is_not_ready(song, monkeypatch):
    """先做完的軌已經寫檔；最後一段回報進度時按停止，版本不能算完成，下次補做沒寫到的軌。"""
    import pipeline as P

    monkeypatch.setattr(P, "shift_piece", _fake_piece)

    def report(step, p):
        if p >= 0.95:
            raise RuntimeError("stopped")

    with pytest.raises(RuntimeError):
        P.step_variant(song, 2, 1.0, report)
    vd = P.variant_dir(song, 2, 1.0)
    assert not P.variant_ready(song, 2, 1.0)
    missing = [s for s in P.STEMS if not P.stem_path(vd, s).exists()]
    assert len(missing) == 1
    done = []
    monkeypatch.setattr(P, "shift_piece", lambda *a: done.append(1) or _fake_piece(*a))
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert len(done) == len(P.shift_parts(20 * P.SR + 123, P.SR))   # 只補沒寫到的那一軌
    assert P.variant_ready(song, 2, 1.0)


def test_step_variant_stale_stopped_midway_redoes_all(song, monkeypatch):
    """已經失效（.stale）的版本重做到一半停止：先寫好的軌也不能讓版本變成有效，下次三軌整份重做。"""
    import pipeline as P

    monkeypatch.setattr(P, "shift_piece", _fake_piece)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    vd = P.variant_dir(song, 2, 1.0)
    (vd / P.VARIANT_STALE).write_text("1", "utf-8")   # 原調分軌換過

    def report(step, p):
        if p >= 0.95:
            raise RuntimeError("stopped")

    with pytest.raises(RuntimeError):
        P.step_variant(song, 2, 1.0, report)
    assert (vd / P.VARIANT_STALE).exists()
    assert not P.variant_ready(song, 2, 1.0)
    done = []
    monkeypatch.setattr(P, "shift_piece", lambda *a: done.append(1) or _fake_piece(*a))
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert len(done) == len(P.STEMS) * len(P.shift_parts(20 * P.SR + 123, P.SR))
    assert P.variant_ready(song, 2, 1.0)


def _first_stem_gate(song, P, monkeypatch, fail=None):
    """用內容認出每段是哪一軌；第一軌寫檔之前，其他軌的段落都先等著（最多 5 秒）。
    fail：這一軌的段落等完之後丟出例外（模擬處理途中出錯）。回傳每次等待是否等到第一軌寫檔。"""
    first = P.STEMS[0]
    who = {}
    for s in P.STEMS:
        y, _ = sf.read(str(P.stem_path(song, s)), dtype="float32", always_2d=True)
        who[np.ascontiguousarray(y.T)[:, :16].tobytes()] = s
    saved = threading.Event()
    waited = []
    save = P.save_stem

    def save_stem(base, name, y, sr=P.SR):
        p = save(base, name, y, sr)
        if name == first:
            saved.set()
        return p

    def piece(y, sr, key, speed, a, b):
        stem = who[y[:, :16].tobytes()]
        if stem != first:
            waited.append(saved.wait(5))
            if stem == fail:
                raise RuntimeError("worker failed")
        return _fake_piece(y, sr, key, speed, a, b)

    monkeypatch.setattr(P, "save_stem", save_stem)
    monkeypatch.setattr(P, "shift_piece", piece)
    return waited


def test_step_variant_saves_first_stem_before_others_finish(song, monkeypatch):
    """第一軌的段落做完就寫檔、放掉，不等另外兩軌（改回全部做完才寫檔，其他軌就等不到）。"""
    import pipeline as P

    waited = _first_stem_gate(song, P, monkeypatch)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert waited and all(waited)
    assert P.variant_ready(song, 2, 1.0)


def _pool_threads():
    return {t for t in threading.enumerate() if t.name.startswith("ThreadPoolExecutor")}


def test_step_variant_worker_error_after_first_stem_saved(song, monkeypatch):
    """第一軌已經寫檔後，別軌的某一段出錯：例外傳出去、處理段落的執行緒都結束、版本不算完成；下次只補沒寫到的軌。"""
    import pipeline as P

    fail = P.STEMS[-1]
    _first_stem_gate(song, P, monkeypatch, fail=fail)
    before = _pool_threads()
    with pytest.raises(RuntimeError, match="worker failed"):
        P.step_variant(song, 2, 1.0, lambda *a: None)
    assert not _pool_threads() - before
    vd = P.variant_dir(song, 2, 1.0)
    assert P.stem_path(vd, P.STEMS[0]).exists()
    assert not P.stem_path(vd, fail).exists()
    assert not P.variant_ready(song, 2, 1.0)
    missing = [s for s in P.STEMS if not P.stem_path(vd, s).exists()]
    done = []
    monkeypatch.setattr(P, "shift_piece", lambda *a: done.append(1) or _fake_piece(*a))
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert len(done) == len(missing) * len(P.shift_parts(20 * P.SR + 123, P.SR))
    assert P.variant_ready(song, 2, 1.0)
