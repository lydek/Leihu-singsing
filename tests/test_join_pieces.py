"""join_pieces：各段分開移調、相位對不上時，接縫處音量不凹下去；同相時不改聲音；位移不超過 5 ms、不累積。"""

from __future__ import annotations

import numpy as np
import pytest

SECS = 20   # 切成 4 段、3 個接縫


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


def _cut(P, ref, n, speed):
    """假裝移調後的各段：從應有的結果 ref 上，照 shift_piece 的範圍（前後多 1 秒）切下來。"""
    bounds = P.shift_parts(n, P.SR)
    pieces = []
    for a, b in bounds:
        sa, sb = max(0, a - P.SR), min(n, b + P.SR)
        pieces.append((ref[:, round(sa / speed):round(sb / speed)].copy(), sa))
    return pieces, bounds


def _noise(seed, n):
    return (0.2 * np.random.default_rng(seed).standard_normal((2, n))).astype(np.float32)


def _rms(x):
    return float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))


@pytest.mark.parametrize("level", [1.0, 1e-5])
@pytest.mark.parametrize("speed", [0.5, 1.0, 1.5])
def test_same_signal_unchanged(P, speed, level):
    n = SECS * P.SR + 123
    ref = _noise(0, round(n / speed)) * np.float32(level)
    pieces, bounds = _cut(P, ref, n, speed)
    assert np.abs(P.join_pieces(pieces, bounds, n, P.SR, speed) - ref).max() <= 1e-6 * np.abs(ref).max()


def test_periodic_signal_stays_in_place(P):
    """週期性的聲音有好幾個一樣好的位置：原本就對齊時不能移一個週期（後面的鼓點會跟著跑掉）。"""
    n = SECS * P.SR
    ref = np.tile(0.3 * np.sin(2 * np.pi * 300 * np.arange(n) / P.SR).astype(np.float32), (2, 1))
    ref[:, 8 * P.SR] = 0.9
    pieces, bounds = _cut(P, ref, n, 1.0)
    assert np.abs(P.join_pieces(pieces, bounds, n, P.SR, 1.0) - ref).max() < 1e-6


def test_every_seam_is_realigned(P):
    """每段各偏一點（前後都有，最後一段要往後找）：每個接縫都要對回原位。"""
    n = SECS * P.SR
    wide = _noise(0, n + 2000)
    ref = wide[:, 1000:1000 + n]
    bounds = P.shift_parts(n, P.SR)
    pieces = []
    for (a, b), late in zip(bounds, (0, 150, -100, -80), strict=True):
        sa, sb = max(0, a - P.SR), min(n, b + P.SR)
        pieces.append((wide[:, 1000 + sa + late:1000 + sb + late].copy(), sa))
    out = P.join_pieces(pieces, bounds, n, P.SR, 1.0)
    keep = n - int(0.005 * P.SR)   # 歌的最後 5 ms 沒有多帶的聲音可讀
    assert np.abs(out[:, :keep] - ref[:, :keep]).max() < 1e-6


def test_louder_join_does_not_clip(P):
    n = SECS * P.SR
    bounds = P.shift_parts(n, P.SR)
    pieces = []
    for i, (a, b) in enumerate(bounds):
        sa, sb = max(0, a - P.SR), min(n, b + P.SR)
        pieces.append((np.random.default_rng(i).uniform(-0.99, 0.99, (2, sb - sa)).astype(np.float32), sa))
    assert np.abs(P.join_pieces(pieces, bounds, n, P.SR, 1.0)).max() <= 1.0 + 1e-6


def test_uncorrelated_pieces_keep_level_and_time(P):
    n = SECS * P.SR
    bounds = P.shift_parts(n, P.SR)
    pieces = []
    for i, (a, b) in enumerate(bounds):
        sa, sb = max(0, a - P.SR), min(n, b + P.SR)
        pieces.append((_noise(i + 1, sb - sa), sa))
    out = P.join_pieces(pieces, bounds, n, P.SR, 1.0)
    half = int(0.01 * P.SR)
    for a, _ in bounds[1:]:
        assert abs(20 * np.log10(_rms(out[:, a - half:a + half]) / 0.2)) < 1.0   # 線性淡化是 -2.8 dB
    reach = int(0.005 * P.SR)
    for (seg, sa), (a, b) in zip(pieces, bounds, strict=True):   # 每一段中間原封不動，位置最多差 5 ms（不累積）
        mid = (a + b) // 2
        assert any(np.array_equal(out[:, mid:mid + 1000], seg[:, mid - sa + k:mid - sa + k + 1000])
                   for k in range(-reach, reach + 1))


def test_out_of_phase_piece_is_aligned(P):
    """第二段整段反相（220 Hz 差半個週期）：線性淡化在中點會完全抵消。"""
    n = SECS * P.SR
    ref = np.tile(0.3 * np.sin(2 * np.pi * 220 * np.arange(n) / P.SR).astype(np.float32), (2, 1))
    pieces, bounds = _cut(P, ref, n, 1.0)
    pieces[1] = (-pieces[1][0], pieces[1][1])
    out = P.join_pieces(pieces, bounds, n, P.SR, 1.0)
    seam = bounds[1][0]
    cycle = round(P.SR / 220)
    for at in range(seam - int(0.03 * P.SR), seam + int(0.03 * P.SR), cycle):
        assert abs(20 * np.log10(_rms(out[:, at:at + cycle]) / _rms(ref[:, at:at + cycle]))) < 0.5


def test_silence_stays_silent(P):
    n = SECS * P.SR
    pieces, bounds = _cut(P, np.zeros((2, n), np.float32), n, 1.0)
    out = P.join_pieces(pieces, bounds, n, P.SR, 1.0)
    assert not np.any(out) and np.isfinite(out).all()


def test_same_signal_above_full_scale_stays_finite(P):
    """兩段完全相同、接縫處又超過滿刻度：捨入會讓線性淡化比峰值多一點點，不能因此除以 0 變成雜訊。"""
    n = SECS * P.SR
    ref = np.full((2, n), 1.3, np.float32)
    pieces, bounds = _cut(P, ref, n, 1.0)
    assert np.abs(P.join_pieces(pieces, bounds, n, P.SR, 1.0) - ref).max() < 1e-5
