<script setup lang="ts">
// 對照 static/index.html #view-practice 的「歌詞」面板
import { ref, watch } from "vue";
import { S } from "../practice/engine";
import {
  align, alignLocal, applyCandidate, autoShift, candHead, candKeep, candPreview, distributeAll, exportLyrics, fromCur, fromNext,
  importLrcFile, LP, nudgeFirst, onLrcInput, openTimingPopup, redoLyrics, redoMax, revealExport, saveLyrics,
  searchLyrics, setFirstLine, setLyrLang, shiftAllLyrics, simCls, tapHit, tapStart, endTap, timingAction, timingInput, UNDO, undoLyrics,
  toggleGroup, useLyrics,
} from "../practice/lyricsPanel";
import { cur } from "../practice/engine";
import { LIVE } from "../practice/live";
import { DLG } from "../lib/dialogs";
import { store } from "../lib/store";
import { lrcClean, lrcMerge } from "../practice/lyrics";
import { imeBusy } from "../lib/util";

const lrcFile = ref<HTMLInputElement>(), lsBox = ref<HTMLDetailsElement>();
function pickLrc() { if (!S.song) return; lrcFile.value!.value = ""; lrcFile.value!.click(); }
function onLrcFile(e: Event) { const f = (e.target as HTMLInputElement).files?.[0]; if (f) importLrcFile(f); }
function warnSearch() {
  LP.lsOpen = true;
  lsBox.value!.scrollIntoView({ behavior: "smooth", block: "center" });
  searchLyrics("");
}
/* 2.4.2（上游 b18d838）：畫面上編輯的是 #lrc-view（平常不顯示逐字時間標記），真正的歌詞是 S.lrc（隱藏的 #lrc） */
const lrcRaw = ref<boolean>(store.get("lrcRaw", false));
const viewText = ref(""), viewEl = ref<HTMLTextAreaElement>();
let ownLrc: string | null = null;   // 自己打字寫進 S.lrc 的值：watch 看到的還是這個值才不重畫（同一輪別處又改了就照樣重畫）
function renderView() {
  const show = lrcRaw.value ? S.lrc : lrcClean(S.lrc);
  if (viewText.value !== show) viewText.value = show;
  findLrc(0, true);
}
function onViewInput(v: string) {
  viewText.value = v;
  ownLrc = lrcRaw.value ? v : lrcMerge(v, S.lrc);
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
watch(() => S.lrc, v => { if (v !== ownLrc) renderView(); ownLrc = null; }, { immediate: true });
watch(lrcRaw, v => { store.set("lrcRaw", v); renderView(); });
const LANGS = [["__cfg", "依設定"], ["", "自動判斷"], ["zh", "中文"], ["ja", "日文"], ["en", "英文"], ["ko", "韓文"], ["yue", "粵語"]];
// B11：步長統一 0.1（逐字微調視窗的精細步長 0.05）；差很多直接輸入時間或用「依歌聲自動校正」
const FL = [[-0.1, "−0.1"], [0.1, "＋0.1"]] as const;
</script>

<template>
  <div class="panel lyr-panel">
    <h2>歌詞</h2>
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
    <div class="row lyr-src">
      <label for="lyr-lang" class="hint">這首的辨識語言</label>
      <select id="lyr-lang" :value="LP.lang" aria-label="這首歌的辨識語言" @change="setLyrLang(($event.target as HTMLSelectElement).value)">
        <option v-for="[v, n] in LANGS" :key="v" :value="v">{{ n }}</option>
      </select>
      <button id="lyr-redo" class="ghost" title="用選的語言重新辨識；目前用的線上或匯入的歌詞不會被覆蓋" @click="redoLyrics">重新辨識歌詞</button>
      <!-- 2.4.0：改由「重新分離…」對話框處理，保留按鈕但不顯示（同上游） -->
      <button id="lyr-group" class="ghost" hidden :class="{ on: LP.group }" title="多人輪流唱的歌（例如 S.H.E）：分離常把某位成員的句子歸到合音，旋律斷斷續續。開啟後旋律分析與歌詞辨識改用主唱＋合音（不用重新分軌，很快）"
        @click="toggleGroup">{{ LP.group ? "改回只用主唱分析" : "合唱模式（多人輪流唱）" }}</button>
      <button id="lyr-redo-max" class="ghost" hidden title="合唱、合音多的歌：先用最高品質重新分離人聲，再重新分析旋律、重新辨識歌詞（較慢）" @click="redoMax">用最高品質人聲分離重新辨識</button>
    </div>
    <div v-show="LP.candOpen" id="cand-box" class="cand">
      <b>找到線上歌詞，選一版使用</b>
      <span id="cand-hint" class="hint">{{ LP.candHint }}</span>
      <div id="cand-list" class="ls-results">
        <div v-for="(it, k) in LP.cands" :key="k" class="ls-item">
          <div class="h"><b>{{ it.track || "（未命名）" }}</b><span class="hint">{{ candHead(it) }}</span>
            <span v-if="it.similarity != null" class="sim" :class="simCls(it.similarity, 0.6, 0.35)">相似度 {{ Math.round(it.similarity * 100) }}%</span>
            <span v-if="it.voice_fit != null" class="sim" :class="simCls(it.voice_fit, 0.75, 0.5)" title="這版的時間軸和這首歌主唱開口位置的吻合程度；低於 50% 多半是不同版本（翻唱、現場版、不同剪輯），不會自動套用">和歌聲吻合 {{ Math.round(it.voice_fit * 100) }}%</span>
            <span v-if="it.synced" class="chip ok">有時間軸</span><span v-else class="chip">純文字</span></div>
          <div class="pv">{{ candPreview(it) }}</div><div class="row"><span class="hint src">來源：{{ it.source }}・共 {{ it.lines || "?" }} 行</span><button class="primary" @click="applyCandidate(it)">使用這版</button></div>
        </div>
      </div>
      <div class="row"><button id="cand-keep" class="ghost" @click="candKeep">都不用</button></div>
    </div>
    <details class="first-line">
      <summary>整首平移：第一句開始時間</summary>
      <div class="row">
        <label for="fl-time" class="hint">第一句開始</label>
        <input id="fl-time" type="text" inputmode="decimal" placeholder="0:00.00" aria-label="第一句歌詞的開始時間" :value="LP.flTime"
          @input="LP.flTime = ($event.target as HTMLInputElement).value" @change="setFirstLine($event.target as HTMLInputElement)" @keydown.enter="!imeBusy($event) && ($event.target as HTMLInputElement).blur()">
        <button id="fl-now" title="把第一句對到目前的播放位置" @click="shiftAllLyrics(cur())">對準目前位置</button>
        <button id="fl-auto" :disabled="LP.flAutoBusy" title="歌詞內容對、但整體早了或晚了好幾秒時：依主唱開口的位置自動找出要移多少秒" @click="autoShift">依歌聲自動校正</button>
      </div>
      <div class="row">
        <button v-for="[d, n] in FL" :key="d" class="ghost" :data-fl="d" @click="nudgeFirst(d)">{{ n }}</button>
        <span class="hint">後面每一句（含逐字時間）會一起移動，自動儲存</span>
      </div>
      <div class="row">
        <span class="hint">中段以後才不準：</span>
        <button id="from-cur" title="把目前顯示的這句對到播放位置，這句和後面每一句一起移動" @click="fromCur">這句以後對準目前位置</button>
        <button id="from-next" title="把還沒出現的下一句對到播放位置（歌詞慢半拍時用），下一句和後面每一句一起移動" @click="fromNext">下一句以後對準目前位置</button>
      </div>
    </details>
    <div class="row lrc-tools">
      <span class="find"><input ref="findEl" id="lrc-find" v-model="findQ" type="search" placeholder="搜尋歌詞（Enter 找下一個）" aria-label="搜尋歌詞" @keydown="onFindKey" @input="!($event as InputEvent).isComposing && (findAt = -1, findLrc(1))">
      <span id="lrc-find-n" class="hint num">{{ findN }}</span>
      <button id="lrc-find-prev" class="ghost" type="button" aria-label="上一個" title="上一個（Shift+Enter）" @click="findLrc(-1)">▲</button>
      <button id="lrc-find-next" class="ghost" type="button" aria-label="下一個" title="下一個（Enter）" @click="findLrc(1)">▼</button></span>
      <span class="spacer"></span>
      <label class="hint" title="打開才會在文字框裡看到每個字的時間標記；平常關著比較好讀，逐字時間一樣會保留"><input id="lrc-raw" v-model="lrcRaw" type="checkbox"> 顯示逐字時間</label>
    </div>
    <textarea ref="viewEl" id="lrc-view" spellcheck="false" aria-label="歌詞（LRC 格式）" :value="viewText" @input="onViewInput(($event.target as HTMLTextAreaElement).value)"></textarea>
    <textarea id="lrc" hidden aria-hidden="true" :value="S.lrc"></textarea>
    <div class="row">
      <button id="lrc-save" @click="saveLyrics">儲存歌詞</button>
      <button v-if="UNDO.n" id="lrc-undo" title="復原上一次的歌詞修改（Ctrl+Z）" @click="undoLyrics">復原</button>
      <button id="tap-start" @click="tapStart">跟拍打點</button>
      <button id="lrc-import" class="ghost" title="匯入 LRC、SRT 或 TXT 歌詞檔" @click="pickLrc">匯入歌詞檔</button>
      <input ref="lrcFile" id="lrc-file" type="file" accept=".lrc,.srt,.txt,text/plain" hidden @change="onLrcFile">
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
    <details id="timing-box" :open="LP.timingOpen" @toggle="LP.timingOpen = ($event.target as HTMLDetailsElement).open">
      <summary>逐句調整開始時間</summary>
      <div class="detail" style="margin-top:8px">
        <span class="hint">播放到某句開頭時按「對準」，或用 ±0.1 秒微調。改完會自動儲存。</span>
        <div class="row"><button id="timing-pop" @click="openTimingPopup">逐句調整視窗</button><span class="hint">另開一個可以縮放的視窗，邊唱邊調</span></div>
        <div id="timing" class="timing">
          <span v-if="!LP.rows.length" class="hint">還沒有含時間的歌詞。</span>
          <div v-for="(r, i) in LP.rows" :key="i" class="trow" :class="{ cur: i === LP.timingCur }">
            <input type="text" aria-label="開始時間" :value="r.t" @input="r.t = ($event.target as HTMLInputElement).value" @change="timingInput(i, $event.target as HTMLInputElement)"><span class="btns">
              <button title="從這句前 1 秒播放" @click="timingAction(i, 'play')">▶</button>
              <button title="把這句的開始對準目前播放位置" @click="timingAction(i, 'now')">對準</button>
              <button title="提早 0.1 秒" @click="timingAction(i, 'm')">−</button><button title="延後 0.1 秒" @click="timingAction(i, 'p')">＋</button></span><span class="tx">{{ r.text }}</span>
          </div>
        </div>
        <div class="row"><button id="lyr-dist" @click="distributeAll">自動分配每個字的時間</button><span class="hint">依旋律音符把每個字放到對應的音上</span></div>
      </div>
    </details>
<Teleport defer to="#lsd-body" :disabled="!LIVE.lsDlg">
        <details ref="lsBox" id="ls-box" :open="LP.lsOpen" @toggle="LP.lsOpen = ($event.target as HTMLDetailsElement).open">
      <summary>搜尋線上歌詞（LRCLIB、網易雲、酷狗，需連網）</summary>
      <div class="detail" style="margin-top:8px">
        <div class="row"><input id="ls-q" v-model="LP.lsQ" type="text" placeholder="歌名 歌手" style="flex:1;min-width:0" @keydown.enter="!imeBusy($event) && ($event.preventDefault(), searchLyrics(LP.lsQ.trim()))"><button id="ls-go" @click="searchLyrics(LP.lsQ.trim())">搜尋</button></div>
        <span id="ls-msg" class="hint">{{ LP.lsMsg }}</span>
        <div id="ls-results" class="ls-results">
          <div v-for="(it, k) in LP.lsResults" :key="k" class="ls-item">
            <div class="h"><b>{{ it.track || "（未命名）" }}</b><span class="hint">{{ candHead(it) }}</span>
              <span v-if="it.similarity != null" class="sim" :class="simCls(it.similarity, 0.6, 0.35)">相似度 {{ Math.round(it.similarity * 100) }}%</span>
              <span v-if="it.voice_fit != null" class="sim" :class="simCls(it.voice_fit, 0.75, 0.5)" title="這版的時間軸和這首歌主唱開口位置的吻合程度；低於 50% 多半是不同版本（翻唱、現場版、不同剪輯），不會自動套用">和歌聲吻合 {{ Math.round(it.voice_fit * 100) }}%</span>
              <span v-if="it.synced" class="chip ok">有時間軸</span><span v-else class="chip">純文字</span></div>
            <div class="pv">{{ candPreview(it) }}</div><div class="row"><span class="hint src">來源：{{ it.source }}・共 {{ it.lines || "?" }} 行</span><button class="primary" @click="applyCandidate(it)">使用這版</button></div>
          </div>
        </div>
      </div>
    </details>
    </Teleport>
    <div v-show="LP.tapOn" id="tapbox" class="tapbox">
      <span class="hint">播放中每唱到新的一句就按空白鍵或下面的按鈕。</span>
      <span id="tap-next" class="next">{{ LP.tapNext }}</span>
      <div class="row"><button id="tap-hit" class="primary" @click="tapHit">這句開始</button><button id="tap-stop" class="ghost" @click="endTap">結束打點</button></div>
    </div>
    <details>
      <summary>貼上正確歌詞，自動對齊時間</summary>
      <div class="detail" style="margin-top:8px">
        <textarea id="ref-lyrics" v-model="LP.ref" placeholder="每行一句，照演唱順序貼上" style="min-height:120px"></textarea>
        <div class="row">
          <button id="align-local" class="primary" :disabled="LP.alignBusy" title="在這台電腦上把每個字對到歌聲上，連逐字時間都有，不花 API 費用。舊歌第一次要重新聽一次（約 1 分鐘）" @click="alignLocal">本機對齊（免費）</button>
          <button id="align" :disabled="LP.alignBusy" title="辨識錯字很多、或歌詞是假名／漢字寫法不同時用：Claude 判斷每句對到哪一段，秒數仍由程式對準歌聲（需連網、會花一點 API 費用）" @click="align">用 Claude 對齊</button>
          <span id="align-state" class="hint">{{ LP.alignState }}</span></div>
        <span id="align-cost" class="hint">{{ LP.alignCost }}</span>
      </div>
    </details>
  </div>
</template>
