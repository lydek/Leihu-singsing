"""review-refactor-dimensions.md A1、A3、A4：同一件事只留一個入口，之後改的時候不會漏一處。

A3：搬移、接用歌曲庫後要重開所有處理程式池；原本三個池在兩處各寫一次，外加 except Exception: pass。
A1：等一陣子才寫回的，確認「還是同一個歌曲庫」原本 4 處各自照抄讀 STORAGE["adopt_gen"]、接用時直接改字典。
A8：請求裡的數字不是數字時原本丟 ValueError、回 500；改成 400 並說哪個欄位格式不對。
A4：直播中暫停的背景工作標籤，重開後要排回去的名單原本另外抄一份，漏過 resume（2.3.6 同步審查）。"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------- A3


def test_shutdown_all_closes_every_pool_even_if_one_fails(app_module, monkeypatch, capsys):
    import gpu_worker as G

    names = [n for n, p in vars(G).items() if isinstance(p, G.Pool)]
    assert {"POOL", "CPU_POOL", "WHISPER_CPU_POOL"} <= set(names)
    monkeypatch.setattr(G, "LATER_POOL", G.Pool(cpu=True), raising=False)   # 之後新增的池：放在模組層級就會一起關
    closed = []

    def fake(name):
        def shutdown():
            closed.append(name)
            if name == "POOL":
                raise RuntimeError("關不掉")
        return shutdown

    for n in [*names, "LATER_POOL"]:
        monkeypatch.setattr(getattr(G, n), "shutdown", fake(n))
    G.shutdown_all()
    assert sorted(closed) == sorted([*names, "LATER_POOL"])   # 第一個池失敗，後面的照樣關
    assert "關閉 POOL 失敗" in capsys.readouterr().out


@pytest.fixture
def queues(app_module, monkeypatch):
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        for name, empty in (("state", {}), ("pending", []), ("running", {}), ("_on_cancel", {})):
            monkeypatch.setattr(q, name, empty)
        monkeypatch.setattr(q, "paused", q.paused)   # 搬移會改它：測完還原成原本的值，不是一律 False
    return common.jobs


def test_move_and_adopt_restart_all_workers(queues, app_module, monkeypatch, tmp_path):
    import gpu_worker as G
    import pipeline as P

    calls = []
    monkeypatch.setitem(P.STORAGE, "adopt_gen", P.library_gen())   # 接用會真的遞增：測完還原，不影響後面的測試
    monkeypatch.setattr(G, "shutdown_all", lambda: calls.append("shutdown"))
    monkeypatch.setattr(P, "move_storage", lambda target, what, report: {})
    monkeypatch.setattr(P, "adopt_storage", lambda path: {})
    before = P.load_config()
    client = app_module.app.test_client()
    try:
        assert client.post("/api/storage/move", json={"target": str(tmp_path / "new"), "library": True}).status_code == 200
        (jid, fn), = queues.pending
        fn(lambda *a: None)
        queues.update(jid, status="done")   # 直接執行了搬移：佇列裡標成做完，接用才不會被「排隊中的搬移」擋下
        assert calls == ["shutdown"]   # 搬完才重開
        assert client.post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
        assert calls == ["shutdown"] * 2
    finally:
        P.save_config(before)


def test_restart_failure_is_logged_not_swallowed(app_module, monkeypatch):
    import gpu_worker as G
    import pipeline as P
    from leihu.web import storage

    logged = []
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append((where, str(e))))
    monkeypatch.setattr(G, "shutdown_all", lambda: (_ for _ in ()).throw(RuntimeError("關不掉")))
    storage._restart_workers()   # 不丟出去：搬移本身已經成功
    assert logged == [("搬移後重開處理程式", "關不掉")]


# ---------------------------------------------------------------- A4


def test_live_background_jobs_survive_restart_with_their_label(app_module, monkeypatch, tmp_path):
    """直播中暫停的背景工作，除了整理歌曲庫與主唱檢查，都要存進 queue.json，重開後用同一個標籤排回去。
    新加的背景工作標籤沒有 _resubmit 分支時，會落到「步驟清單」那條路、標籤變掉，這裡會失敗。"""
    import pipeline as P
    from leihu.web import background as B

    sent = []
    monkeypatch.setattr(P, "song_dir", lambda sid: tmp_path)
    monkeypatch.setattr(P, "read_meta", lambda d: {})
    monkeypatch.setattr(P, "process_song", lambda sid, steps: (lambda report: None))
    monkeypatch.setattr(B.jobs, "find", lambda *a: None)
    monkeypatch.setattr(B.jobs, "submit", lambda kind, sid, fn, label=None: sent.append(label))
    monkeypatch.setattr(B, "submit_unfinished", lambda sid, steps, label=None: sent.append(label))
    monkeypatch.setattr(B, "queue_fine", lambda sid: sent.append("fine"))
    monkeypatch.setattr(B, "queue_max", lambda sid: sent.append("max"))
    skipped = {"compact", "leadfix"}
    assert skipped < P.LIVE_BACKGROUND
    for label in [*sorted(P.LIVE_BACKGROUND - skipped), "all"]:
        assert B._restorable(label), label
        sent.clear()
        B._resubmit("abc0000001", label)
        assert sent == [label], label
    for label in skipped:
        assert not B._restorable(label), label


# ---------------------------------------------------------------- A1


def test_library_writer_since_reports_whether_library_was_swapped(app_module, monkeypatch):
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "adopt_gen", 7)
    gen = P.library_gen()
    with P.library_writer_since(gen) as same:
        assert same
        assert P._LIB_WRITERS[0] >= 1   # 登記成寫入者之後才比，接用插不進來
    P.new_library_gen()
    with P.library_writer_since(gen) as same:
        assert not same
    with P.library_writer_since(P.library_gen()) as same:
        assert same


def test_library_writer_since_compares_after_registering(app_module, monkeypatch):
    """b3999f7..54eba45 Codex 全面審查：等著登記成寫入者的期間接用完成（世代變了），要回報 False。
    先比再登記的話，比完到登記之間換了歌曲庫還是會寫進去。"""
    import contextlib

    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "adopt_gen", 7)
    real = P.library_writer

    @contextlib.contextmanager
    def adopted_while_waiting():
        P.new_library_gen()
        with real():
            yield

    gen = P.library_gen()
    monkeypatch.setattr(P, "library_writer", adopted_while_waiting)
    with P.library_writer_since(gen) as same:
        assert not same


def test_only_pipeline_touches_the_library_generation():
    """其他地方一律用 library_gen()／library_writer_since()／new_library_gen()，不直接讀寫 STORAGE 的那個鍵。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    files = [f for f in [*root.glob("*.py"), *(root / "leihu").rglob("*.py")] if f.name != "pipeline.py"]
    assert len(files) > 20
    hits = [f.relative_to(root).as_posix() for f in files if "adopt_gen" in f.read_text("utf-8")]
    assert hits == []


# ---------------------------------------------------------------- A8


def test_num_arg_turns_bad_numbers_into_user_errors(app_module):
    import pipeline as P
    from leihu.web.common import num_arg

    assert num_arg("3", int, "KEY") == 3 and num_arg(2.5, float, "x") == 2.5
    for bad, cast in (("abc", int), ("1.5", int), (None, float), ([], int), (float("inf"), int),
                      ("nan", float), ("inf", float), (float("-inf"), float)):   # nan、inf 轉得成 float，算時間時才炸
        with pytest.raises(P.UserError, match="KEY 格式不正確"):
            num_arg(bad, cast, "KEY")


@pytest.mark.parametrize(("method", "url", "body"), [
    ("post", "/api/setlist/add", {"id": "x", "title": "t", "key": "abc"}),
    ("get", "/api/timing/state?owner=a&after=abc", None),
    ("get", "/api/timing/cmds?owner=a&after=x1", None),
    ("post", "/api/export/setlist", {"format": "xlsx", "start": "abc"}),
    ("post", "/api/export/setlist", {"format": "xlsx", "start": "nan"}),
    ("post", "/api/overlay", {"sid": "x", "t": "abc"}),
    ("post", "/api/overlay", {"sid": "x", "key": "abc"}),
    ("post", "/api/overlay", {"sid": "x", "rate": float("nan")}),   # JSON 的 NaN：存下來的話 overlay 讀到的 JSON 不合法
])
def test_non_numeric_request_values_are_rejected_with_400(app_module, monkeypatch, tmp_path, method, url, body):
    from leihu.web import live

    monkeypatch.setattr(live, "SETLIST_PATH", tmp_path / "setlist.json")
    monkeypatch.setattr(live, "SETLIST_DIR", tmp_path / "setlists")
    (tmp_path / "setlist.json").write_text('{"started": 1, "items": [{"t": 1, "id": "x", "title": "t"}]}', "utf-8")
    client = app_module.app.test_client()
    r = client.post(url, json=body) if method == "post" else client.get(url)
    assert r.status_code == 400 and "格式不正確" in r.get_json()["error"]
    assert (tmp_path / "setlist.json").read_text("utf-8").count('"id"') == 1   # 擋下來的那首沒有記進歌單


def test_rejected_overlay_update_changes_nothing(app_module, monkeypatch):
    import copy

    from leihu.web import live

    monkeypatch.setattr(live, "OVERLAY", copy.deepcopy(live.OVERLAY))
    client = app_module.app.test_client()
    assert client.post("/api/overlay", json={"sid": "a", "lines": [{"t": 1}], "t": 3}).status_code == 200
    before = copy.deepcopy(live.OVERLAY)
    for bad in ({"sid": "b", "lines": [], "t": "abc"}, {"sid": "b", "rate": "x"}):   # 後者：換歌時沒給歌詞會清空
        assert client.post("/api/overlay", json=bad).status_code == 400
        assert before == live.OVERLAY, bad   # 數字不對整個不收：歌詞、版本、歌都沒換
