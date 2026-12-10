"""review-refactor-dimensions.md F2、F3、F4：直播、練唱時前端的播放判斷、快捷鍵與工作列。

F2：歌曲結束、A-B 循環、直播歌詞同步原本只掛在畫面更新上，視窗被蓋住就停。
F3：Space 快捷鍵蓋掉鍵盤移到按鈕上的按鍵；對話框開著時 ←、→ 也會跳歌。
F4：工作列每秒清空重建，按到一半的點擊被丟掉、鍵盤焦點掉回 body。
F5：錄音上傳失敗就丟掉；F11：試聽連按跳轉一次多一條更新迴圈；F12：麥克風開啟中再按一次開第二條串流。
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


# ---------------------------------------------------------------- F5

_UPLOAD = """
const out = { tries: 0, toasts: [], takes: 0, waits: [] };
let FAIL = [];
const api = async () => {
  out.tries++;
  const f = FAIL.shift();
  if (f === "net") throw new TypeError("Failed to fetch");
  if (f) throw Object.assign(new Error("壞了"), { status: f });
  return { id: "t", job: "j" };
};
const toast = m => out.toasts.push(m);
const refreshTakes = async () => { out.takes++; }, waitJob = async () => {};
const encodeWav = () => new ArrayBuffer(8);
const S = { song: null };
globalThis.setTimeout = (f, ms) => { out.waits.push(ms); f(); return 0; };
const r = { pcm: [new Float32Array(48000 * 3).fill(0.5)], n: 48000 * 3, sr: 48000, start: 1, key: 0, speed: 1, songId: "s" };
"""


def test_api_errors_carry_the_status_code():
    code = (js_fn(APP, "api") + """
globalThis.fetch = async () => ({ ok: false, status: 400, headers: { get: () => "application/json" }, json: async () => ({ error: "格式不對" }) });
api("/x").catch(e => console.log(JSON.stringify({ status: e.status, msg: e.message })));
""")
    assert _run(code) == {"status": 400, "msg": "格式不對"}   # 上傳錄音靠狀態碼分辨「伺服器拒絕」和「暫時連不上」


@pytest.mark.parametrize(("fail", "tries", "takes", "waits", "last"), [
    (["net", 503], 3, 2, [3000, 10000], None),         # 暫時連不上、伺服器出錯：等一下再傳，傳成功照常評分
    ([400], 1, 0, [], "錄音沒有存到：壞了"),             # 伺服器明確拒絕：不重試，說清楚沒存到
    (["net"] * 5, 5, 0, [3000, 10000, 30000, 60000], "錄音沒有存到：Failed to fetch"),
])
def test_take_upload_retries_until_the_server_answers(fail, tries, takes, waits, last):
    code = (_UPLOAD + js_span(APP, "const TAKE_RETRY", "uploadTake")
            + f"FAIL = {json.dumps(fail)};\nuploadTake(r).then(() => console.log(JSON.stringify(out)));\n")
    out = _run(code)
    assert (out["tries"], out["takes"], out["waits"]) == (tries, takes, waits)
    if last:
        assert out["toasts"][-1] == last


# ---------------------------------------------------------------- F11


def test_share_preview_keeps_a_single_tick_loop():
    stubs = """
const node = () => ({ connect() {}, disconnect() {}, start() {}, stop() {}, gain: { value: 0 }, threshold: { value: 0 },
                      knee: { value: 0 }, ratio: { value: 0 }, attack: { value: 0 }, release: { value: 0 } });
const c = { currentTime: 0, resume() {}, destination: {}, createDynamicsCompressor: node, createGain: node, createBufferSource: node };
const ac = () => c;
const SH = { take: null, bufs: {}, nodes: null, playing: false, t0: 0, pos: 0, start: 0, req: 0 };
const el = { textContent: "", value: "", max: "100" };
const $ = () => el;
const shApplyGains = () => {}, pause = () => {}, fmt = t => String(t), clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const pending = new Map();
let nextId = 1;
const requestAnimationFrame = f => { pending.set(nextId, f); return nextId++; };
const cancelAnimationFrame = id => pending.delete(id);
"""
    fns = "".join(js_fn(APP, n) for n in ("shPlay", "shStop", "shTime", "shSeek", "shTick"))
    code = (stubs + fns + "const frame = () => { const run = [...pending.values()]; pending.clear(); run.forEach(f => f()); };\n"
            "shPlay(); frame();\nfor (let i = 0; i < 20; i++) shSeek(i);\nconst afterSeeks = pending.size;\n"
            "frame();\nconsole.log(JSON.stringify({ afterSeeks, afterFrame: pending.size }));\n")
    assert _run(code) == {"afterSeeks": 1, "afterFrame": 1}   # 播放中連按 20 次跳轉，仍然只有一條更新迴圈


# ---------------------------------------------------------------- F12


def test_mic_is_opened_once_while_starting():
    stubs = """
const out = { calls: 0, toasts: [] };
let answer = null;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: {
  getUserMedia: () => { out.calls++; return new Promise((_, rej) => (answer = rej)); } } } });
const el = { value: "dev1" };
const $ = () => el;
const store = { set() {} };
const toast = m => out.toasts.push(m);
const S = {};
const fail = name => Object.assign(new Error(name), { name });
const tick = () => new Promise(r => setImmediate(r));
"""
    code = (stubs + js_fn(APP, "startMic") + js_fn(APP, "openMic") + """
(async () => {
  startMic(); startMic();                    // 連點兩下
  const both = out.calls;
  answer(fail("NotFoundError")); await tick();   // 上次選的麥克風不見了：改用系統預設，要真的再開一次
  const retried = out.calls;
  answer(fail("NotAllowedError")); await tick(); await tick();
  startMic(); const again = out.calls;        // 失敗之後可以再按
  console.log(JSON.stringify({ both, retried, again, toasts: out.toasts.length }));
})();
""")
    assert _run(code) == {"both": 1, "retried": 2, "again": 3, "toasts": 2}
