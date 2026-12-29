"""fork：/ 開新前端（static/v2）；舊前端已移除，沒建置過新前端時回 503 和建置說明，不開出空白頁。"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(app_module, monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.app, "static_folder", str(tmp_path))
    return app_module.app.test_client(), tmp_path


def test_index_serves_new_frontend_when_built(client):
    c, root = client
    (root / "v2").mkdir()
    (root / "v2" / "index.html").write_text("new", "utf-8")
    r = c.get("/")
    assert r.status_code == 200 and r.data == b"new" and r.content_type.startswith("text/html")
    assert c.get("/?classic=1").data == b"new"   # 舊前端的網址照樣開新前端


def test_index_explains_how_to_build_without_build(client):
    c, root = client
    (root / "index.html").write_text("old", "utf-8")   # 舊前端留下的檔案不會再被開出來
    r = c.get("/")
    assert r.status_code == 503 and r.content_type.startswith("text/plain")
    assert "npm ci && npm run build" in r.get_data(as_text=True)


def test_installer_drops_legacy_frontend_on_update():
    """第 4 階段 Codex 審查：安裝檔不帶舊前端；「更新」（含程式內更新的 /S）走 keep、不清 static，舊版留下的要另外刪。"""
    assert "static/index.html" not in (ROOT / "installer" / "build.sh").read_text("utf-8")
    assert "static/app.js" not in (ROOT / "installer" / "build.sh").read_text("utf-8")
    nsi = (ROOT / "installer" / "leihu.nsi").read_text("utf-8")
    keep, copy = nsi.index("\n  keep:"), nsi.index("!insertmacro CopyProgram")
    for f in ("index.html", "app.js"):
        assert keep < nsi.index(f'Delete "$INSTDIR\\static\\{f}"') < copy, f
