// 對話框的開關（對應原版各個 .modal 的 hidden）
import { reactive } from "vue";

export const DLG = reactive({ sheet: false, overlay: false, setlist: false, export: false, batch: false, share: false, settings: false, storage: false });
