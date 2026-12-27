"""fork（第 7 批 7b-1）：讀音訊不載入 librosa。

伺服器只剩 pipeline.read_audio 會載入 librosa（連帶 numba、llvmlite：working set 約 +86 MB，第一次多 0.9 秒，
伺服器行程不必載入）。這裡照 librosa 0.11 的 load(path, sr=sr, mono=mono) 用 soundfile 讀檔的那條路寫，
數值逐值相同（tests/test_audio_io.py 和 librosa.load 比）。只 import 標準庫、numpy、soundfile、soxr；
只有音訊有 NaN、Inf 時才載入 librosa，丟和它相同的例外。
"""
from __future__ import annotations

import contextlib
import io
import re
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO

import numpy as np
import soundfile as sf
import soxr

# load_ffmpeg 只准用這些。ffmpeg 就算只要輸出音訊，也會為了判斷格式執行影像解碼器：惡意的檔案改名成 .m4a，
# 就能碰到影像解碼器的漏洞（例如 MagicYUV，CVE-2026-8461）。使用者自己裝的 ffmpeg 可能很舊，不能只靠升級套件。
DECODERS = ("aac,aac_latm,ac3,eac3,alac,mp2,mp2float,mp3,mp3float,opus,libopus,vorbis,libvorbis,flac,speex,"
            "wmav1,wmav2,wmapro,wmalossless,wmavoice,adpcm_ms,adpcm_ima_wav,gsm_ms,pcm_alaw,pcm_mulaw,pcm_u8,pcm_s8,"
            "pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be,pcm_s32le,pcm_s32be,pcm_f32le,pcm_f32be,pcm_f64le,pcm_f64be")
DEMUXERS = "mov,asf,aac,matroska,ogg,mp3,flac,wav,w64,aiff,au,caf,ac3,eac3,avi,flv,mpeg,mpegts"
# AIFF、RF64、CAF、W64、AU、FLAC（沒寫總長度的）的開頭：24 位元、float 不能先變成 16 位元（超過 1.0 的會被截掉）
PRECISE = (b"FORM", b"RF64", b"caff", b"riff", b".snd", b"fLaC")
# ffmpeg 解碼後最多幾個位元組（CD 音質約 3 小時 20 分）：很小的檔案可以解出幾十 GB 的靜音，全部收進記憶體會讓整台電腦停住
MAX_PCM = 2 << 30


class TooLong(sf.SoundFileRuntimeError):
    """解碼後超過 MAX_PCM。"""


# MP3 每一格的開頭；條件和 libsndfile 認 MP3 的方式相同（版本、層、位元率、取樣率不是保留值）
_MPEG = re.compile(rb"\xff[\xe2-\xe7\xf2-\xf7\xfa-\xff][%s]" % re.escape(bytes(b for b in range(0xF0) if b & 12 != 12)))


# 空的 ID3 標籤。從檔案物件讀、開頭又沒有標籤的 MP3，libsndfile 會先去看目前磁碟的 \rsrc，有這個檔案就當成 SD2 解析
_ID3 = b"ID3\x04\0\0\0\0\0\x0a" + bytes(10)


class _Tail:
    """檔案從 start 開始的內容，前面接上 head。給 soundfile 讀，大的 WAV 才不必多一份整檔在記憶體。"""
    def __init__(self, f: BinaryIO, start: int, head: bytes = b""):
        self.f, self.start, self.head, self.at = f, start, head, 0
        self.size = len(head) + f.seek(0, 2) - start

    def tell(self) -> int:
        return self.at

    def seek(self, n: int, whence: int = 0) -> int:
        self.at = max(0, n + (0, self.at, self.size)[whence])   # 找檔尾 128 位元組的標籤時，檔案可能沒那麼長
        return self.at

    def read(self, n: int) -> bytes:   # 要一次讀滿：libsndfile 把讀不滿當成檔案結尾
        out = self.head[self.at:self.at + n]
        self.f.seek(self.start + max(0, self.at - len(self.head)))
        out += self.f.read(n - len(out))
        self.at += len(out)
        return out


def _pcm_wav(f: BinaryIO, path: Path, first: int) -> str | _Tail | None:
    """第一個 fmt 是 PCM、float 才收。first 是第一個區塊的位置。"""
    at = first
    for _ in range(100):
        f.seek(at)
        c = f.read(36)
        if len(c) < 8 or min(c[:4]) < 32 or max(c[:4]) > 126:
            break
        size = int.from_bytes(c[4:8], "little")
        if c[:4] == b"fmt ":
            # 1 是 PCM、3 是 float；0xFFFE 的真正格式在後面的 SubFormat（區塊夠長才有，不然讀到的是下一個區塊）。
            # 檔案在中間斷掉時長度不夠，不會相同
            if (c[32:36] if c[8:10] == b"\xfe\xff" and size >= 40 else c[8:10] + b"\0\0") not in (b"\1\0\0\0", b"\3\0\0\0"):
                break
            if at == first:
                return str(path)
            # libsndfile 不一定照區塊寫的大小往下跳（例如 smpl），可能先看到藏在別的區塊裡的另一個 fmt：
            # 前面的區塊都拿掉，它看到的第一個 fmt 就是檢查過的這一個
            left = min(4 + f.seek(0, 2) - at, 0xFFFFFFFF)
            return _Tail(f, at, b"RIFF" + left.to_bytes(4, "little") + b"WAVE")
        at += 8 + size + (size & 1)
    return None


def _for_libsndfile(f: BinaryIO, path: Path) -> str | _Tail | None:
    """回傳要交給 libsndfile 讀的東西（路徑或 _Tail），None 是不交給它。只收 MP3、FLAC、OGG 和 PCM／float 的 WAV。
    它看內容、不看副檔名，IRCAM、MAT4 改名成 .wav 也會照樣解析；這些格式的漏洞（CVE-2025-52194、CVE-2026-37555、
    CVE-2026-88372）只在主線修好，2023 年的 1.2.2 之後沒有發行新版。"""
    at, head = 0, f.read(12)
    for _ in range(8):   # ID3 標籤後面可以接任何格式
        if head[:3] != b"ID3" or len(head) < 10:
            break
        at += 10 + sum((b & 0x7F) << s for b, s in zip(head[6:10], (21, 14, 7, 0), strict=True))
        f.seek(at)
        head = f.read(12)
    if head[:4] in (b"fLaC", b"OggS") or _MPEG.match(head):
        return str(path)
    if head[:4] == b"RIFF" and head[8:] == b"WAVE":
        return _pcm_wav(f, path, at + 12)
    # 標籤後面有雜訊、補零的 MP3：改用 ffmpeg 會晚 1105 個取樣以上，已經匯入的歌重新分離會和歌詞對不齊。
    # 從第一格開始交給它，就不會被認成別的格式；最多找 64 KB，和 libsndfile 用的 mpg123 相同
    if Path(path).suffix.lower() == ".mp3":
        f.seek(at)
        if m := _MPEG.search(f.read(65536)):
            return _Tail(f, at + m.start(), _ID3)
    return None


def load_audio(path: Path, sr: int, mono: bool) -> np.ndarray:
    """回傳 (ch, n) 或 (n,) 的 float32，和 librosa.load(path, sr=sr, mono=mono)[0] 相同。

    soundfile 讀不了，或不是交給它讀的格式時，丟 sf.SoundFileRuntimeError（要不要改用 load_ffmpeg 由呼叫的人決定）；
    太長時是 TooLong，改用 load_ffmpeg 也一樣。
    有 NaN、Inf 時丟 librosa 的 ParameterError：librosa 的 to_mono、resample 一開始都會檢查（valid_audio），
    這不是「soundfile 讀不了」，不能改用 ffmpeg。"""
    try:
        with open(path, "rb") as f:
            src = _for_libsndfile(f, path)
            if src is None:
                raise sf.SoundFileRuntimeError(f"不是直接讀取的音訊格式：{path}")
            return _load(src, sr, mono)
    except OSError as e:
        raise sf.LibsndfileError(2, f"讀不到 {path}：") from e   # 2：System error，和 libsndfile 自己開檔失敗相同


def load_ffmpeg(exe: str, path: Path, sr: int, mono: bool) -> np.ndarray:
    """soundfile 讀不了的檔案（m4a、aac、wma…）用 ffmpeg 解碼。和 librosa.load 退回 audioread 時逐值相同，但限制能用的解碼器；
    PRECISE 的格式讀成 float，和以前用 libsndfile 讀的相同。
    讀不了時丟 sf.SoundFileRuntimeError（太長時是 TooLong）。解碼到一半失敗不會報錯，只會變短（和 audioread 相同）。"""
    import gpu_worker as G
    codec = "pcm_s16le"
    with contextlib.suppress(OSError), open(path, "rb") as f:
        if f.read(4) in PRECISE:
            codec = "pcm_f32le"
    try:
        with subprocess.Popen([exe, "-v", "error", "-nostdin", "-codec_whitelist", DECODERS, "-format_whitelist", DEMUXERS,
                               "-protocol_whitelist", "file", "-i", str(path), "-f", "wav", "-c:a", codec, "-fs", str(MAX_PCM), "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=0x08000000 if sys.platform == "win32" else 0) as p:   # 不要跳出黑色視窗
            try:
                G._bind_to_job(p)   # 練唱台關掉時跟著結束，不會在背景繼續解碼
                out, err = p.communicate(timeout=600)
            except BaseException:
                p.kill()
                raise
    except (OSError, subprocess.TimeoutExpired) as e:   # 開不起來、卡住
        raise sf.SoundFileRuntimeError(f"ffmpeg 讀不了：{e}") from e
    if len(out) >= MAX_PCM:   # -fs：寫到這麼多就停，後面的都不見了
        raise TooLong(f"解碼後超過 {MAX_PCM >> 30} GB：{path}")
    try:
        y = _load(io.BytesIO(out), sr, mono)
    except TooLong:
        raise
    except sf.SoundFileRuntimeError:
        y = np.empty(0)
    if not y.size:
        raise sf.SoundFileRuntimeError("ffmpeg 讀不了：" + err.decode("utf-8", "replace")[-300:])
    return y


def check_length(f: sf.SoundFile, sr: int, slow: int = 1) -> None:
    """整檔讀進記憶體之前先擋掉太長的；sr：讀完要轉成的取樣率（0：不轉）；slow：可以比匯入的上限長幾倍（放慢過的版本）。"""
    if f.frames == 2 ** 63 - 1:   # 沒寫總長度的 FLAC（邊錄邊寫的）：libsndfile 讀不了
        raise sf.SoundFileRuntimeError("不知道音訊有多長")
    # 同 load_ffmpeg：很小的 OGG、FLAC 也能解出幾十 GB。轉成 sr 之後會變長的（8 kHz 的錄音、檔頭寫 1 Hz 的）算轉完的長度
    # 單聲道照雙聲道算：匯入後一律存成雙聲道，不然匯入會過，分離完才讀不了
    if f.frames * max(1, sr / f.samplerate) * max(2, f.channels) * 2 >= MAX_PCM * slow:
        raise TooLong(f"解碼後超過 {MAX_PCM * slow >> 30} GB")


def _load(src: str | io.BytesIO | _Tail, sr: int, mono: bool) -> np.ndarray:
    with sf.SoundFile(src) as f:
        sr_native = f.samplerate
        check_length(f, sr)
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
