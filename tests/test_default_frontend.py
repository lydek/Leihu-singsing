"""fork：/ 預設開新前端（static/v2），/?classic=1 開舊前端；沒建置過新前端時照舊開舊前端。"""

from __future__ import annotations

import pytest


@pytest.fixture
def client(app_module, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("old", "utf-8")
    monkeypatch.setattr(app_module.app, "static_folder", str(tmp_path))
    return app_module.app.test_client(), tmp_path


def test_index_serves_new_frontend_when_built(client):
    c, root = client
    (root / "v2").mkdir()
    (root / "v2" / "index.html").write_text("new", "utf-8")
    r = c.get("/")
    assert r.status_code == 200 and r.data == b"new" and r.content_type.startswith("text/html")
    assert c.get("/?classic=1").data == b"old"


def test_index_falls_back_to_old_frontend_without_build(client):
    c, _ = client
    r = c.get("/")
    assert r.status_code == 200 and r.data == b"old"
