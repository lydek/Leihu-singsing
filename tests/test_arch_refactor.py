"""review-refactor-dimensions.md A1、A3、A4：同一件事只留一個入口，之後改的時候不會漏一處。

A3：搬移、接用歌曲庫後要重開所有處理程式池；原本三個池在兩處各寫一次，外加 except Exception: pass。"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------- A3


def test_shutdown_all_closes_every_pool_even_if_one_fails(app_module, monkeypatch, capsys):
    import gpu_worker as G

    names = [n for n, p in vars(G).items() if isinstance(p, G.Pool)]
    assert {"POOL", "CPU_POOL", "WHISPER_CPU_POOL"} <= set(names)
    monkeypatch.setattr(G, "LATER_POOL", G.Pool(cpu=True), raising=False)   # 之後新增的池：放在模組層級就會一起關
    closed = []

    def fake(name):
        def shutdown():
            closed.append(name)
            if name == "POOL":
                raise RuntimeError("關不掉")
        return shutdown

    for n in [*names, "LATER_POOL"]:
        monkeypatch.setattr(getattr(G, n), "shutdown", fake(n))
    G.shutdown_all()
    assert sorted(closed) == sorted([*names, "LATER_POOL"])   # 第一個池失敗，後面的照樣關
    assert "關閉 POOL 失敗" in capsys.readouterr().out


@pytest.fixture
def queues(app_module, monkeypatch):
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        for name, empty in (("state", {}), ("pending", []), ("running", {})):
            monkeypatch.setattr(q, name, empty)
    return common.jobs


def test_move_and_adopt_restart_all_workers(queues, app_module, monkeypatch, tmp_path):
    import gpu_worker as G
    import pipeline as P

    calls = []
    monkeypatch.setattr(G, "shutdown_all", lambda: calls.append("shutdown"))
    monkeypatch.setattr(P, "move_storage", lambda target, what, report: {})
    monkeypatch.setattr(P, "adopt_storage", lambda path: {})
    before = P.load_config()
    client = app_module.app.test_client()
    try:
        assert client.post("/api/storage/move", json={"target": str(tmp_path / "new"), "library": True}).status_code == 200
        (jid, fn), = queues.pending
        fn(lambda *a: None)
        queues.update(jid, status="done")   # 直接執行了搬移：佇列裡標成做完，接用才不會被「排隊中的搬移」擋下
        assert calls == ["shutdown"]   # 搬完才重開
        assert client.post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
        assert calls == ["shutdown"] * 2
    finally:
        queues.paused = False
        P.save_config(before)


def test_restart_failure_is_logged_not_swallowed(app_module, monkeypatch):
    import gpu_worker as G
    import pipeline as P
    from leihu.web import storage

    logged = []
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append((where, str(e))))
    monkeypatch.setattr(G, "shutdown_all", lambda: (_ for _ in ()).throw(RuntimeError("關不掉")))
    storage._restart_workers()   # 不丟出去：搬移本身已經成功
    assert logged == [("搬移後重開處理程式", "關不掉")]
