"""上游 2.4.1、2.4.2 同步時 fork 的調整（docs/next-version-plan.md「上游 2.4.2 同步」）。"""

from __future__ import annotations

import json
import shutil

import pytest

SID = "upstr24201"
INFO = "已自動套用線上歌詞（歌／歌手，相似度 90%）。"
WARN = "主唱和合音可能沒分好"


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True},
                                             "last_opened": 9e12, "notes": [INFO, WARN]}, ensure_ascii=False), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 2.4.1：歌曲說明可以收掉


def test_is_info_note():
    import pipeline as P

    assert P.is_info_note(INFO) and P.is_info_note("已用標準模型分離")
    assert P.is_info_note("（分離）已自動改用合唱模式（旋律用主唱＋合音一起分析）。")
    assert not P.is_info_note(WARN) and not P.is_info_note("（顯示卡記憶體不到 6 GB，用標準模型）")


def test_dismiss_notes_modes(song):
    import pipeline as P

    assert P.dismiss_notes(song, texts=["沒有這則"]) == 0
    assert P.dismiss_notes(song, info_only=True) == 1 and P.read_meta(song)["notes"] == [WARN]
    assert P.dismiss_notes(song) == 1 and P.read_meta(song)["notes"] == []


def test_dismiss_notes_does_not_recreate_deleted_meta(tmp_path):
    """歌被刪掉（meta.json 不在）時不寫出只有 notes 的殘檔。"""
    import pipeline as P

    d = tmp_path / "gone"
    d.mkdir()
    assert P.dismiss_notes(d) == 0
    assert not (d / "meta.json").exists()


def test_open_song_dismisses_info_notes(app_module, song):
    r = app_module.app.test_client().get(f"/api/songs/{SID}")
    assert r.status_code == 200 and r.get_json()["notes"] == [WARN]


def test_open_song_while_moving_keeps_notes(app_module, song, monkeypatch):
    """fork（70）：搬移中開歌只讀，收說明寫到舊位置搬完就不見；留到下次開啟再收。"""
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "moving", True)
    before = (song / "meta.json").read_bytes()
    r = app_module.app.test_client().get(f"/api/songs/{SID}")
    assert r.status_code == 200 and r.get_json()["notes"] == [INFO, WARN]
    assert (song / "meta.json").read_bytes() == before


def test_dismiss_routes(app_module, song):
    client = app_module.app.test_client()
    r = client.post(f"/api/songs/{SID}/notes/dismiss", json={"texts": [WARN]})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "removed": 1}
    r = client.post("/api/notes/dismiss-all", json={})
    assert r.status_code == 200 and r.get_json()["removed"] >= 1
    assert app_module.app.test_client().get(f"/api/songs/{SID}").get_json()["notes"] == []


@pytest.mark.parametrize("url", ["/api/notes/dismiss-all", f"/api/songs/{SID}/notes/dismiss"])
def test_dismiss_blocked_while_moving(app_module, song, monkeypatch, url):
    """fork（69）：搬移中改 meta 的請求要擋（MOVE_BLOCK），不然寫到舊位置、搬完就不見。"""
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = app_module.app.test_client().post(url, json={})
    assert r.status_code == 400 and "搬移" in r.get_json()["error"]
    assert P.read_meta(song)["notes"] == [INFO, WARN]
