"""2.3.5.1 審查問題的回歸測試。每段標題是問題編號。"""

from __future__ import annotations

import shutil

import pytest

# ---------------------------------------------------------------- F2、F3、R3、L4：檔案與匯入


def test_f2_corrupt_file_backups_are_ignored_by_git():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in ("config.json", "usage.json", "setlist.json"):
        r = subprocess.run(["git", "check-ignore", "-q", f"{name}.20260101-000000-abcdef.bad"], cwd=root)
        assert r.returncode == 0, name


@pytest.fixture
def setlist(app_module):
    from leihu.web import live

    old = "20200101-000000.json"
    live.SETLIST_DIR.mkdir(parents=True, exist_ok=True)
    yield live, old
    live.SETLIST_PATH.unlink(missing_ok=True)
    shutil.rmtree(live.SETLIST_DIR, ignore_errors=True)
    for p in live.SETLIST_PATH.parent.glob("setlist.json.*.bad"):
        p.unlink()
