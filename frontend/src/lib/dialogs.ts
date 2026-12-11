// 對話框的開關（對應原版各個 .modal 的 hidden）
import { reactive } from "vue";

// setUsage：設定視窗直接開在 Claude 分頁、捲到用量（按 Claude 用量 chip 時）
export const DLG = reactive({ sheet: false, overlay: false, setlist: false, export: false, batch: false, share: false, settings: false, storage: false, setUsage: false });
