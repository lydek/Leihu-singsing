// 移植自 static/app.js 2.4.0 的「播放列的「顯示 ▾」「⋯」小選單；點外面或按 Esc 關掉」段（上游 96eea6f）
// fork：改用原生 popover="auto" + popovertarget：點外面、Esc 由瀏覽器關閉並把焦點還給按鈕，選單在頂層不用管 z-index；
// 位置用 CSS anchor positioning（static/style.css 的 .pop[popover]）。這裡只剩瀏覽器不做的部分。

const anchored = CSS.supports("position-area: block-end");

/** 選單的 @toggle：同步按鈕的 aria-expanded；瀏覽器不支援 position-area 時照按鈕位置擺 */
export function popToggle(e: Event) {
  const pop = e.target as HTMLElement, open = (e as ToggleEvent).newState === "open";
  const btn = document.querySelector<HTMLElement>(`[popovertarget="${pop.id}"]`);
  btn?.setAttribute("aria-expanded", String(open));
  if (open && btn && !anchored) place(pop, btn);
}

// shortcut: 退路一律對齊按鈕右緣往下擺（放不下才往上），不分各選單原本的方向；只有不支援 position-area 的瀏覽器
// （Firefox 146、Safari 25 以前）用到，要一樣的方向再照 style.css 的 position-area 分開算
function place(pop: HTMLElement, btn: HTMLElement) {
  const r = btn.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight, gap = 6, pad = 8;
  pop.style.left = `${Math.max(pad, Math.min(r.right - w, innerWidth - w - pad))}px`;
  pop.style.top = `${r.bottom + gap + h <= innerHeight - pad ? r.bottom + gap : Math.max(pad, r.top - gap - h)}px`;
}

/** 選單的 @click.capture：按了裡面的按鈕就關掉選單，焦點先還給開選單的按鈕。要在選項自己的 @click 之前做：
 *  選項開的對話框在那之後的 microtask 就 showModal()，記下的「打開前的焦點」要是按鈕，關掉後焦點才回得來 */
export function popPick(e: Event) {
  const b = (e.target as Element).closest("button");
  if (!b || b.hasAttribute("data-stay")) return;   // data-stay：按兩次確認的按鈕，第一次按不收（自己收）
  const pop = e.currentTarget as HTMLElement;
  document.querySelector<HTMLElement>(`[popovertarget="${pop.id}"]`)?.focus();
  pop.hidePopover();
}

/** 收起所有選單 */
export function closePops() {
  document.querySelectorAll<HTMLElement>(".pop[popover]").forEach(p => p.hidePopover());
}
