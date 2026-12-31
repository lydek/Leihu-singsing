// 麥克風、音高、錄音上傳的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F5、F10、F12 測試
import assert from "node:assert/strict";
const { getEl, toasts } = await import("./stub-dom.mts");

// 假的麥克風：getUserMedia 等這裡說開好（ok）或失敗（fail）
const opens: (string | undefined)[] = [], streams: ReturnType<typeof fakeStream>[] = [];
let answer: { ok: () => void; fail: (name: string) => void } | null = null;
const fakeStream = (id: string | undefined) => {
  const track = { label: "", stop: () => { s.stopped = true; }, onended: null as null | (() => void) };
  const s = { id, stopped: false, track, getTracks: () => [track], getAudioTracks: () => [track] };
  streams.push(s);
  return s;
};
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: {
  enumerateDevices: async () => ["A", "B"].map(deviceId => ({ kind: "audioinput", deviceId, label: deviceId })),   // 開好後會重列裝置：沒列到的選擇會被清掉
  getUserMedia: (c: any) => {
    const id = c.audio.deviceId?.exact;
    opens.push(id);
    return new Promise((res, rej) => {
      answer = { ok: () => res(fakeStream(id)), fail: name => rej(Object.assign(new Error(name), { name })) };
    });
  },
} } });
const node = () => ({ connect: (n?: unknown) => n, disconnect() {}, fftSize: 0, gain: { value: 0 }, threshold: { value: 0 },
  knee: { value: 0 }, ratio: { value: 0 }, attack: { value: 0 }, release: { value: 0 }, stream: {} });
let holdTap: (() => void) | null = null;   // 設成函式：錄音節點（AudioWorklet）卡在載入，等這裡放行
globalThis.AudioContext = class {
  sampleRate = 48000;
  decodeAudioData = async () => ({ sampleRate: 48000, getChannelData: () => new Float32Array(48000 * 3).fill(0.5) });
  resume() {} close() { return Promise.resolve(); }
  createMediaStreamSource = node; createAnalyser = node; createGain = node;
  createDynamicsCompressor = node; createMediaStreamDestination = node;
  audioWorklet = { addModule: () => (holdTap ? new Promise<void>(r => (holdTap = r)) : Promise.resolve()) };
} as any;
const clock = globalThis.AudioContext.prototype as any;
clock.currentTime = 0;
globalThis.AudioWorkletNode = class { port = {}; connect = (n: unknown) => n; disconnect() {} } as any;

const { askTakes, deleteTake, detect, dropTakesOf, nsdf, MIC, resendLost, resetMic, micFrame, refreshTakes, rescoreTake, selectTake, setMicDev, takeAtRisk, tkDelete, toggleMic, toggleRec, unsentTakes, uploadTake } = await import("../src/practice/mic.ts");
const { S, setLeadPrivate } = await import("../src/practice/engine.ts");
const LIBRARY = await import("../src/lib/library.ts"), { bumpLibGen } = LIBRARY;
const { markRaw } = await import("vue");
const { store } = await import("../src/lib/store.ts");
const tick = () => new Promise(r => setImmediate(r));
const NO_MIC = "無法使用麥克風：請確認 Windows 設定裡允許應用程式使用麥克風";

// ---- 音高：前綴和的寫法和直接加總的結果相同（test_pitch_detection_matches_the_direct_formula）
{
  const sr = 48000, W = 2048;
  const wave = (hz: number) => Float32Array.from({ length: W }, (_, i) => 0.3 * Math.sin(2 * Math.PI * hz * i / sr) + 0.1 * Math.sin(4 * Math.PI * hz * i / sr));
  assert.deepEqual([110, 220, 440, 880].map(hz => Math.round(detect(wave(hz), sr)! * 100) / 100), [45, 57, 69, 81]);
  let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647 - 0.5);
  const buf = Float32Array.from({ length: W }, (_, i) => 0.3 * Math.sin(2 * Math.PI * 196 * i / sr) + 0.05 * rnd());
  detect(buf, sr);
  const maxLag = Math.min(W - 2, Math.ceil(sr / 65));
  for (let t = 0; t <= maxLag + 1; t++) {   // 原本的寫法：每個 lag 直接加總 r 和 m
    let r = 0, m = 0;
    for (let j = 0; j < W - t; j++) { r += buf[j] * buf[j + t]; m += buf[j] * buf[j] + buf[j + t] * buf[j + t]; }
    assert.ok(Math.abs((m > 0 ? 2 * r / m : 0) - nsdf[t]) < 1e-6, `lag ${t}`);
  }
  assert.equal(detect(new Float32Array(W), sr), null);
}

// ---- 開啟中連點兩下只開一條串流；上次的裝置不見了改開系統預設；失敗後可以再按（test_mic_is_opened_once_while_starting）
await setMicDev("dev1");
toasts.length = 0;
toggleMic(); toggleMic();
assert.deepEqual(opens, ["dev1"]);
answer!.fail("NotFoundError"); await tick();
assert.deepEqual(opens, ["dev1", undefined]);   // 改用系統預設，要真的再開一次
answer!.fail("NotAllowedError"); await tick(); await tick();
toggleMic();
assert.equal(opens.length, 3);
assert.equal(toasts.length, 2);
answer!.fail("NotAllowedError"); await tick(); await tick();

// ---- 開啟中換了裝置，舊的又找不到：直接改開新選的，不退回系統預設、不洗掉新選的（test_mic_fallback_keeps_the_device_picked_while_starting）
await setMicDev("X");
opens.length = 0; toasts.length = 0;
toggleMic(); await tick();   // 上次選的 X 已經拔掉，還在等
await setMicDev("B");
answer!.fail("NotFoundError"); await tick(); await tick();
answer!.fail("NotAllowedError"); await tick(); await tick();
assert.deepEqual(opens, ["X", "B"]);
assert.deepEqual(toasts, [NO_MIC]);
assert.equal(MIC.micId, "B");
assert.equal(store.get("micId", ""), "B");
toggleMic();   // 開啟結束了：再按會再開
assert.equal(opens.length, 3);
answer!.fail("NotAllowedError"); await tick(); await tick();

// ---- 開啟中換裝置：開好之後關掉，用新的裝置重開（test_mic_device_change_while_starting_reopens_with_the_new_device）
await setMicDev("A");
opens.length = 0;
toggleMic(); await tick();
await setMicDev("B");   // 還在等權限時換成 B
answer!.ok(); await tick(); await tick();   // A 開好：關掉、改開 B
answer!.ok(); await tick(); await tick();
assert.deepEqual(opens, ["A", "B"]);
assert.deepEqual(streams.map(s => [s.id, s.stopped]), [["A", true], ["B", false]]);
assert.equal((S.mic as any).stream.id, "B");
assert.equal(MIC.on, true);

// ---- 開啟中再按不處理，開好之後再按才關（test_mic_button_does_nothing_while_starting）
const streamB = (S.mic as any).stream;
toggleMic();   // 關掉 B：開啟中的話 toggleMic 不處理，關得掉就表示開啟已經結束
assert.equal(S.mic, null);
assert.equal(streamB.stopped, true);
opens.length = 0;
holdTap = () => {};
toggleMic(); await tick();
toggleMic(); toggleMic();   // 還在等權限
answer!.ok(); await tick();
const stream2 = (S.mic as any).stream;   // 已經拿到串流、還在接錄音
toggleMic(); toggleMic();
holdTap!(); holdTap = null; await tick(); await tick();
assert.deepEqual(opens, ["B"]);
assert.equal((S.mic as any)?.stream, stream2);
assert.equal(stream2.stopped, false);
assert.equal(MIC.on, true);
toggleMic();   // 開好之後再按：關掉
assert.equal(S.mic, null);
assert.equal(stream2.stopped, true);

// ---- 麥克風中途拔掉（ended）：畫面改成已關閉並說明，不會繼續錄靜音；錄音節點還在接時拔掉也一樣
for (const early of [false, true]) {
  if (early) holdTap = () => {};
  toggleMic(); await tick(); answer!.ok(); await tick(); await tick();
  const { stream } = S.mic as any;
  toasts.length = 0;
  stream.track.onended();
  if (early) { holdTap!(); holdTap = null; await tick(); await tick(); }
  assert.deepEqual([S.mic, MIC.on, stream.stopped, toasts], [null, false, true, ["麥克風中斷了"]], String(early));
  assert.ok(MIC.state.startsWith("麥克風中斷了"));
}

// ---- 錄音上傳：暫時連不上、伺服器出錯、搬移歌曲庫中就等一下再傳；伺服器明確拒絕不重試
// （test_take_upload_retries_until_the_server_answers、test_take_upload_stops_retrying_after_switching_library）
const MOVING = "正在搬移歌曲庫，搬完才能操作歌曲（大約幾分鐘，進度在處理清單）";
let FAIL: (string | number)[] = [], adoptInWait = false, deleteAt = "", atDelete: unknown[] = [], toastTimer = false;
let holdAt = "", wake!: () => void;
const take = (song: string) => markRaw({ song, gen: LIBRARY.libGen });
const songs = () => MIC.uploading.map(t => t.song);
let out = { tries: 0, takes: 0, waits: [] as number[], shown: [] as number[], pcmHeld: true };
let rec: any;
const toastEl = getEl("toast"), showToast = toastEl.showPopover;
toastEl.showPopover = function () { showToast.call(this); toastTimer = true; };
globalThis.clearTimeout = (() => {}) as any;
globalThis.setTimeout = ((f: () => void, ms: number) => {
  if (toastTimer) {   // toast 自己收起來的計時器：記下顯示多久，不跑
    toastTimer = false;
    if (toasts.at(-1)!.startsWith("錄音還沒存到")) out.shown.push(ms);
    return 0;
  }
  out.waits.push(ms);
  if (adoptInWait) bumpLibGen();   // 等著重傳的時候，這個視窗接用了別的歌曲庫
  if (deleteAt === "wait") deleteSong();
  if (holdAt === "wait") { wake = f; return 0; }
  f();
  return 0;
}) as any;
const json = (x: unknown, status = 200) => new Response(JSON.stringify(x), { status, headers: { "content-type": "application/json" } });
globalThis.fetch = (async (url: string) => {
  if (url === "/api/songs/other") { out.takes++; return json({ takes: [] }); }   // refreshTakes
  if (url === "/api/songs/s") return json({ takes: [] });
  if (url === "/api/songs/s/takes/t") return json({ error: "沒有" }, 404);
  if (url === "/api/jobs/j") return json({ status: "done" });
  assert.equal(url, "/api/songs/s/takes");
  out.tries++;
  if (deleteAt === "post") deleteSong();
  if (holdAt === "post") await new Promise<void>(r => (wake = r));
  out.pcmHeld = rec.pcm !== null;   // 等著重傳時不用再留原始取樣
  const f = FAIL.shift();
  if (f === "net") throw new TypeError("Failed to fetch");
  if (f === "stuck") throw new DOMException("The operation timed out.", "TimeoutError");
  if (f === "moving") return json({ error: MOVING }, 400);
  if (f === "updating") return json({ error: "正在安裝更新，裝好會自動重新開啟" }, 400);
  if (f) return json({ error: "壞了" }, f as number);
  return json({ id: "t", job: "j" });
}) as any;
S.song = { id: "other" } as any;   // 上傳前換了歌：存到錄音當時的那首
const deleteSong = () => { const n = unsentTakes("s"); dropTakesOf("s"); atDelete = [n, songs()]; };
async function upload(fail: (string | number)[]) {
  FAIL = fail; toasts.length = 0;
  out = { tries: 0, takes: 0, waits: [], shown: [], pcmHeld: true };
  rec = { pcm: [new Float32Array(48000 * 3).fill(0.5)], n: 48000 * 3, sr: 48000, start: 1, key: 0, speed: 1, song: "s", gen: LIBRARY.libGen };
  await uploadTake(rec);
}
for (const [fail, tries, takes, waits, last] of [
  [["stuck", 503], 3, 2, [3000, 10000], null],   // 一直沒回應：放棄這次，再傳
  [["net", 503], 3, 2, [3000, 10000], null],   // 暫時連不上、伺服器出錯：等一下再傳，傳成功照常評分
  [[400], 1, 0, [], "錄音沒有存到：壞了"],   // 伺服器明確拒絕：不重試，說清楚沒存到
  [["net", "net", "net", "net", "net"], 5, 0, [3000, 10000, 30000, 60000], "錄音沒有存到：連不上練唱台"],
  [[...Array(6).fill("moving"), "net"], 8, 2, [...Array(6).fill(30000), 3000], null],   // 搬移歌曲庫中：搬完再傳，不算次數
  [["updating"], 2, 2, [30000], null],   // 正在安裝更新：裝好再傳
] as [(string | number)[], number, number, number[], string | null][]) {
  MIC.last = "";
  await upload(fail);
  assert.equal(MIC.last, "");   // 已經換歌：別首的播放列不出現「看結果」
  assert.equal(MIC.uploading.length, 0, String(fail));   // 傳完或放棄都要減掉，不然「說明」和換歌曲庫一直被擋
  assert.deepEqual([out.tries, out.takes, out.waits], [tries, takes, waits], String(fail));
  assert.equal(out.pcmHeld, false);
  assert.deepEqual(out.shown, waits);   // 提示留到下一次重傳，不是幾秒就不見
  assert.equal(toasts.some(t => t.startsWith("錄音已上傳")), takes > 0);   // 真的上傳成功才說已上傳
  if (last) assert.equal(toasts.at(-1), last);
  assert.equal(MIC.lost.length, last ? 1 : 0, String(fail));   // 沒存到的留著，可以再傳一次；關視窗前會問
  assert.equal(takeAtRisk(), last ? "有錄音還沒存到" : "");
  if (last) {
    FAIL = []; out.tries = 0;
    await resendLost();
    assert.deepEqual([out.tries, MIC.lost.length, MIC.uploading.length, takeAtRisk()], [1, 0, 0, ""]);
  }
}
S.song = { id: "s" } as any;
await upload([400]); MIC.lost.length = 0;
assert.equal(MIC.last, "");   // 沒存到
await upload([]);
assert.equal(MIC.last, "t");   // 存到了、還在同一首：播放列出現「看結果」
S.song = { id: "other" } as any; MIC.last = "";
adoptInWait = true;   // 第一次失敗、等著重傳時接用了別的歌曲庫：同編號的不一定是同一首，不傳過去
await upload([503]);
assert.deepEqual([out.tries, out.takes], [1, 0]);
assert.equal(toasts.at(-1), "錄音沒有存到：錄音之後改用了別的歌曲庫");

// 刪掉歌以後：那首沒存到的錄音放掉（再傳也只會失敗，又一直擋著說明、更新）；別首的照留
adoptInWait = false; MIC.lost.length = 0;
await upload([400]);
MIC.lost.push(take("other"));
assert.equal(unsentTakes("s"), 1);
dropTakesOf("s");
assert.deepEqual(MIC.lost.map(t => t.song), ["other"]);
bumpLibGen(); await upload([400]);
assert.equal(unsentTakes("s"), 1);   // 換了歌曲庫：同編號的是另一首
bumpLibGen();
assert.equal(unsentTakes("s"), 0);
dropTakesOf("s");
assert.equal(MIC.lost.length, 2);
MIC.lost.length = 0;
for (const [at, fail] of [["wait", 503], ["post", 400]] as const) {   // 等著重傳、正在傳的時候刪掉：馬上放行，不再傳，也不說沒存到
  deleteAt = at; MIC.uploading = [take("other")];
  await upload([fail]);
  assert.deepEqual(atDelete, [1, ["other"]], at);
  assert.deepEqual([out.tries, MIC.lost.length, songs()], [1, 0, ["other"]], at);
  assert.ok(!toasts.some(t => t.startsWith("錄音沒有存到")), String(toasts));
}
deleteAt = ""; MIC.uploading = [];
{   // 等著重傳的時候刪掉別首：這首照樣傳完、減掉
  holdAt = "wait";
  const mine = upload([503]);
  await tick(); await tick();
  dropTakesOf("other"); holdAt = ""; wake(); await mine;
  assert.deepEqual([out.tries, MIC.uploading.length, toasts.some(t => t.startsWith("錄音已上傳"))], [2, 0, true]);
}
for (const [at, fail] of [["wait", 503], ["post", 400]] as const) {   // 刪掉後換到另一個歌曲庫，又錄了同編號的歌：舊的那次結束時，不能把新的這段當成傳完了
  holdAt = at;
  const old = upload([fail]);
  await tick(); await tick();
  dropTakesOf("s"); bumpLibGen(); holdAt = "";
  const now = take("s"); MIC.uploading.push(now);
  wake(); await old;
  assert.deepEqual([out.tries, MIC.uploading.includes(now), unsentTakes("s"), takeAtRisk()], [1, true, 1, "錄音還在上傳"], at);
  assert.ok(!toasts.some(t => t.startsWith("錄音沒有存到")), String(toasts));
  MIC.uploading = [];
}

// 刪除錄音等回應時換了歌或選了別筆：別首的選取、現在選的這筆不動（8d5d72c 審查）
{
  const held: ((r: Response) => void)[] = [], sent: string[] = [];
  globalThis.fetch = ((url: string) => { sent.push(url); return new Promise<Response>(r => held.push(r)); }) as any;
  const ok = () => held.shift()!(new Response("{}", { headers: { "content-type": "application/json" } }));
  // 單筆刪除：等回應時選了別筆
  S.song = { id: "s1" } as any; S.take = { id: "a" } as any;
  const one = deleteTake("a");
  await tick();
  S.take = { id: "b" } as any;
  ok(); await one;
  assert.equal(S.take?.id, "b");
  // 批次刪除：等回應時換了歌，那首的選取模式和勾選不動
  held.length = 0; sent.length = 0;
  MIC.tkOn = true; MIC.picked.clear(); MIC.picked.add("a");
  const many = tkDelete();
  await tick();
  assert.deepEqual(sent, ["/api/songs/s1/takes/delete"]);
  S.song = { id: "s2" } as any; MIC.picked.clear(); MIC.picked.add("x");
  ok(); await many;
  assert.deepEqual([MIC.tkOn, [...MIC.picked]], [true, ["x"]]);
  MIC.tkOn = false; MIC.picked.clear(); S.take = null;
}

// ---- 重讀錄音清單等回應時改用了別的歌曲庫：同編號的不一定是同一首，舊的清單不能換上
{
  let answerList!: (r: Response) => void;
  globalThis.fetch = (() => new Promise<Response>(r => (answerList = r))) as any;
  S.song = { id: "s" } as any; MIC.takes = [{ id: "new" }] as any;
  const p = refreshTakes();
  await tick(); bumpLibGen();
  answerList(json({ takes: [{ id: "old", status: "done" }] })); await p;
  assert.deepEqual(MIC.takes.map(t => t.id), ["new"]);
  MIC.takes = [];
}

// ---- 連續讀兩次清單，先問的後到：舊的不能把評分完的蓋回「評分中」
{
  const answers: ((r: Response) => void)[] = [];
  globalThis.fetch = (() => new Promise<Response>(r => answers.push(r))) as any;
  S.song = { id: "s" } as any; MIC.takes = [];
  const first = refreshTakes(), second = refreshTakes();
  await tick();
  answers[1](json({ takes: [{ id: "a", status: "done" }] })); await second;
  answers[0](json({ takes: [{ id: "a", status: "scoring" }] })); await first;
  assert.equal(MIC.takes[0].status, "done");
  MIC.takes = [];
}

// ---- 重開同一首：開歌前問的清單慢到，不能蓋回「評分中」；開歌途中問的（剛錄好的那筆）不能少
for (const when of ["before", "during"]) {
  const answers: ((r: Response) => void)[] = [];
  globalThis.fetch = (() => new Promise<Response>(r => answers.push(r))) as any;
  S.song = { id: "s" } as any; MIC.takes = [];
  let slow!: Promise<void>, asked!: number;
  if (when === "before") slow = refreshTakes();
  asked = askTakes();
  if (when === "during") slow = refreshTakes();
  await tick();
  resetMic([{ id: "a", status: "done" }], asked);
  await tick();
  answers[0](json({ takes: [{ id: "a", status: "scoring" }] })); await slow;
  assert.equal(MIC.takes[0].status, "done");
  assert.equal(answers.length, when === "during" ? 2 : 1);
  if (when === "during") {
    answers[1](json({ takes: [{ id: "a", status: "done" }, { id: "b", status: "done" }] })); await tick(); await tick();
    assert.deepEqual(MIC.takes.map(t => t.id), ["a", "b"]);
  }
  MIC.takes = [];
}

// ---- 評分失敗、被取消：清單和正在看的那筆都要重讀，不能一直寫「評分中」
for (const status of ["error", "cancelled"]) {
  let done = false;
  const take = () => ({ id: "f", algo: 5, status: done ? "error" : "scoring" });
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/s/takes/f/rescore") return json({ job: "j" });
    if (url === "/api/jobs/j") { done = true; return json({ status, error: "壞了" }); }
    return url === "/api/songs/s" ? json({ takes: [take()] }) : url === "/api/songs/s/takes/f" ? json(take()) : json({ error: "沒有" }, 404);
  }) as any;
  S.song = { id: "s" } as any; S.take = take() as any; MIC.takes = [take()];
  await rescoreTake("f", true); for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));   // 重讀那筆錄音不等
  assert.deepEqual([MIC.takes[0].status, S.take!.status, { ...MIC.scoring }], ["error", "error", {}], status);
  S.take = null;
}

// ---- 失敗時剛好正在載入這筆（讀到的是失敗前的）：要再讀一次，不能一直寫「評分中」
{
  let open: (() => void) | null = null, failed = false;
  const take = (id: string, status = "done") => ({ id, algo: 5, status });
  globalThis.fetch = (async (url: string) => {
    if (url === "/api/songs/s/takes/f/rescore") return json({ job: "j" });
    if (url === "/api/jobs/j") { failed = true; return json({ status: "error", error: "壞了" }); }
    if (url === "/api/songs/s") return json({ takes: [take("f", "error"), take("g")] });
    if (url !== "/api/songs/s/takes/f") return json({ error: "沒有" }, 404);
    if (!failed) { await new Promise<void>(ok => (open = ok)); return json(take("f", "scoring")); }
    return json(take("f", "error"));
  }) as any;
  const wait = async () => { for (let i = 0; i < 20; i++) await tick(); };
  S.song = { id: "s" } as any; S.take = take("g") as any; MIC.takes = [take("f", "scoring"), take("g")];
  const picked = selectTake("f"); await wait();
  await rescoreTake("f", true); await wait();
  open!(); await picked; await wait();
  assert.deepEqual([S.take?.id, S.take?.status], ["f", "error"]);
  S.take = null;
}

// ---- 評分被別的視窗取消（取消的不會列在工作裡）、或失敗：輪詢時重讀清單；做完的只讀一次，別首的不讀
{
  const { pollJobs } = await import("../src/lib/jobs.ts"), realST = globalThis.setTimeout;
  globalThis.setTimeout = (() => 0) as any;   // 上面換成馬上執行的：輪詢會一直接著排下一次
  const wait = async () => { for (let i = 0; i < 20; i++) await tick(); };
  let n = 0;
  const job = (status: string, song = "s") => ({ id: `take${n}`, kind: "take", label: "f", song, status, progress: 0, created: 1 });
  for (const [after, song, want] of [[null, "s", 1], ["late", "s", 2], ["error", "s", 1], ["done", "s", 1], ["running", "s", 0], [null, "別首", 0]] as const) {
    let jobs: any[] = [], reads = 0;
    n++;
    globalThis.fetch = (async (url: string) => {
      if (url.startsWith("/api/status")) return json({ jobs });
      if (url === "/api/songs/s") { reads++; return json({ takes: [{ id: "f", algo: 5, status: after === "late" && reads < 2 ? "scoring" : "error" }] }); }   // late：取消了，錄音的狀態還沒改好
      return url === "/api/songs/s/takes/f" ? json({ id: "f", algo: 5, status: "error" }) : json({ error: "沒有" }, 404);
    }) as any;
    S.song = { id: "s" } as any; S.take = { id: "f", algo: 5, status: "scoring" } as any; MIC.takes = [{ id: "f", algo: 5, status: "scoring" }];
    await pollJobs(); await wait();
    reads = 0; jobs = [job("queued", song)];
    await pollJobs(); await wait();
    assert.equal(reads, 0);
    jobs = after && after !== "late" ? [job(after, song)] : [];
    await pollJobs(); await wait();
    jobs = after === "running" ? jobs : [];
    await pollJobs(); await wait(); await pollJobs(); await wait();
    assert.equal(reads, want, `${after} ${song}`);
    if (want) assert.deepEqual([MIC.takes[0].status, S.take!.status], ["error", "error"]);
    jobs = []; await pollJobs(); await wait();   // 這一輪結束，下一輪重新算
    S.take = null;
  }
  // 被取消的時候正好在載入這筆，載入的還是取消前的：要再讀一次
  let open: (() => void) | null = null, jobs: any[] = [job("queued")];
  const take = (id: string, status: string) => ({ id, algo: 5, status });
  globalThis.fetch = (async (url: string) => {
    if (url.startsWith("/api/status")) return json({ jobs });
    if (url === "/api/songs/s") return json({ takes: [take("f", jobs.length ? "scoring" : "error"), take("g", "done")] });
    if (url !== "/api/songs/s/takes/f") return json({ error: "沒有" }, 404);
    if (jobs.length) { await new Promise<void>(ok => (open = ok)); return json(take("f", "scoring")); }
    return json(take("f", "error"));
  }) as any;
  S.song = { id: "s" } as any; S.take = take("g", "done") as any; MIC.takes = [take("f", "scoring"), take("g", "done")];
  await pollJobs(); await wait();
  const picked = selectTake("f"); await wait();
  jobs = []; await pollJobs(); await wait();
  open!(); await picked; await wait(); await pollJobs(); await wait();
  assert.deepEqual([S.take?.id, S.take?.status], ["f", "error"]);
  S.take = null;
  globalThis.setTimeout = realST;
}

// ---- 舊版分析的錄音打開時自動重新評分一次；新版的、沒有歌聲的、還在評分的不動
for (const [status, algo, want] of [["done", 4, 1], ["done", 5, 0], ["empty", 4, 0], ["scoring", 4, 0]] as const) {
  const id = status + algo, base = `/api/songs/s/takes/${id}`;
  let n = 0;
  globalThis.fetch = (async (url: string) => {
    if (url === `${base}/rescore`) { n++; return json({ job: "j" }); }
    if (url === "/api/jobs/j") return json({ status: "done" });
    if (url === "/api/songs/s") return json({ takes: [] });
    return url === base ? json({ id, status, algo }) : json({ error: "沒有" }, 404);   // 重新評分後版本還是舊的：也只做一次
  }) as any;
  S.song = { id: "s" } as any; S.take = null;
  await selectTake(id);
  for (let i = 0; i < 20; i++) await tick();
  assert.deepEqual([n, (S.take as any)?.id], [want, id], id);
}
S.take = null;

// ---- 等評分（剛錄完、重新評分）時自己點了別筆：評分完只更新清單，不跳回去；沒有點就選評分完的這筆
for (const [how, pick] of [["rescore", true], ["rescore", false], ["upload", true], ["upload", false]] as const) {
  let scored: ((r: Response) => void) | null = null;
  globalThis.fetch = ((url: string) => {
    if (url.endsWith("/rescore")) return Promise.resolve(json({ job: "j" }));
    if (url === "/api/jobs/j") return new Promise<Response>(r => { scored = r; });
    if (url === "/api/songs/s") return Promise.resolve(json({ takes: [{ id: "a" }, { id: "b" }, { id: "c" }] }));
    if (url === "/api/songs/s/takes") return Promise.resolve(json({ id: "a", job: "j" }));
    const id = url.match(/takes\/(\w)$/)?.[1];
    return Promise.resolve(id ? json({ id, status: "done", algo: 5 }) : json({ error: "沒有" }, 404));
  }) as any;
  S.song = { id: "s" } as any; S.take = null; MIC.takes = [];
  const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
  await selectTake(how === "rescore" ? "a" : "c");
  const done = how === "rescore" ? rescoreTake("a", true)
    : uploadTake({ pcm: [new Float32Array(48000 * 3).fill(0.5)], n: 48000 * 3, sr: 48000, start: 1, key: 0, speed: 1, song: "s", gen: LIBRARY.libGen } as any);
  await settle();
  if (pick) await selectTake("b");
  scored!(json({ status: "done" })); await done; await settle();
  assert.deepEqual([S.take?.id, MIC.takes.length], [pick ? "b" : "a", 3], `${how} ${pick}`);
  await refreshTakes("a"); await settle();   // 工作輪詢晚一步也看到評分完：一樣不搶
  assert.equal(S.take?.id, pick ? "b" : "a");
}
S.take = null;

// ---- 評分完、清單還沒回來時（或別筆還在載入時）也不能搶走畫面；連錄兩筆，較舊的晚到也不蓋掉較新的（Codex 審查）
{
  const held: Record<string, (() => void)[]> = {}, hold = new Set<string>();   // hold 裡的網址先扣住，由測試放行
  const free = async (url: string) => { hold.delete(url); held[url]?.splice(0).forEach(f => f()); await settle(); };
  const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
  let posts = 0, refuse = false;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    if (hold.has(url)) await new Promise<void>(r => (held[url] ??= []).push(r));
    if (refuse && url === "/api/songs/s/takes") return json({ error: "壞了" }, 400);
    if (o.method === "POST" && url === "/api/songs/s/takes") return json({ id: "ab"[posts], job: "ab"[posts++] });
    if (url.endsWith("/rescore")) return json({ job: "r" });
    if (url.startsWith("/api/jobs/")) return json({ status: "done" });
    if (url === "/api/songs/s") return json({ takes: [{ id: "a" }, { id: "b" }] });
    const id = url.match(/takes\/(\w)$/)?.[1];
    return id ? json({ id, status: "done", algo: 5 }) : json({ error: "沒有" }, 404);
  }) as any;
  const start = () => { S.song = { id: "s" } as any; S.take = null; MIC.takes = []; hold.clear(); posts = 0; MIC.lost = []; };
  const sing = () => uploadTake({ pcm: [new Float32Array(48000 * 3).fill(0.5)], n: 48000 * 3, sr: 48000, start: 1, key: 0, speed: 1, song: "s", gen: LIBRARY.libGen } as any);
  // 清單還沒回來時點了 b
  start(); await selectTake("a");
  hold.add("/api/songs/s");
  const again = rescoreTake("a", true); await settle();
  await selectTake("b"); await free("/api/songs/s"); await again; await settle();
  assert.equal(S.take?.id, "b");
  // b 還在載入（S.take 還是空的）時，輪詢看到 a 評分完
  start(); hold.add("/api/songs/s/takes/b");
  const late = selectTake("b"); await settle();
  await refreshTakes("a"); await free("/api/songs/s/takes/b"); await late; await settle();
  assert.equal(S.take?.id, "b");
  // 連錄 a、b：a 的評分比 b 晚回來
  start(); hold.add("/api/jobs/a");
  const first = sing(); await settle();
  await sing(); await settle();
  assert.equal(S.take?.id, "b");
  await free("/api/jobs/a"); await first; await settle();
  assert.equal(S.take?.id, "b");
  // 剛錄的 a 還在評分，回頭對正在看的 b 按「重新評分」：a 評分完不能換過去（review-hub 審查）
  start(); await selectTake("b"); hold.add("/api/jobs/a");
  const rec = sing(); await settle();
  await rescoreTake("b", true); await settle();
  await free("/api/jobs/a"); await rec; await settle();
  assert.equal(S.take?.id, "b");
  // 沒存到的錄音，看別筆之後才按「再傳一次」：這次是自己按的，評分完就換過去
  start(); refuse = true; await sing(); refuse = false;
  await selectTake("b"); await resendLost(); await settle();
  assert.equal(S.take?.id, "a");
  // 沒在看哪筆：評分完照樣選取
  start(); await refreshTakes("a"); await settle();
  assert.equal(S.take?.id, "a");
}
S.take = null;

// ---- 按停止後還在收尾（約 0.6 秒）就算「還沒存到的錄音」：這段時間點「說明」、換歌曲庫也要擋（sub agent 審查）
{
  toggleMic(); await tick();
  answer!.ok(); await tick(); await tick();
  assert.ok((S.mic as any)?.tap, "錄音要走 AudioWorklet");
  const realST = globalThis.setTimeout, later: (() => void)[] = [];
  globalThis.setTimeout = ((f: () => void, ms: number) => (ms === 600 ? (later.push(f), 0) : realST(f, ms))) as any;
  globalThis.fetch = (async () => new Response(JSON.stringify({ error: "壞了" }), { status: 400, headers: { "content-type": "application/json" } })) as any;
  S.song = { id: "s" } as any; S.bufs = { inst: {} as any }; S.loadingAudio = false; S.playing = true; MIC.judgeOn = false;
  MIC.uploading = []; toasts.length = 0;
  const sing = (level = 0.5) => { (S.mic as any).tap.port.onmessage({ data: { frame: 0, data: new Float32Array(48000 * 3).fill(level) } }); clock.currentTime = 3; };   // 唱 3 秒
  toggleRec();   // 開始錄
  assert.equal(MIC.recording, true);
  sing();
  toggleRec();   // 停止：收尾要等一下
  assert.equal(MIC.recording, false);
  assert.deepEqual(songs(), ["s"]);   // 舊版這裡是 0：「說明」會直接換頁
  later.shift()!();   // 收尾 → 上傳（被拒絕）
  for (let i = 0; i < 10; i++) await tick();
  assert.deepEqual([MIC.uploading.length, toasts], [0, ["錄音沒有存到：壞了"]]);
  // 錄到一半換了歌曲庫（先換、才停錄音）：不能傳到新歌曲庫裡同編號的歌
  let posts = 0;
  globalThis.fetch = (async () => { posts++; return new Response(JSON.stringify({ error: "壞了" }), { status: 400, headers: { "content-type": "application/json" } }); }) as any;
  const during = async (f: () => void, closing = () => {}, level?: number) => {
    MIC.lost.length = toasts.length = clock.currentTime = 0; S.playing = true;
    toggleRec(); f(); sing(level);
    toggleRec(); closing(); later.shift()!();
    for (let i = 0; i < 10; i++) await tick();
    return [posts, MIC.uploading.length, [...toasts]];
  };
  assert.deepEqual(await during(bumpLibGen), [0, 0, ["錄音沒有存到：錄音之後改用了別的歌曲庫"]]);
  assert.deepEqual(await during(() => dropTakesOf("s")), [0, 0, []]);   // 錄到一半那首歌刪掉了：不傳，也不說沒存到
  assert.deepEqual(await during(() => {}, () => dropTakesOf("s"), 0), [0, 0, []]);   // 收尾時刪掉：也不提醒「幾乎沒有聲音」
  assert.deepEqual(await during(() => {}), [1, 0, ["錄音沒有存到：壞了"]]);   // 對照：沒有換、沒有刪就會傳
  // 收尾時（約 0.6 秒）就點了別筆：評分完不能換過去；沒點就選剛錄的（Codex 全面審查）
  const deny = globalThis.fetch;
  globalThis.fetch = (async (url: string, o: RequestInit = {}) => {
    const body = o.method === "POST" ? { id: "a", job: "j" } : url.startsWith("/api/jobs/") ? { status: "done" }
      : url === "/api/songs/s" ? { takes: [{ id: "a" }, { id: "b" }] } : { id: url.at(-1), status: "done", algo: 5 };
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  }) as any;
  for (const pick of [true, false]) {
    S.take = null;
    await during(() => {}, () => { if (pick) selectTake("b"); });
    for (let i = 0; i < 30; i++) await tick();
    assert.equal((S.take as any)?.id, pick ? "b" : "a");
  }
  S.take = null; MIC.takes = []; globalThis.fetch = deny;

  // 沒有 AudioWorklet、改用 MediaRecorder 時，錄音機自己先停了：再按停止要照常收尾，這段只算一次、只傳一次
  let mr: any;
  globalThis.MediaRecorder = class {
    state = "inactive"; mimeType = "audio/webm";
    start() { this.state = "recording"; mr = this; }
    stop() { if (this.state === "inactive") throw new DOMException("", "InvalidStateError"); }
  } as any;
  (S.mic as any).tap = null;
  for (const early of [true, false]) {   // onstop 在按停止之前、之後來
    posts = MIC.lost.length = 0; S.playing = true;
    toggleRec(); mr.state = "inactive";
    const ended = async () => { mr.onstop(); for (let i = 0; i < 10; i++) await tick(); };
    if (early) await ended();
    toggleRec();
    assert.deepEqual([MIC.recording, S.playing, songs()], [false, false, early ? [] : ["s"]], String(early));
    if (!early) await ended();
    assert.deepEqual([posts, MIC.uploading.length, MIC.lost.length], [1, 0, 1], String(early));
  }
  MIC.lost.length = clock.currentTime = 0;
  globalThis.setTimeout = realST; S.playing = false; S.bufs = {};
  toggleMic();
}

// ---- 錄音中重新接線（耳機晚接上、切換「原唱只給我聽」）：歌接著播，錄音不能被停掉（範圍外舊問題）
{
  toggleMic(); await tick();
  answer!.ok(); await tick(); await tick();
  S.song = { id: "s" } as any; S.bufs = { inst: {} as any }; S.guide = null; S.take = null; S.loadingAudio = false;
  S.playing = true; S.speed = 1; S.t = 0; MIC.judgeOn = false;
  toggleRec();
  S.bufs = {};   // 重新接線時不真的建音軌（假的 AudioContext 沒有 createBufferSource）
  assert.equal(MIC.recording, true);
  await setLeadPrivate(true, true);   // 還沒選自己聽的裝置：接不上，照樣重新接線
  assert.equal(S.playing, true);
  assert.equal(MIC.recording, true);   // 舊版經過 pause()：錄音被停掉
  // 位置接到新音軌開始的時候（0.06 秒後）；剛按播放、原本的音軌還沒開始時不能多算
  clock.currentTime = 1;
  for (const [startCtx, speed, t] of [[0.5, 1, 10.56], [1.04, 1, 10.02], [0.5, 0.8, 10.448]]) {
    S.t = 10; S.startCtx = startCtx; S.speed = speed;
    await setLeadPrivate(true, true);
    assert.ok(Math.abs(S.t - t) < 1e-9, `${startCtx} ${speed}: ${S.t}`);
  }
  S.speed = 1;
  clock.currentTime = 0;
  await setLeadPrivate(false, true);
  S.playing = false; S.t = 0;
  toggleMic();
}

// ---- 音高固定每秒分析約 30 次：200 Hz 的螢幕以前每秒 100 次，建議 KEY 只看最近 9 秒就下結論
{
  const real = Object.getOwnPropertyDescriptor(globalThis, "performance")!;
  let now = 1000, n = 0;
  S.playing = false; S.mic = { at: 0, buf: new Float32Array(2048), rbuf: new Float32Array(2048), gain: node(),
    an: { getFloatTimeDomainData: () => n++ }, raw: { getFloatTimeDomainData() {} } };
  Object.defineProperty(globalThis, "performance", { configurable: true, value: { now: () => now } });
  for (const hz of [60, 144, 200]) {
    n = 0;
    for (let i = 0; i < hz * 10; i++) { now += 1000 / hz; micFrame(); }
    assert.ok(n >= 280 && n <= 340, `${hz} Hz：10 秒 ${n} 次`);
  }
  Object.defineProperty(globalThis, "performance", real);
  S.mic = null;
}

// 練習建議要付費：等 Claude 的時候算在 JOBS.paying（這時候不能更新），成功、失敗都要還回來；正在更新時不送
{
  const { coach } = await import("../src/practice/mic.ts"), { JOBS } = await import("../src/lib/jobs.ts");
  const during: number[] = [];
  let ok = true;
  globalThis.fetch = (async (url: string) => { if (url.endsWith("/claude/coach")) during.push(JOBS.paying); return new Response(JSON.stringify(ok ? { text: "建議" } : { error: "連不上" }), { status: ok ? 200 : 500, headers: { "content-type": "application/json" } }); }) as any;
  S.song = { id: "a" } as any; S.take = { id: "t" } as any;
  await coach();
  ok = false; await coach();
  assert.deepEqual([during, JOBS.paying, MIC.coachBusy], [[1, 1], 0, false]);
  JOBS.updating = true; toasts.length = 0;
  await coach();
  JOBS.updating = false;
  assert.equal(during.length, 2);
  assert.match(toasts.join(), /更新完再分析/);
  // 沒能存進錄音的建議：等的時候換到別的錄音也留著，複製走才清掉；複製到一半又多一份，只清掉複製的
  const { copyCoach } = await import("../src/practice/mic.ts");
  let n = 0, copied = "", wrote = () => {};
  globalThis.fetch = (async (url: string) => {
    if (!url.endsWith("/claude/coach")) return new Response("{}", { headers: { "content-type": "application/json" } });
    S.take = { id: "u" } as any; MIC.coach = "別筆的";
    return new Response(JSON.stringify({ text: `建議${++n}`, saved: false }), { headers: { "content-type": "application/json" } });
  }) as any;
  const real = Object.getOwnPropertyDescriptor(globalThis, "navigator")!;
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText: (t: string) => new Promise<void>(ok => { copied = t; wrote = ok; }) } } });
  S.song = { id: "a", title: "歌一" } as any; S.take = { id: "t" } as any;
  await coach();
  assert.deepEqual([MIC.coach, MIC.lostCoach], ["別筆的", "〈歌一〉\n建議1"]);
  const copying = copyCoach();
  S.take = { id: "t" } as any; await coach();
  assert.equal(MIC.lostCoach, "〈歌一〉\n建議1\n\n〈歌一〉\n建議2");
  wrote(); await copying;
  assert.deepEqual([copied, MIC.lostCoach], ["〈歌一〉\n建議1", "〈歌一〉\n建議2"]);
  const again = copyCoach(); wrote(); await again;
  assert.deepEqual([copied, MIC.lostCoach], ["〈歌一〉\n建議2", ""]);
  // 連按兩下，等的時候又多一份：只清掉複製的那一份，沒複製過的留著
  S.take = { id: "t" } as any; await coach();
  const first = copyCoach(), wrote1 = wrote, second = copyCoach();
  S.take = { id: "t" } as any; await coach();
  wrote1(); await first; wrote(); await second;
  assert.deepEqual([copied, MIC.lostCoach], ["〈歌一〉\n建議3", "〈歌一〉\n建議4"]);
  MIC.lostCoach = "";
  Object.defineProperty(globalThis, "navigator", real);
}

console.log("麥克風檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
