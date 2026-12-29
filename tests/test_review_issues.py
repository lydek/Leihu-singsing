"""2.3.5.1 審查問題的回歸測試。每段標題是問題編號。"""

from __future__ import annotations

import io
import json
import os
import shutil
import time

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
    """第一次處理照舊退回聲像分離；回傳 True，live_light 才不會被當成「高品質分離補做完成」清掉。"""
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


def test_n1_rerecognizing_an_untouched_manual_song_keeps_it(song, monkeypatch, app_module):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]舊的手動版本", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {}, lambda *a: None)
    # 上游 2.4.3：自己調整過的歌詞重新辨識也不覆蓋；辨識結果另存，可以切換
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]舊的手動版本"
    assert _meta(song)["lyrics_source"] == "manual"
    assert "辨識" in (song / "lyrics_auto.lrc").read_text("utf-8")


@pytest.mark.parametrize("source", ["whisper", "manual"])
def test_rerecognizing_drops_a_kept_alignment_only_when_it_replaces_the_lyrics(song, monkeypatch, app_module, source):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]原本", "utf-8")
    (song / P.ALIGNED_FILE).write_text("{}", "utf-8")
    P.update_meta(song, lyrics_source=source)
    _recognize(monkeypatch, P, True, lambda: None)
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / P.ALIGNED_FILE).exists() is (source == "manual")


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
        self.stdin = io.BytesIO()   # S8：authkey 從標準輸入傳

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


def test_prefetch_stops_soon_after_cancel(queued, monkeypatch):
    """預先下載不在佇列裡，按了取消要自己停：不然繼續下載到完，期間也不能刪這首歌。下載到一半的檔案一起刪掉。"""
    import pipeline as P

    monkeypatch.setitem(P.YT_PAUSE, "on", False)

    def step_youtube(d, url, report):
        (d / "original.webm.part").write_bytes(b"x")
        report("下載中", 0.02)
        P.set_dl_state(d, "cancelled")
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10:
            report("下載中", 0.03)
            time.sleep(0.05)
        pytest.fail("取消後下載沒有停")

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    assert P.prefetch_youtube(SID) is False
    assert _meta(queued)["dl_state"] == "cancelled"
    assert not list(queued.glob("original.*"))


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
        except BaseException as e:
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
    keep = jobs.submit("kana", "", lambda r: None)   # 不屬於任何一首歌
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


# ---------------------------------------------------------------- L6：解除安裝只刪自己放的檔案


def test_l6_installer_deletes_only_its_own_files():
    """不能用萬用字元刪安裝資料夾裡的 *.py、*.txt、*.html；打包進去的程式檔要逐一列在刪除清單。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    nsi = (root / "installer" / "leihu.nsi").read_text("utf-8")
    assert not re.search(r'Delete "\$INSTDIR\\(\*|requirements\*)', nsi)
    build = (root / "installer" / "build.sh").read_text("utf-8")
    cp = next(line for line in build.splitlines() if line.startswith("cp ../app.py"))
    for name in re.findall(r"\.\./([\w-]+\.(?:py|txt))", cp):
        assert f'Delete "$INSTDIR\\{name}"' in nsi, name


# ---------------------------------------------------------------- F2、F3、R3、L4：檔案與匯入


def test_f2_corrupt_file_backups_are_ignored_by_git():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in ("config.json", "usage.json", "setlist.json"):
        r = subprocess.run(["git", "check-ignore", "-q", f"{name}.20260101-000000-abcdef.bad"], cwd=root)
        assert r.returncode == 0, name


@pytest.fixture
def setlist(app_module):
    from leihu.web import live

    old = "20200101-000000.json"
    live.SETLIST_DIR.mkdir(parents=True, exist_ok=True)
    yield live, old
    live.SETLIST_PATH.unlink(missing_ok=True)
    shutil.rmtree(live.SETLIST_DIR, ignore_errors=True)
    for p in live.SETLIST_PATH.parent.glob("setlist.json.*.bad"):
        p.unlink()


@pytest.mark.parametrize("past", [False, True])
def test_setlist_remove_deletes_the_songs_that_were_ticked(setlist, app_module, past):
    """Codex 全面審查：兩個視窗開著同一場，一邊刪了第一首，另一邊照舊畫面刪第二首：刪的要是勾的那首，不是現在的第二首。"""
    live, old = setlist
    client = app_module.app.test_client()
    d = {"started": 1.5, "items": [{"t": i + 0.123456, "id": x, "title": x} for i, x in enumerate("ABC")]}
    path = live.SETLIST_DIR / old if past else live.SETLIST_PATH
    path.write_text(json.dumps(d), "utf-8")
    url = f"/api/setlist?file={old}" if past else "/api/setlist"
    a, b, _c = client.get(url).json["items"]   # 兩邊看到的
    send = lambda *items: client.post("/api/setlist/remove", json={"file": old if past else None, "t": [x["t"] for x in items]})   # noqa: E731
    assert send(a).json == {"left": 2, "removed": 1} and send(b).json == {"left": 1, "removed": 1}
    assert send(a).json == {"left": 1, "removed": 0}   # 已經在別的視窗刪掉：畫面不能說「已刪除 1 首」
    assert [x["id"] for x in client.get(url).json["items"]] == ["C"]
    assert send().status_code == 400


@pytest.mark.parametrize("body", ["[]", "null", '{"items": 3}'])
def test_f3_r3_setlist_files_that_are_not_setlists(setlist, app_module, body):
    live, old = setlist
    client = app_module.app.test_client()
    live.SETLIST_PATH.write_text(body, "utf-8")
    (live.SETLIST_DIR / old).write_text(body, "utf-8")
    assert client.get("/api/setlist").status_code == 200
    r = client.get("/api/setlist/history")
    assert r.status_code == 200 and r.get_json() == []
    assert client.get(f"/api/setlist?file={old}").status_code == 400
    assert client.post("/api/export/setlist", json={"file": old}).status_code == 400
    assert client.post("/api/setlist/clear").status_code == 200


def _xlsx(cell, row=""):
    import io
    import zipfile

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   f'<worksheet xmlns="{ns}"><sheetData><row {row}>{cell}</row></sheetData></worksheet>')
    return b.getvalue()


@pytest.mark.parametrize(("cell", "row"), [('<c r="A1" t="s"><v>9</v></c>', ""), ('<c r="A1"><v>a</v></c>', 'r="x"')])
def test_r3_broken_xlsx_is_a_user_error(app_module, cell, row):
    import pipeline as P

    with pytest.raises(P.UserError, match="讀不到"):
        P.read_sheet(_xlsx(cell, row), "a.xlsx")


def test_l4_huge_column_reference_is_ignored(app_module):
    import pipeline as P

    cells = '<c r="A1"><v>某首</v></c><c r="ZZZZZZ1"><v>x</v></c>'
    assert P.read_sheet(_xlsx(cells), "a.xlsx") == [{"line": "某首"}]


def test_l4_oversized_sheet_is_refused_before_parsing(app_module, monkeypatch):
    import xml.etree.ElementTree as ET

    import pipeline as P

    data = _xlsx('<c r="A1"><v>' + "a" * (21 << 20) + "</v></c>")
    monkeypatch.setattr(ET, "fromstring", lambda *a: pytest.fail("太大的工作表不該解析"))
    with pytest.raises(P.UserError, match="太大"):
        P.read_sheet(data, "a.xlsx")


# ---------------------------------------------------------------- L3：CSV 公式注入


def test_l3_csv_formulas_are_escaped_and_survive_reimport(app_module):
    import exporter
    import pipeline as P

    rows = [{"artist": "+歌手", "title": '=HYPERLINK("x")', "key": "-3", "category": "", "url": ""},
            {"artist": "@a", "title": "-b", "key": "+2", "category": "", "url": "=1+1"}]
    assert exporter._no_formula("\t=1+1") == "'\t=1+1" and exporter._no_formula(" +1") == "' +1"   # 前面有空白、Tab 也算
    data = exporter.songlist_csv(rows)
    text = data.decode("utf-8-sig")
    assert "'+歌手" in text and "'=HYPERLINK" in text and "'@a" in text and "'-b" in text
    assert ",-3," in text and ",+2," in text   # KEY 欄照舊
    assert ",'=1+1" in text and ",=1+1" not in text   # 網址欄也可能被竄改（匯入的備份）
    got = P.read_sheet(data, "a.csv")
    assert [(r["artist"], r["song"], r["key"]) for r in got] == [("+歌手", '=HYPERLINK("x")', -3), ("@a", "-b", 2)]


# ---------------------------------------------------------------- L1、L2、L5：匯出與錄音


def test_l1_queued_exports_get_different_names(song, queues, app_module):
    import pipeline as P

    for stem in P.STEMS:
        P.save_stem(song, stem, np.zeros((2, N), np.float32))
    client = app_module.app.test_client()
    files = [client.post(f"/api/songs/{SID}/mixdown", json={"vol": {}}).get_json()["file"] for _ in range(2)]
    assert files[0] != files[1]


@pytest.mark.parametrize("broken", ["{壞掉", "[]"])
def test_coach_on_a_broken_take_says_why(song, app_module, broken):
    (song / "takes").mkdir()
    (song / "takes" / "t1.json").write_text(broken, "utf-8")
    (song / "takes" / "t1.wav").write_bytes(b"x")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 400 and "錄音資料損壞" in r.get_json()["error"]


@pytest.mark.parametrize("path", ["align/local", "claude/align"])
def test_align_with_a_non_object_body_is_a_bad_request(song, app_module, path):
    r = app_module.app.test_client().post(f"/api/songs/{SID}/{path}", json=["x"])
    assert r.status_code == 400 and "請求格式不正確" in r.get_json()["error"]


def test_l2_coach_reply_does_not_overwrite_a_rescore(song, monkeypatch, app_module):
    import claude_api as C

    td = song / "takes"
    td.mkdir()
    take = {"id": "t1", "status": "done", "acc": 0.1, "mean": 0.0, "spread": 0.0, "key": 0, "speed": 1.0, "lines": []}
    (td / "t1.json").write_text(json.dumps(take), "utf-8")
    (td / "t1.wav").write_bytes(b"x")

    def ask_text(*a, **k):
        (td / "t1.json").write_text(json.dumps(dict(take, acc=0.9)), "utf-8")   # 等回覆時重新評分完成
        return "建議", {}

    monkeypatch.setattr(C, "ask_text", ask_text)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 200
    saved = json.loads((td / "t1.json").read_text("utf-8"))
    assert (saved["acc"], saved["coach"]) == (0.9, "建議")


def test_l5_ffmpeg_error_is_reported_when_its_pipe_breaks(tmp_path, monkeypatch, app_module):
    """Windows 寫進已經結束的子程序丟 OSError 22，不是 BrokenPipeError。"""
    import io

    import pipeline as P
    import share as SH

    class Stdin:
        def write(self, b):
            raise OSError(22, "Invalid argument")

        def close(self):
            raise OSError(22, "Invalid argument")

    class Proc:
        stdin, stderr = Stdin(), io.BytesIO(b"No space left on device")

        def wait(self):
            return 1

        def poll(self):
            return 1

    class Painter:
        def __init__(self, *a):
            pass

        def frame(self, t):
            return np.zeros((2, 2, 3), np.uint8)

    monkeypatch.setattr(SH, "VideoPainter", Painter)
    monkeypatch.setattr(SH, "set_font_family", lambda *a: None)
    monkeypatch.setattr(SH, "_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(SH.subprocess, "Popen", lambda *a, **k: Proc())
    with pytest.raises(P.UserError, match="No space left"):
        SH.export_video(tmp_path, {}, {"dur": 1.0}, "t", tmp_path / "a.wav", tmp_path / "o.mp4", lambda *a: None)


# ---------------------------------------------------------------- B2：設定檔讀改寫共用一把鎖


def test_b2_every_config_rewrite_holds_the_config_lock(monkeypatch, app_module):
    import pipeline as P
    from leihu.web import common

    held = []
    monkeypatch.setattr(P, "save_config", lambda cfg: held.append(P.CONFIG_LOCK._is_owned()))
    q = P.Jobs()
    q.set_paused(True)
    app_module.app.test_client().post("/api/yt-unlock")
    assert common._SETTINGS_LOCK is P.CONFIG_LOCK
    assert held == [True, True]


# ---------------------------------------------------------------- L7：安裝路徑含 [ ]


def test_l7_install_script_works_in_a_folder_with_brackets(tmp_path):
    """跑整支 install.ps1：假的 pip（不連網下載）和假的 installer.py。原本回 0 卻什麼都沒做。"""
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    app = tmp_path / "Apps [v2]"
    (app / "setup").mkdir(parents=True)
    subprocess.run([sys._base_executable, "-m", "venv", "--without-pip", str(app / "python")], check=True)
    shutil.copy2(app / "python" / "Scripts" / "python.exe", app / "python" / "python.exe")
    script = app / "setup" / "install.ps1"
    shutil.copy2(Path(__file__).resolve().parents[1] / "setup" / "install.ps1", script)
    (tmp_path / "pip.py").write_text("", "utf-8")
    (app / "installer.py").write_text(
        "import pathlib\npathlib.Path(__file__).with_name('ran.txt').write_text('ok')\n", "utf-8")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                        "-AppDir", str(app)], cwd=tmp_path, capture_output=True, timeout=120)
    assert r.returncode == 0
    assert (app / "ran.txt").exists()
    assert (app / "logs" / "install.log").exists()


def test_repair_explains_when_an_update_was_cut_off(tmp_path):
    """更新時程式檔放到一半斷電：「修復與更新」補不了，要說重新下載安裝檔，等使用者按 Enter，不能一閃就關。"""
    import subprocess
    from pathlib import Path

    (tmp_path / ".copying").write_text("", "utf-8")
    script = Path(__file__).resolve().parents[1] / "setup" / "install.ps1"
    log = tmp_path / "logs" / "install.log"
    with subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-AppDir", str(tmp_path), "-Repair"],
                          cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as p:
        end = time.monotonic() + 60
        while time.monotonic() < end and not (log.exists() and "請重新下載安裝檔再裝一次" in log.read_text("utf-8-sig")):
            time.sleep(0.2)
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(1.5)   # 還開著，看得到說明
        p.communicate(b"\n", timeout=60)
    assert p.returncode == 1 and "網路" not in log.read_text("utf-8-sig")
    assert not (tmp_path / "python").exists()


@pytest.mark.parametrize("case", ["壞掉", "壞掉、有歌", "壓縮檔第一次壞掉、有歌"])
def test_repairing_python_keeps_songs_put_inside_it(tmp_path, case):
    """內嵌 Python 壞掉會整個刪掉重下；有人把歌曲庫放在裡面接用過的話，只換掉 Python，歌要留著。"""
    import shutil
    import subprocess
    import sys
    import zipfile
    from pathlib import Path

    app, good = tmp_path / "app", tmp_path / "good"
    (app / "setup").mkdir(parents=True)
    subprocess.run([sys._base_executable, "-m", "venv", "--without-pip", str(good)], check=True)
    with zipfile.ZipFile(tmp_path / "2.zip", "w") as z:
        z.write(good / "Scripts" / "python.exe", "python.exe")
        z.write(good / "pyvenv.cfg", "pyvenv.cfg")
    shutil.copy2(tmp_path / "2.zip", tmp_path / "1.zip")
    song = app / "python" / "library" / "0123456789"
    song.mkdir(parents=True)
    (song / "original.wav").write_bytes(b"wav")
    if "有歌" in case:
        (song / "meta.json").write_text("{}", "utf-8")
    if "第一次" in case:
        (tmp_path / "1.zip").write_bytes(b"PK broken")
    else:
        shutil.copy2(good / "Scripts" / "python.exe", app / "python" / "python.exe")   # 少了 pyvenv.cfg：不能執行
    script = app / "setup" / "install.ps1"
    body = (Path(__file__).resolve().parents[1] / "setup" / "install.ps1").read_text("utf-8-sig")
    fake = "$script:n = 0\nfunction Get-Python($out) { $script:n++; Copy-Item (Join-Path $env:ZIPS \"$($script:n).zip\") $out }\n"
    assert body.count("\ntry {\n  Say \"\"\n") == 1
    script.write_text(body.replace("\ntry {\n  Say \"\"\n", "\n" + fake + "try {\n  Say \"\"\n"), "utf-8-sig")
    (tmp_path / "pip.py").write_text("", "utf-8")
    (app / "installer.py").write_text("import pathlib\npathlib.Path(__file__).with_name('ran.txt').write_text('ok')\n", "utf-8")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-AppDir", str(app)],
                       cwd=tmp_path, capture_output=True, timeout=120, env={**os.environ, "ZIPS": str(tmp_path), "TEMP": str(tmp_path)})
    log = (app / "logs" / "install.log").read_text("utf-8-sig")
    assert r.returncode == 0 and (app / "ran.txt").exists(), log
    assert (song / "original.wav").exists() == ("有歌" in case)


# ---------------------------------------------------------------- B3、B7：桌面版找伺服器


@pytest.fixture
def desktop():
    import desktop as mod

    return mod


def _status(desktop, monkeypatch, header):
    import io
    from email.message import Message

    def urlopen(url, timeout=None):
        r = io.BytesIO(json.dumps({"root": str(desktop.ROOT)}).encode())
        r.headers = Message()
        if header is not None:
            r.headers["X-Leihu-Data"] = header
        return r

    monkeypatch.setattr(desktop.urllib.request, "urlopen", urlopen)


def test_b3_server_with_another_data_folder_is_not_shared(desktop, monkeypatch, tmp_path):
    from urllib.parse import quote

    monkeypatch.setenv("LIANTAI_DATA", str(tmp_path / "資料"))
    _status(desktop, monkeypatch, quote(str((tmp_path / "資料").resolve())))
    assert desktop.running_instance(1)
    _status(desktop, monkeypatch, quote(str(desktop.ROOT)))
    assert not desktop.running_instance(1)
    monkeypatch.delenv("LIANTAI_DATA")
    assert desktop.running_instance(1)
    _status(desktop, monkeypatch, None)   # 舊版伺服器沒有這個標頭：資料就在程式資料夾
    assert desktop.running_instance(1)


def test_b3_status_reports_the_data_folder(app_module):
    from urllib.parse import unquote

    import pipeline as P

    r = app_module.app.test_client().get("/api/status")
    assert unquote(r.headers["X-Leihu-Data"]) == str(P.DATA.resolve())


def test_b7_falls_back_to_a_port_that_will_be_scanned_again(desktop):
    import socket

    with socket.socket() as s:
        for busy in range(47000, 60000, 7):   # 不用系統隨機給的埠：可能剛好在上限附近
            try:
                s.bind(("127.0.0.1", busy))
                break
            except OSError:
                continue
        s.listen()
        got = desktop.pick_port(busy)
    assert busy < got < busy + desktop.PORT_SCAN


# ---------------------------------------------------------------- B6：程式本體載不進來時安裝要失敗


@pytest.mark.parametrize(("core_ok", "code"), [(False, 1), (True, 0)])
def test_b6_install_fails_only_when_the_program_cannot_load(tmp_path, monkeypatch, core_ok, code):
    import installer

    monkeypatch.setattr(installer, "ROOT", tmp_path)
    monkeypatch.setattr(installer, "DL", tmp_path / "downloads")
    monkeypatch.setattr(installer, "SP", tmp_path / "sp")
    for name, value in (("say", None), ("progress", None), ("stage", None), ("stop_app", None),
                        ("clean_stale", None), ("prefetch_models", None), ("check_gpu_kernels", "cpu"),
                        ("install_torch", True), ("install_packages", True), ("detect_gpu", ("cpu", "")),
                        ("installed_versions", {}), ("verify", False)):
        monkeypatch.setattr(installer, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(installer, "probe", lambda *a: (core_ok, "x"))
    monkeypatch.setattr(installer.sys, "argv", ["installer.py"])
    assert installer.main() == code
    assert (tmp_path / "installed.json").exists() == core_ok


def _locked(monkeypatch, installer, cfg, tries):
    """設定檔前 tries 次讀不到；時間由 sleep 推進。"""
    import time
    from pathlib import Path
    from types import SimpleNamespace

    real, now, left = Path.read_text, [0.0], [tries]

    def read(self, *a, **k):
        if self == cfg and left[0]:
            left[0] -= 1
            raise PermissionError(13, "被鎖住", str(cfg))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(installer, "time", SimpleNamespace(monotonic=lambda: now[0], strftime=time.strftime,
                                                           sleep=lambda s: now.__setitem__(0, now[0] + s)))
    return now


def test_the_installer_waits_for_a_locked_settings_file(tmp_path, monkeypatch):
    """Codex 審查：模型搬到別的磁碟，更新時設定檔剛好被鎖住：不能當成沒搬過，把 1.7 GB 下載到預設位置。"""
    import installer

    cfg = tmp_path / "config.json"
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    assert installer.models_root() == tmp_path / "models"
    for text in ("{壞掉", "[]", '{"models_dir": 3}', '{"models_dir": ""}'):
        cfg.write_text(text, "utf-8")
        assert installer.models_root() == tmp_path / "models", text
    cfg.write_text(json.dumps({"models_dir": str(tmp_path / "ai")}), "utf-8")
    now = _locked(monkeypatch, installer, cfg, 50)
    assert installer.models_root() == tmp_path / "ai" and 9 < now[0] < 11


def test_the_installer_stops_when_the_settings_file_stays_locked(tmp_path, monkeypatch):
    """一直讀不到：先停、寫明原因。繼續的話「程式本體」也載不進來，會當成套件壞掉整批重裝。"""
    import installer

    cfg, said = tmp_path / "config.json", []
    cfg.write_text("{}", "utf-8")
    (tmp_path / "installed.json").write_text('{"version": "1", "torch": "cpu"}', "utf-8")
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    monkeypatch.setattr(installer, "SP", tmp_path / "sp")
    monkeypatch.setattr(installer, "say", lambda m="": said.append(m))
    for name in ("progress", "stage", "stop_app"):
        monkeypatch.setattr(installer, name, lambda *a: None)
    for name in ("clean_stale", "detect_gpu", "install_torch", "pip", "probe"):
        monkeypatch.setattr(installer, name, lambda *a, **k: pytest.fail("不能動到套件"))
    monkeypatch.setattr(installer.sys, "argv", ["installer.py"])
    now = _locked(monkeypatch, installer, cfg, 10 ** 6)
    assert installer.main() == 1 and 59 < now[0] < 62
    assert "設定檔讀不到" in said[-1] and not (tmp_path / "installed.json").exists()   # 沒有完成標記：下次接著安裝


# ---------------------------------------------------------------- 對齊模型：不執行檔案裡夾帶的程式


def test_align_model_loads_weights_only(monkeypatch, tmp_path):
    """模型資料夾可以接用別人的；torch.hub 預設 weights_only=False，惡意 model.pt 一載入就會執行程式。"""
    import sys
    import types

    import mms_align as M

    seen = {}
    model = types.SimpleNamespace(to=lambda d: model, eval=lambda: model)
    bundle = types.SimpleNamespace(get_model=lambda **kw: seen.update(kw) or model, get_dict=lambda star: {})
    monkeypatch.setitem(sys.modules, "torchaudio", types.ModuleType("torchaudio"))
    monkeypatch.setitem(sys.modules, "torchaudio.pipelines", types.SimpleNamespace(MMS_FA=bundle))
    monkeypatch.setattr(M, "_MODEL", {})
    monkeypatch.setenv("TORCH_HOME", "")
    M._load_model(tmp_path, "cpu")
    assert seen == {"with_star": True, "dl_kwargs": {"weights_only": True}}
