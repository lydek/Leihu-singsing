"""上游 2.4.1、2.4.2 同步時 fork 的調整（docs/next-version-plan.md「上游 2.4.2 同步」）。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jsslice import js_fn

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
    assert [x["text"] for x in lines] == ["第一句", "第二句"] and lines[1]["t"] > lines[0]["t"]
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
    """上游 14b2db1 的 save_words 放在 fork 的 step_lyrics 裡：辨識不可信、保留使用者歌詞、重開後保留手動版都照樣存逐字時間。"""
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
    P.step_lyrics(lyr_song, {"_keep_manual": path == "keep_manual"}, lambda *a: None)
    assert json.loads((lyr_song / P.WORDS_FILE).read_text("utf-8")) == [[1.0, 2.0, "辨識"]]
    if path != "unreliable":
        assert (lyr_song / "lyrics.lrc").read_text("utf-8") == "[00:01.00]使用者的歌詞\n"


# 前端（node）


node = shutil.which("node")
needs_node = pytest.mark.skipif(not node, reason="沒有 node")
APP = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text("utf-8")
CSS = (Path(__file__).resolve().parents[1] / "static" / "style.css").read_text("utf-8")


def _run(code: str) -> dict:
    r = subprocess.run([node, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


_LOCAL = """
const out = { commit: 0, step: [] };
const els = {};
const $ = s => (els[s] = els[s] || { value: s === "#ref-lyrics" ? "第一句" : "舊", textContent: "", disabled: false });
let libGen = 0;
const S = { song: { id: "a" }, lines: [], showLyr: true };
let DURING = {};
const hook = k => (DURING[k] || (() => {}))();
const api = async url => { if (url.endsWith("/align/local")) return { job: "j" }; hook("get"); return { align_ratio: 0.9 }; };
const waitJob = async (j, onStep) => { hook("wait"); onStep({ step: "對齊中" }); };
const reloadLyrState = async () => { hook("reload"); return S.song.id === "a" ? { lrc: "[00:01.00]第一句" } : undefined; };
const setLines = () => {}, setLineEnds = () => {}, distributeChars = () => null, lineLimit = () => 0;
const commitLines = () => { out.commit++; };
const pollJobs = () => {}, store = { set() {} }, syncLyrButtons = () => {}, toast = () => {};
"""


@needs_node
@pytest.mark.parametrize("when", ["none", "wait", "reload", "get", "adopt"])
def test_local_align_applies_only_to_the_same_song_and_library(when):
    """G：本機對齊要等佇列和重新辨識，期間換歌或接用別的歌曲庫，結果不能套到現在的畫面再自動存檔。
    reload：reloadLyrState 在換歌時回傳 undefined（上游直接 lyr.lrc 會 TypeError）。"""
    i, k = APP.find("function afterAlign("), APP.find('$("#align-local").onclick = async () => {')
    j = APP.find("\n};\n", k)
    if i < 0 or k < i or j < 0:
        pytest.fail('static/app.js 找不到 afterAlign、$("#align-local").onclick 這段：改名或改了格式的話，要一起改這個測試')
    hooks = {"none": "", "wait": 'DURING.wait = () => { S.song = { id: "b" }; };',
             "reload": 'DURING.reload = () => { S.song = { id: "b" }; };',
             "get": 'DURING.get = () => { S.song = { id: "b" }; };', "adopt": "DURING.get = () => { libGen++; };"}[when]
    code = (_LOCAL + APP[i:k] + APP[k:j + 4].replace("$(\"#align\").onclick", "void 0") + hooks + "\n"
            + 'els["#align-local"].onclick().then(() => console.log(JSON.stringify({ commit: out.commit, '
              'lrc: $("#lrc").value, state: $("#align-state").textContent })));\n')
    out = _run(code)
    if when == "none":
        assert out["commit"] == 1 and out["lrc"] == "[00:01.00]第一句"
    else:
        assert (out["commit"], out["lrc"]) == (0, "舊")
        # 換了歌之後，上一首的進度、錯誤訊息不寫到畫面上（wait：換歌後才回報的進度；reload：上游會顯示 TypeError）
        assert out["state"] == ("本機對齊中…" if when == "wait" else "對齊中")


@needs_node
def test_fine_tune_frame_keeps_scheduling_after_an_error():
    """J（fork F1）：逐字微調視窗的畫面迴圈先排下一幀，畫一次出錯不會整個停住。"""
    code = ("const out = { n: 0 }; const FT = { raf: 0 }; const el = { hidden: false }; const $ = () => el;\n"
            "const requestAnimationFrame = f => { out.n++; return 1; };\n"
            "const ftDraw = () => { throw new Error('壞了'); };\n" + js_fn(APP, "ftLoopFrame")
            + "try { ftLoopFrame(); } catch (e) {}\nconsole.log(JSON.stringify(out));\n")
    assert _run(code)["n"] == 1


@needs_node
def test_fine_tune_voice_envelope_follows_the_audio_buffer():
    """J：歌聲音量只依速度快取的話，換到同速度的另一首歌會畫上一首的音量。"""
    buf = "n => ({ sampleRate: 100, getChannelData: () => new Float32Array(10).fill(n) })"
    code = (f"const mk = {buf}; const FT = {{ env: null, envSpeed: 0 }}; const S = {{ speed: 1, bufs: {{ lead: mk(0.5) }} }};\n"
            + js_fn(APP, "ftEnv")
            + "const a = ftEnv(); S.bufs.lead = mk(0.2); const b = ftEnv();\n"
            + "console.log(JSON.stringify({ same: a === b, again: ftEnv() === b }));\n")
    assert _run(code) == {"same": False, "again": True}


def test_fine_tune_closes_when_song_or_lyrics_change():
    """J：換歌時先關（closeFineTune 會還原開視窗前的循環點，要在 openSong 清掉循環點之前）；整份歌詞換掉時也關。"""
    body = js_fn(APP, "openSong")
    close, clear = body.find("if (!$(\"#ft\").hidden) closeFineTune();"), body.find("S.loopA = S.loopB = null")
    assert 0 <= close < clear
    assert js_fn(APP, "setLines").splitlines()[1].strip().startswith('if (!$("#ft").hidden) closeFineTune();')


@needs_node
@pytest.mark.parametrize("focus", ["button", "mouse"])
def test_fine_tune_space_on_a_keyboard_focused_button(focus):
    """K（fork F3）：鍵盤移到視窗裡的按鈕上時，Space 是按那個按鈕，不是播放／暫停；滑鼠點過的照舊播放。"""
    i = APP.find('document.addEventListener("keydown", e => {   // 視窗開著時')
    j = APP.find("\n}, true);\n", i)
    if i < 0 or j < 0:
        pytest.fail("static/app.js 找不到逐字微調視窗的 keydown（結尾 }, true);）：改了格式的話，要一起改這個測試")
    src = APP[i:j + 10]
    code = (f"const out = {{ play: 0, stopped: false }}; let L;\n"
            f"const document = {{ addEventListener: (t, f) => (L = f), activeElement: {{ tagName: 'BUTTON', "
            f"matches: () => {'true' if focus == 'button' else 'false'} }} }};\n"
            "const el = { hidden: false, click: () => out.play++ };\n"
            "const $ = s => (s === 'dialog.modal[open]' ? null : el);   // 沒有對話框蓋在上面\n"
            + src + "\nL({ code: 'Space', preventDefault() {}, stopImmediatePropagation() { out.stopped = true; } });\n"
            "console.log(JSON.stringify(out));\n")
    out = _run(code)
    assert out == ({"play": 0, "stopped": False} if focus == "button" else {"play": 1, "stopped": True})


def test_toast_is_above_fine_tune_window():
    """逐字微調視窗蓋滿整個畫面（.ft z-index 60）：toast 要在上面，存檔失敗的提示才看得到。"""
    def z(sel):
        return int(re.search(rf"^{re.escape(sel)} \{{[^}}]*?z-index: (\d+)", CSS, re.M | re.S)[1])
    assert z(".toast") > z(".ft")


_MOVE = """
const out = { saved: 0 }; const FT = { sel: null };
const ftEnsureChars = () => {}, setLineEnds = () => {}, toast = () => {};
const commitLines = () => { out.saved++; };
"""


@needs_node
@pytest.mark.parametrize("lines,sel,dir,want", [
    (["Hello", "world again"], (1, 0), -1, ["Hello world", "again"]),
    (["see you", "tomorrow"], (0, 1), 1, ["see", "you tomorrow"]),
    (["第一句", "第二句"], (1, 0), -1, ["第一句第", "二句"]),
    (["第一句", "第二句"], (0, 2), 1, ["第一", "句第二句"]),
    (["Hello", "愛你"], (1, 0), -1, ["Hello愛", "你"]),
])
def test_fine_tune_move_across_keeps_word_spaces(lines, sel, dir, want):
    """Codex 審查（上游 8f4f4ff 的錯誤）：英文詞移到上一句／下一句，原本把空白都拿掉，變成 Helloworld 又自動存檔。"""
    i, j = APP.find("const CJK = "), APP.find("function splitUnits(")
    if i < 0 or j < i:
        pytest.fail("static/app.js 找不到 const CJK、splitUnits：改名或改了格式的話，要一起改這個測試")
    k = APP.find("const ftNeedSp = ")
    if k < 0:
        pytest.fail("static/app.js 找不到 ftNeedSp")
    code = (_MOVE + APP[i:j] + js_fn(APP, "splitUnits") + APP[APP.find("const unitsText = "):].split("\n", 1)[0] + "\n"
            + APP[k:].split("\n", 1)[0] + "\n" + js_fn(APP, "ftMoveAcross")
            + f"const S = {{ lines: {json.dumps(lines, ensure_ascii=False)}.map(text => ({{ text, t: 1, chars: splitUnits(text).map((u, n) => ({{ ...u, t: n }})) }})) }};\n"
            + f"FT.sel = {{ li: {sel[0]}, i: {sel[1]} }}; ftMoveAcross({dir});\n"
            + "console.log(JSON.stringify({ saved: out.saved, text: S.lines.map(l => l.text) }));\n")
    assert _run(code) == {"saved": 1, "text": want}


@needs_node
@pytest.mark.parametrize("swap", [False, True])
def test_reload_lyr_state_skips_after_library_swap(swap):
    """Codex 審查：等歌詞狀態回應時接用了別的歌曲庫（同編號的歌），舊庫的歌詞來源、語言、假名設定不能套到畫面上。"""
    code = ("const out = { applied: 0 }; let libGen = 0; const S = { song: { id: 'a' }, autoLrc: 'x' };\n"
            f"const api = async () => {{ {'libGen++;' if swap else ''} return {{ auto: 'y' }}; }};\n"
            "const applyLyrState = () => { out.applied++; };\n" + js_fn(APP, "reloadLyrState")
            + "reloadLyrState().then(r => console.log(JSON.stringify({ ...out, got: !!r, auto: S.autoLrc })));\n")
    assert _run(code) == ({"applied": 0, "got": False, "auto": "x"} if swap else {"applied": 1, "got": True, "auto": "y"})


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


@needs_node
def test_closing_fine_tune_releases_the_audio_buffer():
    """審查（sub agent 第 1 輪）：歌聲音量的快取抓著音訊 buffer，關掉視窗時要放掉，換歌清掉 S.bufs 後才真的釋放上一首。"""
    code = ("const el = { hidden: false }; const $ = () => el; const cancelAnimationFrame = () => {}, syncLoopBtn = () => {};\n"
            "const S = {}; const FT = { raf: 1, saved: null, env: [1], envBuf: { big: true }, envSpeed: 1 };\n"
            + js_fn(APP, "closeFineTune") + "closeFineTune();\n"
            "console.log(JSON.stringify({ env: FT.env, buf: FT.envBuf, hidden: el.hidden }));\n")
    assert _run(code) == {"env": None, "buf": None, "hidden": True}
