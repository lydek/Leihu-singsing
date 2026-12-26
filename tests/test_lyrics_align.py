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


# ---------------------------------------------------------------- rank_candidates


def _c(cid, track="", plain="", synced="", duration=None, artist=""):
    return {"source": "T", "id": cid, "track": track, "artist": artist, "album": "", "duration": duration,
            "synced": synced, "plain": plain}


def _rank(P, song, cands, cfg=None, tried=()):
    found = {c["id"]: c for c in cands}
    return P.rank_candidates(song, cfg if cfg is not None else {"convert_to_taiwan": False}, list(tried), found)


def _titled(n_match, total=10):
    """歌名吻合度 n_match / total 的歌名（「晴天周杰倫」的字在標題裡，其餘字不在）。
    標題只有 5 個字：超過 5 個重複用（Codex 全面審查：原本 _titled(7) 實際只有 5/8）。"""
    return ("晴天周杰倫" * 2)[:n_match] + "甲乙丙丁戊己庚辛壬癸"[:total - n_match]


def test_titled_gives_the_stated_title_match(P, song):
    _, out = _rank(P, song, [_c("b", _titled(7))])
    assert out[0]["title_match"] == 0.7
