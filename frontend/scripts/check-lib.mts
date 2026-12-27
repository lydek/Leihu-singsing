// lib 的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 api、loadSongs 測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");
const { api, toastState } = await import("../src/lib/api.ts");
const { LIB, loadSongs } = await import("../src/lib/library.ts");

const settle = () => new Promise(r => setImmediate(r));
const json = (x: unknown, status = 200) =>
  new Response(JSON.stringify(x), { status, headers: { "content-type": "application/json" } });

// 錯誤帶著狀態碼：上傳錄音靠它分辨「伺服器拒絕」和「暫時連不上」（test_api_errors_carry_the_status_code）
globalThis.fetch = (async () => json({ error: "格式不對" }, 400)) as any;
await assert.rejects(api("/x"), (e: any) => e.status === 400 && e.message === "格式不對");
globalThis.fetch = (async () => new Response("壞了", { status: 503 })) as any;
await assert.rejects(api("/x"), (e: any) => e.status === 503 && e.message === "請求失敗（503）");

// 慢的舊歌曲清單不能蓋掉新的：刪歌前送出的請求較晚回來，被刪的歌不能又出現（test_slow_old_song_list_does_not_overwrite_a_newer_one）
const pending: { url: string; r: (x: Response) => void }[] = [];
globalThis.fetch = ((url: string) => new Promise<Response>(r => pending.push({ url, r }))) as any;
const a = loadSongs(), b = loadSongs();   // 刪歌前送出的（舊）、刪歌後送出的（新）
await settle();
assert.deepEqual(pending.map(p => p.url), ["/api/songs", "/api/categories", "/api/songs", "/api/categories"]);
const [oldSongs, oldCats, newSongs, newCats] = pending;
newSongs.r(json([{ id: "keep", title: "留下" }])); newCats.r(json([]));
await b;
oldSongs.r(json([{ id: "keep", title: "留下" }, { id: "gone", title: "刪掉了" }])); oldCats.r(json([]));
await a;
assert.deepEqual(LIB.songs.map(s => s.id), ["keep"]);

// 同時兩次 /api/status 輪詢（例如每秒輪詢和按了停止後立即刷新）：慢回來的舊回應不能蓋掉新的，也不能多排出一條輪詢（第三份審查）
const { JOBS, pollJobs } = await import("../src/lib/jobs.ts");
const timers = new Set<number>();
let timerId = 0;
globalThis.setTimeout = (() => { timers.add(++timerId); return timerId; }) as any;
globalThis.clearTimeout = ((id: number) => { timers.delete(id); }) as any;
pending.length = 0;
globalThis.fetch = ((url: string) => new Promise<Response>(r => pending.push({ url, r }))) as any;
const p1 = pollJobs(), p2 = pollJobs();
await settle();
const [s1, s2] = pending;
s2.r(json({ jobs: [{ id: "old", kind: "process", label: "compact", status: "done", step: "完成：省下 1 MB" }], version: "新" })); await p2;   // 開視窗以前做完的：不提示
s1.r(json({ jobs: [], version: "舊" })); await p1;
assert.equal(JOBS.st!.version, "新");
assert.equal(timers.size, 1);

/* 壓縮分軌做完：做完的工作不會列在畫面上，結果（哪幾首要再壓縮一次）要跳出來。沒開歌時，沒有歌曲編號的工作不能出錯 */
for (const j of [{ status: "running", step: "壓縮分軌 1/2" }, { status: "done", step: "完成：省下 52 MB，1 首正在轉換 KEY，請稍後再壓縮一次" }]) {
  globalThis.fetch = (async (url: string) => json(url.startsWith("/api/status")
    ? { jobs: [{ id: "n", kind: "process", label: "align", status: "done" }, { id: "c", kind: "process", label: "compact", song: "", progress: 1, ...j }] } : [])) as any;
  assert.doesNotMatch(toastState.msg, /省下/);
  await pollJobs(); await settle();
}
assert.match(toastState.msg, /省下 52 MB，1 首正在轉換 KEY/);
// 很快就做完，第一次輪詢看到時已經是 done：一樣要提示
globalThis.fetch = (async (url: string) => json(url.startsWith("/api/status")
  ? { jobs: [{ id: "c2", kind: "process", label: "compact", song: "", status: "done", step: "完成：省下 0 MB，1 首沒有全部轉換（詳見紀錄）" }] } : [])) as any;
await pollJobs(); await settle();
assert.match(toastState.msg, /1 首沒有全部轉換/);

/* 錄音評分完：正在看別筆就只更新清單，沒有在看別筆才選這一筆 */
{
  const { S } = await import("../src/practice/engine.ts");
  const got: string[] = [];
  let n = 0;
  for (const [take, want] of [[null, true], [{ id: "mine" }, true], [{ id: "other" }, false]] as const) {
    got.length = 0; n++;
    S.song = { id: "s" } as any; S.take = take as any;
    globalThis.fetch = (async (url: string) => {
      got.push(url);
      return url.startsWith("/api/status") ? json({ jobs: [{ id: `t${n}`, kind: "take", label: "mine", song: "s", status: "done" }] })
        : url === "/api/songs/s" ? json({ takes: [] }) : url.endsWith("/takes/mine") ? json({ id: "mine", status: "scoring" }) : json([]);
    }) as any;
    await pollJobs(); await settle(); await settle();
    assert.equal(got.includes("/api/songs/s"), true);
    assert.equal(got.includes("/api/songs/s/takes/mine"), want, JSON.stringify(take));
  }
  S.song = null as any; S.take = null;
}

/* 檔案大小：空的歌曲庫是 0，不是 0.1 */
const { gb } = await import("../src/lib/storage.ts");
assert.deepEqual([0, 5e4, 5.2e7, 2.34e9].map(gb), ["0 MB", "0.1 MB", "52.0 MB", "2.3 GB"]);

console.log("lib 檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
