"""2.3.6 同步後的審查（另一個審查者，2026-12-02）找到的問題。每段標題是報告的編號。"""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest
from test_upstream_235 import CFG, N, _fake_models

ROOT = Path(__file__).resolve().parents[1]
SID = "rev2360001"


@pytest.fixture
def queues(monkeypatch, app_module):
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    return common.jobs, common.vjobs


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True}}), "utf-8")
    P.save_stem(d, "mix", np.full((2, N), 0.3, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 1：搬移、接用歌曲庫


def test_1_adopt_cancels_queued_key_and_compact_jobs(queues, monkeypatch, app_module, tmp_path):
    """換成另一個歌曲庫：排隊中的 KEY 轉換（vjobs）和壓縮（song 是空的）也是開始時才取路徑，要一起取消；
    和歌曲庫無關的照舊。"""
    import pipeline as P

    jobs, vjobs = queues
    key = vjobs.submit("variant", SID, lambda r: None, label="k2")
    compact = jobs.submit("process", "", lambda r: None, label="compact")
    kana = jobs.submit("kana", "", lambda r: None)
    gen = P.STORAGE.get("adopt_gen", 0)
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(tmp_path)})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert vjobs.state[key]["status"] == "cancelled" and jobs.state[compact]["status"] == "cancelled"
    assert jobs.state[kana]["status"] == "queued"
    assert P.STORAGE["adopt_gen"] == gen + 1


def test_1_unfinished_songs_are_resumed_in_the_new_library(queues, monkeypatch, app_module, tmp_path):
    """全部暫停後改用另一份同編號的歌曲庫：排隊的補做工作會取消，但沒處理完的歌在新歌曲庫照樣補排。"""
    import pipeline as P
    from leihu.web import background as B

    jobs, _ = queues
    monkeypatch.setattr(P, "list_songs", lambda: [{"id": SID, "created": 1, "steps": {"import": True}}])
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(tmp_path)})
    tried: set = set()
    assert B._unfinished_scan(tried) == 1 and B._unfinished_scan(tried) == 0
    (old,) = [j["id"] for j in jobs.of_song(SID)]
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert jobs.state[old]["status"] == "cancelled"
    assert B._unfinished_scan(tried) == 1
    (new,) = [j for j in jobs.active() if j["song"] == SID]
    jobs.cancel(new["id"])   # 換完之後使用者自己按停止的：不再自動排
    assert B._unfinished_scan(set()) == 0


def test_1_adopt_refuses_while_move_is_queued(queues, monkeypatch, app_module):
    import pipeline as P

    jobs, _ = queues
    jobs.submit("storage", "", lambda r: None, label="move")
    monkeypatch.setattr(P, "adopt_storage", lambda path: pytest.fail("排隊中的搬移還沒做，不能切換"))
    r = app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"})
    assert r.status_code == 400


def test_1_second_storage_request_is_refused_while_first_is_checking(queues, app_module):
    """兩個搬移同時進來：第二個不能也通過檢查（會把「已經暫停」記成原本的狀態，搬完佇列一直停著）。"""
    from leihu.web import storage

    jobs, _ = queues
    assert storage._STORAGE_OP.acquire(blocking=False)
    try:
        r = app_module.app.test_client().post("/api/storage/move", json={"target": "D:/x", "library": True})
        assert r.status_code == 400 and not jobs.pending
    finally:
        storage._STORAGE_OP.release()


# ---------------------------------------------------------------- 2：自動補做只補沒做的步驟


def test_2_resume_only_redoes_pitch_for_separated_songs(app_module):
    from leihu.web import common

    assert common.resume_steps({"steps": {"separate": True}, "separation": "uvr"}) == ["pitch"]
    assert common.resume_steps({"steps": {"separate": True}, "separation": "dsp"}) == ["separate", "pitch"]
    assert common.resume_steps({"steps": {}}) == ["separate", "pitch"]


def test_2_unfinished_scan_and_prioritize_use_resume_steps(queues, monkeypatch, app_module, song):
    """已經用 AI 分離完、只差旋律：自動補排和直播中按「優先處理」都只補旋律，不能重新分離（直播中會用 CPU 標準模型蓋掉）。"""
    import pipeline as P
    from leihu.web import background as B

    P.update_meta(song, steps={"import": True, "separate": True}, separation="uvr")
    steps = []
    monkeypatch.setattr(P, "process_song", lambda sid, st: steps.append(list(st)) or (lambda r: None))
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(song)])
    assert B._unfinished_scan(set()) == 1 and steps == [["pitch"]]
    r = app_module.app.test_client().post(f"/api/songs/{SID}/prioritize")
    assert r.status_code == 200 and steps == [["pitch"], ["pitch"]]


# ---------------------------------------------------------------- 4：LIANTAI_DATA 相對路徑


def test_4_desktop_resolves_relative_data_dir_before_chdir(tmp_path):
    """相對路徑要照啟動時的工作目錄轉，不是程式資料夾（desktop 一 import 就 chdir 到程式資料夾）。"""
    out = tmp_path / "out.txt"
    code = (f"import os, sys; sys.path.insert(0, {str(ROOT)!r}); os.environ['LIANTAI_DATA'] = 'rel-data'\n"
            "try:\n    import desktop\nexcept BaseException:\n    pass\n"
            f"open({str(out)!r}, 'w', encoding='utf-8').write(os.environ['LIANTAI_DATA'])\n")
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=60, capture_output=True)
    assert Path(out.read_text("utf-8")) == (tmp_path / "rel-data").resolve()


# ---------------------------------------------------------------- 5、11：gpu_worker


class _Conn:
    def __init__(self, msg):
        self.msg, self.closed = msg, False

    def recv(self):
        if isinstance(self.msg, Exception):
            raise self.msg
        return self.msg

    def close(self):
        self.closed = True


def test_5_hello_after_spawn_gave_up_is_closed(app_module):
    """取消、逾時之後才來的報到、格式不對、收不到的：沒人會領，連線要關、不留在 hello。"""
    import gpu_worker as G

    pool = G.Pool.__new__(G.Pool)
    pool.cv, pool.hello, pool.waiting = threading.Condition(), {}, {"tok1"}
    late, bad, broken, ok = _Conn(("hello", 1, "old")), _Conn(("x",)), _Conn(EOFError()), _Conn(("hello", 2, "tok1"))
    for c in (late, bad, broken, ok):
        pool._hello(c)
    assert late.closed and bad.closed and broken.closed and not ok.closed
    assert pool.hello == {"tok1": (2, ok)}


def test_11_stalled_pitch_falls_back_through_cpu_call(app_module, monkeypatch):
    """顯示卡卡住、音高分析改用 CPU：CPU 處理程式也開不起來時要是統一的錯誤（worker_unavailable），不是 WorkerFailed。"""
    import gpu_worker as G

    monkeypatch.setattr(G, "_BROKEN", {"until": 0.0, "why": ""})

    def stalled(*a, **k):
        raise G.GpuStalled("卡住")

    def no_cpu(*a, **k):
        raise G.WorkerFailed("開不起來")
    monkeypatch.setattr(G.POOL, "call", stalled)
    monkeypatch.setattr(G.CPU_POOL, "call", no_cpu)
    monkeypatch.setattr(G, "_gate", lambda progress: contextlib.nullcontext())
    with pytest.raises(Exception) as e:
        G.call("pitch", 1)
    assert getattr(e.value, "worker_unavailable", False)


def test_11_cpu_fallback_uses_the_reason_read_with_the_check(app_module, monkeypatch):
    """10 分鐘到期那一刻別的執行緒清掉 _BROKEN：原因要用判斷時一起讀到的那一份。"""
    import time

    import gpu_worker as G

    monkeypatch.setattr(G, "_BROKEN", {"until": time.time() + 60, "why": "DLL 載入失敗"})
    got = []
    monkeypatch.setattr(G, "_cpu_fallback", lambda name, args, progress, kw, why: got.append(why))
    G.call("pitch", 1)
    assert got == ["DLL 載入失敗"]


# ---------------------------------------------------------------- 6：安裝檢查


def test_6_installer_checks_soxr():
    import installer

    body = next(c for c in installer.CHECKS if c[0] == "程式本體")
    assert "soxr" in body[1] and "soxr" in body[2]


# ---------------------------------------------------------------- 顯示卡一次做幾個工作


@pytest.mark.parametrize(("big", "most"), [(False, 1), (True, 2)])
def test_small_cards_run_one_gpu_task_at_a_time(app_module, monkeypatch, big, most):
    """第一首分離完就讓下一首開始（gpu_done），接著才對齊歌詞：記憶體不到 10 GB、AMD 的顯示卡上，
    下一首的分離要等對齊做完，兩個不能同時用顯示卡。"""
    import time

    import gpu_worker as G
    import pipeline as P

    lock, now, peak = threading.Lock(), [], []

    def call(name, *a, **k):
        with lock:
            now.append(name)
            peak.append(len(now))
        time.sleep(0.2)
        with lock:
            now.remove(name)

    monkeypatch.setattr(P, "parallel_ok", lambda: big)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setitem(G._BROKEN, "until", 0.0)
    monkeypatch.setattr(G, "POOL", types.SimpleNamespace(call=call))
    ts = [threading.Thread(target=G.call, args=(n,)) for n in ("mms", "separate")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert len(peak) == 2 and max(peak) == most


# ---------------------------------------------------------------- 7、8：背景掃描


def test_7_cancel_mark_skipped_after_adopting_another_library(app_module, monkeypatch):
    import pipeline as P
    from leihu.web import system

    marked = []
    monkeypatch.setattr(system, "_mark_dl_cancelled", lambda sid: marked.append(sid))
    monkeypatch.setattr(system, "jobs", types.SimpleNamespace(cancel=lambda j: True, get=lambda j: {"label": "youtube", "song": j}))
    monkeypatch.setitem(P.STORAGE, "adopt_gen", 4)
    for sid, gen in (("a", 5), ("b", 5)):   # a：等的期間換成別的歌曲庫；b：只是搬移，照樣寫到新的位置
        P.set_moving(True)
        try:
            assert app_module.app.test_client().post(f"/api/jobs/{sid}/cancel").status_code == 200 and marked == []
            P.STORAGE["adopt_gen"] = gen
        finally:
            P.set_moving(False)
        for t in threading.enumerate():
            if t.name == "write-after-move":
                t.join(10)
    assert marked == ["b"]
    assert app_module.app.test_client().post("/api/jobs/c/cancel").status_code == 200 and marked == ["b", "c"]   # 沒在搬移：馬上寫


def test_stopping_a_queued_score_while_moving_waits_for_the_new_place(app_module, monkeypatch, tmp_path):
    """搬移歌曲庫的途中停掉排隊的評分：不能改正在複製的檔案（大小對不起來，整次搬移失敗），搬完寫到新的位置。換成別的歌曲庫就不寫。"""
    import pipeline as P
    from leihu.web import common, takes

    libs, sid, notes = {n: tmp_path / n for n in ("old", "new", "other")}, "0123456789", []
    for d in libs.values():
        (d / sid / "takes").mkdir(parents=True)
        (d / sid / "meta.json").write_text("{}", "utf-8")
        (d / sid / "takes" / "t1.json").write_text('{"id": "t1", "status": "scoring"}', "utf-8")
        (d / sid / "takes" / "t1.wav").write_bytes(b"x")
    status = lambda n: json.loads((libs[n] / sid / "takes" / "t1.json").read_text("utf-8"))["status"]  # noqa: E731
    monkeypatch.setattr(common.jobs, "submit", lambda *a, on_cancel, **k: notes.append(on_cancel))
    monkeypatch.setitem(P.STORAGE, "adopt_gen", 5)
    for after, gen in (("new", 5), ("other", 6)):
        monkeypatch.setattr(P, "LIB", libs["old"])
        takes._submit_score(sid, "t1")
        P.set_moving(True)
        try:
            notes[-1]()
            assert status("old") == "scoring"
            monkeypatch.setattr(P, "LIB", libs[after])
            P.STORAGE["adopt_gen"] = gen
        finally:
            P.set_moving(False)
        for t in threading.enumerate():
            if t.name == "write-after-move":
                t.join(10)
    assert (status("old"), status("new"), status("other")) == ("scoring", "error", "scoring")
    P.STORAGE["adopt_gen"] = 5   # 沒在搬移：馬上寫
    monkeypatch.setattr(P, "LIB", libs["old"])
    takes._submit_score(sid, "t1")
    notes[-1]()
    assert status("old") == "error"


def test_7_lead_fix_scan_stops_when_library_changed_while_waiting(app_module, monkeypatch, tmp_path):
    import pipeline as P
    from leihu.web import background as B

    calls = {"n": 0}

    def hold(*a, **k):   # 第一次：直播中、等的期間換了歌曲庫
        calls["n"] += 1
        if calls["n"] == 1:
            monkeypatch.setattr(P, "LIB", tmp_path)
            return {"hold": True}
        return {"hold": False}
    monkeypatch.setattr(P, "list_songs", lambda: [{"id": sid, "pitch_stale": True, "steps": {"separate": True}}
                                                  for sid in ("lfx0000009", "lfx0000010")])
    monkeypatch.setattr(P, "usage_score", lambda m, sl: 0)
    monkeypatch.setattr(P, "live_status", hold)
    monkeypatch.setattr(B, "_setlist_read", lambda: {"items": []})
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(B, "_PITCH_RETRIED", set())   # 已經補做過的歌會被跳過，少一首就測不到掃描這一層有沒有停
    monkeypatch.setitem(P.STORAGE, "moving", False)   # sleep 換掉了：別的測試留下 moving 會變成無限迴圈
    monkeypatch.setattr(B.jobs, "submit", lambda *a, **k: pytest.fail("舊的清單不能排到新的歌曲庫"))
    # _lead_fix_scan 會吞掉所有例外再記錄：假的函式出錯時不能讓測試白過（review-refactor-dimensions.md T9）
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))
    B._lead_fix_scan()
    # 等到直播結束（第二次不 hold）才發現換了歌曲庫，整輪停下、下一輪重掃：不會再去等第二首
    # （_submit_leadfix 自己也會擋，只看有沒有排工作分不出掃描這一層有沒有停）
    assert calls["n"] == 2


def test_7_live_light_scan_waits_while_moving(app_module, monkeypatch):
    import pipeline as P
    from leihu.web import background as B

    monkeypatch.setitem(P.STORAGE, "moving", True)
    monkeypatch.setattr(P, "list_songs", lambda: pytest.fail("搬移、切換中不掃"))
    B._live_light_scan(set())


def test_8_live_light_skips_song_with_any_queued_process_job(queues, monkeypatch, app_module):
    """已經有自動補做（resume）或步驟標籤的工作在排：不能再排一次高品質重做。"""
    import pipeline as P
    from leihu.web import background as B

    jobs, _ = queues
    jobs.submit("process", "lll0000001", lambda r: None, label="resume")
    jobs.submit("process", "lll0000002", lambda r: None, label="separate,pitch")
    monkeypatch.setattr(P, "list_songs", lambda: [{"id": "lll0000001", "live_light": True},
                                                  {"id": "lll0000002", "live_light": True},
                                                  {"id": "lll0000003", "live_light": True}])
    monkeypatch.setattr(P, "process_song", lambda sid, st: lambda r: None)
    B._live_light_scan(set())
    assert [jobs.state[j]["song"] for j, _ in jobs.pending if jobs.state[j]["label"] == "upgrade"] == ["lll0000003"]


# ---------------------------------------------------------------- 9：分離失敗時 meta 不能先記成新模型


def test_9_model_names_written_only_after_stems_replaced(song, monkeypatch):
    import pipeline as P

    _fake_models(P, monkeypatch)
    P.update_meta(song, vocal_model="mdx", karaoke="old_kara.onnx")

    def fail(d, stems):
        raise OSError("磁碟滿了")
    monkeypatch.setattr(P, "_replace_stems", fail)
    with pytest.raises(OSError):
        P.separate_uvr(song, dict(CFG), lambda *a: None)
    m = P.read_meta(song)
    assert (m["vocal_model"], m["karaoke"]) == ("mdx", "old_kara.onnx")


# ---------------------------------------------------------------- 10：歌詞背景修正


def test_10_fix_hui_library_skips_non_dict_candidates_and_uses_lock(app_module, monkeypatch, tmp_path):
    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    (lib / "hui0000009").mkdir(parents=True)
    data.mkdir()
    cf = lib / "hui0000009" / "lyrics_candidates.json"
    cf.write_text(json.dumps(["壞掉的一筆", {"plain": "擠迴路邊"}], ensure_ascii=False), "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    held = []
    real = P._META_LOCK

    class Lock:
        def __enter__(self):
            held.append(1)
            return real.__enter__()

        def __exit__(self, *a):
            return real.__exit__(*a)
    monkeypatch.setattr(P, "_META_LOCK", Lock())
    B.fix_hui_library()
    assert json.loads(cf.read_text("utf-8")) == ["壞掉的一筆", {"plain": "擠回路邊"}] and held


def test_10_twp_retries_after_truncated_response(app_module, monkeypatch, tmp_path):
    """回應被截斷（http.client.IncompleteRead，不是 OSError）也是網路問題：下次開程式再試，不記進 seen。"""
    import http.client

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    (lib / "twi0000001").mkdir(parents=True)
    (lib / "twi0000001" / "lyrics_candidates.json").write_text("[]", "utf-8")
    data.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    monkeypatch.setattr(P, "log_error", lambda *a, **k: None)
    ready = threading.Event()
    ready.set()
    monkeypatch.setattr(B, "_QUEUE_READY", ready)

    def cut(d):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(P, "twp_fix_song", cut)
    B.twp_fix_library()
    assert json.loads((data / ".twp_fixed.json").read_text("utf-8")) == {"seen": [], "fixed": 0}


def test_10_twp_fix_song_skips_write_after_adopting_another_library(app_module, monkeypatch, tmp_path):
    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    lrc = d / "lyrics.lrc"
    lrc.write_text("[00:01.00]開啟視窗\n", "utf-8")
    monkeypatch.setattr(P, "LIB", tmp_path)
    monkeypatch.setattr(P, "_applied_candidate", lambda dd: {"id": "lrclib:1"})
    monkeypatch.setitem(P.STORAGE, "adopt_gen", 1)

    def fetch(cand):   # 連網期間換成別的歌曲庫
        P.STORAGE["adopt_gen"] = 2
        return "[00:01.00]打开窗口"
    monkeypatch.setattr(P, "fetch_lyric_by_id", fetch)
    assert P.twp_fix_song(d) == 0 and lrc.read_text("utf-8") == "[00:01.00]開啟視窗\n"


# ---------------------------------------------------------------- 12～14


def test_12_empty_or_non_string_take_id(song, app_module):
    c = app_module.app.test_client()
    assert c.post(f"/api/songs/{SID}/takes/delete", json={"ids": [""]}).status_code == 404
    r = c.post(f"/api/songs/{SID}/claude/coach", json={"take": 5})
    assert r.status_code == 400 and r.get_json()["error"] == "找不到這次錄音"


def test_13_writelines_is_stamped(app_module):
    import io

    from leihu import logstamp

    buf = io.StringIO()
    s = logstamp.Stamped(buf)
    s.writelines(["a\n", "b\n"])
    lines = buf.getvalue().splitlines()
    assert len(lines) == 2 and all(len(x) > 15 and x.endswith(("a", "b")) and x[2] == "-" for x in lines)


def test_14_cancelled_queued_jobs_get_finished_time(app_module):
    import pipeline as P

    q = P.Jobs()
    a = q.submit("export", SID, lambda r: None)
    b = q.submit("variant", SID, lambda r: None, label="k1")
    q.submit("variant", SID, lambda r: None, label="k2")
    q.cancel(a)
    q.cancel_queued("variant", SID, keep_label="k2")
    assert q.state[a].get("finished") and q.state[b].get("finished")

# ---------------------------------------------------------------- 第 2 輪（對 3f54e49 的審查）


def test_r2_1_spawn_registers_token_before_starting_child(app_module, monkeypatch):
    """子程式報到得比 _spawn 登記還快時不能被 _hello 當成沒人要的關掉：開子程式之前就要登記；開不起來時要拿掉。"""
    import types

    import gpu_worker as G

    pool = G.Pool.__new__(G.Pool)
    pool.cv, pool.hello, pool.waiting = threading.Condition(), {}, set()
    pool.listener, pool.authkey, pool.cpu, pool.label = types.SimpleNamespace(address=("127.0.0.1", 1)), b"k", False, "測試"
    seen = []

    def popen(*a, **k):
        seen.append(set(pool.waiting))
        raise OSError("開不起來")
    monkeypatch.setattr(G.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        pool._spawn()
    assert len(seen[0]) == 1 and pool.waiting == set()
    short = _Conn(("hello",))
    pool._hello(short)   # 長度不對：不能丟 IndexError、連線要關
    assert short.closed


def test_r2_2_twp_does_not_mark_song_done_when_library_changed_during_fetch(app_module, monkeypatch, tmp_path):
    import pipeline as P
    from leihu.web import background as B

    lib, other, data = tmp_path / "lib", tmp_path / "other", tmp_path / "data"
    (lib / "twl0000001").mkdir(parents=True)
    (lib / "twl0000001" / "lyrics_candidates.json").write_text("[]", "utf-8")
    other.mkdir()
    data.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    ready = threading.Event()
    ready.set()
    monkeypatch.setattr(B, "_QUEUE_READY", ready)

    def fix(d):   # 連網期間換了歌曲庫：twp_fix_song 沒寫、回傳 0
        monkeypatch.setattr(P, "LIB", other)
        return 0
    monkeypatch.setattr(P, "twp_fix_song", fix)
    B.twp_fix_library()
    assert not (data / ".twp_fixed.json").exists()   # 最後一首也不能記成全部做完


def test_r2_3_leadfix_is_submitted_only_inside_writer_slot(queues, app_module, monkeypatch, tmp_path):
    import pipeline as P
    from leihu.web import background as B

    jobs, _ = queues
    monkeypatch.setattr(P, "lead_fix_job", lambda sid, after=None: lambda r: None)
    lib0 = P.LIB.resolve()
    monkeypatch.setitem(P.STORAGE, "moving", True)
    assert not B._submit_leadfix("lfx0000001", lib0)   # 搬移、切換中
    monkeypatch.setitem(P.STORAGE, "moving", False)
    assert not B._submit_leadfix("lfx0000001", tmp_path)   # 歌曲庫已經換了
    assert B._submit_leadfix("lfx0000001", lib0)
    assert [jobs.state[j]["label"] for j, _ in jobs.pending] == ["leadfix"]


def test_r2_4_unfinished_only_redoes_pitch_after_hq_separation(app_module, monkeypatch, tmp_path):
    """「全部歌曲升級高品質分離」是要重新分離，但已經用高品質人聲分離模型分離完、只差旋律的只補旋律；舊的標準模型照樣重新分離。"""
    import pipeline as P
    from leihu.web import background as B
    from leihu.web import common

    hq = {"steps": {"separate": True}, "separation": "uvr", "vocal_model": "bs_roformer"}
    assert common.unfinished_steps(hq) == ["pitch"]
    assert common.unfinished_steps({**hq, "vocal_model": "mdx"}) == ["separate", "pitch"]
    assert common.unfinished_steps({"steps": {}}) == ["separate", "pitch"]
    sent = []
    monkeypatch.setattr(B, "submit_unfinished", lambda sid, steps, label=None: sent.append((steps, label)))
    monkeypatch.setattr(P, "song_dir", lambda sid: tmp_path)
    monkeypatch.setattr(P, "read_meta", lambda d: hq)
    B._resubmit("unf0000009", "unfinished")
    assert sent == [(["pitch"], "unfinished")]
