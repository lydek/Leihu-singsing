<script setup lang="ts">
// 對照 static/index.html 的 #ft（2.4.2 歌詞逐字微調視窗）
import { nextTick, onMounted, ref, watch, watchEffect } from "vue";
import { S, SPEEDS } from "../practice/engine";
import {
  bindFineTune, closeFineTune, FT, ftDown, ftGo, ftMoveAcross, ftMovePtr, ftNextCheck, ftNow, ftNudge, ftPlay, ftRedist, ftSpeed, ftToggleLoop, ftUp,
} from "../practice/fineTune";

const cv = ref<HTMLCanvasElement>();
onMounted(() => bindFineTune(cv.value!));
// fork（2.4.2 實測）：開著時底下的練唱畫面不能捲動，右邊不會多一條用不到的捲軸
watchEffect(() => document.documentElement.classList.toggle("ft-open", FT.open));
// 不是原生的 dialog 元素：開著時自己把底下的標題列和練唱畫面設成 inert（Tab 走不出去、螢幕閱讀器只讀這個視窗），
// 關掉後拿掉 inert、焦點回到打開前的按鈕
const box = ref<HTMLElement>();
let back: HTMLElement | null = null;
watch(() => FT.open, open => {
  if (open) back = document.activeElement as HTMLElement | null;   // 先記：設了 inert 之後焦點會被移到 body
  for (const el of document.querySelectorAll<HTMLElement>("#app > header, #app > main")) el.inert = open;
  if (open) {
    // nextTick：v-show 的 display 在 post 佇列裡比這個 watcher 晚改，還沒顯示時 focus() 沒作用
    // 放在「播放這三句」：用鍵盤打開時 Space 是按焦點所在的按鈕，放在「完成」會一按就關掉
    void nextTick(() => { if (FT.open) box.value?.querySelector<HTMLElement>("#ft-play")?.focus(); });
  } else {
    if (back?.isConnected) back.focus();
    back = null;
  }
});
</script>

<template>
  <div v-show="FT.open" id="ft" ref="box" class="ft" role="dialog" aria-modal="true" aria-labelledby="ft-title">
    <header class="ft-head">
      <b id="ft-title">歌詞逐字微調</b>
      <span id="ft-song" class="hint" :title="FT.song">{{ FT.song }}</span>
      <span class="spacer"></span>
      <button id="ft-prev" type="button" title="上一句（PageUp）" @click="ftGo(FT.k - 1)">◀ 上一句</button>
      <span id="ft-pos" class="num">第 {{ FT.k + 1 }} / {{ FT.total }} 句</span>
      <button id="ft-next" type="button" title="下一句（PageDown）" @click="ftGo(FT.k + 1)">下一句 ▶</button>
      <button id="ft-check" v-show="FT.checkN" type="button" title="跳到下一句自動對齊沒把握的句子（N）" @click="ftNextCheck">下一句需檢查（N）<span id="ft-check-n" class="num">（剩 {{ FT.checkN }} 句）</span></button>
      <button id="ft-done" type="button" class="primary" title="關閉（Esc）。改過的地方都已經自動儲存" @click="closeFineTune">完成</button>
    </header>
    <div class="row ft-bar">
      <button id="ft-play" type="button" class="primary" @click="ftPlay">▶ 播放這三句</button>
      <button id="ft-loop" type="button" :class="{ on: FT.loop }" :aria-pressed="FT.loop" title="播放到第三句結束時回到第一句開頭" @click="ftToggleLoop">循環</button>
      <span class="seg" role="group" aria-label="速度">
        <button v-for="v in SPEEDS" :key="v" type="button" :data-ft-speed="v" :class="{ on: Math.abs(v - S.speed) < 0.01 }" @click="ftSpeed(v)">{{ Math.round(v * 100) }}%</button>
      </span>
      <span class="spacer"></span>
      <span class="ft-legend"><i style="background:var(--muted)"></i>上一句 <i style="background:var(--melody)"></i>這一句 <i style="background:var(--accent)"></i>下一句</span>
      <span class="hint">改了自動儲存</span>
    </div>
    <canvas ref="cv" id="ft-cv" class="ft-cv" aria-label="三句歌詞的旋律、歌聲音量與每個字的時間，可以拖曳字調整時間"
      @pointerdown="ftDown" @pointermove="ftMovePtr" @pointerup="ftUp" @pointercancel="ftUp"></canvas>
    <div class="row ft-sel">
      <b id="ft-sel-c" class="ft-sel-c">{{ FT.info.c }}</b>
      <span class="ft-sel-info"><span id="ft-sel-t" class="num">{{ FT.info.t }}</span><span id="ft-sel-o" class="hint">{{ FT.info.owner }}</span><span id="ft-sel-why" class="ft-why">{{ FT.info.why }}</span></span>
      <button id="ft-minus" type="button" title="提早 0.05 秒（Shift+←）" @click="ftNudge(-0.05)">−0.05</button>
      <button id="ft-plus" type="button" title="延後 0.05 秒（Shift+→）" @click="ftNudge(0.05)">＋0.05</button>
      <button id="ft-now" type="button" class="primary" title="選取的字移到播放位置（5）" @click="ftNow">對準播放位置（5）</button>
      <button id="ft-to-prev" type="button" title="這句第一個字改屬於上一句（接在上一句最後）" :disabled="!FT.info.canPrev" @click="ftMoveAcross(-1)">移到上一句</button>
      <button id="ft-to-next" type="button" title="這句最後一個字改屬於下一句（成為下一句第一個字）" :disabled="!FT.info.canNext" @click="ftMoveAcross(1)">移到下一句</button>
      <span class="spacer"></span>
      <button id="ft-redist" type="button" class="ghost" title="這一句的字照旋律音符重新分配" @click="ftRedist">這句照旋律重新分配</button>
    </div>
    <div class="ft-keys hint">
      <span><b>空白鍵</b> 播放／暫停</span><span><b>← →</b> 選上一個／下一個字</span><span><b>Shift + ← →</b> 微移 0.05 秒</span>
      <span><b>5</b> 選取的字對準播放位置</span><span><b>2</b> 這句對準</span><span><b>PageUp／PageDown</b> 換句</span>
      <span><b>拖曳字</b> 調整時間；點上方時間列跳到那裡</span><span><b>Esc</b> 關閉</span>
    </div>
  </div>
</template>
