"""Pool.call 的真實路徑：卡住偵測、進度轉發、釋放／丟棄子程式、錯誤轉換、停止。
用假的連線和假的程序，不開子程式、不載 torch；POOL.call 本身不被取代。"""

from __future__ import annotations

import time

import pytest


@pytest.fixture
def G(app_module):
    import gpu_worker as G

    return G


class _Proc:
    returncode = 0

    def poll(self):
        return None   # 一直活著

    def wait(self, timeout=None):
        return 0


class _Conn:
    """script：依序回給 recv 的訊息；用完後 poll 一直回 False（子程式沒有再回應）。"""

    def __init__(self, script=()):
        self.script, self.sent = list(script), []

    def send(self, msg):
        self.sent.append(msg)

    def poll(self, t):
        if self.script:
            return True
        time.sleep(0.01)
        return False

    def recv(self):
        return self.script.pop(0)

    def close(self):
        pass


def _pool(G, monkeypatch, script):
    """真的 Pool（_release、_drop 都是真的），只有取子程式換成假的；kill 記錄下來，不碰真的行程。"""
    pool = G.Pool()
    w = G._Worker(_Proc(), _Conn(script), 4242)
    w.killed = False
    w.kill = lambda: setattr(w, "killed", True)
    pool.workers.append(w)
    monkeypatch.setattr(pool, "_acquire", lambda: w)
    monkeypatch.setattr(G.CURRENT, "check", None, raising=False)
    return pool, w


def test_stall_raises_gpu_stalled_and_drops_worker(G, monkeypatch):
    """子程式一直沒回應超過 stall 秒：丟 GpuStalled、子程式被結束並移出名單。"""
    pool, w = _pool(G, monkeypatch, [])
    monkeypatch.setattr(G, "_stall", lambda name, args: 0.05)
    with pytest.raises(G.GpuStalled, match="沒有回應"):
        pool.call("pitch", "y16")
    assert w.killed and w not in pool.workers


def test_progress_messages_reset_stall_clock(G, monkeypatch):
    """持續有進度就不算卡住：每則進度都重新計時，最後的 ok 照常回傳。"""
    pool, w = _pool(G, monkeypatch, [])
    msgs = [("p", "s", i / 10) for i in range(8)] + [("ok", "done")]

    class Slow(_Conn):
        def poll(self, t):
            time.sleep(0.02)   # 8 則共 0.16 秒，大於 stall 0.1，但每則間隔都小於它
            return bool(self.script)

    w.conn = Slow(msgs)
    monkeypatch.setattr(G, "_stall", lambda name, args: 0.1)
    assert pool.call("pitch", "y16") == "done"


def test_progress_forwarded_and_worker_released_after_ok(G, monkeypatch):
    pool, w = _pool(G, monkeypatch, [("p", "sep", 0.25), ("p", "sep", 0.5), ("ok", {"r": 1})])
    got = []
    w.busy = True
    assert pool.call("pitch", "y16", progress=lambda s, p: got.append((s, p))) == {"r": 1}
    assert got == [("sep", 0.25), ("sep", 0.5)]
    assert w.conn.sent[0][:3] == ("task", "pitch", ("y16",))
    assert not w.busy and not w.killed and w in pool.workers   # 放回池子等下次用，不結束


def test_user_error_converted_and_worker_kept(G, monkeypatch):
    import pipeline as P

    pool, w = _pool(G, monkeypatch, [("err", "UserError", "請換一首")])
    with pytest.raises(P.UserError, match="請換一首"):
        pool.call("pitch", "y16")
    assert not w.busy and not w.killed   # 子程式正常回覆錯誤：還能用


def test_other_error_becomes_remote_error(G, monkeypatch):
    pool, w = _pool(G, monkeypatch, [("err", "ValueError", "壞了")])
    with pytest.raises(G.RemoteError) as e:
        pool.call("pitch", "y16")
    assert (e.value.kind, e.value.msg) == ("ValueError", "壞了")
    assert not w.killed


def test_progress_callback_exception_drops_worker(G, monkeypatch):
    """progress 丟例外（按停止）：結束子程式，顯示卡才會馬上釋放。"""
    pool, w = _pool(G, monkeypatch, [("p", "s", 0.1), ("ok", 1)])

    def stop(step, p):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        pool.call("pitch", "y16", progress=stop)
    assert w.killed and w not in pool.workers


def test_check_cancel_drops_worker(G, monkeypatch):
    """等回應時 CURRENT.check() 丟例外（停止、暫停）：原樣丟出、子程式被結束。"""
    pool, w = _pool(G, monkeypatch, [])

    class Cancelled(Exception):
        pass

    def check():
        raise Cancelled

    monkeypatch.setattr(G.CURRENT, "check", check, raising=False)
    with pytest.raises(Cancelled):
        pool.call("pitch", "y16")
    assert w.killed and w not in pool.workers
