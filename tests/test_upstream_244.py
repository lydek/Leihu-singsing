"""上游 2.4.4 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.4 同步」）。"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time

import pytest

SID = "upstr24401"
OLD = 999_999   # 秒：比所有閒置門檻都久


@pytest.fixture
def P(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "_SONG_CACHE", {})
    monkeypatch.setattr(P, "_SONG_CACHE_NEW", 0)
    monkeypatch.setattr(P, "SONG_CACHE_FILE", tmp_path / "cache.json")
    return P


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True, "separate": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def bg(app_module, monkeypatch):
    from leihu.web import background

    monkeypatch.setattr(background, "_LEAD_TRIED", set())
    monkeypatch.setattr(background, "_VARIANT_USED", {})
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    # 不看這台電腦有沒有開直播程式：hold 時掃描會一直等，上面的 sleep 又不等，會空轉停不下來
    monkeypatch.setattr(background.P, "live_status", lambda *a: {"hold": False})
    return background


def _file(p, age=OLD):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * 10)
    t = time.time() - age
    os.utime(p, (t, t))
    os.utime(p.parent, (t, t))
    return p


def test_variant_reported_ready_is_not_cleaned(song, client, bg, monkeypatch, P):
    from leihu.web import common

    monkeypatch.setattr(common, "_VARIANT_USED", bg._VARIANT_USED)
    for s in P.STEMS:
        _file(song / f"v2_k+1_s100/{s}{P.STEM_EXT}")
    assert client.post(f"/api/songs/{SID}/variant", json={"key": 1, "speed": 1}).get_json() == {"ready": True}
    bg._clean_library()
    assert P.variant_ready(song, 1, 1.0)


def test_restore_skips_songs_already_queued(app_module, monkeypatch, P):
    from leihu.web import background

    sent = []
    monkeypatch.setattr(P, "pending_downloads", lambda: [{"id": i, "dl_state": "queued", "source_url": "u"} for i in ("aaaaaa", "bbbbbb")])
    monkeypatch.setattr(background, "yt_submit", lambda sid, url: sent.append(sid))
    monkeypatch.setattr(background.jobs, "song_queued_or_running", lambda sid, **k: sid == "aaaaaa")
    background.resume_downloads()
    assert sent == ["bbbbbb"]


def test_same_download_requested_twice_at_once_is_queued_once(app_module, monkeypatch):
    from leihu.web import common

    queued = []

    def find(kind, sid, label=""):
        hit = queued[0] if queued else None
        time.sleep(0.05)   # 沒有鎖的話，兩邊都會在對方排進去之前查完
        return hit

    monkeypatch.setattr(common.jobs, "find", find)
    monkeypatch.setattr(common.jobs, "submit", lambda *a, **k: queued.append(f"j{len(queued)}") or queued[-1])
    ts = [threading.Thread(target=common.yt_submit, args=(SID, "u")) for _ in range(2)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert queued == ["j0"]


@pytest.fixture
def queue(bg, monkeypatch, tmp_path):
    """真的佇列（只排隊不執行）和空的 queue.json；回傳（佇列, 存檔）。"""
    q = bg.jobs
    monkeypatch.setattr(q, "state", {})
    monkeypatch.setattr(q, "pending", [])
    monkeypatch.setattr(q, "running", {})
    monkeypatch.setattr(bg, "QUEUE_FILE", tmp_path / "queue.json")
    monkeypatch.setattr(bg, "_QUEUE_READY", threading.Event())
    return q, lambda *items: bg.QUEUE_FILE.write_text(json.dumps([{"song": s, "label": x} for s, x in items]), "utf-8")


@pytest.mark.parametrize(("mine", "saved", "again"), [
    ("separate,pitch", "resume", False),
    ("separate,pitch,lyrics", "upgrade", False),
    ("max", "upgrade", False),              # 再用一般設定分離一次會蓋掉高品質的結果
    ("max", "separate,pitch,lyrics", False),
    ("fine", "upgrade", False),
    ("separate,pitch", "all", True),        # 少了歌詞：照排
    ("back", "separate,pitch", True),       # 使用者排的是別的事：不能漏掉上次的
    ("unfinished", "separate,pitch", True),   # 可能只補旋律
    ("separate,pitch", "fine", True),
    ("upgrade", "pitch", True),             # 高品質停用時 upgrade 不會做：不能因為它漏掉旋律
    ("separate,pitch", "separate,", False),   # 存檔裡格式不對的標籤：認得的步驟已經包含就不重做
])
def test_restore_queue_skips_work_the_user_already_queued(song, bg, queue, mine, saved, again):
    q, save = queue
    save((SID, saved))
    q.submit("process", SID, lambda r: None, label=mine)
    bg.restore_queue()
    assert list(bg._active_labels(SID).values()) == [mine] + ([saved] if again else [])
    assert bg._QUEUE_READY.is_set()


def test_restore_queue_ignores_jobs_the_user_cancelled(song, bg, queue):
    """取消了的工作還沒被移出佇列：不能當成使用者排過，不然上次的工作就永久不見了。"""
    q, save = queue
    save((SID, "upgrade"))
    assert q.cancel(q.submit("process", SID, lambda r: None, label="separate,pitch"))
    bg.restore_queue()
    assert list(bg._active_labels(SID).values()) == ["upgrade"]


def test_restore_queue_sees_jobs_queued_while_restoring(song, bg, queue, monkeypatch):
    q, save = queue
    save(("upstr24402", "upgrade"), (SID, "separate,pitch,lyrics"), (SID, "separate,pitch"), ("upstr24403", "upgrade"))
    real = bg._resubmit

    def resubmit(sid, label):
        if sid == "upstr24402":   # 排回第一首時，使用者按了最後一首
            q.submit("process", "upstr24403", lambda r: None, label="separate,pitch")
        else:
            real(sid, label)
    monkeypatch.setattr(bg, "_resubmit", resubmit)
    bg.restore_queue()
    assert list(bg._active_labels("upstr24403").values()) == ["separate,pitch"]
    assert list(bg._active_labels(SID).values()) == ["separate,pitch,lyrics", "separate,pitch"]   # 上次就有的兩種都排回


def _whole_song_block_power(P, y, sr):
    """改成分段濾波前的算法：整首一次濾波、逐取樣累加。"""
    import numpy as np
    from scipy.signal import lfilter

    x = np.atleast_2d(np.asarray(y, dtype=np.float64))
    for b, a in P._k_weight(sr):
        x = lfilter(b, a, x, axis=1)
    block, step = int(0.4 * sr), int(0.1 * sr)
    p2 = np.cumsum(np.concatenate([np.zeros((x.shape[0], 1)), x ** 2], axis=1), axis=1)
    idx = np.arange(1 + (x.shape[1] - block) // step) * step
    return ((p2[:, idx + block] - p2[:, idx]) / block).sum(axis=0)


@pytest.mark.parametrize("sr", [44100, 48000])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("seconds", [0.4, 10.0, 10.25, 23.37])   # 一段 10 秒：剛好一段、跨一段、跨兩段
def test_loudness_same_as_filtering_the_whole_song(P, sr, channels, seconds):
    import numpy as np

    n = round(sr * seconds)
    t = np.arange(n) / sr
    y = np.random.default_rng(0).standard_normal((channels, n)) * 0.02
    y += 0.2 * np.sin(2 * np.pi * 110 * t) * (1 + np.sin(2 * np.pi * 0.13 * t))   # 忽大忽小，段落交界也有聲音
    y = (y if channels == 2 else y[0]).astype(np.float32)   # 單聲道是一維
    want = _whole_song_block_power(P, y, sr)
    got = P._block_power(y, sr)
    assert got.shape == want.shape and np.allclose(got, want, rtol=1e-8, atol=0)
    assert abs(P.integrated_loudness(y, sr) - P._loudness_of(want)) < 0.01


@pytest.mark.parametrize("sr", [44100, 48000])
@pytest.mark.parametrize("shape", [(), (2,)])
def test_loudness_none_when_too_short_or_silent(P, sr, shape):
    import numpy as np

    short = int(0.4 * sr) - 1
    assert P._block_power(np.ones((*shape, short), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.ones((*shape, short), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.zeros((*shape, 0), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.zeros((*shape, sr * 12), dtype=np.float32), sr) is None
