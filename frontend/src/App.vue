<script setup lang="ts">
// 對照 static/index.html 的外框與 static/app.js 的「導覽」段
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { api, toast, toastState } from "./lib/api";
import { DLG } from "./lib/dialogs";
import { JOBS, pollJobs } from "./lib/jobs";
import { loadSongs } from "./lib/library";
import { app, applyYt, libShown, practiceShown } from "./lib/state";
import { initLive, LIVE, setLive } from "./practice/live";
import { flushLyrics, usd } from "./practice/lyricsPanel";
import { MIC } from "./practice/mic";
import AboutView from "./views/AboutView.vue";
import LibView from "./views/LibView.vue";
import PracticeView from "./views/PracticeView.vue";
import BatchDialog from "./components/dialogs/BatchDialog.vue";
import EditDialog from "./components/EditDialog.vue";
import FineTuneDialog from "./components/FineTuneDialog.vue";
import ExportDialog from "./components/dialogs/ExportDialog.vue";
import OverlayDialog from "./components/dialogs/OverlayDialog.vue";
import KeysDialog from "./components/dialogs/KeysDialog.vue";
import ModalDialog from "./components/ModalDialog.vue";
import ReprocessDialog from "./components/dialogs/ReprocessDialog.vue";
import SetlistDialog from "./components/dialogs/SetlistDialog.vue";
import ShareDialog from "./components/dialogs/ShareDialog.vue";
import SettingsDialog from "./components/dialogs/SettingsDialog.vue";
import SheetDialog from "./components/dialogs/SheetDialog.vue";
import StorageDialog from "./components/dialogs/StorageDialog.vue";

initLive();
const claudeChip = () => {
  const st = JOBS.st;
  return !st?.claude_ready ? "Claude：未設定" : st.session_cost ? `Claude：本次 ${usd(st.session_cost)}` : "Claude：可用（需連網）";
};
function openSettings(usage: boolean) { DLG.setUsage = usage; DLG.settings = true; }
const ytNotice = ref(false);
onMounted(pollJobs);
const bar = ref<HTMLElement>();
// 導覽列的高度給 style.css 用（多選列、直播模式的通知排在它下面）
onMounted(() => new ResizeObserver(() => document.documentElement.style.setProperty("--bar-h", `${bar.value!.offsetHeight}px`)).observe(bar.value!));

// 往下捲超過一段才出現「最上面」
const scrolled = ref(false);
const focusTop = () => bar.value?.querySelector<HTMLElement>("nav .cur")?.focus({ preventScroll: true });
const onScroll = () => {
  const show = scrollY > 400;
  if (!show && scrolled.value && document.activeElement?.classList.contains("to-top")) focusTop();
  scrolled.value = show;
};
onMounted(() => addEventListener("scroll", onScroll, { passive: true }));
onUnmounted(() => removeEventListener("scroll", onScroll));
function toTop(e: MouseEvent) {
  scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  // 按鈕等一下會消失：鍵盤按的，焦點先移到上面；滑鼠點的放掉焦點，不然之後空白鍵變成按分頁、不是播放
  if (e.detail) (e.currentTarget as HTMLElement).blur(); else focusTop();
}

/* 2.3.1：YouTube 下載與歌單批次匯入預設隱藏。3 秒內點左上標題五下開啟，開啟時跳一次提醒 */
let clicks: number[] = [];
// 原版每按一次「歌曲庫」都重新讀清單；切換畫面時由 LibView 的 watch 讀
function navLib() {
  if (app.view === "lib" && !app.live) loadSongs().catch(e => toast(e.message));
  app.view = "lib";
}
// 說明頁在同一個視窗：換頁前錄音要停好、傳完，排著的歌詞先存，不然頁面一換就丟了
async function openHelp(e: MouseEvent) {
  if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;   // 開在新視窗：這頁留著，照瀏覽器預設
  e.preventDefault();
  const busy = () => (MIC.recording ? "正在錄音：先按「■ 停止」再看說明" : MIC.uploading ? "錄音還在上傳，傳完再看說明" : "");
  if (busy()) return toast(busy());
  if (!(await flushLyrics())) return;   // 歌詞沒存到（已經提示原因）：留在這頁，不要丟掉
  if (busy()) return toast(busy());   // 等存檔的時候開始錄音了
  location.href = "/static/help.html";
}
async function logoClick() {
  const now = Date.now();
  clicks = clicks.filter(t => now - t < 3000); clicks.push(now);
  if (clicks.length < 5 || app.ytOn) return;
  clicks = [];
  try { await api("/api/yt-unlock", { json: {} }); applyYt(true); ytNotice.value = true; nextTick(() => document.getElementById("ytn-ok")?.focus()); }
  catch (e: any) { toast(e.message); }
}

/* 有新版本：上方顯示提示。用安裝檔裝的可以一鍵更新（按兩次確認），其他情況連到下載頁 */
const upd = computed(() => JOBS.st?.update);
const updAuto = computed(() => !!upd.value?.can_install && upd.value.state !== "error");
const updBusy = computed(() => (JOBS.st?.jobs || []).some((j: any) => j.status === "queued" || j.status === "running"));
const updArmed = ref(false), updSent = ref(false);
watch(() => JOBS.st, () => (updSent.value = false));
const updText = computed(() => {
  const u = upd.value;
  if (!u) return "";
  if (updSent.value) return "下載更新 0%…";
  if (u.state === "downloading") return `下載更新 ${Math.round(u.progress * 100)}%…`;
  if (u.state === "installing") return "正在安裝更新，程式會自動重新開啟…";
  if (u.state === "error") return `更新失敗，點這裡到下載頁下載 ${u.latest}`;
  if (updArmed.value) return updBusy.value ? "確定更新？進行中的處理會中斷，程式會關閉後自動重新開啟" : "確定更新？程式會關閉，裝好後自動重新開啟";
  return updAuto.value ? `有新版 ${u.latest}，點這裡更新` : `有新版 ${u.latest}，點這裡下載`;
});
async function updClick(e: MouseEvent) {
  if (!updAuto.value) return;   // 不能一鍵更新：交給 data-ext 用瀏覽器開下載頁
  e.preventDefault();
  if (/下載更新|正在安裝/.test(updText.value)) return;
  if (!updArmed.value) {
    updArmed.value = true;
    setTimeout(() => { updArmed.value = false; pollJobs(); }, 5000);
    return;
  }
  updArmed.value = false;
  try { await api("/api/update/install", { method: "POST", json: {} }); updSent.value = true; pollJobs(); }
  catch (err: any) { toast(err.message); }
}
</script>

<template>
  <header ref="bar" class="bar">
    <span class="logo" id="logo" @click="logoClick"><img class="logo-mark" src="/static/icon.png" alt="" width="26" height="26">雷虎練唱台<small id="ver">{{ JOBS.version }}</small></span>
    <nav class="row">
      <button id="nav-lib" class="tab" :class="{ cur: app.view === 'lib' }" @click="navLib">歌曲庫</button>
      <button id="nav-practice" class="tab" :class="{ cur: app.view === 'practice' }" :disabled="!app.song" @click="app.view = 'practice'">練唱</button>
      <a id="nav-help" class="tab" href="/static/help.html" @click="openHelp">說明</a>
      <button id="nav-about" class="tab" hidden :class="{ cur: app.view === 'about' }" @click="app.view = 'about'">關於開發者</button>
    </nav>
    <span class="spacer"></span>
    <button id="live-toggle" class="tab" :class="{ cur: app.live }" title="直播時用：只留歌曲清單和大字歌詞，加上播放、KEY、音量和歌詞即時調整" @click="setLive(!app.live)">直播模式</button>
    <a v-if="upd?.latest" id="update-chip" class="chip new" :href="upd.url"
      :data-ext="updAuto ? undefined : ''" title="更新會保留歌曲庫、錄音和設定" @click="updClick">{{ updText }}</a>
    <!-- 2.3.7（上游 96eea6f、2b390f3）：沒設定 Claude 就不佔位置（設定 › Claude 可以設定） -->
    <button v-if="JOBS.st?.claude_ready" id="claude-chip" class="chip ok" title="查看 Claude 用量" @click="openSettings(true)">{{ claudeChip() }}</button>
    <button id="btn-settings" class="ghost" @click="openSettings(false)">設定</button>
  </header>

  <main>
    <!-- v-show 對應原版的 hidden：切換畫面時保留練唱畫面的狀態 -->
    <LibView v-show="libShown()" />
    <PracticeView v-show="practiceShown()" />
    <AboutView v-show="app.view === 'about'" />
  </main>
  <button v-show="scrolled" type="button" class="to-top" aria-label="回到最上面" @click="toTop">↑ 最上面</button>

  <ModalDialog id="yt-notice" :open="ytNotice" role="alertdialog" aria-labelledby="ytn-title" @close="ytNotice = false">
      <h1 id="ytn-title">務必留意 YouTube 平台使用規範</h1>
      <p>已開啟「YouTube 下載」與「歌單批次加入」。使用時請遵守 YouTube 的服務條款，只下載你有權使用的內容。</p>
      <p class="hint">這個提醒只會出現這一次；之後功能會一直保持開啟，更新版本也一樣。</p>
      <div class="row" style="justify-content:flex-end"><button id="ytn-ok" class="primary" @click="ytNotice = false">我知道了</button></div>
  </ModalDialog>

  <OverlayDialog />
  <SheetDialog />
  <SetlistDialog />
  <ExportDialog />
  <BatchDialog />
  <ShareDialog />
  <SettingsDialog />
  <StorageDialog />
  <ReprocessDialog />
  <KeysDialog />
  <EditDialog v-model="DLG.edit" />
  <FineTuneDialog />

  <!-- 歌詞微調列的「換歌詞」：歌詞面板的「換歌詞」分頁暫時搬進來（LyricsPanel 的 Teleport） -->
  <ModalDialog id="ls-dlg" :open="LIVE.lsDlg" keep closedby="any" aria-labelledby="lsd-title" @close="LIVE.lsDlg = false">
      <h1 id="lsd-title">換歌詞</h1>
      <div id="lsd-body"></div>
      <div class="row" style="justify-content:flex-end"><button id="lsd-close" class="ghost" @click="LIVE.lsDlg = false">關閉</button></div>
  </ModalDialog>

  <div id="toast" class="toast" popover="manual" role="status" v-show="toastState.shown">{{ toastState.msg }}</div>
</template>
