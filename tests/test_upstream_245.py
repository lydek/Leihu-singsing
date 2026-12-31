"""上游 2.4.5 移植：沒有歌詞可以參考時用聲音判斷主唱在不在合音軌、響度重算、對齊提醒、本機對齊的線上時間參考。"""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from pathlib import Path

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


@pytest.mark.parametrize("scan", [True, False], ids=["scan", "job"])
def test_checked_song_is_not_checked_again(P, monkeypatch, song, scan):
    """沒有歌詞的歌檢查完要記下來：不然每次開程式都整首重讀、重判。背景掃描和實際搬移都要記。"""
    from leihu.web import background

    P.write_meta(song, {"id": SID, "steps": {"separate": True}, "separation": "uvr"})
    _stems(P, song)
    monkeypatch.setattr(P, "read_audio", lambda *a, mono=False, **k: np.zeros(SR if mono else (2, SR), np.float32))
    monkeypatch.setattr(P, "lead_gap_check", lambda *a: (None, 0.0, {"lines": 0, "weak": 0, "moved_lines": 0}))
    assert P.lead_fix_needed(P.read_meta(song))
    assert not (background._lead_gap(SID) if scan else P.fix_lead_gaps(song))
    assert not P.lead_fix_needed(P.read_meta(song))


@pytest.mark.parametrize("moved", [12.0, 0.0])
def test_lead_fix_job_measures_loudness_after_moving(P, monkeypatch, tmp_path, moved):
    """主唱搬動後先重新量響度，再回報分軌完成；沒有搬就不用量。"""
    calls = []
    P.write_meta(tmp_path, {"id": "x", "steps": {"separate": True}})
    monkeypatch.setattr(P, "song_dir", lambda sid: tmp_path)
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: moved)
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: calls.append("loudness"))
    monkeypatch.setattr(P, "step_pitch", lambda *a: calls.append("pitch"))
    report = lambda *a: None  # noqa: E731
    report.stems_done = lambda: calls.append("stems_done")
    P.lead_fix_job("x")(report)
    assert calls == (["loudness", "stems_done", "pitch"] if moved else ["stems_done"])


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
    for sid, steps in (("newsong", True), ("stalesong", True), ("oksong", True), ("badsong", True), ("rawsong", False), ("openedsong", True), ("newsong - 複製", True)):   # 最後一個是使用者自己放的備份
        d = tmp_path / sid
        d.mkdir()
        _stems(P, d)
        P.write_meta(d, {"id": sid, "steps": {"separate": steps}})
    P.update_meta(tmp_path / "stalesong", combo_lufs={"111": -9.0}, combo_lufs_sig="舊的")
    P.update_meta(tmp_path / "oksong", combo_lufs={"111": -9.0}, combo_lufs_sig=P._stems_sig(tmp_path / "oksong"))
    monkeypatch.setattr(background, "_LOUD_BUSY", {"openedsong"})   # 剛打開、正在量的那首：不要同時再量一次
    seen, marked = [], []

    def measure(d):
        seen.append(d.name)
        marked.append(d.name in background._LOUD_BUSY)   # 正在量：這時開這首不會再量一次
        if d.name != "badsong":   # 量不出來的不會寫回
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
    assert rounds == [["badsong", "newsong", "stalesong"]] * 2   # 第二輪：量好的、量不出來的都不再算
    assert all(marked) and {"openedsong"} == background._LOUD_BUSY   # 量完就放掉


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


@pytest.mark.parametrize("edge", [{9: 118.5}, {0: -4.0}])
def test_align_with_hints_ignores_online_times_outside_the_song(edge):
    """線上版比較長，有一句加上位移後在音檔外：放不進去，不能讓整次排不出來、反而放掉真的跑掉的那句。"""
    import mms_align as M

    hints = {**{i: 10.0 * i for i in range(10)}, **edge}
    drift = [10.0 * i + 2 for i in range(10)]
    drift[4] = 82.0   # 差最多：排不出來時會先放掉它

    def run(win):
        if win is None:
            return _units(drift)
        if any(lo >= 119.0 or first < 0 for lo, _hi, first in win.values()):   # 同 viterbi：排不下就沒有結果
            return None
        return _units([10.0 * i + 2 if i != 4 or 4 in win else drift[4] for i in range(10)])

    units, off, _ = M.align_with_hints(run, hints, 120.0)
    assert off == 2.0 and units[8]["start"] == 42.0


def test_align_with_hints_keeps_the_last_usable_round():
    """聽不清楚的那句已經拉回線上時間附近，再收緊一次排不出來：用前一次的結果，不能回到完全沒限制的。"""
    import mms_align as M

    hints, drift = {i: 10.0 * i for i in range(10)}, [10.0 * i for i in range(10)]
    drift[4] = 48.0

    def run(win):
        if win is None:
            return _units(drift, {4: 0.05})
        return None if win[4][2] - hints[4] < 0.5 else _units([10.0 * i + (0.8 if i == 4 else 0) for i in range(10)], {4: 0.05})

    units, *_ = M.align_with_hints(run, hints, 120.0)
    assert units[8]["start"] == 40.8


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


def test_silent_line_is_flagged_even_when_it_matches_the_online_time(P, song):
    """時間和線上歌詞一樣、但那裡沒有人聲：還是要請使用者檢查。有人聲的那句不用。"""
    import mms_align as M

    y = np.zeros((2, P.SR * 14), np.float32)
    y[:, :P.SR * 5] = 0.25
    for name, x in (("lead", y), ("back", np.zeros_like(y))):
        P.write_wav(song / f"{name}{P.STEM_EXT}", x, P.SR)
    units = _units([1.0, 11.0], {0: 0.1, 1: 0.1})
    M.refine(units, song, [], hints={0: 1.0, 1: 11.0}, off=0.0, agree=1.0)
    assert {u["line"] for u in units if u["conf"] < M.LOW} == {1}


def test_align_hints_come_from_untouched_online_lyrics(P, song, monkeypatch):
    """參考用線上歌詞那一份，照文字找同一句；自動對齊的歌詞本來就沒有時間（存的是粗略分配的），不當參考。"""
    import gpu_worker as G
    import mms_align as M

    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "manual", "separation": "uvr"})
    lines = ["第一句", "多寫的", "第二句"]
    (song / "lyrics.lrc").write_text("[00:09.00]第一句\n", "utf-8")
    assert P.align_hints(song, lines) == {}   # 手動改過的不用
    P.update_meta(song, lyrics_source="import")
    assert P.align_hints(song, lines) == {}   # 舊版匯入的沒有記時間是不是估的
    P.update_meta(song, import_rough=False)
    assert P.align_hints(song, lines) == {0: 9.0}
    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n[00:05.50]第二句\n", "utf-8")
    assert P.align_hints(song, lines) == {0: 1.0, 2: 5.5}
    # 2.4.4.2 以前套用沒有時間的線上歌詞，沒有記 rough：看說明，或自動對齊過
    # （這時改用匯入的那份，不會用線上的 1.0；線上歌詞的就沒有）
    was = P.read_meta(song)
    for old in ({"notes": [P.OLD_ROUGH_HOW]}, {"notes": [f"已套用歌詞，{P.ROUGH_HOW}"]}, {"lyrics_source": "online", "aligned_at": 1.0, "align_auto": True}):
        with monkeypatch.context() as m:
            m.setattr(P, "read_meta", lambda d, old=old: {**was, **old})
            assert P.align_hints(song, lines) == ({} if "aligned_at" in old else {0: 9.0}), old

    seen = []
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "ensure_model", lambda *a: None)
    monkeypatch.setattr(G, "call", lambda name, d, lines, skip, ranges, direct, hints, **k: seen.append(hints) or [
        {"line": 0, "pos": 0, "start": 1.0, "ctc": 0.9, "conf": 1.0, "reasons": []}])
    P.mms_align_lines(song, lines)
    P.mms_align_lines(song, lines, strict=True)   # Claude 對齊
    P.mms_align_lines(song, lines, strict=True, use_hints=False)   # 自動對齊
    assert seen == [{0: 1.0, 2: 5.5}] * 2 + [{}]
    (song / "lyrics_online.lrc").write_bytes(b"\xff\xfe\x00")
    assert P.align_hints(song, lines) == {0: 9.0}   # 壞檔案不能讓整首對不了：改用匯入的
    P.update_meta(song, lyrics_source="online")
    assert P.align_hints(song, lines) == {}


@pytest.mark.parametrize(("line", "credit"), [
    ("混音工程師：王大明", True), ("Mixing Engineer: A", True), ("封面設計：某", True), ("鼓：某", True),
    ("我說：今天天氣很好", False), ("錄音機還在轉", False), ("男：愛你", False),
    # fork：句子裡剛好有樂器、錄音這些字，不是製作資訊
    ("她彈著鋼琴說：別走", False), ("吉他手對著麥克風大喊：我愛你", False), ("他在台上演唱著：再見", False),
    ("人生沒有設計圖：只有夢", False), ("Recording at 3:00 am", False),
    ("吉他：某", True), ("其他工程人員：某", True), ("演唱：某", True), ("原唱：某", True), ("合聲編寫：某", True),
    ("錄音工程師：某", True), ("統籌：某", True), ("母帶處理：某", True), ("詞曲著作發行：某", True), ("OP: Sony", True),
    # 職稱的最後一個字剛好和「說：」「他…」那些一樣
    ("音樂製作顧問：某", True), ("企劃發想：某", True), ("發行頻道：某", True), ("製作協力／主講：某", True), ("原著／編曲：某", True),
    ("電吉他/木吉他/鋼琴：某", True), ("電結他/木結他/鋼琴：某", True), ("他彈著鋼琴問：好嗎", False), ("鋼琴聲裡我想：算了", False)])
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


@pytest.mark.parametrize(("ok", "cpu", "want"), [(True, False, None), (False, False, "cpu"), (True, True, "cpu")])
def test_alignment_uses_the_cpu_when_torch_cannot_use_this_gpu(P, monkeypatch, tmp_path, ok, cpu, want):
    """PyTorch 不支援這張卡時 torch.cuda.is_available() 照樣是真的：要和其他工作一樣看 cuda_ok()，改用 CPU 對齊。"""
    import gpu_worker as G
    import mms_align as M

    got = []
    monkeypatch.setattr(P, "cuda_ok", lambda: ok)
    monkeypatch.setattr(M, "align", lambda *a, **k: got.append(k["device"]) or [])
    G.t_mms(P, None, str(tmp_path), ["一"], [], None, cpu)
    assert got == [want]


# ---------------------------------------------------------------- Codex 審查


def test_song_reports_stale_when_its_own_numbers_are_old(app_module, P, monkeypatch, song):
    """讀完 meta、還沒檢查就剛好在背景算完：回給畫面的是舊數字，要說是舊的，畫面才會再問。"""
    from leihu.web import library

    _stems(P, song)
    old = {"combo_lufs": {"111": -30.0}, "combo_lufs_sig": "舊的"}
    P.write_meta(song, {"id": SID, "steps": {"separate": True}, "combo_lufs": {"111": -15.0}, "combo_lufs_sig": P._stems_sig(song)})
    assert library._refresh_loudness(SID, old) is True
    assert library._refresh_loudness(SID, P.read_meta(song)) is False


def test_loudness_backfill_stops_reading_old_library_after_switch(P, monkeypatch, tmp_path):
    """掃到一半改用別的歌曲庫：不再讀舊的（可能在已經拔掉的外接硬碟），下一輪看新的。"""
    from leihu.web import background

    old, new = tmp_path / "old", tmp_path / "new"
    for d in (old / "firstsong", old / "othersong", new / "thirdsong"):
        d.mkdir(parents=True)
        (d / "meta.json").write_text("{}", "utf-8")
    monkeypatch.setattr(P, "LIB", old)
    read = []

    def due(d):
        read.append(d.parent.name)
        monkeypatch.setattr(P, "LIB", new)
        return False

    class Stop(Exception):
        pass

    waits = iter([None, None])

    def sleep(sec):
        if next(waits, Stop) is Stop:   # 開頭等一次、第一輪結束等一次，第二輪結束就停
            raise Stop

    monkeypatch.setattr(background, "_loudness_due", due)
    monkeypatch.setattr(background.time, "sleep", sleep)
    with pytest.raises(Stop):
        background.loudness_backfill()
    assert read == ["old", "new"]


def test_loudness_backfill_checks_the_library_after_registering(P, monkeypatch, tmp_path):
    """列歌曲資料夾時要登記成寫入者，換歌曲庫才會等它；列完、讀第一首之前換掉的，也不能再讀舊的。"""
    import contextlib

    from leihu.web import background

    old, new = tmp_path / "old", tmp_path / "new"
    for d in (old / "firstsong", new / "thirdsong"):
        d.mkdir(parents=True)
        (d / "meta.json").write_text("{}", "utf-8")
    monkeypatch.setattr(P, "LIB", old)
    read, slots, real = [], [], P.library_write_slot

    @contextlib.contextmanager
    def slot():
        slots.append(1)
        if len(slots) == 2:   # 第一次是列資料夾，第二次是讀第一首：登記之前剛好換掉
            monkeypatch.setattr(P, "LIB", new)
        with real() as w:
            yield w

    def sleep(sec):
        if sec == 600:
            raise KeyboardInterrupt

    monkeypatch.setattr(P, "library_write_slot", slot)
    monkeypatch.setattr(background, "_loudness_due", lambda d: read.append(d.parent.name))
    monkeypatch.setattr(background.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        background.loudness_backfill()
    assert (len(slots), read) == (2, [])


def test_loudness_backfill_reads_nothing_while_library_is_moving(P, monkeypatch, tmp_path):
    """讀到壞掉的 meta.json 會修好寫回：搬移中寫到舊位置，搬完就不見。"""
    from leihu.web import background

    (tmp_path / "movingsong").mkdir()
    (tmp_path / "movingsong" / "meta.json").write_text("{壞掉", "utf-8")
    monkeypatch.setattr(P, "LIB", tmp_path)
    monkeypatch.setitem(P.STORAGE, "moving", True)
    monkeypatch.setattr(background, "_loudness_due", lambda d: pytest.fail("搬移中不能讀"))

    def sleep(sec):
        if sec == 600:
            raise KeyboardInterrupt

    monkeypatch.setattr(background.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        background.loudness_backfill()


def test_estimated_times_are_not_used_as_align_hints(P, song, monkeypatch):
    """歌詞原本沒有時間：存的是粗略分配的，之後自己按本機對齊也不能拿來限制位置。"""
    P.write_meta(song, {"id": SID, "steps": {}})
    monkeypatch.setattr(P, "align_by_voice", lambda lines, d: [{"t": float(i), "text": x} for i, x in enumerate(lines)], raising=False)
    P.import_lyrics(song, "一句\n兩句", {}, "a.txt")
    assert P.align_hints(song, ["一句"]) == {}
    P.import_lyrics(song, "[00:03.00]一句\n[00:06.00]兩句", {}, "a.lrc")
    assert P.align_hints(song, ["一句"]) == {0: 3.0}
    P.apply_candidate(song, {"plain": "一句\n兩句"})
    assert (song / "lyrics_online.lrc").exists() and P.align_hints(song, ["一句"]) == {}


def test_sung_blocks_ignores_ranges_before_the_song(P):
    lead = np.concatenate([_syllables(15, 0.1), _silence(15)])
    back = np.concatenate([_silence(15), _syllables(15, 0.1, 1)])
    want = P._sung_blocks(lead, back, SR, [])
    assert want and P._sung_blocks(lead, back, SR, [(-2.0, -1.0)]) == want


def test_auto_align_record_survives_edits_but_not_new_lyrics(app_module, P, song):
    """自動對齊不改來源（匯入、線上）：手動微調後還記得對齊過，匯入另一份就不算。"""
    c = app_module.app.test_client()
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "import", "align_method": "mms", "aligned_at": 1000.5, "align_auto": True})
    (song / "lyrics.lrc").write_text("[00:01.00]一句\n", "utf-8")
    assert c.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.10]一句\n"}).status_code == 200
    got = c.get(f"/api/songs/{SID}/lyrics").get_json()
    assert (got["source"], got["align_method"], got["aligned_at"]) == ("manual", "mms", 1000.5)
    P.import_lyrics(song, "[00:03.00]別的", {}, "a.lrc")
    got = c.get(f"/api/songs/{SID}/lyrics").get_json()
    assert (got["source"], got["align_method"], got["aligned_at"]) == ("import", None, None)


@pytest.mark.parametrize("known", [True, False])   # 前一句自己有沒有線上時間（線上歌詞漏了一句、文字不一樣）
def test_wrong_hint_on_a_quiet_line_does_not_squeeze_the_line_before(known):
    """某一句的線上時間早了很多、那句又很小聲（自己的分數看不出來）：不能把前一句原本對好的字擠壞。
    別句跑掉的（第 7 句）照樣拉回來。"""
    import mms_align as M

    true = {i: 10.0 * i + 5 for i in range(8)}
    hints = {**true, 4: true[4] - 7.5}
    if not known:
        del hints[3]
    wins = []

    def run(win):
        wins.append(win)
        at = {i: min(max(68.0 if i == 6 else s, win[i][0]), win[i][2]) if win and i in win else 68.0 if i == 6 else s for i, s in true.items()}
        units = []
        for i, s in at.items():
            want = s + 8.0
            end = min(want, at.get(i + 1, 999.0), win[i][1] if win and i in win else 999.0)
            score = 0.2 if i == 4 else 0.3 if s != true[i] else 0.9
            if end - s < 0.6 * 8:
                score = min(score, 0.27)
            units += [{"line": i, "start": s + (end - s) * k / 4, "ctc": score} for k in range(4)]
        return units

    units, _, agree = M.align_with_hints(run, hints, 120.0)
    got = {u["line"]: u for u in reversed(units)}   # 每句的第一個字
    assert agree > 0.7 and got[3]["ctc"] == 0.9 and abs(got[4]["start"] - true[4]) < 0.01
    assert abs(got[6]["start"] - true[6]) <= 1.0
    assert 4 not in wins[-1] and (not known or wins[-1][3][1] > true[3] + 8)   # 放掉的那句也不能再限制前一句


def test_only_the_worse_neighbour_of_a_squeezed_line_is_released():
    """中間那句被後一句錯的線上時間擠壞：前一句的線上時間是對的、正要拉回來，不能跟著放掉。"""
    import mms_align as M

    true = {i: 10.0 * i + 5 for i in range(9)}

    def run(win):
        at = {i: s + 3 if i == 3 else s for i, s in true.items()}   # 第 3 句跑掉 3 秒
        at = {i: min(max(s, win[i][0]), win[i][2]) if win and i in win else s for i, s in at.items()}
        units = []
        for i, s in at.items():
            end = min(s + 6.0, at.get(i + 1, 999.0))
            score = 0.2 if i == 5 else 0.9 if end - s > 4 else 0.27   # 第 5 句很小聲，自己的分數看不出來
            units += [{"line": i, "start": s + (end - s) * k / 4, "ctc": score} for k in range(4)]
        return units

    units, *_ = M.align_with_hints(run, {**true, 5: true[5] - 7.5}, 120.0)
    got = {u["line"]: u for u in reversed(units)}
    assert abs(got[3]["start"] - true[3]) <= 1.0
    assert got[4]["ctc"] == 0.9 and got[5]["start"] == true[5]


@pytest.mark.parametrize("peak", [0.5, 0.15])   # 小聲的歌也一樣
@pytest.mark.parametrize("shift, lines", [(-2.0, [10, 11, 12, 13]), (3.0, [10, 11, 12, 13]), (-2.0, [6]), (2.0, [6])])   # 後段多了少了幾秒、單句時間打錯
def test_wrong_hints_do_not_pull_only_the_start_of_a_line(peak, shift, lines):
    """線上時間差一兩秒：限制只搬得動句首，後面的字留在原位，整句的平均看不出來。本來對好的不能被拉走。"""
    assert _drift_after_hints(peak, shift, lines) == []


def test_line_start_on_earlier_noise_is_pulled_back():
    """反過來：句首飄到前面很像它的雜音上，線上時間是對的：雜音的分數再高也要拉回來。"""
    assert _drift_after_hints(0.5, 0.0, [], noisy=[4, 9]) == []


def _drift_after_hints(peak, shift, lines, noisy=()):
    """用假的字母機率跑真的 viterbi：14 句、每句 10 個字，回傳句首差 0.6 秒以上的句子。"""
    import mms_align as M

    f, n, k, rng = 0.02, 14, 10, np.random.default_rng(1)
    true, T = {i: 5 + 7.0 * i for i in range(n)}, int(108 / 0.02)
    pr = rng.uniform(0.0001, 0.0005, (T, 29))
    text = {i: rng.permutation(np.arange(1, 27))[:k] for i in range(n)}
    for i in range(n):
        for j, c in enumerate(text[i]):
            at = int((true[i] + j * 0.4) / f)
            pr[at:at + 3, c] = peak * rng.uniform(0.6, 1)
        if i in noisy:
            at = int(true[i] / f)
            pr[at:at + 3, text[i][0]] = 0.002
            pr[at - 70:at - 64, text[i][0]] = 0.85
    pr[:, 0] = 1 - pr[:, 1:28].sum(1)
    em = np.log(pr)
    em[:, 28] = 0.0   # 句和句之間
    em[:, 0] -= M.BLANK_COST
    targets, owner = [28], [None]
    for i in range(n):
        targets += [*text[i], 28]
        owner += [*((i, j) for j in range(k)), None]

    def run(win):
        lo, hi = np.zeros(len(targets), int), np.full(len(targets), T)
        for x, o in enumerate(owner):
            if o and win and o[0] in win:
                w = win[o[0]]
                lo[x], hi[x] = int(w[0] / f), min(T, int(w[2 if o[1] == 0 else 1] / f) + 1)
        got = M.viterbi(em, targets, lo, hi)
        return got and [{"line": o[0], "start": s * f, "ctc": c} for (s, _, c), o in zip(got, owner, strict=True) if o]

    before = M._line_stat(run(None))
    assert [i for i in true if abs(before[i][0] - true[i]) > 0.6] == list(noisy)
    st = M._line_stat(M.align_with_hints(run, {i: t + (shift if i in lines else 0) for i, t in true.items()}, T * f)[0])
    return [i for i in true if abs(st[i][0] - true[i]) > 0.6]


def test_lyrics_tell_how_many_lines_still_need_checking(P, song, app_module):
    """開歌時面板要知道還有幾句沒把握；處理過的不算，清單壞掉不影響讀歌詞。"""
    import mms_align as M

    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "aligned"})
    (song / "lyrics.lrc").write_text("[00:01.00]一\n[00:02.00]二\n", "utf-8")
    c, f = app_module.app.test_client(), song / P.CHECK_FILE
    get = lambda: c.get(f"/api/songs/{SID}/lyrics").get_json().get("check_n")  # noqa: E731
    assert get() is None
    f.write_text(json.dumps({"v": M.CHECK_V, "lines": [{"line": 0, "reasons": ["x"]}, {"line": 1, "reasons": ["x"]}], "texts": ["一", "二"]}), "utf-8")
    assert get() == 2
    c.post(f"/api/songs/{SID}/align/check/resolve", json={"text": "一", "line": 0})
    assert get() == 1 and len(c.get(f"/api/songs/{SID}/align/check").get_json()["lines"]) == 1
    f.write_text("[1]", "utf-8")
    assert get() is None


@pytest.mark.parametrize("notes", [["已自動套用線上歌詞（歌／人，已自動逐字對齊）。"], []])
@pytest.mark.parametrize("source", ["online", "aligned"])
def test_old_automatic_alignment_is_not_a_hint(P, song, notes, source):
    """2.4.4.2 自動對齊過的歌：線上歌詞那一份的時間是以前對出來的，沒有 rough、aligned_at。重新對齊不能拿來當參考。"""
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": source, "align_method": "mms", "notes": notes,
                        "lyrics_online": {"source": "lrclib", "track": "歌", "artist": "人"}})
    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n[00:02.00]第二句\n", "utf-8")
    got = P.align_hints(song, ["第一句", "第二句"])
    assert got == ({} if notes or source == "online" else {0: 1.0, 1: 2.0})
    P.apply_candidate(song, {"synced": "[00:03.00]第一句\n[00:04.00]第二句\n", "track": "歌", "artist": "人"})
    assert P.align_hints(song, ["第一句", "第二句"]) == {0: 3.0, 1: 4.0}   # 換成有時間的就能用


@pytest.mark.parametrize("source", ["online", "import", "whisper"])
def test_alignment_record_left_by_the_original_is_dropped(P, song, app_module, source):
    """原版 2.4.5 對齊後改用線上歌詞、匯入、辨識結果：對齊紀錄和需檢查清單還留著。不能說這份對齊過，時間也要能當參考。
    Fork 自動對齊過的（align_auto）才是真的。"""
    import mms_align as M

    base = {"id": SID, "steps": {}, "lyrics_source": source, "align_method": "mms", "aligned_at": 1.0, "align_check": 1, "import_rough": False}
    text = "[00:03.00]第一句\n"
    for name in ("lyrics.lrc", "lyrics_online.lrc"):
        (song / name).write_text(text, "utf-8")
    (song / P.CHECK_FILE).write_text(json.dumps({"v": M.CHECK_V, "lines": [{"line": 0, "reasons": ["x"]}], "texts": ["第一句"]}), "utf-8")
    get = lambda: app_module.app.test_client().get(f"/api/songs/{SID}/lyrics").get_json()  # noqa: E731
    P.write_meta(song, base)
    got = get()
    assert (got["align_method"], got["aligned_at"], got.get("check_n")) == (None, None, None)
    checks = lambda: app_module.app.test_client().get(f"/api/songs/{SID}/align/check").get_json()["lines"]  # noqa: E731
    assert checks() == []   # 逐字微調也不能標
    assert P.align_hints(song, ["第一句"]) == {0: 3.0}
    P.write_meta(song, {**base, "align_auto": True})
    got = get()
    assert (got["align_method"], got["aligned_at"], got["check_n"], len(checks())) == ("mms", 1.0, 1, 1)
    for auto in (False, True):   # 改一個字之後來源變成手動：原版留下的清單不能又跑出來，fork 自己對齊的照樣留著
        P.write_meta(song, {**base, **({"align_auto": True} if auto else {})})
        (song / P.CHECK_FILE).write_text(json.dumps({"v": M.CHECK_V, "lines": [{"line": 0, "reasons": ["x"]}], "texts": ["第一句"]}), "utf-8")
        assert app_module.app.test_client().put(f"/api/songs/{SID}/lyrics", json={"lrc": f"[00:04.0{int(auto)}]第一句\n"}).status_code == 200
        assert (get().get("check_n"), len(checks())) == ((1, 1) if auto else (None, 0))


@pytest.mark.parametrize(("info", "hints"), [
    ({"track": "歌", "artist": "人"}, {}), ({"track": "歌（現場）", "artist": "人"}, {0: 3.0}), ({"track": None, "artist": None}, {0: 3.0})])
def test_note_about_the_previous_lyrics_does_not_count(P, song, info, hints):
    """舊版自動套用沒有時間的歌詞後，自己改選別的版本時沒有收掉說明：新的那份有時間，要能當參考。"""
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online", "lyrics_online": {"source": "x", **info},
                        "notes": [f"已自動套用線上歌詞（歌／人，{P.ROUGH_HOW}）。"]})
    (song / "lyrics_online.lrc").write_text("[00:03.00]第一句\n", "utf-8")
    assert P.align_hints(song, ["第一句"]) == hints
    assert bool(P.read_meta(song)["lyrics_online"].get("rough")) == (not hints)


def test_skipped_line_inside_the_lyrics_is_listed_for_checking(P, song, monkeypatch):
    """「放一段錄音：喂喂喂」被當成製作名單、沒有對時間：夾在歌詞中間的要列進需檢查。真的製作名單（開頭、結尾）和 [副歌] 不列。"""
    import gpu_worker as G
    import mms_align as M

    lines = ["歌名", "作詞：某", "作曲：某", "第一句", "第二句", "放一段錄音：喂喂喂", "[副歌]", "第三句", "混音：某"]
    P.write_meta(song, {"id": SID, "steps": {}, "separation": "uvr"})
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "ensure_model", lambda *a: None)
    monkeypatch.setattr(G, "call", lambda _n, _d, sung, *a, **k: [
        {"line": i, "pos": 0, "start": 2.0 * i, "ctc": 0.9, "conf": 1.0, "reasons": []} for i, text in enumerate(sung) if text.strip()])
    out, check = P.mms_align_lines(song, lines)
    assert [c["line"] for c in check] == [5] and "製作名單" in check[0]["reasons"][0]
    assert out[4]["t"] < out[5]["t"] < out[7]["t"]
    assert P.mms_align_lines(song, lines, skip=[5])[1] == []   # Claude 說這版沒唱的


def test_hints_of_lines_that_are_not_sung_do_not_limit_the_line_before():
    """「Mixing Engineer: Jack」不唱、不會對：它的線上時間不能拿來當前一句的結尾。"""
    import mms_align as M

    wins, true = [], {i: 10.0 * i + 5 for i in range(8) if i != 4}

    def run(win):
        wins.append(win)
        return [{"line": i, "start": s if win or i != 6 else s + 3, "ctc": 0.9} for i, s in true.items()]

    M.align_with_hints(run, {**true, 4: 36.0}, 120.0)
    assert len(wins) == 2 and 4 not in wins[1] and wins[1][3][1] > 45


def test_imported_times_are_used_when_the_online_lyrics_have_none(P, song):
    """先套用沒有時間的（或另一首的）線上歌詞，再匯入有時間的歌詞檔：參考匯入的。"""
    lines = ["第一句", "第二句"]
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online", "lyrics_online": {"rough": True}})
    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n[00:02.00]第二句\n", "utf-8")
    P.import_lyrics(song, "[00:11.00]第一句\n[00:15.00]第二句\n", {}, "a.lrc")
    assert P.align_hints(song, lines) == {0: 11.0, 1: 15.0}
    P.update_meta(song, lyrics_online={})
    (song / "lyrics_online.lrc").write_text("[00:01.00]別首的\n", "utf-8")
    assert P.align_hints(song, lines) == {0: 11.0, 1: 15.0}
    # 另一首的剛好有一句一樣：還是用匯入的。兩份都對得上大部分時照舊用線上的
    lines = ["oh"] + [f"第{i}句" for i in range(7)]
    P.import_lyrics(song, "".join(f"[00:{10 + i}.00]{x}\n" for i, x in enumerate(lines)), {}, "a.lrc")
    (song / "lyrics_online.lrc").write_text("[00:01.00]oh\n[00:02.00]別首的\n", "utf-8")
    assert P.align_hints(song, lines) == {i: 10.0 + i for i in range(8)}
    (song / "lyrics_online.lrc").write_text("".join(f"[00:{30 + i}.00]{x}\n" for i, x in enumerate(lines[:7])), "utf-8")
    assert P.align_hints(song, lines) == {i: 30.0 + i for i in range(7)}


@pytest.mark.parametrize("how", ["ROUGH_HOW", "OLD_ROUGH_HOW"])
def test_opening_an_old_song_does_not_turn_estimated_times_into_hints(P, song, app_module, how):
    """舊版只在說明裡寫線上歌詞的時間是估的，打開歌就會收掉說明：之後還是不能當參考。"""
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online", "lyrics_online": {"source": "x"},
                        "notes": [f"已自動套用線上歌詞（歌／人，{getattr(P, how)}）。"]})
    (song / "lyrics_online.lrc").write_text("[00:03.00]第一句\n", "utf-8")
    assert app_module.app.test_client().get(f"/api/songs/{SID}").status_code == 200
    assert P.read_meta(song)["notes"] == [] and P.align_hints(song, ["第一句"]) == {}


@pytest.mark.parametrize("how", ["ROUGH_HOW", "OLD_ROUGH_HOW"])
def test_estimated_times_stay_marked_when_other_code_drops_the_note(P, song, how):
    """不是打開歌、是重新處理時把「歌詞」的說明換掉：一樣要記得時間是估的。換上另一份有時間的線上歌詞就不算了。"""
    old = {"id": SID, "steps": {}, "lyrics_source": "online", "lyrics_online": {"source": "x"},
           "notes": [f"已自動套用線上歌詞（歌／人，{getattr(P, how)}）。"]}
    P.write_meta(song, old)
    (song / "lyrics_online.lrc").write_text("[00:03.00]第一句\n", "utf-8")
    P._lyrics_note(song, None)
    assert P.read_meta(song)["notes"] == [] and P.align_hints(song, ["第一句"]) == {}
    P.write_meta(song, old)
    P.apply_candidate(song, {"synced": "[00:04.00]第一句\n[00:08.00]第二句"})
    P.dismiss_notes(song)
    assert not P.read_meta(song)["lyrics_online"].get("rough") and list(P.align_hints(song, ["第一句"])) == [0]


@pytest.mark.parametrize("credit", ["Mixing Engineer: José", "母帶工程師：René"])
def test_accents_in_credits_do_not_block_alignment(P, _no_mms_align, credit):
    """製作名單不會唱，本來就會跳過：名字有重音字母，不能讓整首都不對齊。歌詞本身有的照舊不能。"""
    assert P._sung(["我愛你", credit], {}) == ["我愛你", " " * len(credit)]
    can_align = _no_mms_align   # 沒換掉的那個
    same = ["鋼琴：José", "鋼琴：René", "鋼琴：Iván"]   # 三行以上開頭一樣：不是歌手名
    assert P._sung(["我愛你", *same], {})[1:] == [" " * len(x) for x in same]
    assert can_align(P._sung(["我愛你", credit], {})) and not can_align(P._sung(["canción"], {}))


@pytest.mark.parametrize("how", ["apply", "import", "use"])
def test_undo_after_replacing_an_alignment_brings_its_record_back(app_module, P, song, how):
    """對齊好之後換成別份再按「復原」：歌詞就是對齊的那份，來源、對齊紀錄和需檢查清單也要一起回來，不能變成手動編輯。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    old, new = "[00:01.00]舊的一句\n", "[00:02.00]對齊好的一句\n"
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "manual"})
    (song / "lyrics.lrc").write_text(old, "utf-8")
    (song / "lyrics_auto.lrc").write_text("[00:01.00]辨識的\n", "utf-8")
    r = {"lrc": new, "source": "aligned", "fields": {"align_method": "mms", "align_check": 1, "aligned_at": 1000.5},
         "check": [{"line": 0, "reasons": ["x"]}], "lines": ["對齊好的一句"]}
    P.mutate_meta(song, lambda m: P.save_aligned(song, m, r, old) and False)
    record = lambda: {k: c.get(url).get_json().get(k) for k in ("lrc", "source", "align_method", "aligned_at", "check_n")}  # noqa: E731
    was = record()
    assert was["source"] == "aligned" and was["check_n"] == 1
    if how == "apply":
        P.apply_candidate(song, {"synced": "[00:03.00]別的\n[00:05.00]另一句\n", "track": "歌", "artist": "人"})
    elif how == "import":
        P.import_lyrics(song, "[00:03.00]別的", {}, "a.lrc")
    else:
        assert c.post(f"{url}/use", json={"which": "auto"}).status_code == 200
    now = record()
    assert now["source"] in ("online", "import", "whisper") and now["align_method"] is None and now["check_n"] is None
    saves = P.MANUAL_SAVES.get(SID, 0)
    assert c.put(url, json={"lrc": new, "manual": True}).status_code == 200
    assert record() == was and P.MANUAL_SAVES[SID] == saves + 1 and not (song / P.ALIGNED_FILE).exists()
    assert c.put(url, json={"lrc": new, "manual": True, "retry": True}).status_code == 200   # 存到了但回應沒收到，又送一次
    assert record() == was and not (song / P.ALIGNED_FILE).exists()


def test_undo_with_a_broken_kept_alignment_is_saved_as_a_manual_edit(app_module, P, song):
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "import"})
    (song / "lyrics.lrc").write_text("[00:01.00]甲\n", "utf-8")
    (song / P.ALIGNED_FILE).write_text(json.dumps({"lrc": "[00:02.00]乙\n", "source": "x"}), "utf-8")
    assert c.put(url, json={"lrc": "[00:02.00]乙\n", "manual": True}).status_code == 200
    got = c.get(url).get_json()
    assert (got["lrc"], got["source"]) == ("[00:02.00]乙\n", "manual")


@pytest.mark.parametrize(("source", "left"), [("online", None), ("import", None), ("manual", 1)])
def test_check_list_of_replaced_lyrics_is_dropped(app_module, P, song, source, left):
    """自動對齊過的線上歌詞、匯入的，被手動的整份蓋掉：需檢查清單不是這一份的。本來就是自己改的就留著。"""
    import mms_align as M

    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": source, "align_method": "mms", "aligned_at": 1.0, "align_auto": True})
    (song / "lyrics.lrc").write_text("[00:01.00]甲\n", "utf-8")
    (song / P.CHECK_FILE).write_text(json.dumps({"v": M.CHECK_V, "lines": [{"line": 0, "reasons": ["x"]}], "texts": ["甲"]}), "utf-8")
    assert c.get(url).get_json()["check_n"] == 1
    assert c.put(url, json={"lrc": "[00:02.00]乙\n", "manual": True}).status_code == 200
    got = c.get(url).get_json()
    assert (got["align_method"], got["aligned_at"]) == (("mms", 1.0) if left else (None, None))
    assert len(c.get(f"/api/songs/{SID}/align/check").get_json()["lines"]) == (left or 0)
    assert "check_n" not in got   # 標的那句已經不在歌詞裡：沒有要檢查的
    if left:   # 改回來就又算
        assert c.put(url, json={"lrc": "[00:03.00]甲\n"}).status_code == 200
        assert c.get(url).get_json()["check_n"] == 1


@pytest.mark.parametrize(("lines", "texts", "now", "want"), [c[1:] for c in json.loads((Path(__file__).parent / "flag_cases.json").read_text("utf-8"))])
def test_check_count_only_has_lines_still_in_the_lyrics(lines, texts, now, want):
    """面板寫還有幾句沒把握，要和逐字微調標出來的一樣（frontend/scripts/check-fine-tune.mts 用同一份案例）。"""
    import mms_align as M

    assert M.flags_left([{"line": i} for i in lines], texts, now) == len(want)


def _hold_two(P, song):
    """目前是對齊結果甲，另外留著對齊結果乙。"""
    a, b = ({"lrc": f"[00:0{n}.00]{t}\n", "source": s, "fields": {"align_method": "mms", "align_check": 1, "aligned_at": float(n)},
             "check": [{"line": 0, "reasons": ["x"]}], "lines": [t]} for n, t, s in ((1, "甲", "claude"), (2, "乙", "aligned")))
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "manual"})
    P.mutate_meta(song, lambda m: P.write_aligned(song, m, a) and False)
    P.hold_aligned(song, b)
    return a["lrc"], b["lrc"]


def test_undo_after_using_the_other_alignment_swaps_them_back(app_module, P, song):
    """兩份對齊結果：改用乙再按「復原」，甲的來源和清單都要回來，乙還留著、可以再換。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    a, b = _hold_two(P, song)
    record = lambda: {k: c.get(url).get_json().get(k) for k in ("lrc", "source", "aligned_at", "check_n", "aligned")}  # noqa: E731
    was = record()
    assert was["source"] == "claude" and was["check_n"] == 1
    assert c.post(f"{url}/use", json={"which": "aligned"}).get_json()["lrc"] == b
    assert c.put(url, json={"lrc": a, "manual": True, "clear_check": True}).status_code == 200   # 畫面按「復原」送的
    assert record() == was and P.is_held(song, b)


@pytest.mark.parametrize("back", ["undo", "use"])
def test_aligning_again_keeps_the_untouched_paid_result(app_module, P, song, back):
    """Claude 對齊好、還沒動過就再按本機對齊：Claude 那份要留著；「復原」和「改用對齊結果」都換得回它的來源、對齊紀錄和清單。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    a, _ = _hold_two(P, song)
    P.drop_aligned(song)
    record = lambda: {k: c.get(url).get_json().get(k) for k in ("lrc", "source", "align_method", "aligned_at", "check_n")}  # noqa: E731
    was, saved = record(), []
    new = {"lrc": "[00:04.00]甲\n", "source": "aligned", "fields": {"align_method": "mms", "aligned_at": 4.0}, "check": [], "lines": ["甲"]}
    P.mutate_meta(song, lambda m: saved.append(P.save_aligned(song, m, new, a)) and False)
    got = c.get(url).get_json()
    assert saved == [True] and (got["lrc"], got["source"], got["aligned"]) == (new["lrc"], "aligned", True)
    if back == "undo":
        assert c.put(url, json={"lrc": a, "manual": True, "clear_check": True}).status_code == 200
    else:
        assert c.post(f"{url}/use", json={"which": "aligned"}).status_code == 200
    assert record() == was and was["source"] == "claude" and P.is_held(song, new["lrc"])


@pytest.mark.parametrize("where", ["again", "two windows"])
def test_same_alignment_twice_keeps_the_paid_result(app_module, P, song, where):
    """本機對齊連按兩次、或兩個視窗各按一次，第二次的結果一樣：留著的 Claude 那份不能被收走，也不能說期間改過。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    a, _ = _hold_two(P, song)
    P.drop_aligned(song)
    new = {"lrc": "[00:04.00]甲\n", "source": "aligned", "fields": {"align_method": "mms", "aligned_at": 4.0}, "check": [], "lines": ["甲"]}
    saved = []
    for before in (a, new["lrc"] if where == "again" else a):
        P.mutate_meta(song, lambda m, before=before: saved.append(P.save_aligned(song, m, new, before)) and False)
    assert saved == [True, True] and P.is_held(song, a)
    assert c.post(f"{url}/use", json={"which": "aligned"}).status_code == 200
    got = c.get(url).get_json()
    assert (got["lrc"], got["source"], got["check_n"]) == (a, "claude", 1)


@pytest.mark.parametrize("name", ["lyrics_online.lrc", "lyrics.lrc"])
def test_online_lyrics_that_cannot_be_saved_keep_the_alignment(P, song, monkeypatch, name):
    """付費對齊好的歌套用線上歌詞，兩個檔案有一個寫不進去：歌詞、來源、清單、留著的那份、線上歌詞那一份都要和原本一樣。"""
    _hold_two(P, song)
    (song / "lyrics_online.lrc").write_text("[00:09.00]原本的\n", "utf-8")
    files = ("lyrics.lrc", "lyrics_online.lrc", P.CHECK_FILE, P.ALIGNED_FILE)
    look = lambda: ([json.loads(t) if n.endswith("json") else t for n in files for t in [(song / n).read_text("utf-8")]], P.read_meta(song))  # noqa: E731
    was, real = look(), P.atomic_write_text

    def write(p, text, **k):
        if p.name == name and "別的" in text:
            raise PermissionError("檔案被佔用")
        real(p, text, **k)

    monkeypatch.setattr(P, "atomic_write_text", write)
    with pytest.raises(PermissionError):
        P.apply_candidate(song, {"synced": "[00:03.00]別的\n[00:05.00]另一句\n", "track": "歌", "artist": "人"})
    assert look() == was


def test_old_automatic_alignment_is_not_a_hint_after_switching_away(app_module, P, song):
    """2.4.4.2 自動對齊過的線上歌詞沒有記 rough：切到辨識結果再切回來，對齊紀錄清掉了，還是不能當參考。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics/use"
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online", "align_method": "mms",
                        "lyrics_online": {"source": "lrclib", "track": "歌", "artist": "人"}})
    for name in ("lyrics.lrc", "lyrics_online.lrc", "lyrics_auto.lrc"):
        (song / name).write_text("[00:01.00]第一句\n[00:02.00]第二句\n", "utf-8")
    for which in ("auto", "online"):
        assert c.post(url, json={"which": which}).status_code == 200
        assert P.align_hints(song, ["第一句", "第二句"]) == {}, which


@pytest.mark.parametrize("auto", [False, True])
def test_local_alignment_records_when_it_was_done(P, song, monkeypatch, tmp_path, auto):
    import gpu_worker as G
    import mms_align as M

    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online"})
    (song / "lyrics.lrc").write_text("[00:09.00]第一句\n", "utf-8")
    (tmp_path / "model.pt").write_bytes(b"x")
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "ensure_model", lambda *a: None)
    monkeypatch.setattr(M, "model_file", lambda models: tmp_path / "model.pt")
    monkeypatch.setattr(G, "call", lambda *a, **k: [{"line": 0, "pos": 0, "start": 1.0, "ctc": 0.9, "conf": 1.0, "reasons": []}])
    t0 = time.time()
    P.local_align_job(SID, ["第一句"], only_if=P._read_lyrics(song) if auto else None)(lambda *a: None)
    m = P.read_meta(song)
    assert m["aligned_at"] >= t0 and m.get("align_auto", False) == auto


def test_line_nobody_can_hear_is_put_at_its_online_time():
    """怎麼放都聽不清楚的句子：第二次只准在線上時間前後 0.3 秒內。"""
    import mms_align as M

    true, wins = {i: 10.0 * i + 5 for i in range(8)}, []

    def run(win):
        wins.append(win)
        at = {i: 60.0 if i == 5 else s for i, s in true.items()}
        at = {i: min(max(s, win[i][0]), win[i][2]) if win else s for i, s in at.items()}
        return [{"line": i, "start": s + k, "ctc": 0.05 if i == 5 else 0.9} for i, s in at.items() for k in range(3)]

    units, _, _ = M.align_with_hints(run, true, 120.0)
    start = {u["line"]: u["start"] for u in reversed(units)}
    assert [abs(w[5][2] - true[5]) for w in wins[1:]] == pytest.approx([1.0, 0.3])
    assert wins[-1][4][2] - true[4] == pytest.approx(1.0) and abs(start[5] - true[5]) <= 0.31


def test_limited_alignment_uses_the_reading_that_scored_best(monkeypatch, tmp_path):
    """有假名的歌日文讀音分數高：照線上時間限制範圍再對一次時，也要用日文讀音。"""
    import types

    import mms_align as M

    calls = []

    def force_align(*a, readings=None, windows=None, **k):
        calls.append((readings is not None, windows is not None))
        return [{"line": i, "pos": 0, "text": "字", "start": 10.0 * i + (5 if i == 3 and not windows else 0), "end": 10.0 * i + 6, "nlet": 2,
                 "ctc": 0.9 if readings else 0.5, "conf": 1.0, "reasons": []} for i in range(8)]

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "refine", "cost_in_silence"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "load_vocal", lambda *a: np.zeros(M.SR * 100, np.float32))
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (None, 0.02))
    monkeypatch.setattr(M, "_taiwanese", lambda: None)
    monkeypatch.setattr(M, "force_align", force_align)
    M.align(tmp_path, [f"第{i}句の" for i in range(8)], tmp_path, [], furigana=lambda t: None, hints={i: 10.0 * i for i in range(8)})
    assert calls == [(False, False), (True, False), (True, True)]


def test_alignment_windows_are_kept(monkeypatch, tmp_path):
    """限制範圍時，聲音再像也不能放到範圍外；第一個字另外有「開頭最晚」。互相矛盾時回傳 None。"""
    import types

    import mms_align as M

    for name in ("torch", "torchaudio", "torchaudio.functional"):
        monkeypatch.setitem(sys.modules, name, types.SimpleNamespace())
    sys.modules["torchaudio"].functional = sys.modules["torchaudio.functional"]
    monkeypatch.setattr(M, "_load_model", lambda *a: (None, {"*": 2, "a": 1}))
    monkeypatch.setattr(M, "_romanize", lambda us: ["a"] * len(us))
    em = np.log(np.full((200, 3), 0.1, np.float32))   # 4 秒
    em[:, 0] = np.log(0.5)
    em[[10, 90, 95, 150], 1] = 0.0   # 0.2、1.8、1.9、3 秒最像
    align = lambda w: M.force_align(em, 0.02, ["愛愛", "愛"], tmp_path, "cpu", windows=w)   # noqa: E731
    a, b, c = align({0: (1.0, 2.0, 1.5)})
    assert 1.0 <= a["start"] <= 1.52 and a["start"] < b["start"] <= 2.0 and c["line"] == 1 and c["start"] > b["start"]
    assert align({0: (1.0, 2.0, 1.5), 1: (0.0, 0.5, 0.5)}) is None


@pytest.mark.parametrize("source", ["aligned", "claude", "import", "whisper"])
def test_saving_unchanged_lyrics_is_not_a_manual_edit(app_module, P, song, source):
    """沒改就按「儲存歌詞」：對齊紀錄、匯入的時間照舊；真的改了才算手動編輯。辨識結果存過就是使用者確認過的。"""
    c, url, text = app_module.app.test_client(), f"/api/songs/{SID}/lyrics", "[00:01.00]甲\n"
    aligned = {"align_method": "mms", "aligned_at": 1.0} if source in ("aligned", "claude") else {}
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": source, **aligned})
    (song / "lyrics.lrc").write_text(text, "utf-8")
    saves = P.MANUAL_SAVES.get(SID, 0)
    assert c.put(url, json={"lrc": text, "expect": text}).status_code == 200
    assert P.read_meta(song)["lyrics_source"] == ("manual" if source == "whisper" else source)
    assert P.MANUAL_SAVES[SID] == saves + 1
    assert c.put(url, json={"lrc": "[00:02.00]甲\n", "expect": text}).status_code == 200
    assert P.read_meta(song)["lyrics_source"] == "manual"


@pytest.mark.parametrize("undo", ["clear_check", "manual"])
@pytest.mark.parametrize("source", ["aligned", "import"])
def test_undo_to_identical_lyrics_still_changes_the_source(app_module, P, song, source, undo):
    """退回對齊前、換來源前的歌詞，剛好和現在的一字不差：還是要算手動編輯，「需檢查」清單和對齊紀錄都不是這一份的。"""
    import mms_align as M

    c, url, text = app_module.app.test_client(), f"/api/songs/{SID}/lyrics", "[00:01.00]甲\n"
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": source, "align_method": "mms", "aligned_at": 1.0, "align_auto": True})
    (song / "lyrics.lrc").write_text(text, "utf-8")
    (song / P.CHECK_FILE).write_text(json.dumps({"v": M.CHECK_V, "lines": [{"line": 0, "reasons": ["x"]}], "texts": ["甲"]}), "utf-8")
    assert c.get(url).get_json()["check_n"] == 1
    assert c.put(url, json={"lrc": text, undo: True}).status_code == 200
    got = c.get(url).get_json()
    assert (got["source"], got.get("check_n"), got["align_method"]) == ("manual", None, None)


@pytest.mark.parametrize("how", ["aligned", "auto", "save", "import", "apply", "use"])
def test_notes_asking_for_lyrics_go_away_once_there_are_lyrics(app_module, P, song, how):
    """找不到歌詞時寫的說明，之後貼歌詞對齊（自動對齊的 source 是 None）、存檔、匯入、套用線上歌詞：不能還叫人去找歌詞。別的說明留著。"""
    keep = ["已自動套用線上歌詞（歌／人）。", "別的"]
    P.write_meta(song, {"id": SID, "steps": {}, "notes": [
        "歌詞辨識沒有完成：x。可以在練唱畫面貼上歌詞。", "已停止辨識歌詞。可以在練唱畫面貼上或搜尋歌詞。",
        "自動辨識的歌詞不夠準確（重複），已先留白。", *keep]})
    P.find_and_store_candidates(song, {}, apply_first=True, pre=([], {}))
    assert any("沒有找到相符的線上歌詞" in x for x in P.read_meta(song)["notes"])
    P.update_meta(song, notes=[*P.read_meta(song)["notes"], "線上歌詞搜尋失敗（x）。可以再試一次。", keep[0]])   # 搜尋會先收掉和線上歌詞有關的
    text = "[00:01.00]甲\n"
    if how in ("aligned", "auto"):
        P.mutate_meta(song, lambda m: P.write_aligned(song, m, {"lrc": text, "source": "aligned" if how == "aligned" else None,
                                                                "fields": {"align_method": "mms"}, "check": [], "lines": ["甲"]}) and False)
    elif how == "save":
        assert app_module.app.test_client().put(f"/api/songs/{SID}/lyrics", json={"lrc": text}).status_code == 200
    elif how == "import":
        P.import_lyrics(song, text, {}, "a.lrc")
    elif how == "use":
        (song / "lyrics_auto.lrc").write_text(text, "utf-8")
        assert app_module.app.test_client().post(f"/api/songs/{SID}/lyrics/use", json={"which": "auto"}).status_code == 200
    else:
        P.apply_candidate(song, {"synced": text, "duration": None})
    assert sorted(P.read_meta(song)["notes"]) == sorted(keep)


@pytest.mark.parametrize("fails", [True, False])
def test_background_search_does_not_ask_for_lyrics_that_are_already_there(app_module, P, song, monkeypatch, fails):
    """在背景搜尋的時候使用者自己貼好了歌詞：搜尋失敗、找不到，都不能又寫說明叫人去找歌詞。沒有歌詞時照寫。"""
    c, pasted = app_module.app.test_client(), [False]
    save = lambda: pasted[0] and c.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]甲\n"})  # noqa: E731

    def fetch(meta):
        if fails:
            save()
            raise OSError("timed out")
        return [], {}

    real = P._lyrics_note
    monkeypatch.setattr(P, "fetch_candidates", fetch)
    monkeypatch.setattr(P, "_lyrics_note", lambda d, note: (save(), real(d, note)))   # 檢查過「還沒有歌詞」之後才存進來的
    monkeypatch.setattr(P, "_LYRICS_POOL", type("Pool", (), {"submit": staticmethod(lambda fn: fn())}))
    P.write_meta(song, {"id": SID, "steps": {}, "notes": []})
    P.search_lyrics_later(song, {}, apply_first=True)
    assert len(P.read_meta(song)["notes"]) == 1
    P.write_meta(song, {"id": SID, "steps": {}, "notes": []})
    pasted[0] = True
    P.search_lyrics_later(song, {}, apply_first=True)
    assert P.read_meta(song)["notes"] == []


@pytest.mark.parametrize("err", [ValueError("壞了"), None])
def test_stopped_recognition_does_not_ask_for_lyrics_that_are_already_there(P, song, monkeypatch, err):
    """已經有歌詞的歌重新辨識，失敗或按停止：歌詞沒有動，說明要這樣寫，不能叫人去貼歌詞。"""
    def step(d, cfg, report):
        raise err or P.JobCancelled("已取消")

    monkeypatch.setattr(P, "step_lyrics", step)
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: None)
    for lrc, want in (("[00:01.00]甲\n", "目前的歌詞沒有變"), ("", "貼上")):
        P.write_meta(song, {"id": SID, "steps": {"import": True}, "notes": []})
        (song / "lyrics.lrc").write_text(lrc, "utf-8")
        try:
            P.process_song(SID, ["lyrics"])(lambda *a, **k: None)
        except P.JobCancelled:
            assert err is None
        (note,) = P.read_meta(song)["notes"]
        assert want in note and ("貼上" in note) == (not lrc)


def test_lyrics_are_read_as_one_version(app_module, P, song, monkeypatch):
    """讀歌詞的途中別的視窗換了一份：歌詞、來源、對齊紀錄、需檢查的句數要是同一份的。"""
    from leihu.web import lyrics
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    _hold_two(P, song)
    look = lambda: {k: c.get(url).get_json().get(k) for k in ("lrc", "source", "align_method", "check_n")}  # noqa: E731
    was, real, ts = look(), lyrics._check_list, []

    def check(d):
        r = real(d)
        if not ts:
            ts.append(threading.Thread(target=P.import_lyrics, args=(song, "[00:03.00]丙\n", {}, "a.lrc")))
            ts[0].start()
            ts[0].join(0.5)
        return r

    monkeypatch.setattr(lyrics, "_check_list", check)
    got = c.get(url).get_json()
    ts[0].join(10)
    assert {k: got.get(k) for k in was} == was
    assert look()["source"] == "import"


def test_online_lyrics_of_a_failed_apply_are_not_used_by_another_window(app_module, P, song, monkeypatch):
    """視窗一套用線上歌詞失敗、檔案換回原本的；視窗二剛好在中間按「改用線上歌詞」：要拿到換回來的那份。"""
    c, real, ts, got = app_module.app.test_client(), P.atomic_write_text, [], []
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "manual"})
    (song / "lyrics.lrc").write_text("[00:01.00]現在的\n", "utf-8")
    (song / "lyrics_online.lrc").write_text("[00:09.00]原本的\n", "utf-8")

    def write(p, text, **k):
        if p.name == "lyrics.lrc" and "別的" in text and not ts:
            ts.append(threading.Thread(target=lambda: got.append(c.post(f"/api/songs/{SID}/lyrics/use", json={"which": "online"}).get_json())))
            ts[0].start()
            ts[0].join(0.5)
            raise PermissionError("檔案被佔用")
        real(p, text, **k)

    monkeypatch.setattr(P, "atomic_write_text", write)
    with pytest.raises(PermissionError):
        P.apply_candidate(song, {"synced": "[00:03.00]別的\n", "track": "歌", "artist": "人"})
    ts[0].join(10)
    assert got[0]["lrc"] == (song / "lyrics.lrc").read_text("utf-8") == "[00:09.00]原本的\n"


def test_clearing_the_lyrics_drops_the_check_list(app_module, P, song):
    """歌詞清空：對齊紀錄和「需檢查」清單都是上一份的，之後貼別份歌詞不能又標出來。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    _hold_two(P, song)
    assert c.get(url).get_json()["check_n"] == 1
    for lrc in ("", "[00:03.00]丙\n"):
        assert c.put(url, json={"lrc": lrc}).status_code == 200
        got = c.get(url).get_json()
        assert (got.get("check_n"), got["align_method"]) == (None, None) and not (song / P.CHECK_FILE).exists()
    assert "align_check" not in P.read_meta(song)


def test_old_check_list_is_filtered_before_it_is_put_aside(app_module, P, song):
    """2.4.3 對齊的清單標準比較嚴：換掉歌詞再「改用對齊結果」，已經不算的句子不能又標出來。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    P.write_meta(song, {"id": SID, "steps": {"lyrics": True}, "lyrics_source": "aligned", "align_method": "mms", "aligned_at": 1.0})
    (song / "lyrics.lrc").write_text("[00:01.00]甲\n[00:02.00]乙\n", "utf-8")
    (song / P.CHECK_FILE).write_text(json.dumps({"lines": [{"line": 0, "reasons": ["長音"]}, {"line": 1, "reasons": ["和線上歌詞的時間差很多"]}],
                                                 "texts": ["甲", "乙"]}), "utf-8")
    assert c.get(url).get_json()["check_n"] == 1
    assert c.put(url, json={"lrc": "[00:03.00]別的\n", "manual": True}).status_code == 200
    assert c.post(f"{url}/use", json={"which": "aligned"}).status_code == 200
    assert [x["line"] for x in c.get(f"/api/songs/{SID}/align/check").get_json()["lines"]] == [1]


@pytest.mark.parametrize("how", ["apply", "import", "use"])
def test_replacing_lyrics_is_all_or_nothing_when_the_song_data_cannot_be_saved(app_module, P, song, monkeypatch, how):
    """歌詞檔換好了、最後存歌曲資料時失敗：歌詞、線上歌詞、來源、對齊紀錄、清單、留著的那份都要和原本一樣，不能新歌詞配舊紀錄。"""
    c, url = app_module.app.test_client(), f"/api/songs/{SID}/lyrics"
    _hold_two(P, song)
    for name in ("lyrics_online.lrc", "lyrics_auto.lrc"):
        (song / name).write_text("[00:09.00]原本的\n", "utf-8")
    files = ("lyrics.lrc", "lyrics_online.lrc", P.CHECK_FILE, P.ALIGNED_FILE)
    look = lambda: ([json.loads(t) if n.endswith("json") else t for n in files for t in [(song / n).read_text("utf-8")]], P.read_meta(song))  # noqa: E731
    was, real, count = look(), P.atomic_write_text, [2]   # 第一次是先把來源記成手動

    def write(p, text, **k):
        if p.name == "meta.json":
            count[0] -= 1
            if count[0] == 0:
                raise PermissionError("檔案被佔用")
        real(p, text, **k)

    monkeypatch.setattr(P, "atomic_write_text", write)
    if how == "apply":
        with pytest.raises(PermissionError):
            P.apply_candidate(song, {"synced": "[00:03.00]別的\n[00:05.00]另一句\n", "track": "歌", "artist": "人"})
    elif how == "import":
        with pytest.raises(PermissionError):
            P.import_lyrics(song, "[00:03.00]別的", {}, "a.lrc")
    else:
        assert c.post(f"{url}/use", json={"which": "online"}).status_code == 500
    assert count[0] <= 0 and look() == was


@pytest.mark.parametrize("how", ["apply", "import"])
def test_first_lyrics_leave_nothing_behind_when_the_song_data_cannot_be_saved(P, song, monkeypatch, how):
    """原本沒有歌詞的歌，套用、匯入到最後存歌曲資料失敗：不能留下歌詞檔，也不能記成有歌詞。"""
    P.write_meta(song, {"id": SID, "steps": {}})
    (song / "lyrics.lrc").unlink(missing_ok=True)
    real, count, seen = P.atomic_write_text, [2], []

    def write(p, text, **k):
        if p.name == "meta.json":
            count[0] -= 1
            if count[0] == 0:
                seen.append((song / "lyrics.lrc").exists())
                raise PermissionError("檔案被佔用")
        real(p, text, **k)

    monkeypatch.setattr(P, "atomic_write_text", write)
    with pytest.raises(PermissionError):
        if how == "apply":
            P.apply_candidate(song, {"synced": "[00:03.00]別的\n[00:05.00]另一句\n", "track": "歌", "artist": "人"})
        else:
            P.import_lyrics(song, "[00:03.00]別的", {}, "a.lrc")
    assert seen == [True]   # 歌詞檔寫好之後才失敗
    assert not (song / "lyrics.lrc").exists() and not (song / "lyrics_online.lrc").exists()
    meta = P.read_meta(song)
    assert meta["steps"] == {} and "lyrics_source" not in meta


def test_hints_are_not_taken_from_lyrics_swapped_in_meanwhile(P, song, monkeypatch):
    """對齊正在讀參考時間時，別的視窗換成沒有時間的歌詞（時間是估的）：估的不能當參考。"""
    P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online"})
    for name in ("lyrics.lrc", "lyrics_online.lrc"):
        (song / name).write_text("[00:01.00]第一句\n[00:02.00]第二句\n", "utf-8")
    real, ts = P.read_meta, []

    def swap():
        (song / "lyrics_online.lrc").write_text("[00:07.00]第一句\n[00:08.00]第二句\n", "utf-8")
        P.write_meta(song, {"id": SID, "steps": {}, "lyrics_source": "online", "lyrics_online": {"rough": True}})

    def read(d):
        meta = real(d)
        if not ts:
            ts.append(threading.Thread(target=lambda: P.mutate_meta(song, lambda m: swap() or False)))
            ts[0].start()
            ts[0].join(0.5)
        return meta

    monkeypatch.setattr(P, "read_meta", read)
    assert P.align_hints(song, ["第一句", "第二句"]) == {0: 1.0, 1: 2.0}
    ts[0].join(10)
    assert P.align_hints(song, ["第一句", "第二句"]) == {}
