"""2.3.5.1 審查問題修完後，Codex 第一輪審查找到的漏洞。標題是原問題編號。"""

from __future__ import annotations

import io
import json
import re
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SID = "codexreview1"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    for name, v in (("mix", 0.3), ("lead", 0.11), ("back", 0.12), ("inst", 0.13)):
        P.save_stem(d, name, np.full((2, N), v, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def queues(monkeypatch, app_module):
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    return common.jobs


# ---------------------------------------------------------------- N1：歌詞檔和來源要一起寫


@pytest.mark.parametrize("route", ["put", "use"])
def test_n1_lyrics_file_is_written_under_the_meta_lock(song, app_module, route):
    """辨識完成時拿著 _META_LOCK 讀來源和歌詞：手動版本不能在鎖外先寫檔，否則照舊來源判定、被蓋掉。"""
    import pipeline as P

    (song / "lyrics.lrc").write_text("old", "utf-8")
    (song / "lyrics_auto.lrc").write_text("[00:01.00]auto", "utf-8")
    client = app_module.app.test_client()
    send = {"put": lambda: client.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]new"}),
            "use": lambda: client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "auto"})}[route]
    with P._META_LOCK:
        t = threading.Thread(target=send)
        t.start()
        t.join(0.5)
        assert (song / "lyrics.lrc").read_text("utf-8") == "old"
    t.join(10)
    assert (song / "lyrics.lrc").read_text("utf-8") != "old"


# ---------------------------------------------------------------- F1：分軌寫到一半失敗


def test_f1_stems_are_replaced_together(song, monkeypatch):
    import soundfile as sf

    import pipeline as P

    def separate(model, inp, tmp, *a, **k):
        out = []
        for kind in ("Vocals", "Instrumental"):
            p = tmp / f"{model}_({kind}).wav"
            sf.write(str(p), np.full((N, 2), 0.5, np.float32), P.SR)
            out.append(p)
        return out

    real = P.write_wav

    def write_wav(path, *a, **k):
        if Path(path).name.startswith("back"):
            raise OSError(28, "No space left on device")
        return real(path, *a, **k)

    for name, value in (("_separate", separate), ("ensure_model", lambda *a, **k: None),
                        ("vocal_model", lambda cfg: "v.onnx"), ("karaoke_model", lambda cfg: "k.onnx"),
                        ("_autocast_ok", lambda: True), ("write_wav", write_wav)):
        monkeypatch.setattr(P, name, value)
    with pytest.raises(OSError):
        P.separate_uvr(song, {}, lambda *a: None)
    lead, _ = sf.read(str(P.stem_path(song, "lead")), dtype="float32")
    assert abs(float(lead.mean()) - 0.11) < 0.01


# ---------------------------------------------------------------- R2：取消啟動留下的 hello


def test_r2_new_worker_never_takes_a_stale_connection(app_module, monkeypatch):
    import types

    import gpu_worker as G

    class Proc:
        pid, returncode, _handle = 999999, None, 0
        stdin = io.BytesIO()   # S8：authkey 從標準輸入傳

        def poll(self):
            return None

        def kill(self):
            pass

    pool = G.Pool()
    pool.listener = types.SimpleNamespace(address="addr")
    pool.starting = 1
    pool.hello["stale"] = (123, object())   # 上一次取消的子程序已經報到
    monkeypatch.setattr(G.CURRENT, "check", None, raising=False)
    monkeypatch.setattr(G.subprocess, "Popen", lambda *a, **k: Proc())
    monkeypatch.setattr(G, "_bind_to_job", lambda p: None)
    monkeypatch.setattr(G, "_kill_tree", lambda p: None)
    monkeypatch.setattr(G, "SPAWN_TIMEOUT", 0.6)
    with pytest.raises(G.WorkerFailed, match="逾時"):
        pool._spawn()


# ---------------------------------------------------------------- B4、N4


def test_b4_requeue_reads_and_writes_under_one_lock(song, monkeypatch):
    import pipeline as P

    P.update_meta(song, source_url="https://www.youtube.com/watch?v=x", dl_state="queued", steps={})
    held = []
    real = P.set_dl_state
    monkeypatch.setattr(P, "set_dl_state", lambda d, s: held.append(P._META_LOCK._is_owned()) or real(d, s))
    monkeypatch.setattr(P, "step_youtube", lambda *a: None)
    monkeypatch.setitem(P.YT_PAUSE, "on", False)
    assert P.prefetch_youtube(SID) is True
    assert held == [True]


def test_prefetch_stops_for_the_installer(song, monkeypatch):
    """預先下載可能要好幾分鐘：要安裝更新時停下來（維持排隊），更新才不會一直等到逾時。"""
    import pipeline as P

    P.update_meta(song, source_url="https://www.youtube.com/watch?v=x", dl_state="queued", steps={})
    monkeypatch.setitem(P.YT_PAUSE, "on", False)
    monkeypatch.setitem(P.STORAGE, "closing", False)
    started = []

    def download(d, url, report):
        started.append(1)
        report("下載中", 0.1)
        P.STORAGE["closing"] = True
        report("下載中", 0.2)
        pytest.fail("沒有停下來")

    monkeypatch.setattr(P, "step_youtube", download)
    P.prefetch_youtube(SID)
    assert P.read_meta(song)["dl_state"] == "queued"
    assert not P.prefetch_youtube(SID) and started == [1]   # 也不會再開始


def test_n4_lead_fix_stops_blocking_key_changes_before_pitch(song, monkeypatch):
    import pipeline as P

    seen = []
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: seen.append("fix") or 1.0)
    monkeypatch.setattr(P, "step_pitch", lambda *a: seen.append("pitch"))

    def report(*a):
        pass
    report.stems_done = lambda: seen.append("done")
    P.lead_fix_job(SID)(report)
    assert seen == ["fix", "done", "pitch"]


# ---------------------------------------------------------------- L1：取消、失敗的匯出要放掉檔名


@pytest.mark.parametrize("how", ["cancel", "fail"])
def test_l1_name_is_released_when_export_does_not_happen(song, queues, app_module, monkeypatch, how):
    import pipeline as P

    for stem in P.STEMS:
        P.save_stem(song, stem, np.zeros((2, N), np.float32))
    monkeypatch.setattr(P, "RESERVED_EXPORTS", set())
    client = app_module.app.test_client()
    r = client.post(f"/api/songs/{SID}/mixdown", json={"vol": {}}).get_json()
    assert len(P.RESERVED_EXPORTS) == 1
    if how == "cancel":
        assert queues.cancel(r["job"])
    else:
        monkeypatch.setattr(P, "variant_ready", lambda *a: False)
        _, fn = queues.pending[0]
        with pytest.raises(P.UserError):
            fn(lambda *a: None)
    assert P.RESERVED_EXPORTS == set()  # noqa: SIM300  RESERVED_EXPORTS 是大寫命名的可變集合，不是常數


# ---------------------------------------------------------------- B7：埠號上限


def test_b7_port_scan_stops_at_65535(monkeypatch, app_module):
    import desktop

    tried = []

    class Sock:
        def bind(self, addr):
            tried.append(addr[1])
            if addr[1]:
                raise OSError("busy")

        def getsockname(self):
            return ("127.0.0.1", 50000)

        def close(self):
            pass

    monkeypatch.setattr(desktop.socket, "socket", Sock)
    assert desktop.pick_port(65534) == 50000
    assert tried == [65534, 65535, 0]


@pytest.mark.parametrize(("files", "asks"), [
    ((), ""),   # 從原始碼執行
    (("uninstall.exe", "installed.json"), ""),
    (("uninstall.exe",), "修復與更新"),   # 正在更新、上次沒裝完
    (("uninstall.exe", "installed.json", ".copying"), "重新下載安裝檔"),   # 程式檔放到一半
])
def test_opening_the_app_during_an_update_asks_first(monkeypatch, tmp_path, app_module, files, asks):
    """更新還在跑就點桌面圖示：元件不齊，排隊的新歌會被分成聲像分離。先問，按「否」不開。"""
    import ctypes

    import desktop

    said = []
    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", lambda _w, msg, *_a: said.append(msg) or 7)   # IDNO
    for f in files:
        (tmp_path / f).write_text("", "utf-8")
    assert desktop.open_anyway() == (not asks)
    assert len(said) == bool(asks) and asks in "".join(said)
    monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", lambda *_a: 6)   # IDYES
    assert desktop.open_anyway()


@pytest.mark.parametrize(("done", "opens"), [('{"version": "2.4.5.1"}', True), ('{"version": "2.4.4.2"}', False), ("[]", True)])
def test_new_program_files_with_the_old_packages_ask_first(monkeypatch, tmp_path, app_module, done, opens):
    """程式檔換好了、套件還沒開始裝就中斷：installed.json 記的還是舊版。讀不懂的不要每次都問。"""
    import ctypes

    import desktop

    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", lambda *_a: 7)   # IDNO
    for f, text in (("uninstall.exe", ""), ("VERSION", "2.4.5.1\n"), ("installed.json", done)):
        (tmp_path / f).write_text(text, "utf-8")
    assert desktop.open_anyway() == opens


# ---------------------------------------------------------------- 第 2 輪


def test_n1_saving_the_same_manual_text_again_is_still_protected(song, monkeypatch, app_module):
    import gpu_worker as G
    import pipeline as P

    mine = "[00:01.00]和原本一樣"
    (song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(song, lyrics_source="manual")

    def call(*a, **k):
        r = app_module.app.test_client().put(f"/api/songs/{SID}/lyrics", json={"lrc": mine})
        assert r.status_code == 200
        return {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [], "lang": "zh",
                "lang_note": "", "language": "zh"}

    monkeypatch.setattr(G, "call", call)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine


def test_b4_pause_of_a_real_download_keeps_a_later_cancel(song, monkeypatch, app_module):
    """讓位途中按了停止（停止的路由已寫好取消狀態）：收尾不能改回排隊。"""
    import pipeline as P

    P.update_meta(song, source_url="https://www.youtube.com/watch?v=x", dl_state="queued", steps={})

    def step_youtube(d, url, report):
        raise P.JobDeferred("paused")

    def cancel_requested():
        P.set_dl_state(song, "cancelled")   # 判定完、寫回前使用者按了停止
        return False

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    monkeypatch.setattr(P, "_cancel_requested", cancel_requested)
    with pytest.raises(P.JobDeferred):
        P.youtube_job(SID, "u")(lambda *a: None)
    meta = json.loads((song / "meta.json").read_text("utf-8"))
    assert (meta["dl_state"], meta.get("dl_cancelled")) == ("cancelled", True)


def test_l1_deleting_the_song_releases_its_export_name(song, queues, app_module, monkeypatch):
    import pipeline as P

    for stem in P.STEMS:
        P.save_stem(song, stem, np.zeros((2, N), np.float32))
    monkeypatch.setattr(P, "RESERVED_EXPORTS", set())
    client = app_module.app.test_client()
    assert client.post(f"/api/songs/{SID}/mixdown", json={"vol": {}}).status_code == 200
    assert client.delete(f"/api/songs/{SID}").status_code == 200
    assert P.RESERVED_EXPORTS == set()  # noqa: SIM300  RESERVED_EXPORTS 是大寫命名的可變集合，不是常數


def test_n2_queued_song_jobs_do_not_follow_into_another_library(queues, monkeypatch, app_module, tmp_path):
    import pipeline as P

    reprocess = queues.submit("process", SID, lambda r: None, label="all")
    other = queues.submit("kana", "", lambda r: None)
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(tmp_path)})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert (queues.state[reprocess]["status"], queues.state[other]["status"]) == ("cancelled", "queued")


def test_n2_adopting_the_same_library_keeps_the_queue(queues, monkeypatch, app_module):
    import pipeline as P

    reprocess = queues.submit("process", SID, lambda r: None, label="all")
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(P.LIB)})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert queues.state[reprocess]["status"] == "queued"


# ---------------------------------------------------------------- 第 3 輪


def _recognition(monkeypatch, P, during=lambda: None):
    import gpu_worker as G

    def call(*a, **k):
        during()
        return {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [], "lang": "zh",
                "lang_note": "", "language": "zh"}

    monkeypatch.setattr(G, "call", call)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})


def test_n1_clearing_lyrics_during_recognition_is_kept(song, monkeypatch, app_module):
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]舊的", "utf-8")
    client = app_module.app.test_client()
    _recognition(monkeypatch, P, lambda: client.put(f"/api/songs/{SID}/lyrics", json={"lrc": ""}))
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == ""


def test_fixing_the_old_recognition_does_not_overwrite_the_new_one(song, monkeypatch, app_module):
    """辨識快做完時開這首歌：開歌會修正上一次的辨識結果再寫回，不能蓋掉剛辨識好的。"""
    import pipeline as P

    auto, reading, wrote, ts = song / "lyrics_auto.lrc", threading.Event(), threading.Event(), []
    auto.write_text("[00:01.00]上一次的", "utf-8")

    def fix(text):
        reading.set()
        wrote.wait(0.5)
        return text + "（修正過）"

    def opened():
        ts.append(threading.Thread(target=P.rewrite_text, args=(auto, fix)))
        ts[0].start()
        reading.wait(5)

    real = P.atomic_write_text
    _recognition(monkeypatch, P, opened)
    monkeypatch.setattr(P, "atomic_write_text", lambda p, text, **k: (real(p, text, **k), p == auto and "上一次" not in text and wrote.set())[0])
    P.step_lyrics(song, {}, lambda *a: None)
    ts[0].join(10)
    assert "上一次" not in auto.read_text("utf-8")


def test_n1_job_restored_after_restart_keeps_manual_lyrics(song, queues, monkeypatch, app_module):
    """重開後不知道手動歌詞是不是排入之後存的：一律保留（辨識結果另存，可以切換）。"""
    import pipeline as P
    from leihu.web import background as B

    mine = "[00:01.00]重開前改的"
    (song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(song, lyrics_source="manual", steps={"import": True, "lyrics": True})
    monkeypatch.setattr(B, "QUEUE_FILE", song / "queue.json")
    monkeypatch.setattr(B, "_QUEUE_READY", threading.Event())
    (song / "queue.json").write_text(json.dumps([{"song": SID, "label": "lyrics"}]), "utf-8")
    B.restore_queue()
    _recognition(monkeypatch, P)
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: None)
    _, fn = queues.pending[0]
    fn(lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == mine
    assert "辨識" in (song / "lyrics_auto.lrc").read_text("utf-8")


def test_n2_cancelled_jobs_leave_the_saved_queue_at_once(song, queues, monkeypatch, app_module, tmp_path):
    """背景每 3 秒才存一次佇列：換庫後馬上關掉，舊工作不能從 queue.json 在新庫復活。"""
    import pipeline as P
    from leihu.web import background as B

    ready = threading.Event()
    ready.set()
    monkeypatch.setattr(B, "QUEUE_FILE", tmp_path / "queue.json")
    monkeypatch.setattr(B, "_QUEUE_READY", ready)
    queues.submit("process", SID, lambda r: None, label="all")
    B.save_queue()
    assert json.loads(B.QUEUE_FILE.read_text("utf-8")) == [{"song": SID, "label": "all"}]
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(tmp_path)})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert json.loads(B.QUEUE_FILE.read_text("utf-8")) == []


def test_b4_switching_library_cancels_the_old_downloads_on_disk(song, queues, monkeypatch, app_module, tmp_path):
    import pipeline as P

    P.update_meta(song, source_url="https://www.youtube.com/watch?v=x", dl_state="queued", steps={})
    queues.submit("process", SID, lambda r: None, label="youtube")
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(tmp_path)})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    meta = json.loads((song / "meta.json").read_text("utf-8"))
    assert (meta["dl_state"], meta.get("dl_cancelled")) == ("cancelled", True)


# ---------------------------------------------------------------- L6、L7


def test_l6_uninstaller_never_deletes_the_whole_install_folder():
    nsi = "\n".join((ROOT / "installer" / f).read_text("utf-8") for f in ("leihu.nsi", "fork.nsh"))
    assert 'RMDir /r "$INSTDIR"' not in nsi
    # T12：上面只擋一種寫法（不加引號、/REBOOTOK、結尾反斜線、變數、..都繞得過）。每一個遞迴刪除的目標
    # 都要是安裝資料夾底下一層、寫死名字的子資料夾；安裝資料夾可能是手動選的、裡面有別的東西
    assert _unsafe_rmdirs(nsi) == []
    # RMDir /r 會順著連結刪到別的資料夾：都用 RemoveDir，rd /s 只在它裡面
    assert not re.findall(r"(?im)^\s*RMDir\b.*/r\b", nsi) and nsi.count("rd /s") == 1
    code = re.search(r"(?s)!macro RemoveCode DIR\n.*?!macroend", nsi)[0]
    assert code.count('!insertmacro RemoveDir "${DIR}"') == 1   # RemoveCode 裡用 RemoveDir 刪自己的那個；別的地方不能用變數
    names = re.findall(r"!insertmacro Remove(?:Dir|Code) (.+)", nsi.replace(code, ""))
    assert len(names) >= 10 and all(re.fullmatch(r'"\.?\w+"', n) for n in names), names   # 空的或 .. 會刪掉整個安裝資料夾
    # RemoveIdentity 的名稱是空的話會刪掉開始功能表的捷徑：只能是寫死的這兩個
    assert re.findall(r"!insertmacro RemoveIdentity (.+)", nsi) == ['"雷虎練唱台" "LeihuLiantai"', '"${APPNAME}" "${INSTNAME}"']


def _unsafe_rmdirs(nsi: str) -> list[str]:
    """NSIS 的指令與旗標不分大小寫，旗標順序不固定（RMDir [/r] [/REBOOTOK] 目錄）；; 和 # 開頭是註解。"""
    bad = []
    for line in nsi.splitlines():
        m = re.match(r"\s*RMDir((?:\s+/\w+)*)\s+(.+?)\s*$", line, re.I)
        if not m or "/r" not in m.group(1).lower().split():
            continue
        target = m.group(2).strip('"')
        sub = re.fullmatch(r"\$INSTDIR\\([\w.\-]+)", target)
        if not (sub and sub.group(1).strip(".")):
            bad.append(line.strip())
    return bad


@pytest.mark.parametrize("line", [
    'RMDir /r "$INSTDIR"', "RMDir /r $INSTDIR", 'rmdir /R "$INSTDIR"', 'RMDir /REBOOTOK /r "$INSTDIR"',
    'RMDir /r "$INSTDIR\\"', 'RMDir /r "$INSTDIR\\.."', 'RMDir /r "$INSTDIR\\library\\.."', 'RMDir /r "$0"',
    'RMDir /r "$INSTDIR\\*"', 'RMDir /r "$DESKTOP"',
])
def test_l6_checker_catches_other_ways_to_delete_the_install_folder(line):
    assert _unsafe_rmdirs(f'Section "Uninstall"\n  {line}\nSectionEnd\n') == [line]
    assert _unsafe_rmdirs('  RMDir /r "$INSTDIR\\library"\n  RMDir "$INSTDIR"\n  ; RMDir /r "$INSTDIR"\n') == []


def test_l7_python_is_unzipped_into_a_new_folder_with_brackets(tmp_path):
    """首次安裝時 python 資料夾還不存在：Expand-Archive 會把跳脫用的反引號留在建出來的資料夾名稱裡。"""
    import os
    import subprocess
    import zipfile

    with zipfile.ZipFile(tmp_path / "z.zip", "w") as z:
        z.writestr("python.exe", "x")
        z.writestr("Lib/sub/a.txt", "a")
    (tmp_path / "bad.zip").write_bytes(b"PK broken")
    dest = tmp_path / "Apps [v2]" / "python"
    code = (
        "$ErrorActionPreference = 'Stop'\n"
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:PS1, [ref]$null, [ref]$null)\n"
        "$f = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        "-and $n.Name -eq 'Expand-Python' }, $true)\n"
        "Invoke-Expression $f.Extent.Text\n"
        "Expand-Python $env:ZIP $env:DEST\n"
        "Expand-Python $env:ZIP $env:DEST\n"   # 修復時蓋掉解到一半的檔案
        "try { Expand-Python $env:BAD $env:DEST; exit 3 } catch { exit 0 }\n"   # 壞檔要丟例外，安裝腳本才會重下
    )
    env = dict(os.environ, PS1=str(ROOT / "setup" / "install.ps1"), ZIP=str(tmp_path / "z.zip"),
               BAD=str(tmp_path / "bad.zip"), DEST=str(dest))
    r = subprocess.run(["powershell", "-NoProfile", "-Command", code], env=env, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert (dest / "python.exe").exists()
    assert (dest / "Lib" / "sub" / "a.txt").read_text("utf-8") == "a"
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_dir()) == ["Apps [v2]"]
    # 不用 Expand-Archive：從 PowerShell 7 開出來的 5.1 會載到 PS7 的模組而失敗（GitHub Actions 就是這樣）
    assert "Expand-Archive -" not in (ROOT / "setup" / "install.ps1").read_text("utf-8-sig")
