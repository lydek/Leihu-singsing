// 移植自 static/app.js 的「麥克風與即時音高」段：麥克風、音量表與增益、每句評分、建議 KEY、錄音、錄音列表與評分
import { markRaw, reactive } from "vue";
import { api, libMoving, toast } from "../lib/api";
import { isUpdating, JOBS, pollJobs, stepText, waitJob } from "../lib/jobs";
import { LIB, libGen } from "../lib/library";
import { practiceShown } from "../lib/state";
import { store } from "../lib/store";
import { clamp } from "../lib/util";
import { ac, changeVariant, cur, fold, pause, play, refAt, reloadAudio, S, seek } from "./engine";
import { usageLine } from "./lyricsPanel";

let micCtx: AudioContext | null = null;
const mc = () => (micCtx ||= new AudioContext());

/* 停止後還沒存到的一段錄音。整段過程都是同一個物件，用物件本身認：另一個歌曲庫裡可能有同編號的歌。gen：開始錄的時候的 libGen */
type Unsent = { song: string; gen: number; mine: number; fd?: FormData };   // mine：停止錄音那時的 intent

/* 畫面狀態 */
export const MIC = reactive({
  on: false, devs: [] as { id: string; label: string }[], micId: store.get<string>("micId", ""),
  state: "戴耳機唱，避免伴奏被麥克風收進去。",
  gain: store.get<number>("micGain", 1),
  warn: "", warnCls: "",
  recording: false,
  uploading: [] as Unsent[],   // 停止後還在收尾、還沒傳到伺服器的錄音（離開頁面會丟掉）
  lost: [] as Unsent[],   // 重傳完還是沒存到的錄音：留著，讓使用者再傳一次
  judgeOn: store.get<boolean>("judgeOn", true),
  judge: null as null | { grade: string; label: string; sub: string; n: number },
  kh: null as null | { shift: number; share: number; suggest: number },
  takes: [] as any[],
  scoring: {} as Record<string, string>,   // 還在排隊等評分的錄音 → 前面還有幾個
  last: "",   // 剛錄好的那筆：播放列多一個「看結果」
  tkOn: false, picked: new Set<string>(),
  coach: "", coachBusy: false, lostCoach: "",
});

export const nsdf = new Float32Array(4096);   // export：給 scripts/check-mic.mts 比對直接算的結果
let nsq = new Float64Array(4097);   // fork（F10）：平方的前綴和
export function detect(buf: Float32Array, sr: number) {
  const W = buf.length;
  // fork（F10）：m（兩段的平方和）改用前綴和直接算，每個 lag 只剩一個乘加（原本三個），結果相同
  if (nsq.length < W + 1) nsq = new Float64Array(W + 1);
  for (let i = 0; i < W; i++) nsq[i + 1] = nsq[i] + buf[i] * buf[i];
  const e = nsq[W];
  if (Math.sqrt(e / W) < 0.008) return null;
  const minLag = Math.floor(sr / 1100), maxLag = Math.min(W - 2, Math.ceil(sr / 65));
  for (let t = 0; t <= maxLag + 1; t++) {
    let r = 0;
    for (let j = 0, n = W - t; j < n; j++) r += buf[j] * buf[j + t];
    const m = nsq[W - t] + (e - nsq[t]);
    nsdf[t] = m > 0 ? (2 * r) / m : 0;
  }
  let t = 1; while (t < maxLag && nsdf[t] > 0) t++;
  const peaks: [number, number][] = []; let best = -1, bt = 0, pos = false;
  for (; t <= maxLag; t++) {
    if (nsdf[t] > 0) { pos = true; if (nsdf[t] > best) { best = nsdf[t]; bt = t; } }
    else if (pos) { peaks.push([bt, best]); pos = false; best = -1; }
  }
  if (!peaks.length) return null;
  const gmax = Math.max(...peaks.map(p => p[1]));
  if (gmax < 0.7) return null;
  const p = peaks.find(p => p[0] >= minLag && p[1] >= 0.88 * gmax);
  if (!p) return null;
  const k = p[0], a = nsdf[k - 1], b = nsdf[k], c = nsdf[k + 1];
  const den = a - 2 * b + c; const lag = k + (den ? (0.5 * (a - c)) / den : 0);
  const hz = sr / lag;
  return hz < 65 || hz > 1100 ? null : 69 + 12 * Math.log2(hz / 440);
}

/* 麥克風：可以選擇輸入裝置，記住上次的選擇 */
export async function listMics() {
  let devs: MediaDeviceInfo[] = [];
  try { devs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "audioinput"); } catch {}
  MIC.devs = devs.filter(d => d.deviceId && d.deviceId !== "default" && d.deviceId !== "communications")
    .map((d, i) => ({ id: d.deviceId, label: d.label || `麥克風 ${i + 1}（開啟一次麥克風後會顯示名稱）` }));
  const saved = store.get<string>("micId", "");
  MIC.micId = MIC.devs.some(d => d.id === saved) ? saved : "";
}
navigator.mediaDevices?.addEventListener?.("devicechange", listMics);
listMics();
let micStarting = false, micRedo = false;
export async function setMicDev(id: string) {
  MIC.micId = id; store.set("micId", id);
  if (micStarting) { micRedo = true; return; }   // fork（F12 審查）：開啟中換裝置：開好之後用新的裝置重開
  if (S.mic) { stopMic(); await startMic(); }
}
export const toggleMic = () => {
  if (micStarting) return;   // fork（F12 審查）：開啟中再按不處理；這時關掉，開到一半的還是會把畫面設成已開啟
  S.mic ? stopMic() : startMic();
};
async function startMic() {
  if (micStarting) return;   // fork（F12）：開啟中再按一次不開第二條串流（第一條會沒人關，麥克風指示燈一直亮）
  micStarting = true;
  try {
    do {
      micRedo = false;
      await openMic();
      if (micRedo && S.mic) stopMic();
    } while (micRedo);
  } finally { micStarting = false; }
}
async function openMic(): Promise<void> {
  const id = MIC.micId;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false,
               ...(id ? { deviceId: { exact: id } } : {}) },
    });
    if (S.mic) { stream.getTracks().forEach(t => t.stop()); return; }   // 等權限時連按兩次：第二條不用，關掉才不會一直佔著麥克風
    const c = mc(); c.resume();
    const src = c.createMediaStreamSource(stream);
    // 麥克風 → (原始音量表) → 增益 → (音量表、音高) → 限幅器 → 錄音
    const raw = c.createAnalyser(); raw.fftSize = 2048;
    const gain = c.createGain(); gain.gain.value = MIC.gain;
    const an = c.createAnalyser(); an.fftSize = 2048;
    const lim = c.createDynamicsCompressor();   // 防爆音：超過 -3 dB 才壓，平常不影響聲音
    lim.threshold.value = -3; lim.knee.value = 0; lim.ratio.value = 20; lim.attack.value = 0.002; lim.release.value = 0.1;
    const dest = c.createMediaStreamDestination();
    src.connect(raw); src.connect(gain); gain.connect(an); gain.connect(lim); lim.connect(dest);
    const M: any = { stream, src, raw, gain, an, lim, dest, buf: new Float32Array(an.fftSize),
              rbuf: new Float32Array(raw.fftSize), at: 0, peak: 0, peakT: 0, clipRaw: 0, clipGain: 0, auto: null };
    S.mic = M;
    const track = stream.getAudioTracks()[0];
    // 中途拔掉、被系統收走：不處理的話畫面還是「已開啟」，錄到的是靜音（自己關的 stop() 不會觸發 ended）
    if (track) track.onended = () => {
      if (S.mic !== M) return;
      const was = MIC.recording;
      stopMic();
      MIC.state = "麥克風中斷了：檢查接線後再開啟一次。";
      toast("麥克風中斷了" + (was ? "，錄音已經停止，前面錄到的會照常儲存" : ""), 6000);
    };
    M.tap = await recTap(c, lim);
    if (S.mic !== M) return;   // 還沒接好就中斷了
    MIC.on = true;
    const label = track?.label || "";
    MIC.state = `麥克風已開啟${label ? "（" + label + "）" : ""}。藍線是你現在的音高。`;
    listMics();   // 取得權限後才看得到裝置名稱
  } catch (e: any) {
    if (micRedo) return;   // fork（F12 審查）：開啟中換了裝置：startMic 會用新選的重開，不退回系統預設、不洗掉新選的
    if (id && e && (e.name === "OverconstrainedError" || e.name === "NotFoundError")) {
      toast("找不到上次選的麥克風，改用系統預設");
      store.set("micId", ""); MIC.micId = ""; return openMic();   // fork（F12）：startMic 還在開啟中，直接重開
    }
    toast("無法使用麥克風：請確認 Windows 設定裡允許應用程式使用麥克風");
  }
}
function stopMic() {
  if (rec) stopRecording();
  const M = S.mic as any;
  M.stream.getTracks().forEach((t: MediaStreamTrack) => t.stop());
  M.src.disconnect(); M.gain.disconnect(); M.lim.disconnect(); S.mic = null; S.liveNow = null;
  if (micCtx) {   // 釋放麥克風裝置；稍等一下，讓錄音機把最後一段資料寫完
    const old = micCtx; micCtx = null;
    setTimeout(() => old.close().catch(() => {}), 1500);
  }
  MIC.on = false;
  MIC.state = "戴耳機唱，避免伴奏被麥克風收進去。";
}
export function micFrame() {
  const M = S.mic as any;
  if (!M) return;
  // fork：固定每秒約 30 次（原本每兩個畫面一次，200 Hz 的螢幕會算 100 次，建議 KEY 只看最近 9 秒就下結論）
  const now = performance.now();
  if (now - M.at < 28) return;
  M.at = now;
  M.an.getFloatTimeDomainData(M.buf);
  micLevel();
  const m = detect(M.buf, mc().sampleRate);
  S.liveNow = m;
  if (S.playing) {
    const t = cur() - (M.buf.length / 2 / mc().sampleRate) * S.speed;
    S.live.push({ t, m });
    if (m != null) keyHintAdd(m, refAt(t));
    if (S.live.length > 4000) S.live.splice(0, 1000);
    judgeTick();
  }
  S.dirty = true;
}

/* 測試中：每句即時評價。開麥克風唱的時候，每句唱完就依這句的音準給 PERFECT／GREAT／GOOD／MISS。
   只看原唱有旋律的時間點：唱到的比例（覆蓋率）× 落在 ±50 音分內的比例（不分八度，換音時早晚 0.15 秒內都算對） */
type Phr = { s: number; e: number };
const JG = { done: new Set<number>(), combo: 0, tally: { perfect: 0, great: 0, good: 0, miss: 0 } as Record<string, number>, phr: null as Phr[] | null, phrKey: "", n: 0 };
export function setJudge(on: boolean, say: boolean) {
  MIC.judgeOn = on; store.set("judgeOn", on); judgeReset();
  if (say) toast(on ? "已開啟每句評分：開麥克風唱，每句唱完會跳出評價" : "已關閉每句評分", 2000);
}
export function judgeReset() { JG.done.clear(); JG.combo = 0; JG.tally = { perfect: 0, great: 0, good: 0, miss: 0 }; MIC.judge = null; }
// 跳轉時：已評過的句子重新算、連擊歸零（同原版 seek）
export function judgeSeek() { JG.done.clear(); JG.combo = 0; }
export const judgeLoop = () => JG.done.clear();
function judgePhrases() {   // 有歌詞用每一句；沒有歌詞用旋律的樂句
  const key = S.lines.length ? S.lines.map(l => l.t + ":" + l.end).join(",") : "n" + S.notes.length;
  if (JG.phrKey === key && JG.phr) return JG.phr;
  let out: Phr[] = [];
  if (S.lines.length) out = S.lines.map(l => ({ s: l.t, e: Math.max(l.end || l.t + 1, l.t + 0.5) }));
  else for (const n of S.notes) {
    const p = out[out.length - 1];
    if (p && n.s - p.e < 0.6) p.e = n.e; else out.push({ s: n.s, e: n.e });
  }
  JG.phr = out; JG.phrKey = key;
  return out;
}
function judgeLine(ph: Phr) {
  let ref = 0, sung = 0, hit = 0, sum = 0;
  for (const p of S.live) {
    if (p.t < ph.s || p.t > ph.e) continue;
    const r = refAt(p.t);
    if (isNaN(r)) continue;
    ref++;
    if (p.m == null) continue;
    sung++;
    let best = Infinity;
    for (const dt of [0, -0.08, 0.08, -0.15, 0.15]) {
      const rr = refAt(p.t + dt);
      if (!isNaN(rr)) best = Math.min(best, Math.abs(fold(p.m - rr)) * 100);
    }
    sum += Math.min(best, 600);
    if (best <= 50) hit++;
  }
  if (ref < 6) return null;   // 這句幾乎沒有旋律（例如念白、太短），不評
  const cover = sung / ref, acc = sung ? hit / sung : 0;
  const score = acc * Math.min(1, cover / 0.7);
  const grade = cover < 0.2 ? "miss" : score >= 0.8 ? "perfect" : score >= 0.6 ? "great" : score >= 0.38 ? "good" : "miss";
  return { grade, score, acc, cover, dev: sung ? sum / sung : null };
}
function judgeShow(r: { grade: string; acc: number; cover: number }) {
  const label = ({ perfect: "PERFECT", great: "GREAT", good: "GOOD", miss: "MISS" } as Record<string, string>)[r.grade];
  JG.combo = r.grade === "miss" ? 0 : JG.combo + 1;
  JG.tally[r.grade]++;
  const sub = r.cover < 0.2 ? "沒有唱到" : `命中 ${Math.round(r.acc * 100)}%${JG.combo >= 2 ? `・${JG.combo} COMBO` : ""}`;
  MIC.judge = { grade: r.grade, label, sub, n: ++JG.n };   // n 換新：每次都重新播放跳出動畫
}
function judgeTick() {
  if (!MIC.judgeOn || !S.mic || !S.playing || !S.pitch) return;
  const t = cur();
  const ph = judgePhrases();
  for (let i = 0; i < ph.length; i++) {
    const p = ph[i];
    if (p.s > t) break;
    if (JG.done.has(i) || t < p.e + 0.25) continue;
    JG.done.add(i);
    if (t - p.e > 2) continue;   // 跳轉過來時，前面沒唱的句子不評
    const r = judgeLine(p);
    if (r) judgeShow(r);
  }
}
function judgeSummary() {
  const n = Object.values(JG.tally).reduce((a, b) => a + b, 0);
  if (!n) return;
  toast(`這次：PERFECT ${JG.tally.perfect}・GREAT ${JG.tally.great}・GOOD ${JG.tally.good}・MISS ${JG.tally.miss}`, 6000);
}

/* 麥克風音量表、增益、自動調整（1.2）。音量表每秒更新 30 次，照原版直接改 DOM */
let LV: { bar: HTMLElement; pk: HTMLElement; db: HTMLElement } | null = null;
export function bindMicEls(els: typeof LV) { LV = els; }
const toDb = (v: number) => (v > 1e-5 ? 20 * Math.log10(v) : -120);
export function setMicGain(g: number) {
  MIC.gain = clamp(g, 0.1, 3); store.set("micGain", MIC.gain);
  if (S.mic) (S.mic as any).gain.gain.setTargetAtTime(MIC.gain, mc().currentTime, 0.02);
}
function micLevel() {
  const M = S.mic as any, now = performance.now();
  let pk = 0, sum = 0;
  for (const v of M.buf) { const a = Math.abs(v); if (a > pk) pk = a; sum += v * v; }
  M.raw.getFloatTimeDomainData(M.rbuf);
  let rpk = 0; for (const v of M.rbuf) { const a = Math.abs(v); if (a > rpk) rpk = a; }
  const db = toDb(pk);
  if (pk >= M.peak || now - M.peakT > 1500) { M.peak = pk; M.peakT = now; }
  const pos = (d: number) => clamp((d + 60) / 60, 0, 1) * 100;
  if (LV) {
    LV.bar.style.setProperty("--v", pos(db).toFixed(1) + "%");
    LV.pk.style.left = `calc(${pos(toDb(M.peak)).toFixed(1)}% - 1px)`;
    LV.pk.style.visibility = toDb(M.peak) < -59 ? "hidden" : "";   // 沒有聲音（-∞ dB）時不在最左邊留一條峰值線
    LV.db.textContent = db < -59 ? "-∞ dB" : `${db.toFixed(0)} dB`;
  }
  if (rpk >= 0.985) M.clipRaw = now;
  if (pk >= 0.985) M.clipGain = now;
  if (M.auto) autoStep(pk);
  let msg = "", cls = "";
  if (now - M.clipRaw < 2500) { msg = "麥克風本身收音過大（爆音）：請到 Windows 的音效設定把麥克風音量調低，或離麥克風遠一點"; cls = "bad"; }
  else if (now - M.clipGain < 2500) { msg = "音量太大，已自動壓住避免爆音；建議把增益調低一點，評分會更準"; cls = "bad"; }
  else if (M.auto) { msg = "自動調整中：請用平常練唱的音量唱幾句…"; cls = "ok"; }
  if (MIC.warn !== msg) { MIC.warn = msg; MIC.warnCls = cls; }
}
// 自動調整：聽約 4 秒有聲音的片段，讓最大音量落在 -6 dB 左右
export function micAuto() {
  if (!S.mic) return toast("先開啟麥克風");
  (S.mic as any).auto = { peaks: [], t0: performance.now() };
}
function autoStep(pk: number) {
  const M = S.mic as any, A = M.auto;
  if (pk > 0.02) A.peaks.push(pk / MIC.gain);   // 換算回增益前的音量
  if (A.peaks.length >= 70 || performance.now() - A.t0 > 12000) {
    M.auto = null;
    if (A.peaks.length < 15) return toast("沒聽到聲音，請靠近麥克風再試一次");
    A.peaks.sort((a: number, b: number) => a - b);
    const ref = A.peaks[Math.floor(A.peaks.length * 0.95)];
    setMicGain(0.5 / ref);
    toast(`已把增益調成 ${Math.round(MIC.gain * 100)}%`);
  }
}

/* 建議 KEY（1.3）：唱的時候比對你和原唱的音高差（八度差不算），
   大多數音都固定差同樣幾個半音，就代表這個 KEY 不適合你的音域 */
const KH = { buf: [] as number[], tick: 0 };
export function keyHintReset() { KH.buf = []; KH.tick = 0; MIC.kh = null; }
function keyHintAdd(m: number, r: number) {
  if (isNaN(r)) return;
  let b = Math.round(fold(m - r)); if (b === -6) b = 6;
  KH.buf.push(b); if (KH.buf.length > 900) KH.buf.shift();   // 最近約 30 秒
  if (++KH.tick % 30 === 0 && KH.buf.length >= 240) MIC.kh = keyHintCalc(KH.buf);
}
function keyHintCalc(arr: number[]) {
  const cnt: Record<number, number> = {}; for (const b of arr) cnt[b] = (cnt[b] || 0) + 1;
  let shift = 0, best = 0; for (const [b, c] of Object.entries(cnt)) if (c > best) { best = c; shift = +b; }
  const share = best / arr.length;
  return { shift: Math.abs(shift) >= 2 && share >= 0.3 ? shift : 0, share, suggest: wrapKey(S.key + shift) };
}
export function keyHintApply(k: number) {
  if (rec) stopRecording(); changeVariant(k, S.speed); keyHintReset(); toast(`已改成 KEY ${fmtKey(k)}，再唱一次試試`);
}
const wrapKey = (k: number) => ((((k + 6) % 12) + 12) % 12) - 6;   // 超過 ±6 換成另一個八度的同一個調
export const fmtKey = (k: number) => (k > 0 ? "+" : k < 0 ? "−" : "") + Math.abs(k);

/* 錄音
   1.4.9：錄音改成直接收原始音訊（無損 PCM），不再經過 MediaRecorder 的 Opus 壓縮。
   AudioWorklet 每 2048 個取樣送一次資料，附上取樣編號，錄音的開始、結束可以精準切齊。 */
const REC_TAP_SRC = `class RecTap extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(2048); this.n = 0; this.f0 = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      if (this.n === 0) this.f0 = currentFrame;
      this.buf.set(ch, this.n); this.n += ch.length;
      if (this.n >= this.buf.length) { this.port.postMessage({ frame: this.f0, data: this.buf.slice(0, this.n) }); this.n = 0; }
    }
    return true;
  }
}
registerProcessor("rec-tap", RecTap);`;
const tapReady = new WeakSet<AudioContext>();
async function recTap(c: AudioContext, from: AudioNode) {
  try {
    if (!c.audioWorklet) return null;
    if (!tapReady.has(c)) {
      await c.audioWorklet.addModule(URL.createObjectURL(new Blob([REC_TAP_SRC], { type: "application/javascript" })));
      tapReady.add(c);
    }
    const node = new AudioWorkletNode(c, "rec-tap", { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: "explicit" });
    const mute = c.createGain(); mute.gain.value = 0;
    from.connect(node); node.connect(mute).connect(c.destination);   // 要接到輸出才會持續運作（音量 0，聽不到）
    node.port.onmessage = e => recChunk(e.data.frame, e.data.data);
    return node;
  } catch (e) { console.warn("AudioWorklet 無法使用，改用 MediaRecorder", e); return null; }
}
type Rec = Record<string, any> & { song: string; gen: number; up?: Unsent; start: number; key: number; speed: number; t0: number; keep: boolean; quiet: boolean };
let rec: Rec | null = null;
export const recording = () => !!rec;
/** 現在關掉視窗、離開頁面會弄丟的錄音；沒有就是空字串 */
export const takeAtRisk = () => MIC.recording ? "正在錄音" : MIC.uploading.length ? "錄音還在上傳" : MIC.lost.length ? "有錄音還沒存到" : "";
let recs: Rec[] = [];   // 正在錄或正在收尾的錄音
function recChunk(frame: number, data: Float32Array) {
  const end = frame + data.length;
  for (const r of [...recs]) {
    const a = Math.max(frame, r.f0), b = Math.min(end, r.f1 ?? Infinity);
    if (b > a) { r.pcm.push(data.slice(a - frame, b - frame)); r.n += b - a; }
    if (r.f1 != null && end >= r.f1) finishRec(r);
  }
}
function finishRec(r: Rec) {
  if (r.done) return;
  r.done = true;
  recs = recs.filter(x => x !== r);
  if (r.keep) uploadTake(r);
}
function endRec(r: Rec) {
  if (r.mr) { if (r.mr.state !== "inactive") r.mr.stop(); }   // 錄音機可能自己先停了（onstop 來過或馬上會來）：再停一次可能丟例外，後面就不會收尾
  else {
    r.f1 = Math.round(mc().currentTime * r.sr);
    setTimeout(() => finishRec(r), 600);   // 保險：資料沒有再進來也會收尾
  }
  if (r.keep) track(r);   // 從停止就開始算：收尾（約 0.6 秒）期間離開頁面也會丟，由 uploadTake 結束時減掉
}
function beginRecorder() {
  const M = S.mic as any;
  if (M.tap) {
    const sr = mc().sampleRate;
    const r: Rec = { pcm: [], n: 0, sr, f0: Math.round(mc().currentTime * sr), f1: null, song: S.song!.id, gen: libGen, start: cur() - 0.06 * S.speed,
                     key: S.key, speed: S.speed, t0: performance.now(), keep: true, quiet: false };
    recs.push(r); rec = r;
    return;
  }
  const mr = new MediaRecorder(M.dest.stream);   // 錄的是調過增益、防爆音後的聲音
  const r: Rec = { mr, chunks: [], song: S.song!.id, gen: libGen, start: cur() - 0.06 * S.speed, key: S.key, speed: S.speed,
                   t0: performance.now(), keep: true, quiet: false };
  mr.ondataavailable = e => e.data.size && r.chunks.push(e.data);
  mr.onstop = () => { if (r.keep) uploadTake(r); };
  mr.start();
  rec = r;
}
// 安裝檔會直接結束程式，錄到一半會不見。等麥克風權限的時候也可能按了更新，所以開始錄之前再看一次
const updateBlocks = () => isUpdating() && (toast("正在更新，裝好會自動關閉再開啟：更新完再錄音"), true);
export async function toggleRec() {
  if (rec) return stopRecording();
  if (updateBlocks()) return;
  if (micStarting || !S.song) return;   // 開啟中：S.mic 已經有了，但錄音用的節點還沒接好
  const req = S.openReq;
  if (!S.mic) { await startMic(); if (req !== S.openReq || !S.song || !practiceShown()) return; }   // 等權限時換了歌、離開練唱畫面：不要在背景錄
  startRecording();
}
function startRecording() {
  if (!S.mic || updateBlocks()) return;
  if (S.loadingAudio || !S.bufs.inst) { reloadAudio(); return toast("音訊還在載入，載入完再開始錄音"); }
  if (!S.playing) { if (S.loopA != null) S.t = S.loopA; S.live = []; play(); }
  judgeReset();
  MIC.last = "";
  beginRecorder();
  MIC.recording = true;
}
export function stopRecording() {
  if (!rec) return;
  const r = rec; rec = null;
  endRec(r);
  if (MIC.judgeOn) judgeSummary();
  MIC.recording = false;
  if (S.playing) pause();
}
/* 1.4.9：錄音中播放位置跳動（跳過前奏、點卷軸、方向鍵、A-B 循環回到起點）時，
   錄音的時間軸會和歌對不上（評分時聲音被放到錯的位置）。這時把目前這段收尾，從新位置接著錄新的一段。
   收尾的那段太短（例如只錄到前奏）就直接丟掉。 */
export function splitRecording() {
  const r = rec;
  if (!r || !S.playing) return;
  r.keep = (performance.now() - r.t0) / 1000 >= 8;
  r.quiet = true;
  endRec(r);
  beginRecorder();
}
const TAKE_RETRY = [3, 10, 30, 60];   // fork（F5）：上傳失敗後等幾秒再試
const TAKE_MOVE_WAIT = 30;   // fork（F5 審查）：搬移歌曲庫中（要幾分鐘）每 30 秒再試，搬完就收，不算次數
export async function uploadTake(r: Rec) {
  const up = track(r);
  if (dropped(up)) return;
  try {
    let ch: Float32Array | null, sr: number;
    if (r.pcm) {   // 無損：直接把收到的原始取樣接起來
      ch = new Float32Array(r.n); sr = r.sr;
      let o = 0; for (const p of r.pcm) { ch.set(p, o); o += p.length; }
      r.pcm = null;   // fork（F5 審查）：等著重傳時只留 wav 的 Blob，不留原始取樣（5 分鐘約 60 MB）
    } else {
      const blob = new Blob(r.chunks, { type: r.mr.mimeType });
      const buf = await ac().decodeAudioData(await blob.arrayBuffer());
      ch = buf.getChannelData(0); sr = buf.sampleRate;
    }
    const dur = ch.length / sr;
    if (dur < 2) return r.quiet ? null : toast("錄音太短，沒有存");
    let pk = 0; for (let i = 0; i < ch.length; i += 4) { const a = Math.abs(ch[i]); if (a > pk) pk = a; }
    if (pk < 0.01) toast("這次錄音幾乎沒有聲音：請確認麥克風選對、唱歌時音量表有動，或按「自動調整」", 6000);
    const fd = up.fd = new FormData();
    fd.append("file", new Blob([encodeWav(ch, sr)], { type: "audio/wav" }), "take.wav");   // fork（Codex 審查）：不另外留著 wav，等著重傳時只有 Blob 一份
    ch = null;
    fd.append("start", r.start.toFixed(3)); fd.append("key", String(r.key));
    fd.append("speed", String(r.speed)); fd.append("duration", dur.toFixed(2));
    await sendTake(up);
  } catch (e: any) { toast(e.message); }
  finally { settle(up); }
}
const track = (r: Rec) => {
  if (!r.up) MIC.uploading.push(r.up = markRaw({ song: r.song, gen: r.gen, mine: ++intent }));   // markRaw：Vue 包過的和原本的比不相等
  return r.up;
};
const dropped = (t: Unsent) => !MIC.uploading.includes(t);   // 收尾、等著重傳的時候那首歌刪掉了
const settle = (t: Unsent) => { const i = MIC.uploading.indexOf(t); if (i >= 0) MIC.uploading.splice(i, 1); };
/** 這首還沒存到的錄音有幾段（含還在傳的） */
export const unsentTakes = (song: string) => [...MIC.lost, ...MIC.uploading].filter(t => t.song === song && t.gen === libGen).length;
/** 歌刪掉了：還沒存到、還在傳的錄音一起放掉（再傳也只會失敗），不用等它傳完 */
export function dropTakesOf(song: string) {
  const keep = (t: Unsent) => t.song !== song || t.gen !== libGen;
  MIC.lost = MIC.lost.filter(keep);
  MIC.uploading = MIC.uploading.filter(keep);
  if (rec?.song === song) rec.keep = false;   // 刪除等回應時又開始錄的：停止後不傳
}
/** 按「再傳一次」 */
export function resendLost() {
  return Promise.all(MIC.lost.splice(0).map(async t => {
    MIC.uploading.push(t); t.mine = ++intent;
    try { await sendTake(t); }
    catch (e: any) { toast(e.message); }
    finally { settle(t); }
  }));
}
// 上傳到錄音當時的那首（上傳前換歌也存對地方）
async function sendTake(t: Unsent) {
  const { song, gen, mine } = t;
  // fork（F5）：伺服器暫時連不上或出錯時留著錄音、過一下再傳，不要唱完就沒了；伺服器明確拒絕（4xx）才放棄
  let res: any;
  for (let i = 0; ; ) {
    if (dropped(t)) return;
    if (libGen !== gen) throw new Error("錄音沒有存到：錄音之後改用了別的歌曲庫");
    try { res = await api(`/api/songs/${song}/takes`, { method: "POST", body: t.fd, signal: AbortSignal.timeout?.(120000) }); break; }   // 一直沒回應也算沒存到，不然永遠停在「上傳中」
    // shortcut: 伺服器只是很慢、其實會存到的話，重傳會變成兩筆一樣的錄音；常發生再讓伺服器認得是同一段
    catch (e: any) {
      if (dropped(t)) return;
      const why = e instanceof TypeError ? "連不上練唱台" : e.name === "TimeoutError" ? "練唱台沒有回應" : e.message;
      const moving = libMoving(e);
      if (!moving && (i >= TAKE_RETRY.length || (e.status && e.status < 500))) {
        if (libGen === gen) MIC.lost.push(t);
        throw new Error(`錄音沒有存到：${why}`);
      }
      const wait = moving ? TAKE_MOVE_WAIT : TAKE_RETRY[i++];
      toast(`錄音還沒存到，${wait} 秒後再傳一次（${why}）`, wait * 1000);
      await new Promise(ok => setTimeout(ok, wait * 1000));
    }
  }
  settle(t);
  toast("錄音已上傳，正在評分…");
  if (S.song?.id === song && !rec) MIC.last = res.id;
  await refreshTakes();   // 換歌了也照常：refreshTakes 讀的是現在這首，評分完再刷新一次
  await waitScore(res.id, res.job);
  await refreshTakes(S.song?.id === song ? res.id : undefined, mine);   // 還是同一首才選取剛錄的
}
export function encodeWav(x: Float32Array, sr: number) {
  const n = x.length, buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o: number, s: string) => [...s].forEach((ch, i) => v.setUint8(o + i, ch.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, sr, true); v.setUint32(28, sr * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) v.setInt16(44 + i * 2, clamp(x[i], -1, 1) * 32767, true);
  return buf;
}

/* 錄音列表與評分 */
async function waitScore(id: string, job: string) {
  try { await waitJob(job, j => { MIC.scoring[id] = j.status === "queued" ? stepText(j) : ""; }); }
  catch (e) { delete MIC.scoring[id]; await refreshTakes(shownTake() === id ? id : undefined); throw e; }   // 失敗、取消也要重讀，不然清單一直寫「評分中」；正在載入這筆的，載入的可能是失敗前的內容
  finally { delete MIC.scoring[id]; }
}
let loading = "";   // 正在載入的那筆
/** 畫面上的那筆錄音；正在載入別筆時是載入的那筆 */
export const shownTake = () => loading || S.take?.id;
let intent = 0;   // 最後一次想看哪筆：自己點選、錄完、按重新評分都算一次
/** selectId：評分完的那筆。mine 是停止錄音（或按重新傳送、重新評分）那時的 intent：之後又點了別筆、錄了新的就不換過去；沒在看哪筆、看的就是這筆則照換 */
let takesReq = 0, takesShown = 0;   // 讀了幾次清單、畫面上的是第幾次讀的
export async function refreshTakes(selectId?: string, mine = -1) {
  if (!S.song) return;
  const sid = S.song.id, gen = libGen, req = ++takesReq;
  let song: any;
  try { song = await api(`/api/songs/${sid}`); }
  catch (e: any) { toast(e.message); return; }   // 工作輪詢也會呼叫：不留未處理的 Promise 錯誤
  // 直播模式不重讀歌曲庫：「最常唱」要跟著錄音次數變（回應前換了歌也照樣同步；換了歌曲庫就不動，同編號的不一定是同一首）
  const e = libGen === gen && LIB.songs.find(x => x.id === sid);
  if (e) e.takes = (song.takes || []).length;
  if (S.song?.id !== sid || libGen !== gen) return;   // 回應前已換歌、換了歌曲庫
  if (req > takesShown) { takesShown = req; renderTakes(song.takes); }   // 先問的後到：不能把評分完的蓋回「評分中」
  // 等清單回來才比：等的時候也可能點了別筆，或較新的那筆先評分完
  if (selectId && (mine === intent || [undefined, selectId].includes(shownTake()))) selectTake(selectId, true);
}
export function renderTakes(takes: any[] | undefined) {
  MIC.takes = takes || [];
  for (const id of [...MIC.picked]) if (!MIC.takes.some(t => t.id === id)) MIC.picked.delete(id);
}
/* 錄音批次刪除（1.4.1） */
export function tkSelect(on: boolean) { MIC.tkOn = on; MIC.picked.clear(); }
export function tkAll() {
  if (MIC.picked.size === MIC.takes.length) MIC.picked.clear(); else MIC.takes.forEach(t => MIC.picked.add(t.id));
}
export function tkPick(id: string) { MIC.picked.has(id) ? MIC.picked.delete(id) : MIC.picked.add(id); }
export async function tkDelete() {
  try {
    const ids = [...MIC.picked], sid = S.song!.id;
    await api(`/api/songs/${sid}/takes/delete`, { json: { ids } });
    if (S.song?.id !== sid) return;   // 刪除時換了歌：別首的選取和清單不動
    if (S.take && ids.includes(S.take.id)) { S.take = null; S.takeBuf = null; }
    MIC.tkOn = false; MIC.picked.clear();
    toast(`已刪除 ${ids.length} 筆錄音`);
    refreshTakes();
  } catch (e: any) { toast(e.message); }
}
export async function rescoreTake(id: string, quiet?: boolean) {
  try {
    if (!quiet) toast("重新分析這次錄音…");
    const sid = S.song!.id, mine = ++intent;
    const r = await api(`/api/songs/${sid}/takes/${id}/rescore`, { json: {} });
    await waitScore(id, r.job);
    if (S.song?.id !== sid) return;   // 評分時換了歌：這筆錄音不在現在這首的清單裡
    await refreshTakes(id, mine);
  } catch (e: any) { toast(e.message); }
}
const rescored: Record<string, boolean> = {};
let takeReq = 0;
export async function selectTake(id: string, auto = false) {   // auto：評分完程式自己選的
  if (!auto) intent++;
  const req = ++takeReq;   // 快速點兩筆：只有最後點的那筆有效
  loading = id;
  try { await loadTake(id, req); } finally { if (req === takeReq) loading = ""; }
}
async function loadTake(id: string, req: number) {
  const sid = S.song!.id;
  let t: any;
  try { t = await api(`/api/songs/${sid}/takes/${id}`); }
  catch (e: any) { if (S.song?.id === sid && req === takeReq) toast(e.message); return; }
  if (S.song?.id !== sid || req !== takeReq) return;
  if (t.status === "done" && (t.algo || 1) < 5 && !rescored[id]) {
    // 1.2 以前的錄音：用新的分析方式（去掉音頭音尾往下掉的雜訊）自動重新評分一次
    rescored[id] = true;
    toast("用新的分析方式重新評分這次錄音…");
    return rescoreTake(id, true);
  }
  S.take = t; S.takeBuf = null;
  MIC.coach = t.coach || ""; MIC.coachBusy = false;   // 原版每次選錄音都重建按鈕：上一筆還在等的建議不擋這一筆
  if (t.pitch) t.pitch.midiArr = Float32Array.from(t.pitch.midi, (v: number | null) => (v == null ? NaN : v));
  if (S.vol.take === 0) S.vol.take = 0.9;
  let buf: AudioBuffer | null = null;
  try {
    const r = await fetch(`/api/songs/${sid}/takes/${id}/audio`);
    if (r.ok) buf = await ac().decodeAudioData(await r.arrayBuffer());
  } catch {}   // 讀不到錄音檔：照樣顯示成績，只是不能一起播放
  if (S.song?.id !== sid || req !== takeReq) return;   // 下載、解碼時又選了別筆：不要把這筆的聲音、提示、位置套到那筆
  S.takeBuf = buf;
  if (t.status === "done" && Math.abs(t.speed - S.speed) > 1e-3) toast(`這次錄音用 ${Math.round(t.speed * 100)}% 速度，切換到相同速度才能一起播放`);
  if (t.pitch && !S.playing) seek(Math.max(0, t.pitch.t0 - 1));
  S.dirty = true;
}
export async function coach() {
  const t = S.take;
  if (!t) return;
  if (isUpdating()) return toast("正在更新，裝好會自動關閉再開啟：更新完再分析");
  const sid = S.song!.id, title = S.song!.title || sid;
  const same = () => S.song?.id === sid && S.take?.id === t.id;   // 等回應時換了錄音或歌：不蓋掉現在這筆的畫面
  MIC.coachBusy = true; MIC.coach = "Claude 分析中…"; JOBS.paying++;
  try { const r = await api(`/api/songs/${sid}/claude/coach`, { json: { take: t.id } }); t.coach = r.text; if (same()) MIC.coach = r.text + (r.usage ? "\n\n" + usageLine(r.usage) : ""); pollJobs();
    if (r.saved === false) {   // 付過費：可能已經換到別的錄音，留著等複製
      MIC.lostCoach += `${MIC.lostCoach && "\n\n"}〈${title}〉\n${r.text}`;
      toast(`〈${title}〉的練習建議沒能存進錄音：要留著請按上方的「複製練習建議」`, 8000);
    } }
  catch (e: any) { if (same()) MIC.coach = e.message; }
  finally { JOBS.paying--; if (same()) MIC.coachBusy = false; }
}
export async function copyCoach() {
  const text = MIC.lostCoach;
  try { await navigator.clipboard.writeText(text); if (MIC.lostCoach.startsWith(text)) MIC.lostCoach = MIC.lostCoach.slice(text.length).trimStart(); toast("已複製練習建議"); }   // 等的時候又多了一份：留著；連按兩下：只清一次
  catch { toast("沒有複製成功，請再按一次"); }
}
export async function deleteTake(id: string) {
  const sid = S.song!.id;
  try { await api(`/api/songs/${sid}/takes/${id}`, { method: "DELETE" }); }
  catch (e: any) { toast(e.message); return; }   // 同 tkDelete：刪不掉要說，不是悄悄沒反應
  if (S.song?.id !== sid) return;
  if (S.take?.id === id) { S.take = null; S.takeBuf = null; }   // 等回應時選了別筆：不清掉那筆
  refreshTakes();
}
/** 開歌讀歌曲資料之前叫，回傳值交給 resetMic：看得出讀的時候有沒有人又問過清單 */
export const askTakes = () => ++takesReq;
// 開歌時重設（同原版 openSong）
export function resetMic(takes: any[], asked: number) {
  judgeReset(); keyHintReset(); MIC.last = "";
  renderTakes(takes);
  const again = takesReq > asked;
  takesShown = takesReq;   // 重開同一首：還沒回來的都不用了，慢到的舊清單不能蓋回「評分中」
  // 開歌途中又問過的，或評分完的（工作輪詢那時通知的是上一首）：再問一次，不然少了剛錄好的、一直停在「評分中」
  if (again || takes?.some(t => t.status === "scoring")) refreshTakes();
}
