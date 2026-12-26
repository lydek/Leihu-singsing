"""review-refactor-dimensions.md T14：佇列的排序（Jobs.move、to_front、position、cancel_song）原本只有 CI 不跑的契約快照測到。

測試時 LIANTAI_NO_JOBS=1：新建的 Jobs 只排隊、不執行，「執行中」由 _running 直接改狀態。"""

from __future__ import annotations

import pytest


@pytest.fixture
def q(app_module):
    import pipeline as P

    return P.Jobs()


def _add(q, sid, **kw):
    return q.submit("process", sid, lambda report: None, label="all", **kw)


def _running(q, sid):
    jid = _add(q, sid)
    with q.lock:
        q.pending[:] = [(j, f) for j, f in q.pending if j != jid]
        q.state[jid]["status"] = "running"
        q.running[jid] = "gpu"
    return jid


def _order(q):
    return [q.state[j]["song"] for j, _ in q.pending if q.state[j]["status"] == "queued"]


def test_move_swaps_with_neighbour(q):
    a, b, c = (_add(q, s) for s in "abc")
    assert q.move(b, -1) and _order(q) == ["b", "a", "c"]
    assert q.move(b, +1) and _order(q) == ["a", "b", "c"]
    assert q.move(a, +5) and _order(q) == ["b", "a", "c"]   # 一次只移一格
    assert q.order() == {b: 0, a: 1, c: 2}


def test_move_stops_at_both_ends(q):
    a, _, c = (_add(q, s) for s in "abc")
    assert not q.move(a, -1) and not q.move(c, +1)
    assert _order(q) == ["a", "b", "c"]


def test_move_skips_jobs_that_are_not_queued(q):
    _, x, b = (_add(q, s) for s in "axb")
    q.update(x, status="cancelled")   # 已取消、還留在 pending 裡（_next 碰到才拿掉）
    assert q.move(b, -1)
    assert [q.state[j]["song"] for j, _ in q.pending] == ["b", "x", "a"]   # 跳過 x，和 a 交換
    assert not q.move(x, -1)   # 已取消的不能移
    run = _running(q, "r")
    assert not q.move(run, -1) and not q.move("nosuchjob", -1)   # 已經開始的、不存在的


def test_to_front(q):
    a, b, c = (_add(q, s) for s in "abc")
    assert q.to_front(c) and _order(q) == ["c", "a", "b"]
    assert q.state[c].get("priority") is True and not q.state[a].get("priority")
    q.update(b, status="cancelled")
    run = _running(q, "r")
    assert not q.to_front(b) and not q.to_front(run) and not q.to_front("nosuchjob")
    assert [q.state[j]["song"] for j, _ in q.pending] == ["c", "a", "b"]


def test_position_counts_queued_ahead_and_running(q):
    a, b, c = (_add(q, s) for s in "abc")
    assert [q.position(j) for j in (a, b, c)] == [0, 1, 2]
    _running(q, "r1")
    _running(q, "r2")
    q.update(b, status="cancelled")
    assert q.position(a) == 2 and q.position(c) == 3   # 前面已取消的不算；執行中的都算
    assert q.position(b) == 0 and q.position("nosuchjob") == 0   # 不在排隊


def test_cancel_song_cancels_queued_only_and_returns_callbacks(q):
    called = []
    run = _running(q, "s")
    a = _add(q, "s", on_cancel=lambda: called.append("a"))
    other = _add(q, "t", on_cancel=lambda: called.append("other"))
    b = _add(q, "s")
    with q.lock:
        callbacks = q.cancel_song("s")
    assert called == []   # 呼叫端放開鎖之後才呼叫收尾
    for cb in callbacks:
        cb()
    assert called == ["a"]
    assert q.state[a]["status"] == q.state[b]["status"] == "cancelled"
    assert q.state[run]["status"] == "running" and q.state[other]["status"] == "queued"   # 執行中的、別首不動
    assert [j for j, _ in q.pending] == [other] and q.order() == {other: 0}
    assert q.cancel(other) and called == ["a", "other"]   # 別首的收尾還留著


def test_active_lists_running_first_then_queue_order(q):
    d = _running(q, "d")
    q.update(d, status="done")   # 剛做完的還會列出來
    a, _, c = (_add(q, s) for s in "abc")
    _running(q, "r")
    q.to_front(c)
    q.cancel(a)   # 已取消、還留在 pending（_next 碰到才拿掉）
    act = q.active()
    assert [j["song"] for j in act] == ["r", "d", "c", "b"]
    assert [j["order"] for j in act] == [None, None, 0, 1]   # 畫面上的「#1」「#2」


# ---------------------------------------------------------------- 路由


@pytest.fixture
def queued(app_module, monkeypatch):
    from leihu.web import common

    for jq in (common.jobs, common.vjobs):
        for name, empty in (("state", {}), ("pending", []), ("running", {})):
            monkeypatch.setattr(jq, name, empty)
    return common.jobs, [_add(common.jobs, s) for s in "abc"]


def test_move_and_top_routes(app_module, queued):
    jobs, (a, b, c) = queued
    client = app_module.app.test_client()
    assert client.post(f"/api/jobs/{b}/move", json={"delta": -1}).status_code == 200
    assert _order(jobs) == ["b", "a", "c"]
    assert client.post(f"/api/jobs/{b}/move", json={"delta": 1}).status_code == 200   # 前端「往後移」送 +1
    assert _order(jobs) == ["a", "b", "c"]
    assert client.post(f"/api/jobs/{b}/move", json={"delta": -1}).status_code == 200
    r = client.post(f"/api/jobs/{b}/move", json={"delta": -1})
    assert r.status_code == 400 and "無法移動" in r.get_json()["error"]
    assert client.post(f"/api/jobs/{c}/top").status_code == 200 and _order(jobs) == ["c", "b", "a"]
    run = _running(jobs, "r")
    r = client.post(f"/api/jobs/{run}/top")
    assert r.status_code == 400 and "無法移動" in r.get_json()["error"]
    assert client.get(f"/api/jobs/{a}").get_json()["ahead"] == 3   # 前面 c、b，加上執行中的 r


def test_job_route_reads_variant_queue(app_module, queued):
    from leihu.web import common

    _, v = (_add(common.vjobs, s) for s in "xy")   # 換 KEY／速度的工作排在 vjobs：前端等待時輪詢這個路由
    client = app_module.app.test_client()
    assert client.get(f"/api/jobs/{v}").get_json()["ahead"] == 1
    assert client.get("/api/jobs/nosuchjob").status_code == 404
