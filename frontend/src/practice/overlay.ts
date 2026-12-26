// 移植自 static/app.js 的「直播歌詞（/overlay）同步」與設定：把目前的歌、歌詞和播放時間送給本機伺服器，直播畫面再來讀
import { reactive } from "vue";
import { api, toast } from "../lib/api";
import { practiceShown } from "../lib/state";
import { store } from "../lib/store";
import { cur, S } from "./engine";
import { kanaSegs } from "./kana";
import { isPunct } from "./lyrics";

// 這個視窗的編號：同時開好幾個練唱視窗時，伺服器靠它分辨直播歌詞是哪個視窗送的（live.py 的 _ov_yields）
const WIN = Math.random().toString(36).slice(2);
const OV = { last: 0, sent: null as null | Record<string, any>, lines: "", busy: false, act: false, need: false, redo: false };
// 使用者跳轉（engine.ts 的 seek）：算有動作。循環跳回、時鐘誤差也會讓播放位置跳，但不算，不然會搶走別的視窗的直播歌詞
export function overlaySeek() { OV.act = true; }
export function overlaySync() {
  const now = performance.now();
  const active = practiceShown() && S.song;
  const t = active ? cur() : 0;
  const st = { sid: active ? S.song!.id : null, playing: !!(active && S.playing), rate: S.speed || 1, color: !!S.charColor, key: active ? S.key : 0 };
  const prev = OV.sent;
  if (OV.busy) return;
  const act = OV.act || !prev || prev.sid !== st.sid || prev.playing !== st.playing || prev.rate !== st.rate || prev.color !== st.color || prev.key !== st.key;
  const changed = act || OV.need || Math.abs(t - (prev!.t + (prev!.playing ? (now - prev!.at) / 1000 * prev!.rate : 0))) > 0.25;
  if (!changed && now - OV.last < (st.playing ? 2000 : 5000)) return;
  const user = act || OV.redo;   // redo：上一筆使用者動作沒送到。這一筆照樣算動作，但等到下次定時同步才送：這裡每一幀都會跑，馬上重試會一直送
  OV.act = OV.need = OV.redo = false;
  // 不在練唱畫面的視窗不送心跳：另一個視窗（直播分享用視窗）正在播時，送 sid:null 會讓伺服器清掉直播歌詞
  if (!active && (!prev || prev.sid == null)) return;
  const body: Record<string, any> = { ...st, t, win: WIN, beat: !user, title: active ? S.song!.title : "", artist: active ? S.song!.artist || "" : "" };
  if (active) {
    const lines = JSON.stringify(S.lines.map((l, i) => {
      const u = (l.chars || []).filter(c => !isPunct(c.c));   // 標點不唱：不單獨上色，跟著前一個字
      return { t: l.t, end: l.end, text: l.text, c: u.map(c => c.t), u: u.map(c => c.c), r: kanaSegs(l.text, i) };
    }));
    if (lines !== OV.lines) { body.lines = JSON.parse(lines); OV.lines = lines; }
  } else OV.lines = "";
  OV.busy = true; OV.last = now; OV.sent = { ...st, t, at: now };
  let need = false;
  fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout?.(5000) })   // fork（F14）
    .then(async r => {
      if (!r.ok) throw new Error(String(r.status));
      need = !!(await r.json()).need_lines;   // 伺服器沒有這個視窗的歌詞，這一筆沒收
    })
    .catch(() => { OV.lines = ""; OV.redo = user; if (!active) OV.sent = prev; })   // 清除沒送到：留著原本的 sid，下一輪再試
    .finally(() => {
      OV.busy = false;
      // 馬上補送，不等計時器（視窗縮小時可能一分鐘才一次）。照原本那筆算不算使用者動作，不然定時同步會變成搶別的視窗；已經離開（overlayLeave）就不補
      if (need && OV.sent) { OV.lines = ""; OV.act ||= user; OV.need = true; overlaySync(); }
    });
}

// 練唱頁重新整理或關掉：清掉直播歌詞，不然伺服器會照最後的時間一直往後推。別的視窗送的歌伺服器不會清
export function overlayLeave() {   // pagehide（engine.ts 的 bindEls 掛上）
  if (OV.sent?.sid == null) return;
  navigator.sendBeacon("/api/overlay", new Blob([JSON.stringify({ sid: null, win: WIN })], { type: "application/json" }));
  OV.sent = null; OV.lines = "";   // 從上一頁快取回來時整份重送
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
