"""上游 2.4.5 移植：沒有歌詞可以參考時用聲音判斷主唱在不在合音軌、響度重算、對齊提醒、本機對齊的線上時間參考。"""

from __future__ import annotations

import json

import numpy as np
import pytest

SR = 16000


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
