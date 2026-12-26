"""fork：新前端 build 出來的 static/v2/assets 檔名帶內容 hash，可以長期快取；其他靜態檔照舊每次再確認。"""

from __future__ import annotations

from flask import Response


def _headers(app, path):
    with app.test_request_context(path):
        return app.process_response(Response("x")).cache_control


def test_hashed_v2_assets_are_cached_long(app_module):
    cc = _headers(app_module.app, "/static/v2/assets/App-IPPhE-1W.js")
    assert cc.max_age == 31536000 and cc.immutable and not cc.no_cache


def test_other_static_files_keep_default_caching(app_module):
    for path in ("/static/v2/index.html", "/static/style.css", "/static/fonts/jf-openhuninn-2.1.ttf", "/api/status"):
        cc = _headers(app_module.app, path)
        assert cc.max_age is None and not cc.immutable, path
