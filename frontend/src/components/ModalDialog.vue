<script setup lang="ts">
// 原生 <dialog> + showModal()：瀏覽器負責焦點限制、背景不能操作、::backdrop，關掉後焦點回到打開前的元素。
// 開關仍由呼叫端的狀態決定：按 Esc 由 lib/dialogs.ts 按「關閉／取消」鈕；點外面（closedby="any"）走 cancel，
// 兩者都經過各自的關閉函式（未儲存確認、忙碌中不關）。
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { restackToast, toastState } from "../lib/api";
import { modalStack } from "../lib/dialogs";

const props = defineProps<{
  open: boolean;
  keep?: boolean;            // 關著也保留內容（直播歌詞搜尋：LyricsPanel 用 Teleport 搬進來）
  fallbackFocus?: string;    // 打開前的元素已經不在（例如那首歌被刪掉）時，焦點改給這個選擇器
}>();
const emit = defineEmits<{ close: [] }>();
const el = ref<HTMLDialogElement>();

// 不管是自己關還是瀏覽器關，都移出堆疊
const unstack = () => { const i = modalStack.indexOf(el.value!); if (i >= 0) modalStack.splice(i, 1); };

function sync() {
  const d = el.value;
  if (!d) return;
  if (props.open && !d.open) { d.showModal(); modalStack.push(d); restackToast(); }
  else if (!props.open && d.open) {
    d.close(); unstack();
    // 打開前的元素不在了，或點過背景（焦點在 <dialog> 本身）時瀏覽器不還焦點：給 fallbackFocus，沒有就不留在關掉的對話框上
    const a = document.activeElement as HTMLElement | null;
    if (!a || a === document.body || d.contains(a)) {
      const f = props.fallbackFocus ? document.querySelector<HTMLElement>(props.fallbackFocus) : null;
      if (f) f.focus(); else a?.blur();
    }
  }
}
// flush post：內容先畫好再 showModal，瀏覽器才找得到第一個可聚焦的元素
watch(() => props.open, sync, { flush: "post" });
onMounted(sync);
onBeforeUnmount(() => { if (el.value?.open) el.value.close(); unstack(); });
// 瀏覽器自己關掉時（例如連按 Esc 被當成濫用而不能取消）走一樣的關閉函式；它沒關（未儲存確認按取消）就重新打開
// 剛關又開：上一次的 close 事件晚到，不能把新開的關掉
const onClose = () => { if (el.value?.open) return; unstack(); if (props.open) { emit("close"); nextTick(sync); } };
</script>

<template>
  <dialog ref="el" class="sheet" @cancel.prevent="emit('close')" @close="onClose">
    <!-- 對話框開著時外面的 #toast 是 inert，螢幕閱讀器讀不到：在對話框裡放一份一樣的通知（放第一個，不動到 :last-child 的樣式） -->
    <p class="sr-only" role="status">{{ open && toastState.shown ? toastState.msg : "" }}</p>
    <slot v-if="open || keep" />
  </dialog>
</template>
