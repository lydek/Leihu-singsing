<script setup lang="ts">
// 對照 static/index.html 的 #jobs-bar、#jobs-paused、#jobs 與 app.js 的 pollJobs、syncPauseBar
import { computed, onBeforeUpdate, onUpdated, ref } from "vue";
import { store } from "../lib/store";
import { JOBS, moveJob, songTitle, stopJob, togglePauseAll, topJob, visibleJobs, type Job } from "../lib/jobs";

const st = computed(() => JOBS.st);
const proc = computed(() => (st.value?.jobs as Job[] || []).filter(j => j.kind === "process" && (j.status === "queued" || j.status === "running")));
const running = computed(() => proc.value.filter(j => j.status === "running").length);
// 2.3.7（上游 96eea6f）：排隊的歌平常收起來，按「展開排隊清單」才列出
const open = ref<boolean>(store.get("jobsOpen", false));
const queued = computed<number>(() => Math.max(st.value?.queued_total || 0, proc.value.length - running.value));   // 清單只有前 30 首，總數看 queued_total
// fork（第 7 批）：顯示卡處理程式開不起來、暫時改用 CPU；沒有處理中的歌也看得到，這時不顯示「全部暫停」
const fb = computed(() => st.value?.gpu_fallback || null);
const showBar = computed(() => proc.value.length > 0 || (!!fb.value && !JOBS.pausedNow));
const sum = computed(() => [proc.value.length ? `處理中 ${running.value} 首、排隊 ${queued.value} 首` : "", fb.value ? "顯示卡處理程式無法啟動，暫時改用 CPU" : ""].filter(Boolean).join("；"));
function toggleQueue() { open.value = !open.value; store.set("jobsOpen", open.value); }
const jobs = computed(() => visibleJobs().filter(j => j.status !== "queued" || open.value));
const pct = (p: number) => Math.round(p * 100) + "%";
// fork（F4 審查）：排隊順序變了，Vue 搬動的那列裡有焦點時焦點會掉回 body（鍵盤按 ▲▼⤒ 後要從頭 Tab），搬完放回去
const box = ref<HTMLElement>();
let focused: HTMLElement | null = null, rowAt = 0, follow = false;
const inBox = (el: Element) => el.getBoundingClientRect().top - box.value!.getBoundingClientRect().top;
const rowOf = (el: HTMLElement) => el.closest<HTMLElement>(".job")!;
onBeforeUpdate(() => {
  const a = document.activeElement;
  focused = a instanceof HTMLElement && a !== box.value && box.value?.contains(a) ? a : null;   // 清單自己會捲動，焦點可能就在清單上：不屬於任何一列
  if (!focused) return;
  const at = inBox(focused);
  rowAt = inBox(rowOf(focused));
  // 按鈕原本整顆看得到才跟（看不到＝使用者自己捲開了，不搶；1px：捲動位置會取整數）。滑鼠按 ⤒ 不跟，才能接著移下面幾首
  follow = at >= -1 && at + focused.offsetHeight <= box.value!.clientHeight + 1 && (!focused.classList.contains("job-top") || focused.matches(":focus-visible"));
});
onUpdated(() => {
  if (focused?.isConnected && box.value?.contains(focused)) {
    if (focused !== document.activeElement) focused.focus({ preventScroll: true });
    // 清單自己會捲動：那一列移動後超出範圍就跟過去，整列露出來。沒移動的更新（進度）不捲
    const row = rowOf(focused), at = inBox(row), h = row.offsetHeight, view = box.value.clientHeight;
    if (follow && Math.abs(at - rowAt) > 1) {
      if (at < 0) box.value.scrollTop += at;
      else if (at + h > view) box.value.scrollTop += at + h - view;
    }
  }
  focused = null;
});
const name = (j: Job) => (j.label === "compact" ? "整理歌曲檔案" : j.kind === "storage" ? "搬移歌曲庫" : songTitle(j.song));
const label = (j: Job) => `${j.status === "queued" && j.order != null ? `#${j.order + 1} ` : ""}${name(j)}：${j.status === "queued" ? "排隊中" : j.step}`;

// 高品質模型在背景下載時，顯示下載進度（主唱／合音模型、人聲／伴奏模型）
const mb = (v: number) => Math.round(v / 1e6);
const downloads = computed(() => ([[st.value?.hq, "高品質主唱分離模型"], [st.value?.hqv, "高品質人聲分離模型"]] as [any, string][])
  .filter(([dl]) => dl && (dl.state === "downloading" || dl.state === "error"))
  .map(([dl, name]) => ({
    name, error: dl.state === "error" ? dl.error : "", p: dl.total ? dl.got / dl.total : 0,
    label: dl.state === "error" ? `${name}下載失敗，下次處理歌曲時會再試` : `背景下載${name} ${mb(dl.got)} / ${mb(dl.total)} MB（下載好之前先用現有的模型）`,
  })));
</script>

<template>
  <!-- fork（2.4.0 審查）：暫停時也留著，才能展開、整理排隊清單；「全部暫停」在暫停中改用下面的「繼續處理」 -->
  <div v-if="showBar" id="jobs-bar" class="row jobs-bar">
    <span id="jobs-sum" class="hint" :title="fb ? `原因：${fb.why}` : ''">{{ sum }}</span>
    <button v-show="queued" id="jobs-toggle" class="ghost" :aria-expanded="open" @click="toggleQueue">{{ open ? "收起排隊清單 ▴" : `展開排隊清單（${queued} 首）▾` }}</button><span class="spacer"></span>
    <button v-if="proc.length && !JOBS.pausedNow" id="jobs-pause" class="ghost" title="處理中的那首在下一個進度點停下、讓出顯示卡；錄音評分、KEY 轉換照常（Ctrl+Alt+P）" @click="togglePauseAll(true)">全部暫停</button>
  </div>
  <div v-if="JOBS.pausedNow" id="jobs-paused" class="yt-pause" role="status">
    <div><b>處理已全部暫停。</b>
      <span class="hint">排隊中的歌會等你按「繼續處理」才開始；暫停時做到一半的那首會從頭重做。重開程式後仍維持暫停。錄音評分、KEY 轉換不受影響。</span></div>
    <button id="jobs-resume" @click="togglePauseAll(false)">繼續處理</button>
  </div>
  <div id="jobs" ref="box" class="jobs">
    <div v-for="j in jobs" :key="j.id" class="job" :class="{ error: j.status === 'error' }">
      <span class="lbl">{{ label(j) }}</span><span class="num">{{ j.status === "error" ? "" : pct(j.progress) }}</span>
      <span class="acts">
        <button v-if="j.status === 'error'" class="ghost job-x" title="關閉這則訊息" :aria-label="`關閉「${name(j)}」的訊息`" @click="JOBS.hidden.add(j.id)">✕</button>
        <template v-else>
          <template v-if="j.status === 'queued'">
            <button class="ghost job-top" title="移到最前面，下一首就處理" :aria-label="`把「${name(j)}」移到最前面`" @click="topJob(j.id)">⤒</button>
            <button class="ghost job-mv" title="往前移" :aria-label="`把「${name(j)}」往前移`" @click="moveJob(j.id, -1)">▲</button>
            <button class="ghost job-mv" title="往後移" :aria-label="`把「${name(j)}」往後移`" @click="moveJob(j.id, 1)">▼</button>
          </template>
          <button class="ghost job-stop" title="停止處理這首歌；已經完成的步驟會保留"
            :disabled="JOBS.stopping.has(j.id) || /停止中/.test(j.step || '')" :aria-label="`${j.status === 'queued' ? '取消' : '停止'}「${name(j)}」`" @click="stopJob(j)">{{ j.status === "queued" ? "取消" : "停止" }}</button>
        </template>
      </span>
      <div class="meter"><i :style="{ width: pct(j.progress) }"></i></div>
      <div v-if="j.error" class="err">{{ j.error }}</div>
    </div>
    <!-- 排隊很多首時只列出前 30 首 -->
    <div v-if="st && st.queued_total > 30 && open" class="job hint">……還有 {{ st.queued_total - 30 }} 首排隊中（共 {{ st.queued_total }} 首）</div>
    <div v-for="d in downloads" :key="d.name" class="job" :class="{ error: d.error }">
      <span class="lbl">{{ d.label }}</span><span class="num">{{ pct(d.p) }}</span><span></span>
      <div class="meter"><i :style="{ width: pct(d.p) }"></i></div><div class="err">{{ d.error }}</div>
    </div>
  </div>
</template>
