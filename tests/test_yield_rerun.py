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


def test_rerun_after_yield_does_not_reimport(fresh, monkeypatch):
    import pipeline as P

    calls = _defer_first_separate(monkeypatch, P)
    run = P.process_song(SID, ["import", "separate"])
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)
    assert not any(fresh.glob("original.*"))   # 第一次匯入已經刪掉原始檔
    run(lambda *a: None)   # 繼續處理：佇列重跑同一個 fn
    assert len(calls) == 2
    assert P.read_meta(fresh)["steps"]["import"] is True


def test_new_original_is_still_imported(fresh, monkeypatch):
    """已經匯入過，但資料夾裡又有原始檔（還沒刪掉的、新放進來的）：照樣匯入。"""
    import pipeline as P

    P.step_import(fresh, lambda *a: None)
    shutil.copy(P.stem_path(fresh, "mix"), fresh / "original.flac")
    imported = []
    monkeypatch.setattr(P, "step_import", lambda d, report: imported.append(d))
    P.process_song(SID, ["import"])(lambda *a: None)
    assert imported == [fresh]


def test_youtube_rerun_after_yield_does_not_redownload(yt, monkeypatch):
    import pipeline as P

    d, downloads, step_youtube = yt
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    calls = _defer_first_separate(monkeypatch, P)
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)
    run(lambda *a: None)
    assert len(downloads) == 1
    assert len(calls) == 2
    meta = P.read_meta(d)
    assert meta["steps"]["import"] is True
    assert not meta.get("dl_state")


def test_youtube_second_yield_after_download_is_cleared_when_done(yt, monkeypatch):
    """Codex 審查：下載完讓位，重跑時在「已下載完成」又讓位（標回排隊下載），第三次走快取完成時要清掉。"""
    import pipeline as P

    d, downloads, step_youtube = yt
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    _defer_first_separate(monkeypatch, P)
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)   # 下載完，分離時讓位

    def report(step, p):
        if step == "已下載完成":
            raise P.JobDeferred("paused")
    with pytest.raises(P.JobDeferred):
        run(report)   # 重跑時一開始就又讓位
    assert P.read_meta(d).get("dl_state") == "queued"
    run(lambda *a: None)
    meta = P.read_meta(d)
    assert len(downloads) == 1
    assert not meta.get("dl_state") and "排隊" not in meta["title"]


def _yield_twice_after_download(yt, monkeypatch):
    """下載完、匯入前讓位；重跑時在「已下載完成」又讓位（標回排隊下載）。歌還沒匯入。"""
    import pipeline as P

    d, _downloads, step_youtube = yt
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    _defer_first_separate(monkeypatch, P, defer=False)
    real_import, imports = P.step_import, []

    def step_import(d, report):
        imports.append(d)
        if len(imports) == 1:
            raise P.JobDeferred("paused")
        real_import(d, report)

    monkeypatch.setattr(P, "step_import", step_import)
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)

    def report(step, p):
        if step == "已下載完成":
            raise P.JobDeferred("paused")
    with pytest.raises(P.JobDeferred):
        run(report)
    return d, run


@pytest.mark.parametrize("meta_written", [True, False])
def test_youtube_cancel_right_after_cached_download_is_kept(yt, monkeypatch, meta_written):
    """Codex 審查：第三次走快取時，report 檢查過之後才按停止。停止的路由先設旗標、再寫「已取消」：
    清掉排隊下載時不能蓋掉它（不然沒匯入的歌沒有「重新下載」按鈕）。"""
    import gpu_worker as G
    import pipeline as P
    from leihu.web import system

    d, run = _yield_twice_after_download(yt, monkeypatch)
    assert P.read_meta(d).get("dl_state") == "queued" and not P.read_meta(d).get("steps", {}).get("import")
    stopped = []

    def check():
        if stopped:
            raise P.JobCancelled("stop")

    monkeypatch.setattr(G.CURRENT, "check", check, raising=False)

    def report(step, p):
        if stopped:
            raise P.JobCancelled("stop")
        if step == "已下載完成":   # 這次的檢查過了，接著按停止
            stopped.append(1)
            if meta_written:
                system._mark_dl_cancelled(SID)   # 停止的路由：旗標設好之後寫「已取消」（還沒匯入才寫）
    with pytest.raises(P.JobCancelled):
        run(report)
    # 路由已經寫了就留著「已取消」；還沒寫的話留著排隊下載，等路由寫（不能先清成空的）
    assert P.read_meta(d).get("dl_state") == ("cancelled" if meta_written else "queued")


def test_youtube_yield_between_download_and_import(yt, monkeypatch):
    """下載完、step_import 第一次回報進度就讓位（steps.import 還沒寫）：重跑時直接匯入，不再下載。"""
    import pipeline as P

    d, downloads, step_youtube = yt
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    calls = _defer_first_separate(monkeypatch, P, defer=False)
    real_import = P.step_import
    imports = []

    def step_import(d, report):
        imports.append(d)
        if len(imports) == 1:
            raise P.JobDeferred("paused")
        real_import(d, report)

    monkeypatch.setattr(P, "step_import", step_import)
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    with pytest.raises(P.JobDeferred):
        run(lambda *a: None)
    assert any(d.glob("original.*")) and not P.read_meta(d).get("steps", {}).get("import")
    run(lambda *a: None)
    assert len(downloads) == 1
    assert len(imports) == 2
    assert len(calls) == 1
    assert P.read_meta(d)["steps"]["import"] is True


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


def test_youtube_imported_without_mix_still_downloads(yt, monkeypatch):
    """steps.import 為真但 mix 不見了：照樣下載。"""
    import pipeline as P

    d, downloads, step_youtube = yt
    P.update_meta(d, steps={"import": True})
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    _defer_first_separate(monkeypatch, P, defer=False)
    P.youtube_job(SID, "https://www.youtube.com/watch?v=x")(lambda *a: None)
    assert len(downloads) == 1
    assert P.mix_path(d).exists()

@pytest.mark.parametrize("separated", [True, False])
def test_song_processed_before_its_download_turn(yt, monkeypatch, separated):
    """預先下載好的歌，還沒輪到就先按了「重新分離」：輪到時不再下載；已經分好的不重做（可能是高品質的）。"""
    import pipeline as P

    d, downloads, step_youtube = yt
    monkeypatch.setattr(P, "step_youtube", step_youtube)
    calls = _defer_first_separate(monkeypatch, P, defer=False)
    searched = []
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: searched.append(1))
    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")   # 先排進佇列
    assert P.prefetch_youtube(SID) and len(downloads) == 1
    P.process_song(SID, ["separate", "pitch"])(lambda *a: None)
    assert len(calls) == 1
    if separated:
        P.update_meta(d, steps={**P.read_meta(d)["steps"], "separate": True, "pitch": True})
    run(lambda *a: None)
    assert len(downloads) == 1
    assert len(calls) == (1 if separated else 2)
    assert searched   # 歌詞還沒有：照樣補
    assert not P.read_meta(d).get("dl_state")
