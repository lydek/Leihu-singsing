"""2.3.5.1 審查問題的回歸測試。每段標題是問題編號。"""

from __future__ import annotations

import json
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


def test_n1_rerecognizing_an_untouched_manual_song_keeps_it(song, monkeypatch, app_module):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]舊的手動版本", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {}, lambda *a: None)
    # 上游 2.4.3：自己調整過的歌詞重新辨識也不覆蓋；辨識結果另存，可以切換
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]舊的手動版本"
    assert _meta(song)["lyrics_source"] == "manual"
    assert "辨識" in (song / "lyrics_auto.lrc").read_text("utf-8")


# ---------------------------------------------------------------- R1、R2、N3：顯示卡／CPU 子程序


@pytest.fixture
def G(app_module, monkeypatch):
    import gpu_worker as G

    monkeypatch.setattr(G.CURRENT, "check", None, raising=False)
    return G


# ---------------------------------------------------------------- F2、F3、R3、L4：檔案與匯入


def test_f2_corrupt_file_backups_are_ignored_by_git():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in ("config.json", "usage.json", "setlist.json"):
        r = subprocess.run(["git", "check-ignore", "-q", f"{name}.20260101-000000-abcdef.bad"], cwd=root)
        assert r.returncode == 0, name


@pytest.fixture
def setlist(app_module):
    from leihu.web import live

    old = "20200101-000000.json"
    live.SETLIST_DIR.mkdir(parents=True, exist_ok=True)
    yield live, old
    live.SETLIST_PATH.unlink(missing_ok=True)
    shutil.rmtree(live.SETLIST_DIR, ignore_errors=True)
    for p in live.SETLIST_PATH.parent.glob("setlist.json.*.bad"):
        p.unlink()


@pytest.mark.parametrize("body", ["[]", "null", '{"items": 3}'])
def test_f3_r3_setlist_files_that_are_not_setlists(setlist, app_module, body):
    live, old = setlist
    client = app_module.app.test_client()
    live.SETLIST_PATH.write_text(body, "utf-8")
    (live.SETLIST_DIR / old).write_text(body, "utf-8")
    assert client.get("/api/setlist").status_code == 200
    r = client.get("/api/setlist/history")
    assert r.status_code == 200 and r.get_json() == []
    assert client.get(f"/api/setlist?file={old}").status_code == 400
    assert client.post("/api/export/setlist", json={"file": old}).status_code == 400
    assert client.post("/api/setlist/clear").status_code == 200


# ---------------------------------------------------------------- B2：設定檔讀改寫共用一把鎖


def test_b2_every_config_rewrite_holds_the_config_lock(monkeypatch, app_module):
    import pipeline as P
    from leihu.web import common

    held = []
    monkeypatch.setattr(P, "save_config", lambda cfg: held.append(P.CONFIG_LOCK._is_owned()))
    q = P.Jobs()
    q.set_paused(True)
    app_module.app.test_client().post("/api/yt-unlock")
    assert common._SETTINGS_LOCK is P.CONFIG_LOCK
    assert held == [True, True]
