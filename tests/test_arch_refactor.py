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
    monkeypatch.setitem(common.P.STORAGE, "held", False)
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
    restored = [k for k, v in P.JOB_KINDS.items() if v["restore"]]   # 登記要排回的每一種，不只直播中暫停的
    assert {*(P.LIVE_BACKGROUND - skipped), "all", "back"} <= set(restored)
    for label in restored:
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


def test_overlay_if_sid_only_clears_own_song(app_module, monkeypatch):
    """視窗離開練唱畫面時帶 if_sid：直播歌詞已經換成別的視窗的歌就不清掉。2.4.3.1 以前的頁面還開著時會這樣送；
    新的視窗帶 win，歌詞是它送的就不清，同一首歌也一樣"""
    import copy

    from leihu.web import live

    monkeypatch.setattr(live, "OVERLAY", copy.deepcopy(live.OVERLAY))
    client = app_module.app.test_client()
    for win in ({}, {"win": "B"}):
        client.post("/api/overlay", json={"sid": "b", **win, "lines": [{"t": 1}]})
        assert client.post("/api/overlay", json={"sid": None, "if_sid": "a"}).status_code == 200
        assert live.OVERLAY["sid"] == "b" and live.OVERLAY["lines"] == [{"t": 1}]
        client.post("/api/overlay", json={"sid": None, "if_sid": "b"})
        assert (live.OVERLAY["sid"], live.OVERLAY["lines"]) == (("b", [{"t": 1}]) if win else (None, []))


def test_overlay_only_clears_own_window(app_module, monkeypatch):
    """視窗離開練唱畫面時帶視窗編號 win：直播歌詞是別的視窗送的就不清掉，同一首歌也一樣"""
    import copy

    from leihu.web import live

    monkeypatch.setattr(live, "OVERLAY", copy.deepcopy(live.OVERLAY))
    client = app_module.app.test_client()
    client.post("/api/overlay", json={"sid": "b", "win": "B", "lines": [{"t": 1}]})
    assert client.post("/api/overlay", json={"sid": None, "win": "A"}).status_code == 200
    assert live.OVERLAY["sid"] == "b" and live.OVERLAY["lines"] == [{"t": 1}]
    client.post("/api/overlay", json={"sid": None, "win": "B"})
    assert live.OVERLAY["sid"] is None and live.OVERLAY["lines"] == []


def test_overlay_windows_do_not_steal_from_each_other(app_module, monkeypatch):
    """兩個練唱視窗：播放中的優先；狀態一樣時有動作的才接手，定時同步不搶；接手時沒帶歌詞就要求補送，收到才換"""
    import copy

    from leihu.web import live

    monkeypatch.setattr(live, "OVERLAY", copy.deepcopy(live.OVERLAY))
    client = app_module.app.test_client()

    def post(win: str, playing: bool, beat: bool, **kw) -> tuple[str, bool]:
        body = {"sid": win.lower(), "win": win, "playing": playing, "beat": beat, **kw}
        need = client.post("/api/overlay", json=body).get_json().get("need_lines", False)
        return live.OVERLAY["win"], need

    assert post("A", False, False, lines=[{"t": 1}]) == ("A", False)
    assert post("B", False, True) == ("A", False)       # 都停著：定時同步不搶
    assert live.OVERLAY["lines"] == [{"t": 1}]
    assert post("B", False, False) == ("A", True)       # 有動作但沒帶歌詞：要求補送，補到之前照舊
    assert live.OVERLAY["lines"] == [{"t": 1}]
    assert post("B", False, False, lines=[{"t": 2}]) == ("B", False)
    assert post("A", True, True, lines=[{"t": 1}]) == ("A", False)   # 播放中的優先
    assert post("B", False, False) == ("A", False)      # 播放中不被停著的視窗搶走
    assert post("B", True, True) == ("A", False)
    assert post("B", True, False, sid="a") == ("A", True)   # 同一首歌，換了視窗也要補送（歌詞可能改過）
    assert post("B", True, False, sid="a", lines=[{"t": 3}]) == ("B", False)
    live.OVERLAY["at"] -= live.OVERLAY_LOST
    assert post("A", False, True, lines=[{"t": 1}]) == ("A", False)   # 原本的視窗當掉了：接手


def test_overlay_stops_when_practice_page_is_lost(app_module, monkeypatch):
    """練唱頁當掉、不再同步：停在失聯上限，不會一直往後推；再收到同步就接著跑"""
    import copy

    from leihu.web import live

    monkeypatch.setattr(live, "OVERLAY", copy.deepcopy(live.OVERLAY))
    client = app_module.app.test_client()

    def after(sec: float) -> tuple[float, bool]:
        client.post("/api/overlay", json={"sid": "a", "t": 10, "rate": 0.5, "playing": True})
        live.OVERLAY["at"] -= sec
        o = client.get("/api/overlay").get_json()
        return round(o["t"], 1), o["playing"]

    assert after(60) == (40.0, True)   # 視窗縮小又靜音時每分鐘才同步一次：照樣往後推
    assert after(live.OVERLAY_LOST + 1) == after(9999) == (10 + live.OVERLAY_LOST * 0.5, False)
    assert after(0) == (10.0, True)


def test_ui_prefs_overlay_style_and_queue_validated(app_module, monkeypatch, tmp_path):
    """直播歌詞樣式、待唱清單存在 ui-prefs：先檢查才存，值不對整筆不收（其他欄位也不動）"""
    from leihu.web import system

    monkeypatch.setattr(system, "UI_PREFS", tmp_path / "ui_prefs.json")
    client = app_module.app.test_client()
    ok = client.post("/api/ui-prefs", json={"overlayStyle": {"lines": "3", "size": 300, "color": "#F0A04A"},
                                             "liveQueue": ["aaaaaa", "bbbbbb", "aaaaaa"], "masterVol": 0.5})
    assert ok.status_code == 200
    want = {"overlayStyle": {"lines": "3", "size": "200", "color": "f0a04a"}, "liveQueue": ["aaaaaa", "bbbbbb"], "masterVol": 0.5}
    assert client.get("/api/ui-prefs").get_json() == want
    for bad in ({"overlayStyle": {"lines": "4"}}, {"overlayStyle": {"color": "red"}}, {"overlayStyle": {"size": "-5"}},
                {"overlayStyle": {"evil": "x"}}, {"overlayStyle": "x"}, {"liveQueue": ["../x"]}, {"liveQueue": "aaaaaa"},
                {"masterVol": 0.9, "liveQueue": [1]}, ["x"]):
        assert client.post("/api/ui-prefs", json=bad).status_code == 400, bad
    assert client.get("/api/ui-prefs").get_json() == want


# ---------------------------------------------------------------- A2：web 層不直接拿 _META_LOCK、_TAKE_LOCK


@pytest.fixture
def a2_song(app_module):
    import json
    import shutil

    import pipeline as P

    d = P.LIB / "a2test0001"
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", "steps": {"import": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_mutate_meta_writes_only_when_asked(a2_song):
    import pipeline as P

    m = P.mutate_meta(a2_song, lambda m: m.update(sung=1))
    assert m["sung"] == 1 and P.read_meta(a2_song)["sung"] == 1
    before = (a2_song / "meta.json").read_bytes()
    assert P.mutate_meta(a2_song, lambda m: (m.update(sung=2), False)[1])["sung"] == 2
    assert (a2_song / "meta.json").read_bytes() == before   # fn 回傳 False：不寫回
    (a2_song / "meta.json").unlink()
    seen = []
    P.mutate_meta(a2_song, lambda m: seen.append(dict(m)) or False)
    assert seen == [{}] and not (a2_song / "meta.json").exists()   # 歌剛被刪：fn 收到空的，可以不寫


def test_rewrite_text_writes_only_changes(a2_song):
    import pipeline as P

    f = a2_song / "lyrics.lrc"
    assert P.rewrite_text(f, lambda t: t + "x") is False   # 沒有這個檔
    f.write_text("迴", "utf-8")
    mtime = f.stat().st_mtime_ns
    assert P.rewrite_text(f, lambda t: t) is False and f.stat().st_mtime_ns == mtime
    assert P.rewrite_text(f, lambda t: "回") is True and f.read_text("utf-8") == "回"


def test_update_take_info_rereads_and_skips_deleted_takes(a2_song):
    import json

    import pipeline as P

    td = a2_song / "takes"
    td.mkdir()
    (td / "t1.json").write_text(json.dumps({"acc": 0.9}), "utf-8")
    (td / "t1.wav").write_bytes(b"x")
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="好"), default={"acc": 0.1})
    assert json.loads((td / "t1.json").read_text("utf-8")) == {"acc": 0.9, "coach": "好"}   # 用重讀的，不用 default
    (td / "t1.json").write_text("{壞掉", "utf-8")
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="二"), default={"acc": 0.1})
    assert json.loads((td / "t1.json").read_text("utf-8")) == {"acc": 0.1, "coach": "二"}
    (td / "t1.wav").unlink()
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="三"), default={}) is False   # 錄音已經刪掉：不寫


def test_web_layer_takes_meta_and_take_locks_only_in_upstream_code():
    """A2：web 層改用 mutate_meta、rewrite_text、update_take_info，鎖序（寫入者在外、這兩把在內）由 pipeline 顧。
    剩下的三處是上游原樣的程式（改讀音、切換歌詞、存歌詞），留著和上游一樣，同步時才不會衝突。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    hits = []
    for f in sorted((root / "leihu" / "web").glob("*.py")):
        fn = None
        for line in f.read_text("utf-8").splitlines():
            m = re.match(r"def (\w+)\(", line)
            fn = m.group(1) if m else fn
            if re.search(r"P\._(META|TAKE)_LOCK\b", line.split("#")[0]):
                hits.append(f"{f.name}:{fn}")
    assert hits == ["lyrics.py:set_kana", "lyrics.py:use_lyrics", "lyrics.py:put_lyrics"]


@pytest.mark.parametrize("kind", ["align", "coach"])
def test_library_writer_is_never_entered_while_holding_song_locks(a2_song, app_module, monkeypatch, kind):
    """A2 的鎖序：先登記成寫入者，再拿 _META_LOCK／_TAKE_LOCK。反過來的話，拿著鎖等搬移結束，搬移又在等這把鎖。"""
    import contextlib
    import json

    import claude_api as C
    import pipeline as P

    real, seen = P.library_writer, []

    @contextlib.contextmanager
    def spy(*a, **k):
        seen.append(P._META_LOCK._is_owned() or P._TAKE_LOCK._is_owned())
        with real(*a, **k) as w:
            yield w

    monkeypatch.setattr(P, "library_writer", spy)
    client = app_module.app.test_client()
    if kind == "align":
        from test_upstream_242 import claude_reply, heard

        heard(a2_song, ("一", "二"))   # 2.4.2：Claude 對齊要有辨識結果和逐字時間
        monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(("一", "二")), {}))
        r = client.post(f"/api/songs/{a2_song.name}/claude/align", json={"text": "一\n二"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert P.read_meta(a2_song)["lyrics_source"] == "claude" and (a2_song / "lyrics.lrc").exists()
    else:
        td = a2_song / "takes"
        td.mkdir()
        (td / "t1.json").write_text(json.dumps({"acc": 0.5, "mean": 0.0, "spread": 0.0, "key": 0, "speed": 1.0, "lines": []}), "utf-8")
        (td / "t1.wav").write_bytes(b"x")
        monkeypatch.setattr(C, "ask_text", lambda *a, **k: ("建議", {}))
        r = client.post(f"/api/songs/{a2_song.name}/claude/coach", json={"take": "t1"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert json.loads((td / "t1.json").read_text("utf-8"))["coach"] == "建議"
    assert seen and not any(seen)


def test_setlist_add_counts_the_song(a2_song, app_module, monkeypatch, tmp_path):
    """A2 換成 mutate_meta 之後：歌單記一首，那首歌的 sung 加一、記下時間（原本沒有測試）。"""
    import pipeline as P
    from leihu.web import live

    monkeypatch.setattr(live, "SETLIST_PATH", tmp_path / "setlist.json")
    monkeypatch.setattr(live, "SETLIST_DIR", tmp_path / "setlists")
    P.update_meta(a2_song, sung=2)
    r = app_module.app.test_client().post("/api/setlist/add", json={"id": a2_song.name, "title": "t"})
    assert r.status_code == 200
    m = P.read_meta(a2_song)
    assert m["sung"] == 3 and m["last_sung"] > 0


def test_duet_cleanup_drops_parts_stems_only_when_present(app_module, monkeypatch, tmp_path):
    """A2 換成 mutate_meta 之後：刪掉對唱殘檔的歌拿掉 parts_stems；沒有這個欄位的不重寫 meta（原本沒有測試）。"""
    import json

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    data.mkdir()
    for sid, meta in (("duet000001", {"id": "duet000001", "parts_stems": None}), ("duet000002", {"id": "duet000002"})):
        (lib / sid).mkdir(parents=True)
        (lib / sid / "male.wav").write_bytes(b"x")
        (lib / sid / "meta.json").write_text(json.dumps(meta), "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(P, "MODELS", tmp_path / "models")
    untouched = (lib / "duet000002" / "meta.json").read_bytes()
    B.remove_duet_leftovers()
    assert "parts_stems" not in P.read_meta(lib / "duet000001")   # 值是 None 也要拿掉
    assert not (lib / "duet000001" / "male.wav").exists()
    assert (lib / "duet000002" / "meta.json").read_bytes() == untouched
