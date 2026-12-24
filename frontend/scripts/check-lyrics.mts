// 新前端純函式的自我檢查（不需要測試框架；Node 22.18 以上可直接執行 .ts）：npm test
import assert from "node:assert/strict";
import { isInfoLine, lrcClean, lrcMerge } from "../src/practice/lyrics.ts";
const old = "[00:10.00]<00:10.00>你<00:10.50>好\n[00:20.00]<00:20.00>再<00:20.40>見\n[00:30.00]沒有逐字";
const view = lrcClean(old);
assert.equal(view, "[00:10.00]你好\n[00:20.00]再見\n[00:30.00]沒有逐字");
assert.equal(lrcMerge(view, old), old);                                   // 沒改：原樣接回
assert.equal(lrcMerge(view.replace("[00:20.00]", "[00:21.00]"), old).split("\n")[1], "[00:21.00]<00:21.00>再<00:21.40>見");   // 句子時間改：一起平移
assert.equal(lrcMerge(view.replace("再見", "再會"), old).split("\n")[1], "[00:20.00]再會");   // 文字改：不保留
assert.equal(lrcMerge("[00:10.00]你好\n[00:12.00]你好", old), "[00:10.00]<00:10.00>你<00:10.50>好\n[00:12.00]你好");   // 同一句只用一次
for (const t of ["作詞：某", "詞曲：某", "作詞/作曲：某", "作詞 作曲：某", "混音師：某", "Written by: A"]) assert.equal(isInfoLine(t, null), true, t);
for (const t of ["曲終人散：", "Written in the stars: a"]) assert.equal(isInfoLine(t, null), false, t);
console.log("ok");
