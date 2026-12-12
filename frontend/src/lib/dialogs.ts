// 對話框的開關（對應原版各個 .modal 的 hidden）
import { reactive } from "vue";
import type { Song } from "./state";

// setUsage：設定視窗直接開在 Claude 分頁、捲到用量（按 Claude 用量 chip 時）
export const DLG = reactive({ sheet: false, overlay: false, setlist: false, export: false, batch: false, share: false, settings: false, storage: false, setUsage: false, keys: false,
  edit: null as Song | null,   // 編輯中的歌（原版 #edit-dlg 在 body 層，不放在 #view-lib 裡：直播模式的 CSS 會把它藏起來）
  rp: null as Song | null });   // 2.4.0：重新分離…（#rp-dlg）的對象

// fork（F15）：對話框按 Esc 關閉：按最上層那個對話框自己的「關閉／取消」，收尾和按按鈕一樣。
// 最上層看 DOM 順序（App.vue 裡會疊在別的對話框上面的放後面，像 StorageDialog 在 SettingsDialog 之後）；v-show 藏起來的沒有外框
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || e.defaultPrevented || e.isComposing) return;   // isComposing：輸入法組字中按 Esc 是取消組字
  const top = [...document.querySelectorAll<HTMLElement>(".modal")].filter(m => m.getClientRects().length).pop();
  const x = top?.querySelector<HTMLButtonElement>('[id$="-close"], #ytn-ok');
  if (x && !x.disabled) { e.preventDefault(); x.click(); }
});
