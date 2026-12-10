"""review-refactor-dimensions.md T4：評分核心（對齊時間、acc／mean／spread、八度、建議 KEY、每句分數）。

不跑真的音高辨識：原唱是一段合成旋律（每 0.5 秒換一個音、相鄰的音差 2～5 個半音），
錄音的音高直接用原唱往後 0.3 秒的那段改出來，結果可以算得出來。"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID, TID = "scoretest1", "20261210-1200-abcd"
START, OFF, N = 5.0, 0.3, 1000          # 錄音從歌曲 5 秒開始、慢 0.3 秒、長 10 秒（每格 10 ms）
GAP = slice(400, 450)                   # 換氣：沒有音高


def _melody() -> np.ndarray:
    rng = np.random.default_rng(0)
    notes = [60]
    for _ in range(39):
        step = int(rng.choice([2, 3, 4, 5]) * rng.choice([-1, 1]))
        notes.append(notes[-1] + step if 52 <= notes[-1] + step <= 72 else notes[-1] - step)
    return np.repeat(np.array(notes, dtype=np.float32), 50)   # 20 秒


REF = _melody()
I0 = round((START + OFF) / 0.01)


def _sung(shift: float = 0.0) -> np.ndarray:
    mine = REF[I0:I0 + N] + np.float32(shift)
    mine[GAP] = np.nan
    return mine


@pytest.fixture
def score(app_module, monkeypatch):
    import soundfile as sf

    import pipeline as P

    d = P.LIB / SID
    td = d / "takes"
    td.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t"}), "utf-8")
    sf.write(str(td / f"{TID}.wav"), np.zeros(1600, dtype=np.float32), 16000)
    monkeypatch.setattr(P, "read_audio", lambda *a, **k: np.zeros(1600, dtype=np.float32))
    monkeypatch.setattr(P, "load_pitch", lambda d: (REF.copy(), []))
    monkeypatch.setattr(P, "onset_offset", lambda *a, **k: None)
    monkeypatch.setattr(P, "lyric_lines", lambda d: [])

    def run(mine, key=0, onset=None, lines=()):
        monkeypatch.setattr(P, "track_pitch", lambda *a, **k: mine.copy())
        monkeypatch.setattr(P, "onset_offset", lambda *a, **k: onset)
        monkeypatch.setattr(P, "lyric_lines", lambda d: list(lines))
        (td / f"{TID}.json").write_text(json.dumps({"id": TID, "status": "scoring", "key": key,
                                                    "speed": 1.0, "start": START}), "utf-8")
        P.score_take(d, TID, lambda *a: None)
        return json.loads((td / f"{TID}.json").read_text("utf-8"))

    yield P, run
    shutil.rmtree(d, ignore_errors=True)


def test_in_tune_take_is_aligned_and_scores_full(score):
    _, run = score
    t = run(_sung())
    assert t["status"] == "done" and t["score_offset"] == OFF and t["offset"] == OFF   # 沒有開口瞬間：用音高對齊
    assert (t["acc"], t["mean"], t["spread"], t["octave"]) == (1.0, 0.0, 0.0, 0)
    assert t["frames"] == N - 50
    assert t["pitch"]["t0"] == START + OFF and t["pitch"]["midi"][GAP.start] is None


def test_partly_off_pitch_lowers_acc_mean_spread(score):
    _, run = score
    mine = _sung()
    mine[750:] += 0.6   # 最後 2.5 秒高 60 cents（容錯 ±0.1 秒內的別的音都差 1.4 個半音以上）
    t = run(mine)
    off = 250 / (N - 50)
    assert t["score_offset"] == OFF
    assert t["acc"] == round(1 - off, 3)
    assert t["mean"] == t["spread"] == round(60 * off, 1)


def test_flat_take_has_negative_mean(score):
    _, run = score
    mine = _sung()
    mine[750:] -= 0.6
    t = run(mine)
    assert t["mean"] == -round(60 * 250 / (N - 50), 1) and t["spread"] == -t["mean"]


def test_note_change_within_tolerance_is_in_tune(score):
    _, run = score
    mine = _sung()
    mine[:400] = REF[I0 - 5:I0 + 395]   # 前半段每次換音都晚 0.05 秒
    t = run(mine)
    assert t["acc"] == 1.0 and t["spread"] == 0.0   # ±0.1 秒內換音不算走音


def test_octave_lower_still_in_tune(score):
    _, run = score
    t = run(_sung(-12))
    assert (t["acc"], t["mean"], t["octave"]) == (1.0, 0.0, -1)   # 男生唱女生的歌：不算走音


def test_onset_alignment_places_vocal_but_not_score(score):
    _, run = score
    t = run(_sung(), onset=0.25)
    assert t["offset"] == 0.25 and t["score_offset"] == OFF and t["pitch"]["t0"] == START + 0.25
    assert t["acc"] == 1.0


def test_key_shift_is_applied_to_reference(score):
    _, run = score
    t = run(_sung(2), key=2)   # 升 2 KEY 跟著唱
    assert (t["acc"], t["score_offset"]) == (1.0, OFF)
    assert t["key_hint"] == {"shift": 0, "share": 1.0, "suggest": 2}


def test_key_hint_when_whole_take_is_in_another_key(score):
    _, run = score
    t = run(_sung(5 + 3), key=5)   # 目前 +5 KEY，整首都再高 3 個半音
    assert t["key_hint"]["shift"] == 3 and t["key_hint"]["share"] >= 0.9
    assert t["key_hint"]["suggest"] == -4   # 5 + 3 = 8，保持在 ±6：-4
    assert t["acc"] < 0.3   # 大多算走音（換音附近 ±0.1 秒內剛好有差 3 個半音的音，那幾格算對）


def test_per_line_scores(score):
    _, run = score
    mine = _sung()
    mine[750:] += 0.6
    lines = [{"t": START + OFF - 0.005, "text": "第一句"}, {"t": START + OFF + 7.495, "text": "第二句"}]   # 落在兩格之間
    t = run(mine, lines=lines)
    assert [(x["text"], x["acc"], x["mean"]) for x in t["lines"]] == [("第一句", 1.0, 0.0), ("第二句", 0.0, 60.0)]
    assert [x["n"] for x in t["lines"]] == [700, 250]
