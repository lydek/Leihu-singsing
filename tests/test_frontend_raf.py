"""review-refactor-dimensions.md F1、F13、F14：直播中前端的畫面更新與同步不能因為一次錯誤或一個卡住的請求永遠停住。

F1：主畫面 frame() 的測試已移到 frontend/scripts/check-engine.mts（舊前端已移除）。
F13：overlay.html 的 render() 同樣問題，OBS 歌詞凍結；--p 每幀都寫。
F14：OBS 歌詞、調整視窗的同步請求沒有逾時，卡住一次 busy 就不會再清，之後永遠不送。
從原始碼切出函式，配上假的 DOM 用 node 跑。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jsslice import js_fn

ROOT = Path(__file__).resolve().parents[1]
node = shutil.which("node")
pytestmark = pytest.mark.skipif(not node, reason="沒有 node")


def _fn(src: str, name: str) -> str:
    return js_fn(src, name, "static/overlay.html")


def _run(code: str) -> dict:
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


OVERLAY = (ROOT / "static" / "overlay.html").read_text("utf-8")

_RENDER_STUBS = """
const out = { scheduled: 0, error: null, writes: 0 };
const requestAnimationFrame = f => { if (f === render) out.scheduled++; };
const SIZE = 56;
const node = () => ({ innerHTML: "", textContent: "", style: { setProperty() { out.writes++; } },
                      classList: { toggle() {} }, querySelector: () => node() });
const rows = [{ off: 0, el: node(), text: null }, { off: 1, el: node(), text: null }];
const ST = { sid: "s", color: true, lines: [{ t: 0, end: 5, text: "歌", r: [["歌", "うた"]] }, { t: 5, end: 9, text: "詞" }] };
let T = 1;
const nowT = () => T;
const fit = () => {}, unitEdges = () => null;
"""


def test_overlay_render_keeps_scheduling_after_an_error():
    code = (_RENDER_STUBS + "const rubyHTML = () => { throw new Error('讀音壞了'); };\n" + _fn(OVERLAY, "render")
            + "try { render(); } catch (e) { out.error = e.message; }\nconsole.log(JSON.stringify(out));\n")
    out = _run(code)
    assert out["error"] == "讀音壞了" and out["scheduled"] == 1


def test_overlay_render_writes_progress_only_when_it_changes():
    code = (_RENDER_STUBS + "const rubyHTML = r => r.map(x => x[0]).join('');\n" + _fn(OVERLAY, "render")
            + "render(); render(); const same = out.writes; T = 2; render();\n"
              "console.log(JSON.stringify({ same, changed: out.writes }));\n")
    out = _run(code)
    assert out == {"same": 1, "changed": 2}   # 同一個時間點不重寫 --p（每幀都寫會讓 OBS 一直重算樣式）


def test_overlay_render_schedules_exactly_one_next_frame_per_call():
    code = (_RENDER_STUBS + "const rubyHTML = r => r.map(x => x[0]).join('');\n" + _fn(OVERLAY, "render")
            + "render(); render();\nconsole.log(JSON.stringify(out));\n")
    assert _run(code)["scheduled"] == 2


def test_overlay_row_redraws_after_a_failed_render():
    code = (_RENDER_STUBS + "let calls = 0;\n"
            "const rubyHTML = r => { if (++calls === 1) throw new Error('讀音壞了'); return r.map(x => x[0]).join(''); };\n"
            + _fn(OVERLAY, "render")
            + "try { render(); } catch {}\nrender();\nconsole.log(JSON.stringify({ calls }));\n")
    assert _run(code) == {"calls": 2}   # 上一幀沒畫成，這一幀重畫，不會停在舊的那句直到換句


def test_overlay_render_redraws_a_sentence_only_when_it_changes():
    code = (_RENDER_STUBS.replace("const fit = () => {}, ", "let fits = 0; const fit = () => { fits++; }, ")
            + "const rubyHTML = r => r.map(x => x[0]).join('');\n" + _fn(OVERLAY, "render")
            + "render(); const first = fits; render(); render();\n"
              "console.log(JSON.stringify({ first, later: fits - first }));\n")
    assert _run(code) == {"first": 2, "later": 0}   # 沒換句就不重畫（重畫要量 scrollWidth，每幀都做會一直強制排版）


# ---------------------------------------------------------------- F14：同步請求的逾時


_TIMEOUT = """
const timeouts = [];
AbortSignal.timeout = ms => { timeouts.push(ms); const c = new AbortController(); setTimeout(() => c.abort(new Error("逾時")), 5); return c.signal; };
const sent = [];
globalThis.fetch = (url, o = {}) => { sent.push(url);
  return new Promise((_, rej) => o.signal && o.signal.addEventListener("abort", () => rej(o.signal.reason))); };   // 伺服器卡住：永遠不回
"""


def test_overlay_poll_times_out_and_keeps_polling():
    stubs = _TIMEOUT + """
let again = 0;
const realSetTimeout = setTimeout;
globalThis.setTimeout = (f, ms) => (f === poll ? (again++, 0) : realSetTimeout(f, ms));
const ST = { ver: null, sid: "s", base: { t: 0, at: 0, playing: false, rate: 1 } };
const INFO = false, rows = [], wrap = { classList: { toggle() {} } };
const performance = { now: () => 0 };
const nowT = () => 0;
"""
    code = (stubs + _fn(OVERLAY, "poll")
            + "poll().then(() => console.log(JSON.stringify({ timeouts, again, sid: ST.sid })));\n")
    out = _run(code)
    assert out == {"timeouts": [5000], "again": 1, "sid": None}   # 卡住的輪詢逾時後畫面清空、繼續輪詢


def test_overlay_poll_without_abortsignal_timeout_still_fetches():
    stubs = """
delete AbortSignal.timeout;   // 舊版 OBS 的瀏覽器
const seen = [];
globalThis.fetch = async (url, o = {}) => { seen.push(o.signal === undefined); return { json: async () => ({ sid: "s", t: 0, playing: false, rate: 1 }) }; };
globalThis.setTimeout = () => 0;
const ST = { ver: null, sid: null, color: true, base: { t: 0, at: 0, playing: false, rate: 1 } };
const INFO = false, rows = [], wrap = { classList: { toggle() {} } };
const performance = { now: () => 0 };
const nowT = () => 0;
"""
    code = stubs + _fn(OVERLAY, "poll") + "poll().then(() => console.log(JSON.stringify({ seen, sid: ST.sid })));\n"
    assert _run(code) == {"seen": [True], "sid": "s"}   # 沒有 timeout 時不設 signal、照常讀到資料


def test_overlay_script_avoids_syntax_old_obs_cannot_parse():
    script = OVERLAY[OVERLAY.index("<script>"):OVERLAY.index("</script>")]
    assert not re.search(r"\?\.(?!\d)|\?\?", script)   # 舊版 OBS 的瀏覽器不認得 ?.、??：整段程式都不會跑，歌詞完全不出現
