"""只給本機用的檢查（Host、Origin、功能開關、搬移中擋寫入）與錯誤格式。"""
from __future__ import annotations

import sys

from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException

import pipeline as P

from .common import PORT

bp = Blueprint("security", __name__)


@bp.app_errorhandler(P.UserError)
def user_error(e):
    return jsonify(error=str(e)), 409 if isinstance(e, P.LyricsChanged) else 503 if isinstance(e, P.LibraryMissing) else 400


@bp.app_errorhandler(HTTPException)
def http_error(e):
    """fork（S15）：404、405 等也回 {error}，不回 HTML；狀態碼和 Allow 等標頭照舊。"""
    resp = e.get_response()
    resp.set_data(current_app.json.dumps({"error": f"請求失敗（{e.code}）"}))
    resp.content_type = "application/json"
    return resp


@bp.app_errorhandler(Exception)
def unhandled_error(e):
    """fork（S15）：沒處理到的例外回 500 {error}。traceback 照舊經 app.logger 寫進 app.log，另記 log_error。"""
    current_app.log_exception(sys.exc_info())
    P.log_error(f"{request.method} {request.path}", e)
    return jsonify(error="請求失敗（500）"), 500


@bp.before_app_request
def _local_only():
    """練唱台只給這台電腦自己的畫面和程式用。
    瀏覽器裡其他網站的網頁可以對 127.0.0.1 送出 POST（不需要預檢的簡單請求），
    不擋的話任何網站都能趁練唱台開著時改設定、加下載、清歌單；所以：
    1. Host 不是本機位址的一律拒絕（防 DNS rebinding）；
    2. 會改資料的請求（非 GET）如果帶了 Origin，必須是練唱台自己；
    3. 別的網站用 <img>、<script> 打 /api/ 的 GET 也拒絕（瀏覽器會帶 Sec-Fetch-Site；本機的其他程式不帶，照常算）。
       不擋的話可以一直打 /api/status?live=1，讓背景工作一直暫停。"""
    host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        abort(403)
    if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        mine = {f"http://{h}{'' if PORT == 80 else f':{PORT}'}" for h in ("127.0.0.1", "localhost")}
        if origin and origin.rstrip("/").lower() not in mine:   # fork：埠是 80 時瀏覽器送的 Origin 不帶埠號
            abort(403)
        # 2.3.0 搬移歌曲庫中：會寫進歌曲庫的操作先擋住（不然搬完會少掉這段時間的修改）
        if request.path in YT_GATED and not P.load_config().get("yt_enabled"):
            raise P.UserError("這個功能尚未開啟")
        # fork（69）：搬移開始前已經進來的寫入請求算寫入者，搬移等它們做完才複製；搬移中進來的照舊擋住
        if request.path.startswith(MOVE_BLOCK):
            w = P.library_writer(wait=False)
            w.__enter__()   # 搬移中丟 UserError
            if request.path.endswith(LONG_READS):   # fork：只連網、最後才寫的長請求不佔整段，寫回時才登記
                w.__exit__(None, None, None)
            else:
                g.library_writer = w


@bp.teardown_app_request
def _library_writer_done(_exc):
    w = g.pop("library_writer", None)
    if w is not None:
        w.__exit__(None, None, None)


# 2.3.1：YouTube 下載、歌單批次匯入要先開啟（點左上標題五下）才能用
YT_GATED = ("/api/youtube", "/api/youtube/resolve", "/api/youtube/batch", "/api/youtube/sheet", "/api/sheet-template")


MOVE_BLOCK = ("/api/songs", "/api/youtube", "/api/upgrade", "/api/categories", "/api/sheet",
              "/api/notes")   # fork（2.4.2 同步）：上游 2.4.1 的「清除所有說明」會改每首歌的 meta
# fork：解析網址、讀歌單（不寫歌曲庫）、Claude 對時與練唱建議（等回覆 10–60 秒，handler 寫回時自己登記）
LONG_READS = ("/api/youtube/resolve", "/api/youtube/sheet", "/claude/align", "/claude/coach")
