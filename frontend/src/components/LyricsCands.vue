<script setup lang="ts">
// C32：線上歌詞候選清單（背景找到的、自己搜尋的都用這一份）
import { applyCandidate, candHead, candPreview, type Cand, simCls } from "../practice/lyricsPanel";
import { LIVE } from "../practice/live";

defineProps<{ items: Cand[] }>();
async function pick(it: Cand) { if (await applyCandidate(it)) LIVE.lsDlg = false; }   // 套用成功就關「換歌詞」對話框，直接看到新歌詞
</script>

<template>
  <div id="ls-results" class="ls-results">
    <div v-for="(it, k) in items" :key="k" class="ls-item" role="group" :aria-label="`${it.track || '（未命名）'}，${candHead(it)}`">
      <div class="h"><b>{{ it.track || "（未命名）" }}</b><span class="hint">{{ candHead(it) }}</span>
        <span v-if="it.similarity != null" class="sim" :class="simCls(it.similarity, 0.6, 0.35)">相似度 {{ Math.round(it.similarity * 100) }}%</span>
        <span v-if="it.voice_fit != null" class="sim" :class="simCls(it.voice_fit, 0.75, 0.5)" title="這版的時間軸和這首歌主唱開口位置的吻合程度；低於 50% 多半是不同版本（翻唱、現場版、不同剪輯），不會自動套用">和歌聲吻合 {{ Math.round(it.voice_fit * 100) }}%</span>
        <span v-if="it.synced" class="chip ok">有時間軸</span><span v-else class="chip">純文字</span></div>
      <div class="pv">{{ candPreview(it) }}</div><div class="row"><span class="hint src">來源：{{ it.source }}・共 {{ it.lines || "?" }} 行</span><button class="primary" @click="pick(it)">使用這版</button></div>
    </div>
  </div>
</template>
