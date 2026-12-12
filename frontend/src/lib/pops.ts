// 移植自 static/app.js 2.4.0 的「播放列的「顯示 ▾」「⋯」小選單；點外面或按 Esc 關掉」段（上游 96eea6f）
import { reactive } from "vue";

export const POP = reactive({ open: "" });   // 目前打開的選單：disp、more、lib-more
export function togglePop(name: string) { POP.open = POP.open === name ? "" : name; }
export function closePops() { POP.open = ""; }
/* 選單裡按 Esc：關掉並把焦點還給開選單的按鈕 */
export function popEsc(btnId: string) { closePops(); document.getElementById(btnId)?.focus(); }

document.addEventListener("click", closePops);   // 按鈕和選單本身用 @click.stop，點其他地方就關掉
