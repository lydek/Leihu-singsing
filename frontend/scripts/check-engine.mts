// 練唱引擎的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F2、F7、F9 測試
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
await import("./stub-dom.mts");
const outputs = { list: ["喇叭", "耳機"], fail: false };   // 假的輸出裝置；「耳機#2」是另一個也叫耳機的
const devices = Object.assign(new EventTarget(), {
  enumerateDevices: async () => {
    if (outputs.fail) throw new Error("查不到");
    return outputs.list.map(id => ({ kind: "audiooutput", deviceId: id, label: id.split("#")[0] }));
  } });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: devices } });
const { ac, setOutputs, changeVariant, fonts, frame, openSong, pause, play, playbackStep, playbackTick, S, setLeadPrivate } = await import("../src/practice/engine.ts");
const { flushLyrics, LYR_SAVING, saveLyricsSoon } = await import("../src/practice/lyricsPanel.ts");
const { LIVE, queueAtEnd, queueNext } = await import("../src/practice/live.ts");
const { LIB } = await import("../src/lib/library.ts");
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
  const el = { log: [] as string[], pause() { this.log.push("pause"); }, async play() { this.log.push("play"); }, async setSinkId(id: string) { this.log.push(id); } };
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
  setOutputs("", "耳機"); await setLeadPrivate(true, true);
  assert.equal(S.mon!.ok, true);
  setOutputs("", "耳機"); outputs.list = ["喇叭", "耳機"]; await setLeadPrivate(true, true);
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
  const c = ac() as any, node = () => ({ connect: (n: unknown) => n, stream: {}, gain: {} }), hadAudio = globalThis.Audio;
  const before = { g: c.createGain, d: c.createMediaStreamDestination, master: S.master };
  c.createGain = c.createMediaStreamDestination = node; S.master = node() as any; globalThis.Audio = function () { return el; } as any;
  S.mon = null; setOutputs("", "耳機"); outputs.list = ["喇叭"];
  await setLeadPrivate(true, true);
  assert.equal(S.mon, null);
  el.log.length = 0; outputs.list = ["喇叭", "耳機"]; devices.dispatchEvent(new Event("devicechange"));
  for (let i = 0; i < 5; i++) await tick();
  assert.deepEqual([(S.mon as any)?.ok, ...el.log], [true, "耳機", "play"]);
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

// ---- 長歌詞換行後的逐字上色：整句當成接起來的一條，上面幾行全亮、目前這行亮到一半
{
  const { wrapClip } = await import("../src/practice/engine.ts");
  const rows = [{ left: 10, right: 110, top: 0, bottom: 30 }, { left: 30, right: 90, top: 40, bottom: 70 }];   // 寬 100＋60
  assert.equal(wrapClip(rows, 0.25), "polygon(0 -1em, 50.0px -1em, 50.0px -1em, 50.0px 30.0px, 0 30.0px)");
  assert.equal(wrapClip(rows, 0.8125), "polygon(0 -1em, 100% -1em, 100% 30.0px, 60.0px 30.0px, 60.0px calc(100% + .3em), 0 calc(100% + .3em))");
  assert.equal(wrapClip(rows, 1), "none");
}

console.log("引擎檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
