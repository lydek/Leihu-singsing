// 逐字微調視窗的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_upstream_242.py 的逐字微調測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");
const { bindFineTune, closeFineTune, FT, ftEnv, ftEnvBuf, ftLoopFrame, ftMoveAcross, openFineTune } = await import("../src/practice/fineTune.ts");
const { openSong, S, setLines } = await import("../src/practice/engine.ts");
const { flushLyrics } = await import("../src/practice/lyricsPanel.ts");
const { splitUnits } = await import("../src/practice/lyrics.ts");

// ---- 歌聲音量跟著音訊走：換到同速度的另一首歌要重算（test_fine_tune_voice_envelope_follows_the_audio_buffer）
const mk = (n: number) => ({ sampleRate: 100, getChannelData: () => new Float32Array(10).fill(n) }) as any;
S.speed = 1; S.bufs = { lead: mk(0.5) };
const a = ftEnv();
S.bufs = { lead: mk(0.2) };
const b = ftEnv();
assert.notEqual(a, b);
assert.equal(ftEnv(), b);

// ---- 關掉視窗時放掉快取抓著的音訊，換歌清掉 S.bufs 後上一首才真的釋放（test_closing_fine_tune_releases_the_audio_buffer）
FT.open = true;
closeFineTune();
assert.equal(FT.open, false);
assert.equal(ftEnvBuf(), null);
assert.notEqual(ftEnv(), b);   // 重開時重算

// ---- 字移到上一句／下一句：英文詞之間留空白，中文不加（test_fine_tune_move_across_keeps_word_spaces）
let puts = 0;
globalThis.fetch = (async (_u: string, o: RequestInit = {}) => {
  assert.equal(o.method, "PUT");
  puts++;
  return new Response("{}", { headers: { "content-type": "application/json" } });
}) as any;
S.song = { id: "s" } as any;
for (const [lines, [li, i], dir, want] of [
  [["Hello", "world again"], [1, 0], -1, ["Hello world", "again"]],
  [["see you", "tomorrow"], [0, 1], 1, ["see", "you tomorrow"]],
  [["第一句", "第二句"], [1, 0], -1, ["第一句第", "二句"]],
  [["第一句", "第二句"], [0, 2], 1, ["第一", "句第二句"]],
  [["Hello", "愛你"], [1, 0], -1, ["Hello愛", "你"]],
] as [string[], [number, number], number, string[]][]) {
  S.lines = lines.map(text => ({ text, t: 1, chars: splitUnits(text).map((u, n) => ({ ...u, t: n })) })) as any;
  S.lrc = "";
  FT.sel = { li, i };
  puts = 0;
  ftMoveAcross(dir);
  await flushLyrics();
  assert.deepEqual(S.lines.map(l => l.text), want);
  assert.equal(puts, 1, String(want));   // 改完自動存檔
}

// ---- 畫面迴圈先排下一幀，畫一次出錯不會整個停住（test_fine_tune_frame_keeps_scheduling_after_an_error）
{
  const next: (() => void)[] = [];   // 排進下一幀的函式
  const rAF = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = ((f: () => void) => (next.push(f), 0)) as any;
  bindFineTune({ clientWidth: 100, clientHeight: 100, getContext() { throw new Error("畫壞了"); } } as any);
  FT.open = true;
  try {
    assert.throws(() => ftLoopFrame(), /畫壞了/);
    assert.throws(() => next[0](), /畫壞了/);   // 瀏覽器跑下一幀：照樣再排一次
  } finally { globalThis.requestAnimationFrame = rAF; FT.open = false; }
  assert.equal(next.length, 2);
  assert.ok(next.every(f => f === ftLoopFrame), "排的下一幀要是 ftLoopFrame 本身");
}

// ---- 整份歌詞換掉、換歌時關掉視窗；換歌要先關再清循環點，不然關的時候會還原成上一首的循環
// （test_fine_tune_closes_when_song_or_lyrics_change）
{
  S.song = { id: "a", title: "第一首" } as any; S.dur = 10;
  setLines("[00:01.00]第一句\n[00:03.00]第二句");
  S.loopA = 7; S.loopB = 8;
  openFineTune();
  assert.equal(FT.open, true);
  setLines("[00:02.00]換掉");
  assert.deepEqual([FT.open, S.loopA, S.loopB], [false, 7, 8]);   // 關掉時還原打開前的循環
  openFineTune();
  assert.equal(FT.open, true);
  globalThis.fetch = (async (url: string) => {
    if (url.endsWith("/variant")) throw new Error("不載音訊");   // 要看的在載入音訊之前
    const body = url.endsWith("/pitch") ? { hop: 0.01, midi: [], notes: [] } : url.endsWith("/lyrics") ? { lrc: "[00:01.00]新歌" } : { id: "b", title: "第二首" };
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  await openSong("b");
  assert.deepEqual([S.song?.id, FT.open, S.loopA, S.loopB], ["b", false, null, null]);
}

console.log("逐字微調檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
