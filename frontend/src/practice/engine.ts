// 移植自 static/app.js 的「開啟歌曲」「播放」「混音」「原唱只給我聽」「歌詞」「繪圖」段。
// 播放、繪圖每秒跑 60 次，照原版直接操作 DOM／canvas；按鈕、選單等畫面狀態放在 S（shallowReactive）讓 Vue 綁定。
import { reactive, shallowReactive, watch } from "vue";
import { api, offline, toast } from "../lib/api";
import { DLG, inField, spaceForButton } from "../lib/dialogs";
import { closePops } from "../lib/pops";
import { waitJob } from "../lib/jobs";
import { LIB, libGen } from "../lib/library";
import { app, DELETING, practiceShown, type Song } from "../lib/state";
import { store } from "../lib/store";
import { clamp, fmt, imeBusy, keyText, noteName, onRelease } from "../lib/util";
import { closeFineTune, FT, ftSaveDrag } from "./fineTune";
import { shClose } from "./share";
import { furiHTML, kanaSig, requestFuri } from "./kana";
import { between, fillCharTimes, followPunct, isInfoLine, isPunct, parseLrc, splitUnits, unitsText, type Line, type Unit } from "./lyrics";
import {
  applyLyrState, charAdjust, commitLines, undoLyrics, flushLyrics, LYR_SAVING, liveAdjust, syncFirstLine, keepRef, resetPanel, endTap, stopTap, NO_TIMES, tapHit, tapping, unsavedLyrics,
  langKeeper, lyricsSeen,
} from "./lyricsPanel";
import { LIVE, queueAtEnd, queuePrefetch, syncFlagBtns } from "./live";
import { overlayLeave, overlaySeek, overlaySync } from "./overlay";
import { judgeLoop, judgeSeek, keyHintReset, micFrame, recording, refreshTakes, resetMic, splitRecording, stopRecording } from "./mic";

type Note = { s: number; e: number; m: number };
type Node = Faded & { g: GainNode };

export const S = shallowReactive({
  song: null as Song | null,
  pitch: null as null | { hop: number; midi: Float32Array },
  notes: [] as Note[],
  lines: [] as Line[],
  range: [55, 79] as [number, number],
  key: 0, speed: 1, dur: 0,
  bufs: {} as Record<string, AudioBuffer>,
  guide: null as AudioBuffer | null,
  // 2.3.4：沿用上次關閉時的音量
  vol: reactive(Object.assign({ lead: 1, back: 1, inst: 1, guide: 0, take: 0.9 }, store.get("lastVol", {}))) as Record<string, number>,
  playing: false, wantPlay: false, t: 0, startCtx: 0,
  nodes: {} as Record<string, Node>,
  loopA: null as number | null, loopB: null as number | null,
  zoom: 8, dirty: true, loadingAudio: false, loadingText: "",
  openReq: 0, audioReq: 0,
  lrc: "", autoLrc: "",
  normVol: store.get("normVol", true),
  masterVol: store.get("masterVol", 1),   // 直播模式的音量
  leadPrivate: store.get("leadPrivate", false),
  mixExport: store.get("mixExport", false),
  autoSkip: store.get("autoSkip", false),
  melMode: store.get("melMode", "both"),
  showMel: store.get("showMel", true),
  lyrSize: store.get("lyrSize", 18),
  lyrScale: store.get("lyrScale", 1),
  showLyr: store.get("showLyr", true),
  editLyr: false,
  lyrBefore: null as boolean | null,   // 逐字調整前的「字在旋律上」，關掉調整時還原
  charColor: store.get("charColor", true),
  bus: null as GainNode | null, master: null as GainNode | null,
  mon: null as null | { dest: MediaStreamAudioDestinationNode; lead: GainNode; el: HTMLAudioElement & { setSinkId?: (id: string) => Promise<void> }; ok: boolean },
  mic: null as unknown, live: [] as { t: number; m: number | null }[], liveNow: null as number | null, liveShift: 0,
  take: null as any, takeBuf: null as AudioBuffer | null,
  lineHits: [] as { x: number; line: Line }[],
  charHits: [] as { x0: number; x1: number; y0: number; y1: number; line: Line; i: number }[],
});

/* ------------------------------------------------------------ 音訊輸出裝置 */
let ctx: AudioContext | null = null;
let OUT_LABEL = "", MON_LABEL = "";
// fork：接上過的耳機認 ID（monId），不只認名稱：觀眾那邊可能是同名的裝置。空字串是還沒認過，接同名的第一個
// monGen：裝置有變動、改設定、那一路壞掉時加一，接到一半的要重來；monDied：那一路上次壞掉的時間
let monId = "", monGen = 0, monDied = 0;
export const ac = () => { if (!ctx) { ctx = new AudioContext(); applySink(); } return ctx; };
// 設定裡的音樂輸出裝置、自己聽的裝置（main.ts 讀 /api/config 後呼叫）
export async function setOutputs(out: string, mon: string) {
  OUT_LABEL = out || "";
  // 接好的那一路（S.mon.ok）一定接在 monId：要換就先停。不然裝置一有變動，查過沒問題的是新的耳機，取消靜音的卻是舊的，它可能正好變成觀眾聽的
  if (MON_LABEL !== (mon || "")) { stopMonitor(); MON_LABEL = mon || ""; monId = ""; }
  const gen = ++monGen;
  applySink();
  if (!monId) return;
  // 在設定按「儲存」：原本的耳機不在、或音樂也從它播出，就改認同名的另一個（使用者確認過）；沒有能用的、查不到、等的時候又有變動：照舊只認原本的
  const all = await allOutputs().catch(() => [] as MediaDeviceInfo[]);
  if (!(await within(sinkRun).then(() => true, () => false))) return;
  const same = all.filter(x => x.label === MON_LABEL && !isMusicOut(x, all));
  if (gen === monGen && same.length && !same.some(x => x.deviceId === monId)) { stopMonitor(); monId = same[0].deviceId; }
}
/* 音樂輸出裝置。記住裝置名稱（裝置 ID 換瀏覽器就會變），找不到時用系統預設 */
export const outDevices = async () => (await allOutputs()).filter(d => d.label && d.deviceId !== "default" && d.deviceId !== "communications");
async function allOutputs() {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const query = async () => (await within(navigator.mediaDevices.enumerateDevices())).filter(d => d.kind === "audiooutput");
  let list = await query();
  if (list.length && !list.some(d => d.label)) {   // 還沒允許麥克風時看不到裝置名稱
    try { (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks().forEach(t => t.stop()); } catch {}   // 不限時間：等使用者按「允許」
    list = await query();
  }
  return list;
}
// fork：音樂是不是也從這個裝置播出。看實際的輸出（sinkId），不看設定：選的裝置晚接上、切換失敗時，音樂還在系統預設。
// 系統預設是清單裡 default 那一筆（名稱是「預設 - 裝置名稱」）。先等 sinkRun 再問
const isMusicOut = (d: MediaDeviceInfo, all: MediaDeviceInfo[]) => {
  const sink = (ctx as { sinkId?: string } | null)?.sinkId, out = all.find(x => sink && x.deviceId === sink);
  return out ? out === d : all.some(x => x.deviceId === "default" && x.groupId === d.groupId && x.label.includes(d.label));
};
/** 自己聽的裝置：接上過的只認 ID；還沒認過就拿同名的，先挑音樂不從那裡播出的 */
const monDevice = (all: MediaDeviceInfo[]) => {
  const same = all.filter(x => x.label === MON_LABEL);
  return monId ? same.find(x => x.deviceId === monId) : same.find(x => !isMusicOut(x, all)) ?? same[0];
};
// fork：一次切換一個，比較慢的舊設定不會蓋掉新的。back：裝置有變動時，選的那個接回來了就切過去，不在就不動
let sinkRun = Promise.resolve();
const SLOW = "聲音裝置沒有回應，請再試一次；一直這樣請重開練唱台";
/** fork：裝置一直沒有回應時不永遠等下去：後面的切換、重接都在等它。只包一個步驟，等使用者按「允許」麥克風的時間不算 */
const within = <T>(p: Promise<T>, late = () => {}) => {
  let timer: ReturnType<typeof setTimeout>;
  return Promise.race([p, new Promise<never>((_, no) => {
    timer = setTimeout(() => { late(); no(new Error(SLOW)); }, 10000);
  })]).finally(() => clearTimeout(timer));
};
const applySink = (back = false) => sinkRun = sinkRun.then(() => switchSink(back));
async function switchSink(back: boolean) {
  const c = ctx as (AudioContext & { setSinkId?: (id: string) => Promise<void>; sinkId?: string }) | null;
  if (!c || typeof c.setSinkId !== "function") return;
  try {
    const d = OUT_LABEL ? (await outDevices()).find(x => x.label === OUT_LABEL) : null;
    if (back && !d) return;
    if (OUT_LABEL && !d) toast(`找不到輸出裝置「${OUT_LABEL}」，先用系統預設播放`, 4000);
    const id = d ? d.deviceId : "";
    if ((c.sinkId || "") === id) return;
    stopMonitor();   // 要切過去的可能就是正在播原唱的耳機：先停，切完再由等 sinkRun 的那一邊看能不能接
    await c.setSinkId(id);
  } catch (e: any) { toast("切換輸出裝置失敗：" + e.message); }
}

/* ------------------------------------------------------------ 開啟歌曲 */
let opening = "";   // 正在開（或最後開）的是哪一首
export async function openSong(id: string) {
  if (DELETING.has(id)) throw new Error("這首歌正在刪除");
  pause();
  endTap();   // 打到一半：問要保留還是還原，打好的時間不會無聲消失
  closeCharEdit(true);   // 快捷鍵、別的視窗換歌時輸入框還開著：下面 flushLyrics 一起存
  opening = id;
  const req = ++S.openReq, gen = libGen;   // 連點兩首時只有最後一次有效，不會歌詞和音樂對不上
  // 還沒送出的歌詞時間先存好，下面讀到的才是新的；fork（F7）：存歌詞卡住時最多等 2 秒，按了不會沒反應（沒存完的在背景繼續送）。
  // fork（F7 審查）：要開的就是還在存的那首時等存完（每次最多 15 秒）：不然讀到舊的，改完再存會蓋掉剛才的修改
  const flush = flushLyrics();
  await (LYR_SAVING.has(id) ? flush : Promise.race([flush, new Promise(ok => setTimeout(ok, 2000))]));
  let seen = lyricsSeen(id);
  const keepLang = langKeeper(id);
  let [song, pitch, lyr] = await Promise.all([
    api(`/api/songs/${id}`), api(`/api/songs/${id}/pitch`), api(`/api/songs/${id}/lyrics`),
  ]);
  while (req === S.openReq && gen === libGen && lyricsSeen(id) !== seen) {   // 重開同一首，等的時候又改過、存好了：剛讀到的可能是存之前的
    seen = lyricsSeen(id); lyr = await api(`/api/songs/${id}/lyrics`);
  }
  if (req !== S.openReq || gen !== libGen) return;   // 等待中又開了別首，或改用了別的歌曲庫（讀到的是舊歌曲庫的）
  if (DELETING.has(id)) throw new Error("這首歌正在刪除");
  keepLang(lyr);
  pause();
  endTap();   // 等的時候又在原本那首開始打點：S.song 換掉之前問
  saveEditing();   // 還按著滑鼠拖字、等的時候又打開改字框：同樣先存進原本那首
  closeFineTune();   // 逐字微調視窗開著時換歌，先關掉（還原的循環點下面會清掉）
  S.bufs = {}; S.guide = null; S.dur = 0;   // 上一首的音訊先清掉：新的這首還沒載好（或載入失敗）時按播放，不會播到上一首
  shClose();   // 分享的是上一首的錄音：關掉、放掉試聽音訊，載入中的試聽也作廢（遠端、快捷鍵、待唱清單換歌時視窗可能開著）
  keepRef();
  S.song = song; app.song = song; syncFlagBtns();
  const e = LIB.songs.find(x => x.id === id);
  if (e) { if (song.last_opened) e.last_opened = song.last_opened; e.takes = (song.takes || []).length; }   // 直播模式不重讀歌曲庫：「最近練過」「最常唱」排序要跟著變
  if (e && e.lyrics_recheck && !app.live) toast("這首重新分離後，歌詞和歌聲對不太上，建議重新匯入歌詞（搜尋線上歌詞或重新貼上）", 6000);
  played = 0; logged = null;
  S.pitch = { hop: pitch.hop, midi: Float32Array.from(pitch.midi, (v: number | null) => (v == null ? NaN : v)) };
  S.notes = pitch.notes.map(([s, e, m]: number[]) => ({ s, e, m }));
  S.autoLrc = lyr.auto;
  lyr.lrc = unsavedLyrics(id) ?? lyr.lrc;
  applyLyrState(lyr);
  S.lrc = lyr.lrc;
  setLines(lyr.lrc);
  const saved = store.get<Record<string, any>>(`song:${id}`, {});
  // 歌曲資料裡的預設 KEY 比這台電腦上次記住的新（例如剛從表單匯入或改了預設 KEY）就用預設 KEY
  const useDefault = song.key_set_at && !(saved.at > song.key_set_at * 1000);
  S.key = clamp((useDefault ? song.key : saved.key) || 0, -6, 6); S.speed = useDefault ? 1 : saved.speed || 1;
  // 2.3.4：音量不再每首各自記，一律沿用上次調的
  S.t = 0; S.loopA = S.loopB = null; S.live = []; S.take = null; S.takeBuf = null;
  resetMic(song.takes);
  // 開歌途中評分完的，工作輪詢那時通知的是上一首：再問一次，不然一直停在「評分中」
  if (song.takes?.some((t: any) => t.status === "scoring")) refreshTakes();
  computeRange();
  S.editLyr = false; S.dirty = true;
  resetPanel(id, lyr.lrc);
  app.view = "practice";
  if (song.loudness_stale) waitLoudness(id);
  await (audioLoad = loadAudio());
}

/* 整首歌的音域：用音高曲線的分布（不只音符），避免短促的高音被排除在外 */
function computeRange() {
  const vals: number[] = [];
  // 低於 D2 的多半是貝斯殘留，不算人聲；高音完整保留，低音去掉最低 1% 的雜訊
  if (S.pitch) for (const v of S.pitch.midi) if (!isNaN(v) && v >= 38) vals.push(v);
  for (const n of S.notes) if (n.m >= 38) vals.push(n.m);
  if (!vals.length) { S.range = [55 + S.key, 79 + S.key]; return; }
  vals.sort((a, b) => a - b);
  const q = (p: number) => vals[Math.min(vals.length - 1, Math.max(0, Math.floor(p * (vals.length - 1))))];
  S.range = fitSpan(q(0.01) + S.key - 2, q(0.998) + S.key + 2, 18);
}
function fitSpan(lo: number, hi: number, min: number): [number, number] {
  lo = Math.floor(lo); hi = Math.ceil(hi);
  if (hi - lo < min) { const c = (hi + lo) / 2; lo = Math.floor(c - min / 2); hi = lo + min; }
  return [lo, hi];
}

let audioLoad: Promise<void> = Promise.resolve();   // 最新一次分軌載入（開歌、換 KEY／速度都經過這裡）
/** 等到最新一次分軌載入結束：途中又換 KEY／速度，就等新的那次 */
export async function audioSettled() {
  while (S.loadingAudio) {
    const p = audioLoad;
    await p;
    if (p === audioLoad) break;
  }
}
/** fork：上次載入失敗（外接硬碟斷線、檔案剛好被占用）就再載一次，不然一直顯示載入中，要重開這首歌才會好 */
export function reloadAudio() { if (S.song && !S.loadingAudio && !S.bufs.inst) audioLoad = loadAudio(); }
let audioAbort = new AbortController();
async function loadAudio() {
  // fork：連按 KEY 時，還在下載的停掉、舊的分軌先放掉：5 分鐘的歌連按 3 次，記憶體最高少兩到四成
  audioAbort.abort();
  const { signal } = audioAbort = new AbortController();
  S.bufs = {}; S.guide = null;
  const id = S.song!.id;
  const q = `key=${S.key}&speed=${S.speed}`;
  S.loadingAudio = true;
  S.loadingText = "載入分軌…";
  const req = ++S.audioReq;   // 連續切換時，只有最後一次有效
  try {
    const v = await api(`/api/songs/${id}/variant`, { json: { key: S.key, speed: S.speed } });
    if (!v.ready) {
      const label = `KEY ${keyText(S.key)}、速度 ${Math.round(S.speed * 100)}%`;
      await waitJob(v.job, j => {
        if (req !== S.audioReq) throw Object.assign(new Error("已切換"), { cancelled: true });
        S.loadingText = j.status === "queued"
          ? `準備 ${label}：等待前面 ${j.ahead || 1} 個工作完成…`
          : `${j.step}（${Math.round(j.progress * 100)}%）　轉換這個 KEY 需要一點時間；設成預設 KEY 就會一直留著`;
      });
    }
    if (req !== S.audioReq) return;
    S.loadingText = "解碼音訊…";
    const c = ac();
    const stems = await Promise.all(["lead", "back", "inst"].map(async s => {
      const r = await fetch(`/api/songs/${id}/audio/${s}?${q}`, { signal }).catch(offline);
      if (!r.ok) throw new Error("讀不到分軌檔");
      const b = await r.arrayBuffer().catch(offline);
      if (req !== S.audioReq) throw new Error("已切換");   // 解碼停不下來：不要的不開始
      return c.decodeAudioData(b).catch(() => { throw new Error("分軌檔解不開"); });
    }));
    if (!S.song || S.song.id !== id || req !== S.audioReq) return;
    S.bufs = { lead: stems[0], back: stems[1], inst: stems[2] };
    S.dur = S.song.duration || stems[2].duration * S.speed;
    S.guide = renderGuide();
    S.loadingText = "";
  } catch (e: any) {
    if (req !== S.audioReq) return;   // 被新的切換取代：交給最新的那次處理（舊的失敗不能改掉新的狀態）
    S.bufs = {};   // 載入失敗：不要繼續播放上一個 KEY／速度的分軌（畫面已經顯示新的）
    S.loadingText = (e.cancelled ? "這個 KEY、速度的準備被取消了" : e.message.replace(/。$/, "")) + "。按「播放」再試一次";
    if (S.wantPlay) { S.wantPlay = false; toast(S.loadingText); }
  } finally {
    if (req === S.audioReq) {
      S.loadingAudio = false; S.dirty = true;
      if (S.wantPlay && S.bufs.inst && S.song?.id === id) play();   // 載入期間按過播放：現在開始
    }
  }
}

/* 旋律導引音：依音符合成，跟著 KEY 與速度 */
let GUIDE_WAVE: Float32Array | null = null;
function renderGuide() {
  if (!S.notes.length) return null;
  // 2.4.4：直接算出波形，不再替每個音符各開一個振盪器（以前開一首歌大半時間在等這個）
  const sr = 22050, W = 4096;
  if (!GUIDE_WAVE) {   // 三角波的一個週期（只留前幾個泛音，不會有雜音）
    GUIDE_WAVE = new Float32Array(W);
    for (let i = 0; i < W; i++) for (let k = 0; k < 5; k++) {
      const h = 2 * k + 1; GUIDE_WAVE[i] += 8 / (Math.PI * Math.PI) * (k % 2 ? -1 : 1) / (h * h) * Math.sin(2 * Math.PI * h * i / W);
    }
  }
  const buf = ac().createBuffer(1, Math.ceil((S.dur / S.speed + 1) * sr), sr), out = buf.getChannelData(0);
  for (const n of S.notes) {
    const s = n.s / S.speed, e = n.e / S.speed;
    if (e - s < 0.06) continue;
    const a = Math.max(0, Math.round(s * sr)), len = Math.round((e - s) * sr), b = Math.min(out.length, a + len);
    const step = 440 * Math.pow(2, (n.m + S.key - 69) / 12) / sr * W, up = 0.02 * sr, down = 0.04 * sr;
    for (let i = a, ph = 0; i < b; i++, ph += step) {
      const p = i - a, env = Math.min(1, p / up, (len - p) / down);
      out[i] += 0.175 * env * GUIDE_WAVE[ph & (W - 1)];
    }
  }
  return buf;
}

/* ------------------------------------------------------------ 播放 */
export const TRACKS = [
  { k: "lead", label: "主唱", color: "--melody" },
  { k: "back", label: "合音", color: "--muted" },
  { k: "inst", label: "伴奏", color: "--accent" },
  { k: "guide", label: "導引音", color: "--melody" },
  { k: "take", label: "我的錄音", color: "--voice" },
];
export function cur() {
  if (!S.playing) return S.t;
  return S.t + Math.max(0, ac().currentTime - S.startCtx) * S.speed;
}
/* 開始和停止各淡入淡出 5 ms，播放、跳轉、暫停、A-B 循環才不會「答」一聲。
   淡化用另一個節點（f），和音量節點互不影響；分享試聽（share.ts）也用這兩個 */
const FADE = 0.005;
// 讀到的 currentTime 可能落後音訊執行緒一個輸出緩衝（約 10 ms）：停止排在稍後，淡出才不會排到過去、變成直接切掉
const STOP_LEAD = 0.02;
export type Faded = { src: AudioBufferSourceNode; f: GainNode; when: number; end: number };
/** 從 pos 播 buf，when 開始出聲；呼叫端把回傳的 f 接下去 */
export function startFaded(buf: AudioBuffer, when: number, pos: number): Faded {
  const c = ac();
  const src = c.createBufferSource(); src.buffer = buf; src.onended = () => src.disconnect();
  const f = c.createGain(), end = when + (buf?.duration ?? 0) - pos;
  f.gain.value = 0;   // 不能靠下一行：when 的浮點數比取樣點大一點時，第一個取樣會用預設的 1 播出
  f.gain.setValueAtTime(0, when); f.gain.linearRampToValueAtTime(1, when + FADE);
  // 自己播完也淡出：「我的錄音」常停在唱到一半的地方
  f.gain.setValueAtTime(1, Math.max(when + FADE, end - FADE)); f.gain.linearRampToValueAtTime(0, Math.max(when + FADE, end));
  src.connect(f); src.start(when, pos);
  return { src, f, when, end };
}
export function fadeStop({ src, f, when, end }: Faded) {
  const soon = ac().currentTime + STOP_LEAD;
  if (when > soon) { try { src.stop(); } catch {} src.disconnect(); return; }   // 還沒出聲：直接拿掉，連按跳轉不會越疊越多
  const t = Math.max(soon, when + FADE);   // 還在淡入的等它淡完再淡出
  if (end < t + 2 * FADE) return;   // 本來就快播完了：照結尾那段淡出，這裡再排一次會把音量拉回去
  f.gain.setValueAtTime(1, t); f.gain.linearRampToValueAtTime(0, t + FADE);
  try { src.stop(t + FADE); } catch {}   // 停了以後由 onended 拆線
}
function stopNodes() {
  Object.values(S.nodes).forEach(fadeStop);
  S.nodes = {};
}
export function play() {
  if (!S.song) return;   // 歌被刪掉、換了歌曲庫：沒有東西可以播，也不要記下「載入完播放」
  if (S.loadingAudio || !S.bufs.inst) {
    // 1.4.9：剛開歌或換 KEY 時分軌還在載入，先記下來，載入完自動開始播放
    S.wantPlay = true;
    if (!S.loadingAudio) reloadAudio();
    toast("音訊載入中，好了會自動開始播放", 2000);
    return;
  }
  S.wantPlay = false;
  ac().resume();
  if (S.t >= S.dur - 0.05) S.t = 0;
  if (S.autoSkip && S.t < 0.05 && S.loopA == null) {   // 從頭播放時自動跳過前奏
    const t = introSkipTime();
    if (t != null && t >= 0.5) S.t = t;
  }
  startNodes();
}
function startNodes() {
  const c = ac();
  stopNodes();
  const now = c.currentTime + 0.06;
  // 標準化的音量在舊的淡完（最晚 35 ms）、新的還沒開始的空檔換：直接改的話，還在播的那 25 ms 會跳一下
  const gap = now - 0.01;
  if (S.bus) { S.bus.gain.setValueAtTime(busGain(), gap); syncMonGain(gap); }
  const pos = S.t / S.speed;
  const srcs: Record<string, AudioBuffer | null> = { lead: S.bufs.lead, back: S.bufs.back, inst: S.bufs.inst, guide: S.guide };
  for (const [k, buf] of Object.entries(srcs)) {
    if (!buf || pos >= buf.duration) continue;
    startNode(k, buf, now, pos);
  }
  if (S.take && S.takeBuf && S.take.pitch) {
    if (Math.abs(S.take.speed - S.speed) < 1e-3) {
      const tau = (S.t - S.take.pitch.t0) / S.speed;
      if (tau < S.takeBuf.duration) startNode("take", S.takeBuf, now + Math.max(0, -tau), Math.max(0, tau));
    }
  }
  S.startCtx = now; S.playing = true;
}
export function pause() {
  S.wantPlay = false;
  if (S.playing) S.t = cur();
  stopNodes(); S.playing = false;
  if (recording()) stopRecording();
  S.dirty = true;
}
export function seek(t: number) {
  S.t = clamp(t, 0, S.dur || 0);
  overlaySeek();
  S.live = []; judgeSeek();
  // 播放中跳到結尾：播完最後一點就停。play() 在結尾會當成從頭播，歌會繞回開頭（開著自動跳過前奏時跳到第一句）
  if (S.playing) { S.t = Math.max(0, Math.min(S.t, S.dur - 0.1)); play(); }
  if (recording()) splitRecording();   // 錄音中跳轉：從新位置重新對齊
  S.dirty = true;
}
// 重新接線（耳機接上、切換「原唱只給我聽」）：從目前位置接著播。不經過 pause()，錄音不會被停掉；
// 新的音軌 0.06 秒後才開始，位置先往前算到那時候，歌和錄音的時間軸不會錯開。
// 不用 cur()：剛按播放、原本的音軌還沒開始時它停在開頭，會多算最多 0.06 秒
function rewire() {
  if (S.playing) { S.t += (ac().currentTime + 0.06 - S.startCtx) * S.speed; startNodes(); }
}
export const togglePlay = () => (S.playing || S.wantPlay ? pause() : play());

/* 1.4.5：音量標準化。主唱／合音／伴奏先經過這條「歌曲」線路：依整首歌的響度加減音量，
   再過一個只在快爆音時才作用的限幅器。導引音和我的錄音不受影響。 */
function songBus() {
  const c = ac();
  if (!S.bus) {
    const g = c.createGain(); g.gain.value = busGain();
    const lim = c.createDynamicsCompressor();
    lim.threshold.value = -1; lim.knee.value = 0; lim.ratio.value = 20;
    lim.attack.value = 0.002; lim.release.value = 0.15;
    S.master = c.createGain(); S.master.gain.value = S.masterVol ?? 1;
    g.connect(lim).connect(S.master).connect(c.destination);
    S.bus = g;
  }
  return S.bus;
}
// 開著的音軌（音量 ≥ 50%）組合；「原唱只給我聽」時觀眾聽不到原唱，以沒有原唱的組合為準
// fork：低於 50%、但實際上比開著的那些加起來還大聲的也算：不然卡拉OK 時把伴奏拉到 45%，會照幾乎沒聲音的合音軌加到上限，一下子變得很大聲。
// 伴奏只要有開就當成 50% 來比：照實際音量比的話，拉到更低時又會換成照合音，反而變大聲
export function comboKey() {
  const keys = ["lead", "back", "inst"], combo = app.song?.combo_lufs || {};
  const vol = keys.map(k => (k === "lead" && S.leadPrivate ? 0 : S.vol[k] ?? 1));
  const power = vol.map((v, i) => { const l = combo[keys.map((_, j) => +(i === j)).join("")]; return l == null ? 0 : (keys[i] === "inst" && v ? Math.max(v, 0.5) : v) ** 2 * 10 ** (l / 10); });
  const on = vol.map(v => v >= 0.5);
  if (on.some(Boolean)) for (const i of [0, 1, 2].filter(i => !on[i]).sort((a, b) => power[b] - power[a]))
    if (power[i] > power.reduce((sum, p, j) => sum + (on[j] ? p : 0), 0)) on[i] = true;
  return on.map(Number).join("");
}
/* 1.6.5：依開著的音軌那一種組合的實際響度計算要加減多少，和伺服器端 norm_gain_db 的算法相同 */
function songNormDb() {
  const m = app.song;   // 和 S.song 是同一個物件；用 app 的，響度重算好時畫面上的數字才會跟著變
  if (!m) return 0;
  const lufs = (m.combo_lufs || {})[comboKey()];
  if (lufs == null || m.norm_target == null) return m.norm_gain_db || 0;
  const [lo, hi] = m.norm_range || [-15, 24];
  return Math.min(hi, Math.max(lo, m.norm_target - lufs));
}
/** 2.4.5：這首的分軌改過、響度正在重算：算好就換成新的音量（通常在按播放前就好了） */
export async function waitLoudness(id: string) {
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 700));
    if (S.song?.id !== id) return;
    try {
      const r = await api(`/api/songs/${id}/loudness`);
      if (r.busy) continue;
      if (S.song?.id === id && app.song && r.combo_lufs) { app.song.combo_lufs = r.combo_lufs; syncNorm(); }
    } catch { /* 讀不到就照原本的音量 */ }
    return;
  }
}
const busGain = () => Math.pow(10, (S.normVol && S.song ? songNormDb() : 0) / 20);
export function normText() {
  const db = songNormDb();
  const lufs = app.song ? ((app.song.combo_lufs || {})[comboKey()] ?? app.song.lufs) : null;
  return lufs != null ? `這首 ${lufs.toFixed(1)} LUFS，${S.normVol ? (db >= 0 ? "+" : "") + db.toFixed(1) + " dB" : "未調整"}` : "";
}
export function syncNorm() {
  if (!S.bus) return;
  const t = S.bus.context.currentTime;
  const glide = (p: AudioParam, v: number) => {
    p.cancelScheduledValues(t);   // 剛開始播放時排在空檔的舊目標作廢，不然等一下會蓋掉新的
    p.setTargetAtTime(v, t, 0.12);   // 平滑變化，不會突然跳
  };
  glide(S.bus.gain, busGain());
  if (S.mon) glide(S.mon.lead.gain, monGain());   // 耳機裡的原唱一起跟上
}
export function setNormVol(on: boolean) { S.normVol = on; store.set("normVol", on); syncNorm(); }

function startNode(k: string, buf: AudioBuffer, when: number, pos: number) {
  const c = ac();
  const n = startFaded(buf, when, pos);
  const g = c.createGain(); g.gain.value = S.vol[k] ?? 1;
  n.f.connect(g);
  const bus = songBus();
  const mon = monActive() ? S.mon : null;
  if (S.leadPrivate && (k === "lead" || k === "guide")) {          // 原唱、導引音：只進自己聽的那一路
    if (mon) g.connect(k === "lead" ? mon.lead : mon.dest);
    else ensureMonitor();   // 自己聽的那一路還沒接好（剛開程式）：先不出聲，絕不送到觀眾那邊
  }
  else if (k === "lead") g.connect(audienceOut(k, bus));
  else if (k === "guide") g.connect(audienceOut(k, c.destination));
  else if (k === "back" || k === "inst") g.connect(bus);           // 觀眾聽的混音（自己那一路也會收到一份）
  else { g.connect(c.destination); if (mon) g.connect(mon.dest); }
  S.nodes[k] = { ...n, g };
}
// 原唱、導引音給觀眾的那一路各另外經過一個節點：打開「原唱只給我聽」的當下整個拆掉，淡出中的、還在播的一起斷
let audOut: Record<string, GainNode> = {};
function audienceOut(k: string, to: AudioNode) {
  if (!audOut[k]) { audOut[k] = ac().createGain(); audOut[k].connect(to); }
  return audOut[k];
}

/* ------------------------------------------------------------ 原唱只給我聽
   觀眾：伴奏＋合音，走原本的「音樂輸出裝置」。自己：同一份混音再加上原唱和導引音，經由另一個輸出裝置（耳機）播出。
   兩路在耳機裡是同一條路徑，所以原唱和伴奏不會有時間差 */
const monActive = () => !!(S.leadPrivate && S.mon && S.mon.ok);
const monGain = () => busGain() * (S.masterVol ?? 1);   // 原唱跟著音量標準化和音量拉桿
function syncMonGain(at = 0) {   // at：什麼時候換，不給就是現在
  if (!S.mon) return;
  S.mon.lead.gain.cancelScheduledValues(at);
  S.mon.lead.gain.setValueAtTime(monGain(), at);
}
const stopMonitor = (mon = S.mon) => { if (mon) { mon.ok = false; mon.el.pause(); } };
// fork：同一時間只接一次，大家等同一個結果：各接各的話，先失敗的會把另一個接好的停掉
let monRun: Promise<boolean> | null = null;
const setupMonitor = () => monRun ??= runMonitor().finally(() => { monRun = null; });
async function runMonitor(): Promise<boolean> {
  for (;;) {
    const gen = monGen;
    try { return await connectMonitor(gen); }
    catch (e) { if (gen === monGen) { stopMonitor(); throw e; } }   // 等的時候耳機拔掉、接回來或改了設定：剛才接不上的不算，重來
  }
}
async function connectMonitor(gen: number): Promise<boolean> {
  if (!S.leadPrivate) { stopMonitor(); return false; }
  if (!MON_LABEL) throw new Error("還沒選「自己聽的裝置」：請到設定選你的耳機");
  if (MON_LABEL === OUT_LABEL) throw new Error("「自己聽的裝置」和「音樂輸出裝置」是同一個，觀眾也會聽到原唱；請到設定選不同的裝置");
  const all = await allOutputs(), same = all.filter(x => x.label === MON_LABEL);
  if (!same.length) throw new Error(`找不到自己聽的裝置「${MON_LABEL}」，請確認耳機有接上`);
  const c = ac();
  await within(sinkRun);
  if (gen !== monGen) throw new Error("裝置有變動");
  const d = monDevice(all);
  if (d ? isMusicOut(d, all) : same.every(x => isMusicOut(x, all))) throw new Error(`「${MON_LABEL}」也是系統預設的輸出裝置，和觀眾聽到的是同一個；請到設定把「音樂輸出裝置」選成別的，或關掉「原唱只給我聽」`);
  if (!d) throw new Error(`「${MON_LABEL}」不是原本接的那一個。確定是你的耳機，請到設定按「儲存」`);
  songBus();
  if (!S.mon) {
    const dest = c.createMediaStreamDestination(), lead = c.createGain(), el = new Audio();
    lead.connect(dest); S.master!.connect(dest);
    el.srcObject = dest.stream;
    el.addEventListener("error", () => { if (S.mon?.el === el) monFailed(); });
    S.mon = { dest, lead, el, ok: false };
  }
  const mon = S.mon;
  // 等太久：這一組丟掉，下次用新的重接；它晚一點才好也不會出聲
  const drop = () => { stopMonitor(mon); S.master!.disconnect(mon.dest); S.mon = null; };
  if (typeof mon.el.setSinkId !== "function") throw new Error("這個視窗不支援指定第二個輸出裝置");
  if (mon.el.error) mon.el.srcObject = mon.dest.stream;   // 耳機拔掉時壞掉的：不重新載入的話，play() 照樣成功但沒有聲音
  await within(mon.el.setSinkId(d.deviceId), drop);
  if (S.leadPrivate && gen === monGen) await within(mon.el.play(), drop);
  if (!S.leadPrivate) { stopMonitor(mon); return false; }   // 等的時候關掉了
  if (gen !== monGen) { stopMonitor(mon); throw new Error("裝置有變動"); }   // 等的時候耳機拔掉、設定改了：交給 runMonitor 重來
  if (mon.el.error) throw new Error(`「${MON_LABEL}」放不出聲音，請確認耳機有接上`);
  mon.ok = true; mon.el.muted = false; monId = d.deviceId;
  return true;
}
let monPending = false, monErr = { msg: "", at: 0 };
// 耳機沒接上時每次播放、跳轉都會再試：同一個錯誤 30 秒內只提示一次
function monToast(msg: string) {
  if (msg === monErr.msg && Date.now() - monErr.at < 30000) return;
  monErr = { msg, at: Date.now() };
  toast(msg + "。原唱和導引音目前靜音（沒有送給觀眾）", 7000);
}
const monLost = () => monToast(`自己聽的裝置「${MON_LABEL}」中斷了，請確認耳機有接上`);
// 那一路壞掉（耳機拔掉，或接回來之後才報錯）：重新接一次。5 秒內又壞就不再自己試，下次播放、跳轉時再接
function monFailed() {
  const was = S.mon!.ok, again = Date.now() - monDied < 5000;
  if (was) stopMonitor();   // 還在播的可能會改從別的裝置出來
  monDied = Date.now();
  if (again) { if (was) monLost(); return; }
  monGen++;
  if (was && S.leadPrivate) ensureMonitor();
}
function ensureMonitor() {
  if (monPending) return;
  monPending = true;
  setupMonitor().then(ok => { if (ok) { monErr = { msg: "", at: 0 }; rewire(); } })   // 接上了：之後再拔掉要再提示
    .catch(e => { if (S.leadPrivate) monToast(e.message); })
    .finally(() => { monPending = false; });
}
// fork：唱到一半拔掉耳機，瀏覽器可能改從系統預設的裝置播，觀眾就聽到原唱：馬上停掉；接回來再接上
navigator.mediaDevices?.addEventListener?.("devicechange", async () => {
  if (!ctx) return;   // 還沒放過聲音，按播放時會接
  if (S.mon) S.mon.el.muted = true;   // 查清楚之前先靜音：可能是系統預設換成了耳機，或耳機拔掉後改從別的裝置播出
  applySink(true);
  if (!S.leadPrivate || !MON_LABEL) return;
  monGen++;
  let list: MediaDeviceInfo[] | null, gen;
  do {
    gen = monGen;
    try {
      list = await allOutputs();
      if (list.some(x => x.label === MON_LABEL)) await within(sinkRun);   // 耳機不在的不等，馬上停
    } catch (e: any) { list = e.message === SLOW ? null : []; }   // 沒有回應：下面重接一次，接不上會說原因；查不到當成不在：寧可先靜音
  } while (gen !== monGen);   // 等的時候又有變動：手上是舊的清單，重查，不然會把剛接回來的停掉
  if (!S.leadPrivate) return;   // 等的時候關掉了
  const d = list && monDevice(list);
  if (!list || d) {
    if (!list || isMusicOut(d!, list)) stopMonitor();   // 音樂也從耳機播出（例如系統預設換成了它）：停掉，由 ensureMonitor 提示原因
    if (S.mon?.ok) S.mon.el.muted = false; else ensureMonitor();
    return;
  }
  if (!S.mon) return;
  const was = S.mon.ok;
  stopMonitor();
  if (was) monLost();
});
let privReq = 0;
export async function setLeadPrivate(on: boolean, quiet: boolean) {
  S.leadPrivate = on; store.set("leadPrivate", on);
  const req = ++privReq;
  if (on) { Object.values(audOut).forEach(o => o.disconnect()); audOut = {}; }   // 不等下面接耳機：按下去觀眾那邊就沒有原唱和導引音
  let ok = false;
  // 接不上時照樣保持開著：原唱靜音、不送給觀眾（說明頁的承諾），要送給觀眾得自己按掉
  if (!on) { monGen++; stopMonitor(); }
  else try { ok = await setupMonitor(); if (ok) monErr = { msg: "", at: 0 }; }
  catch (e: any) { if (req === privReq && !quiet) { monErr.at = 0; monToast(e.message); } }   // 自己按的：一定提示
  if (req !== privReq) return;   // 等耳機接好的時候又按了一次：交給那一次
  syncNorm();
  rewire();
  if (!quiet && ok) toast(`原唱只從「${MON_LABEL}」播出，觀眾那邊只有伴奏和合音`, 4000);
}
/* 音量：只影響歌曲（主唱／合音／伴奏），導引音和麥克風不受影響 */
export function setMasterVol(v: number) {
  S.masterVol = v; store.set("masterVol", v);
  if (S.master) S.master.gain.value = v;
  syncMonGain();
}

/* 隱藏功能：在「關於開發者」點 LINE Pay 圖片 10 下開啟／關閉「匯出調整後的音訊」 */
export function toggleMixExport() {
  S.mixExport = !S.mixExport; store.set("mixExport", S.mixExport);
  toast(S.mixExport ? "已開啟隱藏功能：「分軌與混音」下方可以匯出調整後的音訊" : "已關閉隱藏功能", 4000);
}

/* 跳過前奏：跳到第一句歌詞（沒有歌詞就用第一個旋律音）前 5 秒 */
function introSkipTime() {
  const first = S.lines.find(l => l.t != null && l.text && !isInfoLine(l.text, S.song));
  const t = first ? first.t : (S.notes.length ? S.notes[0].s : null);
  return t == null ? null : Math.max(0, t - 5);
}
export function skipIntro() {
  const t = introSkipTime();
  if (t == null) return toast("找不到第一句歌詞或旋律");
  if (t < 0.5) return toast("這首歌的前奏不到 5 秒，不用跳");
  seek(t);
  if (S.loopA == null) toast(`已跳到 ${fmt(t, 0)}（第一句前 5 秒）`, 2000);
}

export const SPEEDS = [0.7, 0.8, 0.9, 1, 1.1];   // 練唱畫面和逐字微調視窗共用的速度選項
export async function changeVariant(key: number, speed: number) {
  // 連續切換時前一次已經暫停：播放意圖看 wantPlay，交給最新這次
  const wasPlaying = S.playing || S.wantPlay;
  pause();   // 位置存進 S.t
  if (S.key !== clamp(key, -6, 6)) keyHintReset();
  S.key = clamp(key, -6, 6); S.speed = speed;
  saveSongPrefs();
  computeRange();
  // 載入完由 loadAudio 依 wantPlay 開始播；被取代、失敗、載入中按暫停或換歌都不會播
  S.wantPlay = wasPlaying;
  await (audioLoad = loadAudio());
}
export function saveSongPrefs() {
  store.set("lastVol", { lead: S.vol.lead, back: S.vol.back, inst: S.vol.inst, guide: S.vol.guide, take: S.vol.take });
  if (S.song) store.set(`song:${S.song.id}`, { key: S.key, speed: S.speed, at: Date.now() });
}

/* 混音 */
export const PRESETS: Record<string, Record<string, number>> = {
  orig: { lead: 1, back: 1, inst: 1, guide: 0 },
  karaoke: { lead: 0, back: 1, inst: 1, guide: 0 },
  practice: { lead: 0.25, back: 0.9, inst: 1, guide: 0.45 },
  solo: { lead: 1, back: 0, inst: 0, guide: 0 },
};
export function setVol(k: string, v: number) {
  S.vol[k] = v;
  if (S.nodes[k]) S.nodes[k].g.gain.value = v;
  syncNorm(); saveSongPrefs();
}
export function applyPreset(name: string) {
  Object.assign(S.vol, PRESETS[name]);
  for (const k of Object.keys(S.vol)) if (S.nodes[k]) S.nodes[k].g.gain.value = S.vol[k];
  syncNorm(); saveSongPrefs();
}

/* ------------------------------------------------------------ 歌詞 */
/* 依旋律音符把一句的每個字放到音上（動態規劃：字的分界盡量落在音符之間的空隙） */
export function distributeChars(line: Line, limit: number) {
  const units = line.chars ? line.chars.map(u => ({ ...u })) : splitUnits(line.text);
  const idx = units.map((u, i) => (isPunct(u.c) ? -1 : i)).filter(i => i >= 0);
  const U = idx.length;
  if (!U) return units;
  // 只用這句開始之後才開始的音符：前一句拉長的尾音不算（以前會把下一句的字畫到上一句裡）
  const notes = S.notes.filter(n => n.s > line.t - 0.15 && n.s < limit);
  const N = notes.length;
  const assign: number[] = [];
  if (N >= U) {
    const gap = (k: number) => (k === 0 ? 1 : Math.min(0.4, Math.max(0, notes[k].s - notes[k - 1].e)));
    const INF = 1e9, dp: number[][] = [], from: number[][] = [];
    for (let i = 0; i <= U; i++) { dp.push(new Array(N + 1).fill(INF)); from.push(new Array(N + 1).fill(-1)); }
    dp[0][0] = 0;
    for (let i = 1; i <= U; i++)
      for (let j = i; j <= N - (U - i); j++)
        for (let k = i - 1; k < j; k++) {
          if (dp[i - 1][k] >= INF) continue;
          const c = dp[i - 1][k] + 0.3 * (j - k - 1) - 2 * gap(k);
          if (c < dp[i][j]) { dp[i][j] = c; from[i][j] = k; }
        }
    let j = N;
    for (let i = U; i >= 1; i--) { const k = from[i][j]; assign[i - 1] = notes[Math.max(0, k)].s; j = k; }
  } else {
    // 音符比字少：沿著有聲音的時間平均分配
    const segs = N ? notes.map(n => [Math.max(n.s, line.t - 0.15), n.e]) : [[line.t, Math.max(line.t + 0.5, Math.min(limit, line.end || line.t + 3))]];
    const total = segs.reduce((a, [s0, e0]) => a + (e0 - s0), 0);
    for (let i = 0; i < U; i++) {
      let pos = (i / U) * total;
      for (const [s0, e0] of segs) { if (pos <= e0 - s0) { assign[i] = s0 + pos; break; } pos -= e0 - s0; }
      if (assign[i] == null) assign[i] = segs[segs.length - 1][1];
    }
  }
  idx.forEach((ui, k) => (units[ui].t = Math.round(assign[k] * 100) / 100));
  let last = assign[0];
  units.forEach(u => { if (u.t == null) u.t = last; else last = u.t; });
  return units;
}
export function lineLimit(i: number) {
  const l = S.lines[i], next = S.lines[i + 1];
  return next ? next.t : (l.end || l.t + 6) + 0.5;
}
// 2.4.3（上游 f3b609f）：句子時間比第一個字早 1.5 秒以上（手動打的時間太早）時，句子開頭跟著第一個字
// fork：會排到下一句後面時不動，歌詞順序和 lineIndexAt 才不會亂掉
function followFirstChar(l: Line, next = Infinity) {
  const f = l.chars!.find(u => !isPunct(u.c) && u.t != null);
  if (f && f.t! - l.t > 1.5 && f.t! < next) l.t = f.t!;
}
export function autoChars(l: Line, i: number) {
  l.chars = distributeChars({ ...l, chars: null }, lineLimit(i)); l.autoChars = true;
  followFirstChar(l, S.lines[i + 1]?.t);
}
export function setLines(text: string) {
  endDrag(); closeCharEdit();   // 改的是舊的那份
  closeFineTune();   // 整份歌詞換掉（對齊、套用候選完成）時，微調視窗的句子編號就不對了
  const timed = parseLrc(text).filter(l => l.t != null && l.text).sort((a, b) => a.t! - b.t!) as Line[];
  for (let i = timed.length - 1; i >= 0; i--) {   // 從後面往前：下一句的開頭先定下來
    const l = timed[i];
    if (l.chars) { fillCharTimes(l); followFirstChar(l, timed[i + 1]?.t); }
  }
  for (let i = 0; i < timed.length; i++) {   // 結束時間用跟過第一個字的開頭算
    const next = i + 1 < timed.length ? timed[i + 1].t : timed[i].t + 6;
    let end = timed[i].t;
    for (const n of S.notes) if (n.s >= timed[i].t - 0.1 && n.s < next) end = Math.max(end, n.e);
    timed[i].end = end > timed[i].t + 0.3 ? end : Math.min(next, timed[i].t + 4);
  }
  S.lines = timed;
  // 沒有逐字時間的句子先自動分配（只用於顯示，不寫回歌詞，除非使用者調整或按「自動分配」）
  S.lines.forEach((l, i) => { if (!l.chars) autoChars(l, i); });
  S.dirty = true;
  syncFirstLine(true);
  requestFuri();
}
export function lineIndexAt(t: number) {
  let k = -1;
  for (let i = 0; i < S.lines.length; i++) if (S.lines[i].t <= t + 0.05) k = i; else break;
  return k;
}
/* A 或 B 移動 d 秒；兩點至少隔 min 秒，不超出 from～to（預設整首歌）。已經在外面的留在原地，不會往反方向跳 */
export function nudgeLoop(e: "loopA" | "loopB", d: number, min: number, [from, to] = [0, S.dur || Infinity]) {
  const now = S[e]!, lo = e === "loopA" ? from : S.loopA! + min, hi = e === "loopA" ? Math.min(S.loopB ?? to, to) - min : to;
  S[e] = clamp(Math.round((now + d) * 100) / 100, Math.min(lo, now), Math.max(hi, now)); S.dirty = true;
}
/* 循環這一句：A 在句子開頭前 0.5 秒，B 在唱完後 0.5 秒（用 setLineEnds 算的 end）。t：句子裡的任一個時間 */
export function loopLine(t: number) {
  if (!S.song) return;   // 直播模式還沒開歌也按得到 L
  // 還沒載好不知道歌多長，起點終點沒辦法限在歌裡
  if (S.loadingAudio || !S.bufs.inst || !S.dur) { reloadAudio(); return toast("音訊載入中，好了再按", 2000); }
  // 前奏、間奏或停在曲名／作詞這種資訊行上：循環下一句真正的歌詞
  let k = Math.max(0, lineIndexAt(t + 0.05));
  while (k < S.lines.length && (!S.lines[k].text || isInfoLine(S.lines[k].text, S.song))) k++;
  const l = S.lines[k];
  if (!l) return toast(S.lines.length ? "後面沒有可以循環的歌詞" : NO_TIMES);
  if (l.t >= S.dur - 0.1) return toast("這一句的時間超出歌曲長度，先調整歌詞時間");   // 錯版時間軸：不設倒過來的循環
  const b = Math.min(S.dur, (l.end ?? l.t + 4) + 0.5), a = Math.max(0, Math.min(l.t - 0.5, b - 1));   // 曲尾很短的一句：A 往前，至少循環 1 秒
  S.loopA = a; S.loopB = b;
  seek(a); if (!S.playing) play();
  S.dirty = true;
  toast(`循環「${l.text.slice(0, 14)}${l.text.length > 14 ? "…" : ""}」，按 L 或循環按鈕取消`, 2500);
}
export function toggleLoopLine() {
  if (S.loopA != null) { S.loopA = S.loopB = null; S.dirty = true; return toast("已取消循環", 1500); }
  loopLine(cur());
}
export function setLineEnds() {
  S.lines.sort((a, b) => a.t - b.t);
  S.lines.forEach((l, i) => {
    const next = S.lines[i + 1]?.t ?? l.t + 6;
    let end = l.chars ? l.chars[l.chars.length - 1].t! + 0.3 : l.t;
    for (const n of S.notes) if (n.s >= l.t - 0.1 && n.s < next) end = Math.max(end, n.e);
    l.end = Math.min(Math.max(end, l.t + 0.3), next + 0.5);
  });
}

/* ------------------------------------------------------------ 畫面（PracticeView 掛載時提供元素） */
type Els = {
  charEdit: HTMLInputElement;
  roll: HTMLCanvasElement; hud: HTMLElement; lyr: HTMLElement; lyrNow: HTMLElement; lyrCount: HTMLElement;
  lyrPrev: HTMLElement; lyrNext: HTMLElement; lyrNext2: HTMLElement; lyrNext3: HTMLElement;
  time: HTMLElement; seek: HTMLInputElement; view: HTMLElement;
};
let E: Els | null = null;
let seeking = false;   // 按著進度條
export function bindEls(els: Els) {
  E = els;
  // 拖進度條時不要被播放位置拉回去；只看有沒有按著，不看焦點：點過之後焦點還在，條子會不動
  els.seek.addEventListener("pointerdown", e => { if (!e.button) seeking = true; });   // 右鍵不算：拖出去放開時收不到 pointerup
  els.charEdit.addEventListener("compositionstart", () => (composing = true));
  els.charEdit.addEventListener("compositionend", () => (composing = false));
  onRelease(() => { if (seeking) { seeking = false; S.dirty = true; } });
  new ResizeObserver(() => (S.dirty = true)).observe(els.roll);
  new ResizeObserver(() => fitLyrNow()).observe(els.lyr);
  // 換字型、字型晚到時歌詞區大小可能不變，上面兩個不會觸發：字級、換行、鎖住的高度都要重量
  new MutationObserver(resetLyrNodes).observe(document.documentElement, { attributeFilter: ["data-font"] });
  document.fonts.addEventListener("loadingdone", resetLyrNodes);
  addEventListener("resize", () => (S.dirty = true));   // 歌詞區高度鎖住時，只改視窗高度不會觸發上面兩個
  requestAnimationFrame(frame);
  setInterval(playbackTick, 250);   // fork（F2）
  addEventListener("pagehide", overlayLeave);
}

export let colors: Record<string, string> = {};
export function readColors() {
  const cs = getComputedStyle(document.documentElement);
  for (const k of ["bg", "panel", "ink", "muted", "line", "lane", "lane-k", "melody", "voice", "good", "bad", "accent", "shade"]) colors[k] = cs.getPropertyValue(`--${k}`).trim();
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { readColors(); S.dirty = true; });

const KEYW = 40, TOP = 22;
type Geom = { W: number; H: number; t: number; left: number; lo: number; hi: number; rowH: number; x: (t: number) => number; tx: (x: number) => number; y: (m: number) => number };
function geom(): Geom {
  const cv = E!.roll;
  const W = cv.clientWidth, H = cv.clientHeight;
  // 拖曳播放線時畫面不捲動，線跟著滑鼠；放開後線才回到左側三成
  const span = S.zoom, sk = drag?.kind === "seek" ? drag : null, t = sk?.t ?? cur();
  const left = sk ? sk.left : t - span * 0.3;
  const [lo, hi] = S.range;   // 整首歌固定的音域，不隨播放上下移動
  const rowH = (H - TOP) / (hi - lo + 1);
  return {
    W, H, t, left, lo, hi, rowH,
    x: tt => KEYW + ((tt - left) / span) * (W - KEYW),
    tx: x => left + ((x - KEYW) / (W - KEYW)) * span,
    y: m => TOP + (hi - m + 0.5) * rowH,
  };
}
export function refAt(t: number) {
  if (!S.pitch) return NaN;
  const i = Math.round(t / S.pitch.hop);
  return i >= 0 && i < S.pitch.midi.length ? S.pitch.midi[i] + S.key : NaN;
}
export const fold = (d: number) => d - 12 * Math.round(d / 12);

function draw() {
  const cv = E!.roll;
  if (!colors.panel) readColors();
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d")!;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  const G = geom(), C = colors;
  g.fillStyle = C.panel; g.fillRect(0, 0, W, H);

  // 琴鍵列
  for (let m = Math.floor(G.lo) - 1; m <= Math.ceil(G.hi) + 1; m++) {
    const y = G.y(m) - G.rowH / 2;
    const pc = ((m % 12) + 12) % 12;
    const black = [1, 3, 6, 8, 10].includes(pc);
    g.fillStyle = black ? C["lane-k"] : C.lane;
    g.fillRect(KEYW, y, W - KEYW, G.rowH + 0.5);
    if (pc !== 0 && !black && G.rowH >= 15) {
      g.fillStyle = C.muted; g.globalAlpha = 0.55; g.font = "10px ui-monospace, Consolas, monospace"; g.textBaseline = "middle";
      g.fillText(noteName(m), 8, G.y(m)); g.globalAlpha = 1;
    }
    if (pc === 0) {
      g.fillStyle = C.line; g.fillRect(KEYW, y + G.rowH - 1, W - KEYW, 1);
      g.fillStyle = C.muted; g.font = "11px ui-monospace, Consolas, monospace"; g.textBaseline = "middle";
      g.fillText(noteName(m), 6, G.y(m));
    }
  }
  g.fillStyle = C.panel; g.fillRect(0, 0, KEYW, TOP);
  g.fillStyle = C.line; g.fillRect(KEYW - 1, TOP, 1, H - TOP);

  // 卷軸區域裁切，避免音符蓋到琴鍵欄
  g.save(); g.beginPath(); g.rect(KEYW, TOP, W - KEYW, H - TOP); g.clip();

  // 時間格線
  const t0 = Math.ceil(G.left), t1 = G.left + S.zoom;
  g.font = "10px ui-monospace, Consolas, monospace"; g.textBaseline = "alphabetic";
  for (let s = Math.max(0, t0); s <= t1; s++) {
    const x = G.x(s);
    g.fillStyle = C.shade; g.fillRect(x, TOP, 1, H - TOP);
    if (s % 5 === 0) { g.fillStyle = C.muted; g.fillText(fmt(s, 0), x + 3, H - 4); }
  }

  // A–B 循環
  if (S.loopA != null) {
    const xa = G.x(S.loopA), xb = S.loopB != null ? G.x(S.loopB) : G.x(cur());
    g.fillStyle = C.melody; g.globalAlpha = 0.08; g.fillRect(xa, TOP, xb - xa, H - TOP); g.globalAlpha = 1;
    g.fillStyle = C.melody; g.fillRect(xa, TOP, 1.5, H - TOP);
    if (S.loopB != null) g.fillRect(xb, TOP, 1.5, H - TOP);
  }

  // 原唱音符（區塊）
  const blocks = S.melMode !== "curve", curveOnly = S.melMode === "curve", blocksOnly = S.melMode === "blocks";
  if (blocks) for (const n of S.notes) {
    if (n.e < G.left || n.s > t1) continue;
    const m = n.m + S.key, x0 = G.x(n.s), x1 = G.x(n.e), y = G.y(m);
    const active = G.t >= n.s && G.t < n.e;
    g.fillStyle = C.melody; g.globalAlpha = blocksOnly ? (active ? 0.95 : 0.6) : (active ? 0.5 : 0.22);
    roundRect(g, x0, y - G.rowH * 0.42, Math.max(2, x1 - x0 - (blocksOnly ? 2 : 0)), G.rowH * 0.84, 3); g.fill();
    g.globalAlpha = 1;
    if (x1 - x0 > (blocksOnly ? 20 : 30) && G.rowH > 11) {
      g.fillStyle = blocksOnly ? C.panel : C.ink; g.font = `${blocksOnly ? "600 " : ""}10px ui-monospace, Consolas, monospace`; g.textBaseline = "middle";
      g.fillText(noteName(m), x0 + 4, y);
    }
  }

  // 原唱音高曲線（原聲）
  if (S.pitch && !blocksOnly) {
    const hop = S.pitch.hop, a = Math.max(0, Math.floor(G.left / hop)), b = Math.min(S.pitch.midi.length - 1, Math.ceil(t1 / hop));
    g.strokeStyle = C.melody; g.lineWidth = curveOnly ? 2.6 : 1.6; g.beginPath();
    let pen = false;
    for (let i = a; i <= b; i++) {
      const v = S.pitch.midi[i];
      if (isNaN(v)) { pen = false; continue; }
      const x = G.x(i * hop), y = G.y(v + S.key);
      pen ? g.lineTo(x, y) : g.moveTo(x, y); pen = true;
    }
    g.stroke();
  }

  // 選取的錄音
  if (S.take && S.take.pitch && S.take.pitch.midiArr) {
    const p = S.take.pitch, arr = p.midiArr;
    const a = Math.max(0, Math.floor((G.left - p.t0) / p.hop)), b = Math.min(arr.length - 1, Math.ceil((t1 - p.t0) / p.hop));
    drawVoice(g, G, i => p.t0 + i * p.hop, i => arr[i], a, b, 1.8, 0.75, false, S.take.octave || 0);
  }
  // 即時麥克風
  if (S.live.length) drawVoice(g, G, i => S.live[i].t, i => S.live[i].m ?? NaN, 0, S.live.length - 1, 2.6, 1, true);

  // 旋律上的逐字歌詞
  S.charHits = [];
  if (S.showLyr) drawCharLyrics(g, G, t1);

  g.restore();

  // 歌詞標記
  g.fillStyle = C.panel; g.fillRect(KEYW, 0, W - KEYW, TOP);
  g.fillStyle = C.line; g.fillRect(KEYW, TOP - 1, W - KEYW, 1);
  g.font = "12px " + fonts().body; g.textBaseline = "middle";
  S.lineHits = [];
  for (const l of S.lines) {
    if (l.end! < G.left || l.t > t1) continue;
    const x = G.x(l.t);
    S.lineHits.push({ x, line: l });
    const handle = S.editLyr;
    const held = drag && drag.kind === "line" && drag.line === l;
    g.fillStyle = handle ? C.melody : C.muted;
    g.fillRect(x - (handle ? 1 : 0), 2, handle ? 3 : 1, TOP - 4);
    if (held) { g.globalAlpha = 0.35; g.fillRect(x - 0.5, TOP, 1, H - TOP); g.globalAlpha = 1; }   // 拖曳中：往下畫一條參考線對旋律
    g.fillStyle = C.muted;
    g.save(); g.beginPath(); g.rect(x, 0, Math.max(0, G.x(l.end!) - x + 40), TOP); g.clip();
    g.fillText(l.text, x + 4, TOP / 2); g.restore();
  }

  // 播放線
  const px = G.x(G.t);
  g.fillStyle = C.ink; g.fillRect(px - 0.75, 0, 1.5, H);

  updateHud(G.t);
}
function noteAt(t: number, near = 0) {
  let best: Note | null = null, bd = Infinity;
  for (const n of S.notes) {
    if (t >= n.s - 0.04 && t < n.e) return n;
    const d = t < n.s ? n.s - t : t - n.e;
    if (d < bd) { bd = d; best = n; }
  }
  return bd <= near ? best : null;   // 字不在任何音符上時，用附近的音符決定高度
}
function drawCharLyrics(g: CanvasRenderingContext2D, G: Geom, t1: number) {
  const C = colors;
  const fs = Math.round(S.lyrSize || 18);
  g.font = `${fs}px ${fonts().lyric}`;
  g.textBaseline = "alphabetic"; g.textAlign = "center"; g.lineJoin = "round";
  const placed: { x0: number; x1: number; y: number }[] = [];
  for (const l of S.lines) {
    if (!l.chars || l.end! < G.left - 1 || l.t > t1 + 1) continue;
    l.chars.forEach((u: Unit, i) => {
      const ut = u.t!;
      if (isPunct(u.c) || ut < G.left - 1 || ut > t1 + 1) return;
      const n = noteAt(ut + 0.02, 0.8);
      const m = n ? n.m + S.key : refAt(ut + 0.05);
      const x = G.x(ut) + (u.c.length === 1 ? fs * 0.5 : 0);
      let y = isNaN(m) ? TOP + fs + 4 : Math.max(TOP + fs + 2, G.y(m) - G.rowH * 0.42 - 4);
      const half = g.measureText(u.c).width / 2 + 1;
      // 兩個字靠太近會疊在一起：先往上錯開，上面沒空間（會被頂端的句子列蓋住）就改往音符下方放。
      // 2.4.2（上游 2237533）：以前最多往上疊三層，高音的字會被推出畫面而「消失」
      const hit = (yy: number) => placed.some(b => x - half < b.x1 && x + half > b.x0 && Math.abs(b.y - yy) < fs * 0.9);
      if (hit(y)) {
        const top = TOP + fs + 2, bot = G.H - 6, step = fs + 2;
        const tries = [y - step, y - 2 * step, y + step + G.rowH, y + 2 * step + G.rowH, y - 3 * step, y + 3 * step + G.rowH]
          .filter(v => v >= top && v <= bot);
        const free = tries.find(v => !hit(v));
        if (free != null) y = free;
      }
      placed.push({ x0: x - half, x1: x + half, y });
      const sung = S.charColor && G.t >= ut;
      g.lineWidth = 3.5; g.strokeStyle = C.panel; g.strokeText(u.c, x, y);
      g.fillStyle = sung ? C.melody : C.ink; g.fillText(u.c, x, y);
      const w = g.measureText(u.c).width;
      S.charHits.push({ x0: x - w / 2 - 3, x1: x + w / 2 + 3, y0: y - fs, y1: y + 4, line: l, i });
      if (S.editLyr) { g.fillStyle = C.melody; g.fillRect(G.x(ut) - 0.5, y + 2, 1, 5); }
    });
  }
  g.textAlign = "left";
}
function drawVoice(g: CanvasRenderingContext2D, G: Geom, tAt: (i: number) => number, mAt: (i: number) => number, a: number, b: number,
  width: number, alpha: number, liveMode: boolean, octave = 0) {
  // 你和原唱可能差八度（例如男生唱女生的 KEY）。有原唱音的地方換算到原唱的八度；
  // 原唱沒有音的空檔（句尾拖長、換氣前後）沿用上一次的換算，不會掉到畫面外變成垂直線。
  g.lineWidth = width; g.globalAlpha = alpha; g.lineCap = "round";
  let shift = liveMode ? (S.liveShift ?? 0) : octave * 12;
  let prev: { t: number; s: number } | null = null;
  for (let i = a; i <= b; i++) {
    const t = tAt(i), m = mAt(i);
    if (isNaN(m)) { prev = null; continue; }
    const ref = refAt(t);
    if (!isNaN(ref)) shift = 12 * Math.round((m - ref) / 12);
    const shown = m - shift;
    // 顏色：和評分一樣，前後 0.1 秒內有對到原唱的音（±50 音分）就算準
    let best = Infinity;
    for (const dt of [0, -0.05, 0.05, -0.1, 0.1]) {
      const r = refAt(t + dt);
      if (!isNaN(r)) best = Math.min(best, Math.abs(fold(m - r)));
      if (best <= 0.5) break;
    }
    const ok = best <= 0.5 || best === Infinity;
    // 一瞬間跳超過 3 個半音或中斷太久：斷開，不畫垂直的線
    if (prev && Math.abs(shown - prev.s) <= 3 && !(liveMode && t - prev.t > 0.12)) {
      g.strokeStyle = ok ? colors.voice : colors.bad;
      g.beginPath(); g.moveTo(G.x(prev.t), G.y(prev.s)); g.lineTo(G.x(t), G.y(shown)); g.stroke();
    }
    prev = { t, s: shown };
  }
  if (liveMode) S.liveShift = shift;
  g.globalAlpha = 1;
}
function roundRect(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
}
let hudLast = "";
function updateHud(t: number) {
  const ref = refAt(t);
  const parts = [`<span>目標</span><b>${isNaN(ref) ? "—" : noteName(ref)}</b>`];
  if (S.mic) {
    const m = S.liveNow;
    let txt = "—";
    if (m != null) {
      if (!isNaN(ref)) { const d = fold(m - ref) * 100; txt = `${noteName(ref + d / 100)} ${d >= 0 ? "+" : ""}${Math.round(d)}¢`; }
      else txt = noteName(m);
    }
    parts.push(`<span>你</span><b>${txt}</b>`);
  }
  const html = parts.join("");   // 內容只有音名和數字，沒有使用者文字
  if (hudLast !== html) { E!.hud.innerHTML = html; hudLast = html; }
}

/* 1.6.5：正在唱的那句太長、超出歌詞區寬度時自動縮小字體（視窗變窄、放大字體時也會重算） */
export function fitLyrNow() {
  if (!E) return;
  const el = E.lyrNow, box = E.lyr;
  el.style.fontSize = "";
  el.classList.remove("wrap");
  const cs = getComputedStyle(box);
  const avail = box.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 4;
  const w = el.scrollWidth;
  if (avail > 40 && w > avail) {
    const size = parseFloat(getComputedStyle(el).fontSize) * avail / w;
    // fork：再縮下去會比下一句還小、看不清楚：停在比下一句大一點的字級，改成換行
    const min = parseFloat(getComputedStyle(E.lyrNext).fontSize) * 1.15;
    if (size < min) el.classList.add("wrap");
    el.style.fontSize = Math.max(size, min).toFixed(2) + "px";
  }
  wrapRows = el.classList.contains("wrap") ? rowsOf(el) : [];
  nowEdges = undefined;
  trimLyr();
  S.dirty = true;   // 上色範圍要照新的排版重算：暫停時沒有別的事會重畫
}
// fork：換行後的逐字上色。整句當成接起來的一條長度，唱到 p（0～1）時，上面幾行全亮、目前這行亮到一半
type Row = { left: number; top: number; bottom: number; right: number };
let wrapRows: Row[] = [];
let nowEdges: number[] | null | undefined;   // 目前這句的 unitEdges；undefined＝排版變過，用到時再量
function rowsOf(el: HTMLElement): Row[] {
  const o = el.getBoundingClientRect(), rows: Row[] = [];
  for (const r of el.querySelector<HTMLElement>(".base")!.getClientRects()) {
    const last = rows[rows.length - 1], mid = r.top - o.top + r.height / 2;
    if (last && mid < last.bottom) {   // 同一行（注音會把一行切成好幾塊）
      last.left = Math.min(last.left, r.left - o.left); last.right = Math.max(last.right, r.right - o.left);
      last.top = Math.min(last.top, r.top - o.top); last.bottom = Math.max(last.bottom, r.bottom - o.top);
    } else rows.push({ left: r.left - o.left, right: r.right - o.left, top: r.top - o.top, bottom: r.bottom - o.top });
  }
  return rows;
}
export function wrapClip(rows: Row[], p: number) {   // export：給 scripts/check-engine.mts
  if (p >= 1) return "none";
  let left = p * rows.reduce((a, r) => a + r.right - r.left, 0), k = 0;
  while (k < rows.length - 1 && left > rows[k].right - rows[k].left) { left -= rows[k].right - rows[k].left; k++; }
  const x = (rows[k].left + left).toFixed(1) + "px", top = k ? rows[k - 1].bottom.toFixed(1) + "px" : "-1em";   // 注音在字的上面，算在自己那一行
  const bottom = k === rows.length - 1 ? "calc(100% + .3em)" : rows[k].bottom.toFixed(1) + "px";
  return `polygon(0 -1em, ${k ? "100% -1em, 100%" : x} ${top}, ${x} ${top}, ${x} ${bottom}, 0 ${bottom})`;
}
function paintFill(el: HTMLElement, p: number) {
  el.style.setProperty("--p", (p * 100).toFixed(1) + "%");
  const fill = el.querySelector<HTMLElement>(".fill")!, clip = wrapRows.length ? wrapClip(wrapRows, p) : "";
  if (fill.style.clipPath !== clip) fill.style.clipPath = clip;
}
// fork：直播模式歌詞區高度固定：上一句太長、把正在唱的那句擠出去時先不顯示上一句；下一句只露放得下的整行；後面第二、三句放不下就不顯示，不要露出半行
function trimLyr() {
  const box = E!.lyr, prev = E!.lyrPrev, next = E!.lyrNext;
  const out = (n: HTMLElement) => n.offsetTop + n.offsetHeight > box.clientHeight + 1;
  prev.style.display = next.style.maxHeight = next.style.overflow = "";
  if (out(E!.lyrNow)) prev.style.display = "none";
  if (out(next)) {
    const line = parseFloat(getComputedStyle(next).lineHeight), rows = Math.floor((box.clientHeight - next.offsetTop) / line);
    if (rows > 0) { next.style.maxHeight = rows * line + "px"; next.style.overflow = "hidden"; }
  }
  for (const n of [next, E!.lyrNext2, E!.lyrNext3]) n.style.visibility = out(n) ? "hidden" : "";
}
// fork：每個字的左緣佔整行寬度的比例（最後補 1），上色照字的實際寬度走：中英混排、注音的字不一樣寬。
// 換行時（wrapRows）照 wrapClip 的算法：各行接起來的一條長度。
// 找不到字時回 null，改用平均寬度。和 static/overlay.html 的 unitEdges 同一套（那邊不換行），要一起改
function unitEdges(base: HTMLElement, units: string[]): number[] | null {
  const W = base.getBoundingClientRect();
  if (!units.length || !W.width) return null;
  const nodes: [Text, number][] = [], walk = document.createTreeWalker(base, NodeFilter.SHOW_TEXT);
  let text = "", at = 0;
  while (walk.nextNode()) {
    const n = walk.currentNode as Text;
    if (n.parentElement!.tagName !== "RT") { nodes.push([n, text.length]); text += n.data; }
  }
  const range = document.createRange(), out: number[] = [];
  const o = base.parentElement!.getBoundingClientRect(), total = wrapRows.reduce((a, r) => a + r.right - r.left, 0);
  for (const u of units) {
    const s = text.indexOf(u, at);
    if (s < 0) return null;
    at = s + u.length;
    const [n, from] = nodes.find(([n, from]) => s < from + n.data.length)!;
    const ruby = s === from ? n.parentElement!.closest("ruby") : null;   // 注音比字寬：從注音的左緣開始
    range.setStart(n, s - from); range.setEnd(n, Math.min(n.data.length, at - from));
    if (!wrapRows.length) { out.push(((ruby || range).getBoundingClientRect().left - W.left) / W.width); continue; }
    const r = [...(ruby || range).getClientRects()].find(r => r.width);
    if (!r) return null;
    const row = wrapRows.findIndex(w => r.top - o.top + r.height / 2 < w.bottom), k = row < 0 ? wrapRows.length - 1 : row;   // 比最後一行還低：算最後一行
    out.push((wrapRows.slice(0, k).reduce((a, w) => a + w.right - w.left, 0) + r.left - o.left - wrapRows[k].left) / total);
  }
  out[0] = 0; out.push(1);
  return out;
}
const lyrKey = new WeakMap<HTMLElement, string>();
function setLyrNode(node: HTMLElement, text: string, li: number | null) {   // 回傳有沒有換字
  const h = furiHTML(text, li), key = (h ? kanaSig() + "|" + li : "T") + text;
  if (lyrKey.get(node) === key) return false;
  lyrKey.set(node, key);
  if (h) node.innerHTML = h; else node.textContent = text;
  return true;
}
// 讀音設定變了：下次畫面更新時每一行重畫
export function resetLyrNodes() {
  if (E) for (const n of [E.lyrNow, E.lyrPrev, E.lyrNext, E.lyrNext2, E.lyrNext3]) lyrKey.delete(n);
  lockKey = null;
  S.dirty = true;
}
// fork：各句長短不同時歌詞區高度跟著變，下面的控制列上下跳。把整首量一遍，固定成最高的那個高度。
// 直播模式（寬度超過 760px）的歌詞區高度本來就固定；更窄時版面隨內容長高（style.css），照樣要鎖。shortcut: 逐句量，幾百句的歌拉視窗寬度時會頓；要更快就只量最長的幾句
let lockKey: string | null = null, typing: number | undefined;
export function holdLyrHeight() {   // 在文字框打字：每個字都量整首會頓，停手 0.3 秒後才量
  clearTimeout(typing);
  typing = window.setTimeout(() => { typing = undefined; S.dirty = true; }, 300);
}
function lockLyrHeight() {
  const box = E!.lyr;
  const fixed = () => app.live && !matchMedia("(max-width: 760px)").matches;
  const key = () => fixed() ? "" : [box.clientWidth, innerHeight, app.live, S.lyrScale, S.showMel, document.documentElement.dataset.font, kanaSig(), ...S.lines.map(l => l.text)].join("\n");
  if (typing || key() === lockKey) return;
  const top = scrollY;
  box.style.minHeight = "";
  let max = 0;
  if (!fixed()) {
    lyrKey.delete(E!.lyrNow);   // 正停在某一句時它的字沒換，不重跑 fitLyrNow 會量到舊字級、舊換行
    S.lines.forEach((l, i) => { updateLyrics(-1, i); max = Math.max(max, box.offsetHeight); });   // 直接指定第幾句：兩句太近時照時間找會跳過前一句。時間給 -1：只量高度，不逐字量上色位置
  }
  if (max) box.style.minHeight = max + "px";
  if (scrollY !== top) scrollTo(scrollX, top);   // 量的途中頁面變短，捲在底部附近時會被往上拉
  lockKey = key();   // 鎖完再記寬度：頁面捲軸出現或消失不會讓它每幀重量
}
function updateLyrics(t: number, i = lineIndexAt(t)) {
  // 三行：上一句、正在唱的、下一句。正在唱的那句會一直留到下一句開始，時間不準時也不會跑掉看不到
  const now = i >= 0 ? S.lines[i] : null;
  const prev = i > 0 ? S.lines[i - 1] : null;
  const next = S.lines[i + 1] || null;
  const el = E!.lyrNow;
  const text = now ? now.text : "";
  const sung = now?.chars?.filter(u => !isPunct(u.c)) || [];   // fork：標點不唱：不單獨上色，跟著前一個字
  const units = sung.map(u => u.c);
  // 逐字的切法變了，每個字的位置也要重量
  const h = furiHTML(text, i), key = JSON.stringify(units) + (h ? kanaSig() + "|" + i : "T") + text;
  let changed = lyrKey.get(el) !== key;
  if (changed) {
    lyrKey.set(el, key);
    for (const c of [el.querySelector<HTMLElement>(".base")!, el.querySelector<HTMLElement>(".fill")!]) h ? (c.innerHTML = h) : (c.textContent = text);
    for (const r of el.querySelectorAll<HTMLElement>(".base ruby[data-b]")) { r.tabIndex = 0; r.setAttribute("role", "button"); }   // 目前這句的讀音也能用鍵盤改；上色用的那份是裝飾，不給焦點
    fitLyrNow();
  }
  let p = now ? clamp((t - now.t) / Math.max(0.3, now.end! - now.t), 0, 1) : 0;
  if (now && sung.length) {   // 有逐字時間時，跟著每個字變色
    const u = sung, n = u.length;
    let k = 0; while (k < n && u[k].t! <= t) k++;
    const nextT = k < n ? u[k].t! : Math.max(now.end!, (u[n - 1].t || now.t) + 0.3);
    const prevT = k > 0 ? u[k - 1].t! : now.t;
    const f = clamp((t - prevT) / Math.max(0.05, nextT - prevT), 0, 1);
    const at = (x: number) => (nowEdges ? nowEdges[x] : x / n);
    if (k && nowEdges === undefined) nowEdges = unitEdges(el.querySelector<HTMLElement>(".base")!, units);
    p = k === 0 ? 0 : at(k - 1) + f * (at(k) - at(k - 1));
  }
  paintFill(el, S.charColor ? p : 0);
  const five = !S.showMel || app.live;   // 只看歌詞時、直播模式：一次顯示五行
  const more: [HTMLElement, Line | null][] = five ? [[E!.lyrNext2, S.lines[i + 2] || null], [E!.lyrNext3, S.lines[i + 3] || null]] : [];
  for (const [node, l] of [[E!.lyrPrev, prev], [E!.lyrNext, next], ...more] as [HTMLElement, Line | null][]) {
    const ll = l || (node === E!.lyrNext && !now ? S.lines[0] : null);
    if (setLyrNode(node, ll ? ll.text : "", ll ? S.lines.indexOf(ll) : null)) changed = true;
  }
  if (changed) trimLyr();   // 任一行換過字（前奏、連續相同的句子時「目前這句」不會變）：重新看後面幾句放不放得下
}

/* 前奏倒數：第一句前、或長間奏之後，下一句開口前 3 秒顯示 3、2、1 */
function updateCountdown(t: number) {
  const el = E!.lyrCount;
  let show = "";
  if (S.playing && S.lines.length) {
    const k = lineIndexAt(t) + 1;
    if (k < S.lines.length) {
      const prevEnd = k > 0 ? (S.lines[k - 1].end || S.lines[k - 1].t) : 0;
      const dt = (S.lines[k].t - t) / (S.speed || 1);
      if (dt > 0 && dt <= 3 && (k === 0 || S.lines[k].t - prevEnd >= 5)) show = String(Math.ceil(dt));
    }
  }
  if (el.textContent !== show) { el.textContent = show; el.hidden = !show; if (show) { el.classList.remove("pulse"); void el.offsetWidth; el.classList.add("pulse"); } }
}

/* 直播歌單：不管是不是直播模式，一首歌播放超過 30 秒就記一筆（2.3.0） */
let played = 0, logged: string | null = null, lastTick = 0;
// 刪除或結束一場之後，正在播的這首可以再記一次
export function resetSetlistLog() { logged = null; }
export function setlistTick() {   // export：給 scripts/check-engine.mts
  const now = performance.now();
  // fork（Codex 全面審查）：上限 1.5 秒：視窗藏起來又靜音時計時器每秒才一次，原本的 0.5 秒會少算一半；睡眠喚醒的大跳躍照樣不算
  const dt = lastTick ? Math.min(1.5, (now - lastTick) / 1000) : 0;
  lastTick = now;
  if (!S.playing || !S.song) return;
  if (logged === S.song.id) return;
  played += dt;
  if (played < 30) return;
  logged = S.song.id;
  const id = S.song.id, gen = libGen;
  api("/api/setlist/add", { json: { id, title: S.song.title, artist: S.song.artist || "", key: S.key, played } }).then(() => {
    // 直播模式不重讀歌曲庫：「最近練過」「最常唱」排序要跟著變
    // shortcut: 後端同一首十分鐘內不重複記，這裡照樣加一，重讀歌曲庫前次數可能多一；要精確得讓後端回傳次數
    const e = libGen === gen && LIB.songs.find(x => x.id === id);   // 中途換了歌曲庫：同編號的不一定是同一首
    if (e) { e.sung = (e.sung || 0) + 1; e.last_sung = Date.now() / 1000; }
  }).catch(() => {});
}

// fork（F9）：字型只在切換字型時重讀；每幀讀 getComputedStyle，又緊接在改畫面之後，會強制重算樣式
const FONTS = { key: null as string | null, body: "", lyric: "" };
export function fonts() {   // export：給 scripts/check-engine.mts
  const k = document.documentElement.dataset.font || "";
  if (FONTS.key !== k) {
    FONTS.key = k; FONTS.body = getComputedStyle(document.body).fontFamily;
    FONTS.lyric = getComputedStyle(document.documentElement).getPropertyValue("--lyric");
  }
  return FONTS;
}

// 播放中唱到 t 秒時要做的事：過了 B 點跳回 A 點（loop）、唱完（end）。export：給 scripts/check-engine.mts
export function playbackStep(t: number, loopA: number | null, loopB: number | null, dur: number) {
  if (loopA != null && loopB != null && (t >= loopB || (t >= dur && loopA < dur - 0.05))) return "loop";   // B 超過歌曲結尾：唱完就跳回 A
  return t >= dur ? "end" : null;
}

let lastTimeText = "";
// fork（F2）：歌曲結束、A-B 循環、直播歌單、預先準備下一首、直播歌詞同步不能只靠畫面更新：視窗被蓋住時畫面更新會暫停，啟動時另外每 250 ms 跑一次
export function playbackTick() {   // export：給 scripts/check-engine.mts
  if (S.playing) {
    const step = playbackStep(cur(), S.loopA, S.loopB, S.dur);
    if (step === "loop") { S.t = S.loopA!; S.live = []; judgeLoop(); play(); if (recording()) splitRecording(); }
    else if (step === "end" && !seeking) { pause(); S.t = S.dur; queueAtEnd(); }
    S.dirty = true;
  }
  setlistTick();
  if (S.playing) queuePrefetch(cur());
  overlaySync();
}
export function frame() {   // export：給 scripts/check-engine.mts
  requestAnimationFrame(frame);   // fork（F1）：先排下一幀：中間任何一步丟一次例外，畫面、A-B 循環、歌曲結束偵測、直播歌詞同步都不會停住
  playbackTick();
  micFrame();
  dragFollow();
  if (S.dirty && practiceShown() && E) {
    S.dirty = false;
    const t = Math.min(cur(), S.dur || 0);   // 按著進度條停在結尾時，時間不超過歌長
    if (S.showMel) draw();
    lockLyrHeight(); updateLyrics(t); updateCountdown(t);
    const tt = `${fmt(t)} / ${fmt(S.dur || 0, 0)}`;
    if (tt !== lastTimeText) { E.time.textContent = tt; lastTimeText = tt; }
    if (!seeking) E.seek.value = String(t);
  }
}

/* 卷軸操作：一般模式點一下跳到該時間；調整模式可拖曳句子標記與每個字 */
type Drag = { kind: "seek"; left: number; t: number | null } | { kind: "line" | "char"; line: Line; i?: number; startX: number; t0: number; moved: boolean; G: Geom; grab: number; lastX: number };
let drag: Drag | null = null;
/* fork：正在旋律上拖句子或字、改字的輸入框開著：改的是 S.lines 裡的物件，還沒寫回 S.lrc，這時不能換掉整份歌詞 */
export const rollEditing = () => (!!drag && drag.kind !== "seek") || (!!E && !E.charEdit.hidden);
type Hit = { kind: "line"; line: Line } | { kind: "char"; line: Line; i: number };
function hitTest(x: number, y: number): Hit | null {
  if (!S.editLyr) return null;
  if (y <= TOP + 2 && !onHead(x)) {   // 播放線疊在標記上時抓的是播放線，不然會不小心改到歌詞時間
    const G = geom(), px = G.x(G.t);
    let best: { x: number; line: Line } | null = null;
    // 標記被播放線壓住時，右邊的文字也算
    for (const h of S.lineHits || []) if (x - h.x > -8 && x - h.x < (Math.abs(h.x - px) < 14 ? 24 : 8) && (!best || Math.abs(h.x - x) < Math.abs(best.x - x))) best = h;
    if (best) return { kind: "line", line: best.line };
  }
  for (const h of S.charHits || []) if (x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1) return { kind: "char", line: h.line, i: h.i };
  return null;
}
export function rollDown(e: PointerEvent) {
  const hit = hitTest(e.offsetX, e.offsetY);
  E!.roll.setPointerCapture(e.pointerId);
  if (hit) {
    const G = geom();
    drag = { ...hit, startX: e.offsetX, t0: hit.kind === "line" ? hit.line.t : hit.line.chars![hit.i].t!, moved: false, G,
             grab: hit.kind === "line" ? hit.line.t - G.tx(e.offsetX) : 0, lastX: e.offsetX };
    if (hit.kind === "char" && hit.line.autoChars) hit.line.autoChars = false;   // 移整句時，自動分配的逐字時間放開後重新依旋律分配
    return;
  }
  // 2.4.2（上游 bed2936）：逐字調整時，只有點上方的句子列（或直接抓播放線）才會跳播放位置，免得拖字時一不小心動到歌曲時間
  const head = onHead(e.offsetX);
  if (S.editLyr && e.offsetY > TOP + 2 && !head) { drag = null; return; }
  drag = { kind: "seek", left: geom().left, t: null };
  if (!head) dragHead(e.offsetX);
}
const onHead = (x: number) => { const G = geom(); return Math.abs(G.x(G.t) - x) <= 6; };
/* 播放中等放開才跳過去，不然拖曳時聲音會一直重來；停著時直接跟著走 */
function dragHead(x: number) {
  if (drag?.kind !== "seek") return;
  const G = geom();
  drag.t = clamp(G.tx(clamp(x, KEYW, G.W)), 0, S.dur || 0);
  if (!S.playing) seek(drag.t);
  S.dirty = true;
}
export function rollMove(e: PointerEvent) {
  if (drag && e.buttons === 0) rollUp();   // 按著時切走視窗、在外面放開：收不到放開，回來時不能接著拖
  if (!drag) {
    const h = hitTest(e.offsetX, e.offsetY);
    E!.roll.style.cursor = h ? (h.kind === "line" ? "grab" : "ew-resize") : onHead(e.offsetX) ? "col-resize" : (S.editLyr && e.offsetY <= TOP + 2 ? "pointer" : "");
    return;
  }
  if (drag.kind === "seek") { E!.roll.style.cursor = "col-resize"; return dragHead(e.offsetX); }
  const G = drag.G, dt = ((e.offsetX - drag.startX) / (G.W - KEYW)) * S.zoom;
  if (Math.abs(e.offsetX - drag.startX) > 3) drag.moved = true;
  if (!drag.moved) return;   // 手抖不算拖：不改時間
  drag.lastX = e.offsetX;
  const l = drag.line;
  if (drag.kind === "line") {
    dragLineTo(geom().tx(e.offsetX) + drag.grab);   // 用「現在」的卷軸位置換算：播放中卷軸在動也對得準
  } else {
    // 原版這裡用到沒有定義的 idx（拖第一個或最後一個字會出錯），這裡補上這句的位置
    const u = l.chars!, i = drag.i!, idx = S.lines.indexOf(l);
    // 標點和前一個字常常同時間：找前後的字要跳過，不然往右拖會卡住
    const sung = (x: Unit) => !isPunct(x.c) && x.t != null, prev = u.slice(0, i).filter(sung).at(-1), next = u.slice(i + 1).find(sung);
    const line = S.lines[idx - 1];
    u[i].t = Math.round(between(drag.t0 + dt, prev ? prev.t! : line ? line.t : 0, next?.t ?? S.lines[idx + 1]?.t ?? 1e9,
      prev ? 0.03 : line ? 0.1 : 0, 0.03) * 100) / 100;
    followPunct(u);
    if (!prev && sung(u[i])) l.t = u[i].t!;   // 第一個字就是這句的開始
  }
  S.dirty = true;
}
/* 拖曳整句：不能越過前後句（間隔至少 0.1 秒），逐字時間一起移動 */
function dragLineTo(t: number) {
  if (!drag || drag.kind === "seek") return;
  const l = drag.line, idx = S.lines.indexOf(l);
  const prevEnd = idx > 0 ? S.lines[idx - 1].t + 0.1 : 0;
  const nt = Math.max(prevEnd, Math.min(t, (S.lines[idx + 1]?.t ?? 1e9) - 0.1));
  const d = nt - l.t;
  l.t = Math.round(nt * 100) / 100;
  if (l.chars) l.chars.forEach(u => (u.t = Math.round((u.t! + d) * 100) / 100));
  S.dirty = true;
}
/* 播放中按住不動：卷軸一直往前捲，標記要留在滑鼠底下 */
function dragFollow() {
  if (drag && drag.kind === "line" && S.playing && drag.moved && E) dragLineTo(geom().tx(drag.lastX) + drag.grab);
}
export function rollUp() {
  const d = drag;
  drag = null;
  if (d?.kind === "seek" && d.t != null) seek(d.t);
  if (d?.kind === "line" && !d.moved) seek(d.line.t);   // 只點一下標記：跳到那一句
  if (d && d.kind !== "seek" && d.moved) {
    setLineEnds();
    if (d.kind === "line" && d.line.autoChars) {
      const i = S.lines.indexOf(d.line);
      d.line.chars = distributeChars({ ...d.line, chars: null }, lineLimit(i));
    }
    commitLines(true);
  }
  S.dirty = true;
}
/** 還按著滑鼠拖字、拖句子時換歌、換掉整份歌詞：結束拖曳。save：先把拖好的時間存進原本那首 */
function endDrag(save = false) {
  if (!drag || drag.kind === "seek") return;
  if (save && drag.moved) rollUp();
  drag = null;
}
let composing = false;   // 改字的輸入框正在選字
/** 改字的輸入框開著時換歌、換掉整份歌詞：關掉。save：先把打好的字存進原本那首（還在選字的是半成品注音，不存） */
function closeCharEdit(save = false) {
  const inp = E?.charEdit;
  if (!inp || inp.hidden) return;
  if (save && !composing) return void inp.onblur?.(new FocusEvent("blur"));
  if (save) toast("換歌或換歌詞時字還沒選完，打到一半的字沒有存", 5000);
  inp.onkeydown = inp.onblur = null; inp.hidden = true;
}
/** 還按著滑鼠拖的字、打到一半的字寫回 S.lrc 並排進存檔：換歌、換掉整份歌詞之前叫 */
export function saveEditing() { endDrag(true); ftSaveDrag(); closeCharEdit(true); }
/* 雙擊旋律上的字：修改文字 */
export function rollDblClick(e: MouseEvent) {
  const hit = hitTest(e.offsetX, e.offsetY);
  if (!hit || hit.kind !== "char") return;
  const box = (S.charHits || []).find(h => h.line === hit.line && h.i === hit.i)!;
  const inp = E!.charEdit, chars = hit.line.chars!, sid = S.song?.id;
  inp.value = chars[hit.i].c;
  inp.style.left = Math.max(44, box.x0 - 10) + "px"; inp.style.top = Math.max(24, box.y0 - 6) + "px";
  composing = false; inp.hidden = false; inp.focus(); inp.select();
  const done = (ok: boolean) => {
    inp.onkeydown = inp.onblur = null; inp.hidden = true;   // fork：先拆掉：一藏起來就會觸發 blur，按 Esc 反而存進去
    const v = inp.value.trim();
    if (!ok || !v || v === chars[hit.i].c || S.song?.id !== sid || !S.lines.includes(hit.line)) return;
    const us = splitUnits(v), t0 = chars[hit.i].t!;
    const next = chars.slice(hit.i + 1).find(u => !isPunct(u.c) && u.t != null)?.t ?? S.lines[S.lines.indexOf(hit.line) + 1]?.t ?? Infinity;
    const gap = Math.min(0.12, Math.max(0, next - t0) / us.length);   // 一個字改成好幾個：不能排到下一個字後面
    us.forEach((u, k) => (u.t = Math.round((t0 + k * gap) * 100) / 100));
    us[us.length - 1].sp = chars[hit.i].sp;
    chars.splice(hit.i, 1, ...us);
    followPunct(chars);
    hit.line.text = unitsText(chars); hit.line.autoChars = false;
    commitLines(true);
  };
  inp.onkeydown = ev => { ev.stopPropagation(); if (imeBusy(ev)) return; if (ev.key === "Enter") done(true); if (ev.key === "Escape") done(false); };
  inp.onblur = () => done(true);
}

// 離開練唱畫面就暫停（同原版 show("lib")／show("about")）；歌曲被刪掉時清掉目前的歌
watch(() => app.view, () => { if (!practiceShown()) pause(); S.dirty = true; });
watch(() => app.song, (s, old) => {
  if (s) return;
  // 歌被刪掉、換了歌曲庫：放掉這首的分軌和視窗，載入中的也作廢（不然按播放會播舊分軌、用到 S.song 的功能會出錯）
  if (S.playing) pause();
  closeFineTune(); endDrag(); closeCharEdit(); shClose(); stopTap();
  if (old?.id === opening) S.openReq++;   // 刪的就是正在重開的這首才作廢；途中按了別首照常開（換歌曲庫另外由 libGen 擋）
  S.audioReq++; S.loadingAudio = false; S.loadingText = ""; S.wantPlay = false; S.bufs = {}; S.guide = null; S.song = null;
  S.loopA = S.loopB = null;
});

// 打點（Space、「這句開始」）：暫停時先接著播，不然每按一次都把一句記在同一個時間；播完了也不從頭播，會把後面的句子記到前奏
export function tapPress() {
  if (S.playing) tapHit();
  else if (S.dur > 0 && S.t >= S.dur - 0.05) toast("歌播完了，按「結束打點」收尾");
  else play();   // 還在載入：載好會自動播放，再按也不取消
}
document.addEventListener("keydown", e => {
  const el = document.activeElement, slider = el instanceof HTMLInputElement && el.type === "range";   // 滑桿點過之後焦點還在上面，快捷鍵照樣要能用
  if (!practiceShown() || (!slider && inField())) return;
  if (document.querySelector("dialog:modal")) return;   // fork（F3）：對話框開著時不跳歌、不播放
  // 逐字微調視窗（不是原生 dialog）開著：它沒用到的鍵也不給主畫面（Ctrl+Z 會整份換掉歌詞、關掉視窗，九宮格 1／3 會改句子）
  if (FT.open) return;
  if (slider && e.code.startsWith("Arrow")) {   // 方向鍵是調滑桿自己的；進度條的 ← → 和沒有焦點時一樣是 3 秒
    if (el !== E?.seek || !/Left|Right/.test(e.code) || e.ctrlKey || e.altKey || e.metaKey) return;
    e.preventDefault();
  }
  if (e.code === "Space" && spaceForButton()) return;   // fork（F3）：鍵盤移到按鈕上，Space 是按那個按鈕；滑鼠點過的照舊播放
  if (e.code === "Space" && !e.ctrlKey && !e.altKey && !e.metaKey) { e.preventDefault(); if (!e.repeat) tapping() ? tapPress() : togglePlay(); }   // 按住不放只算一次：打點會連續打掉後面幾句
  else if (/^Arrow(Left|Right)$/.test(e.code)) { if (!e.ctrlKey && !e.altKey && !e.metaKey) { e.preventDefault(); seek(cur() + (e.code === "ArrowLeft" ? -3 : 3)); } }   // Alt+← 是瀏覽器的上一頁
  // 循環目前這一句／取消循環；按住不放不會一直切換；逐字微調視窗有自己的循環，開著時不動主畫面的
  // preventDefault：滑鼠選過的下拉選單還有焦點，按字母、← → 會改到它選的項目
  else if (e.code === "KeyL" && !FT.open && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey) { e.preventDefault(); if (!e.repeat) toggleLoopLine(); }
  // 快捷鍵一覽（KeysDialog）；逐字微調視窗疊在上面，開著時不開；「⋯」「顯示 ▾」選單先收起來，焦點回到按鈕，對話框關掉後回得來
  else if (e.key === "?" && !FT.open && !e.ctrlKey && !e.altKey && !e.metaKey) { closePops(); DLG.keys = true; }
  else if (e.code === "KeyZ" && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey) { e.preventDefault(); undoLyrics(); }   // 文字框裡的 Ctrl+Z 是文字框自己的（上面已經跳過）
  // 2.3.3：九宮格 1／2／3 ＝ 上一句／這一句／下一句「從現在開始」（播放中邊聽邊對，暫停時也可以）
  // 只移那一句（後面的句子不跟著平移；撞到相鄰的句子才把它推開、間隔不變）；不管 NumLock 有沒有開都可以用
  else if (/^Numpad[123]$/.test(e.code) && !e.ctrlKey && !e.altKey && !e.metaKey && store.get("numLyr", true)) {
    e.preventDefault();
    if (!e.repeat) liveAdjust(({ Numpad1: "prev", Numpad2: "cur", Numpad3: "next" } as const)[e.code as "Numpad1"], null, false);   // 一句一句分別移動
  }
  else if (e.code === "Numpad5" && !e.ctrlKey && !e.altKey && !e.metaKey && store.get("numLyr", true)) {   // 2.4.2：九宮格 5 ＝ 這個字對準
    e.preventDefault(); if (!e.repeat) charAdjust(LIVE.from);
  }
});
