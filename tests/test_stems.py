"""第 6a 批：分軌一致性（69、70）。

KEY 版本跟著原調分軌失效（含資料夾刪不掉時的 .stale 記號）、主唱與合音兩軌一起換、分軌改了要重新分析旋律
（pitch_stale）、補做高品質分離時顯示卡又卡住不清掉 live_light、伺服器讀自己的分軌不退回 audioread。
"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID = "stemtest01"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True, "separate": True, "pitch": True},
                                             "separation": "uvr"}), "utf-8")
    for name, v in (("lead", 0.1), ("back", 0.2), ("inst", 0.3), ("mix", 0.4)):
        P.save_stem(d, name, np.full((2, N), v, dtype=np.float32))
    vd = P.variant_dir(d, 2, 1.0)
    vd.mkdir()
    for s in P.STEMS:
        P.save_stem(vd, s, np.zeros((2, N), dtype=np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _level(P, d, name):
    return round(float(P.read_audio(P.stem_path(d, name)).mean()), 2)


def test_undeletable_key_version_is_marked_stale(song, monkeypatch, app_module):
    """Windows 上檔案正在被讀時資料夾刪不掉：留記號，variant_ready、音訊路由不把它當成有效版本，step_variant 整份重做。"""
    import pipeline as P

    monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **k: None)
    P.invalidate_variants(song)
    vd = P.variant_dir(song, 2, 1.0)
    assert vd.exists() and (vd / P.VARIANT_STALE).exists()
    assert not P.variant_ready(song, 2, 1.0)
    c = app_module.app.test_client()
    assert c.get(f"/api/songs/{SID}/audio/lead?key=2&speed=1").status_code == 404
    assert c.get(f"/api/songs/{SID}/audio/mix?key=2&speed=1").status_code == 200  # 原調的 mix 照常

    redone = []
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (redone.append(1) or y[:, max(0, a - sr):b + sr], max(0, a - sr)))
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert len(redone) == len(P.STEMS)  # 三軌都重做，不是「檔案已經在」就跳過
    assert not (vd / P.VARIANT_STALE).exists()
    assert P.variant_ready(song, 2, 1.0)
    assert _level(P, vd, "lead") == 0.1  # 用的是現在的原調分軌


def test_step_pitch_clears_pitch_stale(song, monkeypatch):
    import pipeline as P

    P.update_meta(song, pitch_stale=True)
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    monkeypatch.setattr(P, "track_pitch", lambda y, cfg=None, strict=False: np.full(100, 60.0, np.float32))
    P.step_pitch(song, {}, lambda *a: None)
    assert "pitch_stale" not in P.read_meta(song)


def test_background_skips_stale_pitch_without_stems(song, monkeypatch, app_module):
    """還沒分離完的新歌（匯入時分離失敗）不用補旋律，不要每次開程式都排一個會失敗的工作。"""
    import pipeline as P
    from leihu.web import background, common

    meta = P.read_meta(song)
    meta["steps"]["separate"] = False
    P.write_meta(song, dict(meta, pitch_stale=True))
    monkeypatch.setattr(background, "_PITCH_RETRIED", set())
    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(song)])
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))   # _lead_fix_scan 吞例外：出錯不能白過（T9）
    background._lead_fix_scan()
    assert common.jobs.state == {}


# ---------------------------------------------------------------- 讀自己的分軌


def test_read_audio_without_fallback_raises_on_bad_file(tmp_path, app_module):
    """soundfile 讀不了時，librosa 會退回 audioread（可能讀出殘缺的音訊、不報錯）；讀自己的分軌要直接報錯。"""
    import soundfile as sf

    import pipeline as P

    bad = tmp_path / "lead.flac"
    bad.write_bytes(b"fLaC" + b"\x00" * 64)
    with pytest.raises(sf.SoundFileRuntimeError):
        P.read_audio(bad, fallback=False)


def test_read_audio_without_fallback_matches_default(song):
    """同一個檔案兩種讀法數值完全相同（只差讀不了時要不要退回）。"""
    import pipeline as P

    p = P.stem_path(song, "lead")
    for kw in ({}, {"sr": P.PITCH_SR, "mono": True}):
        assert np.array_equal(P.read_audio(p, **kw), P.read_audio(p, fallback=False, **kw))


def test_variant_of_empty_stem_reports_user_error(song, monkeypatch):
    """舊的 WAV 分軌是 0 秒：要顯示能看懂的錯誤，不是 range() arg 3 must not be zero（0 秒的 FLAC 讀檔就會失敗）。"""
    import pipeline as P

    P.stem_path(song, "lead").unlink()
    P.write_wav(song / "lead.wav", np.zeros((2, 0), np.float32))
    P.invalidate_variants(song)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    with pytest.raises(P.UserError, match="分軌檔是空的"):
        P.step_variant(song, 2, 1.0, lambda *a: None)


@pytest.mark.parametrize("when", ["before", "after"])   # 開檔之前、寫完還沒改名
def test_variant_folder_deleted_while_saving(song, monkeypatch, when):
    """移調正在寫檔時，重新分離把 KEY 版本資料夾刪掉：工作不能報錯，也不能當成做好了。"""
    import pipeline as P

    P.invalidate_variants(song)
    vd = P.variant_dir(song, 2, 1.0)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (y[:, max(0, a - sr):b + sr], max(0, a - sr)))
    write_wav, deleted = P.write_wav, []

    def write(path, *a):
        first = path.parent == vd and not deleted
        if first and when == "before":
            P.invalidate_variants(song)
        try:
            write_wav(path, *a)
        finally:
            if first:
                P.invalidate_variants(song)
                deleted.append(not vd.exists())

    monkeypatch.setattr(P, "write_wav", write)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert deleted == [True]
    assert not P.variant_ready(song, 2, 1.0)


def test_variant_write_error_is_not_swallowed(song, monkeypatch):
    """資料夾還在時寫檔失敗（例如磁碟滿）：照樣報錯。"""
    import pipeline as P

    P.invalidate_variants(song)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (y[:, max(0, a - sr):b + sr], max(0, a - sr)))

    def write(*a, **k):
        raise P.sf.LibsndfileError(2)

    monkeypatch.setattr(P, "write_wav", write)
    with pytest.raises(P.sf.LibsndfileError):
        P.step_variant(song, 2, 1.0, lambda *a: None)
