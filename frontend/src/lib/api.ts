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
  if (!r.ok) throw new Error((data && data.error) || `請求失敗（${r.status}）`);
  return data;
}

export const toastState = reactive({ msg: "", shown: false });
let toastTimer: number | undefined;
export function toast(msg: string, ms = 3500) {
  toastState.msg = msg;
  toastState.shown = true;
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => (toastState.shown = false), ms);
}
