<script setup lang="ts">
// 對照 static/index.html #view-practice 的「我的演唱」面板
import { onMounted, reactive, ref, watch } from "vue";
import { toast } from "../lib/api";
import { spaceForButton } from "../lib/dialogs";
import { fmt } from "../lib/util";
import { changeVariant, loopLine, S, seek } from "../practice/engine";
import {
  bindMicEls, coach, deleteTake, fmtKey, keyHintApply, MIC, micAuto, rescoreTake, selectTake, setJudge, setMicDev, setMicGain,
  tkAll, tkDelete, tkPick, tkSelect, toggleMic, toggleRec,
} from "../practice/mic";
import { openShare } from "../practice/share";

const bar = ref<HTMLElement>(), pk = ref<HTMLElement>(), db = ref<HTMLElement>();
onMounted(() => bindMicEls({ bar: bar.value!, pk: pk.value!, db: db.value! }));

const when = (t: any) => {
  const d = new Date(t.created * 1000);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};
const sub2 = (t: any) => t.acc != null ? `平均偏差 ${t.mean > 0 ? "+" : ""}${Math.round(t.mean)}¢${t.octave ? `・${t.octave < 0 ? "低" : "高"}八度` : ""}`
  : t.status === "scoring" ? "評分中…" : t.status === "error" ? "評分失敗" : "沒有偵測到歌聲";
const takeClick = (t: any) => (MIC.tkOn ? tkPick(t.id) : selectTake(t.id));
// 同 F3：鍵盤移到錄音列上，Space 是選這筆；滑鼠點過的照舊交給播放快捷鍵（engine 的 keydown 也看 spaceForButton）
function takeSpace(e: KeyboardEvent, t: any) {
  if (!spaceForButton()) return;
  e.preventDefault();
  if (e.repeat) return;   // 按住不放：只算一次，不要連續切換勾選、連發請求
  takeClick(t);
}
const worst = () => ((S.take?.lines || []) as any[]).slice().sort((a, b) => a.acc - b.acc).slice(0, 3);

// 刪除要按兩次（3 秒內）
const armed = reactive({ tk: false, del: false });
function armOr(k: "tk" | "del", run: () => void) {
  if (!armed[k]) { armed[k] = true; setTimeout(() => (armed[k] = false), 3000); return; }
  armed[k] = false; run();
}
watch(() => S.take?.id, () => (armed.del = false));   // 換了錄音：上一筆的「確定刪除？」不能沿用（原版每次選錄音都重建按鈕）
const takeKey = (k: number) => { changeVariant(k, S.speed); toast(`已改成 KEY ${fmtKey(k)}`); };
</script>

<template>
  <div class="panel">
    <h2>我的演唱</h2>
    <div class="row">
      <button id="mic" :class="{ on: MIC.on }" @click="toggleMic">{{ MIC.on ? "關閉麥克風" : "開啟麥克風" }}</button>
      <button id="rec" class="rec" :class="{ live: MIC.recording }" @click="toggleRec">{{ MIC.recording ? "■ 停止" : "● 錄音" }}</button>
      <label class="hint" title="開麥克風唱的時候，每唱完一句就跳出 PERFECT／GREAT／GOOD／MISS（測試中）"><input id="judge-on" type="checkbox" :checked="MIC.judgeOn"
        @change="setJudge(($event.target as HTMLInputElement).checked, false)"> 每句評分（測試中）</label>
    </div>
    <div class="row">
      <label for="mic-dev" class="hint">麥克風</label>
      <select id="mic-dev" :value="MIC.micId" style="flex:1 1 200px;min-width:0" @change="setMicDev(($event.target as HTMLSelectElement).value)">
        <option value="">系統預設</option>
        <option v-for="d in MIC.devs" :key="d.id" :value="d.id">{{ d.label }}</option>
      </select>
      <span id="mic-state" class="hint">{{ MIC.state }}</span>
    </div>
    <div v-show="MIC.on" id="mic-lv" class="mic-lv">
      <div class="row">
        <span class="hint lv-label">音量</span>
        <div class="meter" aria-hidden="true"><div ref="bar" id="mic-bar" class="bar"></div><div ref="pk" id="mic-pk" class="pk"></div><i style="left:80%" title="-12 dB"></i><i style="left:95%" title="-3 dB"></i></div>
        <span ref="db" id="mic-db" class="num hint">-∞ dB</span>
      </div>
      <div class="row">
        <label for="mic-gain" class="hint lv-label">增益</label>
        <input id="mic-gain" type="range" min="10" max="300" step="5" :value="Math.round(MIC.gain * 100)" style="flex:1;min-width:0"
          @input="setMicGain(+($event.target as HTMLInputElement).value / 100)">
        <span id="mic-gain-v" class="num hint">{{ Math.round(MIC.gain * 100) }}%</span>
        <button id="mic-auto" class="ghost" title="唱幾句，程式會自動把音量調到適合評分的大小" @click="micAuto">自動調整</button>
      </div>
      <span id="mic-warn" class="hint" :class="MIC.warnCls">{{ MIC.warn }}</span>
    </div>
    <div v-if="MIC.kh" id="key-hint" class="key-hint" :class="{ warn: MIC.kh.shift }">
      <span v-if="!MIC.kh.shift">目前 KEY {{ fmtKey(S.key) }} 和你的音域相符{{ MIC.kh.share < 0.3 ? "（音高變化較大，再多唱幾句會更準）" : "" }}。</span>
      <span v-else>你唱的音大多比目前 KEY {{ MIC.kh.shift > 0 ? "高" : "低" }} {{ Math.abs(MIC.kh.shift) }} 個半音（已排除八度差），建議改成 KEY {{ fmtKey(MIC.kh.suggest) }}。</span>
      <button v-if="MIC.kh.shift" class="primary" @click="keyHintApply(MIC.kh.suggest)">改用 KEY {{ fmtKey(MIC.kh.suggest) }}</button>
    </div>
    <div v-show="MIC.takes.length >= 2" id="takes-bar" class="row takes-bar">
      <button v-show="!MIC.tkOn" id="tk-select" class="ghost" @click="tkSelect(true)">選取多筆</button>
      <span v-show="MIC.tkOn" id="tk-tools"><button id="tk-all" class="ghost" @click="tkAll">{{ MIC.picked.size === MIC.takes.length ? "全不選" : "全選" }}</button><button id="tk-del" class="ghost danger" :disabled="!MIC.picked.size"
        @click="armOr('tk', tkDelete)">{{ armed.tk ? `確定刪除 ${MIC.picked.size} 筆？` : MIC.picked.size ? `刪除選取的 ${MIC.picked.size} 筆` : "刪除選取的錄音" }}</button><button id="tk-cancel" class="ghost" @click="tkSelect(false)">取消</button></span>
    </div>
    <div id="takes" class="takes">
      <p v-if="!MIC.takes.length" class="hint">還沒有錄音。按「錄音」開始唱，唱完按「停止」就會自動評分。</p>
      <div v-for="t in MIC.takes" :key="t.id" class="take" :class="{ sel: S.take && S.take.id === t.id && !MIC.tkOn, picked: MIC.picked.has(t.id) }" role="button" tabindex="0"
        :aria-pressed="MIC.tkOn ? MIC.picked.has(t.id) : undefined"
        @click="takeClick(t)" @keydown.enter.exact.self.prevent="!$event.repeat && takeClick(t)" @keydown.space.exact.self="takeSpace($event, t)">
        <!-- 選取狀態由整列的 aria-pressed 表達：裡面的勾選框只給眼睛看，不另外聚焦、不念（不要按鈕裡包互動元件） -->
        <input v-if="MIC.tkOn" type="checkbox" class="pick" :checked="MIC.picked.has(t.id)" tabindex="-1" aria-hidden="true">
        <div><div class="sub">{{ when(t) }}・KEY {{ t.key > 0 ? "+" : "" }}{{ t.key }}・{{ Math.round(t.speed * 100) }}%・{{ fmt(t.duration || 0, 0) }}</div>
          <div class="sub">{{ sub2(t) }}</div></div>
        <div class="score">{{ t.acc == null ? "—" : Math.round(t.acc * 100) + "%" }}</div>
      </div>
    </div>
    <div id="take-detail" class="detail">
      <template v-if="S.take">
        <template v-if="S.take.acc == null">
          <!-- 評分中、失敗，或沒有偵測到歌聲：都要能刪除或重新評分，不會卡住 -->
          <p class="hint">{{ S.take.status === "scoring" ? "評分中…（如果一直停在這裡，可以按「重新評分」）"
            : S.take.error || "沒有偵測到歌聲：錄音音量太小，或這段沒有唱到。請確認麥克風選對、唱歌時音量表有動。" }}</p>
          <div class="row"><button id="rescore" class="ghost" @click="rescoreTake(S.take.id)">重新評分</button><button id="del-take" class="ghost danger" @click="armOr('del', () => deleteTake(S.take.id))">{{ armed.del ? "確定刪除？" : "刪除這次錄音" }}</button></div>
        </template>
        <template v-else>
          <div v-if="S.take.key_hint && S.take.key_hint.shift" class="key-hint warn"><span>這次錄音大多比 KEY {{ fmtKey(S.take.key) }} {{ S.take.key_hint.shift > 0 ? "高" : "低" }} {{ Math.abs(S.take.key_hint.shift) }} 個半音（已排除八度差，佔 {{ Math.round(S.take.key_hint.share * 100) }}%），建議改成 KEY {{ fmtKey(S.take.key_hint.suggest) }}。</span><button class="primary" id="take-key" @click="takeKey(S.take.key_hint.suggest)">改用 KEY {{ fmtKey(S.take.key_hint.suggest) }}</button></div>
          <div class="hint">命中率是落在原唱 ±50 音分內的比例（換音時早晚 0.1 秒內都算對）。已自動對齊 {{ S.take.offset > 0 ? "+" : "" }}{{ S.take.offset }}s 的錄音延遲{{ S.take.octave ? "，並換算八度" : "" }}。</div>
          <b v-if="worst().length">最需要練的句子</b>
          <div class="wl">
            <div v-for="(l, k) in worst()" :key="k" class="line" role="group" :aria-label="l.text"><button class="ghost" :title="l.text" @click="seek(Math.max(0, l.t - 1))">{{ fmt(l.t, 0) }}　{{ l.text }}</button><button class="ghost" title="反覆播放這一句" @click="loopLine(l.t)">循環</button><span class="num">{{ Math.round(l.acc * 100) }}%・{{ l.mean > 0 ? "+" : "" }}{{ Math.round(l.mean) }}¢</span></div>
          </div>
          <div class="row">
            <button id="share-take" class="primary" @click="openShare(S.take)">匯出／分享這次演唱</button><button id="coach" :disabled="MIC.coachBusy" @click="coach">請 Claude 給練習建議</button><button id="rescore" class="ghost" @click="rescoreTake(S.take.id)">重新評分</button><button id="del-take" class="ghost danger" @click="armOr('del', () => deleteTake(S.take.id))">{{ armed.del ? "確定刪除？" : "刪除這次錄音" }}</button></div>
          <div v-show="MIC.coach" class="coach">{{ MIC.coach }}</div>
        </template>
      </template>
    </div>
  </div>
</template>
