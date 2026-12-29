"""新歌保留匯入的原檔 source.*，不另存 mix.flac（docs/stem-compression-plan.md 第 5 節）。

哪些檔案會保留、中斷後重跑、重新分離時解碼、清理和空間報告不會刪掉它。
"""

from __future__ import annotations

import json
import os
import shutil

import numpy as np
import pytest
import soundfile as sf

SID = "keepsrc001"
SEC = 3


def _tone(sr=48000, ch=2):
    t = np.arange(SEC * sr) / sr
    y = 0.3 * np.sin(2 * np.pi * 440 * t) + 0.1 * np.sin(2 * np.pi * 1230 * t)
    return np.stack([y] * ch, axis=1).astype(np.float32)


def _encode(path, fmt):
    """不看副檔名：使用者的檔案可能叫 .tmp。"""
    fmt, sub, sr = {"opus": ("OGG", "OPUS", 48000), "mp3": ("MP3", "MPEG_LAYER_III", 44100)}[fmt]
    sf.write(str(path), _tone(sr), sr, format=fmt, subtype=sub)
    return path


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture
def song(P):
    """剛加進歌曲庫、還沒匯入，沒有原始檔。"""
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}, "notes": []}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def kept(P, song):
    """已經匯入、保留了 Opus 原檔的歌。"""
    _encode(song / "original.opus", "opus")
    P.step_import(song, _quiet)
    return song


def _quiet(*a):
    pass


def _names(d):
    return sorted(f.name for f in d.iterdir() if f.stem in ("original", "source", "mix") or f.name.startswith(("original.", "source.")))


# ---------------------------------------------------------------- 匯入


@pytest.mark.parametrize("fmt", ["opus", "mp3"])
def test_import_keeps_compressed_file(P, song, fmt):
    raw = _encode(song / f"original.{fmt}", fmt).read_bytes()
    P.step_import(song, _quiet)
    assert _names(song) == [f"source.{fmt}"]
    assert (song / f"source.{fmt}").read_bytes() == raw
    meta = P.read_meta(song)
    assert meta["steps"]["import"] is True and meta["lufs"] is not None and abs(meta["duration"] - SEC) < 0.1


def test_import_of_large_or_wav_file_still_makes_mix(P, song):
    """無損檔照舊轉成 mix.flac；16 kHz 單聲道的 WAV 只有 18%，但它沒有壓縮過。"""
    noise = np.random.default_rng(0).standard_normal((SEC * P.SR, 2)).astype(np.float32) * 0.2
    for name, y, sr in (("original.flac", noise, P.SR), ("original.wav", _tone(16000, 1), 16000)):
        sf.write(str(song / name), y, sr)
        P.step_import(song, _quiet)
        assert _names(song) == ["mix.flac"], name


def test_decoded_source_is_what_mix_would_have_been(P, kept, tmp_path):
    """重新分離用的內容，和以前匯入時另存的 mix.flac 逐一相同。"""
    want = P.save_stem(tmp_path, "mix", P.read_audio(kept / "source.opus"))
    out = tmp_path / "sep"
    out.mkdir()
    got = P.decode_mix(kept, out)
    assert got.parent == out and got.read_bytes() == want.read_bytes()


def test_unchecked_mix_is_decoded_before_the_separation_packages_open_it(P, song, tmp_path, monkeypatch):
    """分離套件自己用 libsndfile 開檔：別人給的歌曲庫裡，改了副檔名的 mix 不能把路徑直接交給它。"""
    y = _tone(P.SR, 2)
    sf.write(str(song / "mix.flac"), y, P.SR, format="FLAC", subtype="PCM_16")
    assert P.decode_mix(song, tmp_path) == song / "mix.flac"
    sf.write(str(song / "mix.flac"), y, P.SR, format="W64", subtype="PCM_16")
    got = P.decode_mix(song, tmp_path)
    assert got.parent == tmp_path and sf.info(str(got)).format == "FLAC"

    import leihu.audio_io as A

    sf.write(str(song / "mix.flac"), y, P.SR, format="FLAC", subtype="PCM_16")
    monkeypatch.setattr(A, "MAX_PCM", y.size * 2)   # 很小的 FLAC 也能解出幾十 GB：不交給會整檔讀的套件
    with pytest.raises(P.UserError, match="太長"):
        P.decode_mix(song, tmp_path)


@pytest.mark.parametrize("ext", ["tmp", "part", "part-frag3"])
def test_users_file_may_be_called_tmp(P, song, ext):
    """搬移歌曲庫不搬這種名稱的檔案，定期清理會刪掉：不能留成唯一的原曲。"""
    _encode(song / f"original.{ext}", "opus")
    P.step_import(song, _quiet)
    assert _names(song) == ["mix.flac"]


def test_new_original_replaces_the_old_mix(P, song):
    P.save_stem(song, "mix", np.zeros((2, 4410), np.float32))
    _encode(song / "original.mp3", "mp3")
    P.step_import(song, _quiet)
    assert _names(song) == ["source.mp3"] and P.mix_path(song).name == "source.mp3"


def test_closed_before_import_is_recorded(P, song, monkeypatch):
    """改名後、記下「已匯入」之前程式關閉：重跑要完成匯入，唯一的原檔還在。"""
    raw = _encode(song / "original.opus", "opus").read_bytes()
    with monkeypatch.context() as m:
        m.setattr(P, "update_meta", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("closed")))
        with pytest.raises(RuntimeError):
            P.step_import(song, _quiet)
    assert not P.read_meta(song)["steps"].get("import")
    P.step_import(song, _quiet)
    assert P.read_meta(song)["steps"]["import"] is True
    assert _names(song) == ["source.opus"] and (song / "source.opus").read_bytes() == raw


def test_retry_never_drops_the_only_source(P, song, monkeypatch):
    """重試時解碼變短，檔案相對變大、超過 25%：唯一的原檔照樣留著。"""
    _encode(song / "source.opus", "opus")
    monkeypatch.setattr(P, "read_audio", lambda *a, **k: np.zeros((2, 4410), np.float32))
    P.step_import(song, _quiet)
    assert _names(song) == ["source.opus"]


def test_kept_file_is_on_disk_before_the_old_one_goes(P, song, monkeypatch):
    """斷電時不能只剩還在系統快取裡的那一份：先寫進磁碟，才刪舊的 mix。"""
    P.save_stem(song, "mix", np.zeros((2, 4410), np.float32))
    _encode(song / "original.opus", "opus")
    at_flush = []
    monkeypatch.setattr(P, "_flush_to_disk", lambda f: at_flush.append((f.name, _names(song))))
    P.step_import(song, _quiet)
    assert at_flush == [("original.opus", ["mix.flac", "original.opus"])]
    assert _names(song) == ["source.opus"]


def test_rename_failure_falls_back_to_mix(P, song, monkeypatch):
    _encode(song / "original.opus", "opus")
    real = P._replace_retry

    def locked(src, dst):
        if dst.name.startswith("source."):
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", locked)
    P.step_import(song, _quiet)
    assert _names(song) == ["mix.flac"] and P.read_meta(song)["steps"]["import"] is True


def test_rerun_after_yield_does_not_reimport(P, song, monkeypatch):
    _encode(song / "original.opus", "opus")
    imports, separations, real = [], [], P.step_import

    def step_separate(*a):
        separations.append(1)
        if len(separations) == 1:
            raise P.JobDeferred("paused")
        return False

    monkeypatch.setattr(P, "step_import", lambda *a: (imports.append(1), real(*a)))
    monkeypatch.setattr(P, "step_separate", step_separate)
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: None)
    run = P.process_song(SID, ["import", "separate"])
    with pytest.raises(P.JobDeferred):
        run(_quiet)
    run(_quiet)
    assert (len(imports), len(separations)) == (1, 2) and _names(song) == ["source.opus"]


# ---------------------------------------------------------------- 重新分離


def test_separation_and_its_fallback_get_decoded_audio(P, kept, monkeypatch):
    """高品質失敗、改用標準模型時會清空暫存資料夾：要重新解碼，不然標準模型也找不到檔案。"""
    seen = []

    def _separate(model, inp, tmp, *a, **k):
        seen.append((inp.suffix, sf.info(str(inp)).frames))
        if model == P.HQ_VOCAL:
            raise RuntimeError("bad model")
        out = []
        for kind in ("Vocals", "Instrumental"):
            out.append(tmp / f"{model}_{len(seen)}_({kind}).wav")
            sf.write(str(out[-1]), np.full((SEC * P.SR, 2), 0.1, np.float32), P.SR)
        return out

    monkeypatch.setattr(P, "_separate", _separate)
    monkeypatch.setattr(P, "ensure_model", lambda name, progress=None: None)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: P.HQ_VOCAL)
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: cfg["karaoke_model"])
    monkeypatch.setattr(P, "_autocast_ok", lambda: False)
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: 0.0)
    monkeypatch.setattr(P, "harmony_ratio", lambda d: None)
    monkeypatch.setattr(P, "_HQ_FAIL", {"vocal": 0, "kara": 0})
    monkeypatch.setattr(P, "_check_model_file", lambda name: None)
    monkeypatch.setattr(P, "_model_file_ok", lambda path, size, sha: True)
    P.separate_uvr(kept, {"separation_model": "std_vocal.onnx", "karaoke_model": "std_kara.onnx"}, _quiet)
    n = P.read_audio(kept / "source.opus").shape[1]
    assert seen[:2] == [(".flac", n), (".flac", n)] and len(seen) == 3
    assert all(sf.info(str(P.stem_path(kept, s))).frames == n for s in P.STEMS)
    assert _names(kept) == ["source.opus"] and not (kept / "_sep").exists()


@pytest.mark.parametrize("name", ["back", "inst"])
def test_fallback_separation_replaces_all_stems_or_none(P, kept, monkeypatch, name):
    """聲像分離備援換到一半有一軌寫不進去：三軌都還是原本的，不會一新一舊。"""
    P.separate_dsp(kept, _quiet)
    before = {s: P.stem_path(kept, s).read_bytes() for s in P.STEMS}
    real, real_read = P._replace_retry, P.read_audio
    monkeypatch.setattr(P, "read_audio", lambda p, *a, **k: real_read(p, *a, **k) * 0.5)   # 這次分出來的和上次不同

    def replace(src, dst):
        if src.name.startswith(f"{name}.tmp"):
            raise PermissionError("檔案被佔用")
        return real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", replace)
    with pytest.raises(PermissionError):
        P.separate_dsp(kept, _quiet)
    assert {s: P.stem_path(kept, s).read_bytes() for s in P.STEMS} == before


def test_cut_off_decode_does_not_replace_the_stems(P, kept, tmp_path, monkeypatch):
    """ffmpeg 解碼到一半失敗不會報錯，只會變短：重新分離（和聲像分離備援）要停下來，完整的分軌還在。"""
    P.separate_dsp(kept, _quiet)
    before = P._stems_sig(kept)
    real = P.read_audio
    monkeypatch.setattr(P, "read_audio", lambda p, *a, **k: real(p, *a, **k)[..., :P.SR])
    with pytest.raises(P.UserError, match="只讀到 1 秒"):
        P.decode_mix(kept, tmp_path)
    with pytest.raises(P.UserError, match="只讀到 1 秒"):
        P.separate_dsp(kept, _quiet)
    assert P._stems_sig(kept) == before


def _start_late(path, n):
    """每一頁 Ogg 的時間往後移 n 個取樣，第一個取樣就不是從 0 開始：YouTube 的 webm 換成 .opus 後是這樣（n=24）。"""
    raw, at = bytearray(path.read_bytes()), 0
    while at < len(raw):
        size = 27 + raw[at + 26] + sum(raw[at + 27:at + 27 + raw[at + 26]])
        if pos := int.from_bytes(raw[at + 6:at + 14], "little"):   # 0 是檔頭頁
            raw[at + 6:at + 14] = (pos + n).to_bytes(8, "little")
            raw[at + 22:at + 26], crc = bytes(4), 0
            for b in raw[at:at + size]:
                crc ^= b << 24
                for _ in range(8):
                    crc = (crc << 1 ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
            raw[at + 22:at + 26] = crc.to_bytes(4, "little")
        at += size
    path.write_bytes(raw)


def test_unreadable_source_says_why(P, song, monkeypatch):
    """m4a 只能靠 ffmpeg 讀：找不到時要說需要安裝 ffmpeg，不能只寫「AI 分離失敗，保留原本的分軌：」加上看不懂的錯誤。"""
    (song / "source.m4a").write_bytes(b"x")
    monkeypatch.setattr(P, "ffmpeg_path", lambda: None)
    with pytest.raises(P.UserError, match=r"無法讀取這個音訊檔（\.m4a）.*ffmpeg"):
        P.read_mix(song)


def test_opus_starts_at_the_first_sample(P, song):
    """libsndfile 開檔後直接讀這種 Opus 會偏移，新舊流程的分離結果就會不同。"""
    f = _encode(song / "a.opus", "opus")
    _start_late(f, 24)
    want, _ = sf.read(str(f), dtype="float32", always_2d=True)   # sf.read 會先回到開頭
    from leihu.audio_io import load_audio
    assert np.array_equal(load_audio(f, 48000, False), want.T)


def test_other_readers_use_the_source(P, app_module, kept):
    P.separate_dsp(kept, _quiet)
    assert all(P.stem_path(kept, s).exists() for s in P.STEMS)
    sig = P._stems_sig(kept)
    assert sig.count("|") == 3
    os.utime(kept / "source.opus", (1, 1))
    assert P._stems_sig(kept) != sig

    lufs = P.read_meta(kept)["lufs"]
    P.update_meta(kept, lufs=None)
    assert abs(P.measure_loudness(kept)["lufs"] - lufs) < 0.05

    (kept / "meta.json").write_text('{"id": broken', "utf-8")
    assert P.read_meta(kept)["steps"]["import"] is True

    assert app_module.app.test_client().get(f"/api/songs/{SID}/audio/mix").status_code == 404


def test_storage_never_counts_or_deletes_the_source(P, kept):
    P.separate_dsp(kept, _quiet)
    assert P.storage_report()["removable"] == 0
    P.compact_song(kept)
    os.utime(kept / "source.opus", (1, 1))
    P.clean_song(kept)
    assert _names(kept) == ["source.opus"]


@pytest.mark.parametrize("source", ["complete", "cut", "unreadable"])
def test_leftover_original_goes_only_when_the_source_is_good(P, kept, source):
    """匯入時沒刪掉的 original.*（被別的程式佔住）：「壓縮分軌」確認原曲和三軌都完整才刪。"""
    P.separate_dsp(kept, _quiet)
    if source == "cut":
        sf.write(kept / "source.opus", _tone()[:48000], 48000, format="OGG", subtype="OPUS")   # 3 秒剩 1 秒
    elif source == "unreadable":
        (kept / "source.opus").write_bytes(b"x")
    (kept / "original.webm.part").write_bytes(b"x" * 1000)
    assert P.storage_report()["removable"] == 1000
    P.compact_song(kept)
    if source == "complete":
        assert _names(kept) == ["source.opus"] and P.storage_report()["removable"] == 0
    else:
        assert _names(kept) == ["original.webm.part", "source.opus"]


# ---------------------------------------------------------------- YouTube


def test_partial_downloads_are_not_the_original(P, song):
    for name in ("original.m4a.part", "original.webm.part", "original.webm.ytdl", "original.temp.m4a", "original.webm.part-Frag3"):
        (song / name).write_bytes(b"x")
    assert P._find_original(song) is None
    _encode(song / "original.opus", "opus")
    assert P._find_original(song).name == "original.opus"
    P.step_import(song, _quiet)
    assert _names(song) == ["source.opus"]

@pytest.mark.parametrize("state", ["queued", "paused", "cancelled", "failed"])
@pytest.mark.parametrize("half", ["original.webm.part", "original.opus"])
def test_unfinished_download_is_not_imported(P, song, state, half):
    """下載或轉檔到一半就停掉的歌，按「重新分離」不能把半個檔案當成整首匯入。之後照樣可以重新下載。"""
    _encode(song / half, "opus")   # 讀得到，只是不完整
    P.update_meta(song, source_url="https://youtu.be/abcdefghijk", dl_state=state)
    with pytest.raises(P.UserError, match="還沒從 YouTube 下載完"):
        P.process_song(SID, ["separate"])(_quiet)
    assert _names(song) == [half] and not P.read_meta(song)["steps"].get("import")


def test_prefetched_song_can_be_processed_before_its_turn(P, song):
    """預先下載好的歌還標著排隊中，檔案已經完整。"""
    _encode(song / "original.opus", "opus")
    P.update_meta(song, source_url="https://youtu.be/abcdefghijk", prefetched=True)
    P.set_dl_state(song, "queued")
    P.step_import(song, _quiet)
    assert _names(song) == ["source.opus"]
    meta = P.read_meta(song)   # 不再標「排隊下載」，重開也不會再下載
    assert meta["title"] == "t" and not meta.get("dl_state") and not meta["prefetched"]
    assert SID not in [m["id"] for m in P.pending_downloads()]
