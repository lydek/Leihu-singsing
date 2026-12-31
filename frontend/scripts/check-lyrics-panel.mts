// 歌詞面板（存檔、Claude 對齊）和直播歌詞同步的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F7、Codex 全面審查測試，tests/test_frontend_raf.py 的 F14 測試
import assert from "node:assert/strict";
import { computed } from "vue";
const { toasts } = await import("./stub-dom.mts");
const { keepRef, resetPanel, charAdjust, align, alignLocal, applyCandidate, applyLyrState, autoShift, clearUndo, commitLines, copyLost, endTap, flushLyrics, importLrcFile, LP, LYR_SAVING, lyricsAtRisk, onLrcInput, saveLyrics, saveLyricsSoon, pushUndo, redoLyrics, sendCheck, setLyrLang, showAligned, tapHit, tapping, tapStart, UNDO, undoLyrics, useLyrics, unsavedLyrics } = await import("../src/practice/lyricsPanel.ts");
const { KS } = await import("../src/practice/kana.ts");
const { overlayLeave, overlaySync } = await import("../src/practice/overlay.ts");
const { openSong, S, seek, setLines } = await import("../src/practice/engine.ts");
const { bumpLibGen, LIB } = await import("../src/lib/library.ts");
const { JOBS } = await import("../src/lib/jobs.ts");
const { app } = await import("../src/lib/state.ts");

const tick = () => new Promise(r => setImmediate(r));
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));
const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });
/* 同 put_lyrics：帶著的 expect 裡沒有伺服器現在的內容，就是別的視窗又改過，回 409 */
const conflict = (o: RequestInit, server: string) => {
  const { expect } = JSON.parse(o.body as string);
  return expect && !expect.includes(server) ? new Response(JSON.stringify({ error: "別的視窗剛改過這首歌詞" }), { status: 409, headers: { "content-type": "application/json" } }) : null;
};

// ---- 同一首排著的存檔各算一次：第一次存完不能把「還在存」整個清掉（test_lyrics_save_counts_queued_saves_of_the_same_song）
{
  const puts: ((r: Response) => void)[] = [];
  globalThis.fetch = ((_u: string, o: RequestInit) => {
    assert.equal(o.method, "PUT");
    return new Promise<Response>(r => puts.push(r));
  }) as any;
  S.song = { id: "s" } as any; S.lrc = "";
  saveLyricsSoon(); flushLyrics(); await tick();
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
  fail = null; assert.equal(await flushLyrics(), true);   // 沒存到的還留著：再送一次就存好
}

// ---- Claude 對齊回來時已換歌或改用別的歌曲庫：不套用到現在的畫面。套用了也不再存一次：伺服器已經存好，再存來源會變成「手動編輯」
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
  } else {
    assert.equal(S.lrc, "舊", during);
    assert.equal(toasts.length, 1, during);
  }
  assert.equal(puts, 0, during);
}

// ---- 本機對齊：等待中換歌或改用別的歌曲庫，結果不套用到現在的畫面，進度和錯誤也不寫到別首的畫面；套用了也不再存一次；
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
      return json({ lrc: "[00:01.00]第一句", auto: "新的辨識結果", source: "aligned" });
    }
    if (url === "/api/songs/a") {
      if (during === "get") S.song = { id: "b" } as any;
      if (during === "adopt") bumpLibGen();
      return json({ align_ratio: 0.9 });
    }
    return json({ jobs: [] });   // pollJobs
  }) as any;
  S.song = { id: "a", title: "甲" } as any; S.lrc = "舊"; S.autoLrc = "舊的辨識結果"; LP.ref = "第一句"; LP.alignState = ""; toasts.length = 0;
  await alignLocal();
  assert.deepEqual(toasts, during === "none" ? [] : ["「甲」對齊完成，已儲存"], during);   // 換了歌：說是哪一首做完了
  await flushLyrics(); await tick();   // 存完會重讀這首的歌詞狀態：等它回來，不要拖到下一輪
  assert.equal(LP.alignBusy, false, during);
  assert.equal(LP.alignDone, during === "none", during);   // 沒套用結果就不放「逐字微調」按鈕
  if (during === "none") {
    assert.deepEqual([S.lrc.trim(), puts, S.autoLrc], ["[00:01.00]第一句", 0, "新的辨識結果"]);
    assert.match(LP.alignState, /^對齊完成，已儲存，對到 90% 的字/);
  } else {
    assert.deepEqual([S.lrc, puts], ["舊", 0], during);
    // 讀完歌詞狀態才換的（get、adopt）：歌詞狀態是同一首、同一個庫的，照樣套用
    assert.equal(S.autoLrc, during === "get" || during === "adopt" ? "新的辨識結果" : "舊的辨識結果", during);
    assert.equal(LP.alignState, during === "wait" ? "本機對齊中…" : "對齊歌聲中", during);   // 換了之後的進度不寫上去
  }
}

// ---- 本機對齊做完、換上之前讀歌曲資料失敗一次：下一次輪詢照樣換上，不能停在舊的時間卻說已經對齊過
{
  let broken = true;
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/a/align/local") return json({ job: "late" });
    if (url === "/api/jobs/late") return json({ status: "done", step: "" });
    if (url === "/api/songs/a/lyrics") return json({ lrc: "[00:01.00]第一句", source: "aligned" });
    if (url === "/api/songs/a") return broken ? new Response("{}", { status: 500 }) : json({ align_method: "mms", align_check: 0 });
    return json({ jobs: [] });
  }) as any;
  S.song = { id: "a", title: "甲" } as any; S.lrc = "[00:09.00]第一句";
  applyLyrState({ lrc: S.lrc, source: "online" }); LP.ref = "第一句";
  await alignLocal();
  assert.equal(S.lrc, "[00:09.00]第一句");
  broken = false; await showAligned("late");
  assert.equal(S.lrc.trim(), "[00:01.00]第一句");
  assert.match(LP.alignState, /^對齊完成/);
}

// ---- 本機對齊的途中換了歌：失敗、取消要說是哪一首，不寫進別首的面板
for (const [status, want] of [["error", "「甲」對齊失敗：壞了"], ["cancelled", "「甲」的對齊已取消"]]) {
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/a/align/local") return json({ job: "j" });
    if (url !== "/api/jobs/j") return json({ jobs: [] });
    S.song = { id: "b" } as any; LP.alignState = "";
    return json({ status, error: "壞了", step: "" });
  }) as any;
  S.song = { id: "a", title: "甲" } as any; S.lrc = "舊"; LP.ref = "第一句"; toasts.length = 0;
  await alignLocal();
  assert.deepEqual([toasts, LP.alignState, LP.alignBusy], [[want], "", false]);
}

// ---- 換了歌、那首的歌詞又改過：沒有換上，也要說
{
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/a/align/local") return json({ job: "j" });
    if (url !== "/api/jobs/j") return json({ jobs: [] });
    S.song = { id: "b" } as any;
    return json({ status: "done", skipped: true, step: "" });
  }) as any;
  S.song = { id: "a", title: "甲" } as any; S.lrc = "舊"; LP.ref = "第一句"; toasts.length = 0;
  await alignLocal();
  assert.deepEqual(toasts, ["「甲」對齊完成，但等待期間歌詞改過，沒有換上；要換的話按「改用對齊結果」（在那首的「換歌詞」）"]);
}

// ---- 貼在「貼上正確歌詞」框裡、還沒對齊的字：換歌再回來還在；換了歌曲庫的不算，對齊好了、清空了就不留
{
  globalThis.fetch = (async () => json({ results: [] })) as any;
  const go = (id: string, lrc: string) => { keepRef(); S.song = { id } as any; S.lrc = lrc; resetPanel(id, lrc); return LP.ref; };
  assert.equal(go("a", "[00:01.00]舊的"), "舊的");
  LP.ref = "我貼的\n第二句";
  assert.equal(go("b", "[00:01.00]乙"), "乙");
  assert.equal(LP.alignState, "");
  assert.equal(go("a", "[00:01.00]舊的"), "我貼的\n第二句");
  assert.match(LP.alignState, /還沒對齊/);
  go("b", "[00:01.00]乙");
  assert.equal(go("a", "[00:01.00]我貼的\n[00:02.00]第 二句"), "我貼的\n第 二句");   // 換歌後對齊好了：用對齊出來的
  assert.equal(LP.alignState, "");
  go("b", "[00:01.00]乙"); go("a", "[00:01.00]nowhere"); LP.ref = "now here"; go("b", "[00:01.00]乙");   // 英文只改了分詞：也算改過
  assert.equal(go("a", "[00:01.00]nowhere"), "now here");
  go("b", "[00:01.00]乙"); assert.equal(go("a", "[00:01.00]now  here"), "now  here"); assert.equal(LP.alignState, "");
  go("b", "[00:01.00]乙"); go("a", "[00:01.00]今天\n[00:02.00]天氣很好"); LP.ref = "今天天氣\n\n很好"; go("b", "[00:01.00]乙");
  assert.equal(go("a", "[00:01.00]今天\n[00:02.00]天氣很好"), "今天天氣\n\n很好");   // 只改了怎麼分行，也是自己改的
  go("b", "[00:01.00]乙"); assert.equal(go("a", "[00:01.00]今天天氣\n[00:02.00]很好"), "今天天氣\n很好");
  LP.ref = "又貼"; go("b", "[00:01.00]乙"); bumpLibGen();
  assert.equal(go("a", "[00:01.00]別的歌曲庫"), "別的歌曲庫");
  LP.ref = "又貼"; go("b", "[00:01.00]乙"); go("a", "[00:01.00]舊的"); LP.ref = " "; go("b", "[00:01.00]乙");
  assert.equal(go("a", "[00:01.00]舊的"), "舊的");
  clearUndo();
}

// ---- 面板上「還有幾句沒把握」：開歌時照伺服器的，處理過一句就少一句，復原加回來
{
  globalThis.fetch = (async () => json({})) as any;
  S.song = { id: "chk" } as any; S.lrc = "[00:01.00]一"; clearUndo();
  applyLyrState({ lrc: S.lrc, source: "online", align_method: "mms", aligned_at: 1, check_n: 2 });
  assert.equal(LP.checkN, 2);
  const c = { line: 0, text: "一" };
  sendCheck("other", c); assert.equal(LP.checkN, 2);
  pushUndo(false, { k: 0, sel: null, checks: [c] }); sendCheck("chk", c); assert.equal(LP.checkN, 1);
  undoLyrics(); assert.equal(LP.checkN, 2);
  applyLyrState({ lrc: S.lrc, source: "online" }); assert.equal(LP.checkN, 0);
  clearUndo();
  await sleep(10);   // 放回去的那次送完，不要拖到下一段
}

// ---- 直播歌詞的同步請求：伺服器卡住時 5 秒逾時，busy 清掉之後照常再送
// （test_overlay_and_timing_sync_requests_time_out、test_sync_requests_still_send_without_abortsignal_timeout）
let NOW = 0;
Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => (NOW += 10000) } });
const sent: [string, boolean][] = [];
let stuck = true;
globalThis.fetch = ((url: string, o: RequestInit = {}) => {
  sent.push([url, o.signal === undefined]);
  if (!stuck) return Promise.resolve(json({}));
  return new Promise((_, rej) => o.signal?.addEventListener("abort", () => rej(o.signal!.reason)));   // 伺服器卡住：永遠不回
}) as any;
app.view = "practice";
S.song = { id: "s", title: "t", artist: "" } as any; S.playing = false; S.lines = [];
{
  const ms: number[] = [];
  const realTimeout = AbortSignal.timeout;
  AbortSignal.timeout = (n: number) => { ms.push(n); const c = new AbortController(); setTimeout(() => c.abort(new Error("逾時")), 5); return c.signal; };
  overlaySync();
  await sleep(50);
  overlaySync();
  AbortSignal.timeout = realTimeout;
  assert.deepEqual(ms.slice(0, 1), [5000]);
  assert.deepEqual(sent.map(s => s[0]), ["/api/overlay", "/api/overlay"]);
}
// 很舊的瀏覽器沒有 AbortSignal.timeout：照樣送，busy 也不會卡住
{
  const realTimeout = AbortSignal.timeout;
  delete (AbortSignal as any).timeout;
  await sleep(50);   // 上面最後一輪逾時、busy 清掉
  stuck = false; sent.length = 0;
  overlaySync();
  await sleep(10);
  overlaySync();
  AbortSignal.timeout = realTimeout;
  assert.deepEqual(sent, [["/api/overlay", true], ["/api/overlay", true]]);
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
  assert.equal(await flushLyrics(), false);   // 留著的再送一次，還是沒存到
  globalThis.fetch = (async () => json({ ok: true })) as any;
  assert.equal(await flushLyrics(), true);
  globalThis.fetch = (async () => { throw new Error("不該再送"); }) as any;
  assert.equal(await flushLyrics(), true);   // 沒有要存的：不卡在上一次的失敗
}

// ---- 存檔失敗的歌詞留著，下次存檔或換歌時再送：換了歌也不會不見，也不會蓋掉較新的（project-audit-2.4.4.2.md M1）
{
  const puts: string[] = [];
  let status = 500, error = "壞了";
  const put = (o: RequestInit, url: string) => {
    const { lrc, clear_check } = JSON.parse(o.body as string);
    puts.push(`${url.split("/")[3]}:${lrc}${clear_check ? "＋清掉需檢查" : ""}`);
    return new Response(JSON.stringify(status < 400 ? {} : { error }), { status, headers: { "content-type": "application/json" } });
  };
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => (o.method === "PUT" ? put(o, url) : json({}))) as any;
  S.song = { id: "m1a" } as any; S.lrc = "甲改"; saveLyricsSoon();
  assert.equal(await flushLyrics(), false);
  S.song = { id: "m1b" } as any; S.lrc = "乙改"; saveLyricsSoon();
  assert.equal(await flushLyrics(), false);   // 兩首都沒存到：各留各的
  assert.deepEqual([unsavedLyrics("m1a"), unsavedLyrics("m1b")], ["甲改", "乙改"]);
  status = 200; puts.length = 0;
  assert.equal(await flushLyrics(), true);
  assert.deepEqual(puts, ["m1a:甲改", "m1b:乙改"]);
  assert.equal(unsavedLyrics("m1a"), undefined);

  // 第一次失敗時，後面已經排著同一首較新的：舊的不留
  const first = status = 500;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => { if (o.method !== "PUT") return json({}); const r = put(o, url); status = 200; return r; }) as any;
  S.lrc = "舊"; saveLyricsSoon(); const a = flushLyrics(); await 0;   // 已經送出去了
  S.lrc = "新"; saveLyricsSoon(); const b = flushLyrics();
  assert.deepEqual([await a, await b, unsavedLyrics("m1b")], [false, true, undefined]);

  // 伺服器不收的（歌已經刪掉）不留：不然「說明」和換歌曲庫會一直被擋
  status = 400;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => (o.method === "PUT" ? put(o, url) : json({}))) as any;
  S.lrc = "刪"; saveLyricsSoon();
  assert.deepEqual([await flushLyrics(), await flushLyrics()], [false, true]);

  // 搬移歌曲庫中也回 400，但搬完就會收：留著
  error = "正在搬移歌曲庫，搬完才能操作歌曲"; S.lrc = "搬移中改的"; saveLyricsSoon();
  assert.deepEqual([await flushLyrics(), unsavedLyrics("m1b")], [false, "搬移中改的"]);

  // 送出中的那次失敗：等它的也要知道沒存到（結束打點按「保留」後接著開說明頁，不能當成沒有要存的）
  status = 500; S.lrc = "送出中"; saveLyrics();
  assert.deepEqual([await flushLyrics(), unsavedLyrics("m1b")], [false, "送出中"]);

  // 等存檔的時候又改了：連新的也存完才算存到
  status = 200; puts.length = 0;
  const wait = flushLyrics(); await 0; S.lrc = "又改了"; saveLyricsSoon(2000);
  assert.deepEqual([await wait, puts], [true, ["m1b:送出中", "m1b:又改了"]]);

  // 復原對齊的那次沒存到：後面已經排著的要連「需檢查」清單一起清
  status = 500; puts.length = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => { if (o.method !== "PUT") return json({}); const r = put(o, url); status = 200; return r; }) as any;
  S.lrc = "復原"; saveLyricsSoon(0, true); flushLyrics(); await 0;
  S.lrc = "復原後又改"; saveLyricsSoon();
  await flushLyrics();
  assert.deepEqual(puts, ["m1b:復原＋清掉需檢查", "m1b:復原後又改＋清掉需檢查"]);

  // 開歌等資料時又在原本那首開始打點：換歌前問，保留的存回原本那首
  const realConfirm = globalThis.confirm; let asked = 0, release!: () => void;
  const gate = new Promise<void>(r => (release = r));
  globalThis.confirm = () => (asked++, true);
  puts.length = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") return put(o, url);
    if (url.endsWith("/variant")) throw new Error("沒有音訊");
    await gate;
    return json({ id: "m1c", lrc: "", hop: 0.01, midi: [], notes: [], takes: [], results: [] });
  }) as any;
  S.lrc = "[00:01.00]一\n[00:02.00]二"; setLines(S.lrc);
  const opened = openSong("m1c").catch(() => {});
  await tick(); tapStart(); tapHit();
  release(); await opened; await flushLyrics();
  globalThis.confirm = realConfirm;
  assert.deepEqual([S.song!.id, asked, tapping(), puts.length, puts[0]?.startsWith("m1b:")], ["m1c", 1, false, 1, true]);
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => (o.method === "PUT" ? put(o, url) : json({}))) as any;

  // 沒存到就先不套用別的歌詞：不然留著的舊內容之後會蓋掉剛套用的
  status = 500; const lrc = S.lrc = "[00:01.00]自己改的"; saveLyricsSoon();
  await useLyrics("online");
  assert.equal(S.lrc, lrc);
  status = 200;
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
    undoLyrics(); await alignLocal();   // 只退回打的字
    undoLyrics(); await alignLocal();
    undoLyrics(); await alignLocal();
    LP.ref = "自己貼的"; S.lines[0].text = "又改"; commitLines(true); await alignLocal();
  }
  const want = ["第一句\n改過的", "第一句\n再改", "第一句\n改過的", "第一句\n第二句", "舊的", "自己貼的"];
  assert.deepEqual(sent, [...want, ...want]);
  // 對齊過之後（空白收成一個半形、方括號不見）再改字：一樣要送改過的字
  S.lrc = "[00:01.00]粗略"; setLines(S.lrc); clearUndo(); LP.ref = "[副歌]\n我說　你想\n錯字";
  sent.length = 0;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (url.endsWith("/align/local")) { sent.push(JSON.parse(o.body as string).text); return json({ job: "k" }); }
    if (url.endsWith("/jobs/k")) return json({ status: "done" });
    return json(url.endsWith("/lyrics") && !o.method ? { lrc: "[00:01.00]<00:01.00>我<00:01.20>說 <00:02.00>你<00:02.20>想\n[00:03.00]<00:03.00>錯<00:03.50>字", source: "aligned" } : { jobs: [] });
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

// 付過費的對齊結果只留在畫面上：複製走之前不能再對齊（會蓋掉）；正在更新時不送；等 Claude 的時候算在 JOBS.paying
{
  let sent = 0, copied = "", during = 0, wrote = () => {};
  globalThis.fetch = (async (url: string) => {
    if (!url.endsWith("/claude/align")) return json({ jobs: [] });
    sent++; during = JOBS.paying;
    return sent === 3 ? new Response(JSON.stringify({ error: "連不上" }), { status: 500 }) : json({ lrc: `[00:01.00]結果${sent}`, saved: false, path: "", why: "歌詞檔正被別的程式使用", usage: null });
  }) as any;
  const real = Object.getOwnPropertyDescriptor(globalThis, "navigator")!;
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText: (t: string) => new Promise<void>(ok => { copied = t; wrote = ok; }) } } });
  LP.ref = "正確";
  await align();
  assert.deepEqual([sent, LP.lost, during, JOBS.paying], [1, "[00:01.00]結果1", 1, 0]);
  toasts.length = 0;
  await align();
  assert.deepEqual([sent, LP.lost, LP.alignBusy], [1, "[00:01.00]結果1", false]);
  assert.match(toasts.join(), /「複製對齊結果」，再對齊/);
  let copying = copyLost();
  LP.lost = "[00:01.00]比較新的";   // 剪貼簿還沒寫完，又有新的結果：不清掉新的
  wrote(); await copying;
  assert.deepEqual([copied, LP.lost], ["[00:01.00]結果1", "[00:01.00]比較新的"]);
  copying = copyLost(); wrote(); await copying;
  assert.deepEqual([copied, LP.lost], ["[00:01.00]比較新的", ""]);
  await align();
  assert.deepEqual([sent, LP.lost], [2, "[00:01.00]結果2"]);   // 複製走了就能再對齊
  LP.lost = "";
  await align();
  assert.deepEqual([sent, JOBS.paying, LP.alignBusy], [3, 0, false]);   // 失敗了也要還回來
  JOBS.updating = true; toasts.length = 0;
  await align();
  JOBS.updating = false;
  assert.equal(sent, 3);
  assert.match(toasts.join(), /更新完再對齊/);
  Object.defineProperty(globalThis, "navigator", real);
  LP.alignState = "";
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

// ---- 打點打到一半套用別版歌詞：先問，不要就什麼都不送、接著打；要就打點結束，再按不會用舊歌詞蓋回來；復原回到打點前，不是打一半的
{
  const old = "[00:01.00]舊一\n[00:02.00]舊二", next = "[00:03.00]新一\n[00:04.00]新二", asked: string[] = [], sent: string[] = [];
  let yes = false;
  globalThis.confirm = (m?: string) => (asked.push(m!), yes);
  globalThis.fetch = (async (url: string) => (sent.push(url), json(url.endsWith("/lyrics/apply") ? { lrc: next, how: "" } : {}))) as any;
  S.song = { id: "tap" } as any; S.lrc = old; LP.ref = "舊一\n舊二"; setLines(old);
  S.loadingAudio = true;   // 分軌載入中：打點會按播放，沒載過的話會去載，多送出請求
  tapStart(); await flushLyrics(); tapHit();
  const half = S.lrc;
  assert.ok(tapping()); assert.notEqual(half, old);
  sent.length = 0;
  for (const go of [() => applyCandidate({ track: "新" }), () => useLyrics("online"), () => useLyrics("aligned"), alignLocal, align]) await go();
  assert.deepEqual([sent, S.lrc, tapping(), asked.length, LP.alignBusy, LP.alignState], [[], half, true, 5, false, ""]);
  assert.match(asked[0], /1／2 句/);
  yes = true;
  await applyCandidate({ track: "新" });
  assert.equal(asked.length, 6);
  assert.equal(tapping(), false);
  tapHit();
  assert.equal(S.lrc, next);
  undoLyrics();
  assert.equal(S.lrc, old);
  await flushLyrics();
}

// ---- 切換歌詞來源可以復原：換掉的可能是自己改好的。復原點是另一份歌詞的，要存成手動編輯，不能存進線上歌詞那一份（review-hub 審查）
{
  const puts: any[] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string));
    return json(url.endsWith("/lyrics/use") ? { lrc: "[00:03.00]線上版" } : {});
  }) as any;
  S.song = { id: "src" } as any; S.lrc = "[00:01.00]辨識版"; setLines(S.lrc); clearUndo();
  S.lines[0].t = 2; commitLines(true);
  assert.equal(UNDO.n, 1);
  await useLyrics("online");
  puts.length = 0;
  undoLyrics(); undoLyrics(); await flushLyrics();   // 連退兩步，中間還沒存：也不能漏掉「手動編輯」
  assert.deepEqual([UNDO.n, S.lrc, puts.map(p => [p.lrc, p.manual])], [0, "[00:01.00]辨識版", [["[00:01.00]辨識版", true]]]);
  await useLyrics("online"); puts.length = 0;
  undoLyrics(); await flushLyrics();
  assert.deepEqual(puts.map(p => [p.lrc, p.manual]), [["[00:01.00]辨識版", true]]);
}

// ---- 整首貼成沒有時間的歌詞：存檔時要說時間沒了、接下來怎麼做；本來就沒有時間的、還有時間的照平常
for (const [before, after, warns] of [["[00:01.00]一", "一", true], ["一", "一二", false], ["[00:01.00]一", "[00:01.00]一二", false], ["[00:01.00]一", "", false]] as const) {
  globalThis.fetch = (async () => json({})) as any;
  S.song = { id: "plain" } as any; S.lrc = before; setLines(before); applyLyrState({ lrc: before, source: "online" }); clearUndo();
  onLrcInput(after); toasts.length = 0;
  await flushLyrics();
  assert.deepEqual(toasts.map(t => /沒有時間.*本機對齊.*復原/.test(t)), [warns], after);
}

// ---- 對齊排隊時說前面還有幾個；到別首歌時知道是哪一首在對齊，按鈕為什麼不能按
{
  const said: string[] = [];
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/a/align/local") return json({ job: "q" });
    if (url !== "/api/jobs/q") return json({ jobs: [] });
    said.push(LP.alignState);
    if (said.length === 1) return json({ status: "queued", step: "排隊中", ahead: 3 });
    if (said.length === 2) return json({ status: "queued", step: "已全部暫停", ahead: 3 });
    return json({ status: "cancelled", step: "" });
  }) as any;
  S.song = { id: "a", title: "甲" } as any; S.lrc = "舊"; LP.ref = "第一句";
  const done = alignLocal();
  assert.deepEqual([LP.alignBusy, { ...LP.alignFor }], [true, { id: "a", title: "甲" }]);
  await done;
  assert.deepEqual(said.slice(1), ["排隊中，前面還有 3 個工作", "已全部暫停"]);
}

// ---- 打點打到一半存過檔再取消：伺服器也要還原；沒存過就不多存（review-hub 審查）
{
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", puts: string[] = [];
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => { if (o.method === "PUT") puts.push(JSON.parse(o.body as string).lrc); return json({}); }) as any;
  let answers: boolean[] = [];
  globalThis.confirm = () => answers.shift()!;
  const mid: Record<string, () => unknown> = {
    save: () => saveLyrics(),
    nudge: async () => { S.lines[0].t += 0.1; commitLines(true); await flushLyrics(); },
    none: () => {},
  };
  for (const [name, act] of Object.entries(mid)) {
    S.song = { id: "tap2" } as any; S.lrc = old; setLines(old); clearUndo(); puts.length = 0;
    tapStart(); tapHit();
    await act();
    answers = [false, true];   // 取消（不保留）→ 確定還原
    endTap(); await flushLyrics();
    assert.deepEqual([S.lrc, UNDO.n, puts.at(-1)], [old, 0, name === "none" ? undefined : old], name);
  }
  // 在對話框按 Esc（等於取消）：連按兩次也不會把打好的時間丟掉
  S.lrc = old; setLines(old); clearUndo(); puts.length = 0;
  tapStart(); tapHit(); answers = [false, false];
  endTap(); await flushLyrics();
  assert.deepEqual([S.lrc !== old, puts.at(-1), answers], [true, S.lrc, []]);
  // 一下都還沒打就結束：打點中另外做的調整已經存了，畫面不能退回去
  S.lrc = old; setLines(old);
  tapStart(); await mid.nudge(); endTap(); await flushLyrics();
  assert.equal(S.lrc, puts.at(-1));
  assert.notEqual(S.lrc, old);
  // 打點中另外調的時間、改的字，下一下打點不能蓋回去；還原時回到打第一下之前（含那之前調的）
  S.lrc = old; setLines(old); clearUndo();
  tapStart(); await mid.nudge();
  const before = S.lrc;
  tapHit();
  S.lines[0].t = 5; S.lines[0].text = "壹"; S.lines[0].chars = null; commitLines(true);
  S.t = 9; tapHit();
  assert.deepEqual([S.lines.map(l => [l.t > 5 ? "晚" : l.t, l.text]), LP.tapNext, S.lrc.trim().split("\n").at(-1)], [[[5, "壹"], ["晚", "二"]], "三", "三"]);
  answers = [false, true]; endTap(); await flushLyrics();
  assert.deepEqual([S.lrc, puts.at(-1)], [before, before]);
  const texts = () => S.lrc.trim().split("\n").map(l => l.replace(/^\[.*?\]/, ""));
  // 打點中改字、刪句：「下一句」跟著換，問的句數也是（打第一下之前、之後都是）
  S.lrc = old; setLines(old); clearUndo();
  tapStart(); onLrcInput("壹\n二\n三\n四");
  assert.equal(LP.tapNext, "壹");
  tapHit(); onLrcInput(S.lrc.replace("二\n", ""));
  assert.equal(LP.tapNext, "三");
  let asked = "";
  globalThis.confirm = (m?: string) => { asked ||= m!; return answers.shift()!; };
  answers = [true]; endTap(); await flushLyrics();
  assert.match(asked, /1／3 句/);
  globalThis.confirm = () => answers.shift()!;
  // 打點中把時間全刪掉再打：還原要回到打第一下之前，不是刪掉時間的那一份
  S.lrc = old; setLines(old); clearUndo();
  tapStart(); tapHit(); onLrcInput("一\n二\n三"); tapHit();
  answers = [false, true]; endTap(); await flushLyrics();
  assert.equal(S.lrc, old);
  // 打點中按 ±0.1 之後打的自己算一步：復原先退掉它們、留著 ±0.1，再復原才退 ±0.1；退到打點前才結束打點（全面審查）
  const four = old + "\n[00:04.00]四";
  S.lrc = four; setLines(four); clearUndo(); S.t = 0;
  tapStart(); tapHit(); const one = S.lrc;
  await mid.nudge(); const moved = S.lrc;
  tapHit(); tapHit();
  undoLyrics();
  assert.deepEqual([S.lrc, LP.tapOn, LP.tapNext], [moved, true, "二"]);
  tapHit(); undoLyrics();   // 復原完接著打的也自己算一步
  assert.deepEqual([S.lrc, LP.tapOn, LP.tapNext], [moved, true, "二"]);
  undoLyrics();
  assert.deepEqual([S.lrc, LP.tapOn, LP.tapNext], [one, true, "二"]);
  undoLyrics(); await flushLyrics();
  assert.deepEqual([S.lrc, LP.tapOn, puts.at(-1), UNDO.n], [four, false, four, 0]);
  // 中間沒有另外改：全部打完，復原一次就回到打點前
  tapStart(); for (let i = 0; i < 4; i++) tapHit();
  assert.deepEqual([LP.tapOn, UNDO.n], [false, 1]);
  await flushLyrics();
  // 一行有好幾個時間（副歌）：照演唱順序打，不會連著打兩次副歌
  S.lrc = "[00:10.00][00:50.00]副歌\n[00:30.00]主歌"; setLines(S.lrc); clearUndo(); S.t = 0;
  tapStart(); assert.equal(LP.tapNext, "副歌");
  tapHit(); assert.equal(LP.tapNext, "主歌");
  S.t = 20; tapHit(); S.t = 5; tapHit();   // 往回跳再打：打好的順序不影響還沒打的
  await flushLyrics();
  assert.deepEqual([LP.tapOn, texts()], [false, ["副歌", "主歌", "副歌"]]);
  // 打到一半又按「跟拍打點」：不重新開始，結束時照樣會問、還原到打點前（Codex 全面審查）
  S.lrc = old; setLines(old); clearUndo();
  tapStart(); tapHit(); tapStart();
  assert.ok(lyricsAtRisk());
  answers = [false, true]; endTap();
  assert.deepEqual([S.lrc, answers], [old, []]);
  // 打點中改的字還原時，「貼上正確歌詞」框也要還原，不然下次對齊會用改過的字；往回跳再打（順序換了）也一樣。自己貼的不動
  const fixWord = () => { S.lines[0].text = "壹"; S.lines[0].chars = null; commitLines(true); };
  for (const [ref, back] of [["一\n二\n三", false], ["一\n二\n三", true], ["自己貼的", false]] as const) {
    S.lrc = old; setLines(old); clearUndo(); LP.ref = ref;
    tapStart(); S.t = 20; tapHit(); fixWord();
    assert.equal(LP.ref, ref === "自己貼的" ? ref : "壹\n二\n三");
    if (back) { S.t = 5; tapHit(); }
    answers = [false, true]; endTap(); await flushLyrics();
    assert.deepEqual([S.lrc, LP.ref], [old, ref], `${ref} ${back}`);
  }
  // 打點開始後、還沒打之前改的字算打點前的；打點中才貼進框裡的不動
  for (const pasted of [false, true]) {
    S.lrc = old; setLines(old); clearUndo(); LP.ref = "一\n二\n三"; S.t = 0;
    tapStart(); fixWord(); const fixed = S.lrc; tapHit();
    if (pasted) LP.ref = "打點中貼的";
    answers = [false, true]; endTap(); await flushLyrics();
    assert.deepEqual([S.lrc, LP.ref], [fixed, pasted ? "打點中貼的" : "壹\n二\n三"]);
  }
  // 打點中改過字，拿改過的去對齊：框裡是對齊的那份；復原才回到打點前的
  S.lrc = old; setLines(old); clearUndo(); LP.ref = "一\n二\n三";
  tapStart(); tapHit(); fixWord(); answers = [true];
  const aligned = "[00:04.00]壹\n[00:05.00]二\n[00:06.00]三";
  globalThis.fetch = (async (u: string) => json(u.endsWith("/claude/align") ? { lrc: aligned } : u.startsWith("/api/status") ? { jobs: [] } : {})) as any;
  await align();
  assert.deepEqual([S.lrc, LP.ref], [aligned, "壹\n二\n三"]);
  undoLyrics(); await flushLyrics();
  assert.deepEqual([S.lrc, LP.ref], [old, "一\n二\n三"]);
  // 打點中改過字才換成別的歌詞：復原後框裡也是打點前的字
  S.lrc = old; setLines(old); clearUndo(); LP.ref = "一\n二\n三"; S.t = 0;
  tapStart(); tapHit(); fixWord(); answers = [true];
  globalThis.fetch = (async (u: string) => json(u.endsWith("/import") ? { lrc: "[00:07.00]別的", how: "已匯入" } : {})) as any;
  await importLrcFile(new File(["[00:07.00]別的"], "x.lrc"));
  assert.deepEqual([S.lrc, LP.ref], ["[00:07.00]別的", "別的"]);
  undoLyrics(); await flushLyrics();
  assert.deepEqual([S.lrc, LP.ref], [old, "一\n二\n三"]);
  // 放棄打好的時間後一直按「復原」：只退到打點前的，不會回到打一半的。打點中改了很多次、把打點前的復原點擠掉也一樣（Codex 審查）
  for (const how of ["import", "end"]) for (const nudges of [1, 35]) {
    S.lrc = old; setLines(old); clearUndo(); LP.ref = "一\n二\n三"; S.t = 0;
    fixWord(); const fixed = S.lrc;
    tapStart(); tapHit();
    for (let i = 0; i < nudges; i++) await mid.nudge();
    answers = how === "end" ? [false, true] : [true];
    if (how === "end") endTap(); else await importLrcFile(new File(["[00:07.00]別的"], "x.lrc"));
    assert.deepEqual([S.lrc, answers], [how === "end" ? fixed : "[00:07.00]別的", []]);
    const back: string[] = [];
    while (UNDO.n) { undoLyrics(); back.push(S.lrc); }
    await flushLyrics();
    assert.deepEqual(back, [...(how === "end" ? [] : [fixed]), ...(nudges > 30 ? [] : [old])], `${how} ${nudges}`);
  }
  // 還沒打、先按 ±0.1，再套用別的歌詞：復原回到 ±0.1 之後，不是打點開始時的
  S.lrc = old; setLines(old); clearUndo();
  tapStart(); await mid.nudge(); const nudged = S.lrc;
  globalThis.fetch = (async (u: string) => json(u.endsWith("/import") ? { lrc: "[00:07.00]別的", how: "已匯入" } : {})) as any;
  await importLrcFile(new File(["[00:07.00]別的"], "x.lrc"));
  assert.equal(S.lrc, "[00:07.00]別的");
  undoLyrics(); await flushLyrics();
  assert.deepEqual([nudged !== old, S.lrc, LP.tapOn], [true, nudged, false]);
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

// ---- 上次沒存到、這次重送：別的視窗這段時間存過較新的，先問，不能直接蓋掉；沒有別人改過就照常重送
for (const [other, answer, want] of [[null, null, "mine"], ["tried", null, "mine"], ["theirs", true, "mine"], ["theirs", false, "theirs"]] as const) {
  const text = { old: "[00:01.00]原本", mine: "[00:02.00]這個視窗", theirs: "[00:03.00]別的視窗", tried: "[00:02.00]這個視窗" };
  let server = text.old, down = true, asked = 0, sent: string | undefined; const retry: unknown[] = [];
  globalThis.confirm = () => (asked++, answer!);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (_u.includes("/align")) { sent = JSON.parse(o.body as string).text; return new Response(JSON.stringify({ error: "x" }), { status: 400, headers: { "content-type": "application/json" } }); }
    if (o.method !== "PUT") return json({ lrc: server });
    retry.push(JSON.parse(o.body as string).retry);
    if (down) { if (other === "tried") server = JSON.parse(o.body as string).lrc; throw new TypeError("Failed to fetch"); }   // tried：其實寫進去了，回應沒收到
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc; return json({});
  }) as any;
  S.song = { id: "two" + other + answer } as any; S.lrc = text.old; LP.ref = "原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: text.old });
  S.lines[0].t = 2; S.lines[0].text = "這個視窗"; commitLines(true);
  assert.equal(await flushLyrics(), false);
  down = false; if (other === "theirs") server = text.theirs;
  const mine = S.lrc;
  assert.equal(await flushLyrics(), true);
  assert.deepEqual(retry.slice(0, 2), [undefined, true]);   // 伺服器要知道是重送：上次其實存到的話不用再做一次
  const wanted = want === "mine" ? mine : text.theirs;
  assert.deepEqual([server, S.lrc, asked], [wanted, wanted, other === "theirs" ? 1 : 0], `${other} ${answer}`);
  if (want === "theirs") {   // 對齊用的「貼上正確歌詞」也換成留下的那份：按對齊時才問、才換也一樣
    assert.equal(LP.ref, "別的視窗");
    undoLyrics(); assert.equal(S.lrc, mine); await flushLyrics(); assert.equal(server, mine);   // 這個視窗改的還拿得回來
    for (const run of [alignLocal, align]) {
      down = true; onLrcInput("[00:03.00]又改了"); assert.equal(await flushLyrics(), false);
      down = false; server = `[00:05.00]別的視窗 ${run.name}`; sent = undefined; await run();
      assert.deepEqual([sent, server, S.lrc], [undefined, `[00:05.00]別的視窗 ${run.name}`, server]);   // 剛說要留著，這次先不對齊
      await run();
      assert.equal(sent, `別的視窗 ${run.name}`);
    }
  }
}
// ---- 上次的其實寫進去了、只是回應沒收到，之後又改：伺服器上的是這個視窗自己存的，不用問
{
  let server = "[00:01.00]原本", down = true;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc;
    if (down) throw new TypeError("Failed to fetch");
    return json({});
  }) as any;
  S.song = { id: "lost" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  onLrcInput("[00:02.00]第一次改"); assert.equal(await flushLyrics(), false); assert.equal(server, "[00:02.00]第一次改");
  down = false;
  onLrcInput("[00:03.00]又改了"); assert.equal(await flushLyrics(), true);
  assert.deepEqual([server, S.lrc], ["[00:03.00]又改了", "[00:03.00]又改了"]);
}
// ---- 答過「用這個視窗的」，但存檔還是一直失敗：同一份內容不要每次自動儲存都再問
{
  let asked = 0, full = true;
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    const no = o.method === "PUT" && conflict(o, "[00:03.00]別的視窗"); if (no) return no;
    if (o.method === "PUT" && full) return new Response(JSON.stringify({ error: "磁碟滿了" }), { status: 500, headers: { "content-type": "application/json" } });
    return json({ lrc: "[00:03.00]別的視窗" });
  }) as any;
  S.song = { id: "full" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  S.lines[0].t = 2; commitLines(true);
  for (let i = 0; i < 3; i++) assert.equal(await flushLyrics(), false);
  full = false; assert.equal(await flushLyrics(), true);
  assert.equal(asked, 1);
}

// ---- 問的時候又改了、選了用這個視窗的：舊的那份不再送，只送剛改的那一筆。它（失敗後重送也是）要存成手動編輯，不能存進別的視窗套用的線上歌詞那一份
for (const [theirs, questions] of [["[00:03.00]別的視窗套用的", 1], ["[00:02.00]第一次改", 0]] as const) {   // 後者：別的視窗存的剛好一樣，不用問
  let asked = 0; const puts: any[] = [];
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") { if (S.lrc.includes("第一次改")) onLrcInput("[00:02.00]等的時候又改"); return json({ lrc: theirs }); }
    puts.push(JSON.parse(o.body as string));
    const status = [409, 500][puts.length - 1];
    return status ? new Response(JSON.stringify({ error: "x" }), { status, headers: { "content-type": "application/json" } }) : json({});
  }) as any;
  S.song = { id: "again" + questions } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]第一次改");
  assert.deepEqual([await flushLyrics(), await flushLyrics()], [false, true]);
  const [first, newer] = ["[00:02.00]第一次改", "[00:02.00]等的時候又改"];
  assert.deepEqual([asked, puts.map(p => [p.lrc, p.manual])], [questions, [[first, undefined], [newer, true], [newer, true]]]);
}

// ---- 重送前問完（或看過沒人改）到真的存進去之間，別的視窗又存了：伺服器回 409，用新的內容再問一次
{
  let server = "[00:01.00]原本", down = true, asked = 0, raced = false;
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    if (down) throw new TypeError("Failed to fetch");
    const b = JSON.parse(o.body as string);
    if (!raced) { raced = true; server = "[00:03.00]別的視窗"; }   // 送出之後、寫入之前
    const no = conflict(o, server); if (no) return no;
    server = b.lrc; return json({});
  }) as any;
  S.song = { id: "race" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  S.lines[0].t = 2; commitLines(true);
  assert.equal(await flushLyrics(), false);
  down = false;
  assert.equal(await flushLyrics(), true);
  assert.deepEqual([server, asked], [S.lrc, 1]);
}

// ---- 重送前在等伺服器的內容時又改了，問的時候選別的視窗的：剛改的也放掉，不會等一下又把別的視窗的內容存成這個視窗編輯的
{
  let down = true, puts = 0;
  globalThis.confirm = () => false;
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { if (down) throw new TypeError("Failed to fetch"); const no = conflict(o, "[00:03.00]別的視窗"); if (no) return no; puts++; return json({}); }
    if (S.lrc.includes("第一次改")) onLrcInput("[00:02.00]等的時候又改");
    return json({ lrc: "[00:03.00]別的視窗" });
  }) as any;
  S.song = { id: "typing" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]第一次改");
  assert.equal(await flushLyrics(), false);
  down = false; puts = 0;
  assert.equal(await flushLyrics(), true);
  assert.deepEqual([puts, S.lrc], [0, "[00:03.00]別的視窗"]);
}

// ---- 同上，而且剛改的已經排進存檔佇列：輪到它時也不送，不然會把剛留下的那份蓋掉
{
  let down = true, puts = 0, answer: (() => void) | undefined;
  globalThis.confirm = () => false;
  globalThis.fetch = ((_u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") {
      const no = conflict(o, "[00:03.00]別的視窗");
      if (!down && !no) puts++;
      return down ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve(no || json({}));
    }
    const theirs = json({ lrc: "[00:03.00]別的視窗" });
    return answer ? Promise.resolve(theirs) : new Promise<Response>(r => (answer = () => r(theirs)));   // 只有第一次要等
  }) as any;
  S.song = { id: "queued" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]第一次改");
  assert.equal(await flushLyrics(), false);
  down = false; puts = 0;
  const first = flushLyrics();
  await tick();   // 在等伺服器的內容
  onLrcInput("[00:02.00]等的時候又改"); const second = flushLyrics();
  await tick(); answer!();
  assert.deepEqual([await first, await second], [true, true]);
  assert.deepEqual([puts, S.lrc, LYR_SAVING.has("queued")], [0, "[00:03.00]別的視窗", false]);
}

// ---- 同上，中間還夾著別首歌的存檔，輪到它之前又改了一次：作廢的那份不送，只送最後改的
{
  let down = true, answer: (() => void) | undefined, release!: () => void;
  const puts: string[] = [], theirs = "[00:03.00]別的視窗";
  globalThis.confirm = () => false;
  globalThis.fetch = ((u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return answer ? Promise.resolve(json({ lrc: theirs })) : new Promise<Response>(r => (answer = () => r(json({ lrc: theirs }))));
    if (down) return Promise.reject(new TypeError("Failed to fetch"));
    const no = u.includes("/again/") && conflict(o, theirs); if (no) return Promise.resolve(no);
    puts.push(JSON.parse(o.body as string).lrc);
    return u.includes("/between/") ? new Promise<Response>(r => (release = () => r(json({})))) : Promise.resolve(json({}));
  }) as any;
  const mine = { id: "again" } as any;
  S.song = mine; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]第一次改");
  assert.equal(await flushLyrics(), false);
  down = false;
  const all = [flushLyrics()];
  await tick();
  S.song = { id: "between" } as any; onLrcInput("[00:09.00]別首"); all.push(flushLyrics());
  S.song = mine; onLrcInput("[00:02.00]等的時候又改"); all.push(flushLyrics());
  await tick(); answer!(); await tick();
  assert.equal(S.lrc, theirs);
  onLrcInput("[00:03.00]留下的再改");
  release();
  assert.deepEqual(await Promise.all(all), [true, true, true]);
  assert.deepEqual(puts, ["[00:09.00]別首", "[00:03.00]留下的再改"]);
}

// ---- 換了歌才重送上一首：問的時候寫出是哪一首，不會以為在問眼前這首
for (const [id, want] of [["asked", "這首歌詞"], ["now", "「上一首」的歌詞"]]) {
  let down = true, msg = "";
  globalThis.confirm = m => (msg = m!, true);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: "[00:03.00]別的視窗" });
    if (down) throw new TypeError("Failed to fetch");
    return conflict(o, "[00:03.00]別的視窗") || json({});
  }) as any;
  LIB.songs = [{ id: "asked", title: "上一首" }] as any;
  S.song = { id: "asked" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  S.lines[0].t = 2; commitLines(true);
  assert.equal(await flushLyrics(), false);
  down = false; S.song = { id } as any;
  assert.equal(await flushLyrics(), true);
  assert.ok(msg.startsWith(want), msg);
}

// ---- 沒有存失敗過，照常存的時候別的視窗已經存過較新的：也要先問，不能用舊內容蓋掉
for (const answer of [true, false]) {
  const old = "[00:01.00]原本", theirs = "[00:03.00]別的視窗";
  let server = old, asked = 0;
  globalThis.confirm = () => (asked++, answer);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc; return json({});
  }) as any;
  S.song = { id: "both" + answer } as any; S.lrc = old; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: old });
  for (const t of [2, 4]) { S.lines[0].t = t; commitLines(true); assert.equal(await flushLyrics(), true); }
  assert.deepEqual([server, asked], [S.lrc, 0]);   // 只有這個視窗在改：連續存不會問
  server = theirs;
  S.lines[0].t = 5; commitLines(true); const mine = S.lrc;
  assert.equal(await flushLyrics(), true);
  assert.deepEqual([server, S.lrc, asked], [...(answer ? [mine, mine] : [theirs, theirs]), 1]);
}

// ---- 存好後重讀歌詞狀態時，讀到的是別的視窗剛存的：畫面還是自己那份，下次存要問，不能當成已經看過
{
  const theirs = "[00:03.00]別的視窗";
  let server = "[00:01.00]原本", asked = 0;
  globalThis.confirm = () => (asked++, false);
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc;
    if (!asked) queueMicrotask(() => { server = theirs; });   // 這個視窗存好、還沒重讀之前
    return json({});
  }) as any;
  S.song = { id: "reread" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  S.lines[0].t = 2; commitLines(true); assert.equal(await flushLyrics(), true);
  await sleep(10);
  assert.deepEqual([server, asked], [theirs, 0]);
  S.lines[0].t = 4; commitLines(true); assert.equal(await flushLyrics(), true);
  assert.deepEqual([server, S.lrc, asked], [theirs, theirs, 1]);
}

// ---- 換成伺服器的另一份歌詞後，重讀狀態失敗、接著就改：是自己剛換的，不能說別的視窗改過
for (const how of ["use", "apply", "import"]) {
  const old = "[00:01.00]原本", fresh = "[00:02.00]換上的";
  let server = old, asked = 0;
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (/lyrics\/(use|apply|import)$/.test(u)) { server = fresh; return json({ lrc: fresh, how: "" }); }
    if (o.method !== "PUT") throw new TypeError("Failed to fetch");
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc; return json({});
  }) as any;
  S.song = { id: "swap" + how } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  await (how === "use" ? useLyrics("online") : how === "apply" ? applyCandidate({ track: "x" }) : importLrcFile(new File([fresh], "a.lrc")));
  assert.equal(S.lrc, fresh, how);
  S.lines[0].t = 5; commitLines(true); assert.equal(await flushLyrics(), true);
  assert.deepEqual([server, asked], [S.lrc, 0], how);
}

// ---- 打點打到一半：還沒存，關視窗也會弄丟；還沒打、打完存好就不算
{
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => json(o.method === "PUT" ? {} : { lrc: S.lrc })) as any;
  S.song = { id: "taprisk" } as any; S.lrc = "[00:01.00]一\n[00:02.00]二"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  const risk = computed(lyricsAtRisk), seen = [risk.value];   // 同 App.vue：要會跟著變，不能只看呼叫當下
  tapStart(); await flushLyrics(); seen.push(risk.value);
  tapHit(); seen.push(risk.value);
  tapHit(); await flushLyrics(); seen.push(risk.value);
  assert.deepEqual(seen, ["", "", "歌詞還沒存好", ""]);
}

// ---- 正在下載、安裝更新：程式隨時會被關掉，改了馬上存、不能開始打點
{
  let puts = 0;
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => { if (o.method === "PUT") puts++; return json(o.method === "PUT" ? {} : { lrc: S.lrc }); }) as any;
  S.song = { id: "upd" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]平常"); await sleep(30);
  assert.equal(puts, 0);
  await flushLyrics(); JOBS.updating = true;
  onLrcInput("[00:03.00]更新中"); await sleep(30);
  assert.equal(puts, 2);
  tapStart(); assert.equal(tapping(), false);
  JOBS.updating = false;
}

// ---- 還沒存好的歌詞（等著存、送出中、存檔失敗）都算會弄丟，存到了才放行
{
  let fail = true, reply!: () => void;
  globalThis.fetch = ((_u: string, o: RequestInit = {}) => o.method !== "PUT" ? Promise.resolve(json({ lrc: S.lrc }))
    : new Promise<Response>((ok, no) => (reply = () => (fail ? no(new TypeError("Failed to fetch")) : ok(json({})))))) as any;
  const why = "歌詞還沒存好", seen = [lyricsAtRisk()];
  S.song = { id: "risk" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]改了"); seen.push(lyricsAtRisk());
  let done = flushLyrics(); await tick(); seen.push(lyricsAtRisk());
  reply(); assert.equal(await done, false); seen.push(lyricsAtRisk());
  fail = false; done = flushLyrics(); await tick(); await tick(); reply();
  assert.equal(await done, true); seen.push(lyricsAtRisk());
  assert.deepEqual(seen, ["", why, why, why, ""]);
}

const swaps = { use: () => useLyrics("online"), apply: () => applyCandidate({ track: "x" }), import: () => importLrcFile(new File(["[00:09.00]換上的"], "a.lrc")) };

// ---- 換歌詞前先存、存的時候問到別的視窗改過：選了留著那一份，就不能接著換掉它；選這個視窗的照常換（外部審查）
for (const how of ["use", "apply", "import"] as const) for (const answer of [false, true]) {
  const old = "[00:01.00]原本", theirs = "[00:03.00]別的視窗", fresh = "[00:09.00]換上的";
  let server = old, sent = 0;
  globalThis.confirm = () => answer;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (/lyrics\/(use|apply|import)$/.test(u)) { sent++; server = fresh; return json({ lrc: fresh, how: "" }); }
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    server = JSON.parse(o.body as string).lrc; return json({});
  }) as any;
  S.song = { id: `yield${how}${answer}` } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  server = theirs; onLrcInput("[00:02.00]這個視窗"); toasts.length = 0;
  await swaps[how]();
  assert.deepEqual([sent, server, S.lrc], answer ? [1, fresh, fresh] : [0, theirs, theirs], `${how} ${answer}`);
  assert.equal(toasts.some(t => t.includes("再按一次")), !answer);   // 沒有做要說
  if (!answer) { await swaps[how](); assert.deepEqual([sent, server, S.lrc], [1, fresh, fresh], how); }   // 再按就換
}

// ---- 同上，問之前就換到別首了：一樣不能換掉說要留著的那一份
{
  const theirs = "[00:03.00]別的視窗";
  let server = "[00:01.00]原本", sent = 0;
  globalThis.confirm = () => false;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { sent++; return json({ lrc: "x" }); }
    return (o.method === "PUT" && conflict(o, server)) || json({ lrc: server });
  }) as any;
  S.song = { id: "left" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  server = theirs; onLrcInput("[00:02.00]這個視窗");
  const done = useLyrics("online");
  S.song = { id: "now" } as any; S.lrc = "[00:01.00]另一首"; setLines(S.lrc); applyLyrState({ lrc: S.lrc });
  await done;
  assert.deepEqual([sent, S.lrc], [0, "[00:01.00]另一首"]);
}

// ---- 換歌詞前先存、還沒存完又改了：改的留著並存好，不換
{
  let server = "[00:01.00]原本", sent = 0, reply!: () => void;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { sent++; return json({ lrc: "x" }); }
    if (o.method === "PUT") { if (!reply) await new Promise<void>(r => (reply = r)); server = JSON.parse(o.body as string).lrc; }
    return json({ lrc: server });
  }) as any;
  S.song = { id: "midsave" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  onLrcInput("[00:02.00]先改的");
  const done = useLyrics("online"); await tick();
  onLrcInput("[00:03.00]等的時候改的"); reply(); await done;
  assert.deepEqual([sent, server, S.lrc], [0, "[00:03.00]等的時候改的", "[00:03.00]等的時候改的"]);
}

// ---- 等伺服器換歌詞時又改了：先問。留著的要存成手動編輯（不是改剛換上的那份），換掉的不能又存回去（外部審查）
for (const how of ["use", "apply", "import"] as const) for (const answer of [false, true]) {
  const old = "[00:01.00]原本", mine = "[00:02.00]等的時候改的", fresh = "[00:09.00]換上的";
  let server = old, release: (() => void) | undefined;
  const asked: string[] = [], puts: any[] = [];
  globalThis.confirm = m => (asked.push(m!), answer);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (/lyrics\/(use|apply|import)$/.test(u)) { server = fresh; await new Promise<void>(r => (release = r)); return json({ lrc: fresh, how: "" }); }
    if (o.method !== "PUT") return json({ lrc: server });
    puts.push(JSON.parse(o.body as string));
    const no = conflict(o, server); if (no) return no;
    server = puts.at(-1).lrc; return json({});
  }) as any;
  S.song = { id: `midswap${how}${answer}` } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  const done = swaps[how](); while (!release) await tick();
  onLrcInput(mine); const saved = flushLyrics(); await tick(); await tick();   // 等的時候自動儲存也到時間了
  assert.equal(puts.length, 0, how);   // 排在換歌詞後面：先存的話會被換上的蓋掉
  release(); await done; await saved; await sleep(10); await flushLyrics();
  assert.deepEqual([server, S.lrc, asked.length], [...(answer ? [fresh, fresh] : [mine, mine]), 1], `${how} ${answer}`);
  assert.doesNotMatch(asked[0], /別的視窗/);   // 是自己改的
  assert.deepEqual(puts.map(p => [p.lrc, p.manual]), answer ? [] : [[mine, true]]);
  if (answer && how !== "use") { undoLyrics(); assert.equal(S.lrc, mine); await flushLyrics(); }   // 換掉的還能復原（切換來源不能：會存進另一份）
  onLrcInput("[00:04.00]之後改的"); await flushLyrics();
  assert.equal(puts.at(-1).manual, undefined);   // 只有那一次
}

// ---- 同上，改完就換到別首：不能不見，要問，而且寫出是哪一首
{
  let server = "[00:01.00]原本", release: (() => void) | undefined, asked = "", put: any;
  globalThis.confirm = m => (asked = m!, true);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { server = "[00:09.00]換上的"; await new Promise<void>(r => (release = r)); return json({ lrc: server }); }
    if (o.method !== "PUT") return json({ lrc: server });
    put = JSON.parse(o.body as string);
    const no = conflict(o, server); if (no) return no;
    server = put.lrc; return json({});
  }) as any;
  LIB.songs = [{ id: "gone", title: "上一首" }] as any;
  S.song = { id: "gone" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  const done = useLyrics("online"); while (!release) await tick();
  onLrcInput("[00:02.00]等的時候改的"); const saved = flushLyrics();
  S.song = { id: "next" } as any; S.lrc = "[00:01.00]另一首"; setLines(S.lrc); applyLyrState({ lrc: S.lrc });
  release(); await done; assert.equal(await saved, true);
  assert.deepEqual([server, put.manual, S.lrc], ["[00:02.00]等的時候改的", true, "[00:01.00]另一首"]);
  assert.match(asked, /「上一首」/);
}

// ---- 等伺服器換歌詞時開始打點、打了幾下：不問、不換，接著打；結束時選還原也存回打點前的，不是剛換上的
{
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", answers = [false, true];
  let server = old, release: (() => void) | undefined, manual: unknown;
  globalThis.confirm = () => answers.shift()!;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { server = "[00:09.00]換上的"; await new Promise<void>(r => (release = r)); return json({ lrc: server }); }
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    const put = JSON.parse(o.body as string); manual ??= put.manual;
    server = put.lrc; return json({});
  }) as any;
  S.song = { id: "tapswap" } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  const done = useLyrics("online"); while (!release) await tick();
  tapStart(); tapHit(); toasts.length = 0; release(); await done;
  assert.equal(tapping(), true); assert.ok(toasts.some(t => /打點.*沒有換上/.test(t)));
  endTap(); await sleep(10); await flushLyrics();
  assert.deepEqual([server, S.lrc, manual, answers.length], [old, old, true, 0]);
}

// ---- 換歌詞一直沒有回應：說清楚、放掉，之後照樣存得進去、可以再換
{
  const realTimeout = AbortSignal.timeout;
  let hang = true, server = "[00:01.00]原本";
  (AbortSignal as any).timeout = () => realTimeout.call(AbortSignal, 20);
  globalThis.fetch = ((u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) return hang ? new Promise((_, no) => o.signal?.addEventListener("abort", () => no(o.signal!.reason))) : Promise.resolve(json({ lrc: "[00:09.00]換上的" }));
    if (o.method === "PUT") server = JSON.parse(o.body as string).lrc;
    return Promise.resolve(json({ lrc: server }));
  }) as any;
  S.song = { id: "hang" } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  toasts.length = 0;
  assert.notEqual(await Promise.race([useLyrics("online"), sleep(2000).then(() => "等不到")]), "等不到");
  assert.ok(toasts.some(t => t.includes("沒有回應")), toasts.join());
  onLrcInput("[00:02.00]照樣改"); assert.equal(await flushLyrics(), true);
  assert.equal(server, "[00:02.00]照樣改");
  hang = false; await useLyrics("online");
  assert.equal(S.lrc, "[00:09.00]換上的");
  (AbortSignal as any).timeout = realTimeout;
}

// ---- 這個視窗沒有要存的，別的視窗卻已經存過：換歌詞、對齊前也要問，不能直接蓋掉（外部審查第三輪）
const runs = { ...swaps, align, alignLocal };
for (const how of ["use", "apply", "import", "align", "alignLocal"] as const) for (const answer of [false, true]) {
  const old = "[00:01.00]原本", theirs = "[00:03.00]別的視窗", fresh = "[00:09.00]換上的";
  let server = old, sent = 0;
  const asked: string[] = [];
  globalThis.confirm = m => (asked.push(m!), answer);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (/lyrics\/(use|apply|import)$|\/align\/local$|claude\/align$/.test(u)) {
      const no = conflict(o, server); if (no) return no;   // 伺服器在寫入（付費）之前就比對
      sent++; server = fresh; return json({ lrc: fresh, how: "", job: u.endsWith("/local") ? "j" : undefined });
    }
    if (u === "/api/jobs/j") return json({ status: "done" });
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; server = JSON.parse(o.body as string).lrc; }
    return json({ lrc: server, jobs: [], source: server === fresh ? "aligned" : "manual" });
  }) as any;
  S.song = { id: `idle${how}${answer}` } as any; S.lrc = old; LP.ref = "原本"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  server = theirs;
  await runs[how](); await flushLyrics();
  assert.deepEqual([sent, asked.length], [answer ? 1 : 0, 1], `${how} ${answer}`);
  assert.match(asked[0], /別的視窗/);
  if (answer) assert.match(S.lrc, /換上的/, how);
  else assert.deepEqual([server, S.lrc, LP.alignBusy], [theirs, theirs, false], how);   // 畫面也換成留下的那份
}

// ---- 套用線上歌詞後復原：換回原本的，但不能存進剛套用的線上歌詞那一份；套用之後調的時間再復原則照常存回那一份
{
  const puts: any[] = [];
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string));
    return json(u.endsWith("/lyrics/apply") ? { lrc: "[00:03.00]線上", how: "" } : { lrc: S.lrc });
  }) as any;
  S.song = { id: "undoswap" } as any; S.lrc = "[00:01.00]自己的"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  await applyCandidate({ track: "x" });
  S.lines[0].t = 5; commitLines(true); await flushLyrics();
  undoLyrics(); assert.equal(S.lrc, "[00:03.00]線上"); await flushLyrics();
  undoLyrics(); assert.equal(S.lrc, "[00:01.00]自己的"); await flushLyrics();
  assert.deepEqual(puts.map(p => [p.lrc.trim(), p.manual]), [["[00:05.00]線上", undefined], ["[00:03.00]線上", undefined], ["[00:01.00]自己的", true]]);
  // 兩份一字不差：來源也要換回手動，不然之後重新辨識會蓋掉
  S.lrc = "[00:03.00]線上"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc, source: "manual" }); puts.length = 0;
  await applyCandidate({ track: "x" }); undoLyrics(); await flushLyrics();
  assert.deepEqual(puts.map(p => [p.lrc.trim(), p.manual]), [["[00:03.00]線上", true]]);
}

// ---- 存的時候別的視窗已經換過，選了用這個視窗的蓋過去（或選了對方的再復原）：也不能存進對方的線上歌詞那一份
for (const answer of [true, false]) {
  const theirs = "[00:03.00]別的視窗套用的"; let server = "[00:01.00]原本", last: any;
  globalThis.confirm = () => answer;
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    const no = conflict(o, server); if (no) return no;
    last = JSON.parse(o.body as string); server = last.lrc; return json({});
  }) as any;
  S.song = { id: "over" + answer } as any; S.lrc = server; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: server });
  server = theirs; onLrcInput("[00:02.00]這個視窗"); await flushLyrics();
  if (!answer) { assert.equal(S.lrc, theirs); undoLyrics(); await flushLyrics(); }
  assert.deepEqual([server, last.manual], ["[00:02.00]這個視窗", true], String(answer));
}

// ---- 對齊期間歌詞改過：伺服器沒有換上，留著結果。畫面留著改過的、說清楚，按「改用對齊結果」才換，換了還能復原
for (const run of [align, alignLocal]) {
  const mine = "[00:04.00]等的時候改的", aligned = "[00:05.00]對齊的";
  let server = "[00:01.00]原本", kept = false, release: (() => void) | undefined;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = () => new Promise<void>(r => (release = r));
    if (u.endsWith("/claude/align")) { await wait(); kept = true; return json({ lrc: aligned, saved: false, usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "j" });
    if (u === "/api/jobs/j") { await wait(); kept = true; return json({ status: "done", skipped: true, step: "沒有換上" }); }
    if (u.endsWith("/lyrics/use")) { assert.equal(JSON.parse(o.body as string).which, "aligned"); kept = false; server = aligned; return json({ lrc: aligned }); }
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; server = JSON.parse(o.body as string).lrc; }
    return json({ lrc: server, jobs: [], ...(kept ? { aligned: true } : {}) });
  }) as any;
  S.song = { id: "later" + run.name } as any; S.lrc = server; LP.ref = "原本"; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const done = run(); while (!release) await tick();
  onLrcInput(mine); await flushLyrics();
  release(); await done; await sleep(10);
  assert.deepEqual([S.lrc, server, LP.useAligned, LP.alignDone, LP.alignBusy], [mine, mine, true, false, false], run.name);
  assert.match(LP.alignState, /沒有換上.*「改用對齊結果」/);
  await useLyrics("aligned"); await sleep(10);
  assert.deepEqual([S.lrc, server, LP.useAligned, LP.alignState], [aligned, aligned, false, ""], run.name);
  undoLyrics(); assert.equal(S.lrc, mine); await flushLyrics(); assert.equal(server, mine);
}

// ---- 對齊做完那一刻才改、還沒存：伺服器已經換上，先問再換；留著的存回去
for (const run of [align, alignLocal]) for (const answer of [false, true]) {
  const mine = "[00:04.00]剛打的字", aligned = "[00:05.00]對齊的";
  let server = "[00:01.00]原本", kept = false, release: (() => void) | undefined, asked = 0, puts = 0;
  globalThis.confirm = () => (asked++, answer);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = async () => { await new Promise<void>(r => (release = r)); server = aligned; };
    if (u.endsWith("/claude/align")) { await wait(); return json({ lrc: aligned, usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "j" });
    if (u === "/api/jobs/j") { await wait(); return json({ status: "done" }); }
    if (o.method === "PUT") {
      const no = conflict(o, server); if (no) return no;
      const put = JSON.parse(o.body as string);
      kept ||= server === aligned && !!put.manual;   // 同 put_lyrics：蓋掉的是剛對齊好的，先留著
      server = put.lrc; puts++;
    }
    return json({ lrc: server, jobs: [], source: server === aligned ? "aligned" : "manual", ...(kept ? { aligned: true } : {}) });
  }) as any;
  S.song = { id: `edge${run.name}${answer}` } as any; S.lrc = server; LP.ref = "原本"; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const done = run(); while (!release) await tick();
  onLrcInput(mine);
  release(); await done; await flushLyrics(); await sleep(10); await flushLyrics();
  assert.equal(asked, 1, run.name);
  if (answer) { assert.match(S.lrc, /對齊的/); assert.deepEqual([puts, LP.srcName], [0, "本機對齊的歌詞"]); undoLyrics(); assert.equal(S.lrc, mine); await flushLyrics(); await sleep(10); }
  assert.deepEqual([S.lrc, server], [mine, mine], `${run.name} ${answer}`);
  assert.equal(LP.useAligned, true, run.name);   // 對齊結果留著（Claude 的付過費），按鈕也出現；換上後馬上復原也一樣
  if (!answer) assert.match(LP.alignState, /沒有換上.*「改用對齊結果」/);
}

// ---- 打點打到一半時對齊做完：不跳詢問（正在按的空白鍵會按到「確定」）、不換，接著打完；對齊結果留著（全面審查）
// same：打的那一下和原本的時間一樣，歌詞看起來沒變（Codex 審查）
// armed：按對齊前就開了打點、還沒打：沒有問過，不算同意放棄（Codex 審查）
// agreed：打到一半才按對齊、同意放棄，等的時候又打了一下：同意的不包括這一下（review-hub 審查）
// undone：又打了一下再按「復原」，歌詞和同意時一樣：也不算（Codex 審查）
// moved：同意之後按了 ±0.1、沒有再打：歌詞不是同意時那一份了，也不算（review-hub 審查）
for (const run of [align, alignLocal]) for (const how of ["", "same", "armed", "agreed", "undone", "moved"]) {
  const same = how === "same" || how === "armed", one = same || how === "undone" || how === "moved";   // one：最後只打了一句
  const old = same ? "[00:00.00]一\n二\n三\n" : "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", aligned = "[00:05.00]一\n[00:06.00]二\n[00:07.00]三";
  let server = old, kept = false, release: (() => void) | undefined;
  const agreed = how === "agreed" || how === "undone" || how === "moved";
  let asks = agreed ? 1 : 0;
  globalThis.confirm = () => { if (asks-- > 0) return true; throw new Error("打點中不能跳對話框"); };
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = async () => { await new Promise<void>(r => (release = r)); server = aligned; };
    if (u.endsWith("/claude/align")) { await wait(); return json({ lrc: aligned, usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "jt" });
    if (u === "/api/jobs/jt") { await wait(); return json({ status: "done" }); }
    if (o.method === "PUT") {
      const no = conflict(o, server); if (no) return no;
      const put = JSON.parse(o.body as string);
      kept ||= server === aligned && !!put.manual;
      server = put.lrc;
    }
    return json({ lrc: server, jobs: [], source: server === aligned ? "aligned" : "manual", ...(kept ? { aligned: true } : {}) });
  }) as any;
  S.song = { id: `taplate${run.name}${how}` } as any; S.lrc = old; LP.ref = "一\n二\n三"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  if (how === "armed") tapStart();
  if (agreed) { tapStart(); S.t = 11; tapHit(); }
  if (how === "undone") { S.lines[0].t += 0.1; commitLines(true); await flushLyrics(); }   // 下一下自己算一步復原
  const done = run(); while (!release) await tick();
  tapStart();   // 已經在打的話不會重來
  if (how === "moved") { S.lines[0].t += 0.1; commitLines(true); }
  else if (agreed) { S.t = 12; tapHit(); if (how === "undone") { undoLyrics(); assert.equal(LP.tapNext, "二"); } }
  else if (same) { S.t = 0; tapHit(); assert.equal(S.lrc, old); }
  else { S.t = 11; tapHit(); S.t = 12; tapHit(); }
  const part = S.lrc;
  release(); await done;
  assert.deepEqual([S.lrc, LP.tapOn, LP.tapNext], [part, true, one ? "二" : "三"], `${run.name} ${how}`);
  assert.match(LP.alignState, /沒有換上.*「改用對齊結果」/);
  S.t = 13; tapHit(); if (one) { S.t = 14; tapHit(); }
  await flushLyrics(); await sleep(10);
  assert.deepEqual([LP.tapOn, server, kept, LP.useAligned], [false, S.lrc, true, true], `${run.name} ${how}`);
  assert.ok(S.lrc.startsWith(part.split("\n").slice(0, one ? 1 : 2).join("\n")));
}

// ---- 對齊時同意放棄打到一半的，等的時候又按匯入、這次選了不要：對齊的同意還算數，做完照樣換上（Codex 審查）
for (const run of [align, alignLocal]) {
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", aligned = "[00:05.00]一\n[00:06.00]二\n[00:07.00]三";
  let server = old, release: (() => void) | undefined;
  const answers = [true, false];
  globalThis.confirm = () => answers.shift()!;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = async () => { await new Promise<void>(r => (release = r)); server = aligned; };
    if (u.endsWith("/claude/align")) { await wait(); return json({ lrc: aligned, usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "jd" });
    if (u === "/api/jobs/jd") { await wait(); return json({ status: "done" }); }
    if (o.method === "PUT") server = JSON.parse(o.body as string).lrc;
    return json({ lrc: server, jobs: [], source: server === aligned ? "aligned" : "manual" });
  }) as any;
  S.song = { id: `tapdecline${run.name}` } as any; S.lrc = old; LP.ref = "一\n二\n三"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  tapStart(); S.t = 11; tapHit();
  const done = run(); while (!release) await tick();
  await importLrcFile(new File(["[00:07.00]別的"], "x.lrc"));
  release(); await done; await flushLyrics();
  assert.deepEqual([S.lrc, server, LP.tapOn, answers], [aligned, aligned, false, []], run.name);
}

// ---- 對齊時還沒打點，等的時候才打、按匯入並同意放棄：同意的是匯入，對齊先做完不能換上；匯入做完照樣換上（review-hub 審查）
for (const run of [align, alignLocal]) {
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", aligned = "[00:05.00]一\n[00:06.00]二\n[00:07.00]三", file = "[00:09.00]匯入的";
  let server = old, asks = 0, release: (() => void) | undefined, imported: (() => void) | undefined;
  globalThis.confirm = () => { asks++; return true; };   // 只該問匯入那一次
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = async () => { await new Promise<void>(r => (release = r)); server = aligned; };
    if (u.endsWith("/claude/align")) { await wait(); return json({ lrc: aligned, usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "ji" });
    if (u === "/api/jobs/ji") { await wait(); return json({ status: "done" }); }
    if (u.endsWith("/lyrics/import")) { await new Promise<void>(r => (imported = r)); server = file; return json({ lrc: file }); }
    if (o.method === "PUT") server = JSON.parse(o.body as string).lrc;
    return json({ lrc: server, jobs: [], source: server === aligned ? "aligned" : "manual" });
  }) as any;
  S.song = { id: `tapother2${run.name}` } as any; S.lrc = old; LP.ref = "一\n二\n三"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  const done = run(); while (!release) await tick();
  tapStart(); S.t = 11; tapHit();
  const part = S.lrc, importing = importLrcFile(new File([file], "x.lrc"));
  while (!imported) await tick();
  release(); await done;
  assert.deepEqual([S.lrc, LP.tapOn, asks], [part, true, 1], run.name);
  imported(); await importing; await flushLyrics();
  assert.deepEqual([S.lrc, LP.tapOn, asks], [file, false, 1], run.name);
}

// ---- 同意之後按了 ±0.1，存檔時發現別的視窗改過、選了用那一份：不是同意時那一份了，打好的要用「復原」拿得回來（review-hub 審查）
{
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", other = "[00:08.00]另一個視窗";
  let server = old, release: (() => void) | undefined;
  const answers = [true, false, false];
  globalThis.confirm = () => answers.shift()!;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/claude/align")) { await new Promise<void>(r => (release = r)); return json({ lrc: "[00:05.00]對齊的", saved: false, usage: {} }); }
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; server = JSON.parse(o.body as string).lrc; }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "tapmoved" } as any; S.lrc = old; LP.ref = "一\n二\n三"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  tapStart(); S.t = 10; tapHit();
  const done = align(); while (!release) await tick();
  S.lines[0].t += 0.1; commitLines(true);
  const part = S.lrc;
  server = other;
  await saveLyrics();
  assert.deepEqual([S.lrc, LP.tapOn], [other, false]);
  undoLyrics();
  assert.equal(S.lrc, part);
  release(); await done; await flushLyrics();
}

// ---- 同意放棄打到一半的，換歌詞前存檔時才發現別的視窗改過、選了用那一份：復原只回到打點前，不會拿回打一半的（Codex 審查）
// 有 fail：同意過但沒換成（伺服器出錯）：那次同意不算數了，打好的要用「復原」拿得回來。more：之後又接著打；沒有就直接按「儲存歌詞」（review-hub 審查）
for (const [fail, more] of [["", false], ["import", true], ["import", false], ["align", false], ["alignLocal", false]] as const) {
  const old = "[00:01.00]一\n[00:02.00]二\n[00:03.00]三", other = "[00:08.00]另一個視窗", file = () => new File(["[00:07.00]別的"], "x.lrc");
  let server = old, answers: boolean[] = [];
  globalThis.confirm = () => answers.shift()!;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; server = JSON.parse(o.body as string).lrc; return json({}); }
    if (/\/(import|claude\/align|align\/local)$/.test(u)) return new Response(JSON.stringify({ error: "壞了" }), { status: 500, headers: { "content-type": "application/json" } });
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: `tapother${fail}${more}` } as any; S.lrc = old; LP.ref = "一\n二\n三"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  tapStart(); S.t = 10; tapHit();
  if (fail) {
    answers = [true];
    await { import: () => importLrcFile(file()), align, alignLocal }[fail]();
    assert.deepEqual([LP.tapOn, answers], [true, []], fail);
  }
  if (more) { S.t = 11; tapHit(); }
  if (more || !fail) { S.lines[0].t += 0.1; commitLines(true); }
  const part = S.lrc;
  server = other;
  answers = fail ? [false] : [true, false];
  if (fail) await saveLyrics(); else await importLrcFile(file());
  assert.deepEqual([S.lrc, LP.tapOn, answers], [other, false, []], `${fail} ${more}`);
  const back: string[] = [];
  while (UNDO.n) { undoLyrics(); back.push(S.lrc); }
  await flushLyrics();
  assert.deepEqual(fail ? back[0] : back, fail ? part : [old], `${fail} ${more}`);
  assert.equal(server, old);
}

// ---- 對齊好了，但伺服器寫不進歌詞檔（被別的程式鎖住）：結果留著，說的是真正的原因
{
  globalThis.fetch = (async (u: string) => json(u.endsWith("/claude/align")
    ? { lrc: "[00:05.00]對齊的", saved: false, why: "歌詞檔正被別的程式使用", usage: {} } : { lrc: "[00:01.00]原本", jobs: [], aligned: true })) as any;
  S.song = { id: "locked" } as any; S.lrc = "[00:01.00]原本"; LP.ref = "原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  await align(); await sleep(10);
  assert.deepEqual([S.lrc, LP.useAligned], ["[00:01.00]原本", true]);
  assert.match(LP.alignState, /歌詞檔正被別的程式使用，沒有換上.*「改用對齊結果」/);
}

// ---- 歌曲庫裡沒有地方存（歌刪掉了、換了歌曲庫、檔案寫不進去）：付費的對齊結果在下載資料夾，說清楚在哪裡；畫面、打點到一半的都不動，也不多存
for (const during of ["edited", "tap", "song", "lib", "nopath"]) {
  const old = "[00:01.00]一\n[00:02.00]二", mine = "[00:04.00]等的時候改的"; let release: (() => void) | undefined;
  const puts: string[] = [], at = String.raw`D:\下載\甲歌（Claude 對齊）.lrc`;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/claude/align")) { await new Promise<void>(r => (release = r)); return json({ lrc: "[00:05.00]對齊的", saved: false, why: "這首歌已經刪除", path: during === "nopath" ? "" : at, usage: {} }); }
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string).lrc);
    return json({ lrc: puts.at(-1) ?? old, jobs: [] });
  }) as any;
  S.song = { id: "lost" + during, title: "甲歌" } as any; S.lrc = old; LP.ref = "一\n二"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  const done = align(); while (!release) await tick();
  if (during === "edited") { onLrcInput(mine); await flushLyrics(); }
  if (during === "tap") { tapStart(); await sleep(10); tapHit(); }
  if (during === "song") { S.song = { id: "other" } as any; S.lrc = "別首"; }
  if (during === "lib") bumpLibGen();
  const lrc = S.lrc, n = UNDO.n;
  toasts.length = 0; release(); await done; await sleep(10); await flushLyrics();
  assert.deepEqual([S.lrc, UNDO.n, tapping(), puts], [lrc, n, during === "tap", during === "edited" ? [mine] : []], during);
  const said = during === "song" || during === "lib" ? toasts.find(t => t.startsWith("「甲歌」")) ?? "" : LP.alignState;
  assert.ok(said.includes("這首歌已經刪除，沒有換上；" + (during === "nopath" ? "結果沒有存到，請按「換歌詞」裡的「複製對齊結果」" : `結果存在 ${at}，可以用「匯入歌詞檔」換上`)), `${during} ${said}`);
  if (during === "tap") { globalThis.confirm = () => true; endTap(); await flushLyrics(); }
  assert.equal(LP.lost, during === "nopath" ? "[00:05.00]對齊的" : "", during);
  if (during === "nopath") {   // 哪裡都沒存到：留到複製走為止，關視窗前會問；沒有複製成功還在
    const copied: string[] = []; let ok = false;
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t: string) => { if (!ok) throw new Error("沒有焦點"); copied.push(t); } } });
    assert.equal(lyricsAtRisk(), "歌詞還沒存好");
    await copyLost(); assert.equal(LP.lost, "[00:05.00]對齊的");
    ok = true; await copyLost();
    assert.deepEqual([copied, LP.lost, lyricsAtRisk()], [["[00:05.00]對齊的"], "", ""]);
  }
}

// ---- 對齊剛做完就按「改用對齊結果」：做完時讀的歌詞狀態比換上之後讀的還晚回來，不能把按鈕又放回去
{
  const old = "[00:01.00]原本", aligned = "[00:05.00]對齊的"; let slow: (() => void) | undefined, hold = false, used = false;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string) => {
    if (u.endsWith("/claude/align")) { hold = true; return json({ lrc: aligned, saved: false, why: "", usage: {} }); }
    if (u.endsWith("/lyrics/use")) { used = true; return json({ lrc: aligned }); }
    const now = json({ lrc: used ? aligned : old, source: used ? "claude" : "manual", jobs: [], ...(used ? {} : { aligned: true }) });
    if (hold && u.endsWith("/lyrics")) { hold = false; await new Promise<void>(r => (slow = r)); }
    return now;
  }) as any;
  S.song = { id: "stale" } as any; S.lrc = old; LP.ref = "原本"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  await align(); while (!slow) await tick();
  await useLyrics("aligned");
  slow(); await sleep(10);
  assert.deepEqual([S.lrc, LP.useAligned, LP.srcName], [aligned, false, "Claude 對齊的歌詞"]);
}

// ---- 別的視窗套用了線上歌詞，這個視窗選了照樣對齊：畫面上還是舊的那份，等的時候改的字不能存進線上歌詞那一份（Codex 審查）
for (const run of [align, alignLocal]) {
  const old = "[00:01.00]原本"; let server = old, release: (() => void) | undefined;
  const puts: any[] = [];
  globalThis.confirm = () => true;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    const wait = () => new Promise<void>(r => (release = r));
    if (/align$|align\/local$/.test(u)) { const no = conflict(o, server); if (no) return no; }
    if (u.endsWith("/claude/align")) { await wait(); return json({ lrc: "[00:05.00]對齊的", saved: false, why: "", usage: {} }); }
    if (u.endsWith("/align/local")) return json({ job: "foreign" });
    if (u === "/api/jobs/foreign") { await wait(); return json({ status: "done", skipped: true }); }
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; puts.push(JSON.parse(o.body as string)); server = puts.at(-1).lrc; }
    return json({ lrc: server, jobs: [], aligned: true });
  }) as any;
  S.song = { id: "foreign" + run.name } as any; S.lrc = old; LP.ref = "原本"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  server = "[00:03.00]線上版";
  const done = run(); while (!release) await tick();
  onLrcInput("[00:01.00]改一個字"); await flushLyrics();
  onLrcInput("[00:01.00]又改一個字"); await flushLyrics();   // 存過之後伺服器上就是這個視窗的了
  assert.deepEqual(puts.map(p => p.manual), [true, undefined], run.name);
  release(); await done;
  assert.match(LP.alignState, /等待期間歌詞改過，沒有換上/);
}

// ---- 本機對齊剛換上，別的視窗又換成別份：讀到的不是對齊的結果，不能說「對齊完成」也不能換上畫面
for (const kept of [true, false]) {
  const old = "[00:01.00]原本"; let aligned = false;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string) => {
    if (u.endsWith("/align/local")) return json({ job: "swapped" + kept });
    if (u.startsWith("/api/jobs/")) { aligned = true; return json({ status: "done" }); }
    return json({ lrc: aligned ? "[00:03.00]別的視窗套用的" : old, source: "online", jobs: [], ...(aligned && kept ? { aligned: true } : {}) });
  }) as any;
  S.song = { id: "swapped" + kept } as any; S.lrc = old; LP.ref = "原本"; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  await alignLocal();
  assert.deepEqual([S.lrc, LP.alignDone, UNDO.n], [old, false, 0]);
  assert.match(LP.alignState, kept ? /沒有換上.*「改用對齊結果」/ : /歌詞又改過了，畫面沒有換/);
}

// ---- 換歌詞、對齊前等存檔或問伺服器時改用別的歌曲庫：同 ID 的是另一首，不送、也不拿那邊的歌詞來問
for (const [how, run] of Object.entries(runs)) for (const at of ["save", "ask"]) {
  let release: (() => void) | undefined; const after: string[] = [];
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (release) after.push(u);
    const swap = /lyrics\/(use|apply|import)$|\/align\/local$|claude\/align$/.test(u);
    if (at === "ask" && swap) return conflict(o, "[00:03.00]別的視窗")!;
    if (o.method === "PUT" || at === "ask" && u.endsWith("/lyrics")) await new Promise<void>(r => (release = r));
    return json({ lrc: "[00:07.00]另一個歌曲庫的", jobs: [] });
  }) as any;
  S.song = { id: `lib${how}${at}` } as any; S.lrc = "[00:01.00]原本"; LP.ref = "原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  if (at === "save") onLrcInput("[00:02.00]改過");
  const lrc = S.lrc, done = run(); while (!release) await tick();
  bumpLibGen(); release(); await done;
  assert.equal(S.lrc, lrc, `${how} ${at}`);
  assert.deepEqual(after.filter(u => /\/(use|apply|import|local|claude\/align)$/.test(u)), [], `${how} ${at}`);
  await flushLyrics();
}

// ---- 沒存到的留著時開始打點：重送的是打點前那份，不是打到一半的；一直失敗也不會越送越大
{
  let server = "[00:01.00]一\n[00:02.00]二", down = true; const expects: string[][] = [];
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method !== "PUT") return json({ lrc: server });
    const put = JSON.parse(o.body as string); expects.push(put.expect);
    if (down) throw new TypeError("Failed to fetch");
    server = put.lrc; return json({});
  }) as any;
  S.song = { id: "taplate" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const mine = "[00:03.00]一\n[00:04.00]二"; onLrcInput(mine);
  for (let i = 0; i < 4; i++) assert.equal(await flushLyrics(), false);
  assert.deepEqual(expects.at(-1), expects[1]);
  tapStart(); await sleep(10); tapHit(); assert.notEqual(S.lrc, mine);
  down = false; assert.equal(await flushLyrics(), true);
  assert.equal(server, mine);
  globalThis.confirm = () => true; endTap(); await flushLyrics();
}

// ---- 存檔在問伺服器時，對齊那邊先問完、選了留這個視窗的：這份要再送，不能留在佇列裡沒人送（flushLyrics 會一直空轉，整頁卡死）
{
  const mine = "[00:01.00]原本", theirs = "[00:03.00]別的視窗", gets: (() => void)[] = [], puts: any[] = [];
  let server = mine, hold = true, done!: () => void, asked = 0;
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/claude/align")) {
      const no = conflict(o, server); if (no) return no;
      await new Promise<void>(r => (done = r)); return json({ lrc: "[00:05.00]對齊的", saved: false, usage: {} });
    }
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; puts.push(JSON.parse(o.body as string)); server = puts.at(-1).lrc; return json({}); }
    if (hold && u.endsWith("/lyrics")) await new Promise<void>(r => gets.push(r));
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "spin" } as any; S.lrc = mine; LP.ref = "原本"; setLines(mine); clearUndo(); applyLyrState({ lrc: mine });
  server = theirs;
  const run = align(); while (gets.length < 1) await tick();
  const saved = saveLyrics(); while (gets.length < 2) await tick();   // 內容沒變也會送
  gets[0](); while (!done) await tick();   // 對齊那邊問過了
  hold = false; gets[1]();
  assert.equal(await saved, true);
  assert.deepEqual([server, asked, puts.map(p => [p.lrc, p.manual])], [mine, 1, [[mine, true]]]);
  done(); await run;
}

// ---- 存檔在問伺服器時改用別的歌曲庫：讀到的是另一個歌曲庫的歌詞，不能拿來問，也不能留在佇列裡空轉
{
  let answer: (() => void) | undefined;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") return conflict(o, "[00:03.00]別的視窗") || json({});
    await new Promise<void>(r => (answer = r)); return json({ lrc: "[00:07.00]另一個歌曲庫的" });
  }) as any;
  S.song = { id: "othlib" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]改過"); toasts.length = 0;
  const saved = flushLyrics(); while (!answer) await tick();
  bumpLibGen(); answer();
  assert.deepEqual([await saved, unsavedLyrics("othlib"), lyricsAtRisk()], [false, undefined, ""]);
  assert.ok(toasts.some(t => t.includes("別的歌曲庫")), toasts.join());
}

// ---- 同上，而且剛改的已經送出、還沒回（"PUT"）或正在問伺服器（"GET"）時對齊的結果先回來：只問一次，照答的做
for (const [at, yes] of [["GET", true], ["GET", false], ["PUT", true], ["PUT", false]] as const) {
  const mine = "[00:04.00]剛打的字", aligned = "[00:05.00]對齊的";
  let server = "[00:01.00]原本", release: (() => void) | undefined, answer: (() => void) | undefined, hold = false, asked = 0;
  globalThis.confirm = () => (asked++, yes);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/claude/align")) { await new Promise<void>(r => (release = r)); return json({ lrc: aligned, usage: {} }); }
    const no = o.method === "PUT" && conflict(o, server);
    if (hold && u.endsWith("/lyrics") && (o.method || "GET") === at) { hold = false; await new Promise<void>(r => (answer = r)); }
    if (no) return no;
    if (o.method === "PUT") { server = JSON.parse(o.body as string).lrc; return json({}); }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "once" + at + yes } as any; S.lrc = server; LP.ref = "原本"; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const done = align(); while (!release) await tick();
  onLrcInput(mine); server = aligned; hold = true;
  const saved = flushLyrics(); while (!answer) await tick();
  release(); await done; answer(); await saved; await flushLyrics();
  assert.deepEqual([asked, S.lrc.includes("對齊的"), server], [1, yes, S.lrc], `${at} ${yes}`);
}

// ---- 上一個歌曲庫的還留著沒送：不算這個歌曲庫裡同 ID 那首的。知道的是這邊的歌詞，存檔不會多問；自動對齊做完照樣換上
{
  const puts: any[] = []; let server = "[00:07.00]這邊的";
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { const no = conflict(o, server); if (no) return no; puts.push(JSON.parse(o.body as string)); server = puts.at(-1).lrc; }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "samelib" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  onLrcInput("[00:02.00]改過"); bumpLibGen();
  S.lrc = server; setLines(server); applyLyrState({ lrc: server });
  server = "[00:08.00]這邊的"; await showAligned("samelib");
  assert.equal(S.lrc, server);
  onLrcInput("[00:09.00]這邊的"); assert.equal(await flushLyrics(), true);
  assert.deepEqual(puts.map(p => p.lrc), ["[00:09.00]這邊的"]);
}

// ---- 換歌詞還沒回來時自動對齊做完了：先不換上，不然回來時會以為使用者又改過
{
  const old = "[00:01.00]原本"; let release: (() => void) | undefined, server = old;
  globalThis.confirm = () => { throw new Error("不用問"); };
  globalThis.fetch = (async (u: string) => {
    if (u.endsWith("/lyrics/use")) { await new Promise<void>(r => (release = r)); return json({ lrc: "[00:09.00]換上的" }); }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "midswap" } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old });
  const done = useLyrics("online"); while (!release) await tick();
  server = "[00:02.00]原本"; await showAligned("midswap");
  assert.equal(S.lrc, old);
  release(); await done;
  assert.equal(S.lrc, "[00:09.00]換上的");
}

// ---- 辨識語言連續改兩次：一次存一個，畫面和伺服器都是後選的；失敗退回真的存著的；同時重讀歌詞狀態也不能蓋掉
{
  let server: string | null = null; const sent: { lang: string | null; ok: () => void; fail: () => void }[] = [];
  let hold: Promise<void> | undefined, reads = 0;
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
    if (o.method === "PATCH") {
      assert.ok(o.signal, "要有逾時：一次卡住，後面的都會一直等");
      const lang = JSON.parse(o.body as string).lyrics_language;
      return new Promise<Response>(r => sent.push({ lang, ok: () => { server = lang; r(json({})); },
        fail: () => r(new Response(JSON.stringify({ error: "存不進去" }), { status: 500, headers: { "content-type": "application/json" } })) }));
    }
    const old = { lrc: "[00:01.00]a", language: "zh", song_language: server };
    if (hold && !o.method && _u.endsWith("/lyrics")) { reads++; await hold; }   // 只有重讀歌詞狀態晚回來
    return json({ ...old, jobs: [] });
  }) as any;
  const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };
  S.song = { id: "lang" } as any; S.lrc = "[00:01.00]a"; setLines(S.lrc); clearUndo();
  applyLyrState({ lrc: S.lrc, language: "zh", song_language: null });
  let both = [setLyrLang("zh"), setLyrLang("ja")]; await settle();
  assert.deepEqual(sent.map(s => s.lang), ["zh"]);   // 第二次等第一次存完才送
  sent[0].ok(); await settle(); assert.equal(LP.lang, "ja");
  sent[1].ok(); await Promise.all(both);
  assert.deepEqual([server, LP.lang, KS.langUser, KS.lang], ["ja", "ja", "ja", "ja"]);
  both = [setLyrLang("zh"), setLyrLang("en")]; await settle();   // 兩次都失敗：退回存著的 ja，不是中間的 zh
  sent[2].fail(); await settle(); sent[3].fail(); await Promise.all(both);
  assert.deepEqual([server, LP.lang, KS.langUser], ["ja", "ja", "ja"]);
  let release!: () => void; hold = new Promise(r => (release = r));
  S.lrc = "[00:02.00]a"; saveLyricsSoon(); flushLyrics(); await settle();   // 存完歌詞會重讀狀態：讀到的是改語言之前的
  assert.equal(reads, 1);   // 改語言之前就讀了
  const change = setLyrLang("zh"); await settle(); sent[4].ok(); await change;
  release(); await settle(); hold = undefined;
  assert.deepEqual([server, LP.lang, KS.langUser], ["zh", "zh", "zh"]);
  both = [setLyrLang("ja"), setLyrLang("en")]; await settle();   // 先成功、後失敗：讀音也要跟著退回的語言
  sent[5].ok(); await settle(); sent[6].fail(); await Promise.all(both);
  assert.deepEqual([server, LP.lang, KS.langUser, KS.lang], ["ja", "ja", "ja", "ja"]);
  const away = setLyrLang("en"); await settle();   // 等存檔時換了歌：不能寫到別首的讀音
  S.song = { id: "other" } as any; applyLyrState({ lrc: "", language: "zh", song_language: null });
  sent[7].ok(); await away;
  assert.deepEqual([server, LP.lang, KS.langUser, KS.lang], ["en", "__cfg", null, "zh"]);
  both = [setLyrLang("ja"), setLyrLang("en")]; await settle();   // 排著的時候改用別的歌曲庫：後面那次不送
  bumpLibGen(); sent[8].ok(); await Promise.all(both);
  assert.equal(sent.length, 9);
  // 重開同一首、換上對齊結果的途中改了語言：歌詞是改之前讀的，畫面和讀音還是剛存的
  for (const how of ["reopen", "aligned"]) {
    let free!: () => void; const wait = new Promise<void>(r => (free = r));
    const old = "[00:01.00]a";
    S.song = { id: how } as any; S.lrc = old; setLines(old); clearUndo(); applyLyrState({ lrc: old, song_language: "zh" });
    globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
      if (o.method === "PATCH") return json({});
      if (u.endsWith("/variant")) throw new Error("沒有音訊");
      if (u.endsWith("/lyrics")) { await wait; return json({ lrc: "[00:02.00]a", song_language: "zh" }); }
      return json({ id: how, hop: 0.01, midi: [], notes: [], takes: [], jobs: [] });
    }) as any;
    const done = how === "reopen" ? openSong(how).catch(() => {}) : showAligned(how);
    await settle(); await setLyrLang("ja"); free(); await done;
    assert.deepEqual([S.lrc, LP.lang, KS.langUser], ["[00:02.00]a", "ja", "ja"], how);
  }
  // 沒回應：用中文說；很舊的瀏覽器沒有 AbortSignal.timeout，照樣存得進去
  const realTimeout = AbortSignal.timeout;
  globalThis.fetch = (async () => { throw new DOMException("The operation timed out.", "TimeoutError"); }) as any;
  toasts.length = 0; await setLyrLang("ja");
  assert.deepEqual(toasts, ["辨識語言沒有回應，可能沒有存到"]);
  let patched = 0;
  globalThis.fetch = (async (_u: string, o: RequestInit = {}) => { if (o.method === "PATCH") patched++; return json({}); }) as any;
  try { (AbortSignal as any).timeout = undefined; await setLyrLang("ja"); } finally { AbortSignal.timeout = realTimeout; }
  assert.equal(patched, 1);
  // 語言還在存就按「重新辨識」：等存好才送；沒存到就不送，之後再按照常送
  const order: string[] = []; let pass = true;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PATCH") { await tick(); order.push(JSON.parse(o.body as string).lyrics_language); return pass ? json({}) : new Response(JSON.stringify({ error: "存不進去" }), { status: 500, headers: { "content-type": "application/json" } }); }
    if (u.endsWith("/process")) order.push("process");
    return json({ jobs: [] });
  }) as any;
  const picks = [setLyrLang("ja"), setLyrLang("zh")]; await redoLyrics(); await Promise.all(picks);
  assert.deepEqual(order, ["ja", "zh", "process"]);
  order.length = 0; pass = false;
  const bad = setLyrLang("en"); await redoLyrics(); await bad;
  assert.deepEqual(order, ["en"]);
  await redoLyrics();
  assert.deepEqual(order, ["en", "process"]);
  // 不會被換掉的歌詞：要說新的結果在哪裡看，不然做完一字未變，看起來像沒做
  for (const [source, lrc, kept] of [["online", "[00:01.00]一", true], ["manual", "[00:01.00]一", true], ["whisper", "[00:01.00]一", false], ["online", "", false], [null, "", false]] as const) {
    applyLyrState({ source, lrc }); S.lrc = lrc; toasts.length = 0;
    await redoLyrics();
    assert.deepEqual(toasts.map(t => /不會換掉.*改用辨識結果/.test(t)), [kept], `${source} ${lrc}`);
  }
  // 送出去、還沒回來就換到另一首：說的是按下去的那首
  applyLyrState({ source: "manual", lrc: "[00:01.00]一" }); S.lrc = "[00:01.00]一"; toasts.length = 0;
  const pressed = redoLyrics(); applyLyrState({ source: "whisper", lrc: "[00:01.00]二" }); await pressed;
  assert.match(toasts[0], /不會換掉/);
}

// ---- 對齊過、但時間被清掉的歌詞：不能說「不用再對齊」
{
  const aligned = { source: "manual", align_method: "mms", aligned_at: 1700000000 };
  applyLyrState({ ...aligned, lrc: "[00:01.00]一句" }); assert.match(LP.alignedText, /已經用「本機對齊」對齊過/);
  applyLyrState({ ...aligned, lrc: "一句\n第二句" }); assert.equal(LP.alignedText, "");
  applyLyrState({ ...aligned, lrc: "一句\n第二句\n[00:05.00]" }); assert.equal(LP.alignedText, "");   // 只有時間、沒有字的行：練唱畫面照樣是空白
}

// ---- 重新對齊、結果和原本一樣，接著改一個字：退回修改時不能清掉「需檢查」、也不能存成手動編輯（伺服器會當成換掉對齊結果，一樣清掉）；再退一步才是退掉對齊
{
  const puts: any[] = [], before = "[00:03.00]一句", lrc = "[00:01.00]一句";
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string));
    return json(u.endsWith("/claude/align") ? { lrc, usage: {} } : { lrc, jobs: [] });
  }) as any;
  const undo = async () => { puts.length = 0; undoLyrics(); await flushLyrics(); return [S.lrc, ...puts.map(p => [p.lrc, !!p.clear_check, !!p.manual]), LP.alignDone]; };
  for (const saved of [false, true]) {
    S.song = { id: "same" } as any; S.lrc = before; setLines(before); clearUndo(); applyLyrState({ lrc: before });
    pushUndo(false, undefined, true); S.lrc = lrc; setLines(lrc); applyLyrState({ lrc });   // 先匯入一份
    LP.ref = "一句"; await align();
    onLrcInput(lrc + "改"); if (saved) await flushLyrics();
    assert.deepEqual(await undo(), [lrc, [lrc, false, false], true], String(saved));
    assert.deepEqual(await undo(), [lrc, [lrc, true, true], false], String(saved));
    assert.deepEqual(await undo(), [before, [before, false, true], false], String(saved));
    assert.equal(UNDO.n, 0);
  }
}

// ---- 別的視窗連存兩次，先選留這個視窗的、再選用那一份：這個視窗的一直沒存到，處理過的「需檢查」要放回去
{
  let server = "[00:01.00]一", n = 0; const undone: number[] = [], answers = [true, false];
  globalThis.confirm = () => answers.shift()!;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { server = `[00:0${6 + n++}.00]一`; return conflict(o, server) ?? json({}); }   // 每次要存之前，別的視窗都剛存過
    if (u.endsWith("/resolve")) { const b = JSON.parse(o.body as string); await tick(); if (b.undo) undone.push(b.line); return json({}); }
    return json({ lrc: server, jobs: [], check_n: undone.length });
  }) as any;
  S.song = { id: "twice" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  sendCheck("twice", { line: 0, text: "一" }); S.lines[0].t = 1.5; commitLines(true);
  await flushLyrics(); await sleep(20);
  assert.deepEqual([S.lrc, n, answers.length, undone, LP.checkN], [server, 2, 0, [0], 1]);   // 面板的句數要等放回去之後再讀
}

// ---- 存檔送出後又調整一句，這時別的視窗也存了、選了用那一份：後來調整的那句不在存好的裡面，「需檢查」要放回去；存好的那句不用
{
  const other = "[00:07.00]一\n[00:08.00]二", undone: number[] = [], saved: string[] = [];
  let server = "[00:01.00]一\n[00:02.00]二", release: (() => void) | undefined;
  globalThis.confirm = () => false;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") {
      if (!release) await new Promise<void>(r => (release = r));
      const bad = conflict(o, server); if (bad) return bad;
      saved.push(JSON.parse(o.body as string).lrc); server = other; return json({});   // 存好之後別的視窗馬上又存
    }
    if (u.endsWith("/resolve")) { const b = JSON.parse(o.body as string); if (b.undo) undone.push(b.line); return json({}); }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "gap" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const fix = (line: number, t: number) => { sendCheck("gap", { line, text: S.lines[line].text }); S.lines[line].t = t; commitLines(true); };
  fix(0, 1.5);
  const first = saveLyrics(); while (!release) await tick();
  fix(1, 2.5);   // 第一次存檔還沒回來
  release(); await first; await flushLyrics(); await tick();
  assert.deepEqual([S.lrc, saved.length, undone], [other, 1, [1]]);
}

// ---- 存檔衝突時別的視窗剛好也改成一樣的，等的時候又調整了一句：那句還沒存到，下次衝突選用另外那一份時「需檢查」要放回去
{
  const other = "[00:07.00]一\n[00:08.00]二", undone: number[] = [];
  let server = "[00:01.00]一\n[00:02.00]二", step = 0;
  globalThis.confirm = () => false;
  S.song = { id: "samehit" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  const fix = (line: number, t: number) => { sendCheck("samehit", { line, text: S.lines[line].text }); S.lines[line].t = t; commitLines(true); };
  let mine = "";
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { server = ["[00:05.00]一", other][step++] ?? server; return conflict(o, server) ?? json({}); }
    if (u.endsWith("/resolve")) { const b = JSON.parse(o.body as string); if (b.undo) undone.push(b.line); return json({}); }
    if (u.endsWith("/lyrics") && step === 1 && server !== mine) { server = mine; fix(1, 2.5); }
    return json({ lrc: server, jobs: [] });
  }) as any;
  fix(0, 1.5); mine = S.lrc;
  await flushLyrics(); await flushLyrics(); await tick();
  assert.deepEqual([S.lrc, step, undone], [other, 2, [1]]);
}

// ---- 等 Claude 對齊時調整一句「需檢查」的、選留著剛改的；存檔又遇到別的視窗改過、選用那一份：那句沒存到，「需檢查」要放回去
{
  const other = "[00:07.00]一\n[00:08.00]二", undone: number[] = [];
  let server = "[00:01.00]一\n[00:02.00]二";
  globalThis.confirm = () => false;
  S.song = { id: "kept" } as any; S.lrc = server; setLines(server); clearUndo(); applyLyrState({ lrc: server });
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") { server = other; return conflict(o, server) ?? json({}); }
    if (u.endsWith("/resolve")) { const b = JSON.parse(o.body as string); if (b.undo) undone.push(b.line); return json({}); }
    if (u.endsWith("/claude/align")) {
      sendCheck("kept", { line: 1, text: "二" }); S.lines[1].t = 2.5; commitLines(true);
      return json({ lrc: server = "[00:01.20]一\n[00:02.20]二", usage: {} });
    }
    return json({ lrc: server, jobs: [] });
  }) as any;
  LP.ref = "一\n二"; await align(); await flushLyrics(); await tick();
  assert.deepEqual([S.lrc, undone], [other, [1]]);
}

// ---- 打字、刪掉、套用對齊結果、馬上又打字：打的字和對齊是兩步，復原不會連對齊一起退掉
{
  const was = "[00:01.00]一句", lrc = "[00:05.00]一句";
  globalThis.fetch = (async () => json({ lrc, jobs: [] })) as any;
  S.song = { id: "typed" } as any; S.lrc = was; setLines(was); clearUndo(); applyLyrState({ lrc: was });
  onLrcInput(was + "x"); onLrcInput(was);
  await flushLyrics();
  await useLyrics("aligned");
  assert.equal(S.lrc, lrc);
  onLrcInput(lrc + "y"); undoLyrics();
  assert.equal(S.lrc, lrc);
  undoLyrics();
  assert.equal(S.lrc, was);
  await flushLyrics();
}

// ---- 單一個字對準（九宮格 5）：標點不算字，不會擋住或被推開；不能超過下一句
{
  globalThis.fetch = (async () => json({})) as any;
  const go = (at: number, from: boolean, last = 2.5) => {
    S.lines = [["你，好啊", [1, 1, 2, last]], ["下一句", [3, 3.2, 3.4]]].map(([text, ts]: any) =>
      ({ text, t: ts[0], end: ts[0] + 1, chars: [...text].map((c: string, i: number) => ({ c, t: ts[i], sp: false })) })) as any;
    S.lrc = ""; S.t = at; S.speed = 1; charAdjust(from);
    return S.lines[0].chars!.map(u => u.t);
  };
  S.song = { id: "char" } as any; S.playing = false;
  assert.deepEqual(go(1.38, false), [1.3, 1.3, 2, 2.5]);   // 「你」往後：逗號跟著
  assert.deepEqual(go(1.68, false), [1, 1, 1.6, 2.5]);   // 「好」往前：逗號留著
  assert.deepEqual(go(2.13, true), [1, 1, 2.05, 2.55]);   // 後面一起平移
  assert.deepEqual(go(2.2, true, 2.9), [1, 1, 2.12, 2.95]);   // 後面跟著平移的不超過下一句
  assert.equal(S.lines[1].chars![0].t, 3);
  assert.equal(go(0, false)[0], 0);   // 停在開頭按：不會變成負的
  await flushLyrics();
}

// ---- 換歌詞時別的視窗也存過，問之前這邊又改了：剛才按的不做，也不用問，改的留著
{
  const mine = "[00:02.00]剛改的";
  let release: (() => void) | undefined, asked = 0, uses = 0;
  globalThis.confirm = () => (asked++, true);
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { uses++; return conflict(o, "[00:05.00]別的視窗") ?? json({ lrc: "[00:09.00]線上" }); }
    if (o.method === "PUT") return json({});
    if (u.endsWith("/lyrics") && !release) await new Promise<void>(r => (release = r));
    return json({ lrc: "[00:05.00]別的視窗", jobs: [] });
  }) as any;
  S.song = { id: "still" } as any; S.lrc = "[00:01.00]原本"; setLines(S.lrc); clearUndo(); applyLyrState({ lrc: S.lrc });
  toasts.length = 0;
  const done = useLyrics("online"); while (!release) await tick();
  onLrcInput(mine); release(); await done;
  assert.deepEqual([asked, uses, S.lrc], [0, 1, mine]);
  assert.ok(toasts.some(t => t.includes("剛才按的沒有做")), String(toasts));
  await flushLyrics();
}

// ---- 換來源前後的歌詞一字不差，等的時候改了又換歌：不會有衝突可以問，但一樣要算手動編輯，不能存進線上歌詞那一份
{
  const text = "[00:01.00]一樣";
  let server = text, release: (() => void) | undefined, put: any;
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (u.endsWith("/lyrics/use")) { await new Promise<void>(r => (release = r)); return json({ lrc: server }); }
    if (o.method === "PUT") { put = JSON.parse(o.body as string); const no = conflict(o, server); if (no) return no; server = put.lrc; return json({}); }
    return json({ lrc: server, jobs: [] });
  }) as any;
  S.song = { id: "same" } as any; S.lrc = text; setLines(text); clearUndo(); applyLyrState({ lrc: text });
  const done = useLyrics("online"); while (!release) await tick();
  onLrcInput("[00:02.00]等的時候改的"); const saved = flushLyrics();
  S.song = { id: "next" } as any; S.lrc = "[00:01.00]另一首"; setLines(S.lrc); applyLyrState({ lrc: S.lrc });
  release(); await done; assert.equal(await saved, true);
  assert.deepEqual([server, put.manual], ["[00:02.00]等的時候改的", true]);
}

// ---- 上一步沒有真的改到內容，接著換歌詞：兩步併成一步，復原時還是要存成手動編輯
{
  const text = "[00:01.00]原本", puts: any[] = [];
  globalThis.fetch = (async (u: string, o: RequestInit = {}) => {
    if (o.method === "PUT") puts.push(JSON.parse(o.body as string));
    return json(u.endsWith("/lyrics/use") ? { lrc: "[00:03.00]線上版" } : {});
  }) as any;
  S.song = { id: "merge" } as any; S.lrc = text; setLines(text); clearUndo(); applyLyrState({ lrc: text });
  onLrcInput(text); await flushLyrics();
  await useLyrics("online"); puts.length = 0;
  assert.equal(UNDO.n, 1);
  undoLyrics(); await flushLyrics();
  assert.deepEqual(puts.map(p => [p.lrc, p.manual]), [[text, true]]);
}

console.log("歌詞面板檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
