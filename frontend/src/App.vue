<script setup lang="ts">
// 對照 static/index.html 的外框與 static/app.js 的「導覽」段
import { onMounted, ref } from "vue";
import { api, toast, toastState } from "./lib/api";
import { app, applyYt } from "./lib/state";
import AboutView from "./views/AboutView.vue";
import LibView from "./views/LibView.vue";

const version = ref("2.3.5");
const ytNotice = ref(false);

// shortcut: 只在開頁時讀一次狀態；原版每秒輪詢 /api/status，背景工作那段移植時改成輪詢
onMounted(async () => {
  try {
    const st = await api("/api/status");
    if (st.version) { version.value = st.version; document.title = `雷虎練唱台 ${st.version}`; }
    if (!!st.yt !== app.ytOn) applyYt(st.yt);
    app.hq = st.hq; app.hqModel = st.hq_model;
  } catch {}
});

/* 2.3.1：YouTube 下載與歌單批次匯入預設隱藏。3 秒內點左上標題五下開啟，開啟時跳一次提醒 */
let clicks: number[] = [];
async function logoClick() {
  const now = Date.now();
  clicks = clicks.filter(t => now - t < 3000); clicks.push(now);
  if (clicks.length < 5 || app.ytOn) return;
  clicks = [];
  try { await api("/api/yt-unlock", { json: {} }); applyYt(true); ytNotice.value = true; }
  catch (e: any) { toast(e.message); }
}
</script>

<template>
  <header class="bar">
    <span class="logo" id="logo" @click="logoClick"><img class="logo-mark" src="/static/icon.png" alt="" width="26" height="26">雷虎練唱台<small id="ver">{{ version }}</small></span>
    <nav class="row">
      <button id="nav-lib" class="tab" :class="{ cur: app.view === 'lib' }" @click="app.view = 'lib'">歌曲庫</button>
      <button id="nav-practice" class="tab" :class="{ cur: app.view === 'practice' }" :disabled="!app.song" @click="app.view = 'practice'">練唱</button>
      <a id="nav-help" class="tab" href="/static/help.html">說明</a>
      <button id="nav-about" class="tab" :class="{ cur: app.view === 'about' }" @click="app.view = 'about'">關於開發者</button>
    </nav>
    <span class="spacer"></span>
    <!-- 直播模式、更新提示、Claude 用量、設定：移植對應功能時加回 -->
  </header>

  <main>
    <!-- v-show 對應原版的 hidden：切換畫面時保留練唱畫面的狀態 -->
    <LibView v-show="app.view === 'lib'" />
    <section v-show="app.view === 'practice'" id="view-practice"></section>
    <AboutView v-show="app.view === 'about'" />
  </main>

  <div id="yt-notice" class="modal" v-if="ytNotice">
    <div class="sheet" role="alertdialog" aria-modal="true" aria-labelledby="ytn-title">
      <h1 id="ytn-title">務必留意 YouTube 平台使用規範</h1>
      <p>已開啟「YouTube 下載」與「歌單批次加入」。使用時請遵守 YouTube 的服務條款，只下載你有權使用的內容。</p>
      <p class="hint">這個提醒只會出現這一次；之後功能會一直保持開啟，更新版本也一樣。</p>
      <div class="row" style="justify-content:flex-end"><button class="primary" autofocus @click="ytNotice = false">我知道了</button></div>
    </div>
  </div>

  <div id="toast" class="toast" role="status" v-show="toastState.shown">{{ toastState.msg }}</div>
</template>
