<script setup lang="ts">
// 對照 static/index.html 的 #batch-dlg（1.4.8：批次加入）
import { computed, nextTick, ref, watch } from "vue";
import { BATCH, batchAdd, batchFile, batchMove, batchTemplate, resolveBatch } from "../../lib/batch";
import { DLG } from "../../lib/dialogs";
import { fmt } from "../../lib/util";
import ModalDialog from "../ModalDialog.vue";

const textEl = ref<HTMLTextAreaElement>();
watch(() => DLG.batch, on => { if (on) nextTick(() => textEl.value?.focus()); });

const usable = computed(() => BATCH.items.filter(it => !it.error));
const allOn = computed(() => usable.value.length > 0 && usable.value.every(it => it.on));
function setAll(on: boolean) { usable.value.forEach(it => { it.on = on; }); }
function onFile(e: Event) {
  const inp = e.target as HTMLInputElement, f = inp.files?.[0];
  inp.value = "";
  if (f) batchFile(f);
}

const fmtDur = (v: number) => (v ? fmt(v, 0) : "");
function title(it: any) {
  const sh = it.sheet || {};
  return it.error ? it.input : (sh.song ? `${sh.song}${sh.artist ? " — " + sh.artist : ""}` : (it.title || it.url));
}
function sub(it: any) {
  const sh = it.sheet || {};
  return (it.row ? `第 ${it.row} 列・` : "") + (it.error ? it.error
    : [sh.song && it.title !== sh.song ? `YouTube：${it.title}` : it.channel,
      it.from === "表單網址" ? `網址 ${(it.url || "").replace("https://www.youtube.com/watch?v=", "youtu.be/")}` : it.from,
      sh.song ? (sh.key ? `KEY ${sh.key > 0 ? "+" : ""}${sh.key}` : "KEY 原調") : "", sh.category || "",
      it.update ? `已在歌曲庫（${it.update.title}）：只更新曲名、歌手、KEY，不重新下載` : "",
      it.dup ? (it.dup === "（清單裡重複）" ? "和清單裡另一首的網址相同" : `已在歌曲庫：${it.dup}`) : ""].filter(Boolean).join("・"));
}
const sel = computed(() => BATCH.items.filter(it => it.on && !it.error));
const addLabel = computed(() => {
  const n = sel.value.length, up = sel.value.filter(it => it.update).length;
  return up ? `確定（下載 ${n - up} 首、更新 ${up} 首）` : `加入下載佇列（${n} 首）`;
});
</script>

<template>
  <ModalDialog id="batch-dlg" class="batch-sheet" :open="DLG.batch" aria-labelledby="batch-title" @close="DLG.batch = false">
      <h1 id="batch-title">批次加入歌曲</h1>
      <p class="hint">每行一首，可以混著輸入：YouTube 影片網址、歌單網址（會加入歌單裡的每一首），或「歌手 歌名」（會到 YouTube 搜尋第一筆結果）。也可以直接從 Excel 複製「歌手、曲名」兩欄貼上，或匯入 .xlsx／.csv 檔：匯入檔案時會一起讀「歌手」「曲名」「KEY（或備註）」「語言」和 YouTube 網址欄，有網址的直接用、不另外搜尋；歌曲庫已經有的歌只會更新這些資訊，不會重新下載。格式可以參考「下載範本」或說明頁的「建議的匯入表格格式」。</p>
      <textarea ref="textEl" id="batch-text" aria-label="要加入的歌曲，每行一首" v-model="BATCH.text" rows="7" placeholder="https://www.youtube.com/watch?v=…&#10;https://www.youtube.com/playlist?list=…&#10;周杰倫 晴天&#10;YOASOBI 夜に駆ける"></textarea>
      <div class="row">
        <button id="batch-resolve" class="primary" :disabled="BATCH.busy" @click="resolveBatch">查詢</button>
        <label class="btn ghost">匯入 Excel／CSV<input id="batch-file" type="file" accept=".xlsx,.csv,.txt,.tsv" hidden @change="onFile"></label>
        <button id="batch-template" class="ghost" title="歌手、曲名、KEY、語言、YouTube 五欄的範例表格" @click="batchTemplate">下載範本</button>
        <span id="batch-msg" class="hint">{{ BATCH.msg }}</span>
      </div>
      <div id="batch-list" class="batch-list">
        <div v-for="(it, i) in BATCH.items" :key="i" class="batch-item" :class="{ bad: it.error }">
          <input v-model="it.on" type="checkbox" :disabled="!!it.error" :aria-label="`加入「${title(it)}」`">
          <span class="mv"><button class="ghost" :aria-label="`把「${title(it)}」往前移`" @click="batchMove(i, -1)">▲</button><button class="ghost" :aria-label="`把「${title(it)}」往後移`" @click="batchMove(i, 1)">▼</button></span>
          <div><div class="t" :title="title(it)">{{ title(it) }}</div><div class="s">{{ sub(it) }}</div></div><span class="num hint">{{ fmtDur(it.duration) }}</span>
        </div>
      </div>
      <p v-show="BATCH.items.length" class="hint">依清單順序下載與處理，之後也可以在歌曲庫上方展開排隊清單，用 ▲▼ 調整順序。請只下載你有權使用的內容。</p>
      <!-- 最後一列固定在對話框下緣：清單很長、視窗很矮時「加入下載佇列」照樣按得到 -->
      <div class="row">
        <span v-show="BATCH.items.length" id="batch-actions" class="row">
          <label class="hint"><input id="batch-all" type="checkbox" :disabled="!usable.length" :checked="allOn" @change="setAll(($event.target as HTMLInputElement).checked)"> 全選</label>
          <button id="batch-add" class="primary" :disabled="!sel.length || BATCH.busy" @click="batchAdd">{{ addLabel }}</button>
        </span>
        <span class="spacer"></span>
        <button id="batch-close" class="ghost" @click="DLG.batch = false">關閉</button>
      </div>
  </ModalDialog>
</template>
