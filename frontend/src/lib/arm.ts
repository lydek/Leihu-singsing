// fork（UX 審查 B24）：會刪資料或影響很大的操作，一律「按第一次改按鈕文字，3 秒內再按同一顆才做」
// 取代系統 confirm() 和只跳 toast 的確認；同一個元件裡多顆按鈕用 key 分開
import { onBeforeUnmount, ref } from "vue";

export const ARM_MS = 3000;

export function useArm() {
  const armed = ref<string | null>(null);
  let t: number | undefined;
  const reset = () => { clearTimeout(t); armed.value = null; };
  /** 第一次按回傳 false（按鈕改成確認文字）；3 秒內再按同一顆回傳 true */
  const confirm2 = (key = "go") => {
    if (armed.value === key) { reset(); return true; }
    clearTimeout(t); armed.value = key; t = window.setTimeout(reset, ARM_MS);
    return false;
  };
  onBeforeUnmount(reset);
  return { armed, confirm2, reset };
}
