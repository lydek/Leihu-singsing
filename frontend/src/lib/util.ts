// 移植自 static/app.js 開頭的共用小工具，行為保持一致
export const NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

export const noteName = (m: number) =>
  NAMES[((Math.round(m) % 12) + 12) % 12] + (Math.floor(Math.round(m) / 12) - 1);

// 秒數 → 分:秒。先四捨五入再進位分鐘，59.96 秒才不會變成 0:60.0
export const fmt = (t: number, dec = 1) => {
  t = Math.round(Math.max(0, t) * 10 ** dec) / 10 ** dec;
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s.toFixed(dec).padStart(dec ? dec + 3 : 2, "0")}`;
};

export const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v));

// 放開滑鼠時呼叫。聽整個視窗：按著時切走視窗，或元素被隱藏、停用，元素自己收不到放開
export const onRelease = (f: () => void) => { for (const ev of ["pointerup", "pointercancel", "blur"]) addEventListener(ev, f); };

// 輸入法選字中（注音、日文按 Enter 確定、Esc 取消選字）不能當成完成或取消；229 涵蓋 Safari 先送出 compositionend 的情況
export const imeBusy = (e: KeyboardEvent) => e.isComposing || e.keyCode === 229;

/** 「對準現在位置」這類按鈕的 @keydown.enter：按住 Enter 只算一次，不然時間變成放開的那一刻 */
export const noRepeat = (e: KeyboardEvent) => { if (e.repeat) e.preventDefault(); };

export const keyText = (k: number) => `${k > 0 ? "+" : ""}${k}`;
