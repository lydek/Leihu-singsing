"""匯出人聲與限幅器：低切在對齊音量之前、立體聲殘響、殘響尾音、限幅器只在峰值後放開。"""

from __future__ import annotations

import json
import sys

import numpy as np
import pytest

SR = 48000


@pytest.fixture
def share_module(app_module):
    import share

    return share


@pytest.fixture
def SH(share_module):
    pytest.importorskip("pedalboard")   # 只有低切、殘響用得到；限幅器只用 scipy，不能跟著跳過
    return share_module


def _voice(seconds=2.0):
    t = np.arange(int(SR * seconds)) / SR
    return (0.1 * np.sin(2 * np.pi * 220 * t) * (1 + 0.8 * np.sin(2 * np.pi * 1.5 * t))).astype(np.float32)


def _take(d, voc, start=0.0):
    import soundfile as sf

    (d / "takes").mkdir(exist_ok=True)
    (d / "takes" / "t1.json").write_text(json.dumps({"status": "done", "acc": 1.0, "start": start}), "utf-8")
    sf.write(str(d / "takes" / "t1.wav"), voc, SR, subtype="FLOAT")


@pytest.mark.parametrize("junk", ["dc", "rumble"])
def test_junk_below_the_highpass_barely_changes_the_compressed_voice(SH, junk):
    voice = _voice()
    add = 0.25 if junk == "dc" else (0.25 * np.sin(2 * np.pi * 5 * np.arange(len(voice)) / SR)).astype(np.float32)
    levels = []
    for x in (voice, voice + add):
        out = SH.polish_vocal(x[None, :].astype(np.float32), SR, "none")[0]
        levels.append(20 * np.log10(np.abs(np.fft.rfft(out))[440]))   # 2 秒：第 440 格是 220 Hz
    assert levels[1] == pytest.approx(levels[0], abs=1.0)   # 先對齊音量的話，這裡差 7 dB 以上


def test_reverb_is_stereo_with_the_same_wet_level(SH):
    from pedalboard import Pedalboard, Reverb

    voice = _voice()
    wet = SH.polish_vocal(voice[None, :], SR, "medium")
    assert wet.shape == (2, len(voice) + int(SH.REVERB_TAIL_S * SR))
    assert np.abs(wet[0] - wet[1]).max() > 1e-3
    assert SH.polish_vocal(voice[None, :], SR, "none").shape == (1, len(voice))

    # 尾音（停唱之後）每聲道的音量要和單聲道殘響一樣，不能大 6 dB
    dry = SH.polish_vocal(voice[None, :], SR, "none")
    mono = Pedalboard([Reverb(room_size=0.45, damping=0.5, wet_level=0.22, dry_level=1.0, width=0.9)])(
        np.pad(dry, ((0, 0), (0, int(SH.REVERB_TAIL_S * SR)))), SR)
    def tail_db(x):
        return 20 * np.log10(np.sqrt(np.mean(x[..., len(voice) + SR // 20:] ** 2)))

    assert tail_db(wet) == pytest.approx(tail_db(mono), abs=1.0)


def test_vocal_track_keeps_reverb_tail_and_clips_at_song_end(SH, tmp_path):
    voc = _voice(1.0)
    _take(tmp_path, voc, start=1.0)
    out = SH.vocal_track(tmp_path, "t1", {"reverb": "hall"}, SR, 10 * SR)
    assert out.shape == (2, 10 * SR)
    assert np.abs(out[:, 2 * SR + SR // 10:int(2.5 * SR)]).max() > 1e-3   # 錄音 2 秒結束，尾音還在
    assert not out[:, int((2 + SH.REVERB_TAIL_S) * SR):].any()
    assert SH.vocal_track(tmp_path, "t1", {"reverb": "hall"}, SR, 2 * SR).shape == (2, 2 * SR)   # 歌曲到此結束
    for opts in ({"reverb": "none"}, {"polish": False, "reverb": "hall"}):   # 沒有殘響：單聲道、錄音結束就停
        dry = SH.vocal_track(tmp_path, "t1", opts, SR, 10 * SR)
        assert dry.shape == (10 * SR,) and not dry[2 * SR:].any()


@pytest.mark.parametrize("start", [-4.0, -1.25, -1.0])   # 後兩個：錄音在歌曲前，但殘響尾音會跨進歌曲
def test_mix_take_range_take_entirely_before_the_song(SH, tmp_path, monkeypatch, start):
    import pipeline as P

    _take(tmp_path, _voice(1.0), start=start)
    z = np.zeros((2, 10 * SR), np.float32)
    monkeypatch.setattr(SH, "_stems", lambda d, info: (z, z, SR, 0, 1.0))
    with pytest.raises(P.UserError, match="太短"):   # 不能把負的結尾當成從歌曲尾端倒數
        SH.mix_take(tmp_path, "t1", {"range": "take"})


@pytest.mark.parametrize("reverb, song_s, dur", [("light", 10, 2.5), ("light", 2, 1.0), ("none", 10, 1.0)])
def test_mix_take_range_take_includes_tail(SH, tmp_path, monkeypatch, reverb, song_s, dur):
    _take(tmp_path, _voice(1.0), start=1.0)
    z = np.zeros((2, song_s * SR), np.float32)
    monkeypatch.setattr(SH, "_stems", lambda d, info: (z, z, SR, 0, 1.0))
    y, _, timing = SH.mix_take(tmp_path, "t1", {"range": "take", "reverb": reverb})
    assert y.shape == (2, int(dur * SR)) and timing["dur"] == pytest.approx(dur)


def test_export_without_pedalboard_has_no_reverb_tail(share_module, tmp_path, monkeypatch):
    """沒裝 pedalboard：不做美化、殘響，照樣能匯出，也不能多出 1.5 秒的空白尾音。"""
    monkeypatch.setitem(sys.modules, "pedalboard", None)
    _take(tmp_path, _voice(1.0), start=1.0)
    assert share_module.vocal_track(tmp_path, "t1", {"reverb": "hall"}, SR, 10 * SR).shape == (10 * SR,)
    z = np.zeros((2, 10 * SR), np.float32)
    monkeypatch.setattr(share_module, "_stems", lambda d, info: (z, z, SR, 0, 1.0))
    y, _, timing = share_module.mix_take(tmp_path, "t1", {"range": "take", "reverb": "light"})
    assert y.shape == (2, SR) and timing["dur"] == pytest.approx(1.0) and np.abs(y).max() > 0.1


def test_suggest_balance_puts_voice_3_db_above_the_bed(SH, tmp_path, monkeypatch):
    """單聲道（沒有殘響）和雙聲道（有殘響）的人聲都要算出同樣意義的建議音量。"""
    _take(tmp_path, _voice(2.0), start=1.0)
    t = np.arange(5 * SR) / SR
    inst = np.stack([0.4 * np.sin(2 * np.pi * 330 * t)] * 2).astype(np.float32)
    monkeypatch.setattr(SH, "_stems", lambda d, info: (np.zeros_like(inst), inst, SR, 0, 1.0))
    got = {}
    for reverb in ("none", "light"):
        opts = {"polish": True, "reverb": reverb}
        got[reverb] = SH.suggest_balance(tmp_path, "t1", opts)["vocal_db"]
        voice = SH.vocal_track(tmp_path, "t1", opts, SR, inst.shape[1])[..., SR:3 * SR]
        above = 20 * np.log10(np.sqrt(np.mean(voice ** 2)) / np.sqrt(np.mean(inst ** 2))) + got[reverb]
        assert above == pytest.approx(3.0, abs=1.0)
    assert got["none"] == pytest.approx(got["light"], abs=1.0)

    # 只有一邊有聲音：平均功率少 3 dB，建議音量要多 3 dB（只看左聲道是 0、先混成單聲道是 6）
    v = SH.vocal_track(tmp_path, "t1", {"reverb": "none"}, SR, inst.shape[1]) * 2
    one_side = []
    for pair in ((v, v), (v, np.zeros_like(v))):
        monkeypatch.setattr(SH, "vocal_track", lambda *a, pair=pair: np.stack(pair))
        one_side.append(SH.suggest_balance(tmp_path, "t1")["vocal_db"])
    assert one_side[1] - one_side[0] == pytest.approx(3.0, abs=0.5)


def test_limiter_only_releases_after_the_peak(share_module):
    x = np.full(2 * SR, 0.5, np.float32)
    x[SR] = 1.5
    gain = share_module.peak_limit(x, SR)[0] / x
    ceil = 10 ** (-1 / 20)
    assert np.abs(x * gain).max() <= ceil + 1e-6
    assert gain[:SR - int(0.01 * SR)].min() == pytest.approx(1.0, abs=1e-6)   # 峰值前 10 ms 以前完全不動
    assert gain[SR - int(0.002 * SR)] == pytest.approx(ceil / 1.5, abs=1e-3)   # 前瞻：峰值到之前已經壓好
    assert gain[SR + int(0.025 * SR)] == pytest.approx(ceil / 1.5, abs=1e-3)   # 放開：先撐住
    assert ceil / 1.5 < gain[SR + int(0.06 * SR)] < 1.0                        # 再慢慢回來
    assert gain[SR + int(0.1 * SR)] > 0.95
    assert np.diff(gain[SR + int(0.01 * SR):]).min() > -1e-6                   # 放開中不會又掉下去
    assert gain[int(1.6 * SR):].min() == pytest.approx(1.0, abs=1e-6)


@pytest.mark.parametrize("gap", [0.05, 0.1, 0.145, 0.3])
def test_limiter_later_peak_does_not_pull_the_release_down_early(share_module, gap):
    one = np.full(2 * SR, 0.5, np.float32)
    one[SR] = 1.5
    two = one.copy()
    second = SR + int(gap * SR)
    two[second] = 2.0
    a, b = share_module.peak_limit(one, SR)[0] / one, share_module.peak_limit(two, SR)[0] / two
    until = second - int(0.01 * SR)   # 第二峰進入 5 ms 前瞻之前，和只有一個峰值完全一樣
    assert np.abs(a[:until] - b[:until]).max() < 1e-6
    assert np.abs(np.diff(b)).max() < 0.01   # 沒有瞬間跳動


@pytest.mark.parametrize("sr", [100, 700, 8000, SR])
@pytest.mark.parametrize("amp", [1.5, 1e4, 1e8])
def test_limiter_stays_finite_for_extreme_input(share_module, sr, amp):
    y = share_module.peak_limit(np.full(40000, amp, np.float32), sr)
    assert y == pytest.approx(np.full_like(y, 10 ** (-1 / 20)), rel=1e-3)   # 整段超限：全部壓到上限，不是 NaN 或靜音


def test_pure_dc_stays_silent(SH):
    assert not SH.polish_vocal(np.full((1, 10 * SR), 0.1, np.float32), SR, "none").any()


def test_limiter_release_is_the_same_across_chunk_boundaries(share_module):
    chunk = int(20 * 0.03 * SR)   # share._release 的分段長度
    x = np.full(2 * SR, 0.5, np.float32)
    x[chunk - 100] = 1.5   # 峰值在分段交界前一點
    y = np.full(2 * SR, 0.5, np.float32)
    y[5000] = 1.5
    g1, g2 = share_module.peak_limit(x, SR)[0] / x, share_module.peak_limit(y, SR)[0] / y
    n = 6000
    assert np.abs(g1[chunk - 100:chunk - 100 + n] - g2[5000:5000 + n]).max() < 1e-5


def test_limiter_keeps_ceiling_with_many_peaks(share_module):
    rng = np.random.default_rng(1)
    x = (rng.standard_normal((2, 2 * SR)) * 0.4).astype(np.float32)
    x[:, ::7000] *= 4
    y = share_module.peak_limit(x, SR)
    assert np.abs(y).max() <= 10 ** (-1 / 20) + 1e-6
    assert np.all(np.abs(y) <= np.abs(x) + 1e-6)
