// 移植自 static/app.js 的「直播歌詞（/overlay）同步」與設定：把目前的歌、歌詞和播放時間送給本機伺服器，直播畫面再來讀
import { reactive } from "vue";
import { practiceShown } from "../lib/state";
import { store } from "../lib/store";
import { cur, S } from "./engine";
import { kanaSegs } from "./kana";

const OV = { last: 0, sent: null as null | Record<string, any>, lines: "", busy: false };
export function overlaySync() {
  const now = performance.now();
  const active = practiceShown() && S.song;
  const t = active ? cur() : 0;
  const st = { sid: active ? S.song!.id : null, playing: !!(active && S.playing), rate: S.speed || 1, color: !!S.charColor, key: active ? S.key : 0 };
  const prev = OV.sent;
  const changed = !prev || prev.sid !== st.sid || prev.playing !== st.playing || prev.rate !== st.rate || prev.color !== st.color || prev.key !== st.key
    || Math.abs(t - (prev.t + (prev.playing ? (now - prev.at) / 1000 * prev.rate : 0))) > 0.25;
  if (OV.busy || (!changed && now - OV.last < (st.playing ? 2000 : 5000))) return;
  const body: Record<string, any> = { ...st, t, title: active ? S.song!.title : "", artist: active ? S.song!.artist || "" : "" };
  if (active) {
    const lines = JSON.stringify(S.lines.map((l, i) => ({ t: l.t, end: l.end, text: l.text, c: (l.chars || []).map(c => c.t), r: kanaSegs(l.text, i) })));
    if (lines !== OV.lines) { body.lines = JSON.parse(lines); OV.lines = lines; }
  } else OV.lines = "";
  OV.busy = true; OV.last = now; OV.sent = { ...st, t, at: now };
  fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout?.(5000) })   // fork（F14）
    .catch(() => { OV.lines = ""; }).finally(() => { OV.busy = false; });
}

/* 直播歌詞設定視窗 */
export const OVO = reactive(Object.assign({ info: "off" }, store.get("overlayOpts", { lines: "2", size: 56, pos: "bottom", align: "center", font: "huninn", color: "#f0a04a", bg: "none" })) as Record<string, any>);
export function overlayUrl() {
  const q = new URLSearchParams({ lines: OVO.lines, size: OVO.size, pos: OVO.pos, align: OVO.align, font: OVO.font || "huninn", color: OVO.color.replace("#", ""), bg: OVO.bg, info: OVO.info || "off" });
  return `${location.origin}/overlay?${q}`;
}
export function setOvo(k: string, v: string) { OVO[k] = k === "size" ? +v : v; store.set("overlayOpts", { ...OVO }); }
