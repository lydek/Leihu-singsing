// 練唱引擎的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F2、F7、F9 測試
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
await import("./stub-dom.mts");
const { fonts, openSong, playbackStep, S } = await import("../src/practice/engine.ts");
const { flushLyrics, LYR_SAVING, saveLyricsSoon } = await import("../src/practice/lyricsPanel.ts");

const SRC = readFileSync(new URL("../src/practice/engine.ts", import.meta.url), "utf-8").replace(/\r\n/g, "\n");
const fnBody = (name: string) => {
  const i = SRC.search(new RegExp(`^(export )?function ${name}\\(`, "m"));
  assert.ok(i >= 0, `engine.ts 找不到 function ${name}`);
  return SRC.slice(i, SRC.indexOf("\n}\n", i) + 2);
};
const tick = () => new Promise(r => setImmediate(r));
const realSetTimeout = globalThis.setTimeout;

// ---- 播放判斷：視窗被蓋住、畫面不更新時也要跑（test_playback_checks_run_on_a_timer_too）
assert.match(fnBody("bindEls"), /^\s*setInterval\(playbackTick, 250\);/m);

// ---- 過了 B 點跳回 A 點、唱完停下；停下之後照樣同步直播歌詞（test_playback_tick_ends_the_song_and_loops）
assert.equal(playbackStep(50, null, null, 100), null);   // 還沒唱完
assert.equal(playbackStep(6, 2, 5, 100), "loop");
assert.equal(playbackStep(5, 2, 5, 100), "loop");   // 剛好到 B 點
assert.equal(playbackStep(4, 2, 5, 100), null);
assert.equal(playbackStep(100, null, null, 100), "end");
assert.equal(playbackStep(100, 2, 5, 100), "loop");   // 有 A-B 循環：先跳回 A 點
{
  const body = fnBody("playbackTick");
  assert.match(body, /step === "loop"\) \{ S\.t = S\.loopA!;[^\n]*\bplay\(\);/);
  assert.match(body, /step === "end"\) \{ pause\(\);/);   // 先停下：S.playing 變 false，下一次不會再處理一次唱完
  assert.match(body, /\n {2}overlaySync\(\);\n\}$/);   // 不在 if (S.playing) 裡：停下來之後照樣同步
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

// ---- 直播歌單：視窗藏起來、計時器每秒一次時照樣算滿 30 秒；一次跳 40 秒（睡眠喚醒）不整段算
// （test_setlist_counts_play_time_when_timers_are_throttled）
{
  let NOW = 0, adds = 0;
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
}

// ---- 開歌：要開的這首還在存歌詞，等它存完才讀（test_reopening_a_song_waits_for_its_own_lyrics_save）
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

globalThis.setTimeout = realSetTimeout;
console.log("引擎檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
