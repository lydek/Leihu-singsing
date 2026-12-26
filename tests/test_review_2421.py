"""2.4.2.1 程式碼審查的回歸測試：歌曲庫在沒接上的外接硬碟、歌詞辨識退回 CPU、換顯示卡、AMD 沒有 nvidia-smi、
yt-dlp 路徑裡的 %、分類名稱截斷、快捷鍵重複、請求格式錯誤回 400、搬移中不更新、刪除舊位置。"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest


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


@pytest.mark.parametrize("url, body", [
    ("/api/youtube/batch", {"items": [1]}),
    ("/api/setlist/remove", {"idx": 5}),
    ("/api/furigana", {"lines": 5}),
])
def test_more_field_types_are_400(P, client, song, url, body):
    assert client.post(url, json=body).status_code == 400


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


@pytest.mark.parametrize("cfg", ["[]", "null", '{"library_dir": 123, "models_dir": ["x"]}'])
def test_apply_storage_survives_wrong_config_types(P, monkeypatch, cfg):
    monkeypatch.setattr(P, "LIB", P.LIB)
    monkeypatch.setattr(P, "MODELS", P.MODELS)
    P.CONFIG_PATH.write_text(cfg, "utf-8")
    P._apply_storage()   # 模組載入時就跑：丟例外的話伺服器起不來
    assert P.LIB == P.DEFAULT_LIB and P.MODELS == P.DEFAULT_MODELS
