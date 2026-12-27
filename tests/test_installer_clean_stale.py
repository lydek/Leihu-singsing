"""installer.clean_stale：只刪「沒有任何已安裝套件擁有」的殘留檔，擁有的 torch 檔不能動。"""

from __future__ import annotations

import importlib.metadata as md
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def installer(tmp_path, monkeypatch):
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_stale", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "SP", tmp_path / "sp")
    monkeypatch.setattr(mod, "say", lambda *a, **k: None)
    (tmp_path / "sp").mkdir()
    yield mod
    mod.LOG.close()


def test_every_top_level_module_is_packed_and_uninstalled():
    """最外層新增一支 .py：安裝檔要帶（不然裝好的程式打不開），解除安裝和全新重裝要刪（project-audit-2.4.4.2.md M11）。"""
    out = subprocess.run(["git", "ls-files", ":(glob)*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    names = set(out.split())
    assert "app.py" in names
    assert set(re.findall(r"\.\./(\w+\.py)\b", (ROOT / "installer" / "build.sh").read_text("utf-8"))) == names
    assert set(re.findall(r'Delete "\$INSTDIR\\(\w+\.py)"', (ROOT / "installer" / "leihu.nsi").read_text("utf-8"))) == names


def test_every_package_and_static_file_is_packed():
    """leihu 多一個子套件、static 多一個檔案：安裝檔也要帶，不然只有從原始碼跑才正常。"""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "leihu", "static"],
                         cwd=ROOT, capture_output=True, check=True).stdout.decode()
    files = [f for f in out.split("\0") if f]
    assert "leihu/web/library.py" in files and "static/help.html" in files
    globs = re.findall(r"\.\./((?:leihu|static)/[\w./*-]+)", (ROOT / "installer" / "build.sh").read_text("utf-8"))
    assert [f for f in files if not any(PurePosixPath(f).match(g) for g in globs)] == []


class _Dist:
    def __init__(self, files):
        self.files = files


def _touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    return p


def test_clean_stale_keeps_owned_removes_orphans(installer, monkeypatch):
    sp = installer.SP
    owned = _touch(sp / "torch" / "lib" / "c10.dll")
    orphan = _touch(sp / "torch" / "lib" / "old_cudnn.dll")
    cache = _touch(sp / "torch" / "__pycache__" / "x.pyc")
    nv = _touch(sp / "nvidia" / "cu12" / "old.dll")   # nvidia 沒人擁有也照清
    monkeypatch.setattr(md, "distributions", lambda: [_Dist([Path("torch/lib/c10.dll")]), _Dist(None)])
    installer.clean_stale()
    assert owned.exists() and cache.exists()
    assert not orphan.exists() and not nv.exists()


def test_clean_stale_skips_top_folder_nobody_owns(installer, monkeypatch):
    """torch 資料夾裡沒有任何擁有的檔案（不是 pip 裝的）：整個不碰。"""
    f = _touch(installer.SP / "torch" / "lib" / "mine.dll")
    monkeypatch.setattr(md, "distributions", lambda: [_Dist([Path("numpy/__init__.py")])])
    installer.clean_stale()
    assert f.exists()


def test_clean_stale_removes_tilde_leftovers_and_empty_dirs(installer, monkeypatch):
    sp = installer.SP
    _touch(sp / "~orch" / "a.dll")
    _touch(sp / "torch" / "keep.py")
    _touch(sp / "torch" / "gone" / "old.dll")
    monkeypatch.setattr(md, "distributions", lambda: [_Dist([Path("torch/keep.py")])])
    installer.clean_stale()
    assert not (sp / "~orch").exists()
    assert not (sp / "torch" / "gone").exists() and (sp / "torch" / "keep.py").exists()
