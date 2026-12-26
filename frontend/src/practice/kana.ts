// 移植自 static/app.js 的「日文歌詞讀音」段：漢字上方標平假名，或每個詞上方標羅馬拼音。
// 讀音由本機的 SudachiPy 字典判斷，判斷錯的可以點一下修改（每首歌各自記住，存在歌曲資料夾的 meta.json）
import { reactive } from "vue";
import { api, toast } from "../lib/api";
import { store } from "../lib/store";
import { spaceForButton } from "../lib/dialogs";
import { imeBusy } from "../lib/util";
import { resetLyrNodes, S } from "./engine";

type Tok = { p: [string, string][]; pt?: boolean };
type Part = [string, string, string | null];

const FURI = { map: new Map<string, Tok[]>(), timer: 0, busy: false, again: false, warned: false };
// 畫面要用的狀態（讀音選單、#lyr 的 furi／romaji class）
export const KANA = reactive({
  mode: store.get<string>("kanaMode", store.get("furigana", true) ? "hira" : "off"),   // hira／romaji／off
  on: false, show: false,
});
// 這首歌的讀音修改與辨識語言（applyLyrState 設定）
export const KS = {
  fix: {} as Record<string, string>,
  at: {} as Record<string, string>,   // 2.3.3：只改某一處的讀音（key＝那句歌詞＋第幾次出現＋第幾個字），優先於整首套用的 fix
  lang: null as string | null, langUser: null as string | null,
};

export const escH = (s: string) => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));
const JA_RE = /[぀-ヿ㐀-鿿々]/, KANJI_RE = /[㐀-鿿々〆ヶ]/;
const toHira = (s: string) => s.replace(/[ァ-ヶ]/g, c => String.fromCharCode(c.charCodeAt(0) - 0x60));
function jaSong() {
  if (KS.langUser && KS.langUser !== "ja") return false;
  if (KS.lang === "ja") return true;
  let k = 0, n = 0;
  for (const l of S.lines || []) for (const c of l.text) { if (/[぀-ヺー-ヿ]/.test(c)) { k++; n++; } else if (/[㐀-鿿]/.test(c)) n++; }
  return n > 0 && k / n >= 0.15;
}

/* 平假名 → 羅馬拼音（平文式／Hepburn） */
const ROMA: Record<string, string> = Object.fromEntries(("あa いi うu えe おo かka きki くku けke こko さsa しshi すsu せse そso たta ちchi つtsu てte とto "
  + "なna にni ぬnu ねne のno はha ひhi ふfu へhe ほho まma みmi むmu めme もmo やya ゆyu よyo らra りri るru れre ろro "
  + "わwa ゐi ゑe をo んn がga ぎgi ぐgu げge ごgo ざza じji ずzu ぜze ぞzo だda ぢji づzu でde どdo ばba びbi ぶbu べbe ぼbo "
  + "ぱpa ぴpi ぷpu ぺpe ぽpo ぁa ぃi ぅu ぇe ぉo ゔvu ゃya ゅyu ょyo ゎwa").split(" ").map(x => [x[0], x.slice(1)]));
const PARTICLE: Record<string, string> = { "は": "wa", "へ": "e", "を": "o" };
export function romaji(h: string, particle?: boolean) {
  h = toHira(h);
  if (particle && PARTICLE[h]) return PARTICLE[h];
  const out: string[] = [];
  for (let i = 0; i < h.length; i++) {
    const c = h[i], nx = h[i + 1];
    if (c === "っ") { out.push("\u0000"); continue; }   // 下一個音的子音重複
    if (c === "ー") { const m = (out.join("").match(/[aeiou](?=[^aeiou]*$)/) || [""])[0]; out.push(m); continue; }
    let r = ROMA[c];
    if (r == null) { out.push(c); continue; }
    if (nx && "ゃゅょ".includes(nx) && r.endsWith("i") && r.length > 1) {   // きゃ kya、しゃ sha、ちゃ cha、じゃ ja
      const v = ROMA[nx][1];
      r = /^(sh|ch|j)/.test(r) ? r.slice(0, -1) + v : r.slice(0, -1) + "y" + v; i++;
    } else if (nx && "ぁぃぅぇぉ".includes(nx) && "うふてでゔしちじつ".includes(c)) {   // ふぁ fa、てぃ ti、しぇ she
      const base = ({ "う": "w", "ふ": "f", "て": "t", "で": "d", "ゔ": "v", "し": "sh", "ち": "ch", "じ": "j", "つ": "ts" } as Record<string, string>)[c];
      r = base + ROMA[nx]; i++;
    } else if (c === "ん" && nx && /^[aeiouy]/.test(ROMA[nx] || "")) r = "n'";
    out.push(r);
  }
  let s = "";
  for (let i = 0; i < out.length; i++) {
    if (out[i] === "\u0000") { const n = out[i + 1] || ""; s += n.startsWith("ch") ? "t" : (n[0] && !/[aeiou]/.test(n[0]) ? n[0] : ""); }
    else s += out[i];
  }
  return s;
}

/* 羅馬拼音 → 平假名（2.3.5：羅馬拼音模式直接打 kaze 修改讀音）。也接受 si/ti/tu/hu/zi 這類寫法、ō 長音 */
const KANA_OF = (() => {
  const m: Record<string, string> = {};
  for (const [k, v] of Object.entries(ROMA)) if (!"ぁぃぅぇぉゃゅょゎゐゑをゔ".includes(k) && !m[v]) m[v] = k;
  Object.assign(m, { si: "し", ti: "ち", tu: "つ", hu: "ふ", zi: "じ", di: "ぢ", du: "づ", wo: "を", vu: "ゔ", la: "ぁ", li: "ぃ", lu: "ぅ", le: "ぇ", lo: "ぉ",
    xa: "ぁ", xi: "ぃ", xu: "ぅ", xe: "ぇ", xo: "ぉ", xtu: "っ", ltu: "っ", xya: "ゃ", xyu: "ゅ", xyo: "ょ",
    fa: "ふぁ", fi: "ふぃ", fe: "ふぇ", fo: "ふぉ", ti_: "てぃ", di_: "でぃ", she: "しぇ", che: "ちぇ", je: "じぇ", wi: "うぃ", we: "うぇ" });
  for (const b of "きしちにひみりぎじびぴぢ") {
    const r = ROMA[b], stem = /^(sh|ch|j)/.test(r) ? r.slice(0, -1) : r.slice(0, -1) + "y";
    for (const [s, v] of [["a", "ゃ"], ["u", "ゅ"], ["o", "ょ"]]) if (!m[stem + s]) m[stem + s] = b + v;
  }
  Object.assign(m, { sya: "しゃ", syu: "しゅ", syo: "しょ", tya: "ちゃ", tyu: "ちゅ", tyo: "ちょ", cya: "ちゃ", cyu: "ちゅ", cyo: "ちょ",
    zya: "じゃ", zyu: "じゅ", zyo: "じょ", jya: "じゃ", jyu: "じゅ", jyo: "じょ" });
  return m;
})();
export function roma2hira(s: string) {
  s = s.toLowerCase().replace(/ā/g, "aa").replace(/ī/g, "ii").replace(/ū/g, "uu").replace(/ē/g, "ee").replace(/ō/g, "ou").replace(/[\s'’-]/g, c => c === "'" || c === "’" ? "'" : "");
  let out = "", i = 0;
  while (i < s.length) {
    const c = s[i];
    if (c === "'") { i++; continue; }
    if (c === "n" && s[i + 1] === "'") { out += "ん"; i += 2; continue; }
    // fork（Codex r5-7）：nn 後面接母音或 y 時，第二個 n 屬於下一個音節（onna → おんな、konnichiha → こんにちは）
    if (c === "n" && s[i + 1] === "n") { out += "ん"; i += /[aiueoy]/.test(s[i + 2] || "") ? 1 : 2; continue; }
    if (c === "n" && (i + 1 >= s.length || !/[aiueoy]/.test(s[i + 1]))) { out += "ん"; i++; continue; }
    if (/[bcdfghjkmpqrstvwxyz]/.test(c) && s[i + 1] === c) { out += "っ"; i++; continue; }   // kk → っk
    if (c === "t" && s[i + 1] === "c" && s[i + 2] === "h") { out += "っ"; i++; continue; }   // tch → っch
    let hit = "";
    for (let L = 3; L >= 1; L--) { const seg = s.slice(i, i + L); if (KANA_OF[seg]) { hit = seg; break; } }
    if (!hit) { out += c; i++; continue; }   // 不認得的字母原樣留下（會提示讀音對不上）
    out += KANA_OF[hit]; i += hit.length;
  }
  return out;
}

/* 這句是整首歌裡第幾次出現同樣的歌詞（副歌重複時，每一次可以各自改讀音） */
function lineRep(li: number | null) {
  if (li == null || li < 0 || !S.lines[li]) return 0;
  const tx = S.lines[li].text;
  let n = 0;
  for (let k = 0; k < li; k++) if (S.lines[k].text === tx) n++;
  return n;
}
const kanaKey = (text: string, rep: number, k: number) => `${text}␟${rep}␟${k}`;
/* 套用這首歌修改過的讀音：先看「只改這一處」，再看「整首歌同字都套用」，最後才是字典判斷 */
function fixedParts(tok: Tok, text: string | null, rep: number, ctr: { n: number }): Part[] {
  return tok.p.map(([b, r]) => {
    const k = ctr.n++;
    if (!KANJI_RE.test(b)) return [b, r, null];
    const key = text != null ? kanaKey(text, rep, k) : null;
    if (key && KS.at[key] != null) return [b, KS.at[key], key];
    return [b, KS.fix[b] != null ? KS.fix[b] : r, key];
  });
}
/* 一句歌詞要顯示的 [字, 標註, 部分] 清單。li：第幾句（知道是哪一句才能套用「只改這一處」） */
export function kanaSegs(text: string, li: number | null): [string, string, Part[]?][] | null {
  const toks = KANA.on && text ? FURI.map.get(text) : null;
  if (!toks) return null;
  const rep = lineRep(li), ctr = { n: 0 }, txt = li == null ? null : text;
  if (KANA.mode === "romaji") {
    return toks.map(t => {
      const parts = fixedParts(t, txt, rep, ctr), surf = parts.map(p => p[0]).join("");
      if (!JA_RE.test(surf)) return [surf, ""];
      const ro = romaji(parts.map(([b, r]) => r || b).join(""), t.pt);
      // 2.3.5：含漢字的詞帶上每個部分（字、讀音、位置 key），羅馬拼音模式也能點一下修改
      const info = KANJI_RE.test(surf) ? parts : undefined;
      return [surf, KANJI_RE.test(ro) ? "" : ro, info];   // 字典查不到讀音的字：不標（可以點一下輸入）
    });
  }
  return toks.flatMap(t => fixedParts(t, txt, rep, ctr)).map(([b, r]) => [b, r]);
}
function kanaSegsKeyed(text: string, li: number | null) {   // 平假名模式：多帶每個字的位置 key，給點一下修改用
  const toks = KANA.on && text ? FURI.map.get(text) : null;
  if (!toks) return null;
  const rep = lineRep(li), ctr = { n: 0 };
  return toks.flatMap(t => fixedParts(t, li == null ? null : text, rep, ctr));
}
export function furiHTML(text: string, li: number | null) {
  const edit = KANA.mode === "hira";
  if (KANA.mode === "romaji") {   // 2.3.5：羅馬拼音模式也能點一下修改（整個詞的讀音）
    const segs = kanaSegs(text, li);
    if (!segs) return null;
    return segs.map(([b, t, info]) => (t || info)
      ? `<ruby${info ? ` data-b="${escH(b)}" data-parts="${escH(JSON.stringify(info))}" title="${t ? "點一下修改讀音" : "查不到讀音，點一下輸入"}"` : ""}>${escH(b)}<rt>${escH(t)}</rt></ruby>`
      : escH(b)).join("");
  }
  const segs = edit ? kanaSegsKeyed(text, li) : kanaSegs(text, li);
  if (!segs) return null;
  return segs.map(([b, t, key]) => (t || (edit && KANJI_RE.test(b)))
    ? `<ruby${edit && KANJI_RE.test(b) ? ` data-b="${escH(b)}"${key ? ` data-k="${escH(key as string)}"` : ""} title="${t ? "點一下修改讀音" : "查不到讀音，點一下輸入"}"` : ""}>${escH(b)}<rt>${escH(t)}</rt></ruby>`
    : escH(b)).join("");
}
export const kanaSig = () => KANA.mode + JSON.stringify(KS.fix) + JSON.stringify(KS.at);

function syncFuriBtn() {
  const ja = !!S.song && jaSong();
  KANA.on = KANA.mode !== "off" && ja;
  KANA.show = ja;
  resetLyrNodes();
}
export function requestFuri() {
  syncFuriBtn();
  if (!KANA.on) return;
  clearTimeout(FURI.timer);
  FURI.timer = window.setTimeout(async () => {
    if (FURI.busy) { FURI.again = true; return; }   // fork（F6）：上一批還沒回來：記著，做完補跑（例如讀音還沒回來就切歌）
    const need = [...new Set(S.lines.map(l => l.text))].filter(t => t && !FURI.map.has(t) && JA_RE.test(t));
    if (!need.length) return;
    FURI.busy = true;
    let retry = false;
    try {
      const r = await api("/api/furigana", { json: { lines: need } });
      if (r.ruby) { for (const [t, v] of Object.entries(r.ruby)) FURI.map.set(t, v as Tok[]); resetLyrNodes(); }
      else if ((r.state || {}).state === "error") { if (!FURI.warned) toast("日文讀音字典安裝失敗：" + r.state.error, 6000); FURI.warned = true; }
      else { if (!FURI.warned) toast("第一次使用讀音標註：正在下載日文讀音字典（約 45 MB），好了會自動顯示", 5000); FURI.warned = true; retry = true; }
    } catch { }
    FURI.busy = false;
    if (FURI.again) { FURI.again = false; requestFuri(); }   // fork（F6）
    else if (retry) setTimeout(requestFuri, 4000);
  }, 250);
}
export function setKanaMode(m: string) {
  KANA.mode = m; store.set("kanaMode", m); requestFuri();
  toast(({ hira: "漢字上方標平假名；讀音不對可以點一下修改", romaji: "每個詞上方標羅馬拼音", off: "不標讀音" } as Record<string, string>)[m], 2200);
}

/* 點讀音修改（2.3.3）：預設只改點的這一個字，同一首歌其他相同的漢字不受影響；
   勾「整首歌的同字都套用」才會全部一起改。清空＝恢復（這一處回到整首設定或字典判斷）
   讀音小視窗是暫時的，照原版直接建 DOM */
function kanaPop(rb: HTMLElement, placeholder: string, allLabel: string, cur: string, label: string, at: boolean,
                 finish: (v: string, whole: boolean) => Promise<void>, norm = (v: string) => v) {
  document.querySelector(".kana-pop")?.remove();
  const pop = document.createElement("div");
  pop.className = "kana-pop";
  pop.innerHTML = `<input class="kana-edit" placeholder="${placeholder}"><label><input type="checkbox"> 整首歌的「${escH(allLabel)}」都套用</label>`;
  const box = pop.querySelector<HTMLInputElement>("input.kana-edit")!, all = pop.querySelector<HTMLInputElement>("input[type=checkbox]")!;
  box.value = cur; box.setAttribute("aria-label", `「${label}」的讀音`);
  if (!at) { all.checked = true; all.disabled = true; }   // 不知道是哪一句（例如舊畫面）：只能整首套用
  const rc = rb.getBoundingClientRect();
  pop.style.left = Math.max(8, Math.min(innerWidth - 228, rc.left + rc.width / 2 - 110)) + "px";
  pop.style.top = Math.max(8, rc.top - 64) + "px";
  const keyed = byKey, nowRubies = () => [...document.querySelectorAll<HTMLElement>("#lyr-now .base ruby[data-b]")], nth = nowRubies().indexOf(rb);
  const back = () => { if (keyed && document.activeElement === document.body) nowRubies()[nth]?.focus(); };   // 用鍵盤打開的：關掉後焦點回到那個字
  document.body.appendChild(pop); box.focus(); box.select();
  let done = false;
  const end = (save: boolean) => {
    if (done) return; done = true; pop.remove(); back();
    const v = norm(box.value.trim()), whole = all.checked;   // 平假名模式先轉平假名再和目前讀音比（同原版）
    if (!save || (v === cur && !whole)) return;
    finish(v, whole).then(() => setTimeout(back, 100)).catch(err => toast(err.message));   // 存好後那一行會重畫，等畫完
  };
  const onKey = (ev: KeyboardEvent) => { ev.stopPropagation(); if (imeBusy(ev) || ev.repeat) return; if (ev.key === "Enter") end(true); else if (ev.key === "Escape") end(false); };
  box.onkeydown = onKey; all.onkeydown = onKey;
  pop.addEventListener("focusout", () => setTimeout(() => { if (!pop.contains(document.activeElement)) end(true); }, 0));
}
// 整首套用時，要一併清掉這個字「只改這一處」的設定
function clearKeys(base: string) {
  const clear: string[] = [];
  S.lines.forEach((l, li) => (kanaSegsKeyed(l.text, li) || []).forEach(([b, , k]) => { if (b === base && k && KS.at[k] != null) clear.push(k); }));
  return clear;
}
function applyKana(r: any) { KS.fix = r.kana_fix || {}; KS.at = r.kana_at || {}; resetLyrNodes(); }

let byKey = false;
export function kanaClick(e: MouseEvent | KeyboardEvent) {
  byKey = e.type === "keydown";
  const rb = (e.target as HTMLElement).closest<HTMLElement>("ruby[data-b]");
  if (!rb || !S.song || (KANA.mode !== "hira" && !rb.dataset.parts)) return;
  if (byKey) {
    if ((e as KeyboardEvent).code === "Space" && !spaceForButton()) return;   // 滑鼠點過的字還留著焦點：空白鍵照舊是播放
    e.preventDefault();
    if ((e as KeyboardEvent).repeat) return;   // 按住 Enter 只算一次，不然小視窗會一直開關
  }
  e.stopPropagation();
  if (rb.dataset.parts) return romaEdit(rb);
  const base = rb.dataset.b!, at = rb.dataset.k || "", cur = rb.querySelector("rt")?.textContent || "";
  const sid = S.song.id;   // 輸入框開著時換了歌：讀音不能存進別首、也不能用這首的讀音表蓋掉新的
  kanaPop(rb, "輸入讀音（平假名）", base, cur, base, !!at, async (v, whole) => {
    if (S.song?.id !== sid) return;
    const r = await api(`/api/songs/${sid}/kana`, { json: whole ? { base, reading: v, clear_keys: clearKeys(base) } : { at, base, reading: v } });
    if (S.song?.id !== sid) return;
    applyKana(r);
    toast(whole ? (v ? `「${base}」改唸「${v}」，整首歌都會套用` : `「${base}」恢復自動判斷的讀音`)
      : (v ? `這個「${base}」改唸「${v}」（只改這一處）` : `這個「${base}」恢復原本的讀音`), 2500);
  }, toHira);
}
/* 羅馬拼音模式修改一個詞的讀音：打羅馬拼音（或平假名），依送假名拆回每個漢字，存成「只改這一處」或整首套用 */
function romaEdit(rb: HTMLElement) {
  const parts: Part[] = JSON.parse(rb.dataset.parts!), word = rb.dataset.b!, cur = rb.querySelector("rt")?.textContent || "";
  const kanjiParts = parts.filter(p => KANJI_RE.test(p[0]));
  const at = kanjiParts.every(p => p[2]);
  const sid = S.song!.id;   // 同 kanaClick：換了歌就不存
  kanaPop(rb, "羅馬拼音或平假名，例如 kaze", kanjiParts.map(p => p[0]).join("、"), cur, word, at, async (raw, whole) => {
    if (S.song?.id !== sid) return;
    const hira = toHira(/[a-zāīūēō]/i.test(raw) ? roma2hira(raw) : raw);
    // 依送假名把整個詞的讀音拆回每個漢字：漢字部分 (.+?)，假名部分照原樣
    let groups: string[] | null = null;
    if (hira) {
      const esc = (x: string) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const re = new RegExp("^" + parts.map(p => KANJI_RE.test(p[0]) ? "(.+?)" : esc(toHira(p[0]))).join("") + "$");
      const m = hira.match(re);
      if (!m) { toast(`「${raw}」和「${word}」的送假名對不上，請確認拼法（例如 kie＝消え）`, 4000); return; }
      groups = m.slice(1);
    }
    const clear = kanjiParts.map(p => clearKeys(p[0]));   // 先算好：送出途中換歌時 S.lines 已經是別首
    let r = null;
    for (let gi = 0; gi < kanjiParts.length; gi++) {
      const [b, , key] = kanjiParts[gi], v = groups ? groups[gi] : "";
      r = await api(`/api/songs/${sid}/kana`, { json: whole ? { base: b, reading: v, clear_keys: clear[gi] } : { at: key, base: b, reading: v } });
    }
    if (S.song?.id !== sid) return;
    applyKana(r);
    toast(hira ? `「${word}」改唸「${romaji(hira)}」${whole ? "，整首歌都會套用" : "（只改這一處）"}` : `「${word}」恢復原本的讀音`, 2500);
  });
}
