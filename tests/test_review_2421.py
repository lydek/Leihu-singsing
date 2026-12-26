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
