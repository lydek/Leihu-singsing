"""用 Hypothesis 隨機產生輸入，檢查純函式的性質（來回轉換、切段、音高後處理不變的部分）。"""

from __future__ import annotations

from itertools import pairwise

import numpy as np
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from leihu import lyrics_text as T
from leihu import pitch as PT
from leihu.web.common import _safe_name


@pytest.fixture(scope="module")
def P(app_module):
    import pipeline

    return pipeline


# 一句歌詞：不含方括號、角括號、大括號（LRC／SRT 標記），不含換行與控制字元，前後沒有空白
lyric_text = st.text(
    st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp"), blacklist_characters="[]<>{}"),
    max_size=20,
).map(str.strip)
lrc_time = st.floats(min_value=0, max_value=5999, allow_nan=False)


# ---------------------------------------------------------------- LRC／SRT


@given(lrc_time)
@example(59.996)  # 曾經輸出 00:60.00
def test_fmt_lrc_time_round_trips(t):
    s = T.fmt_lrc_time(t)
    assert float(s.split(":")[1]) < 60
    (line,) = T.parse_lrc(f"[{s}]x")
    assert abs(line["t"] - t) <= 0.005 + 1e-9  # 兩位小數


@given(st.lists(st.tuples(lrc_time, lyric_text), max_size=15))
def test_lrc_round_trip(pairs):
    lines = [{"t": t, "text": s} for t, s in sorted(pairs, key=lambda p: p[0])]
    got = T.parse_lrc(T.to_lrc(lines))
    assert [g["text"] for g in got] == [w["text"] for w in lines]
    assert all(abs(g["t"] - w["t"]) <= 0.005 + 1e-9 for g, w in zip(got, lines, strict=True))


@given(
    st.lists(
        # 10 ms 的整數倍：LRC 只到 0.01 秒，四捨五入到同一格的兩段字幕分不出先後
        st.tuples(
            st.integers(0, 99 * 360 * 1000).map(lambda cs: cs * 10),
            st.lists(lyric_text.filter(bool), min_size=1, max_size=3),
        ),
        max_size=10,
    )
)
def test_srt_to_lrc_keeps_start_times_and_joins_lines(subs):
    def stamp(ms):
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    srt = "\n\n".join(
        f"{i + 1}\n{stamp(ms)} --> {stamp(ms + 1000)}\n" + "\n".join(body) for i, (ms, body) in enumerate(subs)
    )
    got = T.parse_lrc(T.srt_to_lrc(srt))
    want = sorted(((ms / 1000, " ".join(body)) for ms, body in subs), key=lambda w: w[0])
    assert [g["text"] for g in got] == [w[1] for w in want]
    assert all(abs(g["t"] - w[0]) <= 0.005 + 1e-6 for g, w in zip(got, want, strict=True))


# ---------------------------------------------------------------- 檔名


@given(st.one_of(st.text(), st.sampled_from(["CON", "con.lrc", "Nul ", "COM1.x.y", "LPT9"])))
@example("a\x01b")  # 曾經留下控制字元
def test_safe_name_strips_forbidden_characters(name):
    out = _safe_name(name)
    assert 0 < len(out) <= 80
    assert not set(out) & set('\\/:*?"<>|\x7f').union(map(chr, range(32)))
    assert not out.startswith((" ", "."))
    assert out.split(".")[0].rstrip().upper() not in {"CON", "PRN", "AUX", "NUL"} | {
        f"{d}{i}" for d in ("COM", "LPT") for i in range(1, 10)
    }


# ---------------------------------------------------------------- 移調切段


@given(st.integers(1, 10**8), st.integers(8000, 48000))
def test_shift_parts_cover_track_without_overlap(P, n, sr):
    parts = P.shift_parts(n, sr)
    assert parts[0][0] == 0 and parts[-1][1] == n
    assert all(a < b <= a + 6 * sr for a, b in parts)  # 每段約 6 秒以內
    assert all(b == c for (_, b), (c, _) in pairwise(parts))  # 前後相接，不重疊不漏


# ---------------------------------------------------------------- 音高後處理

# 音高曲線：一段一段有聲（固定音高）或無聲（NaN），每段長度不一
runs = st.lists(st.tuples(st.integers(1, 80), st.one_of(st.none(), st.floats(40, 80))), min_size=1, max_size=20)


def curve(rs) -> np.ndarray:
    return np.concatenate([np.full(n, np.nan if v is None else v) for n, v in rs])


@given(runs)
def test_bridge_gaps_only_fills_short_gaps_between_close_notes(rs):
    midi = curve(rs)
    out = PT.bridge_gaps(midi)
    voiced = ~np.isnan(midi)
    assert np.array_equal(out[voiced], midi[voiced])  # 原本有音高的地方不動
    filled = voiced ^ ~np.isnan(out)
    i = 0
    while i < len(midi):
        if not filled[i]:
            i += 1
            continue
        j = i
        while j < len(midi) and filled[j]:
            j += 1
        lo, hi = sorted((midi[i - 1], midi[j]))  # 補的那段兩邊一定都有音高
        assert j - i <= 12 and hi - lo <= 1.0
        assert np.all((out[i:j] >= lo - 1e-9) & (out[i:j] <= hi + 1e-9))
        i = j
    assert np.array_equal(PT.bridge_gaps(out), out, equal_nan=True)  # 再做一次不會變


@given(runs)
def test_fix_octaves_moves_whole_notes_by_one_octave(rs):
    midi = curve(rs)
    out = PT.fix_octaves(midi)
    assert np.array_equal(np.isnan(out), np.isnan(midi))
    start = 0
    for n, v in rs:  # 每段要嘛不動，要嘛整段移一個八度
        if v is not None:
            moved = set(np.round(out[start : start + n] - midi[start : start + n], 9))
            assert len(moved) == 1 and moved.pop() in (-12, 0, 12)
        start += n
