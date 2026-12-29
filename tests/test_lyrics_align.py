"""review-refactor-dimensions.md T7：線上歌詞的挑選與對時（lyrics_search、voice_align）與批次匯入的純邏輯（batch_import）。

不連網、不跑音高辨識：pitch.json 直接用合成的（每格 0.125 秒，二進位小數，時間算得精確），
「有在唱」的段落是已知的 ONS；歌詞時間軸從 ONS 平移、縮放得出，預期的位移與分數都能算出來。
"""

from __future__ import annotations

import json
import shutil

import pytest

SID = "lyralign01"
HOP = 0.125
ONS = [10.0, 13.5, 19.0, 21.0, 27.0, 31.5]   # 開口位置；每段唱 1.5 秒，相鄰兩段之間隔超過 0.35 秒（不會被合併）
PHRASES = [(a, a + 1.5) for a in ONS]


def _write_pitch(d, phrases, notes=(), total=60.0):
    midi = [None] * int(total / HOP)
    for a, b in phrases:
        for i in range(int(a / HOP), int(b / HOP)):
            midi[i] = 60
    (d / "pitch.json").write_text(json.dumps({"hop": HOP, "midi": midi, "notes": [[n, 0.5, 60] for n in notes]}), "utf-8")


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "晴天 周杰倫", "duration": 40.0,
                                             "steps": {"import": True}, "lyrics_recognized": False}), "utf-8")
    _write_pitch(d, PHRASES)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _lrc(P, times, text="第%d句"):
    return P.to_lrc([{"t": t, "text": text % i} for i, t in enumerate(times)])


def _times(P, lrc):
    return [ln["t"] for ln in P.parse_lrc(lrc) if ln["t"] is not None]


# ---------------------------------------------------------------- voice_phrases（對歌聲位置的基礎）


def test_voice_phrases_merge_close_and_drop_short(P, song):
    _write_pitch(song, [(10.0, 11.5), (11.75, 13.0), (20.0, 20.25), (30.0, 31.0)])
    assert P.voice_phrases(song) == [(10.0, 13.0), (30.0, 31.0)]   # 間隔 0.25 < 0.35 合併；0.25 秒 < 0.3 的雜音丟掉


# ---------------------------------------------------------------- voice_fit


def test_voice_fit_finds_global_shift(P, song):
    sc, off = P.voice_fit([t - 5 for t in ONS], song)   # 歌詞整體早了 5 秒（細找的格子是 0.02 秒，誤差在 0.02 以內）
    assert sc == 1.0 and off == pytest.approx(5.0, abs=0.02)
    sc, off = P.voice_fit([t + 8 for t in ONS], song)
    assert sc == 1.0 and off == pytest.approx(-8.0, abs=0.02)


def test_voice_fit_none_when_already_aligned(P, song):
    assert P.voice_fit(ONS, song) is None
    assert P.voice_fit([t + 0.1 for t in ONS], song) is None   # 只差 0.1 秒：改善不到門檻，不亂移


def test_voice_fit_needs_onsets_and_times(P, song):
    assert P.voice_fit([], song) is None
    _write_pitch(song, [(10.0, 11.5)])
    assert P.voice_fit([5.0, 8.0, 9.0], song) is None   # 只有一段開口：沒辦法比對
    (song / "pitch.json").unlink()
    assert P.voice_fit([5.0, 8.0, 9.0], song) is None     # 沒有 pitch.json、也沒有主唱分軌：沒有開口資料


def test_voice_fit_scales_when_durations_differ(P, song):
    times = [(t - 3) / 1.1 for t in ONS]   # 網站版本比這首歌短 10%，前奏也短 3 秒
    sc, off = P.voice_fit(times, song, cand_dur=200, dur=220)
    assert sc == pytest.approx(1.1) and off == pytest.approx(3.0, abs=0.03)
    half = [(t - 3) / 2 for t in ONS]   # 這份時間軸剛好是 2 倍速：長度差超過 1.25 倍，不當成同一版本、不縮放
    r = P.voice_fit(half, song, cand_dur=200, dur=400)
    assert r is None or r[0] == 1.0


def test_voice_fit_one_phrase_is_not_enough(P, song):
    _write_pitch(song, [(10.0, 11.5)])
    assert P.voice_fit([3.0, 3.1, 50.0, 70.0], song) is None   # 只有一個開口位置：兩句剛好對上也不能算有依據


def test_voice_fit_corrects_small_but_consistent_lag(P, song):
    sc, off = P.voice_fit([t + 0.4 for t in ONS], song)   # 每句都慢 0.4 秒（高斯寬 0.3 秒時，改善很明顯）
    assert sc == 1.0 and off == pytest.approx(-0.4, abs=0.02)


def test_voice_fit_ignores_tiny_offsets_even_with_many_lines(P, song):
    ons = [10 + 3 * i + 0.75 * (i % 2) for i in range(12)]
    _write_pitch(song, [(a, a + 1.5) for a in ons])
    assert P.voice_fit([a + 0.13 for a in ons], song) is None   # 分數有改善（約 1.07），但位移不到 0.15 秒：不動


def test_voice_fit_corrects_a_lag_just_over_the_threshold(P, song):
    sc, off = P.voice_fit([t + 0.2 for t in ONS], song)   # 每句都慢 0.2 秒：超過 0.15 秒就要校正（不能只修大的）
    assert sc == 1.0 and off == pytest.approx(-0.2, abs=0.02)


def test_voice_fit_small_gain_is_not_worth_moving(P, song):
    times = [*ONS[:3], *(t + 0.6 for t in ONS[3:])]   # 一半對上、一半差 0.6 秒：最好的位移（-0.3）只多 0.24 分，沒有明顯更貼合
    assert P.voice_fit(times, song) is None


def test_voice_fit_searches_far_offsets(P, song):
    _write_pitch(song, [(a + 60, a + 61.5) for a in ONS], total=120)   # 歌詞比歌聲早了 60 秒（現場版開頭有一分鐘的講話）
    sc, off = P.voice_fit(ONS, song)
    assert sc == 1.0 and off == pytest.approx(60.0, abs=0.02)


@pytest.mark.parametrize("ratio", [1.3, 0.75])
def test_voice_fit_scale_range_edges(P, song, ratio):
    times = [(t - 3) / ratio for t in ONS]   # 長度比例 1.3 或 0.75：超出 0.8～1.25，不當成同一版本、不縮放
    r = P.voice_fit(times, song, cand_dur=100.0, dur=100.0 * ratio)
    assert r is None or r[0] == 1.0


def test_voice_fit_lower_bound_has_0_3_seconds_of_slack(P, song):
    times = [0.2] + [t + 0.5 for t in ONS[1:]]   # 第一句 0.2 秒；其他句慢 0.5 秒：位移 -0.5 讓第一句到 -0.3，下限（-0.2-0.3）允許
    sc, off = P.voice_fit(times, song)
    assert sc == 1.0 and off == pytest.approx(-0.5, abs=0.02)


def test_voice_fit_never_pushes_a_line_before_zero(P, song):
    times = [2.0] + [t + 8 for t in ONS[1:]]   # 除了第一句，整體都晚了 8 秒；但第一句只有 2 秒，往前移 8 秒會到 0 以前
    r = P.voice_fit(times, song)
    assert r is None or r[1] >= -2.0 - 0.3 - 1e-9   # 平移下限是 -第一句時間×比例-0.3


# ---------------------------------------------------------------- lyrics_shift


def test_lyrics_shift_returns_scale_and_offset(P, song):
    assert P.lyrics_shift(song, [t - 5 for t in ONS]) == pytest.approx((1.0, 5.0), abs=0.02)
    assert P.lyrics_shift(song, ONS) == (1.0, 0.0)   # 不需要調整
    assert P.lyrics_shift(song, [None, *[t - 5 for t in ONS]]) == pytest.approx((1.0, 5.0), abs=0.02)   # 沒有時間的句子不算


def test_lyrics_shift_rejects_too_few_lines_or_missing_pitch(P, song):
    with pytest.raises(P.UserError, match="太少"):
        P.lyrics_shift(song, [1.0, 2.0, None])   # 有時間的只有 2 句
    (song / "pitch.json").unlink()
    with pytest.raises(P.UserError, match="還沒分析旋律"):
        P.lyrics_shift(song, [1.0, 2.0, 3.0])


# ---------------------------------------------------------------- timeline_fit


def _cand(P, times, **kw):
    return {"synced": _lrc(P, times), "duration": None, **kw}


def test_timeline_fit_perfect_and_realigned(P):
    assert P.timeline_fit(_cand(P, ONS), PHRASES, 40.0) == 1.0
    assert P.timeline_fit(_cand(P, [t - 5 for t in ONS]), PHRASES, 40.0) == 1.0   # 整體差 5 秒：先對齊再算


def test_timeline_fit_gaussian_score_without_realign(P, monkeypatch):
    monkeypatch.setattr(P, "voice_fit", lambda *a, **k: None)
    assert P.timeline_fit(_cand(P, [t + 0.35 for t in ONS]), PHRASES, 40.0) == 0.61   # exp(-0.5)：離最近開口 0.35 秒
    assert P.timeline_fit(_cand(P, [t - 0.35 for t in ONS]), PHRASES, 40.0) == 0.61   # 往前往後一樣
    assert P.timeline_fit(_cand(P, [t + 0.9 for t in ONS]), PHRASES, 40.0) == 0.04   # 離 0.9 秒：幾乎不算吻合


def test_timeline_fit_ignores_voice_fit_failure(P, monkeypatch):
    def boom(*a, **k):
        raise ValueError("x")

    monkeypatch.setattr(P, "voice_fit", boom)
    assert P.timeline_fit(_cand(P, ONS), PHRASES, 40.0) == 1.0   # 對齊失敗：用原本的時間軸算


def test_timeline_fit_four_lines_is_enough(P):
    assert P.timeline_fit(_cand(P, ONS[:4]), PHRASES, 40.0) == 1.0


def test_timeline_fit_none_when_too_little_data(P):
    assert P.timeline_fit(_cand(P, ONS[:3]), PHRASES, 40.0) is None   # 少於 4 句
    assert P.timeline_fit(_cand(P, ONS), PHRASES[:1], 40.0) is None   # 少於 2 段開口
    blanks = {"synced": P.to_lrc([{"t": t, "text": " " if i == 0 else "字"} for i, t in enumerate(ONS[:4])])}
    assert P.timeline_fit(blanks, PHRASES, 40.0) is None            # 空白的句子不算：只剩 3 句
    assert P.timeline_fit({"synced": "沒有時間的純文字\n第二行\n第三行\n第四行\n第五行"}, PHRASES, 40.0) is None


# ---------------------------------------------------------------- align_by_voice


def _equal_song(P, d):
    _write_pitch(d, [(5, 11), (15, 21), (25, 31), (35, 41)], notes=[8, 18, 28, 38], total=45)


def test_align_by_voice_picks_phrase_onsets(P, song):
    _equal_song(P, song)
    out = P.align_by_voice(["一二三四", "五六七八", "九十甲乙", "丙丁戊己"], song)
    assert [ln["t"] for ln in out] == [4.9, 14.9, 24.9, 34.9]   # 每句唱 6 秒，剛好對到四段開頭（再提早 0.1 秒）
    assert [ln["text"] for ln in out] == ["一二三四", "五六七八", "九十甲乙", "丙丁戊己"]


def test_align_by_voice_splits_in_proportion_to_length(P, song):
    _write_pitch(song, [(5, 9), (15, 27)], notes=[17, 19, 21], total=40)   # 有聲 4 秒與 12 秒
    out = P.align_by_voice(["ab", "cdefgh"], song)   # 字數 1:3 → 預期 4 秒與 12 秒：第二句從 15 秒開始
    assert [ln["t"] for ln in out] == [4.9, 14.9]


def test_align_by_voice_bonus_prefers_strong_onsets(P, song):
    _write_pitch(song, [(5, 9), (15, 19)], notes=[4.875, 14.875], total=30)   # 音符開頭 4.875、14.875：累積的有聲時間和段落開頭一樣
    assert [ln["t"] for ln in P.align_by_voice(["abcd", "efgh"], song)] == [4.9, 14.9]   # 段落開頭有加分
    out = P.align_by_voice(["abcd", "efgh"], song, bonus=0.0)
    assert [ln["t"] for ln in out] == [4.78, 14.78]   # 沒有加分時同分，取比較前面的


def test_align_by_voice_penalizes_a_last_line_that_starts_too_early(P, song):
    _write_pitch(song, [(5, 10), (15, 18)], notes=[8], total=30)   # 有聲 5 秒＋3 秒；第二句開頭 8 秒（已唱 3）與 15 秒（已唱 5）離預期的 4 同樣遠
    out = P.align_by_voice(["abcd", "efgh"], song, bonus=0.0)
    assert out[1]["t"] == 14.9   # 太早開始會讓最後一句剩下的有聲時間比預期長：扣分，所以選 15 秒


def test_align_by_voice_never_negative(P, song):
    _write_pitch(song, [(0, 3), (6, 9)], total=12)
    assert [ln["t"] for ln in P.align_by_voice(["abc", "def"], song)] == [0.0, 5.9]


def test_align_by_voice_falls_back_to_even_spacing(P, song):
    (song / "pitch.json").unlink()
    assert [ln["t"] for ln in P.align_by_voice(["a", "b", "c"], song)] == [0.0, 3.5, 7.0]
    _write_pitch(song, [(5, 9), (15, 19)], total=30)   # 候選開頭（2 個）比句子（3 句）少
    assert [ln["t"] for ln in P.align_by_voice(["a", "b", "c"], song)] == [0.0, 3.5, 7.0]
    assert P.align_by_voice([], song) == []


# ---------------------------------------------------------------- apply_candidate


def _lyrics_files(P, d):
    lrc = (d / "lyrics.lrc").read_text("utf-8")
    assert (d / "lyrics_online.lrc").read_text("utf-8") == lrc   # 線上歌詞另存一份，內容相同
    return lrc


def test_apply_synced_in_sync_uses_site_timeline(P, song):
    cand = {"source": "LRCLIB", "track": "晴天", "artist": "周杰倫", "duration": 41.0, "synced": _lrc(P, ONS), "plain": ""}
    lrc, how = P.apply_candidate(song, cand)
    assert how == "使用網站提供的時間軸" and _times(P, lrc) == ONS == _times(P, _lyrics_files(P, song))
    meta = P.read_meta(song)
    assert meta["steps"]["lyrics"] is True and meta["lyrics_source"] == "online" and meta["lyrics_pending"] is False
    assert meta["lyrics_online"] == {"source": "LRCLIB", "track": "晴天", "artist": "周杰倫"}


def test_apply_synced_shifts_to_voice(P, song):
    lrc, how = P.apply_candidate(song, {"synced": _lrc(P, [t - 5 for t in ONS]), "duration": None})
    assert _times(P, lrc) == pytest.approx(ONS, abs=0.02)
    assert "依主唱的聲音位置調整" in how and "+5.0 秒" in how and "速度比例" not in how


def test_apply_synced_rescales_when_lengths_differ_slightly(P, song):
    times = [round((t - 3) / 1.1, 2) for t in ONS]   # 網站長度 36.36 秒、這首 40 秒：比例 1.1
    lrc, how = P.apply_candidate(song, {"synced": _lrc(P, times), "duration": 40.0 / 1.1})
    assert "速度比例 1.100" in how
    for got, want in zip(_times(P, lrc), ONS, strict=True):
        assert got == pytest.approx(want, abs=0.1)


@pytest.mark.parametrize("cand_dur, how", [(43.0, "使用網站提供的時間軸"),                       # 差 3 秒：算同一版
                                           (43.5, "使用網站提供的時間軸（版本長度不同")])         # 差超過 3 秒
def test_apply_synced_duration_threshold(P, song, cand_dur, how):
    _, got = P.apply_candidate(song, {"synced": _lrc(P, ONS), "duration": cand_dur})
    assert got.startswith(how) and (cand_dur == 43.5) == ("版本長度不同" in got)


def test_apply_synced_drops_untimed_and_empty_lines(P, song):
    synced = "純文字沒時間\n" + _lrc(P, ONS) + "[00:50.00]\n"
    lrc, _ = P.apply_candidate(song, {"synced": synced, "duration": None})
    assert _times(P, lrc) == ONS and "純文字" not in lrc


def test_apply_plain_unreliable_aligns_by_voice(P, song):
    lrc, how = P.apply_candidate(song, {"plain": "甲乙丙\n\n丁戊己\n庚辛壬\n", "duration": None})
    assert "依主唱有聲音的段落" in how and len(_times(P, lrc)) == 3   # 空行不算一句
    assert _times(P, lrc) == [round(ONS[k] - 0.1, 2) for k in (0, 2, 4)]   # 三句各對到一段開口的開頭，提早 0.1 秒


def test_apply_plain_reliable_aligns_to_recognition(P, song):
    (song / "lyrics_auto.lrc").write_text("[00:10.00]你好嗎\n[00:20.00]再見了\n", "utf-8")
    P.update_meta(song, lyrics_recognized=True)
    lrc, how = P.apply_candidate(song, {"plain": "你好嗎\n再見了", "duration": None})
    assert how == "依辨識結果的時間自動對齊" and _times(P, lrc) == [10.0, 20.0]
    (song / "lyrics_auto.lrc").unlink()   # 沒有辨識結果檔：就算 meta 說可靠，也只能依歌聲
    _, how = P.apply_candidate(song, {"plain": "你好嗎\n再見了", "duration": None})
    assert "依主唱有聲音的段落" in how


def test_apply_clears_pending_note_and_keeps_others(P, song):
    P.update_meta(song, lyrics_pending=True, notes=["歌詞辨識沒有完成，請重試", "別的備註"])
    P.apply_candidate(song, {"synced": _lrc(P, ONS), "duration": None})
    meta = P.read_meta(song)
    assert meta["lyrics_pending"] is False and meta["notes"] == ["別的備註"]


# ---------------------------------------------------------------- rank_candidates


def _c(cid, track="", plain="", synced="", duration=None, artist=""):
    return {"source": "T", "id": cid, "track": track, "artist": artist, "album": "", "duration": duration,
            "synced": synced, "plain": plain}


def _rank(P, song, cands, cfg=None, tried=()):
    found = {c["id"]: c for c in cands}
    return P.rank_candidates(song, cfg if cfg is not None else {"convert_to_taiwan": False}, list(tried), found)


def test_rank_by_title_match(P, song):
    _, out = _rank(P, song, [_c("c", "完全無關"), _c("b", "晴朗"), _c("a", "晴天")])
    assert [(c["id"], c["title_match"]) for c in out] == [("a", 1.0), ("b", 0.5), ("c", 0.0)]   # 歌名的字有幾成在標題裡


def test_rank_prefers_closer_duration(P, song):
    P.update_meta(song, duration=200.0)
    _, out = _rank(P, song, [_c("far", "晴天", duration=230.0), _c("none", "晴天"), _c("near", "晴天", duration=201.0)])
    assert [c["id"] for c in out] == ["near", "none", "far"]   # 差 1 秒 < 沒有長度（扣 0.1）< 差 30 秒以上（扣 0.3）
    assert [c["diff"] for c in out] == [1.0, None, 30.0]


def test_rank_missing_duration_costs_0_1(P, song):
    P.update_meta(song, duration=200.0)
    # 沒有長度扣 0.1：歌名 1.0（0.5）− 0.1 ＝ 0.4，贏過歌名 0.75（0.375）長度一樣的；扣多了就會輸
    _, out = _rank(P, song, [_c("b", _titled(3, total=4), duration=200.0), _c("a", "晴天")])
    assert [c["id"] for c in out] == ["a", "b"]


def _titled(n_match, total=10):
    """歌名吻合度 n_match / total 的歌名（「晴天周杰倫」的字在標題裡，其餘字不在）。
    標題只有 5 個字：超過 5 個重複用（Codex 全面審查：原本 _titled(7) 實際只有 5/8）。"""
    return ("晴天周杰倫" * 2)[:n_match] + "甲乙丙丁戊己庚辛壬癸"[:total - n_match]


def test_titled_gives_the_stated_title_match(P, song):
    _, out = _rank(P, song, [_c("b", _titled(7))])
    assert out[0]["title_match"] == 0.7


def test_rank_duration_penalty_has_size_and_cap(P, song):
    P.update_meta(song, duration=200.0)
    # 差 6 秒扣 6/30＝0.2：歌名 1.0（0.5）− 0.2 ＝ 0.3，輸給歌名 0.7（0.35）長度一樣的；除以 60 就會反過來
    _, out = _rank(P, song, [_c("a", "晴天", duration=206.0), _c("b", _titled(7), duration=200.0)])
    assert [c["id"] for c in out] == ["b", "a"]
    # 差 3 秒扣 0.1：0.5 − 0.1 ＝ 0.4，贏過歌名 0.7（0.35）；除以 15 就會輸
    _, out = _rank(P, song, [_c("a", "晴天", duration=203.0), _c("b", _titled(7), duration=200.0)])
    assert [c["id"] for c in out] == ["a", "b"]
    # 差 60 秒最多扣 0.3：0.5 − 0.3 ＝ 0.2，贏過歌名 0.3（0.15）；上限放寬就會輸
    _, out = _rank(P, song, [_c("a", "晴天", duration=260.0), _c("b", _titled(3), duration=200.0)])
    assert [c["id"] for c in out] == ["a", "b"]
    # 上限不能更低：0.2 比 歌名 0.5（0.25）低，所以 b 贏
    _, out = _rank(P, song, [_c("a", "晴天", duration=260.0), _c("b", _titled(5), duration=200.0)])
    assert [c["id"] for c in out] == ["b", "a"]


def test_rank_synced_bonus_is_0_08(P, song):
    lrc = "[00:01.00]一"
    _, out = _rank(P, song, [_c("s", _titled(3), synced=lrc), _c("p", _titled(5), plain="一")])
    assert [c["id"] for c in out] == ["p", "s"]   # 0.15 ＋ 0.08 ＝ 0.23 < 0.25：加分不到 0.1
    _, out = _rank(P, song, [_c("s", _titled(4), synced=lrc), _c("p", _titled(5), plain="一")])
    assert [c["id"] for c in out] == ["s", "p"]   # 0.2 ＋ 0.08 ＝ 0.28 > 0.25：加分不是 0


def test_rank_voice_fit_weight(P, song):
    good = _c("good", _titled(3), synced=_lrc(P, ONS))                          # 0.15 ＋ 0.08 ＋ 0.6×(1－0.5) ＝ 0.53
    plain = _c("plain", "晴天", plain="一")                                      # 0.5
    bad = _c("bad", "晴天", synced=_lrc(P, [1.0 * i for i in range(1, 7)]))    # 0.5 ＋ 0.08 ＋ 0.6×(fit－0.5)
    _, out = _rank(P, song, [bad, plain, good])
    by = {c["id"]: c for c in out}
    assert [c["id"] for c in out] == ["good", "plain", "bad"]   # 權重 0.6：好的時間軸補回歌名差的 0.35，壞的扣到低於 0.5
    weak = _c("weak", _titled(2), synced=_lrc(P, ONS))   # 0.1 ＋ 0.08 ＋ 0.3 ＝ 0.48：還是輸給 plain（權重 1.5 就會贏）
    _, out = _rank(P, song, [weak, plain])
    assert [c["id"] for c in out] == ["plain", "weak"]
    assert by["bad"]["voice_fit"] < 0.37   # 0.58 + 0.6×(fit−0.5) 要低於 plain 的 0.5


def test_rank_title_weight(P, song):
    P.update_meta(song, duration=200.0)
    _, out = _rank(P, song, [_c("a", _titled(10), duration=200.0), _c("b", _titled(0), duration=200.0)])
    assert [c["title_match"] for c in out] == [1.0, 0.0]
    # 歌名每 0.1 值 0.05：歌名 0.5 贏過 差 6 秒（−0.2）但歌名 0.6 的（0.3−0.2＝0.1 < 0.25）
    _, out = _rank(P, song, [_c("a", _titled(6), duration=206.0), _c("b", _titled(5), duration=200.0)])
    assert [c["id"] for c in out] == ["b", "a"]


def test_rank_gives_synced_a_small_bonus(P, song):
    _, out = _rank(P, song, [_c("plain", "晴天", plain="一\n二"), _c("lrc", "晴天", synced="[00:01.00]一")])
    assert out[0]["id"] == "lrc"


def test_rank_uses_similarity_only_when_recognition_is_reliable(P, song):
    (song / "lyrics_auto.lrc").write_text("[00:10.00]今天天氣真好我們一起出去玩\n", "utf-8")
    good = _c("good", "別的歌", plain="今天天氣真好\n我們一起出去玩")
    titled = _c("titled", "晴天", plain="完全不同的歌詞內容喔喔喔")
    P.update_meta(song, lyrics_recognized=True)
    _, out = _rank(P, song, [titled, good])
    assert out[0]["id"] == "good" and out[0]["similarity"] == 1.0   # 辨識可靠：歌詞對得上的排前面
    P.update_meta(song, lyrics_recognized=False)
    _, out = _rank(P, song, [titled, good])
    assert out[0]["id"] == "titled" and out[0]["similarity"] is None   # 辨識不可靠：只看歌名


def test_rank_voice_fit_demotes_wrong_timeline(P, song):
    good = _c("good", "晴天", synced=_lrc(P, ONS))
    bad = _c("bad", "晴天", synced=_lrc(P, [1.0 * i for i in range(1, 7)]))
    plain = _c("plain", "晴天", plain="一\n二")
    _, out = _rank(P, song, [bad, plain, good])
    by = {c["id"]: c for c in out}
    assert by["good"]["voice_fit"] == 1.0 and by["plain"]["voice_fit"] is None and by["bad"]["voice_fit"] < 0.5
    assert out[0]["id"] == "good" and out[-1]["id"] == "bad"   # 時間軸對不上歌聲的，連沒有時間軸的都不如


def test_rank_voice_fit_skipped_without_phrases(P, song):
    (song / "pitch.json").unlink()
    _, out = _rank(P, song, [_c("a", "晴天", synced=_lrc(P, ONS))])
    assert out[0]["voice_fit"] is None


def test_rank_preview_lines_and_no_mutation(P, song):
    src = _c("a", "晴天", plain="一\n\n二\n三\n四\n")
    found = {"a": src}
    tried, out = P.rank_candidates(song, {"convert_to_taiwan": False}, ["x", "y", "x"], found)
    assert tried == ["x", "y"]   # 去掉重複、保留順序
    assert out[0]["preview"] == "一\n二\n三" and out[0]["lines"] == 4   # 預覽三行；空行不算
    assert "preview" not in src and "title_match" not in src   # 呼叫的人手上的原始結果不被改


def test_rank_keeps_top_12(P, song):
    _, out = _rank(P, song, [_c(f"c{i}", "晴天") for i in range(15)])
    assert len(out) == 12


def test_rank_converts_chinese_to_taiwan_but_not_japanese(P, song):
    zh = _c("zh", "晴天", plain="简体歌词")
    ja = _c("ja", "车", plain="こんにちは")
    _, out = _rank(P, song, [zh, ja], cfg={"convert_to_taiwan": True})
    by = {c["id"]: c for c in out}
    assert by["zh"]["plain"] == "簡體歌詞" and by["ja"]["track"] == "车"   # 歌詞有假名是日文：歌名的漢字也不轉（to_taiwan 只看單一欄位，擋不住）
    _, out = _rank(P, song, [zh], cfg={"convert_to_taiwan": False})
    assert out[0]["plain"] == "简体歌词"


# ---------------------------------------------------------------- batch_import：clean_youtube_url、_playlist_id


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc&t=10s",
    "youtube.com/watch?v=dQw4w9WgXcQ",
    "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=zz",
    "https://youtu.be/dQw4w9WgXcQ?t=5",
    "https://youtu.be/dQw4w9WgXcQ/extra",
    "https://www.youtube.com/shorts/dQw4w9WgXcQ?feature=share",
    "https://www.youtube.com/live/dQw4w9WgXcQ",
    "  https://youtu.be/dQw4w9WgXcQ  ",
])
def test_clean_youtube_url_normalizes(P, url):
    assert P.clean_youtube_url(url) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.parametrize("url, msg", [
    ("https://vimeo.com/watch?v=dQw4w9WgXcQ", "不是 YouTube"),
    ("https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ", "不是 YouTube"),   # 主機名稱只是長得像
    ("https://notyoutu.be/dQw4w9WgXcQ", "不是 YouTube"),
    ("", "不是 YouTube"),
    ("https://www.youtube.com/playlist?list=PLabc", "找不到影片編號"),
    ("https://www.youtube.com/watch?v=short", "找不到影片編號"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQx", "找不到影片編號"),   # 12 個字：不是影片編號
    ("https://youtu.be/", "找不到影片編號"),
])
def test_clean_youtube_url_rejects(P, url, msg):
    with pytest.raises(P.UserError, match=msg):
        P.clean_youtube_url(url)


def test_playlist_id(P):
    assert P._playlist_id("https://www.youtube.com/playlist?list=PLabc123") == "PLabc123"
    assert P._playlist_id("youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc123") == "PLabc123"   # 影片網址帶歌單：整份歌單
    assert P._playlist_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ") is None   # RD 合輯：只取那一首
    assert P._playlist_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is None
    assert P._playlist_id("https://example.com/watch?list=PLabc") is None


# ---------------------------------------------------------------- batch_import：resolve_line（歌單、搜尋）


class _FakeYdl:
    def __init__(self, info):
        self.info, self.asked = info, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, **kw):
        self.asked.append(url)
        return self.info


def _fake_playlist(P, monkeypatch, n, title="我的歌單"):
    entries = [{"id": _vid(i), "title": f"歌{i}", "duration": 3, "uploader": "某頻道"} for i in range(n)]
    ydl = _FakeYdl({"title": title, "entries": [None, {"title": "沒有 id"}, *entries]})
    monkeypatch.setattr(P, "_ydl", lambda: ydl)
    return ydl


@pytest.mark.parametrize("n, want", [(2, 2), (3, 3), (4, 3), (9, 3)])
def test_resolve_line_playlist_is_capped_at_batch_max(P, monkeypatch, n, want):
    monkeypatch.setattr(P, "BATCH_MAX", 3)
    ydl = _fake_playlist(P, monkeypatch, n)
    out = P.resolve_line("https://www.youtube.com/playlist?list=PLabc123")
    assert len(out) == want and ydl.asked == ["https://www.youtube.com/playlist?list=PLabc123"]   # 剛好 3 首不截、多的才截
    assert out[0] == {"id": _vid(0), "url": _url(0), "title": "歌0", "duration": 3, "channel": "某頻道", "from": "歌單：我的歌單"}


def test_resolve_line_search_takes_first_hit_only(P, monkeypatch):
    ydl = _fake_playlist(P, monkeypatch, 5)
    out = P.resolve_line("  周杰倫\t晴天 ")
    assert ydl.asked == ["ytsearch1:周杰倫 晴天"]   # 空白、tab 整理成單一空格
    assert [o["id"] for o in out] == [_vid(0)] and out[0]["from"] == "搜尋：周杰倫 晴天"
    assert P.resolve_line("   ") == []


# ---------------------------------------------------------------- batch_import：resolve_lines


def _vid(i):
    return f"{i:011d}"


@pytest.fixture
def batch(P, monkeypatch):
    """resolve_line 換成固定結果（不連網）；list_songs 換成指定的歌曲庫。"""
    state = {"songs": [], "calls": []}

    def resolve_line(line):
        state["calls"].append(line)
        if line.startswith("err:"):
            raise P.UserError("壞掉的網址")
        if line.startswith("boom"):
            raise RuntimeError("x")
        if line == "none":
            return []
        if line == "multi":   # 歌單：一行變很多首
            return [{"id": _vid(i), "url": _url(i), "title": f"m{i}", "duration": 1, "channel": ""} for i in range(5)]
        i = int(line.split("-")[-1]) if line.startswith("v-") else 99
        return [{"id": _vid(i), "url": f"https://www.youtube.com/watch?v={_vid(i)}", "title": line, "duration": 1, "channel": ""}]

    monkeypatch.setattr(P, "resolve_line", resolve_line)
    monkeypatch.setattr(P, "list_songs", lambda *a, **k: state["songs"])
    return state


def _url(i):
    return f"https://www.youtube.com/watch?v={_vid(i)}"


def test_resolve_lines_order_errors_and_blank_lines(P, batch):
    out = P.resolve_lines(["v-1", "", "  ", "err:x", "none", "boom", "v-2"])
    assert [(o.get("title"), o.get("error")) for o in out] == [
        ("v-1", None), (None, "壞掉的網址"), (None, "找不到符合的影片"), (None, "查詢失敗：RuntimeError"), ("v-2", None)]
    assert [o["input"] for o in out] == ["v-1", "err:x", "none", "boom", "v-2"]   # 依輸入順序、空白行略過
    assert batch["calls"].count("") == 0


def test_resolve_lines_marks_duplicates(P, batch):
    batch["songs"] = [
        {"id": "s1", "title": "已經有了", "source_url": _url(1), "steps": {"import": True}},
        {"id": "s2", "title": "下載中", "source_url": _url(2), "steps": {}, "dl_state": "queued"},
        {"id": "s3", "title": "上次失敗", "source_url": _url(3), "steps": {}, "dl_state": "failed"},
        {"id": "s4", "title": "取消了", "source_url": _url(4), "steps": {}, "dl_state": "cancelled"},
    ]
    out = P.resolve_lines(["v-1", "v-2", "v-3", "v-4", "v-5", "v-5"])
    assert [o["dup"] for o in out] == ["已經有了", "下載中", None, None, None, "（清單裡重複）"]


def test_resolve_lines_rows_update_existing_and_use_sheet_url(P, batch):
    batch["songs"] = [{"id": "s1", "title": "舊歌", "source_url": _url(1), "steps": {"import": True}}]
    rows = [{"line": "v-1", "artist": "歌手", "song": "曲名", "key": -2},
            {"line": "表單裡有網址", "artist": "甲", "song": "乙", "url": _url(7), "row": 9},
            {"line": "v-5", "key": None, "lang": ""},
            {"line": "v-1", "artist": "又一列", "song": "同一首"}]
    out = P.resolve_lines([], rows)
    assert out[0]["update"] == {"id": "s1", "title": "舊歌"} and out[0]["dup"] is None   # 舊歌有表單資料：更新而不是重複
    assert out[0]["sheet"] == {"artist": "歌手", "song": "曲名", "key": -2} and out[0]["row"] == 2   # 預設列號 i + 2
    assert out[1]["url"] == _url(7) and out[1]["from"] == "表單網址" and out[1]["title"] == "乙" and out[1]["row"] == 9
    assert "表單裡有網址" not in batch["calls"]   # 有網址就不搜尋
    assert out[2]["sheet"] is None   # None、空字串的欄位不算
    assert out[3]["dup"] == "舊歌" and "update" not in out[3]   # 同一首舊歌在表單裡出現第二次：只更新一次


def test_resolve_lines_without_sheet_marks_old_song_as_dup(P, batch):
    batch["songs"] = [{"id": "s1", "title": "舊歌", "source_url": _url(1), "steps": {"import": True}}]
    out = P.resolve_lines(["v-1"])
    assert out[0]["dup"] == "舊歌" and "update" not in out[0]   # 沒有表單資料：只標重複


def test_resolve_lines_caps_at_batch_max(P, batch, monkeypatch):
    monkeypatch.setattr(P, "BATCH_MAX", 3)
    assert [o["title"] for o in P.resolve_lines([f"v-{i}" for i in range(10)])] == ["v-0", "v-1", "v-2"]
    assert len(P.resolve_lines([], [{"line": f"v-{i}"} for i in range(10)])) == 3
    assert len(P.resolve_lines(["multi"])) == 3   # 一行展開成很多首（歌單）也一樣


# ---------------------------------------------------------------- batch_import：_unescape_formula


@pytest.mark.parametrize("s, want", [("'=SUM(A1)", "=SUM(A1)"), ("'+1", "+1"), ("'-x", "-x"), ("'@a", "@a"), ("'\t=1", "\t=1"), ("' +1", " +1"),
                                     ("'abc", "'abc"), ("'", "'"), ("=a", "=a"), ("", "")])
def test_unescape_formula_only_strips_guard_before_formula_chars(P, s, want):
    assert P._unescape_formula(s) == want


@pytest.mark.parametrize(("synced", "plain", "want"), [
    ("[00:01.00]一\n[00:02.00]二", "", (True, "一\n二")),
    ("一\n[00:10.00]二\n三\n四", "", (False, "一\n二\n三\n四")),   # 只有少數幾句有時間：不算有時間軸，不加分
    ("[00:00:12]一\n[00:00:15]二", "網站的", (False, "網站的")),
])
def test_lrclib_drops_unusable_times(P, monkeypatch, synced, plain, want):
    monkeypatch.setattr(P, "_http_json", lambda *a, **k: [{"id": 1, "syncedLyrics": synced, "plainLyrics": plain}])
    [got] = P.search_lrclib("歌")
    assert (bool(got["synced"]), got["plain"]) == want

def test_search_skips_songs_without_any_lyrics(P, monkeypatch):
    """清掉製作資訊後沒有歌詞的：列出來也不能套用，自動套用會寫入空的歌詞。"""
    rows = [{"id": 1, "syncedLyrics": "[00:00.00]作詞：A", "plainLyrics": ""}, {"id": 2, "syncedLyrics": "", "plainLyrics": "一"}]
    monkeypatch.setattr(P, "_http_json", lambda url, *a, **k: rows if "lrclib" in url else {})
    _, found = P.fetch_candidates({"title": "歌"})
    assert list(found) == ["lrclib:2"]
