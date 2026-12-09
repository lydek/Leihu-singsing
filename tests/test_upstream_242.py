"""上游 2.4.1、2.4.2 同步時 fork 的調整（docs/next-version-plan.md「上游 2.4.2 同步」）。"""

from __future__ import annotations

import json
import shutil

import pytest

SID = "upstr24201"
INFO = "已自動套用線上歌詞（歌／歌手，相似度 90%）。"
WARN = "主唱和合音可能沒分好"


def heard(d, lines=("第一句", "第二句")):
    """2.4.2 的對齊要有辨識結果（lyrics_auto.lrc）和逐字時間（lyrics_words.json）：第 i 句從 1＋4i 秒開始，每字 0.3 秒。
    其他測試檔的 Claude 對齊案例也用這個準備資料（Claude 回 matches，秒數由程式對字）。"""
    rows, lrc = [], []
    for i, line in enumerate(lines):
        t = 1.0 + 4 * i
        lrc.append(f"[00:{t:05.2f}]{line}")
        rows += [[round(t + 0.3 * k, 2), round(t + 0.3 * k + 0.25, 2), ch] for k, ch in enumerate(line)]
    (d / "lyrics_auto.lrc").write_text("\n".join(lrc) + "\n", "utf-8")
    (d / "lyrics_words.json").write_text(json.dumps(rows, ensure_ascii=False), "utf-8")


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
    """Claude 只回每行對到第幾句；秒數照逐字時間，寫回時連 align_ratio 一起存（fork 的 _save_aligned、A2）。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: ({"matches": [1, 2]}, {}))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["ratio"] == 1.0
    meta = P.read_meta(lyr_song)
    assert meta["lyrics_source"] == "claude" and meta["align_ratio"] == 1.0 and meta["steps"]["lyrics"]
    lines = P.parse_lrc((lyr_song / "lyrics.lrc").read_text("utf-8"))
    assert [l["text"] for l in lines] == ["第一句", "第二句"] and lines[1]["t"] > lines[0]["t"]
    assert "<" in (lyr_song / "lyrics.lrc").read_text("utf-8")   # 逐字時間（Enhanced LRC）


def test_claude_align_needs_recognition(app_module, monkeypatch):
    import claude_api as C

    d = _lyr_song(app_module)
    try:
        (d / "lyrics_auto.lrc").unlink()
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


def test_step_lyrics_keeps_aligned_lyrics():
    """D：重新辨識時，本機對齊的歌詞和線上、匯入、Claude 對齊的一樣保留（辨識結果另存 lyrics_auto.lrc）。"""
    import inspect

    import pipeline as P

    assert '("online", "import", "claude", "aligned")' in inspect.getsource(P.step_lyrics)
    assert P.usage_score({"lyrics_source": "aligned"}) == P.usage_score({"lyrics_source": "claude"})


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
    assert ratio == 1.0 and [round(l["t"]) for l in out] == [1, 5, 9]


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
