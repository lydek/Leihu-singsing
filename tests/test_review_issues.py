"""docs/review-issues-2.3.5.1.md 的回歸測試。每段標題是問題編號。"""

from __future__ import annotations

import json
import os
import shutil

import numpy as np
import pytest

SID = "reviewissue01"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    P.save_stem(d, "mix", np.full((2, N), 0.3, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _meta(d):
    return json.loads((d / "meta.json").read_text("utf-8"))


# ---------------------------------------------------------------- F1：AI 分離失敗不能用聲像分離蓋掉 AI 分軌


def _fail_uvr(monkeypatch, P):
    def separate_uvr(d, cfg, report):
        raise P.UserError("下載分離模型的設定檔失敗")

    dsp = []
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "separate_dsp", lambda d, report: dsp.append(d))
    return dsp


def test_f1_failed_reprocess_keeps_ai_stems(song, monkeypatch):
    import pipeline as P

    P.save_stem(song, "lead", np.full((2, N), 0.2, np.float32))
    P.update_meta(song, separation="uvr")
    dsp = _fail_uvr(monkeypatch, P)
    with pytest.raises(P.UserError, match="保留原本的分軌"):
        P.step_separate(song, {}, lambda *a: None)
    assert dsp == []
    assert _meta(song)["separation"] == "uvr"


def test_f1_first_time_falls_back_to_dsp_and_is_not_full_quality(song, monkeypatch):
    """第一次處理照舊退回聲像分離；回傳 True，live_light 才不會被當成「高品質補做完成」清掉。"""
    import pipeline as P

    dsp = _fail_uvr(monkeypatch, P)
    assert P.step_separate(song, {}, lambda *a: None) is True
    assert dsp == [song]


# ---------------------------------------------------------------- B1：讀不到的檔案要中止搬移


@pytest.fixture
def move(tmp_path, monkeypatch, app_module):
    import pipeline as P

    lib, tgt = tmp_path / "lib", tmp_path / "new"
    (lib / "x").mkdir(parents=True)
    (lib / "x" / "f.bin").write_bytes(b"abc")
    tgt.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    saved = []
    monkeypatch.setattr(P, "save_config", lambda cfg: saved.append(cfg))
    monkeypatch.setattr(P, "_apply_storage", lambda: None)
    return lib, tgt, saved


def test_b1_unlistable_folder_aborts_move(move, monkeypatch):
    import pipeline as P

    lib, tgt, saved = move
    real = os.scandir

    def scandir(p="."):
        if os.fspath(p) == os.fspath(lib / "x"):
            raise PermissionError(13, "denied", os.fspath(p))
        return real(p)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(P.UserError, match="讀不到"):
        P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert saved == []


def test_b1_unstatable_file_aborts_move(move, monkeypatch):
    import pipeline as P

    lib, tgt, saved = move
    monkeypatch.setattr(os, "walk", lambda src, **kw: [(str(lib), [], ["gone.bin"])])
    with pytest.raises(P.UserError, match="讀不到"):
        P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert saved == []


# ---------------------------------------------------------------- N1：辨識完成不能蓋掉等待期間儲存的手動歌詞


def _recognize(monkeypatch, P, quality_ok, during):
    import gpu_worker as G

    def fake_call(name, *args, progress=None, **kw):
        during()
        return {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [], "lang": "zh",
                "lang_note": "", "language": "zh"}

    monkeypatch.setattr(G, "call", fake_call)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": quality_ok, "reasons": ["測試"]})


@pytest.mark.parametrize("quality_ok", [True, False])
def test_n1_lyrics_saved_during_recognition_are_kept(song, monkeypatch, app_module, quality_ok):
    import pipeline as P

    client = app_module.app.test_client()
    mine = "[00:01.00]我貼的歌詞"

    def save():
        assert client.put(f"/api/songs/{SID}/lyrics", json={"lrc": mine}).status_code == 200

    _recognize(monkeypatch, P, quality_ok, save)
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine
    assert _meta(song)["lyrics_source"] == "manual"


def test_n1_lyrics_saved_while_queued_are_kept(song, monkeypatch, app_module):
    """工作排入之後、輪到辨識之前（例如分離中）儲存的版本也要留著。"""
    import pipeline as P

    mine = "[00:01.00]分離時貼的"
    (song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {"_lrc_before": ""}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine


def test_n1_rerecognizing_an_untouched_manual_song_still_overwrites(song, monkeypatch, app_module):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]舊的手動版本", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {}, lambda *a: None)
    assert "辨識" in (song / "lyrics.lrc").read_text("utf-8")
    assert _meta(song)["lyrics_source"] == "whisper"


# ---------------------------------------------------------------- R1、R2、N3：顯示卡／CPU 子程序


@pytest.fixture
def G(app_module, monkeypatch):
    import gpu_worker as G

    monkeypatch.setattr(G.CURRENT, "check", None, raising=False)
    return G


def test_r1_hello_is_sent_only_after_pipeline_imports(G, monkeypatch):
    """import pipeline 失敗的子程序不能先報到，主程式才會當成啟動失敗、改用 CPU 備援。"""
    import multiprocessing.connection
    import sys

    from leihu import logstamp

    sent = []

    class Conn:
        def send(self, msg):
            sent.append(msg)

    monkeypatch.setattr(multiprocessing.connection, "Client", lambda *a, **k: Conn())
    monkeypatch.setattr(G, "_watch_parent", lambda pid: None)
    monkeypatch.setattr(logstamp, "install", lambda: None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "pipeline", None)   # import pipeline 丟 ImportError
    with pytest.raises(ImportError):
        G.serve("addr", "00", 1)
    assert sent == []


class _Conn:
    def __init__(self, send=None, recv=None):
        self.send_error, self.recv_error = send, recv

    def send(self, msg):
        if self.send_error:
            raise self.send_error

    def poll(self, t):
        return True

    def recv(self):
        raise self.recv_error

    def close(self):
        pass


class _Proc:
    pid = 999999
    returncode = 3
    _handle = 0

    def __init__(self):
        self.killed = False

    def poll(self):
        return 3 if self.killed else None

    def wait(self, timeout=None):
        return 3

    def kill(self):
        self.killed = True


@pytest.mark.parametrize("conn", [_Conn(send=BrokenPipeError(232, "pipe")), _Conn(recv=EOFError())])
def test_r1_dead_worker_reports_exit_reason(G, monkeypatch, conn):
    pool = G.Pool()
    w = G._Worker(_Proc(), conn, 999999)
    monkeypatch.setattr(pool, "_acquire", lambda: w)
    monkeypatch.setattr(pool, "_drop", lambda worker: None)
    with pytest.raises(RuntimeError, match="意外結束（代碼 3）"):
        pool.call("probe")


class _Cancelled(Exception):
    pass


def _cancel():
    raise _Cancelled()


def test_r2_waiting_for_a_free_worker_can_be_cancelled(G, monkeypatch):
    pool = G.Pool()
    pool.started = True
    pool.starting = G.MAX_WORKERS
    monkeypatch.setattr(G.CURRENT, "check", _cancel)
    monkeypatch.setattr(pool.cv, "wait", lambda t=None: pytest.fail("沒有檢查停止就開始等"))
    with pytest.raises(_Cancelled):
        pool._acquire()


def test_r2_waiting_for_spawn_can_be_cancelled_and_kills_child(G, monkeypatch):
    import types

    pool = G.Pool()
    pool.listener = types.SimpleNamespace(address="addr")
    proc = _Proc()
    monkeypatch.setattr(G.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(G, "_bind_to_job", lambda p: None)
    monkeypatch.setattr(G, "_kill_tree", lambda p: None)
    monkeypatch.setattr(G, "SPAWN_TIMEOUT", 5.0)
    monkeypatch.setattr(G.CURRENT, "check", _cancel)
    with pytest.raises(_Cancelled):
        pool._spawn()
    assert proc.killed


def test_n3_worker_that_starts_during_shutdown_is_discarded(G, monkeypatch):
    pool = G.Pool()
    pool.started = True
    made = []

    def spawn():
        w = G._Worker(_Proc(), _Conn(), 999999)
        w.kill = lambda w=w: setattr(w.proc, "killed", True)
        made.append(w)
        if len(made) == 1:
            pool.shutdown()   # 啟動途中搬移歌曲庫
        return w

    monkeypatch.setattr(pool, "_spawn", spawn)
    got = pool._acquire()
    assert got is made[1]
    assert made[0].proc.killed
    assert pool.workers == [made[1]]


# ---------------------------------------------------------------- B4、B5、F6：YouTube 預先下載


@pytest.fixture
def queued(song, app_module):
    import pipeline as P

    P.update_meta(song, source_url="https://www.youtube.com/watch?v=x", dl_state="queued", steps={})
    return song


@pytest.mark.parametrize("error", ["rate", "other"])
def test_b4_cancel_survives_a_failed_prefetch(queued, monkeypatch, error):
    import pipeline as P

    monkeypatch.setitem(P.YT_PAUSE, "on", False)

    def step_youtube(d, url, report):
        P.set_dl_state(d, "cancelled")   # 下載途中按了停止
        raise P.YouTubeRateLimited("429") if error == "rate" else OSError("斷線")

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    assert P.prefetch_youtube(SID) is False
    assert _meta(queued)["dl_state"] == "cancelled"
    assert _meta(queued)["dl_cancelled"] is True


def test_f6_prefetch_stops_when_library_move_starts(queued, monkeypatch):
    import pipeline as P

    monkeypatch.setitem(P.YT_PAUSE, "on", False)

    def step_youtube(d, url, report):
        monkeypatch.setitem(P.STORAGE, "moving", True)
        report("下載中", 0.02)
        pytest.fail("搬移開始後下載沒有停")

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    assert P.prefetch_youtube(SID) is False
    meta = _meta(queued)
    assert meta["dl_state"] == "queued"
    assert not meta.get("prefetch_failed")


def test_b5_waiting_for_prefetch_lock_can_be_cancelled(queued):
    import threading

    import pipeline as P

    run = P.youtube_job(SID, "https://www.youtube.com/watch?v=x")
    lock = P._dl_lock(SID)
    lock.acquire()
    out = []

    def report(*a):
        raise P.JobCancelled()

    def go():
        try:
            run(report)
        except BaseException as e:   # noqa: BLE001
            out.append(type(e).__name__)

    t = threading.Thread(target=go, daemon=True)
    try:
        t.start()
        t.join(5)
        assert not t.is_alive() and out == ["JobCancelled"]
    finally:
        lock.release()
        t.join(5)


# ---------------------------------------------------------------- M3、N2、N4：佇列


@pytest.fixture
def queues(monkeypatch, app_module):
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    return common.jobs, common.vjobs


def test_m3_queued_scoring_is_not_reported_as_failed(song, queues, app_module):
    jobs, _ = queues
    (song / "takes").mkdir()
    for tid in ("queued1", "lost1"):
        (song / "takes" / f"{tid}.json").write_text(
            json.dumps({"id": tid, "status": "scoring", "created": 1.0}), "utf-8")
    jobs.submit("take", SID, lambda report: None, label="queued1")
    takes = app_module.app.test_client().get(f"/api/songs/{SID}").get_json()["takes"]
    assert {t["id"]: t["status"] for t in takes} == {"queued1": "scoring", "lost1": "error"}


def test_n2_adopting_another_library_cancels_queued_take_jobs(queues, monkeypatch, app_module):
    import pipeline as P

    jobs, _ = queues
    old = [jobs.submit("take", SID, lambda r: None, label="t1"), jobs.submit("export", SID, lambda r: None)]
    keep = jobs.submit("process", SID, lambda r: None, label="all")
    monkeypatch.setattr(P, "adopt_storage", lambda path: {})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert [jobs.state[j]["status"] for j in old] == ["cancelled", "cancelled"]
    assert jobs.state[keep]["status"] == "queued"


def test_n4_key_change_waits_only_while_stems_are_written(queues, app_module):
    import pipeline as P

    seen = []
    q = P.Jobs()

    def fn(report):
        seen.append(q.stems_busy(SID))
        report.stems_done()
        seen.append(q.stems_busy(SID))

    jid = q.submit("process", SID, fn, label="all")
    q.pending.clear()
    q.running[jid] = "gpu"
    q.state[jid]["status"] = "running"
    q._work(jid, fn)
    assert seen == [True, False]
