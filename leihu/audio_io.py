"""fork（第 7 批 7b-1）：讀音訊不載入 librosa。

伺服器只剩 pipeline.read_audio 會載入 librosa（連帶 numba、llvmlite：working set 約 +86 MB，第一次多 0.9 秒，
docs/batch7b-plan.md 第 2 節）。這裡照 librosa 0.11 的 load(path, sr=sr, mono=mono) 用 soundfile 讀檔的那條路寫，
數值逐值相同（tests/test_audio_io.py 和 librosa.load 比）。只 import numpy、soundfile、soxr；
只有音訊有 NaN、Inf 時才載入 librosa，丟和它相同的例外。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf
import soxr


def load_audio(path: Path, sr: int, mono: bool) -> np.ndarray:
    """回傳 (ch, n) 或 (n,) 的 float32，和 librosa.load(path, sr=sr, mono=mono)[0] 相同。

    soundfile 讀不了時丟 sf.SoundFileRuntimeError（要不要退回 audioread 由呼叫的人決定）。
    有 NaN、Inf 時丟 librosa 的 ParameterError：librosa 的 to_mono、resample 一開始都會檢查（valid_audio），
    這不是「soundfile 讀不了」，不能退回 audioread。"""
    with sf.SoundFile(str(path)) as f:
        sr_native = f.samplerate
        if f.subtype == "OPUS":   # libsndfile 1.2.2 開檔後直接讀會偏移 24 個取樣（0.5 毫秒），先回到開頭就和 ffmpeg 相同
            f.seek(0)
        y = f.read(frames=-1, dtype="float32", always_2d=False).T
    if mono:
        _check_finite(y)   # librosa.to_mono
        if y.ndim > 1:
            y = np.mean(y, axis=tuple(range(y.ndim - 1)))
    _check_finite(y)   # librosa.resample：平均可能溢位成 Inf，所以平均後要再查一次
    if sr_native == sr:
        return y
    # librosa.resample(res_type="soxr_hq", fix=True)：長度用它的浮點算法，整數運算偶爾差 1 個取樣
    n = int(np.ceil(y.shape[-1] * (float(sr) / sr_native)))
    z = np.apply_along_axis(soxr.resample, axis=-1, arr=y, in_rate=sr_native, out_rate=sr, quality="soxr_hq")
    if z.shape[-1] > n:
        z = z[..., :n]
    elif z.shape[-1] < n:
        z = np.pad(z, [(0, 0)] * (z.ndim - 1) + [(0, n - z.shape[-1])], mode="constant")
    return np.asarray(z, dtype=y.dtype)


def _check_finite(y: np.ndarray) -> None:
    """librosa.util.valid_audio 的 NaN／Inf 檢查（其他條件 soundfile 讀出來的一定符合）。"""
    if not np.isfinite(y).all():
        from librosa.util.exceptions import ParameterError
        raise ParameterError("Audio buffer is not finite everywhere")
