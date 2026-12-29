"""上游 2.4.1、2.4.2 同步時 fork 的調整。"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

import pytest

SID = "upstr24201"
INFO = "已自動套用線上歌詞（歌／歌手，相似度 90%）。"
WARN = "主唱和合音可能沒分好"


def heard(d, lines=("第一句", "第二句")):
    """2.4.2 的對齊要有辨識結果（lyrics_auto.lrc）和逐字時間（lyrics_words.json）：第 i 句從 1＋4i 秒開始，每字 0.3 秒。
    其他測試檔的 Claude 對齊案例也用這個準備資料（回覆用 claude_reply）。"""
    rows, lrc = [], []
    for i, line in enumerate(lines):
        t = 1.0 + 4 * i
        lrc.append(f"[00:{t:05.2f}]{line}")
        rows += [[round(t + 0.3 * k, 2), round(t + 0.3 * k + 0.25, 2), ch] for k, ch in enumerate(line)]
    (d / "lyrics_auto.lrc").write_text("\n".join(lrc) + "\n", "utf-8")
    (d / "lyrics_words.json").write_text(json.dumps(rows, ensure_ascii=False), "utf-8")


def claude_reply(lines=("第一句", "第二句")):
    """2.4.3 Claude 逐字配對的回覆：heard(d, lines) 寫的字照順序一字對一字。"""
    n, out = 0, []
    for line in lines:
        out.append({"sung": True, "anchors": [[k + 1, n + k + 1] for k in range(len(line))], "start": None})
        n += len(line)
    return {"lines": out, "notes": ""}


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True},
                                             "last_opened": 9e12, "notes": [INFO, WARN]}, ensure_ascii=False), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 2.4.1：歌曲說明可以收掉


def test_is_info_note():
    import pipeline as P

    assert P.is_info_note(INFO) and P.is_info_note("已用標準模型分離")
    assert P.is_info_note("（分離）已自動改用合唱模式（旋律用主唱＋合音一起分析）。")
    assert not P.is_info_note(WARN) and not P.is_info_note("（顯示卡記憶體不到 6 GB，用標準模型）")


def test_dismiss_notes_modes(song):
    import pipeline as P

    assert P.dismiss_notes(song, texts=["沒有這則"]) == 0
    assert P.dismiss_notes(song, info_only=True) == 1 and P.read_meta(song)["notes"] == [WARN]
    assert P.dismiss_notes(song) == 1 and P.read_meta(song)["notes"] == []


def test_dismiss_notes_does_not_recreate_deleted_meta(tmp_path):
    """歌被刪掉（meta.json 不在）時不寫出只有 notes 的殘檔。"""
    import pipeline as P

    d = tmp_path / "gone"
    d.mkdir()
    assert P.dismiss_notes(d) == 0
    assert not (d / "meta.json").exists()


def test_open_song_dismisses_info_notes(app_module, song):
    r = app_module.app.test_client().get(f"/api/songs/{SID}")
    assert r.status_code == 200 and r.get_json()["notes"] == [WARN]


def test_open_song_while_moving_keeps_notes(app_module, song, monkeypatch):
    """fork（70）：搬移中開歌只讀，收說明寫到舊位置搬完就不見；留到下次開啟再收。"""
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "moving", True)
    before = (song / "meta.json").read_bytes()
    r = app_module.app.test_client().get(f"/api/songs/{SID}")
    assert r.status_code == 200 and r.get_json()["notes"] == [INFO, WARN]
    assert (song / "meta.json").read_bytes() == before


def test_dismiss_routes(app_module, song):
    client = app_module.app.test_client()
    r = client.post(f"/api/songs/{SID}/notes/dismiss", json={"texts": [WARN]})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "removed": 1}
    r = client.post("/api/notes/dismiss-all", json={})
    assert r.status_code == 200 and r.get_json()["removed"] >= 1
    assert app_module.app.test_client().get(f"/api/songs/{SID}").get_json()["notes"] == []


@pytest.mark.parametrize("url", ["/api/notes/dismiss-all", f"/api/songs/{SID}/notes/dismiss"])
def test_dismiss_blocked_while_moving(app_module, song, monkeypatch, url):
    """fork（69）：搬移中改 meta 的請求要擋（MOVE_BLOCK），不然寫到舊位置、搬完就不見。"""
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = app_module.app.test_client().post(url, json={})
    assert r.status_code == 400 and "搬移" in r.get_json()["error"]
    assert P.read_meta(song)["notes"] == [INFO, WARN]


# ---------------------------------------------------------------- 2.4.2：本機逐字對齊、Claude 只判斷句子位置


def _lyr_song(app_module, meta=None):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}, **(meta or {})},
                                            ensure_ascii=False), "utf-8")
    heard(d)
    return d


@pytest.fixture
def lyr_song(app_module):
    d = _lyr_song(app_module)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_claude_align_saves_ratio_and_word_times(app_module, lyr_song, monkeypatch):
    """Claude 只回逐字配對；秒數照逐字時間，寫回時連 align_ratio 一起存（fork 的 _save_aligned、A2）。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["ratio"] == 1.0
    meta = P.read_meta(lyr_song)
    assert meta["lyrics_source"] == "claude" and meta["align_ratio"] == 1.0 and meta["steps"]["lyrics"]
    assert time.time() - meta["aligned_at"] < 60   # 2.4.5
    lines = P.parse_lrc((lyr_song / "lyrics.lrc").read_text("utf-8"))
    assert [x["text"] for x in lines] == ["第一句", "第二句"] and lines[1]["t"] > lines[0]["t"]
    assert "<" in (lyr_song / "lyrics.lrc").read_text("utf-8")   # 逐字時間（Enhanced LRC）


def test_claude_align_needs_recognition(app_module, monkeypatch):
    import claude_api as C

    d = _lyr_song(app_module)
    try:
        (d / "lyrics_auto.lrc").unlink()
        (d / "lyrics_words.json").unlink()
        monkeypatch.setattr(C, "ask_tool", lambda *a, **k: pytest.fail("沒有辨識結果不該送出 Claude 請求"))
        r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句"})
        assert r.status_code == 400 and "辨識結果" in r.get_json()["error"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_local_align_route_queues_align_job(app_module, lyr_song, monkeypatch):
    from leihu.web import common

    seen = []
    monkeypatch.setattr(common.jobs, "submit", lambda kind, sid, fn, label=None, **k: seen.append((kind, sid, label)) or "j1")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/align/local", json={"text": "第一句\n第二句"})
    assert r.status_code == 200 and r.get_json() == {"job": "j1"}
    assert seen == [("process", SID, "align")]


def test_local_align_job_writes_lyrics_and_meta_together(app_module, lyr_song, monkeypatch):
    """fork（A2）：歌詞和來源在同一把鎖裡一起換（mutate_meta），不是先寫檔再另外 update_meta。"""
    import pipeline as P

    calls = []
    real = P.mutate_meta
    monkeypatch.setattr(P, "mutate_meta", lambda d, fn: (calls.append(d), real(d, fn))[1])
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    meta = P.read_meta(lyr_song)
    assert calls == [lyr_song] and meta["lyrics_source"] == "aligned" and meta["align_ratio"] == 1.0
    assert "<" in (lyr_song / "lyrics.lrc").read_text("utf-8")


def test_local_align_job_does_not_recreate_deleted_meta(app_module, lyr_song, monkeypatch):
    """做到一半歌被刪（meta.json 不在）：歌詞和 meta 都不寫，不留下殘缺的 meta。"""
    import pipeline as P

    real = P.align_lines_to_words

    def align(*a, **k):
        r = real(*a, **k)
        (lyr_song / "meta.json").unlink()
        return r

    monkeypatch.setattr(P, "align_lines_to_words", align)
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    assert not (lyr_song / "meta.json").exists() and not (lyr_song / "lyrics.lrc").exists()


def test_step_lyrics_keeps_aligned_lyrics(app_module, lyr_song, monkeypatch):
    """D：重新辨識時，本機對齊的歌詞和線上、匯入、Claude 對齊的一樣保留（辨識結果另存 lyrics_auto.lrc）。"""
    import numpy as np

    import gpu_worker as G
    import pipeline as P

    mine = "[00:01.00]對齊好的歌詞\n"
    (lyr_song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(lyr_song, lyrics_source="aligned")
    monkeypatch.setattr(G, "call", lambda *a, **k: {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [],
                                                    "lang": "zh", "lang_note": "", "language": "zh"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": True, "reasons": []})
    P.step_lyrics(lyr_song, {}, lambda *a: None)
    assert (lyr_song / "lyrics.lrc").read_text("utf-8") == mine
    assert P.read_meta(lyr_song)["lyrics_source"] == "aligned"
    assert (lyr_song / "lyrics_auto.lrc").exists()
    assert P.usage_score({"lyrics_source": "aligned"}) == P.usage_score({"lyrics_source": "claude"})


@pytest.mark.parametrize("source", ["aligned", "whisper"])
def test_unreliable_recognition_says_what_happened_to_the_lyrics(app_module, lyr_song, monkeypatch, source):
    """辨識不可靠：保留使用者的歌詞時不能說「已先留白」；只有原本就是辨識結果的才會留白。"""
    import numpy as np

    import gpu_worker as G
    import pipeline as P

    mine = "[00:01.00]目前的歌詞\n"
    (lyr_song / "lyrics.lrc").write_text(mine, "utf-8")
    P.update_meta(lyr_song, lyrics_source=source)
    monkeypatch.setattr(G, "call", lambda *a, **k: {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [],
                                                    "lang": "zh", "lang_note": "", "language": "zh"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": False, "reasons": ["太短"]})
    P.step_lyrics(lyr_song, {}, lambda *a: None)
    kept = source == "aligned"
    note = next(n for n in P.read_meta(lyr_song)["notes"] if "不夠準確" in n)
    assert (lyr_song / "lyrics.lrc").read_text("utf-8") == (mine if kept else "")
    assert ("已先留白" in note, "目前的歌詞沒有變" in note) == (not kept, kept)


def test_align_job_is_not_restored_after_restart(app_module):
    """align 工作帶著使用者貼的歌詞，queue.json 只存歌曲＋標籤，重開後不排回（上游也不存）。"""
    from leihu.web import background

    assert background._restorable("align") is False


def test_repeated_chorus_aligns_to_each_occurrence(tmp_path):
    """上游 5dc59e9：整首一起做全域比對，副歌重複時第二次對到第二次唱的位置（以前常整段對到後面那次）。"""
    import pipeline as P

    assert P._global_align(list("你好"), list("你好")) == [(0, 0, 1), (1, 1, 1)]
    words = [(1.0, 1.2, "我愛你"), (5.0, 5.2, "下一句"), (9.0, 9.2, "我愛你")]
    out, ratio = P.align_lines_to_words(["我愛你", "下一句", "我愛你"], tmp_path, words=words)
    assert ratio == 1.0 and [round(x["t"]) for x in out] == [1, 5, 9]


def test_line_with_few_trusted_chars_has_no_char_times(tmp_path):
    """上游 e955944：一句裡有可信時間的字不到七成，不寫逐字時間（練唱台改照旋律分配）。"""
    import pipeline as P

    words = [(1.0, 1.2, "我愛你"), (5.0, 5.2, "完全不同的字")]
    out, _ = P.align_lines_to_words(["我愛你", "沒有聽到這句歌詞"], tmp_path, words=words)
    assert out[0]["chars"] and out[1]["chars"] == []


def test_misheard_chars_next_to_matches_count_as_trusted(tmp_path):
    """上游 7e15e06：聽錯但旁邊有對上的字也算可信時間（「不後悔」聽成「不够坏」），這句照樣寫逐字時間。"""
    import pipeline as P

    out, ratio = P.align_lines_to_words(["我不後悔"], tmp_path, words=[(1.0, 2.0, "我不够坏")])
    assert ratio == 0.5 and len(out[0]["chars"]) == 4


# ---------------------------------------------------------------- 同步後的 fork 修正（第 2 個 fork commit 之前的審查清單 B、E、G、J、K、L、N、O）


def test_ref_lines_limits(app_module, lyr_song):
    """N：逐字對齊是 字數×辨識字數 的動態規劃，貼錯一整本書時在請求執行緒卡住、吃很多記憶體。"""
    client = app_module.app.test_client()
    for text in ("一\n" * 401, "一" * 6001):
        r = client.post(f"/api/songs/{SID}/align/local", json={"text": text})
        assert r.status_code == 400 and "太長" in r.get_json()["error"]
    assert client.post(f"/api/songs/{SID}/align/local", json={"text": "一\n" * 400}).status_code == 200


def test_align_size_guards(app_module, lyr_song, monkeypatch):
    """N：_global_align 超過格數上限丟 UserError；Claude 對齊在送出前就檢查，不要付了費才失敗。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(P, "ALIGN_MAX_CELLS", 8)
    with pytest.raises(P.UserError):
        P._global_align(list("一二三"), list("一二三"))
    with pytest.raises(P.UserError):
        P.check_align_size(["第一句"], [(0.0, 1.0, "第一句")])
    P.check_align_size(["一"], [(0.0, 1.0, "一")])
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: pytest.fail("太長不該送出 Claude 請求"))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 400 and "太長" in r.get_json()["error"]


def test_ensure_words_prechecks_and_raise_oom(app_module, tmp_path, monkeypatch):
    """E、O：沒裝 faster-whisper、還沒分離好給看得懂的訊息；重疊處理時 OOM 交給佇列（同 step_lyrics，fork 36）。"""
    from types import SimpleNamespace

    import numpy as np

    import gpu_worker as G
    import pipeline as P

    d = tmp_path / "s"
    d.mkdir()
    P.write_meta(d, {"id": "s"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": False})
    with pytest.raises(P.UserError, match="faster-whisper"):
        P.ensure_words(d, {}, lambda *a: None)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    with pytest.raises(P.UserError, match="分離"):
        P.ensure_words(d, {}, lambda *a: None)

    monkeypatch.setattr(P, "stem_path", lambda dd, name: d / "meta.json")   # 有主唱軌
    monkeypatch.setattr(P, "analysis_vocal", lambda dd: np.zeros(16, np.float32))
    monkeypatch.setattr(G, "CURRENT", SimpleNamespace(overlapping=lambda: True))
    seen = {}
    monkeypatch.setattr(G, "call", lambda *a, **k: seen.update(k) or {"words": [{"word": "字", "start": 1.0, "end": 1.2}]})
    P.ensure_words(d, {}, lambda *a: None)
    assert seen["raise_oom"] is True and json.loads((d / P.WORDS_FILE).read_text("utf-8")) == [[1.0, 1.2, "字"]]


def test_align_job_does_not_block_key_and_speed_changes(app_module, monkeypatch):
    """L：對齊歌詞不寫分軌，移調、變速不用等它（fork D6 的 stems_busy）。"""
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {"j": {"song": SID, "status": "running", "kind": "process", "label": "align"}})
    assert common.jobs.stems_busy(SID) is False
    monkeypatch.setattr(common.jobs, "state", {"j": {"song": SID, "status": "running", "kind": "process", "label": "separate"}})
    assert common.jobs.stems_busy(SID) is True


@pytest.mark.parametrize("path", ["unreliable", "keep_user", "keep_manual"])
def test_step_lyrics_saves_words_on_every_path(app_module, lyr_song, monkeypatch, path):
    """上游 14b2db1 的 save_words 放在 fork 的 step_lyrics 裡：辨識不可信、保留線上歌詞、保留手動歌詞都照樣存逐字時間。"""
    import numpy as np

    import gpu_worker as G
    import pipeline as P

    (lyr_song / P.WORDS_FILE).unlink()
    if path != "unreliable":
        (lyr_song / "lyrics.lrc").write_text("[00:01.00]使用者的歌詞\n", "utf-8")
        P.update_meta(lyr_song, lyrics_source="online" if path == "keep_user" else "manual")
    monkeypatch.setattr(G, "call", lambda *a, **k: {"words": [{"word": "辨識", "start": 1.0, "end": 2.0}], "stats": [],
                                                    "lang": "zh", "lang_note": "", "language": "zh"})
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    monkeypatch.setattr(P, "lyric_quality", lambda *a: {"ok": path != "unreliable", "reasons": ["測試"]})
    P.step_lyrics(lyr_song, {}, lambda *a: None)
    assert json.loads((lyr_song / P.WORDS_FILE).read_text("utf-8")) == [[1.0, 2.0, "辨識"]]
    if path != "unreliable":
        assert (lyr_song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]使用者的歌詞\n"


# 前端


CSS = (Path(__file__).resolve().parents[1] / "static" / "style.css").read_text("utf-8")


def test_toast_is_above_fine_tune_window():
    """逐字微調視窗蓋滿整個畫面（.ft z-index 60）：toast 要在上面，存檔失敗的提示才看得到。"""
    def z(sel):
        return int(re.search(rf"^{re.escape(sel)} \{{[^}}]*?z-index: (\d+)", CSS, re.M | re.S)[1])
    assert z(".toast") > z(".ft")


@pytest.mark.parametrize("body", [{}, {"texts": "已自動"}, {"texts": [1]}, ["已自動"]])
def test_dismiss_note_needs_a_list_of_texts(app_module, lyr_song, body):
    """審查（sub agent 第 1 輪）：沒給 texts 原本清掉這首全部說明、texts 不是清單時 500；前端一律送 texts 清單。"""
    import pipeline as P

    P.update_meta(lyr_song, notes=["已自動改用合唱模式", "下載失敗"])
    r = app_module.app.test_client().post(f"/api/songs/{SID}/notes/dismiss", json=body)
    assert r.status_code == 400 and "error" in r.get_json()
    assert P.read_meta(lyr_song)["notes"] == ["已自動改用合唱模式", "下載失敗"]


@pytest.mark.parametrize("body", [["第一句"], {"text": 1}, {"text": ["第一句"]}])
def test_align_routes_reject_bad_bodies(app_module, lyr_song, body):
    """審查（sub agent 第 1 輪）：JSON 不是物件、text 不是文字時回 400，不是 500。"""
    client = app_module.app.test_client()
    for path in ("align/local", "claude/align"):
        r = client.post(f"/api/songs/{SID}/{path}", json=body)
        assert r.status_code == 400 and "error" in r.get_json(), (path, r.get_data(as_text=True))


def test_local_align_job_cancelled_before_write_keeps_lyrics(app_module, lyr_song):
    """對齊途中按停止：寫入前就停下，不會「顯示已取消、歌詞卻換掉了」。"""
    import pipeline as P

    def report(msg, *a):
        if msg == "寫入歌詞":
            raise P.JobCancelled()

    with pytest.raises(P.JobCancelled):
        P.local_align_job(SID, ["第一句", "第二句"])(report)
    assert not (lyr_song / "lyrics.lrc").exists() and P.read_meta(lyr_song).get("lyrics_source") != "aligned"
