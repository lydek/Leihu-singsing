<script setup lang="ts">
// 對照 static/app.js renderSongs() 裡每一首歌的那一列
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { api, toast } from "../lib/api";
import { pollJobs } from "../lib/jobs";
import { DLG } from "../lib/dialogs";
import { deleteSong, LIB, loadSongs, openSong, prioritize, repitch } from "../lib/library";
import { popToggle } from "../lib/pops";
import { app, pitchOutdated, type Song } from "../lib/state";
import { fmt, keyText } from "../lib/util";
import { unsentTakes } from "../practice/mic";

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
  await api(`/api/songs/${props.s.id}/fine`, { method: "POST", json: {} }); toast("已排入精細分離（排在佇列最後）"); loadSongs(); pollJobs();
});
// 2.4.0（上游 96eea6f、9b4d245）：刪除要按兩次，3 秒內再按一次才刪
// fork：第一次按改按鈕文字（同刪除分類），寫出錄音也會一起刪；只跳 toast 容易沒看到
const armed = ref(false);
const takes = computed(() => (props.s.takes || 0) + unsentTakes(props.s.id));   // 還沒存到的也會一起不見
let armT: number | undefined;
async function del() {
  if (!armed.value) {
    armed.value = true; armT = window.setTimeout(() => (armed.value = false), 3000);
    return;
  }
  clearTimeout(armT); armed.value = false;
  try {
    await deleteSong(props.s.id);
    if (app.song?.id === props.s.id) app.song = null;
    toast(`已刪除「${props.s.title}」`, 2500);
    loadSongs();
  } catch (e: any) { toast(e.message); }
}
// fork：要處理的提醒集中成一個「待處理」；只有一項時直接顯示那一項
type Todo = { text: string; tip?: string; act?: () => unknown };
const todos = computed(() => {
  const s = props.s, t: Todo[] = [];
  if (["failed", "cancelled", "paused"].includes(s.dl_state)) t.push({ text: "重新下載", tip: "重新排隊從 YouTube 下載", act: redl });
  if (hqUpgrade.value) t.push({ text: "升級高品質分離", tip: "用高品質模型重新分離主唱與合音，並重新分析旋律（歌詞不變）", act: hqsep });
  if (!s.fine_queued && s.fine_suggest && !s.fine_done && st.value.separate) t.push({ text: "建議精細分離",
    tip: `這首合音比較多（合音約是主唱的 ${Math.round((s.harmony || 0) * 100)}%），用最精細的方式重新分離主唱與合音，旋律會更準（歌詞不變）`, act: fine });
  if (st.value.pitch && pitchOutdated(s.pitch_algo)) t.push({ text: "更新旋律分析", tip: "用目前的分析方式重新分析旋律（不影響歌詞與錄音）", act: () => repitch(s.id) });
  if (lyricsWeak.value) t.push({ text: "建議找線上歌詞", tip: "自動辨識不夠準確，已先留白" });
  if (s.lyrics_pending) t.push({ text: "有線上歌詞可選" });
  if (s.lyrics_flag) t.push({ text: "⚑ 歌詞待修", tip: "直播中標記的：歌詞不準，待處理" });
  if (s.lyrics_recheck) t.push({ text: "⚑ 建議重新匯入歌詞",
    tip: `重新分離後，目前歌詞和歌聲的位置對不太上（吻合度 ${Math.round((s.lyrics_recheck.fit || 0) * 100)}%）。重新搜尋線上歌詞或重新貼上後，這個提醒會自動消失` });
  return t;
});
const todoPop = ref<HTMLElement>(), morePop = ref<HTMLElement>();
const moreBtn = ref<HTMLElement>();
// 處理完「待處理」可能變成單一提醒、按鈕跟著換掉，焦點給一定在的「⋯」
const doTodo = (x: Todo) => { todoPop.value?.hidePopover(); moreBtn.value?.focus(); x.act?.(); };
// 選單跟著關掉，先把焦點給「⋯」，對話框關掉後才回得來
const fromMore = (fn: () => void) => { morePop.value?.hidePopover(); moreBtn.value?.focus(); fn(); };
// 這一列被拿掉（刪除、改名後不在搜尋結果）時焦點在列裡，交給搜尋框，不掉到頁面上
const rowEl = ref<HTMLElement>();
onBeforeUnmount(() => { clearTimeout(armT); if (rowEl.value?.contains(document.activeElement)) document.getElementById("lib-q")?.focus(); });
// 背景處理完提醒剩不到兩項時，「待處理」會被換掉：焦點在裡面就先給「⋯」，選單也收起來
const todoWrap = ref<HTMLElement>();
watch(() => todos.value.length < 2, few => {
  if (!few) return;
  if (todoWrap.value?.contains(document.activeElement)) moreBtn.value?.focus();
  todoPop.value?.hidePopover();
});
// 選單開關就取消「確定刪除？」，再打開不會一按就刪（很快關了又開時瀏覽器只發一次 newState 為 open 的 toggle）
const moreToggle = (e: Event) => { popToggle(e); clearTimeout(armT); armed.value = false; };
// 用 Tab 離開選單就收起來，不留一個開著的選單
const leave = (pop: HTMLElement | undefined, e: FocusEvent) => {
  if (!(e.currentTarget as Element).contains(e.relatedTarget as Node | null)) pop?.hidePopover();
};
// 2.4.0：舊說明裡的選單名稱改成現在的位置
const dismissNote = (text: string) => run(async () => {
  await api(`/api/songs/${props.s.id}/notes/dismiss`, { json: { texts: [text] } });
  props.s.notes = (props.s.notes || []).filter((x: string) => x !== text);
});
const noteText = (n: string) => n.replace(/(歌曲庫)?「(重新處理|更多…) → 只重新辨識歌詞」/g, "練唱畫面歌詞面板的「重新辨識歌詞」")
  // 2.4.0 起「用最高品質人聲分離重新辨識」「合唱模式」按鈕已藏起來；舊版寫進歌曲資料的說明還是舊名稱：高品質分離照上游 401d932 的說法，合唱模式用 fork 的名稱（上游叫「合唱歌分離」）
  .replace("「用最高品質人聲分離重新辨識」", "「重新分離… → 高品質分離」").replace(/可以(開「合唱模式」|選「合唱歌分離」)/, "可以選「合唱模式」")
  .replace("（高品質模式需要", "（高品質人聲分離模型需要");
</script>

<template>
  <!-- 一首歌一個 tbody：說明文字在自己的列，跟著這首歌 -->
  <tbody ref="rowEl" class="song" :class="{ similar }"><tr>
    <!-- 相近的歌不在搜尋結果裡，不能勾（批次只處理搜尋結果）；留空位對齊 -->
    <td v-if="LIB.pick" class="c-pick"><input v-if="!similar" type="checkbox" class="pick" :checked="LIB.pick.has(s.id)" :aria-label="`選取「${s.title}」`"
      @change="LIB.pick.has(s.id) ? LIB.pick.delete(s.id) : LIB.pick.add(s.id)"></td>
    <td class="c-song">
      <div class="t" :title="s.yt_title && s.yt_title !== s.title ? `YouTube 標題：${s.yt_title}` : undefined">{{ s.title }}</div>
      <div class="sub" :hidden="!s.artist && !s.key">{{ s.artist }}<span v-if="s.key" class="k">KEY {{ keyText(s.key) }}</span></div>
      <div v-if="snip" class="lyr-snip">歌詞：「{{ snip }}」</div>
    </td>
    <td class="c-len num">{{ s.duration ? fmt(s.duration, 0) : "" }}</td>
    <td>
      <div class="m">
        <span v-if="st.separate" class="chip" :class="s.separation === 'uvr' ? 'ok' : 'warn'">{{ s.separation === "uvr" ? "AI 分軌" : "聲像分軌" }}</span>
        <span v-if="s.acapella" class="chip acap">清唱</span>
        <span v-if="s.fine_queued" class="chip" title="用最精細的方式重新分離主唱與合音，排在佇列最後">精細分離排隊中</span>
        <span v-else-if="s.fine_done" class="chip ok" title="已用最精細的方式分離主唱與合音">精細分離</span>
        <span class="chip" :class="{ ok: st.pitch }">{{ st.pitch ? "旋律" : "旋律未完成" }}</span>
        <span v-if="!lyricsWeak" class="chip" :class="{ ok: st.lyrics }">{{ st.lyrics ? "歌詞" : "無歌詞" }}</span>
        <template v-if="todos.length === 1">
          <button v-if="todos[0].act" class="chip warn chip-btn" :title="todos[0].tip" @click="todos[0].act">{{ todos[0].text }}</button>
          <span v-else class="chip warn" :title="todos[0].tip">{{ todos[0].text }}</span>
        </template>
        <span v-else-if="todos.length" ref="todoWrap" class="pop-wrap" @focusout="leave(todoPop, $event)">
          <button :id="`todo-btn-${s.id}`" type="button" class="chip warn chip-btn" :popovertarget="`todo-pop-${s.id}`"
            aria-expanded="false">待處理 {{ todos.length }} <span aria-hidden="true">▾</span></button>
          <div :id="`todo-pop-${s.id}`" ref="todoPop" popover="auto" class="pop menu down todo-pop" @toggle="popToggle">
            <template v-for="x in todos" :key="x.text">
              <button v-if="x.act" type="button" @click="doTodo(x)">{{ x.text }}<small v-if="x.tip">{{ x.tip }}</small></button>
              <div v-else class="todo-note">{{ x.text }}<small v-if="x.tip">{{ x.tip }}</small></div>
            </template>
          </div>
        </span>
        <span v-if="s.takes">{{ s.takes }} 次錄音</span>
        <span v-if="s.best != null">最佳 <b class="num">{{ Math.round(s.best * 100) }}%</b></span>
      </div>
    </td>
    <td class="c-acts"><div class="acts">
      <button v-if="!st.pitch" title="把這首排到處理佇列最前面，下一首就處理它" @click="prioritize(s.id)">優先處理</button>
      <button class="primary" :disabled="!st.pitch" @click="openSong(s.id).catch(e => toast(e.message))">練唱</button>
      <select class="catsel" aria-label="分類" :hidden="!LIB.cats.length" :value="s.category || ''"
        @change="setCategory(($event.target as HTMLSelectElement).value)">
        <option value="">未分類</option>
        <option v-for="c in LIB.cats" :key="c" :value="c">{{ c }}</option>
      </select>
      <!-- fork：編輯資訊、重新分離…、刪除收進「⋯」；重新分離跟練唱畫面「⋯ › 重新分離…」開同一個對話框 -->
      <span class="pop-wrap" @focusout="leave(morePop, $event)">
        <button :id="`row-more-${s.id}`" ref="moreBtn" type="button" :popovertarget="`row-pop-${s.id}`" aria-expanded="false"
          :aria-label="`「${s.title}」的更多操作`" title="更多操作">⋯</button>
        <div :id="`row-pop-${s.id}`" ref="morePop" popover="auto" class="pop menu down" @toggle="moreToggle">
          <button type="button" @click="fromMore(() => emit('edit', s))">編輯資訊</button>
          <button type="button" data-a="redo" @click="fromMore(() => (DLG.rp = s))">重新分離…</button>
          <button type="button" class="danger" @click="del">{{ armed ? (takes ? `確定刪除？含 ${takes} 筆錄音` : "確定刪除？") : "刪除" }}</button>
        </div>
      </span>
    </div></td></tr>
    <!-- 2.4.1（上游 2b390f3）：說明可以按 ✕ 收掉；「已自動…」只是說明做了什麼，用灰字 -->
    <tr v-for="(n, i) in s.notes || []" :key="i"><td class="c-note" :colspan="LIB.pick ? 5 : 4"><div class="note" :class="{ info: /^已自動|已自動改用合唱模式/.test(n) }">
      <span>{{ noteText(n) }}</span><button type="button" class="note-x" :aria-label="`關閉「${s.title}」的說明`" title="關閉這則說明" @click="dismissNote(n)">✕</button></div></td></tr>
  </tbody>
</template>
