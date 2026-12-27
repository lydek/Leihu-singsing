// 鍵盤與對話框的自我檢查（不需要測試框架、不需要瀏覽器）：npm test
// src 裡的 import 不寫副檔名（給 Vite 用），Node 直接跑 .ts 時找不到：沒有副檔名的相對路徑補上 .ts 再找
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
registerHooks({
  resolve(spec, ctx, next) {
    try { return next(spec, ctx); }
    catch (e) { if (/^\.\.?\//.test(spec) && !/\.\w+$/.test(spec)) return next(spec + ".ts", ctx); throw e; }
  },
});

await import("vue");   // 先載入 Vue：它看到有 document 就會當成瀏覽器去建元素
// 假的 document：模組載入時會掛 keydown、找 #toast
const toastEl = { open: false, log: [] as string[],
  matches(s: string) { return s === ":popover-open" && this.open; },
  showPopover() { this.open = true; this.log.push("show"); }, hidePopover() { this.open = false; this.log.push("hide"); } };
Object.assign(globalThis, {
  document: { addEventListener() {}, getElementById: (id: string) => (id === "toast" ? toastEl : null) },
  window: { setTimeout: () => 0 },
});

const { imeBusy } = await import("../src/lib/util.ts");
const { escKey, modalStack } = await import("../src/lib/dialogs.ts");
const { restackToast, toast, toastState } = await import("../src/lib/api.ts");

// 輸入法選字中：isComposing，或 Safari 先送 compositionend 時的 keyCode 229
const key = (o: Partial<KeyboardEvent>) => o as KeyboardEvent;
assert.deepEqual([key({ isComposing: true }), key({ keyCode: 229 }), key({ keyCode: 13 })].map(imeBusy), [true, true, false]);

// 對話框按 Esc：按最上層的關閉鈕；選字中不按，但要 preventDefault，瀏覽器才不會送 cancel 關掉對話框
const clicked: string[] = [];
const dlg = (name: string, disabled = false, dataset = {}) =>
  ({ dataset, querySelector: () => ({ disabled, click: () => clicked.push(name) }) }) as unknown as HTMLDialogElement;
const esc = (o: Partial<KeyboardEvent> = {}) => {
  let p = false;
  escKey(key({ key: "Escape", keyCode: 27, defaultPrevented: false, preventDefault: () => (p = true), ...o }));
  return p;
};
assert.equal(esc(), false);   // 沒有對話框：不管
modalStack.push(dlg("a"), dlg("b"));
assert.deepEqual([esc(), esc({ isComposing: true }), esc({ keyCode: 229 }), esc({ defaultPrevented: true }), esc({ key: "Enter" })],
  [true, true, true, false, false]);
assert.deepEqual(clicked, ["b"]);   // 只按了一次，而且是最上層的
modalStack.push(dlg("busy", true));
assert.equal(esc(), true);          // 關閉鈕停用（忙碌中）：擋下、不關
modalStack.push(dlg("export", false, { busy: "true" }));
assert.equal(esc(), true);          // 正在匯出（data-busy）：一樣擋下、不關，關閉鈕還能按
assert.deepEqual(clicked, ["b"]);
modalStack.length = 0;

// toast 顯示中才開對話框：重新顯示，排到對話框上面；已經收起來的不要又跳出來
toast("已加入");
toastEl.log.length = 0;
restackToast();
assert.deepEqual(toastEl.log, ["hide", "show"]);
toastState.shown = false; toastEl.open = false; toastEl.log.length = 0;
restackToast();
assert.deepEqual(toastEl.log, []);

console.log("ok");
