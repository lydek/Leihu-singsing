<script setup lang="ts">
// 對照 static/index.html 的 #view-lib 與 app.js 的「歌曲庫」段
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import JobsList from "../components/JobsList.vue";
import LibPager from "../components/LibPager.vue";
import SongRow from "../components/SongRow.vue";
import { api, toast } from "../lib/api";
import { JOBS, liveOverride, pollJobs, ytResume } from "../lib/jobs";
import { openBatch } from "../lib/batch";
import { batchCategory, batchDelete, batchPrioritize, importCategory, importFiles, LIB, libItems, libReady, libSearch, loadSongs, lyrNeedsFix, setCat, songMatches } from "../lib/library";
import { app, libShown, type Song } from "../lib/state";
import { openSong, S } from "../practice/engine";
import { unsentTakes } from "../practice/mic";
import { DLG } from "../lib/dialogs";
import { closePops, popPick, popToggle } from "../lib/pops";
import { useArm } from "../lib/arm";
import { DRAW, drawSong, LIVE, queueAdd, queueClear, queueMove, queueNext, queueRemove, queueSongs, queueStep } from "../practice/live";
import { store } from "../lib/store";
import { imeBusy } from "../lib/util";

/* 直播暫停、YouTube 限制下載的提示（資料來自 pollJobs） */
const liveHold = computed(() => { const l = JOBS.st?.live; return l && l.hold && l.holding ? l : null; });
const ytPausedN = computed(() => LIB.songs.filter(s => s.dl_state === "paused").length);
const ytPauseShown = computed(() => !!JOBS.st?.yt_pause?.on || ytPausedN.value > 0);

const SCOPE_PH: Record<string, string> = { name: "搜尋曲名、歌手", lyrics: "搜尋歌詞（輸入記得的一句）", all: "搜尋曲名、歌手、歌詞" };
const fileEl = ref<HTMLInputElement>();

// 切回歌曲庫就重新讀一次（同原版 show("lib")）
// fork（B24）：要確認的操作一律改按鈕文字，3 秒內再按一次才做
const { armed, confirm2, reset } = useArm();
// 選單收起來就取消「確定清除所有說明？」
const libPopToggle = (e: Event) => { popToggle(e); if ((e as ToggleEvent).newState === "closed" && armed.value === "notes") reset(); };
/* 2.4.1（上游 2b390f3）：全部歌曲下方的說明一次收掉（3 秒內按兩次） */
async function clearNotes() {
  if (!confirm2("notes")) return;   // 第一次按：選單不收（data-stay），按鈕改成確認文字
  document.getElementById("lib-more-btn")?.focus(); closePops();
  try { const r = await api("/api/notes/dismiss-all", { json: {} }); toast(`已收掉 ${r.removed} 則說明`, 2500); loadSongs(); }
  catch (e: any) { toast(e.message); }
}
watch(() => app.view, v => { if (v === "lib" && !app.live) loadSongs(); });
loadSongs();   // 啟動時不論是不是直播模式都先讀（同原版「啟動」段）

/* 分類 */
const count = (c: string) => LIB.songs.filter(s => c === "__all__" || (c === "__flag__" ? lyrNeedsFix(s) : c === "__none__" ? !s.category : s.category === c)).length;
const catItems = computed(() => {
  const items: [string, string][] = [["__all__", "全部"], ...LIB.cats.map(c => [c, c] as [string, string])];
  if (LIB.cats.length) items.push(["__none__", "未分類"]);
  if (LIB.songs.some(lyrNeedsFix) || LIB.cur === "__flag__") items.push(["__flag__", "歌詞待修"]);
  return items;
});
const realCat = computed(() => LIB.cats.includes(LIB.cur));
// 分類很多時分類列自己捲動：分類有變、換分類、切回歌曲庫、開關直播模式（分類列高度不同）時，目前選的分類要看得到（只捲分類列，不捲整頁）。
// 比內容不比陣列：每次重讀歌曲庫都是新陣列，背景工作做完一首就會把使用者捲到一半的分類列拉回去
watch([() => LIB.cats.join("\n"), () => LIB.cur, () => app.view, () => app.live], async () => {
  await nextTick();
  const box = document.getElementById("cats"), c = box?.querySelector<HTMLElement>(".cur");
  if (!box || !c) return;
  const at = c.getBoundingClientRect().top - box.getBoundingClientRect().top;
  if (at < 0 || at + c.offsetHeight > box.clientHeight) box.scrollTop += at;
});

// 新增分類、改名都是把按鈕換成輸入框：Enter 或離開輸入框就送出，Esc 取消
const adding = ref(false), renaming = ref(false), catText = ref("");
const catEl = ref<HTMLInputElement | null>(null);
const setCatEl = (el: unknown) => { catEl.value = el as HTMLInputElement | null; };
async function focusCatInput(select = false) {
  await nextTick();
  catEl.value?.focus();
  if (select) catEl.value?.select();
}
function startAdd() { catText.value = ""; adding.value = true; focusCatInput(); }
function startRename() { catText.value = LIB.cur; renaming.value = true; focusCatInput(true); }
async function catDone(ok: boolean) {
  if (!adding.value && !renaming.value) return;   // Enter 之後的 blur 不要再送一次
  const v = catText.value.trim(), name = LIB.cur, wasRename = renaming.value;
  adding.value = renaming.value = false;
  if (ok && v && !(wasRename && v === name)) {
    try {
      LIB.cats = await api("/api/categories", { json: wasRename ? { action: "rename", name, new: v } : { action: "add", name: v } });
      setCat(v);
    } catch (e: any) { toast(e.message); }
  }
  if (wasRename) loadSongs();
}
// 新增分類：點別處就取消；切到別的程式（整個視窗失焦）不算，回來還能繼續打
function catBlur() { if (document.hasFocus()) catDone(false); }
watch(() => LIB.cur, () => { if (armed.value === "cat") reset(); });   // 換分類後要重新確認，不會刪到新選的分類
async function catDel() {
  if (!confirm2("cat")) return;
  try { await api("/api/categories", { json: { action: "delete", name: LIB.cur } }); setCat("__all__"); }
  catch (e: any) { toast(e.message); }
  loadSongs();
}

/* 搜尋、排序 */
const qText = ref("");
watch(qText, v => { LIB.q = v.trim().toLowerCase(); libSearch(); });
watch(() => LIB.scope, v => { store.set("libScope", v); libSearch(); });
watch(() => LIB.sort, v => store.set("libSort", v));

/* 清單：依排序或搜尋結果排列；依歌手排時插入歌手標題 */
type Row = { head: string; cls: string } | { song: Song };
const rows = computed<Row[]>(() => {
  const items = libItems(LIB.songs.filter(songMatches));
  const byArtist = LIB.sort === "artist" && !LIB.q;
  const out: Row[] = [];
  let lastArtist: string | null = null;
  for (const s of items) {
    if ("head" in s) { out.push({ head: s.head, cls: "sim-head" }); continue; }
    if (byArtist && (s.artist || "") !== lastArtist) {
      lastArtist = s.artist || "";
      out.push({ head: lastArtist || "（未填歌手）", cls: "artist-head" });
    }
    out.push({ song: s });
  }
  return out;
});

// 分頁：只切畫面，搜尋、抽歌、全選照樣看全部；切在同一位歌手中間時，下一頁開頭再放一次標題
const PAGE_SIZES = [20, 50, 100];
const pageSize = ref(PAGE_SIZES.includes(store.get("libPageSize", 20)) ? store.get("libPageSize", 20) : 20), pageAt = ref(0);
const songTotal = computed(() => rows.value.filter(r => "song" in r).length);
const pageMax = computed(() => Math.max(0, Math.ceil(songTotal.value / pageSize.value) - 1));
const page = computed(() => Math.min(pageAt.value, pageMax.value));   // 刪歌後頁數變少時停在最後一頁
const pageRows = computed(() => {
  const from = page.value * pageSize.value, out: Row[] = [];
  let n = 0, head: Row | null = null;
  for (const r of rows.value) {
    if ("head" in r) { head = r; continue; }
    if (n >= from && n < from + pageSize.value) { if (head) out.push(head); head = null; out.push(r); }
    n++;
  }
  return out;
});
watch(pageSize, v => store.set("libPageSize", v));
watch([() => LIB.cur, () => LIB.q, () => LIB.scope, () => LIB.sort, pageSize], () => { pageAt.value = 0; });
function goPage(d: number) {
  pageAt.value = page.value + d;
  nextTick(() => document.querySelector(".lib-pager")?.scrollIntoView({ block: "nearest" }));   // 按下面那組時回到清單開頭；按上面那組時畫面不動
}

// 直播模式的清單不插歌手標題（同原版 renderLiveSongs）
const liveRows = computed<Row[]>(() => libItems(LIB.songs.filter(songMatches)).map(s => ("head" in s ? { head: s.head, cls: "sim-head" } : { song: s })));
const liveOpen = (id: string) => openSong(id).catch(e => toast(e.message));   // fork（F15）：開不起來要說

/* fork（UX 審查 B25）：多選。全選只選目前分類／搜尋結果（不含「相近的歌」）；換分類或搜尋就清掉，離開歌曲庫就結束 */
// 照畫面上的順序；只算看得到的歌，搜尋範圍、分類改了以後看不到的勾選不會被批次處理
const pickable = computed(() => rows.value.flatMap(r => ("song" in r && songMatches(r.song) ? [r.song] : [])));
const picked = computed(() => pickable.value.filter(s => LIB.pick?.has(s.id)));
const pickAll = computed({
  get: () => !!pickable.value.length && pickable.value.every(s => LIB.pick?.has(s.id)),
  set: v => { LIB.pick = new Set(v ? pickable.value.map(s => s.id) : []); },
});
const pickPrio = computed(() => picked.value.filter(s => !s.steps?.pitch));   // 同每首歌的「優先處理」：只有還沒處理好的
const pickTakes = computed(() => picked.value.reduce((n, s) => n + (s.takes || 0) + unsentTakes(s.id), 0));
const togglePicking = () => { LIB.pick = LIB.pick ? null : new Set(); };
watch([() => LIB.cur, () => LIB.q, () => LIB.scope], () => { if (LIB.pick?.size) LIB.pick = new Set(); });
watch([() => app.view, () => app.live], () => { LIB.pick = null; });
watch(() => [...(LIB.pick || [])].join(), () => { if (armed.value === "pickdel") reset(); });   // 選的歌變了要重新確認
const ids = () => picked.value.map(s => s.id);
function pickCat(e: Event) {
  const el = e.target as HTMLSelectElement, v = el.value;
  el.value = "";
  if (v && picked.value.length) batchCategory(ids(), v === "__none__" ? "" : v);
}
const pickDel = () => { if (picked.value.length && confirm2("pickdel")) batchDelete(ids()); };

// 讀到了，按鈕跟著說明一起不見：焦點移到搜尋框，不留在空白處
async function reload() {
  await loadSongs();
  if (libReady()) nextTick(() => { if (document.activeElement === document.body) document.getElementById("lib-q")?.focus(); });
}

/* YouTube 單一網址 */
const ytUrl = ref(""), ytMsg = ref(""), ytErr = ref(false), ytBusy = ref(false);
watch(ytUrl, () => { ytMsg.value = ""; ytErr.value = false; });
async function ytSubmit() {
  const url = ytUrl.value.trim();
  ytErr.value = false;
  if (!url) { ytMsg.value = "先貼上 YouTube 影片網址"; ytErr.value = true; return; }
  // 原版：歌單網址或不是網址（歌手＋歌名）交給批次加入
  if (/[?&]list=(?!RD)/.test(url) || !/youtu\.?be/i.test(url)) { ytUrl.value = ""; return openBatch(url); }
  ytBusy.value = true; ytMsg.value = "加入佇列…";
  try {
    const r = await api("/api/youtube", { json: { url, category: importCategory() } });
    ytUrl.value = "";
    await nextTick();   // 清空網址會觸發上面的 watch 清掉訊息，等它跑完再寫
    ytMsg.value = r.retried ? "這首之前下載失敗或取消過，已用原本那一項重新下載。" : "已開始下載，完成後會自動分離、分析旋律並找線上歌詞。";
    loadSongs(); pollJobs();
  } catch (e: any) { ytMsg.value = e.message; ytErr.value = true; }
  finally { ytBusy.value = false; }
}

/* 音訊匯入：選檔或拖進視窗 */
function onPick(e: Event) {
  const inp = e.target as HTMLInputElement;
  importFiles([...(inp.files || [])]);
  inp.value = "";
}
const dragOver = ref(false);
const hasFiles = (e: DragEvent) => !!e.dataTransfer?.types?.includes("Files");
// 拖進來的是檔案就一律擋掉預設動作：不在歌曲庫畫面時，放開會讓視窗直接打開那個檔案、離開練唱台
function onDragIn(e: DragEvent) {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragOver.value = libShown();
  if (!dragOver.value && e.dataTransfer) e.dataTransfer.dropEffect = "none";   // 游標顯示不能放
}
function onDragOut() { dragOver.value = false; }
function onDrop(e: DragEvent) {
  if (!hasFiles(e)) return;
  e.preventDefault();
  if (libShown() && e.dataTransfer?.files?.length) importFiles([...e.dataTransfer.files]);
}
const DRAG: [string, (e: any) => void][] = [["dragenter", onDragIn], ["dragover", onDragIn], ["dragleave", onDragOut], ["drop", onDragOut], ["drop", onDrop]];
onMounted(() => DRAG.forEach(([ev, fn]) => document.addEventListener(ev, fn)));
onUnmounted(() => DRAG.forEach(([ev, fn]) => document.removeEventListener(ev, fn)));
</script>

<template>
  <section id="view-lib">
    <div class="lib-head">
      <h1>歌曲庫</h1>
      <label class="btn primary">音訊匯入<input ref="fileEl" id="import" type="file" accept="audio/*,.mp3,.wav,.flac,.ogg,.m4a,.aac,.opus,.wma" multiple hidden @change="onPick"></label>
      <span class="pop-wrap">
        <button id="lib-more-btn" type="button" popovertarget="lib-more-pop" aria-expanded="false" aria-label="更多功能" title="更多功能">⋯</button>
        <div id="lib-more-pop" popover="auto" class="pop menu down" @toggle="libPopToggle" @click.capture="popPick">
          <button id="lib-setlist" type="button" title="這段時間唱過的歌，也能回顧過去的場次、產生 YouTube 章節" @click="DLG.setlist = true">直播歌單</button>
          <button id="export-open" type="button" @click="DLG.export = true">匯出歌單</button>
          <button id="notes-clear" type="button" data-stay title="把所有歌曲下方的說明文字（已自動套用歌詞、分離提醒…）一次收掉" @click="clearNotes">{{ armed === "notes" ? "確定清除所有說明？" : "清除所有說明" }}</button>
        </div>
      </span>
    </div>
    <form id="yt-form" class="yt yt-only" @submit.prevent="ytSubmit">
      <label for="yt-url" class="yt-label">YouTube</label>
      <input id="yt-url" v-model="ytUrl" type="text" inputmode="url" autocomplete="off" placeholder="https://www.youtube.com/watch?v=…">
      <button id="yt-go" type="submit" :disabled="ytBusy">下載並分析</button>
      <button id="batch-open" type="button" class="ghost" title="一次加入多首：多個網址、歌單網址、歌手＋歌名，或 Excel 歌單" @click="DLG.batch = true">批次加入</button>
      <span id="yt-msg" class="hint" :class="{ err: ytErr }">{{ ytMsg }}</span>
    </form>
    <div id="drop" class="drop" :class="{ over: dragOver, compact: LIB.songs.length }" role="button" tabindex="0" aria-label="音訊匯入：選擇音訊檔"
      @click="fileEl?.click()" @keydown.enter.space.exact.prevent="fileEl?.click()">
      <b>音訊匯入</b>：點這裡選擇音訊檔，或把檔案拖進來（可以一次多首）
      <span v-if="!LIB.songs.length" class="hint">支援 MP3、WAV、FLAC、OGG、M4A、AAC、OPUS、WMA。匯入後會自動分離主唱、合音、伴奏，分析旋律並套用歌詞。</span></div>
    <JobsList />
    <div id="live-queue" class="live-queue">
      <div class="row"><b>待唱清單</b><span id="lq-n" class="hint">{{ queueSongs().length ? `${queueSongs().length} 首` : "" }}</span><span class="spacer"></span>
        <button id="lq-next" class="primary" :disabled="!queueSongs().length" title="載入清單第一首（Ctrl+Alt+N）" @click="queueNext">下一首</button>
        <button id="lq-clear" class="ghost" :disabled="!LIVE.queue.length || !libReady()" @click="confirm2('lq') && queueClear()">{{ armed === "lq" ? "確定清空？" : "清空" }}</button></div>
      <div id="lq-list" class="lq-list">
        <div v-for="(q, i) in queueSongs()" :key="q.id" class="lq-item"><span class="n">{{ i + 1 }}</span><span class="t" :title="q.title + (q.artist ? ` － ${q.artist}` : '')">{{ q.title + (q.artist ? ` － ${q.artist}` : "") }}</span><span class="lq-acts">
          <button :disabled="!i" class="ghost" title="移到最前" :aria-label="`把「${q.title}」移到最前`" @click="queueMove(q.id, 0)">⤒</button>
          <button :disabled="!i" class="ghost" title="往前移" :aria-label="`把「${q.title}」往前移`" @click="queueStep(q.id, -1)">▲</button>
          <button :disabled="i === queueSongs().length - 1" class="ghost" title="往後移" :aria-label="`把「${q.title}」往後移`" @click="queueStep(q.id, 1)">▼</button>
          <button class="ghost" title="從清單移除" :aria-label="`把「${q.title}」從清單移除`" @click="queueRemove(q.id)">✕</button></span></div>
      </div>
      <span v-show="!queueSongs().length" id="lq-hint" class="hint">在下面的歌點「＋」加進清單；一首唱完會自動載入下一首。</span>
    </div>
    <div class="lib-tools">
      <nav id="cats" class="cats" aria-label="分類">
        <template v-for="[key, label] in catItems" :key="key">
          <input v-if="renaming && key === LIB.cur" :ref="setCatEl" v-model="catText" class="cat-input" aria-label="分類名稱"
            @keydown.enter="!imeBusy($event) && catDone(true)" @keydown.esc="!imeBusy($event) && catDone(false)" @blur="catDone(true)">
          <button v-else class="cat" :class="{ cur: LIB.cur === key }" @click="setCat(key)"><span>{{ label }}</span><span class="n">{{ count(key) }}</span></button>
        </template>
        <input v-if="adding" :ref="setCatEl" v-model="catText" class="cat-input" aria-label="新分類的名稱" placeholder="例如：日文歌"
          @keydown.enter="!imeBusy($event) && catDone(true)" @keydown.esc="!imeBusy($event) && catDone(false)" @blur="catBlur">
        <button v-else class="cat add" @click="startAdd">＋ 新增分類</button>
      </nav>
      <span class="lib-right">
        <button v-if="!app.live" id="lib-pick" :aria-pressed="!!LIB.pick" title="勾選多首歌一起換分類、優先處理或刪除" @click="togglePicking">{{ LIB.pick ? "結束多選" : "多選" }}</button>
        <button id="lib-draw" :disabled="DRAW.busy || !libReady()" title="從目前顯示的歌（分類、搜尋結果）裡隨機抽一首處理好的歌，直接進練唱" @click="drawSong">抽歌</button>
        <select id="lib-sort" v-model="LIB.sort" aria-label="排序"><option value="new">最新加入</option><option value="title">依曲名</option><option value="artist">依歌手</option><option value="recent">最近練過</option><option value="most">最常唱</option></select>
        <select id="lib-scope" v-model="LIB.scope" aria-label="搜尋範圍" title="搜尋範圍">
          <option value="name">搜歌名、歌手</option>
          <option value="lyrics">搜歌詞</option>
          <option value="all">全部都搜</option>
        </select>
        <input id="lib-q" v-model="qText" type="search" :placeholder="SCOPE_PH[LIB.scope] || SCOPE_PH.name" aria-label="搜尋歌曲">
      </span>
    </div>
    <div id="cat-tools" class="row cat-tools" v-if="realCat">
      <span id="cat-hint" class="hint">匯入的歌會放進「{{ LIB.cur }}」</span>
      <button id="cat-rename" class="ghost" @click="startRename">改名</button>
      <button id="cat-del" class="ghost danger" @click="catDel">{{ armed === "cat" ? "確定刪除？歌曲會移到未分類" : "刪除分類" }}</button>
    </div>
    <div v-if="liveHold" id="live-hold" class="yt-pause live-hold" role="status">
      <div><b>直播中或顯示卡忙碌，背景工作已暫停。</b>
        <span class="hint"><span id="live-hold-why">{{ liveHold.reason ? `原因：${liveHold.reason}。` : "" }}</span>全部歌曲升級高品質分離、高品質分離、精細分離會把顯示卡吃滿，直播畫面和 VTube Studio 會掉格；直播軟體關掉、關閉直播模式或顯示卡空出來後會自動繼續。這段時間匯入的歌照常處理（只用 CPU＋輕量模型，之後自動補做高品質分離），KEY 轉換、錄音評分也不受影響。</span></div>
      <button id="live-hold-go" class="ghost" title="接下來一小時不管直播偵測，照常處理（會影響直播流暢度）" @click="confirm2('hold') && liveOverride()">{{ armed === "hold" ? "確定一小時內照常處理？" : "直播中也照常處理" }}</button>
    </div>
    <div v-if="ytPauseShown" id="yt-pause" class="yt-pause" role="alert">
      <div><b>YouTube 暫時限制了下載，已自動暫停後面的下載。</b>
        <span class="hint">短時間內下載太多次時 YouTube 會暫時擋住這個網路，通常幾小時到一天會恢復。請先不要再下載，也不要開 VPN 重試。</span>
        <span id="yt-pause-n" class="hint">{{ ytPausedN ? `目前暫停 ${ytPausedN} 首。` : "" }}</span></div>
      <button id="yt-resume" @click="ytResume">繼續下載</button>
    </div>
    <div v-if="LIB.pick && !app.live" id="pick-bar" class="row pick-bar">
      <label class="row"><input type="checkbox" v-model="pickAll" :disabled="!pickable.length"> 全選 {{ pickable.length }} 首</label>
      <span class="num" aria-live="polite">已選 {{ picked.length }} 首</span>
      <select aria-label="移到分類" :disabled="LIB.busy || !picked.length" @change="pickCat">
        <option value="">移到分類…</option>
        <option value="__none__">未分類</option>
        <option v-for="c in LIB.cats" :key="c" :value="c">{{ c }}</option>
      </select>
      <button :disabled="LIB.busy || !pickPrio.length" title="還沒處理好的歌排到處理佇列最前面" @click="batchPrioritize(pickPrio.map(s => s.id))">優先處理{{ pickPrio.length ? `（${pickPrio.length}）` : "" }}</button>
      <button class="ghost danger" :disabled="LIB.busy || !picked.length" @click="pickDel">{{ armed === "pickdel" ? (pickTakes ? `確定刪除 ${picked.length} 首？含 ${pickTakes} 筆錄音` : `確定刪除 ${picked.length} 首？`) : "刪除" }}</button>
      <span class="spacer"></span>
      <button class="ghost" @click="LIB.pick = null">完成</button>
    </div>
    <LibPager v-if="!app.live && songTotal > PAGE_SIZES[0]" v-model:size="pageSize" :page="page" :total="songTotal" :sizes="PAGE_SIZES" label="歌曲庫分頁（清單上面）" live @go="goPage" />
    <div id="songs" class="songs">
      <div v-if="LIB.missing || LIB.load === 'failed'" id="lib-missing" class="empty" role="alert">{{ LIB.missing ? "找不到歌曲庫的資料夾（外接硬碟沒接上？）" : "讀不到歌曲清單。" }}
        <button @click="reload">重新讀取</button></div>
      <div v-else-if="LIB.load === 'loading'" class="empty">載入中…</div>
      <div v-else-if="!LIB.songs.length" class="empty">歌曲庫是空的。匯入第一首歌，處理完就能開始練。</div>
      <div v-else-if="!rows.length" class="empty">{{ LIB.q ? "找不到符合的歌曲。" : app.live ? "這個分類還沒有歌。" : "這個分類還沒有歌。匯入歌曲，或在其他歌的「分類」選單把歌放進來。" }}</div>
      <!-- 直播模式：精簡清單，點一下開始、＋加進待唱清單 -->
      <template v-for="(r, i) in liveRows" v-else-if="app.live" :key="'song' in r ? r.song.id : 'h' + i">
        <div v-if="'head' in r" class="sim-head">{{ r.head }}</div>
        <!-- fork（F15）：「＋」改成並排的按鈕（原本是按鈕裡的 span，鍵盤到不了） -->
        <div v-else class="live-row">
          <button class="live-song" :class="{ cur: S.song && S.song.id === r.song.id }" :disabled="!r.song.steps?.pitch"
            :title="`${r.song.steps?.pitch ? '開始這首' : '還沒處理好'}：${r.song.title}${r.song.artist ? ` － ${r.song.artist}` : ''}`" @click="liveOpen(r.song.id)">
            <span class="t">{{ (lyrNeedsFix(r.song) ? "⚑ " : "") + r.song.title }}</span><span class="a">{{ LIB.q && LIB.snip[r.song.id] ? `「${LIB.snip[r.song.id]}」`
              : [r.song.artist, r.song.key ? `KEY ${r.song.key > 0 ? "+" : ""}${r.song.key}` : ""].filter(Boolean).join("・") }}</span>
          </button>
          <button v-if="r.song.steps?.pitch" class="add" title="加進待唱清單" :aria-label="`把「${r.song.title}」加進待唱清單`" @click="queueAdd(r.song.id)">＋</button>
        </div>
      </template>
      <table v-else class="song-table">
        <thead><tr>
          <th v-if="LIB.pick" scope="col"><span class="sr-only">選取</span></th>
          <th scope="col">歌曲</th><th scope="col">長度</th><th scope="col">狀態</th><th scope="col"><span class="sr-only">操作</span></th>
        </tr></thead>
        <template v-for="(r, i) in pageRows" :key="'song' in r ? r.song.id : 'h' + i">
          <tbody v-if="'head' in r" :class="r.cls"><tr><th :colspan="LIB.pick ? 5 : 4" scope="rowgroup">{{ r.head }}</th></tr></tbody>
          <SongRow v-else :s="r.song" @edit="DLG.edit = $event" />
        </template>
      </table>
    </div>
    <LibPager v-if="!app.live && songTotal > PAGE_SIZES[0]" v-model:size="pageSize" :page="page" :total="songTotal" :sizes="PAGE_SIZES" label="歌曲庫分頁（清單下面）" @go="goPage" />
  </section>
</template>
