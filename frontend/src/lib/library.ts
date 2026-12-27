// 移植自 static/app.js 的「歌曲庫」段：分類、搜尋、排序、搜尋結果排列
import { reactive } from "vue";
import { api, toast, toastAlso } from "./api";
import { JOBS, pollJobs } from "./jobs";
import { app, DELETING, type Song } from "./state";
import { store } from "./store";
import { S } from "../practice/engine";
import { syncGroupBtn } from "../practice/lyricsPanel";
import { dropTakesOf } from "../practice/mic";

export type Item = Song | { head: string };

// fork（Codex 審查）：這個視窗接用過幾次別的歌曲庫。等回應或等錄音上傳時變了就不套用、不傳：同編號的不一定是同一首
// shortcut: 只認這個視窗做的接用，別的分頁接用時擋不到；要擋得讓伺服器回傳歌曲庫世代、上傳時一起送
export let libGen = 0;
/** 改用別的歌曲庫了。舊的清單、勾選、搜尋結果馬上清掉：新的讀不到時還留著的話，按「刪除」會刪到新歌曲庫裡同 ID 的歌 */
export function bumpLibGen() {
  libGen++;
  clearTimeout(searchTimer); searchSeq++;   // 等著送、還沒回來的搜尋也作廢
  Object.assign(LIB, { songs: [], cats: [], pick: null, hits: null, similar: [], kind: {}, snip: {}, rank: new Map(), missing: false, load: "loading" });
}

export const LIB = reactive({
  songs: [] as Song[],
  load: "loading" as "loading" | "failed" | "ok",   // fork：這個歌曲庫的清單讀到過沒有；沒讀到過的不能寫成「歌曲庫是空的」
  missing: false,   // fork：歌曲庫的資料夾不在（外接硬碟沒接上）
  cats: [] as string[],
  cur: store.get("libCat", "__all__"),
  q: "",
  pick: null as Set<string> | null,   // fork（B25）：多選模式選到的歌；null＝不在多選模式
  busy: false,   // 批次操作進行中
  hits: null as Set<string> | null,
  similar: [] as string[],
  kind: {} as Record<string, string>,
  snip: {} as Record<string, string>,
  rank: new Map<string, number>(),
  scope: store.get("libScope", "name"),   // 2.2.1 搜尋範圍：歌名歌手／歌詞／全部
  sort: store.get("libSort", "new"),
});

/** 這個歌曲庫的清單讀到了：沒讀到時清單是空的，不能說成沒有歌，也不能清掉看不到的待唱清單 */
export const libReady = () => LIB.load === "ok" && !LIB.missing;

let loadSongsSeq = 0;   // fork（F8）：慢的舊回應不能蓋掉新的（例如刪歌後被刪的歌又出現）
/** 讀不到時自己跳通知，不丟例外：很多地方是做完別的事順便重讀，不會等它 */
export async function loadSongs() {
  const seq = ++loadSongsSeq;
  let songs: Song[] = [], cats: string[] = [], missing = false;
  try {
    // 讀不到歌曲庫時伺服器回空清單：空的才多問一次在不在，不能寫成「歌曲庫是空的」。在的話再讀一遍才算數：可能問的時候剛好接回來（網路磁碟）
    for (let i = 0; i < 2 && !songs.length && !missing; i++) {
      [songs, cats] = await Promise.all([api<Song[]>("/api/songs"), api<string[]>("/api/categories")]);
      missing = !songs.length && !!(await api("/api/storage/location").catch(e => { if (i) throw e; }))?.library_missing;   // 第二次還問不到：不知道在不在，算讀取失敗
    }
  } catch (e: any) {
    if (seq !== loadSongsSeq) return;   // 後面還有一次在讀，由它說
    if (LIB.load !== "ok") LIB.load = "failed";   // 讀到過的留著原本的清單
    return toastAlso("歌曲清單沒有更新", e.message);
  }
  if (seq !== loadSongsSeq) return;
  LIB.songs = songs; LIB.cats = cats; LIB.missing = missing; LIB.load = "ok";
  if (!["__all__", "__none__", "__flag__"].includes(LIB.cur) && !cats.includes(LIB.cur)) LIB.cur = "__all__";   // 只改畫面，不存：外接硬碟接回來後回到原本的分類（同原版）
  if (LIB.q) libSearch();
}

export function setCat(key: string) {
  LIB.cur = key;
  store.set("libCat", key);
}

// 歌詞待修：直播中手動標記的，或重新分離後歌詞和歌聲對不太上的（2.1.0）
export const lyrNeedsFix = (s: Song) => !!(s.lyrics_flag || s.lyrics_recheck);

export function inCurCat(s: Song) {
  if (LIB.cur === "__flag__") return lyrNeedsFix(s);
  if (LIB.cur === "__none__") return !s.category;
  return LIB.cur === "__all__" || s.category === LIB.cur;
}

// 2.2.1：有輸入搜尋字時找全部分類（目前分類的排前面），不會因為停在別的分類就「找不到」
export function songMatches(s: Song) {
  if (!LIB.q) return inCurCat(s);
  if (LIB.hits) return LIB.hits.has(s.id);
  const lyr = LIB.scope !== "name" ? s.lyrics_text : "";
  const hay = (LIB.scope === "lyrics" ? [s.lyrics_text] : [s.title, s.artist, s.yt_artist, s.yt_track, s.yt_uploader, s.category, lyr,
    s.lyrics_online && s.lyrics_online.artist]).filter(Boolean).join(" ").toLowerCase();
  return LIB.q.split(/\s+/).every(w => hay.includes(w));
}

/* 搜尋：伺服器端把繁體、簡體統一後比對（輸入繁體也找得到簡體歌名），另外推薦歌名相近的歌 */
let searchTimer: number | undefined, searchSeq = 0;
export function libSearch() {
  clearTimeout(searchTimer);
  if (!LIB.q) { ++searchSeq; LIB.hits = null; LIB.similar = []; return; }   // 途中的舊查詢回來也不要填回
  searchTimer = window.setTimeout(async () => {
    const seq = ++searchSeq;
    try {
      const r = await api(`/api/songs/search?q=${encodeURIComponent(LIB.q)}&scope=${LIB.scope}`);
      if (seq !== searchSeq) return;
      LIB.hits = new Set(r.match); LIB.similar = LIB.scope === "lyrics" ? [] : (r.similar || []);
      LIB.kind = r.kind || {}; LIB.snip = r.snip || {};
      LIB.rank = new Map(r.match.map((id: string, i: number) => [id, i]));
    } catch { if (seq !== searchSeq) return; LIB.hits = null; LIB.similar = []; LIB.kind = {}; LIB.snip = {}; LIB.rank = new Map(); }
  }, 180);
}

/* 2.2.1 搜尋結果的排列：歌名歌手符合的（依符合程度；目前分類的排前面）→「歌詞裡有」的 → 歌名相近的。
   回傳歌曲和 {head: "標題"} 混在一起的陣列；沒有搜尋時依排序方式排列 */
export function libItems(list: Song[]): Item[] {
  const cmp = (a?: string, b?: string) => (a || "").localeCompare(b || "", "zh-Hant");
  if (!LIB.q) {
    if (LIB.sort === "title") list.sort((a, b) => cmp(a.title, b.title));
    if (LIB.sort === "artist") list.sort((a, b) => (+!a.artist - +!b.artist) || cmp(a.artist, b.artist) || cmp(a.title, b.title));
    // 最近練過：開過或直播唱過的時間（後端記的）；沒有紀錄的照原本的順序（最新加入）排在後面
    // shortcut: 後端一小時內重複開同一首不會更新 last_opened，一小時內的先後不精確；要精確得每次開歌都寫 meta
    if (LIB.sort === "recent") list.sort((a, b) => Math.max(b.last_opened || 0, b.last_sung || 0) - Math.max(a.last_opened || 0, a.last_sung || 0));
    // 最常唱：直播唱過的次數（播放超過 30 秒）＋錄音次數
    if (LIB.sort === "most") list.sort((a, b) => ((b.sung || 0) + (b.takes || 0)) - ((a.sung || 0) + (a.takes || 0)));
    return list;
  }
  const rk = (s: Song) => LIB.rank.get(s.id) ?? 1e9;
  const byRank = (arr: Song[]) => arr.sort((a, b) => (+inCurCat(b) - +inCurCat(a)) || rk(a) - rk(b));
  const names = list.filter(s => LIB.kind[s.id] !== "lyrics"), lyr = list.filter(s => LIB.kind[s.id] === "lyrics");
  const out: Item[] = [];
  if (names.length) {
    const mine = byRank(names.filter(inCurCat)), others = byRank(names.filter(s => !inCurCat(s)));
    out.push(...mine);
    if (others.length && LIB.cur !== "__all__") out.push({ head: mine.length ? "其他分類的歌" : "這個分類沒有符合的歌，以下是其他分類找到的：" });
    out.push(...others);
  }
  if (lyr.length) {
    if (names.length || LIB.scope !== "lyrics") out.push({ head: `歌詞裡有「${LIB.q}」的歌` });
    out.push(...byRank(lyr));
  }
  const sim = LIB.similar.map(id => LIB.songs.find(s => s.id === id)).filter((s): s is Song => !!s && !list.includes(s));
  if (sim.length) out.push({ head: list.length ? "歌名相近的歌" : "找不到完全符合的歌曲，以下是歌名相近的歌：" }, ...sim);
  return out;
}

export const importCategory = () => (LIB.cats.includes(LIB.cur) ? LIB.cur : "");

const AUDIO_EXT = ["mp3", "wav", "flac", "ogg", "m4a", "aac", "opus", "wma"];
export async function importFiles(files: File[]) {
  // fork：失敗的最後一起說。一首一首跳通知的話，會馬上被下一首的「上傳…」蓋掉
  const failed = new Map<string, string[]>();   // 原因 → 檔名：同樣的原因只說一次
  const fail = (f: File, why: string) => failed.set(why, [...(failed.get(why) ?? []), f.name]);
  for (const f of files) {
    if (!AUDIO_EXT.includes((f.name.split(".").pop() || "").toLowerCase())) { fail(f, `不支援的格式（支援 ${AUDIO_EXT.join("、").toUpperCase()}）`); continue; }
    const fd = new FormData();
    fd.append("file", f);
    fd.append("category", importCategory());
    toast(`上傳 ${f.name}…`);
    try { await api("/api/songs", { method: "POST", body: fd }); }
    catch (e: any) { fail(f, e.message); }
  }
  const n = [...failed.values()].flat().length;
  const room = Math.floor(400 / failed.size);   // 每種原因最多幾個字：太長會超出視窗，通知不能捲
  const line = ([why, names]: [string, string[]]) => {
    const s = `${why}：${names.join("、")}`;
    return s.length > room ? `${s.slice(0, room)}…${names.length > 1 ? `等 ${names.length} 首` : ""}` : s;
  };
  if (n) toast((files.length > 1 ? `已加入 ${files.length - n} 首，${n} 首沒有加入。` : "") + [...failed].map(line).join("；"),
    Math.min(30000, 7000 + n * 1000));   // 越多首留越久，來得及看完
  loadSongs(); pollJobs();
}

// 2.1.1 優先處理：排到處理佇列最前面
const PRIO_MSG: Record<string, string> = { moved: "已移到佇列最前面", download: "已排到最前面下載並處理", process: "已排到最前面處理",
  upgrade: "已排到最前面升級高品質分離" };
export async function prioritize(id: string) {
  try {
    const r = await api(`/api/songs/${id}/prioritize`, { method: "POST", json: {} });
    toast((PRIO_MSG[r.what] || "已排到最前面") + (JOBS.pausedNow ? "（目前全部暫停中，按「繼續處理」後開始）" : ""), 3500);
    loadSongs(); pollJobs();
  } catch (e: any) { toast(e.message); }
}

// fork（UX 審查 B25）：多選批次操作。沒有批次 API（路由數固定），逐首呼叫現有的 API，做完重讀一次清單
// 一次只跑一批（不然兩批交錯會互相蓋掉）；途中改用了別的歌曲庫就停，剩下的 ID 不送到新的那份
export async function batchSongs(ids: string[], fn: (id: string) => Promise<unknown>, verb: string) {
  if (LIB.busy) return;
  LIB.busy = true;
  const gen = libGen;
  let ok = 0, fail = 0, skipped = 0, stopped = 0, err = "";
  try {
    for (const [i, id] of ids.entries()) {
      if (gen !== libGen) { stopped = ids.length - i; break; }
      try { if ((await fn(id)) === SKIP) skipped++; else ok++; } catch (e: any) { fail++; err = e.message; }
    }
  } finally { LIB.busy = false; }
  toast((fail ? `${verb}：成功 ${ok} 首，失敗 ${fail} 首（${err}）` : `已${verb}（${ok} 首）`)
    + (skipped ? `；練唱畫面開著的歌沒有刪（${skipped} 首）` : "")
    + (stopped ? `；歌曲庫換了位置，後面 ${stopped} 首沒有做` : ""), fail || skipped || stopped ? 6000 : 3000);
  loadSongs(); pollJobs();
}
const SKIP = Symbol("skip");
export const batchCategory = (ids: string[], cat: string) =>
  batchSongs(ids, id => api(`/api/songs/${id}`, { method: "PATCH", json: { category: cat || null } }), cat ? `移到「${cat}」` : "移到未分類");
// 倒著排：每首都排到最前面，最後排的會最先處理，這樣處理順序和畫面上一樣
export const batchPrioritize = (ids: string[]) =>
  batchSongs([...ids].reverse(), id => api(`/api/songs/${id}/prioritize`, { method: "POST", json: {} }), "排到最前面處理");
// 刪除中的歌先記下來，openSong 不會把它開起來
export async function deleteSong(id: string) {
  DELETING.add(id);
  try { await api(`/api/songs/${id}`, { method: "DELETE" }); } finally { DELETING.delete(id); }
  LIB.songs = LIB.songs.filter(s => s.id !== id);   // 不等重讀清單：讀不到的話，刪掉的歌會一直留在畫面上
  dropTakesOf(id);
}
// 練唱畫面開著的那首不批次刪（正在播放或錄音時刪會留下播放狀態），要刪請用那首歌的「⋯ › 刪除」
export const batchDelete = (ids: string[]) => batchSongs(ids, async id => {
  if (app.song?.id === id) return SKIP;
  await deleteSong(id);
  LIB.pick?.delete(id);
}, "刪除");

/* 用新版方式只重新分析旋律（歌詞、錄音不受影響） */
export async function repitch(id: string) {
  try { await api(`/api/songs/${id}/process`, { json: { steps: ["pitch"] } }); toast("已加入處理佇列，完成後重新開啟這首歌即可看到新的旋律"); pollJobs(); }
  catch (e: any) { toast(e.message); }
}

export async function setVocalMode(id: string, group: boolean) {
  await api(`/api/songs/${id}/process`, { json: { steps: ["pitch", "lyrics"], vocal_mode: group ? "all" : "lead" } });
  // 練唱中的 S.song 是 openSong 另外抓的物件（不是 LIB.songs 那筆）：從歌曲庫、對話框或歌詞面板切換都要改它，按鈕和對話框才不會停在舊模式
  if (S.song?.id === id) { S.song.vocal_mode = group ? "all" : null; syncGroupBtn(); }
  toast(group ? "已設為合唱模式，正在用主唱＋合音重新分析旋律、重新辨識歌詞（不會重新分離人聲，很快）。目前用的線上或匯入歌詞不會被覆蓋"
              : "已改回一般歌（只用主唱分析），正在重新分析旋律、重新辨識歌詞", 6000);
  loadSongs();
}

export async function reprocessMax(id: string) {
  const st = await api("/api/status").catch(() => ({}));
  await api(`/api/songs/${id}/process`, { json: { steps: ["separate", "pitch", "lyrics"], max_quality: true } });
  toast(st.modules && !st.modules.cuda
    ? "已加入處理佇列。沒有顯示卡加速，高品質分離一首可能要十幾分鐘"
    : "已加入處理佇列：高品質分離 → 重新分析旋律 → 重新辨識歌詞。目前用的線上或匯入歌詞不會被覆蓋", 6000);
}

export { openSong } from "../practice/engine";
