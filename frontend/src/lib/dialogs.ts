// 對話框的開關（對應原版各個 .modal 的 hidden；新前端用原生 <dialog>，見 ModalDialog.vue）
import { reactive } from "vue";
import type { Song } from "./state";
import { imeBusy } from "./util";

// setUsage：設定視窗直接開在 Claude 分頁、捲到用量（按 Claude 用量 chip 時）
export const DLG = reactive({ sheet: false, overlay: false, setlist: false, export: false, batch: false, share: false, settings: false, storage: false, setUsage: false, keys: false,
  edit: null as Song | null,   // 編輯中的歌（原版 #edit-dlg 在 body 層，不放在 #view-lib 裡：直播模式的 CSS 會把它藏起來）
  rp: null as Song | null });   // 2.4.0：重新分離…（#rp-dlg）的對象

// 開著的對話框，依 showModal() 的順序（最後一個在最上層；ModalDialog.vue 開關時維護）
export const modalStack: HTMLDialogElement[] = [];

// fork（F15）：對話框按 Esc 關閉：按最上層那個對話框自己的「關閉／取消」，收尾和按按鈕一樣。
// 最上層看打開的順序，不看 DOM 順序（資料晚到才打開的對話框會疊在之後才開的上面）。
// 對話框是原生 <dialog>（ModalDialog.vue），這裡先 preventDefault，瀏覽器就不會自己關：連按 Esc 時瀏覽器的
// cancel 不能取消，會跳過未儲存確認；按鈕停用（忙碌中）時也維持不關
export function escKey(e: KeyboardEvent) {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const top = modalStack[modalStack.length - 1];
  if (!top) return;
  e.preventDefault();
  // 輸入法組字中按 Esc 是取消組字：不按關閉鈕，但上面的 preventDefault 照樣要做，不然瀏覽器送 cancel 把對話框關掉。
  // Windows 輸入法送的是 key "Process"（229），走不到這裡；這裡擋的是照送 key "Escape" 的輸入法
  if (imeBusy(e)) return;
  const x = top.querySelector<HTMLButtonElement>('[id$="-close"], #ytn-ok');
  if (x && !x.disabled) x.click();
}
document.addEventListener("keydown", escKey);
