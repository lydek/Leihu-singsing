"""docs/review-issues-2.3.5.1.md 修完後，Codex 第一輪審查找到的漏洞。標題是原問題編號。"""

from __future__ import annotations

import json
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
    assert P.RESERVED_EXPORTS == set()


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


# ---------------------------------------------------------------- L6、L7


def test_l6_uninstaller_never_deletes_the_whole_install_folder():
    nsi = (ROOT / "installer" / "leihu.nsi").read_text("utf-8")
    assert 'RMDir /r "$INSTDIR"' not in nsi


def test_l7_python_is_unzipped_into_a_new_folder_with_brackets(tmp_path):
    """首次安裝時 python 資料夾還不存在：Expand-Archive 會把跳脫用的反引號留在建出來的資料夾名稱裡。"""
    import os
    import subprocess
    import zipfile

    with zipfile.ZipFile(tmp_path / "z.zip", "w") as z:
        z.writestr("python.exe", "x")
    dest = tmp_path / "Apps [v2]" / "python"
    code = (
        "$ErrorActionPreference = 'Stop'\n"
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:PS1, [ref]$null, [ref]$null)\n"
        "$f = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        "-and $n.Name -eq 'Expand-Python' }, $true)\n"
        "Invoke-Expression $f.Extent.Text\n"
        "Expand-Python $env:ZIP $env:DEST\n"
    )
    env = dict(os.environ, PS1=str(ROOT / "setup" / "install.ps1"), ZIP=str(tmp_path / "z.zip"), DEST=str(dest))
    r = subprocess.run(["powershell", "-NoProfile", "-Command", code], env=env, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert (dest / "python.exe").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_dir()) == ["Apps [v2]"]
