"""本機 HTTP 伺服器：app factory 與 Blueprint。路由的網址、參數、回應都和 2.3.2 相同（契約快照守住）。"""
from __future__ import annotations

import logging
import mimetypes

from flask import Flask, request

import pipeline as P


class _QuietPolls(logging.Filter):
    """畫面每 1～5 秒會來問一次狀態，這些成功的例行請求不寫進 logs/app.log（不然一個月就幾十 MB，
    也蓋掉真正有用的訊息）。失敗的照樣記。"""
    QUIET = ('"GET /api/status', '"GET /api/overlay', '"POST /api/overlay', '"GET /api/hotkeys/', '"GET /static/',
             '"GET /api/ui-prefs', '"POST /api/ui-prefs')

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not (any(q in msg for q in self.QUIET) and ('" 200 ' in msg or '" 304 ' in msg))


logging.getLogger("werkzeug").addFilter(_QuietPolls())


def create_app() -> Flask:
    from . import library, live, lyrics, security, storage, system, takes, update

    # fork：新前端（static/v2）用 ES module 載入；Windows 登錄檔把 .js 設成 text/plain 時瀏覽器會拒絕執行
    mimetypes.add_type("text/javascript", ".js")
    app = Flask("app", static_folder=str(P.ROOT / "static"), static_url_path="/static")   # 名稱沿用拆檔前的 app 模組
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024
    for mod in (security, system, update, storage, library, lyrics, takes, live):
        app.register_blueprint(mod.bp)

    @app.after_request
    def _cache_v2_assets(resp):
        # fork：新前端 build 出來的 static/v2/assets 檔名帶內容 hash，內容一變檔名就變，可以長期快取，免得每次開頁都逐檔再確認
        if request.path.startswith("/static/v2/assets/") and resp.status_code in (200, 304):
            resp.cache_control.no_cache = None
            resp.cache_control.max_age = 31536000
            resp.cache_control.immutable = True
        return resp

    @app.after_request
    def _no_framing(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"   # fork：歌曲、錄音這類檔案不讓瀏覽器自己猜成網頁
        # fork：別的網站把練唱台藏在透明 iframe 裡，可以騙使用者點到刪除、下載；/overlay 只顯示歌詞、沒有按鈕，照舊可以嵌
        if request.path != "/overlay":
            resp.headers["X-Frame-Options"] = "DENY"
            resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        return resp

    return app
