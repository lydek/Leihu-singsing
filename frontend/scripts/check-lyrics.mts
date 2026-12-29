// 新前端純函式的自我檢查（不需要測試框架；Node 22.18 以上可直接執行 .ts）：npm test
import assert from "node:assert/strict";
import { between, followPunct, isInfoLine, lrcClean, lrcMerge, lrcTime } from "../src/practice/lyrics.ts";
import { fmt } from "../src/lib/util.ts";
const old = "[00:10.00]<00:10.00>你<00:10.50>好\n[00:20.00]<00:20.00>再<00:20.40>見\n[00:30.00]沒有逐字";
const view = lrcClean(old);
assert.equal(view, "[00:10.00]你好\n[00:20.00]再見\n[00:30.00]沒有逐字");
assert.equal(lrcMerge(view, old), old);                                   // 沒改：原樣接回
assert.equal(lrcMerge(view.replace("[00:20.00]", "[00:21.00]"), old).split("\n")[1], "[00:21.00]<00:21.00>再<00:21.40>見");   // 句子時間改：一起平移
assert.equal(lrcMerge(view.replace("再見", "再會"), old).split("\n")[1], "[00:20.00]再會");   // 文字改：不保留
assert.equal(lrcMerge("[00:10.00]你好\n[00:12.00]你好", old), "[00:10.00]<00:10.00>你<00:10.50>好\n[00:12.00]你好");   // 同一句只用一次
for (const t of ["作詞：某", "詞曲：某", "作詞/作曲：某", "作詞 作曲：某", "混音師：某", "Written by: A"]) assert.equal(isInfoLine(t, null), true, t);
for (const t of ["曲終人散：", "Written in the stars: a"]) assert.equal(isInfoLine(t, null), false, t);
// 秒數先四捨五入再進位分鐘：不會寫出 00:60.00（別的播放器讀不了），和伺服器的 fmt_lrc_time 一樣
assert.deepEqual([59.996, 59.994, 119.999, 83.45, 0, -1].map(lrcTime), ["01:00.00", "00:59.99", "02:00.00", "01:23.45", "00:00.00", "00:00.00"]);
assert.deepEqual([fmt(59.96), fmt(59.94), fmt(59.6, 0), fmt(65.4, 0), fmt(-1)], ["1:00.0", "0:59.9", "1:00", "1:05", "0:00.0"]);

// 字放在前後兩字之間：留得下空隙就留，擠在一起時順序也不能顛倒；標點跟著前後的字
assert.deepEqual([between(5, 1, 3, 0.1, 0.1), between(0, 1, 3, 0.1, 0.1), between(2, 1, 3, 0.1, 0.1)], [2.9, 1.1, 2]);
assert.deepEqual([between(9, 1, 1.02, 0.03, 0.03), between(0, 1, 1.02, 0.03, 0.03)], [1.02, 1]);
{
  const at = (...ts: number[]) => { const u = [..."「你，好"].map((c, i) => ({ c, t: ts[i], sp: false })); followPunct(u as any); return u.map(x => x.t); };
  assert.deepEqual(at(1, 1, 1, 2), [1, 1, 1, 2]);
  assert.deepEqual(at(1, 1.5, 1, 2), [1.5, 1.5, 1.5, 2]);   // 「你」往後拖
  assert.deepEqual(at(1, 1, 1.8, 1.4), [1, 1, 1.4, 1.4]);   // 「好」往前拖
}

console.log("ok");
