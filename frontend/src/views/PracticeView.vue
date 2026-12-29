<script setup lang="ts">
// 對照 static/index.html 的 #view-practice（子階段 1：開歌、播放、混音、旋律卷軸、歌詞顯示）
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { api, toast } from "../lib/api";
import { stepText, waitJob } from "../lib/jobs";
import { repitch } from "../lib/library";
import { app, pitchOutdated } from "../lib/state";
import { store } from "../lib/store";
import { clamp, fmt, noRepeat } from "../lib/util";
import { popPick, popToggle } from "../lib/pops";
import {
  applyPreset, bindEls, changeVariant, cur, fitLyrNow, normText, pause, PRESETS, rollDblClick, rollDown, rollMove, rollUp, S, seek,
  setLeadPrivate, setMasterVol, setNormVol, setVol, skipIntro, SPEEDS, togglePlay, TRACKS,
} from "../practice/engine";
import { KANA, kanaClick, setKanaMode } from "../practice/kana";
import AbTune from "../components/AbTune.vue";
import LyricsPanel from "../components/LyricsPanel.vue";
import SingPanel from "../components/SingPanel.vue";
import { LIVE, liveAction, openLsDlg, toggleLyricsFlag } from "../practice/live";
import { openFineTune } from "../practice/fineTune";
import { charAdjust, LP, UNDO, undoLyrics } from "../practice/lyricsPanel";
import { MIC, setJudge, toggleRec } from "../practice/mic";
import { DLG } from "../lib/dialogs";

const view = ref<HTMLElement>(), roll = ref<HTMLCanvasElement>(), hud = ref<HTMLElement>(), wrap = ref<HTMLElement>();
const lyr = ref<HTMLElement>(), lyrNow = ref<HTMLElement>(), lyrCount = ref<HTMLElement>();
const lyrPrev = ref<HTMLElement>(), lyrNext = ref<HTMLElement>(), lyrNext2 = ref<HTMLElement>(), lyrNext3 = ref<HTMLElement>();
const time = ref<HTMLElement>(), seekEl = ref<HTMLInputElement>(), charEdit = ref<HTMLInputElement>();
onMounted(() => bindEls({
  charEdit: charEdit.value!,
  view: view.value!, roll: roll.value!, hud: hud.value!, lyr: lyr.value!, lyrNow: lyrNow.value!, lyrCount: lyrCount.value!,
  lyrPrev: lyrPrev.value!, lyrNext: lyrNext.value!, lyrNext2: lyrNext2.value!, lyrNext3: lyrNext3.value!,
  time: time.value!, seek: seekEl.value!,
}));

// 剛錄好的錄音：清單在播放列下面，矮一點的視窗要捲很遠才看得到
const lastTake = computed(() => MIC.takes.find(t => t.id === MIC.last));
function showTake() {
  const el = view.value!.querySelectorAll<HTMLElement>(".take")[MIC.takes.findIndex(t => t.id === MIC.last)];   // 不一定在最上面：可能是重傳的舊錄音，或別的視窗又錄了一筆
  el?.focus({ preventScroll: true });
  el?.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
}
const playLabel = computed(() => (S.wantPlay ? "載入中…" : S.playing ? "暫停" : "播放"));
const KEYS = Array.from({ length: 13 }, (_, i) => 6 - i);   // ±6 就涵蓋所有調；再多就等於換八度
const keyLabel = (k: number) => (k === 0 ? "0（原調）" : (k > 0 ? "+" : "−") + Math.abs(k));

// 偏好設定：改了就記在這台電腦（同原版各個 store.set）
const remember = (k: string, v: unknown) => { store.set(k, v); S.dirty = true; };
watch(() => S.autoSkip, v => store.set("autoSkip", v));
watch(() => S.melMode, v => remember("melMode", v));
watch(() => S.lyrSize, v => remember("lyrSize", v));
watch(() => S.zoom, () => (S.dirty = true));

/* 1.4.3：旋律顯示開關。關掉時只顯示歌詞，並增加到五行 */
function setShowMel(on: boolean) {
  S.showMel = on; remember("showMel", on);
  if (on) window.dispatchEvent(new Event("resize"));   // 畫布重新量尺寸
}
function onLyrSize() {
  if (!S.showLyr) { S.showLyr = true; store.set("showLyr", true); }
}
function toggleShowLyr() {
  S.lyrBefore = null;
  S.showLyr = !S.showLyr;
  if (S.showLyr && !S.showMel) setShowMel(true);
  if (!S.showLyr) S.editLyr = false;
  remember("showLyr", S.showLyr);
}
// 逐字調整時暫時把字顯示在旋律上（要看得到才能拖），關掉後回到使用者原本的顯示方式，不改設定
function toggleEdit() {
  S.editLyr = !S.editLyr;
  if (S.editLyr) { S.lyrBefore = S.showLyr; if (!S.showMel) setShowMel(true); S.showLyr = true; if (S.playing) pause(); }
  S.dirty = true;
}
function toggleColor() {
  S.charColor = !S.charColor; remember("charColor", S.charColor);
  toast(S.charColor ? "已開啟逐字上色" : "已關閉逐字上色：只標出正在唱的那一句", 2000);
}
/* 2.4.0（上游 96eea6f）：「調整歌詞」打開才出現歌詞微調列（直播模式一直顯示） */
const adjRow = ref<boolean>(store.get("adjRow", false));
watch(adjRow, on => document.body.classList.toggle("adj", on), { immediate: true });
function toggleAdj() {
  adjRow.value = !adjRow.value; store.set("adjRow", adjRow.value);
  if (!adjRow.value && S.editLyr) S.editLyr = false;
  S.dirty = true;
}
/* 2.4.0：A、B、取消循環合成一顆：按一下設 A，再按設 B，第三下取消 */
const loopLabel = computed(() => S.loopA == null ? "循環 A–B"
  : S.loopB == null ? "設 B" : "取消 A–B");
const loopBtn = ref<HTMLElement>();
function loopCancel() { S.loopA = null; S.dirty = true; loopBtn.value?.focus(); }   // ✕ 按了就消失：焦點移到旁邊
function loopClick() {
  const t = cur();
  if (S.loopA == null) S.loopA = Math.max(0, Math.min(t, (S.dur || Infinity) - 0.5));   // 停在歌尾：往前留 0.5 秒，才設得了 B
  else if (S.loopB == null) {
    if (t >= S.loopA + 0.5 - 1e-6) S.loopB = t;
    else return toast("B 要比 A 晚，往後播一點再按（A 保留著）");
  } else S.loopA = S.loopB = null;
  S.dirty = true;
}
/* 2.4.0：播放列上的聲音模式（原曲／卡拉OK／導唱），目前的音量剛好是哪一種就亮哪一顆 */
const SEG = [["orig", "原曲", "原唱、合音、伴奏全部播放"], ["karaoke", "卡拉OK", "關掉原唱，只留合音和伴奏"], ["practice", "導唱", "原唱調小、打開旋律導引音"]];
const segOn = (p: string) => ["lead", "back", "inst", "guide"].every(k => Math.abs((S.vol[k] ?? 0) - (PRESETS[p][k] ?? 0)) < 0.02);
function scaleLyr(d: number) {
  S.lyrScale = clamp(+(S.lyrScale + d).toFixed(1), 0.7, 2);
  store.set("lyrScale", S.lyrScale);
  requestAnimationFrame(fitLyrNow);
}

/* 旋律與歌詞區的高度比例（拖曳分隔條，記在這台電腦） */
// 2.4.2（上游 bf19b65）：逐字調整提示只在剛打開時出現 6 秒（點一下也會收），不要一直擋住旋律
const editHint = ref(false);
let editHintT: number | undefined;
watch(() => S.editLyr, on => {
  clearTimeout(editHintT); editHint.value = on;
  if (!on && S.lyrBefore != null) { S.showLyr = S.lyrBefore; S.lyrBefore = null; S.dirty = true; }
  if (on) editHintT = window.setTimeout(() => (editHint.value = false), 6000);
});
const songName = computed(() => app.song ? app.song.title + (app.song.artist ? ` — ${app.song.artist}` : "") : "");   // S 是 shallowReactive，改 S.song 的內容畫面不會更新
const rollH = ref(0);
const applyH = (h: number) => { rollH.value = h ? clamp(h, 160, window.innerHeight * 0.8) : 0; S.dirty = true; };
applyH(store.get("rollH", 0));   // 上次在大視窗拖的高度，到矮視窗也要夾住（同原版）
const curH = () => wrap.value!.getBoundingClientRect().height;
const saveH = () => store.set("rollH", rollH.value ? Math.round(curH()) : 0);
let drag: { y: number; h: number } | null = null;
const splitting = ref(false);
function splitDown(e: PointerEvent) { drag = { y: e.clientY, h: curH() }; (e.target as Element).setPointerCapture(e.pointerId); splitting.value = true; }
function splitMove(e: PointerEvent) { if (e.buttons === 0) splitEnd(); if (drag) applyH(drag.h + e.clientY - drag.y); }
function splitEnd() { if (!drag) return; drag = null; splitting.value = false; saveH(); }
function splitReset() { applyH(0); store.set("rollH", 0); }
function splitKey(e: KeyboardEvent) {
  const d = e.key === "ArrowUp" ? -20 : e.key === "ArrowDown" ? 20 : 0;
  if (!d) return;
  e.preventDefault(); applyH(curH() + d); nextTick(saveH);   // 等畫面套上新高度再存
}

const onSeek = (e: Event) => seek(+(e.target as HTMLInputElement).value);
const onKey = (e: Event) => changeVariant(+(e.target as HTMLSelectElement).value, S.speed);
const onSpeed = (e: Event) => changeVariant(S.key, +(e.target as HTMLSelectElement).value);
const onVol = (k: string, e: Event) => setVol(k, +(e.target as HTMLInputElement).value);

/* 匯出調整後的音訊（隱藏功能） */
const mxFmt = ref("mp3"), mxBusy = ref(false), mxMsg = ref(""), mxPath = ref("");
const MX_HINT = "依目前的 KEY、速度和主唱／合音／伴奏音量（含音量標準化）匯出；把主唱拉到 0 就是伴奏。不含導引音和你的錄音。";
async function mixdown() {
  if (!S.song) return;
  mxBusy.value = true; mxPath.value = ""; mxMsg.value = "匯出中…";
  const id = S.song.id;
  const body = { key: S.key, speed: S.speed, fmt: mxFmt.value, norm: S.normVol,
    vol: { lead: S.vol.lead, back: S.vol.back, inst: S.vol.inst } };
  try {
    // 2.4.4 起閒置的移調版本會被清掉（音訊還在瀏覽器裡，照樣能播）：匯出前先備妥
    const v = await api(`/api/songs/${id}/variant`, { json: { key: body.key, speed: body.speed } });
    if (!v.ready) await waitJob(v.job, j => { mxMsg.value = j.status === "queued" ? stepText(j) : "匯出中…"; });
    const r = await api(`/api/songs/${id}/mixdown`, { json: body });
    await waitJob(r.job, j => { mxMsg.value = j.status === "queued" ? stepText(j) : "匯出中…"; });
    mxPath.value = r.file; mxMsg.value = `已存到：${r.file}`;
  } catch (e: any) { mxMsg.value = e.cancelled ? "匯出已取消。準備期間換了 KEY 或速度的話，請再按一次匯出" : e.message; }
  finally { mxBusy.value = false; }
}
const reveal = () => mxPath.value && api("/api/reveal", { json: { path: mxPath.value } }).catch(e => toast(e.message));
</script>

<template>
  <section ref="view" id="view-practice">
    <div class="p-head">
      <button id="back" class="ghost" @click="app.view = 'lib'">← 歌曲庫</button>
      <h1 id="p-title" :title="songName">{{ songName || (app.live ? "從左邊選一首歌" : "") }}</h1>
      <button v-if="S.song && !app.live" id="p-edit" class="ghost" title="改歌名、歌手、預設 KEY、分類" @click="DLG.edit = S.song">編輯</button>
      <span id="p-chips" class="row">
        <template v-if="S.song">
          <span class="chip" :class="S.song.separation === 'uvr' ? 'ok' : 'warn'">{{ S.song.separation === "uvr" ? "AI 分軌" : "聲像分軌" }}</span>
          <span v-if="S.song.acapella" class="chip acap">清唱／純人聲</span>
          <button v-if="S.song.steps?.pitch && pitchOutdated(S.song.pitch_algo)" id="p-repitch" class="chip warn chip-btn"
            title="用目前的分析方式重新分析旋律（不影響歌詞與錄音）" @click="repitch(S.song.id)">更新旋律分析</button>
        </template>
      </span>
    </div>

    <div class="stage" :class="{ nomel: !S.showMel }">
      <div id="judge" class="judge" aria-live="polite"><span v-if="MIC.judge" :key="MIC.judge.n" class="j" :class="MIC.judge.grade"><span class="g">{{ MIC.judge.label }}</span><span class="s">{{ MIC.judge.sub }}</span></span></div>
      <div ref="wrap" class="roll-wrap" :style="{ '--ls': S.lyrScale, height: rollH ? rollH + 'px' : undefined }">
        <canvas ref="roll" id="roll" :class="{ editing: S.editLyr }" aria-label="旋律卷軸，點一下可跳到該時間"
          @pointerdown="rollDown" @pointermove="rollMove" @pointerup="rollUp" @pointercancel="rollUp" @dblclick="rollDblClick"></canvas>
        <div ref="hud" id="hud" class="hud"></div>
        <div v-show="editHint" id="edit-hint" class="edit-hint" @click="editHint = false">調整模式：拖曳上方的句子標記移動整句，拖曳旋律上的字調整時間，雙擊字可以修改文字；要換播放位置請點上方的句子列</div>
        <div v-show="LP.notice" id="roll-notice" class="roll-notice" :class="{ fade: LP.noticeFade }" role="status" aria-live="polite">{{ LP.notice }}</div>
        <input ref="charEdit" id="char-edit" class="char-edit" type="text" hidden aria-label="修改這個字">
        <div id="loading" class="loading" v-show="S.loadingText">{{ S.loadingText }}</div>
      </div>
      <div id="split" class="split" :class="{ drag: splitting }" role="separator" aria-orientation="horizontal" aria-label="拖曳調整旋律和歌詞的高度比例" tabindex="0"
        title="拖曳調整旋律區和歌詞區的比例，雙擊還原" @pointerdown="splitDown" @pointermove="splitMove" @pointerup="splitEnd" @pointercancel="splitEnd"
        @dblclick="splitReset" @keydown="splitKey"><span></span></div>
      <div ref="lyr" id="lyr" class="lyr" :class="{ nocolor: !S.charColor, furi: KANA.on, romaji: KANA.on && KANA.mode === 'romaji' }" :style="{ '--ls': S.lyrScale }"
        @click.capture="kanaClick" @keydown.enter.exact="kanaClick" @keydown.space.exact="kanaClick">
        <div class="lyr-size"><button id="lyr-smaller" class="ghost" aria-label="歌詞縮小" @click="scaleLyr(-0.1)">A−</button><button id="lyr-bigger" class="ghost" aria-label="歌詞放大" @click="scaleLyr(0.1)">A＋</button></div>
        <div ref="lyrCount" id="lyr-count" class="lyr-count" hidden></div>
        <div ref="lyrPrev" id="lyr-prev" class="lyr-prev"></div>
        <div ref="lyrNow" id="lyr-now" class="lyr-now"><span class="base"></span><span class="fill" aria-hidden="true"></span></div>
        <div ref="lyrNext" id="lyr-next" class="lyr-next"></div>
        <div ref="lyrNext2" id="lyr-next2" class="lyr-next lyr-more"></div>
        <div ref="lyrNext3" id="lyr-next3" class="lyr-next lyr-more"></div>
      </div>
      <div class="transport">
        <button id="play" class="primary" @click="togglePlay">{{ playLabel }}</button>
        <button v-if="!app.live || MIC.recording" id="rec-quick" class="rec" :class="{ live: MIC.recording }" title="邊唱邊錄，停止後自動評分；麥克風沒開會先開啟。請戴耳機，避免伴奏被收進去"
          @click="toggleRec">{{ MIC.recording ? "■ 停止" : "● 錄音" }}</button>
        <button v-if="lastTake && !app.live && !MIC.recording" id="rec-result" @click="showTake">{{ lastTake.acc == null ? "看結果" : `看結果 ${Math.round(lastTake.acc * 100)}%` }}</button>
        <span class="ab"><button id="loop-btn" ref="loopBtn" type="button" :class="{ on: S.loopA != null }" title="按一下設循環起點 A，再按一下設終點 B，第三下取消循環。L 鍵：循環目前這一句" @click="loopClick">{{ loopLabel }}</button><button v-if="S.loopA != null && S.loopB == null" id="loop-x" type="button" class="x" title="取消循環（L）" aria-label="取消循環" @click="loopCancel">✕</button></span>
        <!-- A–B 的秒數和「跳過前奏」共用一個位置：循環時不會自動跳過前奏，用不到；時間軸和其他按鈕不會跟著移動 -->
        <span class="ab-slot">
          <AbTune v-if="S.loopA != null" :full="S.loopB != null" :step="0.1" :dec="1" :min="0.5" />
          <template v-else>
            <button id="skip-intro" class="ghost" title="跳到第一句歌詞前 5 秒" @click="skipIntro">跳過前奏</button>
            <label class="hint" title="從頭播放或錄音時，自動從第一句前 5 秒開始"><input id="auto-skip" v-model="S.autoSkip" type="checkbox"> 自動跳過前奏</label>
          </template>
        </span>
        <span ref="time" id="time" class="num">0:00.0 / 0:00</span>
        <input ref="seekEl" id="seek" class="seek" type="range" min="0" :max="S.dur || 1" step="0.01" value="0" aria-label="播放位置" @input="onSeek">
      </div>
      <div class="transport transport2">
        <span class="grp"><label for="key-sel">KEY</label>
          <select id="key-sel" :value="S.key" title="升降幾個半音；選了才會開始轉換，一次到位" @change="onKey">
            <option v-for="k in KEYS" :key="k" :value="k">{{ keyLabel(k) }}</option>
          </select>
        </span>
        <span class="grp"><label for="speed">速度</label>
          <select id="speed" :value="S.speed" @change="onSpeed">
            <option v-for="v in SPEEDS" :key="v" :value="v">{{ Math.round(v * 100) }}%</option>
          </select>
        </span>
        <span class="seg" role="group" aria-label="聲音模式">
          <button v-for="[k, label, tip] in SEG" :key="k" type="button" :data-preset-seg="k" :class="{ on: segOn(k) }" :aria-pressed="segOn(k)" :title="tip" @click="applyPreset(k)">{{ label }}</button>
        </span>
        <button v-if="S.leadPrivate && !app.live" id="lead-private-off" type="button" class="on" aria-pressed="true" title="原唱和導引音只從「自己聽的裝置」（耳機）播出。按一下關掉" @click="setLeadPrivate(false, false)">原唱只給我聽</button>
        <span class="spacer"></span>
        <span class="pop-wrap">
          <button id="disp-btn" type="button" popovertarget="disp-pop" aria-expanded="false">顯示 ▾</button>
          <div id="disp-pop" popover="auto" class="pop" @toggle="popToggle">
            <div class="pop-row"><span>旋律</span><span class="row"><button id="mel-toggle" :class="{ on: S.showMel }" title="關掉旋律只看歌詞（顯示五行）" @click="setShowMel(!S.showMel)">{{ S.showMel ? "顯示" : "隱藏" }}</button>
              <select id="mel-mode" v-model="S.melMode" :disabled="!S.showMel" title="旋律的顯示方式" aria-label="旋律的顯示方式">
                <option value="both">原聲＋區塊</option>
                <option value="curve">原聲曲線</option>
                <option value="blocks">音符區塊</option>
              </select></span></div>
            <div class="pop-row"><span>歌詞</span><span class="row">
              <button id="lyr-show" :class="{ on: S.showLyr }" :aria-pressed="S.showLyr" title="在旋律上方逐字顯示歌詞" @click="toggleShowLyr">字在旋律上</button>
              <button id="lyr-color" :class="{ on: S.charColor }" :aria-pressed="S.charColor" title="唱到哪個字就把哪個字上色；歌詞時間沒對準時可以關掉" @click="toggleColor">逐字上色</button></span></div>
            <div v-show="KANA.show" id="kana-row" class="pop-row"><span>日文標音</span>
              <select id="lyr-kana" :value="KANA.mode" title="日文歌詞的讀音標註；平假名模式下讀音不對可以點一下修改" aria-label="日文標音"
                @change="setKanaMode(($event.target as HTMLSelectElement).value)"><option value="hira">假名標音</option><option value="romaji">羅馬拼音</option><option value="off">不標讀音</option></select></div>
            <div class="pop-row"><label for="lyr-size">旋律上的字級</label><input id="lyr-size" v-model.number="S.lyrSize" type="range" min="12" max="40" step="1" @input="onLyrSize"></div>
            <div class="pop-row"><label for="zoom">旋律視窗長度</label><input id="zoom" v-model.number="S.zoom" type="range" min="3" max="30" step="1"></div>
            <!-- 和「我的演唱」的勾選框是同一個設定（舊前端 #judge-btn，移植時漏掉） -->
            <div class="pop-row"><span>每句評分</span><button id="judge-btn" aria-label="每句評分" :class="{ on: MIC.judgeOn }" :aria-pressed="MIC.judgeOn" title="開麥克風唱的時候，每唱完一句跳出 PERFECT／GREAT／GOOD／MISS（測試中）" @click="setJudge(!MIC.judgeOn, true)">{{ MIC.judgeOn ? "已開啟" : "已關閉" }}</button></div>
          </div>
        </span>
        <button id="adj-btn" type="button" :class="{ on: adjRow }" :aria-pressed="adjRow" title="打開歌詞微調列：這句對準、下一句對準、這個字對準、±0.1 秒、在旋律上拖字、逐字微調、換歌詞" @click="toggleAdj">調整歌詞</button>
        <button id="lyr-flag" type="button" :class="{ on: LIVE.flag }" title="歌詞不準先標起來：歌曲庫的「歌詞待修」分類會列出來，下播後一次處理（Ctrl+Alt+F）" @click="toggleLyricsFlag">{{ LIVE.flag ? "已標待修" : "歌詞待修" }}</button>
        <span class="pop-wrap">
          <button id="more-btn" type="button" popovertarget="more-pop" aria-expanded="false" aria-label="更多功能" title="更多功能">⋯</button>
          <!-- 選單裡的按鈕按了就關掉選單 -->
          <div id="more-pop" popover="auto" class="pop menu" @toggle="popToggle" @click.capture="popPick">
            <button id="ov-open" title="給 OBS 等直播軟體用的去背歌詞畫面" @click="DLG.overlay = true">直播歌詞視窗</button>
            <button id="more-setlist" title="這段時間唱過的歌（播放超過 30 秒就會自動記下來）" @click="DLG.setlist = true">直播歌單</button>
            <hr>
            <button id="sheet-open2" title="把旋律和歌詞畫成圖片（像樂譜一樣一句一列），存到下載資料夾" @click="S.song && (DLG.sheet = true)">旋律譜圖片…</button>
            <button id="more-reprocess" title="高品質分離，或合唱模式" @click="DLG.rp = S.song">重新分離…</button>
            <hr>
            <button id="more-keys" @click="DLG.keys = true">快捷鍵</button>
          </div>
        </span>
      </div>
      <div id="adj-row" class="adj-row" role="toolbar" aria-label="歌詞微調">
        <button id="lv-now" title="播放到這句開口時按：目前這句對到現在的位置。勾「後面的句子一起移動」時後面跟著移；九宮格 2 只移這一句" @click="liveAction('now')" @keydown.enter="noRepeat">這句對準</button>
        <button id="lv-next" title="歌詞慢半拍時用：歌手開口唱、畫面還停在上一句時按，把下一句對到現在的位置。勾「後面的句子一起移動」時後面跟著移；九宮格 3 只移這一句" @click="liveAction('next-line')" @keydown.enter="noRepeat">下一句對準</button>
        <button id="lv-char" title="單一個字對準：聽到某個字開口時按，把離現在最近的字移到現在的位置（九宮格 5）。只有已經排好逐字時間的句子才能用（對齊過、在旋律上拖過字，或自動分配過）" @click="charAdjust(LIVE.from)" @keydown.enter="noRepeat">這個字對準</button>
        <button id="lv-minus" title="目前這句提早 0.1 秒" @click="liveAction('minus')">−0.1</button>
        <button id="lv-plus" title="目前這句延後 0.1 秒" @click="liveAction('plus')">＋0.1</button>
        <label class="hint"><input id="lv-from" v-model="LIVE.from" type="checkbox"> 後面的句子一起移動</label>
        <button v-if="!app.live" id="lyr-edit" :class="{ on: S.editLyr }" :aria-pressed="S.editLyr" title="暫停後拖曳每句、每個字的時間，雙擊字可以修改文字" @click="toggleEdit">在旋律上拖字</button>
        <button id="ft-open" title="開一個專用的大畫面，一次看三句、逐字拖曳調整時間" @click="openFineTune">逐字微調</button>
        <button id="lv-search" title="歌詞不對、或整份換掉：搜尋線上歌詞、貼上歌詞自動對齊、匯入歌詞檔、重新辨識" @click="openLsDlg">換歌詞</button>
        <!-- 歌詞待修：一般版面在上面那排已經有，只在直播模式（上面那排藏起來）顯示 -->
        <button v-if="app.live" id="lv-flag" class="ghost" :class="{ on: LIVE.flag }" title="歌詞不準先標起來，下播後到歌曲庫的「歌詞待修」一次處理（Ctrl+Alt+F）" @click="toggleLyricsFlag">{{ LIVE.flag ? "已標待修" : "歌詞待修" }}</button>
        <!-- 直播模式看不到上面那排和下面的歌詞面板：直播歌單放這裡 -->
        <button v-if="app.live" id="lv-setlist" class="ghost" title="這段時間唱過的歌（播放超過 30 秒就會記下來）；也能回顧過去的場次、產生 YouTube 章節" @click="DLG.setlist = true">直播歌單</button>
        <button v-if="UNDO.n" id="lv-undo" title="復原上一次的歌詞修改（Ctrl+Z）" @click="undoLyrics">復原</button>
      </div>
    </div>

    <div id="live-bar" class="live-bar">
      <div class="row">
        <button :class="{ on: segOn('orig') }" :aria-pressed="segOn('orig')" @click="applyPreset('orig')">原曲</button>
        <button :class="{ on: segOn('karaoke') }" :aria-pressed="segOn('karaoke')" @click="applyPreset('karaoke')">卡拉OK</button>
        <button id="lead-private" :class="{ on: S.leadPrivate }" :aria-pressed="S.leadPrivate" title="原唱和導引音只從「自己聽的裝置」（耳機）播出，觀眾那邊只有伴奏和合音。要先到設定選好兩個不同的裝置" @click="setLeadPrivate(!S.leadPrivate, false)">原唱只給我聽</button>
        <label class="lv-vol">音量 <input id="live-vol" type="range" min="0" max="1.5" step="0.01" :value="S.masterVol" aria-label="音量" @input="setMasterVol(+($event.target as HTMLInputElement).value)"><span id="live-vol-v" class="num">{{ Math.round(S.masterVol * 100) }}</span></label>
      </div>
    </div>

    <div class="panels two-col">
      <div class="panel">
        <h2>分軌與混音</h2>
        <div class="row" hidden>
          <button @click="applyPreset('orig')">原曲</button>
          <button @click="applyPreset('karaoke')">卡拉OK</button>
          <button @click="applyPreset('practice')">導唱</button>
          <button @click="applyPreset('solo')">只聽主唱</button>
        </div>
        <div id="faders" class="detail">
          <label v-for="tr in TRACKS" :key="tr.k" class="fader">
            <span><i class="sw" :style="{ background: `var(${tr.color})` }"></i>{{ tr.label }}</span>
            <input :id="`vol-${tr.k}`" type="range" min="0" max="1.5" step="0.05" :value="S.vol[tr.k]" @input="onVol(tr.k, $event)"><span class="num">{{ Math.round(S.vol[tr.k] * 100) }}</span>
          </label>
        </div>
        <label class="row hint" title="每首歌的音量差很多時，自動調到差不多大聲（不會改動原始檔）"><input id="norm-vol" type="checkbox" :checked="S.normVol"
          @change="setNormVol(($event.target as HTMLInputElement).checked)"> 音量標準化 <span id="norm-db" class="num">{{ normText() }}</span></label>
        <div v-if="S.mixExport" id="mix-export" class="mix-export">
          <div class="row">
            <select id="mx-fmt" v-model="mxFmt" aria-label="匯出格式"><option value="mp3">MP3</option><option value="wav">WAV</option></select>
            <button id="mx-go" :disabled="mxBusy" @click="mixdown">匯出調整後的音訊</button>
            <button v-if="mxPath" id="mx-show" class="ghost" @click="reveal">顯示檔案</button>
          </div>
          <span id="mx-msg" class="hint">{{ mxMsg || MX_HINT }}</span>
        </div>
        <p class="hint">「導唱」會把主唱調小、打開旋律導引音。移調和變速在本機計算。硬碟只長期保留原 KEY 和預設 KEY，其他 KEY、速度閒置一陣子會自動清掉，要用時再重新計算。</p>
      </div>
      <SingPanel />
      <LyricsPanel />
    </div>
  </section>
</template>
