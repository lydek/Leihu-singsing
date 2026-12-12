// 移植自 static/app.js 的「直播歌詞（/overlay）同步」與設定：把目前的歌、歌詞和播放時間送給本機伺服器，直播畫面再來讀
import { reactive } from "vue";
import { api, toast } from "../lib/api";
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
  // 不在練唱畫面的視窗不送心跳：另一個視窗（直播分享用視窗）正在播時，送 sid:null 會讓伺服器清掉直播歌詞
  if (!active && (!prev || prev.sid == null)) return;
  const body: Record<string, any> = { ...st, t, title: active ? S.song!.title : "", artist: active ? S.song!.artist || "" : "" };
  if (active) {
    const lines = JSON.stringify(S.lines.map((l, i) => ({ t: l.t, end: l.end, text: l.text, c: (l.chars || []).map(c => c.t), r: kanaSegs(l.text, i) })));
    if (lines !== OV.lines) { body.lines = JSON.parse(lines); OV.lines = lines; }
  } else OV.lines = "";
  OV.busy = true; OV.last = now; OV.sent = { ...st, t, at: now };
  // 離開練唱畫面時帶 if_sid：伺服器上的歌還是這個視窗送的才清掉，另一個視窗已經在播別首就不動
  // shortcut: 兩個視窗播同一首時仍會被清掉（要等換歌），要完全避免得讓伺服器分辨是哪個視窗送的
  if (!active) body.if_sid = prev!.sid;
  fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout?.(5000) })   // fork（F14）
    .then(r => { if (!r.ok) throw new Error(String(r.status)); })
    .catch(() => { OV.lines = ""; if (!active) OV.sent = prev; })   // 清除沒送到：留著原本的 sid，下一輪再試
    .finally(() => { OV.busy = false; });
}

/* 直播歌詞設定視窗 */
export const OVO = reactive(Object.assign({ info: "off" }, store.get("overlayOpts", { lines: "2", size: 56, pos: "bottom", align: "center", font: "huninn", color: "#f0a04a", bg: "none" })) as Record<string, any>);
// fork：樣式存伺服器，網址不帶參數：/overlay 每 2 秒重讀，改了設定 OBS 自動套用，網址只要貼一次。
// 這台電腦的瀏覽器資料留一份，伺服器還沒存過時拿來補上
const ovoStyle = () => ({ lines: OVO.lines, size: OVO.size, pos: OVO.pos, align: OVO.align, font: OVO.font || "huninn", color: OVO.color.replace("#", ""), bg: OVO.bg, info: OVO.info || "off" });
export const overlayUrl = () => `${location.origin}/overlay`;
// rev：這個視窗改過幾次設定；saving：還在送的儲存；loadSeq：只收最後一次讀取的結果
let saveT: number | undefined, rev = 0, saving = 0, loadSeq = 0, saveChain: Promise<unknown> = Promise.resolve();
function saveOvo() {
  clearTimeout(saveT); saveT = undefined;
  saving++;
  // 一個一個送、送的當下才取設定：前一次還沒送完又改了，伺服器最後存的仍是最新的
  saveChain = saveChain.then(() => api("/api/ui-prefs", { json: { overlayStyle: ovoStyle() } }).catch((e: Error) => toast(e.message)))
    .finally(() => saving--);
  return saveChain;
}
export async function loadOvo() {
  if (saveT || saving) return;   // 還有沒存完的修改：這個視窗的就是最新的
  const r = rev, n = ++loadSeq;
  try {
    const s = (await api("/api/ui-prefs")).overlayStyle || {};
    if (r !== rev || n !== loadSeq) return;   // 等回應時改過設定，或之後又讀了一次：這份是舊的
    if (!Object.keys(s).length) return void saveOvo();
    Object.assign(OVO, s, { size: +s.size || OVO.size, color: s.color ? `#${s.color}` : OVO.color });
    store.set("overlayOpts", { ...OVO });
  } catch (e: any) { toast(e.message); }
}
export function setOvo(k: string, v: string) {
  rev++;
  OVO[k] = k === "size" ? +v : v; store.set("overlayOpts", { ...OVO });
  clearTimeout(saveT); saveT = window.setTimeout(saveOvo, 300);   // 拉字級拉桿時不要每格都寫檔
}
