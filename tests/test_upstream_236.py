"""上游 2.3.6 同步時 fork 的調整。"""

from __future__ import annotations

import pytest


@pytest.fixture
def scan(app_module, monkeypatch):
    """_unfinished_scan 只看 list_songs 和佇列：換成假的歌曲清單，記下排了哪些。"""
    import pipeline as P
    from leihu.web import background as B

    songs = [
        {"id": "unf0000001", "created": 2, "steps": {"import": True}},
        {"id": "unf0000002", "created": 1, "steps": {"import": True, "separate": True}},
        {"id": "unf0000003", "created": 3, "steps": {"import": True, "separate": True, "pitch": True}},
        {"id": "unf0000004", "created": 4, "steps": {"import": True}, "dl_cancelled": True},
        {"id": "unf0000005", "created": 5, "steps": {}},
    ]
    sent = []
    monkeypatch.setattr(P, "list_songs", lambda: songs)
    monkeypatch.setattr(B, "submit_unfinished", lambda sid, steps, label=None: sent.append((sid, steps, label)))
    monkeypatch.setitem(P.STORAGE, "moving", False)
    return B, P, sent


def test_unfinished_scan_queues_imported_but_unprocessed_songs(scan):
    """2.3.6 上游：音檔已下載、沒分離完或沒分析完旋律的歌，依匯入順序補排成背景工作 resume；同一次開程式不重排。"""
    B, _, sent = scan
    tried: set = set()
    assert B._unfinished_scan(tried) == 2
    assert sent == [("unf0000002", ["separate", "pitch"], "resume"), ("unf0000001", ["separate", "pitch"], "resume")]
    assert B._unfinished_scan(tried) == 0


def test_unfinished_scan_waits_while_library_moving(scan, monkeypatch):
    """fork（6b）：搬移歌曲庫中不排新工作，搬完的下一輪才排。"""
    B, P, sent = scan
    monkeypatch.setitem(P.STORAGE, "moving", True)   # 中途失敗也一定恢復（review-refactor-dimensions.md T10）
    tried: set = set()
    assert B._unfinished_scan(tried) == 0 and sent == [] and tried == set()
    monkeypatch.setitem(P.STORAGE, "moving", False)
    assert B._unfinished_scan(tried) == 2


@pytest.fixture
def queue(app_module, monkeypatch):
    """佇列換成空的；兩首存在的歌。"""
    import json
    import shutil

    import pipeline as P
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    ids = ["que0000001", "que0000002"]
    for sid in ids:
        (P.LIB / sid).mkdir(parents=True, exist_ok=True)
        (P.LIB / sid / "meta.json").write_text(json.dumps({"id": sid, "steps": {"import": True}}), "utf-8")
    yield common.jobs, ids
    for sid in ids:
        shutil.rmtree(P.LIB / sid, ignore_errors=True)


def test_resume_and_unfinished_survive_restart(queue):
    """上游 2.3.6 的 resume（開程式後自動補排）和 fork 的 unfinished（全部歌曲升級高品質分離，Codex r5-5）都是背景工作：
    直播中暫停；關程式時存進佇列快照（2.3.6 同步審查：上游的 _restorable 漏了 resume），重開排回來標籤照舊。"""
    import pipeline as P
    from leihu.web import background as B

    jobs, (a, b) = queue
    assert {"resume", "unfinished"} <= P.LIVE_BACKGROUND
    jobs.submit("process", a, lambda r: None, label="resume")
    jobs.submit("process", b, lambda r: None, label="unfinished")
    snap = B._queue_snapshot()
    assert snap == [{"song": a, "label": "resume"}, {"song": b, "label": "unfinished"}]
    jobs.pending.clear()
    jobs.state.clear()   # 當成重開練唱台：從快照排回去
    for it in snap:
        B._resubmit(it["song"], it["label"])
    assert [jobs.state[j]["label"] for j, _ in jobs.pending] == ["resume", "unfinished"]


def test_prioritize_queued_resume_runs_while_live(queue):
    """2.3.6 同步審查（複審 P3-4 的同一種情況）：直播中對自動補排的 resume 按「優先處理」，
    要取消後用步驟標籤重排，不能只移到最前面、直播中照樣暫停。"""
    jobs, (a, _) = queue
    import app

    old = jobs.submit("process", a, lambda r: None, label="resume")
    r = app.app.test_client().post(f"/api/songs/{a}/prioritize")
    assert r.status_code == 200 and r.get_json()["what"] == "process"
    new = r.get_json()["job"]
    assert jobs.state[old]["status"] == "cancelled" and jobs.state[new]["label"] == "separate,pitch"
    jid, _, _ = jobs._next(hold=True, slots=1)
    assert jid == new   # 直播中照樣開始

def test_to_taiwan_only_converts_lines_with_simplified(app_module):
    """2.3.6 上游：本來就是繁體的行不動（「擠回路邊」不會變「擠迴路邊」）；有簡體字的行才轉，轉出來的「迴」改回「回」。"""
    import pipeline as P

    assert P.to_taiwan("擠回路邊\n说回来") == "擠回路邊\n說回來"
    assert P.fix_hui_text("擠迴路邊，輪迴") == "擠回路邊，輪迴"


def test_fix_hui_library_uses_data_dir_and_library_writer(app_module, monkeypatch, tmp_path):
    """fork：記號放 P.DATA（S28，和 .duet_cleaned 一樣）；每首歌在 library_writer 裡處理（69：搬移中等搬完）。"""
    import contextlib

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    (lib / "hui0000001").mkdir(parents=True)
    data.mkdir()
    lrc = lib / "hui0000001" / "lyrics.lrc"
    lrc.write_text("[00:01.00]擠迴路邊\n[00:02.00]輪迴", "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    held = []

    @contextlib.contextmanager
    def writer(wait=True):
        held.append(True)
        yield
    monkeypatch.setattr(P, "library_writer", writer)
    B.fix_hui_library()
    assert lrc.read_text("utf-8") == "[00:01.00]擠回路邊\n[00:02.00]輪迴"
    assert held == [True] and (data / ".hui_fixed").exists() and not (P.ROOT / ".hui_fixed").exists()

def test_twp_fix_pairs_restores_words_changed_by_s2twp(app_module):
    """2.3.6 上游：用原文比對舊轉法（s2twp）和現在的轉法，把「開啟視窗」這類被換掉的詞改回來。"""
    import pipeline as P

    pairs = P.twp_fix_pairs("[00:01.00]打开窗口")
    assert P.apply_pairs("[00:01.00]開啟視窗", pairs) == "[00:01.00]打開窗口"


def test_twp_fix_library_uses_data_dir(app_module, monkeypatch, tmp_path):
    """fork：記號放 P.DATA（S28）；用目前的 P.LIB 取每首歌的位置。"""
    import json
    import threading

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    for sid in ("twp0000001", "twp0000002"):
        (lib / sid).mkdir(parents=True)
        (lib / sid / "lyrics_candidates.json").write_text("[]", "utf-8")
    data.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    ready = threading.Event()
    ready.set()
    monkeypatch.setattr(B, "_QUEUE_READY", ready)
    done = []
    monkeypatch.setattr(P, "twp_fix_song", lambda d: done.append(d) or 1)
    B.twp_fix_library()
    assert done == [lib / "twp0000001", lib / "twp0000002"]   # 寫入者在 twp_fix_song 寫回時才登記（2.3.6 審查）
    assert json.loads((data / ".twp_fixed.json").read_text("utf-8")) == {"done": True, "fixed": 2}
    assert not (P.ROOT / ".twp_fixed.json").exists()

def test_undo_misplaced_lead_replaces_both_stems_and_marks_stale(app_module, monkeypatch, tmp_path):
    """fork（69、70）：上游 2.3.6 的 undo_misplaced_lead 搬回合音時，和 fix_lead_gaps 一樣先讓 KEY 版本失效、
    標記旋律要重新分析，再兩軌一起換（不是 save_stem 兩次）。"""
    import numpy as np

    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    n = 10 * P.SR
    rng = np.random.default_rng(0)
    lead = (0.3 * rng.standard_normal((2, n))).astype(np.float32)
    back = (0.05 * rng.standard_normal((2, n))).astype(np.float32)
    back[:, 2 * P.SR:6 * P.SR] = 0.0   # 以前被整段搬到主唱、合音完全無聲的 4 秒（沒有歌詞）
    P.save_stem(d, "lead", lead)
    P.save_stem(d, "back", back)
    calls = []
    monkeypatch.setattr(P, "invalidate_variants", lambda dd: calls.append("invalidate"))
    monkeypatch.setattr(P, "update_meta", lambda dd, **kw: calls.append(("meta", kw)))
    monkeypatch.setattr(P, "_replace_stems", lambda dd, stems: calls.append(("replace", sorted(stems))))
    monkeypatch.setattr(P, "save_stem", lambda *a, **k: calls.append("save_stem"))
    sec = P.undo_misplaced_lead(d)
    assert sec >= 3.5
    assert calls == ["invalidate", ("meta", {"pitch_stale": True}), ("replace", ["back", "lead"]), "invalidate"]


def test_lead_fix_scan_rechecks_songs_moved_by_old_version(app_module, monkeypatch):
    """2.3.6 上游：以前（第 2 版）搬過的歌先排一次 leadfix，檢查有沒有把間奏誤搬到主唱；fork 的補做旋律照舊在前面。"""
    import pipeline as P
    from leihu.web import background as B

    songs = [{"id": "lfx0000001", "lead_fix": 2, "lead_fix_sec": 12.0},
             {"id": "lfx0000002", "lead_fix": 2, "lead_fix_sec": 0}]
    sent, read = [], []
    monkeypatch.setattr(P, "list_songs", lambda: songs)
    monkeypatch.setattr(P, "usage_score", lambda m, sl: 0)
    monkeypatch.setattr(P, "lead_fix_needed", lambda s: True)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    monkeypatch.setattr(P, "lead_fix_job", lambda sid, after=None: sid)
    monkeypatch.setattr(B.jobs, "find", lambda *a: None)
    monkeypatch.setattr(B.jobs, "submit", lambda kind, sid, fn, label: sent.append((sid, label)))
    monkeypatch.setattr(B, "_lead_gap", lambda sid: read.append(sid))
    monkeypatch.setattr(B, "_setlist_read", lambda: {"items": []})
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setitem(P.STORAGE, "moving", False)   # sleep 換掉了：別的測試留下 moving 會變成無限迴圈
    B._lead_fix_scan()
    assert sent == [("lfx0000001", "leadfix")] and read == ["lfx0000002"]

def test_twp_fix_song_keeps_lyrics_saved_while_fetching(app_module, monkeypatch, tmp_path):
    """2.3.6 同步審查 P1：連網抓原文期間使用者存了歌詞，寫回時要套在新的內容上，不能用連網前讀的蓋掉。"""
    import contextlib

    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    lrc = d / "lyrics.lrc"
    lrc.write_text("[00:01.00]開啟視窗\n", "utf-8")
    (d / "lyrics_candidates.json").write_text("[]", "utf-8")
    monkeypatch.setattr(P, "LIB", tmp_path)
    monkeypatch.setattr(P, "_applied_candidate", lambda dd: {"id": "lrclib:1"})
    held = []

    @contextlib.contextmanager
    def writer(wait=True):
        held.append("in")
        yield
    monkeypatch.setattr(P, "library_writer", writer)

    def fetch(cand):   # 等網路的時候，使用者加了一句並儲存（寫入者還沒登記：連網不佔著，2.3.6 審查）
        assert held == []
        lrc.write_text("[00:01.00]開啟視窗\n[00:02.00]新加的一句\n", "utf-8")
        return "[00:01.00]打开窗口"
    monkeypatch.setattr(P, "fetch_lyric_by_id", fetch)
    assert P.twp_fix_song(d) == 1
    assert lrc.read_text("utf-8") == "[00:01.00]打開窗口\n[00:02.00]新加的一句\n" and held == ["in"]


def test_twp_fix_library_retries_after_network_error(app_module, monkeypatch, tmp_path):
    """2.3.6 同步審查 P2：網路暫時失敗的歌下次開程式要再試，整輪做完不能記成完成；下次成功了才記完成。"""
    import contextlib
    import json
    import threading
    import urllib.error

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    for sid in ("twr0000001", "twr0000002"):
        (lib / sid).mkdir(parents=True)
        (lib / sid / "lyrics_candidates.json").write_text("[]", "utf-8")
    data.mkdir()
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    monkeypatch.setattr(P, "log_error", lambda *a, **k: None)
    ready = threading.Event()
    ready.set()
    monkeypatch.setattr(B, "_QUEUE_READY", ready)
    monkeypatch.setattr(P, "library_writer", lambda wait=True: contextlib.nullcontext())
    tries = []

    def fix(d):
        tries.append(d.name)
        if d.name == "twr0000002" and tries.count(d.name) == 1:
            raise urllib.error.URLError("timed out")
        return 1
    monkeypatch.setattr(P, "twp_fix_song", fix)
    flag = data / ".twp_fixed.json"
    B.twp_fix_library()
    assert json.loads(flag.read_text("utf-8")) == {"seen": ["twr0000001"], "fixed": 1}
    B.twp_fix_library()   # 下次開程式：只試沒成功的那首
    assert tries == ["twr0000001", "twr0000002", "twr0000002"]
    assert json.loads(flag.read_text("utf-8")) == {"done": True, "fixed": 2}


def test_hui_keeps_s2twp_words_for_twp(app_module):
    """2.3.6 同步審查：fix_hui_library 先跑，不能把舊版 s2twp 造出來的「迴圈」「遞迴」改成「回圈」「遞回」，
    留給 twp_fix_library 依原文改回「循環」。"""
    import pipeline as P

    assert P.fix_hui_text("無限迴圈的愛，遞迴") == "無限迴圈的愛，遞迴"
    assert P.fix_hui_text("擠迴路邊") == "擠回路邊"
    pairs = P.twp_fix_pairs("[00:01.00]无限循环的爱")
    assert P.apply_pairs(P.fix_hui_text("[00:01.00]無限迴圈的愛"), pairs) == "[00:01.00]無限循環的愛"
