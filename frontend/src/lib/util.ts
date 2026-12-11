// 同 static/app.js 的 fmt：秒數 → 分:秒
export const fmt = (t: number, dec = 1) => {
  t = Math.max(0, t);
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s.toFixed(dec).padStart(dec ? dec + 3 : 2, "0")}`;
};

export const keyText = (k: number) => `${k > 0 ? "+" : ""}${k}`;
