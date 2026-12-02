"""上游 2.4.0 同步時 fork 的調整。"""

from __future__ import annotations

import contextlib


def _song(tmp_path, meta):
    import pipeline as P

    d = tmp_path / "song"
    d.mkdir()
    P.write_meta(d, meta)
    return d


def test_split_note_switches_to_group_mode_unless_user_chose(app_module, tmp_path):
    """2.4.0 上游：很多句主唱很小時自動改用合唱模式、標記下次分析旋律要用；使用者自己選過的不動。"""
    import pipeline as P

    stats = {"lines": 10, "weak": 5}
    d = _song(tmp_path, {"notes": []})
    assert P._split_note(d, stats) is True
    meta = P.read_meta(d)
    assert meta["vocal_mode"] == "all" and meta["vocal_mode_auto"] and meta["group_auto_pending"]
    assert P._split_note(d, stats) is False   # 已經是合唱模式：不再切換

    (tmp_path / "user").mkdir()
    u = tmp_path / "user"
    P.write_meta(u, {"notes": [], "vocal_mode_user": True})
    assert P._split_note(u, stats) is False
    meta = P.read_meta(u)
    assert meta.get("vocal_mode") is None and meta["split_suspect"] == 5 and "已自動改用合唱模式" not in meta["notes"][0]


def test_lead_fix_job_reanalyses_pitch_when_group_pending(app_module, monkeypatch, tmp_path):
    """fork：lead_fix_job 合併上游的 group_auto_pending 和 fork 的 stems_done、pitch_stale，沒有要搬的也重新分析旋律。"""
    import pipeline as P

    d = _song(tmp_path, {"group_auto_pending": True})
    calls = []
    monkeypatch.setattr(P, "song_dir", lambda sid: d)
    monkeypatch.setattr(P, "undo_misplaced_lead", lambda dd: 0)
    monkeypatch.setattr(P, "fix_lead_gaps", lambda dd: 0)
    monkeypatch.setattr(P, "step_pitch", lambda dd, cfg, report: calls.append("pitch"))
    report = lambda *a: None  # noqa: E731
    report.stems_done = lambda: calls.append("stems_done")
    P.lead_fix_job("grp0000001", after=lambda sid: calls.append(("after", sid)))(report)
    assert calls == ["stems_done", "pitch", ("after", "grp0000001")]


def test_lead_fix_scan_auto_groups_old_songs_as_writer(app_module, monkeypatch):
    """fork：上游 2.4.0「舊歌改用合唱模式」照 fork 的掃描結構：登記成寫入者才改 meta、排工作，
    排隊中或處理中的歌（任何標籤）、使用者選過的、旋律要補做的不走這條。"""
    import pipeline as P
    from leihu.web import background as B

    base = {"split_suspect": 4, "steps": {"separate": True, "pitch": True}}
    songs = [{"id": "grp0000001", **base},
             {"id": "grp0000002", **base, "vocal_mode_user": True},
             {"id": "grp0000003", **base},   # 處理中
             {"id": "grp0000004", **base, "pitch_stale": True}]
    sent, grouped, slots = [], [], []

    @contextlib.contextmanager
    def slot():
        slots.append(1)
        yield True

    monkeypatch.setattr(P, "list_songs", lambda: songs)
    monkeypatch.setattr(P, "usage_score", lambda m, sl: 0)
    monkeypatch.setattr(P, "lead_fix_needed", lambda s: False)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": False})
    monkeypatch.setattr(P, "library_write_slot", slot)
    monkeypatch.setattr(P, "song_dir", lambda sid: sid)
    monkeypatch.setattr(P, "auto_group_old", lambda d: grouped.append(d) or True)
    monkeypatch.setattr(P, "process_song", lambda sid, steps: (sid, steps))
    monkeypatch.setattr(P, "lead_fix_job", lambda sid, after=None: sid)
    monkeypatch.setattr(B, "_busy", lambda sid: sid == "grp0000003")
    monkeypatch.setattr(B, "_PITCH_RETRIED", set())
    monkeypatch.setattr(B.jobs, "submit", lambda kind, sid, fn, label: sent.append((sid, fn, label)))
    monkeypatch.setattr(B, "_setlist_read", lambda: {"items": []})
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    B._lead_fix_scan()
    assert grouped == ["grp0000001"]
    assert sent == [("grp0000001", ("grp0000001", ["pitch"]), "leadfix"), ("grp0000004", "grp0000004", "leadfix")]
    assert len(slots) == 2


def test_lead_gap_queues_pitch_when_switched_to_group_mode(app_module, monkeypatch, tmp_path):
    """fork：_lead_gap 檢查完沒有要搬、但自動改用合唱模式時，照上游排一次重新分析旋律。"""
    import numpy as np

    import pipeline as P
    from leihu.web import background as B

    d = _song(tmp_path, {"steps": {"pitch": True}})
    sent = []
    monkeypatch.setattr(P, "song_dir", lambda sid: d)
    monkeypatch.setattr(P, "read_audio", lambda *a, **k: np.zeros(10, np.float32))
    monkeypatch.setattr(P, "_lead_gap_gain", lambda *a: (None, 0.0, {"lines": 10, "weak": 5}))
    monkeypatch.setattr(P, "_lyric_spans", lambda dd: [])
    monkeypatch.setattr(P, "process_song", lambda sid, steps: (sid, steps))
    monkeypatch.setattr(B.jobs, "submit", lambda kind, sid, fn, label: sent.append((sid, fn, label)))
    assert B._lead_gap("grp0000001") is None
    assert sent == [("grp0000001", ("grp0000001", ["pitch"]), "leadfix")]
    assert P.read_meta(d)["vocal_mode"] == "all"
