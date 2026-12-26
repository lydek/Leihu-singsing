"""上游 2.4.1、2.4.2 同步時 fork 的調整。"""

from __future__ import annotations

import json


def heard(d, lines=("第一句", "第二句")):
    """2.4.2 的對齊要有辨識結果（lyrics_auto.lrc）和逐字時間（lyrics_words.json）：第 i 句從 1＋4i 秒開始，每字 0.3 秒。
    其他測試檔的 Claude 對齊案例也用這個準備資料（回覆用 claude_reply）。"""
    rows, lrc = [], []
    for i, line in enumerate(lines):
        t = 1.0 + 4 * i
        lrc.append(f"[00:{t:05.2f}]{line}")
        rows += [[round(t + 0.3 * k, 2), round(t + 0.3 * k + 0.25, 2), ch] for k, ch in enumerate(line)]
    (d / "lyrics_auto.lrc").write_text("\n".join(lrc) + "\n", "utf-8")
    (d / "lyrics_words.json").write_text(json.dumps(rows, ensure_ascii=False), "utf-8")


def claude_reply(lines=("第一句", "第二句")):
    """2.4.3 Claude 逐字配對的回覆：heard(d, lines) 寫的字照順序一字對一字。"""
    n, out = 0, []
    for line in lines:
        out.append({"sung": True, "anchors": [[k + 1, n + k + 1] for k in range(len(line))], "start": None})
        n += len(line)
    return {"lines": out, "notes": ""}


def test_repeated_chorus_aligns_to_each_occurrence(tmp_path):
    """上游 5dc59e9：整首一起做全域比對，副歌重複時第二次對到第二次唱的位置（以前常整段對到後面那次）。"""
    import pipeline as P

    assert P._global_align(list("你好"), list("你好")) == [(0, 0, 1), (1, 1, 1)]
    words = [(1.0, 1.2, "我愛你"), (5.0, 5.2, "下一句"), (9.0, 9.2, "我愛你")]
    out, ratio = P.align_lines_to_words(["我愛你", "下一句", "我愛你"], tmp_path, words=words)
    assert ratio == 1.0 and [round(x["t"]) for x in out] == [1, 5, 9]


def test_line_with_few_trusted_chars_has_no_char_times(tmp_path):
    """上游 e955944：一句裡有可信時間的字不到七成，不寫逐字時間（練唱台改照旋律分配）。"""
    import pipeline as P

    words = [(1.0, 1.2, "我愛你"), (5.0, 5.2, "完全不同的字")]
    out, _ = P.align_lines_to_words(["我愛你", "沒有聽到這句歌詞"], tmp_path, words=words)
    assert out[0]["chars"] and out[1]["chars"] == []


def test_misheard_chars_next_to_matches_count_as_trusted(tmp_path):
    """上游 7e15e06：聽錯但旁邊有對上的字也算可信時間（「不後悔」聽成「不够坏」），這句照樣寫逐字時間。"""
    import pipeline as P

    out, ratio = P.align_lines_to_words(["我不後悔"], tmp_path, words=[(1.0, 2.0, "我不够坏")])
    assert ratio == 0.5 and len(out[0]["chars"]) == 4
