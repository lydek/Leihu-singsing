"""上游 2.4.5 移植：沒有歌詞可以參考時用聲音判斷主唱在不在合音軌、響度重算、對齊提醒、本機對齊的線上時間參考。"""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time

import numpy as np
import pytest

SR = 16000
SID = "upstr24501"


def _syllables(sec: float, amp: float, seed: int = 0) -> np.ndarray:
    """像在唱歌詞：每 0.1 秒換一次頻帶（低、高輪流），咬字變化大。"""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(int(sec * 10)):
        t = np.arange(SR // 10) / SR
        lo = i % 2 == 0
        out.append(sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) for f in ((200, 350, 500) if lo else (3000, 4200, 5600))))
    y = np.concatenate(out)
    return (amp * y / np.sqrt(np.mean(y ** 2))).astype(np.float32)


def _hum(sec: float, amp: float) -> np.ndarray:
    """拉長音的和聲：音色不變。"""
    t = np.arange(int(sec * SR)) / SR
    y = np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 440 * t)
    return (amp * y / np.sqrt(np.mean(y ** 2))).astype(np.float32)


def _silence(sec: float) -> np.ndarray:
    return np.zeros(int(sec * SR), np.float32)


@pytest.fixture
def P(app_module):
    import pipeline
    return pipeline


def test_sung_blocks_finds_lead_vocal_in_backing_track(P):
    """主唱唱 20 秒後不見，合音軌卻一樣大聲地唱歌詞：那段是主唱。拉長音、小聲的和聲不是。"""
    lead = np.concatenate([_syllables(20, 0.2), _silence(12)])
    sung = np.concatenate([_silence(20), _syllables(12, 0.2, 1)])
    (a, b), = P._sung_blocks(lead, sung, SR)
    assert 19 < a < 21.5 and b > 31
    assert P._sung_blocks(lead, np.concatenate([_silence(20), _hum(12, 0.2)]), SR) == []
    assert P._sung_blocks(lead, np.concatenate([_silence(20), _syllables(12, 0.05, 1)]), SR) == []
    assert P._sung_blocks(lead, sung, SR, skip=[(19, 33)]) == []   # 使用者指定當合音的段落


def test_sung_blocks_moves_whole_song_without_any_lead(P):
    """整首幾乎沒有主唱：多數段落在唱歌詞才整首搬；只有一段、或多半是和聲的伴奏版不搬。"""
    def back(*parts):
        return np.concatenate([x for p in parts for x in (p, _silence(3))])
    sing = _syllables(8, 0.2)
    y = back(sing, sing, sing)
    assert P._sung_blocks(np.zeros_like(y), y, SR) == [(0.0, len(y) // (SR // 10) / 10)]
    for y in (back(sing), back(sing, sing, sing, _hum(8, 0.2), _hum(8, 0.2))):
        assert P._sung_blocks(np.zeros_like(y), y, SR) == []


@pytest.mark.parametrize(("meta", "moved"), [
    ({}, True), ({"lyrics_source": "whisper"}, True), ({"lyrics_source": "online"}, False),
    ({"back_ranges": [[19.0, 33.0]]}, False),
])
def test_lead_gap_check_listens_only_without_reference_lyrics(P, tmp_path, meta, moved):
    (tmp_path / "meta.json").write_text(json.dumps({"id": "x", "steps": {}, **meta}), "utf-8")
    lead = np.concatenate([_syllables(20, 0.2), _silence(12)])
    back = np.concatenate([_silence(20), _syllables(12, 0.2, 1)])
    g, sec, _ = P.lead_gap_check(tmp_path, lead, back, SR)
    assert (g is not None) == moved
    if moved:
        assert sec > 10 and g[25 * SR] == 1.0 and g[10 * SR] == 0.0


def test_lead_fix_needed_until_block_check_recorded(P, monkeypatch, tmp_path):
    """以前檢查過、但沒有歌詞可以參考的歌，要用新的方式再檢查一次；有線上歌詞的不用。"""
    monkeypatch.setattr(P, "song_dir", lambda sid: tmp_path)
    m = {"id": "x", "steps": {"separate": True}, "separation": "uvr", "lead_fix": P.LEAD_FIX_V, "lead_fix_lrc": 0.0}
    assert P.lead_fix_needed(m)
    assert not P.lead_fix_needed({**m, "block_fix": P.BLOCK_FIX_V})
    assert not P.lead_fix_needed({**m, "lyrics_source": "online"})


# ---------------------------------------------------------------- 響度


def _stems(P, d):
    for k in ("mix", *P.STEMS):
        (d / f"{k}{P.STEM_EXT}").write_bytes(b"x")


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_loudness_route_reports_busy_then_new_numbers(app_module, P, monkeypatch, song):
    """開歌時響度是舊的：回 loudness_stale，前端再問 /loudness，算好就拿到新的數字。"""
    P.write_meta(song, {"id": SID, "title": "t", "steps": {"separate": True}, "lufs": -14.0, "acapella": False,
                        "combo_lufs": {"111": -20.0}, "combo_lufs_sig": "舊的"})
    _stems(P, song)
    go = threading.Event()

    def measure(p):
        assert go.wait(5)
        P.update_meta(p, combo_lufs={"111": -30.0}, combo_lufs_sig=P._stems_sig(p))

    monkeypatch.setattr(P, "measure_stem_loudness", measure)
    c = app_module.app.test_client()
    assert c.get(f"/api/songs/{SID}").get_json()["loudness_stale"] is True
    assert c.get(f"/api/songs/{SID}/loudness").get_json() == {"busy": True, "combo_lufs": {"111": -20.0}}
    go.set()
    for _ in range(200):
        r = c.get(f"/api/songs/{SID}/loudness").get_json()
        if not r["busy"]:
            break
        time.sleep(0.02)
    assert r == {"busy": False, "combo_lufs": {"111": -30.0}}
    assert c.get(f"/api/songs/{SID}").get_json()["loudness_stale"] is False
    assert P.norm_gain_db({"combo_lufs": {"111": -45.0}}, {}) == P.NORM_MAX_DB == 24.0


def test_loudness_backfill_measures_missing_and_changed_only(P, monkeypatch, tmp_path):
    from leihu.web import background

    monkeypatch.setattr(P, "LIB", tmp_path)
    for sid, steps in (("new", True), ("stale", True), ("ok", True), ("bad", True), ("raw", False)):
        d = tmp_path / sid
        d.mkdir()
        _stems(P, d)
        P.write_meta(d, {"id": sid, "steps": {"separate": steps}})
    P.update_meta(tmp_path / "stale", combo_lufs={"111": -9.0}, combo_lufs_sig="舊的")
    P.update_meta(tmp_path / "ok", combo_lufs={"111": -9.0}, combo_lufs_sig=P._stems_sig(tmp_path / "ok"))
    seen = []

    def measure(d):
        seen.append(d.name)
        if d.name != "bad":   # 量不出來的不會寫回
            P.update_meta(d, combo_lufs={"111": -20.0}, combo_lufs_sig=P._stems_sig(d))

    class Stop(Exception):
        pass

    rounds = []

    def sleep(sec):
        if sec == 600:
            rounds.append(sorted(seen))
            if len(rounds) == 2:
                raise Stop

    monkeypatch.setattr(P, "measure_stem_loudness", measure)
    monkeypatch.setattr(P, "live_status", lambda cfg=None: {"hold": False})
    monkeypatch.setattr(background.time, "sleep", sleep)
    with pytest.raises(Stop):
        background.loudness_backfill()
    assert rounds == [["bad", "new", "stale"]] * 2   # 第二輪：量好的、量不出來的都不再算


# ---------------------------------------------------------------- 對齊提醒


def test_align_record_kept_until_lyrics_are_replaced(app_module, P, song):
    """對齊後手動調整：還記得對齊過、什麼時候；復原到對齊前、清空、換成別的歌詞再改，就不算對齊過。"""
    c = app_module.app.test_client()
    url = f"/api/songs/{SID}/lyrics"
    old, new = "[00:01.00]舊的一句\n", "[00:02.00]對齊好的一句\n"

    def record():
        got = c.get(url).get_json()
        return got["source"], got["align_method"], got["aligned_at"]

    def align():
        P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "manual"})
        (song / "lyrics.lrc").write_text(old, "utf-8")
        r = {"lrc": new, "source": "aligned", "fields": {"align_method": "mms", "align_check": 0, "aligned_at": 1000.5}, "check": [], "lines": []}
        P.mutate_meta(song, lambda m: P.save_aligned(song, m, r, old) and False)
        assert record() == ("aligned", "mms", 1000.5)

    align()
    assert c.put(url, json={"lrc": "[00:02.10]對齊好的一句\n"}).status_code == 200
    assert record() == ("manual", "mms", 1000.5)
    for body in ({"lrc": old, "clear_check": True}, {"lrc": ""}):
        align()
        assert c.put(url, json=body).status_code == 200
        assert record() == ("manual", None, None)
    align()
    P.update_meta(song, lyrics_source="online")   # 改用線上歌詞，之後手動貼上整份
    assert c.put(url, json={"lrc": old, "manual": True}).status_code == 200
    assert record() == ("manual", None, None)


# ---------------------------------------------------------------- 本機對齊：用線上歌詞的句子時間防止跑掉


def _em(frames: int, peaks: dict[int, int], letters: int = 3) -> np.ndarray:
    """每格的 log 機率：平常是空白（第 0 欄），peaks 的那幾格是指定的字母。"""
    p = np.full((frames, letters + 1), 0.01)
    p[:, 0] = 0.9
    for t, k in peaks.items():
        p[t] = 0.01
        p[t, k] = 0.9
    return np.log(p / p.sum(axis=1, keepdims=True)).astype(np.float32)


def test_viterbi_finds_letters_and_respects_windows():
    import mms_align as M

    em = _em(60, {10: 1, 20: 2, 50: 2})
    free = np.zeros(2, int), np.full(2, 60)
    a, b = M.viterbi(em, [1, 2], *free)
    assert a[:2] == (10, 11) and b[0] in (20, 50) and a[2] > 0.8 and b[2] > 0.8
    assert M.viterbi(em, [1, 2], np.array([0, 40]), np.array([60, 60]))[1][:2] == (50, 51)
    assert M.viterbi(em, [1, 2], np.array([0, 0]), np.array([60, 30]))[1][:2] == (20, 21)
    assert M.viterbi(em, [1, 2], np.array([30, 0]), np.array([60, 20])) is None   # 第二個字不能排在第一個字前面
    twice = M.viterbi(_em(30, {5: 1, 6: 1, 7: 1}), [1, 1], np.zeros(2, int), np.full(2, 30))
    assert twice[1][0] > twice[0][1]   # 同一個字母連著兩次，中間一定要有空白


def _units(starts, ctc=None):
    return [{"line": i, "pos": p, "text": "字", "start": t + p * 0.3, "end": t + p * 0.3 + 0.2, "ctc": (ctc or {}).get(i, 0.6), "nlet": 2,
             "reasons": []} for i, t in enumerate(starts) for p in range(2)]


def test_align_with_hints_pulls_drifted_line_back():
    """同一個版本（整首差 2 秒）、只有一句跑掉：限制在線上歌詞的時間附近再對一次；版本不同就不當依據。"""
    import mms_align as M

    hints = {i: 10.0 * i for i in range(10)}
    drift = [10.0 * i + 2 for i in range(10)]
    drift[4] = 49.0
    runs = []

    def run(win, fixed=0.6):
        runs.append(win)
        return _units(drift) if win is None else _units([10.0 * i + 2 for i in range(10)], {4: fixed})

    units, off, agree = M.align_with_hints(run, hints, 120.0)
    assert (off, agree) == (2.0, 0.9) and units[8]["start"] == 42.0
    lo, hi, first = runs[1][4]
    assert runs[0] is None and lo == 41.0 and first == 43.0 and hi > 50
    # 限制之後聲音反而不像：線上歌詞那一句的時間才是錯的，維持原本的
    units, *_ = M.align_with_hints(lambda w: run(w, 0.05), hints, 120.0)
    assert units[8]["start"] == 49.0
    runs.clear()
    units, off, agree = M.align_with_hints(run, {i: 7.0 * i for i in range(10)}, 120.0)
    assert agree < 0.7 and runs == [None] and units[8]["start"] == 49.0


def test_refine_flags_lines_far_from_online_time_only(tmp_path):
    """和同版本的線上歌詞對得上的句子不用請使用者檢查；差很多的才標。"""
    import mms_align as M

    hints = {i: 10.0 * i for i in range(7)}
    starts = [10.0 * i for i in range(7)]
    starts[3] = 33.0
    low = dict.fromkeys(range(7), 0.1)

    def flagged(**k):
        units = _units(starts, low)
        for u in units:   # 每句第二個字拉得很長：「分數很低」＋「長音」以前會標
            u["end"] = u["start"] + 2
        M.refine(units, tmp_path, [(u["start"] + 0.2 + j / 4, 0, 60 + 3 * j) for u in units for j in range(3)], **k)
        return sorted({u["line"] for u in units if u["conf"] < M.LOW}), units

    assert flagged()[0] == list(range(7))
    lines, units = flagged(hints=hints, off=0.0, agree=0.86)
    assert lines == [3] and "和線上歌詞的時間差很多" in units[6]["reasons"]
    assert M.still_flagged(["和線上歌詞的時間差很多"]) and not M.still_flagged(["長音"])


def test_align_hints_come_from_untouched_online_lyrics(P, song, monkeypatch):
    """參考用線上歌詞那一份，照文字找同一句；自動對齊的歌詞本來就沒有時間（存的是粗略分配的），不當參考。"""
    import gpu_worker as G
    import mms_align as M

    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "manual", "separation": "uvr"})
    lines = ["第一句", "多寫的", "第二句"]
    (song / "lyrics.lrc").write_text("[00:09.00]第一句\n", "utf-8")
    assert P.align_hints(song, lines) == {}   # 手動改過的不用
    P.update_meta(song, lyrics_source="import")
    assert P.align_hints(song, lines) == {0: 9.0}
    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n[00:05.50]第二句\n", "utf-8")
    assert P.align_hints(song, lines) == {0: 1.0, 2: 5.5}

    seen = []
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "ensure_model", lambda *a: None)
    monkeypatch.setattr(G, "call", lambda name, d, lines, skip, ranges, direct, hints, **k: seen.append(hints) or [
        {"line": 0, "pos": 0, "start": 1.0, "ctc": 0.9, "conf": 1.0, "reasons": []}])
    P.mms_align_lines(song, lines)
    P.mms_align_lines(song, lines, strict=True)
    assert seen == [{0: 1.0, 2: 5.5}, {}]
    (song / "lyrics_online.lrc").write_bytes(b"\xff\xfe\x00")
    assert P.align_hints(song, lines) == {}   # 壞檔案不能讓整首對不了


@pytest.mark.parametrize(("line", "credit"), [
    ("混音工程師：王大明", True), ("Mixing Engineer: A", True), ("封面設計：某", True), ("鼓：某", True),
    ("我說：今天天氣很好", False), ("錄音機還在轉", False), ("男：愛你", False)])
def test_production_credits_are_not_aligned(line, credit):
    import mms_align as M

    assert M.is_credit(line) is credit


def _line(li, t, width, text="重複的句子"):
    n = len(text)
    return [{"line": li, "pos": p, "text": c, "start": t + width * p / (n - 1), "end": t + width * p / (n - 1) + 0.1, "ctc": 0.6, "nlet": 2,
             "reasons": []} for p, c in enumerate(text)]


def test_repeated_line_squeezed_into_half_the_time_is_flagged(tmp_path):
    """歌詞多寫了一段、這版沒唱：同一句在別處好好的，這裡擠成不到一半的時間。"""
    import mms_align as M

    units = _line(0, 10, 3.0) + _line(1, 20, 0.6) + _line(2, 30, 2.8) + _line(3, 40, 0.6, "只有一次的")
    units += _line(4, 50, 3.0, "慢歌四字") + _line(5, 60, 1.2, "慢歌四字")   # 短，但沒有擠在一起
    M.refine(units, tmp_path, [])
    assert {u["line"] for u in units if "這版可能沒唱這句" in u["reasons"]} == {1}
    assert next(u for u in units if u["line"] == 1)["conf"] == 0.4


def test_align_ignores_online_times_beyond_the_audio(monkeypatch, tmp_path):
    import types

    import mms_align as M

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "refine", "cost_in_silence"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "load_vocal", lambda *a: np.zeros(M.SR * 30, np.float32))
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (None, 0.02))
    monkeypatch.setattr(M, "_taiwanese", lambda: None)
    monkeypatch.setattr(M, "force_align", lambda *a, **k: _units([1.0]))
    seen = []
    monkeypatch.setattr(M, "align_with_hints", lambda run, hints, total: seen.append((hints, total)) or (run(None), 0.0, 0.0))
    M.align(tmp_path, ["一", "二", "混音工程師：某"], tmp_path, [], hints={"0": 1, "1": 29.5, "2": 3})
    assert seen == [({0: 1.0}, 30.0)]
    M.align(tmp_path, ["一"], tmp_path, [], hints={"0": 40})   # 全部超出：等於沒有參考
    assert len(seen) == 1


def test_stuck_align_logs_where_it_stopped(P, monkeypatch, tmp_path):
    """對齊卡住時把停在哪一行寫進 app.log；做完或失敗都要取消，不然之後的工作也會一直寫。"""
    import faulthandler

    import gpu_worker as G
    import mms_align as M

    calls = []
    monkeypatch.setattr(faulthandler, "dump_traceback_later", lambda sec, **k: calls.append((sec, k["repeat"])))
    monkeypatch.setattr(faulthandler, "cancel_dump_traceback_later", lambda: calls.append("取消"))
    monkeypatch.setattr(M, "align", lambda *a, **k: calls.append(k["hints"]) or 1 / 0)
    with pytest.raises(ZeroDivisionError):
        G.t_mms(P, None, str(tmp_path), ["一"], [], None, True, {0: 1.0})
    assert calls == [(45, True), {0: 1.0}, "取消"]
