"""review-refactor-dimensions.md F2、F3、F4：直播、練唱時前端的播放判斷、快捷鍵與工作列。

F2：歌曲結束、A-B 循環、直播歌詞同步原本只掛在畫面更新上，視窗被蓋住就停。
F3：Space 快捷鍵蓋掉鍵盤移到按鈕上的按鍵；對話框開著時 ←、→ 也會跳歌。
F4：工作列每秒清空重建，按到一半的點擊被丟掉、鍵盤焦點掉回 body。
從原始碼切出程式，配上假的 DOM 用 node 跑。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jsslice import js_fn, js_listener, js_span

ROOT = Path(__file__).resolve().parents[1]
node = shutil.which("node")
pytestmark = pytest.mark.skipif(not node, reason="沒有 node")
APP = (ROOT / "static" / "app.js").read_text("utf-8")
TIMING = (ROOT / "static" / "timing.html").read_text("utf-8")


def _run(code: str) -> dict:
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- F2


def test_playback_checks_run_on_a_timer_too():
    assert re.search(r"^setInterval\(playbackTick, 250\);", APP, re.M)   # 視窗被蓋住、畫面不更新時也要判斷


_TICK = """
const out = { pause: 0, play: 0, atEnd: 0, sync: 0 };
const S = { playing: true, dur: 100, loopA: null, loopB: null, live: [1], dirty: false, t: 0 };
let T = 50;
const cur = () => T;
const pause = () => { out.pause++; S.playing = false; }, play = () => out.play++, queueAtEnd = () => out.atEnd++;
const JG = { done: new Set([1]) };
const setlistTick = () => {}, queuePrefetch = () => {}, overlaySync = () => out.sync++;
"""


def test_playback_tick_ends_the_song_and_loops():
    code = (_TICK + js_fn(APP, "playbackTick")
            + "playbackTick(); const mid = { ...out };\n"
              "S.loopA = 2; S.loopB = 5; T = 6; playbackTick(); const loop = { t: S.t, play: out.play };\n"
              "S.loopA = S.loopB = null; T = 100; playbackTick(); playbackTick();\n"
              "console.log(JSON.stringify({ mid, loop, out, t: S.t }));\n")
    r = _run(code)
    assert r["mid"] == {"pause": 0, "play": 0, "atEnd": 0, "sync": 1}   # 還沒唱完：只同步直播歌詞
    assert r["loop"] == {"t": 2, "play": 1}                             # 過了 B 點跳回 A 點
    assert (r["out"]["pause"], r["out"]["atEnd"], r["t"]) == (1, 1, 100)   # 唱完只處理一次，再跑也不重複
    assert r["out"]["sync"] == 4                                        # 停下來之後照樣同步


# ---------------------------------------------------------------- F3


def _keys(listener: str, env: str, presses: str) -> dict:
    stubs = """
let handler = null;
const document = { addEventListener: (t, f) => { if (t === "keydown") handler = f; }, activeElement: null };
const el = (tag, keyboard) => ({ tagName: tag,
  matches: sel => /button/.test(sel) && tag === "BUTTON" && (!sel.includes(":focus-visible") || keyboard) });
function press(code, target) {
  document.activeElement = target;
  let prevented = false;
  handler({ code, target, preventDefault: () => (prevented = true), ctrlKey: false, altKey: false, metaKey: false });
  return prevented;
}
"""
    return _run(stubs + env + listener + presses)


def test_space_on_a_keyboard_focused_button_presses_the_button():
    env = """
const out = { play: 0, seek: [] };
const S = { tap: false, playing: false, wantPlay: false, numLyr: false };
let modal = false;
const $ = s => (s === "#view-practice" ? { hidden: false } : s === ".modal:not([hidden])" ? (modal ? {} : null) : null);
const play = () => out.play++, pause = () => {}, tapHit = () => {}, liveAdjust = () => {};
const seek = t => out.seek.push(t), cur = () => 10;
"""
    presses = """
const r = {};
r.kbButton = press("Space", el("BUTTON", true));    // Tab 移到按鈕上：讓瀏覽器按那個按鈕
r.mouseButton = press("Space", el("BUTTON", false));   // 滑鼠點過的按鈕：照舊播放／暫停
r.body = press("Space", el("BODY", false));
const before = out.play;
modal = true;
r.modalSpace = press("Space", el("BODY", false));
press("ArrowLeft", el("BODY", false));
const modalSeek = out.seek.length;
modal = false;
press("ArrowLeft", el("BODY", false));
console.log(JSON.stringify({ r, before, play: out.play, modalSeek, seek: out.seek }));
"""
    out = _keys(js_listener(APP, 'document.addEventListener("keydown", e => {\n  if ($("#view-practice").hidden'), env, presses)
    assert out["r"] == {"kbButton": False, "mouseButton": True, "body": True, "modalSpace": False}
    assert out["before"] == out["play"] == 2   # 鍵盤按鈕那次不播放；對話框開著時也不播放
    assert out["modalSeek"] == 0 and out["seek"] == [7]   # 對話框開著時 ← 不跳歌，關掉後照常


def test_timing_window_space_on_a_keyboard_focused_button():
    env = "const sent = [];\nconst send = c => sent.push(c.a);\n"
    presses = """
const r = [press("Space", el("BUTTON", true)), press("Space", el("BUTTON", false)), press("Space", el("INPUT", false))];
console.log(JSON.stringify({ r, sent }));
"""
    out = _keys(js_listener(TIMING, 'document.addEventListener("keydown", e => {', "static/timing.html"), env, presses)
    assert out == {"r": [False, True, False], "sent": ["toggle"]}


# ---------------------------------------------------------------- F4

_JOBS = r"""
const noop = () => {};
let moves = 0;
class El {
  constructor() { this.dataset = {}; this.style = {}; this.q = {}; this.children = []; this.parent = null; this.html = ""; this.textContent = ""; this.disabled = false; }
  set innerHTML(h) { this.html = h; this.q = {}; this.children = []; }
  get innerHTML() { return this.html; }
  querySelector(s) {
    const cls = s.match(/\.([\w-]+)/)[1];
    if (!new RegExp(`class="[^"]*\\b${cls}\\b`).test(this.html)) return null;
    return (this.q[s] ||= new El());
  }
  querySelectorAll() { return []; }
  remove() { if (this.parent) { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; moves++; } }
  insertBefore(el, ref) {
    if (el.parent) el.remove();
    const i = ref ? this.children.indexOf(ref) : -1;
    i < 0 ? this.children.push(el) : this.children.splice(i, 0, el);
    el.parent = this; moves++;
  }
}
const box = new El(), other = new El();
other.hidden = true;
const document = { createElement: () => new El(), querySelector: s => (s === "#jobs" ? box : other) };
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
let RESP = null;
const api = async () => RESP;
const syncLiveHold = noop, syncPauseBar = noop, syncGpuFallback = noop, applyYt = noop, updateClaudeChip = noop;
const remoteOpen = noop, syncYtPause = noop, renderUpdate = noop, refreshTakes = noop, loadSongs = noop;
const loadStorage = noop, renderSongs = noop, toast = noop;
const ytOn = false, window = {}, LIVE = { on: false }, JOBQ = { open: true }, S = { song: null }, ST = {}, LIB = {};
const songTitle = id => "歌" + id;
const jobSeen = {}, jobHidden = new Set();
let jobTimer = null;
globalThis.setTimeout = () => 0;
const job = (id, status, progress, extra = {}) => ({ id, song: id, kind: "process", status, progress, step: "分離", created: 1, ...extra });
async function poll(jobs) { RESP = { jobs, queued_total: jobs.filter(j => j.status === "queued").length }; moves = 0; await pollJobs(); return [...box.children]; }
"""


def test_job_rows_are_updated_in_place():
    code = (_JOBS + js_span(APP, "const JOBEL = new Map();", "jobFill") + js_fn(APP, "pollJobs") + r"""
(async () => {
  const p1 = await poll([job("a", "running", 0.1), job("b", "queued", 0, { order: 0 })]);
  const p2 = await poll([job("a", "running", 0.5), job("b", "queued", 0, { order: 0 })]);
  const kept = p2.length === 2 && p2[0] === p1[0] && p2[1] === p1[1], moves2 = moves;
  const a = p2[0];
  const pct = [$(".num", a).textContent, $(".meter i", a).style.width, $(".lbl", a).textContent];
  const p3 = await poll([job("a", "error", 0.5, { error: "壞了" }), job("b", "queued", 0, { order: 0 })]);
  const p4 = await poll([job("a", "error", 0.5, { error: "壞了" })]);
  console.log(JSON.stringify({ kept, moves2, pct, newA: p3[0] !== a, keptB: p3[1] === p1[1],
                               err: $(".err", p3[0]).textContent, p4: p4.length, sameA: p4[0] === p3[0] }));
})();
""")
    out = _run(code)
    assert out["kept"] and out["moves2"] == 0   # 只有進度變：同一列留在原地，DOM 完全不動
    assert out["pct"] == ["50%", "50%", "歌a：分離"]
    assert out["newA"] and out["keptB"] and out["err"] == "壞了"   # 變成失敗：那一列換新的（按鈕不同），其他列不動
    assert out["p4"] == 1 and out["sameA"]                       # 排隊的那首不在了就拿掉
