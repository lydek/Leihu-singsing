// 移植自 static/app.js 的「背景工作」段：輪詢 /api/status、工作列、全部暫停、直播暫停、YouTube 限制、更新提示
import { reactive, watch } from "vue";
import { api, toast } from "./api";
import { DLG } from "./dialogs";
import { LIB, loadSongs } from "./library";
import { app, applyYt, libShown } from "./state";
import { store } from "./store";
import { loadStorage } from "./storage";
import { openSong, S } from "../practice/engine";
import { showAligned } from "../practice/lyricsPanel";
import { MIC, refreshTakes, shownTake } from "../practice/mic";

export type Job = Record<string, any> & { id: string; kind: string; status: string; song: string; progress: number };

export const JOBS = reactive({
  st: null as null | Record<string, any>,   // 最近一次的 /api/status
  version: "2.4.5.1",
  hidden: new Set<string>(),                // 使用者按掉的失敗訊息
  stopping: new Set<string>(),              // 按了停止、等下一次輪詢的
  pausedNow: false,
  updating: false,                          // 按了更新、還在等伺服器回應
  paying: 0,                                // 正在等 Claude（對齊、練習建議）：付過費，這時候關掉程式就拿不到結果
});
/** 正在更新：裝的時候會直接結束程式 */
export const isUpdating = () => JOBS.updating || /downloading|installing/.test(JOBS.st?.update?.state);

const jobSeen: Record<string, string> = {};
let jobTimer: number | undefined;
let polled = false;   // 第一次輪詢就已經做完的是開視窗以前的事，不提示
let scoring: (Job & { gone?: boolean })[] = [];   // 上一次輪詢時還在評分的錄音。gone：之後沒在評分了，還沒確認清單跟上
let pollSeq = 0;   // 同時有兩次輪詢時只認最後一次：舊的回應不倒蓋狀態，也不多排一條輪詢
let liveHoldWas: boolean | null = null, gpuFbWas = false, gpuErrWas = false, ytPauseOn = false, updErr = "";
let hqWas: string | null | undefined, hqvWas: string | null = null;

export async function pollJobs() {
  clearTimeout(jobTimer);
  const seq = ++pollSeq;
  let st: Record<string, any>;
  try { st = await api(`/api/status${app.live ? "?live=1" : ""}`); } catch {
    if (seq === pollSeq) { clearTimeout(jobTimer); jobTimer = window.setTimeout(pollJobs, 3000); }
    return;
  }
  if (seq !== pollSeq) return;
  JOBS.st = st;
  JOBS.stopping.clear();
  JOBS.pausedNow = !!(st.live && st.live.paused);
  syncLiveHold(st.live);
  // fork（第 7 批）：顯示卡處理程式開不起來、暫時改用 CPU（/api/status 的 gpu_fallback）；處理列的文字在 JobsList.vue
  const fb = st.gpu_fallback;
  if (fb && !gpuFbWas) toast(`顯示卡處理程式無法啟動，接下來 10 分鐘改用 CPU 處理：${fb.why}`, 8000);
  gpuFbWas = !!fb;
  if (!!st.yt !== app.ytOn) applyYt(st.yt);
  syncYtPause(st.yt_pause);
  remoteOpen(st.remote);
  if (st.version) { JOBS.version = st.version; document.title = `雷虎練唱台 Fork ${st.version}`; }
  if (st.update?.state === "error" && st.update.error !== updErr) { updErr = st.update.error; toast(st.update.error, 8000); }
  let busy = false, finished = false;
  for (const j of st.jobs as Job[]) {
    if (j.status === "queued" || j.status === "running") busy = true;
    if (j.status === "done" && polled && jobSeen[j.id] !== "done") {   // 第一次看到就是做完的也算：很快的工作兩次輪詢之間就做完了
      finished = true;
      if (j.kind === "take" && S.song && j.song === S.song.id) refreshTakes(j.label);
      if (j.label === "compact") toast(j.step!, 8000);   // fork：省下多少、哪幾首要再壓縮一次；做完的工作不會列在畫面上
    }
    // 不看 jobSeen：兩次輪詢之間可能整個做完，做完時也可能正在打點、開歌，還不能換；換過的由 showAligned 自己記
    if (j.status === "done" && j.label === "align" && !j.skipped && S.song && j.song === S.song.id) showAligned(j.id);
    jobSeen[j.id] = j.status;
    if (j.kind === "storage" && j.status !== "running" && jobSeen["_st" + j.id] !== j.status) {   // 搬移結束：通知、更新畫面
      jobSeen["_st" + j.id] = j.status;
      if (!polled) continue;   // 重新整理後看到之前就搬完的：不再通知
      if (j.status === "done") { toast("歌曲庫搬移完成，已經改用新的位置", 6000); loadSongs(); if (DLG.settings) loadStorage(); }
      if (j.status === "error") toast("搬移失敗：" + (j.error || ""), 8000);
    }
  }
  polled = true;
  // 評分被別的視窗取消（取消的不會列出來）、或失敗了：重讀清單，不然一直寫「評分中」。做完的上面讀過了
  // 伺服器是先取消、再改錄音的狀態：剛好在中間讀到，或沒讀到，下一次再讀
  const gone = scoring.filter(was => was.song === S.song?.id && !/queued|running|done/.test((st.jobs as Job[]).find(j => j.id === was.id)?.status || "")
    && (!was.gone || MIC.takes.some(t => t.id === was.label && t.status === "scoring")));
  for (const was of gone) refreshTakes(shownTake() === was.label ? was.label : undefined);
  scoring = [...(st.jobs as Job[]).filter(j => j.kind === "take" && /queued|running/.test(j.status)), ...gone.map(j => ({ ...j, gone: true }))];
  // 高品質模型在背景下載時算忙碌，進度每秒更新
  for (const dl of [st.hq, st.hqv]) if (dl && (dl.state === "downloading" || dl.state === "error")) busy = true;
  app.hq = st.hq; app.hqModel = st.hq_model; app.pitchAlgo = st.pitch_algo;
  if (hqvWas === "downloading" && st.hqv?.state === "ready") toast("高品質人聲分離模型下載完成，之後匯入的歌會自動使用", 4000);
  hqvWas = st.hqv ? st.hqv.state : null;
  if (hqWas === "downloading" && st.hq?.state === "ready" && libShown()) {
    toast("高品質主唱分離模型下載完成，之後匯入的歌會自動使用", 4000); loadSongs();
  }
  hqWas = st.hq ? st.hq.state : null;
  if (finished && libShown()) loadSongs();
  const updating = st.update && ["downloading", "installing"].includes(st.update.state);   // 更新時每秒更新進度
  clearTimeout(jobTimer);
  jobTimer = window.setTimeout(pollJobs, busy || updating ? 1000 : 5000);
}

// 工作列要顯示的工作：只列處理和搬移；失敗的歌後來又有新工作（例如重試成功）時，舊的失敗訊息不再顯示
export function visibleJobs(): Job[] {
  const jobs: Job[] = JOBS.st?.jobs || [];
  const newest: Record<string, number> = {};
  for (const j of jobs) newest[j.song] = Math.max(newest[j.song] || 0, j.created || 0);
  return jobs.filter(j => {
    if ((j.kind !== "process" && j.kind !== "storage") || j.status === "done" || j.status === "cancelled") return false;
    return !(j.status === "error" && (JOBS.hidden.has(j.id) || (newest[j.song] || 0) > (j.created || 0)));
  });
}

/* 遠端開歌（/api/remote/open）：seq 變了就打開那首歌、切到指定 KEY（速度回到 100%） */
let remoteSeq: number | null = null;
async function remoteOpen(r: any) {
  if (!r) return;
  if (remoteSeq === null) { remoteSeq = r.seq; return; }   // 視窗剛開啟時，不重做之前的請求
  if (r.seq === remoteSeq) return;
  remoteSeq = r.seq;
  if (!r.id) return;
  store.set(`song:${r.id}`, { ...store.get<Record<string, any>>(`song:${r.id}`, {}), key: r.key, speed: 1, at: Date.now() });
  try { await openSong(r.id); }
  catch (e: any) { toast(e.message); }
}

const titles: Record<string, string> = reactive({});
let titleFetch = 0;
export function songTitle(id: string) {
  const t = titles[id] || LIB.songs.find(s => s.id === id)?.title;
  if (!t || /下載中/.test(t)) {
    if (Date.now() - titleFetch > 1500) {
      titleFetch = Date.now();
      api("/api/songs").then(l => l.forEach((s: any) => (titles[s.id] = s.title))).catch(() => {});
    }
  }
  return titles[id] || t || "歌曲";
}

/** 進度文字；還在排隊的加上前面有幾個（全部暫停、直播中暫停等有說明的照原本的） */
export const stepText = (j: Job) => j.status === "queued" && j.ahead && j.step === "排隊中" ? `排隊中，前面還有 ${j.ahead} 個工作` : j.step;

// 等一個工作做完；onStep 每次輪詢都會收到最新進度（丟出例外可以中途放棄）
export async function waitJob(jid: string, onStep?: (j: Job) => void): Promise<Job> {
  for (;;) {
    const j = await api<Job>(`/api/jobs/${jid}`);
    onStep && onStep(j);
    if (j.status === "done") return j;
    if (j.status === "error") throw new Error(j.error || "處理失敗");
    if (j.status === "cancelled") throw Object.assign(new Error("已取消"), { cancelled: true });
    await new Promise(r => setTimeout(r, 700));
  }
}

async function jobAction(fn: () => Promise<unknown>) {
  try { await fn(); } catch (e: any) { toast(e.message); }
  pollJobs();
}
export const moveJob = (id: string, delta: number) => jobAction(() => api(`/api/jobs/${id}/move`, { json: { delta } }));
export const topJob = (id: string) => jobAction(async () => { await api(`/api/jobs/${id}/top`, { method: "POST", json: {} }); toast("已移到最前面", 2000); });
export function stopJob(j: Job) {
  JOBS.stopping.add(j.id);
  jobAction(async () => {
    await api(`/api/jobs/${j.id}/cancel`, { method: "POST" });
    toast(j.status === "queued" ? "已取消" : "正在停止，目前這一小段處理完就會停下", 3000);
  });
}

export async function togglePauseAll(on?: boolean) {
  try {
    const r = await api("/api/jobs/pause-all", { json: on === undefined ? {} : { on } });
    JOBS.pausedNow = r.paused;
    toast(r.paused ? "處理已全部暫停（錄音評分、KEY 轉換照常）" : "繼續處理", 3000);
    pollJobs();
  } catch (e: any) { toast(e.message); }
}

let leftLive = -Infinity;
watch(() => app.live, on => { if (!on) leftLive = Date.now(); });
function syncLiveHold(l: any) {
  const on = !!(l && l.hold);
  // 這個視窗離開直播模式後，伺服器還會多算 20 秒（live_status）：先不跳「直播中」；過了還是，就是別的視窗開著，照常提示
  if (on && !liveHoldWas && !app.live && l.reason === "直播模式開著" && Date.now() - leftLive < 21000) return;
  if (on && liveHoldWas === false) toast(l.gpu ? `${l.reason}：背景工作暫停，新的分離改用 CPU` : `直播中（${l.reason}）：背景工作暫停，匯入改用 CPU 輕量處理`, 4000);
  liveHoldWas = on;
  if (l && l.gpu_err && !gpuErrWas) toast("讀不到顯示卡用量，不會依顯示卡忙碌暫停背景工作", 6000);   // fork（複審 P3-5）
  gpuErrWas = !!(l && l.gpu_err);
}
export async function liveOverride() {
  try { await api("/api/live/override", { json: {} }); toast("一小時內照常處理", 3000); pollJobs(); } catch (e: any) { toast(e.message); }
}

function syncYtPause(p: any) {
  const on = !!(p && p.on);
  if (on && !ytPauseOn) { toast("YouTube 暫時限制了下載，已暫停後面的下載", 6000); loadSongs(); }
  ytPauseOn = on;
}
export async function ytResume() {
  try { const r = await api("/api/youtube/resume", { method: "POST", json: {} }); toast(`已繼續下載 ${r.resumed} 首`); ytPauseOn = false; loadSongs(); pollJobs(); }
  catch (e: any) { toast(e.message); }
}
