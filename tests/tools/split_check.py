r"""拆 pipeline.py 的檢查。

- unresolved()：分出去的檔案（方式一，載入 pipeline 的命名空間）裡，每個作用域用到的全域名稱都要找得到。
  ruff 對這些檔案排除 F821，改用 symtable 逐層檢查：跨檔漏掉的名稱和函式裡的筆誤（例如 reslut）都抓得到。
- unused_imports()、duplicate_names()：分出去之後沒人用的 import、在兩個檔案各定義一次的名稱。

由 tests/test_pipeline_split.py 使用。
"""
from __future__ import annotations

import ast
import builtins
import symtable
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import defmerge as D


def part_names(pipeline_text: str) -> list[str]:
    """pipeline.py 依序載入的方式一檔案（模組層級的 _load_part("名稱") 呼叫，和 defmerge 用同一個規則）。"""
    return D.LOAD_RX.findall(pipeline_text)


def unresolved(src: str, filename: str, known: set[str]) -> list[str]:
    """src 裡每個作用域參照到、卻不是在那個作用域或外層函式綁定的名稱中，known、builtins、src 自己模組層級都沒有的。"""
    top = symtable.symtable(src, filename, "exec")
    defined = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    ok = known | defined | set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__builtins__"}
    missing: set[str] = set()

    def walk(t: symtable.SymbolTable) -> None:
        for s in t.get_symbols():
            if not s.is_referenced():
                continue
            if t.get_type() == "module":
                if not (s.is_assigned() or s.is_imported()) and s.get_name() not in ok:
                    missing.add(s.get_name())
            elif s.is_global() and s.get_name() not in ok:
                missing.add(s.get_name())
        for c in t.get_children():
            walk(c)

    walk(top)
    return sorted(missing)


def unused_imports(pipeline_text: str, part_texts: list[str]) -> list[str]:
    """pipeline.py 模組層級 import 的名稱，pipeline.py 和方式一的檔案都沒用到的（取代 ruff 對 pipeline.py 的 F401：
    import 留在 pipeline.py、只有分出去的檔案用到時，ruff 會誤報）。轉出用的 import（寫了 noqa: F401）和 __future__ 不算。"""
    lines = pipeline_text.split("\n")
    imported: set[str] = set()
    for n in ast.parse(pipeline_text).body:
        if not isinstance(n, (ast.Import, ast.ImportFrom)) or getattr(n, "module", None) == "__future__":
            continue
        if "noqa: F401" in "\n".join(lines[n.lineno - 1:n.end_lineno]):
            continue
        imported |= {a.asname or a.name.split(".")[0] for a in n.names}
    used = {x.id for t in [pipeline_text, *part_texts] for x in ast.walk(ast.parse(t))
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}   # 只寫不讀的同名變數不算用到
    return sorted(imported - used)


def duplicate_names(texts: list[str]) -> list[str]:
    """共用命名空間（pipeline.py 和方式一的檔案）裡，模組層級綁定兩次以上的名稱：定義（def、class、指定）和
    import 都算（取代 ruff 對 pipeline.py 的 F811：重複 import、import 被定義蓋掉都抓得到）。__future__ 不算。"""
    counts: dict[str, int] = {}
    for t in texts:
        for nm, ds in D.defs(t).items():
            counts[nm] = counts.get(nm, 0) + len(ds)
        for n in ast.parse(t).body:
            if isinstance(n, (ast.Import, ast.ImportFrom)) and getattr(n, "module", None) != "__future__":
                for a in n.names:
                    nm = a.asname or a.name.split(".")[0]
                    counts[nm] = counts.get(nm, 0) + 1
    return sorted(nm for nm, k in counts.items() if k > 1)
