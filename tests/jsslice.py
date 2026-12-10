"""從前端原始碼切出一段 JS，給 node 跑的測試用（review-refactor-dimensions.md T8）。

前端改名或改了格式時，用 pytest.fail 說清楚是哪個檔的哪一段找不到，
不要丟出看不懂的 ValueError（str.index）或 AttributeError（re.search 回 None）。"""

from __future__ import annotations

import re

import pytest


def js_fn(src: str, name: str, where: str = "static/app.js") -> str:
    """頂層的 function name(…) { … }：從行首的 function（或 async function）到行首的 }。"""
    m = re.search(rf"^(async )?function {re.escape(name)}\(", src, re.M)
    if not m:
        pytest.fail(f"{where} 找不到頂層的 function {name}(：改名或改了格式的話，要一起改這個測試")
    end = src.find("\n}\n", m.start())
    if end < 0:
        pytest.fail(f"{where} 的 function {name} 找不到在行首的結尾 }}")
    return src[m.start():end + 3]


def js_span(src: str, start: str, last_fn: str, where: str = "static/app.js") -> str:
    """從 start 這段文字開始，到 last_fn 這個函式結束（中間的常數、函式都包含）。"""
    i = src.find(start)
    if i < 0:
        pytest.fail(f"{where} 找不到 {start!r}：改名或改了格式的話，要一起改這個測試")
    fn = js_fn(src, last_fn, where)
    j = src.find(fn, i)
    if j < 0:
        pytest.fail(f"{where} 的 function {last_fn} 不在 {start!r} 之後")
    return src[i:j + len(fn)]


def js_listener(src: str, start: str, where: str = "static/app.js") -> str:
    """從 start（例如 document.addEventListener("keydown", e => {）到行首的 });。"""
    i = src.find(start)
    if i < 0:
        pytest.fail(f"{where} 找不到 {start!r}：改名或改了格式的話，要一起改這個測試")
    end = src.find("\n});\n", i)
    if end < 0:
        pytest.fail(f"{where} 的 {start!r} 找不到在行首的結尾 }});")
    return src[i:end + 5]
