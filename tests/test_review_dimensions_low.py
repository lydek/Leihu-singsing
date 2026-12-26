"""review-refactor-dimensions.md 的低嚴重度項目：S5、S7、S8、A6、A7。"""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ---- S8：子程式連回主程式用的 authkey 不放在命令列（同一使用者的其他程式讀得到命令列） ----

def test_worker_authkey_is_not_on_the_command_line(app_module, monkeypatch):
    import subprocess

    import gpu_worker as G

    cmds = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, args, *a, **k):
            cmds.append(args)
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    from multiprocessing.connection import Listener

    pool = G.Pool(cpu=True, notorch=True)   # 不載 torch，開得快
    # 不呼叫 pool._start()：它開的接線、回收執行緒不會結束，還會登記 atexit；這裡只接這一個子程式報到
    pool.listener = Listener(authkey=pool.authkey)
    accept = threading.Thread(target=lambda: pool._hello(pool.listener.accept()), daemon=True)
    accept.start()
    try:
        w = pool._spawn()   # 真的開一個子程式：authkey 從標準輸入傳過去，它要連得回來
        try:
            assert w.alive()
        finally:
            w.kill()
    finally:
        pool.listener.close()
    accept.join(5)
    assert not accept.is_alive()
    spawns = [c for c in cmds if c[1:2] == ["-c"]]   # 結束子程式時還會開 taskkill
    assert len(spawns) == 1
    line = subprocess.list2cmdline(spawns[0])
    assert "gpu_worker.serve(" in line   # tests/numeric/sandbox.py 靠這串字找出子程式的命令
    assert pool.authkey.hex() not in line


# ---- S5：下載失敗時自動更新 yt-dlp：只裝 wheel、不連帶裝其他套件 ----

def test_ytdlp_upgrade_installs_only_the_wheel(app_module, monkeypatch):
    import subprocess

    import pipeline as P

    runs = []
    monkeypatch.setattr(P, "NO_BACKGROUND", False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: runs.append(cmd))
    P._upgrade_ytdlp()
    (cmd,) = runs
    assert cmd[1:6] == ["-m", "pip", "install", "-U", "yt-dlp"]
    assert "--only-binary=:all:" in cmd   # 不下載原始碼套件、不執行建置腳本
    assert "--no-deps" in cmd   # 不連帶更新其他套件（yt-dlp 本身沒有必要的相依套件）


# ---- A6、A7：web 層不直接讀佇列的內部欄位；「這首歌有工作」的幾種意思各有名字 ----

@pytest.fixture
def q(app_module):
    import pipeline as P

    jobs = P.Jobs()   # 測試環境不開工作執行緒（NO_JOBS），排進去的都停在排隊
    st = jobs.state

    def add(jid, song, status, kind="process", **extra):
        st[jid] = {"id": jid, "song": song, "status": status, "kind": kind, "label": "", "created": 1, **extra}
        if status == "running":
            jobs.running[jid] = None
        elif status == "queued":
            jobs.pending.append((jid, None))
    return jobs, add


def test_song_queued_or_running(q):
    jobs, add = q
    add("a", "s1", "running", kind="variant")
    add("b", "s2", "queued")
    add("c", "s3", "running", cancel=True)   # 按了停止、還在收尾
    add("d", "s4", "done")
    add("e", "s5", "cancelled")
    assert [jobs.song_queued_or_running(s) for s in ("s1", "s2", "s3", "s4", "s5")] == [True, True, True, False, False]
    assert not jobs.song_queued_or_running("s1", kind="process") and jobs.song_queued_or_running("s2", kind="process")
    assert not jobs.song_queued_or_running("s3", skip_cancelling=True)


def test_touched_songs_and_order(q):
    jobs, add = q
    add("r", "s1", "running")
    add("p1", "s2", "queued")
    add("p2", "s3", "queued")
    add("x", "s4", "cancelled")
    add("y", "s5", "done")
    add("z", "s6", "done", cancel=True)
    assert jobs.touched_songs() == {"s1", "s2", "s3", "s4", "s6"}
    assert [j["id"] for j in jobs.in_order()] == ["r", "p1", "p2"]
    jobs.in_order()[0]["status"] = "改了"   # 回傳複本，改了不影響佇列
    assert jobs.state["r"]["status"] == "running"
    assert jobs.any_running()
    jobs.running.clear()
    assert not jobs.any_running()


def test_web_layer_does_not_read_queue_internals():
    """A6：web 層只用 Jobs 的方法；拿 lock 做跨佇列互斥（刪除歌曲）是刻意的，不算。"""
    hits = []
    for p in (ROOT / "leihu" / "web").glob("*.py"):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\b(?:jobs|vjobs)\.(?:state|running|pending)\b", line):
                hits.append(f"{p.name}:{n}: {line.strip()}")
    assert hits == []


@pytest.fixture
def web_q(app_module, monkeypatch):
    """web 層用的兩條佇列，換成空的；add(佇列, id, 歌, 狀態) 直接放一個工作進去。"""
    from leihu.web import common

    for qq in (common.jobs, common.vjobs):
        for name, empty in (("state", {}), ("pending", []), ("running", {}), ("_on_cancel", {})):
            monkeypatch.setattr(qq, name, empty)

    def add(qq, jid, song, status, kind="process", **extra):
        qq.state[jid] = {"id": jid, "song": song, "status": status, "kind": kind, "label": "", "created": 1, **extra}
        if status == "running":
            qq.running[jid] = "post"
        elif status == "queued":
            qq.pending.append((jid, None))
    return common, add


def test_background_busy_counts_only_live_process_jobs(web_q):
    from leihu.web import background

    common, add = web_q
    add(common.jobs, "a", "s1", "running", cancel=True)   # 按了停止、還在收尾：可以再排
    add(common.jobs, "b", "s2", "running", kind="variant")
    add(common.jobs, "c", "s3", "queued")
    assert [background._busy(s) for s in ("s1", "s2", "s3")] == [False, False, True]


def test_downloading_looks_at_the_main_queue(web_q):
    common, add = web_q
    add(common.jobs, "a", "s1", "queued", kind="process")
    add(common.vjobs, "b", "s2", "queued", kind="variant")
    assert (common._downloading("s1"), common._downloading("s2")) == (True, False)


def test_unfinished_scan_skips_touched_songs(web_q, monkeypatch):
    import pipeline as P
    from leihu.web import background

    common, add = web_q
    add(common.jobs, "x", "s1", "cancelled")   # 這次開程式按過停止
    monkeypatch.setattr(P, "list_songs", lambda: [{"id": s, "steps": {"import": True}, "created": 1} for s in ("s1", "s2")])
    queued = []
    monkeypatch.setattr(background, "submit_unfinished", lambda sid, steps, label: queued.append(sid))
    monkeypatch.setattr(background, "resume_steps", lambda s: ["separate"])
    assert background._unfinished_scan_now(set()) == 1 and queued == ["s2"]


def test_adopt_refused_while_a_job_runs(web_q, app_module):
    common, add = web_q
    add(common.jobs, "r", "s1", "running")
    r = app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"})
    assert r.status_code == 400 and "還有工作在處理" in r.get_json()["error"]


def test_adopt_refused_when_a_job_starts_just_before_freezing(web_q, app_module, monkeypatch):
    """第一道檢查之後、凍結之前剛好開始的工作：凍結後的第二道檢查要擋下，不能接用。"""
    import pipeline as P

    common, add = web_q
    real_freeze, adopted = common.jobs.freeze, []

    def freeze(on):
        if on:
            add(common.jobs, "late", "s1", "running")
        real_freeze(on)

    monkeypatch.setattr(common.jobs, "freeze", freeze)
    monkeypatch.setattr(P, "adopt_storage", lambda path: adopted.append(path) or {})
    r = app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"})
    assert r.status_code == 400 and "還有工作在處理" in r.get_json()["error"]
    assert adopted == [] and not common.jobs.frozen   # 沒有接用，佇列也解凍了


# ---- S6：設定 API 收到的歌詞辨識模型、直播軟體清單要先檢查 ----

@pytest.fixture
def cfg_client(app_module, monkeypatch):
    import pipeline as P

    saved = []
    monkeypatch.setattr(P, "save_config", lambda cfg: saved.append(dict(cfg)))
    return app_module.app.test_client(), saved


@pytest.mark.parametrize("value", ["large-v3-turbo", "large-v3", "medium", "small", ""])
def test_whisper_model_from_the_settings_page_is_accepted(cfg_client, value):
    client, saved = cfg_client
    assert client.post("/api/config", json={"whisper_model": value}).status_code == 200
    assert saved[-1]["whisper_model"] == value   # 空字串：設定檔裡手動填了別的，下拉選單對不到時送出的值（照舊用預設）
