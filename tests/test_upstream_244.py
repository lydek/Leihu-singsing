"""上游 2.4.4 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.4 同步」）。"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

SID = "upstr24401"
OLD = 999_999   # 秒：比所有閒置門檻都久


@pytest.fixture
def P(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "_SONG_CACHE", {})
    monkeypatch.setattr(P, "_SONG_CACHE_NEW", 0)
    monkeypatch.setattr(P, "SONG_CACHE_FILE", tmp_path / "cache.json")
    return P


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True, "separate": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def bg(app_module, monkeypatch):
    from leihu.web import background

    monkeypatch.setattr(background, "_LEAD_TRIED", set())
    monkeypatch.setattr(background, "_VARIANT_USED", {})
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    # 不看這台電腦有沒有開直播程式：hold 時掃描會一直等，上面的 sleep 又不等，會空轉停不下來
    monkeypatch.setattr(background.P, "live_status", lambda *a: {"hold": False})
    return background


def _file(p, age=OLD):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * 10)
    t = time.time() - age
    os.utime(p, (t, t))
    os.utime(p.parent, (t, t))
    return p


# ---------------------------------------------------------------- 需檢查清單


def test_old_check_list_is_filtered_with_the_new_standard(song, client, monkeypatch, P):
    import mms_align as M

    lines = [{"line": 0, "reasons": ["長音"], "low": []}, {"line": 1, "reasons": ["長音", "主唱聲音很小"], "low": []}]
    f = song / P.CHECK_FILE
    f.write_text(json.dumps({"lines": lines, "texts": ["一", "二"]}), "utf-8")
    assert client.get(f"/api/songs/{SID}/align/check").get_json()["lines"] == [lines[1]]
    monkeypatch.setattr(M, "CHECK_V", M.CHECK_V + 1)   # 之後再調標準：上一版的清單也要重新篩
    f.write_text(json.dumps({"v": M.CHECK_V - 1, "lines": lines, "texts": ["一", "二"]}), "utf-8")
    assert client.get(f"/api/songs/{SID}/align/check").get_json()["lines"] == [lines[1]]
    f.write_text(json.dumps({"v": M.CHECK_V, "lines": lines, "texts": ["一", "二"]}), "utf-8")   # 新標準標的：照列
    assert client.get(f"/api/songs/{SID}/align/check").get_json()["lines"] == lines


# ---------------------------------------------------------------- 指定為合音的段落


def test_back_ranges_are_reapplied_once_in_background(song, bg, monkeypatch, P):
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    sent = []
    monkeypatch.setattr(bg, "_submit_leadfix", lambda sid, lib0, job=None: sent.append((sid, job)) or True)
    bg._lead_fix_scan()
    bg._lead_fix_scan()
    assert sent == [(SID, P.back_ranges_job)]


def test_switching_library_checks_same_song_ids_again(song, bg, monkeypatch, P):
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    sent = []
    monkeypatch.setattr(bg, "_submit_leadfix", lambda sid, lib0, job=None: sent.append(sid) or True)
    bg._LEAD_TRIED.update({("lib", "別的歌曲庫"), ("ranges", SID)})
    bg._lead_fix_scan()
    assert sent == [SID]


def test_already_moved_back_ranges_are_only_marked(song, P):
    """fork：已經搬好的（back_ranges_done）補記版本就好，分軌不動，下次開程式不用再排。"""
    P.update_meta(song, back_ranges=[[1.0, 2.0]], back_ranges_done=[[1.0, 2.0]])
    assert P.apply_back_ranges(song) is False
    assert P.read_meta(song)["back_ranges_v"] == P.BACK_RANGES_V


def test_back_ranges_job_remakes_the_default_key(song, monkeypatch, P):
    monkeypatch.setitem(P.back_ranges_job.__globals__, "apply_back_ranges", lambda d: True)
    monkeypatch.setitem(P.back_ranges_job.__globals__, "step_pitch", lambda *a: None)
    after = []
    P.back_ranges_job(SID, after=after.append)(lambda *a: None)
    assert after == [SID]


def test_recently_edited_lyrics_wait_and_failures_are_not_reread(song, bg, monkeypatch, P):
    P.update_meta(song, lead_fix=P.LEAD_FIX_V)
    monkeypatch.setattr(P, "lead_fix_needed", lambda m: True)
    reads = []
    monkeypatch.setattr(bg, "_lead_gap", lambda sid: reads.append(sid))   # 讀不到：None
    (song / "lyrics.lrc").write_text("[00:01.00]一", "utf-8")
    bg._lead_fix_scan()
    assert reads == []   # 剛改過：等 10 分鐘
    os.utime(song / "lyrics.lrc", (time.time() - 700,) * 2)
    bg._lead_fix_scan()
    bg._lead_fix_scan()
    assert reads == [SID]


# ---------------------------------------------------------------- 自動清理


def test_clean_song_only_removes_what_can_be_remade(song, P):
    P.update_meta(song, key=2)
    ext = P.STEM_EXT
    keep = [_file(song / n) for n in (
        f"lead{ext}", "original.mp3", "lead.flac.bak", "lyrics_history/a.lrc", f"v2_k+2_s100/lead{ext}", "takes/1.wav", "takes/1.json")]
    gone = [_file(song / n) for n in (
        f"v2_k+1_s100/lead{ext}", f"v2_k+2_s90/lead{ext}", f"v_k+2_s100/lead{ext}", "_sep/a.wav", "x.tmp", "lead.tmp.flac",
        "takes/1.vocal_1.wav", "takes/1.preview.wav")]
    fresh = [_file(song / n, age=60) for n in (f"v2_k+3_s100/lead{ext}", "y.tmp", "takes/2.preview.wav")]
    assert P.clean_song(song) == 10 * len(gone)
    assert [p for p in keep + fresh if not p.exists()] == [] and [p for p in gone if p.exists()] == []


def test_clean_song_keeps_versions_used_lately_and_unreadable_songs(song, P):
    v = _file(song / f"v2_k+1_s100/lead{P.STEM_EXT}")
    assert P.clean_song(song, used=lambda: time.time() - 60) == 0 and v.exists()
    (song / "meta.json").unlink()   # 讀不到資料：不知道預設 KEY，什麼都不動
    assert P.clean_song(song) == 0 and v.exists()


def test_clean_song_keeps_originals_and_unknown_folders(song, bg, P):
    ext = P.STEM_EXT
    keep = [_file(song / n) for n in ("original.tmp", "original.tmp.wav", "v2_key_backup/a.wav", "v2_key_backup/a.tmp.wav", "_old_vocals/a.wav")]
    other = _file(P.LIB / "old-backup" / f"v2_k+1_s100/lead{ext}")   # 使用者自己放的資料夾，不是歌曲編號
    (P.LIB / "old-backup" / "meta.json").write_text("{}", "utf-8")
    try:
        bg._clean_library()
        assert all(p.exists() for p in [*keep, other])
    finally:
        shutil.rmtree(P.LIB / "old-backup")


def test_clean_song_never_half_deletes_a_stale_version(song, monkeypatch, P):
    """檔案正在讀、移不走時整份留著：只刪掉 .stale 的話，過期的分軌會被當成有效的。"""
    vd = song / "v2_k+1_s100"
    for s in P.STEMS:
        _file(vd / f"{s}{P.STEM_EXT}")
    _file(vd / P.VARIANT_STALE)
    with monkeypatch.context() as m:
        def locked(self, target):
            raise PermissionError
        m.setattr(type(vd), "rename", locked)
        assert P.clean_song(song) == 0
    assert P.variant_stale(vd) and not P.variant_ready(song, 1, 1.0)
    _file(song / "_old_v2_k+2_s100/lead.flac")   # 上次沒刪完的
    assert P.clean_song(song) > 0 and not vd.exists() and not list(song.glob("_old_*"))


def test_variant_reported_ready_is_not_cleaned(song, client, bg, monkeypatch, P):
    from leihu.web import common

    monkeypatch.setattr(common, "_VARIANT_USED", bg._VARIANT_USED)
    for s in P.STEMS:
        _file(song / f"v2_k+1_s100/{s}{P.STEM_EXT}")
    assert client.post(f"/api/songs/{SID}/variant", json={"key": 1, "speed": 1}).get_json() == {"ready": True}
    bg._clean_library()
    assert P.variant_ready(song, 1, 1.0)


def test_clean_library_protects_songs_in_uppercase_folders(bg, monkeypatch, P):
    """佇列和「最近用過」用小寫編號登記，資料夾名可能是大寫。"""
    d = P.LIB / "UPSTR24499"
    v = _file(d / f"v2_k+1_s100/lead{P.STEM_EXT}")
    (d / "meta.json").write_text("{}", "utf-8")
    try:
        bg._VARIANT_USED["upstr24499"] = time.time()
        bg._clean_library()
        assert v.exists()
        bg._VARIANT_USED.clear()
        with monkeypatch.context() as m:
            m.setattr(bg.jobs, "song_queued_or_running", lambda sid, **k: sid == "upstr24499")
            bg._clean_library()
        assert v.exists()
        bg._clean_library()
        assert not v.exists()
    finally:
        shutil.rmtree(d)


def test_clean_library_leaves_busy_songs_and_moving_library_alone(song, bg, monkeypatch, tmp_path, P):
    v = _file(song / f"v2_k+1_s100/lead{P.STEM_EXT}")
    with monkeypatch.context() as m:
        m.setattr(bg.vjobs, "song_queued_or_running", lambda sid, **k: sid == SID)
        bg._clean_library()
    assert v.exists()   # 正在轉 KEY
    with monkeypatch.context() as m:
        m.setitem(P.STORAGE, "moving", True)
        bg._clean_library()
    assert v.exists()   # 搬移中
    with monkeypatch.context() as m:
        m.setattr(P, "LIB", tmp_path / "usb")
        assert bg._clean_library() == 0   # 外接硬碟沒接上
    seen = []
    real = P.clean_song
    monkeypatch.setattr(P, "clean_song", lambda *a: seen.append(P._LIB_WRITERS[0]) or real(*a))
    bg._clean_library()
    assert not v.exists() and min(seen) >= 1   # 刪檔時登記成寫入者


# ---------------------------------------------------------------- 開啟加速


def test_song_cache_round_trip_and_tag(song, monkeypatch, P):
    first = {s["id"]: s for s in P.list_songs()}[SID]
    assert P.save_song_cache(min_new=1) is True and P.save_song_cache(min_new=1) is False
    P._SONG_CACHE.clear()
    P.load_song_cache()
    monkeypatch.setattr(P, "read_meta", lambda d: pytest.fail("沒變的歌不用重讀"))
    assert {s["id"]: s for s in P.list_songs()}[SID] == first
    P._SONG_CACHE.clear()
    monkeypatch.setattr(P, "_song_cache_tag", lambda: "換了歌曲庫或更新過程式")
    P.load_song_cache()
    assert P._SONG_CACHE == {}
    for bad in ("{壞掉", json.dumps({"tag": P._song_cache_tag(), "songs": {SID: [[1, 2, 3], None]}})):
        P.SONG_CACHE_FILE.write_text(bad, "utf-8")
        P.load_song_cache()   # 不能擋住啟動，也不能讓整份清單打不開
        assert P._SONG_CACHE == {}


def test_restore_skips_songs_already_queued(bg, downloads, monkeypatch):
    sent = []
    monkeypatch.setattr(bg, "yt_submit", lambda sid, url: sent.append(sid))
    monkeypatch.setattr(bg.jobs, "touched_songs", lambda: {SID})
    bg.resume_downloads()
    assert sent == [downloads]


def _unreadable(monkeypatch, path):
    """讀這個檔案、資料夾就丟網路磁碟斷線的錯誤；回傳的清單清空就恢復。"""
    stat, bad = os.stat, [str(path)]

    def bad_stat(p, *a, **k):
        if isinstance(p, (str, os.PathLike)) and os.fspath(p) in bad:
            raise OSError(22, "指定的網路名稱無法使用", str(p), 64)
        return stat(p, *a, **k)

    monkeypatch.setattr(os, "stat", bad_stat)
    return bad


def _locked(monkeypatch, P, song, name, bad):
    """清單快取裡已經有這首還在排隊的下載；bad 清空之前，它的 name 查得到、讀不了（防毒、備份程式鎖住）。"""
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "甲（排隊下載）", "source_url": "u", "dl_state": "queued", "created": -1}), "utf-8")
    (song / "lyrics.lrc").write_text("[00:01.00]一", "utf-8")
    P.list_songs()
    read = Path.read_text

    def read_text(self, *a, **k):
        if self == song / name and bad:
            raise PermissionError(13, "被鎖住", str(self))
        return read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)


@pytest.fixture
def downloads(song, P):
    """兩首還在排隊的下載：song 是舊版留下、沒記狀態的（要補寫），other 有記。"""
    other = P.LIB / "upstr24405"
    other.mkdir()
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "YouTube 下載中", "source_url": "u"}), "utf-8")
    (other / "meta.json").write_text(json.dumps({"id": other.name, "title": "乙（排隊下載）", "source_url": "u", "dl_state": "queued"}), "utf-8")
    yield other.name
    shutil.rmtree(other, ignore_errors=True)


@pytest.mark.parametrize("what", ["folder", "meta", "state", "library", "cached", "lyrics"])
def test_one_unreadable_song_does_not_stop_the_other_downloads(app_module, song, bg, queue, downloads, monkeypatch, P, what):
    """Codex、review-hub 審查：開程式時一首歌一時讀不到：其他排隊中的下載照樣接著跑，那首讀得到再排。
    原本列清單時就整個失敗，這次開程式都不會再下載。library：清單讀到一半斷線，後面的歌像不在。
    cached：歌在清單快取裡，meta.json 被鎖住也列得出來；lyrics：排的時候才讀不到（review-hub 審查）。"""
    waits, ready = [], P.library_ready
    bad = _unreadable(monkeypatch, {"folder": song, "meta": song / "meta.json"}.get(what, "x"))
    if what in ("cached", "lyrics"):
        _locked(monkeypatch, P, song, "meta.json" if what == "cached" else "lyrics.lrc", bad)
    if what == "state":
        real = P.set_dl_state

        def set_dl_state(d, state):
            if bad:
                raise PermissionError(13, "被鎖住", str(d))
            real(d, state)
        monkeypatch.setattr(P, "set_dl_state", set_dl_state)
    if what == "library":
        listing = P.list_songs
        monkeypatch.setattr(P, "list_songs", lambda *a: [m for m in listing(*a) if not bad or m["id"] != SID])
        monkeypatch.setattr(P, "library_ready", lambda: ready() and not (bad and bg._active_labels(downloads)))

    def labels():
        return [list(bg._active_labels(s).values()) for s in (SID, downloads)]

    def sleep(_s):
        waits.append(labels())
        if len(waits) == 2:
            bad.clear()

    monkeypatch.setattr(app_module.time, "sleep", sleep)
    app_module.restore()
    assert waits == [[[], ["youtube"]]] * 2 and labels() == [["youtube"], ["youtube"]]
    assert P.read_meta(song)["dl_state"] == "queued"


def test_downloads_wait_longer_each_time_the_list_cannot_be_read(app_module, song, bg, queue, downloads, monkeypatch, P):
    """整個清單讀不到（列到一半斷線）：一樣再試，間隔從 3 秒加到 60 秒，不會空轉。"""
    waits, listing = [], P.list_songs

    def list_songs(*a):
        if len(waits) < 7 and a:
            raise OSError(22, "指定的網路名稱無法使用")
        return listing(*a)

    monkeypatch.setattr(P, "list_songs", list_songs)
    monkeypatch.setattr(app_module.time, "sleep", waits.append)
    app_module.restore()
    assert waits == [3, 6, 12, 24, 48, 60, 60]
    assert [list(bg._active_labels(s).values()) for s in (SID, downloads)] == [["youtube"], ["youtube"]]


def test_waiting_downloads_stop_when_another_library_is_used(app_module, song, bg, queue, downloads, monkeypatch, P):
    """等讀得到時改用別的歌曲庫：不能再排，同編號的不是同一首。"""
    waits, gen, bad = [], P.library_gen(), _unreadable(monkeypatch, song)

    def sleep(_s):
        waits.append(1)
        bad.clear()
        monkeypatch.setattr(P, "library_gen", lambda: gen + 1)

    monkeypatch.setattr(app_module.time, "sleep", sleep)
    app_module.restore()
    assert len(waits) == 1 and bg._active_labels(SID) == {}


@pytest.mark.parametrize("how", ["cancelled", "failed"])
def test_download_that_ends_while_the_list_is_read_is_not_queued_again(song, bg, queue, downloads, monkeypatch, P, how):
    """Codex、review-hub 審查：隔一下再試時要重讀整個歌曲庫，讀的時候取消、失敗的下載不能又排回去（手上的清單還寫著排隊中）。"""
    q, _ = queue
    bg.resume_downloads()
    listing = P.pending_downloads

    def ended_meanwhile(*a):
        out, jid = listing(*a), q.find("process", downloads, "youtube")
        if how == "cancelled":
            assert q.cancel(jid)
        else:
            P.set_dl_state(P.song_dir(downloads), "failed")
            q.update(jid, status="error")
            q.pending[:] = [x for x in q.pending if x[0] != jid]
        return out

    monkeypatch.setattr(P, "pending_downloads", ended_meanwhile)
    bg.resume_downloads()
    assert bg._active_labels(downloads) == {} and list(bg._active_labels(SID).values()) == ["youtube"]


@pytest.mark.parametrize("what", [".", "meta.json"])
def test_queued_work_waits_for_a_song_that_cannot_be_read(app_module, song, bg, queue, monkeypatch, P, what):
    """Codex 審查：重開時歌曲庫讀得到、其中一首歌一時讀不到：排隊清單要留著它，讀得到再排回去。原本 3 秒後就從 queue.json 消失。"""
    _, save = queue
    save((SID, "upgrade"))
    entry, waits, bad = [{"song": SID, "label": "upgrade"}], [], _unreadable(monkeypatch, song / what)

    def saved():
        return json.loads(bg.QUEUE_FILE.read_text("utf-8"))

    def sleep(_s):
        assert bg._active_labels(SID) == {} and bg._QUEUE_READY.is_set()
        bg.save_queue()   # 背景每 3 秒存一次
        waits.append(saved())
        if len(waits) == 2:
            bad.clear()

    monkeypatch.setattr(app_module.time, "sleep", sleep)
    app_module.restore()
    bg.save_queue()
    assert waits == [entry] * 2 and saved() == entry
    assert list(bg._active_labels(SID).values()) == ["upgrade"] and bg._LEFT == []
    bg._LEFT.append({"song": "bbbbbb", "label": "max"})
    bg.save_queue(force=True)   # 換了歌曲庫：還沒排回去的是舊歌曲庫的
    assert saved() == entry and bg._LEFT == []


def test_saving_the_queue_does_not_wait_for_an_unreadable_song(bg, queue, monkeypatch, P):
    """Codex 審查：讀不到的那首可能每次都要等幾十秒：存佇列的執行緒不能去讀它，不然這段時間加的、取消的工作都沒存到。"""
    read, waits, song_dir = [], [], P.song_dir

    def sleep(_s):
        waits.append(1)
        if len(waits) == 2:
            raise StopIteration

    left = {"song": SID, "label": "upgrade"}
    bg._LEFT.append(left)
    bg._QUEUE_READY.set()
    monkeypatch.setattr(P, "song_dir", lambda sid: read.append(sid) or song_dir(sid))
    monkeypatch.setattr(P, "library_ready", lambda: True)
    monkeypatch.setattr(bg.time, "sleep", sleep)
    with pytest.raises(StopIteration):
        bg.queue_saver()
    assert json.loads(bg.QUEUE_FILE.read_text("utf-8")) == [left] and read == []


@pytest.mark.parametrize(("saved", "user", "after"), [
    (["separate,pitch,lyrics", "separate,pitch"], None, ["separate,pitch,lyrics", "separate,pitch"]),   # 前一個是這裡排回去的，不算使用者排的
    (["pitch"], {"status": "done"}, []),         # 使用者已經自己重做好了
    (["pitch"], {"status": "done", "skipped": True}, ["pitch"]),   # 工作自己決定不做：沒有做到
    (["pitch"], {"status": "error"}, ["pitch"]),
    (["pitch"], {"status": "cancelled"}, []),    # 使用者剛停掉同一種（review-hub 審查）
    (["pitch"], {"status": "running", "cancel": True}, []),   # 按了停止、還在收尾
    (["pitch"], {"status": "running", "cancel": True, "label": "separate,pitch"}, ["pitch"]),   # 停掉的是別種：不算做到
    (["upgrade"], {"status": "cancelled"}, ["upgrade"]),      # 停掉的是別種
    (["resume"], {"status": "cancelled", "label": "separate,pitch"}, []),   # 按「優先處理」又停掉：和自動補做是同樣的步驟（Codex 審查）
    (["upgrade"], {"status": "cancelled", "label": "separate,pitch"}, ["upgrade"]),   # 升級有自己的做法，不算同一種
    (["max"], {"status": "done", "label": "max"}, []),        # 有自己做法的也不重做（Codex 審查）
    (["upgrade"], {"status": "done", "label": "upgrade"}, []),
])
def test_work_that_waited_is_compared_with_what_the_user_did(app_module, song, bg, queue, monkeypatch, saved, user, after):
    """Codex 審查：讀不到、晚一點才排回去的：上次就有的不能漏，等的時候使用者做完、停掉的不再排。"""
    q, save = queue
    save(*((SID, x) for x in saved))
    real, waits = bg._resubmit, []

    def resubmit(sid, label):
        if label == saved[-1] and not waits:
            raise PermissionError(13, "被鎖住")
        return real(sid, label)

    def sleep(_s):
        waits.append(1)
        if user is not None:
            jid = q.submit("process", SID, lambda r: None, label="pitch")
            q.pending.clear()
            q.update(jid, **user)

    monkeypatch.setattr(bg, "_resubmit", resubmit)
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    app_module.restore()
    assert len(waits) == 1 and list(bg._active_labels(SID).values()) == after


@pytest.mark.parametrize("status", ["cancelled", "done"])
def test_work_the_user_handled_is_not_saved_for_the_next_start(bg, queue, monkeypatch, P, status):
    """Codex 審查：等的時候使用者自己停掉、做完的，下一次重試前就關掉程式：不能還留在 queue.json，重開又排回去。"""
    q, _ = queue
    monkeypatch.setattr(P, "library_ready", lambda: True)
    left = [{"song": SID, "label": "pitch"}, {"song": SID, "label": "upgrade"}]
    bg._LEFT.extend(left)
    bg._QUEUE_READY.set()
    bg.save_queue()
    assert json.loads(bg.QUEUE_FILE.read_text("utf-8")) == left
    jid = q.submit("process", SID, lambda r: None, label="pitch")
    q.pending.clear()
    q.update(jid, status=status)
    bg.save_queue()
    assert json.loads(bg.QUEUE_FILE.read_text("utf-8")) == left[1:]


def test_work_queued_by_the_user_while_restoring_still_counts(song, bg, queue, monkeypatch):
    """Codex 審查：排回第一個的時候使用者剛好按了高品質分離：不能當成這裡自己排的，不然第二個又會用一般設定分離一次。"""
    q, save = queue
    save((SID, "pitch"), (SID, "separate,pitch"))
    real = bg._resubmit

    def resubmit(sid, label):
        q.submit("process", SID, lambda r: None, label="max")
        return real(sid, label)

    monkeypatch.setattr(bg, "_resubmit", resubmit)
    bg.restore_queue()
    assert sorted(bg._active_labels(SID).values()) == ["max", "pitch"]


def test_old_download_cancelled_while_the_list_is_read_stays_cancelled(song, downloads, monkeypatch, P):
    """Codex 審查：舊版留下、沒記狀態的下載要補記：讀清單的時候剛好取消了，不能又寫成排隊中（重開會自動下載）。"""
    listing = P.list_songs

    def cancelled_meanwhile(*a):
        out = listing(*a)
        P.set_dl_state(song, "cancelled")
        return out

    monkeypatch.setattr(P, "list_songs", cancelled_meanwhile)
    assert {m["id"]: m["dl_state"] for m in P.pending_downloads()} == {SID: "cancelled", downloads: "queued"}
    assert P.read_meta(song)["dl_state"] == "cancelled" and P.read_meta(song)["dl_cancelled"]


def test_background_scans_leave_songs_that_wait_to_be_queued_again(song, bg, queue, monkeypatch, P):
    """review-hub 審查：上次的工作還等著排回去時，自動補做先排的話，同一首會分離兩次。"""
    q, _ = queue
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "甲", "steps": {"import": True}}), "utf-8")
    left = {"song": SID, "label": "separate,pitch"}
    bg._LEFT.append(left)
    tried: set = set()
    assert bg._unfinished_scan(tried) == 0 and bg._busy(SID) and not bg._busy("upstr24402")
    assert bg.retry_left(P.library_gen()) is False
    assert bg._unfinished_scan(tried) == 0 and len(q.of_song(SID)) == 1
    q.pending.clear()
    q.state.clear()
    assert bg._unfinished_scan(tried) == 1   # 沒有在等的：照樣補做


@pytest.mark.parametrize("requeued", ["before", "after"])
@pytest.mark.parametrize("noted", [True, False])
def test_queue_file_keeps_work_that_moves_from_waiting_to_queued(bg, queue, monkeypatch, requeued, noted):
    """存排隊清單時，等著的那個剛好排回去：不能兩邊都沒看到，漏在 queue.json 外面。
    noted=False：排了，還沒記成是這裡排的（review-hub 審查：當成使用者排的，兩邊都不算）。"""
    q, _ = queue
    left, in_order = {"song": SID, "label": "upgrade"}, q.in_order

    def requeue():
        jid = q.submit("process", SID, lambda r: None, label="upgrade")
        if noted:
            bg._OURS.add(jid)
            bg._LEFT.clear()

    def in_order_then_requeued():
        out = in_order()
        requeue()
        return out

    bg._LEFT.append(left)
    if requeued == "before":
        requeue()
    else:
        monkeypatch.setattr(q, "in_order", in_order_then_requeued)
    assert bg._queue_snapshot() == [left]


def test_retrying_lets_another_library_in_between_songs(bg, queue, monkeypatch, P):
    """Codex 審查：讀不到的一個一個試，中間可以換歌曲庫；換了就停，後面的不排進新的歌曲庫。"""
    gen, tried = P.library_gen(), []

    def resubmit(sid, _label):
        tried.append((sid, P._LIB_WRITERS[0]))
        monkeypatch.setattr(P, "library_gen", lambda: gen + 1)

    bg._LEFT.extend({"song": s, "label": "upgrade"} for s in ("aaaaaa", "bbbbbb"))
    monkeypatch.setattr(bg, "_resubmit", resubmit)
    writers = P._LIB_WRITERS[0]
    assert bg.retry_left(gen) is False
    assert tried == [("aaaaaa", writers + 1)] and P._LIB_WRITERS[0] == writers


def test_same_download_is_queued_once(app_module, monkeypatch):
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "find", lambda kind, sid, label="": "j1" if (kind, sid, label) == ("process", SID, "youtube") else None)
    monkeypatch.setattr(common.jobs, "submit", lambda *a, **k: "j2")
    assert common.yt_submit(SID, "u") == "j1" and common.yt_submit("upstr24402", "u") == "j2"


def test_same_download_requested_twice_at_once_is_queued_once(app_module, monkeypatch):
    from leihu.web import common

    queued = []

    def find(kind, sid, label=""):
        hit = queued[0] if queued else None
        time.sleep(0.05)   # 沒有鎖的話，兩邊都會在對方排進去之前查完
        return hit

    monkeypatch.setattr(common.jobs, "find", find)
    monkeypatch.setattr(common.jobs, "submit", lambda *a, **k: queued.append(f"j{len(queued)}") or queued[-1])
    ts = [threading.Thread(target=common.yt_submit, args=(SID, "u")) for _ in range(2)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert queued == ["j0"]


@pytest.fixture
def queue(bg, monkeypatch, tmp_path):
    """真的佇列（只排隊不執行）和空的 queue.json；回傳（佇列, 存檔）。"""
    q = bg.jobs
    monkeypatch.setattr(q, "state", {})
    monkeypatch.setattr(q, "pending", [])
    monkeypatch.setattr(q, "running", {})
    monkeypatch.setattr(bg, "QUEUE_FILE", tmp_path / "queue.json")
    monkeypatch.setattr(bg, "_QUEUE_READY", threading.Event())
    monkeypatch.setattr(bg, "_LEFT", [])
    monkeypatch.setattr(bg, "_OURS", set())
    return q, lambda *items: bg.QUEUE_FILE.write_text(json.dumps([{"song": s, "label": x} for s, x in items]), "utf-8")


@pytest.mark.parametrize(("mine", "saved", "again"), [
    ("separate,pitch", "resume", False),
    ("separate,pitch,lyrics", "upgrade", False),
    ("max", "upgrade", False),              # 再用一般設定分離一次會蓋掉高品質的結果
    ("max", "separate,pitch,lyrics", False),
    ("fine", "upgrade", False),
    ("separate,pitch", "all", True),        # 少了歌詞：照排
    ("back", "separate,pitch", True),       # 使用者排的是別的事：不能漏掉上次的
    ("unfinished", "separate,pitch", True),   # 可能只補旋律
    ("separate,pitch", "fine", True),
    ("upgrade", "pitch", True),             # 高品質停用時 upgrade 不會做：不能因為它漏掉旋律
    ("separate,pitch", "separate,", False),   # 存檔裡格式不對的標籤：認得的步驟已經包含就不重做
])
def test_restore_queue_skips_work_the_user_already_queued(song, bg, queue, mine, saved, again):
    q, save = queue
    save((SID, saved))
    q.submit("process", SID, lambda r: None, label=mine)
    bg.restore_queue()
    assert list(bg._active_labels(SID).values()) == [mine] + ([saved] if again else [])
    assert bg._QUEUE_READY.is_set()


def test_restore_queue_ignores_jobs_the_user_cancelled(song, bg, queue):
    """取消了的工作還沒被移出佇列：不能當成使用者排過，不然上次的工作就永久不見了。"""
    q, save = queue
    save((SID, "upgrade"))
    assert q.cancel(q.submit("process", SID, lambda r: None, label="separate,pitch"))
    bg.restore_queue()
    assert list(bg._active_labels(SID).values()) == ["upgrade"]


def test_restore_queue_sees_jobs_queued_while_restoring(song, bg, queue, monkeypatch):
    q, save = queue
    save(("upstr24402", "upgrade"), (SID, "separate,pitch,lyrics"), (SID, "separate,pitch"), ("upstr24403", "upgrade"))
    real = bg._resubmit

    def resubmit(sid, label):
        if sid == "upstr24402":   # 排回第一首時，使用者按了最後一首
            q.submit("process", "upstr24403", lambda r: None, label="separate,pitch")
            return None
        return real(sid, label)
    monkeypatch.setattr(bg, "_resubmit", resubmit)
    bg.restore_queue()
    assert list(bg._active_labels("upstr24403").values()) == ["separate,pitch"]
    assert list(bg._active_labels(SID).values()) == ["separate,pitch,lyrics", "separate,pitch"]   # 上次就有的兩種都排回


def test_restore_registers_as_library_writer(app_module, monkeypatch, P):
    seen = []
    monkeypatch.setattr(app_module, "resume_downloads", lambda: seen.append(P._LIB_WRITERS[0]))
    monkeypatch.setattr(app_module, "restore_queue", lambda *a: seen.append(P._LIB_WRITERS[0]))
    app_module.restore()
    assert len(seen) == 2 and min(seen) >= 1


def test_restore_waits_until_the_drive_with_the_library_is_plugged_in(app_module, song, bg, queue, monkeypatch, P, tmp_path):
    """歌曲庫在還沒接上的外接硬碟：上次的佇列留在 queue.json，接上後才排回去（原本每首都找不到，清單被存成空的）。"""
    _, save = queue
    save((SID, "upgrade"))
    saved, lib, waits = bg.QUEUE_FILE.read_bytes(), P.LIB, []

    def sleep(_s):
        waits.append(1)
        bg.save_queue()   # 背景每 3 秒存一次：還沒排回來不能蓋掉
        assert bg.QUEUE_FILE.read_bytes() == saved
        if len(waits) == 2:
            monkeypatch.setattr(P, "LIB", lib)

    monkeypatch.setattr(P, "LIB", tmp_path / "unplugged")
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    monkeypatch.setattr(app_module, "resume_downloads", lambda: None)
    app_module.restore()
    assert len(waits) == 2 and list(bg._active_labels(SID).values()) == ["upgrade"]
    assert bg._QUEUE_READY.is_set()


def test_restore_waits_until_the_queue_file_can_be_read(app_module, song, bg, queue, monkeypatch):
    """Codex 全面審查：開程式時 queue.json 剛好被防毒、備份程式鎖住：等得到再排回去。原本當成空的，接著存檔就把清單蓋掉。"""
    _, save = queue
    save((SID, "upgrade"))
    saved, real, waits = bg.QUEUE_FILE.read_bytes(), Path.read_text, []

    def read(self, *a, **k):
        if self == bg.QUEUE_FILE and len(waits) < 2:
            raise PermissionError(13, "x")
        return real(self, *a, **k)

    def sleep(_s):
        waits.append(1)
        bg.save_queue()
        assert bg.QUEUE_FILE.read_bytes() == saved

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    monkeypatch.setattr(app_module, "resume_downloads", lambda: None)
    app_module.restore()
    assert len(waits) == 2 and list(bg._active_labels(SID).values()) == ["upgrade"]


def test_a_queue_file_that_stays_unreadable_is_logged_once(app_module, song, bg, queue, monkeypatch, P, tmp_path):
    """全面審查：queue.json 一直讀不到：佇列沒排回、下載不接著跑，原本沒有任何紀錄。硬碟沒接上不算，設定畫面本來就會說。
    Codex 審查：記過之後才拔掉硬碟，每兩秒又記一次。"""
    _, save = queue
    save((SID, "upgrade"))
    lib, waits, logged = P.LIB, [], []

    def sleep(_s):
        waits.append(1)
        if len(waits) == 40:
            assert not logged
        monkeypatch.setattr(P, "LIB", lib if (len(waits) >= 40 and not logged) or len(waits) >= 75 else tmp_path / "unplugged")

    monkeypatch.setattr(P, "LIB", tmp_path / "unplugged")
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append(str(e)))
    monkeypatch.setattr(app_module, "read_queue", lambda: None if len(waits) < 80 else [])
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    monkeypatch.setattr(app_module, "resume_downloads", lambda: None)
    app_module.restore()
    assert len(waits) == 80 and len(logged) == 1 and "queue.json" in logged[0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的檔案鎖定")
def test_startup_waits_for_a_locked_settings_file(tmp_path):
    """Codex、全面審查：開程式時設定檔被防毒、備份程式鎖住：等到讀得到再繼續。原本約 1 秒就拿預設值跑：
    歌曲庫、模型在預設位置，上次按的「全部暫停」不算數，這時存設定還會把金鑰和歌曲庫位置蓋掉。"""
    import ctypes
    import subprocess
    from ctypes import wintypes

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"library_dir": str(tmp_path / "mine"), "models_dir": str(tmp_path / "ai"),
                               "queue_paused": True, "anthropic_api_key": "k"}), "utf-8")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(str(cfg), 0x80000000, 0, None, 3, 0, None)   # 不分享：別的程式讀不到
    assert h != wintypes.HANDLE(-1).value
    # 第一次讀設定檔時才說 go：光是載入套件就可能要好幾秒
    code = ("import pathlib\nreal, went = pathlib.Path.read_text, []\n"
            "def read(self, *a, **k):\n"
            "    if self.name == 'config.json' and not went:\n        went.append(print('go', flush=True))\n"
            "    return real(self, *a, **k)\n"
            "pathlib.Path.read_text = read\nimport pipeline as P\nfrom leihu.web.background import jobs\n"
            "print(P.LIB.name, P.MODELS.name, jobs.paused, flush=True)\njobs.set_paused(False)")
    env = {**os.environ, "LIANTAI_DATA": str(tmp_path), "LIANTAI_NO_BACKGROUND": "1", "LIANTAI_NO_JOBS": "1", "PYTHONUTF8": "1"}
    p = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).parents[1], env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert p.stdout.readline().strip() == "go"
        time.sleep(4)
        assert p.poll() is None
    finally:
        k32.CloseHandle(wintypes.HANDLE(h))
    out, _ = p.communicate(timeout=60)
    assert out.strip() == "mine ai True"
    saved = json.loads(cfg.read_text("utf-8"))
    assert (saved["library_dir"], saved["anthropic_api_key"], saved["queue_paused"]) == (str(tmp_path / "mine"), "k", False)


def test_settings_that_stay_locked_stop_the_start(monkeypatch, P, tmp_path):
    """一直讀不到：不啟動、寫明原因，不能拿預設值跑。"""
    cfg, real, now = tmp_path / "config.json", Path.read_text, [0.0]
    cfg.write_text(json.dumps({"library_dir": str(tmp_path / "mine")}), "utf-8")

    def read(self, *a, **k):
        if self == cfg:
            raise PermissionError(13, "x")
        return real(self, *a, **k)

    monkeypatch.setattr(P, "CONFIG_PATH", cfg)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    lib = P.LIB
    for use in (P._apply_storage, P.load_config):   # 啟動時走前一個；後一個沒有上次的內容時也不能回預設值，接著存就蓋掉了
        now[0] = 0.0
        with pytest.raises(SystemExit, match=r"設定檔.*沒有啟動"):
            use()
        assert P.CONFIG_WAIT <= now[0] < 90   # 桌面版只等伺服器 90 秒
    assert lib == P.LIB


def test_settings_file_missing_for_a_moment_does_not_replace_what_was_read(monkeypatch, P, tmp_path):
    """同步程式先刪再寫，中間被鎖住：沿用的是上次讀到的，不是「沒有檔案」的預設值。一開始就沒有檔案的，之後鎖住也不用等。"""
    cfg, real, locked = tmp_path / "config.json", Path.read_text, []

    def read(self, *a, **k):
        if self == cfg and locked:
            raise PermissionError(13, "x")
        return real(self, *a, **k)

    waits: list[float] = []
    monkeypatch.setattr(P, "CONFIG_PATH", cfg)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(time, "sleep", lambda s: waits.append(s) or locked.clear())
    default = P.load_config()["font"]   # 還沒有設定檔
    locked.append(1)
    assert P.load_config()["font"] == default
    locked.clear()
    cfg.write_text('{"font": "mine"}', "utf-8")
    assert P.load_config()["font"] == "mine"
    cfg.unlink()
    assert P.load_config()["font"] == default
    locked.append(1)
    assert P.load_config()["font"] == "mine"
    assert not waits


def test_hotkeys_do_not_fall_back_to_the_defaults_while_the_settings_are_locked(monkeypatch, tmp_path):
    """全面審查：註冊快捷鍵那一刻設定檔被鎖住：原本當成空的，關掉的全域快捷鍵會打開、改過的按鍵變回預設，直到設定檔再改。"""
    import ctypes
    from types import SimpleNamespace

    import desktop
    import hotkeys as HK

    cfg, real, locked, now = tmp_path / "config.json", Path.read_text, [1], [100.0]
    reg: dict[int, tuple] = {}
    seen, act = [], next(iter(HK.current({})))

    def read(self, *a, **k):
        if self == cfg and locked:
            raise PermissionError(13, "x")
        return real(self, *a, **k)

    def write(data, at):
        cfg.write_text(json.dumps(data), "utf-8")
        os.utime(cfg, (at, at))

    def sleep(_s):   # 迴圈走一輪：記下現在註冊了哪些，再換下一種情況
        seen.append(dict(reg))
        now[0] += 0.5
        if len(seen) == 10:
            raise KeyboardInterrupt
        steps.get(len(seen), lambda: None)()

    steps = {
        2: locked.clear,   # 讀得到了：使用者關掉了全域快捷鍵
        4: lambda: write({"hotkeys": {act: "Ctrl+Alt+F9"}}, 200),
        6: lambda: (write({"hotkeys": {act: "Ctrl+Alt+F8"}}, 300), locked.append(1)),
        8: locked.clear,
    }
    write({"global_hotkeys": False}, 100)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(desktop, "DATA", tmp_path)
    monkeypatch.setattr(desktop, "HOTKEY_STATUS", tmp_path / "status.json")
    monkeypatch.setattr(desktop, "HOTKEY_PAUSE", tmp_path / "pause")
    monkeypatch.setattr(desktop, "time", SimpleNamespace(time=lambda: now[0], sleep=sleep))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(
        PeekMessageW=lambda *a: 0, UnregisterHotKey=lambda _w, i: reg.pop(i, None),
        RegisterHotKey=lambda _w, i, mod, vk: reg.__setitem__(i, (mod, vk)) or 1)), raising=False)
    with pytest.raises(KeyboardInterrupt):
        desktop.global_hotkeys(None)
    keys = [{v[1] for v in r.values()} for r in seen]
    assert not any(keys[:4])                       # 鎖住時、讀到「關掉」之後：都沒有註冊
    assert 0x78 in keys[4]                         # F9
    assert keys[6] == keys[7] == keys[5] and 0x77 not in keys[7]   # 又被鎖住：先照原本的
    assert 0x77 in keys[8] and 0x78 not in keys[8]                 # 讀得到就換成 F8


@pytest.mark.parametrize(("text", "want"), [(None, {}), ("{", {}), ("[]", {}), ('{"a": 1}', {"a": 1})])
def test_hotkey_settings_that_are_missing_or_broken_use_the_defaults(monkeypatch, tmp_path, text, want):
    import desktop

    monkeypatch.setattr(desktop, "DATA", tmp_path)
    if text is not None:
        (tmp_path / "config.json").write_text(text, "utf-8")
    assert desktop.hotkey_config() == want


def test_unreadable_settings_that_do_not_exist_or_are_broken_use_the_defaults(monkeypatch, P, tmp_path):
    """沒有設定檔、內容壞掉（不是 UTF-8）：照樣用預設位置，不能一直說歌曲庫不在。"""
    for k in ("LIB", "MODELS"):
        monkeypatch.setattr(P, k, getattr(P, k))
    monkeypatch.setattr(P, "DEFAULT_LIB", tmp_path / "default")
    for text in (None, b"\xff\xfe{", b"{"):
        cfg = tmp_path / f"{text}.json".replace("\\", "")
        if text is not None:
            cfg.write_bytes(text)
        monkeypatch.setattr(P, "CONFIG_PATH", cfg)
        P._apply_storage()
        P.ensure_lib()
        assert P.library_ready() and tmp_path / "default" == P.LIB
        P.LIB.rmdir()


def test_queue_is_not_saved_while_the_library_is_unplugged(song, bg, queue, monkeypatch, P, tmp_path):
    """用到一半硬碟斷線：排著的會一個個失敗，這時把清單存成空的，接回來重開就沒得繼續。"""
    _, save = queue
    save((SID, "upgrade"))
    saved, lib = bg.QUEUE_FILE.read_bytes(), P.LIB
    bg._QUEUE_READY.set()
    monkeypatch.setattr(P, "LIB", tmp_path / "unplugged")
    bg.save_queue()
    assert bg.QUEUE_FILE.read_bytes() == saved
    monkeypatch.setattr(P, "LIB", lib)
    bg.save_queue()
    assert json.loads(bg.QUEUE_FILE.read_text("utf-8")) == []


def test_library_on_a_locked_drive_counts_as_missing(app_module, song, bg, queue, client, monkeypatch, P, tmp_path):
    """review-hub 審查：BitLocker 還沒解鎖、外接硬碟讀寫出錯時，Path.is_dir()、exists() 會丟例外（Python 3.11）：
    程式開不起來，或背景執行緒停掉，之後排的工作都不會存。要和沒接上一樣處理。"""
    _, save = queue
    save((SID, "upgrade"))
    saved, locked, waits, stat = bg.QUEUE_FILE.read_bytes(), str(P.LIB), [], os.stat

    def bad_stat(p, *a, **k):
        if isinstance(p, (str, os.PathLike)) and os.fspath(p).startswith(locked) and len(waits) < 2:
            raise OSError(0, "磁碟機已被 BitLocker 磁碟機加密鎖定", str(p), -2144272384)
        return stat(p, *a, **k)

    def sleep(_s):
        bg.save_queue()
        assert bg.QUEUE_FILE.read_bytes() == saved
        waits.append(1)

    monkeypatch.setattr(os, "stat", bad_stat)
    with pytest.raises(OSError):
        P.LIB.is_dir()   # 真的會丟例外，下面才有意義
    monkeypatch.setattr(P, "DEFAULT_LIB", tmp_path / "default")   # 歌曲庫在自訂位置
    cfg = {**P.load_config(), "storage_old": [locked], "storage_print": {locked: "x"}}
    monkeypatch.setattr(P, "load_config", lambda: cfg)
    with pytest.raises(P.UserError):
        P.ensure_lib()   # app.main() 接得住：照常啟動
    with pytest.raises(P.LibraryMissing):
        P.song_dir(SID)
    with pytest.raises(P.UserError):
        P.adopt_storage(locked)
    info = P.storage_info()   # 設定畫面要打得開，才能換位置
    assert info["library_missing"] and info["old"] == [] and P.list_songs() == [] and P.clear_false_recheck() == 0
    P.storage_report()
    assert bg._clean_library() == 0
    bg._QUEUE_READY.set()
    bg.save_queue()
    assert bg.QUEUE_FILE.read_bytes() == saved
    bg._QUEUE_READY.clear()
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    monkeypatch.setattr(app_module, "resume_downloads", lambda: None)
    app_module.restore()
    assert len(waits) == 2 and list(bg._active_labels(SID).values()) == ["upgrade"]


@pytest.mark.parametrize("fails", [1, 99])
def test_a_song_folder_that_cannot_be_read_is_not_called_deleted(song, client, monkeypatch, P, fails):
    """review-hub 審查：歌曲庫在網路磁碟、閒置後第一次讀取失敗（WinError 64）：再看一次就讀得到，照樣存。
    一直讀不到要回 503，畫面留著歌詞再送；說「找不到這首歌」（400）的話，畫面會丟掉還沒存到的歌詞。"""
    d, stat, left = str(P.LIB / SID), os.stat, [fails]

    def bad_stat(p, *a, **k):
        if left[0] and isinstance(p, (str, os.PathLike)) and os.fspath(p) == d:
            left[0] -= 1
            raise OSError(22, "指定的網路名稱無法使用", d, 64)
        return stat(p, *a, **k)

    monkeypatch.setattr(os, "stat", bad_stat)
    r = client.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]改好的"})
    left[0] = 0
    assert r.status_code == (200 if fails == 1 else 503), r.json
    assert ("改好的" in (song / "lyrics.lrc").read_text("utf-8") if fails == 1 else "請稍後再試" in r.json["error"])
    assert client.put("/api/songs/nosuchsong1/lyrics", json={"lrc": "x"}).status_code == 400   # 真的沒有這首：不用再送


def test_old_queue_is_dropped_when_another_library_is_used_while_waiting(app_module, song, bg, queue, client, monkeypatch, P, tmp_path):
    """等硬碟接上時改用別的歌曲庫：舊的佇列不能排進新的（同編號的不是同一首），馬上關掉也不能留在 queue.json。"""
    _, save = queue
    save((SID, "upgrade"))
    lib, waits = P.LIB, []
    monkeypatch.setitem(P.STORAGE, "adopt_gen", P.library_gen())   # 測完還原
    monkeypatch.setattr(P, "adopt_storage", lambda path: (monkeypatch.setattr(P, "LIB", lib), {"library": str(lib)})[1])

    def sleep(_s):
        waits.append(1)
        if len(waits) == 1:
            assert client.post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
            assert json.loads(bg.QUEUE_FILE.read_text("utf-8")) == []

    monkeypatch.setattr(P, "LIB", tmp_path / "unplugged")
    monkeypatch.setattr(app_module.time, "sleep", sleep)
    monkeypatch.setattr(app_module, "resume_downloads", lambda: waits.append("downloads"))
    app_module.restore()
    assert waits.count("downloads") == 0 and bg._active_labels(SID) == {}


def test_find_instance_skips_free_ports_without_connecting(monkeypatch):
    import desktop

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        tried = []
        monkeypatch.setattr(desktop, "running_instance", lambda p: tried.append(p) or p == port)
        assert desktop.port_busy(port)
        assert desktop.find_instance(port, 3) == port and tried == [port]
    monkeypatch.setattr(desktop, "port_busy", lambda p: False)
    monkeypatch.setattr(desktop, "_listening", lambda p: pytest.fail("空的埠不用連線"))
    assert desktop.find_instance(port, 3) is None


# ---------------------------------------------------------------- 響度


def test_combo_loudness_matches_the_real_mix(song, P):
    """fork：分段濾波、用內積推算的 7 種組合，和真的混起來量的一樣。長度不是整段的倍數、三軌長短不同也要對。"""
    import numpy as np

    r = np.random.default_rng(0)
    n = int(P.SR * 23.37)
    t = np.arange(n) / P.SR
    base = np.sin(2 * np.pi * 220 * t) * 0.1 * (1 + np.sin(t))
    ys = {k: np.stack([base * g + r.standard_normal(n) * 0.02, base * 0.3]).astype(np.float32) for k, g in zip(P.STEMS, (1, -0.5, 0.7), strict=True)}
    ys["inst"] = ys["inst"][:, :-1234]
    for k, y in ys.items():
        P.save_stem(song, k, y)
    P.save_stem(song, "mix", ys["lead"])
    ys = {k: P.read_audio(P.stem_path(song, k)) for k in P.STEMS}
    got = P.measure_stem_loudness(song)["combo_lufs"]
    m = min(y.shape[1] for y in ys.values())
    assert len(got) == 7
    for key, v in got.items():
        mix = sum(ys[k][:, :m].astype(np.float64) for k, on in zip(P.STEMS, key, strict=True) if on == "1")
        assert v == pytest.approx(P.integrated_loudness(mix, P.SR), abs=0.011), key


def _whole_song_block_power(P, y, sr):
    """改成分段濾波前的算法：整首一次濾波、逐取樣累加。"""
    import numpy as np
    from scipy.signal import lfilter

    x = np.atleast_2d(np.asarray(y, dtype=np.float64))
    for b, a in P._k_weight(sr):
        x = lfilter(b, a, x, axis=1)
    block, step = int(0.4 * sr), int(0.1 * sr)
    p2 = np.cumsum(np.concatenate([np.zeros((x.shape[0], 1)), x ** 2], axis=1), axis=1)
    idx = np.arange(1 + (x.shape[1] - block) // step) * step
    return ((p2[:, idx + block] - p2[:, idx]) / block).sum(axis=0)


@pytest.mark.parametrize("sr", [44100, 48000])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("seconds", [0.4, 10.0, 10.25, 23.37])   # 一段 10 秒：剛好一段、跨一段、跨兩段
def test_loudness_same_as_filtering_the_whole_song(P, sr, channels, seconds):
    import numpy as np

    n = round(sr * seconds)
    t = np.arange(n) / sr
    y = np.random.default_rng(0).standard_normal((channels, n)) * 0.02
    y += 0.2 * np.sin(2 * np.pi * 110 * t) * (1 + np.sin(2 * np.pi * 0.13 * t))   # 忽大忽小，段落交界也有聲音
    y = (y if channels == 2 else y[0]).astype(np.float32)   # 單聲道是一維
    want = _whole_song_block_power(P, y, sr)
    got = P._block_power(y, sr)
    assert got.shape == want.shape and np.allclose(got, want, rtol=1e-8, atol=0)
    assert abs(P.integrated_loudness(y, sr) - P._loudness_of(want)) < 0.01


@pytest.mark.parametrize("sr", [44100, 48000])
@pytest.mark.parametrize("shape", [(), (2,)])
def test_loudness_none_when_too_short_or_silent(P, sr, shape):
    import numpy as np

    short = int(0.4 * sr) - 1
    assert P._block_power(np.ones((*shape, short), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.ones((*shape, short), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.zeros((*shape, 0), dtype=np.float32), sr) is None
    assert P.integrated_loudness(np.zeros((*shape, sr * 12), dtype=np.float32), sr) is None


def test_opening_a_song_waits_for_the_background_measurement(song, client, monkeypatch, P):
    """背景正在第一次量這首：開歌時不同時再量一次，讓畫面等它量好；沒在量就照常量，量的時候背景也看得到。"""
    from leihu.web import library

    P.update_meta(song, lufs=-14.0, acapella=False)
    seen = []
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: seen.append(SID in library._LOUD_BUSY) or P.read_meta(d))
    monkeypatch.setattr(library, "_LOUD_BUSY", {SID})
    assert client.get(f"/api/songs/{SID}").get_json()["loudness_stale"] is True
    assert seen == [] and {SID} == library._LOUD_BUSY   # 背景的記號留著
    library._LOUD_BUSY.clear()
    assert client.get(f"/api/songs/{SID}").status_code == 200
    assert seen == [True] and not library._LOUD_BUSY


def test_opening_a_song_refreshes_stale_loudness_in_background(song, client, monkeypatch, P):
    from leihu.web import library

    P.update_meta(song, lufs=-14.0, acapella=False, combo_lufs={"111": -14.0}, combo_lufs_sig="舊的")
    for k in ("mix", *P.STEMS):
        _file(song / f"{k}{P.STEM_EXT}")
    done, writers = threading.Event(), []
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: (writers.append(P._LIB_WRITERS[0]), done.set()))
    assert client.get(f"/api/songs/{SID}").status_code == 200
    assert done.wait(5) and len(writers) == 1 and writers[0] >= 1
    for _ in range(100):
        if SID not in library._LOUD_BUSY:
            break
        time.sleep(0.02)
    assert SID not in library._LOUD_BUSY


# ---------------------------------------------------------------- 其他


def test_error_log_rotates_and_survives_a_locked_file(monkeypatch, tmp_path, P):
    monkeypatch.setattr(P, "DATA", tmp_path)
    log = tmp_path / "logs" / "lyrics.log"
    log.parent.mkdir()
    log.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    with monkeypatch.context() as m:
        def locked(*a):
            raise PermissionError
        m.setattr(P.os, "replace", locked)
        P.log_error("a", ValueError("鎖住"))
    assert "鎖住" in log.read_text("utf-8")
    P.log_error("b", ValueError("換新"))
    assert log.stat().st_size < 1000 and (log.parent / "lyrics.log.old").exists()


def test_splash_is_replaced_and_falls_back_when_not_ready():
    """fork：啟動畫面不能留在上一頁；換不過去才退回 load_url，不能當成啟動失敗。"""
    import desktop

    class Window:
        def __init__(self, ready):
            self.ready, self.calls = ready, []

        def evaluate_js(self, js):
            if not self.ready:
                raise RuntimeError("not ready")
            self.calls.append(js)

        def load_url(self, url):
            self.calls.append(("load", url))

    ok, slow = Window(True), Window(False)
    desktop.leave_splash(ok, "http://127.0.0.1:1/")
    desktop.leave_splash(slow, "http://127.0.0.1:1/")   # 不丟例外
    assert ok.calls == ["location.replace('http://127.0.0.1:1/')"]
    assert slow.calls == [("load", "http://127.0.0.1:1/")]


@pytest.mark.skipif(sys.platform != "win32", reason="訊息視窗只有 Windows")
@pytest.mark.parametrize(("busy", "answer", "closes", "asked"), [("", 7, True, 0), (None, 7, True, 0), ("正在錄音", 7, False, 1), ("正在錄音", 6, True, 1),
                                                                  ("歌詞還沒存好", 7, False, 1)])
def test_closing_the_window_asks_when_a_recording_would_be_lost(monkeypatch, busy, answer, closes, asked):
    """錄音、歌詞還沒存好時關視窗：先問，選「否」就不關；沒有要存的不多問（project-audit-2.4.4.2.md M6）。"""
    import ctypes
    import types

    import desktop

    shown = []
    user32 = types.SimpleNamespace(MessageBoxW=lambda _h, msg, _t, flags: (shown.append((msg, flags)), answer)[1])
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32))
    api = desktop.Api("http://127.0.0.1:1")
    api.set_busy(busy)
    assert api._confirm_close() is closes   # pywebview：處理函式回傳 False 才會取消關閉
    assert len(shown) == asked
    if asked:
        assert busy in shown[0][0] and "錄音會" not in shown[0][0] and shown[0][1] & 0x100   # 預設按鈕是「否」


@pytest.mark.skipif(sys.platform != "win32", reason="訊息視窗只有 Windows")
def test_closing_the_window_asks_the_server_about_exports_and_moves(monkeypatch, app_module):
    """匯出、搬移還沒做完：關視窗會結束程式，先問。直接問伺服器：網頁要等下一次輪詢才知道，在說明頁時也不會講。"""
    import ctypes
    import threading
    import types

    from werkzeug.serving import make_server

    import desktop
    from leihu.web.common import jobs

    monkeypatch.setattr(jobs, "state", {})   # 佇列是共用的：別的測試排的匯出還留著，也會被問到
    monkeypatch.setattr(jobs, "pending", [])
    shown = []
    user32 = types.SimpleNamespace(MessageBoxW=lambda _h, msg, *_: (shown.append(msg.split("，")[0]), 7)[1])
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32))
    srv = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    api = desktop.Api(f"http://127.0.0.1:{srv.server_port}")
    ids = []
    try:
        def add(kind):
            ids.append(jobs.submit(kind, "e2eclose", lambda report: None, label="x"))   # 測試的佇列只排隊、不執行
            return ids[-1]

        add("process")   # 處理歌曲：下次開會接著做，不問
        assert api._confirm_close() is True and shown == []
        add("storage")
        assert api._confirm_close() is False
        export = add("export")
        assert api._confirm_close() is False
        shared = desktop.Api(api._base, own=False)   # 共用別的練唱台開的伺服器：關這個視窗不會停，不問
        assert shared._confirm_close() is True and len(shown) == 2
        api.set_busy("正在錄音")
        assert api._confirm_close() is False
        assert shown == ["歌曲庫、模型還沒搬完", "匯出還沒做完", "正在錄音"]
        api.set_busy()
        jobs.cancel(export)
        jobs.cancel(ids[1])
        assert api._confirm_close() is True and len(shown) == 3
    finally:
        for i in ids:
            jobs.cancel(i)
        srv.shutdown()
        srv.server_close()


def _desktop_log_in_memory(monkeypatch):
    """desktop.main() 會切換工作目錄、把輸出改寫到 logs/desktop.log：測試不寫真的記錄檔，結束後都還原。"""
    import io
    import sys

    import desktop

    monkeypatch.setattr(desktop, "open_log", lambda name: io.StringIO())
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    monkeypatch.chdir(desktop.ROOT)


def _main_window(monkeypatch):
    """用假的 pywebview 跑 desktop.main()，回傳 (js_api, 視窗)。"""
    import sys
    import types

    import desktop

    class Hook(list):
        def __iadd__(self, f):
            self.append(f)
            return self

    made = []
    window = types.SimpleNamespace(events=types.SimpleNamespace(before_load=Hook(), loaded=Hook(), closing=Hook()))
    fake = types.SimpleNamespace(create_window=lambda *a, js_api, **k: (made.append(js_api), window)[1],
                                 start=lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setitem(sys.modules, "webview.platforms", types.SimpleNamespace(winforms=types.SimpleNamespace(renderer="edgechromium")))
    for name, value in {"set_app_id": None, "already_running": False, "find_instance": 1, "set_window_icon": None}.items():
        monkeypatch.setattr(desktop, name, lambda *a, value=value: value)
    monkeypatch.setattr(desktop.os, "_exit", lambda code: None)
    _desktop_log_in_memory(monkeypatch)
    desktop.main()
    return made[0], window


def test_js_api_exposes_only_functions(monkeypatch):
    """2.4.4.1 實測：主視窗掛在 Api 的公開屬性上，pywebview 每次載入頁面都走訪整個 .NET 視窗，啟動或點設定時卡死。"""
    api, _ = _main_window(monkeypatch)
    assert {n for n in dir(api) if not n.startswith("_")} == {"pick_folder", "set_busy"}


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 用 WebView2")
@pytest.mark.parametrize("opened, existing", [(True, False), (False, False), (True, True), (False, True)])
def test_without_webview2_the_browser_is_used(monkeypatch, opened, existing):
    """沒有 WebView2：pywebview 會改用 IE 的核心，畫面整片空白。改用瀏覽器開，留一個訊息視窗，按「確定」才關伺服器。
    伺服器是別人開的就不用留；瀏覽器打不開（沒有預設瀏覽器）時一定要說網址。"""
    import ctypes
    import types
    import webbrowser

    import desktop

    log = []
    fake = types.SimpleNamespace(create_window=lambda *a, **k: log.append("window"), start=lambda *a, **k: log.append("window"))
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setitem(sys.modules, "webview.platforms", types.SimpleNamespace(winforms=types.SimpleNamespace(renderer="mshtml")))
    proc = types.SimpleNamespace(pid=1, terminate=lambda: log.append("terminate"), wait=lambda *a: None, kill=lambda: None)
    for name, value in {"set_app_id": None, "already_running": False, "find_instance": 9 if existing else None, "pick_port": 9, "start_server": proc,
                        "wait_ready": None}.items():
        monkeypatch.setattr(desktop, name, lambda *a, value=value: value)
    monkeypatch.setattr(webbrowser, "open", lambda url: (log.append(url), opened)[1])
    said = []
    user32 = types.SimpleNamespace(MessageBoxW=lambda _h, msg, title, _flags: (log.append(title), said.append(msg)))
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32))
    _desktop_log_in_memory(monkeypatch)
    desktop.main()
    asked = not (opened and existing)
    assert log == ["http://127.0.0.1:9/", *[desktop.app_title()] * asked, *["terminate"] * (not existing)]
    assert [("http://127.0.0.1:9/" in m, "會關閉練唱台" in m) for m in said] == [(True, not existing)] * asked


def test_reloading_the_page_forgets_the_lost_recording(monkeypatch):
    """錄音中重新整理：錄音已經不在了，之後關視窗不能一直問。loaded 比較晚到，那時新的頁面可能已經講了別的，不能清掉。"""
    import desktop

    monkeypatch.setattr(desktop, "allow_microphone", lambda *a: None)
    api, window = _main_window(monkeypatch)
    api.set_busy("正在錄音")
    for f in window.events.before_load:
        f()
    assert api._busy == "" and api._confirm_close in window.events.closing
    api.set_busy("歌詞還沒存好")   # 新的頁面
    for f in window.events.loaded:
        f()
    assert api._busy == "歌詞還沒存好"
