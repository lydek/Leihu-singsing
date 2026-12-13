import { reactive } from "vue";

// 同 static/app.js 的 api()：帶 json 就用 POST 送 JSON，回應不是 2xx 時丟出伺服器的錯誤訊息
export async function api<T = any>(path: string, opts: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...o } = opts;
  if (json !== undefined) {
    o.body = JSON.stringify(json);
    o.headers = { "Content-Type": "application/json" };
    o.method = o.method || "POST";
  }
  const r = await fetch(path, o);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw Object.assign(new Error((data && data.error) || `請求失敗（${r.status}）`), { status: r.status });   // fork（F5）：附上狀態碼，呼叫端才分得出伺服器拒絕還是暫時連不上
  return data;
}

export const toastState = reactive({ msg: "", shown: false });
let toastTimer: number | undefined;
export function toast(msg: string, ms = 3500) {
  toastState.msg = msg;
  toastState.shown = true;
  // #toast 是 popover：在頂層才蓋得過 showModal() 的對話框；每次重新顯示，排到最新打開的對話框上面
  const el = document.getElementById("toast");
  el?.hidePopover?.(); el?.showPopover?.();
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toastState.shown = false; el?.hidePopover?.(); }, ms);
}
// toast 顯示中才打開的對話框會蓋住它（頂層依顯示順序）：重新顯示一次，排到最上面（ModalDialog.vue 打開時呼叫）
export function restackToast() {
  const el = document.getElementById("toast");
  if (toastState.shown && el?.matches?.(":popover-open")) { el.hidePopover(); el.showPopover(); }
}
