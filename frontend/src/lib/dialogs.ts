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
  if (imeBusy(e) || "busy" in top.dataset) return;   // data-busy：正在匯出，和點外面一樣不關；要關就按「關閉」
  const x = top.querySelector<HTMLButtonElement>('[id$="-close"], #ytn-ok');
  if (x && !x.disabled) x.click();
}
document.addEventListener("keydown", escKey);

// fork（F3）：焦點在按鈕上時，Space 是按那個按鈕還是給快捷鍵（播放／暫停）：鍵盤移過去的是按按鈕，滑鼠／觸控點過的照舊給快捷鍵。
// 不能看 :focus-visible：Chromium 在按鍵的當下就讓滑鼠點過的按鈕也變成 :focus-visible，滑鼠點過的也一律變成按按鈕。
// 改成記下滑鼠最後按的按鈕（已經有焦點的按鈕再點一下不會有 focusin，要在按下時記），和按下到 click 處理完之間移過去的焦點
// （選單的 popPick 在 click 時把焦點還給開選單的按鈕；觸控在 click 前後才給焦點）；之後用鍵盤（Tab）或程式移走的焦點就不算
// 滑鼠點過的按鈕打開視窗，用 Esc 關掉、焦點由程式還回來時也一樣給快捷鍵；中間按過 Tab 就算改用鍵盤
// 分頁按鈕不算：方向鍵移過去就切換了，空白鍵按在上面沒有作用，留給快捷鍵
// 勾選框、下拉選單也一樣：滑鼠點過的不留住快捷鍵（不然點過「自動跳過前奏」，空白鍵會把它取消勾選，不是播放）
const BTN = ":is(button:not([role=tab]), summary, [role=button], input[type=checkbox])";
let pointing = false, pointerFocus: EventTarget | null = null, clicked = new WeakSet<EventTarget>();
document.addEventListener("pointerdown", e => {
  const t = e.target as Element;
  pointing = true; pointerFocus = t.closest?.(`${BTN}, select`) ?? t.closest?.("label")?.control ?? null;   // 點文字也會勾選
  if (pointerFocus) clicked.add(pointerFocus);
}, true);
// 放開後的 click 和它的 microtask 都在這個 setTimeout 之前；放開在視窗外收不到 pointerup 時，下一次按鍵也會清掉
for (const t of ["pointerup", "pointercancel"]) document.addEventListener(t, () => { setTimeout(() => { pointing = false; }); }, true);
document.addEventListener("keydown", e => { pointing = false; if (e.key === "Tab") clicked = new WeakSet(); }, true);
document.addEventListener("focusin", e => { pointerFocus = pointing || clicked.has(e.target!) ? e.target : null; }, true);
export function spaceForButton() {
  const a = document.activeElement;
  return !!a?.matches(BTN) && a !== pointerFocus;
}
/** 焦點在打字的欄位，或用鍵盤移到的下拉選單：按鍵是它的，不是快捷鍵的 */
export function inField() {
  const a = document.activeElement;
  return !!a?.matches("input:not([type=checkbox]), textarea") || !!a?.matches("select") && a !== pointerFocus;
}
