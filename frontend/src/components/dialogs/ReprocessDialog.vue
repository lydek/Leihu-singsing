<script setup lang="ts">
// 對照上游 2.4.0 的 #rp-dlg（96eea6f）：重新處理只留兩種：高品質分離、合唱模式
// fork：名稱統一用歌曲說明（separation.py）寫的「重新分離… → 高品質分離／合唱模式／改回一般歌」；歌曲庫和練唱畫面都開這個對話框
import { computed, nextTick, ref, watch } from "vue";
import { toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { pollJobs } from "../../lib/jobs";
import { reprocessMax, setVocalMode } from "../../lib/library";
import ModalDialog from "../ModalDialog.vue";

const pick = ref<"max" | "group">("max");
const group = computed(() => DLG.rp?.vocal_mode === "all");
// 打開時焦點給選中的選項；關掉後瀏覽器把焦點還給原本的按鈕，從「⋯」選單開的話是「⋯」
watch(() => DLG.rp, (s, old) => {
  if (!s || old) return;
  pick.value = "max";
  nextTick(() => document.querySelector<HTMLInputElement>("#rp-dlg input:checked")?.focus());
});

async function go() {
  const s = DLG.rp, v = pick.value, g = group.value;
  DLG.rp = null;
  if (!s) return;
  try {
    if (v === "max") await reprocessMax(s.id);
    else { await setVocalMode(s.id, !g); s.vocal_mode = g ? null : "all"; }   // 目前的 S.song 由 setVocalMode 更新
    pollJobs();
  } catch (e: any) { toast(e.message); }
}
</script>

<template>
  <!-- 鍵盤事件不往外傳：空白鍵、方向鍵不會觸發練唱畫面的播放／跳轉快捷鍵 -->
  <ModalDialog id="rp-dlg" :open="!!DLG.rp" closedby="any" fallback-focus="#more-btn" aria-labelledby="rp-title" @keydown.stop @close="DLG.rp = null">
      <h1 id="rp-title">重新分離</h1>
      <p id="rp-song" class="hint">{{ DLG.rp?.artist ? `${DLG.rp.title} · ${DLG.rp.artist}` : DLG.rp?.title }}</p>
      <fieldset class="rp-opts">
        <legend class="hint">分離方式</legend>
        <label class="rp-opt"><input v-model="pick" type="radio" name="rp" value="max">
          <span><b>高品質分離</b><span class="hint">一般的歌都用這個。用最精細的方式重新分離人聲，再重新分析旋律、重新辨識歌詞（目前用的線上或匯入歌詞不會被覆蓋）</span></span></label>
        <label class="rp-opt"><input v-model="pick" type="radio" name="rp" value="group">
          <span><b id="rp-group-t">{{ group ? "改回一般歌（只用主唱分析）" : "合唱模式（多人輪流唱）" }}</b><span id="rp-group-d" class="hint">{{ group
            ? "這首目前是合唱模式。改回只用主唱分析旋律和歌詞（不會重新分離人聲，很快）"
            : "好幾個人輪流唱的歌（例如 S.H.E）：旋律和歌詞改用主唱＋合音一起分析，旋律線不會斷斷續續。不會重新分離人聲，很快" }}</span></span></label>
      </fieldset>
      <div class="row">
        <button id="rp-go" class="primary" @click="go">開始處理</button>
        <span class="spacer"></span>
        <button id="rp-close" class="ghost" @click="DLG.rp = null">取消</button>
      </div>
  </ModalDialog>
</template>
