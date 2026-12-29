<script setup lang="ts">
// 對照 static/index.html 的 #export-dlg（2.3.0 匯出歌單：網頁（給觀眾看）、Excel、可以再匯回的 CSV）
import { computed, ref, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { LIB } from "../../lib/library";
import { app } from "../../lib/state";
import { store } from "../../lib/store";
import ModalDialog from "../ModalDialog.vue";

const fmt = ref("html"), scope = ref("all"), title = ref(""), ready = ref(true), showKey = ref(true), busy = ref(false);
const curName = computed(() => (LIB.cur === "__all__" || LIB.cur === "__flag__" ? "全部" : LIB.cur === "__none__" ? "未分類" : LIB.cur));
const noCur = computed(() => LIB.cur === "__all__" || LIB.cur === "__flag__");
// 關掉 YouTube 功能時 CSV 選項會藏起來：選著的 CSV 改回網頁（原版 applyYt）
watch(() => app.ytOn, on => { if (!on && fmt.value === "csv") fmt.value = "html"; }, { immediate: true });
watch(() => DLG.export, on => {
  if (!on) return;
  if (noCur.value) scope.value = "all";
  title.value = store.get("exportTitle", "");
});
watch(title, t => store.set("exportTitle", t.trim()));   // 誤點外面、按 Esc 關掉，打好的標題還在
async function go() {
  busy.value = true;   // 連按兩次會多匯出一份
  try {
    const r = await api("/api/export/songlist", { json: {
      format: fmt.value, category: scope.value === "cur" ? LIB.cur : "__all__", ready_only: ready.value,
      show_key: showKey.value, title: title.value.trim() } });
    toast(`已匯出 ${r.count} 首，存到「下載\\雷虎練唱台」`, 4000);
    DLG.export = false;
  } catch (e: any) { toast(e.message); }
  finally { busy.value = false; }
}
</script>

<template>
  <ModalDialog id="export-dlg" :open="DLG.export" closedby="any" aria-labelledby="ex-title-h" @close="DLG.export = false">
      <h1 id="ex-title-h">匯出歌單</h1>
      <div class="field"><span>格式</span>
        <label class="row"><input v-model="fmt" type="radio" name="ex-fmt" value="html"> 網頁：給觀眾看，可以搜尋、依分類切換</label>
        <label class="row"><input v-model="fmt" type="radio" name="ex-fmt" value="xlsx"> Excel（.xlsx）：可以自己排版、篩選</label>
        <label class="row yt-only"><input v-model="fmt" type="radio" name="ex-fmt" value="csv"> 練唱台歌單（.csv）：備份、換電腦用</label>
        <span class="hint">網頁檔可以直接傳到 Discord 或放上網路空間，點開就能看。<span class="yt-only">練唱台歌單可以在「批次加入」匯回，會依 YouTube 網址自動重新下載。</span></span></div>
      <label v-show="fmt !== 'csv'" id="ex-title-f" class="field"><span>標題</span><input id="ex-title" v-model="title" type="text" maxlength="60" placeholder="點歌清單"></label>
      <div class="field"><span>範圍</span>
        <label class="row"><input v-model="scope" type="radio" name="ex-scope" value="all"> 全部分類</label>
        <label class="row"><input v-model="scope" type="radio" name="ex-scope" value="cur" :disabled="noCur"> <span>只匯出目前的分類（<span id="ex-cur">{{ curName }}</span>）</span></label>
        <label class="row"><input id="ex-ready" v-model="ready" type="checkbox"> 只列處理好、能唱的歌</label>
        <label v-show="fmt !== 'csv'" id="ex-key-f" class="row"><input id="ex-key" v-model="showKey" type="checkbox"> 顯示 KEY</label></div>
      <p class="hint">檔案會存到「下載\雷虎練唱台」，存好會在檔案總管裡顯示。</p>
      <div class="row"><button id="ex-go" class="primary" :disabled="busy" @click="go">匯出</button><span class="spacer"></span><button id="ex-close" class="ghost" @click="DLG.export = false">關閉</button></div>
  </ModalDialog>
</template>
