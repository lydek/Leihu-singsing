// 移植自 static/app.js 的「2.3.0 儲存位置：歌曲庫、模型可以搬到別的磁碟」段（設定的儲存空間分頁和搬移視窗共用）
import { reactive } from "vue";
import { api, toast } from "./api";

export const gb = (n: number | null | undefined) => n == null ? "?" : n === 0 ? "0 MB" : n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(0.1, n / 1e6).toFixed(n >= 1e8 ? 0 : 1)} MB`;
export const STORE = reactive({ loc: null as null | Record<string, any>, err: "" });

export async function loadStorage() {
  try { STORE.loc = await api("/api/storage/location"); STORE.err = ""; }
  catch (e: any) { STORE.err = e.message; }
}
export async function deleteOld(p: string) {
  try { await api("/api/storage/delete-old", { json: { path: p } }); toast("已刪除舊位置", 2500); loadStorage(); }
  catch (e: any) { toast(e.message, 8000); }   // fork：原因（含路徑）很長
}
