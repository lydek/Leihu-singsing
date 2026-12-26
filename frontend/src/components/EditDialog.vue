<script setup lang="ts">
// 對照 static/index.html 的 #edit-dlg 與 app.js 的 openEdit：曲名、歌手、預設 KEY；C27 加分類、按 Enter 儲存
import { nextTick, ref, watch } from "vue";
import { api, toast } from "../lib/api";
import { pollJobs } from "../lib/jobs";
import { LIB, loadSongs } from "../lib/library";
import { app, type Song } from "../lib/state";
import { keyText } from "../lib/util";
import ModalDialog from "./ModalDialog.vue";

const song = defineModel<Song | null>({ required: true });
const title = ref(""), artist = ref(""), key = ref(0), cat = ref("");
const titleEl = ref<HTMLInputElement>();
let saving = false;   // 連按 Enter／儲存不要送兩次
const KEYS = Array.from({ length: 13 }, (_, i) => 6 - i);

// 關掉後焦點由瀏覽器還給原本的按鈕（歌曲庫每首歌的「⋯」），按鈕不在了 ModalDialog 給搜尋框
watch(song, async s => {
  if (!s) return;
  title.value = s.title || ""; artist.value = s.artist || ""; key.value = s.key || 0; cat.value = s.category || "";
  await nextTick();
  titleEl.value?.focus();
});

async function save() {
  const s = song.value;
  if (!s || saving) return;
  const t = title.value.trim(), a = artist.value.trim(), k = key.value;
  if (!t) return toast("曲名不能是空的");
  const body: Record<string, unknown> = {};
  if (t !== s.title) body.title = t;
  if (a !== (s.artist || "")) body.artist = a;
  if (k !== (s.key || 0)) body.key = k;
  if (cat.value !== (s.category || "")) body.category = cat.value;   // ""＝未分類
  saving = true;
  try {
    if (Object.keys(body).length) await api(`/api/songs/${s.id}`, { method: "PATCH", json: body });
    if (app.song?.id === s.id) Object.assign(app.song, body);   // 練唱中的這首是另外抓的物件，loadSongs 不會改到
    if (song.value === s) song.value = null;   // 等回應時已經改開別首：不要關掉那首的編輯
    if (body.key !== undefined && k) toast(`預設 KEY 改成 ${keyText(k)}，正在準備移調版本`, 2500);
    loadSongs(); pollJobs();
  } catch (e: any) { toast(e.message); }
  finally { saving = false; }
}
</script>

<template>
  <ModalDialog id="edit-dlg" :open="!!song" fallback-focus="#lib-q" aria-labelledby="edit-title" @close="song = null">
    <form @submit.prevent="save">
      <h1 id="edit-title">編輯歌曲資訊</h1>
      <label class="field"><span>曲名</span><input ref="titleEl" id="ed-title" v-model="title" type="text" maxlength="120"></label>
      <label class="field"><span>歌手</span><input id="ed-artist" v-model="artist" type="text" maxlength="80"></label>
      <label class="field"><span>預設 KEY（打開這首歌時自動切到這個 KEY，並先做好移調版本）</span>
        <select id="ed-key" v-model.number="key">
          <option v-for="k in KEYS" :key="k" :value="k">{{ k ? keyText(k) : "0（原調）" }}</option>
        </select></label>
      <label v-if="LIB.cats.length" class="field"><span>分類</span>
        <select id="ed-cat" v-model="cat">
          <option value="">未分類</option>
          <option v-for="c in LIB.cats" :key="c" :value="c">{{ c }}</option>
        </select></label>
      <p id="ed-yt" class="hint">{{ song?.yt_title ? `YouTube 標題：${song.yt_title}` : "" }}</p>
      <div class="row">
        <button id="ed-save" type="submit" class="primary">儲存</button>
        <span class="spacer"></span>
        <button id="ed-close" type="button" class="ghost" @click="song = null">取消</button>
      </div>
    </form>
  </ModalDialog>
</template>
