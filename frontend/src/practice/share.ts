// 移植自 static/app.js 的「匯出／分享錄音（1.4）」段：
// 歌聲＋合音＋伴奏的試聽混音（拉桿即時變化）、人聲美化／殘響、匯出 MP3／WAV／直式影片／成績卡、貼文文字與發佈
import { reactive, watch } from "vue";
import { api, offline, toast } from "../lib/api";
import { DLG } from "../lib/dialogs";
import { stepText, waitJob } from "../lib/jobs";
import { store } from "../lib/store";
import { clamp, fmt } from "../lib/util";
import { ac, fadeStop, pause, S, startFaded } from "./engine";
import { fmtKey } from "./mic";

const BRAND = "雷虎練唱工具";
// 音訊節點、緩衝區不放進 reactive
const SH: Record<string, any> = { take: null, bufs: {}, nodes: null, lim: null, t0: 0, start: 0, req: 0, exp: 0, master: 0, drag: false, sug: null, reset: false };
// C31：記住上次的格式、範圍、人聲美化（殘響原本就記）；存的值不認得就用預設
const FORMATS = ["mp3", "wav", "mp4", "png"];
const savedFormats = store.get<unknown>("share:formats", null);
const keptFormats = Array.isArray(savedFormats) ? savedFormats.filter(f => FORMATS.includes(f)) : [];
const initFormats = keptFormats.length ? keptFormats : ["mp3", "mp4", "png"];
export const SHR = reactive({
  vocal: 0, back: 0, inst: 0, polish: store.get<unknown>("share:polish", true) !== false, reverb: store.get("share:reverb", "light"),
  range: store.get<unknown>("share:range", "full") === "take" ? "take" : "full",
  formats: initFormats as string[],
  ready: false, playing: false, pos: 0, max: 1, time: "0:00", region: { left: "0", width: "0" },
  pvMsg: "準備試聽中…", msg: "", busy: false, done: false, files: [] as string[], caption: "",
});

const opts = () => ({
  vocal_db: SHR.vocal, back_db: SHR.back, inst_db: SHR.inst, polish: SHR.polish, reverb: SHR.reverb, range: SHR.range, formats: [...SHR.formats],
});
const dbGain = (v: number) => (v <= -40 ? 0 : Math.pow(10, v / 20));
export const shLabel = (v: number) => (v <= -40 ? "靜音" : (v > 0 ? "+" : "") + v + " dB");
export function shApplyGains() {   // 拉桿一動，試聽中的聲音就跟著變
  if (!SH.nodes) return;
  const now = ac().currentTime;
  SH.nodes.vocal.gain.setTargetAtTime(dbGain(SHR.vocal), now, 0.03);
  SH.nodes.back.gain.setTargetAtTime(dbGain(SHR.back), now, 0.03);
  SH.nodes.inst.gain.setTargetAtTime(dbGain(SHR.inst), now, 0.03);
}
watch(() => [SHR.polish, SHR.range, SHR.formats.join()], () => {
  store.set("share:polish", SHR.polish); store.set("share:range", SHR.range); store.set("share:formats", [...SHR.formats]);
});
// C31：歌聲記的是「比建議音量大／小多少」，換一首歌也照這個偏移；合音、伴奏每次都用建議值
export function shSetGain(k: "vocal" | "back" | "inst", v: number) {
  SHR[k] = v;
  if (k === "vocal" && SH.sug != null) store.set("share:vocalOff", v - SH.sug);
  shApplyGains();
}
// 偏移等建議音量真的回來才清；中途被別的準備打斷，因為 SH.sug 是 null，那次也會一起算建議音量
export function shAutoBalance() { SH.sug = null; SH.reset = true; shPrepare(true); }
export function setReverb(v: string) { SHR.reverb = v; store.set("share:reverb", v); shPrepare(false); }
function setBalance(b: any) {
  if (!b) return;
  SH.sug = b.vocal_db;
  if (SH.reset) { store.set("share:vocalOff", 0); SH.reset = false; }
  const off = Number(store.get<unknown>("share:vocalOff", 0));
  SHR.vocal = clamp(b.vocal_db + (Number.isFinite(off) ? off : 0), -24, 12);
  SHR.back = b.back_db; SHR.inst = b.inst_db;
  shApplyGains();
}
async function fetchBuf(url: string) {
  const r = await fetch(url).catch(offline);
  if (!r.ok) throw new Error("讀不到音訊");
  return ac().decodeAudioData(await r.arrayBuffer().catch(offline)).catch(() => { throw new Error("音訊解不開"); });
}
export async function shPrepare(withBalance: boolean) {
  if (SH.sug == null) withBalance = true;   // 這筆錄音還沒拿到建議音量：切換效果也要一起算，偏移才套得上
  const req = ++SH.req;
  const sid = S.song?.id, take = SH.take;   // 等待中關掉視窗或換錄音：SH.take 會變，後面一律用開始時的這筆
  if (!sid || !take) return;
  const wasPlaying = SHR.playing; shStop();
  SHR.ready = false;
  SHR.pvMsg = withBalance ? "計算建議音量、準備試聽中…" : "套用人聲效果中…";
  try {
    let r: any;
    for (let i = 0; i < 3; i++) {
      r = await api(`/api/songs/${sid}/takes/${take.id}/mixprep${withBalance ? "?balance=1" : ""}`, { json: opts() });
      if (req !== SH.req) return;
      if (!r.need_job) break;
      await waitJob(r.need_job, j => {
        if (req !== SH.req) throw Object.assign(new Error("已切換"), { cancelled: true });
        SHR.pvMsg = j.status === "queued" ? stepText(j) : `先準備錄音時的 KEY ${fmtKey(take.key)}／${Math.round(take.speed * 100)}% 版本：${Math.round(j.progress * 100)}%`;
      });
      if (req !== SH.req) return;
    }
    if (withBalance) setBalance(r.balance);
    // 合音、伴奏：和練唱畫面是同一個 KEY／速度就直接共用，不必重新載入
    const same = S.key === r.key && Math.abs(S.speed - r.speed) < 1e-3 && S.bufs.back;
    const key = `${sid}:${r.key}:${r.speed}`;   // 含歌曲 id：換一首同 KEY/速度的歌時要重新載入
    // 先放區域變數，確定還是最新的請求才換上：不然慢回來的舊請求會把別筆錄音的人聲配上去
    const bufs = SH.bufs.key === key ? SH.bufs
      : { key, back: same ? S.bufs.back : await fetchBuf(r.back), inst: same ? S.bufs.inst : await fetchBuf(r.inst) };
    const vocal = await fetchBuf(r.vocal);
    if (req !== SH.req) return;
    SH.bufs = { ...bufs, vocal };
    SH.start = r.start; SH.master = r.master_db || 0;
    const dur = SH.bufs.inst.duration;
    SHR.max = dur;
    if (!SHR.pos) SHR.pos = Math.max(0, r.start - 2);   // 從你開始唱的前 2 秒開始試聽
    posShown.v = SHR.pos;
    shRegion(dur);
    SHR.ready = true;
    SHR.pvMsg = "邊聽邊拖拉桿，音量會即時改變；人聲美化和殘響切換後會重新處理幾秒";
    shTime();
    if (wasPlaying) shPlay();
  } catch (e: any) { if (req === SH.req) SHR.pvMsg = e.message; }
}
let shRaf = 0;
function shPlay() {
  const c = ac(); c.resume(); shStop(true);   // 保留剛設定的位置（不要被停止時的播放位置蓋掉）
  if (!SH.lim) {   // 和匯出時一樣加限幅。只建一個、一直接著：停止時拆掉的話，淡出的尾巴會被切掉
    const lim = SH.lim = c.createDynamicsCompressor();
    lim.threshold.value = -1; lim.knee.value = 0; lim.ratio.value = 20; lim.attack.value = 0.003; lim.release.value = 0.08;
    lim.connect(c.destination);
  }
  const master = c.createGain(); master.gain.value = Math.pow(10, (SH.master || 0) / 20);   // 和匯出相同的整體音量
  master.connect(SH.lim);
  const nodes: Record<string, any> = { faded: [] }, when = c.currentTime + 0.05;
  for (const k of ["vocal", "back", "inst"]) {
    const n = startFaded(SH.bufs[k], when, SHR.pos), g = c.createGain();
    n.f.connect(g); g.connect(master);
    nodes[k] = g; nodes.faded.push(n);
  }
  SH.nodes = nodes; shApplyGains();
  SHR.playing = true; SH.t0 = when - SHR.pos;
  pause();   // 練唱畫面的播放先停掉
  cancelAnimationFrame(shRaf); shRaf = requestAnimationFrame(shTick);   // fork（F11）：重播時先取消舊的那條，連按跳轉才不會一按多一條
}
function shStop(keepPos = false) {
  if (SH.nodes) {
    if (!keepPos) SHR.pos = Math.min(SHR.max || 0, Math.max(0, ac().currentTime - SH.t0));
    SH.nodes.faded.forEach(fadeStop);
  }
  SH.nodes = null; SHR.playing = false;
}
export const shToggle = () => (SHR.playing ? shStop() : shPlay());
function shTime() {
  const t = SHR.playing ? ac().currentTime - SH.t0 : SHR.pos;
  SHR.time = `${fmt(t, 0)} / ${fmt(SHR.max || 0, 0)}`;
  return t;
}
/* 拉桿下方標出有錄音（人聲）的範圍 */
function shRegion(dur: number) {
  const ch = SH.bufs.vocal.getChannelData(0), sr = SH.bufs.vocal.sampleRate;
  let a = -1, b = -1;
  for (let i = 0; i < ch.length; i += 256) if (Math.abs(ch[i]) > 1e-4) { if (a < 0) a = i; b = i; }
  if (a < 0 || !dur) { SHR.region = { left: "0", width: "0" }; return; }
  SHR.region = { left: (a / sr / dur * 100).toFixed(2) + "%", width: ((b - a) / sr / dur * 100).toFixed(2) + "%" };
}
function shSeek(t: number) {
  SHR.pos = clamp(t, 0, SHR.max || 0);
  posShown.v = SHR.pos;
  if (SHR.playing) shPlay(); else shTime();
}
export const shToMe = () => shSeek(Math.max(0, (SH.start || 0) - 2));
export const shJump = (d: number) => shSeek((SHR.playing ? shTime() : SHR.pos) + d);
function shTick() {
  if (!SHR.playing) return;
  const t = shTime();
  if (!SH.drag) posShown.v = t;   // 拖曳中不要把拉桿拉回播放位置
  if (t >= (SHR.max || 0)) { shStop(); SHR.pos = 0; return; }
  shRaf = requestAnimationFrame(shTick);   // fork（F11）
}
// 拉桿顯示的位置（播放中跟著走；拖曳時只更新時間顯示，放開後才從新位置播放）
export const posShown = reactive({ v: 0 });
export function posDown() { SH.drag = true; }
export function posUp() { SH.drag = false; }   // 只按一下、沒有拖動時不會有 change，不放開的話條子會停住
export function posInput(v: number) { SH.drag = true; posShown.v = v; SHR.time = `${fmt(v, 0)} / ${fmt(SHR.max || 0, 0)}`; }
export function posChange(v: number) { SH.drag = false; shSeek(v); }

export function openShare(t: any) {
  SH.take = t; SHR.pos = 0; posShown.v = 0; SH.sug = null; SH.reset = false;   // 建議音量跟著錄音：拿到這筆的之前，拉桿不存偏移
  SH.exp++; SHR.busy = false;   // 上一次還沒跑完的匯出作廢，按鈕不跟著卡住
  DLG.share = true;
  SHR.done = false; SHR.msg = ""; SHR.files = [];
  const title = S.song ? S.song.title : "";
  SHR.caption = `我用${BRAND}練唱了〈${title}〉${t.acc != null ? `，音準命中 ${Math.round(t.acc * 100)}%` : ""}！\n#${BRAND} #練唱 #唱歌`;
  shPrepare(true);
}
export async function shExport() {
  if (!SHR.formats.length) return toast("至少選一種格式");
  // 關掉視窗、換歌、改分享別段錄音後，這次匯出的進度和結果不再寫進視窗（SH.req 調殘響也會動，不能共用）
  const my = ++SH.exp, live = () => my === SH.exp;
  const url = `/api/songs/${S.song!.id}/takes/${SH.take.id}/export`;   // 先記下：等待中換歌也不會拿新歌配舊錄音
  SHR.busy = true; SHR.msg = "準備中…"; SHR.done = false;
  try {
    let r: any;
    for (let i = 0; i < 3; i++) {
      r = await api(url, { json: opts() });
      if (!r.need_job) break;   // 匯出工作已經建立：視窗關掉也照樣等它，做完跳提示
      if (!live()) return;
      await waitJob(r.need_job, j => { if (live()) SHR.msg = j.status === "queued" ? stepText(j) : `先準備伴奏：${Math.round(j.progress * 100)}%`; });
      if (!live()) return;
    }
    await waitJob(r.job, j => { if (live()) SHR.msg = j.status === "queued" ? stepText(j) : `${j.step}（${Math.round(j.progress * 100)}%）`; });
    if (!live()) return toast("匯出完成，檔案在「下載\\雷虎練唱台」", 6000);   // 視窗已經關掉：背景還是做完了，要讓人知道
    SHR.msg = "匯出完成，檔案在「下載\\雷虎練唱台」";
    SHR.files = r.files;
    SHR.done = true;
  } catch (e: any) { if (live()) SHR.msg = e.message; else toast(e.message); }
  finally { if (live()) SHR.busy = false; }
}
export const reveal = (f: string) => api("/api/reveal", { json: { path: f } }).catch(e => toast(e.message));
export async function shCopy(el?: HTMLTextAreaElement) {
  try { await navigator.clipboard.writeText(SHR.caption); toast("已複製貼文文字"); }
  catch { el?.select(); document.execCommand("copy"); toast("已複製貼文文字"); }
}
export function shPublish(url: string) {
  if (SHR.files.length) reveal(SHR.files[SHR.files.length - 1]);   // 同時打開檔案位置，方便拖進網頁
  api("/api/open-url", { json: { url } }).catch(() => window.open(url, "_blank"));
}
export function shClose() {
  shStop(); SH.req++; SH.exp++; DLG.share = false;
  SH.bufs = {}; SH.take = null;   // 放掉整首歌的音訊緩衝（數十 MB），關掉後不再佔記憶體
}
