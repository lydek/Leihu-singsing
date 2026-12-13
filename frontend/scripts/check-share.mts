// 分享錄音試聽的自我檢查（不需要瀏覽器）：npm test
// 移植自 tests/test_frontend_live.py 的 F11 測試
import assert from "node:assert/strict";
await import("./stub-dom.mts");

const param = () => ({ value: 0, setTargetAtTime() {} });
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

const { shJump, shToggle, SHR } = await import("../src/practice/share.ts");

// ---- 播放中連按 20 次跳轉，仍然只有一條更新迴圈（test_share_preview_keeps_a_single_tick_loop）
SHR.max = 100;
shToggle(); frame();
assert.equal(SHR.playing, true);
for (let i = 0; i < 20; i++) shJump(1);
assert.equal(pending.size, 1);
frame();
assert.equal(pending.size, 1);

console.log("分享試聽檢查通過");
process.exit(0);   // 模組載入時開了 setInterval，不結束 Node 不會自己停
