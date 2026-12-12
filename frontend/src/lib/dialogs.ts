// 對話框的開關（對應原版各個 .modal 的 hidden）
import { reactive } from "vue";
import type { Song } from "./state";

// setUsage：設定視窗直接開在 Claude 分頁、捲到用量（按 Claude 用量 chip 時）
export const DLG = reactive({ sheet: false, overlay: false, setlist: false, export: false, batch: false, share: false, settings: false, storage: false, setUsage: false,
  edit: null as Song | null,   // 編輯中的歌（原版 #edit-dlg 在 body 層，不放在 #view-lib 裡：直播模式的 CSS 會把它藏起來）
  rp: null as Song | null });   // 2.4.0：重新處理這首（#rp-dlg）的對象
