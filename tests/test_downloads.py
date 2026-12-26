"""第 4 批：下載與取消。

S8（yt-dlp 的 stderr、逾時、取消時結束）、38 的 .partK、36 的分段下載 206 空資料、ensure_model_data 的鎖、
YouTube 讓位途中按停止、佇列的繼續／讓位／顯示卡記憶體不夠重試看停止、匯出影片中途停止。
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

import pytest

# ---------------------------------------------------------------- S8：yt-dlp

FAKE_YTDLP = r'''
import os, sys, time
out = sys.argv[sys.argv.index("-o") + 1].replace("%(ext)s", "opus")
mode = os.environ["FAKE_YTDLP_MODE"]
if mode == "flood":   # 錯誤訊息寫滿 stderr 的管線緩衝區，之後才在 stdout 印東西
    sys.stderr.write("x" * 300_000 + "\n"); sys.stderr.flush()
    print("TITLE 測試歌曲", flush=True)
    open(out, "wb").write(b"RIFF")
else:                 # 一直下載不完；每 0.1 秒寫一次心跳，停了就代表行程結束了
    beat = os.environ["FAKE_YTDLP_BEAT"]
    open(beat, "w").write(str(time.time()))
    if mode == "hang-prog":
        print("PROG  10.0%", flush=True)
    for _ in range(600):
        open(beat, "w").write(str(time.time()))
        time.sleep(0.1)
'''


@pytest.fixture
def fake_ytdlp(tmp_path, monkeypatch, app_module):
    import pipeline as P

    pkg = tmp_path / "fake" / "yt_dlp"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", "utf-8")
    (pkg / "__main__.py").write_text(FAKE_YTDLP, "utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "fake"))
    monkeypatch.setenv("FAKE_YTDLP_BEAT", str(tmp_path / "beat"))
    monkeypatch.setattr(P, "ffmpeg_path", lambda: sys.executable)
    monkeypatch.setattr(P, "_upgrade_ytdlp", lambda: None)
    d = tmp_path / "song"
    d.mkdir()
    (d / "meta.json").write_text(json.dumps({"id": "ytsong0001"}), "utf-8")
    return d


def _beating(path, wait=1.0) -> bool:
    before = path.read_text()
    time.sleep(wait)
    return path.read_text() != before


def test_s8_cancel_kills_ytdlp(fake_ytdlp, monkeypatch):
    """按停止（report 丟 JobCancelled）後 yt-dlp 不能留在背景繼續下載。"""
    import pipeline as P

    monkeypatch.setenv("FAKE_YTDLP_MODE", "hang-prog")

    def report(step, p):
        if "%" in step:
            raise P.JobCancelled()

    with pytest.raises(P.JobCancelled):
        P.step_youtube(fake_ytdlp, "https://youtu.be/abcdefghijk", report)
    assert not _beating(fake_ytdlp.parent / "beat")


def test_s8_timeout_stops_ytdlp(fake_ytdlp, monkeypatch):
    """網路卡住時不會一直占著下載佇列：超過整體逾時就結束 yt-dlp、回報失敗。"""
    import pipeline as P

    monkeypatch.setenv("FAKE_YTDLP_MODE", "hang")
    monkeypatch.setattr(P, "YT_TIMEOUT", 1)
    t0 = time.time()
    with pytest.raises(P.UserError, match="沒有完成"):
        P.step_youtube(fake_ytdlp, "https://youtu.be/abcdefghijk", lambda *a: None)
    assert time.time() - t0 < 20
    assert not _beating(fake_ytdlp.parent / "beat")


@pytest.mark.parametrize("broken", [None, OSError(2, "x")])
def test_kill_tree_does_not_wait_for_a_stuck_taskkill(app_module, monkeypatch, broken):
    """taskkill 自己卡住（有逾時）或開不起來：直接結束子程序，不再多等。"""
    import pipeline as P

    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def stuck(cmd, **k):
        raise broken or subprocess.TimeoutExpired(cmd, k["timeout"])   # 沒給逾時會是 KeyError
    monkeypatch.setattr(subprocess, "run", stuck)
    monkeypatch.setattr(sys, "platform", "win32")
    t0 = time.time()
    try:
        P._kill_tree(p)
        assert time.time() - t0 < 5 and p.poll() is not None
    finally:
        p.kill()


def test_s8_cancel_while_ytdlp_is_silent(fake_ytdlp, monkeypatch):
    """Codex r5-6：yt-dlp 沒有輸出（卡在取得資料、ffmpeg 轉檔）時按停止，原本要等 PROG 才檢查，等到逾時才停。"""
    import pipeline as P

    monkeypatch.setenv("FAKE_YTDLP_MODE", "hang")
    calls = []

    def report(step, p):
        calls.append(step)
        if len(calls) >= 2:   # 第一次是開始前的「取得影片資訊」，之後是沒有輸出時每秒的檢查
            raise P.JobCancelled()

    t0 = time.time()
    with pytest.raises(P.JobCancelled):
        P.step_youtube(fake_ytdlp, "https://youtu.be/abcdefghijk", report)
    assert time.time() - t0 < 15
    assert not _beating(fake_ytdlp.parent / "beat")


# ---------------------------------------------------------------- 佇列：繼續、讓位、停止


def _running_job(q, fn=lambda report: None, label="all", **flags):
    jid = q.submit("process", "queuesong1", fn, label=label)
    with q.lock:
        q.pending[:] = [(j, f) for j, f in q.pending if j != jid]
        q.state[jid].update(status="running", **flags)
        q.running[jid] = "gpu"
    return jid


def test_resume_clears_pause_of_running_job(app_module):
    """按了全部暫停、工作走到下一個檢查點前又按繼續：不用讓位重做。"""
    import pipeline as P

    q = P.Jobs(live_safe=True)
    jid = _running_job(q)
    q.set_paused(True)
    assert q.get(jid).get("pause")
    q.set_paused(False)
    assert not q.get(jid).get("pause")


def test_youtube_deferral_keeps_cancelled_state(app_module, monkeypatch):
    """YouTube 下載讓位途中按了停止：停止的路由已經標成已取消，不能再改回排隊下載
    （否則歌名停在「排隊下載」，重開程式還會自動重新下載）。"""
    import shutil

    import gpu_worker as G
    import pipeline as P

    sid = "ytcancel01"
    d = P.LIB / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": sid, "dl_state": "cancelled"}), "utf-8")

    def step_youtube(d, url, report):
        raise P.JobDeferred("paused")

    def check():
        raise P.JobCancelled()

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    monkeypatch.setattr(G.CURRENT, "check", check, raising=False)
    try:
        with pytest.raises(P.JobDeferred):
            P.youtube_job(sid, "https://youtu.be/x")(lambda *a: None)
        assert P.read_meta(d).get("dl_state") == "cancelled"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_queue_survives_an_exception_in_its_loop(app_module, monkeypatch):
    """佇列迴圈查狀態時丟一次例外（例如磁碟滿）：下一輪照常，不會之後的歌都停在「排隊中」。"""
    import pipeline as P

    calls, done = [], threading.Event()

    def live_status(cfg=None):
        if done.is_set():
            raise SystemExit   # 做完就結束佇列的執行緒，不留到別的測試
        calls.append(1)
        if len(calls) == 1:
            raise OSError(28, "No space left on device")
        return {"hold": False, "reason": "", "apps": []}
    monkeypatch.setattr(P, "live_status", live_status)
    monkeypatch.setattr(P, "log_error", lambda *a: None)
    q = P.Jobs(live_safe=True)   # NO_JOBS：不會自己開執行緒
    q.submit("process", "x", lambda report: done.set())

    def run():
        with pytest.raises(SystemExit):
            q._run()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert done.wait(10) and len(calls) > 1
    t.join(10)
    assert not t.is_alive()
