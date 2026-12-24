"""review-refactor-dimensions.md T4：評分核心（對齊時間、acc／mean／spread、八度、建議 KEY、每句分數）。

不跑真的音高辨識：原唱是一段固定的旋律（每 0.5 秒換一個音、相鄰的音差 2～5 個半音），
錄音的音高直接用原唱往後 0.3 秒的那段改出來，結果可以算得出來。"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID, TID = "scoretest1", "20261210-1200-abcd"
START, OFF, N = 5.0, 0.3, 1000          # 錄音從歌曲 5 秒開始、慢 0.3 秒、長 10 秒（每格 10 ms）
GAP = slice(400, 450)                   # 換氣：沒有音高


NOTES = [60, 65, 61, 58, 56, 58, 62, 66, 71, 67, 71, 68, 64, 67, 63, 68, 63, 65, 67, 65,
         62, 59, 57, 59, 63, 66, 61, 64, 69, 72, 67, 72, 68, 63, 67, 72, 69, 66, 70, 72]
REF = np.repeat(np.array(NOTES, dtype=np.float32), 50)   # 20 秒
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

    def run(mine, key=0, onset=None, lines=(), speed=1.0, start=START):
        monkeypatch.setattr(P, "track_pitch", lambda *a, **k: mine.copy())
        monkeypatch.setattr(P, "onset_offset", lambda *a, **k: onset)
        monkeypatch.setattr(P, "lyric_lines", lambda d: list(lines))
        (td / f"{TID}.json").write_text(json.dumps({"id": TID, "status": "scoring", "key": key,
                                                    "speed": speed, "start": start}), "utf-8")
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


@pytest.mark.parametrize(("lag", "in_tune"), [(5, True), (10, True), (11, False), (-10, True), (-11, False)])
def test_note_change_tolerance(score, lag, in_tune):
    _, run = score
    mine = _sung()
    mine[:400] = REF[I0 - lag:I0 + 400 - lag]   # 前半段每次換音都晚 lag 格（10 ms；負的＝早）
    t = run(mine)
    assert t["score_offset"] == OFF
    assert (t["acc"] == 1.0) is in_tune   # ±0.1 秒（含）內換音不算走音，多 1 格就算


def test_slowed_take_maps_frames_by_speed(score):
    _, run = score
    speed = 0.8   # 放慢練唱：錄音每格對到歌曲 8 ms
    mine = REF[np.round((START + OFF + np.arange(N) * 0.01 * speed) / 0.01).astype(int)]   # 每格都落在 .0／.2／.4／.6／.8，離 .5 遠
    mine[GAP] = np.nan
    t = run(mine, speed=speed)
    assert (t["acc"], t["score_offset"], t["pitch"]["hop"]) == (1.0, OFF, 0.008)


def test_take_starting_at_song_start(score):
    _, run = score
    mine = np.concatenate([np.full(30, REF[0]), REF[:N - 30]])   # 從 0 秒錄、早唱 0.3 秒：前 0.3 秒對到歌曲開始之前
    mine[GAP] = np.nan
    t = run(mine, start=0.0)
    assert (t["score_offset"], t["acc"]) == (-0.3, 1.0)   # 歌曲開始前沒有原唱：不能繞到歌曲結尾拿音高
    # 前 20 格往後 0.1 秒內也還沒開始。拿掉 idx >= 0 時只有這行會失敗（REF[0] 和歌曲結尾剛好差一個八度，acc 照樣是 1.0）
    assert t["frames"] == N - 50 - 20


def test_octave_lower_still_in_tune(score):
    _, run = score
    t = run(_sung(-12))
    assert (t["acc"], t["mean"], t["octave"]) == (1.0, 0.0, -1)   # 男生唱女生的歌：不算走音


def test_onset_alignment_places_vocal_but_not_score(score):
    _, run = score
    t = run(_sung(), onset=0.25)
    assert t["offset"] == 0.25 and t["score_offset"] == OFF and t["pitch"]["t0"] == START + 0.25
    assert t["acc"] == 1.0


def test_onset_exactly_zero_is_used(score):
    _, run = score
    t = run(_sung(), onset=0.0)   # 開口瞬間剛好對齊：0.0 也是找到了，不能當成沒找到
    assert t["offset"] == 0.0 and t["score_offset"] == OFF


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
    lines = [{"t": START + OFF - 0.005, "text": "第一句"}, {"t": START + OFF + 7.495, "text": "第二句"},
             {"t": START + OFF + 9.945, "text": "太短"}]   # 都落在兩格之間；最後一句只錄到 5 格
    t = run(mine, lines=lines)
    assert [(x["text"], x["acc"], x["mean"]) for x in t["lines"]] == [("第一句", 1.0, 0.0), ("第二句", 0.0, 60.0)]
    assert [x["n"] for x in t["lines"]] == [700, 245]   # 不到 10 格的句子不列


def test_suggest_key_thresholds(app_module):
    import pipeline as P

    assert P.suggest_key(np.full(149, 3.0), 0) is None   # 有效音高太少
    assert P.suggest_key(np.full(200, 1.0), 0) == {"shift": 0, "share": 1.0, "suggest": 0}   # 差 1 個半音：音準問題
    few = np.r_[np.full(55, 3.0), np.full(50, 0.0), np.full(50, 1.0), np.full(45, -1.0)]
    assert P.suggest_key(few, 0) == {"shift": 0, "share": 0.28, "suggest": 0}   # 差 3 個半音的不到 3 成
    both = np.r_[np.full(100, -6.0), np.full(100, 6.0)]
    assert P.suggest_key(both, 0) == {"shift": 6, "share": 1.0, "suggest": -6}   # -6 和 +6 是同一個音


# ---------------------------------------------------------------- onset_offset：用開口瞬間對齊


def _voice(seed: int, gain: float = 0.3, gap: tuple[float, float] = (0.3, 0.9), words: int = 45) -> np.ndarray:
    """30 秒、16 kHz：在不規則的時間開口（間隔 gap 秒），每個字 0.15 秒。不同 seed 的開口時間不同。"""
    r = np.random.default_rng(seed)
    y = r.standard_normal(16000 * 30).astype(np.float32) * 1e-3
    for t in np.cumsum(r.uniform(*gap, words)):
        i = int(t * 16000)
        y[i:i + 2400] += gain * np.sin(2 * np.pi * 220 * np.arange(len(y[i:i + 2400])) / 16000).astype(np.float32)
    return y


def _damage(p) -> None:
    """弄壞 FLAC 中間一小段：soundfile 讀不了，ffmpeg 會跳過那一段、後面的時間全部提早約 0.26 秒。"""
    raw = p.read_bytes()
    mid = len(raw) // 2
    p.write_bytes(raw[:mid] + bytes(2000) + raw[mid + 2000:])


@pytest.fixture
def duet(app_module):
    """主唱和合音的開口時間完全不同的歌。"""
    import soundfile as sf

    import pipeline as P

    d = P.LIB / "onsettest1"
    d.mkdir(parents=True, exist_ok=True)
    lead, back = _voice(1), _voice(3)
    sf.write(str(d / "lead.flac"), lead, 16000)
    sf.write(str(d / "back.flac"), back, 16000)

    def run(voice, mode, start=START):
        (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", **({"vocal_mode": mode} if mode else {})}), "utf-8")
        i = round((start + 0.2) * 16000)   # 從歌曲 start 秒開始錄、慢 0.2 秒
        return P.onset_offset(d, voice[i:i + 16000 * 20], start, 1.0)

    yield d, lead, back, run
    shutil.rmtree(d, ignore_errors=True)


def test_onset_offset_all_mode_uses_lead_and_back(duet):
    """合唱模式：你唱的那幾句被分到合音軌，也要對得到。"""
    _, lead, back, run = duet
    assert abs(run(back, None) - 0.2) > 0.3   # 只看主唱軌會對到不相干的位置
    assert run(back, "all") == pytest.approx(0.2, abs=0.011)
    assert run(lead, "all") == pytest.approx(0.2, abs=0.011)


@pytest.mark.parametrize("state", ["damaged", "broken", "missing"])
def test_onset_offset_all_mode_uses_lead_only_when_back_is_bad(duet, monkeypatch, state):
    """合音軌壞一小段也不能用：ffmpeg 讀得出來，但是時間軸變短，會把錄音的位置帶偏。"""
    import pipeline as P

    d, lead, back, run = duet
    logged = []
    monkeypatch.setattr(P, "log_error", lambda where, err: logged.append(where))
    p = d / "back.flac"
    if state == "damaged":
        _damage(p)
    elif state == "broken":
        p.write_bytes(b"broken")
    else:
        p.unlink()
    assert run(lead * 0.3 + back, "all", 17.0) == pytest.approx(0.2, abs=0.011)   # 17 秒：在壞掉的地方之後
    assert logged == ([] if state == "missing" else ["onset_offset back"])


def test_onset_offset_all_mode_loud_busy_back_does_not_hide_lead(duet):
    """合唱模式：你唱主唱，合音又大聲又密。先把兩軌混在一起再找開口的話，主唱的開口會被蓋掉。"""
    import soundfile as sf

    d, lead, _, run = duet
    for seed in range(10, 50):
        sf.write(str(d / "back.flac"), _voice(seed, 0.6, (0.12, 0.3), 150), 16000)
        assert run(lead, "all") == pytest.approx(0.2, abs=0.011), seed


def test_onset_offset_normal_song_ignores_back(duet, monkeypatch):
    import pipeline as P

    _, lead, _, run = duet
    real, read = P.read_audio, []
    monkeypatch.setattr(P, "read_audio", lambda p, *a, **k: read.append(p.name) or real(p, *a, **k))
    assert run(lead, None) == pytest.approx(0.2, abs=0.011)
    assert read == ["lead.flac"]   # 一般的歌不讀合音軌


@pytest.mark.parametrize("mode", [None, "all"])
def test_onset_offset_still_reads_damaged_lead(duet, mode):
    """主唱軌照舊退回 ffmpeg：壞了一小段的 FLAC，soundfile 讀不了，還是對得到。"""
    import soundfile as sf

    import pipeline as P

    d, lead, _, run = duet
    p = d / "lead.flac"
    _damage(p)
    with pytest.raises(sf.SoundFileRuntimeError):
        P.analysis_vocal(d)
    assert run(lead, mode) == pytest.approx(0.2, abs=0.011)


@pytest.mark.parametrize("mode", [None, "all"])
def test_onset_offset_none_when_stem_missing_or_unreadable(duet, mode):
    d, lead, _, run = duet
    (d / "lead.flac").write_bytes(b"broken")
    assert run(lead, mode) is None
    (d / "lead.flac").unlink()
    assert run(lead, mode) is None
