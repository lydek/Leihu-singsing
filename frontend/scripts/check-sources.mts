// 讀原始碼的檢查（執行起來測不到、或要整個畫面才測得到的約定）：npm test
// 移植自 tests/test_frontend_live.py 的 F15、Codex 審查測試
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const read = (p: string) => readFileSync(join(SRC, p), "utf-8").replace(/\r\n/g, "\n");
const vueFiles = (d = ""): string[] => readdirSync(join(SRC, d)).flatMap(f => {
  const p = join(d, f);
  return statSync(join(SRC, p)).isDirectory() ? vueFiles(p) : p.endsWith(".vue") ? [p] : [];
});

// ---- 每個對話框都有 Esc 要按的那個關閉鈕（test_every_dialog_has_the_button_escape_clicks）
// Esc 按的是 lib/dialogs.ts 用這個選擇器找到的按鈕；對話框沒有的話 Esc 關不掉
assert.ok(read("lib/dialogs.ts").includes(`querySelector<HTMLButtonElement>('[id$="-close"], #ytn-ok')`), "dialogs.ts 的 Esc 選擇器改了：這裡要一起改");
const dialogs: string[] = [];
for (const f of vueFiles()) {
  const s = read(f);
  if (f !== join("components", "ModalDialog.vue")) assert.ok(!/<dialog\b/.test(s), `${f}：對話框要用 <ModalDialog>`);
  for (const m of s.matchAll(/<ModalDialog\b[^>]*\bid="([\w-]+)"[\s\S]*?<\/ModalDialog>/g)) {
    dialogs.push(m[1]);
    const closers = [...m[0].matchAll(/\sid="([\w-]+)"/g)].map(x => x[1]).filter(id => id.endsWith("-close") || id === "ytn-ok");
    assert.equal(closers.length, 1, `${f} #${m[1]}：${JSON.stringify(closers)}`);
    assert.match(m[0], new RegExp(`<button\\b[^>]*\\sid="${closers[0]}"`), `${f} #${m[1]}：#${closers[0]} 要是 <button>`);
  }
}
assert.ok(dialogs.length >= 12, String(dialogs));

// ---- 接用別的歌曲庫：接用成功後才標記等著重傳的錄音作廢（test_adopting_a_library_marks_pending_uploads_stale）
assert.match(read("components/dialogs/StorageDialog.vue"),
  /async function adopt\(\) \{[\s\S]*?await api\("\/api\/storage\/adopt"[^\n]*\n\s*bumpLibGen\(\);/);

// ---- 歌詞寫進 innerHTML 的地方只用跳脫過的 furiHTML（kana 檢查測跳脫本身）
{
  const s = read("practice/engine.ts");
  assert.deepEqual([...s.matchAll(/[\w!.]+\.innerHTML = \w+/g)].map(m => m[0]),
    ["E!.hud.innerHTML = html", "node.innerHTML = h", "c.innerHTML = h"]);
  assert.equal(s.match(/const h = furiHTML\(text, (li|i)\)/g)?.length, 2);
}

console.log("原始碼檢查通過");
