import { reactive } from "vue";

/** fetch、讀內容時斷線：瀏覽器給的是英文 Failed to fetch、network error；型別不變，mic.ts 靠它分辨斷線 */
export const offline = (e: any): never => { throw e instanceof TypeError ? new TypeError("連不上練唱台，請確認程式還開著") : e; };
// 同 static/app.js 的 api()：帶 json 就用 POST 送 JSON，回應不是 2xx 時丟出伺服器的錯誤訊息
export async function api<T = any>(path: string, opts: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...o } = opts;
  if (json !== undefined) {
    o.body = JSON.stringify(json);
    o.headers = { "Content-Type": "application/json" };
    o.method = o.method || "POST";
  }
  const r = await fetch(path, o).catch(offline);
  const ct = r.headers.get("content-type") || "";
  const data = await (ct.includes("json") ? r.json() : r.text()).catch(offline);
  if (!r.ok) throw Object.assign(new Error((data && data.error) || `請求失敗（${r.status}）`), { status: r.status });   // fork（F5）：附上狀態碼，呼叫端才分得出伺服器拒絕還是暫時連不上
  return data;
}
// fork（F5 審查）：搬移歌曲庫、安裝更新中被擋（伺服器回 400），做完就會收，不是真的拒絕
export const libMoving = (e: any): boolean => e.status === 400 && /^正在(搬移歌曲庫|安裝更新)/.test(e.message);

export const toastState = reactive({ msg: "", shown: false });
let toastTimer: number | undefined, toastEnd = 0;
export function toast(msg: string, ms = 3500) {
  toastEnd = Date.now() + ms;
  toastState.msg = msg;
  toastState.shown = true;
  // #toast 是 popover：在頂層才蓋得過 showModal() 的對話框；每次重新顯示，排到最新打開的對話框上面
  const el = document.getElementById("toast");
  el?.hidePopover?.(); el?.showPopover?.();
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toastState.shown = false; el?.hidePopover?.(); }, ms);
}
/** 順便做的事失敗了：還在顯示的通知是剛才的結果（例如哪幾首沒有匯入），接在後面，不蓋掉、也不縮短；已經說了同樣的原因就不再說一次 */
export function toastAlso(what: string, why: string) {
  if (!toastState.shown) return toast(`${what}：${why}`);   // 只說原因的話，看起來像剛才的操作失敗
  toast(toastState.msg.includes(why) ? toastState.msg : `${toastState.msg}；${what}：${why}`, Math.max(3500, toastEnd - Date.now()));
}
// toast 顯示中才打開的對話框會蓋住它（頂層依顯示順序）：重新顯示一次，排到最上面（ModalDialog.vue 打開時呼叫）
export function restackToast() {
  const el = document.getElementById("toast");
  if (toastState.shown && el?.matches?.(":popover-open")) { el.hidePopover(); el.showPopover(); }
}
