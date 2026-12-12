// 移植自 static/app.js 的「直播模式（精簡版面）」段：
// 左邊歌曲清單（搜尋、分類、抽歌），右邊大字歌詞＋播放列＋原曲／卡拉OK、音量、歌詞即時調整。
// 只是同一個畫面換版面，所有功能（KEY、背景處理、直播歌詞）照常運作
import { reactive, watch } from "vue";
import { api, toast, toastState } from "../lib/api";
import { togglePauseAll } from "../lib/jobs";
import { LIB, songMatches } from "../lib/library";
import { app } from "../lib/state";
import { store } from "../lib/store";
import { clamp } from "../lib/util";
import { applyPreset, changeVariant, fitLyrNow, openSong, pause, play, resetLyrNodes, S } from "./engine";
import { liveAdjust, LP, searchLyrics } from "./lyricsPanel";

export const LIVE = reactive({
  queue: store.get<string[]>("liveQueue", []),
  from: store.get("liveFrom", true),   // 直播列的「後面的句子一起移動」（記住，免得每次開都回到勾起來）
  flag: false,        // 這首標了「歌詞待修」
  lsDlg: false,       // 線上歌詞搜尋對話框
});
let prefetched: string | null = null;

/* 版面：body.live 套用原版 CSS；直播模式下歌曲庫和練唱畫面一起顯示（App.vue 依 app.live 決定）
   App.vue 啟動時呼叫：模組之間互相 import，模組載入當下 S、LIB 可能還沒建立 */
export function initLive() {
  watch(() => app.live, on => {
    document.body.classList.toggle("live", on);
    resetLyrNodes();
    setTimeout(fitLyrNow, 50);
  }, { immediate: true });
  watch(() => LIVE.from, v => store.set("liveFrom", v));
  // 清單裡已經被刪掉的歌拿掉（歌曲庫還沒載入時先不動）
  watch(() => LIB.songs, list => { if (list.length) LIVE.queue = LIVE.queue.filter(id => songById(id)); });
}
export function setLive(on: boolean) {
  app.live = on; store.set("liveMode", on);
  if (!on) app.view = S.song ? "practice" : "lib";
  else if (app.view === "about") app.view = "lib";
  S.dirty = true;
}

/* 直播模式的線上歌詞搜尋：把「歌詞」面板裡的搜尋區暫時搬進對話框，關掉再搬回去（功能完全一樣） */
export function openLsDlg() {
  if (!S.song) return toast("還沒選歌");
  LIVE.lsDlg = true; LP.lsOpen = true;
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

/* 待唱清單：存在這台電腦的瀏覽器資料裡 */
const songById = (id: string) => LIB.songs.find(s => s.id === id);
function saveQueue() { store.set("liveQueue", LIVE.queue); }
export const queueSongs = () => LIVE.queue.map(id => songById(id)).filter(Boolean) as typeof LIB.songs;
export function queueAdd(id: string) {
  if (LIVE.queue.includes(id)) return toast("已經在待唱清單裡了", 1500);
  LIVE.queue.push(id); saveQueue();
  toast(`已加入待唱清單（第 ${LIVE.queue.length} 首）`, 1500);
}
export function queueRemove(i: number) { LIVE.queue.splice(i, 1); saveQueue(); }
export function queueClear() { if (LIVE.queue.length && confirm("清空待唱清單？")) { LIVE.queue = []; saveQueue(); } }
export async function queueNext() {
  const id = LIVE.queue[0];
  if (!id) return toast("待唱清單是空的");
  pause();
  try { await openSong(id); }
  catch (e: any) { return toast("載入失敗，這首還留在待唱清單：" + e.message, 4000); }
  LIVE.queue = LIVE.queue.filter(x => x !== id);   // 載入成功才從清單拿掉
  saveQueue();
  if (S.song && S.song.id === id) toast(`已載入：${S.song.title}，按播放開始`, 3000);
}
/* 快唱完時先在背景準備下一首的 KEY 版本，切歌不用等轉換 */
function songKeyFor(s: Record<string, any>) {
  const saved = store.get<Record<string, any>>(`song:${s.id}`, {});
  const useDefault = s.key_set_at && !(saved.at > s.key_set_at * 1000);
  return { key: clamp((useDefault ? s.key : saved.key) || 0, -6, 6), speed: useDefault ? 1 : saved.speed || 1 };
}
export function queuePrefetch(t: number) {
  const id = LIVE.queue[0];
  if (!app.live || !id || prefetched === id || !S.dur || S.dur - t > 45) return;
  prefetched = id;
  const s = songById(id); if (!s) return;
  api(`/api/songs/${id}/variant`, { json: songKeyFor(s) }).catch(() => {});
}
export function queueAtEnd() {   // 一首唱完：自動載入清單的下一首（不自動播放）
  if (!app.live || !LIVE.queue.length) return;
  setTimeout(() => { if (!S.playing) queueNext(); }, 1500);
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
  let n = 0;
  const spin = () => {   // 越轉越慢，最後停在抽到的歌
    if (n < 14 && pool.length > 1) {
      toast("抽歌中… " + name(pool[Math.floor(Math.random() * pool.length)]), 60000);
      setTimeout(spin, 40 + n++ * 12);
      return;
    }
    toast("抽到：" + name(pick), 60000);
    drawLast = pick.id;
    setTimeout(() => {
      DRAW.busy = false;
      toast(toastState.msg, 2500);
      openSong(pick.id).catch(e => toast(e.message));   // fork（F15）
    }, 700);
  };
  spin();
}
