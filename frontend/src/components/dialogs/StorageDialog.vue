<script setup lang="ts">
// 對照 static/index.html 的 #storage-dlg（2.3.0 搬移歌曲庫；疊在設定視窗上面）
import { computed, ref, watch } from "vue";
import { api, toast } from "../../lib/api";
import { DLG } from "../../lib/dialogs";
import { pollJobs } from "../../lib/jobs";
import { bumpLibGen, LIB, loadSongs } from "../../lib/library";
import { gb, loadStorage, STORE } from "../../lib/storage";
import { app } from "../../lib/state";
import { pause } from "../../practice/engine";
import { endTap, flushLyrics } from "../../practice/lyricsPanel";
import { MIC } from "../../practice/mic";
import ModalDialog from "../ModalDialog.vue";
import { useArm } from "../../lib/arm";

const lib = ref(true), models = ref(false), target = ref(""), ready = ref(false);
const adopting = ref(false);   // 送出後到有結果前不能關：伺服器可能已經換了，畫面上還是舊歌曲庫的歌，這時刪歌、改歌會改到新的那份
const { armed, confirm2, reset } = useArm();
watch([target, () => DLG.storage], reset);   // 換了位置或關掉視窗，要重新確認
const canPick = () => !!(window as any).pywebview?.api?.pick_folder;
watch(() => DLG.storage, async on => {
  if (!on) return;
  ready.value = false;
  await loadStorage();
  if (!STORE.loc) { DLG.storage = false; return; }
  ready.value = true;
});
const need = computed(() => {
  const L = STORE.loc;
  if (!L) return "";
  const n = (lib.value ? L.library_size : 0) + (models.value ? L.models_size : 0);
  const t = target.value.trim();
  const dr = (L.drives as any[]).find(d => t.toUpperCase().startsWith(d.path.toUpperCase()));
  return `需要約 ${gb(n)}` + (dr ? `，${dr.path} 剩 ${gb(dr.free)}${dr.free - n < 1e9 ? "（空間不夠）" : ""}` : "");
});
async function pick() {
  try { const p = await (window as any).pywebview.api.pick_folder(target.value || ""); if (p) target.value = p; }
  catch (e) { toast(String(e)); }
}
async function adopt() {
  if (adopting.value) return;
  const path = target.value.trim();
  if (!path) return toast("請選擇已經有歌曲庫的資料夾");
  if (LIB.busy) return toast("歌曲庫正在批次處理，做完再換位置");
  if (MIC.recording) return toast("正在錄音：先按「■ 停止」再換歌曲庫");
  if (MIC.uploading.length) return toast("錄音還在上傳，傳完再換歌曲庫");
  if (MIC.lost.length) return toast("有錄音還沒存到：先按畫面上方的「再傳一次」或「不要了」，再換歌曲庫");
  if (!confirm2("adopt")) return;
  adopting.value = true;
  try {
    endTap();
    if (!(await flushLyrics())) return;   // 排著的歌詞先存回原本的歌曲庫；沒存到（已經提示原因）就先不換
    const [msg, ms] = await api("/api/storage/adopt", { json: { path } })
      .then(r => [`已改用：${r.library}（${r.songs} 首）`, 5000] as const, e => {
        if (e.status < 500) throw e;   // 伺服器拒絕：沒有換
        return [e.message, 12000] as const;   // 斷線或伺服器出錯：可能已經換了，照換了處理，重讀現在用的那一份
      });
    bumpLibGen();
    // 開著的歌是舊歌曲庫的：關掉，不然之後的修改會寫進新歌曲庫裡同 ID 的歌
    if (app.song) { pause(); app.song = null; }
    if (app.view === "practice") app.view = "lib";   // 練唱畫面沒有歌了：回歌曲庫
    toast(msg, ms);
    DLG.storage = false; loadSongs(); loadStorage();
  } catch (e: any) { toast(e.message, 12000); }   // fork：拒絕接用原版歌曲庫的說明很長
  finally { adopting.value = false; }
}
async function go() {
  if (adopting.value) return;
  const t = target.value.trim();
  if (!t) return toast("請選擇或輸入新的位置");
  if (LIB.busy) return toast("歌曲庫正在批次處理，做完再搬移");
  if (!confirm2("go")) return;
  try {
    endTap();
    if (!(await flushLyrics())) return;   // 搬移中不能存歌詞：排著的先存好
    await api("/api/storage/move", { json: { target: t, library: lib.value, models: models.value } });
    DLG.storage = false; DLG.settings = false;
    toast("開始搬移，進度在歌曲庫的處理清單", 4000); pollJobs();
  } catch (e: any) { toast(e.message); }
}
</script>

<template>
  <ModalDialog id="storage-dlg" :open="!!(DLG.storage && ready && STORE.loc)" :data-busy="adopting || null" aria-labelledby="st-title" @close="adopting || (DLG.storage = false)">
      <h1 id="st-title">搬移歌曲庫</h1>
      <p class="hint">空間不夠或換電腦時，把處理好的歌（和可選的模型）搬到別的磁碟。會先<b>複製</b>到新位置並逐一核對，沒問題才改用新位置；舊的那份會留著，你確認新位置正常後再到設定裡刪除。搬移期間處理佇列會暫停、暫時不能練唱，搬完自動恢復。</p>
      <div class="field"><span>要搬的東西</span>
        <label class="row"><input id="st-lib" v-model="lib" type="checkbox"> <span id="st-lib-l">歌曲庫（{{ gb(STORE.loc!.library_size) }}）</span></label>
        <label class="row"><input id="st-models" v-model="models" type="checkbox"> <span id="st-models-l">模型（{{ gb(STORE.loc!.models_size) }}，可選；分離、辨識用的 AI 模型）</span></label></div>
      <div class="field"><span>新的位置</span>
        <div class="row"><input id="st-target" aria-label="新的位置" v-model="target" type="text" placeholder="例如 D:\雷虎練唱台資料" style="flex:1">
          <button v-if="canPick()" id="st-pick" type="button" class="ghost" @click="pick">選擇資料夾…</button></div>
        <div id="st-drives" class="st-drives">
          <button v-for="d in STORE.loc!.drives" :key="d.path" type="button" class="ghost" @click="target = `${d.path}雷虎練唱台資料`">{{ d.path }}（剩 {{ gb(d.free) }}）</button>
        </div>
        <span class="hint">會在這個資料夾裡建立 library（歌曲庫）和 models（模型）兩個資料夾；請選空的資料夾。</span></div>
      <p id="st-need" class="hint">{{ need }}</p>
      <div class="row"><button id="st-go" class="primary" :disabled="adopting" @click="go">{{ armed === "go" ? "確定開始搬移？" : "開始搬移" }}</button>
        <button id="st-adopt" class="ghost" title="換電腦、外接硬碟：選一個已經有歌曲庫的資料夾（例如從舊電腦整個複製過來的），直接改用它，不複製檔案" @click="adopt">{{ adopting ? "切換中…" : armed === "adopt" ? "確定改用這個資料夾？" : "改用這裡現有的歌曲庫" }}</button>
        <span class="spacer"></span><button id="st-close" class="ghost" :disabled="adopting" @click="DLG.storage = false">取消</button></div>
  </ModalDialog>
</template>
