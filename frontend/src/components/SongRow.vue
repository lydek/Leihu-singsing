<script setup lang="ts">
// 對照 static/app.js renderSongs() 裡每一首歌的那一列
import { computed, ref } from "vue";
import { api, toast } from "../lib/api";
import { pollJobs } from "../lib/jobs";
import { LIB, loadSongs, openSong, prioritize, repitch, reprocessMax, setVocalMode } from "../lib/library";
import { app, type Song } from "../lib/state";
import { fmt, keyText } from "../lib/util";

const props = defineProps<{ s: Song }>();
const emit = defineEmits<{ edit: [Song] }>();
const st = computed(() => props.s.steps || {});
const snip = computed(() => (LIB.q && LIB.snip[props.s.id]) || "");
const similar = computed(() => !!LIB.q && !(LIB.hits ? LIB.hits.has(props.s.id) : true));
const hqUpgrade = computed(() => st.value.separate && props.s.separation === "uvr" && app.hq?.state === "ready"
  && (props.s.karaoke || "") !== app.hqModel);
const lyricsWeak = computed(() => props.s.lyrics_unreliable && !["online", "import", "manual", "claude", "aligned"].includes(props.s.lyrics_source));

async function run(fn: () => Promise<unknown>) {
  try { await fn(); } catch (e: any) { toast(e.message); }
}
const setCategory = (v: string) => run(async () => {
  await api(`/api/songs/${props.s.id}`, { method: "PATCH", json: { category: v || null } });
  props.s.category = v || null;
});
const hqsep = () => run(async () => {
  await api(`/api/songs/${props.s.id}/process`, { json: { steps: ["separate", "pitch"] } }); toast("已加入處理佇列"); pollJobs();
});
const redl = () => run(async () => {
  await api(`/api/songs/${props.s.id}/redownload`, { method: "POST", json: {} }); toast("已重新加入下載佇列"); loadSongs(); pollJobs();
});
const fine = () => run(async () => {
  await api(`/api/songs/${props.s.id}/fine`, { method: "POST", json: {} }); toast("已排入精細處理（排在佇列最後）"); loadSongs(); pollJobs();
});
function redo(e: Event) {
  const sel = e.target as HTMLSelectElement, v = sel.value;
  sel.value = "";
  if (!v) return;
  if (v === "prio") return prioritize(props.s.id);
  run(async () => {
    if (v === "max") await reprocessMax(props.s.id);
    else if (v === "group" || v === "solo") await setVocalMode(props.s.id, v === "group");
    else { await api(`/api/songs/${props.s.id}/process`, { json: { steps: v.split(",") } }); toast("已加入處理佇列"); }
    pollJobs();
  });
}
// 2.4.0（上游 96eea6f、9b4d245）：刪除要按兩次，3 秒內再按一次才刪
// fork：第一次按改按鈕文字（同刪除分類），寫出錄音也會一起刪；只跳 toast 容易沒看到
const armed = ref(false);
let armT: number | undefined;
async function del() {
  if (!armed.value) {
    armed.value = true; armT = window.setTimeout(() => (armed.value = false), 3000);
    return;
  }
  clearTimeout(armT); armed.value = false;
  try {
    await api(`/api/songs/${props.s.id}`, { method: "DELETE" });
    if (app.song?.id === props.s.id) app.song = null;
    toast(`已刪除「${props.s.title}」`, 2500);
    loadSongs();
  } catch (e: any) { toast(e.message); }
}
// 2.4.0：舊說明裡的選單名稱改成現在的位置
const dismissNote = (text: string) => run(async () => {
  await api(`/api/songs/${props.s.id}/notes/dismiss`, { json: { texts: [text] } });
  props.s.notes = (props.s.notes || []).filter((x: string) => x !== text);
});
const noteText = (n: string) => n.replace(/(歌曲庫)?「(重新處理|更多…) → 只重新辨識歌詞」/g, "練唱畫面歌詞面板的「重新辨識歌詞」")
  // 2.4.0 起「用最高品質人聲分離重新辨識」「合唱模式」按鈕已藏起來；舊版寫進歌曲資料的說明還是舊名稱，改成上游 401d932 的說法
  .replace("「用最高品質人聲分離重新辨識」", "「重新分離… → 高品質分離」").replace("可以開「合唱模式」", "可以選「合唱歌分離」");
</script>

<template>
  <div class="song" :class="{ similar }">
    <div>
      <div class="t" :title="s.yt_title && s.yt_title !== s.title ? `YouTube 標題：${s.yt_title}` : undefined">{{ s.title }}</div>
      <div class="sub" :hidden="!s.artist && !s.key">{{ s.artist }}<span v-if="s.key" class="k">KEY {{ keyText(s.key) }}</span></div>
      <div v-if="snip" class="lyr-snip">歌詞：「{{ snip }}」</div>
      <div class="m">
        <span v-if="s.duration" class="num">{{ fmt(s.duration, 0) }}</span>
        <span v-if="st.separate" class="chip" :class="s.separation === 'uvr' ? 'ok' : 'warn'">{{ s.separation === "uvr" ? "AI 分軌" : "聲像分軌" }}</span>
        <span v-if="s.acapella" class="chip acap">清唱</span>
        <button v-if="['failed', 'cancelled', 'paused'].includes(s.dl_state)" class="chip warn chip-btn" title="重新排隊從 YouTube 下載" @click="redl">重新下載</button>
        <span class="chip" :class="{ ok: st.pitch }">{{ st.pitch ? "旋律" : "旋律未完成" }}</span>
        <button v-if="hqUpgrade" class="chip warn chip-btn" title="用高品質模型重新分離主唱與合音，並重新分析旋律（歌詞不變）" @click="hqsep">用高品質重新分軌</button>
        <span v-if="s.fine_queued" class="chip" title="用最精細的方式重新分主唱與合音，排在佇列最後">精細處理排隊中</span>
        <button v-else-if="s.fine_suggest && !s.fine_done && st.separate" class="chip warn chip-btn"
          :title="`這首合音比較多（合音約是主唱的 ${Math.round((s.harmony || 0) * 100)}%），用最精細的方式重新分主唱與合音，旋律會更準（歌詞不變）`" @click="fine">建議精細處理</button>
        <span v-else-if="s.fine_done" class="chip ok" title="已用最精細的方式分離主唱與合音">精細處理</span>
        <button v-if="st.pitch && !(s.pitch_algo >= 2)" class="chip warn chip-btn" title="用 1.4.2 改良的方式重新分析旋律（約 1 分鐘，不影響歌詞與錄音）" @click="repitch(s.id)">更新旋律分析</button>
        <span v-if="lyricsWeak" class="chip warn" title="自動辨識不夠準確，已先留白">建議找線上歌詞</span>
        <span v-else class="chip" :class="{ ok: st.lyrics }">{{ st.lyrics ? "歌詞" : "無歌詞" }}</span>
        <span v-if="s.lyrics_pending" class="chip warn">有線上歌詞可選</span>
        <span v-if="s.lyrics_flag" class="chip warn" title="直播中標記的：歌詞不準，待處理">⚑ 歌詞待修</span>
        <span v-if="s.lyrics_recheck" class="chip warn"
          :title="`重新分離後，目前歌詞和歌聲的位置對不太上（吻合度 ${Math.round((s.lyrics_recheck.fit || 0) * 100)}%）。重新搜尋線上歌詞或重新貼上後，這個提醒會自動消失`">⚑ 建議重新匯入歌詞</span>
        <span v-if="s.takes">{{ s.takes }} 次錄音</span>
        <span v-if="s.best != null">最佳 <b class="num">{{ Math.round(s.best * 100) }}%</b></span>
      </div>
    </div>
    <div class="acts">
      <button v-if="!st.pitch" title="把這首排到處理佇列最前面，下一首就處理它" @click="prioritize(s.id)">優先處理</button>
      <button class="primary" :disabled="!st.pitch" @click="openSong(s.id).catch(e => toast(e.message))">練唱</button>
      <select class="catsel" aria-label="分類" :hidden="!LIB.cats.length" :value="s.category || ''"
        @change="setCategory(($event.target as HTMLSelectElement).value)">
        <option value="">未分類</option>
        <option v-for="c in LIB.cats" :key="c" :value="c">{{ c }}</option>
      </select>
      <button @click="emit('edit', s)">編輯資訊</button>
      <select data-a="redo" aria-label="重新分離" @change="redo">
        <option value="">重新分離…</option>
        <option value="max">高品質分離</option>
        <option v-if="s.vocal_mode === 'all'" value="solo">改回一般歌（只用主唱分析）</option>
        <option v-else value="group">合唱歌分離（多人輪流唱）</option>
      </select>
      <button class="ghost danger" @click="del">{{ armed ? (s.takes ? `確定刪除？含 ${s.takes} 筆錄音` : "確定刪除？") : "刪除" }}</button>
    </div>
    <!-- 2.4.1（上游 2b390f3）：說明可以按 ✕ 收掉；「已自動…」只是說明做了什麼，用灰字 -->
    <div v-for="(n, i) in s.notes || []" :key="i" class="note" :class="{ info: /^已自動|已自動改用合唱模式/.test(n) }">
      <span>{{ noteText(n) }}</span><button type="button" class="note-x" aria-label="關閉這則說明" title="關閉這則說明" @click="dismissNote(n)">✕</button></div>
  </div>
</template>
