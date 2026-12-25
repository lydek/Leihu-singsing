// 歌詞面板（存檔、Claude 對齊、逐句調整視窗同步）和直播歌詞同步的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F7、Codex 全面審查測試，tests/test_frontend_raf.py 的 F14 測試
import assert from "node:assert/strict";
const { toasts } = await import("./stub-dom.mts");
// lyricsPanel 載入時開的 setInterval(tpSync, 500) 不開：它會在下面的同步檢查中間多送一次，這裡都是手動呼叫 tpSync
const realSetInterval = globalThis.setInterval;
let skippedTpSync = 0;
globalThis.setInterval = ((f: () => void, ms: number) => (f.name === "tpSync" ? (skippedTpSync++, 0) : realSetInterval(f, ms))) as any;
const { align, alignLocal, applyCandidate, applyLyrState, autoShift, clearUndo, commitLines, endTap, flushLyrics, importLrcFile, LP, LYR_SAVING, onLrcInput, openTimingPopup, saveLyrics, saveLyricsSoon, showAligned, tapHit, tapping, tapStart, tpSync, UNDO, undoLyrics, useLyrics } = await import("../src/practice/lyricsPanel.ts");
globalThis.setInterval = realSetInterval;
assert.equal(skippedTpSync, 1, "lyricsPanel 改了開 tpSync 計時器的寫法：這裡認不出來，要一起改");
const { overlayLeave, overlaySync } = await import("../src/practice/overlay.ts");
const { S, seek, setLines } = await import("../src/practice/engine.ts");
const { bumpLibGen } = await import("../src/lib/library.ts");
const { app } = await import("../src/lib/state.ts");

const tick = () => new Promise(r => setImmediate(r));
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));
const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });

// ---- 同一首排著的存檔各算一次：第一次存完不能把「還在存」整個清掉（test_lyrics_save_counts_queued_saves_of_the_same_song）
{
  const puts: ((r: Response) => void)[] = [];
  globalThis.fetch = ((_u: string, o: RequestInit) => {
    assert.equal(o.method, "PUT");
    return new Promise<Response>(r => puts.push(r));
  }) as any;
  S.song = { id: "s" } as any; S.lrc = "";
  saveLyricsSoon(); flushLyrics();
  saveLyricsSoon(); flushLyrics();   // 第一次還沒回來又改了：排在後面
  S.song = { id: "x" } as any;   // 存完不重讀這首的歌詞狀態
  const counts = [LYR_SAVING.get("s")];
  await tick(); puts[0](json({})); await tick(); await tick();
  counts.push(LYR_SAVING.get("s") ?? 0);
  puts[1](json({})); await tick(); await tick();
  counts.push(LYR_SAVING.get("s") ?? 0);
  assert.deepEqual(counts, [2, 1, 0]);
}

// ---- 存歌詞 15 秒沒回應就放棄，說清楚可能沒存到（test_lyrics_save_gives_up_after_15_seconds_and_tracks_songs_being_saved）
{
  const signals: boolean[] = [], during: (number | undefined)[] = [], ms: number[] = [];
  let fail: string | null = null;
  globalThis.fetch = (async (_u: string, o: RequestInit) => {
    signals.push(o.signal instanceof AbortSignal);
    during.push(LYR_SAVING.get("s"));
    if (fail) throw Object.assign(new Error("The operation was aborted due to timeout"), { name: fail });
    return json({});
  }) as any;
  const realTimeout = AbortSignal.timeout;
  AbortSignal.timeout = (n: number) => (ms.push(n), realTimeout.call(AbortSignal, n));
  S.song = { id: "s" } as any;
  toasts.length = 0;
  saveLyricsSoon(); S.song = { id: "x" } as any; await flushLyrics();
  assert.deepEqual(toasts, ["歌詞已儲存"]);
  fail = "TimeoutError";
  S.song = { id: "s" } as any;
  toasts.length = 0;
  saveLyricsSoon(); S.song = { id: "x" } as any; await flushLyrics();
  AbortSignal.timeout = realTimeout;
  assert.deepEqual(toasts, ["歌詞存檔沒有回應，可能沒有存到"]);
  assert.deepEqual([signals, during, ms, LYR_SAVING.size], [[true, true], [1, 1], [15000, 15000], 0]);
}

// ---- Claude 對齊回來時已換歌或改用別的歌曲庫：不套用到現在的畫面，也不自動存檔
// （test_claude_align_result_is_applied_only_to_the_song_it_was_for）
for (const during of ["none", "song", "adopt", "reopened"]) {
  let puts = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { puts++; return json({}); }
    if (url === "/api/songs/a/claude/align") {
      if (during === "song") S.song = { id: "b" } as any;
      if (during === "adopt") bumpLibGen();
      if (during === "reopened") S.song = { id: "a" } as any;   // 重新開同一首（openSong 換成新的物件）：照樣套用
      return json({ lrc: "[00:01.00]第一句", usage: {} });
    }
    return json({ jobs: [] });   // pollJobs
  }) as any;
  S.song = { id: "a" } as any; S.lrc = "舊"; LP.ref = "第一句";
  toasts.length = 0;
  await align();
  await flushLyrics();
  assert.equal(LP.alignBusy, false, during);
  if (during === "none" || during === "reopened") {
    assert.equal(S.lrc.trim(), "[00:01.00]第一句", during);
    assert.equal(puts, 1, during);
  } else {
    assert.equal(S.lrc, "舊", during);
    assert.equal(puts, 0, during);
    assert.equal(toasts.length, 1, during);
  }
}

// ---- 本機對齊：等待中換歌或改用別的歌曲庫，結果不套用到現在的畫面、不自動存檔，進度和錯誤也不寫到別首的畫面；
// 讀歌詞狀態回來時已換庫，不套用舊庫那首的辨識結果
// （test_local_align_applies_only_to_the_same_song_and_library、test_reload_lyr_state_skips_after_library_swap）
for (const during of ["none", "wait", "reload", "reload-adopt", "get", "adopt"]) {
  let puts = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { puts++; return json({}); }
    if (url === "/api/songs/a/align/local") return json({ job: "j" });
    if (url === "/api/jobs/j") {
      if (during === "wait") S.song = { id: "b" } as any;
      return json({ status: "done", step: "對齊歌聲中" });
    }
    if (url === "/api/songs/a/lyrics") {
      if (during === "reload") S.song = { id: "b" } as any;
      if (during === "reload-adopt") bumpLibGen();
      return json({ lrc: "[00:01.00]第一句", auto: "新的辨識結果" });
    }
    if (url === "/api/songs/a") {
      if (during === "get") S.song = { id: "b" } as any;
      if (during === "adopt") bumpLibGen();
      return json({ align_ratio: 0.9 });
    }
    return json({ jobs: [] });   // pollJobs
  }) as any;
  S.song = { id: "a" } as any; S.lrc = "舊"; S.autoLrc = "舊的辨識結果"; LP.ref = "第一句"; LP.alignState = "";
  await alignLocal();
  await flushLyrics(); await tick();   // 存完會重讀這首的歌詞狀態：等它回來，不要拖到下一輪
  assert.equal(LP.alignBusy, false, during);
  assert.equal(LP.alignDone, during === "none", during);   // 沒套用結果就不放「逐字微調」按鈕
  if (during === "none") {
    assert.deepEqual([S.lrc.trim(), puts, S.autoLrc], ["[00:01.00]第一句", 1, "新的辨識結果"]);
    assert.match(LP.alignState, /^對齊完成，已儲存，對到 90% 的字/);
  } else {
    assert.deepEqual([S.lrc, puts], ["舊", 0], during);
    // 讀完歌詞狀態才換的（get、adopt）：歌詞狀態是同一首、同一個庫的，照樣套用
    assert.equal(S.autoLrc, during === "get" || during === "adopt" ? "新的辨識結果" : "舊的辨識結果", during);
    assert.equal(LP.alignState, during === "wait" ? "本機對齊中…" : "對齊歌聲中", during);   // 換了之後的進度不寫上去
  }
}

// ---- 逐句調整視窗、直播歌詞的同步請求：伺服器卡住時 5 秒逾時，busy 清掉之後照常再送
// （test_overlay_and_timing_sync_requests_time_out、test_sync_requests_still_send_without_abortsignal_timeout）
let NOW = 0;
Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => (NOW += 10000) } });
const sent: [string, boolean][] = [];
let stuck = true;
globalThis.fetch = ((url: string, o: RequestInit = {}) => {
  if (url.startsWith("/api/timing/cmds")) return new Promise(() => {});   // 調整視窗的指令輪詢：這裡用不到
  sent.push([url, o.signal === undefined]);
  if (!stuck) return Promise.resolve(json({}));
  return new Promise((_, rej) => o.signal?.addEventListener("abort", () => rej(o.signal!.reason)));   // 伺服器卡住：永遠不回
}) as any;
globalThis.open = (() => ({ focus() {} })) as any;
app.view = "practice";
S.song = { id: "s", title: "t", artist: "" } as any; S.playing = false; S.lines = [];
await openTimingPopup();   // 有調整視窗，tpSync 才會送
{
  const ms: number[] = [];
  const realTimeout = AbortSignal.timeout;
  AbortSignal.timeout = (n: number) => { ms.push(n); const c = new AbortController(); setTimeout(() => c.abort(new Error("逾時")), 5); return c.signal; };
  tpSync(); overlaySync();
  await sleep(50);
  tpSync(); overlaySync();
  AbortSignal.timeout = realTimeout;
  assert.deepEqual(ms.slice(0, 2), [5000, 5000]);
  assert.deepEqual(sent.map(s => s[0]), ["/api/timing/state", "/api/overlay", "/api/timing/state", "/api/overlay"]);
}
// 很舊的瀏覽器沒有 AbortSignal.timeout：照樣送，busy 也不會卡住
{
  const realTimeout = AbortSignal.timeout;
  delete (AbortSignal as any).timeout;
  await sleep(50);   // 上面最後一輪逾時、busy 清掉
  stuck = false; sent.length = 0;
  tpSync(); overlaySync();
  await sleep(10);
  tpSync(); overlaySync();
  AbortSignal.timeout = realTimeout;
  assert.deepEqual(sent, [["/api/timing/state", true], ["/api/overlay", true], ["/api/timing/state", true], ["/api/overlay", true]]);
}

// ---- 直播歌詞：哪些算使用者有動作（beat:false，會接手別的視窗的直播歌詞），哪些只是定時同步（beat:true）；要求補送時馬上帶歌詞
{
  const posts: Record<string, any>[] = [];
  let reply: Record<string, unknown> = {};
  globalThis.fetch = (async (_u: string, o: RequestInit) => { posts.push(JSON.parse(String(o.body))); const r = reply; reply = {}; return json(r); }) as any;
  const next = async () => { posts.length = 0; overlaySync(); await sleep(10); return posts.map(p => p.beat); };   // 這裡的時鐘每次跳 10 秒：每一次都到了該同步的時間
  globalThis.AudioContext = class { currentTime = 0; } as any;   // 播放時間不動，performance 照跳：等於播放位置每次都往回跳
  await sleep(10);   // 上面最後一次同步的 busy 清掉
  S.dur = 100; S.t = 1;
  S.lines = [{ t: 1, end: 4, text: "你，我", chars: [{ c: "你", t: 1.5 }, { c: "，", t: 1 }, { c: "我", t: 3 }] }] as any;
  S.song = { id: "s2", title: "t", artist: "" } as any;
  assert.deepEqual(await next(), [false]);   // 開歌
  assert.deepEqual([posts[0].lines[0].c, posts[0].lines[0].u], [[1.5, 3], ["你", "我"]]);   // 標點不送：跟著前一個字上色
  assert.deepEqual(await next(), [true]);
  assert.equal("lines" in posts[0], false);
  seek(50); assert.deepEqual(await next(), [false]);
  assert.deepEqual(await next(), [true]);
  S.playing = true; assert.deepEqual(await next(), [false]);
  S.t = 2; assert.deepEqual(await next(), [true]);   // 循環跳回 A 點：位置跳了，但不是使用者動作
  S.playing = false; assert.deepEqual(await next(), [false]);
  reply = { need_lines: true };
  assert.deepEqual(await next(), [true, true]);   // 要求補送：同一輪馬上再送；定時同步的補送還是定時同步，不搶別的視窗
  assert.equal(posts[1].lines.length, 1);
  reply = { need_lines: true };
  seek(60); assert.deepEqual(await next(), [false, false]);   // 使用者動作的補送照樣算動作
  reply = { need_lines: true }; posts.length = 0;
  overlaySync(); seek(70); await sleep(10);
  assert.deepEqual(posts.map(p => p.beat), [true, false]);   // 等回應時跳轉：補送算動作
  assert.deepEqual(await next(), [true]);
  // 使用者動作那一筆沒送到：下一次定時同步補上，照樣算動作（不然別的視窗正在播時永遠換不過去），也不會每一幀重試
  const ok = globalThis.fetch, down = (async () => new Response("", { status: 503 })) as any;
  globalThis.fetch = down;
  seek(80); await next();
  globalThis.fetch = ok;
  NOW -= 10000; assert.deepEqual(await next(), []);
  assert.deepEqual(await next(), [false]);
  assert.equal(posts[0].lines.length, 1);
  assert.deepEqual(await next(), [true]);
  globalThis.fetch = down;
  seek(90); await next(); await next();   // 連續兩次沒送到：恢復後還是算動作
  globalThis.fetch = ok;
  assert.deepEqual(await next(), [false]);
  assert.deepEqual(await next(), [true]);
  globalThis.fetch = down;
  await next();   // 定時同步沒送到：恢復後還是定時同步，沒人操作的視窗不搶
  globalThis.fetch = ok;
  assert.deepEqual(await next(), [true]);
  const beacons: any[] = [];
  Object.defineProperty(globalThis.navigator, "sendBeacon", { configurable: true, value: (_u: string, b: Blob) => beacons.push(b) });
  reply = { need_lines: true }; posts.length = 0;
  overlaySync(); overlayLeave(); overlayLeave(); await sleep(10);
  assert.equal(posts.length, 1);   // 離開後才收到補送要求：不補，不然剛清掉的歌又回來
  assert.deepEqual(beacons.length, 1);   // 已經清過就不再送
  assert.deepEqual(JSON.parse(await beacons[0].text()), { sid: null, win: posts[0].win });
}

// ---- 存檔結果：存到 true、失敗 false，「說明」和換歌曲庫靠它決定要不要留在這頁（sub agent 審查）
{
  S.song = { id: "s" } as any; S.lrc = "a";
  globalThis.fetch = (async () => new Response(JSON.stringify({ error: "壞了" }), { status: 500, headers: { "content-type": "application/json" } })) as any;
  saveLyricsSoon();
  assert.equal(await flushLyrics(), false);
  assert.equal(await flushLyrics(), true);   // 沒有排著的：不卡在上一次的失敗
  globalThis.fetch = (async () => json({ ok: true })) as any;
  saveLyricsSoon();
  assert.equal(await flushLyrics(), true);
}

// ---- 匯入歌詞檔：讀檔途中換了歌，不能匯入到新開的那首（全專案 Codex 審查）
{
  const sent: string[] = [];
  globalThis.fetch = ((u: string) => { sent.push(u); return Promise.resolve(json({ lrc: "", how: "" })); }) as any;
  let release!: (b: ArrayBuffer) => void;
  const f = { size: 20, name: "a.lrc", arrayBuffer: () => new Promise<ArrayBuffer>(r => (release = r)) } as any;
  S.song = { id: "a" } as any;
  const p = importLrcFile(f);
  S.song = { id: "b" } as any;
  release(new TextEncoder().encode("[00:01.00]x").buffer as ArrayBuffer);
  await p;
  assert.deepEqual(sent.filter(u => u.includes("/lyrics/import")), []);
}

// ---- fork：匯入、套用後改過字，再按「本機對齊」要送改過的字；復原也跟著回來；自己貼的不動
{
  const sent: string[] = [], one = "[00:01.00]第一句\n[00:02.00]第二句";
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (url.endsWith("/align/local")) { sent.push(JSON.parse(o.body as string).text); return new Response("{}", { status: 500 }); }
    if (url.endsWith("/jobs/j")) return json({ status: "running" });
    return json(url.endsWith("/lyrics/import") ? { lrc: one, how: "x" } : url.endsWith("/lyrics/apply") ? { lrc: one, job: "j" } : { jobs: [] });
  }) as any;
  for (const load of [() => importLrcFile(new File(["第一句\n第二句"], "a.txt")), () => applyCandidate({ track: "A", plain: "[副歌]\n第一句\n第二句" } as any)]) {
    S.song = { id: "ref" } as any; S.lrc = "[00:01.00]舊的"; setLines(S.lrc); clearUndo(); LP.ref = "舊的";
    await load();
    S.lines[1].text = "改過的"; commitLines(true);
    await alignLocal();
    onLrcInput("[00:01.00]第一句\n[00:02.00]再改"); await alignLocal();
    undoLyrics(); await alignLocal();
    undoLyrics(); await alignLocal();
    LP.ref = "自己貼的"; S.lines[0].text = "又改"; commitLines(true); await alignLocal();
  }
  const want = ["第一句\n改過的", "第一句\n再改", "第一句\n第二句", "舊的", "自己貼的"];
  assert.deepEqual(sent, [...want, ...want]);
  // 對齊過之後（空白收成一個半形、方括號不見）再改字：一樣要送改過的字
  S.lrc = "[00:01.00]粗略"; setLines(S.lrc); clearUndo(); LP.ref = "[副歌]\n我說　你想\n錯字";
  sent.length = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (url.endsWith("/align/local")) { sent.push(JSON.parse(o.body as string).text); return json({ job: "k" }); }
    if (url.endsWith("/jobs/k")) return json({ status: "done" });
    return json(url.endsWith("/lyrics") && !o.method ? { lrc: "[00:01.00]<00:01.00>我<00:01.20>說 <00:02.00>你<00:02.20>想\n[00:03.00]<00:03.00>錯<00:03.50>字" } : { jobs: [] });
  }) as any;
  await alignLocal();
  onLrcInput(S.lrc.replace("錯", "改"));
  await alignLocal();
  assert.deepEqual(sent, ["[副歌]\n我說　你想\n錯字", "我說 你想\n改字"]);
  await flushLyrics();
  // 切換歌詞來源：框裡跟著換；自己貼的不動
  globalThis.fetch = (async (url: string) => json(url.endsWith("/lyrics/use") ? { lrc: "[00:01.00]線上" } : { jobs: [] })) as any;
  for (const [ref, want] of [["辨識", "線上"], ["自己貼的", "自己貼的"]]) {
    S.lrc = "[00:01.00]辨識"; setLines(S.lrc); LP.ref = ref;
    await useLyrics("online");
    assert.equal(LP.ref, want);
  }
  // 套用有時間的歌詞：框裡是實際套用的，不是網站另外給的純文字；復原也跟著回來
  globalThis.fetch = (async (url: string) => json(url.endsWith("/lyrics/apply") ? { lrc: "[00:01.00]第一句", how: "x" } : { jobs: [] })) as any;
  S.lrc = "[00:01.00]舊的"; setLines(S.lrc); clearUndo(); LP.ref = "舊的";
  await applyCandidate({ track: "A", plain: "製作統籌：某\n[Chorus]\n第一句", synced: "[00:01.00]第一句" } as any);
  assert.equal(LP.ref, "第一句");
  undoLyrics();
  assert.equal(LP.ref, "舊的");
  await flushLyrics();
  // 自己貼的字被匯入、套用的換掉：復原後要回來，不能留著放棄的那一份
  globalThis.fetch = (async (url: string) => json(/\/lyrics\/(apply|import)$/.test(url) ? { lrc: "[00:01.00]別版", how: "x" } : { jobs: [] })) as any;
  for (const load of [() => importLrcFile(new File(["別版"], "a.txt")), () => applyCandidate({ track: "A" } as any)]) {
    S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); LP.ref = "自己貼的";
    await load();
    assert.equal(LP.ref, "別版");
    undoLyrics();
    assert.deepEqual([S.lrc, LP.ref], ["[00:01.00]原本", "自己貼的"]);
    await flushLyrics();
  }
  // 套用的和目前的歌詞一樣、接著又改字：自己貼的那份還是退得回來
  globalThis.fetch = (async (url: string) => json(url.endsWith("/lyrics/apply") ? { lrc: "[00:01.00]原本", how: "x" } : { jobs: [] })) as any;
  S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); LP.ref = "自己貼的";
  await applyCandidate({ track: "A" } as any);
  S.lines[0].text = "改過"; commitLines(true);
  undoLyrics(); undoLyrics();
  assert.deepEqual([S.lrc, LP.ref], ["[00:01.00]原本", "自己貼的"]);
  await flushLyrics();
  // 自動對齊把全形空白收成半形：復原後再改字，框裡照樣跟著改
  {
    const old = "[00:01.00]我說　你想", got = "[00:01.00]<00:01.00>我<00:01.20>說 <00:02.00>你<00:02.20>想";
    globalThis.fetch = (async (url: string) => json(url.endsWith("/jobs/auto") ? { status: "done" } : url.endsWith("/lyrics/apply") ? { lrc: old, job: "auto" }
      : url.endsWith("/lyrics") ? { lrc: got } : { jobs: [] })) as any;
    S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); LP.ref = "原本";
    await applyCandidate({ track: "A" } as any);
    for (let i = 0; i < 100 && S.lrc !== got; i++) await sleep(10);
    assert.deepEqual([S.lrc, LP.ref], [got, "我說 你想"]);
    undoLyrics();
    assert.deepEqual([S.lrc, LP.ref], [old, "我說　你想"]);
    onLrcInput("[00:01.00]改過"); assert.equal(LP.ref, "改過");
    await flushLyrics();
  }
  // 中間有沒時間的句子：調時間之後順序不變
  S.lrc = "開頭\n[00:01.00]一\n二\n二之二\n[00:03.00]三"; setLines(S.lrc); LP.ref = "開頭\n一\n二\n二之二\n三";
  S.lines[1].t += 0.1; commitLines(false);
  assert.equal(S.lrc, "開頭\n[00:01.00]一\n二\n二之二\n[00:03.10]三\n");
  assert.equal(LP.ref, "開頭\n一\n二\n二之二\n三");
  // 一行好幾個時間的副歌，後面沒有時間的句子跟第一次：存檔和框裡的順序一樣，和後端也一樣
  S.lrc = "[00:10.00][01:00.00]副歌\n補一句\n[00:20.00]主歌"; setLines(S.lrc); LP.ref = "副歌\n補一句\n主歌\n副歌";
  for (let i = 0; i < 2; i++) {
    S.lines[1].t += 0.1; commitLines(false);
    assert.equal(S.lrc, `[00:10.00]副歌\n補一句\n[00:20.${i + 1}0]主歌\n[01:00.00]副歌\n`);
    assert.equal(LP.ref, "副歌\n補一句\n主歌\n副歌");
  }
  // 自己貼的正確歌詞拿去對齊、再復原：貼的還在，可以再對齊一次
  S.lrc = "[00:01.00]粗略"; setLines(S.lrc); clearUndo(); LP.ref = "正確";
  globalThis.fetch = (async (url: string) => json(url.endsWith("/claude/align") ? { lrc: "[00:01.00]正確", usage: {} } : { jobs: [] })) as any;
  await align();
  undoLyrics();
  assert.deepEqual([S.lrc, LP.ref], ["[00:01.00]粗略", "正確"]);
  await flushLyrics();
}

// ---- fork：自動校正等待期間歌詞換過了（自動對齊剛好做完）：舊的位移不能套上去
{
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", aligned = old.replaceAll("[00:0", "[00:1"), puts: string[] = [];
  let answer!: (r: Response) => void;
  globalThis.fetch = ((url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(url);
    return url.endsWith("/autoshift") ? new Promise<Response>(r => (answer = r)) : Promise.resolve(json({}));
  }) as any;
  for (const [now, want] of [[aligned, aligned], [old, "[00:06.00]一\n[00:07.00]二\n[00:08.00]三\n"]]) {
    S.song = { id: "shift" } as any; S.lrc = old; setLines(old);
    const p = autoShift();
    for (let i = 0; i < 5; i++) await tick();
    if (now !== old) { S.lrc = now; setLines(now); }
    answer(json({ offset: 5, scale: 1 }));
    await p; await flushLyrics();
    assert.equal(S.lrc, want);
    assert.equal(puts.length, now === old ? 1 : 0);
  }
}

// ---- 線上歌詞連選兩版：前一版還在套用時不送第二版，不然慢回來的舊版會蓋掉後選的（全專案 Codex 審查）
{
  const answers: ((r: Response) => void)[] = [];
  globalThis.fetch = ((u: string) => (u.endsWith("/lyrics/apply") ? new Promise<Response>(r => answers.push(r)) : Promise.resolve(json({})))) as any;
  S.song = { id: "a" } as any;
  const first = applyCandidate({ track: "A", plain: "a" } as any);
  for (let i = 0; i < 5; i++) await tick();
  await applyCandidate({ track: "B", plain: "b" } as any);
  assert.equal(answers.length, 1);   // 第二版沒有送出
  answers[0](json({ lrc: "[00:01.00]a\n", how: "x" }));
  await first;
  const again = applyCandidate({ track: "B", plain: "b" } as any);   // 套用完可以再選
  for (let i = 0; i < 5; i++) await tick();
  assert.equal(answers.length, 2);
  answers[1](json({ lrc: "[00:01.00]b\n", how: "x" }));
  await again;
}

// ---- 2.4.3：對齊完不改顯示方式，旋律區提示「自動對齊完成」，Claude 的說明接在狀態後面
{
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") return json({});
    if (url === "/api/songs/a/claude/align") return json({ lrc: "[00:01.00]第一句", usage: {}, note: "第 2 句沒有唱。" });
    return json({ jobs: [] });
  }) as any;
  S.song = { id: "a" } as any; LP.ref = "第一句"; S.showLyr = false;
  await align();
  assert.equal(S.showLyr, false);
  assert.equal(LP.notice, "自動對齊完成");
  assert.match(LP.alignState, /第 2 句沒有唱。 可以打開/);
  assert.equal(LP.alignDone, true);
  await flushLyrics();
  // fork：換成別份歌詞後，對齊的訊息和按鈕收掉；正在對齊時的進度不動
  globalThis.fetch = (async (url: string) => json(url.endsWith("/lyrics") ? {} : { lrc: "[00:01.00]別份", how: "x" })) as any;
  for (const swap of [() => useLyrics("auto"), () => importLrcFile(new File(["[00:01.00]別份"], "a.lrc")), () => applyCandidate({ track: "A", plain: "a" } as any)]) {
    LP.alignDone = true; LP.alignState = "對齊完成"; S.lrc = "[00:01.00]第一句";
    await swap();
    assert.deepEqual([S.lrc, LP.alignDone, LP.alignState], ["[00:01.00]別份", false, ""]);
  }
  LP.alignBusy = true; LP.alignState = "本機對齊中…";
  await useLyrics("auto");
  assert.equal(LP.alignState, "本機對齊中…");
  LP.alignBusy = false;
}

// ---- 2.4.3：本機對齊用強制對齊時，狀態說幾句沒把握；用舊方法時說對到幾 %
// ---- fork：退回對齊那一步時，連同伺服器的「需檢查」清單一起清掉；退回對齊之後的調整時不清
for (const [meta, want] of [
  [{ align_method: "mms", align_check: 2 }, "對齊完成，已儲存。有 2 句沒把握：打開「逐字微調」按 N 一句一句檢查"],
  [{ align_method: "mms" }, "對齊完成，已儲存。有幾句沒把握，但需檢查清單沒有存到；再按一次本機對齊就會有"],
  [{ align_method: "mms", align_check: 0 }, "對齊完成，已儲存。每句都有把握"],
  [{ align_method: "words", align_ratio: 0.876 }, "對齊完成，已儲存，對到 88% 的字。可以打開「調整歌詞」微調"],
] as [any, string][]) {
  const puts: any[] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { puts.push(JSON.parse(o.body as string)); return json({}); }
    if (url.endsWith("/align/local")) return json({ job: "j1" });
    if (url.startsWith("/api/jobs/j1")) return json({ id: "j1", status: "done" });
    if (url.startsWith("/api/status")) return json({ jobs: [{ id: "j1", status: "done" }] });
    if (url === "/api/songs/a/lyrics") return json({ lrc: "[00:02.00]第一句", source: "aligned" });
    if (url === "/api/songs/a") return json({ id: "a", ...meta });
    return json({});
  }) as any;
  S.song = { id: "a" } as any; S.lrc = "[00:01.00]第一句"; setLines(S.lrc); LP.ref = "第一句";
  await alignLocal();
  assert.equal(LP.alignState, want);
  await flushLyrics();
  S.lines[0].t = 5; commitLines(true);   // 對齊之後自己又調了一次
  undoLyrics(); await flushLyrics();
  assert.equal(LP.alignDone, true);   // 只退回對齊之後的調整：結果還算數
  undoLyrics();
  assert.deepEqual([LP.alignDone, LP.alignState], [false, ""]);
  saveLyricsSoon();   // 還沒送出又排了一次存檔：清除不能漏掉
  await flushLyrics();
  assert.deepEqual(puts.slice(-2).map(p => p.clear_check), [undefined, true]);
  assert.match(puts.at(-1).lrc, /00:01\.00/);
}

// ---- fork：Claude 對齊途中換歌，失敗的訊息用提示說是哪一首，不寫進現在這首的面板
{
  let fail!: () => void;
  globalThis.fetch = ((url: string) => url.endsWith("/claude/align")
    ? new Promise<Response>(r => (fail = () => r(new Response(JSON.stringify({ error: "額度不足" }), { status: 400, headers: { "content-type": "application/json" } }))))
    : Promise.resolve(json({}))) as any;
  S.song = { id: "a", title: "甲歌" } as any; LP.ref = "第一句";
  const p = align();
  for (let i = 0; i < 5; i++) await tick();
  S.song = { id: "b", title: "乙歌" } as any; LP.alignState = "乙歌的狀態";
  fail(); await p;
  assert.equal(LP.alignState, "乙歌的狀態");
  assert.equal(toasts.at(-1), "「甲歌」對齊失敗：額度不足");
  S.song = { id: "a", title: "甲歌" } as any;
  LP.alignDone = true;   // 上一次對齊成功過
  const q = align();
  for (let i = 0; i < 5; i++) await tick();
  fail(); await q;
  assert.equal(LP.alignState, "額度不足");   // 沒換歌：照舊寫在面板
  assert.equal(LP.alignDone, false);   // 上一次對齊成功留下的按鈕也要收掉
}

// ---- 打點打到一半套用別版歌詞：打點結束，再按不會用舊歌詞蓋回來；復原回到打點前，不是打一半的
{
  const old = "[00:01.00]舊一\n[00:02.00]舊二", next = "[00:03.00]新一\n[00:04.00]新二";
  globalThis.fetch = (async (url: string) => json(url.endsWith("/lyrics/apply") ? { lrc: next, how: "" } : {})) as any;
  S.song = { id: "tap" } as any; S.lrc = old; setLines(old);
  tapStart(); tapHit();
  assert.ok(tapping());
  await applyCandidate({ track: "新" });
  assert.equal(tapping(), false);
  tapHit();
  assert.equal(S.lrc, next);
  undoLyrics();
  assert.equal(S.lrc, old);
  await flushLyrics();
}

// ---- 切換歌詞來源：復原點是另一份歌詞的，留著的話按「復原」會把辨識結果存進線上歌詞那一份（review-hub 審查）
{
  const puts: string[] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string).lrc);
    return json(url.endsWith("/lyrics/use") ? { lrc: "[00:03.00]線上版" } : {});
  }) as any;
  S.song = { id: "src" } as any; S.lrc = "[00:01.00]辨識版"; setLines(S.lrc); clearUndo();
  S.lines[0].t = 2; commitLines(true);
  assert.equal(UNDO.n, 1);
  await useLyrics("online");
  puts.length = 0;
  undoLyrics(); await flushLyrics();
  assert.deepEqual([UNDO.n, S.lrc, puts], [0, "[00:03.00]線上版", []]);
}

// ---- 打點打到一半存過檔再取消：伺服器也要還原；沒存過就不多存（review-hub 審查）
{
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", puts: string[] = [];
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => { if (o.method === "PUT") puts.push(JSON.parse(o.body as string).lrc); return json({}); }) as any;
  globalThis.confirm = () => false;
  const mid: Record<string, () => unknown> = {
    save: () => saveLyrics(),
    nudge: async () => { S.lines[0].t += 0.1; commitLines(true); await flushLyrics(); },
    none: () => {},
  };
  for (const [name, act] of Object.entries(mid)) {
    S.song = { id: "tap2" } as any; S.lrc = old; setLines(old); clearUndo(); puts.length = 0;
    tapStart(); tapHit();
    await act();
    endTap(); await flushLyrics();
    assert.deepEqual([S.lrc, UNDO.n, puts.at(-1)], [old, 0, name === "none" ? undefined : old], name);
  }
  // 一下都還沒打就結束：打點中另外做的調整已經存了，畫面不能退回去
  S.lrc = old; setLines(old);
  tapStart(); await mid.nudge(); endTap(); await flushLyrics();
  assert.equal(S.lrc, puts.at(-1));
  assert.notEqual(S.lrc, old);
}

// ---- 自動對齊做完時歌詞還在存（送出了、伺服器還沒回）：先不換，存完再換，不然讀回來的可能是存到一半的
{
  const old = "[00:01.00]第一句", gets: string[] = [];
  globalThis.fetch = (async (url: string) => { gets.push(url); return json(url.endsWith("/lyrics") ? { lrc: "[00:02.00]第一句" } : {}); }) as any;
  S.song = { id: "a" } as any; S.lrc = old; setLines(old); applyLyrState({ lrc: old });
  LYR_SAVING.set("a", 1);
  await showAligned("saving");
  assert.deepEqual([gets, S.lrc], [[], old]);
  LYR_SAVING.delete("a");
  await showAligned("saving");
  assert.equal(S.lrc, "[00:02.00]第一句");
}

console.log("歌詞面板檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
