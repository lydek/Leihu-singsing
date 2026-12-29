"""第 6a 批：分軌一致性（69、70）。

KEY 版本跟著原調分軌失效（含資料夾刪不掉時的 .stale 記號）、主唱與合音兩軌一起換、分軌改了要重新分析旋律
（pitch_stale）、補做高品質分離時顯示卡又卡住不清掉 live_light、伺服器讀自己的分軌不改用 ffmpeg。
"""

from __future__ import annotations

import json
import os
import shutil
import threading

import numpy as np
import pytest

SID = "stemtest01"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True, "separate": True, "pitch": True},
                                             "separation": "uvr"}), "utf-8")
    for name, v in (("lead", 0.1), ("back", 0.2), ("inst", 0.3), ("mix", 0.4)):
        P.save_stem(d, name, np.full((2, N), v, dtype=np.float32))
    vd = P.variant_dir(d, 2, 1.0)
    vd.mkdir()
    for s in P.STEMS:
        P.save_stem(vd, s, np.zeros((2, N), dtype=np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _level(P, d, name):
    return round(float(P.read_audio(P.stem_path(d, name)).mean()), 2)


def _fake_gap(monkeypatch, P):
    """_lead_gap_gain 判定一半的合音要搬回主唱。"""
    monkeypatch.setattr(P, "_lead_gap_gain", lambda lead, back, sr, spans: (np.full(N, 0.5, np.float32), 12.0,
                                                                           {"moved_lines": 2, "weak": False}))
    monkeypatch.setattr(P, "_split_note", lambda d, stats: None)


# ---------------------------------------------------------------- KEY 版本跟著失效


def test_lead_fix_invalidates_key_versions(song, monkeypatch):
    """主唱補回改了分軌：舊的 KEY 版本是用修正前的分軌做的，之後移調、匯出不能再用。"""
    import pipeline as P

    _fake_gap(monkeypatch, P)
    assert P.variant_ready(song, 2, 1.0)
    assert P.fix_lead_gaps(song) > 0
    assert not P.variant_ready(song, 2, 1.0)
    assert P.read_meta(song).get("pitch_stale") is True


def test_lead_fix_does_not_change_what_alignment_hears(song, monkeypatch):
    """逐字對齊聽的是主唱＋合音加起來：搬移只是換到另一軌，總和不變，所以搬完不用重新對齊。"""
    import mms_align as M
    import pipeline as P

    def heard():
        lead, back = (P.read_audio(P.stem_path(song, n)).mean(axis=0) for n in ("lead", "back"))
        M.mix_back(lead, back, [[0, 1e9]])
        return lead

    _fake_gap(monkeypatch, P)
    before, lead = heard(), _level(P, song, "lead")
    assert P.fix_lead_gaps(song) > 0 and _level(P, song, "lead") != lead
    assert np.abs(heard() - before).max() < 1e-4   # 16 位元存檔的捨入


def test_undeletable_key_version_is_marked_stale(song, monkeypatch, app_module):
    """Windows 上檔案正在被讀時資料夾刪不掉：留記號，variant_ready、音訊路由不把它當成有效版本，step_variant 整份重做。"""
    import pipeline as P

    monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **k: None)
    P.invalidate_variants(song)
    vd = P.variant_dir(song, 2, 1.0)
    assert vd.exists() and (vd / P.VARIANT_STALE).exists()
    assert not P.variant_ready(song, 2, 1.0)
    c = app_module.app.test_client()
    assert c.get(f"/api/songs/{SID}/audio/lead?key=2&speed=1").status_code == 404
    assert c.get(f"/api/songs/{SID}/audio/mix?key=2&speed=1").status_code == 200  # 原調的 mix 照常

    redone = []
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (redone.append(1) or y[:, max(0, a - sr):b + sr], max(0, a - sr)))
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert len(redone) == len(P.STEMS)  # 三軌都重做，不是「檔案已經在」就跳過
    assert not (vd / P.VARIANT_STALE).exists()
    assert P.variant_ready(song, 2, 1.0)
    assert _level(P, vd, "lead") == 0.1  # 用的是現在的原調分軌


# ---------------------------------------------------------------- 兩軌一起換


def test_lead_fix_replaces_both_stems_or_neither(song, monkeypatch):
    """主唱、合音分開存時，第二軌失敗會留下一新一舊；要一起換，失敗就換回原本的。"""
    import pipeline as P

    _fake_gap(monkeypatch, P)
    real = P.write_wav

    def write_wav(path, *a):
        if path.name.startswith("back"):
            raise OSError("磁碟滿了")
        real(path, *a)

    monkeypatch.setattr(P, "write_wav", write_wav)
    with pytest.raises(OSError):
        P.fix_lead_gaps(song)
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.1, 0.2)
    assert not list(song.glob("*.tmp.*")) and not list(song.glob("*.bak"))


def test_replace_stems_restores_on_failed_swap(song, monkeypatch):
    """暫存檔都寫好、換到第二軌才失敗：已經換掉的第一軌也要換回原本的。"""
    import pipeline as P

    real = P._replace_retry

    def replace(src, dst):
        if dst.name == "back.flac" and src.name.startswith("back.tmp"):
            raise PermissionError("檔案被佔用")
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", replace)
    with pytest.raises(PermissionError):
        P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.1, 0.2)
    assert not list(song.glob("*.tmp.*")) and not list(song.glob("*.bak"))


def test_replace_stems_success(song):
    import pipeline as P

    P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)
    assert not list(song.glob("*.tmp.*")) and not list(song.glob("*.bak"))


# ---------------------------------------------------------------- pitch_stale


def test_step_separate_marks_pitch_stale_and_invalidates(song, monkeypatch):
    """重新分離後旋律還是舊分軌的；中途停止的話要記得補做。"""
    import pipeline as P

    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", lambda d, cfg, report: None)
    monkeypatch.setattr(P, "is_acapella", lambda d: False)
    P.step_separate(song, {}, lambda *a: None)
    assert P.read_meta(song).get("pitch_stale") is True
    assert not P.variant_ready(song, 2, 1.0)


def test_step_pitch_clears_pitch_stale(song, monkeypatch):
    import pipeline as P

    P.update_meta(song, pitch_stale=True)
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(1600, np.float32))
    monkeypatch.setattr(P, "track_pitch", lambda y, cfg=None, strict=False: np.full(100, 60.0, np.float32))
    P.step_pitch(song, {}, lambda *a: None)
    assert "pitch_stale" not in P.read_meta(song)


def test_lead_fix_job_redoes_pitch_when_stale(song, monkeypatch):
    """上次搬回主唱後還沒分析完旋律就停止：這次就算沒有要搬的，也要重新分析旋律。"""
    import pipeline as P

    P.update_meta(song, pitch_stale=True)
    done = []
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: 0.0)
    monkeypatch.setattr(P, "step_pitch", lambda d, cfg, report: done.append(d))
    P.lead_fix_job(SID)(lambda *a: None)
    assert done == [song]


@pytest.mark.parametrize("checked", [True, False])
def test_background_retries_stale_pitch_once(song, monkeypatch, app_module, checked):
    """背景檢查遇到旋律待重做的歌排一次工作補做；同一次開程式不會一直重排。
    checked=False：主唱補回也還沒檢查過（lead_fix_needed 為真），補做失敗後不能繞去一般檢查又排一次。"""
    import pipeline as P
    from leihu.web import background, common

    extra = {"lead_fix": P.LEAD_FIX_V, "lead_fix_lrc": P._lrc_stamp(song)} if checked else {}
    P.update_meta(song, pitch_stale=True, **extra)
    monkeypatch.setattr(background, "_PITCH_RETRIED", set())
    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    monkeypatch.setitem(P.STORAGE, "moving", False)   # sleep 換掉了：別的測試留下 moving 會變成無限迴圈
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(song)])
    monkeypatch.setattr(P, "_lead_gap_gain", lambda *a: (np.ones(10), 5.0, {"moved_lines": 1, "weak": False}))
    background._lead_fix_scan()
    assert [j["label"] for j in common.jobs.state.values()] == ["leadfix"]
    common.jobs.state.clear()
    common.jobs.pending.clear()
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))   # _lead_fix_scan 吞例外：出錯不能白過（T9）
    background._lead_fix_scan()   # 補做失敗了：pitch_stale 還在
    assert common.jobs.state == {}


def test_background_skips_stale_pitch_without_stems(song, monkeypatch, app_module):
    """還沒分離完的新歌（匯入時分離失敗）不用補旋律，不要每次開程式都排一個會失敗的工作。"""
    import pipeline as P
    from leihu.web import background, common

    meta = P.read_meta(song)
    meta["steps"]["separate"] = False
    P.write_meta(song, dict(meta, pitch_stale=True))
    monkeypatch.setattr(background, "_PITCH_RETRIED", set())
    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(song)])
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))   # _lead_fix_scan 吞例外：出錯不能白過（T9）
    background._lead_fix_scan()
    assert common.jobs.state == {}


# ---------------------------------------------------------------- Codex 審查補的情境


def test_lead_fix_marks_before_replacing(song, monkeypatch):
    """換分軌途中失敗（或換完後清理舊 WAV 失敗）也不能跳過標記：KEY 版本失效、旋律待重做要在改分軌之前記下。"""
    import pipeline as P

    _fake_gap(monkeypatch, P)

    def boom(*a, **k):
        raise OSError("換到一半失敗")

    monkeypatch.setattr(P, "_replace_stems", boom)
    with pytest.raises(OSError):
        P.fix_lead_gaps(song)
    assert not P.variant_ready(song, 2, 1.0)
    assert P.read_meta(song).get("pitch_stale") is True


def test_step_separate_marks_before_writing(song, monkeypatch):
    """分離中途失敗：分軌可能已經寫了一部分，也要先標記。"""
    import pipeline as P

    def boom(d, report):
        raise RuntimeError("分離失敗")

    monkeypatch.setattr(P, "module_status", lambda: {"uvr": False})
    monkeypatch.setattr(P, "separate_dsp", boom)
    with pytest.raises(RuntimeError):
        P.step_separate(song, {}, lambda *a: None)
    assert not P.variant_ready(song, 2, 1.0)
    assert P.read_meta(song).get("pitch_stale") is True


def test_invalidate_raises_when_it_cannot_mark(song, monkeypatch):
    """資料夾刪不掉、記號也寫不進去：不能把舊版本當成有效，主唱補回要在改分軌之前停下。"""
    import pathlib

    import pipeline as P

    _fake_gap(monkeypatch, P)
    monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **k: None)
    real = pathlib.Path.write_text

    def write_text(self, *a, **k):
        if self.name == P.VARIANT_STALE:
            raise PermissionError("磁碟滿了")
        return real(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "write_text", write_text)
    with pytest.raises(OSError):
        P.fix_lead_gaps(song)
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.1, 0.2)


def test_replace_stems_keeps_backup_when_restore_fails(song, monkeypatch):
    """第二軌換不了、第一軌換回也失敗：原本的第一軌留在 .bak，不能被刪掉。"""
    import pipeline as P

    real = P._replace_retry

    def replace(src, dst):
        if src.name.endswith(".bak") or (dst.name == "back.flac" and src.name.startswith("back.tmp")):
            raise PermissionError("檔案被佔用")
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", replace)
    with pytest.raises(PermissionError):
        P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    import soundfile as sf

    bak = song / "lead.flac.bak"
    assert bak.exists()
    assert round(float(sf.read(str(bak), dtype="float32")[0].mean()), 2) == 0.1
    assert _level(P, song, "back") == 0.2


@pytest.mark.parametrize("after", [0, 1, 2])   # 換好幾軌之後被關掉
def test_stem_swap_cut_off_midway_is_finished_at_next_start(song, monkeypatch, after):
    """主唱、合音換到一半程式被關掉：下次開程式換完，搬動的那段主唱不會兩軌都有。"""
    import pipeline as P

    class Killed(BaseException):
        pass

    snap, real, n = song.parent.parent / "snap", P._replace_retry, []

    def replace(src, dst):
        if dst.name in ("lead.flac", "back.flac"):
            if len(n) == after:
                shutil.copytree(song, snap)   # 程式被強制關掉的那一刻磁碟上的樣子（之後的收尾不會做）
                raise Killed
            n.append(1)
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", replace)
    new = {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)}
    if after == 2:   # 都換好了，只差收尾
        monkeypatch.setattr(P.contextlib, "suppress", lambda *a: shutil.copytree(song, snap) and (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):
        P._replace_stems(song, new)
    monkeypatch.undo()
    shutil.rmtree(song)
    snap.rename(song)
    assert (song / P.SWAP_FILE).exists()
    monkeypatch.setattr(P, "LIB", song.parent)
    P.finish_stem_swaps()
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)
    assert not [p.name for p in song.iterdir() if ".tmp" in p.name or p.name.endswith(".bak") or p.name == P.SWAP_FILE]


def test_single_stem_is_on_disk_before_it_replaces_the_old_one(tmp_path, monkeypatch, app_module):
    """改名後馬上斷電：內容還在系統快取的話，新的是壞檔、舊的也沒了。"""
    import pipeline as P

    P.save_stem(tmp_path, "mix", np.zeros((2, 100), np.float32))
    out, seen = tmp_path / f"mix{P.STEM_EXT}", []
    old, real = out.read_bytes(), P._flush_to_disk
    monkeypatch.setattr(P, "_flush_to_disk", lambda p: (seen.append((p != out, out.read_bytes() == old)), real(p)))
    P.save_stem(tmp_path, "mix", np.full((2, 100), 0.5, np.float32))
    assert seen == [(True, True)] and out.read_bytes() != old


def test_stems_are_still_written_when_the_disk_cannot_flush(tmp_path, monkeypatch, app_module):
    """磁碟不支援強制寫入：只是少一層斷電的保護，不能讓分離、匯入失敗。"""
    import pipeline as P

    def fail(_p):
        raise OSError("不支援")

    monkeypatch.setattr(P, "_flush_to_disk", fail)
    y = np.full((2, 100), 0.5, np.float32)
    P.save_stem(tmp_path, "mix", y)
    P._replace_stems(tmp_path, {"lead": y, "back": y})
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f"{n}{P.STEM_EXT}" for n in ("mix", "lead", "back"))


def test_unfinished_stem_swaps_are_done_before_the_queue_comes_back(app_module, monkeypatch):
    """佇列裡的工作會讀寫分軌：要先換完才排回去。"""
    import pipeline as P

    order = []
    monkeypatch.setattr(app_module, "read_queue", lambda: [])
    monkeypatch.setattr(P, "library_ready", lambda: True)
    monkeypatch.setattr(P, "finish_stem_swaps", lambda: order.append("swap"))
    monkeypatch.setattr(app_module, "resume_downloads", lambda: order.append("downloads") or [])
    monkeypatch.setattr(app_module, "restore_queue", lambda saved: order.append("queue") or False)
    app_module.restore()
    assert order == ["swap", "downloads", "queue"]


@pytest.mark.parametrize("where", ["song", "bug", "library"])   # bug：不是讀寫錯誤的其他例外
def test_unreadable_song_does_not_stop_the_queue_from_coming_back(app_module, tmp_path, monkeypatch, where):
    """硬碟壞軌、網路硬碟斷線：一首讀不到，別首照樣換完；不管哪裡讀不到，下載和佇列都要接著跑。"""
    import pipeline as P

    bad, song, done, order = tmp_path / "0000000000", tmp_path / "1111111111", [], []
    for d in (bad, song):
        d.mkdir()
        (d / P.SWAP_FILE).write_text("{}", "utf-8")
    own, listing = P._own_dir, P.Path.iterdir

    def broken(d):
        raise RuntimeError("沒想到的") if where == "bug" else OSError(22, "檔案或目錄損毀而且無法讀取")

    monkeypatch.setattr(P, "LIB", tmp_path)
    if where != "library":
        monkeypatch.setattr(P, "_own_dir", lambda d: broken(d) if d == bad else own(d))
    else:
        monkeypatch.setattr(P.Path, "iterdir", lambda d: broken(d) if d == tmp_path else listing(d))
    monkeypatch.setattr(P, "finish_stem_swap", done.append)
    monkeypatch.setattr(P, "library_ready", lambda: True)
    monkeypatch.setattr(app_module, "read_queue", lambda: [])
    monkeypatch.setattr(app_module, "resume_downloads", lambda: order.append("downloads") or [])
    monkeypatch.setattr(app_module, "restore_queue", lambda saved: order.append("queue") or False)
    app_module.restore()
    assert order == ["downloads", "queue"] and done == ([] if where == "library" else [song])


@pytest.mark.parametrize("broken", ["[", "[" * 200_000, '{"lead": 5}', '{"lead": ["x", 1]}', '{"lead": [1e999, 1]}'])
def test_leftover_swap_record_does_not_bring_back_old_stems(song, monkeypatch, broken):
    """紀錄留著、但暫存檔是之後別次寫的：不能拿來換。壞掉的紀錄不影響別首。"""
    import pipeline as P

    P.write_wav(song / "back.tmp.flac", np.full((2, N), 0.9, np.float32))
    (song / P.SWAP_FILE).write_text('{"lead": [1, 2], "back": [3, 4]}', "utf-8")
    bad = song.parent / "ffffffffff"
    bad.mkdir(exist_ok=True)
    (bad / P.SWAP_FILE).write_text(broken, "utf-8")
    monkeypatch.setattr(P, "LIB", song.parent)
    P.finish_stem_swaps()
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.1, 0.2)
    assert not (song / P.SWAP_FILE).exists() and not (bad / P.SWAP_FILE).exists()


def test_replace_stems_ignores_old_wav_cleanup_failure(song, monkeypatch):
    """原本是舊的 WAV：兩軌新的 FLAC 都換好了，刪舊 WAV 被佔用不能讓呼叫端以為沒換成。"""
    import pathlib

    import pipeline as P

    for name in ("lead", "back"):
        (song / f"{name}.flac").unlink()
        P.write_wav(song / f"{name}.wav", np.full((2, N), 0.1 if name == "lead" else 0.2, np.float32))
    real = pathlib.Path.unlink

    def unlink(self, *a, **k):
        if self.suffix == ".wav" and self.stem in ("lead", "back"):
            raise PermissionError("檔案被佔用")
        return real(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)


def test_queued_mixdown_checks_stale_when_it_runs(song, monkeypatch, app_module):
    """mixdown 送出時 KEY 版本還有效，排在重新分離後面；執行時已經失效，不能匯出舊分軌。"""
    import pipeline as P
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    r = app_module.app.test_client().post(f"/api/songs/{SID}/mixdown?key=2&speed=1", json={})
    assert r.status_code == 200
    (_, fn), = common.jobs.pending
    monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **k: None)
    P.invalidate_variants(song)
    with pytest.raises(P.UserError, match="過期"):
        fn(lambda *a: None)


def test_queued_mixdown_uses_the_loudness_of_the_new_stems(song, monkeypatch, app_module):
    """匯出排在重新分離後面：音量標準化要照新分軌的響度，不是送出時舊分軌的。"""
    import pipeline as P
    from leihu.web import common, library

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    out = []
    monkeypatch.setattr(library.SH, "peak_limit", lambda y, sr: y)
    monkeypatch.setattr(library.SH, "export_audio", lambda y, sr, p: out.append(float(np.abs(y).max())))
    combos = ["".join(x) for x in __import__("itertools").product("01", repeat=3)][1:]
    P.update_meta(song, combo_lufs=dict.fromkeys(combos, P.TARGET_LUFS - 20), combo_lufs_sig=P._stems_sig(song))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/mixdown", json={"norm": True, "vol": {"lead": 0, "back": 0, "inst": 1}})
    assert r.status_code == 200
    P.update_meta(song, combo_lufs=dict.fromkeys(combos, P.TARGET_LUFS), combo_lufs_sig=P._stems_sig(song))   # 排隊時重新分離、重量過
    (_, fn), = common.jobs.pending
    fn(lambda *a: None)
    assert out == [pytest.approx(_level(P, song, "inst"), abs=0.01)]


# ---------------------------------------------------------------- live_light


def test_upgrade_keeps_live_light_when_gpu_stalls(song, monkeypatch):
    """補做高品質分離時顯示卡又被佔滿、中途改用 CPU 標準模型：還是輕量版，live_light 要留著，之後再補做。"""
    import pipeline as P

    P.update_meta(song, live_light=True)

    def step_separate(d, cfg, report):
        P.update_meta(d, live_light=True)  # 卡住改用 CPU 時 step_separate 自己標的
        return True

    monkeypatch.setattr(P, "live_light_cfg", lambda cfg: None)
    monkeypatch.setattr(P, "step_separate", step_separate)
    monkeypatch.setattr(P, "measure_stem_loudness", lambda d: None)
    P.process_song(SID, ["separate"])(lambda *a: None)
    assert P.read_meta(song).get("live_light") is True


def test_fine_job_keeps_live_light_when_gpu_stalls(song, monkeypatch):
    """精細分離（高品質模型都在時等於補做）中途改用 CPU 標準模型：不算補做完成。"""
    import pipeline as P

    P.update_meta(song, live_light=True)

    def step_separate(d, cfg, report):
        P.update_meta(d, live_light=True)
        return True

    monkeypatch.setattr(P, "hq_models_ready", lambda cfg: True)
    monkeypatch.setattr(P, "step_separate", step_separate)
    monkeypatch.setattr(P, "step_pitch", lambda d, cfg, report: None)
    P.fine_job(SID)(lambda *a: None)
    assert P.read_meta(song).get("live_light") is True


def test_step_separate_reports_light_fallback(song, monkeypatch):
    import pipeline as P

    class GpuStalled(Exception):
        pass

    stall = [True]

    def separate_uvr(d, cfg, report):
        if stall[0] and not cfg.get("_cpu"):
            raise GpuStalled()   # 顯示卡卡住：step_separate 改用 CPU＋標準模型重做

    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "is_acapella", lambda d: False)
    assert P.step_separate(song, {}, lambda *a: None) is True
    stall[0] = False
    assert P.step_separate(song, {}, lambda *a: None) is False


# ---------------------------------------------------------------- 讀自己的分軌


def test_read_audio_without_fallback_raises_on_bad_file(tmp_path, app_module):
    """soundfile 讀不了時，read_audio 預設會改用 ffmpeg（可能讀出殘缺的音訊、不報錯）；讀自己的分軌要直接報錯。"""
    import soundfile as sf

    import pipeline as P

    bad = tmp_path / "lead.flac"
    bad.write_bytes(b"fLaC" + b"\x00" * 64)
    with pytest.raises(sf.SoundFileRuntimeError):
        P.read_audio(bad, fallback=False)


def test_read_audio_without_fallback_matches_default(song):
    """同一個檔案兩種讀法數值完全相同（只差讀不了時要不要退回）。"""
    import pipeline as P

    p = P.stem_path(song, "lead")
    for kw in ({}, {"sr": P.PITCH_SR, "mono": True}):
        assert np.array_equal(P.read_audio(p, **kw), P.read_audio(p, fallback=False, **kw))


# ---------------------------------------------------------------- Codex 第二輪


def test_running_variant_finishing_after_stems_changed_stays_stale(song, monkeypatch):
    """移調已經讀了舊分軌在算，這時分軌被換掉（資料夾刪不掉、留了 .stale）：移調做完不能把記號清掉。"""
    import pipeline as P

    vd = P.variant_dir(song, 2, 1.0)
    P.update_meta(song)
    (vd / P.VARIANT_STALE).write_text("1", "utf-8")  # 先讓它整份重做
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    changed = []

    def shift_piece(y, sr, k, s, a, b):
        if not changed:   # 算到一半：重新分離寫了新的分軌，KEY 版本資料夾刪不掉
            changed.append(1)
            monkeypatch.setattr(P.shutil, "rmtree", lambda *a, **kw: None)
            P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
            P.invalidate_variants(song)
        sa = max(0, a - sr)
        return y[:, sa:b + sr], sa

    monkeypatch.setattr(P, "shift_piece", shift_piece)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert not P.variant_ready(song, 2, 1.0)


def test_variant_of_empty_stem_reports_user_error(song, monkeypatch):
    """舊的 WAV 分軌是 0 秒：要顯示能看懂的錯誤，不是 range() arg 3 must not be zero（0 秒的 FLAC 讀檔就會失敗）。"""
    import pipeline as P

    P.stem_path(song, "lead").unlink()
    P.write_wav(song / "lead.wav", np.zeros((2, 0), np.float32))
    P.invalidate_variants(song)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    with pytest.raises(P.UserError, match="分軌檔是空的"):
        P.step_variant(song, 2, 1.0, lambda *a: None)


def test_compact_keeps_newer_flac_over_leftover_wav(song):
    """主唱補回換好了新的 FLAC，舊 WAV 刪不掉留著；之後「轉成 FLAC 節省空間」不能拿舊 WAV 蓋掉新分軌。"""
    import pipeline as P

    P.write_wav(song / "lead.wav", np.full((2, N), 0.1, np.float32))
    P.save_stem(song, "lead", np.full((2, N), 0.6, np.float32))
    P.write_wav(song / "lead.wav", np.full((2, N), 0.1, np.float32))  # save_stem 刪掉了，再放回去當作刪不掉的舊檔
    os.utime(song / "lead.wav", (1, 1))   # 舊檔的時間比新分軌早；比較新的是使用者自己放的，會保留
    t = (song / "lead.wav").stat().st_ctime_ns + 10**9   # 真正的舊檔，建立時間也比新分軌早
    os.utime(song / "lead.flac", ns=(t, t))
    P.compact_song(song)
    assert _level(P, song, "lead") == 0.6
    assert not (song / "lead.wav").exists()


def test_replace_stems_ignores_backup_cleanup_failure(song, monkeypatch):
    """兩軌都換好了，.bak 被防毒暫時佔用刪不掉：不能回報成失敗（呼叫端會跳過完成記錄和旋律分析）。"""
    import pathlib

    import pipeline as P

    real = pathlib.Path.unlink

    def unlink(self, *a, **k):
        if self.name.endswith(".bak"):
            raise PermissionError("檔案被佔用")
        return real(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)


def test_variant_folder_deleted_by_reseparation_midway(song, monkeypatch):
    """第三份審查：移調算到一半，重新分離的 invalidate_variants 真的把 KEY 版本資料夾刪掉了：寫檔、留記號都不能崩潰。"""
    import pipeline as P

    P.invalidate_variants(song)   # fixture 做好的 KEY 版本先清掉：要真的開始算
    vd = P.variant_dir(song, 2, 1.0)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    lock, changed = threading.Lock(), []

    def shift_piece(y, sr, k, s, a, b):
        with lock:   # 其他段落等刪完才算完：不然主執行緒正在寫別軌，資料夾刪不掉（CI 偶爾失敗）
            replace_once()
        sa = max(0, a - sr)
        return y[:, sa:b + sr], sa

    def replace_once():
        if not changed:
            changed.append(1)
            P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
            lead = P.stem_path(song, "lead")   # Windows 檔案時間約 15 ms 一格：真的重新分離要好幾秒，時間一定不同
            os.utime(lead, ns=(lead.stat().st_atime_ns, lead.stat().st_mtime_ns + 10**9))
            P.invalidate_variants(song)
            assert not vd.exists()

    monkeypatch.setattr(P, "shift_piece", shift_piece)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert not P.variant_ready(song, 2, 1.0)


@pytest.mark.parametrize("when", ["before", "after"])   # 開檔之前、寫完還沒改名
def test_variant_folder_deleted_while_saving(song, monkeypatch, when):
    """移調正在寫檔時，重新分離把 KEY 版本資料夾刪掉：工作不能報錯，也不能當成做好了。"""
    import pipeline as P

    P.invalidate_variants(song)
    vd = P.variant_dir(song, 2, 1.0)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (y[:, max(0, a - sr):b + sr], max(0, a - sr)))
    write_wav, deleted = P.write_wav, []

    def write(path, *a):
        first = path.parent == vd and not deleted
        if first and when == "before":
            P.invalidate_variants(song)
        try:
            write_wav(path, *a)
        finally:
            if first:
                P.invalidate_variants(song)
                deleted.append(not vd.exists())

    monkeypatch.setattr(P, "write_wav", write)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    assert deleted == [True]
    assert not P.variant_ready(song, 2, 1.0)


def test_variant_write_error_is_not_swallowed(song, monkeypatch):
    """資料夾還在時寫檔失敗（例如磁碟滿）：照樣報錯。"""
    import pipeline as P

    P.invalidate_variants(song)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setattr(P, "shift_piece", lambda y, sr, k, s, a, b: (y[:, max(0, a - sr):b + sr], max(0, a - sr)))

    def write(*a, **k):
        raise P.sf.LibsndfileError(2)

    monkeypatch.setattr(P, "write_wav", write)
    with pytest.raises(P.sf.LibsndfileError):
        P.step_variant(song, 2, 1.0, lambda *a: None)


@pytest.mark.parametrize("wav", [False, True])   # 原本是舊的 WAV
@pytest.mark.parametrize("restored", [0, 1])   # 換回幾軌之後被關掉
def test_stem_swap_cut_off_while_rolling_back_restores_the_old_ones(song, monkeypatch, restored, wav):
    """換失敗、換回原本的途中程式被關掉：下次開程式全部換回原本的，不能把剩下的往前換成一新一舊。"""
    import pipeline as P

    new = {n: np.full((2, N), v, np.float32) for n, v in (("lead", 0.6), ("back", 0.7), ("inst", 0.8))}
    if wav:
        for n, v in (("lead", 0.1), ("back", 0.2), ("inst", 0.3)):
            (song / f"{n}.flac").unlink()
            P.write_wav(song / f"{n}.wav", np.full((2, N), v, np.float32))
    for n, y in new.items():
        P.write_wav(song / f"{n}.tmp.flac", y)
    (song / P.SWAP_FILE).write_text(json.dumps({n: P._file_id(song / f"{n}.tmp.flac") for n in new}), "utf-8")
    for n in ("lead", "back"):   # 這兩軌換好了，伴奏被占用換不了
        if not wav:
            shutil.copy2(song / f"{n}.flac", song / f"{n}.flac.bak")
        (song / f"{n}.tmp.flac").replace(song / f"{n}.flac")
    for n in ("lead", "back")[:restored]:
        if wav:
            (song / f"{n}.flac").unlink()
        else:
            (song / f"{n}.flac.bak").replace(song / f"{n}.flac")
    monkeypatch.setattr(P, "LIB", song.parent)
    P.finish_stem_swaps()
    want = (0.1, 0.2, 0.3) if restored else (0.6, 0.7, 0.8)   # 一軌都還沒換回：看起來和換到一半一樣，往前換完
    assert tuple(_level(P, song, n) for n in ("lead", "back", "inst")) == want
    assert not [p.name for p in song.iterdir() if ".tmp" in p.name or p.name.endswith(".bak") or p.name == P.SWAP_FILE]


def _half_swapped(P, song):
    """主唱換好了、合音還沒換就被關掉。"""
    for n, v in (("lead", 0.6), ("back", 0.7)):
        P.write_wav(song / f"{n}.tmp.flac", np.full((2, N), v, np.float32))
    (song / P.SWAP_FILE).write_text(json.dumps({n: P._file_id(song / f"{n}.tmp.flac") for n in ("lead", "back")}), "utf-8")
    (song / "lead.tmp.flac").replace(song / "lead.flac")


@pytest.mark.parametrize("step", [10_000_000, 2_000_000_000])   # exFAT、FAT 記得的時間單位
def test_cut_off_stem_swap_is_finished_after_moving_to_a_drive_with_coarse_times(song, monkeypatch, step):
    """換到一半的歌複製到隨身碟：檔案時間被取整，還是要認得出新檔、換完，不能一新一舊。"""
    import pipeline as P

    _half_swapped(P, song)
    for f in song.glob("*.flac"):
        t = f.stat().st_mtime_ns
        os.utime(f, ns=(t, t // step * step))
    monkeypatch.setattr(P, "LIB", song.parent)
    P.finish_stem_swaps()
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)
    assert not (song / P.SWAP_FILE).exists()


def test_swap_that_could_not_be_finished_keeps_its_new_files(song, monkeypatch):
    """開程式時檔案被鎖住、沒換完：清理和「壓縮分軌」不能動還沒換上的新檔；要改這首的分軌之前先換完，換不了就不改。"""
    import pipeline as P

    _half_swapped(P, song)
    monkeypatch.setattr(P, "LIB", song.parent)
    real = P._replace_retry

    def locked(src, dst):
        if dst.name == "back.flac":
            raise PermissionError("檔案被佔用")
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", locked)
    P.finish_stem_swaps()
    P.update_meta(song, back_ranges=[[0, 1]])
    with pytest.raises(PermissionError):
        P.apply_back_ranges(song)
    monkeypatch.setattr(P, "_replace_retry", real)
    monkeypatch.setattr(P, "TEMP_KEEP_S", -1)
    P.clean_song(song)
    P.compact_song(song)
    assert _level(P, song, "back") == 0.2
    P.finish_stem_swaps()
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)


def test_stem_swaps_in_folders_that_are_not_songs_are_left_alone(song, monkeypatch):
    """使用者自己放在歌曲庫裡的備份資料夾：不碰。"""
    import pipeline as P

    _half_swapped(P, song)
    copy = song.parent / "我的備份"
    shutil.copytree(song, copy)
    try:
        monkeypatch.setattr(P, "LIB", song.parent)
        P.finish_stem_swaps()
        assert (copy / P.SWAP_FILE).exists() and (copy / "back.tmp.flac").exists() and not (song / P.SWAP_FILE).exists()
    finally:
        shutil.rmtree(copy)


def test_swap_that_failed_and_could_not_be_undone_is_finished_later(song, monkeypatch):
    """第二軌換不了、第一軌也換不回：現在是一新一舊。紀錄和新檔要留著，檔案放開後才換得完。"""
    import pipeline as P

    real = P._replace_retry

    def replace(src, dst):
        if src.name.endswith(".bak") or (dst.name == "back.flac" and src.name.startswith("back.tmp")):
            raise PermissionError("檔案被佔用")
        real(src, dst)

    monkeypatch.setattr(P, "_replace_retry", replace)
    with pytest.raises(PermissionError):
        P._replace_stems(song, {"lead": np.full((2, N), 0.6, np.float32), "back": np.full((2, N), 0.7, np.float32)})
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.2)
    monkeypatch.setattr(P, "_replace_retry", real)
    P.finish_stem_swap(song)
    assert (_level(P, song, "lead"), _level(P, song, "back")) == (0.6, 0.7)
    assert not [p.name for p in song.iterdir() if ".tmp" in p.name or p.name.endswith(".bak") or p.name == P.SWAP_FILE]


def test_filling_lead_gaps_finishes_the_last_swap_first(song, monkeypatch):
    """補主唱之前先把上次的換完：不能拿一新一舊的分軌來算。那時做的 KEY 版本也不能再用。"""
    import pipeline as P

    P.invalidate_variants(song)
    vd = song / "v2_k+3_s100"
    vd.mkdir()
    (vd / "lead.flac").write_bytes(b"x")
    _half_swapped(P, song)
    seen = []
    monkeypatch.setattr(P, "_replace_retry", lambda src, dst, real=P._replace_retry: (seen.append(vd.exists()), real(src, dst)))
    P.fix_lead_gaps(song)
    assert seen[0] is False and not (song / P.SWAP_FILE).exists()
    assert _level(P, song, "back") == 0.7


def test_leftover_backups_of_a_swap_are_cleaned_up(song, monkeypatch):
    """換好後刪不掉的備份：之後清掉。還沒換完的、別的 .bak、剛做的（修改時間是原檔的，看起來很舊）不動。"""
    import pipeline as P

    baks = [song / f"{n}.flac.bak" for n in ("lead", "back", "inst")]
    for f in (*baks, song / "mine.bak"):
        f.write_bytes(b"x" * 10)
        os.utime(f, (1, 1))
    P.clean_song(song)
    assert all(f.exists() for f in baks)
    monkeypatch.setattr(P, "TEMP_KEEP_S", -1)
    (song / P.SWAP_FILE).write_text("{}", "utf-8")
    P.clean_song(song)
    assert all(f.exists() for f in baks)
    (song / P.SWAP_FILE).unlink()
    assert P.clean_song(song) == 30
    assert not any(f.exists() for f in baks) and (song / "mine.bak").exists()


@pytest.mark.parametrize("locked", [True, False])
def test_separating_again_finishes_the_last_swap_first(song, monkeypatch, locked):
    """上次換到一半的歌重新分離：先換完才開始；換不了就停，紀錄和新檔都留著。不然這次失敗後，會一直是一新一舊。"""
    import pipeline as P

    _half_swapped(P, song)
    real, was = P._replace_retry, P.read_meta(song)

    def replace(src, dst):
        if locked and dst.name == "back.flac":
            raise PermissionError("檔案被佔用")
        real(src, dst)

    def fail(*_a):
        raise P.JobCancelled("停在這裡")

    monkeypatch.setattr(P, "_replace_retry", replace)
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", fail)
    with pytest.raises(PermissionError if locked else P.JobCancelled):
        P.step_separate(song, {}, lambda *a: None)
    assert (song / P.SWAP_FILE).exists() == (song / "back.tmp.flac").exists() == locked
    assert _level(P, song, "back") == (0.2 if locked else 0.7)
    assert not locked or P.read_meta(song) == was
