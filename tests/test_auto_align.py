"""日文強制對齊（假名、漢字讀音）與沒有時間的歌詞自動逐字對齊。"""

from __future__ import annotations

import json
import shutil

import pytest

SID = "autoalign1"


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.mark.parametrize("when", ["後來", "同時", "沒有停止"])
@pytest.mark.parametrize("why", ["paused", "oom"])
def test_stopping_an_alignment_that_went_back_to_the_queue_forgets_it(P, song, monkeypatch, why, when):
    """做到一半讓位、記憶體不夠排回佇列，之後（或同時）按停止：背景掃描不能又排一次；沒按停止的要留著記號。"""
    q = P.Jobs()
    P.update_meta(song, align_wait=1)

    def run(report):
        if when == "同時":
            q.cancel(jid)
        raise P.JobDeferred("paused") if why == "paused" else RuntimeError("CUDA out of memory")

    def forget():
        assert q.lock.acquire(timeout=1)   # 要在佇列的鎖外面呼叫：收尾會拿歌曲資料的鎖
        q.lock.release()
        P.mutate_meta(song, lambda m: m.pop("align_wait"))
    run.on_cancel = forget
    monkeypatch.setattr(q, "_overlapping", lambda jid: True)
    q.freeze(True)   # 不要真的開始做：這裡自己呼叫 _work
    jid = q.submit("process", SID, run, label="align")
    q._on_cancel.pop(jid)   # 同 _next：取出來開始做
    q.pending.clear()
    q.state[jid]["status"] = "running"
    q._work(jid, run)
    if when == "後來":
        assert q.get(jid)["status"] == "queued" and q.cancel(jid)
    assert q.get(jid)["status"] == ("queued" if when == "沒有停止" else "cancelled")
    assert ("align_wait" in P.read_meta(song)) is (when == "沒有停止")
