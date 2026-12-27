// 讀原始碼的檢查（執行起來測不到、或要整個畫面才測得到的約定）：npm test
// 移植自 tests/test_frontend_live.py 的 F15、Codex 審查測試
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const read = (p: string) => readFileSync(join(SRC, p), "utf-8").replace(/\r\n/g, "\n");
const srcFiles = (ext: RegExp, d = ""): string[] => readdirSync(join(SRC, d)).flatMap(f => {
  const p = join(d, f);
  return statSync(join(SRC, p)).isDirectory() ? srcFiles(ext, p) : ext.test(p) ? [p] : [];
});
const TAG = (name: string) => new RegExp(`<${name}(?=[\\s/>])((?:[^>"']|"[^"]*"|'[^']*')*)>`, "g");   // 開始標籤；屬性值裡的 > 不算結尾

// ---- 每個對話框都有 Esc 要按的那個關閉鈕（test_every_dialog_has_the_button_escape_clicks）
// Esc 按的是 lib/dialogs.ts 用這個選擇器找到的按鈕；對話框沒有的話 Esc 關不掉
assert.ok(read("lib/dialogs.ts").includes(`querySelector<HTMLButtonElement>('[id$="-close"], #ytn-ok')`), "dialogs.ts 的 Esc 選擇器改了：這裡要一起改");
const dialogs: string[] = [];
for (const f of srcFiles(/\.vue$/)) {
  const s = read(f);
  if (f !== join("components", "ModalDialog.vue")) assert.ok(!/<dialog\b/.test(s), `${f}：對話框要用 <ModalDialog>`);
  for (const m of s.matchAll(TAG("ModalDialog"))) {
    const id = /\sid="([\w-]+)"/.exec(m[1])?.[1];
    assert.ok(id, `${f}：<ModalDialog> 要有固定的 id（${m[0].slice(0, 80)}）`);
    const end = s.indexOf("</ModalDialog>", m.index);
    assert.ok(end > 0, `${f} #${id}：找不到 </ModalDialog>`);
    dialogs.push(id);
    const closers = [...s.slice(m.index, end).matchAll(TAG("button"))]
      .map(b => /\sid="([\w-]+)"/.exec(b[1])?.[1] ?? "").filter(x => x.endsWith("-close") || x === "ytn-ok");
    assert.equal(closers.length, 1, `${f} #${id}：要剛好一個 -close 或 ytn-ok 的 <button>，找到 ${JSON.stringify(closers)}`);
  }
}
assert.ok(dialogs.length >= 12, String(dialogs));

// ---- 接用別的歌曲庫：接用成功後才標記等著重傳的錄音作廢（test_adopting_a_library_marks_pending_uploads_stale）
assert.match(read("components/dialogs/StorageDialog.vue"),
  /async function adopt\(\) \{[\s\S]*?await api\("\/api\/storage\/adopt"[^\n]*\n {6}\.then\([\s\S]*?if \(e\.status < 500\) throw e;[\s\S]*?\n {6}\}\);\n {4}bumpLibGen\(\);/);   // 伺服器拒絕的不算

// ---- 寫進 HTML 的地方只有這幾個，內容都跳脫過或不含使用者文字（kana 檢查測 furiHTML 的跳脫本身）
{
  // 賦值記下運算子和右邊到這一句結尾（h + raw、c ? raw : h 這種混進別的內容的也看得出來）。右邊到分號、或沒配對的右括號為止
  // （三元式 c ? (el.innerHTML = h) : … 只記 = h）；字串、模板字串、一層括號裡的分號和括號不算。.ts 的右邊可以跨行；
  // .vue 的模板屬性沒有分號，只取到行尾（= 後面直接換行的，取下一行）。模板字串只記 ${…}，改介面文字不會被當成改了寫入點。
  // a[0].innerHTML、el["innerHTML"]、el[`innerHTML`]、沒有空格、+=、||=、??=、&&= 都算；其他地方出現的 "innerHTML" 字串
  // （Reflect.set(el, "innerHTML", x)、{ "innerHTML": x }）、Vue 的 :innerHTML、v-bind:innerHTML、v-html、
  // 物件屬性 { innerHTML: … } 和簡寫 { innerHTML }（型別宣告 innerHTML: string 不算）、srcdoc 和其他寫入 HTML 的 API 記名稱。
  // shortcut: 括號只認一層，右邊有 f(g(x)) 時記到 = f 為止（照樣會因為和清單不同而失敗）；要精確得用 TypeScript 的 parser
  const q = String.raw`["'\`]`, prop = String.raw`(?:innerHTML|outerHTML)`;
  const rhs = (nl: string) => String.raw`((?:\`[^\`]*\`|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|\([^()]*\)|[^;()"'\`${nl}])*)`;
  const sinkRe = (multiline: boolean) => new RegExp(String.raw`(?:\.${prop}|\[${q}${prop}${q}\])\s*([+|&?]{0,2}=)(?!=)\s*` + rhs(multiline ? "" : String.raw`\n`)
    + String.raw`|${q}${prop}${q}|(?<![\w.])(?:v-bind)?:${prop}\b|(?<![\w.:])${prop}(?:\s*:(?!\s*(?:string|any|unknown)\b)|(?=\s*[,}]))`
    + String.raw`|insertAdjacentHTML|setHTMLUnsafe|createContextualFragment|document\.write|v-html|srcdoc`, "g");
  const tpl = (rhs: string) => rhs.replace(/`([^`]*)`/g, (_, t: string) => "`" + [...t.matchAll(/\$\{([^}]*)\}/g)].map(m => "${" + m[1] + "}").join("…") + "`");
  const sinksIn = (text: string, ts: boolean) => [...text.matchAll(sinkRe(ts))]
    .map(m => m[1] ? `${m[1]} ${tpl(m[2]).replace(/\s+/g, " ").trim()}` : m[0]);
  // regex 自己的檢查：這些寫法都要抓到，型別宣告和比較不算
  assert.deepEqual(sinksIn([
    'a[0].innerHTML="x;y"+u;', "el[`innerHTML`] = v;", "el.outerHTML ||= w;", "c ? (el.innerHTML = h) : (el.textContent = t);",
    "el.innerHTML = f(a) + g;", "el.innerHTML =\n  u\n  + k;", 'h("div", { innerHTML });', "({ innerHTML: x, class: 1 });",
    'Reflect.set(el, "innerHTML", x);', "f.srcdoc = x;", "type P = { innerHTML: string };", "if (el.innerHTML == x) {}",
  ].join("\n"), true), ['= "x;y"+u', "= v", "||= w", "= h", "= f(a) + g", "= u + k", "innerHTML", "innerHTML:", '"innerHTML"', "srcdoc"]);
  assert.deepEqual(sinksIn('<p :innerHTML="x" v-bind:outerHTML="y" v-html="z" />\nel.innerHTML =\n  u\n  + k', false),
    [":innerHTML", "v-bind:outerHTML", "v-html", "= u"]);
  const sinks = srcFiles(/\.(ts|vue)$/).flatMap(f => sinksIn(read(f), f.endsWith(".ts")).map(s => `${f.replace(/\\/g, "/")}: ${s}`));
  assert.deepEqual(sinks, [
    "practice/engine.ts: = html",   // updateHud
    "practice/engine.ts: = h",   // setLyrNode
    "practice/engine.ts: = h",   // updateLyrics
    "practice/kana.ts: = `${placeholder}…${escH(allLabel)}`",   // kanaPop
  ], "新增或改了寫進 HTML 的地方：確認內容跳脫過，再改這裡");
  const engine = read("practice/engine.ts"), kana = read("practice/kana.ts");
  // 歌詞：h 是 furiHTML 的結果
  assert.equal(engine.match(/const h = furiHTML\(text, (li|i)\)/g)?.length, 2);
  // 音高顯示：只有音名和數字
  const hud = engine.slice(engine.indexOf("function updateHud("), engine.indexOf("\n}\n", engine.indexOf("function updateHud(")));
  assert.deepEqual([...hud.matchAll(/\$\{([^}]*)\}/g)].map(m => m[1]),
    ['isNaN(ref) ? "—" : noteName(ref)', "noteName(ref + d / 100)", 'd >= 0 ? "+" : ""', "Math.round(d)", "txt"]);
  assert.match(hud, /let txt = "—";[\s\S]*txt = `\$\{noteName[\s\S]*else txt = noteName\(m\);/);
  assert.equal(hud.match(/\btxt\s*[+|&?]{0,2}=(?!=)/g)?.length, 3, "txt 只有這三次賦值（+= 也算）");
  // 不是 ${…} 的內容也不能混進來：parts 只在建立時和 push 一次加東西，html 就是 parts 接起來
  assert.match(hud, /const parts = \[`[^`]*`\];/);
  assert.equal(hud.match(/\bparts\b/g)?.length, 3, "parts 只有建立、push、join 三次");
  assert.match(hud, /parts\.push\(`[^`]*`\);/);
  assert.match(hud, /const html = parts\.join\(""\);/);
  assert.equal(hud.match(/\bhtml\s*[+|&?]{0,2}=(?!=)/g)?.length, 1, "html 只在 join 時賦值");
  // 讀音小視窗：placeholder 只傳固定文字，其他的跳脫
  const pop = /pop\.innerHTML = `([^`]*)`/.exec(kana)![1];
  assert.deepEqual([...pop.matchAll(/\$\{([^}]*)\}/g)].map(m => m[1]), ["placeholder", "escH(allLabel)"]);
  const calls = [...kana.matchAll(/\bkanaPop\((?!rb: )([^,]*), ([^,]*),/g)].map(m => m[2]);
  assert.ok(calls.length >= 2 && calls.every(a => /^"[^"<>&]*"$/.test(a)), JSON.stringify(calls));
}

console.log("原始碼檢查通過");
