"""分軌降位元（docs/stem-compression-plan.md 第 1 階段）。

reduce_bits 的誤差、重做一次不變；寫檔時用哪種標記（舊歌不能悄悄變成有損）；「壓縮分軌」轉換舊歌。
"""

from __future__ import annotations

import json
import os
import shutil
import sys

import numpy as np
import pytest
import soundfile as sf

SID = "stemcomp01"
N = 5 * 4096 + 777   # 最後一塊不滿


def _noise(level, n=N, ch=2, seed=0):
    return np.clip(np.random.default_rng(seed).standard_normal((ch, n)) * level, -1, 1).astype(np.float32)


def _older(path):
    """程式留下的舊 WAV 比 FLAC 舊；比較新的當成使用者自己放的，一律保留。建立時間改不了，所以是 FLAC 換成比較新的。"""
    os.utime(path, (1, 1))
    flac = path.with_suffix(".flac")
    if flac.exists():
        t = path.stat().st_ctime_ns + 10**9
        os.utime(flac, ns=(t, t))


def _snr(a, b):
    a = a.astype(np.float64)
    return 10 * np.log10((a**2).sum() / max(((a - b) ** 2).sum(), 1e-9))


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture
def song(P):
    """舊歌：三軌都是沒有標記的無損 FLAC。"""
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True, "separate": True}}), "utf-8")
    for i, name in enumerate(("mix", *P.STEMS)):
        P.write_wav(d / f"{name}.flac", _noise(0.2, seed=i))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def setting(P):
    """改 compress_stems，結束時還原（整個測試共用同一份設定檔）。"""
    yield lambda on: P.save_config(dict(P.load_config(), compress_stems=on))
    P.save_config(dict(P.load_config(), compress_stems=P.DEFAULT_CONFIG["compress_stems"]))


def _pcm(P, d, name):
    return sf.read(str(P.stem_path(d, name)), dtype="int16", always_2d=True)[0]


# ---------------------------------------------------------------- 降位元


def test_to_pcm16_same_as_libsndfile(P, tmp_path):
    y = np.concatenate([_noise(0.5)[0], np.array([1, -1, 1.5, -1.5, 32767.5 / 32768, 0.5 / 32768, 1.5 / 32768], np.float32)])
    P.write_wav(tmp_path / "a.flac", y)
    assert np.array_equal(P.to_pcm16(y), sf.read(str(tmp_path / "a.flac"), dtype="int16")[0])


@pytest.mark.parametrize("n", [0, 1, 4095, 4096, 4097, N])
@pytest.mark.parametrize("ch", [0, 1, 2])   # 0：一維
def test_reduce_bits_error_and_shape(P, n, ch):
    pcm = P.to_pcm16(_noise(0.2, n, max(ch, 1)).T)
    pcm = pcm if ch else pcm[:, 0]
    keep = pcm.copy()
    out = P.reduce_bits(pcm)
    assert out.dtype == np.int16 and out.shape == pcm.shape
    assert np.array_equal(pcm, keep)   # 不改到輸入
    if n >= 4095:
        assert 43 < _snr(pcm, out) < 55
        assert not np.any(out & 15)   # 這個音量至少丟掉 4 位元


def test_reduce_bits_leaves_quiet_blocks_alone(P):
    pcm = P.to_pcm16(_noise(80 / 32768).T)   # −50 dBFS 以下
    assert np.array_equal(P.reduce_bits(pcm), pcm)
    zero = np.zeros((N, 2), np.int16)
    assert np.array_equal(P.reduce_bits(zero), zero)


def test_reduce_bits_full_scale_does_not_wrap(P):
    pcm = P.to_pcm16(1.2 * np.sin(np.arange(N) * 0.05))
    assert pcm.max() == 32767 and pcm.min() == -32768
    assert np.abs(P.reduce_bits(pcm).astype(int) - pcm).max() <= 1024
    assert _snr(pcm, P.reduce_bits(pcm)) > 40
    # 嚴重削波：超過滿刻度的只能往下截，誤差不能加倍
    for y in (1.5 * np.sin(np.arange(N) * 0.05), np.ones(N), np.where(np.arange(N) % 2, 1.0, -1.0)):
        pcm = P.to_pcm16(y)
        out = P.reduce_bits(pcm)
        assert _snr(pcm, out) > 42 and np.array_equal(P.reduce_bits(out), out)
    low = np.full(4096, -32768, np.int16)
    assert np.array_equal(P.reduce_bits(low), low)


def test_reduce_bits_rejects_float(P):
    with pytest.raises(TypeError):
        P.reduce_bits(_noise(0.2)[0])


def test_reduce_bits_channels_are_independent(P):
    """一邊很大聲、一邊很小聲：小聲那邊不能用大聲那邊的標準捨入。"""
    pcm = np.stack([P.to_pcm16(_noise(0.3, ch=1)[0]), P.to_pcm16(_noise(0.01, ch=1, seed=1)[0])], axis=1)
    out = P.reduce_bits(pcm)
    assert _snr(pcm[:, 1], out[:, 1]) > 43
    assert np.array_equal(out[:, 0], P.reduce_bits(pcm[:, 0]))


def test_reduce_bits_twice_is_the_same(P):
    """捨入後音量微增，剛好在門檻附近的塊原本會再丟一個位元。"""
    bad = np.tile(np.array([407, 411, 411, 411, -407, -411, -411, -411], np.int16), 512)
    rng = np.random.default_rng(1)
    blocks = [bad]
    for k in range(600):
        edge = 2.0 ** rng.integers(1, 11) / P._STEM_STEP * rng.uniform(0.98, 1.02)
        shape = np.sign(rng.standard_normal(4096)) if k % 2 else rng.standard_normal(4096)
        if k % 5 == 0:
            shape[7] = 1e6   # 有取樣到滿刻度
        blocks.append(np.clip(np.rint(shape * edge), -32768, 32767).astype(np.int16))
    once = P.reduce_bits(np.concatenate(blocks))
    assert not np.array_equal(once[:4096], bad)
    assert np.array_equal(P.reduce_bits(once), once)


def test_write_wav_chunks_do_not_change_reduced_result(P, tmp_path):
    assert P.WAV_CHUNK % P.STEM_BLOCK == 0
    y = _noise(0.2, P.WAV_CHUNK + 5000)
    P.write_wav(tmp_path / "a.flac", y, P.SR, P.STEM_REDUCED)
    assert np.array_equal(sf.read(str(tmp_path / "a.flac"), dtype="int16")[0], P.reduce_bits(P.to_pcm16(y.T)))
    head = (tmp_path / "a.flac").read_bytes()[:12]
    assert head[8:10] == head[10:12] == P.STEM_BLOCK.to_bytes(2, "big")   # FLAC 的區塊大小要和捨入的塊對齊，才省得到空間


def test_write_wav_without_mark_is_lossless(P, tmp_path):
    y = _noise(0.2)
    P.write_wav(tmp_path / "a.flac", y)
    assert P.stem_mark(tmp_path / "a.flac") == ""
    assert np.array_equal(sf.read(str(tmp_path / "a.flac"), dtype="int16")[0], P.to_pcm16(y.T))


# ---------------------------------------------------------------- 寫檔時用哪種標記


@pytest.mark.parametrize("on", [True, False])
def test_new_stems_follow_setting_and_mix_stays_lossless(P, song, setting, on):
    setting(on)
    y = _noise(0.2, seed=9)
    for name in ("mix", *P.STEMS):
        P.stem_path(song, name).unlink()
        P.save_stem(song, name, y)
    assert P.stem_mark(P.stem_path(song, "mix")) == "" and np.array_equal(_pcm(P, song, "mix"), P.to_pcm16(y.T))
    for name in P.STEMS:
        assert P.stem_mark(P.stem_path(song, name)) == (P.STEM_REDUCED if on else "")
        assert np.array_equal(_pcm(P, song, name), P.to_pcm16(y.T)) is not on


@pytest.mark.parametrize("ext", [".flac", ".wav"])
def test_old_song_stays_lossless_when_rewritten(P, song, setting, monkeypatch, ext):
    """背景的主唱修正、合音段落會重寫舊歌的分軌：使用者沒有按壓縮，不能變成有損。"""
    setting(True)
    if ext == ".wav":
        for name in ("lead", "back"):
            P.write_wav(song / f"{name}.wav", _noise(0.2, seed=P.STEMS.index(name) + 1))
            (song / f"{name}.flac").unlink()
    lead, back = _pcm(P, song, "lead"), _pcm(P, song, "back")
    gain = np.zeros(N, np.float32)
    gain[:4096] = 1
    monkeypatch.setattr(P, "_lead_gap_gain", lambda *a: (gain, 12.0, {"moved_lines": 2, "weak": False}))
    monkeypatch.setattr(P, "_split_note", lambda d, stats: None)
    assert P.fix_lead_gaps(song) > 0
    assert (P.stem_mark(song / "lead.flac"), P.stem_mark(song / "back.flac")) == ("", "")
    assert np.array_equal(_pcm(P, song, "lead")[4096:], lead[4096:])
    assert np.array_equal(_pcm(P, song, "back")[4096:], back[4096:])

    P.update_meta(song, back_ranges=[[0.2, 0.3]])
    assert P.apply_back_ranges(song)
    assert (P.stem_mark(song / "lead.flac"), P.stem_mark(song / "back.flac")) == ("", "")


@pytest.mark.parametrize("old", ["PCM_24", "broken"])
def test_rewrite_of_foreign_or_unreadable_stem_stays_lossless(P, song, setting, old):
    """現有的檔案是使用者自己換的 24 位元，或讀不到：不知道原本是不是有損，重寫時不另外降位元。"""
    setting(True)
    if old == "broken":
        (song / "lead.flac").write_bytes(b"bad")
    else:
        sf.write(str(song / "lead.flac"), _noise(0.2).T, P.SR, subtype=old)
    y = _noise(0.25, seed=5)
    P._replace_stems(song, {"lead": y})
    assert P.stem_mark(song / "lead.flac") == "" and np.array_equal(_pcm(P, song, "lead"), P.to_pcm16(y.T))


def test_rewrite_keeps_samples_format_until_setting_is_off(P, song, setting):
    setting(True)
    P.write_wav(song / "lead.flac", _noise(0.2), P.SR, P.STEM_REDUCED)
    P.write_wav(song / "back.flac", _noise(0.2), P.SR, P.STEM_LOSSLESS)
    y = _noise(0.25, seed=5)
    P._replace_stems(song, {"lead": y, "back": y, "inst": y})
    assert [P.stem_mark(song / f"{n}.flac") for n in P.STEMS] == [P.STEM_REDUCED, "", ""]   # 縮不到一成的記號跟著舊內容走
    assert np.array_equal(_pcm(P, song, "back"), P.to_pcm16(y.T))
    setting(False)   # 關掉設定再重新分離：恢復無損
    P._replace_stems(song, {"lead": y})
    assert P.stem_mark(song / "lead.flac") == "" and np.array_equal(_pcm(P, song, "lead"), P.to_pcm16(y.T))


# ---------------------------------------------------------------- 壓縮舊歌


def test_compact_reduces_stems_once(P, song):
    before = {n: _pcm(P, song, n) for n in ("mix", *P.STEMS)}
    mix = (song / "mix.flac").read_bytes()
    sig, report = P._stems_sig(song), P.storage_report()
    assert report["saving"] > 0 and report["convertible"] == sum((song / f"{n}.flac").stat().st_size for n in P.STEMS)
    assert P.compact_song(song) > 0
    assert (song / "mix.flac").read_bytes() == mix
    for n in P.STEMS:
        assert P.stem_mark(song / f"{n}.flac") == P.STEM_REDUCED
        assert np.array_equal(_pcm(P, song, n), P.reduce_bits(before[n]))
    assert P._stems_sig(song) == sig   # 修改時間到奈秒都一樣，不會重量響度、重做移調版本
    assert P.storage_report()["saving"] == 0
    assert P.compact_song(song) == 0
    assert not list(song.glob("*.tmp.*"))


def test_compact_old_wav(P, song):
    y = {n: _noise(0.2, seed=i) for i, n in enumerate(("mix", *P.STEMS))}
    for n, v in y.items():
        (song / f"{n}.flac").unlink()
        sf.write(str(song / f"{n}.wav"), P.to_pcm16(v.T), P.SR, subtype="PCM_16")
    sig = P._stems_sig(song)
    assert P.compact_song(song) > 0
    assert not list(song.glob("*.wav")) and P._stems_sig(song) == sig
    assert P.stem_mark(song / "mix.flac") == "" and np.array_equal(_pcm(P, song, "mix"), P.to_pcm16(y["mix"].T))
    for n in P.STEMS:
        assert np.array_equal(_pcm(P, song, n), P.reduce_bits(P.to_pcm16(y[n].T)))


@pytest.mark.parametrize("subtype", ["PCM_24", "PCM_32", "FLOAT"])
@pytest.mark.parametrize("with_flac", [False, True])
def test_compact_skips_wav_that_is_not_16_bit(P, song, subtype, with_flac):
    """程式只寫過 16 位元的 WAV，其他的是使用者自己換的：轉成 16 位元會失真（很小聲的會整段變成靜音），不能動。"""
    for n in ("mix", *P.STEMS):
        if not with_flac:
            (song / f"{n}.flac").unlink()
        sf.write(str(song / f"{n}.wav"), _noise(1e-5).T, P.SR, subtype=subtype)
        _older(song / f"{n}.wav")
    before = {f.name: f.read_bytes() for f in song.glob("*.*") if f.suffix in (".wav", ".flac")}
    assert P.storage_report()["saving"] == 0
    assert P.compact_song(song) == 0
    assert {f.name: f.read_bytes() for f in song.glob("*.*") if f.suffix in (".wav", ".flac")} == before


@pytest.mark.parametrize("ext", [".flac", ".wav"])   # .wav：要和無損 FLAC 的大小比，不能和 WAV 比（一定小很多）
def test_compact_keeps_samples_when_not_worth_it(P, song, ext):
    """很小聲的合音降位元也縮不了多少：保留原本的取樣、做記號，之後不再試。"""
    y = _noise(90 / 32768, 40 * 4096)
    y[:, :4096] = _noise(0.1, 4096)
    assert not np.array_equal(P.reduce_bits(P.to_pcm16(y.T)), P.to_pcm16(y.T))   # 真的有取樣會被改掉
    (song / "back.flac").unlink()
    P.write_wav(song / f"back{ext}", y)
    before = _pcm(P, song, "back")
    P.compact_song(song)
    assert P.stem_mark(song / "back.flac") == P.STEM_LOSSLESS
    assert np.array_equal(_pcm(P, song, "back"), before)
    assert P.storage_report()["saving"] == 0


@pytest.mark.parametrize("bad_write", [1, 2])   # 1：FLAC 降位元；2：舊 WAV 先寫無損量大小，第二次才是降位元
@pytest.mark.parametrize("what", ["samples", "rate", "mark"])
def test_compact_keeps_original_when_written_file_is_wrong(P, song, monkeypatch, bad_write, what):
    """寫出來的長度一樣，但內容、取樣率或標記不對：不能取代原檔。"""
    if bad_write == 2:
        (song / "lead.flac").unlink()
        P.write_wav(song / "lead.wav", _noise(0.2))
    src = P.stem_path(song, "lead")
    before = src.read_bytes()
    real, writes = P.sf.SoundFile, []

    class Bad(real):
        def __init__(self, path, mode="r", sr=None, *a, **k):
            if mode == "w":
                writes.append(path)
                if len(writes) == bad_write and what == "rate":
                    sr = 48000
            super().__init__(path, mode, sr, *a, **k)

        def __setattr__(self, key, value):
            if key == "comment" and what == "mark" and len(writes) == bad_write:
                value = "x"
            super().__setattr__(key, value)

        def write(self, data):
            if what == "samples" and len(writes) == bad_write:
                data = data.copy()
                data[100] ^= 1
            super().write(data)

    monkeypatch.setattr(P.sf, "SoundFile", Bad)
    (song / "mix.flac").touch()   # mix 已經是 FLAC，不會寫：第一個寫的是 lead
    failed = []
    P.compact_song(song, on_fail=failed.append)
    assert len(failed) == 1 and isinstance(failed[0], IOError) and "內容不符" in str(failed[0])
    assert P.stem_path(song, "lead") == src and src.read_bytes() == before
    assert not list(song.glob("*.tmp.*"))


def test_compact_variants_but_not_stale_ones(P, song):
    good, stale = P.variant_dir(song, 2, 1.0), P.variant_dir(song, 3, 1.0)
    for v in (good, stale):
        v.mkdir()
        for n in P.STEMS:
            P.write_wav(v / f"{n}.flac", _noise(0.2))
    (stale / P.VARIANT_STALE).write_text("1", "utf-8")
    P.compact_song(song)
    assert P.stem_mark(good / "lead.flac") == P.STEM_REDUCED
    assert P.stem_mark(stale / "lead.flac") == ""
    assert P.storage_report()["saving"] == 0


def _broken(data, how):
    """half：檔頭是好的，後半段不見了；middle：頭尾都好，只有中間壞掉。"""
    i = len(data) // 2
    return {"not audio": b"not a flac", "half": data[:i],
            "middle": data[:i] + bytes(b ^ 255 for b in data[i:i + 64]) + data[i + 64:]}[how]


@pytest.mark.parametrize("how", ["not audio", "half", "middle"])
def test_broken_flac_does_not_break_report_or_compact(P, song, how):
    """一軌壞掉、又沒有同名的 WAV：那一軌不動，同一首歌的其他軌、移調版本、原始檔照樣處理。"""
    v = P.variant_dir(song, 2, 1.0)
    shutil.copytree(song, v, ignore=lambda *a: ["meta.json", "mix.flac"])
    bad = _broken((song / "lead.flac").read_bytes(), how)
    (song / "lead.flac").write_bytes(bad)
    assert P.storage_report()["saving"] > 0
    msgs = []
    P.compact_library(lambda m, p: msgs.append(m))
    assert (song / "lead.flac").read_bytes() == bad
    assert [P.stem_mark(f) for f in (song / "back.flac", song / "inst.flac", *(v / f"{n}.flac" for n in P.STEMS))] == [P.STEM_REDUCED] * 5
    assert ("1 首沒有全部轉換" in msgs[-1]) is (how != "not audio")   # 連檔頭都讀不到的當成使用者自己的檔案，直接略過
    left = P.storage_report()["saving"]
    assert left == (int(len(bad) * P._STEM_SAVING["lead"]) if how == "middle" else 0)   # 中間壞掉要整個解碼才知道，估算不做


@pytest.mark.parametrize("name", ["lead", "back"])
def test_compact_goes_on_when_one_file_is_in_use(P, song, name):
    """正在播放的檔案換不掉：原檔不變，其他軌照樣壓縮，放開之後再按一次會接著做。"""
    before = (song / f"{name}.flac").read_bytes()
    failed = []
    with open(song / f"{name}.flac", "rb"):
        P.compact_song(song, on_fail=failed.append)
    assert len(failed) == 1 and (song / f"{name}.flac").read_bytes() == before and not list(song.glob("*.tmp.*"))
    assert all(P.stem_mark(song / f"{n}.flac") == P.STEM_REDUCED for n in P.STEMS if n != name)
    P.compact_song(song)
    assert P.stem_mark(song / f"{name}.flac") == P.STEM_REDUCED


@pytest.mark.parametrize("broken", ["not audio", "half", "middle"])
def test_compact_keeps_the_only_good_source(P, song, broken):
    """FLAC 壞掉時，同名的 WAV 和匯入的原始檔是僅剩的來源，不能當成多餘的刪掉。"""
    for n in ("mix", "lead"):
        P.write_wav(song / f"{n}.wav", _noise(0.2))
        _older(song / f"{n}.wav")
        (song / f"{n}.flac").write_bytes(_broken((song / f"{n}.flac").read_bytes(), broken))
        assert not P._readable(song / f"{n}.flac") and bool(P._probe(song / f"{n}.flac")) is (broken == "middle")
    (song / "original.mp3").write_bytes(b"x")
    P.update_meta(song, duration=round(N / P.SR, 3))
    for n in ("back", "inst"):
        P.write_wav(song / f"{n}.flac", _noise(0.2), mark=P.STEM_REDUCED)
    if broken != "middle":   # 中間壞掉要整個解碼才知道，估算不做
        assert P.storage_report()["saving"] == 0
    P.compact_song(song)
    assert (song / "mix.wav").exists() and (song / "lead.wav").exists() and (song / "original.mp3").exists()


@pytest.mark.parametrize("half", [None, "mix", "lead"])
def test_compact_deletes_original_only_when_stems_are_complete(P, song, half):
    """後半段不見的 WAV 照樣能從頭讀到尾：要和匯入時記下的長度比，不對就保留原始檔。沒有記下長度也保留。"""
    for n in ("mix", *P.STEMS):
        (song / f"{n}.flac").unlink()
        P.write_wav(song / f"{n}.wav", _noise(0.2, P.SR))
    if half:
        f = song / f"{half}.wav"
        f.write_bytes(f.read_bytes()[:f.stat().st_size // 2])
        assert P._readable(f)
    original = song / "original.mp3"
    original.write_bytes(b"x" * 1000)
    P.compact_song(song)
    assert original.exists()   # 沒有 duration
    P.update_meta(song, duration=1.0)
    assert P.storage_report()["removable"] == (0 if half else 1000)
    P.compact_song(song)
    assert original.exists() is bool(half)


@pytest.mark.parametrize("n, duration, imported", [
    (200, None, True), (200, 0, True), (200, -1, True), (200, float("nan"), True),   # 修復過的歌沒有長度：只剩幾毫秒的分軌不能算「和 0 秒一樣」
    (44100, True, True), (44100, "1", True), pytest.param(44100, 10**400, True, id="huge"), (44100, 1.0, "false"), (44100, 1.0, 1)])   # 型別不對的不能相信
def test_compact_keeps_original_when_meta_is_not_reliable(P, song, n, duration, imported):
    for s in ("mix", *P.STEMS):
        P.write_wav(song / f"{s}.flac", _noise(0.2, n))
    (song / "original.mp3").write_bytes(b"x" * 1000)
    P.update_meta(song, duration=duration, steps={"import": imported})
    assert P.storage_report()["removable"] == 0
    P.compact_song(song)
    assert (song / "original.mp3").exists()


def test_report_survives_files_deleted_meanwhile(P, song, monkeypatch):
    """背景清理和查詢空間同時進行：列出來之後才被刪掉的檔案、資料夾，只略過它們。"""
    gone, v = song / "a.tmp", song / "v2_k+2_s100"
    gone.write_bytes(b"x")
    v.mkdir()
    before = P.storage_report()["bytes"]
    real_stat, real_scandir = type(song).stat, os.scandir

    def stat(self, **k):
        if self == gone:
            raise FileNotFoundError(2, "gone", str(self))
        return real_stat(self, **k)

    def scandir(p="."):
        if os.fspath(p) == str(v):
            raise FileNotFoundError(2, "gone", str(v))
        return real_scandir(p)
    monkeypatch.setattr(type(song), "stat", stat)
    monkeypatch.setattr(os, "scandir", scandir)
    assert P.storage_report()["bytes"] == before - 1


def test_compact_library_says_when_the_drive_is_missing(P, monkeypatch, tmp_path):
    """歌曲庫在沒接上的外接硬碟：要說明原因，不能顯示「完成：省下 0 MB」。"""
    monkeypatch.setattr(P, "LIB", tmp_path / "gone" / "library")
    with pytest.raises(P.UserError, match="外接硬碟"):
        P.compact_library(lambda *a: None)


@pytest.mark.parametrize("name", ["mix", "lead"])
@pytest.mark.parametrize("n, rate, ch", [(2 * N, 44100, 2), (N - 100, 40000, 2), (N, 44100, 1)])   # 比較長、取樣率不同（取樣數較少但較長）、聲道不同
def test_compact_keeps_wav_that_does_not_match_flac(P, song, name, n, rate, ch):
    for s in P.STEMS:
        P.write_wav(song / f"{s}.flac", _noise(0.2), mark="" if s == name else P.STEM_REDUCED)
    P.write_wav(song / f"{name}.wav", _noise(0.2, n)[:ch], rate)
    _older(song / f"{name}.wav")
    before = (song / f"{name}.wav").read_bytes(), (song / f"{name}.flac").read_bytes()
    assert P.storage_report()["saving"] == 0   # 不然按鈕會一直在，按了也沒有用
    assert P.compact_song(song) == 0
    assert ((song / f"{name}.wav").read_bytes(), (song / f"{name}.flac").read_bytes()) == before


def test_compact_deletes_the_wav_it_could_not_delete_last_time(P, monkeypatch):
    """轉成 FLAC 後舊 WAV 正在用、刪不掉：FLAC 沿用它的修改時間、比它晚建立，下次壓縮要刪掉，不能當成使用者放的。"""
    d = P.LIB / "stemcomp03"   # 沒有過 FLAC 的歌：同名檔案刪掉馬上重建，Windows 會沿用原本的建立時間
    d.mkdir()
    try:
        (d / "meta.json").write_text(json.dumps({"id": d.name}), "utf-8")
        P.write_wav(d / "mix.wav", _noise(0.2))
        os.utime(d / "mix.wav", (1.4e9, 1.4e9))
        size = (d / "mix.wav").stat().st_size
        with monkeypatch.context() as m:
            real = type(d).unlink

            def locked(self, *a, **k):
                if self.name == "mix.wav":
                    raise PermissionError("正在使用")
                return real(self, *a, **k)
            m.setattr(type(d), "unlink", locked)
            P.compact_song(d)
        w, f = (d / "mix.wav").stat(), (d / "mix.flac").stat()
        assert w.st_mtime_ns == f.st_mtime_ns < w.st_ctime_ns < f.st_ctime_ns
        assert P.storage_report()["saving"] == size and P.compact_song(d) == size
        assert not (d / "mix.wav").exists() and (d / "mix.flac").exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_compact_deletes_wav_that_matches_flac(P, song):
    before = P.storage_report()["saving"]
    P.write_wav(song / "mix.wav", _noise(0.2))
    t = (song / "mix.wav").stat().st_mtime_ns
    os.utime(song / "mix.flac", ns=(t, t))   # 壓縮後刪不掉的舊 WAV：FLAC 沿用它的時間
    assert P.storage_report()["saving"] == before + (song / "mix.wav").stat().st_size
    P.compact_song(song)
    assert not (song / "mix.wav").exists() and (song / "mix.flac").exists()


# copied：複製進來的舊檔案，Windows 保留原本的修改時間，只有建立時間是新的；backup：壓縮前備份的 WAV 放回來，修改時間和 FLAC 相同
@pytest.mark.parametrize("case", ["newer", "copied", "backup"])
def test_compact_keeps_wav_that_the_user_put_next_to_the_flac(P, song, case):
    """使用者修好主唱另存成 lead.wav 放在旁邊：格式、長度都一樣，但比 FLAC 新，不能當成舊檔刪掉。"""
    for n in P.STEMS:
        P.write_wav(song / f"{n}.flac", _noise(0.2), mark="" if n == "lead" else P.STEM_REDUCED)
    P.write_wav(song / "lead.wav", _noise(0.1, seed=9))
    if case == "backup":
        for ext in (".flac", ".wav"):
            os.utime(song / f"lead{ext}", (1.4e9, 1.4e9))
    elif case == "copied":
        os.utime(song / "lead.wav", (1.4e9, 1.4e9))   # 2014 年
        t = (song / "lead.wav").stat().st_ctime_ns - 10**9
        os.utime(song / "lead.flac", ns=(t, t))
    else:
        t = (song / "lead.flac").stat().st_mtime_ns + 10**9
        os.utime(song / "lead.wav", ns=(t, t))
    before = (song / "lead.wav").read_bytes(), (song / "lead.flac").read_bytes()
    assert P.storage_report()["saving"] == 0
    assert P.compact_song(song) == 0
    assert ((song / "lead.wav").read_bytes(), (song / "lead.flac").read_bytes()) == before


def test_original_is_not_removable_before_import_or_in_subfolders(P, song):
    """估算要和實際會刪的一樣：還沒匯入完的、使用者放在子資料夾裡的都不算。"""
    P.update_meta(song, duration=round(N / P.SR, 3))
    inner = song / "v2_backup" / "original.mp3"
    inner.parent.mkdir()
    inner.write_bytes(b"x" * 1000)
    assert P.storage_report()["removable"] == 0
    (song / "original.mp3").write_bytes(b"x" * 1000)
    assert P.storage_report()["removable"] == 1000
    P.update_meta(song, steps={"import": False})
    assert P.storage_report()["removable"] == 0
    P.compact_song(song)
    assert (song / "original.mp3").exists() and inner.exists()


def test_only_real_variant_folders_are_deleted(P, song):
    """使用者自己放的 v_keep、v_k_backup、v2_backup：壓縮、重新分離、換 KEY 都不能刪，也不能留記號在裡面。"""
    mine = [song / n for n in ("v_keep", "v_k_backup", "v_k+2_s100_old", "v2_backup")]

    def old():
        v = song / "v_k+2_s100"
        v.mkdir(exist_ok=True)
        (v / "lead.wav").write_bytes(b"x" * 1000)
        return v
    for v in mine:
        v.mkdir()
        (v / "lead.wav").write_bytes(b"x" * 1000)
    old()
    assert P.storage_report()["removable"] == 1000
    for act in (lambda: P.compact_song(song), lambda: P.invalidate_variants(song),
                lambda: P.step_variant(song, 1, 1.0, lambda *a: None)):
        v = old()
        act()
        assert not v.exists()
        assert all([f.name for f in m.iterdir()] == ["lead.wav"] for m in mine)


def test_unreadable_folder_only_skips_itself(P, song, monkeypatch):
    """外接硬碟根目錄的 System Volume Information、沒有權限的一首歌：不能讓整個報告失敗、其他歌都不壓縮。"""
    system, locked = P.LIB / "System Volume Information", P.LIB / "abcdef0123"
    system.mkdir()
    shutil.copytree(song, locked)
    real = type(song).iterdir

    def iterdir(self):
        if self in (system, locked):
            raise PermissionError(13, "Access is denied", str(self))
        return real(self)
    monkeypatch.setattr(type(song), "iterdir", iterdir)
    msgs = []
    try:
        assert P.storage_report()["saving"] > 0
        P.compact_library(lambda m, p: msgs.append(m))
        assert P.stem_mark(song / "lead.flac") == P.STEM_REDUCED and P.stem_mark(locked / "lead.flac") == ""
        assert "1 首沒有全部轉換" in msgs[-1]
        assert P.storage_report()["saving"] == 0
    finally:
        shutil.rmtree(system)
        shutil.rmtree(locked)


def test_compact_skips_busy_song_and_variant_being_made(P, song):
    """上次中途關閉留在原調資料夾的暫存檔不能讓整首被跳過；移調版本有暫存檔是正在產生，要跳過。"""
    v = P.variant_dir(song, 2, 1.0)
    shutil.copytree(song, v, ignore=lambda *a: ["meta.json", "mix.flac"])
    for base in (song, v):
        (base / "lead.tmp.flac").write_bytes(b"half")
    assert P.storage_report()["convertible"] == sum((song / f"{n}.flac").stat().st_size for n in P.STEMS)   # 會跳過的不列入
    P.compact_song(song, lambda: True)
    assert [P.stem_mark(b / "lead.flac") for b in (song, v)] == ["", ""]
    P.compact_song(song)
    assert [P.stem_mark(b / "lead.flac") for b in (song, v)] == [P.STEM_REDUCED, ""]
    assert not (song / "lead.tmp.flac").exists() and (v / "lead.tmp.flac").read_bytes() == b"half"


def test_compact_library_says_which_songs_to_retry_later(P, song):
    """正在轉換 KEY 的歌會跳過：要說明，不然按鈕還在、看不出原因。已經壓縮過的歌沒有東西要做，不提。"""
    msgs, asked = [], []
    P.compact_library(lambda m, p: msgs.append(m), lambda sid: asked.append(sid) or True)
    assert asked[0] == SID and P.stem_mark(song / "lead.flac") == ""
    assert "1 首正在轉換 KEY，請稍後再壓縮一次" in msgs[-1] and "沒有全部轉換" not in msgs[-1]
    P.compact_library(lambda m, p: msgs.append(m))
    assert P.stem_mark(song / "lead.flac") == P.STEM_REDUCED and "KEY" not in msgs[-1]
    P.compact_library(lambda m, p: msgs.append(m), lambda sid: True)
    assert "KEY" not in msgs[-1]


def test_files_that_cannot_be_deleted_are_not_counted_as_saved(P, song):
    """舊的移調版本、原始檔正在用而刪不掉：只算真的刪掉的，並且要回報。"""
    for n in P.STEMS:
        P.write_wav(song / f"{n}.flac", _noise(0.2), mark=P.STEM_REDUCED)
    P.update_meta(song, duration=round(N / P.SR, 3))
    old = song / "v_k+2_s100"
    old.mkdir()
    files = [old / "a.wav", old / "b.wav", song / "original.mp3"]
    for f, size in zip(files, (1000, 200, 30), strict=True):
        f.write_bytes(b"x" * size)
    failed = []
    with open(files[0], "rb"), open(files[2], "rb"):
        assert P.compact_song(song, on_fail=failed.append) == 200
    assert len(failed) == 2 and [f.exists() for f in files] == [True, False, True]
    assert P.compact_song(song) == 1030 and not old.exists() and not files[2].exists()


def test_duet_cleanup_leaves_user_folders_alone(P, song, monkeypatch, tmp_path):
    """啟動時清掉對唱殘檔：只清程式自己的移調版本；沒有權限的資料夾不能讓清理中斷。"""
    from leihu.web import background

    monkeypatch.setattr(P, "DATA", tmp_path)
    monkeypatch.setattr(P, "MODELS", tmp_path / "models")
    backup = P.LIB / "my backup"
    mine, ours = [song / "v_keep" / "male.wav", song / "v2_backup" / "female.flac", backup / "male.wav"], song / "v2_k+2_s100" / "male.wav"
    for f in (*mine, ours):
        f.parent.mkdir()
        f.write_bytes(b"x")
    locked, real = P.LIB / "abcdef0123", P._variant_dirs
    locked.mkdir()

    def variant_dirs(d):
        if d == locked:
            raise PermissionError(13, "Access is denied", str(d))
        return real(d)
    monkeypatch.setattr(P, "_variant_dirs", variant_dirs)
    try:
        background.remove_duet_leftovers()
        assert all(f.exists() for f in mine) and not ours.exists()
        assert (tmp_path / ".duet_cleaned").exists()
    finally:
        locked.rmdir()
        shutil.rmtree(backup)


def test_compact_leaves_user_backup_folders_alone(P, song):
    """使用者在歌曲庫裡自己複製的備份（名稱不是歌曲編號、不是移調版本）：壓縮不能復原，不能動。"""
    backup, hidden, inner = P.LIB / f"{SID}-backup", P.LIB / ".my-backup", song / "v2_backup"
    shutil.copytree(song, backup)
    shutil.copytree(song, hidden)
    inner.mkdir()
    shutil.copy2(song / "lead.flac", inner / "lead.flac")
    try:
        P.compact_library(lambda *a: None)
        assert P.stem_mark(song / "lead.flac") == P.STEM_REDUCED
        assert [P.stem_mark(d / "lead.flac") for d in (backup, hidden, inner)] == ["", "", ""]
        assert P.storage_report()["saving"] == 0   # 不然按鈕會一直在
    finally:
        shutil.rmtree(backup)
        shutil.rmtree(hidden)


@pytest.mark.skipif(sys.platform != "win32", reason="junction 只有 Windows 有")
def test_compact_does_not_follow_links(P, song, tmp_path, monkeypatch):
    """歌曲、移調版本的資料夾連到別處（備份、原版的歌曲庫）：壓縮不能復原，不能改到那邊的檔案。"""
    import _winapi

    other, variant, linked = tmp_path / "song", tmp_path / "variant", P.LIB / "linkedsong1"
    shutil.copytree(song, other)
    shutil.copytree(song, variant)
    _winapi.CreateJunction(str(other), str(linked))
    names = ("v2_k+2_s100", "v_k+2_s100")   # 後面是 1.3 以前的，壓縮時會刪掉
    for name in names:
        _winapi.CreateJunction(str(variant), str(song / name))
    errors = []
    monkeypatch.setattr(P, "log_error", lambda what, e: errors.append((what, e)))
    try:
        P.compact_library(lambda *a: None)
        assert errors == []
        assert P.stem_mark(song / "lead.flac") == P.STEM_REDUCED
        assert [P.stem_mark(d / "lead.flac") for d in (other, variant)] == ["", ""]
        assert P.storage_report()["saving"] == P.storage_report()["removable"] == 0
    finally:
        linked.unlink()
        for name in names:
            (song / name).unlink()


def test_compact_skips_flac_that_is_not_16_bit(P, song):
    """使用者自己換成 24 位元的分軌：轉成 16 位元就失真了，不能動，也不能列為可壓縮。"""
    for n in P.STEMS:
        sf.write(str(song / f"{n}.flac"), _noise(0.2).T, P.SR, subtype="PCM_24")
    before = (song / "lead.flac").read_bytes()
    assert P.storage_report()["saving"] == 0
    P.compact_song(song)
    assert (song / "lead.flac").read_bytes() == before


def test_compact_api_needs_explicit_flag(app_module, monkeypatch):
    """同一個網址以前是無損轉換：沒有明確說要降位元的請求（更新前開著的頁面）要擋下來。"""
    from leihu.web import storage

    monkeypatch.setattr(storage.jobs, "submit", lambda *a, **k: "job1")
    c = app_module.app.test_client()
    # data=None：舊頁面什麼都沒帶。要說明原因，不是「請求失敗（400）」
    for body in ({"data": None}, {"data": "["}, {"json": []}, {"json": {}}, {"json": {"reduce_stems": "true"}}):
        r = c.post("/api/storage/compact", **body)
        assert r.status_code == 400 and "重新整理頁面" in r.get_json()["error"], body
    assert c.post("/api/storage/compact", json={"reduce_stems": True}).get_json() == {"job": "job1"}


def test_save_stem_leaves_no_temp_file_when_disk_is_full(P, song, monkeypatch):
    """留下的暫存檔會讓「壓縮分軌」以為正在寫入，跳過整首。"""
    monkeypatch.setattr(P, "_replace_retry", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        P.save_stem(song, "lead", _noise(0.2))
    assert not list(song.glob("*.tmp.*"))


def test_cleaner_waits_for_compact(app_module, P, song, monkeypatch):
    """壓縮的暫存檔沿用幾個月前的修改時間：定期清理不能把它當成過期的刪掉。"""
    from leihu.web import background as B

    tmp = song / "lead.tmp.flac"
    tmp.write_bytes(b"x")
    os.utime(tmp, (1, 1))
    st = {"id": "c1", "kind": "process", "song": "", "label": "compact", "status": "running", "created": 0.0}
    monkeypatch.setitem(B.jobs.state, "c1", st)
    B._clean_library()
    assert tmp.exists()
    st["status"] = "queued"   # 還在排隊（例如直播中暫停）：清理照常，不然會整晚停著
    B._clean_library()
    assert not tmp.exists()


def test_cleaner_and_compact_never_touch_a_song_together(app_module, P, song, monkeypatch):
    """清理檢查完「沒有在壓縮」之後壓縮才開始：等這首壓縮完才清，不能刪掉正在寫的暫存檔。"""
    import threading

    from leihu.web import background as B

    kept = []

    def compact(d, *a):
        tmp = d / "lead.tmp.flac"
        tmp.write_bytes(b"x")
        os.utime(tmp, (1, 1))
        t = threading.Thread(target=B._clean_library, daemon=True)   # 這裡沒有登記壓縮工作，同「剛檢查完」
        t.start()
        t.join(0.5)
        kept.append((tmp.exists(), t))
        tmp.unlink(missing_ok=True)
        return 0

    monkeypatch.setattr(P, "compact_song", compact)
    P.compact_library(lambda *a: None)
    for _, t in kept:
        t.join(10)
    assert kept and all(there for there, _ in kept) and not any(t.is_alive() for _, t in kept)


@pytest.mark.parametrize("case", ["convert", "duplicate", "original", "import"])
def test_nothing_is_deleted_before_the_new_file_is_on_disk(P, song, monkeypatch, case):
    """新檔還沒真的寫進磁碟就刪另一份，這時斷電會兩份都沒了。"""
    P.update_meta(song, duration=N / P.SR)
    old = song / ("original.wav" if case in ("original", "import") else "mix.wav")
    if case == "convert":
        (song / "mix.flac").unlink()
    P.write_wav(old, _noise(0.2))
    _older(old)
    P.update_meta(song, steps={"import": case != "import", "separate": True})
    flushed = []

    def fail(path):
        flushed.append(path.name)
        raise OSError("還沒寫進磁碟")

    monkeypatch.setattr(P, "_flush_to_disk", fail)
    if case == "import":   # 磁碟不支援時每次都會失敗：匯入要照常完成，只是原始檔先留著
        P.step_import(song, lambda *a: None)
        assert P.read_meta(song)["steps"]["import"] is True
    else:
        P.compact_song(song)
    assert old.exists() and ("mix.tmp.flac" if case == "convert" else "mix.flac") in flushed
    monkeypatch.undo()
    P.compact_song(song)
    assert not old.exists() and P._readable(song / "mix.flac")


@pytest.mark.parametrize(("times", "done"), [(2, True), (99, False)])
def test_flush_tries_again_when_another_program_has_the_file(P, song, monkeypatch, times, done):
    """防毒、雲端同步會短暫佔住剛寫好的檔案。"""
    calls = []

    def fsync(fd):
        calls.append(fd)
        if len(calls) <= times:
            raise PermissionError(13, "locked")

    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    monkeypatch.setattr(P.os, "fsync", fsync)
    if done:
        P._flush_to_disk(song / "mix.flac")
        assert len(calls) == 3
    else:
        with pytest.raises(PermissionError):
            P._flush_to_disk(song / "mix.flac")


def test_compact_library_lets_other_jobs_go_first(P, song, monkeypatch):
    """幾百首要壓縮半小時以上：有錄音評分、匯入在排隊時，做完一首就讓位；接著做時省下的大小要接著加。"""
    other = P.LIB / "stemcomp02"
    shutil.copytree(song, other)
    try:
        sizes, msgs = [], []
        real = P.compact_song
        monkeypatch.setattr(P, "compact_song", lambda *a: sizes.append(real(*a)) or sizes[-1])
        q = P.Jobs()
        before: dict = {}
        jid = q.submit("process", "", lambda r: P.compact_library(r, before=before), label="compact")
        take = ""
        for nth in range(3):
            got, fn, _ = q._next(False, 1)
            take = take or q.submit("take", SID, lambda r: None)   # 壓縮開始之後才來的（還沒開始的話，評分直接先做）
            want = (jid, take, jid)[nth]
            assert got == want
            q._work(got, fn)
            msgs.append(q.get(jid)["step"])
            if want == jid and len(msgs) == 1:
                assert len([s for s in sizes if s > 0]) == 1 and q.get(jid)["status"] == "queued"
                assert msgs[0] == "先做其他工作，之後接著做"
                assert before["saved"] == sum(sizes)
        assert q.get(jid)["status"] == "done"   # 沒有別的工作在等：一次做完
        assert len([s for s in sizes if s > 0]) == 2 and before["saved"] == sum(sizes)
        assert q.get(jid)["step"].startswith("完成：省下") and q.get(take)["step"] == "完成"   # 結果不能被「完成」蓋掉
        assert all(P.stem_mark(d / "lead.flac") == P.STEM_REDUCED for d in (song, other))
    finally:
        shutil.rmtree(other, ignore_errors=True)


def test_compact_total_survives_a_pause(P, song, monkeypatch):
    """按全部暫停、開始直播時也是從頭再跑：完成時的總數要包含暫停前省下的。"""
    other = P.LIB / "stemcomp02"
    shutil.copytree(song, other)
    try:
        sizes = {SID: 30_000_000, "stemcomp02": 40_000_000}
        monkeypatch.setattr(P, "compact_song", lambda d, *a: sizes.pop(d.name, 0))
        before, msgs = {}, []

        def pause(m, p):
            if len(sizes) == 1:
                raise P.JobDeferred("paused")

        with pytest.raises(P.JobDeferred):
            P.compact_library(pause, before=before)
        P.compact_library(lambda m, p: msgs.append(m), before=before)
        assert msgs[-1] == "完成：省下 70 MB"
    finally:
        shutil.rmtree(other, ignore_errors=True)


def test_compact_library_does_not_yield_without_progress(P, song):
    """沒有東西可壓縮時不讓位：不然排隊中的工作一直不能開始時，會永遠從頭重來。"""
    for n in P.STEMS:
        P.write_wav(song / f"{n}.flac", _noise(0.2), mark=P.STEM_REDUCED)
    msgs = []

    def report(m, p):
        msgs.append(m)

    report.others_waiting = lambda: True
    P.compact_library(report)
    assert msgs[-1].startswith("完成")


@pytest.mark.parametrize("error", [None, OSError("x")])
def test_key_change_waits_for_the_song_being_compacted(app_module, P, song, monkeypatch, error):
    """壓縮到這首時才按升降 KEY：等這首壓縮完再轉，不然讀到一半檔案會從 WAV 換成 FLAC。"""
    from leihu.web.common import vjobs

    waits = []

    def compact(d, *a):
        waits.append([vjobs.wait_for({"song": s}) for s in (SID, "othersong1")])
        if error:
            raise error
        return 0

    monkeypatch.setattr(P, "compact_song", compact)
    P.compact_library(lambda *a: None)
    assert [True, False] in waits and not vjobs.wait_for({"song": SID})


def test_compact_progress_shows_small_sizes(P, monkeypatch, tmp_path):
    """省不到 0.1 GB 用 MB；只加了標記、檔案反而大一點時不顯示 -0.0。"""
    monkeypatch.setattr(P, "LIB", tmp_path)   # 只有一首歌：共用的歌曲庫裡有別的測試留下的歌，會重複加
    (tmp_path / SID).mkdir()
    for saved, text in ((-50, "完成：省下 0 MB"), (52_000_000, "完成：省下 52 MB"), (2_340_000_000, "完成：省下 2.3 GB")):
        monkeypatch.setattr(P, "compact_song", lambda *a, saved=saved: saved)
        msgs = []
        P.compact_library(lambda m, p, msgs=msgs: msgs.append(m))
        assert msgs[-1] == text


def test_compact_ignores_songs_deleted_before_their_turn(P, monkeypatch, tmp_path):
    """排在後面的歌輪到之前刪掉了：不算「沒有全部轉換」。"""
    monkeypatch.setattr(P, "LIB", tmp_path)
    for sid in ("deleted001", "deleted002"):
        (tmp_path / sid).mkdir()
        P.write_meta(tmp_path / sid, {"id": sid})
    seen, msgs, real = [], [], P.compact_song

    def compact(d, *a):   # 第一首做的時候另一首被刪掉；兩首都用真的 compact_song 做
        seen.append(d.exists())
        for other in tmp_path.iterdir():
            if other != d:
                shutil.rmtree(other)
        return real(d, *a)

    monkeypatch.setattr(P, "compact_song", compact)
    P.compact_library(lambda m, p: msgs.append(m))
    assert seen == [True, False] and msgs[-1] == "完成：省下 0 MB"


def test_setting_default_off_and_saved(app_module, P, setting):
    assert P.DEFAULT_CONFIG["compress_stems"] is False
    c = app_module.app.test_client()
    assert c.get("/api/config").get_json()["compress_stems"] is False
    assert c.post("/api/config", json={"compress_stems": True}).get_json()["compress_stems"] is True
    assert P.load_config()["compress_stems"] is True
