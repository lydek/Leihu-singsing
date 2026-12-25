"""2.4.2.1 桌機實測（AMD 加速版）的回歸測試：最高品質重新分離要等兩個高品質模型、開程式就在背景下載高品質模型。"""

from __future__ import annotations

import pytest


@pytest.fixture
def hq(app_module, monkeypatch):
    """高品質模型的狀態和下載都換成假的：ready 記哪個模型已經下載好，started 記開始下載了哪些。"""
    import pipeline as P

    state = {"ready": set(), "started": [], "gpu": True}
    monkeypatch.setattr(P, "hq_ready", lambda: "kara" in state["ready"])
    monkeypatch.setattr(P, "hqv_ready", lambda: "vocal" in state["ready"])
    monkeypatch.setattr(P, "start_hq_download", lambda: state["started"].append("kara"))
    monkeypatch.setattr(P, "start_hqv_download", lambda: state["started"].append("vocal"))
    monkeypatch.setattr(P, "cuda_ok", lambda: state["gpu"])
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    monkeypatch.setattr(P, "load_config", lambda: {"vocal_quality": "auto", "karaoke_quality": "auto"})
    return state


# ---------------------------------------------------------------- 最高品質重新分離（queue_max）


def test_max_waits_for_vocal_model_too(hq):
    """有顯示卡：主唱／合音模型好了、人聲模型還沒有，不能開始（原本會開始，這首的人聲用了標準模型）。"""
    import pipeline as P
    from leihu.web import common as C

    hq["ready"] = {"kara"}
    with pytest.raises(P.UserError, match="約 640 MB"):
        C.queue_max("anysong")
    assert "vocal" in hq["started"]


def test_max_starts_both_downloads_at_once(hq):
    """兩個都還沒下載：第一次按就兩個一起開始下載，不是等第二次按才下載人聲模型。"""
    import pipeline as P
    from leihu.web import common as C

    with pytest.raises(P.UserError, match=r"約 1\.5 GB"):
        C.queue_max("anysong")
    assert sorted(hq["started"]) == ["kara", "vocal"]


def test_max_without_gpu_only_needs_karaoke_model(hq, monkeypatch):
    """沒有顯示卡：人聲照舊用標準模型，只要主唱／合音模型；不下載用不到的人聲模型。"""
    import pipeline as P
    from leihu.web import common as C

    hq["gpu"] = False
    with pytest.raises(P.UserError, match="約 900 MB"):
        C.queue_max("anysong")
    assert hq["started"] == ["kara"]
    hq["ready"], hq["started"] = {"kara"}, []
    monkeypatch.setattr(C.jobs, "find", lambda *a: "jid-existing")   # 模型都在：往下排工作（這裡直接回傳已經在排的）
    assert C.queue_max("anysong") == "jid-existing"
    assert hq["started"] == []


# ---------------------------------------------------------------- 開程式就在背景下載（hq_prefetch）


@pytest.fixture
def prefetch(hq, monkeypatch):
    import pipeline as P
    from leihu.web import background as B

    sleeps = []
    live = {"hold": False}
    # 每輪之間的等待（120 秒）當成直播結束；開程式後的第一次等待（30 秒）不動
    monkeypatch.setattr(B.time, "sleep", lambda s: (sleeps.append(s), s == 120 and live.update(hold=False)))
    monkeypatch.setattr(P, "live_status", lambda cfg: dict(live))
    monkeypatch.setattr(P, "gpu_info", lambda block=True: {"ok": hq["gpu"]})
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))
    return B, live, sleeps


def test_prefetch_downloads_both_with_gpu(prefetch, hq):
    B, _, _ = prefetch
    B.hq_prefetch()
    assert sorted(hq["started"]) == ["kara", "vocal"]


def test_prefetch_skips_without_gpu(prefetch, hq):
    B, _, _ = prefetch
    hq["gpu"] = False
    B.hq_prefetch()
    assert hq["started"] == []


def test_prefetch_waits_until_live_ends(prefetch, hq):
    """直播中不下載（不和直播搶網路）；下播後（下一輪）才開始。"""
    B, live, sleeps = prefetch
    live["hold"] = True
    B.hq_prefetch()
    assert len(sleeps) == 2 and sorted(hq["started"]) == ["kara", "vocal"]


# ---------------------------------------------------------------- 逐句調整視窗開在主視窗旁邊（desktop.py）


def test_timing_window_opens_beside_main_window(monkeypatch):
    """2.4.2.1 實測：逐句調整視窗原本開在系統預設的位置，常常離練唱台很遠；改成開在主視窗右側裡面。"""
    import sys
    import types

    import desktop

    made = []
    win = types.SimpleNamespace(events=types.SimpleNamespace(closed=_Hook()))   # w.events.closed += closed
    fake = types.SimpleNamespace(create_window=lambda *a, **k: (made.append(k), win)[1])
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(desktop, "set_window_icon", lambda title: None)
    api = desktop.Api("http://127.0.0.1:1")
    api._main = types.SimpleNamespace(x=100, y=50, width=1380, height=920)
    assert api.open_timing("abcd1234")
    assert (made[0]["x"], made[0]["y"]) == (100 + 1380 - 560 - 24, 130)
    api._timing, api._main = None, None   # 拿不到主視窗：交給系統決定，照樣開得起來
    assert api.open_timing("abcd1234") and "x" not in made[1]


class _Hook:
    def __iadd__(self, f):
        return self
