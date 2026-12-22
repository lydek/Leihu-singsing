// 逐字微調視窗的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_upstream_242.py 的逐字微調測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");
const { bindFineTune, closeFineTune, FT, ftEnv, ftEnvBuf, ftLoopFrame, ftMoveAcross, ftNextCheck, ftNudge, openFineTune } = await import("../src/practice/fineTune.ts");
const { lineIndexAt, openSong, S, setLines } = await import("../src/practice/engine.ts");
const { flushLyrics, LP, resetPanel } = await import("../src/practice/lyricsPanel.ts");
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

// ---- 2.4.3：換歌時「貼上正確歌詞」框帶入這首的歌詞文字
assert.equal(LP.ref, "新歌");
// fork：一行好幾個時間的副歌展開、照演唱順序；沒有時間的句子留在原本的位置；標題資訊不帶入
for (const [lrc, want] of [
  ["[ar:某人]\n[00:10.00][01:30.00]我還是愛你\n[00:20.00]第一段", "我還是愛你\n第一段\n我還是愛你"],
  ["[00:01.00]甲\n沒有時間\n\n[00:05.00]<00:05.00>乙 <00:06.00>丙", "甲\n沒有時間\n乙 丙"],
  ["第二\n第一", "第二\n第一"],
  ["", ""],
]) { resetPanel("b", lrc); assert.equal(LP.ref, want); }

// ---- 2.4.3：句子時間比第一個字早很多時跟著第一個字；前一句拉長的尾音不算這句的音符
S.notes = [];
setLines("[00:01.00]<00:05.00>晚<00:05.50>了");
assert.equal(S.lines[0].t, 5);
S.notes = [{ s: 4, e: 5, m: 60 }];
setLines("[00:01.00]晚");
assert.equal(S.lines[0].t, 4);
// fork：跟著第一個字不能排到下一句後面（播放時會找不到下一句）；下一句自己也往後跟時照樣跟；結束時間在開頭之後
S.notes = [];
for (const [lrc, want] of [
  ["[00:01.00]<00:05.00>甲\n[00:03.00]乙", [1, 3]],
  ["[00:01.00]<00:05.00>甲\n[00:03.00]<00:06.00>乙", [5, 6]],
  ["[00:01.00]<00:05.00>甲\n[00:09.00]乙", [5, 9]],
] as [string, number[]][]) {
  setLines(lrc);
  assert.deepEqual(S.lines.map(l => l.t), want);
  want.forEach((t, i) => assert.equal(lineIndexAt(t), i, lrc));
  assert.ok(S.lines.every(l => l.end! > l.t), lrc);
}
S.notes = [{ s: 0.5, e: 3.5, m: 60 }, { s: 3.2, e: 3.6, m: 62 }, { s: 3.8, e: 4.2, m: 64 }];
setLines("[00:03.00]兩字");
assert.deepEqual(S.lines[0].chars!.map(u => u.t), [3.2, 3.8]);

// ---- 2.4.3：需檢查的句子：N 跳過去，調整過就不再標
{
  const sent: [string, any][] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    sent.push([url, o.body && JSON.parse(o.body as string)]);
    const body = url.endsWith("/align/check") ? { lines: [{ line: 1, reasons: ["長音"], low: [0] }], texts: ["第一句", "第二句"] } : {};
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "c", title: "t" } as any; S.dur = 20; S.notes = []; S.t = 0;
  setLines("[00:01.00]第一句\n[00:05.00]第二句");
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  assert.equal(FT.checkN, 1);
  ftNextCheck();
  assert.equal(FT.k, 1);
  FT.sel = { li: 1, i: 0 };
  ftNudge(0.05);
  assert.equal(FT.checkN, 0);
  assert.deepEqual(sent.find(s => s[0].endsWith("/align/check/resolve"))?.[1], { text: "第二句", line: 1 });
  closeFineTune();
  await flushLyrics();
}

// ---- fork：清單裡是全形空白的句子也標得到，resolve 送回清單的原文；字移到別句兩句都解除
{
  const sent: [string, any][] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    sent.push([url, o.body && JSON.parse(o.body as string)]);
    const body = url.endsWith("/align/check") ? { lines: [{ line: 1, reasons: ["長音"], low: [2] }], texts: ["第一句", "月　色"] } : {};
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "w", title: "t" } as any; S.t = 0;
  setLines("[00:01.00]第一句\n[00:05.00]<00:05.00>月 <00:06.00>色");
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  assert.equal(FT.checkN, 1);
  ftNextCheck();
  // 沒把握的是「色」（原文第 2 個位置，中間隔一個全形空白）：只有它底下畫紅線，選到時說是這個字，選別的字說是這句
  const red: number[] = [], chips: [string, number][] = [];
  const g: any = new Proxy({ fillStyle: "", measureText: () => ({ width: 20 }),
    fillRect(x: number) { if (this.fillStyle === "#e05050") red.push(x); },
    fillText(s: string, x: number) { chips.push([s, x]); } } as any, { get: (o, k) => o[k] ?? (() => {}) });
  bindFineTune({ clientWidth: 800, clientHeight: 500, style: {}, getContext: () => g } as any);
  const why = (i: number) => { FT.sel = { li: 1, i }; red.length = chips.length = 0; ftLoopFrame(); return FT.info.why; };
  assert.equal(why(0), "這句需檢查：長音");
  assert.equal(why(1), "這個字沒把握：長音");
  assert.equal(red.length, 1);
  assert.ok(Math.abs(chips.find(c => c[0] === "色")![1] - red[0] - 17) < 1e-6, "紅線要畫在「色」底下");   // 字置中：寬 34 的一半
  FT.sel = { li: 1, i: 0 };
  ftMoveAcross(-1);
  assert.equal(FT.checkN, 0);
  assert.deepEqual(sent.find(s => s[0].endsWith("/align/check/resolve"))?.[1], { text: "月　色", line: 1 });
  closeFineTune();
  await flushLyrics();
}

// ---- fork：副歌重複的句子照「第幾次出現」配對：前面插入、刪除別句都不會標到另一次副歌，原因也不會互換
for (const [name, lines, texts, now, want] of [
  ["前面插入", [[0, "甲"], [2, "乙"]], ["副歌", "間奏詞", "副歌"], ["新一", "新二", "新三", "副歌", "間奏詞", "副歌"], [[3, "甲"], [5, "乙"]]],
  ["前面插入、只有第二次有問題", [[2, "乙"]], ["副歌", "間奏詞", "副歌"], ["新一", "新二", "新三", "副歌", "間奏詞", "副歌"], [[5, "乙"]]],
  ["前面刪除", [[2, "甲"], [4, "乙"]], ["一", "二", "副歌", "三", "副歌"], ["副歌", "三", "副歌"], [[0, "甲"], [2, "乙"]]],
  ["次數變了：找最近的", [[4, "乙"]], ["副歌", "一", "二", "三", "副歌"], ["一", "二", "三", "副歌"], [[3, "乙"]]],
  ["改過字的不標", [[0, "甲"]], ["副歌", "一"], ["副哥", "一"], []],
] as [string, [number, string][], string[], string[], [number, string][]][]) {
  globalThis.fetch = (async (url: string) => {
    const body = url.endsWith("/align/check") ? { lines: lines.map(([line, r]) => ({ line, reasons: [r], low: [0] })), texts } : {};
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "r", title: "t" } as any; S.t = 0;
  setLines(now.map((l, i) => `[00:${String(i + 1).padStart(2, "0")}.00]${l}`).join("\n"));
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  assert.equal(FT.checkN, want.length, name);
  FT.k = -1;
  for (const [k, reason] of want) {   // 按 N 依序跳到哪一句、那句的原因
    ftNextCheck();
    ftLoopFrame();
    assert.deepEqual([FT.k, FT.info.why], [k, `這個字沒把握：${reason}`], name);
  }
  closeFineTune();
  await flushLyrics();
}

// ---- fork：副歌重複的兩句都標需檢查，前面插入歌詞之後也各配一句，不會都配到同一句
{
  globalThis.fetch = (async (url: string) => {
    const body = url.endsWith("/align/check")
      ? { lines: [{ line: 0, reasons: [], low: [0] }, { line: 2, reasons: [], low: [0] }], texts: ["副歌", "間奏詞", "副歌"] } : {};
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "r", title: "t" } as any; S.t = 0;
  setLines("[00:01.00]新一\n[00:02.00]新二\n[00:03.00]新三\n[00:04.00]副歌\n[00:05.00]間奏詞\n[00:06.00]副歌");
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  assert.equal(FT.checkN, 2);
  closeFineTune();
  await flushLyrics();
}

console.log("逐字微調檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
