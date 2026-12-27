<script setup lang="ts">
// 對照 static/index.html 的 #settings（2.3.0 設定分頁：一般／聲音輸出／直播／歌詞／處理品質／儲存空間／Claude，記住上次看的分頁）
import { nextTick, reactive, ref, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { app } from "../../lib/state";
import { pollJobs } from "../../lib/jobs";
import { gb, deleteOld, loadStorage, STORE } from "../../lib/storage";
import { useArm } from "../../lib/arm";
const { armed, confirm2, reset } = useArm();
watch(() => DLG.settings, reset);   // 元件一直掛著：關掉設定就取消「確定永久刪除？」
import { applyFont, store } from "../../lib/store";
import { outDevices, S, setLeadPrivate, setOutputs } from "../../practice/engine";
import { num, usd } from "../../practice/lyricsPanel";
import ModalDialog from "../ModalDialog.vue";

const TABS = [["general", "一般"], ["audio", "聲音輸出"], ["live", "直播"], ["lyrics", "歌詞"], ["process", "處理品質"], ["storage", "儲存空間"], ["claude", "Claude"]];
const tab = ref("general");
function setTab(name: string) {
  if (!TABS.some(t => t[0] === name)) name = "general";
  tab.value = name;
  store.set("setTab", name);
  nextTick(() => document.querySelectorAll<HTMLElement>("#settings .set-pane").forEach(p => (p.scrollTop = 0)));   // 視窗固定高度，分頁內容自己捲動
}
// 分頁列用方向鍵左右、Home、End 切換（roving tabindex：Tab 只停在目前的分頁，再按 Tab 進到分頁內容）
function tabKey(e: KeyboardEvent) {
  if (e.altKey || e.ctrlKey || e.metaKey) return;   // Alt+← 等組合鍵留給瀏覽器和系統
  const i = TABS.findIndex(t => t[0] === tab.value), n = TABS.length;
  const j = ({ ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 } as Record<string, number>)[e.key];
  if (j === undefined) return;
  e.preventDefault();
  setTab(TABS[j][0]);
  nextTick(() => document.getElementById(`set-tab-${TABS[j][0]}`)?.focus());
}

const cfg = reactive({
  key: "", keyPh: "sk-ant-…", model: "", whisper: "", lang: "", tw: false, autorec: false, hotkeys: true, font: "huninn",
  out: "", mon: "", sep: "", kara: "", kq: "auto", vq: "auto", hqv: "ep317", pauseLive: true, parallel: false, lowmem: false, kov: "2", autofine: true, compress: false, pitch: "", balance: "",
});
const st = ref<Record<string, any>>({});
const shown = ref(false);
const numLyr = ref(store.get("numLyr", true));
function setNumLyr(on: boolean) { numLyr.value = on; store.set("numLyr", on); }   // 2.3.2：九宮格數字鍵對準歌詞

/* 音樂輸出裝置：記住裝置名稱；設定裡有、現在沒接上的也列出來 */
const sinkOk = "setSinkId" in AudioContext.prototype;
const outOpts = ref<[string, string][]>([]), monOpts = ref<[string, string][]>([]);
async function fillOutDevices(saved: string, savedMon: string) {
  const list = await outDevices().catch(() => [] as MediaDeviceInfo[]);
  const build = (val: string, none: string) => {
    const opts: [string, string][] = [["", none], ...list.map(d => [d.label, d.label] as [string, string])];
    if (val && !list.some(d => d.label === val)) opts.push([val, `${val}（目前沒有連接）`]);
    return opts;
  };
  outOpts.value = build(saved, "系統預設"); monOpts.value = build(savedMon, "（未設定）");
}

const MODS = [["uvr", "AI 人聲分離"], ["crepe", "CREPE 音高"], ["whisper", "Whisper 歌詞辨識"], ["pedalboard", "高品質移調"], ["opencc", "台灣繁體轉換"], ["anthropic", "Claude 連線"], ["kana", "日文假名標音"], ["cuda", "顯示卡加速"]];
const parallelNote = () => st.value.parallel_ok === false
  ? (st.value.vram >= 10e9 ? "AMD 顯示卡同時分離兩首不會比較快，所以不啟用。"   // 記憶體夠還是不行：只有 ROCm（leihu/core/jobs.py 的 parallel_ok）
    : st.value.vram ? `這台電腦的顯示卡記憶體是 ${(st.value.vram / 1073741824).toFixed(0)} GB，不到 10 GB，同時分離反而比較慢，所以不啟用。` : "需要 10 GB 以上記憶體的顯示卡才能啟用。") : "";

let openReq = 0;
async function openSettings(focusUsage: boolean) {
  const req = ++openReq;
  setTab(focusUsage ? "claude" : store.get("setTab", "general"));
  let c: Record<string, any>;
  try { [c, st.value] = await Promise.all([api("/api/config"), api("/api/status")]); }
  catch (e: any) { if (req === openReq) { toast(e.message); DLG.settings = false; } return; }
  if (req !== openReq || !DLG.settings) return;   // 等待中已經關掉，或關掉又重開（交給新的那次）
  cfg.balance = c.balance_usd == null ? "" : String(c.balance_usd);
  renderUsage().then(() => { if (focusUsage) document.getElementById("usage")?.scrollIntoView({ block: "center" }); });
  cfg.key = ""; cfg.keyPh = c.has_key ? `已設定 ${c.anthropic_api_key || "（環境變數）"}` : "sk-ant-…";
  cfg.model = c.claude_model; cfg.whisper = c.whisper_model; cfg.lang = c.lyrics_language || "";
  cfg.tw = !!c.convert_to_taiwan; cfg.autorec = !!c.auto_recognize_lyrics; cfg.hotkeys = c.global_hotkeys !== false;
  renderHotkeys();
  cfg.font = c.font || "huninn";
  // 選到的裝置直接填；選項清單另外慢慢載入（可能要等麥克風權限），不擋住整個視窗，也不會回頭蓋掉剛改的選擇
  cfg.out = c.audio_out || ""; cfg.mon = c.monitor_out || "";
  fillOutDevices(cfg.out, cfg.mon);
  cfg.sep = c.separation_model; cfg.kara = c.karaoke_model;
  // 2.4.0（上游 96eea6f）：品質選單拿掉，一律自動（有顯示卡用高品質；舊設定的 high／standard 存檔時改回 auto）
  cfg.kq = "auto"; cfg.vq = "auto";
  cfg.pauseLive = c.pause_while_streaming !== false;
  cfg.parallel = !!c.parallel_separation && st.value.parallel_ok !== false;   // 顯示卡記憶體不到 10 GB：不啟用（反而比較慢）
  cfg.kov = String(c.karaoke_overlap === 4 ? 4 : 2);
  cfg.autofine = c.auto_fine !== false;
  cfg.lowmem = !!c.low_memory;   // fork：省記憶體模式
  cfg.compress = !!c.compress_stems;   // fork：新歌的分軌降位元
  cfg.pitch = c.pitch_model;
  cfg.hqv = c.hq_vocal_model;   // fork：高品質人聲分離用哪個模型
  shown.value = true;
  snap = JSON.stringify(cfg);
  loadStorage();
  renderStorage();
}
/* 點背景、按 Esc、按「關閉」：有沒存的修改先問，免得不小心丟掉 */
let snap = "";
function closeSettings() {
  if (shown.value && JSON.stringify(cfg) !== snap && !confirm("設定改了還沒儲存，要放棄這些修改嗎？")) return;
  DLG.settings = false;
}
watch(() => DLG.settings, on => {
  if (on) { shown.value = false; openSettings(DLG.setUsage); DLG.setUsage = false; }
  else hkStop();
});

/* 儲存空間 */
const storageInfo = ref(""), compactShown = ref(false);
let storageReq = 0;
async function renderStorage() {
  const req = ++storageReq;
  compactShown.value = false; reset();   // 重新查好之前不能按：壓縮不能復原，不能拿舊的數字確認
  try {
    const r = await api("/api/storage");
    if (req !== storageReq) return;
    storageInfo.value = `歌曲庫 ${r.songs} 首，佔用 ${gb(r.bytes)}。` + (r.saving > 0
      ? `有還沒壓縮的分軌或不需要的原始檔，壓縮後大約可以省下 ${gb(r.saving)}。音質有極小的損失，無法復原。` : "檔案都已經是節省空間的格式。");
    compactShown.value = r.saving > 0;
  } catch { if (req === storageReq) storageInfo.value = ""; }
}
watch(() => DLG.storage, on => { if (!on && DLG.settings) renderStorage(); });   // 可能改用了另一份歌曲庫
async function compact() {
  if (!confirm2("compact")) return;
  try { await api("/api/storage/compact", { method: "POST", json: { reduce_stems: true } }); toast("已開始壓縮，進度顯示在歌曲庫上方；壓縮時可以照常練唱", 4000); compactShown.value = false; pollJobs(); }
  catch (e: any) { toast(e.message); }
}
const locLines = () => {
  const L = STORE.loc;
  if (!L) return [];
  return [["library", "歌曲庫"], ["models", "模型"]].map(([k, name]) =>
    `${name}：${L[k]}（${gb(L[k + "_size"])}${L[k + "_free"] != null ? `，所在磁碟剩 ${gb(L[k + "_free"])}` : ""}）`);
};

/* Claude 用量 */
const PURPOSE: Record<string, string> = { align: "歌詞對齊", coach: "練習建議" };
const usage = reactive({ cells: [] as [string, number | null, string][], recent: [] as [string, string][], none: false });
async function renderUsage() {
  let u: any;
  try { u = await api("/api/usage"); } catch { return; }
  const cells: [string, number | null, string][] = [
    ["本次開啟", u.session.cost_usd, `${num(u.session.input_tokens + u.session.output_tokens)} tokens・${u.session.calls} 次`],
    ["累計", u.total.cost_usd, `${num(u.total.input_tokens + u.total.output_tokens)} tokens・${u.total.calls} 次`],
  ];
  if (u.last) cells.unshift(["最近一次", u.last.cost_usd, `${num(u.last.input_tokens + u.last.output_tokens)} tokens・${PURPOSE[u.last.purpose] || ""}`]);
  if (u.balance) cells.push(["估計剩餘餘額", u.balance.estimated_usd, `填入 ${usd(u.balance.entered_usd)} 後用了 ${usd(u.balance.spent_since_usd)}`]);
  usage.cells = cells;
  usage.recent = (u.recent || []).map((c: any) => {
    const d = new Date(c.time * 1000);
    return [`${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}　${PURPOSE[c.purpose] || c.purpose}　${c.song || ""}`,
      `${num(c.input_tokens + c.output_tokens)} tok・${usd(c.cost_usd)}`];
  });
  usage.none = !u.total.calls;
}

/* 自訂全域快捷鍵 */
const HK_NAMES: Record<string, string> = { Comma: ",", Period: ".", Slash: "/", Semicolon: ";", Quote: "'", BracketLeft: "[", BracketRight: "]",
  Backslash: "\\", Minus: "-", Equal: "=", Backquote: "`", Space: "空白鍵", Up: "↑", Down: "↓", Left: "←", Right: "→" };
const hkLabel = (c: string) => (c ? c.split("+").map(p => HK_NAMES[p] || p).join(" + ") : "（不使用）");
const HK_KEYS: Record<string, string> = { Space: "Space", Enter: "Enter", NumpadEnter: "Enter", PageUp: "PageUp", PageDown: "PageDown", End: "End", Home: "Home",
  ArrowLeft: "Left", ArrowUp: "Up", ArrowRight: "Right", ArrowDown: "Down", Insert: "Insert", Delete: "Delete",
  NumpadMultiply: "NumMultiply", NumpadAdd: "NumAdd", NumpadSubtract: "NumSubtract", NumpadDecimal: "NumDecimal", NumpadDivide: "NumDivide",
  Semicolon: "Semicolon", Equal: "Equal", Comma: "Comma", Minus: "Minus", Period: "Period", Slash: "Slash", Backquote: "Backquote",
  BracketLeft: "BracketLeft", Backslash: "Backslash", BracketRight: "BracketRight", Quote: "Quote", Pause: "Pause", ScrollLock: "ScrollLock" };
function hkFromEvent(e: KeyboardEvent) {   // 把按下的鍵轉成 hotkeys.py 用的名稱
  const c = e.code;
  let k: string | null = null;
  if (/^Key[A-Z]$/.test(c)) k = c.slice(3);
  else if (/^Digit\d$/.test(c)) k = c.slice(5);
  else if (/^F\d{1,2}$/.test(c)) k = c;
  else if (/^Numpad\d$/.test(c)) k = "Num" + c.slice(6);
  else k = HK_KEYS[c] || null;
  if (!k) return null;
  const mods = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Win"].filter(Boolean);
  return [...mods, k].join("+");
}
const HK = reactive({ data: null as null | Record<string, any>, msg: "", cap: null as string | null });
const HK_HINT = "點按鍵欄位後按下新的組合（要加 Ctrl、Alt、Shift 或 Win；F13～F24 可以單獨使用），Esc 取消。改完馬上生效，只控制桌面版視窗。";
let hkFn: ((e: KeyboardEvent) => void) | null = null;
async function renderHotkeys() {
  try { HK.data = await api("/api/hotkeys"); } catch (e: any) { HK.msg = e.message; }
}
async function hkSave(id: string, combo: string) {
  try {
    await api("/api/hotkeys", { json: { combos: { [id]: combo } } });
    HK.msg = "已儲存，馬上生效。";
    setTimeout(renderHotkeys, 900);   // 等桌面程式重新註冊後再顯示有沒有被佔用
  } catch (e: any) { HK.msg = e.message; renderHotkeys(); }
}
function hkStop() {
  HK.cap = null;
  if (!hkFn) return;
  document.removeEventListener("keydown", hkFn, true);
  hkFn = null;
  api("/api/hotkeys/pause", { json: { on: false } }).catch(() => {});
}
function hkStart(id: string) {
  hkStop();
  api("/api/hotkeys/pause", { json: { on: true } }).catch(() => {});   // 錄按鍵時先放開全域快捷鍵
  HK.cap = id;
  hkFn = e => {
    if (["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;   // 等真正的按鍵
    e.preventDefault(); e.stopPropagation();
    hkStop();
    if (e.key === "Escape") return;
    const c = hkFromEvent(e);
    if (!c) { HK.msg = "這個鍵不能當快捷鍵，請換一個"; return; }
    hkSave(id, c);
  };
  document.addEventListener("keydown", hkFn, true);
}
const hkFailed = (id: string) => (HK.data?.status?.failed || []).includes(id);

/* 儲存、其他按鈕 */
async function saveSettings(extra: Record<string, any> = {}) {
  try {
    await api("/api/config", { json: {
      anthropic_api_key: cfg.key, claude_model: cfg.model.trim(),
      whisper_model: cfg.whisper, lyrics_language: cfg.lang,
      convert_to_taiwan: cfg.tw, auto_recognize_lyrics: cfg.autorec, global_hotkeys: cfg.hotkeys, font: cfg.font, audio_out: cfg.out, monitor_out: cfg.mon, separation_model: cfg.sep.trim(),
      karaoke_model: cfg.kara.trim(), karaoke_quality: cfg.kq, vocal_quality: cfg.vq, pause_while_streaming: cfg.pauseLive, parallel_separation: cfg.parallel, karaoke_overlap: +cfg.kov, auto_fine: cfg.autofine, pitch_model: cfg.pitch,
      hq_vocal_model: cfg.hqv,
      low_memory: cfg.lowmem,   // fork：省記憶體模式
      compress_stems: cfg.compress,   // fork：新歌的分軌降位元
      balance_usd: cfg.balance.trim().replace(/^US\$|^\$/, ""), ...extra,
    } });
    applyFont(cfg.font);
    setOutputs(cfg.out, cfg.mon);
    if (S.leadPrivate) setLeadPrivate(true, false);   // 裝置改了：重新接到新的裝置
    DLG.settings = false; toast("設定已儲存"); pollJobs();
  } catch (e: any) { toast(e.message); }
}
const clearKey = () => { if (!confirm2("key")) return; cfg.key = ""; saveSettings({ anthropic_api_key: "", clear_key: true }); };
const upgrading = ref(false);
async function upgrade() {
  upgrading.value = true;
  try {
    const r = await api("/api/upgrade-separation", { json: {} });
    toast(r.queued ? `已排入 ${r.queued} 首${r.unfinished ? `（其中 ${r.unfinished} 首是之前沒處理完的，會補做分離、旋律和歌詞）` : ""}，會在背景慢慢處理（直播中會暫停）` : "所有歌都已經是用高品質人聲分離模型處理的", 6000);
    pollJobs();
  } catch (e: any) { toast(e.message, 6000); }
  finally { upgrading.value = false; }
}
const openInBrowser = () => api("/api/open-app", { method: "POST", json: {} })
  .then(r => { closeSettings(); toast(r.app ? "已開啟分享用視窗；Discord 分享時選那個視窗，第一次用麥克風時按「允許」" : "已用瀏覽器開啟練唱台；Discord 分享時選那個瀏覽器視窗", 6000); })
  .catch(e => toast(e.message));
</script>

<template>
  <ModalDialog id="settings" class="set-sheet" :open="DLG.settings && shown" closedby="any" aria-labelledby="set-title" @close="closeSettings">
      <h1 id="set-title">設定</h1>
      <div class="set-tabs" role="tablist"><button v-for="[k, l] in TABS" :id="`set-tab-${k}`" :key="k" type="button" role="tab" :data-tab="k" :class="{ cur: tab === k }"
        :aria-selected="tab === k" :aria-controls="`set-pane-${k}`" :tabindex="tab === k ? 0 : -1" @click="setTab(k)" @keydown="tabKey">{{ l }}</button></div>
      <div :hidden="tab !== 'general'" class="set-pane" data-pane="general" id="set-pane-general" role="tabpanel" aria-label="一般">
        <label class="field"><span>字體（練唱畫面、歌詞與匯出的影片／成績卡）</span>
          <select id="cfg-font" v-model="cfg.font"><option value="huninn">粉圓（內建 jf open 粉圓）</option><option value="kai">楷書（歌詞楷書、介面黑體）</option><option value="sans">黑體（微軟正黑體）</option></select></label>
        <div class="field"><span>已安裝的離線功能</span><div id="mods" class="mods">
          <span v-for="[k, l] in MODS" :key="k" class="chip" :class="{ ok: st.modules?.[k] }">{{ st.modules?.[k] ? "✓" : "✕" }} {{ l }}</span>
          <div v-if="st.cuda_note" id="cuda-note" class="hint">{{ st.cuda_note }}</div></div></div>
        <div class="field"><span>關於</span><div class="row"><button id="cfg-about" type="button" @click="closeSettings(); if (!DLG.settings) app.view = 'about'">關於開發者</button></div></div>
      </div>
      <div :hidden="tab !== 'audio'" class="set-pane" data-pane="audio" id="set-pane-audio" role="tabpanel" aria-label="聲音輸出">
        <div id="out-field" class="field"><span>音樂輸出裝置（練唱、試聽的聲音從這裡播出）</span>
          <select id="cfg-out" aria-label="音樂輸出裝置" v-model="cfg.out" :disabled="!sinkOk" :title="sinkOk ? undefined : '這個瀏覽器不支援選擇輸出裝置'"><option v-for="[v, t] in outOpts" :key="v" :value="v">{{ t }}</option></select>
          <span class="hint">Discord「分享應用程式」分享這個桌面視窗時沒有聲音。要給朋友看畫面又聽到音樂，按下面的按鈕開一個直播分享用的練唱台視窗（外觀一樣），Discord 分享那個視窗，畫面和音樂會一起送出。</span>
          <div><button id="open-in-browser" type="button" @click="openInBrowser">開啟直播分享用視窗</button></div></div>
        <div class="field"><span>自己聽的裝置（「原唱只給我聽」用：選你的耳機）</span>
          <select id="cfg-mon" aria-label="自己聽的裝置" v-model="cfg.mon"><option v-for="[v, t] in monOpts" :key="v" :value="v">{{ t }}</option></select>
          <span class="hint">開啟「原唱只給我聽」後：上面的「音樂輸出裝置」只播伴奏和合音（給觀眾，OBS 收這個裝置），這裡選的裝置會多聽到原唱和導引音。兩個要選不同的裝置；只有一副耳機時，觀眾那邊可以裝免費的虛擬音效線 VB-Cable。</span></div>
      </div>
      <div :hidden="tab !== 'live'" class="set-pane" data-pane="live" id="set-pane-live" role="tabpanel" aria-label="直播">
        <div class="field">
          <label class="row"><input id="cfg-numlyr" type="checkbox" :checked="numLyr" @change="setNumLyr(($event.target as HTMLInputElement).checked)"> <span>九宮格數字鍵對準歌詞：<b>1</b>＝上一句、<b>2</b>＝這一句、<b>3</b>＝下一句，改成從「現在」開始；<b>5</b>＝離現在最近的那個字對準（有逐字時間的句子才能用）</span></label>
          <span class="hint">練唱畫面在最前面時可用（播放中邊聽邊按最方便，暫停時也可以）。每次只移那一句，後面的句子不會跟著平移；只有撞到相鄰的句子時才會把它推開（推開的距離和原本的間隔相同）。練唱台不在最前面時，可以在下方全域快捷鍵設定「上一句對準」「這句對準」「下一句對準」。</span>
        </div>
        <div class="field hk-field">
          <label class="row"><input id="cfg-hotkeys" v-model="cfg.hotkeys" type="checkbox"> 全域快捷鍵：練唱台不在最前面時也能用（Stream Deck、巨集鍵盤可以直接綁）</label>
          <div id="hk-list" class="hk-list">
            <div v-for="a in HK.data?.actions || []" :key="a.id" class="hk-row" role="group" :aria-label="a.label">
              <span class="lb">{{ a.label }}</span>
              <button class="hk-key" :class="{ rec: HK.cap === a.id }" @click="hkStart(a.id)">{{ HK.cap === a.id ? "請按下組合鍵…（Esc 取消）" : hkLabel(HK.data!.current[a.id]) }}</button>
              <button class="ghost hk-def" title="改回預設" @click="hkSave(a.id, a.default)">預設</button>
              <button class="ghost hk-clr" title="不使用這個快捷鍵" @click="hkSave(a.id, '')">清除</button>
              <span class="hk-st">{{ hkFailed(a.id) ? "被其他程式佔用" : "" }}</span>
            </div>
          </div>
          <span id="hk-msg" class="hint">{{ HK.msg || HK_HINT }}</span>
        </div>
        <label class="row"><input id="cfg-pause-live" v-model="cfg.pauseLive" type="checkbox"> 直播中暫停背景處理：偵測到 OBS、VTube Studio 等直播軟體在跑，或直播模式開著時，不做分離、分析、辨識</label>
      </div>
      <div :hidden="tab !== 'lyrics'" class="set-pane" data-pane="lyrics" id="set-pane-lyrics" role="tabpanel" aria-label="歌詞">
        <label class="row"><input id="cfg-autorec" v-model="cfg.autorec" type="checkbox"> 匯入時自動辨識歌詞（關閉時直接套用線上搜尋到的第一個版本，處理也比較快）</label>
        <label class="row"><input id="cfg-tw" v-model="cfg.tw" type="checkbox"> 簡體歌詞轉成繁體（只轉字形，不改用詞）</label>
        <label class="field"><span>歌詞辨識模型</span>
          <select id="cfg-whisper" v-model="cfg.whisper">
            <option value="large-v3-turbo">large-v3-turbo（建議）</option>
            <option value="large-v3">large-v3（最準、最慢）</option>
            <option value="medium">medium</option>
            <option value="small">small（最快）</option>
          </select></label>
        <label class="field"><span>歌詞語言</span>
          <select id="cfg-lang" v-model="cfg.lang">
            <option value="">自動判斷（建議）</option><option value="zh">中文</option>
            <option value="en">英文</option><option value="ja">日文</option><option value="ko">韓文</option>
          </select></label>
      </div>
      <div :hidden="tab !== 'process'" class="set-pane" data-pane="process" id="set-pane-process" role="tabpanel" aria-label="處理品質">
        <div class="field"><span>分離品質</span>
          <div class="qual-box"><b>高品質</b><span id="qual-note" class="hint">{{ st.modules && !st.modules.cuda
            ? "這台電腦沒有偵測到可用的顯示卡（NVIDIA 或支援的 AMD 顯示卡），分離會自動改用標準模式（處理時會顯示原因）；裝好顯示卡和驅動後會自動改用高品質。多人輪流唱的歌，在歌曲庫那首歌或練唱畫面「⋯」按「重新分離…」，選「合唱模式」。"
            : "有 NVIDIA 或支援的 AMD 顯示卡時用高品質模型分離人聲、主唱與合音。沒有偵測到顯示卡時自動改用標準模式，處理時會顯示原因。多人輪流唱的歌，在歌曲庫那首歌或練唱畫面「⋯」按「重新分離…」，選「合唱模式」。" }}</span></div>
          <select id="cfg-vq" v-model="cfg.vq" hidden aria-hidden="true"><option value="auto">自動</option></select>
          <select id="cfg-kq" v-model="cfg.kq" hidden aria-hidden="true"><option value="auto">自動</option></select></div>
        <label class="field"><span>高品質人聲分離模型</span>
          <select id="cfg-hqv" v-model="cfg.hqv" :disabled="!st.hqv">
            <option value="ep317">ep317（預設，約 640 MB）</option>
            <option value="anvuew">anvuew（結果差不多，快約三成，約 200 MB）</option>
            <option value="average">兩個模型平均（稍乾淨，分離慢約四成，約 840 MB）</option>
          </select></label>
        <label class="field"><span>旋律分析模型</span>
          <select id="cfg-pitch" v-model="cfg.pitch">
            <option value="auto">CREPE（預設）</option>
            <option value="urktv">urktv（較準，只用 CPU，約 50 MB）</option>
            <option v-if="cfg.pitch === 'full' || cfg.pitch === 'tiny'" :value="cfg.pitch">CREPE {{ cfg.pitch }}</option>
          </select></label>
        <label class="field"><span>匯入和升級時的分離速度（大量匯入時建議「快速」）</span>
          <select id="cfg-kov" v-model="cfg.kov"><option value="2">快速（建議，結果幾乎相同）</option><option value="4">最精細（約慢一倍）</option></select></label>
        <label class="row"><input id="cfg-autofine" v-model="cfg.autofine" type="checkbox"> 合音多的歌自動再做一次精細分離（排在佇列最後，不影響其他歌的處理）</label>
        <label class="row"><input id="cfg-parallel" v-model="cfg.parallel" type="checkbox" :disabled="st.parallel_ok === false"> <span>閒置時兩首同時分離（實驗性）：沒在直播時，大量匯入或升級高品質分離可以再快約兩到四成；需要顯示卡記憶體 10 GB 以上 <span id="cfg-parallel-note" class="hint">{{ parallelNote() }}</span></span></label>
        <label class="row"><input id="cfg-lowmem" v-model="cfg.lowmem" type="checkbox"> 省記憶體模式（電腦記憶體不夠時打開）：分離稍慢；沒有顯示卡加速時歌詞辨識比較快，但難唱的歌可能漏幾句</label>
        <div class="field"><span>已經處理過的歌</span>
          <div><button id="cfg-upgrade" type="button" :disabled="upgrading" @click="upgrade">全部歌曲升級高品質分離</button></div>
          <span class="hint">把還沒用新模型處理的歌排進佇列，重新分離人聲與伴奏、重新分析旋律；歌詞、錄音、KEY 設定都保留。排在最後、直播中會暫停，可以放著慢慢跑（有顯示卡一首約 1～2 分鐘）。</span></div>
        <!-- 2.4.0：標準品質的模型名稱不再顯示，值照舊保存 -->
        <input id="cfg-sep" v-model="cfg.sep" type="text" hidden aria-hidden="true">
        <input id="cfg-kara" v-model="cfg.kara" type="text" hidden aria-hidden="true">
      </div>
      <div :hidden="tab !== 'storage'" class="set-pane" data-pane="storage" id="set-pane-storage" role="tabpanel" aria-label="儲存空間">
        <div class="field"><span>儲存空間</span>
          <div id="storage-info" class="hint">{{ storageInfo }}</div>
          <div><button v-show="compactShown" id="storage-compact" @click="compact">{{ armed === "compact" ? "確定壓縮？無法復原" : "壓縮分軌節省空間" }}</button></div></div>
        <label class="row"><input id="cfg-compress" v-model="cfg.compress" type="checkbox"> 壓縮新歌的分軌（檔案約小四成，音質有極小的損失）</label>
        <div class="field"><span>儲存位置（歌曲庫、模型）</span>
          <div id="loc-info" class="storage-info hint">
            <template v-if="STORE.loc && !STORE.err"><div v-for="l in locLines()" :key="l">{{ l }}</div>
              <div v-if="STORE.loc.library_missing" class="warn">找不到歌曲庫的資料夾（外接硬碟沒接上？）</div></template>
            <template v-else>{{ STORE.err || "讀取中…" }}</template>
          </div>
          <div><button id="st-open" type="button" @click="DLG.storage = true">搬移到其他位置…</button></div>
          <div id="storage-old">
            <div v-for="p in STORE.loc?.old || []" :key="p" class="row" role="group" :aria-label="p"><span class="hint">搬移前的舊位置還留著：{{ p }}</span><button type="button" class="ghost danger" @click="confirm2(`old:${p}`) && deleteOld(p)">{{ armed === `old:${p}` ? "確定永久刪除？" : "刪除舊位置" }}</button></div>
          </div></div>
      </div>
      <div :hidden="tab !== 'claude'" class="set-pane" data-pane="claude" id="set-pane-claude" role="tabpanel" aria-label="Claude">
        <label class="field"><span>Anthropic API 金鑰（只有對齊歌詞、練習建議會用到）</span>
          <input id="cfg-key" v-model="cfg.key" type="password" autocomplete="off" :placeholder="cfg.keyPh"></label>
        <label class="field"><span>練習建議的 Claude 模型</span><input id="cfg-model" v-model="cfg.model" type="text"></label>
        <div id="usage" class="usage">
          <div class="usage-head"><span>Claude 用量與費用</span><span class="hint">依官方價目估算，美元</span></div>
          <div id="usage-grid" class="usage-grid"><div v-for="[label, v, sub] in usage.cells" :key="label"><span>{{ label }}</span><b>{{ usd(v) }}</b><span>{{ sub }}</span></div></div>
          <div id="usage-recent" class="usage-recent"><template v-if="usage.none">還沒有使用過 Claude。</template>
            <div v-for="(r, i) in usage.recent" v-else :key="i"><span>{{ r[0] }}</span><span>{{ r[1] }}</span></div></div>
          <label class="field"><span>目前 API 餘額（US$）：到 Anthropic Console 的 Billing 頁面查看後填入，之後會自動扣掉這裡的花費</span>
            <input id="cfg-balance" v-model="cfg.balance" type="text" inputmode="decimal" placeholder="例如 12.50"></label>
          <span class="hint">Anthropic 沒有提供查詢餘額的 API，所以剩餘金額是估計值。Console 網址：console.anthropic.com/settings/billing</span>
        </div>
        <div><button id="cfg-clear-key" class="ghost danger" type="button" @click="clearKey">{{ armed === "key" ? "確定清除金鑰？" : "清除金鑰" }}</button></div>
      </div>
      <div class="row">
        <button id="cfg-save" class="primary" @click="saveSettings()">儲存</button>
        <span class="spacer"></span>
        <button id="cfg-close" class="ghost" @click="closeSettings">關閉</button>
      </div>
  </ModalDialog>
</template>
