<script setup lang="ts">
// 對照 static/index.html 的 #setlist-dlg（2.3.0 直播歌單回顧：本場＋過去場次，可產生 YouTube 章節時間戳、存成文字檔或 Excel）
import { computed, reactive, ref, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { resetSetlistLog } from "../../practice/engine";
import ModalDialog from "../ModalDialog.vue";
import { useArm } from "../../lib/arm";

type Item = { t: number; s?: number; title: string; artist?: string; key?: number };
// file：選單選的場次；loaded：畫面上清單所屬的場次（刪除、匯出都用它，載入中或載入失敗時兩者不同）
const SL = reactive({ file: "", loaded: "", data: null as null | { items: Item[]; started?: number }, hist: [] as { file: string; started: number; count: number; current?: boolean }[] });
const mode = ref("list"), start = ref(""), picked = ref<number[]>([]);
const textEl = ref<HTMLTextAreaElement>();
const busy = ref(false);   // 正在匯出：連按兩次會多存一份
const { armed, confirm2, reset } = useArm();
watch([() => SL.loaded, picked, () => DLG.setlist], reset, { deep: true });   // 換了場次、勾選或關掉視窗，要重新確認

const pad2 = (n: number) => String(n).padStart(2, "0");
const hhmm = (t: number) => { const d = new Date(t * 1000); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`; };
const songStart = (x: Item) => x.s || (x.t - 30);
function hms(sec: number) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, ss = sec % 60;
  return h ? `${h}:${pad2(m)}:${pad2(ss)}` : `${pad2(m)}:${pad2(ss)}`;
}
const items = computed(() => SL.data?.items || []);
const keyTxt = (x: Item) => (x.key ? `（KEY ${x.key > 0 ? "+" : ""}${x.key}）` : "");
const name = (x: Item) => `${x.title}${x.artist ? ` － ${x.artist}` : ""}`;
function slStart() {   // 開台時間（epoch 秒）：同一天的時:分:秒
  const v = start.value, it = items.value[0];
  if (!v || !it) return it ? songStart(it) : 0;
  const [h, m, ss] = v.split(":").map(Number);
  const d = new Date(songStart(it) * 1000); d.setHours(h, m, ss || 0, 0);
  let t = d.getTime() / 1000;
  if (t > songStart(it) + 3600) t -= 86400;   // 跨午夜：開台在前一天
  return t;
}
const text = computed(() => {
  const r = SL.data;
  if (!r || !r.items.length) return "這場還沒有唱過的歌。";
  if (mode.value === "chapters") {
    const st = slStart(), lines: string[] = [];
    let last = 0;
    for (const x of r.items) {
      const off = songStart(x) - st;
      if (off < 0) continue;   // 開台時間之前唱的不列
      // YouTube：第一段 00:00、每段至少 10 秒。fork：第一首離開台不到 10 秒就當 00:00，不被併進「開場」
      if (!lines.length) { lines.push(off < 10 ? `00:00 ${name(x)}` : "00:00 開場"); if (off < 10) continue; }
      if (off - last < 10) continue;
      lines.push(`${hms(off)} ${name(x)}`); last = off;
    }
    return (lines.length ? lines : ["00:00 開場"]).join("\n");   // 每首都在開台時間之前
  }
  const d = new Date((r.started || r.items[0].t) * 1000);
  const head = `${d.getFullYear()}/${pad2(d.getMonth() + 1)}/${pad2(d.getDate())} 歌單`;
  return [head, ...r.items.map((x, i) => `${i + 1}. ${hhmm(songStart(x))} ${name(x)}${keyTxt(x)}`)].join("\n");
});
async function slLoad(file: string) {
  const f = SL.file = file || "";
  let data;
  try { data = await api(`/api/setlist${f ? `?file=${encodeURIComponent(f)}` : ""}`); }
  catch (e) { if (SL.file === f) SL.file = SL.loaded; throw e; }   // 讀不到：選單退回畫面上那場
  if (SL.file !== f) return;   // 回應前又換了場次：舊的清單不要蓋上來（勾選刪除會刪錯場次）
  const same = SL.data && SL.loaded === f;   // 同一場重新讀（例如刪了幾首）：保留改過的開台時間
  SL.data = data; SL.loaded = f;
  const it = SL.data!.items[0];
  // 預設開台時間＝第一首開始的時間（fork：保留秒數，第一首就是 00:00）
  if (it && !same) { const d = new Date(songStart(it) * 1000); start.value = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`; }
  picked.value = [];
}
async function openSetlist() {
  try {
    const hist = await api("/api/setlist/history");
    if (!hist.some((h: any) => h.current)) hist.unshift({ file: "", started: Date.now() / 1000, count: 0, current: true });
    SL.hist = hist; SL.data = null;   // 重新整理場次清單：開台時間跟著重設
    await slLoad("");
    DLG.setlist = true;
  } catch (e: any) { toast(e.message); DLG.setlist = false; }
}
// 從按鈕打開時先讀資料（同原版 openSetlist）
watch(() => DLG.setlist, on => { if (on && !SL.hist.length) openSetlist(); else if (!on) { SL.hist = []; SL.data = null; SL.loaded = ""; } });
const histLabel = (h: typeof SL.hist[number]) => { const d = new Date(h.started * 1000); return `${h.current ? "本場" : `${d.getMonth() + 1}/${d.getDate()} ${hhmm(h.started)}`}（${h.count} 首）`; };
const allOn = computed({ get: () => !!items.value.length && picked.value.length === items.value.length, set: v => (picked.value = v ? items.value.map((_, i) => i) : []) });

async function del() {
  const file = SL.loaded, t = picked.value.map(i => SL.data!.items[i].t);   // 送每首的時間：別的視窗剛刪過幾首的話，同一個序號已經是別首了
  if (!t.length) return toast("請先勾選要刪除的歌");
  if (!confirm2("del")) return;
  try {
    const r = await api("/api/setlist/remove", { json: { file, t } });
    toast(r.removed ? `已刪除 ${r.removed} 首` : "勾的歌已經在別的視窗刪掉了", 2000);
    if (!r.left && file) return openSetlist();   // 過去的場次刪光了：整場一起刪掉
    if (SL.file === file) await slLoad(file);
  } catch (e: any) { toast(e.message); }
}
async function drop() {
  const file = SL.loaded;
  if (!confirm2("drop")) return;
  try { await api("/api/setlist/delete", { json: { file } }); toast("已刪除", 2000); resetSetlistLog(); openSetlist(); }
  catch (e: any) { toast(e.message); }
}
async function copy() {
  try { await navigator.clipboard.writeText(text.value); toast("已複製", 1500); }
  catch { textEl.value!.select(); document.execCommand("copy"); toast("已複製", 1500); }
}
async function save(e: MouseEvent) {
  if (e.detail > 1) return;   // 同 exportLyrics：連按兩下只存一份
  busy.value = true;
  try { await api("/api/export/setlist", { json: { file: SL.loaded, text: text.value, kind: mode.value } }); toast("已存到「下載\\雷虎練唱台」", 3000); }
  catch (e: any) { toast(e.message); }
  finally { busy.value = false; }
}
async function xlsx(e: MouseEvent) {
  if (e.detail > 1) return;
  busy.value = true;
  try { await api("/api/export/setlist", { json: { file: SL.loaded, format: "xlsx", start: slStart() } }); toast("已存到「下載\\雷虎練唱台」", 3000); }
  catch (e: any) { toast(e.message); }
  finally { busy.value = false; }
}
async function newSession() {
  if (!confirm2("new")) return;
  await api("/api/setlist/clear", { json: {} }).catch(e => toast(e.message));
  resetSetlistLog(); openSetlist();
}
</script>

<template>
  <ModalDialog id="setlist-dlg" :open="!!(DLG.setlist && SL.data)" closedby="any" aria-labelledby="sl-title" @close="DLG.setlist = false">
      <h1 id="sl-title">直播歌單</h1>
      <p class="hint">不管是不是直播模式，一首歌播放超過 30 秒就記下來；距離上一首超過 6 小時會自動當成新的一場，同一段時間唱的歌都在同一場。過去的場次也能在這裡回顧、匯出。</p>
      <div class="row sl-opts">
        <select id="sl-session" :value="SL.file" aria-label="選擇場次" @change="slLoad(($event.target as HTMLSelectElement).value).catch(err => toast(err.message))">
          <option v-for="h in SL.hist" :key="h.file" :value="h.file">{{ histLabel(h) }}</option>
        </select>
        <select id="sl-mode" v-model="mode" aria-label="顯示方式"><option value="list">歌單文字</option><option value="chapters">YouTube 章節時間戳</option></select>
        <label v-show="mode === 'chapters'" id="sl-start-f" class="row">開台時間 <input id="sl-start" v-model="start" type="time" step="1"></label>
      </div>
      <div class="sl-items-head row"><label class="row"><input id="sl-all" v-model="allOn" type="checkbox" :disabled="!items.length"> 全選</label>
        <span class="spacer"></span>
        <button id="sl-del" class="ghost danger" type="button" :disabled="!items.length" @click="del">{{ armed === "del" ? `確定刪除 ${picked.length} 首？` : "刪除勾選的歌" }}</button>
        <button id="sl-drop" class="ghost danger" type="button" :disabled="!items.length" @click="drop">{{ armed === "drop" ? (SL.loaded ? "確定刪除這一場？" : "確定清空本場？") : "刪除這一場" }}</button></div>
      <div id="sl-items" class="sl-items">
        <label v-for="(x, i) in items" :key="i"><input v-model="picked" type="checkbox" :value="i"><span class="num">{{ i + 1 }}. {{ hhmm(songStart(x)) }}</span><span>{{ name(x) }}{{ keyTxt(x) }}</span></label>
      </div>
      <p v-show="mode === 'chapters'" id="sl-hint" class="hint">開台時間是影片的 00:00。預設是第一首歌開始的時間，請改成實際開台（影片開始）的時間；YouTube 要至少 3 段、每段 10 秒以上才會顯示章節。</p>
      <textarea ref="textEl" id="sl-text" aria-label="歌單文字" rows="8" readonly :value="text"></textarea>
      <div class="row"><button id="sl-copy" class="primary" @click="copy">複製文字</button><button id="sl-save" class="ghost" :disabled="busy" @click="save">存成文字檔</button><button id="sl-xlsx" class="ghost" :disabled="busy" @click="xlsx">匯出 Excel</button>
        <button id="sl-new" class="ghost danger" @click="newSession">{{ armed === "new" ? "確定開始新的一場？" : "開始新的一場" }}</button>
        <span class="spacer"></span><button id="sl-close" class="ghost" @click="DLG.setlist = false">關閉</button></div>
  </ModalDialog>
</template>
