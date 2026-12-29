"""review-refactor-dimensions.md 的低嚴重度項目：S5、S7、S8、A6、A7。"""

from __future__ import annotations

import io
import re
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _Resp(io.BytesIO):
    read_upto = 0

    def read(self, n=-1):
        out = super().read(n)
        _Resp.read_upto = max(_Resp.read_upto, self.tell())
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _serve(monkeypatch, body: bytes, seen: list | None = None):
    import urllib.request

    def urlopen(req, timeout=None):
        if seen is not None:
            seen.append(req.full_url)
        return _Resp(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


# ---- S7：線上歌詞的回應有大小上限；酷狗能走 HTTPS 的都走 HTTPS ----

def test_http_json_rejects_oversized_response(app_module, monkeypatch):
    import pipeline as P

    monkeypatch.setattr(_Resp, "read_upto", 0)
    _serve(monkeypatch, b'"' + b"a" * (2 * P.HTTP_JSON_MAX) + b'"')
    with pytest.raises(ValueError, match="太大"):
        P._http_json("https://example.invalid/x")
    assert _Resp.read_upto == P.HTTP_JSON_MAX + 1   # 只讀到超過上限的那一個位元組，不整份讀進記憶體


def test_http_json_reads_response_at_the_limit(app_module, monkeypatch):
    import pipeline as P

    monkeypatch.setattr(_Resp, "read_upto", 0)   # 類別屬性：測完還原，不留給後面的測試
    body = b'"' + b"a" * (P.HTTP_JSON_MAX - 2) + b'"'
    _serve(monkeypatch, body)
    assert len(P._http_json("https://example.invalid/x")) == P.HTTP_JSON_MAX - 2


def test_kugou_lyrics_use_https_where_the_server_supports_it():
    src = (ROOT / "leihu/core/lyrics_search.py").read_text(encoding="utf-8")
    plain = set(re.findall(r'"http://([\w.-]+)/', src))
    # mobilecdn.kugou.com 的 HTTPS 憑證不是發給這個主機名稱的（2026-12 實測），只能留 http
    assert plain == {"mobilecdn.kugou.com"}


def test_kugou_lyric_download_goes_over_https(app_module, monkeypatch):
    import base64

    import pipeline as P

    seen = []

    def http_json(url, headers=None, timeout=8):
        seen.append(url)
        if "krcs" in url:
            return {"candidates": [{"id": 1, "accesskey": "k"}]}
        return {"content": base64.b64encode("[00:01.00]啦".encode()).decode()}

    monkeypatch.setattr(P, "_http_json", http_json)
    P.fetch_lyric_by_id({"id": "kugou:h", "duration": 200})
    assert len(seen) == 2 and all(u.startswith("https://") for u in seen), seen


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


def test_pool_never_starts_more_workers_than_the_limit(monkeypatch):
    """Codex 全面審查：啟動好、還沒登記的那一刻別的工作來要：不能以為還有名額再開一個（顯示卡記憶體會不夠）。啟動失敗的名額要還。"""
    import gpu_worker as G

    class Cv(threading.Condition):
        def __exit__(self, *a):
            super().__exit__(*a)
            time.sleep(0.005)   # 放大每次放開鎖之後的空檔

    class Worker:
        busy, last = True, 0

        def alive(self):
            return True

    pool = G.Pool(cpu=True, notorch=True)
    pool.cv, spawns = Cv(), []

    def spawn():
        spawns.append(1)
        time.sleep(0.01)
        if len(spawns) == 1:
            raise RuntimeError("開不起來")
        return Worker()

    monkeypatch.setattr(pool, "_start", lambda: None)
    monkeypatch.setattr(pool, "_spawn", spawn)
    with pytest.raises(RuntimeError):
        pool._acquire()
    ts = [threading.Thread(target=pool._acquire, daemon=True) for _ in range(40)]
    for t in ts:
        t.start()
        time.sleep(0.002)
    time.sleep(0.2)
    got = (len(pool.workers), pool.starting)
    Worker.busy = property(lambda s: False, lambda s, v: None)   # 都空出來：讓還在等的執行緒結束
    for t in ts:
        t.join(5)
    assert got == (G.MAX_WORKERS, 0) and not any(t.is_alive() for t in ts)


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


def test_ytdlp_upgrade_can_be_cancelled_without_killing_pip(app_module, monkeypatch):
    """按了停止不用等 pip（最長 5 分鐘）；pip 自己裝完，下一首接著等同一個，不同時跑兩個。"""
    import subprocess
    import threading

    import pipeline as P

    runs, go = [], threading.Event()
    monkeypatch.setattr(P, "NO_BACKGROUND", False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: (runs.append(cmd), go.wait(10)))

    def stop(*a):
        raise P.JobDeferred()

    try:
        with pytest.raises(P.JobDeferred):
            P._upgrade_ytdlp(stop)
        P._upgrade_ytdlp(lambda *a: go.set())
    finally:
        go.set()
    assert len(runs) == 1


def test_reading_packages_are_wheels_only(app_module, monkeypatch):
    """拼音套件、日文讀音字典：同樣只裝 wheel，不執行原始碼套件的建置腳本。"""
    import subprocess
    import types

    import mms_align
    import pipeline as P

    runs = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: runs.append(cmd) or types.SimpleNamespace(returncode=1, stdout="", stderr="x"))
    monkeypatch.setitem(sys.modules, "pypinyin", None)   # 還沒安裝
    with pytest.raises(RuntimeError, match="pypinyin"):
        mms_align.ensure_pypinyin()
    monkeypatch.setattr(P, "NO_BACKGROUND", False)
    monkeypatch.setattr(P, "kana_ready", lambda: False)
    monkeypatch.setattr(P, "KANA", {"state": "", "error": ""})
    P.start_kana_install()
    for _ in range(100):
        if P.KANA["state"] == "error":
            break
        time.sleep(0.05)
    assert len(runs) == 2 and all("--only-binary=:all:" in cmd for cmd in runs)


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
    jobs.forget_touched()   # 換了歌曲庫：之前取消的不算，還在排隊、處理中的照算，之後取消的也算
    assert jobs.touched_songs() == {"s1", "s2", "s3"}
    add("w", "s7", "cancelled")
    assert jobs.touched_songs() == {"s1", "s2", "s3", "s7"}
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


def test_compact_skips_songs_with_key_changes(web_q, app_module, monkeypatch):
    import pipeline as P

    common, add = web_q
    seen = {}
    monkeypatch.setattr(P, "compact_library", lambda report, busy, before: seen.update(busy=busy))
    assert app_module.app.test_client().post("/api/storage/compact", json={"reduce_stems": True}).status_code == 200
    (_, fn), = common.jobs.pending
    fn(lambda *a: None)
    add(common.vjobs, "v", "s1", "queued", kind="variant")
    add(common.jobs, "p", "s2", "queued")
    add(common.vjobs, "w", "s3", "running", kind="variant", cancel=True)   # 按了停止、還在讀寫分軌
    assert [seen["busy"](s) for s in ("s1", "s2", "s3")] == [True, False, True]   # 看的是 KEY 轉換的佇列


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


def test_hand_written_whisper_model_does_not_block_the_settings_page(cfg_client, monkeypatch):
    """設定檔手動填了清單外的模型：設定頁原樣送回來，別的修改照樣存得進去。"""
    import pipeline as P

    client, saved = cfg_client
    old = P.load_config()
    monkeypatch.setattr(P, "load_config", lambda: {**old, "whisper_model": "distil-large-v3"})
    r = client.post("/api/config", json={"whisper_model": "distil-large-v3", "low_memory": True})
    assert r.status_code == 200 and saved[-1]["whisper_model"] == "distil-large-v3" and saved[-1]["low_memory"] is True
    assert client.post("/api/config", json={"whisper_model": "distil-large-v2"}).status_code == 400


def test_settings_the_page_does_not_send_are_kept(cfg_client, monkeypatch):
    """設定頁沒有標準品質的模型名稱，存檔時不送：設定檔裡的要留著。"""
    import pipeline as P

    client, saved = cfg_client
    mine = {"separation_model": "my_sep.ckpt", "karaoke_model": "my_kara.ckpt"}
    old = P.load_config()
    monkeypatch.setattr(P, "load_config", lambda: {**old, **mine, "vocal_quality": "standard"})
    assert client.post("/api/config", json={"vocal_quality": "auto", "low_memory": True}).status_code == 200
    assert {k: saved[-1][k] for k in (*mine, "vocal_quality")} == {**mine, "vocal_quality": "auto"}


@pytest.mark.parametrize("value", ["openai/whisper-large-v3", "C:/models/evil", "../x", 3, None, ["small"]])
def test_whisper_model_outside_the_list_is_rejected(cfg_client, value):
    client, saved = cfg_client
    r = client.post("/api/config", json={"whisper_model": value})
    assert r.status_code == 400 and "歌詞辨識模型" in r.get_json()["error"] and saved == []


def test_streaming_apps_must_be_a_list_of_names(cfg_client):
    client, saved = cfg_client
    ok = ["obs64.exe", "VTube Studio.exe"]
    assert client.post("/api/config", json={"streaming_apps": ok}).status_code == 200
    assert saved[-1]["streaming_apps"] == ok
    for bad in ("obs64.exe", [1], [None], [""], ["x" * 261], ["a.exe"] * 101, {"a": 1}):
        r = client.post("/api/config", json={"streaming_apps": bad})
        assert r.status_code == 400 and "直播軟體" in r.get_json()["error"], bad
    assert len(saved) == 1


# ---- S2：大模型檔（.ckpt、.onnx）每次執行第一次用之前核對 SHA-256，不只看大小 ----

@pytest.fixture
def big_model(app_module, monkeypatch):
    import hashlib

    import pipeline as P

    good = bytes(range(256)) * 4097   # 大於 1 MB：原本只看大小
    name = "s2test.ckpt"
    monkeypatch.setitem(P.MODEL_FILES, name, (len(good), hashlib.sha256(good).hexdigest(), ["https://example.invalid/m"]))
    monkeypatch.setattr(P, "ensure_model_data", lambda: None)
    monkeypatch.setattr(P, "_VERIFIED", {})
    p = P.MODELS / "uvr" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    fetched, hashed = [], []
    real_sha = P._sha256
    monkeypatch.setattr(P, "_sha256", lambda path: hashed.append(path) or real_sha(path))

    def fetch_file(urls, dst, size=None, sha256=None, progress=None, conns=4):
        fetched.append(dst)
        dst.write_bytes(good)

    monkeypatch.setattr(P, "fetch_file", fetch_file)
    yield P, name, p, good, fetched, hashed
    p.unlink(missing_ok=True)


def test_same_size_wrong_model_is_replaced(big_model):
    """接用別人的資料夾、手動複製來的：大小一樣但內容不同（垃圾權重、舊版 torch 下的惡意 pickle）要重新下載。"""
    P, name, p, good, fetched, _ = big_model
    p.write_bytes(b"\0" * len(good))
    P.ensure_model(name)
    assert fetched == [p] and p.read_bytes() == good


def test_good_model_is_hashed_once_per_run(big_model):
    import os

    P, name, p, good, fetched, hashed = big_model
    p.write_bytes(good)
    P.ensure_model(name)
    P.ensure_model(name)
    assert fetched == [] and len(hashed) == 1   # 第二次不再算（900 MB 約 2 秒）
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))   # 檔案換過（修改時間變了）：再核對一次
    P.ensure_model(name)
    assert len(hashed) == 2


def test_model_swapped_keeping_size_and_mtime_is_hashed_again(big_model):
    """b3999f7..54eba45 Codex 全面審查：換成同大小的另一個檔案、修改時間也照舊（複製工具保留時間），
    不能沿用上一個檔案的核對結果。"""
    import os

    P, name, p, good, fetched, hashed = big_model
    p.write_bytes(good)
    P.ensure_model(name)
    st = p.stat()
    other = p.with_name(p.name + ".other")
    other.write_bytes(b"\0" * len(good))
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, p)
    assert (p.stat().st_size, p.stat().st_mtime_ns) == (st.st_size, st.st_mtime_ns)
    P.ensure_model(name)
    assert len(hashed) == 2 and fetched == [p] and p.read_bytes() == good


def test_freshly_downloaded_model_is_not_hashed_again(big_model):
    P, name, p, _good, fetched, hashed = big_model
    P.ensure_model(name)   # 沒有檔案：下載（fetch_file 下載完已經核對過）
    P.ensure_model(name)
    assert fetched == [p] and hashed == []


def test_model_on_a_filesystem_without_file_ids_is_hashed_every_time(big_model, monkeypatch):
    """Codex 再審：st_ino 是 0（檔案系統給不出識別）時認不出換過的檔案，不沿用核對結果。"""
    import pathlib
    import types

    P, name, p, good, fetched, hashed = big_model
    p.write_bytes(good)
    real = pathlib.Path.stat

    def stat(self, *a, **k):
        st = real(self, *a, **k)
        if self != p:
            return st
        return types.SimpleNamespace(st_size=st.st_size, st_mtime_ns=st.st_mtime_ns, st_dev=st.st_dev, st_ino=0,
                                     st_mode=st.st_mode)

    monkeypatch.setattr(pathlib.Path, "stat", stat)
    P.ensure_model(name)
    P.ensure_model(name)
    assert fetched == [] and len(hashed) == 2 and P._VERIFIED == {}
