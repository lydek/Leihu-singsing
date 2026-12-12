<script setup lang="ts">
// 對照上游 2.4.0 的 #rp-dlg（96eea6f）：重新處理只留兩種：高品質、合唱歌
// fork：名稱統一用歌曲說明（separation.py）寫的「重新分離… → 高品質分離／合唱歌分離／改回一般歌」；歌曲庫和練唱畫面都開這個對話框
import { computed, nextTick, ref, watch } from "vue";
import { toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { pollJobs } from "../../lib/jobs";
import { reprocessMax, setVocalMode } from "../../lib/library";

const pick = ref<"max" | "group">("max");
const group = computed(() => DLG.rp?.vocal_mode === "all");
const sheet = ref<HTMLElement>();
let back: HTMLElement | null = null;
// 開啟時焦點移進對話框（選中的選項），關閉後還給原本的按鈕
watch(() => DLG.rp, (s, old) => {
  if (s && !old) {
    pick.value = "max";
    back = document.activeElement as HTMLElement | null;
    nextTick(() => sheet.value?.querySelector<HTMLInputElement>("input:checked")?.focus());
  } else if (!s && old) {
    // 從「⋯」選單開的話，原本的按鈕已經跟著選單藏起來，改把焦點給「⋯」
    if (back?.offsetParent) back.focus(); else document.getElementById("more-btn")?.focus();
    back = null;
  }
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
  <div v-if="DLG.rp" id="rp-dlg" class="modal" @keydown.stop @keydown.esc="DLG.rp = null">
    <div ref="sheet" class="sheet" role="dialog" aria-modal="true" aria-labelledby="rp-title">
      <h1 id="rp-title">重新分離</h1>
      <p id="rp-song" class="hint">{{ DLG.rp.artist ? `${DLG.rp.title} · ${DLG.rp.artist}` : DLG.rp.title }}</p>
      <fieldset class="rp-opts">
        <legend class="hint">分離方式</legend>
        <label class="rp-opt"><input v-model="pick" type="radio" name="rp" value="max">
          <span><b>高品質分離</b><span class="hint">一般的歌都用這個。用最精細的方式重新分離人聲，再重新分析旋律、重新辨識歌詞（目前用的線上或匯入歌詞不會被覆蓋）</span></span></label>
        <label class="rp-opt"><input v-model="pick" type="radio" name="rp" value="group">
          <span><b id="rp-group-t">{{ group ? "改回一般歌（只用主唱分析）" : "合唱歌分離（多人輪流唱）" }}</b><span id="rp-group-d" class="hint">{{ group
            ? "這首目前是合唱歌模式。改回只用主唱分析旋律和歌詞（不用重新分軌，很快）"
            : "好幾個人輪流唱的歌（例如 S.H.E）：旋律和歌詞改用主唱＋合音一起分析，旋律線不會斷斷續續。不用重新分軌，很快" }}</span></span></label>
      </fieldset>
      <div class="row">
        <button id="rp-go" class="primary" @click="go">開始處理</button>
        <button id="rp-close" class="ghost" @click="DLG.rp = null">取消</button>
      </div>
    </div>
  </div>
</template>
