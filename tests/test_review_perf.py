"""review-perf-b3999f7（origin/refactor @ b3999f7 效能與問題審查）的回歸測試。每段標題是報告裡的編號。"""

from __future__ import annotations

import json
import shutil

import pytest
from test_upstream_242 import heard

SID = "perfrev01"

# ---------------------------------------------------------------- #3：顯示卡探測丟例外不寫快取


@pytest.fixture
def probe_env(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "_GPU_INFO", None)
    monkeypatch.setattr(P, "CUDA_NOTE", P.CUDA_NOTE)
    monkeypatch.setattr(P, "_torch_version", lambda: "2.0-test")
    return tmp_path


def test_probe_exception_is_not_cached(probe_env, monkeypatch):
    """逾時、子程式掛掉：這次執行當成沒有顯示卡，但不寫 gpu_probe.json，下次開程式重新探測。"""
    import gpu_worker as G
    import pipeline as P

    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise TimeoutError("probe timed out")

    monkeypatch.setattr(G.POOL, "call", boom)
    info = P.gpu_info()
    assert info["ok"] is False
    assert not (probe_env / "gpu_probe.json").exists()
    assert P.gpu_info() is info and len(calls) == 1   # 這次執行不再探測


def test_probe_result_without_gpu_is_cached(probe_env, monkeypatch):
    """探測正常跑完、確定沒有顯示卡：照舊寫進快取。"""
    import gpu_worker as G
    import pipeline as P

    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: {"ok": False, "note": "沒有 CUDA", "cc": None})
    P.gpu_info()
    cached = json.loads((probe_env / "gpu_probe.json").read_text("utf-8"))
    assert cached["ok"] is False and cached["torch"] == "2.0-test"
    monkeypatch.setattr(P, "_GPU_INFO", None)   # 下次開程式：沿用，不再探測
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: pytest.fail("探測正常跑完的結果要沿用"))
    assert P.gpu_info()["ok"] is False

# ---------------------------------------------------------------- #2：只連網、最後才寫的長請求不佔整段寫入者


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "duration": 30.0, "steps": {"import": True}}),
                                 "utf-8")
    heard(d)   # 2.4.2：Claude 對齊要有辨識結果和逐字時間
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def take(song):
    td = song / "takes"
    td.mkdir()
    t = {"id": "t1", "status": "done", "acc": 0.5, "mean": 0.0, "spread": 0.0, "key": 0, "speed": 1.0, "lines": []}
    (td / "t1.json").write_text(json.dumps(t), "utf-8")
    (td / "t1.wav").write_bytes(b"x")
    return td


def _writers():
    import pipeline as P

    return P._LIB_WRITERS[0]


def _spy_writers(monkeypatch, name):
    """包住 P.<name>：記下每次寫檔時的寫入者數。"""
    import pipeline as P

    real, seen = getattr(P, name), []
    monkeypatch.setattr(P, name, lambda *a, **k: (seen.append(_writers()), real(*a, **k))[1])
    return seen


def test_claude_coach_does_not_hold_library_writer(take, monkeypatch, app_module):
    import claude_api as C

    base, seen = _writers(), []
    wrote = _spy_writers(monkeypatch, "write_take_info")
    monkeypatch.setattr(C, "ask_text", lambda *a, **k: (seen.append(_writers()), ("建議", {}))[1])
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [base]
    assert wrote == [base + 1]
    assert json.loads((take / "t1.json").read_text("utf-8"))["coach"] == "建議"


def test_youtube_resolve_does_not_hold_library_writer(app_module, monkeypatch):
    import pipeline as P

    real = P.load_config
    monkeypatch.setattr(P, "load_config", lambda: {**real(), "yt_enabled": True})
    base, seen = _writers(), []
    monkeypatch.setattr(P, "resolve_lines", lambda lines, rows=None: seen.append(_writers()) or [])
    r = app_module.app.test_client().post("/api/youtube/resolve", json={"lines": ["歌手 歌名"]})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [base]


def test_long_request_is_still_blocked_while_moving(song, monkeypatch, app_module):
    """搬移中進來的照舊直接擋掉。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: pytest.fail("搬移中不該送出 Claude 請求"))
    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句"})
    assert r.status_code == 400
    assert "搬移" in r.get_json()["error"]


def test_claude_coach_reply_survives_song_deleted_meanwhile(take, monkeypatch, app_module):
    """M7：等回覆期間整首歌被刪掉，建議照樣回傳（已經付費）。"""
    import claude_api as C

    def ask_text(*a, **k):
        shutil.rmtree(take.parent)
        return "建議", {}

    monkeypatch.setattr(C, "ask_text", ask_text)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["text"] == "建議"
