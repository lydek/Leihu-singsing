// 逐字微調視窗的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_upstream_242.py 的逐字微調測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");
const { closeFineTune, FT, ftEnv, ftEnvBuf, ftMoveAcross } = await import("../src/practice/fineTune.ts");
const { S } = await import("../src/practice/engine.ts");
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

console.log("逐字微調檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
