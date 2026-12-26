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
