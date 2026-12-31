// 移植自 static/app.js 的「2.4.2 歌詞逐字微調視窗（一次看三句）」段（上游 8f4f4ff、bed2936，含 fork 2.4.2 同步的修正）
import { reactive } from "vue";
import { api, toast } from "../lib/api";
import { inField, spaceForButton } from "../lib/dialogs";
import { clamp, fmt } from "../lib/util";
import { changeVariant, colors, cur, distributeChars, lineIndexAt, lineLimit, pause, play, readColors, S, seek, setLineEnds } from "./engine";
import { between, CJK, followPunct, isPunct, unitsText, type Line } from "./lyrics";
import { checksReady, checksSent, commitLines, endTap, liveAdjust, NO_TIMES, pushUndo, sendCheck, undoLyrics, type Check } from "./lyricsPanel";

type Sel = { li: number; i: number };
type Hit = { x0: number; x1: number; y0: number; y1: number; li: number; i: number };
// 畫面用得到的狀態；選取的字的資訊每一幀由 ftSyncSel 更新（值沒變就不會重畫）
export const FT = reactive({
  open: false, k: 0, total: 0, loop: true, song: "",
  sel: null as Sel | null,
  checkN: 0,   // 還有幾句需檢查
  ab: "" as "" | "a" | "ab",   // fork：A–B 循環：只設了 A／設好了；時間放在 S.loopA、S.loopB
  info: { c: "—", t: "", owner: "點一個字來選取", why: "", canPrev: false, canNext: false },
});
let cv: HTMLCanvasElement | null = null, raf = 0, saved: [number | null, number | null] | null = null;
// 拖曳中：字（u、t0：那個字和拖曳前的時間）／播放位置（t：放開後從哪裡播，還沒移動是 null）／圈出 A–B（Shift＋拖曳；from：從哪裡開始拖）／A 或 B 的邊
let drag: (Sel & { dx: number; moved: boolean; u: { t: number | null }; t0: number | null }) | { t: number | null } | { from: number; to: number } | { edge: "loopA" | "loopB" } | null = null;
let downX = 0, far = false;   // 按下的位置、拖了超過 3 px 沒有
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
const FT_RULER = 24, FT_LINES = 56, FT_FOOT = 20;   // FT_FOOT：下方時間列
const AB_MIN = 0.2;   // A–B 最短幾秒
function ftGeom() {
  const W = cv!.clientWidth, H = cv!.clientHeight, [t0, t1] = ftRange();
  const L = 16, R = W - 16, px = (R - L) / (t1 - t0);
  const chipY = H - 114, waveTop = H - 190, waveBot = H - 130, melTop = FT_LINES + 10, melBot = waveTop - 12;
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
  if (!colors.panel) readColors();   // 旋律關著時主畫面沒畫過，顏色還沒讀
  const G = ftGeom(), C = colors;
  g.font = "11px system-ui, sans-serif"; g.textBaseline = "top";
  for (let t = Math.ceil(G.t0); t <= G.t1; t++) {   // 每秒一條線
    g.fillStyle = C.line; g.fillRect(G.x(t), 0, 1, H);
    g.fillStyle = C.muted; g.fillText(fmt(t, 0), G.x(t) + 3, 6); g.fillText(fmt(t, 0), G.x(t) + 3, H - 14);
  }
  g.fillStyle = C.line; g.fillRect(0, H - FT_FOOT, W, 1);
  // A–B 循環的範圍（拖曳中先畫拖到哪裡）
  const ab = drag && "from" in drag ? [drag.from, drag.to].sort((a, b) => a - b)
    : FT.ab ? [S.loopA!, FT.ab === "ab" ? S.loopB! : null] : null;
  if (ab) {
    const xa = G.x(ab[0]!), xb = ab[1] == null ? null : G.x(ab[1]);
    g.fillStyle = C.accent;
    if (xb != null) { g.globalAlpha = 0.14; g.fillRect(xa, FT_LINES, xb - xa, H - FT_FOOT - FT_LINES); g.globalAlpha = 1; g.fillRect(xb - 2, FT_LINES, 2, H - FT_FOOT - FT_LINES); }
    g.fillRect(xa, FT_LINES, 2, H - FT_FOOT - FT_LINES);
    g.fillText("A", xa + 5, FT_LINES);
    if (xb != null) g.fillText("B", xb - 12, FT_LINES);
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
  const px = G.x(ftHead());
  if (px >= 0 && px <= W) {
    g.fillStyle = C.ink; g.fillRect(px - 1, FT_RULER, 2, H - FT_RULER);
    g.fillRect(px - 5, FT_RULER - 5, 10, 6); g.fillRect(px - 5, H - FT_FOOT, 10, 6);   // 上下的把手
  }
  ftSyncSel();
}
export function ftLoopFrame() { if (FT.open) raf = requestAnimationFrame(ftLoopFrame); ftDraw(); }   // fork（F1）：先排下一幀，畫一次出錯不會整個停住；export：給 scripts/check-fine-tune.mts
function ftSetLoop() {   // 循環這三句（或不循環）；設過的 A–B 取消
  FT.ab = "";
  if (drag && "edge" in drag) drag = null;   // 正在拖 A、B 的線：線沒了，不能接著拖到三句的範圍
  [S.loopA, S.loopB] = FT.loop ? ftRange() : [null, null]; S.dirty = true;
}
export const ftBounds = (): [number, number] => { const [a, b] = ftRange(); return [a, Math.min(b, S.dur || Infinity)]; };   // A、B 可以放在哪裡：最後幾句的範圍會超過歌長
const ftMaxA = () => Math.max(0, ftBounds()[1] - AB_MIN);   // A 後面要留得下 B
function ftSetAB(a: number, b: number) {
  S.loopA = Math.min(a, ftMaxA()); S.loopB = Math.max(b, S.loopA + AB_MIN); FT.ab = "ab";
  seek(S.loopA);   // 播放中就從 A 開始聽，停著就等按播放
}
function ftFitLoop() {   // 歌詞時間變了：循環三句跟著新的範圍；自己設的 A、B 不動，除非三句已經整個移走
  if (drag && "u" in drag) drag.t0 = drag.u.t;   // 拖到一半用按鍵改了別的字：拖到的位置已經一起存了，取消時留在這裡
  const [a, b] = ftRange();
  // 只設了 A：留 1 秒，A 設在最前面時微移第一個字不會取消
  if (!FT.ab || (FT.ab === "a" ? S.loopA! < a - 1 || S.loopA! > ftMaxA() : S.loopB! <= a || S.loopA! >= b)) ftSetLoop();
  else if (FT.ab === "a" && FT.loop) S.loopB = ftBounds()[1];
}
export function ftAB() {   // 按一下設 A，再按設 B，第三下取消（同練唱畫面的「循環 A–B」）
  if (FT.ab === "ab") return ftSetLoop();
  if (FT.ab) {
    if (cur() < S.loopA! + AB_MIN - 1e-6) return toast("B 要比 A 晚，往後播一點再按（A 保留著）");
    S.loopB = cur(); FT.ab = "ab"; return;
  }
  S.loopA = Math.min(cur(), ftMaxA()); S.loopB = FT.loop ? ftBounds()[1] : null;   // 還沒設 B：先播到第三句結束
  FT.ab = "a"; S.dirty = true;
}
// fork：換句先停下，播放位置移到新的那句：原本播放中換句，聲音還留在舊的地方
export function ftGo(k: number) { pause(); ftShow(k); }
function ftShow(k: number) {
  FT.k = clamp(k, 0, S.lines.length - 1); FT.total = S.lines.length;
  ftLines().forEach(ftEnsureChars);
  const l = S.lines[FT.k], first = l.chars!.findIndex(u => !isPunct(u.c));
  FT.sel = first >= 0 ? { li: FT.k, i: first } : null;
  ftSetLoop();
  if (!S.playing) seek(ftRange()[0]);
}
// 2.4.3（上游 e27cbfa）：強制對齊沒把握的句子（lyrics_check.json）。用句子文字對回目前的歌詞，改過字的句子就不再標
let flags = new Map<Line, Check>(), checkReq = 0;
let checks: Check[] = [], checkTexts: string[] = [];   // fork：還沒處理的清單、對齊時每一句的文字：復原換掉整份歌詞時，不用等伺服器就能重新配對
const BRACKETS = /\[[^\]]*\]/g;   // 同 parseLrc
/** fork：標過的句子（texts 的第幾句）現在在第幾句；改過字、刪掉的沒有。和 mms_align.py 的 flags_left 相同，面板的句數是那邊算的 */
export function matchFlags(lines: number[], texts: string[], nowTexts: string[]) {
  const norm = (s: string) => s.replace(BRACKETS, "").replace(/\s+/g, " ").trim();   // 逐字歌詞會把全形、連續空白收成一個半形，也不顯示方括號裡的字
  const was = texts.map(norm), now = nowTexts.map(norm), n = was.length, m = now.length, flagged = new Set(lines.filter(i => was[i]));
  const at = (all: string[], text: string) => all.flatMap((s, i) => (s === text ? [i] : []));
  const out = new Map<number, number>();
  for (const i of flagged) {   // 副歌重複的句子，前後插入或刪除別句時照順序，第幾次出現就配第幾次
    const a = at(was, was[i]), b = at(now, was[i]);
    if (a.length === b.length) out.set(i, b[a.indexOf(i)]);
  }
  if (out.size === flagged.size) return out;
  // 次數變了：整份照順序比對，才知道刪掉的是哪一次。一樣多時先配沒標的：刪掉的多半是標出來的那句
  const w = (i: number) => 2 * n + (flagged.has(i) ? 0 : 1), best = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    best[i][j] = Math.max(best[i + 1][j], best[i][j + 1], was[i] === now[j] ? w(i) + best[i + 1][j + 1] : 0);
  for (let i = 0, j = 0; i < n && j < m;) {
    if (was[i] === now[j] && best[i][j] === w(i) + best[i + 1][j + 1]) { if (flagged.has(i) && !out.has(i)) out.set(i, j); i++; j++; }
    else if (best[i][j] === best[i + 1][j]) i++;
    else j++;
  }
  return out;
}
function ftMatchChecks() {
  const at = matchFlags(checks.map(c => c.line), checkTexts, S.lines.map(l => l.text));
  flags = new Map();
  for (const c of checks) if (at.has(c.line)) flags.set(S.lines[at.get(c.line)!], c);
  FT.checkN = flags.size;
}
async function ftLoadCheck() {
  const req = ++checkReq, sid = S.song!.id;
  let r: any, sent: unknown;
  try {
    while (sent !== checksSent) {   // 等回應時又處理了別句：這份是舊的，再讀一次
      sent = checksSent;
      await checksReady();
      r = await api(`/api/songs/${sid}/align/check`);
      if (req !== checkReq || !FT.open || S.song?.id !== sid) return;   // 回應前已關掉、重開或換歌
    }
  } catch { return; }   // 沒有就算了；復原後重讀的，畫面上的標記已經是對的
  checkTexts = r.texts || [];
  checks = (r.lines || []).map((c: Check) => ({ ...c, text: checkTexts[c.line] ?? "" }));
  ftMatchChecks();
}
export function ftNextCheck(dir = 1) {   // dir -1：上一句需檢查；到頭了就繞回另一端
  const idx = [...flags.keys()].map(l => S.lines.indexOf(l)).filter(i => i >= 0).sort((a, b) => a - b);
  if (!idx.length) return toast("沒有需要檢查的句子了", 1500);
  ftGo(dir < 0 ? idx.filter(i => i < FT.k).pop() ?? idx[idx.length - 1] : idx.find(i => i > FT.k) ?? idx[0]);
}
function ftResolve(l: Line): Check[] {   // 這句調整過：不再標需檢查。回傳拿掉的，復原時放回去
  const c = flags.get(l);
  if (!c) return [];
  flags.delete(l); checks = checks.filter(x => x !== c);
  FT.checkN = flags.size;
  sendCheck(S.song!.id, c);
  return [c];
}
const ftAt = () => ({ k: FT.k, sel: FT.sel && { ...FT.sel } });   // 復原時回到哪裡
export function ftOk() {   // fork：聽過沒問題、不用調整的句子
  const done = FT.sel ? ftResolve(S.lines[FT.sel.li]) : [];
  if (done.length) pushUndo(false, { ...ftAt(), checks: done });
}
function ftCharPos(l: Line) {   // 每個字在句子文字裡的位置（對應需檢查清單裡沒把握的字；用清單存的原文算）
  const text = (flags.get(l)?.text ?? l.text).replace(BRACKETS, m => " ".repeat(m.length));   // 方括號裡的字不顯示：不能配到那裡，位置照原文
  let at = 0;
  return (l.chars || []).map(u => { const p = text.indexOf(u.c, at); if (p >= 0) at = p + u.c.length; return p; });
}
export function openFineTune() {
  endTap();   // 打點打到一半：先問要保留還是還原，不然下一下打點會把這裡調的蓋掉
  if (!S.song || !S.lines.length) return toast(NO_TIMES);
  saved = [S.loopA, S.loopB];
  FT.song = `${S.song.title}${S.song.artist ? " · " + S.song.artist : ""}`;
  FT.open = true;
  flags = new Map(); checks = []; checkTexts = []; FT.checkN = 0;
  ftLoadCheck();
  ftShow(Math.max(0, lineIndexAt(cur())));   // 打開時正在播就繼續播
  cancelAnimationFrame(raf); raf = requestAnimationFrame(ftLoopFrame);
}
function ftDropDrag() {   // 拖到一半不拖了：字回到原本的時間，不然會跟著下一次修改存進去
  if (drag && "u" in drag) drag.u.t = drag.t0;
  drag = null;
}
export function ftSaveDrag() { if (drag && "u" in drag) ftUp(); }   // 拖到一半換歌、換掉整份歌詞：拖好的先存（同旋律上拖字）
let undoing = false;
export function closeFineTune() {
  if (!FT.open || undoing) return;
  FT.open = false; cancelAnimationFrame(raf);
  ftDropDrag();   // 拖到一半按 Esc：重開時不會一移滑鼠就接著拖
  [S.loopA, S.loopB] = saved || [null, null];
  S.dirty = true;
  env = envBuf = null;   // fork（2.4.2 同步）：放掉歌聲音量快取抓著的音訊，換歌清掉 S.bufs 後上一首才真的釋放
}
// fork：復原上一步。整份歌詞換回去（setLines）時視窗不關，回到那一步改的地方；播放和 A–B 循環照舊，除非那一步在別句
export async function ftUndo() {
  ftDropDrag();
  undoing = true;
  let p: ReturnType<typeof undoLyrics>;
  try { p = undoLyrics(); } finally { undoing = false; }
  if (!p) return;
  const back = p.ft?.checks || [];
  checks = p.align ? [] : [...checks.filter(c => !back.some(x => x.line === c.line)), ...back].sort((a, b) => a.line - b.line);
  ftMatchChecks();
  if (!S.lines.length) return closeFineTune();
  FT.total = S.lines.length;
  const k = clamp(p.ft?.k ?? FT.k, 0, S.lines.length - 1);
  if (k !== FT.k) ftGo(k); else ftLines().forEach(ftEnsureChars);
  const s = p.ft?.sel ?? FT.sel;
  FT.sel = s && S.lines[s.li]?.chars?.[s.i] ? s : null;
  ftFitLoop();
  await ftLoadCheck();
}
function ftChanged(li: number, undo = true) {
  const l = S.lines[li]; l.autoChars = false; const done = ftResolve(l);
  const first = l.chars!.find(u => !isPunct(u.c) && u.t != null);
  if (first) l.t = first.t!;
  setLineEnds(); commitLines(true, undo, { ...ftAt(), checks: done });
  ftFitLoop();
}
function ftFlat() {   // 三句的字照時間順序排成一列（選字、拖曳的上下限用）
  const out: { li: number; i: number; u: { t: number | null } }[] = [];
  for (const li of ftLines()) S.lines[li].chars!.forEach((u, i) => { if (!isPunct(u.c) && u.t != null) out.push({ li, i, u }); });
  return out;
}
function ftMove(li: number, i: number, nt: number) {
  const flat = ftFlat(), k = flat.findIndex(f => f.li === li && f.i === i);
  if (k < 0) return;
  const prev = flat[k - 1]?.u.t, next = flat[k + 1]?.u.t;
  flat[k].u.t = Math.round(Math.max(0, between(nt, prev ?? S.lines[ftLines()[0] - 1]?.t ?? -1, next ?? S.lines[ftLines().slice(-1)[0] + 1]?.t ?? 1e9,
    prev != null ? 0.03 : 0.1, next != null ? 0.03 : 0.05)) * 100) / 100;
  followPunct(S.lines[li].chars!);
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
export function ftNudge(d: number, undo = true) {
  if (!FT.sel) return;
  const u = S.lines[FT.sel.li].chars![FT.sel.i];
  ftMove(FT.sel.li, FT.sel.i, (u.t ?? cur()) + d); ftChanged(FT.sel.li, undo);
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
  if (!o || l.chars!.filter(x => !isPunct(x.c)).length < 2) return;   // 只剩一個字：不能把這句搬空（同按鈕的條件）
  ftEnsureChars(li + dir);
  const step = { ...ftAt(), checks: [...ftResolve(l), ...ftResolve(o)] };   // 字搬過句子了：兩句的沒把握位置都不準了
  l.chars!.splice(FT.sel.i, 1);
  const oc = o.chars!;
  if (dir < 0) { const lastU = oc[oc.length - 1]; if (lastU) lastU.sp = ftNeedSp(lastU, u); oc.push({ ...u, sp: false }); }   // fork：英文詞移過去不黏在一起
  else { const first = oc[0]; oc.unshift({ ...u, sp: !!first && ftNeedSp(u, first) }); }
  l.text = unitsText(l.chars!); o.text = unitsText(oc);
  l.autoChars = false; o.autoChars = false;
  followPunct(l.chars!); followPunct(oc);   // 句首的標點跟著新的第一個字，不留在搬走的字原本的時間
  const f1 = l.chars!.find(x => !isPunct(x.c)); if (f1) l.t = f1.t!;
  const f2 = oc.find(x => !isPunct(x.c)); if (f2) o.t = f2.t!;
  FT.sel = { li: li + dir, i: dir < 0 ? oc.length - 1 : 0 };
  if (!ftLines().includes(li + dir)) { FT.k += dir; ftLines().forEach(ftEnsureChars); }   // 字搬到畫面外的句子：畫面跟著移，不然接著微調沒有作用
  setLineEnds(); commitLines(true, true, step);
  ftFitLoop();
  toast(`「${u.c}」改屬於${dir < 0 ? "上一句" : "下一句"}`, 1500);
}
export function ftPlay() {
  if (S.playing || S.wantPlay) return pause();
  const [a, b] = FT.ab === "ab" ? [S.loopA!, S.loopB!] : ftRange();
  if (cur() < a || cur() >= Math.min(b, (S.dur || Infinity) - 0.05)) seek(a);   // 停在歌曲結尾也回到 A，不然 play() 會從整首歌的開頭播
  play();
}
export const ftNoAB = () => ftSetLoop();   // 只設了 A 就不要了：回到原本的循環
export function ftToggleLoop() { FT.loop = !!FT.ab || !FT.loop; ftSetLoop(); }   // 有 A–B 時：改成循環三句
export function ftSpeed(v: number) { changeVariant(S.key, v).catch(e => toast(e.message)); }
export function ftNow() { if (FT.sel) { ftMove(FT.sel.li, FT.sel.i, cur() - 0.08 * S.speed); ftChanged(FT.sel.li); } }
export function ftLineNow() {   // 現在唱到的這句從現在開始；調整過就不再標需檢查
  const done = ftResolve(S.lines[Math.max(0, lineIndexAt(cur()))]);
  liveAdjust("cur", null, false, { ...ftAt(), checks: done }); ftLines().forEach(ftEnsureChars);
  ftFitLoop();
}
export function ftRedist() { const l = S.lines[FT.k]; l.chars = distributeChars({ ...l, chars: null }, lineLimit(FT.k)); ftChanged(FT.k); }

/* 畫布的拖曳：字＝調整時間；其他地方＝移動播放線；A、B 的邊＝調整循環範圍；Shift＋拖曳＝圈出 A–B */
const hitAt = (x: number, y: number) => hits.find(h => x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1);
const ftHead = () => (drag && "t" in drag ? drag.t : null) ?? cur();   // 播放線畫在哪裡：拖曳中跟著滑鼠
function ftTime(x: number) { const G = ftGeom(); return Math.max(G.t0, Math.min(G.tx(x), G.t1, S.dur || Infinity)); }   // 最後幾句的範圍會超過歌長
function ftZone(x: number, y: number, shift: boolean) {
  const G = ftGeom(), near = (t: number) => Math.abs(G.x(t) - x) <= 6, chars = y >= G.chipY - 14 && y < G.H - FT_FOOT;
  if (shift && !chars) return "range";
  if (!chars && y > FT_RULER + 30 && y < G.H - FT_FOOT && FT.ab === "ab") for (const edge of ["loopB", "loopA"] as const) if (near(S[edge]!)) return edge;
  return near(cur()) ? "head" : chars ? null : "ruler";   // 字那一區只有播放線能抓：沒點中字時不要跳走
}
const CURSORS = { loopA: "col-resize", loopB: "col-resize", head: "col-resize", ruler: "pointer", range: "crosshair" };
// 播放中等放開才跳過去，不然拖曳時聲音會一直重來；停著時直接跟著走
function ftDragHead(t: number) { drag = { t }; if (!S.playing) seek(t); }
function ftSeekEnd(t: number) {
  if (FT.ab === "ab" && (t < S.loopA! || t > S.loopB!)) ftSetLoop();   // 換到 A–B 外面：取消 A–B，不然會馬上跳回 A
  seek(t);
}
export function ftDown(e: PointerEvent) {
  if (e.button) return;
  const x = e.offsetX, y = e.offsetY, h = hitAt(x, y);
  downX = x; far = false;
  cv!.setPointerCapture(e.pointerId);
  if (h) { FT.sel = { li: h.li, i: h.i }; const u = S.lines[h.li].chars![h.i]; drag = { li: h.li, i: h.i, dx: x - h.x0, moved: false, u, t0: u.t }; return; }
  const z = ftZone(x, y, e.shiftKey);
  drag = null;
  if (z === "loopA" || z === "loopB") drag = { edge: z };
  else if (z === "range") drag = { from: ftTime(x), to: ftTime(x) };
  else if (z === "ruler") ftDragHead(ftTime(x));
  else if (z === "head") drag = { t: null };
}
export function ftMovePtr(e: PointerEvent) {
  if (drag && e.buttons === 0) ftUp();   // 按著時切走視窗、在外面放開：收不到放開，回來時不能接著拖
  const x = e.offsetX, y = e.offsetY;
  if (!drag) { const z = hitAt(x, y) ? null : ftZone(x, y, e.shiftKey); cv!.style.cursor = z ? CURSORS[z] : hitAt(x, y) ? "ew-resize" : ""; return; }
  if (!far && Math.abs(x - downX) <= 3) return;   // 手抖不算拖：不改時間（同練唱畫面）
  far = true;
  if ("t" in drag) return ftDragHead(ftTime(x));
  if ("from" in drag) { drag.to = ftTime(x); return; }
  if ("edge" in drag) {
    if (drag.edge === "loopA") S.loopA = Math.min(ftTime(x), S.loopB! - AB_MIN); else S.loopB = Math.max(ftTime(x), S.loopA! + AB_MIN);
    return;
  }
  drag.moved = true; ftMove(drag.li, drag.i, ftGeom().tx(x - drag.dx));
}
export function ftUp() {
  const d = drag; drag = null;
  if (!d) return;
  if ("t" in d) { if (d.t != null) ftSeekEnd(d.t); }
  else if ("from" in d) { if (Math.abs(d.to - d.from) >= 0.05) ftSetAB(Math.min(d.from, d.to), Math.max(d.from, d.to)); else ftSeekEnd(d.from); }
  else if ("edge" in d) { if (!S.playing) seek(S.loopA!); }
  else if (d.moved) ftChanged(d.li);
}

let nudged = false;   // 按住 Shift＋← → 時已經記過復原點：整段算一步，不然幾秒就把 30 步復原紀錄擠光
/* 視窗開著時，鍵盤只給這個視窗用 */
function onKey(e: KeyboardEvent) {
  if (!FT.open || inField()) return;
  if (document.querySelector("dialog:modal")) return;   // 對話框蓋在微調視窗上面時，按鍵給對話框（Esc 關的是對話框，方向鍵不改歌詞時間）
  const k = e.code;
  if ((e.ctrlKey || e.altKey || e.metaKey) && k !== "KeyZ") return;   // 只有復原用修飾鍵；Ctrl+5、Alt+← 不是微調的快捷鍵
  if (k === "Space" && spaceForButton()) return;   // fork（F3）：鍵盤移到按鈕上，Space 是按那個按鈕
  if (!e.repeat) nudged = false;
  let used = true;
  if (k === "Escape") closeFineTune();
  else if (k === "Space") { if (!e.repeat) ftPlay(); }
  else if (k === "ArrowLeft" || k === "ArrowRight") { const d = k === "ArrowLeft" ? -1 : 1; if (e.shiftKey) { ftNudge(0.05 * d, !nudged); nudged = true; } else { ftSelStep(d); nudged = false; } }
  else if (k === "Numpad5" || k === "Digit5") { if (!e.repeat) ftNow(); }   // 按住不放只算一次：不然時間變成放開的那一刻，復原紀錄也被擠掉
  else if (k === "Numpad2" || k === "Digit2") { if (!e.repeat) ftLineNow(); }
  else if (k === "KeyN") ftNextCheck(e.shiftKey ? -1 : 1);
  else if (k === "KeyL") { if (!e.repeat) ftAB(); }
  else if (k === "KeyZ" && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey) ftUndo();
  else if (k === "PageUp") ftGo(FT.k - 1);
  else if (k === "PageDown") ftGo(FT.k + 1);
  else used = false;
  if (used) { e.preventDefault(); e.stopImmediatePropagation(); }
}
export function bindFineTune(canvas: HTMLCanvasElement) {
  cv = canvas;
  document.addEventListener("keydown", onKey, true);
}
