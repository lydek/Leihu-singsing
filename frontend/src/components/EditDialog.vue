<script setup lang="ts">
// 對照 static/index.html 的 #edit-dlg 與 app.js 的 openEdit：曲名、歌手、預設 KEY
import { nextTick, ref, watch } from "vue";
import { api, toast } from "../lib/api";
import { pollJobs } from "../lib/jobs";
import { loadSongs } from "../lib/library";
import type { Song } from "../lib/state";
import { keyText } from "../lib/util";

const song = defineModel<Song | null>({ required: true });
const title = ref(""), artist = ref(""), key = ref(0);
const titleEl = ref<HTMLInputElement>();
const KEYS = Array.from({ length: 13 }, (_, i) => 6 - i);

// 關掉後焦點還給原本的按鈕（歌曲庫每首歌的「⋯」），按鈕不在了就給搜尋框
let back: HTMLElement | null = null;
const focusBack = () => { if (back?.isConnected && back.offsetParent) back.focus(); else document.getElementById("lib-q")?.focus(); };
watch(song, async (s, old) => {
  if (!s) { if (old) focusBack(); return; }
  if (!old) back = document.activeElement as HTMLElement | null;
  title.value = s.title || ""; artist.value = s.artist || ""; key.value = s.key || 0;
  await nextTick();
  titleEl.value?.focus();
});

async function save() {
  const s = song.value;
  if (!s) return;
  const t = title.value.trim(), a = artist.value.trim(), k = key.value;
  if (!t) return toast("曲名不能是空的");
  const body: Record<string, unknown> = {};
  if (t !== s.title) body.title = t;
  if (a !== (s.artist || "")) body.artist = a;
  if (k !== (s.key || 0)) body.key = k;
  try {
    if (Object.keys(body).length) await api(`/api/songs/${s.id}`, { method: "PATCH", json: body });
    song.value = null;
    if (body.key !== undefined && k) toast(`預設 KEY 改成 ${keyText(k)}，正在準備移調版本`, 2500);
    loadSongs(); pollJobs();
  } catch (e: any) { toast(e.message); }
}
</script>

<template>
  <div id="edit-dlg" class="modal" v-if="song">
    <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="edit-title">
      <h1 id="edit-title">編輯歌曲資訊</h1>
      <label class="field"><span>曲名</span><input ref="titleEl" id="ed-title" v-model="title" type="text" maxlength="120"></label>
      <label class="field"><span>歌手</span><input id="ed-artist" v-model="artist" type="text" maxlength="80"></label>
      <label class="field"><span>預設 KEY（打開這首歌時自動切到這個 KEY，並先做好移調版本）</span>
        <select id="ed-key" v-model.number="key">
          <option v-for="k in KEYS" :key="k" :value="k">{{ k ? keyText(k) : "0（原調）" }}</option>
        </select></label>
      <p id="ed-yt" class="hint">{{ song.yt_title ? `YouTube 標題：${song.yt_title}` : "" }}</p>
      <div class="row">
        <button id="ed-save" class="primary" @click="save">儲存</button>
        <button id="ed-close" class="ghost" @click="song = null">取消</button>
      </div>
    </div>
  </div>
</template>
