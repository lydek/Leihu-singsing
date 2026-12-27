"""第 7 批 7b-1：伺服器讀音訊不載入 librosa。"""
from __future__ import annotations

import os
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
FORMATS = ("wav", "flac", "ogg", "mp3")


def _write(path: Path, channels: int, sr: int, n: int | None = None) -> Path:
    n = sr // 5 if n is None else n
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


def test_read_audio_uses_ffmpeg_only_when_allowed(tmp_path, app_module, monkeypatch):
    """soundfile 讀不了（例如 m4a）時，fallback=True 才改用 ffmpeg；找不到 ffmpeg 時照 soundfile 的錯誤丟出來。"""
    import leihu.audio_io as A
    import pipeline as P

    bad = tmp_path / "song.m4a"
    bad.write_bytes(b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 64)
    calls = []
    monkeypatch.setattr(P, "ffmpeg_path", lambda: calls.append("find") or "ff.exe")
    monkeypatch.setattr(A, "load_ffmpeg", lambda exe, path, sr, mono: calls.append((exe, path)) or np.zeros(10, np.float32))
    y = P.read_audio(bad)
    assert calls == ["find", ("ff.exe", bad)] and y.shape == (2, 10)
    calls.clear()
    with pytest.raises(sf.SoundFileRuntimeError):
        P.read_audio(bad, fallback=False)
    assert calls == []
    monkeypatch.setattr(P, "ffmpeg_path", lambda: None)
    with pytest.raises(sf.SoundFileRuntimeError):
        P.read_audio(bad)
    assert calls == []


def _ffmpeg(*args) -> str:
    import imageio_ffmpeg

    exe = imageio_ffmpeg.get_ffmpeg_exe()
    if args:
        subprocess.run([exe, "-y", "-v", "error", *map(str, args)], check=True, capture_output=True)
    return exe


@pytest.mark.parametrize("name, codec", [
    ("a.m4a", "aac"), ("b.m4a", "alac"), ("a.aac", "aac"), ("a.wma", "wmav2"), ("a.webm", "libopus"),
    ("a.mka", "libvorbis"), ("a.mp4", "ac3")])
@pytest.mark.parametrize("channels", [1, 2])
def test_load_ffmpeg_matches_audioread(tmp_path, monkeypatch, name, codec, channels):
    """限制解碼器之後，匯入的格式照樣讀得到，而且和原本的 librosa.load（audioread 開 ffmpeg）逐值相同。"""
    import audioread.ffdec as ffdec
    import librosa

    from leihu.audio_io import load_audio, load_ffmpeg

    p = tmp_path / name
    exe = _ffmpeg("-i", _write(tmp_path / "s.wav", channels, 48000), "-c:a", codec, p)
    monkeypatch.setattr(ffdec, "COMMANDS", (exe,))
    for sr, mono in ((44100, False), (16000, True), (48000, False)):
        with pytest.raises(sf.SoundFileRuntimeError):
            load_audio(p, sr, mono)
        want, _ = librosa.load(ffdec.FFmpegAudioFile(str(p)), sr=sr, mono=mono)
        got = load_ffmpeg(exe, p, sr, mono)
        assert got.dtype == np.float32 and np.array_equal(got, want), (name, sr, mono)


@pytest.mark.parametrize("fmt, subtype", [
    ("AIFF", "PCM_16"), ("AIFF", "PCM_24"), ("AIFF", "FLOAT"), ("RF64", "PCM_24"), ("RF64", "FLOAT"), ("CAF", "FLOAT"),
    ("W64", "PCM_24"), ("AU", "FLOAT")])
def test_ffmpeg_keeps_what_libsndfile_used_to_read(tmp_path, fmt, subtype):
    """不再交給 libsndfile 的格式：24 位元不降成 16 位元，float 超過 1.0 的不截掉，和以前直接讀的逐值相同。"""
    from leihu.audio_io import load_audio, load_ffmpeg

    p = tmp_path / "a.wav"
    sf.write(str(p), np.random.default_rng(2).uniform(-1.5, 1.5, (20000, 2)), 48000, format=fmt, subtype=subtype)
    want = sf.read(str(p), dtype="float32")[0].T
    assert np.abs(want).max() > (1.4 if subtype == "FLOAT" else 0.99)
    with pytest.raises(sf.SoundFileRuntimeError, match="不是直接讀取"):
        load_audio(p, 48000, False)
    assert np.array_equal(load_ffmpeg(_ffmpeg(), p, 48000, False), want)


def test_load_ffmpeg_stops_at_the_size_limit(tmp_path, monkeypatch):
    """很小的檔案可以解出幾十 GB 的靜音：到上限就停、說太長，不能把記憶體吃光，也不能只匯入前面一段。"""
    import leihu.audio_io as A
    import pipeline as P

    src = tmp_path / "a.webm"
    exe = _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "60", "-c:a", "libopus", "-b:a", "6k", src)
    assert src.stat().st_size < 60_000 and A.load_ffmpeg(exe, src, 48000, False).shape == (2, 60 * 48000)
    monkeypatch.setattr(A, "MAX_PCM", 1 << 20)
    got, real = [], subprocess.Popen.communicate
    monkeypatch.setattr(subprocess.Popen, "communicate", lambda self, **k: (got.append(real(self, **k)), got[-1])[1])
    with pytest.raises(A.TooLong):
        A.load_ffmpeg(exe, src, 48000, False)
    assert len(got[0][0]) < 2 << 20   # ffmpeg 自己停下來，不是全部收完才檢查
    monkeypatch.setattr(P, "ffmpeg_path", lambda: exe)
    with pytest.raises(P.UserError, match="太長"):
        P._read_original(src)


@pytest.mark.parametrize("name", ["a.ogg", "a.flac"])
def test_compressed_audio_over_the_limit_is_refused_before_decoding(tmp_path, monkeypatch, name):
    """libsndfile 直接讀的 OGG、FLAC 也一樣：開檔就知道多長，不用先解碼，也不用再請 ffmpeg 解一次。"""
    import leihu.audio_io as A
    import pipeline as P

    src = tmp_path / name
    _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "5", *(["-c:a", "libopus"] if name == "a.ogg" else []), src)
    size = 5 * 48000 * 2 * 2
    monkeypatch.setattr(A, "MAX_PCM", size + 1)
    assert P._read_original(src).shape[0] == 2
    monkeypatch.setattr(A, "MAX_PCM", size)

    def boom(*a, **k):
        raise AssertionError("不該解碼")
    monkeypatch.setattr(A, "load_ffmpeg", boom)
    monkeypatch.setattr(sf.SoundFile, "read", boom)
    with pytest.raises(P.UserError, match="太長"):
        P._read_original(src)


@pytest.mark.parametrize("sr", [8000, 1])
def test_audio_that_grows_when_resampled_counts_the_final_length(tmp_path, monkeypatch, sr):
    """低取樣率的錄音、檔頭寫 1 Hz 的檔案，轉成 44.1 kHz 才變大：先算轉完有多長。"""
    import leihu.audio_io as A
    import pipeline as P

    src = _write(tmp_path / "a.wav", 1, sr, 40000)
    monkeypatch.setattr(A, "MAX_PCM", 200_000)   # 檔案本身只有 80,000 位元組
    with pytest.raises(P.UserError, match="太長"):
        P._read_original(src)
    exe = _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "5", tmp_path / "b.m4a")
    with pytest.raises(A.TooLong):
        A.load_ffmpeg(exe, tmp_path / "b.m4a", 44100, False)


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24"])
def test_flac_without_a_total_length_is_read_by_ffmpeg(tmp_path, monkeypatch, subtype):
    """邊錄邊寫的 FLAC 沒寫總長度：libsndfile 說有 2**63 - 1 個取樣，不能說成太長；24 位元的不能少掉低 8 位。"""
    import pipeline as P

    wav, src = tmp_path / "s.wav", tmp_path / "a.flac"
    sf.write(str(wav), sf.read(str(_write(tmp_path / "n.wav", 2, 44100, 44100)))[0] / 3, 44100, subtype)
    exe = _ffmpeg("-i", wav, tmp_path / "ok.flac")
    src.write_bytes(subprocess.run([exe, "-v", "error", "-i", str(wav), "-f", "flac", "-"], check=True, capture_output=True).stdout)
    with sf.SoundFile(str(src)) as f:
        assert f.frames == 2 ** 63 - 1
    monkeypatch.setattr(P, "ffmpeg_path", lambda: exe)
    want = P.read_audio(tmp_path / "ok.flac")
    assert np.array_equal(P._read_original(src), want)
    assert bool((want * 32768 % 1).any()) is (subtype == "PCM_24")   # 真的有 16 位元存不下的值


def test_load_ffmpeg_failures_are_read_errors_and_leave_nothing_running(tmp_path, monkeypatch):
    """開不起來、卡住也是「讀不了」；卡住的要結束掉。練唱台關掉時跟著結束。"""
    import gpu_worker as G
    from leihu.audio_io import load_ffmpeg

    bound, real = [], subprocess.Popen.communicate
    monkeypatch.setattr(G, "_bind_to_job", bound.append)
    with pytest.raises(sf.SoundFileRuntimeError, match="ffmpeg 讀不了"):
        load_ffmpeg(str(tmp_path / "none.exe"), tmp_path / "a.m4a", 44100, False)
    assert bound == []
    monkeypatch.setattr(subprocess.Popen, "communicate", lambda self, timeout: real(self, timeout=0.2))
    popen = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: popen([sys.executable, "-c", "import time; time.sleep(20)"], **k))
    with pytest.raises(sf.SoundFileRuntimeError, match="ffmpeg 讀不了"):
        load_ffmpeg("ff.exe", tmp_path / "a.m4a", 44100, False)
    assert len(bound) == 1 and bound[0].poll() not in (None, 0)   # 0 是自己跑完的

    def interrupted(p):   # 剛開起來就被中斷
        bound.append(p)
        raise KeyboardInterrupt
    monkeypatch.setattr(G, "_bind_to_job", interrupted)
    with pytest.raises(KeyboardInterrupt):
        load_ffmpeg("ff.exe", tmp_path / "a.m4a", 44100, False)
    assert bound[1].poll() not in (None, 0)


def test_short_fmt_and_adts_are_not_given_to_libsndfile(tmp_path):
    """fmt 只有 16 位元組的 0xFFFE 沒有 SubFormat，那個位置是下一個區塊；檔案在編號中間斷掉的也不收；
    ADTS 的 .aac 開頭也是 0xFF，但不是 MP3。"""
    from leihu.audio_io import _for_libsndfile

    fmt = b"\xfe\xff\x02\0" + (44100).to_bytes(4, "little") + bytes(8)
    wav = b"RIFF\x40\0\0\0WAVEfmt \x10\0\0\0" + fmt + b"\x01\0\0\0" * 8
    cut = b"RIFF\x40\0\0\0WAVEfmt "
    for name, data in (("a.wav", wav), ("b.wav", cut + b"\x28\0\0\0\xfe\xff\x02\0" + bytes(20) + b"\x01"), ("c.wav", cut + b"\x10\0\0\0\x01"), ("a.aac", b"\xff\xf1\x50\x80" + bytes(60)), ("b.aac", b"\xff\xf9\x50\x80" + bytes(60))):
        (tmp_path / name).write_bytes(data)
        with open(tmp_path / name, "rb") as f:
            assert _for_libsndfile(f, tmp_path / name) is None, name


def test_tail_does_not_seek_before_its_start(tmp_path):
    """檔案不到 128 位元組時，找檔尾的標籤會要求跳到開頭之前。"""
    from leihu.audio_io import _Tail

    (tmp_path / "a").write_bytes(b"xx0123456789")
    with open(tmp_path / "a", "rb") as f:
        t = _Tail(f, 2, b"ab")
        assert t.seek(-128, 2) == 0 and t.read(4) == b"ab01"
        assert t.seek(-2, 2) == 10 and t.read(9) == b"89"
        assert t.seek(-3) == 0 and t.seek(1) == 1 and t.read(3) == b"b01" and t.tell() == 4
        assert t.seek(2, 1) == 6 and t.read(2) == b"45" and t.seek(-20, 1) == t.tell() == 0


def test_load_ffmpeg_blocks_other_decoders(tmp_path):
    """改名成 .m4a 的影片：影像解碼器不能執行，聲音照樣讀得到；不在名單上的聲音格式、容器和播放清單讀不了。"""
    from leihu.audio_io import DECODERS, DEMUXERS, load_ffmpeg

    wav = _write(tmp_path / "s.wav", 2, 44100)
    video = tmp_path / "video.m4a"
    exe = _ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:d=1:r=5", "-i", wav, "-c:v", "magicyuv", "-c:a", "pcm_s16le",
                  "-f", "avi", video)
    limits = ["-codec_whitelist", DECODERS, "-format_whitelist", DEMUXERS]
    logs = [subprocess.run([exe, *a, "-i", str(video), "-f", "null", "-map", "0:a", "-"], capture_output=True).stderr
            for a in ([], limits)]
    assert b"magicyuv) not on whitelist" not in logs[0] and b"magicyuv) not on whitelist" in logs[1]
    assert np.array_equal(load_ffmpeg(exe, video, 44100, False), sf.read(str(wav), dtype="float32")[0].T)

    _ffmpeg("-i", wav, "-c:a", "wavpack", "-f", "matroska", tmp_path / "decoder.m4a")
    _ffmpeg("-i", wav, "-c:a", "wavpack", "-f", "wv", tmp_path / "demuxer.m4a")
    (tmp_path / "list.m4a").write_text(f"ffconcat version 1.0\nfile '{wav.as_posix()}'\n", "utf-8")
    (tmp_path / "junk.m4a").write_bytes(b"junk" * 100)
    for src in (*(tmp_path / f"{n}.m4a" for n in ("decoder", "demuxer", "list", "junk")), f"concat:{wav}"):   # 最後一個：不是檔案的來源
        with pytest.raises(sf.SoundFileRuntimeError, match="ffmpeg 讀不了"):
            load_ffmpeg(exe, src, 44100, False)


ID3 = b"ID3\x03\x00\x00\x00\x00\x01\x10" + bytes(144)   # 長度每個位元組只用 7 位：1 × 128 ＋ 16


@pytest.mark.parametrize("fmt, subtype", [
    ("IRCAM", "PCM_16"), ("MAT4", "PCM_16"), ("MAT5", "PCM_16"), ("AIFF", "PCM_16"), ("AU", "PCM_16"), ("CAF", "PCM_16"),
    ("W64", "PCM_16"), ("SDS", "PCM_16"), ("WAV", "IMA_ADPCM"), ("WAV", "MS_ADPCM"), ("WAVEX", "ULAW")])
def test_risky_formats_never_reach_libsndfile(tmp_path, fmt, subtype):
    """libsndfile 1.2.2 沒修的漏洞在這些格式：它看內容，改名成 .wav、前面加 ID3 標籤，本來都會照樣解析。"""
    from leihu.audio_io import load_audio

    p = tmp_path / "a.wav"
    sf.write(str(p), np.zeros(4000), 8000, format=fmt, subtype=subtype)
    raw = p.read_bytes()
    for i, head in enumerate((b"", ID3, ID3 * 2)):
        p.write_bytes(head + raw)
        if not i:
            sf.info(str(p))   # libsndfile 本身讀得了，才測得出是我們擋的
        with pytest.raises(sf.SoundFileRuntimeError, match="不是直接讀取"):
            load_audio(p, 8000, True)


@pytest.mark.parametrize("fmt, subtype", [
    ("WAV", "PCM_U8"), ("WAV", "PCM_16"), ("WAV", "PCM_24"), ("WAV", "PCM_32"), ("WAV", "FLOAT"), ("WAV", "DOUBLE"),
    ("WAVEX", "PCM_24"), ("WAVEX", "FLOAT"), ("FLAC", "PCM_24"), ("OGG", "VORBIS"), ("OGG", "OPUS"), ("MP3", "MPEG_LAYER_III")])
def test_common_formats_still_use_libsndfile(tmp_path, fmt, subtype):
    from leihu.audio_io import load_audio

    p = tmp_path / "a.bin"   # 只看內容
    sf.write(str(p), np.random.default_rng(1).uniform(-.5, .5, (9600, 2)), 48000, format=fmt, subtype=subtype)
    want = sf.read(str(p), dtype="float32")[0].T
    assert np.array_equal(load_audio(p, 48000, False), want)
    if fmt != "OGG":   # libsndfile 不讀標籤後面的 OGG
        p.write_bytes(ID3 + p.read_bytes())
        assert load_audio(p, 48000, False).shape == want.shape


def _chunk(name, data):
    return name + len(data).to_bytes(4, "little") + data + b"\0" * (len(data) & 1)


def _wav_file(path, body):
    path.write_bytes(b"RIFF" + (4 + len(body)).to_bytes(4, "little") + b"WAVE" + body)
    return path


def test_wav_header_variants(tmp_path):
    """fmt 前面可以有別的區塊；只認第一個 fmt。"""
    from leihu.audio_io import _for_libsndfile, load_audio

    def taken(p):
        with open(p, "rb") as f:
            return _for_libsndfile(f, p) is not None

    chunk = _chunk
    pcm, adpcm = (chunk(b"fmt ", t.to_bytes(2, "little") + bytes(14)) for t in (1, 0x11))
    data = chunk(b"data", bytes(8))
    for body, ok in ((pcm + data, True), (chunk(b"JUNK", b"abc") + chunk(b"LIST", b"INFO") + pcm + data, True),
                     (adpcm + pcm + data, False), (data, False), (chunk(b"\x01\x02\x03\x04", b"") + pcm, False),
                     (chunk(b"JUNK", b"") * 200 + pcm, False)):
        assert taken(_wav_file(tmp_path / "a.wav", body)) is ok
    sync = b"junk\xff\xfb\x90\x00"
    for name, raw, ok in (("s.mp3", ID3 + sync, True), ("s.wav", ID3 + sync, False), ("z.mp3", ID3 + bytes(500), False),
                          ("far.mp3", bytes(65536) + sync, False), ("aac.mp3", b"junk\xff\xf1\x50\x80", False),
                          ("e.mp3", b"", False), ("t.mp3", ID3[:8], False), ("l.mp3", ID3 * 9 + b"fLaC", False)):
        (tmp_path / name).write_bytes(raw)
        assert taken(tmp_path / name) is ok, name
    with pytest.raises(sf.LibsndfileError):   # 和 libsndfile 自己開檔失敗時相同的例外
        load_audio(tmp_path / "missing.wav", 8000, True)


def test_hidden_fmt_never_reaches_libsndfile(tmp_path):
    """libsndfile 讀 smpl 時不照寫的大小往下跳，會先看到藏在後面區塊裡的 IMA ADPCM；要讀到的是檢查過的那個 PCM。"""
    from leihu.audio_io import load_audio

    good, bad = _write(tmp_path / "good.wav", 1, 8000), tmp_path / "bad.wav"
    sf.write(str(bad), np.zeros(4000), 8000, subtype="IMA_ADPCM")
    p = _wav_file(tmp_path / "a.wav", _chunk(b"smpl", b"") + _chunk(b"JUNK", bytes(28) + bad.read_bytes()[12:]) + good.read_bytes()[12:])
    assert sf.info(str(p)).subtype == "IMA_ADPCM"   # 直接給 libsndfile 真的會被騙，才測得出是我們擋的
    assert np.array_equal(load_audio(p, 8000, True), sf.read(str(good), dtype="float32")[0])


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24", "FLOAT"])
def test_chunks_before_fmt_do_not_change_the_audio(tmp_path, subtype):
    """錄音軟體常在 fmt 前面放 JUNK、bext：照樣用 libsndfile 讀，不會變成 16 位元，超過 1.0 的也不會被截掉。"""
    from leihu.audio_io import load_audio

    y = np.random.default_rng(1).uniform(-1.5, 1.5, (50000, 2))
    sf.write(str(tmp_path / "a.wav"), y, 48000, subtype=subtype)
    want = load_audio(tmp_path / "a.wav", 48000, False)
    raw = (tmp_path / "a.wav").read_bytes()[12:]
    p = _wav_file(tmp_path / "b.wav", _chunk(b"JUNK", bytes(28)) + _chunk(b"bext", bytes(603)) + raw)
    assert np.array_equal(load_audio(p, 48000, False), want)


def test_library_files_are_checked_before_libsndfile(tmp_path):
    """別人給的歌曲庫裡的分軌、錄音：改名成 .flac 的舊格式不交給 libsndfile；其他和 soundfile 一樣。"""
    from leihu import sound

    p = tmp_path / "vocals.flac"
    for fmt in ("IRCAM", "MAT4", "W64"):
        sf.write(str(p), np.zeros(4000), 8000, format=fmt, subtype="PCM_16")
        sf.info(str(p))   # libsndfile 本身讀得了，才測得出是我們擋的
        for use in (sound.read, sound.info, sound.SoundFile):
            with pytest.raises(sf.SoundFileRuntimeError, match="不是直接讀取"):
                use(p)
        assert not sound.direct(p, 44100)
        p.unlink()   # 沒有留著開啟的檔案（Windows 刪不掉）
    with pytest.raises(sf.LibsndfileError):
        sound.info(p)

    y = np.random.default_rng(1).uniform(-.5, .5, (9600, 2)).astype(np.float32)
    with sound.SoundFile(p, "w", 48000, 2, "PCM_24", format="FLAC") as f:
        f.write(y)
    got, want = sound.info(p), sf.info(str(p))
    assert [getattr(got, k) for k in vars(got)] == [getattr(want, k) for k in vars(got)]
    for kw in ({}, {"dtype": "float32", "always_2d": True}):
        a, b = sound.read(p, **kw), sf.read(str(p), **kw)
        assert np.array_equal(a[0], b[0]) and a[0].dtype == b[0].dtype and a[1] == b[1]
    assert sound.direct(p, 44100)


def test_library_files_over_the_limit_are_not_read_into_memory(tmp_path, monkeypatch):
    """別人給的歌曲庫裡，很小的 FLAC 也能解出幾十 GB：整檔讀之前先看長度；一段一段讀的不受影響。"""
    import leihu.audio_io as A
    from leihu import sound

    p = tmp_path / "inst.flac"
    sf.write(str(p), np.zeros((48000, 2)), 48000, subtype="PCM_16")
    size = 48000 * 2 * 2
    monkeypatch.setattr(A, "MAX_PCM", size // 2 + 1)   # 放慢到 50% 的版本是原曲的兩倍長：照樣讀得到
    assert sound.read(p)[0].shape == (48000, 2)
    monkeypatch.setattr(A, "MAX_PCM", size // 2)
    with sound.SoundFile(p) as f:
        assert sum(len(b) for b in f.blocks(1000)) == 48000
    assert sound.info(p).frames == 48000

    def boom(*a, **k):
        raise AssertionError("不該解碼")
    monkeypatch.setattr(sf.SoundFile, "read", boom)
    with pytest.raises(A.TooLong):
        sound.read(p)


def test_low_rate_library_files_count_the_length_after_resampling(app_module, tmp_path, monkeypatch):
    """別人給的歌曲庫裡 8 kHz 的原曲、錄音、主唱：檔案本身沒超過上限，轉成 44.1／16 kHz 才超過，也要先擋。"""
    import leihu.audio_io as A
    import mms_align as M
    import pipeline as P
    import share
    from leihu import sound

    for name in ("torch", "torchaudio", "torchaudio.functional"):   # 測試環境沒有裝；檢查在用到它們之前
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["torchaudio"].functional = sys.modules["torchaudio.functional"]
    (tmp_path / "takes").mkdir()
    (tmp_path / "takes" / "t1.json").write_text('{"status": "done", "acc": 1.0}', "utf-8")
    for name in ("mix.flac", "lead.flac", "takes/t1.wav"):
        sf.write(str(tmp_path / name), np.zeros((8000, 2)), 8000, subtype="PCM_16")
    size = 8000 * 2 * 2   # 檔案本身的大小
    reads = {"mix": lambda: P.decode_mix(tmp_path, tmp_path), "take": lambda: share.vocal_track(tmp_path, "t1", {"polish": False}, 44100, 44100),
             "lead": lambda: M.load_vocal(tmp_path)}
    # 分軌、錄音可以是上限的兩倍長（放慢過的版本）：16 kHz 是檔案的 2 倍，44.1 kHz 是 5.5 倍
    for name, limit in (("mix", size * 5), ("take", size * 2), ("lead", size)):
        monkeypatch.setattr(A, "MAX_PCM", limit)
        assert len(sound.read(tmp_path / "mix.flac")[0]) == 8000   # 不轉的話讀得到
        with pytest.raises((A.TooLong, P.UserError), match=r"太長|超過"):
            reads[name]()


def test_mono_file_counts_as_the_stereo_it_becomes(tmp_path, monkeypatch):
    """單聲道匯入後存成雙聲道：匯入時就說太長，不要整首分離完才讀不了。"""
    import leihu.audio_io as A
    import pipeline as P

    src = _write(tmp_path / "a.wav", 1, 44100, 44100)
    monkeypatch.setattr(A, "MAX_PCM", 44100 * 2 * 2 + 1)
    assert P._read_original(src).shape == (2, 44100)
    monkeypatch.setattr(A, "MAX_PCM", 44100 * 2 * 2)
    with pytest.raises(P.UserError, match="太長"):
        P._read_original(src)


def test_library_wav_with_chunks_before_fmt(tmp_path):
    """錄音軟體存的 WAV：讀得到一樣的內容，但自己開檔的套件不能直接給路徑；關掉後檔案刪得掉。"""
    from leihu import sound

    y = np.random.default_rng(1).uniform(-.5, .5, (50000, 2))
    sf.write(str(tmp_path / "a.wav"), y, 48000, subtype="PCM_24")
    p = _wav_file(tmp_path / "b.wav", _chunk(b"JUNK", bytes(28)) + (tmp_path / "a.wav").read_bytes()[12:])
    with sound.SoundFile(p) as f:
        f.seek(1000)
        assert np.array_equal(f.read(500), sf.read(str(tmp_path / "a.wav"), start=1000, frames=500)[0])
    assert not sound.direct(p, 44100) and sound.info(p).frames == 50000
    broken = _wav_file(tmp_path / "c.wav", _chunk(b"JUNK", bytes(28)) + _chunk(b"fmt ", b"\1\0" + bytes(14)) + _chunk(b"data", bytes(8)))
    with pytest.raises(sf.SoundFileError) as err:
        sound.SoundFile(broken)
    broken.unlink()   # err 還留著，檔案也要已經放掉
    p.unlink()
    assert err


@pytest.mark.parametrize("xing", ["0", "1"])
def test_mp3_after_junk_keeps_its_timing(tmp_path, xing):
    """MP3 前面有雜訊、補零、別種標籤：改用 ffmpeg 會晚 1105 個取樣以上，匯入過的歌重新分離會和歌詞對不齊。"""
    from leihu.audio_io import _for_libsndfile, load_audio

    _ffmpeg("-i", _write(tmp_path / "s.wav", 2, 44100, 44100), "-write_xing", xing, "-id3v2_version", "0", tmp_path / "s.mp3")
    raw, p = (tmp_path / "s.mp3").read_bytes(), tmp_path / "a.mp3"
    noise = np.random.default_rng(3).integers(0, 255, 3000, np.uint8).tobytes()   # 沒有 0xFF：裡面不會有假的開頭
    for head in (b"", bytes(12), bytes(5), bytes(5000), b"\r\n", b"APETAGEX" + bytes(24), b"TAG" + bytes(125), noise, ID3 + bytes(500),
                 ID3 + noise, ID3[:10] + bytes(300), b"xx\xff\xfb\x90\x00" + bytes(50)):
        p.write_bytes(head + raw)
        with sf.SoundFile(str(p)) as f:   # 以前是直接給 libsndfile 路徑
            want = f.read(dtype="float32").T
        assert np.array_equal(load_audio(p, 44100, False), want), head[:12]
        with open(p, "rb") as f:   # 沒有標籤的話，磁碟根目錄剛好有 rsrc 這個檔案就會被當成 SD2
            got = _for_libsndfile(f, p)
            assert got == str(p) or got.read(3) == b"ID3"


def _nan_wav(path: Path, sr: int) -> Path:
    y = np.zeros((sr // 10, 2), np.float32)
    y[100, 0], y[200, 1] = np.nan, np.inf
    sf.write(str(path), y, sr, subtype="FLOAT")
    return path


def _outcome(f, *args, **kw):
    try:
        return "ok", f(*args, **kw)
    except Exception as e:   # 比的是例外本身
        return "raise", (type(e), str(e))


def _float_wav(path: Path, y: np.ndarray, sr: int) -> Path:
    sf.write(str(path), y, sr, subtype="FLOAT")
    return path


def test_edge_cases_match_librosa(tmp_path):
    """邊界：0 個、1 個取樣；單獨 NaN、+Inf、-Inf；兩聲道都是有限的大數、平均時溢位成 Inf。
    和 librosa.load 比：要嘛回傳值逐值相同，要嘛丟同型別、同訊息的例外。"""
    import librosa

    from leihu.audio_io import load_audio

    big = np.full((64, 2), 3e38, np.float32)
    cases = {"empty1": np.zeros((0,), np.float32), "empty2": np.zeros((0, 2), np.float32),
             "one1": np.full((1,), 0.5, np.float32), "one2": np.full((1, 2), 0.5, np.float32), "overflow": big}
    for name, v in (("nan", np.nan), ("pinf", np.inf), ("ninf", -np.inf)):
        y = np.zeros((64, 2), np.float32)
        y[10, 1] = v
        cases[name] = y
    for name, y in cases.items():
        for src_sr in (44100, 48000):
            p = _float_wav(tmp_path / f"{name}_{src_sr}.wav", y, src_sr)
            for mono in (False, True):
                want = _outcome(librosa.load, str(p), sr=44100, mono=mono)
                want = (want[0], want[1][0]) if want[0] == "ok" else want
                got = _outcome(load_audio, p, 44100, mono)
                case = (name, src_sr, mono)
                assert got[0] == want[0], (case, got, want)
                if want[0] == "raise":
                    assert got[1] == want[1], case
                else:
                    # 不 mono、取樣率不同時大數重新取樣後會有 NaN（librosa 只在重新取樣前檢查），兩邊位置要一樣
                    assert got[1].dtype == want[1].dtype and np.array_equal(got[1], want[1], equal_nan=True), case
    assert _outcome(librosa.load, str(tmp_path / "overflow_44100.wav"), sr=44100, mono=True)[0] == "raise"


def test_non_finite_audio_raises_without_ffmpeg(tmp_path, app_module, monkeypatch):
    """含 NaN、Inf 的浮點 WAV：librosa 一定丟錯（valid_audio），新的讀法丟同樣的錯，而且不算 soundfile 讀不了、不改用 ffmpeg。"""
    import librosa

    import leihu.audio_io as A
    import pipeline as P

    p = _nan_wav(tmp_path / "nan48000.wav", 48000)
    monkeypatch.setattr(A, "load_ffmpeg", lambda *a, **k: pytest.fail("不能改用 ffmpeg"))
    for mono in (False, True):
        for fallback in (True, False):
            with pytest.raises(librosa.util.exceptions.ParameterError, match="not finite"):
                P.read_audio(p, mono=mono, fallback=fallback)


def test_step_import_non_finite_is_user_error_and_keeps_original(tmp_path, app_module):
    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    src = _nan_wav(d / "original.wav", 48000)
    with pytest.raises(P.UserError):
        P.step_import(d, lambda *a: None)
    assert src.exists()


def test_server_paths_do_not_load_librosa(tmp_path):
    """伺服器平常的路徑（讀 flac、wav、mp3、m4a，算響度、限幅、重新取樣、移調）都不能載入 librosa、numba、llvmlite。"""
    for ext, sr in (("flac", 44100), ("wav", 48000), ("mp3", 44100)):
        _write(tmp_path / f"a.{ext}", 2, sr, sr)
    _ffmpeg("-i", tmp_path / "a.wav", tmp_path / "a.m4a")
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
