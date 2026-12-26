<script setup lang="ts">
// fork：歌曲庫的上下頁，清單上面和下面各放一組
import { nextTick } from "vue";
defineProps<{ page: number; total: number; sizes: number[]; label: string; live?: boolean }>();
const size = defineModel<number>("size", { required: true });
const emit = defineEmits<{ go: [number] }>();
function go(e: MouseEvent, d: number) {
  const b = e.currentTarget as HTMLButtonElement;
  emit("go", d);
  // 翻到底、這顆停用了：焦點移到另一顆，用鍵盤操作時才不會掉到頁面上
  nextTick(() => { if (b.disabled) b.parentElement!.querySelector<HTMLElement>("button:enabled")?.focus({ preventScroll: true }); });
}
</script>

<template>
  <nav class="row lib-pager" :aria-label="label">
    <button type="button" :disabled="!page" @click="go($event, -1)">上一頁</button>
    <span class="num" :aria-live="live ? 'polite' : undefined">{{ page * size + 1 }}–{{ Math.min(total, (page + 1) * size) }}／{{ total }}</span>
    <button type="button" :disabled="(page + 1) * size >= total" @click="go($event, 1)">下一頁</button>
    <select v-model.number="size" aria-label="每頁筆數"><option v-for="n in sizes" :key="n" :value="n">每頁 {{ n }} 首</option></select>
  </nav>
</template>
