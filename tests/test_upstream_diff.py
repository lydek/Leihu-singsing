"""上游與 fork 的差分測試：同一組 Hypothesis 輸入給兩邊同名的純函式，結果要相同，刻意的差異列在 ALLOWED。

補數值基準（tests/numeric）測不到的輸入：全是 NaN、很短的段落、八度邊界、奇怪的歌詞與字幕格式。
同一個程序、同一套套件，所以抓不到套件版本、模型、顯示卡造成的差異（那些交給數值基準）。
上游的 pipeline.py 從 git 匯出（預設是 VERSION 前三段的 tag，例如 2.3.6.1 → v2.3.6；可用 LEIHU_UPSTREAM_REF 指定），
以 up_pipeline 的名稱載入，不放進 sys.modules。上游函式裡的 import gpu_worker 等會拿到 fork 的模組，所以只比純函式。
預設不跑（CI 的 checkout 沒有 tag）：uv run pytest -m upstream；沒有 tag 時先 git fetch upstream --tags。
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.upstream
ROOT = Path(__file__).resolve().parents[1]
cfg = settings(deadline=None)  # 第一次呼叫 numpy、opencc 比較慢，不設時間上限


@pytest.fixture(scope="module")
def U(tmp_path_factory):
    ref = os.environ.get("LEIHU_UPSTREAM_REF") or "v" + ".".join(
        (ROOT / "VERSION").read_text("utf-8").strip().split(".")[:3]
    )
    r = subprocess.run(["git", "show", f"{ref}:pipeline.py"], cwd=ROOT, capture_output=True)
    if r.returncode:
        pytest.fail(
            f"取不到上游 {ref} 的 pipeline.py（先 git fetch upstream --tags）：{r.stderr.decode(errors='replace').strip()}"
        )
    p = tmp_path_factory.mktemp("upstream") / "pipeline.py"  # 上游的 ROOT 是這個暫存資料夾，載入時建立的東西都在這裡
    p.write_bytes(r.stdout)
    spec = importlib.util.spec_from_file_location("up_pipeline", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def P(app_module):
    import pipeline

    return pipeline


def outcome(fn, *args):
    try:
        r = fn(*args)
    except Exception as e:
        return ("raise", type(e).__name__)
    if isinstance(r, np.ndarray):
        return ("ok", r.dtype.str, [None if np.isnan(x) else float(x) for x in r.ravel()])  # NaN 才能用 == 比
    return ("ok", r)


def _seconds_over_59(s) -> bool:
    return isinstance(s, str) and float(s.split(":")[1]) >= 60


# 刻意的差異：(上游結果, fork 結果, 輸入) → True 表示這個差異是預期的
ALLOWED = {
    # b6320fe：上游 59.996 秒輸出 00:60.00，fork 進位成 01:00.00
    "fmt_lrc_time": lambda u, f, a: u[0] == f[0] == "ok" and _seconds_over_59(u[1]) and not _seconds_over_59(f[1]),
    # b6320fe：0 秒的分軌上游是 ValueError（range() arg 3 must not be zero），fork 改成看得懂的 UserError；
    # 負的長度（陣列長度不會是負的）上游回傳 [(0, -1)]，fork 一樣丟 UserError
    "shift_parts": lambda u, f, a: a[0] <= 0 and f == ("raise", "UserError"),
}


def same(U, P, name, *args):
    u, f = outcome(getattr(U, name), *args), outcome(getattr(P, name), *args)
    if u != f and not ALLOWED.get(name, lambda *_: False)(u, f, args):
        pytest.fail(f"{name}{args!r}\n上游：{u!r}\nfork：{f!r}")


# ---------------------------------------------------------------- 音高曲線

# 一段一段：長度（跨過 6、30、60 格這些門檻）、和基準差幾個半音（八度邊界 10～14）或無聲、每格滑多少半音
_run = st.tuples(
    st.integers(1, 90),
    st.sampled_from([None, 0.0, 0.5, 1.2, -1.2, 10.0, 11.9, 12.0, -12.0, 14.0, -14.0]),
    st.sampled_from([0.0, 0.05, 0.3, 1.0, -0.5]),
)
_curve = st.tuples(st.floats(40, 78), st.lists(_run, min_size=1, max_size=15))


def midi_curve(spec) -> np.ndarray:
    base, runs = spec
    return np.concatenate(
        [np.full(n, np.nan) if off is None else base + off + slope * np.arange(n) for n, off, slope in runs]
    )


@given(_curve)
@cfg
def test_bridge_gaps(U, P, spec):
    same(U, P, "bridge_gaps", midi_curve(spec))


@given(_curve, st.one_of(st.none(), st.integers(0, 2**32 - 1)), st.booleans())
@cfg
def test_fix_octaves(U, P, spec, seed, with_audio):
    midi = midi_curve(spec)
    rms = y16 = None
    if seed is not None:  # 音量和聲音用亂數種子產生，Hypothesis 不必逐格產生大陣列
        rng = np.random.default_rng(seed)
        rms = rng.uniform(0, 1, len(midi))
        y16 = rng.normal(0, 0.1, len(midi) * P.HOP).astype(np.float32) if with_audio else None
    same(U, P, "fix_octaves", midi, rms, y16)


@given(_curve)
@cfg
def test_trim_glides(U, P, spec):
    same(U, P, "trim_glides", midi_curve(spec))


@given(_curve)
@cfg
def test_clean_pitch(U, P, spec):
    same(U, P, "clean_pitch", midi_curve(spec))


@given(_curve)
@cfg
def test_segment_notes(U, P, spec):
    same(U, P, "segment_notes", midi_curve(spec))


@given(
    st.one_of(
        st.integers(-1, 10**7), st.builds(lambda k, d: k * 6 * 44100 + d, st.integers(0, 50), st.integers(-1, 1))
    ),
    st.sampled_from([8000, 16000, 22050, 44100, 48000]),
)
@cfg
def test_shift_parts(U, P, n, sr):
    same(U, P, "shift_parts", n, sr)


# ---------------------------------------------------------------- 歌詞、字幕、表單


@given(
    st.one_of(
        st.floats(-5, 6000, allow_nan=False),
        st.builds(lambda m, x: m * 60 + x, st.integers(0, 99), st.floats(59.99, 60, exclude_max=True)),  # 進位邊界
    )
)
@cfg
def test_fmt_lrc_time(U, P, t):
    same(U, P, "fmt_lrc_time", t)


def _pieces(tokens):
    return st.lists(st.one_of(st.sampled_from(tokens), st.text(max_size=4)), max_size=25).map("".join)


_LRC = _pieces(
    [
        "[00:12.34]",
        "[01:02]",
        "[ti:歌名]",
        "[ar:歌手]",
        "<00:01.50>",
        "作詞：",
        "Composer:",
        "歌手 - 歌名",
        "\n",
        "\r\n",
        " ",
        "副歌",
        "la",
    ]
)
_SRT = _pieces(
    [
        "1",
        "00:00:01,000 --> 00:00:02,500",
        "01:02:03.4 --> ",
        "\n",
        "\n\n",
        "\r\n\r\n",
        "<i>",
        "</i>",
        "{\\an8}",
        "字幕",
        " ",
    ]
)


@given(_LRC)
@cfg
def test_parse_lrc(U, P, text):
    same(U, P, "parse_lrc", text)


@given(_LRC, st.sampled_from(["", "歌名"]), st.sampled_from(["", "歌手"]))
@cfg
def test_clean_lrc(U, P, text, track, artist):
    same(U, P, "clean_lrc", text, track, artist)


@given(_SRT)
@cfg
def test_srt_to_lrc(U, P, text):
    same(U, P, "srt_to_lrc", text)


_TITLE = _pieces(
    [
        "【",
        "】",
        "「",
        "」",
        "《",
        "》",
        "[",
        "]",
        "(",
        ")",
        "（",
        "）",
        "|",
        "/",
        " - ",
        "：",
        "Official MV",
        "動態歌詞",
        "翻唱",
        "cover",
        "歌名",
        "歌手",
        " ",
    ]
)


@given(st.fixed_dictionaries({"title": _TITLE}, optional={"yt_track": _TITLE, "yt_artist": _TITLE}))
@cfg
def test_lyric_queries(U, P, meta):
    same(U, P, "lyric_queries", meta)


@given(
    st.one_of(
        st.text(max_size=6), st.from_regex(re.compile(r"[=＝]?\s*[+\-−＋－]?[0-9０-９]{1,3}(\.0*)?"), fullmatch=True)
    )
)
@cfg
def test_parse_key(U, P, text):
    same(U, P, "parse_key", text)


@given(_LRC, _LRC)
@cfg
def test_similarity(U, P, a, b):
    same(U, P, "similarity", a, b)
