"""2.4.2.1 程式碼審查的回歸測試：歌曲庫在沒接上的外接硬碟、歌詞辨識退回 CPU、換顯示卡、AMD 沒有 nvidia-smi、
yt-dlp 路徑裡的 %、分類名稱截斷、快捷鍵重複、請求格式錯誤回 400、搬移中不更新、刪除舊位置。"""

from __future__ import annotations

import importlib.util
import io
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def P(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(P, "_SONG_CACHE", {})
    return P


# ---------------------------------------------------------------- 歌曲庫不在


def test_ensure_lib_default_creates_parents(P, monkeypatch, tmp_path):
    lib = tmp_path / "a" / "b" / "library"
    monkeypatch.setattr(P, "DEFAULT_LIB", lib)
    monkeypatch.setattr(P, "LIB", lib)
    P.ensure_lib()
    assert lib.is_dir()


def test_custom_missing_library_is_not_created(P, client, monkeypatch, tmp_path):
    lib = tmp_path / "usb" / "library"   # 自訂位置，外接硬碟沒接上
    monkeypatch.setattr(P, "LIB", lib)
    with pytest.raises(P.UserError):
        P.ensure_lib()
    assert P.list_songs() == []
    r = client.post("/api/songs", data={"file": (io.BytesIO(b"x"), "a.mp3")}, content_type="multipart/form-data")
    assert r.status_code == 400 and "找不到歌曲庫資料夾" in r.get_json()["error"]
    assert client.get("/api/songs").get_json() == []
    assert not lib.exists() and not lib.parent.exists()   # 讀取、匯入都沒有悄悄建出空的歌曲庫


def test_saving_lyrics_without_the_library_drive_can_be_retried(P, client, monkeypatch, tmp_path):
    """歌曲庫的外接硬碟斷線時存歌詞：回 503 和原因，畫面才會留著沒存到的歌詞再送；歌真的不在的照舊 400。"""
    lib = tmp_path / "usb" / "library"
    monkeypatch.setattr(P, "LIB", lib)
    r = client.put("/api/songs/abcdef123456/lyrics", json={"lrc": "[00:01.00]改過的"})
    assert r.status_code == 503 and "外接硬碟" in r.get_json()["error"]
    assert not lib.exists()
    lib.mkdir(parents=True)
    r = client.put("/api/songs/abcdef123456/lyrics", json={"lrc": "[00:01.00]改過的"})
    assert r.status_code == 400 and r.get_json()["error"] == "找不到這首歌"


def test_atomic_write_reaches_the_disk_before_replacing(P, monkeypatch, tmp_path):
    """取代正式檔之前內容要先寫進磁碟，不然剛存完就斷電會變成空檔。"""
    steps, sync, replace = [], os.fsync, P._replace_retry
    monkeypatch.setattr(P.os, "fsync", lambda fd: (steps.append(("sync", os.fstat(fd).st_size)), sync(fd)))
    monkeypatch.setattr(P, "_replace_retry", lambda a, b: (steps.append("replace"), replace(a, b)))
    P.atomic_write_text(tmp_path / "a.json", "內容")
    assert steps == [("sync", len("內容".encode())), "replace"]
    assert (tmp_path / "a.json").read_text("utf-8") == "內容"


# ---------------------------------------------------------------- gpu_worker.t_whisper


def _whisper_stub(monkeypatch, err: str, device: str = "cuda", compute_type: str = "float16"):
    import gpu_worker as G
    from leihu import rocm

    built, calls = [], []

    class GpuModel:
        model = types.SimpleNamespace(unload_model=lambda: None, device=device, compute_type=compute_type)

        def transcribe(self, y, **kw):
            calls.append(("gpu", kw))
            raise RuntimeError(err)

    class CpuModel(GpuModel):
        def transcribe(self, y, **kw):
            calls.append(("cpu", kw))
            return [], types.SimpleNamespace(language="zh")

    monkeypatch.setattr(rocm, "active", lambda: False)
    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=lambda *a, **k: built.append(k) or CpuModel()))
    stub = types.SimpleNamespace(_whisper_model=lambda cfg, **k: GpuModel(), pick_language=lambda *a: ("zh", ""),
                                 PITCH_SR=16000, MODELS=Path("models"), _collect_words=lambda *a: [])
    run = lambda: G.t_whisper(stub, lambda *a: None, np.zeros(16000, np.float32), {}, "", False)  # noqa: E731
    return run, built, calls


def test_t_whisper_cpu_fallback_uses_same_params(monkeypatch, capsys):
    run, built, calls = _whisper_stub(monkeypatch, "CUDA failed with error cublas64_12.dll not found")
    run()
    assert built and built[0]["device"] == "cpu"
    (_, gpu_kw), (_, cpu_kw) = calls
    assert cpu_kw == gpu_kw   # 退回 CPU 也用 500 ms 的靜音切句、beam_size=5
    assert cpu_kw["vad_parameters"] == {"min_silence_duration_ms": 500} and cpu_kw["beam_size"] == 5


def test_t_whisper_non_gpu_error_is_not_rerun_on_cpu(monkeypatch):
    run, built, calls = _whisper_stub(monkeypatch, "Invalid input features shape")
    with pytest.raises(RuntimeError, match="Invalid input"):
        run()
    assert built == [] and [c[0] for c in calls] == ["gpu"]


def test_t_whisper_already_cpu_int8_is_not_rerun(monkeypatch):
    run, built, calls = _whisper_stub(monkeypatch, "out of memory", device="cpu", compute_type="int8_float32")
    with pytest.raises(RuntimeError, match="out of memory"):
        run()
    assert built == [] and [c[0] for c in calls] == ["gpu"]   # 本來就是 CPU int8：不重載同一個模型再跑


def test_t_whisper_cpu_default_precision_still_falls_back_to_int8(monkeypatch, capsys):
    run, built, calls = _whisper_stub(monkeypatch, "out of memory", device="cpu", compute_type="float32")
    run()
    assert built and built[0]["compute_type"] == "int8" and [c[0] for c in calls] == ["gpu", "cpu"]


# ---------------------------------------------------------------- installer.detect_gpu


@pytest.fixture
def installer(tmp_path, monkeypatch):
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_2421", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "say", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_smi_candidates", lambda: [])
    yield mod
    mod.LOG.close()


def test_detect_gpu_rocm_chosen_then_switched_to_nvidia(installer, monkeypatch):
    """上次選了 ROCm，這次換成 NVIDIA 卡：select 找不到 AMD 卡時要接著偵測 NVIDIA，不是直接裝 CPU 版。"""
    monkeypatch.setattr(installer.sys, "argv", ["installer.py"])
    monkeypatch.setattr(installer.rocm_install, "chosen", lambda: True)
    monkeypatch.setattr(installer.rocm_install, "select", lambda _inst: ("cpu", "沒有 AMD 顯示卡"))
    monkeypatch.setattr(installer, "_wmi_nvidia", lambda: ("NVIDIA GeForce RTX 4070", 580.0))
    assert installer.detect_gpu()[0] == "cu128"


def test_detect_gpu_forced_rocm_keeps_select_result(installer, monkeypatch):
    monkeypatch.setattr(installer.sys, "argv", ["installer.py", "--gpu=rocm"])
    monkeypatch.setattr(installer.rocm_install, "select", lambda _inst: ("cpu", "沒有 AMD 顯示卡"))
    monkeypatch.setattr(installer, "_wmi_nvidia", lambda: pytest.fail("--gpu=rocm 不偵測 NVIDIA"))
    assert installer.detect_gpu() == ("cpu", "沒有 AMD 顯示卡")


# ---------------------------------------------------------------- _sample_gpu_load


@pytest.mark.parametrize("exc, has_err", [(FileNotFoundError("nvidia-smi"), False), (OSError("boom"), True)])
def test_sample_gpu_load_without_nvidia_smi_is_not_an_error(P, monkeypatch, exc, has_err):
    import gpu_worker as G

    def run(*a, **k):
        raise exc

    monkeypatch.setattr(G.POOL, "count", lambda: 0)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setitem(P.GPU_LOAD, "err", "")
    P._sample_gpu_load()
    assert bool(P.GPU_LOAD["err"]) is has_err   # AMD 使用者沒有 nvidia-smi：畫面不提示「讀不到顯示卡用量」


# ---------------------------------------------------------------- yt-dlp 的 -o


def test_youtube_output_path_escapes_percent(P, monkeypatch, tmp_path):
    d = tmp_path / "100%歌" / "abcdef1234"
    d.mkdir(parents=True)
    seen = []

    class Stop(Exception):
        pass

    def popen(args, **kw):
        seen.append(args)
        raise Stop

    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: object() if n == "yt_dlp" else find_spec(n, *a))
    monkeypatch.setattr(P, "ffmpeg_path", lambda: str(tmp_path / "ffmpeg.exe"))
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(Stop):
        P.step_youtube(d, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", lambda *a: None)
    args = seen[0]
    assert args[args.index("--audio-format") + 1] == "best"   # 保留 YouTube 原本的編碼，不轉成 WAV
    assert args[args.index("-o") + 1] == str(d).replace("%", "%%") + os.sep + "original.%(ext)s"
    assert "100%%歌" in args[args.index("-o") + 1]

    # 下載程式放進「練唱台關掉就一起結束」的工作物件，不會在背景繼續下載（project-audit-2.4.4.2.md M18）
    import gpu_worker as G

    def bind(p):
        assert p == "yt-dlp"
        raise Stop
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: "yt-dlp")
    monkeypatch.setattr(G, "_bind_to_job", bind)
    with pytest.raises(Stop):
        P.step_youtube(d, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", lambda *a: None)


# ---------------------------------------------------------------- 分類、快捷鍵


def test_category_name_truncated_before_duplicate_check(P, client, monkeypatch, tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    assert client.post("/api/categories", json={"action": "add", "name": "甲" * 40}).status_code == 200
    r = client.post("/api/categories", json={"action": "add", "name": "甲" * 30 + "乙"})
    assert r.status_code == 400 and "已經有這個分類" in r.get_json()["error"]
    assert P.load_categories() == ["甲" * 30]


def test_hotkey_duplicate_compares_parsed_keys(P, client):
    import hotkeys as HK

    a, b = HK.ACTION_IDS[:2]
    r = client.post("/api/hotkeys", json={"combos": {a: "Ctrl+Alt+X", b: "Alt+Ctrl+X"}})
    assert r.status_code == 400 and "設定給了兩個功能" in r.get_json()["error"]
    assert not P.CONFIG_PATH.exists()   # 沒有存進設定


# ---------------------------------------------------------------- 請求格式錯誤回 400


@pytest.mark.parametrize("method, url, body", [
    ("post", "/api/categories", [1, 2]),                       # body 不是物件
    ("post", "/api/categories", {"action": "add", "name": 5}),
    ("post", "/api/hotkeys", {"combos": ["Ctrl+X"]}),
    ("post", "/api/config", {"anthropic_api_key": 5}),
    ("post", "/api/jobs/x/move", {"delta": "abc"}),
    ("post", "/api/open-url", {"url": 5}),
    ("post", "/api/storage/delete-old", "text"),
])
def test_bad_request_types_are_400(P, client, monkeypatch, tmp_path, method, url, body):
    lib = tmp_path / "lib"
    lib.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    r = getattr(client, method)(url, json=body)
    assert r.status_code == 400, r.get_data(as_text=True)


def test_key_speed_overflow_is_400(app_module):
    import pipeline as P
    from leihu.web.common import _key_speed

    with (app_module.app.test_request_context(method="POST", data='{"key": 1e999}', content_type="application/json"),
          pytest.raises(P.UserError)):
        _key_speed()


def test_pause_all_with_non_object_body_toggles(app_module, client, monkeypatch):
    from leihu.web.common import jobs

    monkeypatch.setattr(jobs, "set_paused", lambda on: None)
    r = client.post("/api/jobs/pause-all", json=[1])
    assert r.status_code == 200 and r.get_json()["paused"] == (not jobs.paused)


# ---------------------------------------------------------------- 更新、刪除舊位置


def test_update_refused_while_moving(P, client, monkeypatch):
    from leihu.web.update import UPDATE

    monkeypatch.setitem(UPDATE, "can_install", True)
    monkeypatch.setitem(UPDATE, "state", "")
    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = client.post("/api/update/install")
    assert r.status_code == 400 and "搬移" in r.get_json()["error"]
    assert UPDATE["state"] == ""   # 沒有開始下載安裝檔


@pytest.fixture
def old_storage(P, monkeypatch, tmp_path):
    lib, models, old = tmp_path / "lib", tmp_path / "models", tmp_path / "old"
    for p in (lib, models, old / "library"):
        p.mkdir(parents=True)
    (old / "library" / "x.wav").write_bytes(b"x")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "MODELS", models)
    cfg = P.load_config()
    cfg["storage_old"] = [str(old)]
    cfg["storage_print"] = {str(old): P._storage_print(old)}   # 自己的、搬走後沒變過：不然不能刪（test_storage_ops.py）
    P.save_config(cfg)
    return old


def test_delete_old_storage_keeps_entry_when_files_remain(P, old_storage, monkeypatch):
    monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **k: None)   # 例如檔案被其他程式開著，刪不掉
    with pytest.raises(P.UserError, match="刪不掉"):
        P.delete_old_storage(str(old_storage))
    assert P.load_config()["storage_old"] == [str(old_storage)]   # 留著，之後還能再刪


def test_delete_old_storage_removes_entry_after_delete(P, old_storage):
    P.delete_old_storage(str(old_storage))
    assert not old_storage.exists() and P.load_config()["storage_old"] == []


def test_delete_old_storage_route_respects_storage_lock(P, client, old_storage):
    from leihu.web import storage

    assert storage._STORAGE_OP.acquire(blocking=False)
    try:
        r = client.post("/api/storage/delete-old", json={"path": str(old_storage)})
    finally:
        storage._STORAGE_OP.release()
    assert r.status_code == 400 and old_storage.exists()


# ---------------------------------------------------------------- Codex 審查（第 1 輪）


@pytest.fixture
def song(P, monkeypatch, tmp_path):
    import json

    lib = tmp_path / "lib"
    d = lib / "rv2421song"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", "steps": {}, "lyrics_source": "whisper"}), "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    return d


def test_move_refused_while_update_downloading(P, client, monkeypatch, tmp_path):
    from leihu.web.update import UPDATE

    monkeypatch.setitem(UPDATE, "state", "downloading")
    r = client.post("/api/storage/move", json={"target": str(tmp_path / "new"), "library": True})
    assert r.status_code == 400 and "更新" in r.get_json()["error"]


def test_update_refused_while_move_queued(P, client, monkeypatch):
    from leihu.web.common import jobs
    from leihu.web.update import UPDATE

    monkeypatch.setitem(UPDATE, "can_install", True)
    monkeypatch.setitem(UPDATE, "state", "")
    monkeypatch.setattr(jobs, "find", lambda kind, song, label: "j1" if (kind, label) == ("storage", "move") else None)
    r = client.post("/api/update/install")
    assert r.status_code == 400 and UPDATE["state"] == ""


def test_delete_old_refused_while_moving(P, client, old_storage, monkeypatch):
    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = client.post("/api/storage/delete-old", json={"path": str(old_storage)})
    assert r.status_code == 400 and old_storage.exists()


def test_lyrics_get_rewrite_rechecks_source_under_lock(P, client, song, monkeypatch):
    """GET 讀到的是辨識歌詞，寫回前使用者存了手動歌詞：不能照舊的來源把手動歌詞改掉。"""
    (song / "lyrics.lrc").write_text("a\nX\n", "utf-8")
    monkeypatch.setattr(P, "strip_hallucinations", lambda t: t.replace("X\n", ""))
    rewrite = P.rewrite_text

    def racing(path, fn):
        P.update_meta(song, lyrics_source="manual")   # 寫回之前，手動歌詞剛存進來
        return rewrite(path, fn)

    monkeypatch.setattr(P, "rewrite_text", racing)
    assert client.get(f"/api/songs/{song.name}/lyrics").status_code == 200
    assert (song / "lyrics.lrc").read_text("utf-8") == "a\nX\n"


def test_session_cost_read_error_is_not_cached(app_module, monkeypatch, tmp_path):
    import json

    import claude_api as C

    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"calls": [{"time": C.SESSION_START + 1, "input_tokens": 1, "output_tokens": 1,
                                        "cost_usd": 0.5}]}), "utf-8")
    monkeypatch.setattr(C, "USAGE_PATH", p)
    monkeypatch.setattr(C, "_COST", {"key": None, "usd": 0.0})
    load = C._load

    def locked():
        raise PermissionError("locked")

    monkeypatch.setattr(C, "_load", locked)
    assert C.session_cost() == 0.0
    monkeypatch.setattr(C, "_load", load)
    assert C.session_cost() == 0.5   # 檔案沒變，但上次沒讀到：這次要重讀


@pytest.mark.parametrize("body", [[], False, 0, ""])
def test_json_body_rejects_falsy_non_objects(P, client, song, body):
    (song / "lyrics.lrc").write_text("a\n", "utf-8")
    r = client.put(f"/api/songs/{song.name}/lyrics", json=body)
    assert r.status_code == 400 and (song / "lyrics.lrc").read_text("utf-8") == "a\n"


@pytest.mark.parametrize("method, path, body", [
    ("patch", "", {"artist": 5}),
    ("post", "/lyrics/apply", {"candidate": [1]}),
    ("post", "/lyrics/import", {"text": 5}),
])
def test_song_field_types_are_400(P, client, song, method, path, body):
    r = getattr(client, method)(f"/api/songs/{song.name}{path}", json=body)
    assert r.status_code == 400, r.get_data(as_text=True)


@pytest.mark.parametrize("url, body", [
    ("/api/youtube/batch", {"items": [1]}),
    ("/api/setlist/remove", {"idx": 5}),
    ("/api/furigana", {"lines": 5}),
])
def test_more_field_types_are_400(P, client, song, url, body):
    assert client.post(url, json=body).status_code == 400


# ---------------------------------------------------------------- 第二份後端審查（19 項）＋第二份整體審查


def test_songlist_html_title_and_names_cannot_break_out(app_module):
    import json
    import re

    import exporter as EX

    rows = [{"title": "</script><img src=x onerror=alert(1)>", "artist": "a", "category": "", "key": 0}]
    out = EX.songlist_html(rows, "我的 __DATA__ 歌單 <b>", True)
    assert "<img" not in out and "</script><img" not in out
    assert "我的 __DATA__ 歌單 &lt;b&gt;" in out   # 標題裡的 __DATA__ 不會被換成資料
    m = re.search(r"\[\{.*?\}\]", out)
    assert json.loads(m.group(0))[0]["title"] == rows[0]["title"]   # < 解回來還是原字


def _stems_setup(monkeypatch, tmp_path, back, inst):
    import soundfile as sf

    import share as SH

    vd = tmp_path / "v"
    vd.mkdir()
    sf.write(str(vd / "back.wav"), back, 8000)
    sf.write(str(vd / "inst.wav"), inst, 8000)
    monkeypatch.setattr(SH.P, "variant_ready", lambda d, k, s: True)
    monkeypatch.setattr(SH.P, "variant_dir", lambda d, k, s: vd)
    monkeypatch.setattr(SH.P, "stem_path", lambda base, name: base / f"{name}.wav")
    return SH


def test_stems_mono_and_length_mismatch(app_module, monkeypatch, tmp_path):
    SH = _stems_setup(monkeypatch, tmp_path, np.zeros(100, np.float32), np.zeros((80, 2), np.float32))
    back, inst, sr, *_ = SH._stems(tmp_path, {})
    assert back.shape == inst.shape == (2, 80) and sr == 8000


@pytest.mark.parametrize("start, n", [(100.0, 0), (0.0, 10)])
def test_mix_take_short_or_outside_range(app_module, monkeypatch, tmp_path, start, n):
    import soundfile as sf

    import pipeline as P
    import share as SH

    (tmp_path / "takes").mkdir()
    sf.write(str(tmp_path / "takes" / "t1.wav"), np.zeros(10, np.float32), 8000)   # 錄音只有 10 個取樣
    z = np.zeros((2, 1000), np.float32)
    monkeypatch.setattr(SH, "load_take", lambda d, tid: {"start": start, "speed": 1.0})
    monkeypatch.setattr(SH, "_stems", lambda d, info: (z, z, 8000, 0, 1.0))
    monkeypatch.setattr(SH, "vocal_track", lambda d, tid, opts, sr, total: np.zeros(total, np.float32))
    if n == 0:
        with pytest.raises(P.UserError, match="太短"):
            SH.mix_take(tmp_path, "t1", {"range": "take"})
    else:
        assert SH.mix_take(tmp_path, "t1", {"range": "take"})[0].shape == (2, n)


@pytest.mark.parametrize("combo, ok", [
    ("Ctrl+A", True), ("F13", True), ("A", False), ("Ctrl+Ctrl+A", False),
    ("Hyper+A", False), ("", False), (None, False), (" Ctrl + F5 ", True),
])
def test_hotkeys_parse(combo, ok):
    import hotkeys as HK

    assert (HK.parse(combo) is not None) is ok


def test_gpu_info_cancel_is_not_recorded(P, monkeypatch, tmp_path):
    import gpu_worker as G

    monkeypatch.setattr(P, "_GPU_INFO", None)
    monkeypatch.setattr(P, "_torch_version", lambda: "9.9")
    monkeypatch.setattr(P, "MODELS", tmp_path)

    def call(*a, **k):
        raise P.JobCancelled()

    monkeypatch.setattr(G.POOL, "call", call)
    with pytest.raises(P.JobCancelled):
        P.gpu_info()
    assert P._GPU_INFO is None and not (tmp_path / "gpu_probe.json").exists()   # 下次還會再探測


def test_step_import_without_original_is_user_error(P, tmp_path):
    with pytest.raises(P.UserError, match="原始音訊"):
        P.step_import(tmp_path, lambda *a: None)


@pytest.mark.parametrize("body, status", [
    ({"pitch_model": "huge"}, 400), ({"karaoke_overlap": True}, 400), ({"karaoke_overlap": 3}, 400),
    ({"separation_model": ["x"]}, 400), ({"pitch_model": "tiny"}, 200), ({"karaoke_overlap": 4}, 200),
    ({"pitch_model": "urktv"}, 200), ({"hq_vocal_model": "anvuew"}, 200), ({"hq_vocal_model": "average"}, 200), ({"hq_vocal_model": "other"}, 400),
])
def test_set_config_choices(P, client, body, status):
    assert client.post("/api/config", json=body).status_code == status


def test_set_config_unchanged_value_always_accepted(P, client):
    P.save_config(dict(P.load_config(), karaoke_model="old-model.onnx"))   # 舊版留下、現在不在清單裡的值
    assert client.post("/api/config", json={"karaoke_model": "old-model.onnx"}).status_code == 200


def test_set_paused_persist_false_does_not_write_config(P, monkeypatch):
    saved = []
    monkeypatch.setattr(P, "save_config", lambda cfg: saved.append(cfg["queue_paused"]))
    q = P.Jobs()
    q.set_paused(True, persist=False)
    assert q.paused and saved == []
    q.set_paused(False)
    assert saved == [False]


def test_gpu_busy_reason_does_not_wait_for_sampler(P, monkeypatch):
    monkeypatch.setitem(P.GPU_LOAD, "stalled_until", 0.0)
    monkeypatch.setitem(P.GPU_LOAD, "busy", "上一次的結果")
    with P._GPU_LOAD_LOCK:   # 另一個執行緒正在取樣
        assert P.gpu_busy_reason() == "上一次的結果"


def test_separate_uvr_removes_temp_on_failure(P, monkeypatch, tmp_path):
    def boom(d, cfg, report, tmp):
        (tmp / "vocals.wav").write_bytes(b"x")
        raise P.JobCancelled()

    monkeypatch.setattr(P, "_separate_uvr", boom)
    with pytest.raises(P.JobCancelled):
        P.separate_uvr(tmp_path, {}, lambda *a: None)
    assert not (tmp_path / "_sep").exists()


def test_timing_state_put_marks_owner_seen(P, client, monkeypatch):
    from leihu.web import live

    monkeypatch.setattr(live, "TIMING", {"state": {"old": {}}, "sseq": 0, "cmds": [], "cseq": 0, "seen": {"old": 0.0}, "pub": {}})
    assert client.post("/api/timing/state", json={"owner": "w1", "k": 1}).status_code == 200
    assert "w1" in live.TIMING["pub"]   # 只送不讀的練唱畫面也記時間，之後清得掉
    assert "old" not in live.TIMING["state"]   # 很久沒開的視窗照舊清掉


def test_claude_summary_skips_bad_records_and_balance(app_module, monkeypatch, tmp_path):
    import json

    import claude_api as C

    good = {"time": C.SESSION_START + 1, "input_tokens": 1, "output_tokens": 2, "cost_usd": 0.5}
    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"calls": [good, {"time": "x"}, 5, dict(good, cost_usd="?")]}), "utf-8")
    monkeypatch.setattr(C, "USAGE_PATH", p)
    monkeypatch.setattr(C.P, "load_config", lambda: {"balance_usd": "abc", "balance_set_at": 1.0})
    s = C.summary()
    assert s["total"]["calls"] == 1 and s["balance"] is None
    monkeypatch.setattr(C.P, "load_config", lambda: {"balance_usd": "5", "balance_set_at": 1.0})
    assert C.summary()["balance"]["estimated_usd"] == 4.5


@pytest.mark.parametrize("bal", ["NaN", "Infinity", "-inf"])
def test_claude_summary_non_finite_numbers_stay_valid_json(app_module, monkeypatch, tmp_path, bal):
    import json

    import claude_api as C

    good = {"time": C.SESSION_START + 1, "input_tokens": 1, "output_tokens": 2, "cost_usd": 0.5}
    p = tmp_path / "usage.json"
    p.write_text(json.dumps({"calls": [good, dict(good, cost_usd=float("nan")), dict(good, input_tokens=float("inf")),
                                       dict(good, time=10**400), dict(good, cost_usd=10**400),   # 超大整數：和 float 相加會 OverflowError
                                       dict(good, cost_usd=10**308), dict(good, cost_usd=1e308)]}), "utf-8")   # 各自有限，加起來溢位
    monkeypatch.setattr(C, "USAGE_PATH", p)
    monkeypatch.setattr(C.P, "load_config", lambda: {"balance_usd": bal, "balance_set_at": 1.0})
    s = C.summary()
    assert s["total"]["calls"] == 1 and s["balance"] is None
    json.dumps(s, allow_nan=False)   # 前端 JSON.parse 讀得懂
    assert C.session_cost() == 0.5   # /api/status 每秒呼叫：不能丟例外，只算格式正確的那筆   # 前端 JSON.parse 讀得懂


def test_installer_powershell_timeout_returns_empty(installer, monkeypatch):
    def run(*a, **k):
        raise subprocess.TimeoutExpired("powershell", k.get("timeout"))

    monkeypatch.setattr(installer.subprocess, "run", run)
    assert installer.powershell("Get-CimInstance Win32_VideoController") == ""


@pytest.mark.parametrize("url, body", [
    ("/api/open-overlay", {"query": 5}),
    ("/api/remote/open", {"id": ["x"]}),
    ("/api/remote/open", {"id": "rv2421song", "key": 1e999}),   # JSON 讀成 inf：int() 丟 OverflowError
    ("/api/reveal", {"path": 5}),
    ("/api/songs/rv2421song/takes/delete", {"ids": 5}),
    ("/api/songs/rv2421song/lyrics/use", {"which": ["auto"]}),
    ("/api/songs/rv2421song/lyrics/export", {"fmt": 5}),
])
def test_review2_field_types_are_400(P, client, song, url, body):
    r = client.post(url, json=body)
    assert r.status_code == 400, r.get_data(as_text=True)


@pytest.mark.parametrize("url", ["/api/storage/delete-old", "/api/storage/adopt"])
def test_storage_ops_refused_while_update_downloading(P, client, old_storage, monkeypatch, url):
    from leihu.web.update import UPDATE

    monkeypatch.setitem(UPDATE, "state", "downloading")
    r = client.post(url, json={"path": str(old_storage)})
    assert r.status_code == 400 and "更新" in r.get_json()["error"]
    assert old_storage.exists()


def test_add_youtube_url_type_is_400(P, client, song):
    P.save_config(dict(P.load_config(), yt_enabled=True))   # 沒開 YouTube 下載時一律 400，測不到欄位檢查
    r = client.post("/api/youtube", json={"url": 123})
    assert r.status_code == 400 and "url" in r.get_json()["error"]


# ---------------------------------------------------------------- 第三份審查（後端）


def test_move_empty_library_creates_target(P, monkeypatch, tmp_path):
    lib, tgt = tmp_path / "lib", tmp_path / "new"
    lib.mkdir()
    tgt.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "_apply_storage", lambda: None)
    out = P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert Path(out["library"]).is_dir()   # 空的也要建：不然之後匯入一律「找不到歌曲庫資料夾」


class _SyncPool:
    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        self.jobs.append(fn)


@pytest.mark.parametrize("same_lib", [True, False])
def test_search_lyrics_later_network_outside_writer(P, song, monkeypatch, same_lib):
    pool, seen = _SyncPool(), {}
    monkeypatch.setattr(P, "_LYRICS_POOL", pool)
    monkeypatch.setitem(P.STORAGE, "adopt_gen", 1)

    def fetch(meta, *a, **k):
        seen["writers"] = P._LIB_WRITERS[0]
        return ([], {})

    monkeypatch.setattr(P, "fetch_candidates", fetch)
    monkeypatch.setattr(P, "find_and_store_candidates", lambda d, cfg, **k: seen.setdefault("stored", k["pre"]))
    P.search_lyrics_later(song, {})
    if not same_lib:
        P.STORAGE["adopt_gen"] = 2   # 排隊期間改用了另一份歌曲庫
    pool.jobs[0]()
    if same_lib:
        assert seen["writers"] == 0 and seen["stored"] == ([], {})   # 上網時不佔寫入者，結果交給寫回
    else:
        assert seen == {}


@pytest.mark.parametrize("case", ["same", "adopted", "moving"])
def test_lyrics_candidates_backfill_checks_library(P, client, song, monkeypatch, case):
    """舊歌第一次開歌詞面板時補做線上比對：上網不佔寫入者；搜尋期間接用了別的歌曲庫（同編號不是這首）或正在搬移，就不寫回，
    照樣回傳（沒有候選）。"""
    import contextlib

    (song / "lyrics_auto.lrc").write_text("[00:01.00]測", "utf-8")
    monkeypatch.setitem(P.STORAGE, "adopt_gen", 1)
    seen = {}

    def fetch(meta, *a, **k):
        seen["writers"] = P._LIB_WRITERS[0]
        if case == "adopted":
            P.STORAGE["adopt_gen"] = 2
        return ([], {})

    monkeypatch.setattr(P, "fetch_candidates", fetch)
    monkeypatch.setattr(P, "find_and_store_candidates", lambda d, cfg, **k: seen.setdefault("stored", k["pre"]))
    if case == "moving":
        monkeypatch.setattr(P, "library_write_slot", contextlib.contextmanager(lambda: (yield False)))
    r = client.get(f"/api/songs/{song.name}/lyrics/candidates")
    assert r.status_code == 200 and r.get_json()["results"] == []
    assert seen["writers"] == 0
    assert ("stored" in seen) is (case == "same")


def test_repair_meta_bad_escapes_keep_raw_text(P, tmp_path):
    d = tmp_path / "rv2421song"
    d.mkdir()
    text = '{"title": "壞掉\\x的\n歌名", "artist": "a\\qb", "steps": {'
    meta = P._repair_meta(d, text, ValueError("x"))
    assert meta["title"] == "壞掉\\x的\n歌名" and meta["artist"] == "a\\qb"


def test_apply_sheet_ignores_non_text_category(P, song):
    from leihu.web.common import apply_sheet

    apply_sheet(song.name, {"category": ["JP"]})
    assert ["JP"] not in P.load_categories() and P.read_meta(song).get("category") is None
    apply_sheet(song.name, {"category": "  日文  "})
    assert "日文" in P.load_categories() and P.read_meta(song)["category"] == "日文"


def test_category_order_dedupes_and_checks_type(P, client, song):
    P.save_categories(["a", "b", "c"])
    assert client.post("/api/categories", json={"action": "order", "order": 5}).status_code == 400
    r = client.post("/api/categories", json={"action": "order", "order": ["c", "c", ["x"], "a"]})
    assert r.get_json() == ["c", "a", "b"]


def _take(song, status="done", **extra):
    import json

    td = song / "takes"
    td.mkdir(exist_ok=True)
    (td / "t1.wav").write_bytes(b"x")
    (td / "t1.json").write_text(json.dumps({"id": "t1", "status": status, "acc": 0.5, **extra}), "utf-8")
    return td


def test_cancelled_rescore_keeps_old_score(P, song, monkeypatch):
    import json

    from leihu.web import takes

    td = _take(song)

    def cancel(*a):
        raise P.JobCancelled()

    monkeypatch.setattr(P, "score_take", cancel)
    with pytest.raises(P.JobCancelled):
        takes._score(song, "t1", lambda *a: None)
    assert json.loads((td / "t1.json").read_text("utf-8"))["status"] == "done"


def test_failed_rescore_keeps_coach_written_meanwhile(P, song, monkeypatch):
    """重新評分失敗、要寫回原因的時候，Claude 建議剛好存進來：兩個都要在。讀不出來的錄音資料不改寫。"""
    import json
    import threading

    from leihu.web import takes

    td, real, saving = _take(song), P.write_take_info, []

    def write(*a):
        if not saving:   # 失敗的那邊已經讀完、還沒寫：這時候存建議
            t = threading.Thread(target=P.update_take_info, args=(td, "t1", lambda x: x.update(coach="付費的建議"), {}))
            saving.append(t)
            t.start()
            t.join(0.5)   # 有鎖住的話要等這邊寫完才輪到它
        return real(*a)

    def broken(*a):
        raise RuntimeError("讀不到錄音")

    monkeypatch.setattr(P, "write_take_info", write)
    monkeypatch.setattr(P, "score_take", broken)
    with pytest.raises(RuntimeError):
        takes._score(song, "t1", lambda *a: None)
    saving[0].join(5)
    info = json.loads((td / "t1.json").read_text("utf-8"))
    assert (info["status"], info["error"], info["coach"]) == ("error", "評分失敗：讀不到錄音", "付費的建議")
    (td / "t1.json").write_text("壞掉", "utf-8")
    with pytest.raises(RuntimeError):
        takes._score(song, "t1", lambda *a: None)
    assert (td / "t1.json").read_text("utf-8") == "壞掉"


def test_save_score_keeps_coach_written_meanwhile(P, song):
    import json

    td = _take(song, coach="新的建議")
    stale = {"id": "t1", "status": "done", "acc": 0.9, "pitch": {"t0": 0}}   # 開始評分時讀的舊資料（沒有建議）
    assert P._save_score(td, "t1", stale)
    info = json.loads((td / "t1.json").read_text("utf-8"))
    assert info["acc"] == 0.9 and info["coach"] == "新的建議"
    P._save_score(td, "t1", {"id": "t1", "status": "empty", "acc": None}, drop=("pitch",))
    assert "pitch" not in json.loads((td / "t1.json").read_text("utf-8"))


def test_adopt_storage_resets_gpu_probe(P, monkeypatch, tmp_path):
    import json

    root = tmp_path / "old-pc"
    (root / "library" / "rv2421song").mkdir(parents=True)
    (root / "library" / "rv2421song" / "meta.json").write_text(json.dumps({"id": "rv2421song"}), "utf-8")
    (root / "models" / "uvr").mkdir(parents=True)
    (root / "models" / "gpu_probe.json").write_text("{}", "utf-8")
    monkeypatch.setattr(P, "LIB", P.LIB)
    monkeypatch.setattr(P, "MODELS", P.MODELS)
    monkeypatch.setattr(P, "_GPU_INFO", {"ok": False})
    monkeypatch.setitem(P._GPU_PROBING, "on", True)   # 這次開程式已經在背景探測過
    P.adopt_storage(str(root))
    assert not (root / "models" / "gpu_probe.json").exists() and P._GPU_INFO is None
    assert P._GPU_PROBING["on"] is False   # 狀態輪詢會再開一次背景探測


def test_xlsx_drops_xml_illegal_characters(app_module):
    import io
    import zipfile

    import exporter as EX

    z = zipfile.ZipFile(io.BytesIO(EX.xlsx("s", ["歌名"], [["a\x01b\x0bc"]], [10])))
    xml = next(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith("sheet1.xml"))
    assert "abc" in xml and "\x01" not in xml


def test_share_opts_types_and_duplicates(P, app_module):
    from leihu.web import takes

    with app_module.app.test_request_context(method="POST", json={"reverb": [], "formats": ["png", "png"]}):
        o = takes._share_opts()
    assert o["reverb"] == "light" and o["formats"] == ["png"]
    with app_module.app.test_request_context(method="POST", json={"vocal_db": "nan", "back_db": 10**400}):
        o = takes._share_opts()
    assert o["vocal_db"] == 0.0 and o["back_db"] == 0.0   # nan 夾起來會變成上限 +12 dB；超大整數 OverflowError
    with (app_module.app.test_request_context(method="POST", json={"formats": 123}),
          pytest.raises(P.UserError)):
        takes._share_opts()


def test_score_sheet_safe_name_and_missing_pitch(P, client, song):
    import score_sheet as SS

    assert SS.safe_name("a\x01b\x7fc") == "a b c"
    r = client.post(f"/api/songs/{song.name}/sheet", json={})
    assert r.status_code == 400 and "旋律" in r.get_json()["error"]


@pytest.mark.parametrize("url, body", [
    ("/api/setlist/remove", {"idx": ["--1"]}),
    ("/api/setlist/remove", {"file": 5, "idx": [0]}),
    ("/api/songs/rv2421song/kana", {"base": "字", "reading": "じ", "clear_keys": 5}),
    ("/api/songs/rv2421song/lyrics/apply", {"candidate": {"synced": 5}}),
    ("/api/songs/rv2421song/lyrics/apply", {"candidate": {"plain": "a", "duration": True}}),
    ("/api/songs/rv2421song/lyrics/export", {"lrc": 5}),
    ("/api/setlist/delete", {"file": 123}),
    ("/api/setlist/delete", {"file": 0}),   # 以前 0 會被當成「本場」整個清空
    ("/api/export/setlist", {"file": 123}),
    ("/api/songs/rv2421song/sheet", {"layout": {}}),
    ("/api/songs/rv2421song/sheet", {"key": "bad"}),
    ("/api/config", {"audio_out": 1e400}),   # 存成 Infinity 之後 GET /api/config 不是標準 JSON
])
def test_review3_field_types_are_400(P, client, song, url, body):
    r = client.post(url, json=body)
    assert r.status_code == 400, r.get_data(as_text=True)


def test_youtube_batch_non_text_url_is_skipped(P, client, song):
    P.save_config(dict(P.load_config(), yt_enabled=True))
    r = client.post("/api/youtube/batch", json={"items": [{"url": 5}]})
    assert r.status_code == 200 and r.get_json()["skipped"] == 1


# ---------------------------------------------------------------- 全專案 Codex 審查


def test_timing_alive_only_counts_the_timing_window(P, client, monkeypatch):
    """練唱畫面自己送狀態不算調整視窗還開著：不然關掉調整視窗後，同步和長輪詢永遠停不下來。"""
    from leihu.web import live

    monkeypatch.setattr(live, "TIMING", {"state": {}, "sseq": 0, "cmds": [], "cseq": 0, "seen": {}, "pub": {}})
    client.post("/api/timing/state", json={"owner": "w1", "k": 1})
    live.TIMING["cmds"].append({"seq": 1, "owner": "w1", "cmd": {}})
    assert client.get("/api/timing/cmds?owner=w1&after=0").get_json()["alive"] is False
    client.get("/api/timing/state?owner=w1&after=0")   # 調整視窗來讀
    live.TIMING["cmds"].append({"seq": 2, "owner": "w1", "cmd": {}})
    assert client.get("/api/timing/cmds?owner=w1&after=1").get_json()["alive"] is True


def test_auto_apply_candidate_keeps_lyrics_saved_meanwhile(P, song, monkeypatch):
    import json

    (song / "meta.json").write_text(json.dumps({"id": song.name, "title": "t", "steps": {}}), "utf-8")
    lrc = song / "lyrics.lrc"
    cand = {"synced": "[00:01.00]線上\n", "duration": None}

    def saved_meanwhile(lines, *a):   # 對齊途中使用者存了自己的歌詞
        lrc.write_text("[00:01.00]手動\n", "utf-8")
        return lines, "x"

    monkeypatch.setattr(P, "align_synced_to_voice", saved_meanwhile)
    assert P.apply_candidate(song, cand, only_if_empty=True) is None
    assert lrc.read_text("utf-8") == "[00:01.00]手動\n" and not P.read_meta(song).get("lyrics_source")
    lrc.unlink()
    monkeypatch.setattr(P, "align_synced_to_voice", lambda lines, *a: (lines, "x"))
    assert P.apply_candidate(song, cand, only_if_empty=True)   # 還是沒有歌詞：照常套用
    assert "線上" in lrc.read_text("utf-8") and P.read_meta(song)["lyrics_source"] == "online"


@pytest.mark.parametrize("cfg", ["[]", "null", '{"library_dir": 123, "models_dir": ["x"]}'])
def test_apply_storage_survives_wrong_config_types(P, monkeypatch, cfg):
    monkeypatch.setattr(P, "LIB", P.LIB)
    monkeypatch.setattr(P, "MODELS", P.MODELS)
    P.CONFIG_PATH.write_text(cfg, "utf-8")
    P._apply_storage()   # 模組載入時就跑：丟例外的話伺服器起不來
    assert P.LIB == P.DEFAULT_LIB and P.MODELS == P.DEFAULT_MODELS


def test_read_sheet_bad_crc_is_user_error(P):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("xl/worksheets/sheet1.xml", "<worksheet>" + "x" * 50 + "</worksheet>")
    data = buf.getvalue().replace(b"x" * 50, b"y" + b"x" * 49, 1)   # 內容改一個字：CRC 對不上
    with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
        P.read_sheet(data, "a.xlsx")


def test_save_download_never_overwrites_on_race(P, monkeypatch, tmp_path):
    from pathlib import Path

    import exporter as EX

    monkeypatch.setattr(P, "downloads_dir", lambda: tmp_path)
    (tmp_path / P.APP_NAME).mkdir()
    first = tmp_path / P.APP_NAME / "a.txt"
    first.write_text("第一份", "utf-8")
    monkeypatch.setattr(Path, "exists", lambda self: False)   # 另一個請求剛好在檢查之後才建好檔案
    p = EX.save_download("a.txt", "第二份")
    monkeypatch.undo()
    assert p.name == "a (2).txt" and first.read_text("utf-8") == "第一份"
    assert p.read_text("utf-8-sig") == "第二份"


def test_adopt_restarts_workers_while_queue_frozen(P, client, monkeypatch, tmp_path):
    """解凍後才關處理程式的話，剛開始的評分工作用的程式會被殺掉。"""
    from leihu.web import common, storage

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    seen = []
    monkeypatch.setattr(P, "adopt_storage", lambda path: {"library": str(P.LIB)})
    monkeypatch.setattr(storage, "_restart_workers", lambda: seen.append(common.jobs.frozen))
    assert client.post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert seen == [True] and common.jobs.frozen is False


def test_read_sheet_unknown_xml_encoding_is_user_error(P):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="foo"?><worksheet/>')   # ET 丟 LookupError
    with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
        P.read_sheet(buf.getvalue(), "a.xlsx")


def test_read_sheet_encrypted_member_is_user_error(P):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
    data = bytearray(buf.getvalue())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):   # 本地與中央目錄的旗標都標成有密碼：z.read 丟 RuntimeError
        i = data.index(sig) + off
        data[i] |= 0x1
    with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
        P.read_sheet(bytes(data), "a.xlsx")

def test_txt_export_keeps_untimed_lines_in_place(P, client, song, monkeypatch, tmp_path):
    """中間沒有時間的句子、空白的間奏都留在原本的位置，不排到最後。"""
    monkeypatch.setattr(P, "downloads_dir", lambda: tmp_path)
    lrc = "[00:10.00][00:40.00]副歌\n二\n[00:20.00]\n[00:30.00]三"
    r = client.post("/api/songs/rv2421song/lyrics/export", json={"fmt": "txt", "lrc": lrc})
    from pathlib import Path

    assert Path(r.get_json()["path"]).read_text("utf-8-sig") == "副歌\n二\n\n三\n副歌\n"
