"""上游 2.4.3 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.3 同步」）。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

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


def _dropped(d):
    return [p.read_text("utf-8") for p in (d / "lyrics_history").glob("aligned_*.json")]


def _lock(monkeypatch, name, times=None):
    """名字是 name 的檔案被防毒、雲端同步鎖住，寫不進去。times 是第幾次寫的時候鎖著，None 是一直鎖著。"""
    import pipeline as P

    real, n = P.atomic_write_text, [0]

    def write(path, *a, **k):
        n[0] += path.name == name
        if path.name == name and (times is None or n[0] in times):
            raise PermissionError(13, "使用中")
        real(path, *a, **k)
    monkeypatch.setattr(P, "atomic_write_text", write)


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
    # 歌詞檔寫不進去：留著的對齊結果（可能付過費）不能先收掉；寫好了才收
    P.write_meta(song, P.read_meta(song) | {"lyrics_source": None})
    (song / "lyrics.lrc").write_text("", "utf-8")
    (song / P.ALIGNED_FILE).write_text("付費的", "utf-8")
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})
    with monkeypatch.context() as m:
        _lock(m, "lyrics.lrc")
        with pytest.raises(PermissionError):
            P.step_lyrics(song, {}, lambda *a: None)
    assert (song / P.ALIGNED_FILE).read_text("utf-8") == "付費的"
    P.step_lyrics(song, {}, lambda *a: None)
    assert not (song / P.ALIGNED_FILE).exists() and len(_dropped(song)) == 1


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


def test_only_auto_align_ignores_online_times(song, client, monkeypatch, tmp_path):
    """fork：自己按的本機對齊、Claude 對齊都拿線上歌詞的時間當參考；自動對齊的歌詞原本沒有時間，不拿。"""
    import claude_api as C
    import gpu_worker as G
    import mms_align as M
    import pipeline as P

    lines, lrc, seen = ["第一句", "第二句"], "[00:09.00]第一句\n[00:12.00]第二句\n", []
    (song / "lyrics_online.lrc").write_text("[00:01.00]第一句\n[00:05.00]第二句\n", "utf-8")
    (song / "lyrics.lrc").write_text(lrc, "utf-8")
    (tmp_path / "model.pt").write_bytes(b"x")
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "ensure_model", lambda *a: None)
    monkeypatch.setattr(M, "model_file", lambda models: tmp_path / "model.pt")
    monkeypatch.setattr(G, "call", lambda name, d, lines, skip, ranges, direct, hints, **k: seen.append(hints) or [
        {"line": i, "pos": 0, "start": 1.0 + 4 * i, "ctc": 0.9, "conf": 1.0, "reasons": []} for i in (0, 1)])
    P.local_align_job(SID, lines, only_if=P._read_lyrics(song))(lambda *a: None)
    P.local_align_job(SID, lines)(lambda *a: None)
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "\n".join(lines)})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [{}, {0: 1.0, 1: 5.0}, {0: 1.0, 1: 5.0}]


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


EDITED = "[00:09.00]等待期間改的\n"


def _snapshot(d):
    return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file() and p.name != "meta.json"}


@pytest.mark.parametrize("how", ["use", "import", "apply", "align/local", "claude/align"])
def test_replacing_lyrics_checks_what_the_window_knows(song, client, monkeypatch, how):
    """fork：這個視窗沒有要存的、別的視窗已經存過：帶來的 expect 對不上就回 409，什麼都不動、不付費、不排工作；對得上才做。"""
    import claude_api as C
    import pipeline as P
    from leihu.web import common

    paid, queued = [], []
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: paid.append(1) or (claude_reply(), {}))
    monkeypatch.setattr(common.jobs, "submit", lambda *a, **k: queued.append(1) or "j")
    (song / "lyrics.lrc").write_text(EDITED, "utf-8")
    (song / "lyrics_online.lrc").write_text("[00:01.00]線上\n", "utf-8")
    P.save_check(song, CHECK["lines"], CHECK["texts"])
    (song / P.ALIGNED_FILE).write_text("{}", "utf-8")   # 沒換成就不能收掉留著的對齊結果
    url = f"/api/songs/{SID}/" + (how if "/" in how else f"lyrics/{how}")
    body = {"which": "online", "text": "[00:01.00]第一句\n[00:05.00]第二句", "candidate": {"synced": "[00:01.00]第一句"}}
    before = _snapshot(song), P.read_meta(song)
    r = client.post(url, json={**body, "expect": "[00:01.00]舊的"})
    assert r.status_code == 409 and "別的視窗" in r.get_json()["error"]
    assert client.post(url, json={**body, "expect": 5}).status_code == 400
    assert (_snapshot(song), P.read_meta(song), paid, queued) == (*before, [], [])
    assert client.post(url, json={**body, "expect": EDITED}).status_code == 200


@pytest.mark.parametrize("how", ["import", "apply"])
def test_lyrics_saved_while_times_are_worked_out_are_not_replaced(song, client, monkeypatch, how):
    """fork：分配時間要算一下，這段時間別的視窗存了：寫入前在鎖裡比對，不能只在請求開始時看。"""
    import pipeline as P

    (song / "lyrics.lrc").write_text("[00:01.00]原本\n", "utf-8")

    def slow(lines, d, *a, **k):
        (song / "lyrics.lrc").write_text(EDITED, "utf-8")
        return [{"t": 1.0, "text": x, "chars": None} for x in lines]

    monkeypatch.setattr(P, "align_by_voice", slow)
    monkeypatch.setattr(P, "align_to_recognized", slow)
    r = client.post(f"/api/songs/{SID}/lyrics/{how}", json={"text": "一\n二", "candidate": {"plain": "一\n二"}, "expect": "[00:01.00]原本\n"})
    assert r.status_code == 409, r.get_data(as_text=True)
    assert (song / "lyrics.lrc").read_text("utf-8") == EDITED and not (song / "lyrics_online.lrc").exists()


@pytest.mark.parametrize("how", ["local", "claude"])
def test_manual_alignment_keeps_lyrics_edited_meanwhile(song, client, monkeypatch, how):
    """fork：自己按的對齊等待期間歌詞改過：留著改過的，結果（Claude 的付過費）另外存著，「改用對齊結果」才換上，連來源、需檢查清單一起。"""
    import claude_api as C
    import pipeline as P
    from leihu.web import common

    url, lrc = f"/api/songs/{SID}/lyrics", song / "lyrics.lrc"
    lrc.write_text("[00:01.00]原本\n", "utf-8")
    jobs, edit = [], [EDITED]

    def aligned(d, lines, **k):
        if edit:
            assert client.put(url, json={"lrc": edit.pop(), "expect": "[00:01.00]原本\n"}).status_code == 200
        return _mms(lines), [CHECK["lines"][0]]

    monkeypatch.setattr(P, "mms_align_lines", aligned)
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    monkeypatch.setattr(common.jobs, "submit", lambda kind, sid, fn, **k: jobs.append(fn) or "j")

    def run():
        r = client.post(f"/api/songs/{SID}/" + {"local": "align/local", "claude": "claude/align"}[how], json={"text": "第一句\n第二句"})
        assert r.status_code == 200, r.get_data(as_text=True)
        if how == "claude":
            return r.get_json()
        jobs.pop()(lambda *a: None)

    if how == "local":
        with pytest.raises(P.JobSkipped, match="改用對齊結果"):
            run()
    else:
        r = run()
        assert r["saved"] is False and "<" in r["lrc"]
    meta = P.read_meta(song)
    assert lrc.read_text("utf-8") == EDITED and meta["lyrics_source"] == "manual" and "align_method" not in meta
    assert not (song / P.CHECK_FILE).exists()
    assert client.get(url).get_json()["aligned"] is True
    assert client.post(url + "/use", json={"which": "aligned", "expect": "[00:01.00]舊的"}).status_code == 409
    assert client.get(url).get_json()["aligned"] is True   # 沒換上：還在

    got = client.post(url + "/use", json={"which": "aligned", "expect": EDITED}).get_json()
    meta = P.read_meta(song)
    source, method = {"local": ("aligned", "mms"), "claude": ("claude", "claude+mms")}[how]
    assert (got["source"], meta["lyrics_source"], meta["align_method"]) == (source, source, method)
    assert lrc.read_text("utf-8") == got["lrc"] and "<" in got["lrc"]
    assert json.loads((song / P.CHECK_FILE).read_text("utf-8"))["lines"] == [CHECK["lines"][0]]
    assert "aligned" not in client.get(url).get_json()
    assert client.post(url + "/use", json={"which": "aligned"}).status_code == 400

    (song / P.ALIGNED_FILE).write_text("{}", "utf-8")
    run()   # 結果和現在的一樣：畫面上的歌詞沒變，留著的那份也不動
    assert P.read_meta(song)["lyrics_source"] == source and (song / P.ALIGNED_FILE).exists()
    now = lrc.read_text("utf-8")
    assert client.put(url, json={"lrc": EDITED, "expect": now}).status_code == 200
    run()   # 沒有人改就直接換上，上次留著的不要了
    assert P.read_meta(song)["lyrics_source"] == source and not (song / P.ALIGNED_FILE).exists()


@pytest.mark.parametrize("how", ["local", "claude"])
def test_lyrics_saved_over_a_fresh_alignment_keep_the_result(song, client, monkeypatch, how):
    """fork：對齊剛換上，畫面上還有沒存的修改、選了留著改過的：存回去會蓋掉對齊結果（Claude 的付過費），要先留著，之後還能改用。"""
    import claude_api as C
    import pipeline as P

    url, lrc = f"/api/songs/{SID}/lyrics", song / "lyrics.lrc"
    check = [CHECK["lines"][0]] if how == "local" else None

    def aligned(d, lines, **k):
        if check is None:
            raise P.UserError("不能用強制對齊")
        return _mms(lines), check

    monkeypatch.setattr(P, "mms_align_lines", aligned)
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    if how == "local":
        P.local_align_job(SID, ["第一句", "第二句"], before="")(lambda *a: None)
    else:
        assert "saved" not in client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"}).get_json()
    fresh, was = lrc.read_text("utf-8"), P.read_meta(song)
    assert client.put(url, json={"lrc": EDITED, "manual": True, "expect": fresh}).status_code == 200
    got, meta = client.get(url).get_json(), P.read_meta(song)
    assert (got["lrc"], got["source"], got["aligned"]) == (EDITED, "manual", True)
    assert not (song / P.CHECK_FILE).exists() and "align_check" not in meta   # 清單是對齊結果的，不是改過的這份的
    assert client.put(url, json={"lrc": "[00:08.00]再改\n", "manual": True}).status_code == 200   # 來源已經是手動：留著的不能被蓋掉

    assert client.post(url + "/use", json={"which": "aligned"}).get_json()["lrc"] == fresh == lrc.read_text("utf-8")
    meta = P.read_meta(song)
    assert [meta.get(k) for k in ("lyrics_source", *P.ALIGN_FIELDS)] == [was.get(k) for k in ("lyrics_source", *P.ALIGN_FIELDS)]
    assert client.get(f"/api/songs/{SID}/align/check").get_json()["lines"] == (check or [])
    assert client.put(url, json={"lrc": fresh.replace("第一句", "第1句"), "expect": fresh}).status_code == 200
    assert "aligned" not in client.get(url).get_json()   # 在對齊結果上接著調：不用留


def _fake_align(monkeypatch, how):
    """讓對齊直接給結果；回傳做一次對齊的函式。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), []))
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))

    def run(client, how=how, before=None):
        if how == "local":
            P.local_align_job(SID, ["第一句", "第二句"], before=before)(lambda *a: None)
        else:
            assert client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"}).status_code == 200
    return run


@pytest.mark.parametrize("how", ["local", "claude"])
def test_switching_sources_keeps_the_alignment(song, client, monkeypatch, how):
    """fork：剛對齊好（或剛改用對齊結果）就切到線上歌詞、辨識結果：對齊結果要留著，三份可以來回切。"""
    import pipeline as P

    url = f"/api/songs/{SID}/lyrics"
    for name in ("online", "auto"):
        (song / f"lyrics_{name}.lrc").write_text(f"[00:01.00]{name}\n", "utf-8")
    _fake_align(monkeypatch, how)(client)
    lrc, meta = (song / "lyrics.lrc").read_text("utf-8"), P.read_meta(song)
    for which in ("online", "aligned", "auto", "online", "aligned"):
        r = client.post(url + "/use", json={"which": which})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert client.get(url).get_json().get("aligned", False) is (which != "aligned")
    assert (song / "lyrics.lrc").read_text("utf-8") == lrc
    assert [P.read_meta(song)[k] for k in ("lyrics_source", "align_method")] == [meta[k] for k in ("lyrics_source", "align_method")]


@pytest.mark.parametrize("held", [False, True])
def test_a_new_alignment_does_not_erase_the_kept_paid_one(song, client, monkeypatch, held):
    """fork：留著 Claude 對齊的結果時又按本機對齊（換上，或一樣留著）：Claude 的移到 lyrics_history/，不能無聲不見。"""
    import pipeline as P

    (song / P.ALIGNED_FILE).write_text("付費的", "utf-8")
    (song / "lyrics.lrc").write_text(EDITED, "utf-8")
    run = _fake_align(monkeypatch, "local")
    if held:
        with pytest.raises(P.JobSkipped):
            run(client, before="[00:01.00]舊的")
    else:
        run(client, before=EDITED)
    assert (song / P.ALIGNED_FILE).exists() is held
    assert [p.read_text("utf-8") for p in (song / "lyrics_history").glob("aligned_*.json")] == ["付費的"]


def test_holding_an_alignment_waits_for_the_file_and_takes_the_lock(song, monkeypatch):
    """之前留著的（可能付過費）剛好被防毒開著：等一下再備份，不能直接蓋掉。在 mutate_meta 外面叫的也要先拿鎖。"""
    import pipeline as P

    (song / P.ALIGNED_FILE).write_text("付費的", "utf-8")
    real, tries, write = P.shutil.copyfile, [], P.atomic_write_text

    def busy(src, to):
        assert src.name == P.ALIGNED_FILE
        tries.append(P._META_LOCK._is_owned())
        if len(tries) < 3:
            raise PermissionError(13, "被別的程式開著")
        return real(src, to)

    def check(path, *a, **k):   # 新的還沒寫好，這時程式被關掉：之前那份還在原位，也已經備份
        assert path.read_text("utf-8") == "付費的" and _dropped(song) == ["付費的"]
        write(path, *a, **k)
    monkeypatch.setattr(P.shutil, "copyfile", busy)
    monkeypatch.setattr(P, "atomic_write_text", check)
    P.hold_aligned(song, {"lrc": "新的"})
    monkeypatch.setattr(P, "atomic_write_text", write)
    assert tries == [True] * 3
    assert [p.read_text("utf-8") for p in (song / "lyrics_history").glob("aligned_*.json")] == ["付費的"]
    assert json.loads((song / P.ALIGNED_FILE).read_text("utf-8")) == {"lrc": "新的"}
    with pytest.raises(UnicodeEncodeError):   # 這次的寫不成檔案（半個 emoji）：之前那份放回來
        P.hold_aligned(song, {"lrc": "\ud83d"})
    assert json.loads((song / P.ALIGNED_FILE).read_text("utf-8")) == {"lrc": "新的"} and len(_dropped(song)) == 1


def test_kept_alignments_dropped_in_the_same_second_do_not_overwrite_each_other(song):
    import pipeline as P

    for x in "甲乙丙":
        (song / P.ALIGNED_FILE).write_text(x, "utf-8")
        P.drop_aligned(song)
    assert {p.read_text("utf-8") for p in (song / "lyrics_history").glob("aligned_*.json")} == set("甲乙丙")


@pytest.mark.parametrize("locked", ["lyrics.lrc", "meta.json", "all"])
def test_paid_alignment_survives_a_locked_lyrics_file(song, client, monkeypatch, locked):
    """fork：寫回時歌詞檔（或記來源的 meta.json）被防毒、雲端同步鎖住：Claude 的結果已經付費，不能回 500 就不見。另外留著；連那個都寫不進去也要回傳。"""
    import claude_api as C
    import pipeline as P

    real = P.atomic_write_text
    (song / "lyrics.lrc").write_text(EDITED, "utf-8")

    def write(path, *a, **k):
        if locked in ("all", path.name):
            raise PermissionError(13, "使用中")
        real(path, *a, **k)

    monkeypatch.setattr(P, "atomic_write_text", write)
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), []))
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200 and "<" in r.get_json()["lrc"], r.get_data(as_text=True)
    assert (song / "lyrics.lrc").read_text("utf-8") == EDITED
    kept = locked != "all"
    got = r.get_json()
    assert (got["saved"], "path" in got, (song / P.ALIGNED_FILE).exists()) == (False, not kept, kept) and got["why"]
    monkeypatch.setattr(P, "atomic_write_text", real)
    if kept:
        assert client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "aligned", "expect": EDITED}).get_json()["lrc"] == got["lrc"]
    else:   # 存在下載資料夾的那一份匯入回來，逐字時間都在
        back = client.post(f"/api/songs/{SID}/lyrics/import", json={"name": "x.lrc", "text": Path(got["path"]).read_text("utf-8")}).get_json()
        assert back["lrc"].strip() == got["lrc"].strip() and "job" not in back


def test_paid_alignment_does_not_replace_a_kept_one_that_cannot_be_moved(song, client, monkeypatch):
    """fork：之前留著的搬不進 lyrics_history/：不能被這次的蓋掉。這次的存到下載資料夾；連那裡也寫不進去就說沒有存到，不是 500。"""
    import claude_api as C
    import pipeline as P

    (song / P.ALIGNED_FILE).write_text("付費的", "utf-8")
    (song / "lyrics_history").write_text("不是資料夾", "utf-8")
    texts = iter(("[00:07.00]改一\n", "[00:08.00]改二\n"))
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: ((song / "lyrics.lrc").write_text(next(texts), "utf-8"), (claude_reply(), {}))[1])
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), []))
    for writable in (True, False):
        if not writable:
            monkeypatch.setattr(P, "unique_path", lambda p: p / "沒有這個資料夾" / "x.lrc")
        r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
        got = r.get_json()
        assert r.status_code == 200 and got["saved"] is False and got["lrc"], r.get_data(as_text=True)
        assert (Path(got["path"]).read_text("utf-8") == got["lrc"]) if writable else got["path"] == ""
        assert (song / P.ALIGNED_FILE).read_text("utf-8") == "付費的"


def test_swapping_in_a_kept_alignment_keeps_the_fresh_one_it_replaces(song, client, monkeypatch):
    """fork：Claude 和本機對齊一起跑，先做完的換上、後做完的留著：改用留著的那份時，換掉的也要留著，兩份可以來回換。"""
    import pipeline as P

    _fake_align(monkeypatch, "claude")(client)
    url, first = f"/api/songs/{SID}/lyrics", (song / "lyrics.lrc").read_text("utf-8")
    second = "[00:09.00]後做完的\n"
    P.hold_aligned(song, {"lrc": second, "source": "aligned", "fields": {"align_method": "mms"}, "check": None, "lines": []})
    for lrc, source in ((second, "aligned"), (first, "claude"), (second, "aligned")):
        assert client.post(url + "/use", json={"which": "aligned"}).get_json() == {"lrc": lrc, "source": source}
        got = client.get(url).get_json()
        assert (got["lrc"], got["source"], got["aligned"]) == (lrc, source, True)


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("locked", ["lyrics.lrc", "lyrics_aligned.json", "meta.json"])
def test_failed_swaps_leave_the_kept_alignment_alone(song, client, monkeypatch, held, locked):
    """fork：剛對齊好、之前還留著另一份時，換歌詞或存檔寫不進去：留著的還是原本那份，重試幾次也不會多出備份。"""
    import pipeline as P

    url = f"/api/songs/{SID}/lyrics"
    (song / "lyrics_online.lrc").write_text("[00:01.00]線上\n", "utf-8")
    _fake_align(monkeypatch, "claude")(client)
    if held:
        P.hold_aligned(song, {"lrc": "[00:09.00]之前留著的\n", "source": "claude", "fields": {}, "check": None, "lines": []})
    kept, lrc = (song / P.ALIGNED_FILE), (song / "lyrics.lrc")

    def state():
        return kept.exists() and kept.read_text("utf-8"), lrc.read_text("utf-8"), P.read_meta(song), _dropped(song)
    was = state()
    with monkeypatch.context() as m:
        _lock(m, locked)
        for _ in range(2):
            for send in (lambda: client.post(url + "/use", json={"which": "aligned"}),
                         lambda: client.post(url + "/use", json={"which": "online"}),
                         lambda: client.put(url, json={"lrc": EDITED, "manual": True})):
                assert send().status_code >= 400
                assert state() == was
    for _ in range(2):   # 半個 emoji 存不成檔案，也一樣
        assert client.put(url, json={"lrc": "[00:01.00]\ud83d", "manual": True}).status_code >= 400
        assert state() == was
    assert client.put(url, json={"lrc": EDITED, "manual": True}).status_code == 200   # 解鎖後照常：剛對齊好的換它留著
    assert json.loads(kept.read_text("utf-8"))["lrc"] == was[1] and len(_dropped(song)) == held


@pytest.mark.parametrize("nth", [1, 2, 3])
def test_swapping_alignments_is_all_or_nothing(song, client, monkeypatch, nth):
    """fork：兩份對齊結果互換時，第 nth 次寫來源剛好寫不進去：不是完全沒換就是換好了，不會留下「手動」來源、下次把換掉的那份弄丟。"""
    import pipeline as P

    _fake_align(monkeypatch, "claude")(client)
    url, first, second = f"/api/songs/{SID}/lyrics", (song / "lyrics.lrc").read_text("utf-8"), "[00:09.00]後做完的\n"
    P.hold_aligned(song, {"lrc": second, "source": "aligned", "fields": {"align_method": "mms"}, "check": None, "lines": []})
    with monkeypatch.context() as m:
        _lock(m, "meta.json", [nth])
        done = client.post(url + "/use", json={"which": "aligned"}).status_code == 200
    sides = [(first, "claude"), (second, "aligned")]
    for now in ([True, False] if done else [False, True]):
        got = client.get(url).get_json()
        assert (got["lrc"], got["source"], got["aligned"]) == (*sides[now], True)
        assert client.post(url + "/use", json={"which": "aligned"}).status_code == 200


@pytest.mark.parametrize("name", ["meta.json", "lyrics.lrc"])
@pytest.mark.parametrize("online", [None, "[00:01.00]線上\n"])
@pytest.mark.parametrize("auto", [False, True])
def test_local_alignment_that_cannot_be_written_changes_nothing(song, monkeypatch, auto, online, name):
    """fork：歌詞換好了、來源卻沒寫到的話，畫面說沒換上，之後改字又會存進線上歌詞那一份。"""
    import mms_align
    import pipeline as P

    (song / "lyrics.lrc").write_text(EDITED, "utf-8")
    copy = song / "lyrics_online.lrc"
    if online:
        copy.write_text(online, "utf-8")
    P.update_meta(song, lyrics_source="online", notes=[P.ROUGH_HOW], align_ratio=0.5)
    was = P.read_meta(song)
    monkeypatch.setattr(mms_align, "model_file", lambda models: song)   # 自動對齊只在模型已經下載好時才做
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, **k: (_mms(lines), []))
    _lock(monkeypatch, name)
    with pytest.raises(OSError):
        P.local_align_job(SID, ["第一句", "第二句"], only_if=EDITED if auto else None, before=EDITED)(lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == EDITED and P.read_meta(song) == was
    assert (copy.read_text("utf-8") if copy.exists() else None) == online


@pytest.mark.parametrize("source", ["claude", "whisper"])
@pytest.mark.parametrize("nth", [1, 2])
def test_plain_edit_never_leaves_the_old_source_on_new_lyrics(song, client, monkeypatch, source, nth):
    """fork：在對齊結果（或辨識結果）上接著改，歌詞存了、來源沒寫到的話，改過的會被當成原本的對齊結果留著、被重新辨識換掉。"""
    import pipeline as P

    url, old = f"/api/songs/{SID}/lyrics", "[00:05.00]原本的\n"
    (song / "lyrics.lrc").write_text(old, "utf-8")
    P.update_meta(song, lyrics_source=source)
    with monkeypatch.context() as m:
        _lock(m, "meta.json", [nth])
        assert client.put(url, json={"lrc": EDITED}).status_code == 500
    got = client.get(url).get_json()
    assert (got["lrc"], got["source"]) == ((old, source) if nth == 1 else (EDITED, "manual"))
    assert client.put(url, json={"lrc": EDITED}).status_code == 200
    assert client.get(url).get_json()["source"] == "manual" and not (song / P.ALIGNED_FILE).exists()


def test_plain_edit_of_online_lyrics_stays_online(song, client, monkeypatch):
    """調整線上歌詞的時間：meta.json 寫不進去也不能變成手動，不然之後調的不會存回線上歌詞那一份。"""
    import pipeline as P

    (song / "lyrics_online.lrc").write_text("[00:01.00]線上\n", "utf-8")
    P.update_meta(song, lyrics_source="online")
    url = f"/api/songs/{SID}/lyrics"
    with monkeypatch.context() as m:
        _lock(m, "meta.json")
        assert client.put(url, json={"lrc": EDITED}).status_code == 500
    got = client.get(url).get_json()
    assert (got["lrc"], got["online"], got["source"]) == (EDITED, EDITED, "online")


@pytest.mark.parametrize("which", ["put", "auto"])
def test_half_finished_swap_does_not_overwrite_the_online_lyrics(song, client, monkeypatch, which):
    """fork：目前是線上歌詞，換成別的時歌詞換了、來源沒寫到：之後改字不能存進線上歌詞那一份。"""
    import pipeline as P

    url, online = f"/api/songs/{SID}/lyrics", "[00:01.00]線上\n"
    for name, text in (("lyrics", online), ("lyrics_online", online), ("lyrics_auto", "[00:01.00]辨識\n")):
        (song / f"{name}.lrc").write_text(text, "utf-8")
    P.update_meta(song, lyrics_source="online")
    with monkeypatch.context() as m:
        _lock(m, "meta.json", [2])
        r = client.put(url, json={"lrc": EDITED, "manual": True}) if which == "put" else client.post(url + "/use", json={"which": which})
        assert r.status_code == 500
    if which == "auto":   # 沒換成：歌詞和來源都還是線上的，接著改的本來就是線上歌詞
        got = client.get(url).get_json()
        assert (got["lrc"], got["source"], got["online"]) == (online, "online", online)
        return
    assert client.put(url, json={"lrc": "[00:08.00]又改了\n"}).status_code == 200
    assert (song / "lyrics_online.lrc").read_text("utf-8") == online


def test_alignment_with_odd_fields_can_still_be_swapped_back(song, client):
    """接用的歌曲庫裡，清單和欄位不一定對：留著時照抄的話，之後整份都會被當成壞掉、換不回來。"""
    import pipeline as P

    url = f"/api/songs/{SID}/lyrics"
    (song / "lyrics.lrc").write_text("[00:05.00]付費的\n", "utf-8")
    P.update_meta(song, lyrics_source="claude", align_method="claude+mms", align_ratio="很多", align_check=None)
    for check in ({"lines": [1], "texts": []}, {"lines": [], "texts": [1]}, {"lines": "x", "texts": []}):
        (song / P.CHECK_FILE).write_text(json.dumps(check), "utf-8")
        assert client.put(url, json={"lrc": EDITED, "manual": True}).status_code == 200
        assert client.post(url + "/use", json={"which": "aligned"}).get_json() == {"lrc": "[00:05.00]付費的\n", "source": "claude"}
    meta = P.read_meta(song)
    assert meta["align_method"] == "claude+mms" and "align_ratio" not in meta


def test_using_a_kept_alignment_can_be_retried_when_the_source_was_not_saved(song, client, monkeypatch):
    """fork：歌詞換上了、來源寫不進去（回 500）：留著的那份還不能刪，不然再按一次會說沒有這份歌詞，來源也一直是手動。"""
    import pipeline as P

    url, r = f"/api/songs/{SID}/lyrics", {"lrc": "[00:05.00]付費的\n", "source": "claude", "fields": {}, "check": None, "lines": []}
    (song / "lyrics.lrc").write_text(EDITED, "utf-8")
    P.update_meta(song, lyrics_source="manual")
    P.hold_aligned(song, r)
    use = {"which": "aligned", "expect": EDITED}
    with monkeypatch.context() as m:
        _lock(m, "meta.json")
        assert client.post(url + "/use", json=use).status_code == 500
    assert client.get(url).get_json()["aligned"] is True
    assert client.post(url + "/use", json=use).get_json() == {"lrc": r["lrc"], "source": "claude"}
    got = client.get(url).get_json()
    assert (got["lrc"], got["source"], "aligned" in got) == (r["lrc"], "claude", False)


def test_two_rescued_alignments_do_not_overwrite_each_other(app_module, monkeypatch, tmp_path):
    """兩個視窗同時把付費的結果存到下載資料夾：檔名一樣，兩份都要在。"""
    import time
    from concurrent.futures import ThreadPoolExecutor

    import pipeline as P
    from leihu.web import lyrics as L

    real = P.unique_path
    monkeypatch.setenv("LIANTAI_DOWNLOADS", str(tmp_path))
    monkeypatch.setattr(P, "unique_path", lambda p: (real(p), time.sleep(0.1))[0])
    with ThreadPoolExecutor(2) as pool:
        paths = list(pool.map(lambda t: L._to_downloads("歌.lrc", t), "甲乙"))
    assert [Path(p).read_text("utf-8") for p in paths] == ["甲", "乙"]


@pytest.mark.parametrize("which", ["put", "online"])
@pytest.mark.parametrize("fails", [{"meta.json": [2]}, {"lyrics.lrc": [1], "meta.json": [2]}])
def test_half_finished_swap_still_keeps_the_right_alignment(song, client, monkeypatch, which, fails):
    """fork：歌詞換上了但來源沒寫到，或歌詞寫不進去、來源也改不回來：改了再存一次，留著的還是真正的對齊結果，不是換上的那份。"""
    import pipeline as P

    url = f"/api/songs/{SID}/lyrics"
    (song / "lyrics_online.lrc").write_text("[00:01.00]線上\n", "utf-8")
    _fake_align(monkeypatch, "claude")(client)
    fresh = (song / "lyrics.lrc").read_text("utf-8")
    P.hold_aligned(song, {"lrc": "[00:09.00]之前留著的\n", "source": "claude", "fields": {}, "check": None, "lines": []})
    with monkeypatch.context() as m:
        for name, times in fails.items():
            _lock(m, name, times)
        r = client.put(url, json={"lrc": EDITED, "manual": True}) if which == "put" else client.post(url + "/use", json={"which": "online"})
        assert r.status_code == 500
    assert client.put(url, json={"lrc": "[00:08.00]又改了\n", "manual": True}).status_code == 200
    assert len(_dropped(song)) == 1   # 只有之前留著的那份
    assert client.post(url + "/use", json={"which": "aligned"}).get_json()["lrc"] == fresh


@pytest.mark.parametrize("raw", ["", "[]", "{}", '{"lrc": 1, "source": "aligned", "fields": {}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "online", "fields": {}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": [], "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {"align_ratio": []}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {"align_ratio": true}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {"align_check": 1.5}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {"align_method": 1}, "check": null, "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {}, "check": [1], "lines": []}',
                                 '{"lrc": "x", "source": "claude", "fields": {}, "check": [], "lines": [1]}'])
def test_broken_kept_alignment_is_refused(song, client, raw):
    """接用的歌曲庫裡的檔案不一定對：說沒有這份歌詞，不是 500，目前的歌詞不動。"""
    import pipeline as P

    (song / "lyrics.lrc").write_text(EDITED, "utf-8")
    (song / P.ALIGNED_FILE).write_text(raw, "utf-8")
    r = client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "aligned"})
    assert r.status_code == 400 and "沒有這份歌詞" in r.get_json()["error"]
    assert (song / "lyrics.lrc").read_text("utf-8") == EDITED


def test_kept_alignment_from_another_library_gets_plain_newlines(song, client):
    """\\r 寫進檔案再讀回來會多空行，下一次存檔就被當成別的視窗改過。"""
    import pipeline as P

    (song / P.ALIGNED_FILE).write_text(json.dumps({"lrc": "[00:01.00]一\r\n[00:02.00]二\r", "source": "claude", "fields": {}, "check": None, "lines": []}), "utf-8")
    got = client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "aligned"}).get_json()["lrc"]
    assert got == client.get(f"/api/songs/{SID}/lyrics").get_json()["lrc"] == "[00:01.00]一\n[00:02.00]二\n"


def test_fixes_made_while_reading_do_not_hold_back_an_alignment(song, client, monkeypatch):
    """fork：對齊期間只是開過這首（讀的時候順便拿掉幻覺句子、存回去），不算改過歌詞。"""
    import pipeline as P

    raw = "[00:01.00]第一句\n[00:09.00]優優獨播劇場——YoYo Television Series Exclusive\n"
    (song / "lyrics.lrc").write_text(raw, "utf-8")

    def aligned(d, lines, **k):
        assert client.get(f"/api/songs/{SID}/lyrics").get_json()["lrc"] == (song / "lyrics.lrc").read_text("utf-8") != raw
        return _mms(lines), []

    monkeypatch.setattr(P, "mms_align_lines", aligned)
    P.local_align_job(SID, ["第一句"], before=P.expect_lyrics(song, None))(lambda *a: None)
    assert P.read_meta(song)["lyrics_source"] == "aligned" and not (song / P.ALIGNED_FILE).exists()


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
    (song / P.ALIGNED_FILE).write_text("留著的", "utf-8")
    if how == "use":
        r = client.post(f"/api/songs/{SID}/lyrics/use", json={"which": "online"})
    elif how == "import":
        r = client.post(f"/api/songs/{SID}/lyrics/import", json={"text": "[00:01.00]第一句\n[00:05.00]第二句", "name": "a.lrc"})
    else:
        r = client.post(f"/api/songs/{SID}/lyrics/apply",
                        json={"candidate": {"synced": "[00:01.00]第一句\n[00:05.00]第二句", "source": "t"}})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert not (song / P.CHECK_FILE).exists() and "align_check" not in P.read_meta(song)
    # 留著的對齊結果是舊歌詞的：換成別的歌詞就收掉、移到備份；切換來源不算（三份都還在，可以來回切）
    assert (song / P.ALIGNED_FILE).exists() is (how == "use")
    assert [p.read_text("utf-8") for p in (song / "lyrics_history").glob("aligned_*.json")] == ([] if how == "use" else ["留著的"])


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
