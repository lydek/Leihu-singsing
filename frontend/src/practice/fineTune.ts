// 移植自 static/app.js 的「2.4.2 歌詞逐字微調視窗（一次看三句）」段（上游 8f4f4ff、bed2936，含 fork 2.4.2 同步的修正）
import { reactive } from "vue";
import { api, toast } from "../lib/api";
import { spaceForButton } from "../lib/dialogs";
import { clamp, fmt } from "../lib/util";
import { changeVariant, colors, cur, distributeChars, lineIndexAt, lineLimit, pause, play, S, seek, setLineEnds } from "./engine";
import { CJK, isPunct, unitsText, type Line } from "./lyrics";
import { commitLines, liveAdjust } from "./lyricsPanel";

type Sel = { li: number; i: number };
type Hit = { x0: number; x1: number; y0: number; y1: number; li: number; i: number };
// 畫面用得到的狀態；選取的字的資訊每一幀由 ftSyncSel 更新（值沒變就不會重畫）
export const FT = reactive({
  open: false, k: 0, total: 0, loop: true, song: "",
  sel: null as Sel | null,
  checkN: 0,   // 還有幾句需檢查
  info: { c: "—", t: "", owner: "點一個字來選取", why: "", canPrev: false, canNext: false },
});
let cv: HTMLCanvasElement | null = null, raf = 0, saved: [number | null, number | null] | null = null;
let drag: (Sel & { dx: number; moved: boolean }) | { seek: true } | null = null;
let hits: Hit[] = [];
let env: Float32Array | null = null, envSpeed = 0, envBuf: AudioBuffer | null = null;

const ftLines = () => [FT.k - 1, FT.k, FT.k + 1].filter(i => i >= 0 && i < S.lines.length);
function ftEnsureChars(i: number) {   // 沒有逐字時間的句子：先照旋律放好（只用來顯示，拖過才算數）
  const l = S.lines[i];
  if (!l.chars || !l.chars.length || l.chars.some(u => u.t == null && !isPunct(u.c))) { l.chars = distributeChars({ ...l, chars: null }, lineLimit(i)); l.autoChars = true; }
}
export function ftRange(): [number, number] {
  const ks = ftLines(), a = S.lines[ks[0]], z = S.lines[ks[ks.length - 1]];
  const after = S.lines[ks[ks.length - 1] + 1];
  const end = after ? Math.min(after.t, (z.end || z.t + 5) + 1.2) : (z.end || z.t + 5) + 1;
  return [Math.max(0, a.t - 0.8), Math.max(end, a.t + 3)];
}
export const ftEnvBuf = () => envBuf;   // 給 scripts/check-fine-tune.mts：快取抓著的音訊
export function ftEnv() {   // 主唱的音量包絡（每 0.02 秒），畫「歌聲音量」用
  const b = S.bufs && S.bufs.lead;
  if (!b) return null;
  if (env && envSpeed === S.speed && envBuf === b) return env;   // fork（2.4.2 同步）：換歌後同速度也要重算
  const d = b.getChannelData(0), hop = Math.round(b.sampleRate * 0.02), n = Math.floor(d.length / hop), e = new Float32Array(n);
  let mx = 1e-6;
  for (let i = 0; i < n; i++) { let s2 = 0; for (let j = i * hop; j < (i + 1) * hop; j += 4) s2 += d[j] * d[j]; e[i] = Math.sqrt(s2 / (hop / 4)); mx = Math.max(mx, e[i]); }
  for (let i = 0; i < n; i++) e[i] /= mx;
  env = e; envSpeed = S.speed; envBuf = b;
  return env;
}
const FT_RULER = 24, FT_LINES = 56;
function ftGeom() {
  const W = cv!.clientWidth, H = cv!.clientHeight, [t0, t1] = ftRange();
  const L = 16, R = W - 16, px = (R - L) / (t1 - t0);
  const chipY = H - 104, waveTop = H - 182, waveBot = H - 120, melTop = FT_LINES + 10, melBot = waveTop - 12;
  const ks = ftLines();
  let lo = 127, hi = 0;
  for (const n of S.notes) if (n.e > t0 && n.s < t1) { lo = Math.min(lo, n.m); hi = Math.max(hi, n.m); }
  if (lo > hi) { lo = 55; hi = 72; }
  lo -= 2; hi += 2;
  return { W, H, t0, t1, L, px, ks, chipY, waveTop, waveBot, melTop, melBot, lo, hi,
           x: (t: number) => L + (t - t0) * px, tx: (x: number) => t0 + (x - L) / px,
           y: (m: number) => melTop + (hi - m) / Math.max(1, hi - lo) * (melBot - melTop) };
}
const ftRole = (i: number) => (i < FT.k ? "prev" : i > FT.k ? "next" : "cur");
const ftColor = (i: number) => { const r = ftRole(i); return r === "prev" ? colors.muted : r === "cur" ? colors.melody : colors.accent; };
function ftDraw() {
  if (!FT.open || !cv) return;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d")!; g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const G = ftGeom(), C = colors;
  g.font = "11px system-ui, sans-serif"; g.textBaseline = "top";
  for (let t = Math.ceil(G.t0); t <= G.t1; t++) {   // 每秒一條線
    g.fillStyle = C.line; g.fillRect(G.x(t), 0, 1, H);
    g.fillStyle = C.muted; g.fillText(fmt(t, 0), G.x(t) + 3, 6);
  }
  // 句子開頭標記
  for (const i of G.ks) {
    const l = S.lines[i], x = G.x(l.t);
    g.fillStyle = ftColor(i); g.fillRect(x, FT_RULER, 3, 26);
    // 句子文字只畫到下一句開頭之前：相鄰兩句的字不疊在一起
    const next = S.lines[i + 1];
    g.save(); g.beginPath(); g.rect(x, FT_RULER, Math.max(0, (next ? G.x(next.t) : W) - x - 4), 26); g.clip();
    g.font = "13px system-ui, sans-serif"; g.fillText(l.text.slice(0, 40), x + 7, FT_RULER + 6); g.restore();
  }
  // 旋律
  g.font = "11px system-ui, sans-serif"; g.fillStyle = C.muted; g.fillText("旋律", 8, G.melTop - 4);
  for (const n of S.notes) {
    if (n.e < G.t0 || n.s > G.t1) continue;
    const owner = G.ks.slice().reverse().find(i => S.lines[i].t <= n.s + 0.05);
    g.fillStyle = owner == null ? C.line : ftColor(owner);
    g.globalAlpha = 0.85; g.fillRect(G.x(n.s), G.y(n.m) - 4, Math.max(3, (n.e - n.s) * G.px), 8); g.globalAlpha = 1;
  }
  // 歌聲音量
  g.fillStyle = C.line; g.fillRect(0, G.waveTop - 6, W, 1); g.fillStyle = C.muted; g.fillText("歌聲音量", 8, G.waveTop - 2);
  const e = ftEnv();
  if (e) {
    const mid = (G.waveTop + G.waveBot) / 2 + 6, hh = (G.waveBot - G.waveTop) / 2;
    g.fillStyle = C.voice || C.muted; g.globalAlpha = 0.55;
    for (let x = G.L; x < W - 16; x += 3) {
      const t = G.tx(x), k = Math.floor(t / S.speed / 0.02);
      const v = e[k] || 0, h = Math.max(1, v * hh);
      g.fillRect(x, mid - h, 2, h * 2);
    }
    g.globalAlpha = 1;
  }
  // 字
  g.fillStyle = C.line; g.fillRect(0, G.chipY - 14, W, 1); g.fillStyle = C.muted; g.fillText("字（拖曳調整時間）", 8, G.chipY - 12);
  hits = [];
  const pos = new Map(G.ks.map(i => [i, ftCharPos(S.lines[i])]));
  g.font = "bold 20px system-ui, sans-serif"; g.textBaseline = "middle"; g.textAlign = "center";
  const rowEnd = [-1e9, -1e9];   // 字靠太近時改排第二排，不會互相蓋住
  for (const i of G.ks) {
    const l = S.lines[i];
    (l.chars || []).forEach((u, j) => {
      if (isPunct(u.c) || u.t == null) return;
      const x = G.x(u.t), w = Math.max(30, g.measureText(u.c).width + 14), sel = FT.sel && FT.sel.li === i && FT.sel.i === j;
      const row = x >= rowEnd[0] + 2 ? 0 : x >= rowEnd[1] + 2 ? 1 : (rowEnd[0] <= rowEnd[1] ? 0 : 1);
      rowEnd[row] = x + w;
      const y = G.chipY + row * 46;
      g.fillStyle = sel ? C.ink : ftColor(i); g.globalAlpha = l.autoChars && !sel ? 0.55 : 1;
      g.fillRect(x, y + 2, w, 40); g.globalAlpha = 1;
      g.fillRect(x, G.chipY - 6, 2, 8 + row * 46);
      if (flags.get(l)?.low?.includes(pos.get(i)![j])) { g.fillStyle = "#e05050"; g.fillRect(x, y + 43, w, 3); }
      g.fillStyle = sel ? C.panel : (ftRole(i) === "prev" ? C.panel : C.bg); g.fillText(u.c, x + w / 2, y + 22);
      hits.push({ x0: x, x1: x + w, y0: y, y1: y + 44, li: i, i: j });
    });
  }
  g.textAlign = "left"; g.textBaseline = "alphabetic";
  // 播放位置
  const px = G.x(cur());
  if (px >= 0 && px <= W) { g.fillStyle = C.ink; g.fillRect(px - 1, FT_RULER, 2, H - FT_RULER); }
  ftSyncSel();
}
export function ftLoopFrame() { if (FT.open) raf = requestAnimationFrame(ftLoopFrame); ftDraw(); }   // fork（F1）：先排下一幀，畫一次出錯不會整個停住；export：給 scripts/check-fine-tune.mts
function ftSetLoop() {
  if (!FT.loop) { S.loopA = S.loopB = null; S.dirty = true; return; }
  const [t0, t1] = ftRange(); S.loopA = t0; S.loopB = t1; S.dirty = true;
}
export function ftGo(k: number) {
  FT.k = clamp(k, 0, S.lines.length - 1); FT.total = S.lines.length;
  ftLines().forEach(ftEnsureChars);
  const l = S.lines[FT.k], first = l.chars!.findIndex(u => !isPunct(u.c));
  FT.sel = first >= 0 ? { li: FT.k, i: first } : null;
  ftSetLoop();
  if (!S.playing) seek(ftRange()[0]);
}
// 2.4.3（上游 e27cbfa）：強制對齊沒把握的句子（lyrics_check.json）。用句子文字對回目前的歌詞，改過字的句子就不再標
type Check = { line: number; reasons?: string[]; low?: number[]; text?: string };   // text：清單存的那句原文
let flags = new Map<Line, Check>(), checkReq = 0;
async function ftLoadCheck() {
  flags = new Map(); FT.checkN = 0;
  const req = ++checkReq, sid = S.song!.id;
  try {
    const r = await api(`/api/songs/${sid}/align/check`);
    if (req !== checkReq || !FT.open || S.song?.id !== sid) return;   // 回應前已關掉、重開或換歌
    const norm = (s: string) => s.replace(/\s+/g, " ").trim();   // 逐字歌詞會把全形、連續空白收成一個半形
    const at = (texts: string[], text: string) => texts.flatMap((s, i) => (norm(s) === norm(text) ? [i] : []));   // 這句文字出現在哪幾行
    const texts: string[] = r.texts || [], now = S.lines.map(l => l.text);
    const taken = new Set<number>();
    for (const c of (r.lines || []) as Check[]) {
      const text = texts[c.line] ?? "", was = at(texts, text), is = at(now, text);
      // fork：副歌重複的句子，前後插入或刪除別句時照順序，第幾次出現就配第幾次；次數變了才找最近、還沒配過的
      const best = was.length === is.length ? is[was.indexOf(c.line)]
        : is.filter(i => !taken.has(i)).sort((a, b) => Math.abs(a - c.line) - Math.abs(b - c.line))[0];
      if (best != null) { taken.add(best); flags.set(S.lines[best], { ...c, text }); }
    }
    FT.checkN = flags.size;
  } catch {}   // 沒有就算了
}
export function ftNextCheck() {
  const idx = [...flags.keys()].map(l => S.lines.indexOf(l)).filter(i => i >= 0).sort((a, b) => a - b);
  if (!idx.length) return toast("沒有需要檢查的句子了", 1500);
  ftGo(idx.find(i => i > FT.k) ?? idx[0]);
  if (!S.playing) { seek(ftRange()[0]); play(); }
}
function ftResolve(l: Line) {   // 這句調整過：不再標需檢查
  const c = flags.get(l);
  if (!c) return;
  flags.delete(l);
  FT.checkN = flags.size;
  api(`/api/songs/${S.song!.id}/align/check/resolve`, { json: { text: c.text, line: c.line } }).catch(() => {});
}
function ftCharPos(l: Line) {   // 每個字在句子文字裡的位置（對應需檢查清單裡沒把握的字；用清單存的原文算）
  const text = flags.get(l)?.text ?? l.text;
  let at = 0;
  return (l.chars || []).map(u => { const p = text.indexOf(u.c, at); if (p >= 0) at = p + u.c.length; return p; });
}
export function openFineTune() {
  if (!S.song || !S.lines.length) return toast("這首歌還沒有含時間的歌詞");
  saved = [S.loopA, S.loopB];
  FT.song = `${S.song.title}${S.song.artist ? " · " + S.song.artist : ""}`;
  FT.open = true;
  ftLoadCheck();
  ftGo(Math.max(0, lineIndexAt(cur())));
  cancelAnimationFrame(raf); raf = requestAnimationFrame(ftLoopFrame);
}
export function closeFineTune() {
  if (!FT.open) return;
  FT.open = false; cancelAnimationFrame(raf);
  drag = null;   // 拖到一半按 Esc：重開時不會一移滑鼠就接著拖
  [S.loopA, S.loopB] = saved || [null, null];
  S.dirty = true;
  env = envBuf = null;   // fork（2.4.2 同步）：放掉歌聲音量快取抓著的音訊，換歌清掉 S.bufs 後上一首才真的釋放
}
function ftChanged(li: number) {
  const l = S.lines[li]; l.autoChars = false; ftResolve(l);
  const first = l.chars!.find(u => !isPunct(u.c) && u.t != null);
  if (first) l.t = first.t!;
  setLineEnds(); commitLines(true);
}
function ftFlat() {   // 三句的字照時間順序排成一列（選字、拖曳的上下限用）
  const out: { li: number; i: number; u: { t: number | null } }[] = [];
  for (const li of ftLines()) S.lines[li].chars!.forEach((u, i) => { if (!isPunct(u.c) && u.t != null) out.push({ li, i, u }); });
  return out;
}
function ftMove(li: number, i: number, nt: number) {
  const flat = ftFlat(), k = flat.findIndex(f => f.li === li && f.i === i);
  if (k < 0) return;
  const lo = k > 0 ? flat[k - 1].u.t! + 0.03 : (S.lines[ftLines()[0] - 1]?.t ?? -1) + 0.1;
  const hi = k + 1 < flat.length ? flat[k + 1].u.t! - 0.03 : (S.lines[ftLines().slice(-1)[0] + 1]?.t ?? 1e9) - 0.05;
  flat[k].u.t = Math.round(clamp(nt, Math.max(0, lo), hi) * 100) / 100;
}
function ftSyncSel() {
  const s = FT.sel, f = s && S.lines[s.li] && S.lines[s.li].chars?.[s.i];
  const chars = f ? S.lines[s!.li].chars! : [];
  const first = chars.findIndex(u => !isPunct(u.c)), last = chars.length - 1 - [...chars].reverse().findIndex(u => !isPunct(u.c));
  const n = chars.filter(u => !isPunct(u.c)).length;
  FT.info.c = f ? f.c : "—";
  FT.info.t = f && f.t != null ? fmt(f.t, 2) : "";
  FT.info.owner = f ? `屬於：${{ prev: "上一句", cur: "這一句", next: "下一句" }[ftRole(s!.li)]}` : "點一個字來選取";
  const fl = f ? flags.get(S.lines[s!.li]) : undefined;
  FT.info.why = fl ? (fl.low?.includes(ftCharPos(S.lines[s!.li])[s!.i]) ? "這個字沒把握：" : "這句需檢查：") + (fl.reasons || []).join("、") : "";
  FT.info.canPrev = !!f && s!.i === first && s!.li > 0 && n >= 2;
  FT.info.canNext = !!f && s!.i === last && s!.li < S.lines.length - 1 && n >= 2;
}
export function ftNudge(d: number) {
  if (!FT.sel) return;
  const u = S.lines[FT.sel.li].chars![FT.sel.i];
  ftMove(FT.sel.li, FT.sel.i, (u.t ?? cur()) + d); ftChanged(FT.sel.li);
}
function ftSelStep(dir: number) {
  const flat = ftFlat(); if (!flat.length) return;
  let k = FT.sel ? flat.findIndex(f => f.li === FT.sel!.li && f.i === FT.sel!.i) : -1;
  k = clamp(k + dir, 0, flat.length - 1);
  FT.sel = { li: flat[k].li, i: flat[k].i };
}
const CJK_RE = new RegExp(`[${CJK}]`);
const ftNeedSp = (a: { c: string }, b: { c: string }) => ![a, b].some(u => CJK_RE.test(u.c) || isPunct(u.c));   // fork（2.4.2 同步）：兩邊都是英文等的詞才隔空白
export function ftMoveAcross(dir: number) {   // 句首的字移到上一句結尾／句尾的字移到下一句開頭
  if (!FT.sel) return;
  const li = FT.sel.li, l = S.lines[li], u = l.chars![FT.sel.i], o = S.lines[li + dir];
  if (!o) return;
  ftEnsureChars(li + dir);
  ftResolve(l); ftResolve(o);   // 字搬過句子了：兩句的沒把握位置都不準了
  l.chars!.splice(FT.sel.i, 1);
  const oc = o.chars!;
  if (dir < 0) { const lastU = oc[oc.length - 1]; if (lastU) lastU.sp = ftNeedSp(lastU, u); oc.push({ ...u, sp: false }); }   // fork：英文詞移過去不黏在一起
  else { const first = oc[0]; oc.unshift({ ...u, sp: !!first && ftNeedSp(u, first) }); }
  l.text = unitsText(l.chars!); o.text = unitsText(oc);
  l.autoChars = false; o.autoChars = false;
  const f1 = l.chars!.find(x => !isPunct(x.c)); if (f1) l.t = f1.t!;
  const f2 = oc.find(x => !isPunct(x.c)); if (f2) o.t = f2.t!;
  FT.sel = { li: li + dir, i: dir < 0 ? oc.length - 1 : 0 };
  setLineEnds(); commitLines(true);
  toast(`「${u.c}」改屬於${dir < 0 ? "上一句" : "下一句"}`, 1500);
}
export function ftPlay() { if (S.playing) pause(); else { if (cur() < ftRange()[0] || cur() > ftRange()[1]) seek(ftRange()[0]); play(); } }
export function ftToggleLoop() { FT.loop = !FT.loop; ftSetLoop(); }
export function ftSpeed(v: number) { changeVariant(S.key, v).catch(e => toast(e.message)); }
export function ftNow() { if (FT.sel) { ftMove(FT.sel.li, FT.sel.i, cur() - 0.08 * S.speed); ftChanged(FT.sel.li); } }
export function ftRedist() { const l = S.lines[FT.k]; l.chars = distributeChars({ ...l, chars: null }, lineLimit(FT.k)); ftChanged(FT.k); }

/* 畫布的拖曳：拖字調整時間；只有上方的時間／句子列能跳播放位置 */
const hitAt = (x: number, y: number) => hits.find(h => x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1);
export function ftDown(e: PointerEvent) {
  const x = e.offsetX, y = e.offsetY, h = hitAt(x, y);
  cv!.setPointerCapture(e.pointerId);
  if (h) { FT.sel = { li: h.li, i: h.i }; drag = { li: h.li, i: h.i, dx: x - h.x0, moved: false }; return; }
  drag = null;
  if (y <= FT_RULER + 30) { drag = { seek: true }; seek(ftGeom().tx(x)); }
}
export function ftMovePtr(e: PointerEvent) {
  const x = e.offsetX, y = e.offsetY;
  if (!drag) { cv!.style.cursor = hitAt(x, y) ? "ew-resize" : y <= FT_RULER + 30 ? "pointer" : ""; return; }
  if ("seek" in drag) { if (!S.playing) seek(ftGeom().tx(x)); return; }
  drag.moved = true; ftMove(drag.li, drag.i, ftGeom().tx(x - drag.dx));
}
export function ftUp() { const d = drag; drag = null; if (d && !("seek" in d) && d.moved) ftChanged(d.li); }

/* 視窗開著時，鍵盤只給這個視窗用 */
function onKey(e: KeyboardEvent) {
  if (!FT.open || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")) return;
  if (document.querySelector("dialog:modal")) return;   // 對話框蓋在微調視窗上面時，按鍵給對話框（Esc 關的是對話框，方向鍵不改歌詞時間）
  const k = e.code;
  if (k === "Space" && spaceForButton()) return;   // fork（F3）：鍵盤移到按鈕上，Space 是按那個按鈕
  let used = true;
  if (k === "Escape") closeFineTune();
  else if (k === "Space") ftPlay();
  else if (k === "ArrowLeft" || k === "ArrowRight") { const d = k === "ArrowLeft" ? -1 : 1; if (e.shiftKey) ftNudge(0.05 * d); else ftSelStep(d); }
  else if (k === "Numpad5" || k === "Digit5") ftNow();
  else if (k === "Numpad2" || k === "Digit2") { liveAdjust("cur", null, false); ftLines().forEach(ftEnsureChars); }
  else if (k === "KeyN") ftNextCheck();
  else if (k === "PageUp") ftGo(FT.k - 1);
  else if (k === "PageDown") ftGo(FT.k + 1);
  else used = false;
  if (used) { e.preventDefault(); e.stopImmediatePropagation(); }
}
export function bindFineTune(canvas: HTMLCanvasElement) {
  cv = canvas;
  document.addEventListener("keydown", onKey, true);
}
