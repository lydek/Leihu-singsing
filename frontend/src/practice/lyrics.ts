// 移植自 static/app.js 的「歌詞」段：LRC 解析與輸出（純函式，不碰畫面）
/* 歌詞格式：LRC，每句 [分:秒]；逐字時間用 Enhanced LRC 的 <分:秒> 標記（例如 [00:12.00]<00:12.00>是<00:12.40>我） */
export type Unit = { c: string; sp: boolean; t: number | null };
export type Line = { t: number; text: string; chars: Unit[] | null; end?: number; autoChars?: boolean };

export const CJK = "\u3040-\u30FF\u3400-\u9FFF\uF900-\uFAFF\uAC00-\uD7AF";   // 用跳脫寫法：U+F900 直接寫字會被正規化成 U+8C48
const UNIT_RE = new RegExp(`[${CJK}]|[^\\s${CJK}]+`, "g");
export const isPunct = (c: string) => /^[\p{P}\p{S}]+$/u.test(c);

export function splitUnits(text: string): Unit[] {
  const out: Unit[] = []; let m; UNIT_RE.lastIndex = 0;
  while ((m = UNIT_RE.exec(text))) {
    const after = text[m.index + m[0].length];
    out.push({ c: m[0], sp: after !== undefined && /\s/.test(after), t: null });
  }
  return out;
}
export const unitsText = (units: Unit[]) => units.map(u => u.c + (u.sp ? " " : "")).join("").trim();

export function parseLrc(text: string) {
  const out: { t: number | null; text: string; chars: Unit[] | null }[] = [];
  for (const raw of text.split(/\r?\n/)) {
    if (/^\[(ti|ar|al|re|by|offset|length):/i.test(raw)) continue;
    const tags = [...raw.matchAll(/\[(\d+):(\d+(?:\.\d+)?)\]/g)];
    const body = raw.replace(/\[[^\]]*\]/g, "");
    let chars: Unit[] | null = null;
    if (/<\d+:\d+(?:\.\d+)?>/.test(body)) {
      chars = []; let curT: number | null = null;
      for (const part of body.split(/(<\d+:\d+(?:\.\d+)?>)/)) {
        const tm = part.match(/^<(\d+):(\d+(?:\.\d+)?)>$/);
        if (tm) { curT = +tm[1] * 60 + +tm[2]; continue; }
        const us = splitUnits(part);
        us.forEach((u, i) => { u.t = i === 0 ? curT : null; });
        if (us.length && /\s$/.test(part)) us[us.length - 1].sp = true;
        chars.push(...us);
      }
      if (!chars.length) chars = null;
    }
    const plain = body.replace(/<\d+:\d+(?:\.\d+)?>/g, "").trim();
    if (!tags.length) { if (plain) out.push({ t: null, text: plain, chars: null }); continue; }
    for (const m of tags) out.push({ t: +m[1] * 60 + +m[2], text: chars ? unitsText(chars) : plain, chars: chars ? chars.map(u => ({ ...u })) : null });
  }
  return out;
}

/* fork：有字的每一句，照演唱順序；沒有時間的跟在原本的前一句後面，前一句重複好幾次時跟第一次（同後端 _in_order） */
export function orderedLrc(text: string) {
  let prev = -1;
  return text.split(/\r?\n/).flatMap(raw => {
    const row = parseLrc(raw).filter(l => l.text).sort((a, b) => a.t! - b.t!);
    prev = row[0]?.t ?? prev;
    return row.map(l => ({ l, at: l.t ?? prev }));
  }).sort((a, b) => a.at - b.at).map(x => x.l);
}

// 先四捨五入到 0.01 秒再進位分鐘（和 leihu/lyrics_text.py 的 fmt_lrc_time 一樣），59.996 秒才不會變成 00:60.00
export const lrcTime = (t: number) => { const cs = Math.round(Math.max(0, t) * 100), m = Math.floor(cs / 6000); return `${String(m).padStart(2, "0")}:${((cs - m * 6000) / 100).toFixed(2).padStart(5, "0")}`; };
/* 2.4.2（上游 b18d838）：歌詞文字框平常不顯示逐字時間標記（<01:23.45>），改字或改句子時間時逐字時間自動保留 */
const LRC_TAG = /<\d+:\d+(?:\.\d+)?>/g;
const LINE_RE = /^\[(\d+):(\d+(?:\.\d+)?)\](.*)$/;
const hasTag = (s: string) => /<\d+:\d+(?:\.\d+)?>/.test(s);
const tagT = (m: string, s: string) => +m * 60 + +s;
export const lrcClean = (text: string) => text.split(/\r?\n/).map(r => r.replace(LRC_TAG, "")).join("\n");
// 文字框改過以後，把舊的逐字時間接回去：同一句（文字一樣）就沿用，句子時間改了就一起平移；文字改了的句子不保留
export function lrcMerge(viewText: string, oldText: string) {
  const pool: { t: number; body: string; text: string; used: boolean }[] = [];
  for (const raw of oldText.split(/\r?\n/)) {
    const m = raw.match(LINE_RE);
    if (m && hasTag(m[3])) pool.push({ t: tagT(m[1], m[2]), body: m[3], text: m[3].replace(LRC_TAG, "").trim(), used: false });
  }
  return viewText.split(/\r?\n/).map(raw => {
    const m = raw.match(LINE_RE);
    if (!m || hasTag(m[3])) return raw;
    const t = tagT(m[1], m[2]), text = m[3].trim();
    let best: (typeof pool)[number] | null = null;
    for (const p of pool) if (!p.used && p.text === text && (!best || Math.abs(p.t - t) < Math.abs(best.t - t))) best = p;
    if (!best) return raw;
    best.used = true;
    const d = t - best.t;
    const body = best.body.replace(/<(\d+):(\d+(?:\.\d+)?)>/g, (_, a, b) => `<${lrcTime(tagT(a, b) + d)}>`);
    return `[${m[1]}:${m[2]}]${body}`;
  }).join("\n");
}
export function lineToLrc(l: { t: number | null; text: string; chars: Unit[] | null; autoChars?: boolean }) {
  const head = l.t != null ? `[${lrcTime(l.t)}]` : "";
  if (l.chars && !l.autoChars && l.chars.every(u => u.t != null || isPunct(u.c)))
    return head + l.chars.map(u => (isPunct(u.c) ? "" : `<${lrcTime(u.t!)}>`) + u.c + (u.sp ? " " : "")).join("").trimEnd();
  return head + l.text;
}
export const toLrc = (lines: Parameters<typeof lineToLrc>[0][]) => lines.map(lineToLrc).join("\n") + "\n";

export function fillCharTimes(l: Line) {
  const u = l.chars!;
  if (u[0].t == null) u[0].t = l.t;
  for (let i = 1; i < u.length; i++) {
    if (u[i].t != null) continue;
    let j = i; while (j < u.length && u[j].t == null) j++;
    const a = u[i - 1].t!, b = j < u.length ? u[j].t! : a + 0.25 * (j - i + 1);
    for (let k = i; k < j; k++) u[k].t = Math.round((a + ((b - a) * (k - i + 1)) / (j - i + 1)) * 100) / 100;
  }
}

/** 放在前後兩個字（a、b）之間，各留一點空隙；擠到留不下空隙時，至少不讓順序顛倒 */
export const between = (v: number, a: number, b: number, gapA: number, gapB: number) =>
  (a + gapA <= b - gapB ? Math.min(b - gapB, Math.max(a + gapA, v)) : Math.min(Math.max(a, b), Math.max(a, v)));
/** 標點不能自己對時間：前後的字移動後，跟著留在它們中間；句首的標點和第一個字同時 */
export function followPunct(u: Unit[]) {
  for (let i = 0; i < u.length; i++) {
    if (!isPunct(u[i].c) || u[i].t == null) continue;
    const prev = u.slice(0, i).some(x => !isPunct(x.c)) ? u[i - 1].t : null;
    const next = u.slice(i + 1).find(x => !isPunct(x.c) && x.t != null)?.t;
    if (next != null) u[i].t = prev == null ? next : Math.min(u[i].t!, next);
    if (prev != null) u[i].t = Math.max(u[i].t!, prev);
  }
}

/* 2.3.5：歌詞開頭的「歌名 - 歌手」標題行、作詞作曲這類資訊行（線上歌詞常有，例如「五天幾年 - 林凡」在 0:02） */
// fork：職稱可以連著寫（作詞/作曲：）。和後端 leihu/lyrics_text.py 的 _CREDIT_ROLE 同一份，要一起改（有測試）
const CREDIT_ROLE = "作词|作曲|编曲|作詞|編曲|词曲|詞曲|填词|填詞|制作人|製作人|制作|製作|监制|監製|演唱|原唱|词|詞|曲|" +
  "混音[师師]?|母[带帶]|录音[师師]?|錄音[师師]?|和声|和聲|吉他|贝斯|貝斯|鼓|弦乐|弦樂|出品|发行|發行|OP|SP|" +
  "Lyrics|Composer|Arranger|Producer|(?:Written|Composed|Arranged|Produced|Lyrics|Music) by";
const CREDIT_RE = new RegExp(`^\\s*(?:${CREDIT_ROLE})(?:[\\s/／、&＆]+(?:${CREDIT_ROLE}))*\\s*[:：]`, "i");
export function isInfoLine(text: string, song: { title?: string; artist?: string } | null) {
  const t = (text || "").trim();
  if (!t) return true;
  if (CREDIT_RE.test(t)) return true;
  const sides = t.split(/\s+[-–—]\s+/);
  if (sides.length !== 2 || !song) return false;
  const n = (s?: string) => (s || "").replace(/\(.*?\)|（.*?）/g, "").toLowerCase().replace(/[\s\p{P}\p{S}]/gu, "");
  const T = n(song.title), A = n(song.artist);
  const hit = (q: string) => !!q && ((T && (T.includes(q) || q.includes(T))) || (A && (A.includes(q) || q.includes(A))));
  return sides.some(p => hit(n(p)));
}
