<script setup lang="ts">
// fork：練唱畫面的快捷鍵一覽（「⋯ › 快捷鍵」或按 ?）。按鍵本身在 practice/engine.ts 的 keydown
import { nextTick, ref, watch } from "vue";
import { DLG } from "../../lib/dialogs";
import { store } from "../../lib/store";

const sheet = ref<HTMLElement>();
const numLyr = ref(true);
let back: HTMLElement | null = null;
// 開啟時焦點移進對話框，關閉後還給原本的按鈕（從「⋯」選單開的話給「⋯」）
watch(() => DLG.keys, (on, old) => {
  if (on && !old) {
    numLyr.value = store.get("numLyr", true);
    back = document.activeElement as HTMLElement | null;
    nextTick(() => sheet.value?.querySelector<HTMLButtonElement>("#keys-close")?.focus());
  } else if (!on && old) {
    if (back?.offsetParent) back.focus(); else document.getElementById("more-btn")?.focus();
    back = null;
  }
});
</script>

<template>
  <!-- 鍵盤事件不往外傳：在這裡按的鍵不會觸發練唱畫面的快捷鍵 -->
  <!-- 能按的只有「關閉」：Tab 不讓焦點跑到背後的畫面；點文字或背景也不讓焦點掉到 body（不然之後的鍵盤事件不經過這裡） -->
  <div v-if="DLG.keys" id="keys-dlg" class="modal" @keydown.stop @keydown.esc="DLG.keys = false" @keydown.tab.prevent @mousedown.prevent>
    <div ref="sheet" class="sheet" role="dialog" aria-modal="true" aria-labelledby="keys-title">
      <h1 id="keys-title">快捷鍵</h1>
      <table class="keys-tbl">
        <tr><td><kbd>空白鍵</kbd></td><td>播放／暫停（跟拍打點時是打點）</td></tr>
        <tr><td><kbd>←</kbd> <kbd>→</kbd></td><td>往前／往後 3 秒</td></tr>
        <tr><td><kbd>L</kbd></td><td>循環目前這一句，再按一次取消</td></tr>
        <tr><td><kbd>Ctrl</kbd>+<kbd>Z</kbd></td><td>復原歌詞的修改</td></tr>
        <template v-if="numLyr">
          <tr><td>九宮格 <kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd></td><td>上一句／這一句／下一句從現在開始</td></tr>
          <tr><td>九宮格 <kbd>5</kbd></td><td>這個字對準</td></tr>
        </template>
        <tr v-else><td>九宮格</td><td>已關閉（設定 › 直播）</td></tr>
        <tr><td><kbd>?</kbd></td><td>這個一覽</td></tr>
      </table>
      <p class="hint">游標在文字框裡時不作用。練唱台不在最前面也能用的全域快捷鍵在「設定 › 直播」。</p>
      <div class="row">
        <button id="keys-close" class="primary" @click="DLG.keys = false">關閉</button>
      </div>
    </div>
  </div>
</template>
