"""上游 2.4.5 移植：沒有歌詞可以參考時用聲音判斷主唱在不在合音軌、響度重算、對齊提醒、本機對齊的線上時間參考。"""

from __future__ import annotations

import json
import shutil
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
