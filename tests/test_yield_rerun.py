"""讓位（全部暫停、直播中暫停、重疊處理記憶體不夠）後，佇列把同一個工作從頭重跑：
已經匯入完成的歌不能再匯入一次（原始檔已經刪掉）、YouTube 的歌不能再下載一次。"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID = "yieldrerun01"


@pytest.fixture
def fresh(app_module):
    """剛加進歌曲庫、還沒匯入的歌：只有原始檔。"""
    import soundfile as sf

    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}, "notes": []}), "utf-8")
    rng = np.random.default_rng(0)
    sf.write(d / "original.wav", (rng.standard_normal((P.SR, 2)) * 0.1).astype(np.float32), P.SR)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _defer_first_separate(monkeypatch, P, defer=True):
    calls = []

    def step_separate(d, cfg, report):
        calls.append(d)
        if defer and len(calls) == 1:
            raise P.JobDeferred("paused")   # 分離到一半按了全部暫停
        return False

    monkeypatch.setattr(P, "step_separate", step_separate)
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: None)
    # YouTube 工作還有旋律和歌詞：不分析、不辨識、不連網（不依賴 auto_recognize_lyrics 的設定）
    monkeypatch.setattr(P, "step_pitch", lambda d, cfg, report: None)
    monkeypatch.setattr(P, "step_lyrics", lambda d, cfg, report: None)
    monkeypatch.setattr(P, "_early_lyrics", lambda meta: None)
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: None)
    return calls


@pytest.fixture(params=["wav", "opus"])   # opus：保留成 source.opus，沒有 mix.flac
def yt(request, fresh, app_module):
    """排隊中的 YouTube 歌：還沒下載。step_youtube 換成寫入原始檔、清掉 dl_state（同真的下載成功）。"""
    import soundfile as sf

    import pipeline as P

    original = fresh / f"original.{request.param}"
    if request.param == "opus":
        noise = sf.read(fresh / "original.wav")[0]
        sf.write(original, noise, 48000, format="OGG", subtype="OPUS")
        (fresh / "original.wav").unlink()
    saved = original.read_bytes()
    original.unlink()
    P.update_meta(fresh, source_url="https://www.youtube.com/watch?v=x", dl_state="queued")
    downloads = []

    def step_youtube(d, url, report):
        downloads.append(url)
        for f in d.glob("original.*"):   # 真的下載也會先清掉上次留下的
            f.unlink()
        original.write_bytes(saved)
        P.set_dl_state(d, None)

    return fresh, downloads, step_youtube


def test_new_original_is_still_imported(fresh, monkeypatch):
    """已經匯入過，但資料夾裡又有原始檔（還沒刪掉的、新放進來的）：照樣匯入。"""
    import pipeline as P

    P.step_import(fresh, lambda *a: None)
    shutil.copy(P.stem_path(fresh, "mix"), fresh / "original.flac")
    imported = []
    monkeypatch.setattr(P, "step_import", lambda d, report: imported.append(d))
    P.process_song(SID, ["import"])(lambda *a: None)
    assert imported == [fresh]


def test_youtube_yield_during_download_redownloads(yt, monkeypatch):
    """下載途中讓位、留下不完整的原始檔：重跑時重新下載，不拿殘檔去匯入。"""
    import pipeline as P

    d, downloads, step_youtube = yt

    def interrupted_first(d, url, report):
        if not downloads:
            downloads.append(url)
            (d / "original.wav").write_bytes(b"RIFF")   # 下載到一半的殘檔
            raise P.JobDeferred("paused")
        step_youtube(d, url, report)

    monkeypatch.setattr(P, "step_youtube", interrupted_first)
    _defer_first_separate(monkeypatch, P, defer=False)
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)
    assert P.read_meta(d)["dl_state"] == "queued"
    run(lambda *a: None)
    assert len(downloads) == 2
    assert P.read_meta(d)["steps"]["import"] is True
