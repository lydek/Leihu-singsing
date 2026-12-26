// check-*.mts 共用：讓 src 裡的模組在 Node 載入（不需要瀏覽器）。只放載入和一般呼叫會碰到的最小假物件，
// 個別檢查要的行為（fetch、計時器、getUserMedia）在各檔自己換。import 這個檔要放在 import src 之前。
import { registerHooks } from "node:module";
// 保險：模組開的 setInterval 讓 Node 不會自己結束，某個 await 卡住時會一直掛著。30 秒還沒跑完就當失敗
// （用真的 setTimeout，各檔之後換掉 setTimeout 也不受影響）
setTimeout(() => { console.error("檢查超過 30 秒沒跑完：可能有 await 卡住"); process.exit(1); }, 30000).unref();
// src 裡的 import 不寫副檔名（給 Vite 用），Node 直接跑 .ts 時找不到：沒有副檔名的相對路徑補上 .ts 再找
registerHooks({
  resolve(spec, ctx, next) {
    try { return next(spec, ctx); }
    catch (e) { if (/^\.\.?\//.test(spec) && !/\.\w+$/.test(spec)) return next(spec + ".ts", ctx); throw e; }
  },
});
await import("vue");   // 先載入 Vue：它看到有 document 就會當成瀏覽器去建元素

/** 假的元素：記下 class、屬性、子節點的最少操作，夠模組載入和畫面以外的邏輯用 */
export function fakeEl(id = ""): any {
  const cls = new Set<string>();
  return {
    id, hidden: false, value: "", textContent: "", innerHTML: "", dataset: {} as Record<string, string>, style: {} as Record<string, string>,
    children: [] as any[], open: false,
    classList: { add: (c: string) => cls.add(c), remove: (c: string) => cls.delete(c), contains: (c: string) => cls.has(c),
      toggle: (c: string, on?: boolean) => ((on ?? !cls.has(c)) ? cls.add(c) : cls.delete(c), cls.has(c)) },
    addEventListener() {}, removeEventListener() {}, setAttribute() {}, removeAttribute() {}, getAttribute: () => null,
    appendChild(c: any) { this.children.push(c); return c; }, replaceChildren(...c: any[]) { this.children = c; }, remove() {},
    querySelector: () => null, querySelectorAll: () => [], closest: () => null, contains: () => false, matches: () => false,
    focus() {}, blur() {}, click() {}, showPopover() { this.open = true; }, hidePopover() { this.open = false; },
    getContext: () => null, getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 }),
  };
}

const els = new Map<string, any>();
export const getEl = (id: string) => els.get(id) ?? els.set(id, fakeEl(id)).get(id);
const store = new Map<string, string>();
Object.assign(globalThis, {
  document: {
    addEventListener() {}, removeEventListener() {},
    getElementById: getEl, querySelector: () => null, querySelectorAll: () => [], createElement: () => fakeEl(),
    documentElement: fakeEl("html"), body: fakeEl("body"), activeElement: null, hidden: false, visibilityState: "visible",
  },
  window: globalThis,
  localStorage: {
    getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, String(v)),
    removeItem: (k: string) => void store.delete(k), clear: () => store.clear(),
  },
  CSS: { supports: () => false, escape: (s: string) => s },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  requestAnimationFrame: () => 0, cancelAnimationFrame() {},
  ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
  getComputedStyle: () => ({ getPropertyValue: () => "", fontFamily: "" }),
});

// 顯示過的 toast 訊息：#toast 每次顯示都會叫 showPopover
const { toastState } = await import("../src/lib/api.ts");
export const toasts: string[] = [];
getEl("toast").showPopover = function () { this.open = true; toasts.push(toastState.msg); };
