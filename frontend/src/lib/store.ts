// 移植自 static/app.js 的 store：設定存在瀏覽器；音量類另外存到伺服器（ui_prefs.json），
// 因為瀏覽器的儲存空間跟著連接埠走，連接埠一換就會回到預設音量。
const SERVER_PREFS = ["masterVol", "micGain", "lastVol"];

// 原版用同步 XHR 在載入時讀；這裡改成掛載畫面前 await，效果相同
export async function loadServerPrefs() {
  try {
    const r = await fetch("/api/ui-prefs");
    if (!r.ok) return;
    const p = (await r.json()) || {};
    for (const k of SERVER_PREFS) if (p[k] != null) localStorage.setItem(k, JSON.stringify(p[k]));
  } catch {}
}

const prefQ: Record<string, unknown> = {};
let prefT: number | undefined;
export const store = {
  get<T>(k: string, d: T): T {
    try {
      const v = localStorage.getItem(k);
      return v == null ? d : JSON.parse(v);
    } catch {
      return d;
    }
  },
  set(k: string, v: unknown) {
    try { localStorage.setItem(k, JSON.stringify(v)); } catch {}
    if (SERVER_PREFS.includes(k)) {   // 拉音量時不用每一下都寫檔：停 0.5 秒再存
      prefQ[k] = v;
      clearTimeout(prefT);
      prefT = window.setTimeout(() => {
        const body = JSON.stringify(prefQ);
        for (const q of Object.keys(prefQ)) delete prefQ[q];
        fetch("/api/ui-prefs", { method: "POST", headers: { "Content-Type": "application/json" }, body }).catch(() => {});
      }, 500);
    }
  },
};

// 字體：粉圓（內建）／楷書／黑體
export function applyFont(f: string) {
  f = ["huninn", "kai", "sans"].includes(f) ? f : "huninn";
  document.documentElement.dataset.font = f;
  store.set("font", f);
  if (f === "huninn" && document.fonts) document.fonts.load('20px "jf open huninn"').catch(() => {});
}
