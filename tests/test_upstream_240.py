"""上游 2.4.0 同步時 fork 的調整，和同步後審查（Codex CLI、另一個 Opus 審查者，2026-12-04）的修正 A～E。"""

from __future__ import annotations

import contextlib

import numpy as np
import pytest
from test_separation import CFG, _overlapping, fake_sep, song  # noqa: F401  fixture 共用


def _song(tmp_path, meta, name="song"):
    import pipeline as P

    d = tmp_path / name
    d.mkdir()
    P.write_meta(d, meta)
    return d


def test_split_note_switches_to_group_mode_unless_user_chose(app_module, tmp_path):
    """2.4.0 上游：很多句主唱很小時自動改用合唱模式、標記下次分析旋律要用；使用者自己選過的不動。
    審查 A：已經分析過旋律的歌同時標 pitch_stale；審查 B：2.3.x 選過的（只有 vocal_mode 這個 key）也算使用者選過。"""
    import pipeline as P

    stats = {"lines": 10, "weak": 5}
    d = _song(tmp_path, {"notes": [], "steps": {"pitch": True}})
    assert P._split_note(d, stats) is True
    meta = P.read_meta(d)
    assert meta["vocal_mode"] == "all" and meta["vocal_mode_auto"] and meta["group_auto_pending"] and meta["pitch_stale"]
    assert P._split_note(d, stats) is False   # 已經是合唱模式：不再切換

    new = _song(tmp_path, {"notes": [], "steps": {}}, "new")   # 新歌分離中：旋律還沒分析，不用標 pitch_stale
    assert P._split_note(new, stats) is True and "pitch_stale" not in P.read_meta(new)

    for name, meta in (("user", {"notes": [], "vocal_mode_user": True}), ("legacy", {"notes": [], "vocal_mode": None})):
        u = _song(tmp_path, meta, name)
        assert P._split_note(u, stats) is False, name
        meta = P.read_meta(u)
        assert meta.get("vocal_mode") is None and meta["split_suspect"] == 5 and "已自動改用合唱模式" not in meta["notes"][0]


def test_step_pitch_keeps_group_pending_until_pitch_written(app_module, monkeypatch, tmp_path):
    """審查 A：group_auto_pending、pitch_stale 在旋律寫好之後才清；分析失敗時留著，之後的補做仍用合唱模式重做。"""
    import pipeline as P

    d = _song(tmp_path, {"steps": {"pitch": True}, "vocal_mode": "all", "group_auto_pending": True, "pitch_stale": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda dd: np.zeros(16, np.float32))
    monkeypatch.setattr(P, "track_pitch", lambda y, cfg: (_ for _ in ()).throw(RuntimeError("顯示卡錯誤")))
    with pytest.raises(RuntimeError):
        P.step_pitch(d, {}, lambda *a: None)
    meta = P.read_meta(d)
    assert meta["group_auto_pending"] and meta["pitch_stale"]

    monkeypatch.setattr(P, "track_pitch", lambda y, cfg: np.full(4, 60.0))
    monkeypatch.setattr(P, "segment_notes", lambda midi: [])
    monkeypatch.setattr(P, "free_gpu", lambda: None)
    P.step_pitch(d, {}, lambda *a: None)
    meta = P.read_meta(d)
    assert "group_auto_pending" not in meta and "pitch_stale" not in meta and (d / "pitch.json").exists()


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


BASE = {"split_suspect": 4, "steps": {"separate": True, "pitch": True}}


@pytest.fixture
def scan(app_module, monkeypatch, tmp_path):
    """_lead_fix_scan 的假環境：假的寫入者登記（記下進出、可以設成拿不到），記下改 meta、排工作時是否在登記裡。"""
    import pipeline as P
    from leihu.web import background as B

    st = {"songs": [], "slot_ok": True, "active": False, "events": [], "hold": [], "missing": set()}

    @contextlib.contextmanager
    def slot():
        st["events"].append("enter")
        st["active"] = st["slot_ok"]
        try:
            yield st["slot_ok"]
        finally:
            st["active"] = False
            st["events"].append("exit")

    def song_dir(sid):
        if sid in st["missing"]:
            raise P.UserError("找不到這首歌")
        return sid

    def auto_group_old(d):
        assert st["active"], "改 meta.json 時要在寫入者登記裡"
        st["events"].append(("group", d))
        return True

    def submit(kind, sid, fn, label):
        assert st["active"], "排工作時要在寫入者登記裡"
        st["events"].append(("submit", sid, fn, label))

    monkeypatch.setattr(P, "LIB", tmp_path / "lib")
    monkeypatch.setattr(P, "list_songs", lambda: st["songs"])
    monkeypatch.setattr(P, "usage_score", lambda m, sl: 0)
    monkeypatch.setattr(P, "lead_fix_needed", lambda s: False)
    monkeypatch.setattr(P, "live_status", lambda *a, **k: {"hold": bool(st["hold"]) and st["hold"].pop(0)})
    monkeypatch.setattr(P, "library_write_slot", slot)
    monkeypatch.setattr(P, "song_dir", song_dir)
    monkeypatch.setattr(P, "auto_group_old", auto_group_old)
    monkeypatch.setattr(P, "process_song", lambda sid, steps: (sid, steps))
    monkeypatch.setattr(P, "lead_fix_job", lambda sid, after=None: sid)
    monkeypatch.setattr(B, "_busy", lambda sid: sid == "grp0000003")
    monkeypatch.setattr(B, "_PITCH_RETRIED", set())
    monkeypatch.setattr(B.jobs, "submit", submit)
    monkeypatch.setattr(B, "_setlist_read", lambda: {"items": []})
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))   # _lead_fix_scan 吞例外：出錯不能白過（T9）
    return B, P, st


def test_lead_fix_scan_auto_groups_old_songs_as_writer(scan):
    """fork：上游 2.4.0「舊歌改用合唱模式」照 fork 的掃描結構：登記成寫入者之後才改 meta、排工作，
    排隊中或處理中的歌（任何標籤）、使用者選過的（含 2.3.x 留下的 vocal_mode，審查 B）、旋律要補做的不走這條。"""
    B, _, st = scan
    st["songs"] = [{"id": "grp0000001", **BASE},
                   {"id": "grp0000002", **BASE, "vocal_mode_user": True},
                   {"id": "grp0000003", **BASE},   # 處理中
                   {"id": "grp0000004", **BASE, "pitch_stale": True},
                   {"id": "grp0000005", **BASE, "vocal_mode": None}]   # 2.3.x 按過「改回只用主唱」
    B._lead_fix_scan()
    assert st["events"] == ["enter", ("group", "grp0000001"), ("submit", "grp0000001", ("grp0000001", ["pitch"]), "leadfix"), "exit",
                            "enter", ("submit", "grp0000004", "grp0000004", "leadfix"), "exit"]


def test_lead_fix_scan_auto_group_skips_without_writer_slot(scan):
    """審查 D：搬移、切換歌曲庫中拿不到寫入者登記：不改 meta、不排工作。"""
    B, _, st = scan
    st["songs"], st["slot_ok"] = [{"id": "grp0000001", **BASE}], False
    B._lead_fix_scan()
    assert st["events"] == ["enter", "exit"]


def test_lead_fix_scan_stops_when_library_changes_while_waiting(scan, monkeypatch, tmp_path):
    """審查 D：等直播的期間歌曲庫換了：手上是舊的清單，這一輪結束，不改也不排。"""
    B, P, st = scan
    st["songs"], st["hold"] = [{"id": "grp0000001", **BASE}], [True]
    monkeypatch.setattr(B.time, "sleep", lambda s: monkeypatch.setattr(P, "LIB", tmp_path / "other"))
    B._lead_fix_scan()
    assert st["events"] == []


def test_lead_fix_scan_skips_song_deleted_while_waiting(scan):
    """審查 E：等直播的期間歌被刪了：跳過這首，後面的歌照常處理（原本整輪掃描中斷）。"""
    B, _, st = scan
    st["songs"], st["missing"] = [{"id": "grp0000001", **BASE}, {"id": "grp0000006", **BASE}], {"grp0000001"}
    B._lead_fix_scan()
    assert ("group", "grp0000006") in st["events"] and ("group", "grp0000001") not in st["events"]


def test_lead_gap_queues_pitch_when_switched_to_group_mode(app_module, monkeypatch, tmp_path):
    """fork：_lead_gap 檢查完沒有要搬、但自動改用合唱模式時，照上游排一次重新分析旋律。"""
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


def test_low_vram_standard_separation_says_why(song, fake_sep, monkeypatch):  # noqa: F811
    """審查 C：分離品質一律自動之後，顯示卡記憶體不到門檻（22）改用標準模型時，進度和歌曲下方都寫出原因。"""
    import pipeline as P

    labels = []
    monkeypatch.setattr(P, "vocal_model", lambda cfg: cfg["separation_model"])
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: False)
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda msg, frac=None: labels.append(msg))
    for stage in ("分離人聲與伴奏", "把人聲分成主唱與合音"):   # 2.4.0 審查：兩段各自標，拿掉任一段都要抓到
        assert any(x.startswith(stage) and P.LOW_VRAM_NOTE in x for x in labels), stage
    assert not any(P.NO_GPU_NOTE in x for x in labels)
    # 「高品質分離」只把主唱那段改成高品質：說明只講人聲與伴奏，不說整首用標準
    assert any("顯示卡記憶體不到 6 GB，人聲與伴奏用標準模式分離" in x for x in P.read_meta(song)["notes"])


@pytest.mark.parametrize(("cuda", "vram", "why"), [
    (False, True, "沒有偵測到顯示卡"),
    (True, False, "顯示卡記憶體不到 6 GB"),
    (True, True, "這次開程式已經連續失敗"),
])
def test_upgrade_separation_says_actual_reason(app_module, monkeypatch, cuda, vram, why):
    """2.4.0 審查：「用高品質人聲模型重做全部歌曲」不會用高品質時，錯誤訊息說出實際的原因（原本一律說沒有顯示卡或記憶體不夠）。"""
    import pipeline as P

    monkeypatch.setattr(P, "hqv_ready", lambda: True)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: "std_vocal.onnx")
    monkeypatch.setattr(P, "cuda_ok", lambda: cuda)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: vram)
    r = app_module.app.test_client().post("/api/upgrade-separation")
    assert r.status_code == 400 and why in r.get_json()["error"], r.get_json()


@pytest.mark.parametrize(("cuda", "vram", "why"), [
    (False, True, "沒有偵測到顯示卡"),
    (True, False, "顯示卡記憶體不到 6 GB"),
])
def test_upgrade_separation_no_download_without_gpu(app_module, monkeypatch, cuda, vram, why):
    """2.4.0.1 審查：沒有顯示卡或記憶體不夠時永遠不會用高品質，不能先下載約 640 MB 的模型才擋。"""
    import pipeline as P

    started = []
    monkeypatch.setattr(P, "hqv_ready", lambda: False)
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append(1))
    monkeypatch.setattr(P, "cuda_ok", lambda: cuda)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: vram)
    r = app_module.app.test_client().post("/api/upgrade-separation")
    assert r.status_code == 400 and why in r.get_json()["error"], r.get_json()
    assert not started


def test_upgrade_separation_downloads_when_gpu_ok(app_module, monkeypatch):
    """顯示卡夠、模型還沒下載：照舊開始下載，請使用者下載完再按一次。"""
    import pipeline as P

    started = []
    monkeypatch.setattr(P, "hqv_ready", lambda: False)
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append(1))
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    r = app_module.app.test_client().post("/api/upgrade-separation")
    assert r.status_code == 400 and "還在下載" in r.get_json()["error"], r.get_json()
    assert started
