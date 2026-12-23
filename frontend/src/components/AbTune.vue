<script setup lang="ts">
// A–B 循環的秒數微調（練唱畫面、逐字微調視窗共用）：差一點點時按 −／＋，不用重拉
import { fmt } from "../lib/util";
import { nudgeLoop, S, seek } from "../practice/engine";

// full：B 也設好了；min：A、B 最少隔幾秒；bounds：可以調到哪裡（沒給就是整首歌）
const p = defineProps<{ full: boolean; step: number; dec: number; min: number; bounds?: () => [number, number] }>();
const EDGES = [["loopA", "A"], ["loopB", "B"]] as const;
function nudge(e: "loopA" | "loopB", dir: number) {
  nudgeLoop(e, p.step * dir, p.min, p.bounds?.());
  if (p.full && e === "loopA" && !S.playing) seek(S.loopA!);   // 停著時：下次播放從新的 A 開始
}
</script>

<template>
  <span class="ab-tune">
    <span v-for="[e, name] in full ? EDGES : EDGES.slice(0, 1)" :key="e">
      <b>{{ name }}</b>
      <button type="button" :data-ab="`${name}-`" :title="`${name} 提早 ${step} 秒`" :aria-label="`${name} 提早 ${step} 秒`" @click="nudge(e, -1)">−</button>
      <span class="num">{{ fmt(S[e]!, dec) }}</span>
      <button type="button" :data-ab="`${name}+`" :title="`${name} 延後 ${step} 秒`" :aria-label="`${name} 延後 ${step} 秒`" @click="nudge(e, 1)">＋</button>
    </span>
  </span>
</template>
