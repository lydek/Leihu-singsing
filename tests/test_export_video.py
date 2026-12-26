"""影片每一格：歌詞圖層快取、畫布重用之後，像素要和每格重畫完全相同。"""

from __future__ import annotations

import numpy as np
import pytest

LINES = [   # 第 0 秒沒有歌詞（只預告下一句）；太長要截成「…」、字型沒有的字要換備用字型、空行、重複的句子
    {"t": 2.0, "text": "今天天氣很好 Hello"},
    {"t": 4.0, "text": "這是一句非常非常非常非常非常非常非常非常非常非常長的歌詞一定放不下"},
    {"t": 6.0, "text": "한글 가사 中韓混合"},
    {"t": 8.0, "text": ""},
    {"t": 9.0, "text": "今天天氣很好 Hello"},
    {"t": 11.0, "text": "gjpqy（ÅÉ）很長很長很長很長很長很長很長很長很長很長的尾句"},
]
# 依序、換行前後、同一句內不同的上色寬度、往回跳
TIMES = [0.0, 0.5, 1.96, 2.0, 2.5, 3.9, 4.0, 5.0, 5.99, 6.0, 6.7, 8.0, 8.5, 9.0, 9.8, 11.0, 13.0, 20.0, 2.5, 6.7, 0.0]


@pytest.fixture
def make(app_module, monkeypatch):
    import pipeline as P
    import share as SH

    ref = np.full(3000, 60.0, np.float32)
    notes = [(1.0 + i * 0.7, 1.5 + i * 0.7, 60 + i % 5) for i in range(20)]
    monkeypatch.setattr(P, "load_pitch", lambda d: (ref, notes))
    monkeypatch.setattr(P, "lyric_lines", lambda d: LINES)
    midi = [None if i % 97 == 0 else 60.0 + (i % 40) / 20 for i in range(1200)]
    # 沒有原唱音高可以折返、又低於卷軸：音高線會畫到歌詞的位置（y 約 1560），歌詞要蓋在線上面
    ref[150:260] = np.nan
    midi[150:260] = [52.5] * 110
    info = {"pitch": {"midi": midi, "t0": 0.0, "hop": P.HOP_S}, "acc": 0.8}
    timing = {"key": 0, "song_t0": 0.0, "speed": 1.0, "dur": 14.0}
    yield lambda title="測試歌": SH.VideoPainter(None, info, timing, title)
    SH.set_font_family("huninn")


def _redrawn_every_frame(SH, painter, vt):
    """不快取的畫法：先畫沒有歌詞的畫面（新的 painter），再照原本的方式每次用 dr.text 畫兩行歌詞。"""
    Image, ImageDraw = painter.Image, painter.ImageDraw
    W = SH.W
    img = painter.frame(vt).copy()
    now = painter.t0 + vt * painter.speed
    cur = nxt = None
    for i, line in enumerate(LINES):
        if line["t"] <= now + 0.05:
            cur, nxt = line, (LINES[i + 1] if i + 1 < len(LINES) else None)
    if cur is None and LINES[0]["t"] - now < 4:
        nxt = LINES[0]
    dr = SH._Draw(ImageDraw.Draw(img, "RGBA"))
    if cur:
        end = nxt["t"] if nxt else cur["t"] + 5
        frac = min(1.0, max(0.0, (now - cur["t"]) / max(0.5, end - cur["t"]) * 1.15))
        text = painter._fit(cur["text"], painter.f_now)
        dr.text((W / 2, 1560), text, font=painter.f_now, fill=SH._hex(painter.INK), anchor="mm")
        if frac > 0:
            tw = painter.f_now.getlength(text)
            layer = Image.new("RGBA", (W, 120), (0, 0, 0, 0))
            SH._Draw(ImageDraw.Draw(layer)).text((W / 2, 60), text, font=painter.f_now, fill=SH._hex(painter.MEL), anchor="mm")
            layer = layer.crop((0, 0, max(1, int(W / 2 - tw / 2) + int(tw * frac)), 120))
            img.paste(layer, (0, 1500), layer)
    if nxt:
        dr.text((W / 2, 1680), painter._fit(nxt["text"], painter.f_next), font=painter.f_next,
                fill=SH._hex(painter.MUTED), anchor="mm")
    return img


@pytest.mark.parametrize("family", ["huninn", "kai", "sans"])
def test_cached_frames_match_redrawing_every_frame(make, family):
    import share as SH

    SH.set_font_family(family)
    cached = make()
    assert cached._fit(LINES[1]["text"], cached.f_now).endswith("…")
    if family == "huninn":   # 粉圓：粗體用描邊，韓文換備用字型
        assert cached.f_now._sw > 0 and SH._ff(cached.f_now, LINES[2]["text"]) is not cached.f_now
    over = make()
    over.lines = []
    text, at = cached._mask(cached._fit(LINES[0]["text"], cached.f_now), cached.f_now, 1560)
    box = (*at, at[0] + text.width, at[1] + text.height)
    line = np.any(np.asarray(over.frame(2.5).crop(box)) != np.asarray(over.bg.crop(box)), axis=-1)
    assert (line & (np.asarray(text) > 0)).any()   # 音高線真的穿過歌詞，畫的順序錯了才看得出來
    for vt in TIMES:
        bare = make()
        bare.lines = []
        expected = _redrawn_every_frame(SH, bare, vt)
        assert cached.frame(vt).tobytes() == expected.tobytes(), f"{family} 第 {vt} 秒"
