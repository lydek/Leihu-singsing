<script setup lang="ts">
// 對照 static/index.html 的 #overlay-dlg（直播歌詞設定）
import { computed, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { loadOvo, overlayUrl, OVO, setOvo } from "../../practice/overlay";

const url = computed(() => overlayUrl());
watch(() => DLG.overlay, on => { if (on) loadOvo(); }, { immediate: true });   // 另一個視窗可能改過
const on = (k: string) => (e: Event) => setOvo(k, (e.target as HTMLInputElement).value);
async function copy(e: MouseEvent) {
  try { await navigator.clipboard.writeText(url.value); }
  catch { const i = (e.target as HTMLElement).closest(".sheet")!.querySelector<HTMLInputElement>("#ov-url")!; i.focus(); i.select(); document.execCommand("copy"); }
  toast("已複製網址，到 OBS 新增「瀏覽器」來源貼上即可", 2500);
}
async function preview() {
  try { await api("/api/open-overlay", { json: { query: "" } }); }
  catch (e: any) { toast(e.message); }
}
</script>

<template>
  <div v-if="DLG.overlay" id="overlay-dlg" class="modal" @click.self="DLG.overlay = false">
    <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="ov-title">
      <h1 id="ov-title">直播歌詞（去背）</h1>
      <p class="hint">只顯示歌詞、背景透明的畫面，會跟著這裡的播放同步。在 OBS 新增「瀏覽器」來源，貼上下面的網址即可；練唱台要保持開著。</p>
      <div class="ov-opts">
        <label for="ov-lines">行數</label>
        <select id="ov-lines" :value="OVO.lines" @input="on('lines')($event)"><option value="1">1 行</option><option value="2">2 行</option><option value="3">3 行</option><option value="5">5 行</option></select>
        <label for="ov-size">字級</label>
        <span class="row"><input id="ov-size" type="range" min="24" max="120" step="2" :value="OVO.size" @input="on('size')($event)"><span id="ov-size-v" class="num hint">{{ OVO.size }}</span></span>
        <label for="ov-pos">位置</label>
        <select id="ov-pos" :value="OVO.pos" @input="on('pos')($event)"><option value="bottom">下方</option><option value="center">中間</option><option value="top">上方</option></select>
        <label for="ov-align">對齊</label>
        <select id="ov-align" :value="OVO.align" @input="on('align')($event)"><option value="center">置中</option><option value="left">靠左</option></select>
        <label for="ov-font">字體</label>
        <select id="ov-font" :value="OVO.font || 'huninn'" @input="on('font')($event)"><option value="huninn">粉圓（內建）</option><option value="kai">楷書</option><option value="sans">黑體（微軟正黑體）</option></select>
        <label for="ov-color">上色</label>
        <span class="row"><input id="ov-color" type="color" :value="OVO.color" @input="on('color')($event)"><span class="hint">字的顏色是白色，唱到的字換成這個顏色</span></span>
        <label for="ov-bg">背景</label>
        <select id="ov-bg" :value="OVO.bg" @input="on('bg')($event)"><option value="none">透明（OBS 瀏覽器來源）</option><option value="green">綠幕（用色度鍵去背）</option><option value="black">黑色</option></select>
        <label for="ov-info">曲目資訊</label>
        <select id="ov-info" :value="OVO.info || 'off'" @input="on('info')($event)"><option value="off">不顯示</option><option value="tl">左上角</option><option value="tr">右上角</option><option value="bl">左下角</option><option value="br">右下角</option></select>
      </div>
      <label class="field"><span>網址</span><input id="ov-url" type="text" readonly :value="url"></label>
      <div class="row"><button id="ov-copy" class="primary" @click="copy">複製網址</button><button id="ov-preview" class="ghost" @click="preview">在瀏覽器開啟預覽</button></div>
      <span class="hint">OBS 瀏覽器來源建議寬 1920、高 1080。網址只要貼一次，之後改設定會自動套用（以前貼過帶設定的長網址，換成這個網址一次）。</span>
      <div class="row" style="justify-content:flex-end"><button id="ov-close" class="ghost" @click="DLG.overlay = false">關閉</button></div>
    </div>
  </div>
</template>
