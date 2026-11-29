"""第 7 批 7b-1：伺服器讀音訊不載入 librosa（docs/batch7b-plan.md 3.2、3.3）。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
FORMATS = ("wav", "flac", "ogg", "mp3")


def _write(path: Path, channels: int, sr: int, n: int | None = None) -> Path:
    n = n or sr // 5
    t = np.arange(n) / sr
    y = np.stack([0.3 * np.sin(2 * np.pi * (220 + 110 * c) * t) for c in range(channels)], axis=1)
    y += np.random.default_rng(channels * sr).standard_normal(y.shape) * 0.01
    sf.write(str(path), y if channels > 1 else y[:, 0], sr)
    return path


@pytest.mark.parametrize("fmt", FORMATS)
def test_load_audio_matches_librosa(tmp_path, fmt):
    """和 librosa.load(path, sr=, mono=) 逐值相同：格式、聲道數、原取樣率、目標取樣率、mono 都換一遍。"""
    import librosa

    from leihu.audio_io import load_audio

    for channels in (1, 2, 3):
        if fmt == "mp3" and channels > 2:
            continue   # MP3 最多 2 聲道
        for src_sr in (22050, 44100, 48000):
            p = _write(tmp_path / f"a{channels}_{src_sr}.{fmt}", channels, src_sr)
            for sr in (16000, 44100):
                for mono in (False, True):
                    want, _ = librosa.load(str(p), sr=sr, mono=mono)
                    got = load_audio(p, sr, mono)
                    case = (fmt, channels, src_sr, sr, mono)
                    assert got.dtype == want.dtype and got.shape == want.shape, case
                    assert np.array_equal(got, want), case


@pytest.mark.parametrize("fallback", (True, False))
def test_read_audio_shape_and_values(tmp_path, app_module, fallback):
    """read_audio 回傳的形狀不變：立體聲取前兩軌，單聲道複製成兩軌；mono 時是一維。數值和 librosa.load 相同。"""
    import librosa

    import pipeline as P

    for channels in (1, 2, 3):
        p = _write(tmp_path / f"b{channels}.flac", channels, 48000)
        y = P.read_audio(p, fallback=fallback)
        want, _ = librosa.load(str(p), sr=P.SR, mono=False)
        want = np.stack([want, want]) if want.ndim == 1 else want[:2]
        assert y.dtype == np.float32 and np.array_equal(y, want)
        m = P.read_audio(p, sr=P.PITCH_SR, mono=True, fallback=fallback)
        assert m.ndim == 1 and np.array_equal(m, librosa.load(str(p), sr=P.PITCH_SR, mono=True)[0])


def test_read_audio_fallback_uses_librosa_when_soundfile_fails(tmp_path, app_module, monkeypatch):
    """soundfile 讀不了（例如 m4a）時，fallback=True 才退回 librosa.load（audioread），而且先準備好 ffmpeg。"""
    import librosa

    import pipeline as P

    bad = tmp_path / "song.m4a"
    bad.write_bytes(b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 64)
    calls = []
    monkeypatch.setattr(P, "ffmpeg_path", lambda: calls.append("ffmpeg"))
    monkeypatch.setattr(librosa, "load", lambda path, sr, mono: (calls.append(path) or np.zeros(10, np.float32), sr))
    y = P.read_audio(bad)
    assert calls == ["ffmpeg", str(bad)] and y.shape == (2, 10)
    calls.clear()
    with pytest.raises(sf.SoundFileRuntimeError):
        P.read_audio(bad, fallback=False)
    assert calls == []


def _nan_wav(path: Path, sr: int) -> Path:
    y = np.zeros((sr // 10, 2), np.float32)
    y[100, 0], y[200, 1] = np.nan, np.inf
    sf.write(str(path), y, sr, subtype="FLOAT")
    return path


def test_non_finite_audio_raises_without_audioread(tmp_path, app_module, monkeypatch):
    """含 NaN、Inf 的浮點 WAV：librosa 一定丟錯（valid_audio），新的讀法也要丟錯，而且不算 soundfile 讀不了、不退回 audioread。"""
    import librosa

    import pipeline as P
    from leihu.audio_io import load_audio

    for sr in (P.SR, 48000):
        p = _nan_wav(tmp_path / f"nan{sr}.wav", sr)
        for mono in (False, True):
            with pytest.raises(librosa.util.exceptions.ParameterError):
                librosa.load(str(p), sr=P.SR, mono=mono)
            with pytest.raises(ValueError):
                load_audio(p, P.SR, mono)
    monkeypatch.setattr(librosa, "load", lambda *a, **k: pytest.fail("不能退回 librosa"))
    for mono in (False, True):
        with pytest.raises(ValueError):
            P.read_audio(tmp_path / "nan48000.wav", mono=mono)


def test_step_import_non_finite_is_user_error_and_keeps_original(tmp_path, app_module):
    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    src = _nan_wav(d / "original.wav", 48000)
    with pytest.raises(P.UserError):
        P.step_import(d, lambda *a: None)
    assert src.exists()


def test_server_paths_do_not_load_librosa(tmp_path):
    """伺服器平常的路徑（讀 flac、wav、mp3，算響度、限幅、重新取樣、移調）都不能載入 librosa、numba、llvmlite。"""
    for ext, sr in (("flac", 44100), ("wav", 48000), ("mp3", 44100)):
        _write(tmp_path / f"a.{ext}", 2, sr, sr)
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "import app, pipeline as P, share\n"
        "for p in sorted(Path(sys.argv[1]).glob('a.*')):\n"
        "    y = P.read_audio(p)\n"
        "    P.read_audio(p, sr=P.PITCH_SR, mono=True)\n"
        "    P.integrated_loudness(y, P.SR)\n"
        "    share.peak_limit(y, P.SR)\n"
        "    share._resample(y, P.SR, 48000)\n"
        "    P.shift_audio(y, P.SR, 2, 1.0)\n"
        "print(sorted({'librosa', 'numba', 'llvmlite'} & set(sys.modules)))\n"
    )
    env = dict(os.environ, LIANTAI_DATA=str(tmp_path / "data"))
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=ROOT, env=env, capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-800:]
    assert r.stdout.decode().strip().splitlines()[-1] == "[]"
