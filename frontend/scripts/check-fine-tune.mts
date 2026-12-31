// 逐字微調視窗的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_upstream_242.py 的逐字微調測試
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const { toasts } = await import("./stub-dom.mts");
const { bindFineTune, closeFineTune, FT, ftAB, ftBounds, ftDown, ftEnv, ftEnvBuf, ftGo, ftLineNow, ftLoopFrame, ftMoveAcross, ftMovePtr, ftNextCheck, ftNoAB, ftNudge, ftOk, ftPlay, ftRange, ftToggleLoop, ftUndo, ftUp, matchFlags, openFineTune } = await import("../src/practice/fineTune.ts");
const { lineIndexAt, nudgeLoop, openSong, S, setLines } = await import("../src/practice/engine.ts");
const { clearUndo, flushLyrics, LP, pushUndo, resetPanel, sendCheck, UNDO, undoLyrics } = await import("../src/practice/lyricsPanel.ts");
const panel = await import("../src/practice/lyricsPanel.ts");
const { bumpLibGen } = await import("../src/lib/library.ts");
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
  [["第一句", "你！"], [1, 0], -1, ["第一句", "你！"]],   // 只剩一個字：不能搬空
] as [string[], [number, number], number, string[]][]) {
  S.lines = lines.map(text => ({ text, t: 1, chars: splitUnits(text).map((u, n) => ({ ...u, t: n })) })) as any;
  S.lrc = "";
  FT.sel = { li, i };
  puts = 0;
  ftMoveAcross(dir);
  await flushLyrics();
  assert.deepEqual(S.lines.map(l => l.text), want);
  assert.equal(puts, String(want) === String(lines) ? 0 : 1, String(want));   // 改完自動存檔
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
  // 「這句沒問題」：不用調整也能標成檢查過，歌詞時間不變；選到沒有標的句子時不做事
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  const before = JSON.stringify(S.lines), n = () => sent.filter(s => s[0].endsWith("/align/check/resolve")).length;
  FT.sel = { li: 0, i: 0 }; ftOk();
  assert.deepEqual([FT.checkN, n()], [1, 1]);
  ftNextCheck(); ftOk();
  assert.deepEqual([FT.checkN, n()], [0, 2]);
  assert.deepEqual(sent.filter(s => s[0].endsWith("/align/check/resolve"))[1][1], { text: "第二句", line: 1 });
  assert.equal(JSON.stringify(S.lines), before);
  closeFineTune();
  await flushLyrics();
}

// ---- fork：清單裡是全形空白的句子也標得到，resolve 送回清單的原文；字移到別句兩句都解除
{
  const sent: [string, any][] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    sent.push([url, o.body && JSON.parse(o.body as string)]);
    const body = url.endsWith("/align/check") ? { lines: [{ line: 1, reasons: ["長音"], low: [5] }], texts: ["第一句", "[色]月　色"] } : {};
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "w", title: "t" } as any; S.t = 0;
  setLines("[00:01.00]第一句\n[00:05.00]<00:05.00>月 <00:06.00>色");
  openFineTune();
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  assert.equal(FT.checkN, 1);
  ftNextCheck();
  // 沒把握的是「色」（原文第 5 個位置，前面有方括號、中間隔一個全形空白）：只有它底下畫紅線，選到時說是這個字，選別的字說是這句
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
  assert.deepEqual(sent.find(s => s[0].endsWith("/align/check/resolve"))?.[1], { text: "[色]月　色", line: 1 });
  closeFineTune();
  await flushLyrics();
}

// ---- fork：副歌重複的句子照「第幾次出現」配對：前面插入、刪除別句都不會標到另一次副歌，原因也不會互換
for (const [name, lines, texts, now, want] of [
  ["前面插入", [[0, "甲"], [2, "乙"]], ["副歌", "間奏詞", "副歌"], ["新一", "新二", "新三", "副歌", "間奏詞", "副歌"], [[3, "甲"], [5, "乙"]]],
  ["前面插入、只有第二次有問題", [[2, "乙"]], ["副歌", "間奏詞", "副歌"], ["新一", "新二", "新三", "副歌", "間奏詞", "副歌"], [[5, "乙"]]],
  ["前面刪除", [[2, "甲"], [4, "乙"]], ["一", "二", "副歌", "三", "副歌"], ["副歌", "三", "副歌"], [[0, "甲"], [2, "乙"]]],
  ["次數變了：找最近的", [[4, "乙"]], ["副歌", "一", "二", "三", "副歌"], ["一", "二", "三", "副歌"], [[3, "乙"]]],
  ["畫面不顯示方括號裡的字", [[0, "甲"], [1, "乙"]], ["[副歌]", "第一句[男]"], ["第一句[男]"], [[0, "乙"]]],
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
  // 往回跳：依序回到前面沒確認的句子，到第一句再往回就繞到最後一句
  for (const [k] of [...want.slice(0, -1).reverse(), ...want.slice(-1)]) { ftNextCheck(-1); assert.equal(FT.k, k, name); }
  closeFineTune();
  await flushLyrics();
}

// ---- fork：次數變了也照順序找，刪掉的那句不會標到別句（和 mms_align.flags_left 用同一份案例）
for (const [name, lines, texts, now, want] of JSON.parse(readFileSync(new URL("../../tests/flag_cases.json", import.meta.url), "utf-8")))
  assert.deepEqual(Object.fromEntries(matchFlags(lines, texts, now)), want, name);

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
  // 播放中換句（需檢查、上一句／下一句）：停下，播放位置移到新的那句；停著時按也不會自己播起來
  S.dur = 100; globalThis.AudioContext = class { currentTime = 0; } as any;
  for (const [go, k] of [[ftNextCheck, 3], [ftNextCheck, 5], [() => ftGo(1), 1]] as [() => void, number][]) {
    for (const playing of [true, false]) {
      FT.k = 0; if (k === 5) FT.k = 4;
      S.playing = playing; S.t = 50;
      go();
      assert.deepEqual([FT.k, S.playing, S.wantPlay, S.t], [k, false, false, ftRange()[0]]);
    }
  }
  closeFineTune();
  await flushLyrics();
}

// ---- fork：畫布的拖曳：字以外的地方移動播放線；Shift＋拖曳圈出 A–B 循環；按到 A–B 外面取消
{
  globalThis.fetch = (async () => new Response("{}", { headers: { "content-type": "application/json" } })) as any;
  globalThis.AudioContext = class { currentTime = 0; } as any;
  S.song = { id: "d", title: "t" } as any; S.dur = 100; S.t = 0; S.notes = [];
  setLines("[00:01.00]<00:01.00>一\n[00:05.00]<00:05.00>二\n[00:09.00]<00:09.00>三");
  const W = 832, H = 500, g: any = new Proxy({ measureText: () => ({ width: 20 }) } as any, { get: (o, k) => o[k] ?? (() => {}), set: () => true });
  bindFineTune({ clientWidth: W, clientHeight: H, style: {}, setPointerCapture() {}, getContext: () => g } as any);
  S.loopA = 40; S.loopB = 41;
  openFineTune(); ftGo(1); ftLoopFrame();
  const [t0, t1] = ftRange(), X = (t: number) => 16 + (t - t0) * (W - 32) / (t1 - t0);
  const ev = (t: number, y: number, button = 0, shiftKey = false) => ({ offsetX: X(t), offsetY: y, pointerId: 1, button, shiftKey }) as any;
  const dragTo = (a: number, b: number, y: number, shift = false) => { ftDown(ev(a, y, 0, shift)); ftMovePtr(ev((a + b) / 2, y)); ftMovePtr(ev(b, y)); ftUp(); };
  const near = (a: number | null, b: number) => assert.ok(a != null && Math.abs(a - b) < 1e-6, `${a} != ${b}`);
  const TOP = 10, MID = 200, FOOT = H - 8, ROW2 = H - 30;   // 上方時間列、旋律、下方時間列、字的第二排（這裡沒有字）
  for (const y of [TOP, MID, FOOT]) { dragTo(3, 6, y); near(S.t, 6); dragTo(6, 999, y); near(S.t, t1); }   // 拖出畫面：停在邊上
  dragTo(t1, 4, ROW2); near(S.t, 4);          // 抓播放線
  dragTo(7, 8, ROW2); near(S.t, 4);           // 字那一區沒抓到播放線：不動
  ftDown(ev(6, FOOT, 2)); ftUp(); near(S.t, 4);   // 右鍵不算
  dragTo(7, 7, MID, true); near(S.t, 7); assert.equal(FT.ab, "");   // 按著 Shift 但沒有拖：換播放位置
  dragTo(6, 3, MID, true);                    // 往左拖也可以
  assert.equal(FT.ab, "ab"); near(S.loopA, 3); near(S.loopB, 6); near(S.t, 3);
  dragTo(3, 4, FOOT); near(S.loopA, 3); near(S.t, 4);         // 播放線和 A 疊在一起：下方時間列抓到的是播放線
  dragTo(6, 7, MID); near(S.loopB, 7); near(S.loopA, 3);      // 拖 B 的邊
  dragTo(3, 6.95, MID); near(S.loopA, 6.8); near(S.t, 6.8);     // 拖 A 的邊：不會越過 B
  dragTo(6.8, 3, MID); near(S.loopA, 3);
  dragTo(5, 5, FOOT); assert.equal(FT.ab, "ab");              // A–B 裡面換位置：循環還在
  S.t = 50; S.loadingAudio = true; ftPlay(); near(S.t, 3); ftPlay(); S.loadingAudio = false;   // 播放：從 A 開始
  dragTo(9, 9, FOOT);
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["", t0, t1]);  // 按到外面：取消，回到循環三句
  near(S.t, 9);
  // 播放中拖：放開才跳過去；只按到播放線、沒移動不會跳
  S.playing = true; ftDown(ev(3, FOOT)); ftMovePtr(ev(4, FOOT)); near(S.t, 9);
  S.playing = false; ftUp(); near(S.t, 4);
  S.playing = true; ftDown(ev(4, ROW2)); S.t = 4.5; S.playing = false; ftUp(); near(S.t, 4.5);
  // 按鈕：設 A → 設 B（太近不收，A 留著）→ 取消，回到循環三句；換句也取消；關掉視窗還原打開前的循環
  S.t = 3; ftAB(); assert.deepEqual([FT.ab, S.loopA, S.loopB], ["a", 3, t1]);
  ftNoAB(); assert.deepEqual([FT.ab, FT.loop, S.loopA, S.loopB], ["", true, t0, t1]);   // 按錯了：不用設完 B 就能取消
  S.t = 3; ftAB();
  S.t = 3.1; ftAB(); assert.deepEqual([FT.ab, S.loopA], ["a", 3]);
  S.t = 5; ftAB(); assert.deepEqual([FT.ab, S.loopA, S.loopB], ["ab", 3, 5]);
  ftAB(); assert.deepEqual([FT.ab, S.loopA, S.loopB], ["", t0, t1]);
  S.t = 999; ftAB(); near(S.loopA, t1 - 0.2); ftToggleLoop();   // 停在最後面設 A：後面還留得下一小段
  assert.deepEqual([FT.ab, FT.loop], ["", true]);
  dragTo(3, 6, MID, true); ftGo(0); assert.equal(FT.ab, "");
  dragTo(2, 4, MID, true); closeFineTune(); assert.deepEqual([S.loopA, S.loopB], [40, 41]);
  S.loopA = S.loopB = null;
}

// ---- fork：復原：視窗不關，回到改的那一句、那個字；需檢查的標記（包括按「這句沒問題」的）放回來
{
  const texts = ["第一句", "第二句", "第三句", "第四句", "第五句"], tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  let list = [{ line: 1, reasons: ["長音"], low: [0] }, { line: 3, reasons: ["轉音"], low: [0] }];
  const all = [...list], sent: any[] = [];
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    const body = o.body && JSON.parse(o.body as string);
    if (url.endsWith("/resolve")) { sent.push(body); list = body.undo ? all.filter(c => list.includes(c) || c.line === body.line) : list.filter(c => c.line !== body.line); }
    return new Response(JSON.stringify(url.endsWith("/align/check") ? { lines: list, texts } : {}), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "u", title: "t" } as any; S.t = 0; clearUndo();
  const lrc = texts.map((x, i) => `[00:${String(i * 4 + 1).padStart(2, "0")}.00]${x}`).join("\n");
  S.lrc = lrc; setLines(lrc);
  openFineTune(); await tick();
  assert.equal(FT.checkN, 2);
  ftNextCheck();
  ftOk();                                   // 第二句：沒問題
  assert.deepEqual([FT.k, FT.checkN, UNDO.n], [1, 1, 1]);
  FT.sel = { li: 1, i: 1 }; const was = S.lines[1].chars![1].t!;
  ftNudge(0.05);
  ftNextCheck(); assert.equal(FT.k, 3);
  FT.sel = { li: 3, i: 0 }; ftNudge(0.05);
  assert.deepEqual([FT.checkN, UNDO.n], [0, 3]);
  await ftUndo();                           // 第四句的微移
  assert.deepEqual([FT.open, FT.k, FT.checkN, UNDO.n, S.lines[3].t], [true, 3, 1, 2, 13]);
  FT.ab = "ab"; S.loopA = 5; S.loopB = 6;
  await ftUndo();                           // 第二句的微移：跳回第二句、選回那個字
  assert.deepEqual([FT.open, FT.k, FT.sel, UNDO.n, S.lines[1].chars![1].t, FT.ab], [true, 1, { li: 1, i: 1 }, 1, was, ""]);
  FT.ab = "ab"; S.loopA = 5; S.loopB = 6;
  await ftUndo();                           // 「這句沒問題」：同一句，A–B 留著
  assert.deepEqual([FT.open, FT.k, FT.checkN, UNDO.n, FT.ab, S.loopA], [true, 1, 2, 0, "ab", 5]);
  assert.deepEqual(sent.map(b => [b.line, !!b.undo]), [[1, false], [3, false], [3, true], [1, true]]);
  await ftUndo();                           // 沒有可以復原的：視窗照樣開著
  assert.equal(FT.open, true);
  closeFineTune(); await flushLyrics();
}

// ---- fork：結尾那幾句的範圍會超過歌長：B 停在歌曲結尾，播完再按播放回到 A，不是整首歌的開頭
{
  S.song = { id: "e", title: "t" } as any; S.dur = 10; S.t = 0; S.notes = [];
  setLines("[00:01.00]<00:01.00>一\n[00:04.00]<00:04.00>二\n[00:07.00]<00:07.00>三");
  openFineTune(); ftGo(1);
  const [t0, t1] = ftRange(), X = (t: number) => 16 + (t - t0) * 800 / (t1 - t0), ev = (t: number) => ({ offsetX: X(t), offsetY: 200, pointerId: 1, button: 0, shiftKey: true }) as any;
  assert.ok(t1 > 10);
  ftDown(ev(8)); ftMovePtr(ev(t1)); ftUp();
  assert.deepEqual([FT.ab, S.loopB], ["ab", 10]);
  S.t = 10; S.loadingAudio = true; ftPlay(); assert.ok(Math.abs(S.t - 8) < 1e-6, String(S.t)); ftPlay(); S.loadingAudio = false;
  S.dur = 0; S.t = 3; ftNoAB(); ftAB(); assert.equal(S.loopA, 3);   // 音訊還沒載好、不知道歌長：A 照樣設在現在的位置
  S.loopA = 5; S.loopB = 6; nudgeLoop("loopB", -5, 0.2); assert.equal(S.loopB, 5.2);   // 往前調 B：和 A 至少隔 0.2 秒
  S.dur = 10; S.t = 8; FT.ab = "ab";
  // 微調 A、B 不超過三句的範圍；已經在外面的（歌詞時間改過）不會按「＋」反而往前、按「−」反而往後
  FT.k = 0; const [from, to] = ftBounds(); assert.ok(to < 10);
  S.loopA = 2; S.loopB = null; nudgeLoop("loopA", 99, 0.2, ftBounds()); assert.ok(Math.abs(S.loopA - (to - 0.2)) < 1e-6);
  nudgeLoop("loopA", -99, 0.2, ftBounds()); assert.equal(S.loopA, from);
  S.loopA = 2; S.loopB = 3; nudgeLoop("loopB", 99, 0.2, ftBounds()); assert.equal(S.loopB, to);
  S.loopB = 9; nudgeLoop("loopB", 0.05, 0.2, ftBounds()); assert.equal(S.loopB, 9);
  S.loopA = 0.1; nudgeLoop("loopA", -0.05, 0.2, [0.5, to]); assert.equal(S.loopA, 0.1);
  FT.k = 1; S.loopB = 9;
  // 停在歌曲結尾按「循環 A–B」：A 往前留一小段，B 設得下去；微調 A 也不會超過歌長
  ftAB(); S.t = 10; ftAB();
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["a", 9.8, 10]);
  nudgeLoop("loopA", 5, 0.2); assert.equal(S.loopA, 9.8);
  ftAB(); assert.deepEqual([FT.ab, S.loopA, S.loopB], ["ab", 9.8, 10]);
  ftDown(ev(9.9)); ftMovePtr(ev(t1)); ftUp();   // 在結尾圈很短的一段：B 也不超過歌長
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["ab", 9.8, 10]);
  S.loopB = 12; nudgeLoop("loopA", 5, 0.2); assert.equal(S.loopA, 9.8);
  S.dur = 0; nudgeLoop("loopA", -0.8, 0.2); assert.equal(S.loopA, 9); S.dur = 10;   // 音訊還沒載好、不知道歌長：照樣能調
  closeFineTune();
}

// ---- fork：「這句沒問題」再復原，歌詞沒變就不存（存了來源會變成「手動編輯」）；按 2 對準這句也算處理過，復原放回來
{
  const reqs: any[] = [], tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (o.method && o.method !== "GET") reqs.push([url.split("/").pop(), o.body && JSON.parse(o.body as string)]);
    return new Response(JSON.stringify(url.endsWith("/align/check") ? { lines: [{ line: 1, reasons: ["長音"], low: [0] }], texts: ["第一句", "第二句"] } : {}), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "v", title: "t" } as any; S.dur = 20; S.t = 0; clearUndo();
  S.lrc = "[00:01.00]第一句\n[00:05.00]第二句\n"; setLines(S.lrc);
  openFineTune(); await tick(); ftNextCheck(); ftOk();
  await ftUndo(); await flushLyrics();
  assert.deepEqual(reqs.filter(r => r[0] === "lyrics"), []);
  assert.equal(FT.checkN, 1);
  S.t = 6; ftLineNow(); await tick();
  assert.equal(FT.checkN, 0);
  assert.ok(Math.abs(S.lines[1].t - 5.92) < 1e-6);
  await ftUndo();
  assert.deepEqual([S.lines[1].t, FT.checkN, reqs.filter(r => r[1]?.undo).length], [5, 1, 2]);
  closeFineTune(); await flushLyrics();
}

// ---- fork：按「這句沒問題」馬上關掉重開：等上一個請求送完才讀「需檢查」清單，不會讀到舊的
{
  const tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  let list = [{ line: 0, reasons: ["長音"], low: [0] }], arrive = () => {};
  globalThis.fetch = (async (url: string) => {
    if (url.endsWith("/resolve")) { await new Promise<void>(r => { arrive = r; }); list = []; }
    return new Response(JSON.stringify(url.endsWith("/align/check") ? { lines: list, texts: ["第一句"] } : {}), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "w", title: "t" } as any; S.dur = 20; S.t = 0; clearUndo();
  S.lrc = "[00:01.00]第一句\n"; setLines(S.lrc);
  openFineTune(); await tick(); assert.equal(FT.checkN, 1);
  ftOk(); closeFineTune(); openFineTune(); await tick();
  arrive(); await tick();
  assert.equal(FT.checkN, 0);
  closeFineTune();
}

// ---- fork：復原、微調改了歌詞時間：「循環三句」跟著新的範圍；自己設的 A、B 完全不在三句裡了就取消，不然按播放會播畫面外的地方
{
  globalThis.fetch = (async () => new Response("{}", { headers: { "content-type": "application/json" } })) as any;
  const at = (t: number) => [0, 4, 8].map((d, i) => `[00:${String(t + d).padStart(2, "0")}.00]第${i}句`).join("\n");
  S.song = { id: "x", title: "t" } as any; S.dur = 100; S.t = 0; S.notes = [];
  for (const ab of ["", "a", "ab"]) {
    clearUndo(); S.lrc = at(45); pushUndo(true); S.lrc = at(10); setLines(S.lrc);   // 對齊把 45 秒改成 10 秒
    openFineTune(); ftGo(1);
    if (ab) { S.t = 11; ftAB(); }
    if (ab === "ab") { S.t = 13; ftAB(); }
    await ftUndo();
    const [a, b] = ftRange();
    assert.ok(a > 40);
    assert.deepEqual([FT.ab, S.loopA, S.loopB], ["", a, b], ab);
    closeFineTune(); await flushLyrics();
  }
  clearUndo(); S.lrc = at(10); pushUndo(true); S.lrc = at(45); setLines(S.lrc);
  openFineTune(); ftGo(1); S.t = 50; ftAB(); await ftUndo();   // 三句移到 A 前面：留著 A 會一直跳回 A
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["", ...ftRange()]);
  FT.sel = { li: 0, i: 0 }; ftNudge(-1);
  assert.deepEqual([S.loopA, S.loopB], ftRange());
  S.t = ftRange()[0]; ftAB(); const start = S.loopA; ftNudge(0.05);   // A 設在三句的最前面，第一個字延後一點點：A 還在
  assert.ok(ftRange()[0] > start!);
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["a", start, ftRange()[1]]);
  S.t = 50; ftGo(1); S.t = 50; ftLineNow();
  assert.deepEqual([S.loopA, S.loopB], ftRange());
  closeFineTune(); await flushLyrics();
}

// ---- fork：等伺服器回應時繼續微調：處理過的句子不會又標回需檢查；送不出去的請求會逾時，不會一直擋著後面的
{
  const tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  const c = { line: 0, reasons: ["長音"], low: [0] }, sent: any[] = [], held: (() => void)[] = [];
  let list = [c], hold = false;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    let body: any = {};
    if (url.endsWith("/resolve")) { const b = JSON.parse(o.body as string); sent.push([!!b.undo, !!o.signal]); list = b.undo ? [c] : []; }
    else if (o.method === "PUT") { if (JSON.parse(o.body as string).clear_check) list = []; }
    else if (url.endsWith("/align/check")) body = { lines: list, texts: ["第一句"] };
    if (hold) await new Promise<void>(r => held.push(r));   // 伺服器做完了，回應還在路上
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  const release = async () => { hold = false; for (let i = 0; i < 5; i++) { held.splice(0).forEach(f => f()); await tick(); } };
  S.song = { id: "y", title: "t" } as any; S.t = 0; clearUndo();
  S.lrc = "[00:01.00]第一句\n"; setLines(S.lrc);
  openFineTune(); await tick(); ftOk(); await tick();
  hold = true;
  const undo = ftUndo();
  assert.equal(FT.checkN, 1);   // 不用等伺服器就標回來
  ftNudge(0.05);
  assert.equal(FT.checkN, 0);
  await release(); await undo;
  assert.deepEqual([FT.checkN, sent], [0, [[false, true], [true, true], [false, true]]]);
  await ftUndo(); assert.equal(FT.checkN, 1);
  closeFineTune(); await flushLyrics();
  // 練唱畫面復原對齊後馬上打開：伺服器的清單先清掉才讀
  clearUndo(); pushUndo(true); undoLyrics();
  openFineTune(); await tick();
  assert.equal(FT.checkN, 0);
  closeFineTune(); await flushLyrics();
}

// ---- fork：需檢查的請求和回應誰先誰後都一樣；重讀失敗時留著畫面上的標記；字搬到別句再復原，標記放回來
{
  const tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  const c = { line: 1, reasons: ["長音"], low: [0] }, texts = ["第一句", "第二句", "第三句"];
  let list = [c], sent = 0, fail = false, holdPost = false, holdGet = false, go = () => {};
  const wait = () => new Promise<void>(r => { go = r; });
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    let body: any = {};
    if (url.endsWith("/resolve")) { sent++; if (holdPost) { holdPost = false; await wait(); } list = JSON.parse(o.body as string).undo ? [c] : []; }
    else if (url.endsWith("/align/check")) { if (fail) throw new Error("連不上"); body = { lines: list, texts }; if (holdGet) { holdGet = false; await wait(); } }
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  S.song = { id: "z", title: "t" } as any; S.dur = 60; S.t = 0; S.notes = []; clearUndo();
  S.lrc = "[00:01.00]第一句\n[00:05.00]第二句\n[00:09.00]第三句\n"; setLines(S.lrc);
  openFineTune(); await tick(); ftNextCheck();
  // 「處理過」還沒到伺服器就復原：放回去的要排在後面
  holdPost = true; ftOk(); const undo = ftUndo(); await tick();
  go(); await undo; await tick();
  assert.deepEqual([FT.checkN, list.length], [1, 1]);
  // 伺服器已經算好舊的清單、還在路上，這時又處理了：不能被舊的蓋回來
  ftOk(); await tick(); holdGet = true; const again = ftUndo(); await tick();
  const n = sent; ftNudge(0.05); assert.equal(sent, n + 1);   // 放回去的都送完了：處理過的馬上送，不用排隊
  go(); await again; await tick();
  assert.deepEqual([FT.checkN, list.length], [0, 0]);
  // 復原後重讀失敗：標記留著
  fail = true; await ftUndo(); fail = false;
  assert.equal(FT.checkN, 1);
  // 首字給上一句：兩句都不標，循環跟著新的範圍；復原馬上標回來
  FT.sel = { li: 1, i: 0 }; ftMoveAcross(-1);
  assert.deepEqual([FT.checkN, S.lines[0].text, S.loopA, S.loopB], [0, "第一句第", ...ftRange()]);
  const back = ftUndo(); assert.deepEqual([FT.checkN, S.lines[0].text], [1, "第一句"]); await back;
  closeFineTune(); await flushLyrics();
  // 復原後沒有歌詞了：關掉視窗
  clearUndo(); const lrc = S.lrc; S.lrc = ""; pushUndo(); S.lrc = lrc; setLines(lrc);
  openFineTune(); await ftUndo(); assert.equal(FT.open, false);
  await flushLyrics();
}

// ---- fork：復原回到真的有改的那一步；點字、按 A–B 的線時手抖不算拖曳；拖到一半復原、取消 A–B 就不再拖
{
  globalThis.fetch = (async (url: string) => new Response(JSON.stringify(url.endsWith("/align/check") ? { lines: [{ line: 1, reasons: ["長音"], low: [0] }], texts: ["一二", "三", "四", "五"] } : {}), { headers: { "content-type": "application/json" } })) as any;
  const tick = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  S.song = { id: "q", title: "t" } as any; S.dur = 60; S.t = 0; clearUndo();
  S.lrc = "[00:01.00]<00:01.00>一<00:01.03>二\n[00:05.00]<00:05.00>三\n[00:09.00]<00:09.00>四\n[00:13.00]<00:13.00>五"; setLines(S.lrc);
  openFineTune(); await tick(); ftGo(0);
  ftNudge(0.05); ftNudge(0.05);   // 被後面的字擋住，內容沒變
  assert.equal(S.lines[0].chars![0].t, 1);
  ftGo(3); ftNudge(0.05); await ftUndo();
  assert.deepEqual([FT.k, FT.sel, S.lines[3].t], [3, { li: 3, i: 0 }, 13]);
  clearUndo(); ftGo(1); ftLoopFrame();
  const W = 832, H = 500, X = (t: number) => { const [a, b] = ftRange(); return 16 + (t - a) * (W - 32) / (b - a); };   // 改過時間範圍會變：每次重算
  const ev = (x: number, y: number) => ({ offsetX: x, offsetY: y, pointerId: 1, button: 0, shiftKey: false }) as any, CHIP = H - 100, MID = 200;
  ftDown(ev(X(5) + 5, CHIP)); ftMovePtr(ev(X(5) + 6, CHIP)); ftMovePtr(ev(X(5) + 2, CHIP)); ftUp();
  assert.deepEqual([FT.sel, S.lines[1].t, FT.checkN, UNDO.n], [{ li: 1, i: 0 }, 5, 1, 0]);
  ftDown(ev(X(5) + 5, CHIP)); ftMovePtr(ev(X(6) + 5, CHIP)); ftMovePtr(ev(X(5) + 5, CHIP)); ftUp();   // 拖出去又拖回來：還是拖曳
  assert.deepEqual([S.lines[1].t, FT.checkN, UNDO.n], [5, 0, 1]);
  ftNudge(0.05); ftLoopFrame(); const was = S.lrc;
  ftDown(ev(X(9) + 5, CHIP)); ftMovePtr(ev(X(10), CHIP)); assert.notEqual(S.lines[2].chars![0].t, 9); await ftUndo(); const now = S.lrc;
  assert.notEqual(now, was);
  ftMovePtr(ev(X(11), CHIP)); ftUp(); assert.deepEqual([S.lrc, S.lines[2].t], [now, 9]);
  // 按著時切走視窗、在外面放開：收不到放開，回來時沒按著鍵就算放開了，字不會黏著滑鼠跑
  ftLoopFrame(); ftDown(ev(X(9) + 5, CHIP)); ftMovePtr(ev(X(10) + 5, CHIP));
  const let9 = S.lines[2].chars![0].t; ftMovePtr({ ...ev(X(11), CHIP), buttons: 0 }); ftMovePtr({ ...ev(X(11.5), CHIP), buttons: 0 });
  assert.deepEqual([S.lines[2].chars![0].t, S.lines[2].t], [let9, let9]);
  await ftUndo(); assert.equal(S.lrc, now);
  FT.ab = "ab"; S.loopA = 3; S.loopB = 8;
  ftDown(ev(X(8) + 5, MID)); ftMovePtr(ev(X(8) + 6, MID)); ftUp(); assert.equal(S.loopB, 8);
  ftDown(ev(X(8), MID)); ftMovePtr(ev(X(7), MID)); assert.ok(Math.abs(S.loopB - 7) < 1e-6);
  ftAB(); ftMovePtr(ev(X(4), MID)); ftUp();   // 還按著時按 L 取消：循環三句的範圍不能跟著跑
  assert.deepEqual([FT.ab, S.loopA, S.loopB], ["", ...ftRange()]);
  // 字拖到一半不拖了（沒有步驟可以復原時按 Ctrl+Z、按 Esc）：回到原本的時間，不會跟著下一次修改存進去
  await flushLyrics(); clearUndo(); const kept = S.lrc;
  for (const cancel of [ftUndo, closeFineTune]) {
    ftLoopFrame();
    ftDown(ev(X(9) + 5, CHIP)); ftMovePtr(ev(X(10), CHIP)); assert.notEqual(S.lines[2].chars![0].t, 9);
    await cancel(); ftUp();
    assert.deepEqual([S.lines[2].chars![0].t, S.lines[2].t, S.lrc, UNDO.n], [9, 9, kept, 0], cancel.name);
  }
  openFineTune(); await tick(); ftGo(1); ftLoopFrame();
  ftDown(ev(X(9) + 5, CHIP)); ftMovePtr(ev(X(10), CHIP)); FT.sel = { li: 1, i: 0 }; ftNudge(0.05); closeFineTune();   // 拖到一半用按鍵改了別的字，已經一起存了：畫面和存檔要一樣
  const shown = S.lines.map(l => l.chars!.map(u => u.t)); setLines(S.lrc);
  assert.deepEqual(S.lines.map(l => l.chars!.map(u => u.t)), shown);
  await flushLyrics();
}

// ---- 「需檢查」放回去排在前一筆後面等：這時改用了別的歌曲庫就不送，同編號的不一定是同一首（Codex 審查）
for (const adopt of [false, true]) {
  const sent: boolean[] = [];
  let release = () => {};
  globalThis.fetch = (async (_: string, o: RequestInit = {}) => {
    sent.push(!!JSON.parse(o.body as string).undo);
    if (sent.length === 1) await new Promise<void>(r => { release = r; });
    return new Response("{}", { headers: { "content-type": "application/json" } });
  }) as any;
  sendCheck("same", { line: 0, text: "第一句" } as any);
  sendCheck("same", { line: 0, text: "第一句" } as any, true);
  await new Promise(r => setImmediate(r));
  if (adopt) bumpLibGen();
  release(); await panel.checksSent;
  assert.deepEqual(sent, adopt ? [false] : [false, true]);
}

// ---- 音訊還在載入時按播放，再按一次取消，不會等載入完又自己播起來
S.playing = false; S.wantPlay = false; S.loadingAudio = true; S.dur = 100;
ftPlay(); assert.equal(S.wantPlay, true);
ftPlay(); assert.equal(S.wantPlay, false);

// ---- 把字搬到畫面外的句子：畫面跟著移過去，接著微調才有作用，也不會白白消掉那句的「需檢查」
for (const [k, li, dir] of [[2, 1, -1], [1, 2, 1]]) {
  S.lines = ["一二", "三四", "五六", "七八"].map((text, n) => ({ text, t: n, end: n + 1, chars: splitUnits(text).map((u, i) => ({ ...u, t: n + i * 0.4 })) })) as any;
  S.lrc = ""; FT.k = k; FT.sel = { li, i: dir < 0 ? 0 : 1 };
  ftMoveAcross(dir);
  assert.deepEqual([FT.k, FT.sel!.li], [k + dir, li + dir]);
  const u = S.lines[FT.sel!.li].chars![FT.sel!.i], was = u.t!;
  ftNudge(0.05);
  assert.equal(u.t, Math.round((was + 0.05) * 100) / 100);
  await flushLyrics();
}

// ---- 把句首的字搬走：前面的標點跟著新的第一個字，不會留在上一句裡
S.lines = ["一二", "「三四"].map((text, n) => ({ text, t: n, end: n + 1, chars: splitUnits(text).map((u, i) => ({ ...u, t: n + Math.max(0, i - n) * 0.4 })) })) as any;
S.lrc = ""; FT.k = 1; FT.sel = { li: 1, i: 1 };
ftMoveAcross(-1);
assert.deepEqual(S.lines[1].chars!.map(u => [u.c, u.t]), [["「", 1.4], ["四", 1.4]]);
await flushLyrics();

// ---- 前後的字擠在一起（不到 0.06 秒）時微調：順序不能顛倒
S.lines = [{ text: "你，好啊", t: 1, end: 3, chars: splitUnits("你，好啊").map((u, i) => ({ ...u, t: [1, 1, 1.01, 1.02][i] })) }] as any;
S.lrc = ""; FT.k = 0; FT.sel = { li: 0, i: S.lines[0].chars!.findIndex(u => u.c === "好") };
for (const d of [-1, 1]) {
  ftNudge(d);
  const ts = S.lines[0].chars!.map(u => u.t!);
  assert.deepEqual(ts, [...ts].sort((a, b) => a - b), String(d));
}
await flushLyrics();

// ---- 旋律上直接拖字、雙擊改字
{
  const { bindEls, rollDblClick, rollDown, rollMove, rollUp } = await import("../src/practice/engine.ts");
  const { fakeEl } = await import("./stub-dom.mts");
  const { app } = await import("../src/lib/state.ts");
  const { nextTick } = await import("vue");
  const on: Record<string, () => void> = {}, els: any = {};
  for (const k of ["roll", "hud", "lyr", "lyrNow", "lyrCount", "lyrPrev", "lyrNext", "lyrNext2", "lyrNext3", "time", "seek", "view"]) els[k] = fakeEl(k);
  const box = els.charEdit = Object.assign(fakeEl("char-edit"), { hidden: true, select() {}, addEventListener: (k: string, f: () => void) => (on[k] = f) });
  Object.assign(els.roll, { clientWidth: 844, clientHeight: 400, setPointerCapture() {} });
  (globalThis as any).MutationObserver ??= class { observe() {} };
  (document as any).fonts ??= { addEventListener() {} };
  (globalThis as any).addEventListener ??= () => {};
  (globalThis as any).FocusEvent ??= Event;
  bindEls(els);

  const sent: [string, string][] = [];   // [哪一首, 存的歌詞]
  let hold: Promise<void> | null = null;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    const id = url.split("/")[3];
    if (o.method === "PUT") { sent.push([id, JSON.parse(o.body as string).lrc]); return new Response("{}", { headers: { "content-type": "application/json" } }); }
    if (url.endsWith("/variant")) throw new Error("不載音訊");
    if (url.endsWith("/pitch")) await hold;
    const body = url.endsWith("/pitch") ? { hop: 0.01, midi: [], notes: [] } : url.endsWith("/lyrics") ? { lrc: "[00:02.00]另一首" } : { id, title: id, takes: [] };
    return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  }) as any;
  /** 開著 a 這首「你，好啊」；at：滑鼠按在第幾個字上 */
  const open = (at: number, t = [1, 1, 2, 3]) => {
    S.song = { id: "a", title: "a" } as any; S.notes = []; S.editLyr = true; S.dur = 10; S.t = 1;
    setLines("[00:01.00]你，好啊\n[00:05.00]下一句");
    S.lrc = "[00:01.00]你，好啊\n[00:05.00]下一句";
    const line = S.lines[0];
    line.chars!.forEach((u, i) => (u.t = t[i]));
    S.charHits = [{ line, i: at, x0: 300, x1: 340, y0: 200, y1: 220 }] as any; S.lineHits = [];
    return line;
  };
  const mouse = (x: number) => ({ offsetX: x, offsetY: 210, pointerId: 1, buttons: 1 }) as any;
  const sorted = (l: any, why: string) => { const ts = l.chars.map((u: any) => u.t); assert.deepEqual(ts, [...ts].sort((x, y) => x - y), why); };

  // 拖字：標點不會擋住，停在下一個字、下一句之前，標點跟在中間
  for (const [at, x, lo, hi] of [[0, 840, 1.9, 2], [2, 840, 2.9, 3], [2, 0, 1, 1.1], [3, 840, 4.9, 5]] as number[][]) {
    const l = open(at);
    rollDown(mouse(320)); rollMove(mouse(x)); rollUp();
    assert.ok(l.chars![at].t! >= lo && l.chars![at].t! <= hi, `第 ${at} 個字拖到 ${l.chars![at].t}`);
    sorted(l, `拖第 ${at} 個字`);
  }
  await flushLyrics();

  // 一個字改成好幾個：後面的標點跟著往後
  const l = open(0);
  rollDblClick(mouse(320));
  box.value = "你們大家"; box.onblur();
  assert.equal(l.text, "你們大家，好啊");
  sorted(l, "改成好幾個字");
  const near = open(0, [1, 1, 1.2, 3]);   // 下一個字很近：擠在它前面，不能排到後面去
  rollDblClick(mouse(320));
  box.value = "你們大家"; box.onblur();
  sorted(near, "下一個字很近");
  await flushLyrics();

  // 整份歌詞換掉：輸入框關掉，打到一半的不存
  sent.length = 0;
  open(0); rollDblClick(mouse(320)); box.value = "改";
  setLines("[00:01.00]換掉");
  assert.equal(box.hidden, true);
  await flushLyrics();
  assert.deepEqual([sent, S.lines[0].text], [[], "換掉"]);

  // 換歌：新的歌還在載入時才打開輸入框，打好的字存進原本那首；還在選字的不存
  for (const ime of [false, true]) {
    sent.length = 0;
    open(0);
    let go = () => {};
    hold = new Promise<void>(ok => (go = ok));
    const opened = openSong("b");
    await new Promise(ok => setTimeout(ok, 20));
    rollDblClick(mouse(320));
    if (ime) on.compositionstart();
    box.value = ime ? "ㄍㄞ" : "等";
    go(); await opened; hold = null;
    await flushLyrics();
    assert.deepEqual([box.hidden, S.song?.id, sent.map(([id]) => id)], [true, "b", ime ? [] : ["a"]]);
    if (!ime) assert.match(sent[0][1], /等，</);
  }

  // 還按著滑鼠拖字時換歌：拖好的時間存進原本那首，放開時不動新的那首。wait：等新的歌載入時才開始拖
  for (const wait of [false, true]) {
    sent.length = 0;
    open(2);
    const grab = () => { rollDown(mouse(320)); rollMove(mouse(840)); };
    let go = () => {};
    hold = new Promise<void>(ok => (go = ok));
    if (!wait) grab();
    const opened = openSong("b");
    await new Promise(ok => setTimeout(ok, 20));
    if (wait) grab();
    go(); await opened; hold = null;
    const lrc = S.lrc, undo = UNDO.n;
    rollMove(mouse(0)); rollUp();
    await flushLyrics();
    assert.deepEqual([sent.map(([id]) => id), S.lrc, UNDO.n], [["a"], lrc, undo], String(wait));
    assert.match(sent[0][1], /<00:02\.9\d>好/);
  }
  // 拖到一半整份歌詞換掉、歌被刪掉：放開時不存，也不出錯
  for (const gone of [false, true]) {
    sent.length = 0;
    open(2); rollDown(mouse(320)); rollMove(mouse(840));
    if (gone) { app.song = S.song; await nextTick(); app.song = null; await nextTick(); }
    else setLines("[00:01.00]換掉");
    rollUp();
    await flushLyrics();
    assert.deepEqual(sent, [], String(gone));
  }

  // 逐字微調視窗裡拖到一半
  const ftOpen = async () => {
    openFineTune();
    for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r));   // 「需檢查」清單讀回來
  };
  const ftDrag = () => {
    ftLoopFrame();
    const [a, b] = ftRange(), X = (t: number) => 16 + (t - a) * (832 - 32) / (b - a);
    const ev = (t: number) => ({ offsetX: X(t) + 5, offsetY: 500 - 100, pointerId: 1, button: 0, buttons: 1 }) as any;
    ftDown(ev(3)); ftMovePtr(ev(3.5));
    assert.ok(S.lines[0].chars![3].t! > 3.3, "有拖到「啊」");
  };
  const ftGrab = async () => { await ftOpen(); ftDrag(); };
  // 換歌：拖好的時間存進原本那首（同旋律上拖字）
  sent.length = 0;
  open(3); await ftGrab();
  await openSong("b"); ftUp();
  await flushLyrics();
  assert.deepEqual([FT.open, sent.map(([id]) => id)], [false, ["a"]]);
  assert.match(sent[0][1], /<00:03\.[45]\d>啊/);

  // 等本機對齊時正在拖字、改字：對齊完先問要不要換，改的不會無聲消失；換了也能復原
  const songFetch = globalThis.fetch, DONE = "[00:02.00]對齊的";
  const edits: Record<string, () => unknown> = {
    drag: () => { rollDown(mouse(320)); rollMove(mouse(840)); },
    type: () => { rollDblClick(mouse(320)); box.value = "等"; },
    ft: ftGrab,
    nudge: async () => { await ftOpen(); FT.sel = { li: 0, i: 3 }; ftNudge(0.05); },   // 換上之前就調整完了
    ime: () => { rollDblClick(mouse(320)); on.compositionstart(); box.value = "ㄉㄥ"; },   // 半成品不存：不問，但要說一聲
    first: () => { (document as any).activeElement = { id: "fl-time" }; LP.flTime = "0:09"; },   // 「第一句開始」打到一半
    none: () => {},
  };
  for (const [name, edit] of Object.entries(edits)) for (const yes of [false, true]) {
    open(3); clearUndo(); sent.length = 0;
    const was = S.lrc, asked: string[] = [], resolved: boolean[] = [], quiet = !["drag", "type", "ft", "nudge"].includes(name);
    toasts.length = 0;
    LP.ref = "你，好啊\n下一句";
    globalThis.confirm = (m?: string) => (asked.push(m!), yes);
    globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
      if (o.method === "PUT") { sent.push(["a", JSON.parse(o.body as string).lrc]); return new Response("{}", { headers: { "content-type": "application/json" } }); }
      if (url.endsWith("/resolve")) resolved.push(!!JSON.parse(o.body as string).undo);
      if (url === "/api/songs/a") await edit();   // 對齊做完、換上之前的最後一次等待
      const body = url.endsWith("/align/local") ? { job: "j" } : url.startsWith("/api/jobs/") ? { id: "j", status: "done" }
        : url.startsWith("/api/status") ? { jobs: [{ id: "j", status: "done" }] } : url === "/api/songs/a/lyrics" ? { lrc: DONE, source: "aligned" }
        : url.endsWith("/align/check") ? { lines: [{ line: 0, reasons: ["長音"] }], texts: ["你，好啊", "下一句"] } : {};
      return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
    }) as any;
    await panel.alignLocal();
    rollUp(); ftUp();
    await flushLyrics();
    const why = `${name} ${yes}`;
    await panel.checksSent;
    assert.equal(asked.length, quiet ? 0 : 1, why);
    assert.equal(toasts.some(t => t.includes("字還沒選完")), name === "ime", why);
    assert.deepEqual(resolved, !["ft", "nudge"].includes(name) ? [] : yes ? [false, true] : [false], why);   // 換上了：新的時間還沒檢查過，「需檢查」要放回去
    (document as any).activeElement = null;
    if (quiet || yes) {
      assert.equal(LP.flTime, "0:02.00", why);
      assert.equal(LP.ref, "對齊的", why);   // 框裡是跟著歌詞的：換成新的，不留著放棄的字，不然下次對齊會送出去
      assert.deepEqual([S.lrc, sent], [DONE, []], why);
      undoLyrics();
      assert.equal(S.lrc === was, quiet, why);   // 復原回到剛改的那份
      await flushLyrics();
    } else assert.deepEqual([S.lrc !== DONE, S.lrc !== was, sent.map(x => x[1])], [true, true, [S.lrc]], why);
  }

  // 存檔時發現別的視窗也改過、選了用那一份：這時正在拖、正在改的要能用「復原」拿回來，也不能再存一次蓋掉那一份
  for (const name of ["drag", "type", "ft", "nudge"]) {
    open(2); clearUndo(); sent.length = 0;
    const resolved: boolean[] = [];
    globalThis.confirm = () => false;
    globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
      const reply = (body: object, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
      if (o.method === "PUT") { sent.push(["a", JSON.parse(o.body as string).lrc]); (name === "ft" ? ftDrag : name === "nudge" ? () => {} : edits[name])(); return reply({ error: "改過了" }, 409); }
      if (url.endsWith("/resolve")) resolved.push(!!JSON.parse(o.body as string).undo);
      return reply(url === "/api/songs/a/lyrics" ? { lrc: DONE } : url.endsWith("/align/check") ? { lines: [{ line: 0, reasons: ["長音"] }], texts: ["你，好啊", "下一句"] } : {});
    }) as any;
    S.lines[1].t = 6; panel.commitLines(true);
    const mine = S.lrc;
    if (name === "nudge") await edits.nudge();
    if (name === "ft") await ftOpen();   // 存檔中才打開的話，「需檢查」清單要等存完才讀
    await flushLyrics();
    rollUp(); ftUp();
    await flushLyrics();
    await panel.checksSent;
    assert.deepEqual([S.lrc, sent.length, resolved], [DONE, 1, ["ft", "nudge"].includes(name) ? [false, true] : []], name);
    undoLyrics();
    assert.ok(S.lrc !== DONE && S.lrc !== mine, name);   // 正在改的那一步
    undoLyrics();
    assert.equal(S.lrc, mine, name);
    globalThis.fetch = songFetch;
    await flushLyrics();
  }

  // 重開同一首：歌詞先讀到、別的還在等，這時改了又存好：不能用先讀到的舊歌詞蓋回來
  {
    let server = "[00:01.00]舊", late = () => {};
    const reply = (body: object) => new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
    globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
      if (o.method === "PUT") { server = JSON.parse(o.body as string).lrc; return reply({}); }
      if (url.endsWith("/variant")) throw new Error("不載音訊");
      if (url.endsWith("/pitch")) { await new Promise<void>(ok => (late = ok)); return reply({ hop: 0.01, midi: [], notes: [] }); }
      return reply(url.endsWith("/lyrics") ? { lrc: server } : { id: "a", title: "a", takes: [] });
    }) as any;
    open(0); S.lrc = server; setLines(server);
    const again = openSong("a");
    await new Promise(ok => setTimeout(ok, 20));
    panel.onLrcInput("[00:01.00]新"); await flushLyrics();
    late(); await again;
    assert.deepEqual([server, S.lrc], ["[00:01.00]新", "[00:01.00]新"]);
  }

  // 打點中還按著滑鼠拖字就打下一句：拖好的時間留著
  globalThis.fetch = songFetch; globalThis.confirm = () => true;
  open(2); clearUndo(); S.loadingAudio = true;
  panel.tapStart(); S.t = 1.12; panel.tapHit();
  const first = S.lines[0];
  S.charHits = [{ line: first, i: 0, x0: 300, x1: 340, y0: 200, y1: 220 }] as any;
  rollDown(mouse(320)); rollMove(mouse(400));
  const dragged = first.t;
  assert.ok(dragged > 1.05, "有拖到");
  S.t = 5; panel.tapHit(); rollUp();
  assert.equal(S.lines[0].t, dragged);
  await flushLyrics();

  // 文字框打字：連續打算一步，「復原」先退回打的字，不會一次退到更早的時間調整
  open(0); clearUndo();
  S.lines[1].t = 6; panel.commitLines(true);
  const timed = S.lrc;
  panel.onLrcInput(timed + "新"); panel.onLrcInput(timed + "新增");
  assert.equal(UNDO.n, 2);
  undoLyrics(); assert.equal(S.lrc, timed);
  panel.onLrcInput(timed + "又"); assert.equal(UNDO.n, 2);   // 復原後馬上再打：另外算一步
  await flushLyrics();
}

console.log("逐字微調檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
