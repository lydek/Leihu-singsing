"""上游 2.4.3 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.3 同步」）。"""

from __future__ import annotations

import json
import shutil

import pytest
from test_upstream_242 import claude_reply, heard

SID = "upstr24301"
CHECK = {"lines": [{"line": 0, "reasons": ["長音"], "low": [0]}, {"line": 1, "reasons": [], "low": [1]}],
         "texts": ["第一句", "第二句"]}


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    heard(d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


def test_recognition_never_overwrites_manual_lyrics(song, monkeypatch):
    """上游 dd69c18：排入前就手動調好的歌詞，重新辨識也不覆蓋（fork 原本只保護辨識期間存的）。"""
    import numpy as np

    import gpu_worker as G
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]手動調好的", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    monkeypatch.setattr(G, "call", lambda *a, **k: {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [],
                                                    "lang": "zh", "lang_note": "", "language": "zh"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]手動調好的"
    assert P.read_meta(song)["lyrics_source"] == "manual"
    assert (song / P.CHECK_FILE).exists()   # 歌詞沒換：清單照留
    for ok in (True, False):   # 清空後重新辨識：歌詞換成辨識結果（或留白），上一份的「需檢查」清單不算數
        (song / "lyrics.lrc").write_text("", "utf-8")
        P.save_check(song, CHECK["lines"], CHECK["texts"])
        P.update_meta(song, lyrics_source=None, align_check=2)
        monkeypatch.setattr(P, "lyric_quality", lambda *a, ok=ok: {"ok": ok, "reasons": ["x"]})
        P.step_lyrics(song, {}, lambda *a: None)
        assert bool((song / "lyrics.lrc").read_text("utf-8")) is ok
        assert not (song / P.CHECK_FILE).exists() and "align_check" not in P.read_meta(song)


def test_back_ranges_move_lead_into_backing(song):
    import numpy as np

    import pipeline as P

    y = np.full((2, P.SR * 3), 0.25, np.float32)
    P.write_wav(song / f"lead{P.STEM_EXT}", y, P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.zeros_like(y), P.SR)
    (song / "v2_k+1_s100").mkdir()
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    assert P.apply_back_ranges(song) is True
    lead, back = (P.read_audio(P.stem_path(song, n), fallback=False) for n in ("lead", "back"))
    mid, out = P.SR * 3 // 2, P.SR // 2
    assert abs(lead[0, mid]) < 1e-3 and abs(back[0, mid] - 0.25) < 1e-3
    assert abs(lead[0, out] - 0.25) < 1e-3 and abs(back[0, out]) < 1e-3
    assert P.read_meta(song)["pitch_stale"] is True and not (song / "v2_k+1_s100").exists()


@pytest.mark.parametrize("ranges", ["x", [[1]], [1, 2], [["a", 2]], [[1, "nan"]], [[False, True]], [[0, 1e10]]])
def test_back_ranges_rejects_bad_input(song, client, ranges):
    import pipeline as P

    assert client.post(f"/api/songs/{SID}/back-ranges", json={"ranges": ranges}).status_code == 400
    assert "back_ranges" not in P.read_meta(song)


def _mms(lines):
    return [{"t": 1.0 + 4 * i, "text": t, "chars": [(0, 1.0 + 4 * i)]} for i, t in enumerate(lines)]


def test_local_align_job_falls_back_and_clears_the_old_check_list(song, monkeypatch):
    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])

    def broken(*a, **k):
        raise RuntimeError("模型下載失敗")

    monkeypatch.setattr(P, "mms_align_lines", broken)
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    assert P.read_meta(song)["align_method"] == "words" and not (song / P.CHECK_FILE).exists()


def test_claude_align_uses_forced_alignment_for_sung_lines(song, client, monkeypatch):
    import claude_api as C
    import pipeline as P

    reply = claude_reply()
    reply["lines"][1]["sung"] = False
    seen = []
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (reply, {}))
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, skip=(), **k: seen.append(skip) or (_mms(lines), []))
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [[1]] and "第 2 句" in r.get_json()["note"]
    assert "[00:05.00]" in r.get_json()["lrc"]   # fork：沒唱的句子也用強制對齊內插的時間
    assert P.read_meta(song)["align_method"] == "claude+mms" and (song / P.CHECK_FILE).exists()


def test_clearing_the_check_list_never_raises(song, monkeypatch):
    """改寫也失敗時只記錄：Claude 對齊走到這裡，已經付費的結果還沒回傳。"""
    from pathlib import Path

    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])
    logged = []

    def fail(*a, **k):
        raise PermissionError(13, "使用中")

    monkeypatch.setattr(P, "log_error", lambda what, e: logged.append(what))
    monkeypatch.setattr(P, "atomic_write_text", fail)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", fail)
        P.clear_check(song)
    assert logged == ["save_check"]


def _stems(song):
    import pipeline as P

    return [P.read_audio(P.stem_path(song, n), fallback=False) for n in ("lead", "back")]


def _flat_stems(song):
    import numpy as np

    import pipeline as P

    y = np.full((2, P.SR * 5), 0.25, np.float32)
    P.write_wav(song / f"lead{P.STEM_EXT}", y, P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.zeros_like(y), P.SR)


def test_applying_the_same_back_ranges_again_leaves_stems_alone(song):
    """重送同樣的設定、工作中斷後重跑：淡入淡出的地方不能再搬一次。"""
    import numpy as np

    import pipeline as P

    _flat_stems(song)
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    assert P.apply_back_ranges(song) is True
    once, at = _stems(song), int(P.SR * 1.04)
    assert abs(once[0][0, at] - 0.125) < 1e-3
    assert P.apply_back_ranges(song) is False
    P.update_meta(song, back_ranges=[[1.0, 2.0], [3.0, 4.0]])   # 多一段：原本那段不動、新的照搬
    assert P.apply_back_ranges(song) is True
    twice = _stems(song)
    for a, b in zip(once, twice, strict=True):
        assert np.allclose(a[:, : P.SR * 5 // 2], b[:, : P.SR * 5 // 2], atol=1e-4)
    assert abs(twice[0][0, P.SR * 7 // 2]) < 1e-3 and np.allclose(twice[0] + twice[1], 0.25, atol=1e-3)


def test_extending_back_ranges_matches_applying_them_at_once(song):
    import numpy as np

    import pipeline as P

    got = []
    for steps in ([[[1.0, 3.0]]], [[[1.0, 2.0]], [[1.0, 3.0]]]):
        _flat_stems(song)
        P.update_meta(song, back_ranges_done=[])
        for rs in steps:
            P.update_meta(song, back_ranges=rs)
            assert P.apply_back_ranges(song) is True
        got.append(_stems(song)[0])
    assert np.allclose(got[0], got[1], atol=1e-3)


def test_real_separation_forgets_applied_back_ranges(song):
    """換上新分軌之前要清掉紀錄，不然重新分離後合音段落不會再套用。"""
    import numpy as np

    import pipeline as P

    t = np.arange(P.SR * 3) / P.SR
    y = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    P.write_wav(song / f"mix{P.STEM_EXT}", np.stack([y, y]), P.SR)
    P.update_meta(song, back_ranges_done=[[1.0, 2.0]])
    P.separate_dsp(song, lambda *a: None)
    assert P.read_meta(song)["back_ranges_done"] == []


def test_range_moved_back_to_lead_can_be_assigned_again(song, monkeypatch):
    """取消合音段落之後主唱補回把那段搬回主唱：再指定同一段時要重新搬。"""
    import numpy as np

    import pipeline as P

    _flat_stems(song)
    P.update_meta(song, back_ranges=[[1.0, 3.0]])
    P.apply_back_ranges(song)
    P.update_meta(song, back_ranges=[])
    n = P.SR * 5
    monkeypatch.setattr(P, "_lead_gap_gain", lambda *a: (np.ones(n, np.float32), 5.0, {"lines": 1, "moved_lines": 1, "weak": 0}))
    assert P.fix_lead_gaps(song) == 5.0
    assert abs(_stems(song)[0][0, P.SR * 2] - 0.25) < 1e-3
    P.update_meta(song, back_ranges=[[1.0, 3.0]])
    assert P.apply_back_ranges(song) is True
    assert abs(_stems(song)[0][0, P.SR * 2]) < 1e-3


@pytest.mark.parametrize("raw", ["x", 5, {"a": 1}, [[1, "a"], [None, 2], [1], 3, [1e300, 1e301], [False, True], [1, 2]]])
def test_malformed_back_ranges_in_an_adopted_library_are_skipped(song, raw):
    import pipeline as P

    P.update_meta(song, back_ranges=raw)
    assert P._back_ranges(P.read_meta(song)) == ([(1.0, 2.0)] if isinstance(raw, list) else [])


@pytest.mark.parametrize(("spans", "moved"), [
    ([(0, 10), (18, 36)], False),      # 一句跨過段落：段落裡的安靜不能湊成「主唱連續不見 8 秒」
    ([(0, 10), (20, 34.5)], False),    # 大半在段落裡的句子，句尾露在外面
    ([(0, 10), (20, 32), (40, 44)], True),   # 段落外真的有一句被分到合音：照樣搬
])
def test_lead_fix_does_not_drag_harmony_next_to_back_ranges(song, monkeypatch, spans, moved):
    """段落外緊接著的純和聲不能搬到主唱（卡拉OK 會聽不到）；背景掃描和實際搬移用同一個判斷。"""
    import numpy as np

    import pipeline as P
    from leihu.web import background as B

    sr = P.SR
    t = np.arange(sr * 50) / sr
    tone = 0.3 * np.sin(2 * np.pi * 220 * t).astype(np.float32)
    lead, back = np.zeros_like(tone), np.zeros_like(tone)
    lead[:20 * sr] = tone[:20 * sr]
    back[20 * sr:int(35.5 * sr)] = tone[20 * sr:int(35.5 * sr)]   # 20–32 使用者指定，後面 3.5 秒是和聲
    if moved:
        back[40 * sr:44 * sr] = tone[40 * sr:44 * sr]
    for name, y in (("lead", lead), ("back", back)):
        P.write_wav(song / f"{name}{P.STEM_EXT}", np.stack([y, y]), sr)
    P.update_meta(song, back_ranges=[[20, 32]])
    monkeypatch.setattr(P, "_lyric_spans", lambda d: spans)
    assert bool(B._lead_gap(SID)) is moved
    assert bool(P.fix_lead_gaps(song)) is moved
    after = P.read_audio(P.stem_path(song, "lead"), fallback=False)[0]
    rms = lambda a, b: float(np.sqrt(np.mean(after[int(a * sr):int(b * sr)] ** 2)))  # noqa: E731
    assert rms(20, 35.5) < 1e-3 and (rms(41, 43) > 0.1) is moved


def test_lead_fix_leaves_back_ranges_in_backing(song, monkeypatch):
    import numpy as np

    import pipeline as P

    n = P.SR * 3
    P.write_wav(song / f"lead{P.STEM_EXT}", np.zeros((2, n), np.float32), P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.full((2, n), 0.25, np.float32), P.SR)
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    monkeypatch.setattr(P, "_lead_gap_gain",
                        lambda *a: (np.ones(n, np.float32), 3.0, {"lines": 1, "moved_lines": 1, "weak": 0}))
    assert P.fix_lead_gaps(song) == 2.0
    lead = P.read_audio(P.stem_path(song, "lead"), fallback=False)
    assert abs(lead[0, P.SR * 3 // 2]) < 1e-3 and abs(lead[0, P.SR // 2] - 0.25) < 1e-3
