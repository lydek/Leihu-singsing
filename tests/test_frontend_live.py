"""review-refactor-dimensions.md F2、F3、F4：直播、練唱時前端的播放判斷、快捷鍵與工作列。

F2：歌曲結束、A-B 循環、直播歌詞同步原本只掛在畫面更新上，視窗被蓋住就停。
F3：Space 快捷鍵蓋掉鍵盤移到按鈕上的按鍵；對話框開著時 ←、→ 也會跳歌。
F4：工作列每秒清空重建，按到一半的點擊被丟掉、鍵盤焦點掉回 body。
F5：錄音上傳失敗就丟掉；F11：試聽連按跳轉一次多一條更新迴圈；F12：麥克風開啟中再按一次開第二條串流。
F6：讀音請求進行中切歌，新歌沒有讀音；F7：存歌詞卡住時按「練唱」沒反應；F8：慢的舊歌曲清單蓋掉新的；
F9：每幀讀 getComputedStyle；F10：音高偵測每個 lag 三個乘加；F15：「＋」鍵盤到不了、開歌失敗沒提示、對話框不能按 Esc。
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


@pytest.mark.parametrize(("step", "logged"), [(250, True), (1000, True), (40000, False)])
def test_setlist_counts_play_time_when_timers_are_throttled(step, logged):
    """b3999f7..54eba45 Codex 全面審查：視窗藏起來又靜音時 Chromium 把計時器降到每秒一次，每次只算 0.5 秒的話
    唱了 45 秒還不到 30 秒、歌單漏記。一次跳 40 秒（睡眠喚醒）不整段算成播放。"""
    code = ("""
let NOW = 0;
globalThis.performance = { now: () => NOW };
const LIVE = { lastTick: 0, played: 0, logged: null };
const S = { playing: true, song: { id: "s", title: "t" }, key: 0 };
const out = { adds: 0 };
const api = async () => { out.adds++; };
""" + js_fn(APP, "setlistTick") + f"""
for (let t = 0; t <= 45000; t += {step}) {{ NOW = t + 1; setlistTick(t / 1000); }}
console.log(JSON.stringify({{ adds: out.adds }}));
""")
    assert _run(code)["adds"] == (1 if logged else 0)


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
const $ = s => (s === "#view-practice" ? { hidden: false } : s === "dialog.modal[open]" ? (modal ? {} : null) : null);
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
    """滑鼠最後按的按鈕（pointerFocus）照舊播放／暫停，其他按鈕是按那個按鈕；實際瀏覽器裡的行為見 e2e
    test_timing_window_space_on_buttons（Chromium 在按鍵當下讓滑鼠點過的按鈕也變成 :focus-visible，這裡模擬不到）。"""
    env = 'const sent = [];\nconst send = c => sent.push(c.a);\nconst BTN = ":is(button, summary, [role=button])";\nlet pointerFocus = null;\n'
    presses = """
const mouse = el("BUTTON", true);
pointerFocus = mouse;
const r = [press("Space", el("BUTTON", true)), press("Space", mouse), press("Space", el("INPUT", false))];
console.log(JSON.stringify({ r, sent }));
"""
    out = _keys(js_listener(TIMING, 'document.addEventListener("keydown", e => {', "static/timing.html"), env, presses)
    assert out == {"r": [False, True, False], "sent": ["toggle"]}


# ---------------------------------------------------------------- F4

_HAS_SEL = r"""
// 跟瀏覽器一樣：模板裡找不到就回 null，不憑空生一個。認「.class」和「.class 標籤」（標籤要在那個元素裡）；class 要完整比對
function hasSel(html, s) {
  const m = s.match(/^\.([\w-]+)(?:\s+(\w+))?$/);
  if (!m) throw new Error("假 DOM 不認得的選擇器：" + s);
  const open = new RegExp(`<(\\w+)[^>]*\\sclass="(?:[^"]*\\s)?${m[1]}(?:\\s[^"]*)?"[^>]*>`).exec(html);
  if (!open || !m[2]) return !!open;
  const from = open.index + open[0].length, to = html.indexOf(`</${open[1]}>`, from);
  return new RegExp(`<${m[2]}[\\s>/]`).test(html.slice(from, to < 0 ? undefined : to));
}
"""
_JOBS = _HAS_SEL + r"""
const noop = () => {};
let moves = 0;
class El {
  constructor() { this.dataset = {}; this.style = {}; this.q = {}; this.children = []; this.parent = null; this.html = ""; this.textContent = ""; this.disabled = false; }
  set innerHTML(h) { this.html = h; this.q = {}; this.children = []; }
  get innerHTML() { return this.html; }
  querySelector(s) {
    if (!hasSel(this.html, s)) return null;
    return (this.q[s] ||= new El());
  }
  querySelectorAll() { return []; }
  contains(x) { return x === this || Object.values(this.q).includes(x) || this.children.some(c => c.contains(x)); }
  focus(o) { document.activeElement = this; this.focusOpts = o; }
  remove() {
    if (!this.parent) return;
    if (this.contains(document.activeElement)) document.activeElement = BODY;   // 跟瀏覽器一樣：搬動、拿掉含焦點的節點，焦點掉回 body
    this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; moves++;
  }
  insertBefore(el, ref) {
    if (el.parent) el.remove();
    const i = ref ? this.children.indexOf(ref) : -1;
    i < 0 ? this.children.push(el) : this.children.splice(i, 0, el);
    el.parent = this; moves++;
  }
}
const box = new El(), other = new El(), BODY = new El();
other.hidden = true;
const document = { activeElement: null, createElement: () => new El(), querySelector: s => (s === "#jobs" ? box : other) };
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


def test_job_row_keeps_keyboard_focus_when_it_moves():
    code = (_JOBS + js_span(APP, "const JOBEL = new Map();", "jobFill") + js_fn(APP, "pollJobs") + r"""
(async () => {
  const [a, b] = await poll([job("a", "queued", 0, { order: 0 }), job("b", "queued", 0, { order: 1 })]);
  const btn = $(".job-stop", b); btn.focus();   // 鍵盤停在 b 那一列（例如剛按了往前移）
  const p2 = await poll([job("b", "queued", 0, { order: 0 }), job("a", "queued", 0, { order: 1 })]);
  const moved = p2[0] === b && p2[1] === a;
  const kept = document.activeElement === btn, opts = btn.focusOpts;
  const [c] = await poll([job("a", "queued", 0, { order: 0 })]);   // 有焦點的那列不在了：不硬塞回去
  console.log(JSON.stringify({ moved, kept, opts, gone: document.activeElement === BODY }));
})();
""")
    assert _run(code) == {"moved": True, "kept": True, "opts": {"preventScroll": True}, "gone": True}


# ---------------------------------------------------------------- F5

_UPLOAD = """
const out = { tries: 0, toasts: [], takes: 0, waits: [], shown: [] };
let FAIL = [];
let api = async () => {
  out.tries++;
  const f = FAIL.shift();
  if (f === "net") throw new TypeError("Failed to fetch");
  if (f === "moving") throw Object.assign(new Error("正在搬移歌曲庫，搬完才能操作歌曲（大約幾分鐘，進度在處理清單）"), { status: 400 });
  if (f) throw Object.assign(new Error("壞了"), { status: f });
  return { id: "t", job: "j" };
};
const toast = (m, ms) => { out.toasts.push(m); if (m.startsWith("錄音還沒存到")) out.shown.push(ms); };
const refreshTakes = async () => { out.takes++; }, waitJob = async () => {};
const encodeWav = () => new ArrayBuffer(8);
const S = { song: null };
let ADOPT_IN_WAIT = false;   // 等著重傳的時候，這個視窗接用了別的歌曲庫
globalThis.setTimeout = (f, ms) => { out.waits.push(ms); if (ADOPT_IN_WAIT) libGen++; f(); return 0; };
const r = { pcm: [new Float32Array(48000 * 3).fill(0.5)], n: 48000 * 3, sr: 48000, start: 1, key: 0, speed: 1, songId: "s" };
const api0 = api;
api = async (...a) => { out.pcmHeld = r.pcm !== null; return api0(...a); };   // 等著重傳時不用再留原始取樣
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
    (["net"] * 5, 5, 0, [3000, 10000, 30000, 60000], "錄音沒有存到：連不上練唱台"),
    (["moving"] * 6 + ["net"], 8, 2, [30000] * 6 + [3000], None),   # 搬移歌曲庫中（幾分鐘）：搬完再傳，不算次數
])
def test_take_upload_retries_until_the_server_answers(fail, tries, takes, waits, last):
    code = (_UPLOAD + js_span(APP, "const TAKE_RETRY", "uploadTake")
            + f"FAIL = {json.dumps(fail)};\nuploadTake(r).then(() => console.log(JSON.stringify(out)));\n")
    out = _run(code)
    assert (out["tries"], out["takes"], out["waits"]) == (tries, takes, waits)
    assert out["pcmHeld"] is False
    assert out["shown"] == waits   # 提示留到下一次重傳，不是 4 秒就不見
    assert any(t.startswith("錄音已上傳") for t in out["toasts"]) == (takes > 0)   # 真的上傳成功才說已上傳
    if last:
        assert out["toasts"][-1] == last


def test_take_upload_stops_retrying_after_switching_library():
    """等著重傳時改用了別的歌曲庫：同編號的不一定是同一首，不傳過去，說清楚沒存到。"""
    code = (_UPLOAD + js_span(APP, "const TAKE_RETRY", "uploadTake") + """
FAIL = [503]; ADOPT_IN_WAIT = true;   // 第一次失敗、等著重傳時接用
uploadTake(r).then(() => console.log(JSON.stringify(out)));
""")
    out = _run(code)
    assert (out["tries"], out["takes"]) == (1, 0)   # 接用之後不再送
    assert out["toasts"][-1] == "錄音沒有存到：錄音之後改用了別的歌曲庫"


def test_adopting_a_library_marks_pending_uploads_stale():
    block = re.search(r'\$\("#st-adopt"\)\.onclick = async \(\) => \{.*?\n\};', APP, re.S)
    assert block and re.search(r'await api\("/api/storage/adopt".*?\n\s*libGen\+\+;', block.group(0), re.S)   # 接用成功才算


_ALIGN = """
const out = { commit: 0, toasts: [] };
const els = {};
const $ = s => (els[s] = els[s] || { value: s === "#ref-lyrics" ? "第一句" : "舊", textContent: "", disabled: false });
let libGen = 0;
const songA = { id: "a" }, songB = { id: "b" };
const S = { song: songA, lines: [], showLyr: true };
let DURING = () => {};
const api = async () => { DURING(); return { lrc: "[00:01.00]第一句", usage: {} }; };
const setLines = () => {}, setLineEnds = () => {}, distributeChars = () => null, lineLimit = () => 0;
const commitLines = () => { out.commit++; };
const usageLine = () => "", pollJobs = () => {}, store = { set() {} }, syncLyrButtons = () => {};
const toast = m => out.toasts.push(m);
"""


@pytest.mark.parametrize("during", ["none", "song", "adopt", "reopened"])
def test_claude_align_result_is_applied_only_to_the_song_it_was_for(during):
    """b3999f7..54eba45 Codex 全面審查：等 Claude 對齊期間換開別首歌，或這個視窗接用了別的歌曲庫，
    回來的歌詞不能套用到現在的畫面再自動存檔（會寫進別首歌、或新歌曲庫裡同編號的歌）。"""
    i = APP.find("function afterAlign(")   # 2.4.2：套用結果搬到 afterAlign，和按鈕的 handler 一起取出
    k = APP.find('$("#align").onclick = async () => {')
    j = APP.find("\n};\n", k)
    if i < 0 or k < i or j < 0:
        pytest.fail('static/app.js 找不到 afterAlign、$("#align").onclick 這段：改名或改了格式的話，要一起改這個測試')
    # reopened：重新開同一首（openSong 換成新的物件），照樣套用
    change = {"none": "", "song": "S.song = songB;", "adopt": "libGen++;", "reopened": 'S.song = { id: "a" };'}[during]
    code = (_ALIGN + APP[i:j + 4] + f"DURING = () => {{ {change} }};\n"
            + 'els["#align"].onclick().then(() => console.log(JSON.stringify('
              '{ commit: out.commit, lrc: $("#lrc").value, toasts: out.toasts, off: $("#align").disabled })));\n')
    out = _run(code)
    assert out["off"] is False
    if during in ("none", "reopened"):
        assert (out["commit"], out["lrc"]) == (1, "[00:01.00]第一句")
    else:
        assert (out["commit"], out["lrc"]) == (0, "舊")
        assert out["toasts"]


def test_take_upload_recognises_the_servers_moving_message(app_module, monkeypatch):
    """前端靠訊息開頭認出「搬移中被擋」；伺服器改了訊息，搬移中唱完的錄音又會被丟掉。"""
    import pipeline as P

    prefix = re.search(r'e\.message\.startsWith\("([^"]+)"\)', APP).group(1)
    monkeypatch.setitem(P.STORAGE, "moving", True)
    with pytest.raises(P.UserError) as ei, P.library_writer(wait=False):
        pass
    assert str(ei.value).startswith(prefix)
    assert app_module.app.test_client().post("/api/songs/x/takes").get_json()["error"].startswith(prefix)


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



def _mic_flow(script: str) -> dict:
    stubs = """
const out = { opens: [], stops: [] };
let finish = null;
const sel = { value: "A" };
const btn = {};
const $ = s => (s === "#mic-dev" ? sel : btn);
const store = { set() {} };
const S = {};
async function openMic() {   // 假的：記下用哪個裝置，等測試說開好
  const id = sel.value; out.opens.push(id);
  await new Promise(r => (finish = r));
  S.mic = { id };
}
function stopMic() { out.stops.push(S.mic.id); S.mic = null; }
const tick = () => new Promise(r => setImmediate(r));
"""
    return _run(stubs + js_span(APP, '$("#mic-dev").onchange = async () => {', "startMic") + script)


def test_mic_fallback_keeps_the_device_picked_while_starting():
    stubs = """
const out = { ids: [], stored: [], toasts: [] };
let answer = null;
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: {
  getUserMedia: c => { out.ids.push(c.audio.deviceId && c.audio.deviceId.exact); return new Promise((_, rej) => (answer = rej)); } } } });
const sel = { value: "X" }, btn = {};
const $ = s => (s === "#mic-dev" ? sel : btn);
const store = { set: (k, v) => out.stored.push(v) };
const toast = m => out.toasts.push(m);
const S = {};
const stopMic = () => {};
const fail = name => Object.assign(new Error(name), { name });
const tick = () => new Promise(r => setImmediate(r));
"""
    code = (stubs + js_span(APP, '$("#mic-dev").onchange = async () => {', "startMic") + js_fn(APP, "openMic") + """
(async () => {
  startMic(); await tick();                   // 上次選的 X 已經拔掉，還在等
  sel.value = "B"; await sel.onchange();
  answer(fail("NotFoundError")); await tick(); await tick();   // X 找不到：直接改開 B，不退回系統預設
  answer(fail("NotAllowedError")); await tick(); await tick();
  console.log(JSON.stringify({ ...out, sel: sel.value, starting: S.micStarting }));
})();
""")
    assert _run(code) == {"ids": ["X", "B"], "stored": ["B"], "toasts": ["無法使用麥克風：請確認 Windows 設定裡允許應用程式使用麥克風"],
                          "sel": "B", "starting": False}


def test_mic_device_change_while_starting_reopens_with_the_new_device():
    r = _mic_flow("""
(async () => {
  startMic(); await tick();
  sel.value = "B"; await sel.onchange();   // 還在等權限時換成 B
  finish(); await tick(); await tick();   // A 開好：關掉、改開 B
  finish(); await tick(); await tick();
  console.log(JSON.stringify({ ...out, mic: S.mic && S.mic.id, starting: S.micStarting }));
})();
""")
    assert r == {"opens": ["A", "B"], "stops": ["A"], "mic": "B", "starting": False}


def test_mic_button_does_nothing_while_starting():
    r = _mic_flow("""
(async () => {
  btn.onclick(); await tick();
  S.mic = { id: "A" };   // 已經拿到串流、還在接錄音
  btn.onclick(); btn.onclick();
  finish(); await tick(); await tick();
  btn.onclick();   // 開好之後再按：關掉
  console.log(JSON.stringify({ ...out, mic: S.mic }));
})();
""")
    assert r == {"opens": ["A"], "stops": ["A"], "mic": None}


# ---------------------------------------------------------------- F6


_TIMERS = """
const timers = new Map();
let tid = 0;
globalThis.setTimeout = (f, ms) => (timers.set(++tid, f), tid);
globalThis.clearTimeout = id => timers.delete(id);
const runTimers = () => { const fs = [...timers.values()]; timers.clear(); fs.forEach(f => f()); };
const tick = () => new Promise(r => setImmediate(r));
"""


def test_furigana_request_runs_again_after_a_busy_one():
    stubs = _TIMERS + """
const FURI = { map: new Map(), timer: 0, busy: false, warned: false };
const S = { furiOn: true, lines: [{ text: "歌" }] };
const JA_RE = /./, syncFuriBtn = () => {}, resetLyrNodes = () => {}, toast = () => {};
const calls = [];
let answer = null;
const api = (url, o) => { calls.push(o.json.lines); return new Promise(r => (answer = r)); };
"""
    code = (stubs + js_fn(APP, "requestFuri") + """
(async () => {
  requestFuri(); runTimers(); await tick();         // 第一首的讀音送出去了，還沒回來
  S.lines = [{ text: "新" }];                        // 切歌
  requestFuri(); runTimers(); await tick();
  answer({ ruby: { "歌": [] } }); await tick(); await tick();
  runTimers(); await tick();
  console.log(JSON.stringify({ calls }));
})();
""")
    assert _run(code) == {"calls": [["歌"], ["新"]]}   # 新歌的讀音在上一批回來後補送


# ---------------------------------------------------------------- F7


def test_open_song_does_not_wait_forever_for_a_stuck_lyrics_save():
    stubs = """
const realST = setTimeout;
const out = { waited: [], api: 0 };
globalThis.setTimeout = (f, ms) => { out.waited.push(ms); f(); return 0; };
const flushLyrics = () => new Promise(() => {});    // 前一次存歌詞卡住：永遠不回
const api = async () => { out.api++; throw new Error("停在這裡"); };
const pause = () => {}, stopTap = () => {};
const S = {};
const LYR_SAVING = new Map([["other", 1]]);   // 卡住的是別首
"""
    code = (stubs + js_fn(APP, "openSong")
            + "openSong('s').catch(() => {});\nrealST(() => console.log(JSON.stringify(out)), 50);\n")
    assert _run(code) == {"waited": [2000], "api": 3}   # 等 2 秒就往下讀這首歌


def test_reopening_a_song_waits_for_its_own_lyrics_save():
    stubs = """
const out = { waited: [], api: 0 };
globalThis.setTimeout = (f, ms) => { out.waited.push(ms); return 0; };   // 2 秒到不了：看有沒有在等存完
let saved = null;
const flushLyrics = () => new Promise(r => (saved = r));
const api = async () => { out.api++; throw new Error("停在這裡"); };
const pause = () => {}, stopTap = () => {};
const S = {};
const LYR_SAVING = new Map([["s", 1]]);   // 要開的這首還在存
const tick = () => new Promise(r => setImmediate(r));
"""
    code = (stubs + js_fn(APP, "openSong") + """
(async () => {
  openSong("s").catch(() => {}); await tick();
  const before = out.api;
  saved(); await tick(); await tick();
  console.log(JSON.stringify({ before, after: out.api, waited: out.waited }));
})();
""")
    assert _run(code) == {"before": 0, "after": 3, "waited": []}


def test_lyrics_save_counts_queued_saves_of_the_same_song():
    stubs = """
const out = { counts: [] };
const S = { song: { id: "s" } };
const el = { value: "" };
const $ = () => el;
const toast = () => {}, reloadLyrState = async () => {};
const puts = [];
const api = () => new Promise(r => puts.push(r));
let saveTimer = null, savePending = null, saving = Promise.resolve();
const tick = () => new Promise(r => setImmediate(r));
"""
    code = (stubs + js_span(APP, "const LYR_SAVING", "flushLyrics") + """
(async () => {
  savePending = { id: "s", lrc: "" }; flushLyrics();
  savePending = { id: "s", lrc: "" }; flushLyrics();   // 第一次還沒回來又改了：排在後面
  out.counts.push(LYR_SAVING.get("s"));
  await tick(); puts[0](); await tick(); await tick();
  out.counts.push(LYR_SAVING.get("s") ?? 0);
  puts[1](); await tick(); await tick();
  out.counts.push(LYR_SAVING.get("s") ?? 0);
  console.log(JSON.stringify(out));
})();
""")
    assert _run(code) == {"counts": [2, 1, 0]}   # 第一次存完不能把「還在存」整個清掉，重開才會等第二次


def test_lyrics_save_gives_up_after_15_seconds_and_tracks_songs_being_saved():
    stubs = """
const out = { toasts: [], signals: [], during: null };
const S = { song: { id: "s" } };
const el = { value: "[00:01.00]新的" };
const $ = () => el;
const toast = m => out.toasts.push(m);
const reloadLyrState = async () => {};
let FAIL = null;
const api = async (url, o) => {
  out.signals.push(o.signal instanceof AbortSignal);
  out.during = LYR_SAVING.get("s");
  if (FAIL) throw Object.assign(new Error("The operation was aborted due to timeout"), { name: FAIL });
};
let saveTimer = null, savePending = null, saving = Promise.resolve();
const realTimeout = AbortSignal.timeout;
AbortSignal.timeout = ms => (out.ms = ms, realTimeout.call(AbortSignal, ms));
"""
    code = (stubs + js_span(APP, "const LYR_SAVING", "flushLyrics") + """
(async () => {
  savePending = { id: "s", lrc: "" }; await flushLyrics();
  FAIL = "TimeoutError";
  savePending = { id: "s", lrc: "" }; await flushLyrics();
  console.log(JSON.stringify({ ...out, left: LYR_SAVING.size }));
})();
""")
    assert _run(code) == {"toasts": ["歌詞已儲存", "歌詞存檔沒有回應，可能沒有存到"], "signals": [True, True],
                          "during": 1, "left": 0, "ms": 15000}


# ---------------------------------------------------------------- F8


def test_slow_old_song_list_does_not_overwrite_a_newer_one():
    stubs = """
const LIB = { songs: [], cats: [], cur: "__all__", q: "" };
const titles = {}, renderCats = () => {}, renderSongs = () => {}, libSearch = () => {};
const pending = [];
const api = url => new Promise(r => pending.push({ url, r }));
const tick = () => new Promise(r => setImmediate(r));
"""
    code = (stubs + js_span(APP, "let loadSongsSeq = 0;", "loadSongs") + """
(async () => {
  const a = loadSongs(), b = loadSongs();            // 刪歌前送出的（舊）、刪歌後送出的（新）
  const [oldSongs, oldCats, newSongs, newCats] = pending;
  newSongs.r([{ id: "keep", title: "留下" }]); newCats.r([]); await b;
  oldSongs.r([{ id: "keep", title: "留下" }, { id: "gone", title: "刪掉了" }]); oldCats.r([]); await a;
  console.log(JSON.stringify(LIB.songs.map(s => s.id)));
})();
""")
    assert _run(code) == ["keep"]


# ---------------------------------------------------------------- F9


def test_canvas_fonts_are_read_only_when_the_font_changes():
    stubs = """
let reads = 0;
const document = { documentElement: { dataset: { font: "" } }, body: {} };
const getComputedStyle = el => { reads++; return el === document.body ? { fontFamily: "body-" + document.documentElement.dataset.font }
                                                                     : { getPropertyValue: () => "lyric-" + document.documentElement.dataset.font }; };
"""
    code = (stubs + js_span(APP, "const FONTS = {", "fonts") + """
const a = { ...fonts() }; fonts(); fonts();
const same = reads;
document.documentElement.dataset.font = "sans";
const b = { ...fonts() };
console.log(JSON.stringify({ same, after: reads, a: [a.body, a.lyric], b: [b.body, b.lyric] }));
""")
    assert _run(code) == {"same": 2, "after": 4, "a": ["body-", "lyric-"], "b": ["body-sans", "lyric-sans"]}


@pytest.mark.parametrize("fn", ["draw", "drawCharLyrics"])
def test_per_frame_drawing_uses_the_cached_fonts(fn):
    """Codex 全面審查：上面只測快取本身；每幀畫圖的地方改回直接讀 getComputedStyle，效能問題會整個回來。"""
    body = js_fn(APP, fn)
    assert "fonts()" in body and "getComputedStyle" not in body


# ---------------------------------------------------------------- F10


def test_pitch_detection_matches_the_direct_formula():
    code = (js_span(APP, "const nsdf = new Float32Array(4096);", "detect") + r"""
const sr = 48000, W = 2048;
const wave = hz => Float32Array.from({ length: W }, (_, i) => 0.3 * Math.sin(2 * Math.PI * hz * i / sr) + 0.1 * Math.sin(4 * Math.PI * hz * i / sr));
const midi = [110, 220, 440, 880].map(hz => Math.round(detect(wave(hz), sr) * 100) / 100);
let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647 - 0.5);
const buf = Float32Array.from({ length: W }, (_, i) => 0.3 * Math.sin(2 * Math.PI * 196 * i / sr) + 0.05 * rnd());
detect(buf, sr);
let worst = 0;
const maxLag = Math.min(W - 2, Math.ceil(sr / 65));
for (let t = 0; t <= maxLag + 1; t++) {   // 原本的寫法：每個 lag 直接加總 r 和 m
  let r = 0, m = 0;
  for (let j = 0; j < W - t; j++) { r += buf[j] * buf[j + t]; m += buf[j] * buf[j] + buf[j + t] * buf[j + t]; }
  worst = Math.max(worst, Math.abs((m > 0 ? 2 * r / m : 0) - nsdf[t]));
}
console.log(JSON.stringify({ midi, silent: detect(new Float32Array(W), sr), worst: worst < 1e-6 }));
""")
    assert _run(code) == {"midi": [45, 57, 69, 81], "silent": None, "worst": True}


# ---------------------------------------------------------------- F15


def test_escape_clicks_the_dialog_close_button():
    """對話框是原生 <dialog>（showModal）：Esc 由瀏覽器只送 cancel 給最上層的對話框；
    別處已 preventDefault 的 Esc 不會送 cancel（輸入法組字中的 Esc 見下一個測試）。這裡測 cancel 之後做的事：
    按對話框自己的關閉鈕（收尾照常做），按鈕停用時擋下、不關。"""
    stubs = """
const out = [];
const dlg = (name, disabled = false) => ({ name, close: { disabled, click: () => out.push(name) } });
const $ = (s, root) => (s === ESC_SELECTOR ? root.close : null);   // 選擇器改了、對不到按鈕，這裡就找不到
const cancel = d => { let p = false; escClose(d, { preventDefault: () => (p = true) }); return p; };
"""
    code = (f"const ESC_SELECTOR = {json.dumps(ESC_SELECTOR)};\n" + stubs + js_fn(APP, "escClose") + """
const r = [cancel(dlg("storage")), cancel(dlg("busy", true))];
console.log(JSON.stringify({ r, out }));
""")
    assert _run(code) == {"r": [False, True], "out": ["storage"]}


ESC_SELECTOR = "[data-close]"   # Esc 按的按鈕；app.js 改了，上下兩個測試都要跟著看


def test_escape_while_composing_keeps_the_dialog_open():
    """sub agent 審查：舊的 Esc 處理會略過輸入法組字中的 Esc，改用原生 cancel 後漏掉了；
    瀏覽器（實測 Chrome）對 isComposing 的 Esc 照樣送 cancel，打到一半的字跟著對話框關掉。
    keydown 擋下（preventDefault）就不會送 cancel。"""
    ime = re.search(r"^const imeBusy = .*$", APP, re.M)[0]
    i = APP.index("const MODALS = [];")
    block = APP[i:APP.index("\n}\n", APP.index("else t.hidden = true;", i)) + 3]
    code = ime + """
const h = {};
const d = { open: false, showModal() {}, close() {}, addEventListener: (t, f, cap) => { if (t === "keydown" && cap) h.key = f; } };
const t = { showPopover() {}, hidePopover() {}, matches: () => false };
const $ = s => (s === "#toast" ? t : null), $$ = () => [d], document = { body: {} };
""" + js_fn(APP, "topLayerHidden") + block + """
const esc = e => { let p = false; h.key({ key: "Escape", keyCode: 27, ...e, preventDefault: () => (p = true) }); return p; };
console.log(JSON.stringify([esc({ isComposing: true }), esc({ keyCode: 229 }), esc({}), esc({ key: "Enter", isComposing: true })]));
"""
    assert _run(code) == [True, True, False, False]


def test_every_dialog_has_the_button_escape_clicks():
    """Esc 按的是對話框裡標了 data-close 的按鈕；對話框沒有的話 Esc 會出錯、關不掉。"""
    html = (ROOT / "static" / "index.html").read_text("utf-8")
    dialogs = re.findall(r'<dialog id="([\w-]+)" class="modal"[^>]*>(.*?)</dialog>', html, flags=re.S)
    assert len(dialogs) >= 12
    for name, body in dialogs:
        assert len(re.findall(r'<button[^>]*\bdata-close\b', body)) == 1, name
    assert not re.search(r'<div[^>]*class="modal"', html)   # 舊的 div 外框沒有 Esc、背後頁面也還能操作
    assert f'$("{ESC_SELECTOR}", d)' in APP   # 上面比對的就是 app.js 用的選擇器


def test_toast_shown_in_a_dialog_survives_closing_it():
    """Codex 審查：toast 放進對話框（不然對話框開著時是 inert、報讀軟體讀不到），
    先 toast() 再關對話框（匯出、批次加入、改用歌曲庫）時，toast 會跟著對話框藏起來。"""
    code = """
const shown = [];
const t = { parentNode: null, showPopover() {}, matches: s => s === ":popover-open" && t.open, open: true,
            set hidden(v) { if (!v) shown.push("again"); } };
const $ = s => (s === "#toast" ? t : null);
const a = { name: "a" }, b = { name: "b" };
""" + js_fn(APP, "toastFollow") + js_fn(APP, "toastRestack") + """
t.parentNode = a; toastFollow(a);   // 關掉的就是 toast 所在的對話框：重新顯示（搬到下一個）
t.parentNode = b; toastFollow(a);   // toast 在別的對話框：不動
t.parentNode = a; t.open = false; toastFollow(a);   // 已經收起來了：不要又跳出來
console.log(JSON.stringify(shown));
"""
    assert _run(code) == ["again"]


def test_toast_already_shown_moves_above_a_dialog_opened_later():
    """sub agent 審查：toast() 之後才開對話框（3.5 秒內），toast 留在對話框底下，又在對話框外（inert）讀不到。
    跑真的對話框與 toast 開關（從 MODALS 到 toast 那段），看 toast 每次顯示時在哪個容器裡。"""
    i = APP.index("const MODALS = [];")
    block = APP[i:APP.index("\n}\n", APP.index("else t.hidden = true;", i)) + 3]
    code = """
const log = [];
const body = { name: "body", append(x) { x.parentNode = this; } }, document = { body };
const t = { parentNode: body, open: false, matches: s => s === ":popover-open" && t.open,
            showPopover() { t.open = true; log.push(t.parentNode.name); }, hidePopover() { t.open = false; } };
const dlg = name => ({ name, open: false, showModal() { this.open = true; }, close() { this.open = false; },
                       addEventListener() {}, append(x) { x.parentNode = this; } });
const a = dlg("a"), b = dlg("b");
const $ = s => (s === "#toast" ? t : null), $$ = () => [a, b];
""" + js_fn(APP, "topLayerHidden") + block + """
t.hidden = false;   // 沒有對話框：顯示在 body
a.hidden = false;   // toast 還在：重新顯示，搬進 a
b.hidden = false;   // 再開 b：搬進 b
b.hidden = true;    // 關 b：回到 a
t.hidden = true; a.hidden = true; b.hidden = false;   // toast 收起後開關對話框：不要又跳出來
console.log(JSON.stringify({ log, order: MODALS.map(x => x.name), toast: t.open }));
"""
    assert _run(code) == {"log": ["body", "a", "b", "a"], "order": ["a", "b"], "toast": False}


def test_fine_tune_keys_yield_to_a_dialog_on_top():
    """Codex 審查：逐字微調視窗（#ft）的快捷鍵掛在 capture 階段，對話框蓋在上面時方向鍵還在改歌詞時間。"""
    start = 'document.addEventListener("keydown", e => {   // 視窗開著時，鍵盤只給這個視窗用'
    i = APP.find(start)
    assert i >= 0, "找不到逐字微調視窗的按鍵處理"
    listener = APP[i:APP.index("\n}, true);\n", i) + 10]
    code = """
const out = [];
let modal = false, handler = null;
const document = { addEventListener: (t, f) => { if (t === "keydown") handler = f; }, activeElement: { tagName: "BUTTON" } };
const $ = s => (s === "#ft" ? { hidden: false } : s === "dialog.modal[open]" ? (modal ? {} : null) : { click() {} });
const FT = { k: 1 }, closeFineTune = () => out.push("close"), ftNudge = () => out.push("nudge"), ftSelStep = () => out.push("step");
const liveAdjust = () => {}, ftLines = () => [], ftEnsureChars = () => {}, ftGo = () => {};
const press = (code, shiftKey = false) => { let p = false;
  handler({ code, shiftKey, preventDefault: () => (p = true), stopImmediatePropagation() {} }); return p; };
""" + listener + """
modal = true; const r = [press("ArrowRight"), press("ArrowRight", true), press("Escape")];
modal = false; r.push(press("ArrowRight"));
console.log(JSON.stringify({ r, out }));
"""
    assert _run(code) == {"r": [False, False, False, True], "out": ["step"]}


_LIVE_DOM = _HAS_SEL + r"""
const out = { queued: [], toasts: [] };
class El {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.html = ""; this.q = {}; this.className = ""; }
  set innerHTML(h) { this.html = h; this.q = {}; }
  get innerHTML() { return this.html; }
  appendChild(c) { this.children.push(c); return c; }
  setAttribute(k, v) { this.attrs[k] = v; }
  querySelector(s) {   // 模板裡沒有就回 null（hasSel）
    if (!hasSel(this.html, s)) return null;
    return (this.q[s] ||= new El("span"));
  }
}
const document = { createElement: t => new El(t), createDocumentFragment: () => new El("frag") };
const $ = (s, r) => r.querySelector(s);
const LIB = { q: "", snip: {} };
const S = { song: null };
const libItems = l => l, lyrNeedsFix = () => false, libHead = t => new El("div");
const queueAdd = id => out.queued.push(id);
const openSong = async () => { throw new Error("這首開不起來"); };
const renderSongs = () => {}, toast = m => out.toasts.push(m);
const box = new El("div");
box.appendChild = function (c) { this.children.push(c); };
"""


def test_live_list_add_is_its_own_button_and_open_errors_are_shown():
    code = (_LIVE_DOM + js_fn(APP, "renderLiveSongs") + r"""
renderLiveSongs(box, [{ id: "a", title: "好了", steps: { pitch: true } }, { id: "b", title: "還沒", steps: {} }]);
const rows = box.children[0].children;
const [song, add] = rows[0].children;
add.onclick();
song.onclick();
setImmediate(() => console.log(JSON.stringify({
  tags: rows.map(r => r.children.map(c => c.tag + "." + c.className)),
  label: add.attrs["aria-label"], queued: out.queued, toasts: out.toasts, plusInSong: song.html.includes("add") })));
""")
    out = _run(code)
    assert out["tags"] == [["button.live-song", "button.add"], ["button.live-song"]]   # 「＋」是並排的按鈕；沒處理好的歌沒有
    assert out["label"] == "把「好了」加進待唱清單" and out["queued"] == ["a"] and not out["plusInSong"]
    assert out["toasts"] == ["這首開不起來"]   # 開歌失敗要說


def test_fake_dom_finds_only_what_the_template_has():
    """Codex 審查：假 DOM 對 class 不完整比對（t-broken 也算 t）、不看後代標籤，模板改壞了測試照樣過。"""
    cases = [
        ('<b class="t">x</b>', ".t", True),
        ('<b class="t-broken">x</b>', ".t", False),
        ('<b class="x t y">x</b>', ".t", True),
        ('<b data-x="class=\\"t\\"">x</b>', ".t", False),
        ('<div class="meter"><i></i></div>', ".meter i", True),
        ('<div class="meter"></div><i></i>', ".meter i", False),
        ('<div class="meter"><b></b></div>', ".meter i", False),
    ]
    code = _HAS_SEL + f"console.log(JSON.stringify({json.dumps([[h, s] for h, s, _ in cases])}.map(([h, s]) => hasSel(h, s))));"
    assert _run(code) == [want for *_, want in cases]
