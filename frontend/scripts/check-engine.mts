// 練唱引擎的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F2、F7、F9 測試
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
await import("./stub-dom.mts");
const outputs = { list: ["喇叭", "耳機"], fail: false, wait: undefined as Promise<void> | undefined, def: "喇叭", names: true };   // 假的輸出裝置；「耳機#2」是另一個也叫耳機的
const devices = Object.assign(new EventTarget(), {
  enumerateDevices: async () => {
    if (outputs.fail) throw new Error("查不到");
    const list = outputs.list, def = outputs.def;   // def：系統預設是哪一個
    await outputs.wait;   // 查到之後過一陣子才回來：這時候手上是舊的清單
    const all = list.map(id => ({ kind: "audiooutput", deviceId: id, label: id.split(/[#@]/)[0], groupId: id.split("@")[1] ?? id }));   // 「@音效卡」：同一張卡上的
    return [...all.filter(d => d.deviceId === def).map(d => ({ ...d, deviceId: "default", label: `預設 - ${d.label}` })), ...all]
      .map(d => outputs.names ? d : { ...d, label: "" });   // names：還沒允許麥克風時看不到名稱
  } });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: devices } });
const { ac, setOutputs, changeVariant, fonts, frame, openSong, pause, play, playbackStep, playbackTick, S, setLeadPrivate, waitLoudness } = await import("../src/practice/engine.ts");
const { flushLyrics, LYR_SAVING, saveLyricsSoon } = await import("../src/practice/lyricsPanel.ts");
const { DRAW, drawSong, LIVE, queueAtEnd, queueNext } = await import("../src/practice/live.ts");
const { bumpLibGen, LIB } = await import("../src/lib/library.ts");
const { app, DELETING } = await import("../src/lib/state.ts");
const { toastState } = await import("../src/lib/api.ts");

const SRC = readFileSync(new URL("../src/practice/engine.ts", import.meta.url), "utf-8").replace(/\r\n/g, "\n");
const fnBody = (name: string) => {
  const i = SRC.search(new RegExp(`^(export )?function ${name}\\(`, "m"));
  assert.ok(i >= 0, `engine.ts 找不到 function ${name}`);
  return SRC.slice(i, SRC.indexOf("\n}\n", i) + 2);
};
const tick = () => new Promise(r => setImmediate(r));
const realSetTimeout = globalThis.setTimeout, realFetch = globalThis.fetch;

// ---- 播放判斷：視窗被蓋住、畫面不更新時也要跑（test_playback_checks_run_on_a_timer_too）
assert.match(fnBody("bindEls"), /^\s*setInterval\(playbackTick, 250\);/m);

// ---- 過了 B 點跳回 A 點、唱完停下；停下之後照樣同步直播歌詞（test_playback_tick_ends_the_song_and_loops）
assert.equal(playbackStep(50, null, null, 100), null);   // 還沒唱完
assert.equal(playbackStep(6, 2, 5, 100), "loop");
assert.equal(playbackStep(5, 2, 5, 100), "loop");   // 剛好到 B 點
assert.equal(playbackStep(4, 2, 5, 100), null);
assert.equal(playbackStep(100, null, null, 100), "end");
assert.equal(playbackStep(100, 90, 104, 100), "loop");   // B 超過歌曲結尾：唱完就跳回 A
assert.equal(playbackStep(100, 101, 104, 100), "end");   // 整段都在結尾之後：照常結束
assert.equal(playbackStep(100, 2, 5, 100), "loop");   // 有 A-B 循環：先跳回 A 點
{
  // 真的跑 playbackTick：播放時間＝S.t（假的 AudioContext 時間不動）；音訊還沒載入，play() 只會記下 wantPlay
  // 這段改的全域狀態在 finally 還原。還原不了的：engine 會快取第一次建的 AudioContext（ac()），之後的區段拿到的還是這個假的；
  // 直播歌單的狀態（engine 模組內的 played、lastTick、logged），要乾淨的照下面直播歌單那段另外載入一份 engine；
  // 直播歌詞上次送出的內容和時間（overlay.ts 的 OV）；已經先準備過的下一首（live.ts 的 prefetched）；跳回 A 點時清掉的
  // 每句評分紀錄（mic.ts 的 JG.done）；toast 的關閉計時器（api.ts 的 toastTimer，被假的 setTimeout 設成 0）。後面的區段要測這些的話先注意
  const before = { hasAC: "AudioContext" in globalThis, AudioContext: globalThis.AudioContext, fetch: globalThis.fetch,
    performance: Object.getOwnPropertyDescriptor(globalThis, "performance")!, view: app.view, live: app.live, songs: LIB.songs, queue: LIVE.queue,
    toast: { ...toastState } };
  const beforeS = (({ song, lines, dur, speed, startCtx, playing, t, loopA, loopB, wantPlay, dirty, nodes, live }) =>
    ({ song, lines, dur, speed, startCtx, playing, t, loopA, loopB, wantPlay, dirty, nodes, live }))(S);
  try {
    globalThis.AudioContext = class { currentTime = 0; resume() {} } as any;
    let NOW = 0, overlay = 0, setlist = 0, variant = 0;
    Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => (NOW += 10000) } });   // 每次都超過直播歌詞的節流
    globalThis.fetch = (async (url: string) => {
      if (url === "/api/overlay") overlay++;
      if (url === "/api/setlist/add") setlist++;
      if (url === "/api/songs/n/variant") variant++;
      return new Response("{}", { headers: { "content-type": "application/json" } });
    }) as any;
    const waits: number[] = [];
    globalThis.setTimeout = ((_f: () => void, ms: number) => (waits.push(ms), 0)) as any;
    const atEnd = () => waits.filter(ms => ms === 1500).length;   // queueAtEnd：1.5 秒後載入待唱清單的下一首
    app.view = "practice"; app.live = true;
    LIB.songs = [{ id: "n", title: "下一首" }] as any; LIVE.queue = ["n"];
    S.song = { id: "s", title: "t" } as any; S.lines = []; S.dur = 100; S.speed = 1; S.startCtx = 0;
    S.playing = true; S.t = 60;
    // 還沒唱完：每次都同步直播歌詞；剩不到 45 秒先準備下一首（只一次）；每次最多算 1.5 秒，第一次不算，播滿 30 秒記進直播歌單
    for (let i = 0; i < 25; i++) { playbackTick(); await tick(); }
    assert.deepEqual([S.playing, S.t, S.wantPlay, atEnd(), overlay, variant, setlist], [true, 60, false, 0, 25, 1, 1]);
    overlay = 0;
    S.loopA = 2; S.loopB = 5; S.t = 6;
    playbackTick(); await tick();   // 過了 B 點跳回 A 點、重新播放
    assert.deepEqual([S.t, S.wantPlay, atEnd(), overlay], [2, true, 0, 1]);
    S.loopA = S.loopB = null; S.wantPlay = false; S.t = 100.3;   // 計時器晚到：已經過了結尾一點，停在結尾
    playbackTick(); await tick();
    playbackTick(); await tick();   // 唱完只處理一次，再跑也不重複
    assert.deepEqual([S.playing, S.t, atEnd(), overlay, variant, setlist], [false, 100, 1, 3, 1, 1]);   // 停下來之後照樣同步
  } finally {
    globalThis.setTimeout = realSetTimeout;
    if (before.hasAC) globalThis.AudioContext = before.AudioContext; else delete (globalThis as any).AudioContext;
    globalThis.fetch = before.fetch;
    Object.defineProperty(globalThis, "performance", before.performance);
    Object.assign(app, { view: before.view, live: before.live });
    LIB.songs = before.songs; LIVE.queue = before.queue;
    Object.assign(S, beforeS);
    Object.assign(toastState, before.toast);   // play() 的「音訊載入中」toast
  }
}

// ---- 字型只在切換字型時重讀（test_canvas_fonts_are_read_only_when_the_font_changes）
{
  let reads = 0;
  const html = document.documentElement as any;
  globalThis.getComputedStyle = ((el: unknown) => {
    reads++;
    return el === document.body ? { fontFamily: "body-" + (html.dataset.font || "") }
      : { getPropertyValue: () => "lyric-" + (html.dataset.font || "") };
  }) as any;
  const a = { ...fonts() }; fonts(); fonts();
  assert.equal(reads, 2);
  html.dataset.font = "sans";
  const b = { ...fonts() };
  assert.equal(reads, 4);
  assert.deepEqual([a.body, a.lyric, b.body, b.lyric], ["body-", "lyric-", "body-sans", "lyric-sans"]);
  delete html.dataset.font;
}
// 每幀畫圖的地方用快取的字型，不直接讀 getComputedStyle（test_per_frame_drawing_uses_the_cached_fonts）
for (const fn of ["draw", "drawCharLyrics"]) {
  const body = fnBody(fn);
  assert.ok(body.includes("fonts()") && !body.includes("getComputedStyle"), fn);
}

// ---- 每一幀：先排好下一幀，中間丟例外也不會停；每一幀都跑播放判斷，A-B 循環不會晚一個 250 ms 計時器才跳
// （test_frame_keeps_scheduling_after_an_error、test_frame_schedules_exactly_one_next_frame_per_call、test_frame_runs_playback_checks_every_frame）
{
  let overlay = 0, NOW = 0, fail = false;
  const next: (() => void)[] = [];   // 排進下一幀的函式
  const rAF = globalThis.requestAnimationFrame, perf = Object.getOwnPropertyDescriptor(globalThis, "performance")!;
  const before = { view: app.view, live: app.live }, song = S.song;
  try {
    globalThis.requestAnimationFrame = ((f: () => void) => (next.push(f), 0)) as any;
    Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => {
      if (fail) throw new Error("壞了");
      return (NOW += 10000);   // 每次都超過直播歌詞的節流
    } } });
    globalThis.fetch = (async (url: string) => {
      if (url === "/api/overlay") overlay++;   // playbackTick 最後同步直播歌詞：每幀一次
      return new Response("{}", { headers: { "content-type": "application/json" } });
    }) as any;
    app.view = "practice"; app.live = true; S.song = { id: "f", title: "t" } as any;   // 有開歌才同步
    frame(); await tick();
    next[0](); await tick();   // 瀏覽器跑下一幀
    assert.equal(overlay, 2);
    fail = true;
    assert.throws(() => next[1](), /壞了/);
    assert.equal(next.length, 3);
    assert.ok(next.every(f => f === frame), "排的下一幀要是 frame 本身");
  } finally {
    globalThis.requestAnimationFrame = rAF;
    Object.defineProperty(globalThis, "performance", perf);
    globalThis.fetch = realFetch;
    Object.assign(app, before); S.song = song;
  }
}

// ---- 直播歌單：視窗藏起來、計時器每秒一次時照樣算滿 30 秒；一次跳 40 秒（睡眠喚醒）不整段算
// （test_setlist_counts_play_time_when_timers_are_throttled）
{
  let NOW = 0, adds = 0;
  const perf = Object.getOwnPropertyDescriptor(globalThis, "performance")!;
  try {
    Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => NOW } });
    globalThis.fetch = (async (url: string) => {
      assert.equal(url, "/api/setlist/add");
      adds++;
      return new Response("{}", { headers: { "content-type": "application/json" } });
    }) as any;
    for (const [step, logged] of [[250, true], [1000, true], [40000, false]] as const) {
      // 每種情況各載入一份新的 engine：播放秒數、上次計時從 0 開始
      const E = await import(`../src/practice/engine.ts?case=${step}`);
      E.S.playing = true; E.S.song = { id: "s", title: "t" };
      adds = 0;
      for (let t = 0; t <= 45000; t += step) { NOW = t + 1; E.setlistTick(); }
      assert.equal(adds, logged ? 1 : 0, `每 ${step} ms 一次`);
    }
  } finally {
    Object.defineProperty(globalThis, "performance", perf);
    globalThis.fetch = realFetch;
  }
}

// ---- 開歌：要開的這首還在存歌詞，等它存完才讀（test_reopening_a_song_waits_for_its_own_lyrics_save）
// apiCalls：openSong 讀這首歌要送的請求數（歌曲、音高、歌詞各一）；openSong 多讀一樣東西時這裡要跟著改
let waited: number[] = [], apiCalls = 0, savePut: ((r: Response) => void) | null = null;
globalThis.fetch = ((url: string, o: RequestInit = {}) => {
  if (o.method === "PUT") return new Promise<Response>(r => (savePut = r));   // 存歌詞：等這裡說存好
  apiCalls++;
  return Promise.reject(new Error("停在這裡"));
}) as any;
S.song = { id: "s" } as any; S.lrc = "[00:01.00]新的";
saveLyricsSoon(); flushLyrics();
assert.equal(LYR_SAVING.get("s"), 1);
S.song = { id: "x" } as any;   // 存完不重讀這首的歌詞狀態（不然多一次 api）
globalThis.setTimeout = ((_f: () => void, ms: number) => { waited.push(ms); return 0; }) as any;   // 2 秒到不了：看有沒有在等存完
openSong("s").catch(() => {}); await tick();
assert.equal(apiCalls, 0);
savePut!(new Response("{}", { headers: { "content-type": "application/json" } })); await tick(); await tick(); await tick();
assert.equal(apiCalls, 3);
assert.ok(!waited.includes(2000), String(waited));

// ---- 開歌：別首的歌詞存檔卡住，最多等 2 秒就往下讀（test_open_song_does_not_wait_forever_for_a_stuck_lyrics_save）
S.song = { id: "other" } as any;
saveLyricsSoon(); flushLyrics();   // 這次的 PUT 永遠不回
assert.equal(LYR_SAVING.get("other"), 1);
waited = []; apiCalls = 0;
globalThis.setTimeout = ((f: () => void, ms: number) => { waited.push(ms); f(); return 0; }) as any;
await Promise.race([openSong("s").catch(() => {}), new Promise(r => realSetTimeout(r, 2000))]);   // 沒有 2 秒上限時會一直等：別讓檢查卡住
assert.deepEqual([waited, apiCalls], [[2000], 3]);

globalThis.setTimeout = realSetTimeout; globalThis.fetch = realFetch;

// ---- 播放中連續切兩次 KEY：第二次切換時已經暫停，播放意圖要交給最新這次；載入中按暫停就取消
{
  const answers: ((r: Response) => void)[] = [];
  globalThis.fetch = (() => new Promise<Response>(r => answers.push(r))) as any;   // 轉 KEY 的請求都先卡著
  S.song = { id: "v", duration: 10 } as any; S.bufs = {}; S.notes = []; S.pitch = null as any;
  S.playing = true; S.wantPlay = false; S.startCtx = 0; S.t = 5;
  const first = changeVariant(1, 1), second = changeVariant(2, 1);
  assert.equal(S.playing, false);
  assert.equal(S.wantPlay, true);   // 舊版這裡是 false：最新這次載好也不續播
  answers[0](new Response('{"ready":true}', { headers: { "content-type": "application/json" } }));
  await first;   // 被取代的那次結束，不能把意圖清掉
  assert.equal(S.wantPlay, true);
  pause();   // 載入中按暫停（播放鍵顯示「載入中…」）
  assert.equal(S.wantPlay, false);
  answers[1](new Response("{}", { status: 500 }));
  await second;
  assert.equal(S.playing, false);
}
globalThis.fetch = realFetch;

// ---- 直播「下一首」：連按兩次只開一次；載入途中換了 KEY：等新的那次載完再判斷，還在載不算失敗、新的失敗了留在清單（8d5d72c 審查）
{
  const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });
  const sent: string[] = [], variants: ((r: Response) => void)[] = [];
  let queue = ["n"];
  globalThis.fetch = ((url: string, o: RequestInit = {}) => {
    sent.push(url);
    if (url === "/api/ui-prefs") {
      if (o.method === "POST" || o.body) queue = JSON.parse(String(o.body)).liveQueue;
      return Promise.resolve(json({ liveQueue: queue }));
    }
    if (url === "/api/songs/n") return Promise.resolve(json({ id: "n", title: "下一首", takes: [] }));
    if (url === "/api/songs/n/pitch") return Promise.resolve(json({ hop: 0.01, midi: [], notes: [] }));
    if (url === "/api/songs/n/lyrics") return Promise.resolve(json({ lrc: "", auto: "" }));
    if (url === "/api/songs/n/variant") return new Promise<Response>(r => variants.push(r));   // 分軌先卡著
    return Promise.resolve(json({}));
  }) as any;
  const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };
  // 上面那段卡住的歌詞存檔：開歌最多等 2 秒，這裡不等
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 2000 ? (f(), 0) : realSetTimeout(f, ms))) as any;
  LIB.songs = [{ id: "n", title: "下一首" }] as any; LIVE.queue = ["n"]; app.live = true;
  const first = queueNext(), second = queueNext();
  await settle();
  assert.equal(sent.filter(u => u === "/api/songs/n").length, 1);   // 第二次按沒有再開一次
  assert.equal(variants.length, 1);
  void changeVariant(1, 1);   // 載入途中換 KEY：第一次載入被取代
  await settle();
  variants.shift()!(json({ ready: true }));   // 被取代的那次結束
  await second; await settle();
  assert.equal(S.loadingAudio, true);   // 新的 KEY 還在載
  assert.deepEqual(queue, ["n"]);   // 還不知道成不成功：先不從清單拿掉
  assert.ok(!toastState.msg.startsWith("載入失敗"), toastState.msg);
  variants.shift()!(new Response("{}", { status: 500 }));   // 新的 KEY 載入失敗
  await first; await settle();
  assert.deepEqual(queue, ["n"]);   // 留在清單裡，下次按「下一首」再載入
  assert.ok(toastState.msg.startsWith("載入失敗，這首還留在待唱清單"), toastState.msg);
  app.live = false; LIVE.queue = []; LIB.songs = []; globalThis.setTimeout = realSetTimeout;
}
// ---- 抽歌轉到一半、停下來之前改用了別的歌曲庫：不開新歌曲庫裡同編號的歌（Codex 審查）
for (const n of [1, 3]) for (const adopt of [false, true]) {
  const opened: string[] = [], timers: (() => void)[] = [];
  globalThis.fetch = (async (url: string) => { opened.push(url); return new Response("{}", { status: 404, headers: { "content-type": "application/json" } }); }) as any;
  globalThis.setTimeout = ((f: () => void) => timers.push(f)) as any;
  LIB.songs = ["d1", "d2", "d3"].slice(0, n).map(id => ({ id, title: id, steps: { pitch: true } })) as any; LIB.load = "ok"; LIB.q = ""; LIB.cur = "__all__";
  drawSong();
  if (adopt) { bumpLibGen(); toastState.msg = "已改用"; }
  for (let i = 0; i < 40; i++) { timers.shift()?.(); await new Promise(r => setImmediate(r)); }
  globalThis.setTimeout = realSetTimeout;
  assert.equal(DRAW.busy, false);
  if (adopt) assert.equal(toastState.msg, "已改用");   // 不再轉，不蓋掉換歌曲庫的通知
  assert.equal(opened.some(u => /^\/api\/songs\/d\d$/.test(u)), !adopt, `${n} 首，${adopt ? "換了" : "沒換"}`);
}
LIB.songs = [];

// ---- 被取代的舊 KEY 請求較晚失敗：不能清掉最新這次的播放意圖（全專案 Codex 審查）
{
  const answers: ((r: Response) => void)[] = [];
  globalThis.fetch = (() => new Promise<Response>(r => answers.push(r))) as any;
  S.song = { id: "v", duration: 10 } as any; S.bufs = {}; S.notes = []; S.pitch = null as any;
  S.playing = true; S.wantPlay = false; S.startCtx = 0; S.t = 5;
  const first = changeVariant(1, 1), second = changeVariant(2, 1);
  answers[0](new Response("{}", { status: 500 }));   // 舊的那次失敗
  await first;
  assert.equal(S.wantPlay, true);   // 舊版這裡被清成 false：新的載好也不續播
  assert.equal(S.loadingAudio, true);
  pause();
  answers[1](new Response("{}", { status: 500 }));
  await second;
}
globalThis.fetch = realFetch;

// ---- 唱完自動載入下一首：1.5 秒內關了直播模式，或自己開了別首，就不換（全專案 Codex 審查）
{
  const timers: (() => void)[] = [], sent: string[] = [];
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 1500 ? (timers.push(f), 0) : realSetTimeout(f, ms))) as any;
  globalThis.fetch = ((url: string) => { sent.push(url); return Promise.resolve(new Response("{}", { headers: { "content-type": "application/json" } })); }) as any;
  LIB.songs = [{ id: "n", title: "下一首" }] as any; LIVE.queue = ["n"]; app.live = true;
  S.song = { id: "a" } as any; S.playing = false;
  queueAtEnd(); app.live = false; timers.shift()!();   // 唱完後馬上關掉直播模式
  app.live = true;
  queueAtEnd(); S.song = { id: "c" } as any; timers.shift()!();   // 唱完後自己開了別首
  for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r));
  assert.ok(!sent.includes("/api/songs/n"), sent.join());
  app.live = false; LIVE.queue = []; LIB.songs = []; globalThis.setTimeout = realSetTimeout; globalThis.fetch = realFetch;
}

// ---- 歌被刪掉或換了歌曲庫（app.song 清成 null）：分軌放掉、載入中的作廢，按播放不會播舊歌（整合審查）
{
  const { nextTick } = await import("vue");
  // 上面 ?case= 載入的另一份 engine 也在看 app.song，它還在「播放中」：pause() 要建 AudioContext，這裡給假的
  const hadAC = "AudioContext" in globalThis, realAC = globalThis.AudioContext;
  if (!hadAC) globalThis.AudioContext = class { currentTime = 0; resume() {} } as any;
  app.song = { id: "x", title: "x" } as any; await nextTick();
  S.song = app.song as any; S.bufs = { inst: {} as any }; S.wantPlay = true; S.loadingAudio = true; S.playing = false;
  const req = S.audioReq;
  app.song = null; await nextTick();
  assert.equal(S.song, null);
  assert.deepEqual(S.bufs, {});
  assert.equal(S.wantPlay, false);
  assert.ok(S.audioReq > req);   // 載入中的那次回來也不會套用
  if (!hadAC) delete (globalThis as any).AudioContext; else globalThis.AudioContext = realAC;
}

// ---- 沒有開著的歌時按播放：不記下「載入完播放」（不然之後開歌、載好就自己播起來）（sub agent 審查）
{
  S.song = null; S.wantPlay = false; S.bufs = {};
  play();
  assert.equal(S.wantPlay, false);
}

// ---- 原唱只給我聽：接不上自己聽的裝置時保持開著（原唱靜音），不會改回送給觀眾（全專案 Codex 審查）
{
  S.playing = false;
  await setLeadPrivate(true, true);   // 還沒選自己聽的裝置
  assert.equal(S.leadPrivate, true);
  // 原本接得好好的，換成接不上的裝置：舊的那個要停掉，不然伴奏會繼續從那裡播出來
  let stopped = 0;
  S.mon = { ok: true, el: { pause: () => { stopped++; } }, lead: { gain: { cancelScheduledValues() {}, setValueAtTime() {} } } } as any;
  await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, stopped], [false, 1]);
  S.mon = null;
  await setLeadPrivate(false, true);
}

// ---- 原唱只給我聽：中途拔掉耳機就停掉那一路，不會改從別的裝置播給觀眾；接回來自己接上
{
  const fake = () => ({
    log: [] as string[], muted: false, error: null as unknown, fail: () => {},   // error：耳機拔掉後 play() 照樣成功但沒有聲音，要重新指定 srcObject 才會好
    set srcObject(_: unknown) { if (this.error) this.log.push("重新載入"); this.error = null; },
    addEventListener(k: string, f: () => void) { if (k === "error") this.fail = () => { this.error = {}; f(); }; },
    pause() { this.log.push("pause"); }, async play() { this.log.push("play"); }, async setSinkId(id: string) { this.log.push(id); },
  });
  const el = fake();
  S.playing = false; S.bus = { context: { currentTime: 0 }, gain: { cancelScheduledValues() {}, setTargetAtTime() {} } } as any;   // 不真的建線路
  setOutputs("", "耳機");
  S.mon = { ok: false, el, lead: { gain: { cancelScheduledValues() {}, setValueAtTime() {}, setTargetAtTime() {} } } } as any;
  S.leadPrivate = true;
  const change = async (list: string[]) => {
    el.log.length = 0; toastState.msg = ""; outputs.list = list;
    devices.dispatchEvent(new Event("devicechange"));
    for (let i = 0; i < 5; i++) await tick();
    return [S.mon!.ok, ...el.log];
  };
  assert.deepEqual(await change(["喇叭", "耳機"]), [true, "耳機", "play"]);
  assert.deepEqual(await change(["喇叭", "耳機", "別的"]), [true]);   // 別的裝置變動：不動
  assert.deepEqual(await change(["喇叭"]), [false, "pause"]);
  assert.match(toastState.msg, /「耳機」中斷了.*沒有送給觀眾/);
  assert.deepEqual(await change(["喇叭", "耳機"]), [true, "耳機", "play"]);
  // 拔掉後剩下觀眾那邊同名的裝置：不能自己接過去；自己按的也要先到設定確認
  assert.deepEqual(await change(["耳機#2"]), [false, "pause"]);
  assert.deepEqual(await change(["耳機#2", "別的"]), [false, "pause"]);
  await setLeadPrivate(true, false);
  assert.match(toastState.msg, /不是原本接的那一個.*設定/);
  assert.equal(S.mon!.ok, false);
  await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.equal(S.mon!.ok, true);
  outputs.list = ["喇叭", "耳機"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  // 音樂走系統預設，而預設就是耳機：觀眾聽到的是同一個，原唱靜音並提示；換回來、選了別的輸出裝置就接上
  outputs.def = "耳機";
  assert.deepEqual(await change(["喇叭", "耳機"]), [false, "pause", "pause"]);   // 播到一半 Windows 換了預設
  assert.match(toastState.msg, /「耳機」也是系統預設的輸出裝置.*選成別的.*沒有送給觀眾/);
  await setLeadPrivate(true, false);
  assert.equal(S.mon!.ok, false);
  outputs.def = "喇叭";
  assert.deepEqual(await change(["喇叭", "耳機"]), [true, "耳機", "play"]);
  const music = ac() as any;   // 音樂那一路：記住實際切到哪裡
  let refuseSink = false;
  music.setSinkId = async (id: string) => { await tick(); if (refuseSink) throw new Error("切不過去"); music.sinkId = id; };
  outputs.def = "耳機"; await setOutputs("喇叭", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual(await change(["喇叭", "耳機"]), [true]);   // 選了喇叭：預設是誰都沒關係
  assert.deepEqual(await change(["耳機"]), [false, "pause", "pause"]);   // 選的喇叭不在了：當成走系統預設
  assert.equal(music.sinkId, "喇叭");   // 只是不送原唱，音樂不改從別的裝置播出
  // 選的喇叭一開始不在，音樂走系統預設（耳機）：接上後切過去，原唱才恢復；切不過去就還是靜音
  await setOutputs("喇叭", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, music.sinkId], [false, ""]);
  refuseSink = true;
  assert.equal((await change(["喇叭", "耳機"]))[0], false);
  refuseSink = false;
  assert.deepEqual([await change(["喇叭", "耳機", "別的"]), music.sinkId], [[true, "pause", "耳機", "play"], "喇叭"]);
  // 沒開「原唱只給我聽」，選的喇叭接回來也切過去
  outputs.list = ["耳機"]; await setLeadPrivate(false, true); await setOutputs("喇叭", "耳機"); await change(["耳機"]);
  assert.equal(music.sinkId, "");
  await change(["喇叭", "耳機"]);
  assert.equal(music.sinkId, "喇叭");
  // 連續改兩次，先改的比較晚切完：照後來選的
  let answer!: () => void;
  const sink = music.setSinkId;
  music.setSinkId = (id: string) => new Promise<void>(r => (answer = () => { music.sinkId = id; r(); }));
  outputs.list = ["喇叭", "耳機", "別的"];
  const slow = setOutputs("別的", "耳機"); for (let i = 0; i < 5; i++) await tick();
  music.setSinkId = sink;
  const fast = setOutputs("喇叭", "耳機"); for (let i = 0; i < 5; i++) await tick();
  answer(); await Promise.all([slow, fast]);
  assert.equal(music.sinkId, "喇叭");
  // 音樂還在切換時就接耳機（按「儲存」）：等切完再看，不會誤以為還在系統預設
  await setOutputs("", "別的"); for (let i = 0; i < 5; i++) await tick();
  assert.equal(music.sinkId, "");
  await setOutputs("喇叭", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, music.sinkId], [true, "喇叭"]);
  // 同名的有兩個，先挑音樂不從那裡播出的：清單的第一個是系統預設
  outputs.def = "耳機#2"; outputs.list = ["耳機#2", "耳機"]; await setOutputs("", "別的"); await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機"]);
  // 耳機拔掉時按「儲存」，剩下的同名裝置就是系統預設：不改認它，說明原因；耳機插回來自己接上
  outputs.list = ["耳機#2"]; await setOutputs("", "耳機"); await setLeadPrivate(true, false);
  assert.match(toastState.msg, /也是系統預設的輸出裝置/);
  assert.deepEqual(await change(["耳機#2", "耳機"]), [true, "耳機", "play"]);
  // 認了同名的另一個，之後它變成系統預設：再按一次「儲存」就改認原本的耳機
  outputs.def = "喇叭"; outputs.list = ["喇叭", "耳機#2"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機#2"]);
  outputs.def = "耳機#2"; await change(["耳機#2", "耳機"]);
  assert.equal(S.mon!.ok, false);
  await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機"]);
  outputs.def = "喇叭@音效卡"; outputs.list = ["喇叭@音效卡", "耳機@音效卡"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual(await change(outputs.list), [true]);   // 同一張音效卡的喇叭和耳機孔：不是同一個
  outputs.def = "喇叭"; outputs.list = ["喇叭", "耳機"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  // 查不到裝置：先靜音
  outputs.fail = true;
  assert.deepEqual(await change(["喇叭", "耳機"]), [false, "pause"]);
  outputs.fail = false;
  // 接到一半（play 還沒好）又拔掉：不能當成接好了；接回來要重新接
  let ready!: () => void;
  const play0 = el.play;
  el.play = () => { el.log.push("play"); return new Promise<void>(ok => (ready = ok)); };
  assert.deepEqual(await change(["喇叭", "耳機"]), [false, "耳機", "play"]);
  assert.deepEqual(await change(["喇叭"]), [false, "pause"]);
  ready(); for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual([S.mon!.ok, el.log.at(-1)], [false, "pause"]);
  el.play = play0;
  assert.deepEqual(await change(["喇叭", "耳機"]), [true, "耳機", "play"]);
  // 開程式時耳機沒接、從來沒接好過：插上就自己接
  const c = ac() as any, node = () => ({ connect: (n: unknown) => n, stream: {}, gain: { cancelScheduledValues() {}, setValueAtTime() {}, setTargetAtTime() {} } }), hadAudio = globalThis.Audio;
  const before = { g: c.createGain, d: c.createMediaStreamDestination, master: S.master };
  c.createGain = c.createMediaStreamDestination = node; S.master = node() as any; globalThis.Audio = function () { return el; } as any;
  S.mon = null; setOutputs("", ""); setOutputs("", "耳機"); outputs.list = ["喇叭"];
  await setLeadPrivate(true, true);
  assert.equal(S.mon, null);
  el.log.length = 0; outputs.list = ["喇叭", "耳機"]; devices.dispatchEvent(new Event("devicechange"));
  for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual([(S.mon as any)?.ok, ...el.log], [true, "耳機", "play"]);
  // 拔掉時那一路壞掉：接回來要重新載入，不然顯示接好了卻沒有聲音
  assert.deepEqual(await change(["喇叭"]), [false, "pause"]);
  el.fail();
  assert.deepEqual(await change(["喇叭", "耳機"]), [true, "重新載入", "耳機", "play"]);
  // 接好之後才報錯：自己再接一次；馬上又壞就停下來提示，不會一直重試
  const now = Date.now, late = async () => { el.log.length = 0; toastState.msg = ""; el.fail(); for (let i = 0; i < 5; i++) await tick(); return [S.mon!.ok, ...el.log]; };
  Date.now = () => now() + 60_000;
  assert.deepEqual(await late(), [true, "pause", "重新載入", "耳機", "play"]);
  assert.deepEqual(await late(), [false, "pause"]);
  assert.match(toastState.msg, /「耳機」中斷了/);
  // 接到一半壞掉：重來一次；再壞就算接不上，不能當成接好了
  Date.now = () => now() + 120_000;
  let bad = 2;
  el.play = async () => { el.log.push("play"); if (bad-- > 0) el.fail(); };
  await setLeadPrivate(true, false);
  assert.deepEqual([S.mon!.ok, bad], [false, 0]);
  assert.match(toastState.msg, /「耳機」放不出聲音/);
  el.play = play0; Date.now = now;
  await setLeadPrivate(true, true);
  assert.equal(S.mon!.ok, true);
  // 接不上的結果還沒回來，耳機已經接回來：不能漏掉，要再接一次
  const sink0 = el.setSinkId;
  let refuse!: (e: Error) => void;
  assert.deepEqual(await change(["喇叭"]), [false, "pause"]);
  el.setSinkId = id => { el.log.push(id); return new Promise<void>((_, no) => (refuse = no)); };
  assert.deepEqual(await change(["喇叭", "耳機"]), [false, "耳機"]);
  assert.deepEqual(await change(["喇叭"]), [false, "pause"]);
  assert.deepEqual(await change(["喇叭", "耳機"]), [false]);
  el.setSinkId = sink0; refuse(new Error("x")); for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual([S.mon!.ok, el.log.at(-1), toastState.msg], [true, "play", ""]);
  // 在設定按「儲存」：原本的耳機還在就繼續用它，不會換成排在前面的同名裝置
  outputs.list = ["耳機#2", "耳機"]; await setOutputs("", "耳機"); el.log.length = 0;
  await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log[0]], [true, "耳機"]);
  // 關著的時候按過「儲存」（原本的耳機在）：之後拔掉、剩同名的，不能接過去；儲存時就不在的，才改接同名的
  await setLeadPrivate(false, true); await setOutputs("", "耳機");
  outputs.list = ["耳機#2"]; el.log.length = 0;
  await setLeadPrivate(true, false);
  assert.deepEqual([S.mon!.ok, ...el.log], [false, "pause"]);
  assert.match(toastState.msg, /不是原本接的那一個.*設定/);
  await setLeadPrivate(false, true); outputs.list = ["喇叭"]; await setOutputs("", "耳機");
  outputs.list = ["耳機#2"]; await setLeadPrivate(true, true);
  assert.equal(S.mon!.ok, false);   // 儲存時一個同名的都沒有：之後才出現的沒有人確認過
  await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機#2"]);
  outputs.list = ["喇叭", "耳機"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  // 拔掉後馬上接回來，兩次查詢倒過來回來：舊的清單不能把接好的停掉
  let first!: () => void;
  outputs.wait = new Promise<void>(r => (first = r));
  outputs.list = ["喇叭"]; el.log.length = 0; devices.dispatchEvent(new Event("devicechange"));
  outputs.wait = undefined;
  assert.deepEqual([el.log, el.muted], [[], true]);   // 還在查：先靜音，不停掉
  assert.equal((await change(["喇叭", "耳機"]))[0], true);
  first(); for (let i = 0; i < 9; i++) await tick();
  assert.deepEqual([S.mon!.ok, el.log, el.muted], [true, [], false]);
  // 系統預設換成耳機，裝置清單很慢才回來：等的時候就要靜音
  outputs.wait = new Promise<void>(r => (first = r)); outputs.def = "耳機";
  devices.dispatchEvent(new Event("devicechange")); outputs.wait = undefined;
  assert.equal(el.muted, true);
  first(); for (let i = 0; i < 9; i++) await tick();
  assert.equal(S.mon!.ok, false);
  outputs.def = "喇叭"; await change(["喇叭", "耳機"]);
  assert.deepEqual([S.mon!.ok, el.muted], [true, false]);
  // 在設定把音樂改到正在播原唱的耳機：先停原唱，才切音樂（新的那個怎麼接、接不接得上都一樣）
  const sink1 = music.setSinkId;
  music.setSinkId = async (id: string) => { el.log.push(`音樂 ${id}`); await sink1(id); };
  outputs.list = ["喇叭", "耳機", "別的"]; el.log.length = 0;
  await setOutputs("耳機", "別的"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, ...el.log], [true, "pause", "pause", "音樂 耳機", "別的", "play"]);   // 換耳機、切音樂各停一次
  await setOutputs("喇叭", "耳機"); await setLeadPrivate(true, true);
  outputs.def = "耳機"; el.log.length = 0;
  await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, ...el.log.slice(0, 2)], [false, "pause", "音樂 "]);
  music.setSinkId = sink1; outputs.def = "喇叭"; outputs.list = ["喇叭", "耳機"]; await change(outputs.list);
  assert.equal(S.mon!.ok, true);
  // 換另一副耳機，還沒切過去時系統預設變成原本那副：新的查過沒問題，但聲音還在原本那副，不能取消靜音
  const sink3 = el.setSinkId;
  let moved!: () => void;
  outputs.list = ["喇叭", "耳機", "別的"];
  el.setSinkId = id => { el.log.push(id); return new Promise<void>(ok => (moved = ok)); };
  const moving = setOutputs("", "別的").then(() => setLeadPrivate(true, true)); for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual([S.mon!.ok, el.log.at(-1)], [false, "別的"]);
  outputs.def = "耳機";
  assert.deepEqual([...await change(outputs.list), el.muted], [false, true]);
  el.setSinkId = sink3; moved(); await moving;
  assert.deepEqual([S.mon!.ok, el.log.at(-2), el.muted], [true, "別的", false]);
  // 系統預設變成正在用的耳機，還沒查完就按「儲存」改認同名的另一個：接過去之前也不能取消靜音
  outputs.def = "喇叭"; outputs.list = ["喇叭", "耳機", "耳機#2"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機"]);
  outputs.wait = new Promise<void>(r => (first = r)); outputs.def = "耳機"; el.log.length = 0;
  devices.dispatchEvent(new Event("devicechange")); outputs.wait = undefined;
  await setOutputs("", "耳機"); first(); for (let i = 0; i < 9; i++) await tick();
  assert.deepEqual([S.mon!.ok, el.muted, ...el.log], [true, false, "pause", "耳機#2", "play"]);
  outputs.def = "喇叭"; outputs.list = ["喇叭"]; await setOutputs("", ""); outputs.list = ["喇叭", "耳機"]; await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  // 連續存兩次，先存的比較晚查完：第二次存的時候原本的耳機已經接回來，不能改認同名的另一個
  outputs.wait = new Promise<void>(r => (first = r)); outputs.list = ["耳機#2"];
  const saving = setOutputs("", "耳機");
  outputs.wait = undefined; outputs.list = ["耳機#2", "耳機"];
  await setOutputs("", "耳機"); first(); await saving; await setLeadPrivate(true, true);
  assert.deepEqual([S.mon!.ok, el.log.at(-2)], [true, "耳機"]);
  // 接到一半又要接（播放、跳轉、再按一次）：等同一次的結果，不會各接各的、互相停掉
  await setLeadPrivate(false, true);
  el.play = () => { el.log.push("play"); return new Promise<void>(ok => (ready = ok)); };
  el.log.length = 0;
  const both = [setLeadPrivate(true, true), setLeadPrivate(true, true)];
  for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual(el.log, ["耳機", "play"]);
  // 等的時候關掉再打開：從頭接，最後是接好的
  await setLeadPrivate(false, true); both.push(setLeadPrivate(true, true));
  el.play = play0; ready(); await Promise.all(both);
  assert.deepEqual([S.mon!.ok, el.log.at(-1)], [true, "play"]);
  // 裝置一直沒有回應：10 秒後說明原因，下次可以重接；晚到的結果不會讓丟掉的那一組出聲
  const timer = globalThis.setTimeout, untimer = globalThis.clearTimeout, armed = new Map<unknown, () => void>();   // armed：還在倒數的 10 秒
  globalThis.setTimeout = ((f: () => void, ms: number) => { if (ms !== 10000) return timer(f, ms); const id = {}; armed.set(id, f); return id; }) as any;
  globalThis.clearTimeout = ((id: any) => { if (!armed.delete(id)) untimer(id); }) as any;
  const wait = async () => { for (let i = 0; i < 9; i++) await tick(); };
  const expire = async () => { const all = [...armed.values()]; armed.clear(); all.forEach(f => f()); await wait(); };
  const cut: unknown[] = [];
  (S.master as any).disconnect = (n: unknown) => cut.push(n);
  let done!: () => void;
  const hang = (name: string) => (id?: string) => { el.log.push(id ?? name); return new Promise<void>(ok => (done = ok)); };
  for (const step of ["setSinkId", "play"] as const) {
    await setLeadPrivate(false, true); await setLeadPrivate(true, true);
    await setLeadPrivate(false, true);
    const real = el[step], dest = S.mon!.dest;
    el[step] = hang(step) as any; el.log.length = cut.length = 0;
    const trying = setLeadPrivate(true, false);
    await wait(); assert.equal(armed.size, 1);
    await expire(); await trying;
    assert.deepEqual([S.mon, el.log, cut], [null, step === "play" ? ["耳機", "play", "pause"] : ["耳機", "pause"], [dest]], step);
    assert.match(toastState.msg, /沒有回應.*沒有送給觀眾/);
    el[step] = real as any; done(); await wait();
    assert.equal(el.log.at(-1), "pause", step);
    await setLeadPrivate(true, true);
    assert.equal((S.mon as any)?.ok, true, step);
  }
  assert.equal(armed.size, 0);   // 接好了就不再倒數
  // 丟掉的那一組晚一點才好、之後又壞掉：不出聲，也不影響後來接好的
  const made: ReturnType<typeof fake>[] = [], sameEl = globalThis.Audio;
  globalThis.Audio = function () { const x = fake(); if (!made.length) x.play = hang("play"); made.push(x); return x; } as any;
  S.mon = null; el.log.length = 0;
  const tried = setLeadPrivate(true, false);
  await wait(); await expire(); await tried;
  assert.deepEqual([S.mon, made.length], [null, 1]);
  await setLeadPrivate(true, true);
  const [old, now2] = made, quiet = [...old.log];
  done(); await wait(); old.fail(); await wait();
  assert.deepEqual([made.length, (S.mon as any)?.el === now2, (S.mon as any)?.ok, now2.muted, now2.log], [2, true, true, false, ["耳機", "play"]]);
  assert.deepEqual([old.log, old.log.at(-1)], [quiet, "pause"]);
  globalThis.Audio = sameEl; S.mon = null; await setLeadPrivate(true, true);
  // 裝置有變動，清單一直查不回來：不能當成沒事，停掉重接；之後在設定換音樂輸出裝置也還換得過去
  const stuck = async (f: () => unknown) => { outputs.wait = new Promise<void>(() => {}); const r = f(); await tick(); outputs.wait = undefined; await wait(); return r; };
  outputs.list = ["喇叭", "耳機", "別的"]; await setOutputs("喇叭", "耳機"); await setLeadPrivate(true, true);
  el.log.length = 0;
  await stuck(() => devices.dispatchEvent(new Event("devicechange")));
  assert.deepEqual([el.log, el.muted], [[], true]);
  await expire();
  assert.deepEqual([(S.mon as any)?.ok, ...el.log], [true, "pause", "耳機", "play"]);
  await setOutputs("別的", "耳機"); await setLeadPrivate(true, true);
  assert.deepEqual([(S.mon as any)?.ok, music.sinkId], [true, "別的"]);
  // 按「儲存」時清單查不回來：不會一直卡住
  let saved = false;
  const save = (out: string) => { saved = false; return { done: setOutputs(out, "耳機").then(() => { saved = true; }) }; };
  await stuck(() => save("別的"));
  assert.equal(saved, false);
  await expire(); await expire();
  assert.equal(saved, true);
  // 音樂那一路切換沒有回應：「儲存」不會卡住；裝置變動時不知道音樂從哪裡播，先停掉
  const sink2 = music.setSinkId;
  await setLeadPrivate(true, true);
  music.setSinkId = () => new Promise<void>(ok => (done = ok));
  save("喇叭"); await wait();
  assert.equal(saved, false);
  await expire();
  assert.equal(saved, true);
  toastState.msg = "";
  devices.dispatchEvent(new Event("devicechange")); await wait(); await expire();
  assert.equal((S.mon as any)?.ok, false);
  await expire();
  assert.match(toastState.msg, /沒有回應.*沒有送給觀眾/);
  music.setSinkId = sink2; done(); await wait();
  await setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.equal((S.mon as any)?.ok, true);
  // 等使用者按「允許」麥克風（才看得到裝置名稱）不限時間，按了就接上
  let allow!: () => void;
  outputs.names = false;
  (devices as any).getUserMedia = () => new Promise(ok => (allow = () => { outputs.names = true; ok({ getTracks: () => [] }); }));
  await setLeadPrivate(false, true);
  const asking = setLeadPrivate(true, false);
  await wait();
  assert.equal(armed.size, 0);
  allow(); await asking;
  assert.equal((S.mon as any)?.ok, true);
  delete (devices as any).getUserMedia;
  globalThis.setTimeout = timer; globalThis.clearTimeout = untimer;
  c.createGain = before.g; c.createMediaStreamDestination = before.d; S.master = before.master; globalThis.Audio = hadAudio;
  S.leadPrivate = false;
  assert.deepEqual(await change(["喇叭"]), [true]);   // 沒開：不管
  S.mon = null; S.bus = null; setOutputs("", "");
}

// ---- 連按 KEY：還在下載的停掉、不要的不解碼、舊的分軌一開始就放掉
{
  const c = ac() as any, before = { fetch: globalThis.fetch, decode: c.decodeAudioData, setTimeout: globalThis.setTimeout };
  const audio: { url: string; signal: AbortSignal; done: () => void }[] = [], decoded: number[] = [];
  globalThis.fetch = ((url: string, o: RequestInit = {}) => url.includes("/audio/")
    ? new Promise((ok, no) => {
      const n = +/key=(-?\d+)/.exec(url)![1];
      o.signal!.addEventListener("abort", () => no(o.signal!.reason));
      audio.push({ url, signal: o.signal!, done: () => ok({ ok: true, arrayBuffer: async () => n }) });
    })
    : Promise.resolve(new Response('{"ready":true}', { headers: { "content-type": "application/json" } }))) as any;
  c.decodeAudioData = async (n: number) => (decoded.push(n), { duration: 5 });
  S.song = { id: "s", title: "t", duration: 5 } as any; S.notes = []; S.pitch = null; S.playing = S.wantPlay = false; S.speed = 1; S.key = 0;
  S.bufs = { lead: {}, back: {}, inst: {} } as any;
  const settle = async () => { for (let i = 0; i < 5; i++) await tick(); };
  const loads = [changeVariant(1, 1)];
  assert.deepEqual(S.bufs, {});
  await settle();
  loads.push(changeVariant(2, 1)); await settle();
  assert.deepEqual(audio.map(a => a.signal.aborted), [true, true, true, false, false, false]);
  audio.slice(3).forEach(a => a.done());
  loads.push(changeVariant(3, 1));   // KEY 2 剛好下載完就又按了
  await settle();
  audio.slice(6).forEach(a => a.done());
  await Promise.all(loads);
  assert.deepEqual([decoded, S.loadingAudio, S.loadingText, !!S.bufs.inst], [[3, 3, 3], false, "", true]);
  globalThis.fetch = before.fetch; c.decodeAudioData = before.decode; S.song = null; S.bufs = {}; S.key = 0;
}

// ---- 分軌載入失敗：說中文的原因和怎麼再試，不是瀏覽器的 Failed to fetch、EncodingError
{
  const c = ac() as any, before = c.decodeAudioData, down = () => Promise.reject(new TypeError("Failed to fetch"));
  const ready = () => Promise.resolve(new Response('{"ready":true}', { headers: { "content-type": "application/json" } }));
  S.song = { id: "s", title: "t", duration: 5 } as any; S.key = 0;
  c.decodeAudioData = () => Promise.reject(new Error("Unable to decode audio data"));
  for (const [audio, why] of [
    [down, "連不上練唱台，請確認程式還開著"],
    [async () => ({ ok: true, arrayBuffer: down }), "連不上練唱台，請確認程式還開著"],
    [async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(0) }), "分軌檔解不開"],
  ] as const) {
    globalThis.fetch = ((url: string) => url.includes("/audio/") ? audio() : ready()) as any;
    await changeVariant(1, 1);
    assert.equal(S.loadingText, `${why}。按「播放」再試一次`);
  }
  // 別的視窗換了 KEY，這個視窗在等的那一個被取消：不能一直停在進度、按「播放」變成暫停（Codex 審查）
  const json = (x: unknown) => Promise.resolve(new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } }));
  globalThis.fetch = ((url: string) => json(url.includes("/variant") ? { ready: false, job: "j" } : { id: "j", status: "cancelled", progress: 0, step: "轉換" })) as any;
  S.wantPlay = true;
  await changeVariant(2, 1);
  assert.deepEqual([S.loadingText, S.loadingAudio, S.wantPlay], ["這個 KEY、速度的準備被取消了。按「播放」再試一次", false, false]);
  // 連得上、讀內容時才斷線
  globalThis.fetch = (async () => ({ ok: true, headers: new Headers({ "content-type": "application/json" }), json: down })) as any;
  await changeVariant(3, 1);
  assert.equal(S.loadingText, "連不上練唱台，請確認程式還開著。按「播放」再試一次");
  globalThis.fetch = realFetch; c.decodeAudioData = before; S.song = null; S.bufs = {}; S.key = 0; S.loadingText = "";
}

// ---- 開歌讀資料途中目前的歌被刪掉：刪的是正在重開的這首就不開；途中按的是別首，照常開（review-hub）
{
  const { nextTick } = await import("vue");
  const { deleteSong } = await import("../src/lib/library.ts");
  const json = (v: unknown) => new Response(JSON.stringify(v), { headers: { "content-type": "application/json" } });
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 2000 ? (f(), 0) : realSetTimeout(f, ms))) as any;
  const hadAC = "AudioContext" in globalThis, realAC = globalThis.AudioContext;
  if (!hadAC) globalThis.AudioContext = class { currentTime = 0; resume() {} } as any;
  for (const [id, opened] of [["B", true], ["A", false]] as const) {
    let release!: () => void;
    const gate = new Promise<void>(r => (release = r));
    globalThis.fetch = (async (url: string) => {
      await gate;
      return json(url.endsWith("/pitch") ? { hop: 0.01, midi: [], notes: [] }
        : url.endsWith("/lyrics") ? { lrc: "", auto: false } : { id, title: id });
    }) as any;
    app.song = { id: "A", title: "A" } as any; S.song = app.song as any; S.playing = false; await nextTick();
    openSong(id).catch(() => {});
    for (let i = 0; i < 5; i++) await tick();
    app.song = null; await nextTick();   // A 刪完了
    release();
    for (let i = 0; i < 10; i++) await tick();
    assert.equal(S.song?.id === id, opened, id);
    assert.equal(app.song?.id === id, opened, id);
  }
  // 還在刪的那首不能開；刪不掉時解除
  let fail!: () => void;
  globalThis.fetch = (() => new Promise((_, no) => (fail = () => no(new Error("刪不掉"))))) as any;
  const del = deleteSong("A");
  await assert.rejects(openSong("A"), /正在刪除/);
  fail();
  await assert.rejects(del);
  assert.equal(DELETING.has("A"), false);
  app.song = null; await nextTick();
  if (!hadAC) delete (globalThis as any).AudioContext; else globalThis.AudioContext = realAC;
  globalThis.fetch = realFetch; globalThis.setTimeout = realSetTimeout;
}

// ---- 開歌讀資料途中改用了別的歌曲庫：讀到的是舊歌曲庫的歌，不能開起來（範圍外舊問題）
{
  const { bumpLibGen } = await import("../src/lib/library.ts");
  let release!: () => void;
  const gate = new Promise<void>(r => (release = r));
  const body = (url: string) => (url.endsWith("/pitch") ? { hop: 0.01, midi: [], notes: [] }
    : url.endsWith("/lyrics") ? { lrc: "", auto: false } : { id: "old", title: "舊歌曲庫的歌" });
  globalThis.fetch = (async (url: string) => {
    await gate;
    return new Response(JSON.stringify(body(url)), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = null; S.playing = false;
  // 上面那次歌詞存檔永遠不回：openSong 最多等 2 秒，這裡讓 2 秒馬上到
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 2000 ? (f(), 0) : realSetTimeout(f, ms))) as any;
  openSong("old").catch(() => {});
  for (let i = 0; i < 5; i++) await tick();
  bumpLibGen(); release();
  for (let i = 0; i < 10; i++) await tick();
  assert.notEqual(S.song?.id, "old");
  assert.notEqual(app.song?.id, "old");
  globalThis.fetch = realFetch; globalThis.setTimeout = realSetTimeout;
}

// ---- 開歌途中評分完：工作輪詢那時通知的是上一首（或舊的清單），開好後錄音清單不能停在「評分中」
{
  const { pollJobs } = await import("../src/lib/jobs.ts");
  const { MIC } = await import("../src/practice/mic.ts");
  const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });
  for (const from of ["A", "B"]) {   // 重開同一首；從別首換過來
    let status = "scoring", read = false, ready!: () => void;
    const wait = new Promise<void>(r => (ready = r));
    globalThis.fetch = (async (u: string) => {
      if (u.startsWith("/api/status")) return json({ jobs: [{ id: "take" + from, kind: "take", song: "A", label: "t1", status: status === "done" ? "done" : "running", progress: 0 }] });
      if (u.endsWith("/pitch")) { await wait; return json({ hop: .01, midi: [], notes: [] }); }
      if (u.endsWith("/lyrics")) return json({ lrc: "" });
      if (u.endsWith("/api/songs/A")) { read = true; return json({ id: "A", takes: [{ id: "t1", status }] }); }
      return u.endsWith("/variant") ? new Response("", { status: 500 }) : json([]);
    }) as any;
    S.song = app.song = { id: from } as any; MIC.takes = [];
    await pollJobs();
    const open = openSong("A").catch(() => {});
    while (!read) await tick();   // 讀到的是還在評分的
    status = "done"; await pollJobs(); await tick();
    ready(); await open;
    for (let i = 0; i < 5; i++) await tick();
    assert.deepEqual(MIC.takes.map((t: any) => t.status), ["done"], `從 ${from} 開 A`);
  }
  globalThis.fetch = realFetch;
}

// ---- 長歌詞換行後的逐字上色：整句當成接起來的一條，上面幾行全亮、目前這行亮到一半
{
  const { wrapClip } = await import("../src/practice/engine.ts");
  const rows = [{ left: 10, right: 110, top: 0, bottom: 30 }, { left: 30, right: 90, top: 40, bottom: 70 }];   // 寬 100＋60
  assert.equal(wrapClip(rows, 0.25), "polygon(0 -1em, 50.0px -1em, 50.0px -1em, 50.0px 30.0px, 0 30.0px)");
  assert.equal(wrapClip(rows, 0.8125), "polygon(0 -1em, 100% -1em, 100% 30.0px, 60.0px 30.0px, 60.0px calc(100% + .3em), 0 calc(100% + .3em))");
  assert.equal(wrapClip(rows, 1), "none");
}

// ---- 開歌時響度是舊的：會去問算好了沒，換上新的數字；不是舊的就不問（2.4.5）
for (const stale of [true, false]) {
  let asked = 0;
  const body = (url: string) => (url.endsWith("/pitch") ? { hop: 0.01, midi: [], notes: [] } : url.endsWith("/lyrics") ? { lrc: "", auto: false }
    : url.endsWith("/loudness") ? (asked++, { busy: false, combo_lufs: { "111": -9 } })
    : { id: "loud", title: "響度", loudness_stale: stale, combo_lufs: { "111": -20 } });
  globalThis.fetch = (async (url: string) => new Response(JSON.stringify(body(url)), { headers: { "content-type": "application/json" } })) as any;
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 2000 || ms === 700 ? (setImmediate(f), 0) : realSetTimeout(f, ms))) as any;
  S.song = null; S.playing = false;
  openSong("loud").catch(() => {});
  for (let i = 0; i < 20; i++) await tick();
  assert.equal(app.song?.id, "loud");
  assert.deepEqual([asked, app.song!.combo_lufs], stale ? [1, { "111": -9 }] : [0, { "111": -20 }]);
  globalThis.fetch = realFetch; globalThis.setTimeout = realSetTimeout;
}

// ---- 音量標準化用哪一種音軌組合（和 pipeline._combo_key 相同的案例：tests/test_mixdown.py）
{
  const { comboKey } = await import("../src/practice/engine.ts");
  app.song = { id: "vol", combo_lufs: { "100": -15, "010": -45, "001": -15.2, "110": -15, "101": -12.1, "011": -15, "111": -12 } } as any;
  const vol = S.vol, priv = S.leadPrivate;
  S.leadPrivate = false;
  for (const [lead, back, inst, want] of [[0, 1, .5, "011"], [0, 1, .45, "011"], [0, 1, .01, "011"], [0, 1, 0, "010"], [.25, .9, 1, "011"], [.45, 1, .45, "011"], [.4, .4, .4, "000"]] as const) {
    S.vol = { lead, back, inst } as any;
    assert.equal(comboKey(), want, `${lead}/${back}/${inst}`);
  }
  S.leadPrivate = true; S.vol = { lead: 1, back: 1, inst: 1 } as any;
  assert.equal(comboKey(), "011");   // 原唱只給我聽：觀眾聽不到，不算
  S.vol = vol; S.leadPrivate = priv;
}

// ---- 響度正在重算：等到算好才換上新的數字；等的期間換了歌就不寫（2.4.5）
{
  let left = 2, asked = 0;
  globalThis.setTimeout = ((f: () => void) => setImmediate(f)) as any;
  globalThis.fetch = (async (url: string) => { if (!url.endsWith("/loudness")) return new Response("{}"); asked++; return new Response(JSON.stringify(left-- > 0 ? { busy: true } : { busy: false, combo_lufs: { "111": -9 } }),
    { headers: { "content-type": "application/json" } }); }) as any;
  const song = (id: string) => { S.song = app.song = { id, combo_lufs: { "111": -20 } } as any; };
  song("a"); await waitLoudness("a");
  assert.deepEqual([asked, app.song!.combo_lufs], [3, { "111": -9 }]);
  // 正在播：聲音也要跟著換成新的音量，不能只換數字
  const bus = S.bus, vol = S.vol, normVol = S.normVol, gains: number[] = [];
  S.bus = { context: { currentTime: 0 }, gain: { cancelScheduledValues() {}, setTargetAtTime: (v: number) => gains.push(v) } } as any;
  S.vol = { lead: 1, back: 1, inst: 1 } as any; S.normVol = true;
  left = 0; S.song = app.song = { id: "a", norm_target: -16, combo_lufs: { "111": -20 } } as any;
  await waitLoudness("a");
  assert.deepEqual(gains.map(g => +g.toFixed(3)), [+(10 ** ((-16 - -9) / 20)).toFixed(3)]);
  S.bus = bus; S.vol = vol; S.normVol = normVol; asked = 3;
  left = 0; song("a"); const wait = waitLoudness("a"); song("b"); await wait;
  assert.deepEqual([asked, app.song!.combo_lufs], [3, { "111": -20 }]);
  left = 0; song("a");   // 已經問出去、回來前才換歌
  globalThis.fetch = (async () => { song("b"); return new Response('{"busy":false,"combo_lufs":{"111":-9}}', { headers: { "content-type": "application/json" } }); }) as any;
  await waitLoudness("a"); assert.deepEqual(app.song!.combo_lufs, { "111": -20 });
  globalThis.setTimeout = realSetTimeout; globalThis.fetch = realFetch;
}

console.log("引擎檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
