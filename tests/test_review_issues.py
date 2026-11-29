"""docs/review-issues-2.3.5.1.md 的回歸測試。每段標題是問題編號。"""

from __future__ import annotations

import json
import os
import shutil

import numpy as np
import pytest

SID = "reviewissue01"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    P.save_stem(d, "mix", np.full((2, N), 0.3, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _meta(d):
    return json.loads((d / "meta.json").read_text("utf-8"))


# ---------------------------------------------------------------- F1：AI 分離失敗不能用聲像分離蓋掉 AI 分軌


def _fail_uvr(monkeypatch, P):
    def separate_uvr(d, cfg, report):
        raise P.UserError("下載分離模型的設定檔失敗")

    dsp = []
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "separate_dsp", lambda d, report: dsp.append(d))
    return dsp


def test_f1_failed_reprocess_keeps_ai_stems(song, monkeypatch):
    import pipeline as P

    P.save_stem(song, "lead", np.full((2, N), 0.2, np.float32))
    P.update_meta(song, separation="uvr")
    dsp = _fail_uvr(monkeypatch, P)
    with pytest.raises(P.UserError, match="保留原本的分軌"):
        P.step_separate(song, {}, lambda *a: None)
    assert dsp == []
    assert _meta(song)["separation"] == "uvr"


def test_f1_first_time_falls_back_to_dsp_and_is_not_full_quality(song, monkeypatch):
    """第一次處理照舊退回聲像分離；回傳 True，live_light 才不會被當成「高品質補做完成」清掉。"""
    import pipeline as P

    dsp = _fail_uvr(monkeypatch, P)
    assert P.step_separate(song, {}, lambda *a: None) is True
    assert dsp == [song]


# ---------------------------------------------------------------- B1：讀不到的檔案要中止搬移


@pytest.fixture
def move(tmp_path, monkeypatch, app_module):
    import pipeline as P

    lib, tgt = tmp_path / "lib", tmp_path / "new"
    (lib / "x").mkdir(parents=True)
    (lib / "x" / "f.bin").write_bytes(b"abc")
    tgt.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    saved = []
    monkeypatch.setattr(P, "save_config", lambda cfg: saved.append(cfg))
    monkeypatch.setattr(P, "_apply_storage", lambda: None)
    return lib, tgt, saved


def test_b1_unlistable_folder_aborts_move(move, monkeypatch):
    import pipeline as P

    lib, tgt, saved = move
    real = os.scandir

    def scandir(p="."):
        if os.fspath(p) == os.fspath(lib / "x"):
            raise PermissionError(13, "denied", os.fspath(p))
        return real(p)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(P.UserError, match="讀不到"):
        P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert saved == []


def test_b1_unstatable_file_aborts_move(move, monkeypatch):
    import pipeline as P

    lib, tgt, saved = move
    monkeypatch.setattr(os, "walk", lambda src, **kw: [(str(lib), [], ["gone.bin"])])
    with pytest.raises(P.UserError, match="讀不到"):
        P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert saved == []


# ---------------------------------------------------------------- N1：辨識完成不能蓋掉等待期間儲存的手動歌詞


def _recognize(monkeypatch, P, quality_ok, during):
    import gpu_worker as G

    def fake_call(name, *args, progress=None, **kw):
        during()
        return {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [], "lang": "zh",
                "lang_note": "", "language": "zh"}

    monkeypatch.setattr(G, "call", fake_call)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": quality_ok, "reasons": ["測試"]})


@pytest.mark.parametrize("quality_ok", [True, False])
def test_n1_lyrics_saved_during_recognition_are_kept(song, monkeypatch, app_module, quality_ok):
    import pipeline as P

    client = app_module.app.test_client()
    mine = "[00:01.00]我貼的歌詞"

    def save():
        assert client.put(f"/api/songs/{SID}/lyrics", json={"lrc": mine}).status_code == 200

    _recognize(monkeypatch, P, quality_ok, save)
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine
    assert _meta(song)["lyrics_source"] == "manual"


def test_n1_lyrics_saved_while_queued_are_kept(song, monkeypatch, app_module):
    """工作排入之後、輪到辨識之前（例如分離中）儲存的版本也要留著。"""
    import pipeline as P

    mine = "[00:01.00]分離時貼的"
    (song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {"_lrc_before": ""}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine


def test_n1_rerecognizing_an_untouched_manual_song_still_overwrites(song, monkeypatch, app_module):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]舊的手動版本", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {}, lambda *a: None)
    assert "辨識" in (song / "lyrics.lrc").read_text("utf-8")
    assert _meta(song)["lyrics_source"] == "whisper"
