"""第 2 批：刪除處理中的歌（D2、D4、28 的 A2、A5）、換 KEY 等分軌（D6、68）、
step_import 補鎖。D1–D6 是當時的問題編號。

測試時 LIANTAI_NO_JOBS=1：佇列只排隊、不執行，「執行中」由 _running 直接改狀態。
"""

from __future__ import annotations

import pytest


@pytest.fixture
def queues(app_module, monkeypatch):
    """共用的 jobs、vjobs 換成空的狀態，測試之間不互相影響。"""
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    return common.jobs, common.vjobs


def _running(q, kind: str, sid: str, label: str) -> str:
    jid = q.submit(kind, sid, lambda report: None, label=label)
    with q.lock:
        q.pending[:] = [(j, f) for j, f in q.pending if j != jid]
        q.state[jid]["status"] = "running"
        q.running[jid] = "gpu"
    return jid


@pytest.mark.parametrize(("kind", "label"), [("process", "pitch"), ("process", "lyrics"), ("process", "pitch,lyrics"),
                                             ("take", "20261123-1200-abcd"), ("export", "mixdown")])
def test_variant_does_not_wait_for_jobs_that_keep_stems(queues, kind, label):
    """只重新分析旋律、歌詞，或評分、匯出，不寫分軌：移調照常開始。"""
    jobs, vjobs = queues
    _running(jobs, kind, "stemsong01", label)
    x = vjobs.submit("variant", "stemsong01", lambda report: None, label="2:1.0")
    assert vjobs._next(False, 1)[0] == x


def test_queued_stem_job_does_not_block_variant(queues):
    """還在排隊的分軌不擋移調（還沒開始寫）。"""
    jobs, vjobs = queues
    jobs.submit("process", "stemsong01", lambda report: None, label="all")
    x = vjobs.submit("variant", "stemsong01", lambda report: None, label="2:1.0")
    assert vjobs._next(False, 1)[0] == x
