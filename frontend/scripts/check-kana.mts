// 日文讀音的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_romaji.py、tests/test_frontend_live.py 的讀音標註測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");
const { roma2hira, requestFuri, furiHTML, kanaClick, KANA, KS } = await import("../src/practice/kana.ts");
const { fakeEl } = await import("./stub-dom.mts");
const { S } = await import("../src/practice/engine.ts");

// 手動跑的計時器：clearTimeout 要真的取消，不然同一個請求會跑兩次
const timers = new Map<number, () => void>();
let tid = 0;
globalThis.setTimeout = ((f: () => void) => (timers.set(++tid, f), tid)) as any;
globalThis.clearTimeout = ((id: number) => { timers.delete(id); }) as any;
const settle = () => new Promise(r => setImmediate(r));
async function runTimers() {
  const fs = [...timers.values()];
  timers.clear();
  for (const f of fs) f();
  await settle();
}
const calls: string[][] = [];
const answers: ((r: Response) => void)[] = [];
globalThis.fetch = ((_p: string, o: RequestInit) => {
  calls.push(JSON.parse(String(o.body)).lines);
  return new Promise<Response>(r => answers.push(r));
}) as any;
const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });

// nn 後面接母音或 y：第二個 n 屬於下一個音節（test_nn_before_vowel_keeps_next_syllable）
const words = ["onna", "minna", "konnichiha", "shinnen", "kanna", "hon", "honn", "kan'i", "kani", "nnaka"];
assert.deepEqual(words.map(roma2hira),
  ["おんな", "みんな", "こんにちは", "しんねん", "かんな", "ほん", "ほん", "かんい", "かに", "んなか"]);

// 上一批讀音還沒回來時又要求：做完要補跑，不能漏掉新歌詞（test_furigana_request_runs_again_after_a_busy_one）
KANA.mode = "hira";
KS.lang = "ja";
S.song = { id: "s1" } as any;
S.lines = [{ text: "歌" }] as any;
requestFuri();
await runTimers();
S.lines = [{ text: "新" }] as any;
requestFuri();
await runTimers();   // 上一批還在等：只記著要補跑
assert.deepEqual(calls, [["歌"]]);
answers.shift()!(json({ ruby: { "歌": [] } }));
await settle();
await runTimers();
assert.deepEqual(calls, [["歌"], ["新"]]);
answers.shift()!(json({ ruby: { "新": [] } }));
await settle();

// 歌詞和讀音都要跳脫：歌詞裡的標籤不能變成真的元素
const bad = "<img src=x onerror=alert(1)>漢\"";
S.lines = [{ text: bad }] as any;
requestFuri();
await runTimers();
answers.shift()!(json({ ruby: { [bad]: [{ p: [["<img src=x onerror=alert(1)>", ""], ["漢", "<b>かん</b>"], ['"', ""]] }] } }));
await settle();
for (const mode of ["hira", "romaji"]) {
  KANA.mode = mode;
  for (const li of [null, 0]) {
    const html = furiHTML(bad, li)!;
    assert.ok(html.includes("漢"), html);
    assert.doesNotMatch(html, /<(img|b)\b/, html);
    assert.ok(html.includes("&lt;img"), html);
  }
}

// 點讀音改字：輸入框開著時或送出途中換了歌，讀音不能存進新的這首，也不能用舊歌的讀音表蓋掉（8d5d72c 審查）
{
  KANA.mode = "hira"; (globalThis as any).innerWidth = 1000;
  const rb = fakeEl(); rb.dataset = { b: "歌", k: "0:0" }; rb.closest = () => rb;
  const box = fakeEl(), all = fakeEl(); box.select = () => {};
  const realCreate = document.createElement;
  (document as any).createElement = () => { const pop = fakeEl(); pop.querySelector = (q: string) => (q.includes("checkbox") ? all : box); return pop; };
  const edit = (v: string) => {   // 點字、輸入讀音、按 Enter
    kanaClick({ target: rb, stopPropagation() {} } as any);
    box.value = v;
    box.onkeydown({ key: "Enter", stopPropagation() {} });
  };
  const sent: string[] = [];
  globalThis.fetch = ((url: string) => { sent.push(url); return new Promise<Response>(r => answers.push(r)); }) as any;
  answers.length = 0;
  // 輸入框開著時換歌：不送
  S.song = { id: "s1" } as any; S.lines = [];
  kanaClick({ target: rb, stopPropagation() {} } as any);
  S.song = { id: "s2" } as any;
  box.value = "うた"; box.onkeydown({ key: "Enter", stopPropagation() {} });
  await settle();
  assert.deepEqual(sent, []);
  // 送出途中換歌：送到原本那首，回來的讀音表不套到新的這首
  S.song = { id: "s1" } as any;
  edit("か");
  await settle();
  assert.deepEqual(sent, ["/api/songs/s1/kana"]);
  S.song = { id: "s2" } as any; KS.fix = { "新": "しん" };
  answers.shift()!(json({ kana_fix: { "歌": "か" }, kana_at: {} }));
  await settle(); await settle();
  assert.deepEqual(KS.fix, { "新": "しん" });
  (document as any).createElement = realCreate;
}

// 中文歌詞用「・」分隔：它在片假名那一區，但不是假名，不能當成日文去查讀音
KANA.mode = "hira"; KS.lang = KS.langUser = null; S.song = { id: "s3" } as any;
for (const [text, ja] of [["愛・恨・情・仇", false], ["愛の歌", true]] as const) {
  S.lines = [{ text }] as any;
  requestFuri();
  assert.equal(KANA.on, ja, text);
}

console.log("讀音檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
