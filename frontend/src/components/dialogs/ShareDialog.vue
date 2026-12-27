<script setup lang="ts">
// 對照 static/index.html 的 #share（1.4：匯出／分享這次演唱）
import { onMounted, ref } from "vue";
import { DLG } from "../../lib/dialogs";
import { onRelease } from "../../lib/util";
import {
  posChange, posDown, posUp, posInput, posShown, reveal, setReverb, shAutoBalance, shClose, shCopy, shExport, shJump, shLabel,
  shPrepare, shPublish, shSetGain, SHR, shToggle, shToMe,
} from "../../practice/share";
import ModalDialog from "../ModalDialog.vue";

onMounted(() => onRelease(posUp));
const capEl = ref<HTMLTextAreaElement>();
const mix = [["sh-vocal", "你的歌聲", "vocal", -24, 12], ["sh-back", "合音", "back", -40, 6], ["sh-inst", "伴奏", "inst", -40, 6]] as const;
const fmts = [["mp3", "MP3 音訊"], ["wav", "WAV 無損音訊"], ["mp4", "直式影片 9:16（旋律線條＋歌詞）"], ["png", "成績卡圖片（分數＋旋律對照）"]];
const sites = [["https://www.facebook.com", "Facebook"], ["https://www.instagram.com", "Instagram"], ["https://x.com/compose/post", "X"], ["https://www.threads.com", "Threads"]];
const val = (e: Event) => +(e.target as HTMLInputElement).value;
</script>

<template>
  <ModalDialog id="share" class="share-sheet" :open="DLG.share" closedby="any" :data-busy="SHR.busy || null" aria-labelledby="share-title" @close="SHR.busy || shClose()">
      <h1 id="share-title">匯出／分享這次演唱</h1>
      <p class="hint">把你的歌聲和合音、伴奏混在一起（不含原唱與導引音），用的是錄音當時的 KEY 和速度。音量已自動平衡成建議值，可以邊聽邊調。</p>
      <div class="share-mix">
        <template v-for="[id, label, k, min, max] in mix" :key="id">
          <label :for="id">{{ label }}</label><input :id="id" type="range" :min="min" :max="max" step="0.5" :value="SHR[k]" @input="shSetGain(k, val($event))"><span :id="id + '-v'" class="num">{{ shLabel(SHR[k]) }}</span>
        </template>
      </div>
      <div class="row">
        <label class="hint"><input id="sh-polish" v-model="SHR.polish" type="checkbox" @change="shPrepare(false)"> 人聲美化（去低頻雜音、讓音量平均）</label>
        <label for="sh-reverb" class="hint">殘響</label>
        <select id="sh-reverb" :value="SHR.reverb" @change="setReverb(($event.target as HTMLSelectElement).value)"><option value="none">不加</option><option value="light">輕</option><option value="medium">中</option><option value="hall">大廳</option></select>
        <button id="sh-auto" class="ghost" title="依你的歌聲和伴奏的響度重新計算" @click="shAutoBalance">恢復建議音量</button>
      </div>
      <div class="sh-player">
        <button id="sh-play" :disabled="!SHR.ready" @click="shToggle">{{ SHR.playing ? "❚❚ 暫停" : "▶ 試聽" }}</button>
        <div class="sh-track">
          <input id="sh-pos" type="range" min="0" :max="SHR.max" step="0.05" :value="posShown.v" aria-label="試聽位置" :disabled="!SHR.ready"
            @pointerdown.left="posDown" @input="posInput(val($event))" @change="posChange(val($event))">
          <div class="sh-region" aria-hidden="true"><i id="sh-region" :style="SHR.region"></i></div>
        </div>
        <span id="sh-time" class="num hint">{{ SHR.time }}</span>
      </div>
      <div class="row sh-jump">
        <button id="sh-to-me" class="ghost" :disabled="!SHR.ready" title="跳到你開始唱的前 2 秒" @click="shToMe">⏮ 從我開始唱</button>
        <button v-for="d in [-10, -5, 5, 10]" :key="d" class="ghost" :data-shj="d" :disabled="!SHR.ready" @click="shJump(d)">{{ d > 0 ? "+" : "−" }}{{ Math.abs(d) }} 秒</button>
        <span class="hint">拉桿下方的色帶是你有錄音的範圍，可以直接拖曳或點任何位置跳過去</span>
      </div>
      <span id="sh-pv-msg" class="hint">{{ SHR.pvMsg }}</span>
      <div class="row">
        <label for="sh-range" class="hint">匯出範圍</label>
        <select id="sh-range" v-model="SHR.range"><option value="full">整首歌</option><option value="take">只有錄音的段落</option></select>
      </div>
      <div class="field"><span>匯出格式（可複選）</span>
        <div class="row">
          <label v-for="[v, label] in fmts" :key="v"><input v-model="SHR.formats" type="checkbox" name="sh-fmt" :value="v"> {{ label }}</label>
        </div>
      </div>
      <div class="row"><button id="sh-go" class="primary" :disabled="SHR.busy" @click="shExport">匯出</button><span id="sh-msg" class="hint">{{ SHR.msg }}</span></div>
      <div v-show="SHR.done" id="sh-done" class="share-done">
        <div id="sh-files">
          <div v-for="f in SHR.files" :key="f" class="file" role="group" :aria-label="f.split(/[\\/]/).pop()"><button class="ghost" @click="reveal(f)">顯示檔案</button><span>{{ f.split(/[\\/]/).pop() }}</span></div>
        </div>
        <div class="field"><span>貼文文字（可以修改後複製）</span><textarea ref="capEl" id="sh-caption" aria-label="貼文文字" v-model="SHR.caption" rows="3"></textarea>
          <div class="row"><button id="sh-copy" class="ghost" @click="shCopy(capEl)">複製文字</button></div></div>
        <div class="field"><span>發佈：按下會開啟平台的網頁，把剛匯出的檔案拖進去、貼上文字即可</span>
          <div class="row share-btns">
            <button v-for="[u, n] in sites" :key="u" :data-share="u" @click="shPublish(u)">{{ n }}</button>
          </div>
          <span class="hint">IG、Threads、FB 的 Reels 建議用直式影片；只想分享聲音可以用 MP3；成績卡圖片適合一般貼文和限時動態。平台可能會因為伴奏的版權把影片靜音或限制觀看。</span>
        </div>
      </div>
      <div class="row" style="justify-content:flex-end"><button id="sh-close" class="ghost" @click="shClose">關閉</button></div>
  </ModalDialog>
</template>
