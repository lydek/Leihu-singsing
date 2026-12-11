<script setup lang="ts">
// 對照 static/index.html 的外框與 static/app.js 的「導覽」段
import { onMounted, ref } from "vue";
import { api, toastState } from "./lib/api";
import AboutView from "./views/AboutView.vue";

type View = "lib" | "practice" | "about";
const view = ref<View>("lib");
const song = ref(null);   // 開啟的歌；歌曲庫移植後由它設定
const version = ref("2.3.5");

// shortcut: 只在開頁時讀一次版本；原版每秒輪詢 /api/status，背景工作那段移植時改成輪詢
onMounted(async () => {
  try {
    const st = await api("/api/status");
    if (st.version) { version.value = st.version; document.title = `雷虎練唱台 ${st.version}`; }
  } catch {}
});
</script>

<template>
  <header class="bar">
    <span class="logo" id="logo"><img class="logo-mark" src="/static/icon.png" alt="" width="26" height="26">雷虎練唱台<small id="ver">{{ version }}</small></span>
    <nav class="row">
      <button id="nav-lib" class="tab" :class="{ cur: view === 'lib' }" @click="view = 'lib'">歌曲庫</button>
      <button id="nav-practice" class="tab" :class="{ cur: view === 'practice' }" :disabled="!song" @click="view = 'practice'">練唱</button>
      <a id="nav-help" class="tab" href="/static/help.html">說明</a>
      <button id="nav-about" class="tab" :class="{ cur: view === 'about' }" @click="view = 'about'">關於開發者</button>
    </nav>
    <span class="spacer"></span>
    <!-- 直播模式、更新提示、Claude 用量、設定：移植對應功能時加回 -->
  </header>

  <main>
    <!-- v-show 對應原版的 hidden：切換畫面時保留練唱畫面的狀態 -->
    <section v-show="view === 'lib'" id="view-lib"><h1>歌曲庫</h1></section>
    <section v-show="view === 'practice'" id="view-practice"></section>
    <AboutView v-show="view === 'about'" />
  </main>

  <div id="toast" class="toast" role="status" v-show="toastState.shown">{{ toastState.msg }}</div>
</template>
