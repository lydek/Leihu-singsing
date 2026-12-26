"""從前端原始碼切出一段 JS，給 node 跑的測試用（review-refactor-dimensions.md T8）。

前端改名或改了格式時，用 pytest.fail 說清楚是哪個檔的哪一段找不到，
不要丟出看不懂的 ValueError（str.index）或 AttributeError（re.search 回 None）。"""

from __future__ import annotations

import re

import pytest


def js_fn(src: str, name: str, where: str) -> str:
    """頂層的 function name(…) { … }：從行首的 function（或 async function）到行首的 }。"""
    m = re.search(rf"^(async )?function {re.escape(name)}\(", src, re.M)
    if not m:
        pytest.fail(f"{where} 找不到頂層的 function {name}(：改名或改了格式的話，要一起改這個測試")
    end = src.find("\n}\n", m.start())
    if end < 0:
        pytest.fail(f"{where} 的 function {name} 找不到在行首的結尾 }}")
    return src[m.start():end + 3]


def js_listener(src: str, start: str, where: str) -> str:
    """從 start（例如 document.addEventListener("keydown", e => {）到行首的 });。"""
    i = src.find(start)
    if i < 0:
        pytest.fail(f"{where} 找不到 {start!r}：改名或改了格式的話，要一起改這個測試")
    end = src.find("\n});\n", i)
    if end < 0:
        pytest.fail(f"{where} 的 {start!r} 找不到在行首的結尾 }});")
    return src[i:end + 5]
