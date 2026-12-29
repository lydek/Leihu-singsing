// 移植自 static/app.js 的「1.4.8：批次加入（多個網址、歌單、歌手＋歌名、Excel）」段
import { reactive } from "vue";
import { api, toast } from "./api";
import { DLG } from "./dialogs";
import { pollJobs } from "./jobs";
import { importCategory, loadSongs } from "./library";

type Item = Record<string, any> & { on: boolean };
export const BATCH = reactive({ items: [] as Item[], text: "", msg: "", busy: false });

let listed = "";   // 現在這份清單是用哪段文字查的：加入後只清掉這段，還沒查詢的留著

let gen: number | undefined;   // 清單是哪個歌曲庫查的：加入時已經換掉的話，伺服器會擋下
const pick = (items: Record<string, any>[]) => items.map(it => ({ ...it, on: !it.error && !it.dup }));

/* 單一網址欄貼了歌單網址或歌手＋歌名：交給批次加入 */
export function openBatch(text: string) {
  BATCH.text = text; DLG.batch = true;
  if (!BATCH.busy) resolveBatch();   // 原版是點「查詢」按鈕，查詢中按鈕停用，不會同時查兩次
}

export async function resolveBatch() {
  const text = BATCH.text;
  const lines = text.split(/\r?\n/).map(x => x.trim()).filter(Boolean);
  if (!lines.length) return toast("先輸入網址或歌名");
  BATCH.busy = true;
  BATCH.msg = `查詢 ${lines.length} 行中，歌單和搜尋需要一點時間…`;
  try {
    const r = await api("/api/youtube/resolve", { json: { lines } });
    BATCH.items = pick(r.items); gen = r.gen; listed = text;
    const bad = r.items.filter((it: any) => it.error).length, dup = r.items.filter((it: any) => it.dup).length;
    BATCH.msg = `找到 ${r.items.length - bad} 首` + (dup ? `，${dup} 首已經有了（預設不勾）` : "") + (bad ? `，${bad} 行找不到` : "") + "。搜尋到的歌請確認標題是不是你要的版本。";
  } catch (e: any) { BATCH.msg = e.message; }
  finally { BATCH.busy = false; }
}

export async function batchFile(f: File) {
  if (BATCH.busy) return toast("上一次的還沒好，等一下再匯入");   // 和「查詢」共用同一份清單：後回來的會蓋掉先回來的
  const fd = new FormData(); fd.append("file", f);
  BATCH.busy = true;
  try {
    const r = await api("/api/youtube/sheet", { method: "POST", body: fd });
    if (!r.lines.length) return toast("檔案裡沒有讀到歌曲");
    const rows: Record<string, any>[] = r.rows || [];
    if (!rows.some(x => x.artist || x.song)) {   // 沒有「歌手」「曲名」欄：當成一般文字，放進文字框
      const cur = BATCH.text.trim();
      BATCH.text = (cur ? cur + "\n" : "") + r.lines.join("\n");
      BATCH.msg = `從「${f.name}」讀到 ${r.lines.length} 行，按「查詢」到 YouTube 找對應的影片。`;
      return;
    }
    // 有欄位的表單：直接列出確認清單（有網址的不用查詢），每一列都顯示讀到的 KEY 和網址
    const noUrl = rows.filter(x => !x.url).length, withKey = rows.filter(x => x.key != null).length;
    BATCH.msg = `從「${f.name}」讀到 ${rows.length} 首` + (noUrl ? `，其中 ${noUrl} 首沒有網址，正在 YouTube 搜尋…` : "，整理中…");
    const res = await api("/api/youtube/resolve", { json: { sheet: rows } });
    BATCH.items = pick(res.items); gen = res.gen; listed = "";
    const bad = res.items.filter((it: any) => it.error).length, dup = res.items.filter((it: any) => it.dup).length, up = res.items.filter((it: any) => it.update).length;
    BATCH.msg = `「${f.name}」共 ${rows.length} 首：${rows.length - noUrl} 首用表單的網址` + (noUrl ? `、${noUrl} 首用搜尋` : "")
      + `，${withKey} 首有升降 KEY` + (up ? `，${up} 首已在歌曲庫（只更新資訊）` : "") + (dup ? `，${dup} 首重複（預設不勾）` : "")
      + (bad ? `，${bad} 首找不到` : "") + "。每一列下方會顯示讀到的 KEY 和網址，確認後按下方按鈕。";
  } catch (e: any) { BATCH.msg = e.message; }
  finally { BATCH.busy = false; }
}

export async function batchTemplate() {
  try { const r = await api("/api/sheet-template", { method: "POST", json: {} }); toast(`範本已存到 ${r.path}`, 5000); }
  catch (e: any) { toast(e.message); }
}

export async function batchAdd() {
  const items = BATCH.items.filter(it => it.on && !it.error).map(it => ({ url: it.url, title: it.title, sheet: it.sheet || null, update: it.update ? it.update.id : null }));
  BATCH.busy = true;
  try {
    const r = await api("/api/youtube/batch", { json: { items, category: importCategory(), gen } });
    toast(`已加入 ${r.added} 首到下載佇列` + (r.updated ? `，更新 ${r.updated} 首舊歌的資訊` : "") + (r.skipped ? `（${r.skipped} 首已經有了，略過）` : ""), 4000);
    BATCH.items = []; BATCH.msg = "";
    if (!BATCH.text.trim() || BATCH.text === listed) { BATCH.text = ""; DLG.batch = false; }   // 又貼了別的歌單（查詢中、加入中）：留著讓使用者查詢
    loadSongs(); pollJobs();
  } catch (e: any) { toast(e.message); }
  finally { BATCH.busy = false; }
}

export function batchMove(i: number, d: number) {
  const k = i + d;
  if (k < 0 || k >= BATCH.items.length) return;
  [BATCH.items[i], BATCH.items[k]] = [BATCH.items[k], BATCH.items[i]];
}
