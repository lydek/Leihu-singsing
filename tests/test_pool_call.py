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


def _workers(G, monkeypatch, *scripts):
    """依序給出的子程式：每個有自己的回應。"""
    pool, first = _pool(G, monkeypatch, scripts[0])
    ws = [first]
    for s in scripts[1:]:
        w = G._Worker(_Proc(), _Conn(s), 4242 + len(ws))
        w.killed = False
        w.kill = lambda w=w: setattr(w, "killed", True)
        ws.append(w)
    left = iter(ws)

    def acquire():
        idle = [w for w in pool.workers if not w.busy]
        w = idle[0] if idle else next(left)
        w.busy = True
        if w not in pool.workers:
            pool.workers.append(w)
        return w

    first.busy = True
    pool.workers.clear()
    monkeypatch.setattr(pool, "_acquire", acquire)
    return pool, ws


LOST = ("err", "AcceleratorError", "CUDA error: device lost")


def test_gpu_error_moves_to_a_new_worker(G, monkeypatch):
    """顯示卡驅動重設後，舊的子程式每件工作都會失敗：結束它、換新的再做一次，後面的歌才不會全部變成聲像分離。"""
    pool, (a, b) = _workers(G, monkeypatch, [LOST], [("ok", 1), ("ok", 2)])
    assert pool.call("separate", "x") == 1
    assert a.killed and not b.killed
    assert pool.call("separate", "y") == 2 and pool.workers == [b]


def test_gpu_retry_does_not_reuse_a_worker_that_was_busy_during_the_error(G, monkeypatch):
    """出錯時另一個子程式還在忙，重試前剛好做完：它也是出錯之前開的，做完就結束，不能拿來重試。"""
    pool, (a, b, new) = _workers(G, monkeypatch, [LOST], [("ok", "b")], [("ok", 1)])
    pool.workers.append(b)
    real, turn = pool._acquire, []

    def acquire():
        if not turn:
            turn.append(1)
            a.busy = True
            pool.workers.append(a)
            return a
        if len(turn) == 1:   # 重試要拿子程式之前，b 手上的工作做完了
            turn.append(2)
            pool._acquire = lambda: b
            assert pool._call("pitch") == "b"
            pool._acquire = acquire
            assert b.killed and b not in pool.workers
        return new if new not in pool.workers and not pool.workers.append(new) else real()

    monkeypatch.setattr(pool, "_acquire", acquire)
    assert pool.call("separate", "x") == 1 and (a.killed, new.killed) == (True, False)


@pytest.mark.parametrize(("msg", "gpu"), [("HIP error: invalid device ordinal", True), ("CUDA error: device lost", True),
                                          ("Could not locate nvcuda.dll", True),
                                          ("[Errno 13] Permission denied: 'D:\\\\Barracuda\\\\a\\\\lead.flac'", False),
                                          ("[Errno 13] Permission denied: 'D:\\\\Hip Hop\\\\a\\\\lead.flac'", False)])
def test_gpu_error_is_not_a_folder_name(G, msg, gpu):
    """歌曲庫的資料夾叫 Hip Hop：檔案打不開不是顯示卡的錯，不能把處理程式都結束掉。"""
    assert G._gpu_error(G.RemoteError("RuntimeError", msg)) == gpu


def test_gpu_retry_does_not_use_an_idle_worker_from_before_the_error(G, monkeypatch):
    """兩首同時處理時有兩個子程式：驅動重設後閒著的那個也壞了，重試要用新開的。"""
    pool, (a, old, new) = _workers(G, monkeypatch, [LOST], [LOST], [("ok", 1)])
    a.busy = old.busy = False
    pool.workers[:] = [a, old]
    left = iter([new])

    def acquire():
        w = next((w for w in pool.workers if not w.busy), None) or next(left)
        w.busy = True
        return w

    monkeypatch.setattr(pool, "_acquire", acquire)
    assert pool.call("separate", "x") == 1
    assert (a.killed, old.killed, new.killed, pool.no_retry) == (True, True, False, set())


def test_worker_marked_stale_while_being_returned_is_dropped(G, monkeypatch):
    """剛做完、正要放回去的那一刻，別的工作顯示卡出錯把它標成不能用：不能放回去給重試的拿。"""
    pool, w = _pool(G, monkeypatch, [("ok", 1)])
    real = pool._release

    def release(w):
        w.stale = True
        real(w)

    monkeypatch.setattr(pool, "_release", release)
    assert pool.call("separate", "x") == 1
    assert w.killed and w not in pool.workers


def test_gpu_error_that_does_not_go_away_is_retried_once(G, monkeypatch):
    """換了還是一樣：照原本的方式退回；同一種工作之後不再多試，但壞的子程式照樣換掉。"""
    pool, ws = _workers(G, monkeypatch, [LOST], [LOST], [LOST])
    for used in (2, 3):
        with pytest.raises(G.RemoteError, match="device lost"):
            pool.call("separate", "x")
        assert [w.killed for w in ws] == [i < used for i in range(3)]


@pytest.mark.parametrize("err", [("err", "OutOfMemoryError", "CUDA out of memory"), ("err", "ValueError", "壞了"),
                                 ("err", "CpuWhisperNeeded", "CUDA 不能用")])
def test_other_errors_keep_the_worker(G, monkeypatch, err):
    """記憶體不足、程式的錯、改派 CPU 的訊號：子程式沒壞，不重做。"""
    pool, w = _pool(G, monkeypatch, [err])
    with pytest.raises(G.RemoteError):
        pool.call("separate", "x")
    assert not w.killed and len(w.conn.sent) == 1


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


def test_idle_workers_leave_the_pool_before_any_is_ended(G, monkeypatch):
    """結束一個要好幾秒：這時別的工作來拿，不能拿到還沒輪到、一樣壞掉的那個。"""
    pool, (a, b, c, new) = _workers(G, monkeypatch, [LOST], [LOST], [LOST], [("ok", 1)])
    pool.workers[:] = [a, b, c]
    order, seen = iter([a, new]), []
    monkeypatch.setattr(pool, "_acquire", lambda: next(order))
    b.busy = c.busy = False
    for w in (b, c):
        monkeypatch.setattr(w, "kill", lambda w=w: (seen.append([x for x in pool.workers if x in (b, c)]), setattr(w, "killed", True)))
    assert pool.call("separate", "x") == 1
    assert seen == [[], []] and b.killed and c.killed
