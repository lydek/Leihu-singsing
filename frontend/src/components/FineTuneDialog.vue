<script setup lang="ts">
// 對照 static/index.html 的 #ft（2.4.2 歌詞逐字微調視窗）
import { nextTick, onMounted, ref, watch, watchEffect } from "vue";
import AbTune from "./AbTune.vue";
import { S, SPEEDS } from "../practice/engine";
import {
  bindFineTune, closeFineTune, FT, ftAB, ftBounds, ftDown, ftGo, ftMoveAcross, ftMovePtr, ftNextCheck, ftNoAB, ftNow, ftNudge, ftOk, ftPlay, ftRedist, ftSpeed, ftToggleLoop, ftUndo, ftUp,
} from "../practice/fineTune";
import { UNDO } from "../practice/lyricsPanel";
import { noRepeat } from "../lib/util";

const cv = ref<HTMLCanvasElement>();
onMounted(() => bindFineTune(cv.value!));
// fork（2.4.2 實測）：開著時底下的練唱畫面不能捲動，右邊不會多一條用不到的捲軸
watchEffect(() => document.documentElement.classList.toggle("ft-open", FT.open));
// 不是原生的 dialog 元素：開著時自己把底下的標題列和練唱畫面設成 inert（Tab 走不出去、螢幕閱讀器只讀這個視窗），
// 關掉後拿掉 inert、焦點回到打開前的按鈕
const box = ref<HTMLElement>();
// 按了就消失或停用的按鈕：焦點移到旁邊，用鍵盤操作時才不會掉到頁面上
const focusOn = (id: string) => box.value?.querySelector<HTMLElement>(id)?.focus();
function noAB() { ftNoAB(); focusOn("#ft-ab"); }
function ok() { ftOk(); focusOn(FT.checkN ? "#ft-check" : "#ft-play"); }
function across(e: MouseEvent, dir: number) {
  ftMoveAcross(dir);
  // 字搬過去就只能往回搬：下一幀（ftSyncSel）才知道哪顆能按。滑鼠點的不移，空白鍵照舊是播放
  if (!e.detail) requestAnimationFrame(() => nextTick(() => focusOn(dir < 0 ? "#ft-to-next" : "#ft-to-prev")));
}
let back: HTMLElement | null = null;
watch(() => FT.open, open => {
  if (open) back = document.activeElement as HTMLElement | null;   // 先記：設了 inert 之後焦點會被移到 body
  for (const el of document.querySelectorAll<HTMLElement>("#app > header, #app > main, #app > .to-top")) el.inert = open;
  if (open) {
    // nextTick：v-show 的 display 在 post 佇列裡比這個 watcher 晚改，還沒顯示時 focus() 沒作用
    // 放在「播放這三句」：用鍵盤打開時 Space 是按焦點所在的按鈕，放在「完成」會一按就關掉
    void nextTick(() => { if (FT.open) focusOn("#ft-play"); });
  } else {
    // 沒把握的句子都處理完，打開它的「逐字微調」就不見了：放到分頁按鈕。不放「本機對齊」，空白鍵一按就會重新對齊
    (back?.isConnected ? back : document.getElementById("lyr-tab-get"))?.focus();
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
      <span class="ft-legend"><i style="background:var(--muted)"></i>上一句 <i style="background:var(--melody)"></i>這一句 <i style="background:var(--accent)"></i>下一句</span>
      <span class="hint">改了自動儲存</span>
      <button id="ft-done" type="button" class="primary" title="關閉（Esc）。改過的地方都已經自動儲存" @click="closeFineTune">完成</button>
    </header>
    <canvas ref="cv" id="ft-cv" class="ft-cv" aria-label="三句歌詞的旋律、歌聲音量與每個字的時間，可以拖曳字調整時間、拖曳其他地方移動播放位置"
      @pointerdown="ftDown" @pointermove="ftMovePtr" @pointerup="ftUp" @pointercancel="ftUp"></canvas>
    <!-- fork：播放、換句和選取的字放在一起：原本播放在畫布上面、微調在下面，邊聽邊調要一直上下跑 -->
    <div class="row ft-bar">
      <button id="ft-play" type="button" class="primary" @click="ftPlay">{{ S.wantPlay ? "載入中…" : S.playing ? "❚❚ 暫停" : FT.ab === "ab" ? "▶ 播放 A–B" : "▶ 播放這三句" }}</button>
      <span class="row">
        <button id="ft-prev" type="button" title="上一句（PageUp）" @click="ftGo(FT.k - 1)">◀ 上一句</button>
        <span id="ft-pos" class="num">第 {{ FT.k + 1 }} / {{ FT.total }} 句</span>
        <button id="ft-next" type="button" title="下一句（PageDown）" @click="ftGo(FT.k + 1)">下一句 ▶</button>
      </span>
      <span v-show="FT.checkN" class="row">
        <button id="ft-check-prev" type="button" title="回到上一句自動對齊沒把握的句子（Shift+N）" @click="ftNextCheck(-1)">◀ 需檢查</button>
        <span id="ft-check-n" class="num">剩 {{ FT.checkN }} 句</span>
        <button id="ft-check" type="button" title="跳到下一句自動對齊沒把握的句子（N）" @click="ftNextCheck()">需檢查 ▶</button>
      </span>
      <button id="ft-ok" v-show="FT.checkN" type="button" title="聽過沒問題、不用調整：這句不再標需檢查。調整過時間的句子會自動算檢查過" :disabled="!FT.info.why" @click="ok">這句沒問題</button>
    </div>
    <div class="row ft-bar">
      <button id="ft-loop" type="button" :class="{ on: FT.loop && !FT.ab }" :aria-pressed="FT.loop && !FT.ab" title="播放到第三句結束時回到第一句開頭" @click="ftToggleLoop">循環</button>
      <span class="ab"><button id="ft-ab" type="button" :class="{ on: FT.ab }" title="只循環一段：按一下把播放位置設成起點 A，再按設終點 B，第三下取消（L）。也可以按住 Shift 拖曳圈出來；A、B 的線可以拖曳" @click="ftAB">{{ FT.ab === "ab" ? "取消 A–B" : FT.ab ? "設 B" : "循環 A–B" }}</button><button v-if="FT.ab === 'a'" id="ft-ab-x" type="button" class="x" title="取消，不設 A–B 了" aria-label="取消 A–B" @click="noAB">✕</button></span>
      <AbTune v-if="FT.ab" :full="FT.ab === 'ab'" :step="0.05" :dec="2" :min="0.2" :bounds="ftBounds" />
      <!-- 沒有警告時也佔著位置（取代 .spacer）：選到不同的字，按鈕不換行、不跳動 -->
      <span id="ft-sel-why" class="ft-why" :title="FT.info.why">{{ FT.info.why }}</span>
      <span class="seg" role="group" aria-label="速度">
        <button v-for="v in SPEEDS" :key="v" type="button" :data-ft-speed="v" :class="{ on: Math.abs(v - S.speed) < 0.01 }" :aria-pressed="Math.abs(v - S.speed) < 0.01" @click="ftSpeed(v)">{{ Math.round(v * 100) }}%</button>
      </span>
    </div>
    <div class="row ft-sel">
      <b id="ft-sel-c" class="ft-sel-c">{{ FT.info.c }}</b>
      <span class="ft-sel-info"><span id="ft-sel-t" class="num">{{ FT.info.t }}</span><span id="ft-sel-o" class="hint">{{ FT.info.owner }}</span></span>
      <button id="ft-minus" type="button" title="提早 0.05 秒（Shift+←）" @click="ftNudge(-0.05)">−0.05</button>
      <button id="ft-plus" type="button" title="延後 0.05 秒（Shift+→）" @click="ftNudge(0.05)">＋0.05</button>
      <button id="ft-now" type="button" class="primary" title="選取的字移到播放位置（5）" @click="ftNow" @keydown.enter="noRepeat">對準播放位置</button>
      <button id="ft-to-prev" type="button" title="選取的字改屬於上一句（接在上一句最後）。選到句子的第一個字才能按" :disabled="!FT.info.canPrev" @click="across($event, -1)">首字給上一句</button>
      <button id="ft-to-next" type="button" title="選取的字改屬於下一句（成為下一句第一個字）。選到句子的最後一個字才能按" :disabled="!FT.info.canNext" @click="across($event, 1)">尾字給下一句</button>
      <span class="spacer"></span>
      <button id="ft-undo" type="button" title="復原上一次的修改（Ctrl+Z）" :disabled="!UNDO.n" @click="ftUndo">復原</button>
      <button id="ft-redist" type="button" class="ghost" title="這一句的字照旋律音符重新分配" @click="ftRedist">照旋律重新分配</button>
    </div>
    <div class="ft-keys hint">
      <span><b>空白鍵</b> 播放／暫停</span><span><b>← →</b> 選上一個／下一個字</span><span><b>Shift + ← →</b> 微移 0.05 秒</span>
      <span><b>5</b> 選取的字對準播放位置</span><span><b>2</b> 這句對準</span><span><b>PageUp／PageDown</b> 換句</span>
      <span><b>拖曳字</b> 調整時間</span><span><b>拖曳其他地方</b> 移動播放線</span><span><b>L</b>（或 <b>Shift＋拖曳</b>）設 A–B 循環</span>
      <span><b>Ctrl+Z</b> 復原</span><span><b>Esc</b> 關閉</span>
    </div>
  </div>
</template>
