"""2.4.2.1 桌機實測（AMD 加速版）的回歸測試：高品質分離要等兩個高品質模型、開程式就在背景下載高品質模型。"""

from __future__ import annotations

import pytest


@pytest.fixture
def hq(app_module, monkeypatch):
    """高品質模型的狀態和下載都換成假的：ready 記哪個模型已經下載好，started 記開始下載了哪些。"""
    import pipeline as P

    state = {"ready": set(), "started": [], "gpu": True}
    monkeypatch.setattr(P, "hq_ready", lambda: "kara" in state["ready"])
    monkeypatch.setattr(P, "hqv_ready", lambda: "vocal" in state["ready"])
    monkeypatch.setattr(P, "start_hq_download", lambda: state["started"].append("kara"))
    monkeypatch.setattr(P, "start_hqv_download", lambda: state["started"].append("vocal"))
    monkeypatch.setattr(P, "cuda_ok", lambda: state["gpu"])
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    monkeypatch.setattr(P, "load_config", lambda: {"vocal_quality": "auto", "karaoke_quality": "auto"})
    return state


# ---------------------------------------------------------------- 高品質分離（queue_max）


def test_max_waits_for_vocal_model_too(hq):
    """有顯示卡：主唱／合音模型好了、人聲模型還沒有，不能開始（原本會開始，這首的人聲用了標準模型）。"""
    import pipeline as P
    from leihu.web import common as C

    hq["ready"] = {"kara"}
    with pytest.raises(P.UserError, match="約 640 MB"):
        C.queue_max("anysong")
    assert "vocal" in hq["started"]


def test_max_starts_both_downloads_at_once(hq):
    """兩個都還沒下載：第一次按就兩個一起開始下載，不是等第二次按才下載人聲模型。"""
    import pipeline as P
    from leihu.web import common as C

    with pytest.raises(P.UserError, match=r"約 1\.5 GB"):
        C.queue_max("anysong")
    assert sorted(hq["started"]) == ["kara", "vocal"]


def test_max_without_gpu_only_needs_karaoke_model(hq, monkeypatch):
    """沒有顯示卡：人聲照舊用標準模型，只要主唱／合音模型；不下載用不到的人聲模型。"""
    import pipeline as P
    from leihu.web import common as C

    hq["gpu"] = False
    with pytest.raises(P.UserError, match="約 900 MB"):
        C.queue_max("anysong")
    assert hq["started"] == ["kara"]
    hq["ready"], hq["started"] = {"kara"}, []
    monkeypatch.setattr(C.jobs, "find", lambda *a: "jid-existing")   # 模型都在：往下排工作（這裡直接回傳已經在排的）
    assert C.queue_max("anysong") == "jid-existing"
    assert hq["started"] == []


# ---------------------------------------------------------------- 開程式就在背景下載（hq_prefetch）


@pytest.fixture
def prefetch(hq, monkeypatch):
    import pipeline as P
    from leihu.web import background as B

    sleeps = []
    live = {"hold": False}
    # 每輪之間的等待（120 秒）當成直播結束；開程式後的第一次等待（30 秒）不動
    monkeypatch.setattr(B.time, "sleep", lambda s: (sleeps.append(s), s == 120 and live.update(hold=False)))
    monkeypatch.setattr(P, "live_status", lambda cfg: dict(live))
    monkeypatch.setattr(P, "gpu_info", lambda block=True: {"ok": hq["gpu"]})
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))
    return B, live, sleeps


def test_prefetch_downloads_both_with_gpu(prefetch, hq):
    B, _, _ = prefetch
    B.hq_prefetch()
    assert sorted(hq["started"]) == ["kara", "vocal"]


def test_prefetch_skips_without_gpu(prefetch, hq):
    B, _, _ = prefetch
    hq["gpu"] = False
    B.hq_prefetch()
    assert hq["started"] == []


def test_prefetch_waits_until_live_ends(prefetch, hq):
    """直播中不下載（不和直播搶網路）；下播後（下一輪）才開始。"""
    B, live, sleeps = prefetch
    live["hold"] = True
    B.hq_prefetch()
    assert len(sleeps) == 2 and sorted(hq["started"]) == ["kara", "vocal"]


# ---------------------------------------------------------------- 逐句調整視窗開在主視窗旁邊（desktop.py）


def test_timing_window_opens_beside_main_window(monkeypatch):
    """2.4.2.1 實測：逐句調整視窗原本開在系統預設的位置，常常離練唱台很遠；改成開在主視窗右側裡面。"""
    import sys
    import types

    import desktop

    made = []
    win = types.SimpleNamespace(events=types.SimpleNamespace(closed=_Hook()))   # w.events.closed += closed
    fake = types.SimpleNamespace(create_window=lambda *a, **k: (made.append(k), win)[1])
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(desktop, "set_window_icon", lambda title: None)
    api = desktop.Api("http://127.0.0.1:1")
    api._main = types.SimpleNamespace(x=100, y=50, width=1380, height=920)
    assert api.open_timing("abcd1234")
    assert (made[0]["x"], made[0]["y"]) == (100 + 1380 - 560 - 24, 130)
    api._timing, api._main = None, None   # 拿不到主視窗：交給系統決定，照樣開得起來
    assert api.open_timing("abcd1234") and "x" not in made[1]


class _Hook:
    def __iadd__(self, f):
        return self


# ---------------------------------------------------------------- 可以選的高品質人聲模型（hq_vocal_model）


@pytest.mark.parametrize(("choice", "files", "want", "downloads"), [
    (None, {"ep317"}, "HQ_VOCAL", 0),
    ("ep317", {"ep317", "anvuew"}, "HQ_VOCAL", 0),
    ("anvuew", {"ep317", "anvuew"}, "HQ_VOCAL_ANVUEW", 0),
    ("anvuew", {"ep317"}, "HQ_VOCAL", 1),   # 剛換、還沒下載好：先用手上的，不退回標準模型
    ("ep317", {"anvuew"}, "HQ_VOCAL_ANVUEW", 1),
    ("anvuew", set(), "STD_VOCAL", 1),
    ("亂寫的", {"ep317"}, "HQ_VOCAL", 0),
    ("average", {"ep317", "anvuew"}, "HQ_VOCAL_AVG", 0),
    ("average", {"ep317"}, "HQ_VOCAL", 1),   # 另一個還沒下載好：先用手上的
    ("average", set(), "STD_VOCAL", 1),
])
def test_vocal_model_follows_the_setting(app_module, monkeypatch, choice, files, want, downloads):
    import pipeline as P

    started = []
    have = set().union(*(P.HQV_SETS[P.HQ_VOCALS[f]] for f in files))
    monkeypatch.setattr(P, "_files_ready", lambda f: set(f) <= have)
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append(1))
    monkeypatch.setattr(P, "_uses_hq", lambda cfg, key: True)
    monkeypatch.setitem(P._HQ_FAIL, "vocal", 0)
    cfg = {"separation_model": P.STD_VOCAL, **({"hq_vocal_model": choice} if choice else {})}
    assert P.vocal_model(cfg) == getattr(P, want)
    assert P.hqv_ready() is bool(files)
    assert len(started) == downloads


@pytest.mark.parametrize(("choice", "other"), [("ep317", "anvuew"), ("anvuew", "ep317"), ("average", "ep317")])
def test_download_gets_the_chosen_model_even_with_the_other_one_there(app_module, monkeypatch, choice, other):
    """有另一個模型時 hqv_ready() 是 True，背景下載不能因此以為選的模型已經好了。"""
    import pipeline as P

    got = []
    monkeypatch.setattr(P, "load_config", lambda: {"hq_vocal_model": choice})
    monkeypatch.setattr(P, "_files_ready", lambda f: f is P.HQV_SETS[P.HQ_VOCALS[other]])
    monkeypatch.setattr(P, "_start_download", lambda files, tracker, ready, finished: got.append((files, ready())))
    P.start_hqv_download()
    assert got == [(P.HQV_SETS[P.HQ_VOCALS[choice]], False)]


@pytest.mark.parametrize(("body", "gpu", "live", "downloads"), [
    ({"hq_vocal_model": "anvuew"}, True, False, 1),
    ({"hq_vocal_model": "ep317"}, True, False, 0),   # 沒有換
    ({"font": "kai"}, True, False, 0),
    ({"hq_vocal_model": "anvuew"}, False, False, 0),
    ({"hq_vocal_model": "anvuew"}, True, True, 0),   # 直播中不搶網路
])
def test_changing_the_setting_starts_the_download(app_module, monkeypatch, body, gpu, live, downloads):
    import pipeline as P

    started = []
    P.save_config(dict(P.DEFAULT_CONFIG))
    monkeypatch.setattr(P, "_uses_hq", lambda cfg, key: gpu)
    monkeypatch.setattr(P, "live_status", lambda cfg=None: {"hold": live})
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append(1))
    assert app_module.app.test_client().post("/api/config", json=body).status_code == 200
    assert len(started) == downloads


def test_average_stands_for_both_model_files(app_module, monkeypatch):
    """average 不是檔案：下載、核對、載入失敗時的檢查都要落在兩個模型上。"""
    import pipeline as P

    seen = []
    monkeypatch.setattr(P, "_model_file_ok", lambda p, size, sha: seen.append(p.name) or True)
    assert P._hq_model_ok(P.HQ_VOCAL_AVG) is True
    assert seen == [P.HQ_VOCAL, P.HQ_VOCAL_ANVUEW]
    assert set(P.HQV_SETS[P.HQ_VOCAL_AVG]) == set(P.HQV_SETS[P.HQ_VOCAL]) | set(P.HQV_SETS[P.HQ_VOCAL_ANVUEW])


def test_waiting_message_shows_the_size_of_the_chosen_model(hq, monkeypatch):
    import pipeline as P
    from leihu.web import common as C

    monkeypatch.setattr(P, "load_config", lambda: {"vocal_quality": "auto", "karaoke_quality": "auto", "hq_vocal_model": "anvuew"})
    with pytest.raises(P.UserError, match=r"約 1\.1 GB"):
        C.queue_max("anysong")
    hq["ready"] = {"kara"}
    with pytest.raises(P.UserError, match="約 200 MB"):
        C.queue_max("anysong")


def test_vocal_model_config_is_checked_with_the_model(app_module):
    """_check_model_file 用檔名對應設定檔：模型載入失敗時，壞掉的設定檔也要一起刪掉重抓。"""
    import pipeline as P

    for model, files in P.HQV_SETS.items():
        if model in P.HQV_PARTS:
            continue
        ckpt, yaml = files
        assert ckpt == model and yaml.endswith(".yaml") and ckpt.removesuffix(".ckpt") in yaml


def test_accompaniment_named_instrument_is_found(app_module, tmp_path):
    """anvuew 的設定檔把伴奏叫 instrument，不是 instrumental。"""
    import pipeline as P

    vocals, inst = (tmp_path / f"mix_({k})_bs_roformer_ft1_anvuew_sdr_12.wav" for k in ("vocals", "instrument"))
    assert P._pick([vocals, inst], "instrumental") == inst
    assert P._pick([vocals, inst], "vocals") == vocals


@pytest.fixture
def downloads(app_module, monkeypatch):
    """真的跑 _start_download，只有下載檔案是假的（馬上在同一個執行緒做完）。have：備妥的模型。"""
    import types

    import pipeline as P

    s = types.SimpleNamespace(have={"ep317"}, got=[], choice="ep317", error=None, during=lambda: None)
    names = {next(iter(P.HQV_SETS[m])): k for k, m in P.HQ_VOCALS.items() if m not in P.HQV_PARTS}

    def ensure_model(name, progress=None):
        if name in names:
            s.during()
            if s.error:
                raise s.error
            s.got.append(names[name])
            s.have.add(names[name])

    monkeypatch.setattr(P, "NO_BACKGROUND", False)
    monkeypatch.setattr(P, "HQV_DL", {"state": "idle", "got": 0, "total": 1, "error": ""})
    monkeypatch.setattr(P, "_HQ_FAIL", {"vocal": 0, "kara": 0})
    monkeypatch.setattr(P, "load_config", lambda: {**P.DEFAULT_CONFIG, "hq_vocal_model": s.choice})
    monkeypatch.setattr(P, "save_config", lambda cfg: setattr(s, "choice", cfg["hq_vocal_model"]))
    monkeypatch.setattr(P, "_files_ready", lambda f: any(f is P.HQV_SETS[P.HQ_VOCALS[k]] for k in s.have))
    monkeypatch.setattr(P, "ensure_model", ensure_model)
    monkeypatch.setattr(P, "_uses_hq", lambda cfg, key: True)
    monkeypatch.setattr(P, "live_status", lambda cfg=None: {"hold": False})
    monkeypatch.setattr(P.threading, "Thread", lambda target, daemon: types.SimpleNamespace(start=target))
    s.choose = lambda k: app_module.app.test_client().post("/api/config", json={"hq_vocal_model": k})
    return s


def test_failed_download_message_goes_away_after_choosing_a_model_that_is_there(downloads):
    """anvuew 下載失敗後改回 ep317：不能一直顯示「下載失敗，下次處理歌曲時會再試」。"""
    import pipeline as P

    downloads.error = OSError("連線失敗")
    downloads.choose("anvuew")
    assert P.hqv_status()["state"] == "error"
    downloads.choose("ep317")
    assert P.hqv_status() == {"state": "ready"}


def test_model_chosen_during_another_download_is_downloaded_next(downloads):
    """ep317 還在下載時改選 anvuew：下載完接著下載 anvuew，不用等下一首歌。"""
    import pipeline as P

    downloads.have.clear()
    downloads.during = lambda: downloads.choice == "ep317" and downloads.choose("anvuew")
    P.start_hqv_download()
    assert downloads.got == ["ep317", "anvuew"] and P.hqv_status() == {"state": "ready"}


@pytest.mark.parametrize(("case", "got", "state"), [
    ("失敗", ["anvuew"], "ready"),       # ep317 下載失敗：接著下載改選的
    ("兩個都失敗", [], "error"),          # 不會一直重試
    ("直播", ["ep317"], "done"),          # 改選之後開始直播：不佔網路，等下一首歌
    ("改用標準", ["ep317"], "done"),
])
def test_next_download_after_changing_the_model(downloads, monkeypatch, case, got, state):
    import pipeline as P

    tries = []

    def during():
        tries.append(1)
        assert len(tries) <= 2
        if len(tries) == 1:
            downloads.error = OSError("連線失敗") if "失敗" in case else None
            downloads.choose("anvuew")
            if case == "直播":
                monkeypatch.setattr(P, "live_status", lambda cfg=None: {"hold": True})
            if case == "改用標準":
                monkeypatch.setattr(P, "_uses_hq", lambda cfg, key: False)
        elif case == "失敗":
            downloads.error = None
    downloads.have.clear()
    downloads.during = during
    P.start_hqv_download()
    assert (downloads.got, P.HQV_DL["state"] if state != "ready" else P.hqv_status()["state"]) == (got, state)


@pytest.mark.parametrize("new", ["換回有的", "下載期間又失敗"])
def test_another_model_gets_its_own_tries(downloads, new):
    """一個模型連續失敗兩次會停用高品質分離；換成另一個要重新算，不用重開程式。"""
    import pipeline as P

    P._HQ_FAIL["vocal"] = 2
    if new == "換回有的":
        downloads.have, downloads.choice = {"ep317", "anvuew"}, "anvuew"
        downloads.choose("ep317")
        want = P.HQ_VOCAL
    else:   # anvuew 下載好之前還是用 ep317，又失敗
        downloads.during = lambda: P._HQ_FAIL.update(vocal=2)
        downloads.choose("anvuew")
        want = P.HQ_VOCAL_ANVUEW
    assert P.vocal_model(P.load_config()) == want


def test_downloading_both_models_reports_cumulative_progress(downloads, monkeypatch):
    """兩個大檔依序下載：進度累加，下到第二個時不倒退。"""
    import pipeline as P

    seen = []

    def ensure_model(name, progress=None):
        size = P.MODEL_FILES[name][0]
        progress(size, size, 0)
        seen.append(P.HQV_DL["got"])

    monkeypatch.setattr(P, "ensure_model", ensure_model)
    downloads.choose("average")
    total = sum(size for size, _, _ in P.HQV_SETS[P.HQ_VOCAL_AVG].values())
    assert seen == sorted(seen) and seen[-1] == total == P.HQV_DL["total"] == P.HQV_DL["got"]
