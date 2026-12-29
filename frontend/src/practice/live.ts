// 移植自 static/app.js 的「直播模式（精簡版面）」段：
// 左邊歌曲清單（搜尋、分類、抽歌），右邊大字歌詞＋播放列＋原曲／卡拉OK、音量、歌詞即時調整。
// 只是同一個畫面換版面，所有功能（KEY、背景處理、直播歌詞）照常運作
import { nextTick, reactive, watch } from "vue";
import { api, toast, toastState } from "../lib/api";
import { togglePauseAll } from "../lib/jobs";
import { LIB, libGen, libReady, songMatches } from "../lib/library";
import { app } from "../lib/state";
import { store } from "../lib/store";
import { clamp } from "../lib/util";
import { applyPreset, audioSettled, changeVariant, fitLyrNow, openSong, pause, play, resetLyrNodes, S } from "./engine";
import { endTap, liveAdjust, LP, searchLyrics } from "./lyricsPanel";

export const LIVE = reactive({
  queue: [] as string[],   // 待唱清單的歌曲編號（伺服器那份，loadQueue 同步）
  from: store.get("liveFrom", true),   // 直播列的「後面的句子一起移動」（記住，免得每次開都回到勾起來）
  flag: false,        // 這首標了「歌詞待修」
  lsDlg: false,       // 線上歌詞搜尋對話框
});
let prefetched: string | null = null;
let unloaded: string | null = null;   // 按「下一首」時音訊載入失敗、還留在待唱清單裡的那首

/* 版面：body.live 套用原版 CSS；直播模式下歌曲庫和練唱畫面一起顯示（App.vue 依 app.live 決定）
   App.vue 啟動時呼叫：模組之間互相 import，模組載入當下 S、LIB 可能還沒建立 */
export function initLive() {
  watch(() => app.live, on => {
    document.body.classList.toggle("live", on);
    resetLyrNodes();
    setTimeout(fitLyrNow, 50);
  }, { immediate: true });
  watch(() => LIVE.from, v => store.set("liveFrom", v));
  watch(() => S.bufs, b => {   // 之後重試（按播放、換 KEY）載入成功：從清單拿掉，不然唱完會再載入同一首
    if (S.song?.id !== unloaded) unloaded = null;
    else if (unloaded && b.inst) { queueRemove(unloaded); unloaded = null; }
  });
  loadQueue(); setInterval(loadQueue, 3000);
}
export function setLive(on: boolean) {
  if (on) endTap();   // 直播模式看不到打點，空白鍵卻還會改歌詞時間
  app.live = on; store.set("liveMode", on);
  if (!on) app.view = S.song ? "practice" : "lib";
  else if (app.view === "about") app.view = "lib";
  S.dirty = true;
}

/* 歌詞微調列的「換歌詞」：把歌詞面板的「換歌詞」分頁暫時搬進對話框，關掉再搬回去（功能完全一樣） */
export function openLsDlg() {
  if (!S.song) return toast("還沒選歌");
  LIVE.lsDlg = true;
  // 搜尋框用 CSS 排到最前面，瀏覽器會把焦點給 DOM 裡第一個的「貼上正確歌詞」
  nextTick(() => document.getElementById("ls-q")?.focus());
  if (!LP.lsResults.length) searchLyrics("");
}

/* 歌詞待修標記：直播中發現不準，按一下先標起來；歌曲庫多一個「歌詞待修」分類可以篩出來 */
export function syncFlagBtns() { LIVE.flag = !!(S.song && S.song.lyrics_flag); }
export async function toggleLyricsFlag() {
  if (!S.song) return toast("還沒選歌");
  const song = S.song, on = !song.lyrics_flag;
  try {
    await api(`/api/songs/${song.id}`, { method: "PATCH", json: { lyrics_flag: on } });
    song.lyrics_flag = on;   // 回應前已換歌：只改原來那首，不標到新歌
    const s = LIB.songs.find(x => x.id === song.id); if (s) s.lyrics_flag = on;
    if (S.song?.id === song.id) syncFlagBtns();
    toast(on ? "已標記「歌詞待修」，下播後在歌曲庫的「歌詞待修」分類找得到" : "已取消歌詞待修標記", 3000);
  } catch (e: any) { toast(e.message); }
}

/* 直播模式的操作（畫面按鈕和 Ctrl+Alt 全域快捷鍵共用） */
export function liveAction(act: string) {
  if (act === "next-song") return queueNext();
  if (act === "pause-all") return togglePauseAll();
  if (!S.song) return toast("還沒選歌");
  if (act === "play") return S.playing || S.wantPlay ? pause() : play();
  if (act === "now") return liveAdjust("cur", null, LIVE.from);
  if (act === "next-line") return liveAdjust("next", null, LIVE.from);
  if (act === "prev-line") return liveAdjust("prev", null, LIVE.from);
  if (act === "flag") return toggleLyricsFlag();
  if (act === "minus") return liveAdjust("cur", -0.1, LIVE.from);
  if (act === "plus") return liveAdjust("cur", 0.1, LIVE.from);
  if (act === "mode") {
    const k = (S.vol.lead ?? 1) >= 0.5 ? "karaoke" : "orig";
    applyPreset(k);
    return toast(k === "karaoke" ? "卡拉OK（關掉原唱）" : "原曲", 1500);
  }
  if (act === "key-up" || act === "key-down") {
    const v = clamp(S.key + (act === "key-up" ? 1 : -1), -6, 6);
    if (v === S.key) return;
    changeVariant(v, S.speed);
    return toast(`KEY ${v > 0 ? "+" : ""}${v}`, 1500);
  }
}
// 桌面版的全域快捷鍵（hotkeys.py）呼叫這個
(window as any).liveHotkey = (act: string) => { try { liveAction(act); } catch (e) { console.error(e); } };

/* 待唱清單：fork 改存在伺服器（/api/ui-prefs 的 liveQueue），同一台電腦的每個視窗（例如直播分享用視窗）看到同一份，每 3 秒同步。
   已經刪掉的歌留在清單裡但不顯示、不會載入 */
const songById = (id: string) => LIB.songs.find(s => s.id === id);
export const queueSongs = () => LIVE.queue.map(id => songById(id)).filter(Boolean) as typeof LIB.songs;
const serverQueue = async (): Promise<string[]> => { const q = (await api("/api/ui-prefs")).liveQueue; return Array.isArray(q) ? q : []; };
let opSeq = 0, pending = 0, migrating = false, chain: Promise<unknown> = Promise.resolve();
// 每次改都先讀伺服器最新的清單再改、存整份；同一個視窗的修改（和「下一首」選歌）排隊一個一個做。fn 回傳 null＝只讀不改
// shortcut: 兩個視窗在同一瞬間改，後存的會蓋掉先存的；要完全避免得讓伺服器提供「加一首」這類操作（會多出路由）
function queueOp(fn: (q: string[]) => string[] | null) {
  pending++;
  const run = chain.then(async () => {
    try {
      const cur = await serverQueue(), q = fn(cur);
      if (q) await api("/api/ui-prefs", { json: { liveQueue: q } });
      LIVE.queue = q ?? cur; return true;
    } catch (e: any) { toast(e.message); return false; }
    finally { pending--; opSeq++; }   // 改的途中開始的同步讀到的是舊清單：作廢
  });
  chain = run;
  return run;
}
export async function loadQueue() {
  // 第一次：這個視窗以前存在瀏覽器裡的清單併上去（存成功才算做過；舊版前端的清單照舊留著）
  if (!store.get("liveQueueMoved", false)) {
    const old = store.get<string[]>("liveQueue", []).filter(id => /^[a-z0-9]{6,16}$/.test(id));
    if (!old.length) store.set("liveQueueMoved", true);
    else if (!migrating) {
      migrating = true;
      // 沒存成功的話下次開視窗再試（不每 3 秒重試、一直跳錯誤）
      queueOp(q => [...q, ...old.filter(id => !q.includes(id))]).then(ok => { if (ok) store.set("liveQueueMoved", true); });
    }
  }
  if (pending) return;   // 這個視窗正在改：改完的結果就是最新的
  const seq = opSeq;
  try {
    const ids = await serverQueue();
    if (seq === opSeq && !pending && ids.join() !== LIVE.queue.join()) LIVE.queue = ids;
  } catch {}   // 下一輪再試
}
function moveTo(q: string[], id: string, to: number) {   // to：移動前的位置（0＝最前面）
  if (!q.includes(id)) return q;
  const r = q.filter(x => x !== id);
  r.splice(clamp(to, 0, r.length), 0, id);
  return r;
}
export async function queueAdd(id: string) {
  let dup = false;   // 用最新的清單判斷（這個視窗剛按的移除可能還沒存完）
  if (await queueOp(q => (q.includes(id) ? ((dup = true), null) : [...q, id])))
    toast(dup ? "已經在待唱清單裡了" : `已加入待唱清單（第 ${queueSongs().findIndex(s => s.id === id) + 1} 首）`, 1500);
}
export const queueRemove = (id: string) => queueOp(q => q.filter(x => x !== id));
export const queueMove = (id: string, to: number) => queueOp(q => moveTo(q, id, to));
// 跟畫面上的前一首／後一首換位置（清單裡可能夾著已刪掉的歌，位置要換算）
export const queueStep = (id: string, dir: -1 | 1) => queueOp(q => {
  const vis = q.filter(x => songById(x)), k = vis.indexOf(id), other = vis[k + dir];
  return k < 0 || !other ? q : moveTo(q, id, q.indexOf(other));
});
export function queueClear() { if (LIVE.queue.length) queueOp(() => []); }   // 確認在按鈕上（LibView 的 lq-clear）
let nextBusy = false;   // 連按兩次「下一首」：第二次不再開同一首
export async function queueNext() {
  if (nextBusy) return;
  nextBusy = true;
  try { await queueNextOnce(); } finally { nextBusy = false; }
}
async function queueNextOnce() {
  // 排在這個視窗的修改後面，用伺服器上最新的清單選歌：另一個視窗剛改過順序或已經載入過的，這裡可能還沒同步到
  let id = undefined as string | undefined;   // 在 queueOp 的回呼裡設
  unloaded = null;   // 這次載入成功由下面拿掉
  if (!(await queueOp(q => ((id = q.find(x => songById(x))), null)))) return;
  if (!id) return toast(libReady() ? "待唱清單是空的" : "還沒讀到歌曲清單");
  pause();
  try { await openSong(id); }
  catch (e: any) { return toast("載入失敗，這首還留在待唱清單：" + e.message, 4000); }
  await audioSettled();   // 載入途中換了 KEY／速度：等新的那次載完再判斷
  if (S.song?.id !== id) return;   // 載入途中改開了別首：這首留在清單裡
  // 音訊載入失敗（loadAudio 不丟例外，失敗時清掉分軌、在畫面上顯示原因）：留在清單裡
  if (!S.bufs.inst) { unloaded = id; return toast("載入失敗，這首還留在待唱清單：" + (S.loadingText || "讀不到分軌"), 4000); }
  // 載入成功才從清單拿掉
  if (!(await queueRemove(id))) return toast("已經載入，但沒能從待唱清單拿掉，下次按「下一首」會再載入這首", 5000);
  if (S.song && S.song.id === id) toast(`已載入：${S.song.title}，按播放開始`, 3000);
}
/* 快唱完時先在背景準備下一首的 KEY 版本，切歌不用等轉換 */
function songKeyFor(s: Record<string, any>) {
  const saved = store.get<Record<string, any>>(`song:${s.id}`, {});
  const useDefault = s.key_set_at && !(saved.at > s.key_set_at * 1000);
  return { key: clamp((useDefault ? s.key : saved.key) || 0, -6, 6), speed: useDefault ? 1 : saved.speed || 1 };
}
export function queuePrefetch(t: number) {
  if (!app.live || !S.dur || S.dur - t > 45) return;   // 每一格畫面都會呼叫：先判斷便宜的
  const id = queueSongs()[0]?.id;
  if (!id || prefetched === id) return;
  prefetched = id;
  const s = songById(id); if (!s) return;
  api(`/api/songs/${id}/variant`, { json: songKeyFor(s) }).catch(() => {});
}
export function queueAtEnd() {   // 一首唱完：自動載入清單的下一首（不自動播放）
  if (!app.live || !queueSongs().length) return;
  const id = S.song?.id;   // 這 1.5 秒內關了直播模式或自己開了別首：不要再換歌
  setTimeout(() => { if (app.live && !S.playing && S.song?.id === id) queueNext(); }, 1500);
}

/* 抽歌：從目前分類／搜尋結果裡、處理好（有旋律）的歌隨機抽一首，轉一下名字再進練唱 */
let drawLast: string | null = null;
export const DRAW = reactive({ busy: false });
export function drawSong() {
  if (DRAW.busy) return;
  let pool = LIB.songs.filter(s => songMatches(s) && (s.steps || {}).pitch);
  if (!pool.length) return toast(LIB.q || LIB.cur !== "__all__" ? "目前顯示的歌裡沒有處理好的歌可以抽" : "歌曲庫裡還沒有處理好的歌");
  if (pool.length > 1) pool = pool.filter(s => s.id !== drawLast);   // 不連續抽到同一首
  const pick = pool[Math.floor(Math.random() * pool.length)];
  const name = (s: Record<string, any>) => s.title + (s.artist ? ` － ${s.artist}` : "");
  DRAW.busy = true;
  const gen = libGen;
  let n = 0;
  const spin = () => {   // 越轉越慢，最後停在抽到的歌
    if (gen !== libGen) return void (DRAW.busy = false);   // 轉的時候改用了別的歌曲庫：同編號的不一定是同一首
    if (n < 14 && pool.length > 1) {
      toast("抽歌中… " + name(pool[Math.floor(Math.random() * pool.length)]), 60000);
      setTimeout(spin, 40 + n++ * 12);
      return;
    }
    toast("抽到：" + name(pick), 60000);
    drawLast = pick.id;
    setTimeout(() => {
      DRAW.busy = false;
      if (gen !== libGen) return;
      toast(toastState.msg, 2500);
      openSong(pick.id).catch(e => toast(e.message));   // fork（F15）
    }, 700);
  };
  spin();
}
