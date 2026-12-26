<script setup lang="ts">
// 對照 static/index.html 的 #sheet-dlg（1.7：旋律譜圖片）
import { ref, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { NAMES } from "../../lib/util";
import { S } from "../../practice/engine";
import { isPunct } from "../../practice/lyrics";
import ModalDialog from "../ModalDialog.vue";

const layout = ref("phone"), notation = ref("jianpu"), tonic = ref("auto"), useKey = ref(true);
const busy = ref(false), msg = ref(""), first = ref("");
async function go() {
  if (!S.song) return;
  busy.value = true; msg.value = "產生中…"; first.value = "";
  try {
    const lines = S.lines.map(l => ({ t: l.t, end: l.end, text: l.text,
      chars: (l.chars || []).filter(u => !isPunct(u.c)).map(u => ({ c: u.c, t: u.t })) }));
    const r = await api(`/api/songs/${S.song.id}/sheet`, { json: {
      title: S.song.title, artist: S.song.artist || "", key: useKey.value ? S.key : 0,
      layout: layout.value, notation: notation.value, tonic: tonic.value, lines } });
    first.value = r.files[0] || "";
    msg.value = `已存 ${r.files.length} 張圖片${r.tonic ? `（1 = ${r.tonic}）` : ""}到「下載」資料夾：${r.folder}`;
    if (first.value) api("/api/reveal", { json: { path: first.value } }).catch(() => {});   // 直接打開資料夾，不用自己找
  } catch (e: any) { msg.value = e.message; }
  finally { busy.value = false; }
}
const reveal = () => first.value && api("/api/reveal", { json: { path: first.value } }).catch(e => toast(e.message));
// 開啟時清掉上次的訊息（同原版 sheet-open）
watch(() => DLG.sheet, on => { if (on) { msg.value = ""; first.value = ""; } });
</script>

<template>
  <ModalDialog id="sheet-dlg" :open="DLG.sheet" closedby="any" aria-labelledby="sd-title" @close="DLG.sheet = false">
      <h1 id="sd-title">匯出旋律譜圖片</h1>
      <p class="hint">把旋律和歌詞畫成一頁頁的圖片：每句一列，方塊越高音越高、橫向是時間，方塊上標簡譜或音名，下面是歌詞。存成 PNG，手機相簿、平板或印出來都能看。</p>
      <div class="ov-opts">
        <label for="sd-layout">版面</label>
        <select id="sd-layout" v-model="layout"><option value="phone">手機直式（1080×1920）</option><option value="a4">A4（可列印）</option></select>
        <label for="sd-notation">標示</label>
        <select id="sd-notation" v-model="notation"><option value="jianpu">簡譜（1～7）</option><option value="name">音名（C4、D#4）</option><option value="both">簡譜＋音名</option></select>
        <label for="sd-tonic">1 ＝</label>
        <select id="sd-tonic" v-model="tonic"><option value="auto">自動判斷</option><option v-for="(n, i) in NAMES" :key="n" :value="String(i)">{{ n }}</option></select>
        <label for="sd-key">KEY</label>
        <label class="row"><input id="sd-key" v-model="useKey" type="checkbox"> <span>套用目前的 KEY（<span id="sd-key-v">{{ S.key ? `KEY ${S.key > 0 ? "+" : ""}${S.key}` : "原調" }}</span>）</span></label>
      </div>
      <span class="hint">旋律是從原唱自動分析的，沒有節拍資訊，所以用時間位置排版，不是正式的五線譜或簡譜節奏。</span>
      <div class="row"><button id="sd-go" class="primary" :disabled="busy" @click="go">匯出</button><button v-show="first" id="sd-show" class="ghost" @click="reveal">顯示檔案</button><span id="sd-msg" class="hint">{{ msg }}</span></div>
      <div class="row" style="justify-content:flex-end"><button id="sd-close" class="ghost" @click="DLG.sheet = false">關閉</button></div>
  </ModalDialog>
</template>
