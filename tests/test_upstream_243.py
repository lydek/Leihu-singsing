"""上游 2.4.3 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.3 同步」）。"""

from __future__ import annotations

import json
import shutil

import pytest
from test_upstream_242 import claude_reply, heard

SID = "upstr24301"
CHECK = {"lines": [{"line": 0, "reasons": ["長音"], "low": [0]}, {"line": 1, "reasons": [], "low": [1]}],
         "texts": ["第一句", "第二句"]}


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    heard(d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


def _history(d):
    return [p.read_text("utf-8") for p in sorted((d / "lyrics_history").glob("*.lrc"))]


def test_lyrics_are_backed_up_before_being_rewritten(song):
    import os
    import time

    import pipeline as P

    lrc = song / "lyrics.lrc"
    P.atomic_write_text(lrc, "一")
    P.atomic_write_text(lrc, "一")   # 內容沒變：不備份
    assert not (song / "lyrics_history").exists()
    P.atomic_write_text(lrc, "二", throttle=True)
    P.atomic_write_text(lrc, "三", throttle=True)   # 2 分鐘內連續手動調整：只留第一份
    assert _history(song) == ["一"]
    P.atomic_write_text(lrc, "", throttle=True)     # 清空：就算剛備份過也要留
    assert _history(song) == ["一", "三"]
    P.atomic_write_text(lrc, "手動", throttle=True)
    P.atomic_write_text(lrc, "對齊")   # fork：不是手動儲存的一定留，剛調好的版本找得回來
    assert _history(song) == ["一", "三", "手動"]
    P.atomic_write_text(lrc, "再調", throttle=True)   # fork：對齊寫的版本，第一次手動調整時留下
    assert _history(song) == ["一", "三", "手動", "對齊"]
    for p in (song / "lyrics_history").glob("*.lrc"):
        os.utime(p, (time.time() - 999,) * 2)
    for i in range(45):
        (song / "lyrics_history" / f"lyrics_00000000_0000{i:02d}_000.lrc").write_text("舊", "utf-8")
        os.utime(song / "lyrics_history" / f"lyrics_00000000_0000{i:02d}_000.lrc", (0, 0))
    P.atomic_write_text(lrc, "四")
    P.atomic_write_text(lrc, "五")
    assert len(_history(song)) == 40
    assert _history(song)[-2:] == ["再調", "四"]   # 刪的是最舊的


def test_recognition_never_overwrites_manual_lyrics(song, monkeypatch):
    """上游 dd69c18：排入前就手動調好的歌詞，重新辨識也不覆蓋（fork 原本只保護辨識期間存的）。"""
    import numpy as np

    import gpu_worker as G
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]手動調好的", "utf-8")
    P.update_meta(song, lyrics_source="manual")
    monkeypatch.setattr(G, "call", lambda *a, **k: {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [],
                                                    "lang": "zh", "lang_note": "", "language": "zh"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    P.step_lyrics(song, {}, lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]手動調好的"
    assert P.read_meta(song)["lyrics_source"] == "manual"
    assert (song / P.CHECK_FILE).exists()   # 歌詞沒換：清單照留
    for ok in (True, False):   # 清空後重新辨識：歌詞換成辨識結果（或留白），上一份的「需檢查」清單不算數
        (song / "lyrics.lrc").write_text("", "utf-8")
        P.save_check(song, CHECK["lines"], CHECK["texts"])
        P.update_meta(song, lyrics_source=None, align_check=2)
        monkeypatch.setattr(P, "lyric_quality", lambda *a, ok=ok: {"ok": ok, "reasons": ["x"]})
        P.step_lyrics(song, {}, lambda *a: None)
        assert bool((song / "lyrics.lrc").read_text("utf-8")) is ok
        assert not (song / P.CHECK_FILE).exists() and "align_check" not in P.read_meta(song)


def test_back_ranges_move_lead_into_backing(song):
    import numpy as np

    import pipeline as P

    y = np.full((2, P.SR * 3), 0.25, np.float32)
    P.write_wav(song / f"lead{P.STEM_EXT}", y, P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.zeros_like(y), P.SR)
    (song / "v2_k+1_s100").mkdir()
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    assert P.apply_back_ranges(song) is True
    lead, back = (P.read_audio(P.stem_path(song, n), fallback=False) for n in ("lead", "back"))
    mid, out = P.SR * 3 // 2, P.SR // 2
    assert abs(lead[0, mid]) < 1e-3 and abs(back[0, mid] - 0.25) < 1e-3
    assert abs(lead[0, out] - 0.25) < 1e-3 and abs(back[0, out]) < 1e-3
    assert P.read_meta(song)["pitch_stale"] is True and not (song / "v2_k+1_s100").exists()


@pytest.mark.parametrize("ranges", ["x", [[1]], [1, 2], [["a", 2]], [[1, "nan"]], [[False, True]], [[0, 1e10]]])
def test_back_ranges_rejects_bad_input(song, client, ranges):
    import pipeline as P

    assert client.post(f"/api/songs/{SID}/back-ranges", json={"ranges": ranges}).status_code == 400
    assert "back_ranges" not in P.read_meta(song)


def test_back_ranges_job_counts_as_writing_stems_and_is_restored(song, client, monkeypatch):
    import pipeline as P
    from leihu.web import background, common

    seen = []
    monkeypatch.setattr(common.jobs, "submit", lambda kind, sid, fn, label=None, **k: seen.append((kind, sid, label)) or "j1")
    r = client.post(f"/api/songs/{SID}/back-ranges", json={"ranges": [[5, 6], [3, 3], ["1", "2.5"]]})
    assert r.get_json() == {"job": "j1", "ranges": [[5.0, 6.0], [1.0, 2.5]]}
    assert P.read_meta(song)["back_ranges"] == [[5.0, 6.0], [1.0, 2.5]]
    assert seen == [("process", SID, "back")]
    monkeypatch.setattr(common.jobs, "state", {"j": {"song": SID, "status": "running", "kind": "process", "label": "back"}})
    assert common.jobs.stems_busy(SID) is True
    assert background._restorable("back") is True
    monkeypatch.setattr(common.jobs, "find", lambda *a: None)
    background._resubmit(SID, "back")
    assert seen[-1] == ("process", SID, "back")


def test_align_check_resolve_drops_only_that_line(song, client):
    import pipeline as P

    url = f"/api/songs/{SID}/align/check"
    assert client.get(url).get_json() == {"lines": [], "texts": []}
    assert client.post(url + "/resolve", json={"text": "第一句"}).status_code == 200   # 沒有清單
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    assert client.get(url).get_json() == {"v": 2, **CHECK}
    assert client.post(url + "/resolve", json={"text": "第一句"}).status_code == 200
    assert [c["line"] for c in client.get(url).get_json()["lines"]] == [1]
    assert client.post(url + "/resolve", json=[1]).status_code == 400
    P.save_check(song, CHECK["lines"], ["副歌", "副歌"])   # fork：文字相同的兩句只拿掉指定的那句
    assert client.post(url + "/resolve", json={"text": "副歌", "line": 1}).status_code == 200
    assert [c["line"] for c in client.get(url).get_json()["lines"]] == [0]
    assert client.post(url + "/resolve", json={"text": "副歌", "line": "1"}).status_code == 400
    (song / P.CHECK_FILE).write_text("壞掉", "utf-8")
    assert client.post(url + "/resolve", json={"text": "第一句"}).status_code == 200


def test_align_check_resolve_can_be_undone(song, client):
    """fork：逐字微調按「復原」：拿掉的句子原樣放回去、照原本的順序；拿掉的不出現在清單裡；沒拿掉過的不會多出來。"""
    import pipeline as P

    url = f"/api/songs/{SID}/align/check"
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    first = {"text": CHECK["texts"][0], "line": 0}
    before = client.get(url).get_json()
    client.post(url + "/resolve", json={**first, "undo": True})
    assert client.get(url).get_json() == before
    client.post(url + "/resolve", json=first)
    after = client.get(url).get_json()
    assert [c["line"] for c in after["lines"]] == [1] and "done" not in after
    for _ in range(2):   # 重複送也只放回一次
        client.post(url + "/resolve", json={**first, "undo": True})
        assert client.get(url).get_json() == before
    assert client.post(url + "/resolve", json={**first, "undo": "1"}).status_code == 400


def test_mms_align_lines_places_unaligned_lines_between_neighbours(song, monkeypatch):
    import gpu_worker as G
    import mms_align as M
    import pipeline as P

    monkeypatch.setattr(M, "can_align", lambda lines: True)
    units = [{"line": 0, "pos": 0, "start": 1.0, "conf": 1.0, "reasons": []},
             {"line": 2, "pos": 0, "start": 5.0, "conf": 0.2, "reasons": ["長音"]}]
    monkeypatch.setattr(G, "call", lambda *a, **k: units)
    out, check = P.mms_align_lines(song, ["一", "二", "三"], skip=[1])
    assert [o["t"] for o in out] == [1.0, 3.0, 5.0] and out[1]["chars"] == []
    assert check == [{"line": 2, "reasons": ["長音"], "low": [0]}]
    units.insert(1, {"line": 0, "pos": 1, "start": 4.0, "conf": 1.0, "reasons": []})
    out, _ = P.mms_align_lines(song, ["一啊", "二", "三"], skip=[1])
    assert out[1]["t"] == 4.5   # fork：從前一句最後一個字起算
    units[2]["line"] = 0
    units[2]["pos"] = 1
    out, _ = P.mms_align_lines(song, ["一啊", "二"], skip=[1])
    assert out[1]["t"] == 8.0


def _mms(lines):
    return [{"t": 1.0 + 4 * i, "text": t, "chars": [(0, 1.0 + 4 * i)]} for i, t in enumerate(lines)]


def test_local_align_job_uses_forced_alignment_result(song, monkeypatch):
    import pipeline as P

    P.update_meta(song, align_ratio=0.5)   # 上一次舊方法留下的
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), [CHECK["lines"][0]]))
    monkeypatch.setattr(P, "ensure_words", lambda *a: pytest.fail("強制對齊成功不用舊方法"))
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    meta = P.read_meta(song)
    assert (meta["lyrics_source"], meta["align_method"], meta["align_check"]) == ("aligned", "mms", 1)
    assert "align_ratio" not in meta
    assert json.loads((song / P.CHECK_FILE).read_text("utf-8"))["lines"] == [CHECK["lines"][0]]


def test_local_align_job_falls_back_and_clears_the_old_check_list(song, monkeypatch):
    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])

    def broken(*a, **k):
        raise RuntimeError("模型下載失敗")

    monkeypatch.setattr(P, "mms_align_lines", broken)
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    assert P.read_meta(song)["align_method"] == "words" and not (song / P.CHECK_FILE).exists()


def test_local_align_job_cancel_does_not_fall_back(song, monkeypatch):
    """fork：按停止不能當成強制對齊失敗、改跑舊方法再寫入。"""
    import pipeline as P

    def cancelled(*a, **k):
        raise P.JobCancelled()

    monkeypatch.setattr(P, "mms_align_lines", cancelled)
    monkeypatch.setattr(P, "ensure_words", lambda *a: pytest.fail("取消後不該改跑舊方法"))
    with pytest.raises(P.JobCancelled):
        P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    assert not (song / "lyrics.lrc").exists()


def test_claude_align_keeps_its_times_when_forced_alignment_scores_low(song, client, monkeypatch):
    """fork：強制對齊的分數太低（多半對錯地方）：留著 Claude 已經付費的結果。"""
    import claude_api as C
    import gpu_worker as G
    import mms_align as M
    import pipeline as P

    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(G, "call", lambda *a, **k: [
        {"line": i, "pos": 0, "start": 40.0 + i, "ctc": M.MIN_SCORE - 0.01, "conf": 1.0, "reasons": []} for i in (0, 1)])
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert "[00:4" not in r.get_json()["lrc"] and P.read_meta(song)["align_method"] == "claude"


def test_claude_align_uses_forced_alignment_for_sung_lines(song, client, monkeypatch):
    import claude_api as C
    import pipeline as P

    reply = claude_reply()
    reply["lines"][1]["sung"] = False
    seen = []
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (reply, {}))
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, skip=(), **k: seen.append(skip) or (_mms(lines), []))
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [[1]] and "第 2 句" in r.get_json()["note"]
    assert "[00:05.00]" in r.get_json()["lrc"]   # fork：沒唱的句子也用強制對齊內插的時間
    assert P.read_meta(song)["align_method"] == "claude+mms" and (song / P.CHECK_FILE).exists()


def test_claude_align_tolerates_malformed_items(song, client, monkeypatch):
    """fork：Claude 回傳的元素格式不對時當成沒配到，不要 500；沒做成強制對齊就不留上一次的需檢查清單。"""
    import claude_api as C
    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])
    reply = claude_reply()
    reply["lines"][1] = "壞掉"
    reply["notes"] = 7
    reply["lines"][0]["anchors"].append({"a": 1})
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (reply, {}))
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert P.read_meta(song)["align_method"] == "claude" and not (song / P.CHECK_FILE).exists()


def test_korean_lyrics_use_forced_alignment(_no_mms_align):
    """原本沒有韓文的讀音轉換所以走舊方法；Q4 加了（mms_align._hangul）。"""
    assert _no_mms_align(["사랑해"]) is True
    assert _no_mms_align(["愛 love"]) is True


@pytest.mark.parametrize("line", ["canción de amor", "Привет мир", "Ａ愛"])
def test_accented_and_cyrillic_lyrics_skip_forced_alignment(_no_mms_align, line):
    """UNIT_RE 只認 ASCII 英數：重音字母會把一個詞切開、整句西里爾字母沒有任何單位，所以走舊方法。"""
    assert _no_mms_align([line]) is False


@pytest.mark.parametrize("how", ["use", "import", "apply"])
def test_replacing_the_whole_lyrics_clears_the_check_list(song, client, how):
    import pipeline as P

    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n", "utf-8")
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    P.update_meta(song, align_check=2)
    if how == "use":
        r = client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "online"})
    elif how == "import":
        r = client.post(f"/api/songs/{SID}/lyrics/import", json={"text": "[00:01.00]第一句\n[00:05.00]第二句", "name": "a.lrc"})
    else:
        r = client.post(f"/api/songs/{SID}/lyrics/apply",
                        json={"candidate": {"synced": "[00:01.00]第一句\n[00:05.00]第二句", "source": "t"}})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert not (song / P.CHECK_FILE).exists() and "align_check" not in P.read_meta(song)


@pytest.mark.parametrize(("meta", "want"), [
    ({}, [[0, 1e9]]), ({"separation": "uvr", "back_ranges": [[1, 2]]}, [[0, 1e9]]),
    ({"separation": "dsp"}, None), ({"separation": "dsp", "back_ranges": [[1, 2]]}, [[1, 2]]),
    ({"separation": "dsp", "vocal_mode": "all"}, [[0, 1e9]])])
def test_mms_align_hears_backing_vocals(song, monkeypatch, meta, want):
    """fork：歌聲常被分到合音軌，整首都聽主唱＋合音；聲像分離的合音軌混著伴奏，只加使用者指定的段落。"""
    import gpu_worker as G
    import mms_align as M
    import pipeline as P

    P.update_meta(song, **meta)
    seen = []
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(G, "call", lambda name, d, lines, skip, ranges, *a, **k:
                        seen.append(ranges) or [{"line": 0, "pos": 0, "start": 1.0, "conf": 1.0, "reasons": []}])
    P.mms_align_lines(song, ["一"])
    assert seen == [want]


@pytest.mark.parametrize("how", ["use", "import", "undo"])
def test_check_list_held_open_by_another_program_does_not_fail_the_request(song, client, monkeypatch, how):
    """fork：Windows 上清單檔被別的程式開著時刪不掉：改寫成空清單，不能回 500（歌詞已經換了、來源卻沒換）。"""
    from pathlib import Path

    import pipeline as P

    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n", "utf-8")
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    P.update_meta(song, align_check=2)
    real = Path.unlink

    def locked(self, *a, **k):
        if self.name == P.CHECK_FILE:
            raise PermissionError(13, "使用中")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", locked)
    lrc = "[00:01.00]第一句\n"
    r = {"use": lambda: client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "online"}),
         "import": lambda: client.post(f"/api/songs/{SID}/lyrics/import", json={"text": lrc, "name": "a.lrc"}),
         "undo": lambda: client.put(f"/api/songs/{SID}/lyrics", json={"lrc": lrc, "clear_check": True})}[how]()
    assert r.status_code == 200, r.get_data(as_text=True)
    assert client.get(f"/api/songs/{SID}/align/check").json == {"v": 2, "lines": [], "texts": []}
    meta = P.read_meta(song)
    assert meta["lyrics_source"] == {"use": "online", "import": "import", "undo": "manual"}[how] and "align_check" not in meta


def test_clearing_the_check_list_never_raises(song, monkeypatch):
    """改寫也失敗時只記錄：Claude 對齊走到這裡，已經付費的結果還沒回傳。"""
    from pathlib import Path

    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])
    logged = []

    def fail(*a, **k):
        raise PermissionError(13, "使用中")

    monkeypatch.setattr(P, "log_error", lambda what, e: logged.append(what))
    monkeypatch.setattr(P, "atomic_write_text", fail)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", fail)
        P.clear_check(song)
    assert logged == ["save_check"]


@pytest.mark.parametrize("how", ["claude", "local", "local-sure"])
def test_alignment_is_kept_when_the_check_list_cannot_be_written(song, client, monkeypatch, how):
    """需檢查清單寫不進去：歌詞和來源照樣存好、不回 500（Claude 已經付費，回報失敗會讓人再付一次），也不回報找不到的句數。"""
    import claude_api as C
    import pipeline as P

    P.save_check(song, [{"line": 0, "reasons": ["舊"], "low": [0]}], ["舊歌詞"])
    P.update_meta(song, align_check=9, lyrics_source="online")
    real = P.atomic_write_text

    def locked(path, *a, **k):
        if path.name == P.CHECK_FILE:
            raise PermissionError(13, "使用中")
        real(path, *a, **k)

    monkeypatch.setattr(P, "atomic_write_text", locked)
    check = [] if how == "local-sure" else CHECK["lines"]
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), check))
    steps = []
    if how == "claude":
        monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
        r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert r.json["lrc"] == (song / "lyrics.lrc").read_text("utf-8")
    else:
        P.local_align_job(SID, ["第一句", "第二句"])(lambda s, p: steps.append(s))
    meta = P.read_meta(song)
    assert meta["lyrics_source"] == ("claude" if how == "claude" else "aligned") and "mms" in meta["align_method"]
    assert (song / "lyrics.lrc").read_text("utf-8").strip()
    assert meta.get("align_check") == (0 if how == "local-sure" else None)
    if steps:
        assert steps[-1] == f"對齊完成（{'每句都有把握' if how == 'local-sure' else '有 2 句沒把握，但需檢查清單沒有存到'}）"
    assert client.get(f"/api/songs/{SID}/align/check").json["lines"] == []   # 舊歌詞的清單不留著


def _stems(song):
    import pipeline as P

    return [P.read_audio(P.stem_path(song, n), fallback=False) for n in ("lead", "back")]


def _flat_stems(song):
    import numpy as np

    import pipeline as P

    y = np.full((2, P.SR * 5), 0.25, np.float32)
    P.write_wav(song / f"lead{P.STEM_EXT}", y, P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.zeros_like(y), P.SR)


def test_applying_the_same_back_ranges_again_leaves_stems_alone(song):
    """重送同樣的設定、工作中斷後重跑：淡入淡出的地方不能再搬一次。"""
    import numpy as np

    import pipeline as P

    _flat_stems(song)
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    assert P.apply_back_ranges(song) is True
    once, at = _stems(song), int(P.SR * 1.04)
    assert abs(once[0][0, at] - 0.125) < 1e-3
    assert P.apply_back_ranges(song) is False
    P.update_meta(song, back_ranges=[[1.0, 2.0], [3.0, 4.0]])   # 多一段：原本那段不動、新的照搬
    assert P.apply_back_ranges(song) is True
    twice = _stems(song)
    for a, b in zip(once, twice, strict=True):
        assert np.allclose(a[:, : P.SR * 5 // 2], b[:, : P.SR * 5 // 2], atol=1e-4)
    assert abs(twice[0][0, P.SR * 7 // 2]) < 1e-3 and np.allclose(twice[0] + twice[1], 0.25, atol=1e-3)


def test_extending_back_ranges_matches_applying_them_at_once(song):
    import numpy as np

    import pipeline as P

    got = []
    for steps in ([[[1.0, 3.0]]], [[[1.0, 2.0]], [[1.0, 3.0]]]):
        _flat_stems(song)
        P.update_meta(song, back_ranges_done=[])
        for rs in steps:
            P.update_meta(song, back_ranges=rs)
            assert P.apply_back_ranges(song) is True
        got.append(_stems(song)[0])
    assert np.allclose(got[0], got[1], atol=1e-3)


def test_real_separation_forgets_applied_back_ranges(song):
    """換上新分軌之前要清掉紀錄，不然重新分離後合音段落不會再套用。"""
    import numpy as np

    import pipeline as P

    t = np.arange(P.SR * 3) / P.SR
    y = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    P.write_wav(song / f"mix{P.STEM_EXT}", np.stack([y, y]), P.SR)
    P.update_meta(song, back_ranges_done=[[1.0, 2.0]])
    P.separate_dsp(song, lambda *a: None)
    assert P.read_meta(song)["back_ranges_done"] == []


def test_range_moved_back_to_lead_can_be_assigned_again(song, monkeypatch):
    """取消合音段落之後主唱補回把那段搬回主唱：再指定同一段時要重新搬。"""
    import numpy as np

    import pipeline as P

    _flat_stems(song)
    P.update_meta(song, back_ranges=[[1.0, 3.0]])
    P.apply_back_ranges(song)
    P.update_meta(song, back_ranges=[])
    n = P.SR * 5
    monkeypatch.setattr(P, "_lead_gap_gain", lambda *a: (np.ones(n, np.float32), 5.0, {"lines": 1, "moved_lines": 1, "weak": 0}))
    assert P.fix_lead_gaps(song) == 5.0
    assert abs(_stems(song)[0][0, P.SR * 2] - 0.25) < 1e-3
    P.update_meta(song, back_ranges=[[1.0, 3.0]])
    assert P.apply_back_ranges(song) is True
    assert abs(_stems(song)[0][0, P.SR * 2]) < 1e-3


def test_manual_save_keeps_the_check_list_unless_undoing_an_alignment(song, client):
    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])
    P.update_meta(song, align_check=2)
    assert client.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]第一句"}).status_code == 200
    assert (song / P.CHECK_FILE).exists() and P.read_meta(song)["align_check"] == 2
    assert client.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]第一句", "clear_check": True}).status_code == 200
    assert not (song / P.CHECK_FILE).exists() and "align_check" not in P.read_meta(song)


@pytest.mark.parametrize("raw", ["x", 5, {"a": 1}, [[1, "a"], [None, 2], [1], 3, [1e300, 1e301], [False, True], [1, 2]]])
def test_malformed_back_ranges_in_an_adopted_library_are_skipped(song, raw):
    import pipeline as P

    P.update_meta(song, back_ranges=raw)
    assert P._back_ranges(P.read_meta(song)) == ([(1.0, 2.0)] if isinstance(raw, list) else [])


@pytest.mark.parametrize(("spans", "moved"), [
    ([(0, 10), (18, 36)], False),      # 一句跨過段落：段落裡的安靜不能湊成「主唱連續不見 8 秒」
    ([(0, 10), (20, 34.5)], False),    # 大半在段落裡的句子，句尾露在外面
    ([(0, 10), (20, 32), (40, 44)], True),   # 段落外真的有一句被分到合音：照樣搬
])
def test_lead_fix_does_not_drag_harmony_next_to_back_ranges(song, monkeypatch, spans, moved):
    """段落外緊接著的純和聲不能搬到主唱（卡拉OK 會聽不到）；背景掃描和實際搬移用同一個判斷。"""
    import numpy as np

    import pipeline as P
    from leihu.web import background as B

    sr = P.SR
    t = np.arange(sr * 50) / sr
    tone = 0.3 * np.sin(2 * np.pi * 220 * t).astype(np.float32)
    lead, back = np.zeros_like(tone), np.zeros_like(tone)
    lead[:20 * sr] = tone[:20 * sr]
    back[20 * sr:int(35.5 * sr)] = tone[20 * sr:int(35.5 * sr)]   # 20–32 使用者指定，後面 3.5 秒是和聲
    if moved:
        back[40 * sr:44 * sr] = tone[40 * sr:44 * sr]
    for name, y in (("lead", lead), ("back", back)):
        P.write_wav(song / f"{name}{P.STEM_EXT}", np.stack([y, y]), sr)
    P.update_meta(song, back_ranges=[[20, 32]])
    monkeypatch.setattr(P, "_lyric_spans", lambda d: spans)
    assert bool(B._lead_gap(SID)) is moved
    assert bool(P.fix_lead_gaps(song)) is moved
    after = P.read_audio(P.stem_path(song, "lead"), fallback=False)[0]
    rms = lambda a, b: float(np.sqrt(np.mean(after[int(a * sr):int(b * sr)] ** 2)))  # noqa: E731
    assert rms(20, 35.5) < 1e-3 and (rms(41, 43) > 0.1) is moved


def test_lead_fix_leaves_back_ranges_in_backing(song, monkeypatch):
    import numpy as np

    import pipeline as P

    n = P.SR * 3
    P.write_wav(song / f"lead{P.STEM_EXT}", np.zeros((2, n), np.float32), P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.full((2, n), 0.25, np.float32), P.SR)
    P.update_meta(song, back_ranges=[[1.0, 2.0]])
    monkeypatch.setattr(P, "_lead_gap_gain",
                        lambda *a: (np.ones(n, np.float32), 3.0, {"lines": 1, "moved_lines": 1, "weak": 0}))
    assert P.fix_lead_gaps(song) == 2.0
    lead = P.read_audio(P.stem_path(song, "lead"), fallback=False)
    assert abs(lead[0, P.SR * 3 // 2]) < 1e-3 and abs(lead[0, P.SR // 2] - 0.25) < 1e-3


@pytest.mark.parametrize("end", [2.15, 2.04])   # 剩 0.85、0.96 秒（四捨五入成 1.0 也不算）
def test_lead_fix_skips_when_back_ranges_leave_less_than_one_second(song, monkeypatch, end):
    """上游的門檻是搬不到 1 秒就不動；歸零使用者指定的合音段之後也要照這個規則（不重寫兩軌、不作廢 KEY 版本）。"""
    import numpy as np

    import pipeline as P

    n = P.SR * 3
    P.write_wav(song / f"lead{P.STEM_EXT}", np.zeros((2, n), np.float32), P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.full((2, n), 0.25, np.float32), P.SR)
    P.update_meta(song, back_ranges=[[0.0, end]])
    monkeypatch.setattr(P, "_lead_gap_gain",
                        lambda *a: (np.ones(n, np.float32), 3.0, {"lines": 1, "moved_lines": 1, "weak": 0}))
    assert P.fix_lead_gaps(song) == 0.0
    lead = P.read_audio(P.stem_path(song, "lead"), fallback=False)
    meta = P.read_meta(song)
    assert abs(lead[0, P.SR * 5 // 2]) < 1e-3 and not meta.get("pitch_stale") and meta["lead_fix_sec"] == 0.0


def test_overlapping_back_ranges_add_backing_once():
    import numpy as np

    import mms_align as M

    y, b = np.full(M.SR * 4, 0.1, np.float32), np.full(M.SR * 4, 0.2, np.float32)
    M.mix_back(y, b, [[0, 2], [1, 3]])
    assert np.allclose(y[[0, M.SR + 1, M.SR * 5 // 2]], 0.3) and abs(y[M.SR * 7 // 2] - 0.1) < 1e-6
    M.mix_back(y, b, [[3.5, 99], [-5, -1]])   # 超出長度、負的段落不出錯
    assert abs(y[-1] - 0.3) < 1e-6


def test_same_millisecond_lyrics_backups_do_not_overwrite(song, monkeypatch):
    import pipeline as P

    monkeypatch.setattr(P.time, "time", lambda: 1_800_000_000.123)
    lrc = song / "lyrics.lrc"
    P.atomic_write_text(lrc, "一")
    P.atomic_write_text(lrc, "二")
    P.atomic_write_text(lrc, "三")
    assert _history(song) == ["一", "二"]


@pytest.mark.parametrize(("ranges", "flagged"), [(None, True), ([[0, 3]], False)])
def test_mms_refine_counts_backing_vocals_in_back_ranges(song, ranges, flagged):
    import numpy as np

    import mms_align as M
    import pipeline as P

    n = P.SR * 3
    P.write_wav(song / f"lead{P.STEM_EXT}", np.zeros((2, n), np.float32), P.SR)
    P.write_wav(song / f"back{P.STEM_EXT}", np.full((2, n), 0.25, np.float32), P.SR)
    units = [{"line": 0, "pos": 0, "start": 1.0, "end": 1.2, "ctc": 0.9, "nlet": 2, "reasons": []}]
    M.refine(units, song, [], ranges)
    assert (units[0]["conf"] < M.LOW) is flagged


@pytest.mark.parametrize("line", ["月色正朦朧　與清風把酒相送", "Say I love you, 好嗎？", "Don't stop 123 사랑"])
def test_mms_line_units_match_lyric_unit_positions(line):
    """LRC 逐字時間和需檢查的位置靠兩邊切法一致（mms_align.line_units、pipeline._unit_spans）。"""
    import mms_align as M
    import pipeline as P

    assert [p for p, _ in M.line_units(line)] == [p for p, _ in P._unit_spans(line)]
