<script setup lang="ts">
// 對照 static/index.html #view-practice 的「歌詞」面板
import { nextTick, ref, watch } from "vue";
import { S } from "../practice/engine";
import {
  align, alignLocal, autoShift, candKeep, copyLost, distributeAll, exportLyrics, fromCur, fromNext,
  importLrcFile, LP, nudgeFirst, onLrcInput, openTimingPopup, redoLyrics, redoMax, revealExport, saveLyrics,
  searchLyrics, setFirstLine, setLyrLang, shiftAllLyrics, tapStart, endTap, timingAction, timingInput, UNDO, undoLyrics,
  toggleGroup, useLyrics,
} from "../practice/lyricsPanel";
import { cur, tapPress } from "../practice/engine";
import { openFineTune } from "../practice/fineTune";
import { LIVE } from "../practice/live";
import { DLG } from "../lib/dialogs";
import { store } from "../lib/store";
import { lrcClean, lrcMerge } from "../practice/lyrics";
import { imeBusy, noRepeat } from "../lib/util";
import LyricsCands from "./LyricsCands.vue";

const lrcFile = ref<HTMLInputElement>(), lsBox = ref<HTMLElement>();
function pickLrc() { if (!S.song) return; lrcFile.value!.value = ""; lrcFile.value!.click(); }
async function onLrcFile(e: Event) { const f = (e.target as HTMLInputElement).files?.[0]; if (f && await importLrcFile(f)) LIVE.lsDlg = false; }
const TABS = [["get", "換歌詞"], ["time", "對時間"], ["text", "文字／匯出"]] as const;
function setTab(k: typeof LP.tab) { LP.tab = k; store.set("lyrTab", k); S.dirty = true; }
// 方向鍵、Home、End 切換分頁（同設定視窗的分頁列）
function tabKey(e: KeyboardEvent) {
  if (e.altKey || e.ctrlKey || e.metaKey) return;
  const i = TABS.findIndex(t => t[0] === LP.tab), n = TABS.length;
  const j = ({ ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 } as Record<string, number>)[e.key];
  if (j === undefined) return;
  e.preventDefault(); e.stopPropagation();   // 左右鍵在練唱畫面是倒轉／快轉：切分頁時不能跟著跳
  setTab(TABS[j][0]);
  nextTick(() => document.getElementById(`lyr-tab-${TABS[j][0]}`)?.focus());
}
// 「換歌詞」對話框開著時先關掉：它在頂層，會蓋住逐字微調的畫面
async function alignFt() { LIVE.lsDlg = false; await nextTick(); openFineTune(); }
async function warnSearch() {
  LP.tab = "get";
  await nextTick();
  lsBox.value!.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
  searchLyrics("");
}
/* 2.4.2（上游 b18d838）：畫面上編輯的是 #lrc-view（平常不顯示逐字時間標記），真正的歌詞是 S.lrc（隱藏的 #lrc） */
const lrcRaw = ref<boolean>(store.get("lrcRaw", false));
const viewText = ref(""), viewEl = ref<HTMLTextAreaElement>();
let mergeBase = "";   // 開始打字前的歌詞：逐字時間從這份接回去。打到一半的時間（例如「[00:.00]」）認不出來，拿上一次的結果接會永久弄丟
let ownLrc: string | null = null;   // 自己打字寫進 S.lrc 的值：watch 看到的還是這個值才不重畫（同一輪別處又改了就照樣重畫）
function renderView() {
  const show = lrcRaw.value ? S.lrc : lrcClean(S.lrc);
  if (viewText.value !== show) viewText.value = show;
  findLrc(0, true);
}
function onViewInput(v: string) {
  viewText.value = v;
  ownLrc = lrcRaw.value ? (mergeBase = v) : lrcMerge(v, mergeBase);
  onLrcInput(ownLrc);
  findLrc(0, true);
}
/* 搜尋歌詞：Enter 下一個、Shift+Enter 上一個，找到的地方選起來並捲到看得到的位置 */
const findQ = ref(""), findN = ref(""), findEl = ref<HTMLInputElement>();
let findAt = -1;
function findLrc(dir: number, quiet = false) {
  const q = findQ.value.trim(), box = viewEl.value, text = viewText.value;
  if (!q) { findN.value = ""; findAt = -1; return; }
  const hits: number[] = [];
  const low = text.toLowerCase(), ql = q.toLowerCase();
  for (let i = low.indexOf(ql); i >= 0; i = low.indexOf(ql, i + 1)) hits.push(i);
  if (!hits.length) { findN.value = "找不到"; findAt = -1; return; }
  if (quiet || !box) { findN.value = `共 ${hits.length} 處`; return; }
  let k = hits.findIndex(h => h > findAt);
  if (dir < 0) { k = -1; for (let i = hits.length - 1; i >= 0; i--) if (hits[i] < findAt) { k = i; break; } if (k < 0) k = hits.length - 1; }
  else if (k < 0) k = 0;
  findAt = hits[k];
  findN.value = `${k + 1} / ${hits.length}`;
  box.focus(); box.setSelectionRange(findAt, findAt + q.length);
  const line = text.slice(0, findAt).split("\n").length - 1;
  const lh = parseFloat(getComputedStyle(box).lineHeight) || 20;
  box.scrollTop = Math.max(0, line * lh - box.clientHeight / 3);
  findEl.value?.focus();
}
function onFindKey(e: KeyboardEvent) { if (e.key === "Enter" && !imeBusy(e)) { e.preventDefault(); findLrc(e.shiftKey ? -1 : 1); } e.stopPropagation(); }
// S.lrc 從別的地方改（開歌、套用線上歌詞、拖曳時間…）才重畫；自己打字改的不重畫，游標才不會跳走
watch(() => S.lrc, v => { if (v !== ownLrc) { mergeBase = v; renderView(); } ownLrc = null; }, { immediate: true });
watch(() => S.song?.id, () => { mergeBase = S.lrc; });   // 換歌後歌詞剛好一樣（例如都是空的）時上面不會觸發
watch(lrcRaw, v => { store.set("lrcRaw", v); mergeBase = S.lrc; renderView(); });   // 文字框重畫了：從現在的歌詞重新開始
const LANGS = [["__cfg", "依設定"], ["", "自動判斷"], ["zh", "中文"], ["ja", "日文"], ["en", "英文"], ["ko", "韓文"], ["yue", "粵語"]];
// B11：步長統一 0.1（逐字微調視窗的精細步長 0.05）；差很多直接輸入時間或用「依歌聲自動校正」
const FL = [[-0.1, "−0.1"], [0.1, "＋0.1"]] as const;
</script>

<template>
  <div class="panel lyr-panel">
    <div class="row"><h2>歌詞</h2><span class="spacer"></span>
      <button v-if="UNDO.n" id="lrc-undo" title="復原上一次的歌詞修改（Ctrl+Z）" @click="undoLyrics">復原</button>
    </div>
    <div v-show="LP.warn" id="lyr-warn" class="cand warn-box">
      <b id="lyr-warn-title">{{ LP.warnTitle }}</b>
      <span id="lyr-warn-why" class="hint">{{ LP.warnWhy }}</span>
      <div class="row"><button id="lyr-warn-search" class="primary" @click="warnSearch">搜尋線上歌詞</button><button id="lyr-warn-import" class="ghost" @click="pickLrc">匯入歌詞檔</button><button v-show="LP.warnShow" id="lyr-warn-show" class="ghost" @click="useLyrics('auto')">仍然使用辨識結果</button></div>
    </div>
    <div id="lyr-src" class="row lyr-src">
      <span class="hint">目前使用：<b id="lyr-src-name">{{ LP.srcName }}</b></span>
      <button v-show="LP.useAuto" id="use-auto" class="ghost" @click="useLyrics('auto')">{{ LP.useAutoText }}</button>
      <button v-show="LP.useOnline" id="use-online" class="ghost" @click="useLyrics('online')">改用線上歌詞</button>
    </div>
    <div class="lyr-tabs" role="tablist" aria-label="歌詞工具"><button v-for="[k, l] in TABS" :id="`lyr-tab-${k}`" :key="k" type="button" role="tab"
      :aria-selected="LP.tab === k" :tabindex="LP.tab === k ? 0 : -1" @click="setTab(k)" @keydown="tabKey">{{ l }}</button></div>
    <div v-show="LP.tapOn" id="tapbox" class="tapbox">
      <span class="hint">播放中每唱到新的一句就按空白鍵或下面的按鈕。</span>
      <span id="tap-next" class="next">{{ LP.tapNext }}</span>
      <div class="row"><button id="tap-hit" class="primary" @click="tapPress" @keydown.enter="noRepeat">這句開始</button><button id="tap-stop" class="ghost" @click="endTap">結束打點</button></div>
    </div>
    <div class="lyr-pane" :hidden="LP.tab !== 'get'" role="tabpanel" aria-labelledby="lyr-tab-get">
      <Teleport defer to="#lsd-body" :disabled="!LIVE.lsDlg">
        <section ref="lsBox" id="ls-box" class="lyr-sec">
          <h3>搜尋線上歌詞 <span class="hint">需連網</span></h3>
          <div class="detail">
            <div class="row"><input id="ls-q" v-model="LP.lsQ" type="text" aria-label="用歌名、歌手搜尋歌詞" placeholder="歌名 歌手" style="flex:1;min-width:0" @keydown.enter="!imeBusy($event) && ($event.preventDefault(), searchLyrics(LP.lsQ.trim()))"><button id="ls-go" @click="searchLyrics(LP.lsQ.trim())">搜尋</button></div>
            <b v-if="LP.candOpen">找到線上歌詞，選一版使用</b>
            <span id="ls-msg" class="hint">{{ LP.candOpen ? LP.candHint : LP.lsMsg }}</span>
            <LyricsCands :items="LP.lsResults" />
            <div v-if="LP.candOpen" class="row"><button id="cand-keep" class="ghost" @click="candKeep">都不用</button></div>
          </div>
        </section>
        <section class="lyr-sec">
          <h3>貼上正確歌詞，自動對齊時間</h3>
          <div class="detail">
            <textarea id="ref-lyrics" v-model="LP.ref" aria-label="正確歌詞" placeholder="每行一句，照演唱順序貼上" style="min-height:120px"></textarea>
            <div class="row">
              <button id="align-local" class="primary" :disabled="LP.alignBusy" title="建議先用這個：強制對齊直接找出每個字的發音在歌聲的哪裡，一首約 10～30 秒，不花 API 費用。第一次會下載對齊模型（約 1.2 GB）" @click="alignLocal">本機對齊（免費）</button>
              <button id="align" :disabled="LP.alignBusy" title="歌詞和這個版本不完全一樣時用：Claude 判斷哪些句子這版沒唱，其他句子用強制對齊找出每個字的時間。需連網，一首約 1～3 分鐘、台幣十元上下的 API 費用" @click="align">用 Claude 對齊</button>
              <span id="align-state" class="hint">{{ LP.alignState }}</span>
              <button v-if="LP.alignDone && S.lines.length" id="align-ft" @click="alignFt">逐字微調</button>
              <button v-if="LP.useAligned" id="use-aligned" @click="useLyrics('aligned')">改用對齊結果</button>
              <button v-if="LP.lost" id="copy-lost" @click="copyLost">複製對齊結果</button></div>
            <span id="align-cost" class="hint">{{ LP.alignCost }}</span>
          </div>
        </section>
        <section class="lyr-sec">
          <h3>歌詞檔、重新辨識</h3>
          <div class="row">
            <button id="lrc-import" class="ghost" title="匯入 LRC、SRT 或 TXT 歌詞檔" @click="pickLrc">匯入歌詞檔</button>
            <input ref="lrcFile" id="lrc-file" type="file" accept=".lrc,.srt,.txt,text/plain" hidden @change="onLrcFile">
          </div>
          <div class="row lyr-src">
            <label for="lyr-lang" class="hint">這首的辨識語言</label>
            <select id="lyr-lang" :value="LP.lang" aria-label="這首歌的辨識語言" @change="setLyrLang(($event.target as HTMLSelectElement).value)">
              <option v-for="[v, n] in LANGS" :key="v" :value="v">{{ n }}</option>
            </select>
            <button id="lyr-redo" class="ghost" title="用選的語言重新辨識；目前用的線上或匯入的歌詞不會被覆蓋" @click="redoLyrics">重新辨識歌詞</button>
            <!-- 2.4.0：改由「重新分離…」對話框處理，保留按鈕但不顯示（同上游） -->
            <button id="lyr-group" class="ghost" hidden :class="{ on: LP.group }" title="多人輪流唱的歌（例如 S.H.E）：分離常把某位成員的句子歸到合音，旋律斷斷續續。開啟後旋律分析與歌詞辨識改用主唱＋合音（不會重新分離人聲，很快）"
              @click="toggleGroup">{{ LP.group ? "改回一般歌（只用主唱分析）" : "合唱模式（多人輪流唱）" }}</button>
            <button id="lyr-redo-max" class="ghost" hidden title="合唱、合音多的歌：先做高品質分離，再重新分析旋律、重新辨識歌詞（較慢）" @click="redoMax">高品質分離</button>
          </div>
        </section>
      </Teleport>
    </div>
    <div class="lyr-pane" :hidden="LP.tab !== 'time'" role="tabpanel" aria-labelledby="lyr-tab-time">
      <div class="row">
        <button id="ft-open2" title="開一個專用的大畫面，一次看三句、逐字拖曳調整時間" @click="openFineTune">逐字微調</button>
        <button id="timing-pop" title="另開一個可以縮放的視窗，邊唱邊調每一句的開始時間" @click="openTimingPopup">逐句調整視窗</button>
        <button id="tap-start" title="播放時每唱到新的一句按一次，重新排每句的時間" :disabled="LP.tapOn" @click="tapStart">跟拍打點</button>
      </div>
      <section class="lyr-sec first-line">
        <h3>整首平移：第一句開始時間</h3>
        <div class="row">
          <label for="fl-time" class="hint">第一句開始</label>
          <input id="fl-time" type="text" inputmode="decimal" placeholder="0:00.00" aria-label="第一句歌詞的開始時間" :value="LP.flTime"
            @input="LP.flTime = ($event.target as HTMLInputElement).value" @change="setFirstLine($event.target as HTMLInputElement)" @keydown.enter="!imeBusy($event) && ($event.target as HTMLInputElement).blur()">
          <button id="fl-now" title="把第一句對到目前的播放位置" @click="shiftAllLyrics(cur())" @keydown.enter="noRepeat">對準目前位置</button>
          <button id="fl-auto" :disabled="LP.flAutoBusy" title="歌詞內容對、但整體早了或晚了好幾秒時：依主唱開口的位置自動找出要移多少秒" @click="autoShift">依歌聲自動校正</button>
        </div>
        <div class="row">
          <button v-for="[d, n] in FL" :key="d" class="ghost" :data-fl="d" @click="nudgeFirst(d)">{{ n }}</button>
          <span class="hint">後面每一句（含逐字時間）會一起移動，自動儲存</span>
        </div>
        <div class="row">
          <span class="hint">中段以後才不準：</span>
          <button id="from-cur" title="把目前顯示的這句對到播放位置，這句和後面每一句一起移動" @click="fromCur" @keydown.enter="noRepeat">這句以後對準目前位置</button>
          <button id="from-next" title="把還沒出現的下一句對到播放位置（歌詞慢半拍時用），下一句和後面每一句一起移動" @click="fromNext" @keydown.enter="noRepeat">下一句以後對準目前位置</button>
        </div>
      </section>
      <section id="timing-box" class="lyr-sec">
        <h3>逐句調整開始時間</h3>
        <div class="detail">
          <span class="hint">播放到某句開頭時按「對準」，或用 ±0.1 秒微調。改完會自動儲存。</span>
          <div id="timing" class="timing">
            <span v-if="!LP.rows.length" class="hint">還沒有含時間的歌詞。</span>
            <div v-for="(r, i) in LP.rows" :key="i" class="trow" role="group" :aria-label="r.text" :class="{ cur: i === LP.timingCur }">
              <input type="text" aria-label="開始時間" :value="r.t" @input="r.t = ($event.target as HTMLInputElement).value" @change="timingInput(i, $event.target as HTMLInputElement)"><span class="btns">
                <button title="從這句前 1 秒播放" aria-label="從這句前 1 秒播放" @click="timingAction(i, 'play')">▶</button>
                <button title="把這句的開始對準目前播放位置" @click="timingAction(i, 'now')" @keydown.enter="noRepeat">對準</button>
                <button title="提早 0.1 秒" aria-label="提早 0.1 秒" @click="timingAction(i, 'm')">−</button><button title="延後 0.1 秒" aria-label="延後 0.1 秒" @click="timingAction(i, 'p')">＋</button></span><span class="tx">{{ r.text }}</span>
            </div>
          </div>
          <div class="row"><button id="lyr-dist" @click="distributeAll">自動分配每個字的時間</button><span class="hint">依旋律音符把每個字放到對應的音上</span></div>
        </div>
      </section>
    </div>
    <div class="lyr-pane" :hidden="LP.tab !== 'text'" role="tabpanel" aria-labelledby="lyr-tab-text">
      <div class="row lrc-tools">
        <span class="find"><input ref="findEl" id="lrc-find" v-model="findQ" type="search" placeholder="搜尋歌詞" aria-label="搜尋歌詞" @keydown="onFindKey" @input="!($event as InputEvent).isComposing && (findAt = -1, findLrc(1))">
        <span id="lrc-find-n" class="hint num">{{ findN }}</span>
        <button id="lrc-find-prev" class="ghost" type="button" aria-label="上一個" title="上一個（Shift+Enter）" @click="findLrc(-1)">▲</button>
        <button id="lrc-find-next" class="ghost" type="button" aria-label="下一個" title="下一個（Enter）" @click="findLrc(1)">▼</button></span>
        <span class="spacer"></span>
        <label class="hint" title="打開才會在文字框裡看到每個字的時間標記；平常關著比較好讀，逐字時間一樣會保留"><input id="lrc-raw" v-model="lrcRaw" type="checkbox"> 顯示逐字時間</label>
      </div>
      <textarea ref="viewEl" id="lrc-view" :readonly="LP.tapOn" spellcheck="false" aria-label="歌詞（LRC 格式）" :value="viewText" @input="onViewInput(($event.target as HTMLTextAreaElement).value)"></textarea>
      <textarea id="lrc" hidden aria-hidden="true" :value="S.lrc"></textarea>
      <div class="row">
        <button id="lrc-save" @click="saveLyrics">儲存歌詞</button>
      </div>
      <div class="row">
        <select id="exp-fmt" v-model="LP.expFmt" aria-label="匯出格式">
          <option value="lrc">LRC（含時間）</option>
          <option value="srt">SRT 字幕</option>
          <option value="txt">純文字 TXT</option>
        </select>
        <button id="exp-go" @click="exportLyrics">匯出歌詞</button>
        <button v-show="LP.expPath" id="exp-show" class="ghost" @click="revealExport">顯示檔案</button>
        <button id="sheet-open" title="把旋律和歌詞畫成圖片（像樂譜一樣一句一列），只能看圖片的時候也能對著練" @click="S.song && (DLG.sheet = true)">旋律譜圖片…</button>
      </div>
      <span id="exp-msg" class="hint">{{ LP.expMsg }}</span>
    </div>
  </div>
</template>
