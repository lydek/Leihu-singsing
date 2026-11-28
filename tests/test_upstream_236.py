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


def test_unfinished_scan_waits_while_library_moving(scan):
    """fork（6b）：搬移歌曲庫中不排新工作，搬完的下一輪才排。"""
    B, P, sent = scan
    P.STORAGE["moving"] = True
    tried: set = set()
    assert B._unfinished_scan(tried) == 0 and sent == [] and tried == set()
    P.STORAGE["moving"] = False
    assert B._unfinished_scan(tried) == 2


def test_resume_and_unfinished_are_both_live_background(app_module, monkeypatch, tmp_path):
    """上游 2.3.6 的 resume（開程式後自動補排）和 fork 的 unfinished（重做全部歌曲，Codex r5-5）都是背景工作：
    直播中暫停，重開程式排回佇列時保留各自的標籤。"""
    import pipeline as P
    from leihu.web import background as B

    assert {"resume", "unfinished"} <= P.LIVE_BACKGROUND
    sent = []
    monkeypatch.setattr(B, "submit_unfinished", lambda sid, steps, label=None: sent.append(label))
    monkeypatch.setattr(P, "song_dir", lambda sid: tmp_path)
    monkeypatch.setattr(P, "read_meta", lambda d: {})
    B._resubmit("res0000001", "resume")
    B._resubmit("res0000002", "unfinished")
    assert sent == ["resume", "unfinished"]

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
