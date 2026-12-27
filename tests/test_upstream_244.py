"""上游 2.4.4 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.4 同步」）。"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time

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


def test_restore_skips_songs_already_queued(app_module, monkeypatch, P):
    from leihu.web import background

    sent = []
    monkeypatch.setattr(P, "pending_downloads", lambda: [{"id": i, "dl_state": "queued", "source_url": "u"} for i in ("aaaaaa", "bbbbbb")])
    monkeypatch.setattr(background, "yt_submit", lambda sid, url: sent.append(sid))
    monkeypatch.setattr(background.jobs, "song_queued_or_running", lambda sid, **k: sid == "aaaaaa")
    background.resume_downloads()
    assert sent == ["bbbbbb"]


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
        else:
            real(sid, label)
    monkeypatch.setattr(bg, "_resubmit", resubmit)
    bg.restore_queue()
    assert list(bg._active_labels("upstr24403").values()) == ["separate,pitch"]
    assert list(bg._active_labels(SID).values()) == ["separate,pitch,lyrics", "separate,pitch"]   # 上次就有的兩種都排回


def test_restore_registers_as_library_writer(app_module, monkeypatch, P):
    seen = []
    monkeypatch.setattr(app_module, "resume_downloads", lambda: seen.append(P._LIB_WRITERS[0]))
    monkeypatch.setattr(app_module, "restore_queue", lambda: seen.append(P._LIB_WRITERS[0]))
    app_module.restore()
    assert len(seen) == 2 and min(seen) >= 1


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
    desktop.main()
    return made[0], window


def test_js_api_exposes_only_functions(monkeypatch):
    """2.4.4.1 實測：主視窗掛在 Api 的公開屬性上，pywebview 每次載入頁面都走訪整個 .NET 視窗，啟動或點設定時卡死。"""
    api, window = _main_window(monkeypatch)
    assert api._main is window
    assert {n for n in dir(api) if not n.startswith("_")} == {"open_timing", "pick_folder", "set_busy"}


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
