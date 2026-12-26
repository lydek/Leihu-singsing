"""2.4.2.1 程式碼審查的回歸測試：歌曲庫在沒接上的外接硬碟、歌詞辨識退回 CPU、換顯示卡、AMD 沒有 nvidia-smi、
yt-dlp 路徑裡的 %、分類名稱截斷、快捷鍵重複、請求格式錯誤回 400、搬移中不更新、刪除舊位置。"""

from __future__ import annotations

import pytest


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def P(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(P, "_SONG_CACHE", {})
    return P


def test_hotkey_duplicate_compares_parsed_keys(P, client):
    import hotkeys as HK

    a, b = HK.ACTION_IDS[:2]
    r = client.post("/api/hotkeys", json={"combos": {a: "Ctrl+Alt+X", b: "Alt+Ctrl+X"}})
    assert r.status_code == 400 and "設定給了兩個功能" in r.get_json()["error"]
    assert not P.CONFIG_PATH.exists()   # 沒有存進設定


def test_key_speed_overflow_is_400(app_module):
    import pipeline as P
    from leihu.web.common import _key_speed

    with (app_module.app.test_request_context(method="POST", data='{"key": 1e999}', content_type="application/json"),
          pytest.raises(P.UserError)):
        _key_speed()


# ---------------------------------------------------------------- Codex 審查（第 1 輪）


@pytest.fixture
def song(P, monkeypatch, tmp_path):
    import json

    lib = tmp_path / "lib"
    d = lib / "rv2421song"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", "steps": {}, "lyrics_source": "whisper"}), "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    return d


@pytest.mark.parametrize("url, body", [
    ("/api/youtube/batch", {"items": [1]}),
    ("/api/setlist/remove", {"idx": 5}),
    ("/api/furigana", {"lines": 5}),
])
def test_more_field_types_are_400(P, client, song, url, body):
    assert client.post(url, json=body).status_code == 400


@pytest.mark.parametrize("combo, ok", [
    ("Ctrl+A", True), ("F13", True), ("A", False), ("Ctrl+Ctrl+A", False),
    ("Hyper+A", False), ("", False), (None, False), (" Ctrl + F5 ", True),
])
def test_hotkeys_parse(combo, ok):
    import hotkeys as HK

    assert (HK.parse(combo) is not None) is ok


def test_set_config_unchanged_value_always_accepted(P, client):
    P.save_config(dict(P.load_config(), karaoke_model="old-model.onnx"))   # 舊版留下、現在不在清單裡的值
    assert client.post("/api/config", json={"karaoke_model": "old-model.onnx"}).status_code == 200


@pytest.mark.parametrize("url, body", [
    ("/api/open-overlay", {"query": 5}),
    ("/api/remote/open", {"id": ["x"]}),
    ("/api/remote/open", {"id": "rv2421song", "key": 1e999}),   # JSON 讀成 inf：int() 丟 OverflowError
    ("/api/reveal", {"path": 5}),
    ("/api/songs/rv2421song/takes/delete", {"ids": 5}),
    ("/api/songs/rv2421song/lyrics/use", {"which": ["auto"]}),
    ("/api/songs/rv2421song/lyrics/export", {"fmt": 5}),
])
def test_review2_field_types_are_400(P, client, song, url, body):
    r = client.post(url, json=body)
    assert r.status_code == 400, r.get_data(as_text=True)


def test_apply_sheet_ignores_non_text_category(P, song):
    from leihu.web.common import apply_sheet

    apply_sheet(song.name, {"category": ["JP"]})
    assert ["JP"] not in P.load_categories() and P.read_meta(song).get("category") is None
    apply_sheet(song.name, {"category": "  日文  "})
    assert "日文" in P.load_categories() and P.read_meta(song)["category"] == "日文"


def test_share_opts_types_and_duplicates(P, app_module):
    from leihu.web import takes

    with app_module.app.test_request_context(method="POST", json={"reverb": [], "formats": ["png", "png"]}):
        o = takes._share_opts()
    assert o["reverb"] == "light" and o["formats"] == ["png"]
    with app_module.app.test_request_context(method="POST", json={"vocal_db": "nan", "back_db": 10**400}):
        o = takes._share_opts()
    assert o["vocal_db"] == 0.0 and o["back_db"] == 0.0   # nan 夾起來會變成上限 +12 dB；超大整數 OverflowError
    with (app_module.app.test_request_context(method="POST", json={"formats": 123}),
          pytest.raises(P.UserError)):
        takes._share_opts()


# ---------------------------------------------------------------- 全專案 Codex 審查


def test_timing_alive_only_counts_the_timing_window(P, client, monkeypatch):
    """練唱畫面自己送狀態不算調整視窗還開著：不然關掉調整視窗後，同步和長輪詢永遠停不下來。"""
    from leihu.web import live

    monkeypatch.setattr(live, "TIMING", {"state": {}, "sseq": 0, "cmds": [], "cseq": 0, "seen": {}, "pub": {}})
    client.post("/api/timing/state", json={"owner": "w1", "k": 1})
    live.TIMING["cmds"].append({"seq": 1, "owner": "w1", "cmd": {}})
    assert client.get("/api/timing/cmds?owner=w1&after=0").get_json()["alive"] is False
    client.get("/api/timing/state?owner=w1&after=0")   # 調整視窗來讀
    live.TIMING["cmds"].append({"seq": 2, "owner": "w1", "cmd": {}})
    assert client.get("/api/timing/cmds?owner=w1&after=1").get_json()["alive"] is True
