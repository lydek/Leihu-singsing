// 分享錄音試聽的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F11 測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");

const param = () => ({ value: 0, setTargetAtTime() {}, setValueAtTime() {}, linearRampToValueAtTime() {} });
const node = () => ({ connect: (n?: unknown) => n, disconnect() {}, start() {}, stop() {}, buffer: null,
  gain: param(), threshold: param(), knee: param(), ratio: param(), attack: param(), release: param() });
globalThis.AudioContext = class {
  currentTime = 0; destination = {};
  resume() {} createDynamicsCompressor = node; createGain = node; createBufferSource = node;
} as any;
// 假的 requestAnimationFrame：排著的回呼，frame() 跑一輪
const pending = new Map<number, () => void>();
let nextId = 1;
globalThis.requestAnimationFrame = ((f: () => void) => (pending.set(nextId, f), nextId++)) as any;
globalThis.cancelAnimationFrame = ((id: number) => { pending.delete(id); }) as any;
const frame = () => { const run = [...pending.values()]; pending.clear(); run.forEach(f => f()); };

const { openShare, setReverb, shClose, shJump, shToggle, SHR } = await import("../src/practice/share.ts");
const { S } = await import("../src/practice/engine.ts");

// ---- 播放中連按 20 次跳轉，仍然只有一條更新迴圈（test_share_preview_keeps_a_single_tick_loop）
SHR.max = 100;
shToggle(); frame();
assert.equal(SHR.playing, true);
for (let i = 0; i < 20; i++) shJump(1);
assert.equal(pending.size, 1);
frame();
assert.equal(pending.size, 1);


// ---- 等錄音時的 KEY 版本期間又重新準備（換殘響）：舊的那次不再輪詢、也不再送一次 mixprep（8d5d72c 審查）
{
  shToggle();   // 停下上一段的播放
  const sent: string[] = [];
  const held: ((r: Response) => void)[] = [];
  const json = (x: unknown) => new Response(JSON.stringify(x), { headers: { "content-type": "application/json" } });
  globalThis.fetch = ((url: string) => {
    sent.push(url.replace(/\?.*/, ""));
    if (url.includes("/mixprep") && sent.length === 1) return Promise.resolve(json({ need_job: "j1" }));
    return new Promise<Response>(r => held.push(r));   // 其他的先卡著
  }) as any;
  const settle = () => new Promise(r => setImmediate(r));
  S.song = { id: "s1", title: "t" } as any; S.bufs = {} as any;
  openShare({ id: "t1", key: 2, speed: 1, acc: null });
  await settle(); await settle();
  assert.deepEqual(sent, ["/api/songs/s1/takes/t1/mixprep", "/api/jobs/j1"]);
  setReverb("hall");   // 重新準備：第二次 mixprep 卡著
  await settle();
  held.shift()!(json({ id: "j1", status: "done", progress: 1 }));   // 舊的那次等到 KEY 版本好了
  await settle(); await settle(); await settle();
  assert.deepEqual(sent, ["/api/songs/s1/takes/t1/mixprep", "/api/jobs/j1", "/api/songs/s1/takes/t1/mixprep"]);
  shClose();
}

// ---- 試聽的音訊讀到一半斷線、解不開：說中文的原因，不是瀏覽器的 Failed to fetch
{
  const { ac } = await import("../src/practice/engine.ts");
  const c = ac() as any, before = c.decodeAudioData, down = () => Promise.reject(new TypeError("Failed to fetch"));
  c.decodeAudioData = () => Promise.reject(new Error("Unable to decode audio data"));
  for (const [audio, why] of [
    [down, "連不上練唱台，請確認程式還開著"],
    [async () => ({ ok: true, arrayBuffer: down }), "連不上練唱台，請確認程式還開著"],
    [async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(0) }), "音訊解不開"],
  ] as const) {
    globalThis.fetch = ((url: string) => url.includes("/mixprep")
      ? Promise.resolve(new Response('{"back":"/b","inst":"/i","vocal":"/v","start":0}', { headers: { "content-type": "application/json" } })) : audio()) as any;
    openShare({ id: "t1", key: 2, speed: 1, acc: null });
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));
    assert.equal(SHR.pvMsg, why);
    shClose();
  }
  c.decodeAudioData = before;
}

console.log("分享試聽檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
