"""日文強制對齊（假名、漢字讀音）與沒有時間的歌詞自動逐字對齊。"""

from __future__ import annotations

import json
import re
import shutil
import sys
import types

import pytest

from mms_align import ensure_model as REAL_ENSURE_MODEL  # conftest 會換掉它（不真的下載 1.2 GB），這裡先拿原本的

SID = "autoalign1"
LRC = "[00:00.00]第一句\n[00:03.50]第二句\n"
BAD_TIMES = "[00:00:12]第一句\n[00:00:15]第二句"   # [時:分:秒]：當成沒有時間
PARTLY = "[00:00.00]作词 : A\n[00:01.00]制作统筹 : B\n第一句\n第二句\n第三句"   # 只有製作資訊有時間
PLAIN = {"plain": "第一句\n第二句", "synced": "", "source": "t", "track": "歌", "artist": "人"}


@pytest.fixture
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture
def song(P):
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def ready(P, monkeypatch, tmp_path):
    """強制對齊可以用（語言可以、模型已下載），對齊結果固定。"""
    import mms_align as M

    f = tmp_path / "model.pt"
    f.write_bytes(b"x")
    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "model_file", lambda models: f)
    monkeypatch.setattr(P, "ensure_words", lambda *a: pytest.fail("自動對齊不能改用舊方法"))
    seen = []

    def fake(d, lines, **k):
        seen.append((list(lines), k.get("strict")))
        return [{"t": 1.0 + 4 * i, "text": t, "chars": [(0, 1.0 + 4 * i)]} for i, t in enumerate(lines)], []

    monkeypatch.setattr(P, "mms_align_lines", fake)
    return seen


# ---------------------------------------------------------------- 日文讀音

@pytest.mark.parametrize(("kana", "want"), [
    ("きゃ", ["kya"]), ("しゃしん", ["sha", "shi", "n"]), ("ちょっと", ["cho", "to"]), ("じゅう", ["ju", "u"]),
    ("ふぁん", ["fa", "n"]), ("らーめん", ["ra", "me", "n"]), ("ゔぃ", ["vi"]), ("っ", []), ("ぁ", ["a"]),
])  # fmt: skip
def test_moras(kana, want):
    import mms_align as M

    assert M._moras(kana) == want


@pytest.mark.parametrize("line", ["きゃっとラーメン", "君は天才的なアイドル様 Yeah", "時々、ふと"])
def test_kana_units_start_on_lyric_unit_positions(P, line):
    """小字、促音、長音沒有自己的時間；其他字的位置要和歌詞的切法一致，時間才會寫在對的字上。"""
    import mms_align as M

    got, all_pos = [p for p, _ in M.line_units(line)], [p for p, _ in P._unit_spans(line)]
    skipped = [line[p] for p in all_pos if p not in got]
    assert set(got) <= set(all_pos) and set(skipped) <= set("ゃっーァィゥェォ、")
    assert "".join(t for _, t in M.line_units(line)) == "".join(c for c in line if c not in " 、")


def test_japanese_readings_replace_mandarin_ones():
    """漢字用字典的讀音，整個詞的讀音平均分給每個字；助詞は念 wa、其他的は照念 ha。"""
    import mms_align as M

    line = "今日は花"
    units = M.line_units(line)
    toks = [{"p": [["今日", "きょう"]]}, {"p": [["は", ""]], "pt": 1}, {"p": [["花", "はな"]]}]
    assert M._readings_ja(line, units, ["jin", "ri", "ha", "hua"], lambda s: toks) == ["kyo", "u", "wa", "hana"]
    assert M._readings_ja(line, units, ["jin", "ri", "ha", "hua"], lambda s: None) == ["jin", "ri", "ha", "hua"]
    # 音拍比字少：每個字都要分到字母，不然會被標成「查不到讀音」
    got = M._readings_ja("百舌鳥", M.line_units("百舌鳥"), ["bai", "she", "niao"], lambda s: [{"p": [["百舌鳥", "もず"]]}])
    assert all(got) and "".join(got) == "mozu"


def test_korean_is_spelled_from_its_letters(monkeypatch):
    """CJK 的範圍包含韓文字：不能混進漢字拿去查國語拼音，不然後面漢字的讀音會整個錯位。"""
    import mms_align as M

    asked = []

    def lazy_pinyin(s, **k):
        asked.append(s)
        return ["ai"]

    monkeypatch.setitem(sys.modules, "pypinyin", types.SimpleNamespace(lazy_pinyin=lazy_pinyin, Style=types.SimpleNamespace(NORMAL=0)))
    assert M._romanize(M.line_units("사랑해 愛 닭은 love 의")) == ["sa", "rang", "hae", "ai", "dalg", "eun", "love", "ui"]
    assert asked == ["愛"] or asked == ["爱"]


def test_small_tsu_after_a_kanji_is_not_aligned():
    """「知って」的 っ 不發音：單獨當一個字會補成 a，連帶拉低分數、對錯位置。"""
    import mms_align as M

    assert M.line_units("知って行ッた") == [(0, "知"), (2, "て"), (3, "行"), (5, "た")]


def test_furigana_covers_every_kanji(P):
    """pipeline.furigana 的位置和對齊的切法對得上：每個漢字都拿得到讀音。"""
    import mms_align as M

    line = "誰もが目を奪われていく"
    units = M.line_units(line)
    got = M._readings_ja(line, units, ["?"] * len(units), P.furigana)
    assert all(r != "?" and r.isascii() for (_, u), r in zip(units, got, strict=True) if M.CJK.match(u))
    assert got[[u for _, u in units].index("を")] == "o"


def test_can_align_japanese_needs_the_dictionary(_no_mms_align, monkeypatch):
    import mms_align as M

    assert _no_mms_align(["時々ラーメン", "love"]) is True
    assert _no_mms_align(["人人々"]) is False   # 沒有假名：不當日文，「々」照舊不認得
    assert _no_mms_align(["あいう 사랑"]) is True and _no_mms_align(["사랑 canción"]) is False
    monkeypatch.setattr(M, "find_spec", lambda name: None)
    assert _no_mms_align(["時々ラーメン"]) is False and _no_mms_align(["愛"]) is True


def test_bopomofo_is_read_instead_of_rejecting_the_song(_no_mms_align, monkeypatch):
    """台語歌詞常用「ㄟ」：不能因為一個注音就整首不對齊。"""
    import mms_align as M

    line = "阮ㄟ心"
    assert _no_mms_align([line]) is True and _no_mms_align(["阮ê心"]) is False
    assert _no_mms_align(["ㄅㄨˊ ㄅㄚˇ ㄅㄚˋ ㄚ˙ 阮ㆤ"]) is True   # 聲調、台語擴充注音：不拼，但不能擋住整首
    assert M.line_units("ㄅㄨˊㆤ心") == [(0, "ㄅ"), (1, "ㄨ"), (4, "心")]
    monkeypatch.setitem(sys.modules, "pypinyin", types.SimpleNamespace(
        lazy_pinyin=lambda s, **k: ["ruan", "xin"], Style=types.SimpleNamespace(NORMAL=0)))
    assert M._romanize(M.line_units(line)) == ["ruan", "e", "xin"]


def test_compatibility_ideographs_do_not_swallow_other_scripts():
    import mms_align as M

    assert M.CJK.match("\uf900") and M.CJK.match("愛") and not any(M.CJK.match(c) for c in "사\ua000\ue000")


def test_taiwanese_readings():
    """台語讀音要落在對的字上：連續漢字當詞查，ⁿ、o͘ 換成英文字母，字典沒有的字照國語拼音。"""
    import mms_align as M

    conv = M._taiwanese()
    assert conv, "test 群組要裝 taibun"
    line = "因為驚你，逗 鬥陣 love 囝"
    units = M.line_units(line)
    base = ["yin", "wei", "jing", "ni", "dou", "dou", "zhen", "love", "jian"]
    assert M._readings_tw(line, units, base, conv) == ["in", "ui", "kian", "li", "dou", "tau", "tin", "love", "kian"]
    line = "你𠢕早 𨑨迌 𪜶"   # 台語常用字很多在擴充區
    units = M.line_units(line)
    assert M._readings_tw(line, units, ["?"] * len(units), conv) == ["li", "gau", "cha", "chhit", "tho", "in"]


def test_taiwanese_word_with_a_different_syllable_count_is_read_per_character():
    import mms_align as M

    conv = types.SimpleNamespace(get=lambda s: {"佗位": "toe", "佗": "to", "位": "ūi"}[s])
    assert M._readings_tw("佗位", [(0, "佗"), (1, "位")], ["tuo", "wei"], conv) == ["to", "ui"]


def test_taiwanese_is_optional(monkeypatch):
    """舊安裝沒有 taibun、或裝壞了：照國語拼音對，不能整首失敗。"""
    import mms_align as M

    monkeypatch.setattr(M, "_taibun", None)
    monkeypatch.setitem(sys.modules, "taibun", None)
    assert M._taiwanese() is None


@pytest.mark.parametrize(("line", "scores", "want"), [
    ("あい愛", {"zh": 0.1, "ja": 0.3, "tw": 0.2}, "ja"),   # 日文歌
    ("あい愛", {"zh": 0.3, "ja": 0.2, "tw": 0.1}, "zh"),   # 中文歌夾一句日文：漢字還是國語
    ("愛", {"zh": 0.2, "ja": 0.9, "tw": 0.3}, "tw"),       # 台語歌；沒有假名：不試日文
    ("愛", {"zh": 0.3, "ja": 0.9, "tw": 0.2}, "zh"),       # 國語歌
    ("阮の心", {"zh": 0.2, "ja": 0.25, "tw": 0.3}, "tw"),   # 台語歌詞用「の」：台語也要比
    ("愛・心", {"zh": 0.2, "ja": 0.9, "tw": 0.3}, "tw"),    # 「・」不是假名：不試日文
    ("love 사랑", {"zh": 0.2, "ja": 0.9, "tw": 0.9}, "zh"),   # 沒有漢字：不用多對一次
])  # fmt: skip
def test_align_keeps_the_better_reading(monkeypatch, tmp_path, line, scores, want):
    import mms_align as M

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "load_vocal", "refine", "cost_in_silence"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (None, 0.02))

    monkeypatch.setattr(M, "_taiwanese", lambda: "conv")
    monkeypatch.setattr(M, "_readings_ja", lambda *a: "ja")
    monkeypatch.setattr(M, "_readings_tw", lambda *a: "tw")

    def fa(*a, readings=None, **k):
        lang = readings(line, [], []) if readings else "zh"
        return [{"line": 0, "pos": 0, "text": lang, "start": 0.0, "end": 1.0, "ctc": scores[lang], "conf": 1.0, "reasons": []}]

    monkeypatch.setattr(M, "force_align", fa)
    assert M.align(tmp_path, [line], tmp_path, [], furigana=lambda s: None)[0]["text"] == want


@pytest.mark.parametrize(("ctc", "strict", "ok"), [(0.1, True, False), (0.1, False, True), (0.3, True, True)])
def test_strict_alignment_rejects_lyrics_that_do_not_match(P, song, monkeypatch, ctc, strict, ok):
    """自動對齊時，別首歌的歌詞不能硬對上去；使用者自己按的照舊給結果。"""
    import gpu_worker as G
    import mms_align as M

    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(G, "call", lambda *a, **k: [{"line": 0, "pos": 0, "start": 1.0, "ctc": ctc, "conf": 1.0, "reasons": []}])
    if ok:
        assert P.mms_align_lines(song, ["一"], strict=strict)[0][0]["t"] == 1.0
    else:
        with pytest.raises(P.UserError, match="對不上"):
            P.mms_align_lines(song, ["一"], strict=strict)


# ---------------------------------------------------------------- 自動對齊

@pytest.mark.parametrize("how", ["ROUGH_HOW", "OLD_ROUGH_HOW"])   # 舊版本寫的說明也要換掉
def test_auto_align_replaces_only_the_rough_times(P, song, ready, how):
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    P.update_meta(song, lyrics_source="online", notes=[f"已自動套用線上歌詞（歌／人，{getattr(P, how)}）。"])
    P.auto_align(song, LRC)(lambda *a: None)
    meta = P.read_meta(song)
    assert ready == [(["第一句", "第二句"], True)]
    assert (song / "lyrics.lrc").read_text("utf-8").startswith("[00:01.00]<00:01.00>第一句")
    assert (meta["lyrics_source"], meta["align_method"]) == ("online", "mms")
    assert meta["notes"] == ["已自動套用線上歌詞（歌／人，已自動逐字對齊）。"]


def test_auto_align_keeps_lyrics_edited_meanwhile(P, song, ready):
    (song / "lyrics.lrc").write_text("[00:02.00]使用者改過的\n", "utf-8")
    with pytest.raises(P.JobSkipped, match="改過"):
        P.auto_align(song, LRC)(lambda *a: None)
    assert ready == []   # 開始前就改過了：不用再花時間對齊
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:02.00]使用者改過的\n"
    assert "align_method" not in P.read_meta(song)


@pytest.mark.parametrize("edited", [False, True])
def test_auto_align_finishing_first_does_not_hold_back_a_manual_one(P, song, ready, edited):
    """自己按對齊時自動對齊還沒做完、先寫入時間：不是使用者改過歌詞，結果照常換上；之後真的改過才留著。"""
    f = song / "lyrics.lrc"
    f.write_text(LRC, "utf-8")
    auto, mine = P.auto_align(song, LRC), P.local_align_job(SID, ["第一句", "第二句", "第三句"], before=P.expect_lyrics(song, [LRC]))
    auto(lambda *a: None)
    assert f.read_text("utf-8") != LRC
    if edited:
        f.write_text("[00:02.00]使用者改過的\n", "utf-8")
        with pytest.raises(P.JobSkipped, match="改用對齊結果"):
            mine(lambda *a: None)
    else:
        mine(lambda *a: None)
    assert ("第三句" in f.read_text("utf-8"), (song / P.ALIGNED_FILE).exists()) == (not edited, edited)


def test_an_old_auto_align_does_not_excuse_a_later_edit(P, song, ready):
    """自動對齊換過、又還原之後才按對齊，等待期間別的視窗存了一份和那次自動對齊一樣的：那是別人存的，不能直接換掉。"""
    f = song / "lyrics.lrc"
    f.write_text(LRC, "utf-8")
    P.auto_align(song, LRC)(lambda *a: None)
    auto = f.read_text("utf-8")
    f.write_text(LRC, "utf-8")
    mine = P.local_align_job(SID, ["第一句", "第二句", "第三句"], before=P.expect_lyrics(song, [LRC]))
    f.write_text(auto, "utf-8")
    with pytest.raises(P.JobSkipped, match="改用對齊結果"):
        mine(lambda *a: None)
    assert f.read_text("utf-8") == auto and (song / P.ALIGNED_FILE).exists()


def test_auto_align_failure_keeps_the_rough_times(P, song, ready, monkeypatch):
    (song / "lyrics.lrc").write_text(LRC, "utf-8")

    def broken(*a, **k):
        raise P.UserError("歌詞和歌聲對不上")

    monkeypatch.setattr(P, "mms_align_lines", broken)
    with pytest.raises(P.JobSkipped, match="歌詞和歌聲對不上"):
        P.auto_align(song, LRC)(lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == LRC


def test_auto_align_leaves_the_lyrics_alone_when_the_online_copy_is_locked(P, song, ready, monkeypatch):
    """線上歌詞那一份寫不進去：目前的歌詞也不能換，不然工作顯示失敗、歌詞卻變了。"""
    for name in ("lyrics.lrc", "lyrics_online.lrc"):
        (song / name).write_text(LRC, "utf-8")
    P.update_meta(song, lyrics_source="online")
    write = P.atomic_write_text

    def locked(path, *a, **k):
        if path.name == "lyrics_online.lrc":
            raise PermissionError("locked")
        return write(path, *a, **k)

    monkeypatch.setattr(P, "atomic_write_text", locked)
    with pytest.raises(PermissionError):
        P.auto_align(song, LRC)(lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == LRC and "align_method" not in P.read_meta(song)


@pytest.mark.parametrize("why", ["model", "language", "empty", "lines", "chars"])
def test_auto_align_is_skipped_when_it_cannot_run(P, song, ready, monkeypatch, tmp_path, why):
    """模型要 1.2 GB：沒下載過就不自動下載。"""
    import mms_align as M

    if why == "model":
        monkeypatch.setattr(M, "model_file", lambda models: tmp_path / "none.pt")
    elif why == "language":
        monkeypatch.setattr(M, "can_align", lambda lines: False)
    assert P.auto_align(song, {"empty": "", "lines": "字\n" * 401, "chars": "字" * 6001}.get(why, LRC)) is None


@pytest.mark.parametrize(("path", "body", "auto"), [
    ("apply", {"candidate": PLAIN}, True),
    ("apply", {"candidate": {**PLAIN, "synced": "[00:01.00]第一句\n[00:05.00]第二句"}}, False),
    ("apply", {"candidate": {**PLAIN, "synced": BAD_TIMES}}, True),
    ("apply", {"candidate": {**PLAIN, "synced": BAD_TIMES, "plain": ""}}, True),
    ("apply", {"candidate": {**PLAIN, "synced": PARTLY}}, True),
    ("apply", {"candidate": {**PLAIN, "synced": "[00:01:00]第一句\n[00:05:00]第二句"}}, False),
    ("import", {"text": "[00:01:00]第一句\n[00:05:00]第二句", "name": "a.lrc"}, False),
    ("import", {"text": "第一句 3:00\n第二句", "name": "a.txt"}, True),
    ("import", {"text": PARTLY, "name": "a.lrc"}, True),
    ("import", {"text": "[00:01.00]第一句\n[00:05.00]第二句", "name": "a.lrc"}, False),
    ("import", {"text": "1\n00:00:01,000 --> 00:00:02,000\n第一句\n", "name": "a.srt"}, False),
])  # fmt: skip
def test_routes_queue_alignment_only_for_untimed_lyrics(P, app_module, song, ready, monkeypatch, path, body, auto):
    got = []
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, run: got.append((sid, run)) or "job1")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/lyrics/{path}", json=body).get_json()
    assert r.get("job") == ("job1" if auto else None) and ("job" in r) is auto
    assert [sid for sid, _ in got] == ([SID] if auto else [])
    if auto:
        got[0][1](lambda *a: None)
        assert (song / "lyrics.lrc").read_text("utf-8").startswith("[00:01.00]<")


def test_lyrics_with_few_times_keep_their_order(P, song):
    """只有少數幾句有時間：當成沒有時間，順序照原本的，時間標記和製作資訊不能變成歌詞。"""
    rows = ["第一句", "[00:10.00]<00:10.00>第二句", "第三句", "第四句"]
    lrc, _ = P.apply_candidate(song, {**PLAIN, "plain": "", "synced": "\n".join(rows)})
    assert [x.split("]")[-1] for x in lrc.split()] == ["第一句", "第二句", "第三句", "第四句"]
    lrc, how = P.import_lyrics(song, "\n".join(["[00:00.00]作詞：A", *rows]), {}, "a.lrc")
    assert [x.split("]")[-1] for x in lrc.split()] == ["第一句", "第二句", "第三句", "第四句"]
    assert how.startswith(P.UNTIMED) and all(x.startswith("[") for x in lrc.split())
    with pytest.raises(P.UserError):
        P.import_lyrics(song, "[00:00.00]作詞：A", {}, "a.lrc")   # 清掉製作資訊後沒有歌詞


def test_partly_timed_lyrics_lose_no_lines(P, song):
    """一半以上有時間：照用，沒有時間的句子留在原本的位置。不到一半：重複的副歌每次都要留著。"""
    half = "[00:10.00][00:30.00]副歌\n第二句\n[00:20.00]第三句"
    lrc, _ = P.apply_candidate(song, {**PLAIN, "synced": half})
    assert lrc == "[00:10.00]副歌\n第二句\n[00:20.00]第三句\n[00:30.00]副歌\n"
    few = "[00:10.00][00:30.00]副歌\n第二句\n第三句"
    for lrc, _ in (P.import_lyrics(song, few, {}, "a.lrc"), P.apply_candidate(song, {**PLAIN, "plain": "", "synced": few})):
        assert [x.split("]")[-1] for x in lrc.split()] == ["副歌", "第二句", "第三句", "副歌"]


@pytest.mark.parametrize(("head", "keeps"), [("", True), ("歌名\n", True), ("歌名\n歌手\n", True), ("一\n二\n三\n四\n", False)])
def test_title_above_translated_lyrics_does_not_drop_the_times(P, song, head, keeps):
    """一行原文配一行沒有時間的翻譯，上面再多一行歌名：照用原本的時間。前面沒有時間的比較多就不是歌名。"""
    text = head + "\n".join(f"[00:{t}.00]line {t}\n第{t}句" for t in (10, 20, 30))
    lrc, how = P.import_lyrics(song, text, {}, "a.lrc")
    assert ("[00:10.00]line 10\n第10句\n[00:20.00]line 20" in lrc) is keeps is not how.startswith(P.UNTIMED)


@pytest.mark.parametrize("site", ["netease", "kugou"])
def test_online_lyrics_with_few_times_drop_the_old_word_times(P, song, monkeypatch, site):
    """搜尋到的歌詞直接拿去套用：不能留著網站的逐字時間，和重新分配的句子時間互相矛盾。"""
    import base64

    raw = "[00:10.00]<00:10.00>我<00:10.50>愛你\n第二句\n第三句"
    song_row = {"id": 1, "name": "歌", "artists": [], "songname": "歌", "singername": "人", "hash": "h"}
    monkeypatch.setattr(P, "_http_json", lambda url, *a, **k: {
        "result": {"songs": [song_row]}, "data": {"info": [song_row]}, "candidates": [{"id": 1, "accesskey": "k"}],
        "lrc": {"lyric": raw}, "content": base64.b64encode(raw.encode()).decode()})
    [cand] = getattr(P, f"search_{site}")("歌")
    lrc, _ = P.apply_candidate(song, cand)
    assert "<" not in lrc and [x.split("]")[-1] for x in lrc.split()] == ["我愛你", "第二句", "第三句"]


@pytest.mark.parametrize("synced", ["", BAD_TIMES, "[00:01.00]第一句\n[00:05.00]第二句"])
def test_import_aligns_before_checking_the_lead_vocal(P, song, ready, monkeypatch, synced):
    """匯入時歌詞在旋律分析前套用，沒有時間的歌詞這時只有每句 3.5 秒的假時間：要先對齊，才逐句檢查主唱。"""
    from concurrent.futures import Future

    checked, fut = [], Future()
    fut.set_result(([], {}))
    monkeypatch.setattr(P, "find_candidates", lambda *a, **k: ([], [{**PLAIN, "synced": synced, "title_match": 1.0, "diff": None}]))
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: checked.append((d / "lyrics.lrc").read_text("utf-8")))
    steps = []
    assert P._apply_early_lyrics(song, {}, fut, lambda s, p: steps.append((s, p))) is True
    assert len(checked) == 1 and ("<00:01.00>" in checked[0]) is (synced in ("", BAD_TIMES))
    assert {p for _, p in steps} == {0.62}   # 對齊自己的進度不能讓匯入的進度跳來跳去


def test_background_search_queues_the_alignment(P, song, ready, monkeypatch):
    queued, pool = [], types.SimpleNamespace(submit=lambda fn: fn())
    monkeypatch.setattr(P, "_LYRICS_POOL", pool)
    monkeypatch.setattr(P, "fetch_candidates", lambda *a, **k: ([], {}))
    monkeypatch.setattr(P, "find_candidates", lambda *a, **k: ([], [{**PLAIN, "title_match": 1.0, "diff": None}]))
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, run: queued.append((sid, P._LIB_WRITERS[0])))
    P.search_lyrics_later(song, {}, apply_first=True)
    assert queued == [(SID, 0)]   # 放掉寫入者才排：不擋搬移歌曲庫


# ---------------------------------------------------------------- Codex 審查（Q4）

def test_a_failed_second_reading_keeps_the_mandarin_alignment(monkeypatch, tmp_path):
    """查台語讀音時出錯，不能把已經對好的國語結果一起丟掉。"""
    import mms_align as M

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "load_vocal", "refine", "cost_in_silence"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (None, 0.02))
    monkeypatch.setattr(M, "_taiwanese", lambda: types.SimpleNamespace(get=lambda s: 1 / 0))

    def fa(*a, readings=None, **k):
        if readings:
            readings("愛", [(0, "愛")], ["ai"])
        return [{"line": 0, "pos": 0, "text": "zh", "start": 0.0, "end": 1.0, "ctc": 0.1, "conf": 1.0, "reasons": []}]

    monkeypatch.setattr(M, "force_align", fa)
    assert M.align(tmp_path, ["愛"], tmp_path, [])[0]["text"] == "zh"


def test_a_failed_mandarin_reading_still_tries_the_others(monkeypatch, tmp_path):
    """國語拼音比較長、放不進短音檔時，台語讀音還是要試；全部不行才算失敗。"""
    import mms_align as M

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "load_vocal", "refine", "cost_in_silence"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (None, 0.02))
    monkeypatch.setattr(M, "_taiwanese", lambda: "conv")

    def fa(*a, readings=None, **k):
        if not readings:
            raise RuntimeError("歌詞太長、音檔太短，無法對齊")
        return [{"line": 0, "pos": 0, "text": "tw", "start": 0.0, "end": 1.0, "ctc": 0.3, "conf": 1.0, "reasons": []}]

    monkeypatch.setattr(M, "force_align", fa)
    assert M.align(tmp_path, ["愛"], tmp_path, [])[0]["text"] == "tw"
    with pytest.raises(RuntimeError, match="歌詞太長"):
        M.align(tmp_path, ["love"], tmp_path, [])


def test_section_labels_do_not_decide_the_language(P, song, _no_mms_align, monkeypatch):
    """[Refrão] 只是段落標籤：唱的全是英文就可以對齊。"""
    import mms_align as M

    monkeypatch.setattr(M, "can_align", _no_mms_align)
    monkeypatch.setattr(M, "model_file", lambda models: song / "meta.json")
    assert P.auto_align(song, "[00:00.00][Refrão]\n[00:03.50]I love you\n") is not None
    assert P.auto_align(song, "[00:00.00]Refrão\n[00:03.50]I love you\n") is None


def test_lyrics_changed_during_the_alignment_are_kept(P, song, ready, monkeypatch):
    """對齊做到一半，別的視窗改了歌詞：寫入前要再比對一次。"""
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    fake = P.mms_align_lines

    def edited(*a, **k):
        (song / "lyrics.lrc").write_text("[00:02.00]別的視窗改的\n", "utf-8")
        return fake(*a, **k)

    monkeypatch.setattr(P, "mms_align_lines", edited)
    with pytest.raises(P.JobSkipped, match="改過"):
        P.auto_align(song, LRC)(lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8") == "[00:02.00]別的視窗改的\n"


@pytest.mark.parametrize("exc", ["JobCancelled", "JobDeferred"])
def test_stopping_after_the_lyrics_were_written_is_still_done(P, song, ready, exc):
    """歌詞已經換好才按停止、全部暫停：不能回報成沒換上，畫面會留著舊的時間。"""
    (song / "lyrics.lrc").write_text(LRC, "utf-8")

    def report(step, p):
        if p == 1.0:
            raise getattr(P, exc)()

    P.auto_align(song, LRC)(report)
    assert "<00:01.00>" in (song / "lyrics.lrc").read_text("utf-8")


def test_a_skipped_job_does_not_count_as_stopped_by_the_user(P):
    """沒有換上對齊結果不是使用者按停止：這首歌沒做完的步驟還是要自動補；原因給畫面看。"""
    q = P.Jobs()   # 測試環境不開工作執行緒：排進去之後自己跑

    def run(report):
        raise P.JobSkipped("歌詞和歌聲對不上")

    jid = q.submit("process", SID, run, label="align")
    q.pending.clear()
    q._work(jid, run)
    j = q.get(jid)
    assert (j["status"], j["step"], j["skipped"]) == ("done", "歌詞和歌聲對不上", True)
    assert q.touched_songs() == set()


@pytest.mark.parametrize("path", ["apply", "import"])
def test_japanese_lyrics_survive_reading_before_the_alignment(P, app_module, song, ready, monkeypatch, path):
    """被轉成繁體的日文歌詞（来→來）：畫面一讀歌詞就會換回日文字形寫回，不能讓自動對齊當成歌詞改過了。"""
    got = []
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, run: got.append(run) or "job1")
    text = "君が來るまで待っている\n會いたいよ"
    c = app_module.app.test_client()
    body = {"candidate": {**PLAIN, "plain": text}} if path == "apply" else {"text": text, "name": "a.txt"}
    lrc = c.post(f"/api/songs/{SID}/lyrics/{path}", json=body).get_json()["lrc"]
    assert "来" in lrc and c.get(f"/api/songs/{SID}/lyrics").get_json()["lrc"] == lrc
    got[0](lambda *a: None)
    assert (song / "lyrics.lrc").read_text("utf-8").startswith("[00:01.00]<00:01.00>君が来る")


def test_bracketed_text_survives_and_is_not_aligned(P, song, monkeypatch):
    """[副歌]、[love] 這類方括號裡的字：不拿去對齊，也不能從歌詞檔消失。"""
    import gpu_worker as G
    import mms_align as M

    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(M, "model_file", lambda models: song / "meta.json")
    sent = []

    def call(name, d, lines, *a, **k):
        sent.extend(lines)
        return [{"line": i, "pos": p, "start": 1.0 + 4 * i + p / 10, "ctc": 0.3, "conf": 1.0, "reasons": []}
                for i, line in enumerate(lines) for p, _ in M.line_units(line)]

    monkeypatch.setattr(G, "call", call)
    lrc = "[00:00.00][Chorus]\n[00:03.50]I [love] you\n"
    (song / "lyrics.lrc").write_text(lrc, "utf-8")
    P.auto_align(song, lrc)(lambda *a: None)
    assert sent == ["        ", "I        you"]
    out = (song / "lyrics.lrc").read_text("utf-8")
    assert "<" in out
    assert [re.sub(r"^\[\d+:[\d.]+\]|<[\d:.]+>", "", x) for x in out.splitlines()] == ["[Chorus]", "I [love] you"]


def test_auto_align_also_updates_the_online_copy(P, song, ready):
    """切到辨識歌詞再切回線上歌詞，不能變回粗略的時間。"""
    for f in ("lyrics.lrc", "lyrics_online.lrc"):
        (song / f).write_text(LRC, "utf-8")
    P.update_meta(song, lyrics_source="online")
    P.auto_align(song, LRC)(lambda *a: None)
    assert (song / "lyrics_online.lrc").read_text("utf-8") == (song / "lyrics.lrc").read_text("utf-8") != LRC


@pytest.mark.parametrize("why", ["library", "model"])
def test_queued_auto_align_checks_again_before_running(P, song, ready, monkeypatch, tmp_path, why):
    """排隊期間換了歌曲庫（同編號的不是這首）、模型被刪掉（不能自動下載）：不做。"""
    import mms_align as M

    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    run = P.auto_align(song, LRC)
    if why == "library":
        monkeypatch.setitem(P.STORAGE, "adopt_gen", P.library_gen() + 1)
    else:
        monkeypatch.setattr(M, "model_file", lambda models: tmp_path / "none.pt")
    with pytest.raises(P.JobSkipped):
        run(lambda *a: None)
    assert ready == [] and (song / "lyrics.lrc").read_text("utf-8") == LRC
    assert ("align_wait" in P.read_meta(song)) is (why == "library")   # 新歌曲庫那一份的記號不是它的，不能清


def test_adopting_a_backup_library_keeps_its_reminder(P, song, ready, monkeypatch, app_module, tmp_path):
    """排隊中換成備份的歌曲庫（同一首、同一份歌詞）：取消排隊的工作時，不能清掉備份那一份的記號。"""
    from leihu.web.common import jobs

    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    jid = P.ALIGN_SUBMIT(SID, P.auto_align(song, LRC))
    shutil.copytree(song, tmp_path / "library" / SID)
    monkeypatch.setitem(P.STORAGE, "adopt_gen", P.library_gen())   # 測試完還原
    monkeypatch.setattr(P, "adopt_storage", lambda path: monkeypatch.setattr(P, "LIB", tmp_path / "library") or {"library": str(tmp_path / "library")})
    assert app_module.app.test_client().post("/api/storage/adopt", json={"path": "D:/x"}).status_code == 200
    assert jobs.get(jid)["status"] == "cancelled"
    assert "align_wait" in P.read_meta(tmp_path / "library" / SID)


@pytest.mark.parametrize("error", ["write", "skipped", "deferred", "cancelled"])
def test_import_survives_a_failed_alignment(P, song, ready, monkeypatch, error):
    """自動對齊是附加的：寫檔失敗時匯入照常做完；讓位時另外排一個對齊，重跑匯入才不會漏掉。"""
    queued, checked = [], []
    exc = {"write": PermissionError("locked"), "skipped": P.JobSkipped("對不上"), "deferred": P.JobDeferred("paused"), "cancelled": P.JobCancelled()}[error]

    def run(report):
        raise exc

    fut = types.SimpleNamespace(done=lambda: True, result=lambda: ([], {}))
    monkeypatch.setattr(P, "find_and_store_candidates", lambda *a, **k: run)
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, r: queued.append((sid, r)))
    monkeypatch.setattr(P, "fix_lead_gaps", checked.append)
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    if error in ("write", "skipped"):
        assert P._apply_early_lyrics(song, {}, fut, lambda *a: None) is True and checked == [song]
    else:
        with pytest.raises(P.JobCancelled):
            P._apply_early_lyrics(song, {}, fut, lambda *a: None)
    assert queued == ([(SID, run)] if error == "deferred" else [])


def test_import_aligns_once_even_if_vocals_move_between_stems(P, song, ready, monkeypatch):
    """對齊聽的是主唱＋合音加起來：之後把句子從合音搬回主唱、自動改用合唱模式，結果都一樣
    （test_stems.py::test_lead_fix_does_not_change_what_alignment_hears），不用再對一次。"""
    queued = []

    def run(report):
        (song / "lyrics.lrc").write_text("[00:09.00]<00:09.00>第一句\n[00:09.50]<00:09.50>第二句\n", "utf-8")

    def fix(d):
        P.update_meta(d, vocal_mode="all")
        return 4.0

    fut = types.SimpleNamespace(done=lambda: True, result=lambda: ([], {}))
    monkeypatch.setattr(P, "find_and_store_candidates", lambda *a, **k: run)
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, r: queued.append((sid, r)))
    monkeypatch.setattr(P, "fix_lead_gaps", fix)
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    assert P._apply_early_lyrics(song, {}, fut, lambda *a: None) is True
    assert queued == []


@pytest.mark.parametrize(("error", "left"), [
    (None, False), ("skipped", False), ("cancelled", False), ("deferred", True), ("write", True)])
def test_unfinished_alignment_is_remembered(P, song, ready, monkeypatch, error, left):
    """中途關掉程式的，重開後要補做：做完、對不上、使用者按停止才清掉記號；讓位、寫檔失敗的留著。"""
    exc = {"write": PermissionError("locked"), "skipped": P.JobSkipped("對不上"), "deferred": P.JobDeferred("paused"),
           "cancelled": P.JobCancelled(), None: None}[error]
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    run = P.auto_align(song, LRC)
    assert P.read_meta(song)["align_wait"] == P.lyrics_crc(LRC)

    def report(step, p):
        if exc and step == "寫入歌詞":
            raise exc

    if exc:
        with pytest.raises(type(exc)):
            run(report)
    else:
        run(report)
    assert ("align_wait" in P.read_meta(song)) is left


@pytest.mark.parametrize(("error", "left"), [(RuntimeError("out of memory"), True), ("mismatch", False), ("no worker", True)])
def test_crashed_alignment_is_retried_later(P, song, ready, monkeypatch, error, left):
    """記憶體不夠、處理程式被關掉：不是歌詞的問題，記號留著之後再試；歌詞和歌聲對不上的才不用再試。"""
    import gpu_worker as G

    exc = {"mismatch": P.UserError("歌詞和歌聲對不上"), "no worker": G._unavailable("處理程式無法啟動")}.get(error, error)
    monkeypatch.setattr(P, "mms_align_lines", lambda *a, **k: (_ for _ in ()).throw(exc))
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    with pytest.raises(P.JobSkipped):
        P.auto_align(song, LRC)(lambda *a: None)
    assert ("align_wait" in P.read_meta(song)) is left and (song / "lyrics.lrc").read_text("utf-8") == LRC


@pytest.mark.parametrize("broken", [False, True])
def test_unreadable_backing_track_falls_back_to_the_lead(song, monkeypatch, broken):
    """合音軌壞掉、被別的程式鎖住：只聽主唱，不能整首對不了。"""
    import numpy as np
    import soundfile as sf

    import mms_align as M

    af = types.SimpleNamespace(resample=lambda y, a, b: types.SimpleNamespace(numpy=lambda: y.copy()))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(from_numpy=lambda y: y))
    monkeypatch.setitem(sys.modules, "torchaudio", types.SimpleNamespace(functional=af))
    monkeypatch.setitem(sys.modules, "torchaudio.functional", af)
    for name, level in (("lead", 0.25), ("back", 0.5)):
        sf.write(str(song / f"{name}.wav"), np.full((M.SR, 2), level, np.float32), M.SR, subtype="FLOAT")
    if broken:
        (song / "back.wav").write_bytes(b"broken")
    assert M.load_vocal(song, [[0, 1e9]]).max() == pytest.approx(0.25 if broken else 0.75)
    assert (M._rms(song, "back") is None) is broken
    units = [{"line": 0, "pos": 0, "text": "啦", "start": 0.1, "end": 0.5, "ctc": 0.9, "nlet": 2, "reasons": []}]
    M.refine(units, song, [], [[0, 1e9]])
    assert units[0]["conf"] == 1


def test_newer_lyrics_keep_their_own_reminder(P, song, ready):
    """對齊期間又換了一份歌詞：舊的工作結束時，不能清掉新那份的記號。"""
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    old = P.auto_align(song, LRC)
    new = LRC.replace("第一句", "另一句")
    (song / "lyrics.lrc").write_text(new, "utf-8")
    P.auto_align(song, new)
    with pytest.raises(P.JobSkipped):
        old(lambda *a: None)
    assert P.read_meta(song)["align_wait"] == P.lyrics_crc(new)


def test_stopping_a_queued_alignment_forgets_it(P, song, ready, monkeypatch):
    """還在排隊就按停止：重開後不能又排一次。"""
    from leihu.web.common import jobs

    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    run = P.auto_align(song, LRC)
    jobs.freeze(True)
    try:
        jid = P.ALIGN_SUBMIT(SID, run)
        assert "align_wait" in P.read_meta(song) and jobs.cancel(jid)
    finally:
        jobs.freeze(False)
    assert "align_wait" not in P.read_meta(song) and ready == []


def test_stopping_a_queued_alignment_while_moving_waits_for_the_move(P, song, ready):
    """搬移歌曲庫的途中停掉排隊的對齊：不能改正在複製的 meta.json（大小對不起來，整次搬移失敗），搬完才清掉記號。"""
    import threading

    from leihu.web.common import jobs

    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    run = P.auto_align(song, LRC)
    jobs.freeze(True)
    try:
        jid = P.ALIGN_SUBMIT(SID, run)
        P.set_moving(True)
        try:
            assert jobs.cancel(jid) and "align_wait" in P.read_meta(song)
        finally:
            P.set_moving(False)
    finally:
        jobs.freeze(False)
    for t in threading.enumerate():
        if t.name == "write-after-move":
            t.join(10)
    assert "align_wait" not in P.read_meta(song) and ready == []


@pytest.mark.parametrize("when", ["後來", "同時", "沒有停止"])
@pytest.mark.parametrize("why", ["paused", "oom"])
def test_stopping_an_alignment_that_went_back_to_the_queue_forgets_it(P, song, monkeypatch, why, when):
    """做到一半讓位、記憶體不夠排回佇列，之後（或同時）按停止：背景掃描不能又排一次；沒按停止的要留著記號。"""
    q = P.Jobs()
    P.update_meta(song, align_wait=1)

    def run(report):
        if when == "同時":
            q.cancel(jid)
        raise P.JobDeferred("paused") if why == "paused" else RuntimeError("CUDA out of memory")

    def forget():
        assert q.lock.acquire(timeout=1)   # 要在佇列的鎖外面呼叫：收尾會拿歌曲資料的鎖
        q.lock.release()
        P.mutate_meta(song, lambda m: m.pop("align_wait"))
    run.on_cancel = forget
    monkeypatch.setattr(q, "_overlapping", lambda jid: True)
    q.freeze(True)   # 不要真的開始做：這裡自己呼叫 _work
    jid = q.submit("process", SID, run, label="align")
    q._on_cancel.pop(jid)   # 同 _next：取出來開始做
    q.pending.clear()
    q.state[jid]["status"] = "running"
    q._work(jid, run)
    if when == "後來":
        assert q.get(jid)["status"] == "queued" and q.cancel(jid)
    assert q.get(jid)["status"] == ("queued" if when == "沒有停止" else "cancelled")
    assert ("align_wait" in P.read_meta(song)) is (when == "沒有停止")


@pytest.mark.parametrize("case", ["same", "edited", "busy", "stopping"])
def test_alignment_lost_at_shutdown_is_queued_again(P, song, ready, monkeypatch, case):
    """重開後補排一次；歌詞改過的不能動；這首還在處理（匯入重跑）、按了停止還沒收尾完時先不排，下一輪再看。"""
    from leihu.web import background as B

    queued, busy, stopping = [], [case == "busy"], [case == "stopping"]
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    P.auto_align(song, LRC)
    if case == "edited":
        (song / "lyrics.lrc").write_text(LRC.replace("第一句", "我改的"), "utf-8")
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, run: queued.append((sid, run)))
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(song)])
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    looked = []
    monkeypatch.setattr(P, "lead_fix_needed", lambda m: looked.append(1))
    monkeypatch.setattr(P, "log_error", lambda where, e: pytest.fail(f"{where}: {e!r}"))   # _lead_fix_scan 吞例外
    monkeypatch.setattr(B, "_busy", lambda sid: busy[0])
    monkeypatch.setattr(B.jobs, "song_queued_or_running", lambda sid, kind=None, skip_cancelling=False: stopping[0] and not skip_cancelling)
    monkeypatch.setattr(B, "_LEAD_TRIED", set())
    B._lead_fix_scan()
    if case in ("busy", "stopping"):
        assert queued == looked == []   # 歌詞還是粗略的時間：也不能先逐句檢查主唱
        busy[0] = stopping[0] = False
        B._lead_fix_scan()
    B._lead_fix_scan()
    assert [sid for sid, _ in queued] == ([] if case == "edited" else [SID])
    if queued:
        queued[0][1](lambda *a: None)
        assert (song / "lyrics.lrc").read_text("utf-8").startswith("[00:01.00]") and "align_wait" not in P.read_meta(song)


def test_rerun_import_keeps_the_applied_lyrics_note(P, song, monkeypatch):
    """讓位、重開後重跑匯入：線上歌詞上次已經套用，不用再搜尋，「已自動套用…」的說明也要留著。"""
    note = "已自動套用線上歌詞（歌／人）。"
    (song / f"mix{P.STEM_EXT}").write_bytes(b"x")
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    (song / "lyrics_candidates.json").write_text("[]", "utf-8")
    P.update_meta(song, steps={"import": True, "lyrics": True}, lyrics_source="online", notes=[note])
    for name in ("step_separate", "step_pitch", "measure_stem_loudness"):
        monkeypatch.setattr(P, name, lambda *a: None)
    monkeypatch.setattr(P, "live_light_cfg", lambda cfg: None)
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: pytest.fail("不用再搜尋"))
    P.process_song(SID, ["import", "separate", "pitch", "lyrics"])(lambda *a: None)
    assert P.read_meta(song)["notes"] == [note]


@pytest.mark.parametrize(("text", "job"), [
    ("第一句\n第二句", True), (BAD_TIMES, True), ("第一句 --> 第二句", True),   # 不是認得的時間格式：每句間隔 3.5 秒
    ("[00:01.00]第一句", False), ("1\n00:00:01,000 --> 00:00:02,000\n第一句", False)])
def test_imported_file_without_usable_times_is_aligned(app_module, P, song, ready, monkeypatch, text, job):
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda sid, run: "job1")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/lyrics/import", json={"text": text, "name": "a.txt"}).get_json()
    assert r.get("job") == ("job1" if job else None), r


def test_import_does_not_align_lyrics_that_came_with_times(P, song, ready, monkeypatch):
    """線上歌詞本來就有時間（沒有排對齊工作）：搬了分軌也不能自動換掉它的時間。"""
    queued = []
    fut = types.SimpleNamespace(done=lambda: True, result=lambda: ([], {}))
    monkeypatch.setattr(P, "find_and_store_candidates", lambda *a, **k: None)
    monkeypatch.setattr(P, "ALIGN_SUBMIT", lambda *a: queued.append(a))
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: 4.0)
    (song / "lyrics.lrc").write_text(LRC, "utf-8")
    assert P._apply_early_lyrics(song, {}, fut, lambda *a: None) is True and queued == []


# ---------------------------------------------------------------- 準確度

@pytest.mark.parametrize(("lines", "meta", "want"), [
    (["男：我愛你", "女: 你愛我", "合：一起"], {}, ["  我愛你", "   你愛我", "  一起"]),
    (["汪：我", "By2：你"], {"artist": "汪蘇瀧／BY2"}, ["  我", "    你"]),
    (["汪苏泷：我"], {"lyrics_online": {"artist": "汪蘇瀧"}}, ["    我"]),   # 歌手名繁簡不同
    (["作詞：某人", "Composer: A", "曲終人散"], {}, ["     ", "           ", "曲終人散"]),
    (["和聲：某人", "愛"], {}, ["     ", "愛"]),
    (["合聲：啦啦啦", "愛", "合聲：喔喔"], {}, ["   啦啦啦", "愛", "   喔喔"]),   # 不去掉的話 mms_align.is_credit 會整句跳過
    (["和聲：啦啦啦", "愛", "和聲：喔喔"], {}, ["   啦啦啦", "愛", "   喔喔"]),   # 兩句不同的：是唱的，只去掉標籤
    (["Yumi：一", "Yumi：二", "Yumi：三"], {}, ["     一", "     二", "     三"]),
    (["他說：走", "愛", "他說：走", "他說：走"], {}, ["他說：走", "愛", "他說：走", "他說：走"]),   # 副歌重複同一句：是歌詞
    (["我說：再見", "我說：晚安", "我說：別走"], {}, ["我說：再見", "我說：晚安", "我說：別走"]),
    (["天：別下雨", "月天：唱"], {"artist": "五月天"}, ["天：別下雨", "   唱"]),   # 一個字的只認姓
    (["王：我"], {"artist": ["王"], "lyrics_online": "王"}, ["王：我"]),   # 資料格式不對：不能讓套用歌詞失敗
    (["腦子卻回覆說：不要", "[女：] 好"], {"artist": None, "lyrics_online": None}, ["腦子卻回覆說：不要", "     好"]),
])  # fmt: skip
def test_singer_labels_are_not_aligned(P, lines, meta, want):
    """合唱歌句首的「男：」「歌手名：」沒有唱出來；像標籤的歌詞不能刪。"""
    assert P._sung(lines, meta) == want


def test_a_labelled_line_keeps_its_text(P, song, monkeypatch):
    import gpu_worker as G
    import mms_align as M

    monkeypatch.setattr(M, "can_align", lambda lines: True)
    monkeypatch.setattr(G, "call", lambda name, d, lines, *a, **k: [
        {"line": 0, "pos": p, "start": 1.0 + p, "ctc": 0.3, "conf": 1.0, "reasons": []} for p, _ in M.line_units(lines[0])])
    out, _ = P.mms_align_lines(song, ["男：我愛"])
    assert P.lines_to_lrc(out) == "[00:03.00]男：<00:03.00>我<00:04.00>愛\n"


def test_pauses_inside_a_line_cost_a_little(monkeypatch, tmp_path):
    """句首的字不能飄到前面的雜音上；傳進來的聲學結果不能改到（同一份會拿來比好幾種讀音）。"""
    import numpy as np

    import mms_align as M

    got = {}

    class Tensor(list):
        def __getitem__(self, i):
            return self if i is None else list.__getitem__(self, i)

    def forced(em, targets, blank):
        got["em"] = em[0]
        raise RuntimeError("停在這裡")

    torch = types.SimpleNamespace(from_numpy=lambda a: Tensor([a]), tensor=lambda *a, **k: None, int32=None)
    AF = types.SimpleNamespace(forced_align=forced)
    for name, mod in {"torch": torch, "torchaudio": types.SimpleNamespace(functional=AF), "torchaudio.functional": AF}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(M, "_load_model", lambda *a: (None, {"*": 2, "a": 1}))
    monkeypatch.setattr(M, "_romanize", lambda us: ["a"] * len(us))
    em = np.zeros((20, 3), np.float32)
    with pytest.raises(RuntimeError, match="停在這裡"):
        M.force_align(em, 0.02, ["愛"], tmp_path, "cpu")
    assert 0.02 <= M.BLANK_COST <= 0.1   # 實測有效的範圍
    assert np.allclose(got["em"][:, 0], -M.BLANK_COST) and not got["em"][:, 1:].any() and not em.any()
    import pipeline as P
    with pytest.raises(P.UserError, match="歌詞太長"):   # 再試也一樣：要當成歌詞的問題，不是當掉
        M.force_align(em[:5], 0.02, ["愛"], tmp_path, "cpu")


def test_letters_cost_more_where_nobody_sings():
    """結尾靜音時，對不準的句子不能便宜地整句塞進去；空白和 star 不扣，歌聲前後 0.1 秒也不扣。"""
    import numpy as np

    import mms_align as M

    y = np.zeros(30 * 320 - 100, np.float32)   # 最後一格不滿
    y[10 * 320:12 * 320] = 0.1
    em = M.cost_in_silence(np.zeros((30, 5), np.float32), y)
    sung = np.zeros(30, bool)
    sung[5:17] = True
    assert not em[sung].any() and not em[:, [0, -1]].any()
    assert (em[~sung, 1:-1] == -M.SILENT_COST).all()
    assert not M.cost_in_silence(np.zeros((3, 5), np.float32), np.ones(960, np.float32)).any()   # 比前後留的範圍還短


def test_quiet_vocals_are_not_taken_for_silence():
    """整軌小聲 40 dB 的歌，唱的地方照樣算有人聲；完全沒有人聲時全部算靜音。"""
    import numpy as np

    import mms_align as M

    y = np.zeros(100 * 320, np.float32)
    y[20 * 320:80 * 320] = 0.0009   # 低於 SILENT_RMS
    em = M.cost_in_silence(np.zeros((100, 5), np.float32), y)
    assert not em[15:85].any() and (em[:15, 1:-1] < 0).all() and (em[85:, 1:-1] < 0).all()
    assert (M.cost_in_silence(np.zeros((100, 5), np.float32), y * 0.01)[:, 1:-1] < 0).all()


def test_leftover_noise_is_silence_when_singing_is_rare():
    """整首只唱幾秒：分離殘留的底噪不能當成有人聲。"""
    import numpy as np

    import mms_align as M

    y = np.full(1000 * 320, 5e-4, np.float32)
    y[100 * 320:120 * 320] = 0.1   # 2%
    em = M.cost_in_silence(np.zeros((1000, 5), np.float32), y)
    assert not em[100:120].any() and (em[200:, 1:-1] == -M.SILENT_COST).all()


@pytest.mark.parametrize(("level", "flagged"), [(0.1, [False, True]), (0.002, [False, True])])
def test_a_quiet_track_does_not_flag_every_line(monkeypatch, tmp_path, level, flagged):
    """「這裡幾乎沒有人聲」和這首歌的大聲處比：整軌很小聲的歌不能每句都標，真的沒聲音的句子照標。"""
    import numpy as np

    import mms_align as M

    lead = np.full(1000, level)
    lead[500:] = level * 0.03
    monkeypatch.setattr(M, "_rms", lambda d, name: lead.copy() if name == "lead" else np.zeros(1000))
    units = [{"line": i, "pos": 0, "text": "愛", "start": 1.0 + 6 * i, "end": 1.5 + 6 * i, "ctc": 0.5, "nlet": 2, "reasons": []} for i in (0, 1)]
    M.refine(units, tmp_path, [])
    assert ["這裡幾乎沒有人聲" in u["reasons"] for u in units] == flagged


def test_align_uses_the_silence_cost(monkeypatch, tmp_path):
    import numpy as np

    import mms_align as M

    y = np.zeros(100 * 320, np.float32)
    y[:50 * 320] = 0.1
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False)))
    for name in ("ensure_pypinyin", "ensure_model", "refine"):
        monkeypatch.setattr(M, name, lambda *a, **k: None)
    monkeypatch.setattr(M, "load_vocal", lambda *a: y)
    monkeypatch.setattr(M, "emissions", lambda *a, **k: (np.zeros((100, 5), np.float32), 0.02))
    got = []

    def fa(em, *a, **k):
        got.append(em)
        return [{"line": 0, "pos": 0, "text": "a", "start": 0.0, "end": 1.0, "ctc": 0.3, "conf": 1.0, "reasons": []}]

    monkeypatch.setattr(M, "force_align", fa)
    M.align(tmp_path, ["a"], tmp_path, [])
    assert not got[0][:50].any() and (got[0][60:, 1:-1] == -M.SILENT_COST).all()


def test_lyrics_without_usable_times_keep_every_line(app_module, P, song, monkeypatch):
    """只有製作資訊有時間、時間格式認不得：歌詞一句都不能少，標頭和時間也不能混進歌詞。"""
    monkeypatch.setattr(P, "auto_align", lambda *a: None)
    c = app_module.app.test_client()
    plain = "第一句\n第二句\n第三句"
    for path, body in [("apply", {"candidate": {**PLAIN, "synced": PARTLY, "plain": plain}}),
                       ("import", {"text": "[ti:歌名]\n[00:00:12]第一句\n[00:00:15]第二句\n第三句", "name": "a.lrc"})]:
        assert c.post(f"/api/songs/{SID}/lyrics/{path}", json=body).status_code == 200
        rows = P.parse_lrc((song / "lyrics.lrc").read_text("utf-8"))
        assert [r["text"] for r in rows] == plain.split("\n") and rows[0]["t"] == 0, path


def test_low_confidence_positions_match_the_front_end(P, song, monkeypatch):
    """前端用 UTF-16 算位置：𠢕 佔兩格，後面的字要跟著往後一格。"""
    import gpu_worker as G
    import mms_align as M

    monkeypatch.setattr(M, "can_align", lambda lines: True)
    units = [{"line": 0, "pos": i, "start": 1.0 + i, "conf": 0.1, "reasons": []} for i in range(3)]
    monkeypatch.setattr(G, "call", lambda *a, **k: units)
    out, check = P.mms_align_lines(song, ["𠢕人愛"])
    assert check[0]["low"] == [0, 2, 3] and [p for p, _ in out[0]["chars"]] == [0, 1, 2]   # 逐字時間照舊用 Python 的位置


@pytest.mark.parametrize("case", ["missing", "old_part", "broken", "good", "borrowed"])
def test_align_model_is_verified_before_use(P, monkeypatch, tmp_path, case):
    """對齊模型要核對大小和 SHA-256：壞的重抓、舊版下載到一半的接著抓；接用別的資料夾的不刪。"""
    import hashlib

    import mms_align as M

    good = b"model" * 100
    monkeypatch.setattr(M, "MODEL_SHA", hashlib.sha256(good).hexdigest())
    monkeypatch.setattr(M, "MODEL_SIZE", len(good))
    monkeypatch.setattr(P, "_model_file_ok", lambda p, size, sha: hashlib.sha256(p.read_bytes()).hexdigest() == sha)
    got = []

    def fetch(urls, dst, size, sha, progress):
        part = dst.with_name(dst.name + ".part")
        got.append((size, sha, part.exists()))
        progress(size, size, 1.0)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(good)
    monkeypatch.setattr(P, "fetch_file", fetch)
    f = tmp_path / "mms" / "hub" / "checkpoints" / "model.pt"
    f.parent.mkdir(parents=True)
    if case == "borrowed":
        (tmp_path / "mms" / "use_dir.txt").write_text(str(tmp_path / "other"), "utf-8")
        f = tmp_path / "other" / "hub" / "checkpoints" / "model.pt"
        f.parent.mkdir(parents=True)
    if case == "old_part":
        f.with_suffix(".part").write_bytes(good[:50])
    elif case != "missing":
        f.write_bytes(good if case == "good" else b"x" * len(good))
    REAL_ENSURE_MODEL(tmp_path)
    want = {"missing": [False], "old_part": [True], "broken": [False]}.get(case, [])
    assert got == [(M.MODEL_SIZE, M.MODEL_SHA, had_part) for had_part in want]
    assert f.read_bytes() == (b"x" * len(good) if case == "borrowed" else good)
