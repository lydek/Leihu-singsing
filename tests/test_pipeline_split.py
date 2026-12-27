"""拆 pipeline.py 的載入機制與檢查。"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "tools"))
import defmerge as D  # noqa: E402
import split_check as C  # noqa: E402


def _text(p: Path) -> str:
    return p.read_bytes().decode("utf-8").replace("\r\n", "\n")


# ---------------------------------------------------------------- 載入機制


def test_load_part_shares_pipeline_namespace(app_module, tmp_path, monkeypatch):
    """載入的檔案等於寫在 pipeline.py 裡：同一個命名空間、替換 P.<名稱> 有效、型別註記不在載入時執行、
    traceback 指到分出去的檔案、不動 pipeline 的 __doc__。"""
    import pipeline as P

    (tmp_path / "probe.py").write_text(
        "# 說明用註解\n"
        "PROBE_X = _probe_helper()\n\n\n"
        "def probe_f() -> NotDefinedAnywhere:\n"   # 沒有 __future__ annotations 的話，定義時就 NameError
        "    return PROBE_X + _probe_helper()\n\n\n"
        "def probe_boom():\n"
        "    raise RuntimeError('probe')\n", "utf-8")
    monkeypatch.setattr(P, "PARTS_DIR", tmp_path)
    monkeypatch.setattr(P, "_PARTS", [])
    monkeypatch.setattr(P, "_probe_helper", lambda: 1, raising=False)
    doc = P.__doc__
    try:
        P._load_part("probe")
        assert P._PARTS == ["probe"] and P.PROBE_X == 1
        assert P.probe_f.__module__ == "pipeline"
        monkeypatch.setattr(P, "_probe_helper", lambda: 10)
        assert P.probe_f() == 11
        assert P.__doc__ == doc
        with pytest.raises(RuntimeError) as e:
            P.probe_boom()
        assert Path(e.traceback[-1].path).name == "probe.py"
    finally:
        for n in ("PROBE_X", "probe_f", "probe_boom"):
            P.__dict__.pop(n, None)


def test_load_part_accepts_bom(app_module, tmp_path, monkeypatch):
    """Agy 審查 2：有些 Windows 編輯器存檔會加 BOM；先 decode 成字串再 compile 會 SyntaxError，給 bytes 才和 import 一樣。"""
    import pipeline as P

    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbf# BOM\nBOM_PROBE = 1\n")
    monkeypatch.setattr(P, "PARTS_DIR", tmp_path)
    monkeypatch.setattr(P, "_PARTS", [])
    try:
        P._load_part("bom")
        assert P.BOM_PROBE == 1
    finally:
        P.__dict__.pop("BOM_PROBE", None)


def test_part_header_is_a_comment():
    """分出去的檔案開頭如果是字串，exec 時會蓋掉 pipeline 的 __doc__，所以寫成註解。"""
    g = {"__doc__": "pipeline"}
    exec(compile('"""part"""\nX = 1\n', "part.py", "exec"), g)  # noqa: S102
    assert g["__doc__"] == "part"
    for n in C.part_names(_text(ROOT / "pipeline.py")):
        assert ast.get_docstring(ast.parse(_text(ROOT / "leihu" / "core" / f"{n}.py"))) is None, n


def test_loaded_parts_match_pipeline_calls(app_module):
    import pipeline as P

    assert C.part_names(_text(ROOT / "pipeline.py")) == P._PARTS


# ---------------------------------------------------------------- 名稱檢查


def test_unresolved_finds_missing_names_and_typos():
    src = ("X = helper()\n\n\n"
           "def f(a):\n    result = a\n    return reslut + len(a) + Y + X\n\n\n"
           "def g():\n    v = 1\n\n    def h():\n        return v\n    return h\n\n\n"
           "class Cls:\n    Z = W\n\n    def m(self):\n        return [q for q in range(3)] + other\n")
    assert C.unresolved(src, "part.py", {"helper", "Y"}) == ["W", "other", "reslut"]


def test_parts_resolve_all_names(app_module):
    """pipeline.py 和每個分出去的檔案，每個作用域用到的全域名稱都在 pipeline 的命名空間或 builtins 裡
    （取代 ruff 的 F821：拆檔後 pipeline.py 用到分出去的名稱，ruff 也看不到）。"""
    import pipeline as P

    for p in [ROOT / "pipeline.py", *(P.PARTS_DIR / f"{n}.py" for n in P._PARTS)]:
        assert C.unresolved(_text(p), str(p), set(vars(P))) == [], p.name


def test_shared_namespace_imports_used_and_names_unique(app_module):
    """取代 ruff 對 pipeline.py 的 F401、F811（拆檔後 import 只有分出去的檔案用到時會誤報）：pipeline.py 模組層級
    import 的名稱，在 pipeline.py 或方式一的檔案裡要用得到；同一個最上層名稱在這些檔案裡只定義一次。"""
    import pipeline as P

    texts = [_text(ROOT / "pipeline.py"), *(_text(P.PARTS_DIR / f"{n}.py") for n in P._PARTS)]
    assert C.unused_imports(texts[0], texts[1:]) == []
    assert C.duplicate_names(texts) == []


def test_unused_imports_finds_leftovers():
    main = "import os\nimport re\nimport sys\nimport json  # noqa: F401  轉出\nfrom __future__ import annotations\n"
    part = "def f():\n    sys = 1\n    return os.sep\n"   # sys 只被寫入、沒被讀，不算用到（Agy 審查 2）
    assert C.unused_imports(main, [part]) == ["re", "sys"]


def test_duplicate_names_counts_imports():
    """Agy 審查 1：重複 import、import 被分出去的檔案裡的定義蓋掉，原本的檢查只算定義、抓不到。"""
    main = "from __future__ import annotations\nimport re\nimport re\nimport os\n\n\ndef a():\n    return 1\n"
    assert C.duplicate_names([main, "def os():\n    return 2\n\n\ndef b():\n    return 3\n"]) == ["os", "re"]
    assert C.duplicate_names(["import os\n", "def a():\n    return 1\n"]) == []


def test_ruff_f821_excluded_only_for_shared_namespace(app_module):
    """ruff 只對 pipeline.py 和方式一的檔案排除 F821（逐檔登記）；方式二的模組、其他檔案照樣檢查。"""
    import tomllib

    import pipeline as P

    ignores = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["ruff"]["lint"]["per-file-ignores"]
    f821 = {k for k, v in ignores.items() if "F821" in v}
    want = {"pipeline.py", *(f"leihu/core/{n}.py" for n in P._PARTS)} if P._PARTS else set()
    assert f821 == want


def test_pipeline_names_complete(app_module):
    """pipeline.py 和分出去的檔案的每個最上層名稱，P.<名稱> 都拿得到；分出去的函式、類別 __module__ 仍是 pipeline；
    同一個名稱不會同時定義在兩個檔案。"""
    import pipeline as P

    files = {"pipeline.py": _text(ROOT / "pipeline.py")}
    files |= {f"leihu/core/{n}.py": _text(P.PARTS_DIR / f"{n}.py") for n in P._PARTS}
    seen: dict[str, str] = {}
    for f, text in files.items():
        for nm in D.defs(text):
            assert nm not in seen or seen[nm] == f, f"{nm} 同時在 {seen.get(nm)} 和 {f}"
            seen[nm] = f
            assert hasattr(P, nm), f"P.{nm}（{f}）"
            if f != "pipeline.py" and isinstance(getattr(P, nm), type(test_pipeline_names_complete) | type):
                assert getattr(P, nm).__module__ == "pipeline", nm


def test_installer_packs_parts():
    """安裝檔要帶 leihu/core/（方式一的檔案不在就啟動失敗）；leihu.nsi 用 File /r 整個 payload，不用改。"""
    build = (ROOT / "installer" / "build.sh").read_text("utf-8")
    assert "cp ../leihu/core/*.py payload/leihu/core/" in build
