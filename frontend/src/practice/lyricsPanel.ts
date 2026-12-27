// 移植自 static/app.js 的歌詞面板：歌詞來源切換、儲存、匯入匯出、校時（第一句、逐句、這句以後）、
// 跟拍打點、線上歌詞候選與搜尋、Claude 對齊、自動分配逐字時間、逐句調整視窗（/timing）
import { reactive, shallowReactive } from "vue";
import { api, libMoving, toast } from "../lib/api";
import { isUpdating, JOBS, pollJobs, waitJob } from "../lib/jobs";
import { LIB, libGen, reprocessMax, setVocalMode } from "../lib/library";
import { app, practiceShown } from "../lib/state";
import { store } from "../lib/store";
import { fmt } from "../lib/util";
import { autoChars, cur, distributeChars, holdLyrHeight, lineIndexAt, lineLimit, pause, play, rollEditing, S, seek, setLineEnds, setLines } from "./engine";
import { FT } from "./fineTune";
import { KS, requestFuri } from "./kana";
import { isPunct, lrcTime, orderedLrc, parseLrc, toLrc, type Line } from "./lyrics";

export type Cand = Record<string, any> & { track?: string; artist?: string; source?: string };

export const LP = reactive({
  // 歌詞來源
  srcName: "—", useAuto: false, useAutoText: "改用辨識結果", useOnline: false, useAligned: false,
  lost: "",   // 哪裡都寫不進去的 Claude 對齊結果：付過費，留到複製走為止（換歌、換歌曲庫也留著）
  warn: false, warnTitle: "", warnWhy: "", warnShow: false, candHint: "",
  lang: "__cfg", group: false,
  // 線上歌詞
  candOpen: false,   // C32：背景找到的候選版本放在「換歌詞」分頁的線上歌詞清單（LP.lsResults），這時多一個「都不用」
  tab: store.get<"get" | "time" | "text">("lyrTab", "get"),   // 面板的分頁：換歌詞、對時間、文字／匯出
  lsQ: "", lsMsg: "", lsResults: [] as Cand[],
  // 校時
  flTime: "", flAutoBusy: false,
  rows: [] as { t: string; text: string }[], timingCur: -1,
  tapOn: false, tapNext: "",
  // Claude 對齊、匯出
  ref: "", alignBusy: false, alignState: "", alignDone: false, alignCost: "", notice: "", noticeFade: false,
  expFmt: "lrc", expMsg: "", expPath: "",
});

/* ------------------------------------------------------------ 儲存 */
/* 把畫面上的歌詞（含逐字時間）寫回文字框；沒有時間的句子跟在原本的前一句後面 */
export function commitLines(save: boolean, undo = true, ft?: FtStep) {
  if (undo) pushUndo(false, ft);   // 這時 S.lrc 還是改動前的內容（S.lines 已經改了）
  const all = orderedLrc(S.lrc);
  S.lines.sort((a, b) => a.t - b.t);
  const head: typeof all = [], groups = S.lines.map(l => [l] as typeof all);
  let k = -1;   // 同 setLines：第幾句有時間的和 S.lines 一樣
  for (const l of all) {
    if (l.t != null) k++;
    else (groups[Math.min(k, groups.length - 1)] ?? head).push(l);
  }
  editLrc(toLrc([head, ...groups].flat()));
  renderTiming(); S.dirty = true;
  if (save) saveLyricsSoon();
}
/* 排程時就記下歌曲和內容：700 ms 內切歌的話，不能把現在這首的歌詞存回去 */
let saveTimer: number | undefined, saving: Promise<boolean> = Promise.resolve(true);
// 伺服器還沒有的歌詞，每首一筆：存到了才拿掉，所以排著的、送出中的、存檔失敗等下次再送的都在這裡
// gen：等待中改用別的歌曲庫時，不能存進新歌曲庫裡同 ID 的歌；sending：正在送的那一次
// tried：送過但沒有確定存到的內容；有的話這次是重送
// manual：不是從伺服器現在那份改來的（等換歌詞時改的、復原到換掉前的、蓋過別的視窗的）：存成手動編輯，不寫進線上歌詞那一份
type Unsaved = { gen: number; lrc: string; clearCheck: boolean; sending?: Promise<boolean>; tried?: string[]; manual?: boolean };
const unsaved = shallowReactive(new Map<string, Unsaved>());
// 每首歌：畫面上這份歌詞是從哪個伺服器內容改來的。存的時候帶著，看別的視窗這段時間有沒有存過。
// 只有換上伺服器的歌詞、存好、問過使用者時才更新；只是重讀來源、語言時不能動，不然別的視窗剛存的會被當成已經看過
const onServer = new Map<string, string>();
// onServer 是別的視窗存的，不是畫面上這份改來的（問過、選了留這個視窗的）：之後存檔算手動編輯，不能存進那邊的線上歌詞那一份
const foreign = new Set<string>();
const seen = (id: string, lrc: string) => { onServer.set(id, lrc); foreign.delete(id); };
/** 關視窗、離開頁面會弄丟的歌詞；沒有就是空字串 */
export const lyricsAtRisk = () => unsaved.size || LP.lost || (LP.tapOn && tap?.i) ? "歌詞還沒存好" : "";   // 打點打到一半的，打完或結束時才存
/** 付過費的對齊結果哪裡都沒存到，只留在畫面上：複製走之前不能更新（會關閉程式）、換頁、再對齊一次（會蓋掉）；沒有就是空字串 */
export const lostAlign = () => LP.lost ? "對齊結果還沒存下來：先開一首歌，在「換歌詞」按「複製對齊結果」" : "";
/** 這首還沒存到的歌詞（沒有就是 undefined）：重新開這首時用這份，不用伺服器上的舊內容 */
export const unsavedLyrics = (id: string) => { const p = unsaved.get(id); return p?.gen === libGen ? p.lrc : undefined; };
export const LYR_SAVING = new Map<string, number>();   // fork（F7 審查）：每首歌還沒存完的歌詞次數；openSong 要開的這首還在存就等它
export function saveLyricsSoon(ms = 700, clearCheck = false, manual = false) {   // clearCheck：伺服器的「需檢查」清單一起清掉；manual 見 Unsaved
  const id = S.song!.id, old = unsaved.get(id);
  if (tap) tap.saved = true;
  clearTimeout(saveTimer);
  const was: Partial<Unsaved> = old?.gen === libGen ? old : {};   // 復原後馬上又改：還沒存到的清除、手動編輯不能漏掉
  unsaved.set(id, { gen: libGen, lrc: S.lrc, clearCheck: clearCheck || !!was.clearCheck, tried: was.tried, manual: manual || was.manual || foreign.has(id) || undefined });
  saveTimer = window.setTimeout(sendUnsaved, isUpdating() ? 0 : ms);   // 正在更新：安裝檔隨時會直接關掉程式，不等停手
}
/* 還沒存到的都送出（已經在送的不重送，等它）；回傳是不是都存到 */
const sendUnsaved = async () => (await Promise.all([...unsaved].map(([id, p]) => p.sending ??= sendLyrics(id, p)))).every(Boolean);
/** 等到還沒存到的歌詞全部存到，等的時候又改了就接著送；回傳 false 是有存不到的（已經提示原因） */
export async function flushLyrics(): Promise<boolean> {
  clearTimeout(saveTimer);
  do if (!(await sendUnsaved())) return false; while (unsaved.size);
  return true;
}
/** 記下是哪一首、哪個歌曲庫，回傳的函式在每次等待後問「畫面上還是不是它」：改用別的歌曲庫後 S.song 還在，同 ID 的是另一首 */
function songHere(sid = S.song?.id) { const gen = libGen; return () => S.song?.id === sid && libGen === gen; }
/* 後端會直接寫這首的歌詞（換來源、套用、匯入、對齊）之前：排著的自動儲存先存完，不然較晚抵達的舊內容會蓋掉這次的結果。
   回傳 false 就先不做：打點打到一半、選了接著打，沒存到（已經提示原因），或等的時候歌詞變了——又改過，或問到別的視窗改過、選了留著那一份——做下去會蓋掉 */
async function flushFor(sid: string, drop: Drop): Promise<boolean> {
  if (tap?.i) {
    if (!confirm(`跟拍打點打到一半（${tap.i}／${tap.n} 句），打好的時間會不見，不能復原。還是要換掉嗎？\n按「取消」可以接著打。`)) return false;
    drop.lrc = S.lrc; drops.add(drop);
  }
  const lrc = S.lrc, here = songHere(sid);
  if (!(await flushLyrics())) return false;
  return still(here, lrc);
}
/* flushFor 問過、同意放棄的打點：每次換歌詞、對齊各記各的那份打到一半的歌詞，做完或沒做成就拿掉自己的。
   之後又打一下就全部不算（tapHit），按「復原」回到同一份也不算 */
type Drop = { lrc?: string };
const drops = new Set<Drop>();
function still(here: () => boolean, lrc: string): boolean {
  if (here() && S.lrc === lrc) return true;
  toast("等存檔的時候歌詞又變了，或已經換歌，剛才按的沒有做；還要的話再按一次", 5000);
  return false;
}
/* 送出會換掉這首歌詞的請求（flushFor 之後）。帶著畫面上這份（lrc）是從哪個內容改來的，現在不是它就是別的視窗又存過，先問；沒有回傳就是不做了 */
async function askServer(sid: string, lrc: string, path: string, body: object, what: string, ms?: number): Promise<any> {
  const here = songHere(sid);
  for (;;) {
    try { return await api(`/api/songs/${sid}/${path}`, { json: { ...body, expect: onServer.get(sid) }, signal: ms ? AbortSignal.timeout?.(ms) : undefined }); }
    catch (e: any) { if (e.status !== 409) throw e; }
    const now = await serverLyrics(sid);
    if (!still(here, lrc) || !keepMine(sid, lrc, now, `還是要${what}嗎？\n按「取消」會改用另外那一份，先不${what}。`)) return;
  }
}
/* 伺服器已經把歌詞換成 fresh 了，畫面要不要跟著換：等的時候畫面上的（送出時是 lrc）又改過就先問。不換就把畫面上的存回去。
   打點打到一半就不問、也不換：換了打好的時間拿不回來，正在按的空白鍵也可能直接按到對話框的「確定」 */
function takeFresh(sid: string, lrc: string, fresh: string, what: string, drop: Drop): boolean {
  seen(sid, fresh);
  const tapped = tap?.i && !(drops.has(drop) && drop.lrc === S.lrc);   // 不能只和送出時的歌詞比：打的那一下可能剛好和原本的時間一樣
  if (tapped || (S.lrc !== lrc && S.lrc !== fresh && !confirm(`等著${what}的時候，這首的歌詞又改過了。還是要換嗎？\n按「取消」會留著剛改的，不換。`))) {
    if (tapped) toast(`正在跟拍打點，${what}的結果沒有換上`, 5000);
    saveLyricsSoon(0, false, true);
    return false;
  }
  unsaved.delete(sid);
  return true;
}
let replacing = false;   // 換歌詞中再按別版：後端會依序寫兩次，慢回來的舊版會蓋掉後選的
/* 請伺服器把這首換成另一份歌詞（換來源、套用、匯入），回傳它的回應；沒有回傳就是畫面不用換。
   排進存檔佇列：等的時候改的在後面才存，不會先存好又被這次蓋掉 */
async function replaceLyrics(sid: string, how: "use" | "apply" | "import", json: object): Promise<any> {
  if (replacing) return void toast("上一版還在套用，等它好了再選");
  replacing = true;
  const lrc = S.lrc, gen = libGen, drop: Drop = {};
  try {
    if (!(await flushFor(sid, drop))) return;
    const done = saving.then(async () => {
      // 60 秒：依歌聲分配時間要算一下；沒回應就放棄，後面排著的存檔才不會一直等
      const r = await askServer(sid, lrc, `lyrics/${how}`, json, "換歌詞", 60000)
        .catch(e => { throw e.name === "TimeoutError" ? new Error("換歌詞沒有回應，可能沒有換好") : e; });
      if (!r || libGen !== gen) return;
      const p = unsaved.get(sid);   // 前面都存完了：有的話是等的時候改的
      if (p) p.manual = true;
      if (S.song?.id !== sid) return;   // 換歌前改的，存的時候會問
      return takeFresh(sid, lrc, r.lrc, "換歌詞", drop) ? r : undefined;
    });
    saving = done.then(() => true, () => false);
    return await done;
  } finally { replacing = false; drops.delete(drop); }
}
function sendLyrics(id: string, p: Unsaved): Promise<boolean> {
  const drop = () => { if (unsaved.get(id) === p) unsaved.delete(id); };   // 等的時候又改了：換成較新的那筆了，不動它
  const gone = () => p.gen !== libGen && (drop(), toast("已改用別的歌曲庫，上一個歌曲庫還沒存的歌詞沒有存到", 4000), true);
  LYR_SAVING.set(id, (LYR_SAVING.get(id) || 0) + 1);
  saving = saving.then(async () => {
    try {
      if (gone()) return false;
      if (unsaved.get(id) !== p) return true;   // 排著等的時候又改了（較新的那份會送），或前一份問過、改用別的視窗的了：這份不用送
      for (;;) {
        // 有一份和伺服器現在的相同就能存。tried：上次送的可能其實存到了，只是回應沒收到
        const base = onServer.get(id), known = [base, ...(p.tried ?? [])].filter(x => x != null), expect = known.length ? [...known, p.lrc] : undefined;
        // fork（F7 審查）：15 秒沒回應就放棄，後面排著的存檔與開歌才不會一直等
        try { await api(`/api/songs/${id}/lyrics`, { method: "PUT", json: { lrc: p.lrc, clear_check: p.clearCheck || undefined, manual: p.manual || foreign.has(id) || undefined, expect }, signal: AbortSignal.timeout?.(15000) }); break; }
        catch (e: any) { if (e.status !== 409) throw e; }   // 別的視窗又存過了
        const now = await serverLyrics(id);
        if (gone()) return false;
        if (onServer.get(id) !== base) {   // 送出之後別處問過了：這份還排著就是要留（再送一次；直接結束的話 flushLyrics 會一直空轉），不在就是換掉了
          if (unsaved.get(id) !== p) return true;
        } else if (!keepMine(id, p.lrc, now)) return true;
        foreign.add(id);
        if (unsaved.get(id) !== p) return true;   // 等的時候又改了：舊的這份不用再送，送較新的那筆
      }
      drop(); seen(id, p.lrc);
      if (S.song?.id === id) reloadLyrState().catch(() => {});
      toast("歌詞已儲存", 1500);
      return true;
    } catch (e: any) {
      toast(e.name === "TimeoutError" ? "歌詞存檔沒有回應，可能沒有存到" : e.message);
      p.sending = undefined;   // 留著，下次再送
      const q = unsaved.get(id);   // 等的時候又改了：記在較新的那筆上
      if (q?.gen === p.gen && !q.tried?.includes(p.lrc)) (q.tried ??= []).push(p.lrc);
      if (e.status < 500 && !libMoving(e)) drop();   // 伺服器不收的（例如歌已經刪掉）：再送一樣會失敗
      return false;
    } finally {
      const n = LYR_SAVING.get(id)! - 1;
      if (n) LYR_SAVING.set(id, n); else LYR_SAVING.delete(id);
    }
  });
  return saving;
}
const serverLyrics = async (id: string): Promise<string> => (await api(`/api/songs/${id}/lyrics`, { signal: AbortSignal.timeout?.(15000) })).lrc ?? "";
/* 別的視窗存過這首（伺服器現在是 now），直接送會蓋掉那份較新的，先問。回傳要不要照做；不要的話換上別的視窗的，沒存的放掉。
   lrc 是這個視窗的，ask 是問的話 */
function keepMine(id: string, lrc: string, now: string, ask = ""): boolean {
  const here = S.song?.id === id, name = here ? "這首" : `「${LIB.songs.find(s => s.id === id)?.title || id}」的`;   // 換歌後才重送的要寫是哪一首
  seen(id, now);   // 問過的同一份，不管怎麼答，下次重送不再問
  if (now === lrc) return true;
  if (confirm(`${name}歌詞在別的視窗（或背景處理）也改過。${ask || `要用這個視窗的蓋過去嗎？\n按「取消」會改用另外那一份${here ? "" : "，這個視窗改的不會留著"}。`}`)) { foreign.add(id); return true; }
  if (unsaved.get(id)?.gen === libGen) unsaved.delete(id);   // 等伺服器回應時又改的也一起放掉，不然等一下又會存一次
  if (here) {
    if ([...drops].some(d => d.lrc === S.lrc)) dropTap(); else stopTap();   // 剛才已經同意放棄打好的：復原也不用留著
    pushUndo(false, undefined, true);   // 這個視窗改的還能用「復原」拿回來
    editLrc(now); setLines(now); renderTiming(); S.dirty = true;
    reloadLyrState().catch(() => {});
  }
  return false;
}
// 按「儲存歌詞」也走同一條存檔佇列：直接送 PUT 的話，較晚抵達的舊內容可能蓋掉之後的自動儲存或復原，openSong 也等不到它
export function saveLyrics() {
  if (!S.song) return Promise.resolve();
  saveLyricsSoon();
  return flushLyrics();
}
// 文字框打字也自動儲存：停手 2 秒後存（每打一個字就存會一直跳「歌詞已儲存」）
export function onLrcInput(v: string) { editLrc(v); setLines(v); holdLyrHeight(); if (S.song) saveLyricsSoon(2000); }

/* ------------------------------------------------------------ 復原 */
/* 歌詞改動前的內容（時間調整、對齊、套用線上歌詞、匯入、跟拍打點），Ctrl+Z 或「復原」一步一步退回；換歌就清空
   shortcut: 只記在記憶體，重新整理或關掉視窗就沒了；要跨次開啟復原得在後端留歷史版本 */
const UNDO_MAX = 30;
// gen：改用別的歌曲庫後，同 ID 的歌不能拿來復原；align：這一步是對齊，退回之後對齊留下的「需檢查」清單不算數
// ft：逐字微調視窗的改動：復原時回到那一句、那個字，這一步從「需檢查」拿掉的句子也放回去
export type Check = { line: number; reasons?: string[]; low?: number[]; text?: string };   // text：清單存的那句原文
type FtStep = { k: number; sel: { li: number; i: number } | null; checks: Check[] };
// ref：那時「貼上正確歌詞」框裡的字；swap：這一步是換成另一份歌詞，退回去的不能存進換上的線上歌詞那一份
type Undo = { id: string; gen: number; lrc: string; align: boolean; ft?: FtStep; ref: string; swap: boolean };
let undoStack: Undo[] = [];
export const UNDO = reactive({ n: 0 });
export function pushUndo(align = false, ft?: FtStep, swap = false) {
  const id = S.song?.id, last = undoStack[undoStack.length - 1];
  if (!id) return;
  if (tap) tap.split = true;
  const ref = LP.ref;
  // 「這句沒問題」不改歌詞，內容和前後一步相同，也要自己算一步
  if (last?.lrc === S.lrc && last.ref === ref && !last.ft?.checks.length && !ft?.checks.length) { last.align ||= align; last.swap ||= swap; last.ft = ft; return; }   // 上一步其實沒改到內容：復原要回到這一步改的地方
  undoStack.push({ id, gen: libGen, lrc: S.lrc, align, ft, ref, swap });
  if (undoStack.length > UNDO_MAX) undoStack.shift();
  UNDO.n = undoStack.length;
}
export function clearUndo() { undoStack = []; UNDO.n = 0; }
export function undoLyrics() {
  const p = undoStack.pop();
  UNDO.n = undoStack.length;
  if (!p || p.id !== S.song?.id || p.gen !== libGen) { clearUndo(); return void toast("沒有可以復原的歌詞修改"); }
  // 打點中另外調的那一步（±0.1、改字）：退回去接著打；退到打第一下之前才結束打點
  if (!tap?.i || p.lrc === tap.orig) stopTap(); else tap.split = true;
  const save = p.lrc !== S.lrc || p.align;   // 「這句沒問題」不改歌詞，復原也不用存：存了來源會變成「手動編輯」
  if (refInSync()) LP.ref = p.ref;   // 框裡還是跟著歌詞的：回到那時的字（可能是自己貼的）；之後又貼過別的就留著
  S.lrc = p.lrc; syncTap();
  setLines(p.lrc); renderTiming(); S.dirty = true;
  if (save) saveLyricsSoon(undefined, p.align, p.swap);
  for (const c of p.ft?.checks || []) sendCheck(p.id, c, true);
  if (p.align) clearAlignResult();
  toast(UNDO.n ? `已復原上一次的修改（還可以再復原 ${UNDO.n} 次）` : "已復原上一次的修改", 2000);
  return p;
}
/* 「需檢查」清單：這句處理過就拿掉，undo 放回去。放回去要等前面的都送完，不然會先到、又被拿掉；還有放回去的沒送完時，拿掉的也要排隊 */
export let checksSent: Promise<unknown> = Promise.resolve();
let undosLeft = 0;
export function sendCheck(id: string, c: Check, undo = false) {
  const gen = libGen;   // 排著等的時候改用了別的歌曲庫：不送，同編號的不一定是同一首
  // 15 秒沒回應就放棄：後面的（別首歌的也是）才不會一直等
  const send = async () => gen === libGen && api(`/api/songs/${id}/align/check/resolve`, { json: { text: c.text, line: c.line, ...(undo && { undo }) }, signal: AbortSignal.timeout?.(15000) }).catch(() => {});
  if (undo) undosLeft++;
  checksSent = undosLeft ? checksSent.then(send).then(() => { if (undo) undosLeft--; }) : Promise.all([checksSent, send()]).then(() => {});
}
// 伺服器的清單跟上畫面了：送出去的都處理完，復原對齊排著的清除也先送
export const checksReady = () => Promise.all([checksSent, [...unsaved.values()].some(p => p.clearCheck) ? flushLyrics() : saving]);

/* 對齊結果（訊息和「逐字微調」按鈕）說的是對齊出來的那份歌詞：復原對齊、換成別份歌詞後就收掉；正在對齊時是進度，不動 */
function clearAlignResult() { if (!LP.alignBusy) { LP.alignState = ""; LP.alignDone = false; } }

/* ------------------------------------------------------------ 歌詞來源 */
/* 1.4.7：辨識結果和線上歌詞各自保存，可以切換；辨識不可靠時留白並建議找線上歌詞 */
const SRC_NAMES: Record<string, string> = { whisper: "自動辨識結果", online: "線上歌詞", import: "匯入的歌詞檔", manual: "手動編輯的歌詞", claude: "Claude 對齊的歌詞", aligned: "本機對齊的歌詞" };
let lyrState: Record<string, any> | null = null;
export function applyLyrState(lyr: Record<string, any>, shown = true) {   // shown：畫面上的歌詞也換成這一份
  lyrState = lyr;
  if (shown && S.song && unsavedLyrics(S.song.id) === undefined) seen(S.song.id, lyr.lrc);   // 有沒存到的：畫面是自己那份，保留當時知道的，才看得出別的視窗改過
  KS.langUser = lyr.song_language || null; KS.lang = lyr.song_language || lyr.language || null;
  KS.fix = lyr.kana_fix || {};
  KS.at = lyr.kana_at || {};
  const empty = !(lyr.lrc || "").trim();
  let name = SRC_NAMES[lyr.source] || (empty ? "（沒有歌詞）" : "歌詞");
  if (lyr.source === "online" && lyr.online_info) name += `（${[lyr.online_info.track, lyr.online_info.artist].filter(Boolean).join(" - ")}）`;
  LP.srcName = name;
  LP.useAuto = !!lyr.auto && lyr.source !== "whisper";
  LP.useAutoText = lyr.unreliable ? "改用辨識結果（不準確）" : "改用辨識結果";
  LP.useOnline = !!lyr.online && lyr.source !== "online";
  LP.useAligned = !!lyr.aligned;
  LP.warn = !!(lyr.unreliable && empty);
  LP.warnWhy = (lyr.reasons || []).length ? `原因：${lyr.reasons.join("、")}。建議用線上歌詞或匯入歌詞檔。` : "";
  const rec = lyr.recognized !== false;   // 1.6.5：匯入時沒有自動辨識的歌
  LP.warnTitle = rec ? "自動辨識的歌詞不夠準確，已先留白" : "還沒有歌詞（線上沒有找到相符的版本，或還在背景搜尋）";
  LP.warnShow = rec && !!lyr.auto;
  LP.lang = lyr.song_language == null ? "__cfg" : lyr.song_language;
  requestFuri();
  LP.candHint = lyr.unreliable || !lyr.auto
    ? (rec ? "辨識結果不可靠，依歌名和歌曲長度排序；選有「時間軸」的版本最省事。" : "依歌名和歌曲長度排序；選有「時間軸」的版本最省事。")
    : "相似度是和自動辨識結果比對的程度，越高越可能是同一首歌、同一個版本。";
}
let lyrReq = 0;
async function reloadLyrState() {
  const sid = S.song!.id, here = songHere(), req = ++lyrReq;
  const lyr = await api(`/api/songs/${sid}/lyrics`);
  if (!here() || req !== lyrReq) return lyr;   // 回應前已換歌、改用了別的歌曲庫，或又讀了一次（較新的那次才算）
  S.autoLrc = lyr.auto; applyLyrState(lyr, false);
  return lyr;
}
export async function useLyrics(which: "auto" | "online" | "aligned") {
  try {
    const r = await replaceLyrics(S.song!.id, "use", { which });
    if (!r) return;
    dropTap();
    if (which === "aligned") pushUndo(true, undefined, true);   // 換掉的是對齊期間改的：要拿得回來
    else clearUndo();   // 復原點是另一份歌詞的：退回去會存進現在這一份，蓋掉調好的時間
    editLrc(r.lrc); setLines(r.lrc); clearAlignResult();
    await reloadLyrState();
    toast({ auto: "已改用辨識結果", online: "已改用線上歌詞", aligned: "已改用對齊結果" }[which], 2000);
  } catch (e: any) { toast(e.message); }
}
export async function setLyrLang(v: string) {
  LP.lang = v;
  KS.langUser = v === "__cfg" ? null : v; if (KS.langUser) KS.lang = KS.langUser; requestFuri();
  try { await api(`/api/songs/${S.song!.id}`, { method: "PATCH", json: { lyrics_language: v === "__cfg" ? null : v } }); toast("已設定這首歌的辨識語言，按「重新辨識歌詞」套用", 2500); }
  catch (err: any) { toast(err.message); }
}
export function syncGroupBtn() { LP.group = !!S.song && S.song.vocal_mode === "all"; }
export async function toggleGroup() {
  if (!S.song) return;
  const song = S.song, group = song.vocal_mode !== "all";
  try {
    await setVocalMode(song.id, group); song.vocal_mode = group ? "all" : null;   // 目前的 S.song 由 setVocalMode 更新
    pollJobs();
  }
  catch (e: any) { toast(e.message); }
}
export async function redoMax() {
  try { await reprocessMax(S.song!.id); pollJobs(); } catch (e: any) { toast(e.message); }
}
export async function redoLyrics() {
  try { await api(`/api/songs/${S.song!.id}/process`, { json: { steps: ["lyrics"] } }); toast("已加入處理佇列，完成後重新開啟這首歌"); pollJobs(); }
  catch (e: any) { toast(e.message); }
}

/* 匯入歌詞檔（LRC／SRT／TXT），自動判斷 UTF-8、Big5、GBK 編碼 */
export async function importLrcFile(f: File) {
  if (f.size > 2e6) return toast("檔案太大，不像是歌詞檔");
  const sid = S.song!.id, here = songHere();
  const buf = await f.arrayBuffer();
  if (!here()) return;   // 讀檔途中換了歌或歌曲庫：不能匯入到別首
  let text = new TextDecoder("utf-8").decode(buf);
  if (text.includes("\ufffd")) {
    // 不是 UTF-8：試繁體（Big5）和簡體（GBK），取亂碼最少的
    const tries = ["big5", "gbk"].map(enc => { try { return new TextDecoder(enc).decode(buf); } catch { return ""; } });
    const bad = (t: string) => (t ? (t.match(/\ufffd/g) || []).length + (t.match(/[\u4e00-\u9fff]/g) ? 0 : 50) : 1e9);
    text = [text, ...tries].sort((a, b) => bad(a) - bad(b))[0];
  }
  try {
    const r = await replaceLyrics(sid, "import", { text, name: f.name });
    if (!r) return;
    dropTap(); pushUndo(false, undefined, true);
    S.lrc = r.lrc; setLines(r.lrc); S.dirty = true; clearAlignResult();
    LP.ref = refFromLrc(r.lrc);
    LP.candOpen = false; reloadLyrState().catch(() => {});
    toast(`已匯入「${f.name}」：${r.job ? "正在自動逐字對齊" : r.how}`, 5000);
    if (r.job) followAutoAlign(r.job, r.lrc);
    return true;
  } catch (err: any) { toast(err.message); }
}

// 2.4.3（上游 3e0edce）：「貼上正確歌詞」框換歌時自動帶入這首目前的歌詞（只有文字、每行一句），不會留著上一首貼的
// fork：一行有好幾個時間（副歌重複）時展開成好幾句，照演唱順序排；沒有時間的句子跟在前一句後面
function refFromLrc(lrc: string) {
  return orderedLrc(String(lrc || "")).map(l => l.text).join("\n");
}

/* fork：歌詞改了字，框裡還是同一份就跟著改，不然按「本機對齊」會用改之前的字蓋掉；自己貼的不動 */
const refInSync = () => LP.ref === refFromLrc(S.lrc);
function editLrc(lrc: string) {
  if (refInSync()) LP.ref = refFromLrc(lrc);
  S.lrc = lrc; syncTap();
}

/* 開歌時重設面板（同原版 openSong 裡的歌詞面板部分） */
export function resetPanel(id: string, lrc = "") {
  LP.ref = refFromLrc(lrc);
  clearNotice();
  stopTap();
  clearUndo();
  syncGroupBtn();
  LP.lsResults = []; LP.lsMsg = ""; LP.lsQ = "";
  LP.expMsg = ""; LP.expPath = ""; LP.alignCost = ""; LP.alignState = ""; LP.alignDone = false;
  checkCandidates(id);
}

/* ------------------------------------------------------------ 逐句調整開始時間 */
function parseTimeInput(v: string) {
  const m = String(v).trim().match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  return m ? (+(m[1] || 0)) * 60 + +m[2] : null;
}
/* 歌詞順序一律視為正確，調整時間絕不改變順序。
   對準／調整的那一句以「現在的時間」為準；前面的句子如果因此排到它後面（例如前面錯太多、時間太晚），
   就往前推到它之前，後面的句子排到它前面時往後推，每句至少間隔 0.1 秒 */
function moveLineTo(x: Line, nt: number) {
  nt = Math.max(0, Math.round(nt * 100) / 100);
  const d = nt - x.t;
  if (!d) return;
  x.t = nt;
  if (x.chars) x.chars.forEach(u => (u.t = Math.max(0, Math.round((u.t! + d) * 100) / 100)));
}
/* 一句大概要唱多久：這首歌每個字平均幾秒 × 字數（1.5～8 秒） */
function estLineDur(l: Line) {
  const r: number[] = [];
  for (let k = 0; k + 1 < S.lines.length; k++) {
    const g = S.lines[k + 1].t - S.lines[k].t, n = S.lines[k].text.replace(/\s/g, "").length;
    if (g > 0.5 && g < 15 && n) r.push(g / n);
  }
  r.sort((a, b) => a - b);
  const spc = r.length ? r[r.length >> 1] : 0.35;
  return Math.max(1.5, Math.min(8, spc * Math.max(1, l.text.replace(/\s/g, "").length)));
}
/* 第 i 句移動了 d 秒之後，維持歌詞順序。
   2.3.4：被擠到的相鄰句子「跟著移動同樣的秒數」（原本的間隔不變），不再擠成只差 0.1 秒 */
function keepOrder(i: number, d: number) {
  let moved = 0;
  const GAP = 0.1, STUCK = 0.3;   // 和移動的那句只差不到 0.3 秒＝以前被擠在一起的，推開到合理的位置
  for (let j = i - 1; j >= 0; j--) {   // 前面的句子：不能晚於下一句
    const lim = S.lines[j + 1].t - GAP;
    if (S.lines[j].t <= lim + 1e-6) break;
    const to = d < 0 ? Math.min(S.lines[j].t + d, lim) : lim;
    moveLineTo(S.lines[j], Math.max(0, Math.round(to * 100) / 100)); moved++;
  }
  for (let j = i + 1; j < S.lines.length; j++) {   // 後面的句子：不能早於上一句
    const lim = S.lines[j - 1].t + GAP;
    if (S.lines[j].t >= lim - 1e-6) break;
    let to = d > 0 ? Math.max(S.lines[j].t + d, lim) : lim;
    if (j === i + 1 && d > 0 && S.lines[j].t - (S.lines[i].t - d) < STUCK)
      to = Math.max(to, S.lines[i].t + estLineDur(S.lines[i]));   // 黏在一起的下一句：放到這句大概唱完的位置
    moveLineTo(S.lines[j], Math.round(to * 100) / 100); moved++;
  }
  return moved;
}
export function shiftLine(l: Line, nt: number, ft?: FtStep) {
  const i = S.lines.indexOf(l);
  if (i < 0) return;
  const d = nt - l.t;
  moveLineTo(l, nt);
  const moved = keepOrder(i, d);
  if (moved) toast(`為了維持歌詞順序，${moved} 句相鄰的歌詞也一起移動了`, 2500);
  setLineEnds(); commitLines(true, true, ft);   // 逐句清單、九宮格、獨立視窗的調整都自動儲存（原本只有獨立視窗會存）
}
/* 第一句開始時間：整份歌詞一起平移（1.3.1） */
export function shiftAllLyrics(firstT: number) {
  if (!S.lines.length) return toast("還沒有含時間的歌詞");
  const d = Math.round((Math.max(0, firstT) - S.lines[0].t) * 100) / 100;
  if (!d) return;
  for (const l of S.lines) {
    l.t = Math.max(0, Math.round((l.t + d) * 100) / 100);
    if (l.chars) l.chars.forEach(u => (u.t = Math.max(0, Math.round((u.t! + d) * 100) / 100)));
  }
  setLineEnds(); commitLines(true);
  toast(`全部歌詞${d > 0 ? "延後" : "提前"} ${Math.abs(d).toFixed(2)} 秒，第一句從 ${fmt(S.lines[0].t, 2)} 開始`, 2500);
}
/* 1.6.5：從第 i 句起（含後面每一句）一起移動。中段以後才開始不準時使用 */
export function shiftFrom(i: number, nt: number) {
  const l = S.lines[i];
  if (!l) return toast("還沒有含時間的歌詞");
  const d = Math.round((Math.max(0, nt) - l.t) * 100) / 100;
  if (!d) return;
  for (const x of S.lines.slice(i)) moveLineTo(x, x.t + d);
  keepOrder(i, d);   // 往前移時，前面時間太晚的句子跟著往前（間隔不變、順序不變）
  setLineEnds(); commitLines(true);
  toast(`從「${l.text.slice(0, 14)}${l.text.length > 14 ? "…" : ""}」起 ${S.lines.length - i} 句${d > 0 ? "延後" : "提前"} ${Math.abs(d).toFixed(2)} 秒`, 2500);
}
export const fromCur = () => { const t = cur(); shiftFrom(Math.max(0, lineIndexAt(t)), t - 0.08 * S.speed); };
export const fromNext = () => { const t = cur(), k = lineIndexAt(t) + 1; if (k >= S.lines.length) return toast("後面沒有歌詞了"); shiftFrom(k, t - 0.08 * S.speed); };
/* 對準目前這句／上一句／下一句（九宮格 1／2／3、直播列的按鈕）。from：後面的句子一起移動 */
export function liveAdjust(which: "prev" | "cur" | "next", d: number | null, from: boolean, ft?: FtStep) {
  if (!S.song || !S.lines.length) return toast("這首歌還沒有含時間的歌詞");
  const t = cur();
  let k = Math.max(0, lineIndexAt(t));
  if (which === "next") { k = lineIndexAt(t) + 1; if (k >= S.lines.length) return toast("後面沒有歌詞了"); }
  if (which === "prev") { k = lineIndexAt(t) - 1; if (k < 0) return toast("前面沒有歌詞了"); }
  const l = S.lines[k];
  const nt = d == null ? t - 0.08 * S.speed : l.t + d;
  if (from) shiftFrom(k, nt);
  else { shiftLine(l, nt, ft); toast(`「${l.text.slice(0, 14)}」→ ${fmt(l.t)}`, 1800); }
}
/* 2.4.2 這個字對準（九宮格 5、直播列的按鈕）：只用在有逐字時間（本機對齊或手動排過）的句子。
   找出離現在最近的字（這句或下一句），把它移到現在；from：這句後面的字一起平移 */
export function charAdjust(from: boolean) {
  if (!S.song || !S.lines.length) return toast("這首歌還沒有含時間的歌詞");
  const t = cur();
  const k0 = Math.max(0, lineIndexAt(t));
  let best: { l: Line; k: number; i: number; dist: number } | null = null;
  for (const k of [k0, k0 + 1]) {
    const l = S.lines[k];
    if (!l || !l.chars || l.autoChars) continue;
    l.chars.forEach((u, i) => {
      if (isPunct(u.c) || u.t == null) return;
      const dist = Math.abs(u.t - t);
      if (dist <= 2 && (!best || dist < best.dist)) best = { l, k, i, dist };
    });
  }
  if (!best) {
    const l = S.lines[k0];
    return toast(l && l.chars && !l.autoChars ? "附近 2 秒內沒有字可以對準" : "這句還沒有逐字時間：先用「本機對齊」或「在旋律上拖字」排好每個字，才能單字對準", 3000);
  }
  const { l, k, i } = best as { l: Line; k: number; i: number }, cs = l.chars!, u = cs[i];
  const prevT = i > 0 ? cs[i - 1].t! : (S.lines[k - 1] ? S.lines[k - 1].t : -1);
  const nextLine = S.lines[k + 1] ? S.lines[k + 1].t : Infinity;
  const nt = Math.max(t - 0.08 * S.speed, prevT + 0.05);
  const delta = nt - u.t!;
  u.t = Math.round(nt * 100) / 100;
  for (let j = i + 1; j < cs.length; j++) {   // 後面的字：一起平移，或只在被超過時推開
    if (cs[j].t == null) continue;
    if (from) cs[j].t! += delta;
    cs[j].t = Math.round(Math.min(Math.max(cs[j].t!, cs[j - 1].t! + 0.05), nextLine - 0.05) * 100) / 100;
  }
  if (i === 0 || u.t < l.t) l.t = u.t;   // 第一個字就是這句的開頭
  setLineEnds(); commitLines(true);
  toast(`「${u.c}」→ ${fmt(u.t)}`, 1500);
}

// 輸入框在打字時把草稿寫回 LP.flTime／LP.rows（Vue 每次重繪都會套用 :value，不寫回會蓋掉正在打的字）
function syncFirstLine() {
  if (document.activeElement?.id !== "fl-time") LP.flTime = S.lines.length ? fmt(S.lines[0].t, 2) : "";
}
function parseTime(v: string) {
  const m = String(v).trim().match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  return m ? (+(m[1] || 0)) * 60 + +m[2] : NaN;
}
export function setFirstLine(el: HTMLInputElement) {
  const t = parseTime(el.value);
  if (isNaN(t)) { toast("時間格式像 0:12.50"); el.value = LP.flTime = S.lines.length ? fmt(S.lines[0].t, 2) : ""; return; }
  shiftAllLyrics(t);
}
export const nudgeFirst = (d: number) => S.lines.length && shiftAllLyrics(S.lines[0].t + d);
/* 歌詞整體差好幾秒（例如 MV 版前奏比較長）時，依主唱開口位置自動找出位移，逐字時間一起移動 */
export async function autoShift() {
  if (!S.song || S.lines.length < 3) return toast("含時間的歌詞太少，沒辦法自動校正");
  LP.flAutoBusy = true;
  const sid = S.song.id, old = S.lrc;
  try {
    const r = await api(`/api/songs/${sid}/lyrics/autoshift`, { json: { times: S.lines.map(l => l.t) } });
    if (S.song?.id !== sid) return;   // 位移是照原來那首算的
    if (S.lrc !== old) return toast("等待期間歌詞改過了，沒有套用自動校正", 3000);   // fork：例如自動對齊剛好做完，舊的位移會把對準的時間弄歪
    if (r.scale === 1 && !r.offset) return toast("歌詞時間和歌聲已經對得上，不需要調整", 3000);
    if (S.lines.length && S.lines[0].t * r.scale + r.offset < -0.3) return toast("自動校正會把開頭幾句移到 0 秒以前，已略過；請改用「對準目前位置」", 5000);
    const f = (t: number) => Math.max(0, Math.round((t * r.scale + r.offset) * 100) / 100);
    for (const l of S.lines) { l.t = f(l.t); if (l.chars) l.chars.forEach(u => (u.t = f(u.t!))); }
    setLineEnds(); commitLines(true);
    toast(`已依歌聲校正：整體${r.offset > 0 ? "延後" : "提前"} ${Math.abs(r.offset).toFixed(2)} 秒${r.scale !== 1 ? `、速度比例 ${r.scale}` : ""}。中段之後還有落差，可以用「這句以後對準目前位置」`, 6000);
  } catch (e: any) { toast(e.message); }
  finally { LP.flAutoBusy = false; }
}

// 逐句調整清單：每次歌詞變動都重算（同原版 renderTiming）
export function renderTiming() {
  syncFirstLine();
  LP.rows = S.lines.map(l => ({ t: lrcTime(l.t), text: l.text }));
}
/* fork：逐句調整、第一句的時間打到一半（草稿在 LP.rows、LP.flTime，離開輸入框才寫回） */
const typingTime = () => {
  const el = document.activeElement;
  if (el?.id === "fl-time") return !!S.lines.length && LP.flTime !== fmt(S.lines[0].t, 2);
  return !!el?.closest(".trow") && LP.rows.some((r, i) => S.lines[i] && r.t !== lrcTime(S.lines[i].t));
};
export function highlightTiming(t: number) {
  if (LP.tab !== "time") return;
  let k = -1; for (let i = 0; i < S.lines.length; i++) if (S.lines[i].t <= t + 0.05) k = i;
  if (LP.timingCur !== k) LP.timingCur = k;
}
export function timingAction(i: number, a: string) {
  const l = S.lines[i]; if (!l) return;
  if (a === "play") { seek(Math.max(0, l.t - 1)); if (!S.playing) play(); }
  if (a === "now") shiftLine(l, cur() - 0.08 * S.speed);
  if (a === "m") shiftLine(l, l.t - 0.1);
  if (a === "p") shiftLine(l, l.t + 0.1);
}
export function timingInput(i: number, el: HTMLInputElement) {
  const l = S.lines[i]; if (!l) return;
  const v = parseTimeInput(el.value);
  if (v == null) { el.value = LP.rows[i].t = lrcTime(l.t); return toast("時間格式是 分:秒，例如 01:23.45"); }
  shiftLine(l, v);
}
export function distributeAll() {
  if (!S.lines.length) return toast("先要有含時間的歌詞");
  S.lines.forEach((l, i) => { l.chars = distributeChars({ ...l, chars: null }, lineLimit(i)); l.autoChars = false; });
  setLineEnds(); commitLines(true);
  toast("已依旋律分配每個字的時間，可以用「調整歌詞 › 在旋律上拖字」拖曳微調");
}

/* ------------------------------------------------------------ 線上歌詞：候選清單（自動比對的結果與手動搜尋共用） */
export const simCls = (v: number | null | undefined, hi: number, mid: number) => (v == null ? "lo" : v >= hi ? "hi" : v >= mid ? "mid" : "lo");
export function candHead(it: Cand) {
  const dur = it.duration ? fmt(it.duration, 0) : "?";
  return `${it.artist || "未知歌手"}・${dur}${it.diff != null ? `（長度差 ${it.diff} 秒）` : ""}`;
}
export const candPreview = (it: Cand) => it.preview || (it.plain || "").split(/\n/).filter(Boolean).slice(0, 3).join("\n");
export async function applyCandidate(it: Cand) {
  try {
    const r = await replaceLyrics(S.song!.id, "apply", { candidate: it });
    if (!r) return;
    dropTap(); pushUndo(false, undefined, true);
    S.lrc = r.lrc; setLines(r.lrc); clearAlignResult();
    LP.candOpen = false;
    reloadLyrState().catch(() => {});
    LP.ref = refFromLrc(r.lrc);
    toast(r.job ? `已套用「${it.track}」，正在自動逐字對齊`
      : `已套用「${it.track}」，${r.how}。時間不準可以用${app.live ? "「逐句調整視窗」" : "歌詞面板的「對時間」"}`, 5000);
    if (r.job) followAutoAlign(r.job, r.lrc);
    return true;   // 有套用：「換歌詞」對話框可以關了
  } catch (e: any) { toast(e.message); }
}
let lsReq = 0;   // 線上歌詞清單（LP.lsResults）的請求編號：背景候選、搜尋、都不用共用
async function checkCandidates(id: string) {
  LP.candOpen = false;
  const req = ++lsReq;   // 和 searchLyrics 共用編號：回來前已經自己搜尋過，就不要蓋掉那次的結果
  try {
    const r = await api(`/api/songs/${id}/lyrics/candidates`);
    if (!S.song || S.song.id !== id || req !== lsReq || !r.pending || !r.results.length) return;
    LP.lsResults = r.results; LP.lsMsg = "";
    LP.candOpen = true;
    if (!document.activeElement?.closest(".lyr-panel")) LP.tab = "get";   // 正在面板裡打字、調時間：不要把那一頁換掉，提示就好
    toast("找到線上歌詞，在歌詞面板的「換歌詞」選一版使用", 5000);
  } catch {}
}
export async function candKeep() {
  // 先清畫面再送出：回應較晚抵達時已經換歌或又搜尋過，不能再清掉那時的結果
  LP.candOpen = false; LP.lsResults = []; lsReq++;
  try { await api(`/api/songs/${S.song!.id}/lyrics/keep`, { json: {} }); } catch {}
  toast("已略過線上歌詞，之後仍可在「換歌詞」找");
}
export async function searchLyrics(q: string) {
  const req = ++lsReq;   // 自動搜尋還沒回來就自己打字再搜：只套用最後一次
  LP.candOpen = false;   // 換成這次搜尋的結果；背景找到的版本之後還是搜得到
  LP.lsMsg = "搜尋中（原文與簡體各搜一次）…"; LP.lsResults = [];
  const sid = S.song!.id;
  try {
    const r = await api(`/api/songs/${sid}/lyrics/search?q=${encodeURIComponent(q || "")}`);
    if (S.song?.id !== sid || req !== lsReq) return;   // 換歌或又搜了一次：舊的結果不要填回來
    if (!q) LP.lsQ = r.query;
    if (!r.results.length) { LP.lsMsg = `找不到「${r.queries.join("」、「")}」的歌詞，可以改用歌名＋歌手再搜尋。`; return; }
    LP.lsMsg = `找到 ${r.results.length} 筆${lyrState && !lyrState.unreliable && lyrState.auto ? "，依歌名、長度和辨識結果的相似度排序" : "，依歌名和歌曲長度排序"}：`;
    LP.lsResults = r.results;
  } catch (e: any) { if (S.song?.id === sid && req === lsReq) LP.lsMsg = e.message; }
}

/* ------------------------------------------------------------ 跟拍打點 */
let tap: { i: number; n: number; orig: string; ref: string; below?: Undo; saved?: boolean; split?: boolean } | null = null;   // i：打了幾句；n：全部幾句；orig、ref：打第一下之前的歌詞、「貼上正確歌詞」框的字；saved：打點中存過檔（儲存歌詞、±0.1 等）；split：上一下打點之後又另外改過或復原過，下一下要自己算一步復原
// below：打第一下之前最後的復原點，它上面的都是這次打點的
export const tapping = () => !!tap;
// 照演唱順序（一行有好幾個時間的副歌分開打）：打第一下之前全部都還沒打，之後沒有時間的就是還沒打的
function tapLines() {
  const all = orderedLrc(S.lrc);
  return tap?.i ? { done: all.filter(l => l.t != null), rest: all.filter(l => l.t == null) } : { done: [], rest: all };
}
/* 打點中歌詞另外被改（改字、復原）：下一句和打了幾句跟著換 */
function syncTap() {
  if (!tap) return;
  const { done, rest } = tapLines();
  if (tap.i) tap.i = done.length || 1;   // 時間全刪掉了也算打過：不然下一下會把現在的當成打點前的歌詞
  tap.n = done.length + rest.length; LP.tapNext = rest[0]?.text ?? "";
}
export function tapStart() {
  if (tap) return;   // 正在打：重來的話，打到一半的會變成「打點前」的歌詞，結束時也不會問
  if (!orderedLrc(S.lrc).length) return toast("先在「文字／匯出」貼上歌詞，每行一句");
  if (isUpdating()) return toast("正在更新，裝好會自動關閉再開啟：更新完再打點");
  flushLyrics();   // 打字排著的自動儲存先送出：不然打點中途存到的是只打了一半的版本
  tap = shallowReactive({ i: 0, n: 0, orig: S.lrc, ref: LP.ref });
  LP.tapOn = true; syncTap();
  seek(S.loopA ?? 0); if (!S.playing) play();
}
export function tapHit() {
  if (!tap) return;
  drops.clear();
  const t = Math.max(0, cur() - 0.12 * S.speed);
  // 從現在的歌詞接著打：打點中按 ±0.1、拖曳、改字，都不會被下一下蓋回去
  const first = !tap.i;
  if (first) { tap.orig = S.lrc; tap.ref = LP.ref; }   // 第一下才記：沒打就結束不會多一步沒變化的復原
  if (first || tap.split) { pushUndo(); tap.split = false; }   // 連著打的算同一步；中間按過 ±0.1 就分開，復原 ±0.1 之後打的不會連它一起退
  if (first) tap.below = undoStack[undoStack.length - 2];
  const { done, rest } = tapLines(), now = rest.shift();
  if (now) done.push({ t, text: now.text, chars: null });
  tap.i = done.length;
  editLrc(toLrc([...done, ...rest.map(l => ({ t: null, text: l.text, chars: null }))])); setLines(S.lrc);
  if (!rest.length) { stopTap(); saveLyrics(); }
}
export function stopTap() { tap = null; LP.tapOn = false; }
// 打點中整份歌詞被換掉（套用、匯入、切換來源、對齊）：結束打點，不然下一下會用舊歌詞蓋回來；先還原成打點前，復原才不會退到打一半的
function dropTap() { if (tap?.i) untap(tap); stopTap(); }
/* 退回打第一下之前；「貼上正確歌詞」框還跟著歌詞的也一起，不然下次對齊會用打點中改過的字。
   這次打點的復原點全部拿掉（打點中按 ±0.1 也會疊上去），不然之後一直按「復原」會回到打一半的；超過 UNDO_MAX、below 被擠掉的話，剩下的都是這次的 */
function untap(t: NonNullable<typeof tap>) {
  if (refInSync()) LP.ref = t.ref;
  S.lrc = t.orig;
  UNDO.n = undoStack.length = undoStack.indexOf(t.below!) + 1;
}
/* 按「結束打點」：打到一半時問要保留還是還原。還沒打到的句子在打點中沒有時間，不問就停下的話原本的時間會被清掉 */
export function endTap() {
  const t = tap;
  stopTap();
  if (!t?.i) return;   // 還沒打：歌詞沒有被打點改過
  // 還原要再按一次確定：在對話框按 Esc 等於「取消」，連按也不會把打好的時間丟掉
  if (confirm(`已經打了 ${t.i}／${t.n} 句。要保留打好的時間嗎？\n按「取消」會還原成打點前的歌詞。`)
      || !confirm(`剛才打的 ${t.i} 句會不見。確定還原成打點前的歌詞？`)) return saveLyrics();
  untap(t); setLines(t.orig); renderTiming(); S.dirty = true;
  if (t.saved) saveLyricsSoon();   // 伺服器留著打一半的：存回打點前的（沒存過就不存，免得來源變成「手動編輯」）
  toast("已還原成打點前的歌詞", 2000);
}

/* ------------------------------------------------------------ 對齊歌詞 */
export const usd = (v: number | null | undefined) => v == null ? "—" : "US$" + (v < 0.01 ? v.toFixed(4) : v.toFixed(2));
export const num = (v: number) => (v || 0).toLocaleString("en-US");
export const usageLine = (u: any) => u ? `這次用了 ${num(u.input_tokens + u.output_tokens)} tokens（輸入 ${num(u.input_tokens)}、輸出 ${num(u.output_tokens)}），約 ${usd(u.cost_usd)}` : "";
/* 2.4.2：對齊歌詞。本機對齊：逐字對到歌聲（免費）；Claude 對齊：Claude 判斷每句對到哪一段，秒數由程式對準歌聲 */
// 2.4.3（上游 dfa9eeb）：旋律區中間跳出提示，幾秒後自己消失
let noticeT: number[] = [];
function clearNotice() { noticeT.forEach(t => clearTimeout(t)); LP.notice = ""; LP.noticeFade = false; }
function rollNotice(text: string, ms = 3000) {
  clearNotice(); LP.notice = text;
  noticeT = [window.setTimeout(() => (LP.noticeFade = true), ms), window.setTimeout(clearNotice, ms + 400)];
}
// own：自己按的對齊，不是自動對齊：復原時存成手動編輯，伺服器會把對齊結果留著，還能「改用對齊結果」。sent：送去對齊的文字
function afterAlign(lrc: string, msg: string, own = true, sent = "") {
  const same = LP.ref.trim() === sent;   // 要在 dropTap 之前比：它會把框裡的字退回打點前
  dropTap(); pushUndo(true, undefined, own);
  // fork：不再存一次（上游會存）：伺服器已經存好，沒有逐字時間的句子 setLines 會分配。再存的話來源變成「手動編輯」，也可能蓋掉別的視窗剛改的
  S.lrc = lrc; setLines(lrc);
  if (sent && same) LP.ref = refFromLrc(S.lrc);   // fork：對齊後空白、方括號會不一樣：換成同一份，之後改字框裡才會跟著改
  LP.alignDone = true;   // 面板在結果旁邊放「逐字微調」按鈕
  LP.alignState = msg;   // 顯示方式維持使用者原本的設定（上游 384a4f5：不再自動改成「字在旋律上」）
  rollNotice("自動對齊完成");
}
const notSwapped = (why = "等待期間歌詞改過") => `對齊完成，但${why}，沒有換上；要換的話按「改用對齊結果」`;
const pct = (r: number | null | undefined) => r == null ? "" : `，對到 ${Math.round(r * 100)}% 的字`;
export async function align() {
  const text = LP.ref.trim();
  if (!text) return toast("先貼上正確的歌詞");
  if (lostAlign()) return toast(`${lostAlign()}，再對齊`, 5000);
  if (isUpdating()) return toast("正在更新，裝好會自動關閉再開啟：更新完再對齊");
  const sid = S.song!.id, title = S.song!.title || sid, here = songHere();
  const thinking = "Claude 逐字比對中（會仔細想，約 1～3 分鐘）…", t0 = Date.now(), drop: Drop = {};
  LP.alignBusy = true; LP.alignDone = false; LP.alignState = thinking; JOBS.paying++;
  const tick = window.setInterval(() => {   // 換歌後不把秒數寫進別首的面板
    if (here()) LP.alignState = `${thinking} ${Math.round((Date.now() - t0) / 1000)} 秒`;
  }, 1000);
  try {
    if (!(await flushFor(sid, drop))) { LP.alignState = ""; return; }
    const lrc = S.lrc, r = await askServer(sid, lrc, "claude/align", { text }, "對齊");
    if (!r) { LP.alignState = ""; return; }
    // path：歌曲庫裡沒有地方存（歌刪掉了、換了歌曲庫、檔案寫不進去），付費的結果改存在下載資料夾
    const lost = r.path != null && `對齊完成，但${r.why}，沒有換上；${r.path ? `結果存在 ${r.path}，可以用「匯入歌詞檔」換上` : "結果沒有存到，請按「換歌詞」裡的「複製對齊結果」"}`;
    if (r.path === "") LP.lost = r.lrc;
    if (!here()) {   // 伺服器已存進原來那首，不要套到新歌、別的歌曲庫裡同 ID 的歌
      LP.alignState = "";
      return toast(`「${title}」${lost || (r.saved === false ? notSwapped(r.why || undefined) + "（在那首的「換歌詞」）" : "對齊完成，已儲存")}`, lost ? 15000 : 5000);
    }
    if (r.saved === false) { LP.alignState = lost || notSwapped(r.why || undefined); reloadLyrState().catch(() => {}); }
    else if (!takeFresh(sid, lrc, r.lrc, "對齊", drop)) LP.alignState = notSwapped();   // 存回剛改的時，伺服器會把對齊結果留著
    else {
      afterAlign(r.lrc, `對齊完成，已儲存${pct(r.ratio)}。${r.note ? r.note + " " : ""}可以打開「調整歌詞」微調`, true, text);
      reloadLyrState().catch(() => {});
    }
    LP.alignCost = usageLine(r.usage); pollJobs();
  } catch (e: any) {
    if (here()) LP.alignState = e.message;
    else toast(`「${title}」對齊失敗：${e.message}`);   // 等待期間換了歌：不寫進別首的面板
  }
  finally { clearInterval(tick); LP.alignBusy = false; JOBS.paying--; drops.delete(drop); }
}
export async function copyLost() {
  const text = LP.lost;
  try { await navigator.clipboard.writeText(text); if (LP.lost === text) LP.lost = ""; toast("已複製。貼到記事本存成 .lrc 檔，就可以用「匯入歌詞檔」換上", 10000); }
  catch { toast("沒有複製成功，請再按一次"); }
}
const alignMsg = (m: any) => m.align_method === "mms"
  ? `對齊完成，已儲存。${m.align_check == null ? "有幾句沒把握，但需檢查清單沒有存到；再按一次本機對齊就會有"
    : m.align_check ? `有 ${m.align_check} 句沒把握：打開「逐字微調」按 N 一句一句檢查` : "每句都有把握"}`
  : `對齊完成，已儲存${pct(m.align_ratio)}。可以打開「調整歌詞」微調`;
const alignShown = new Set<string>();   // 已經換上（或不用換）的對齊工作
const ownAlign = new Map<string, string>();   // 這個視窗套用、匯入時排的對齊 → 先套上的粗略歌詞
/* fork：對齊做完，把伺服器上的結果換到畫面，不然留著舊的時間，之後一存就蓋掉對齊結果。
   歌詞動過就不換；現在不能換（打點中、正在換別版、正在拖字或改時間、逐字微調或別的對齊還沒完、還沒存完、連線失敗）就等下一次輪詢（pollJobs 每次都會叫） */
export async function showAligned(job: string) {
  const sid = S.song!.id, same = songHere(), old = S.lrc;
  const here = () => same() && S.lrc === old && !tap && !replacing && unsavedLyrics(sid) === undefined && !LYR_SAVING.has(sid) && !LP.alignBusy && !FT.open
    && !rollEditing() && !typingTime();
  if (alignShown.has(job) || !here() || old !== (ownAlign.get(job) ?? lyrState?.lrc)) return;
  alignShown.add(job);
  try {
    const m = await api(`/api/songs/${sid}`), lyr = await api(`/api/songs/${sid}/lyrics`);
    if (!here()) { alignShown.delete(job); return; }
    if (lyr.lrc === old) return;
    const sync = refInSync();
    S.autoLrc = lyr.auto; applyLyrState(lyr);
    afterAlign(lyr.lrc, alignMsg(m), false);
    if (sync) LP.ref = refFromLrc(lyr.lrc);   // 「貼上正確歌詞」還是開歌時帶入的：跟著換；自己貼的不動。要等 afterAlign 記完復原點
    LP.flTime = fmt(S.lines[0]?.t ?? 0, 2);   // 游標停在第一句時間（沒有在改）時 syncFirstLine 不會更新
    if (!ownAlign.has(job)) clearUndo();   // 別處排的，同 useLyrics：復原點可能是另一份歌詞，退回去會蓋掉線上歌詞那一份
  } catch (e) { alignShown.delete(job); console.error(e); }
}
/* fork：套用沒有時間的歌詞後，伺服器自動逐字對齊（lrc 是先套上的粗略時間）：面板顯示進度，做完換上。
   伺服器也會比對，歌詞改過或歌詞和歌聲對不上時不寫入 */
let following = "";   // 最近排的那一個：同一份歌詞再套用一次時，舊的不再顯示
async function followAutoAlign(job: string, lrc: string) {
  const onSong = songHere();
  const same = () => following === job && onSong() && S.lrc === lrc;
  const here = () => same() && !tap && !LP.alignBusy;   // 使用者自己又按了對齊：狀態列讓給那一個
  let shown = "";
  ownAlign.set(job, lrc);
  following = job;
  try {
    pollJobs();
    const j = await waitJob(job, j => {
      if (!same()) throw new Error("不用再等");   // 換了歌、改過歌詞：不再一直問；之後又對得上時由 pollJobs 換上
      if (here()) LP.alignState = shown = j.step || "自動對齊中…";
    });
    if (j.skipped) { if (here()) LP.alignState = `沒有換上自動對齊的時間：${j.step}`; }
    else if (onSong()) await showAligned(job);
  } catch (e: any) { if (here()) LP.alignState = e.cancelled ? "已取消自動對齊，時間只是粗略分配" : e.message; }
  finally {
    if (shown && LP.alignState === shown) {   // 等待期間改過歌詞、換了歌：不留著「對齊中」
      const edited = following === job && onSong() && S.lrc !== lrc && !alignShown.has(job);
      LP.alignState = edited ? "歌詞改過了，不會換上自動對齊的時間；需要時按「本機對齊」" : "";
    }
  }
}
export async function alignLocal() {
  const text = LP.ref.trim();
  if (!text) return toast("先貼上正確的歌詞");
  const sid = S.song!.id, here = songHere(), drop: Drop = {};   // 每次等待後都要還是同一首、同一個歌曲庫，才套用、自動存檔
  LP.alignBusy = true; LP.alignDone = false; LP.alignState = "本機對齊中…";
  try {
    if (!(await flushFor(sid, drop))) { LP.alignState = ""; return; }
    const lrc = S.lrc, r = await askServer(sid, lrc, "align/local", { text }, "對齊");
    if (!r) { LP.alignState = ""; return; }
    const { job } = r;
    pollJobs();
    const j = await waitJob(job, j => { if (here()) LP.alignState = j.step || "本機對齊中…"; });
    if (!here()) return;
    const lyr = await reloadLyrState();
    if (!lyr || !here()) return;
    if (j.skipped) { LP.alignState = notSwapped(); return; }
    const m = await api(`/api/songs/${sid}`);
    if (!here()) return;
    alignShown.add(job);
    // 剛換上就又有人存過、換成別份：讀到的不是對齊的結果。畫面不換，之後這個視窗要存時會問
    if (lyr.source !== "aligned") { LP.alignState = lyr.aligned ? notSwapped() : "對齊完成，但歌詞又改過了，畫面沒有換"; return; }
    if (!takeFresh(sid, lrc, lyr.lrc || S.lrc, "對齊", drop)) { LP.alignState = notSwapped(); return; }
    afterAlign(lyr.lrc || S.lrc, alignMsg(m), true, text);
    LP.alignCost = "";
  } catch (e: any) { if (here()) LP.alignState = e.cancelled ? "已取消" : e.message; }
  finally { LP.alignBusy = false; drops.delete(drop); }
}

/* 匯出歌詞：存到「下載\雷虎練唱台」 */
export async function exportLyrics() {
  try {
    const r = await api(`/api/songs/${S.song!.id}/lyrics/export`, { json: { fmt: LP.expFmt, lrc: S.lrc } });
    LP.expPath = r.path; LP.expMsg = `已存到 ${r.path}`;
  } catch (e: any) { LP.expMsg = e.message; LP.expPath = ""; }
}
export const revealExport = () => LP.expPath && api("/api/reveal", { json: { path: LP.expPath } }).catch(e => toast(e.message));

/* ------------------------------------------------------------ 逐句調整的獨立視窗（1.6.5）
   歌詞和播放時間經由伺服器送給 /timing，那邊按的按鈕變成指令送回來 */
const TP = { owner: "", seq: -1, polling: false, lines: "", sent: null as null | { t: number; playing: boolean; rate: number; at: number }, last: 0, busy: false, idle: 0 };
export async function openTimingPopup() {
  if (!S.song) return;
  TP.owner ||= Math.random().toString(36).slice(2, 12).replace(/[^a-z0-9]/g, "x").padEnd(6, "x");
  TP.lines = ""; TP.sent = null; TP.idle = 0;   // 剛關掉又重開：還在跑的輪詢從頭數，不會把新視窗當成已關掉
  if (!TP.polling) tpPoll();
  // 桌面版：用練唱台自己的視窗開；瀏覽器（直播分享用視窗等）：開一個小視窗
  let ok = false;
  const pw = (window as any).pywebview;
  try { if (pw?.api?.open_timing) ok = await pw.api.open_timing(TP.owner); } catch (e) { console.error(e); }
  if (!ok) {
    // fork（2.4.2 實測）：開在按下按鈕的這個視窗右側裡面（有好幾個練唱台視窗時照按的那一個），不是瀏覽器預設的位置
    const left = Math.max(window.screenX, window.screenX + window.outerWidth - 560 - 24), top = window.screenY + 80;
    const w = window.open(`/timing?owner=${TP.owner}`, "liantai-timing", `popup=yes,width=560,height=860,left=${left},top=${top}`);
    if (!w) return toast("視窗被瀏覽器擋下來了，請允許這個網站開啟彈出式視窗");
    try { w.focus(); } catch {}
  }
  toast("已開啟逐句調整視窗，可以拉到旁邊、調整大小", 3500);
}
async function tpPoll() {
  TP.polling = true;
  while (TP.owner) {
    try {
      const r = await fetch(`/api/timing/cmds?owner=${TP.owner}&after=${TP.seq}`).then(x => { if (!x.ok) throw new Error(`${x.status}`); return x.json(); });   // 錯誤回應沒有 seq：照用的話之後每次都送出 after=undefined
      TP.seq = r.seq;
      for (const c of r.cmds) { try { tpApply(c); } catch (e) { console.error(e); } }
      if (r.alive || r.cmds.length) TP.idle = 0; else if (++TP.idle > 4) { TP.owner = ""; break; }   // 視窗關掉後（伺服器 40 秒沒看到它才回 alive:false，每次最多等 20 秒）約一分半鐘停止，tpSync 也跟著停（fork）
    } catch { await new Promise(res => setTimeout(res, 2000)); }
  }
  TP.polling = false;
}
function tpNow(c: any) {   // 按下按鈕那一刻的播放位置（扣掉傳送的時間）
  const lag = S.playing ? Math.max(0, (Date.now() - (c.at || Date.now())) / 1000) * S.speed : 0;
  return Math.max(0, cur() - lag - 0.08 * S.speed);
}
function tpApply(c: any) {
  if (c.a === "toggle") return S.playing || S.wantPlay ? pause() : play();
  if (c.a === "seekrel") return seek(cur() + (+c.d || 0));
  const l = S.lines[c.i];
  if (!l || l.text !== c.text) { TP.lines = ""; return toast("歌詞剛剛有變動，調整視窗已更新，請再按一次"); }
  if (c.a === "play") { seek(Math.max(0, l.t - 1)); if (!S.playing) play(); return; }
  if (c.a === "now") c.from ? shiftFrom(c.i, tpNow(c)) : shiftLine(l, tpNow(c));
  else if (c.a === "nudge") c.from ? shiftFrom(c.i, l.t + (+c.d || 0)) : shiftLine(l, l.t + (+c.d || 0));
  else return;
  setTimeout(tpSync, 30);   // 馬上把新的時間送回調整視窗
}
setInterval(tpSync, 500);   // 練唱視窗被蓋住、畫面暫停更新時也持續同步
export function tpSync() {
  if (!TP.owner || TP.busy) return;
  const now = performance.now();
  const body: Record<string, any> = { owner: TP.owner };
  const active = practiceShown() && S.song;
  const title = active ? (S.song!.title || "") : "", key = JSON.stringify([title, active ? S.lines.map(l => [l.t, l.text]) : []]);
  if (key !== TP.lines) { [body.title, body.lines] = JSON.parse(key); TP.lines = key; }   // 沒有歌詞的歌也要送歌名
  const t = active ? cur() : 0, playing = !!(active && S.playing), rate = S.speed || 1;
  const p = TP.sent;
  const drift = p ? Math.abs(t - (p.t + (p.playing ? (Date.now() - p.at) / 1000 * p.rate : 0))) : 1;
  if (!body.lines && p && p.playing === playing && p.rate === rate && drift < 0.15 && now - TP.last < 5000) return;
  Object.assign(body, { t, playing, rate, at: Date.now() });
  TP.sent = { t, playing, rate, at: body.at }; TP.last = now; TP.busy = true;
  fetch("/api/timing/state", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout?.(5000) })   // fork（F14）：卡住的請求不能讓 busy 永遠不清；沒有 timeout 的舊瀏覽器不設
    .catch(() => { TP.lines = ""; }).finally(() => { TP.busy = false; });
}

