"""狀態、設定、處理佇列的操作、遠端開歌、開啟網址與資料夾。"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, Response, abort, current_app, jsonify, request, send_from_directory

import claude_api as C
import pipeline as P

from .common import RELEASES_URL, VERSION, _jobs_for_ui, _locked, body_field, jobs, json_body, num_arg, resume_steps, submit_unfinished, submit_upgrade, unfinished_steps, vjobs, yt_submit
from .update import UPDATE

bp = Blueprint("system", __name__)


@bp.get("/")
def index():
    # fork：開新前端（frontend/ 建置成 static/v2；舊前端已移除）。
    # 從原始碼直接跑、還沒建置時回一頁說明，不開出空白頁；安裝版裡已經建置好
    v2 = Path(current_app.static_folder) / "v2"
    if (v2 / "index.html").is_file():
        return send_from_directory(v2, "index.html")
    return Response("還沒建置畫面：先在 frontend/ 執行 npm ci && npm run build，再重新整理這一頁。\n", 503, mimetype="text/plain")


# ---------------------------------------------------------------- 狀態與設定

@bp.get("/api/ping")
def ping():
    """桌面視窗用來確認伺服器已經起來（不做任何事，馬上回）。"""
    return jsonify(ok=True)


@bp.get("/api/status")
def status():
    cfg = P.load_config()
    mods = P.module_status()
    q = cfg.get("karaoke_quality", "auto")
    hq = P.hq_status() if (q == "high" or (q == "auto" and mods.get("cuda") and P.hq_vram_ok())) else None   # fork（22）
    vq = cfg.get("vocal_quality", "auto")
    hqv = P.hqv_status() if (vq == "high" or (vq == "auto" and mods.get("cuda") and P.hq_vram_ok())) else None
    if request.args.get("live") == "1":   # 外站網頁的請求在 security._local_only 就擋掉了
        P.live_touch()
    live = P.live_status(cfg)
    live["holding"] = jobs.holding
    live["paused"] = _user_paused()
    import gpu_worker as G  # 不會載入 torch
    fb = G.broken_info()   # fork（第 7 批）：顯示卡處理程式開不起來、暫時改用 CPU 時才有這一欄（狀態列顯示）
    off = [s for s in ("netease", "kugou") if not P.lyric_site_on(s)]   # fork：關掉了歌詞網站才有這一欄（搜尋區列出會去哪找）
    resp = jsonify(**({"gpu_fallback": fb} if fb else {}), **({"lyric_sites_off": off} if off else {}),
                   version=VERSION, root=str(P.ROOT), modules=mods, cuda_note=P.CUDA_NOTE, hq=hq,
                   vram=(P.gpu_info(block=False) or {}).get("vram"), parallel_ok=P.parallel_ok(),
                   hq_model=P.HQ_KARAOKE, hqv=hqv, pitch_algo=P.pitch_algo(cfg), live=live, yt=bool(cfg.get("yt_enabled")),
                   claude_ready=bool(cfg.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")),
                   session_cost=C.session_cost(),
                   remote=dict(REMOTE), yt_pause=dict(P.YT_PAUSE), update=dict(UPDATE), **_jobs_for_ui())
    # 桌面版用來分辨同一份程式、不同資料夾的伺服器（放標頭：不改回應內容的格式）
    resp.headers["X-Leihu-Data"] = quote(str(P.DATA.resolve()))
    return resp


# 遠端開歌：本機的其他程式（例如點歌系統）請練唱畫面打開某首歌並切到指定 KEY。
# 練唱畫面輪詢 /api/status 時看到 seq 變了就照做。
REMOTE = {"seq": 0, "id": None, "key": 0}


_remote_lock = threading.Lock()


@bp.post("/api/remote/open")
def remote_open():
    # 只給本機程式呼叫：瀏覽器裡的網頁送出的請求一定帶 Origin，一律拒絕，
    # 避免任何網站趁你開著練唱台時切換歌曲
    if request.headers.get("Origin"):
        abort(403)
    body = json_body()
    sid = body_field(body, "id", str, "")
    P.song_dir(sid)
    key = num_arg(body.get("key", 0), int, "KEY")   # 1e999（inf）也回 400
    if not -6 <= key <= 6:
        raise P.UserError("KEY 範圍是 ±6")
    with _remote_lock:
        REMOTE.update(seq=REMOTE["seq"] + 1, id=sid, key=key)
        return jsonify(seq=REMOTE["seq"])


UI_PREFS = P.DATA / "ui_prefs.json"   # fork：上游寫在 ROOT，跟著 S28 放使用者資料夾
UI_PREF_KEYS = {"masterVol", "micGain", "lastVol", "overlayStyle", "liveQueue"}
# fork：直播歌詞樣式（/overlay 不帶參數時照這份，改了 OBS 自動套用）、待唱清單（每個視窗共用）也存這裡，
# 不另開路由（路由數是跟上游對照的契約）。這兩個會給 overlay.html、別的視窗讀，先檢查過才存
OV_STYLE_CHOICES = {"lines": {"1", "2", "3", "5"}, "pos": {"top", "center", "bottom"}, "align": {"center", "left"},
                    "font": {"huninn", "kai", "sans"}, "bg": {"none", "green", "black"},
                    "info": {"off", "tl", "tr", "bl", "br"}}


def _clean_overlay_style(v) -> dict:
    if not isinstance(v, dict):
        raise P.UserError("直播歌詞設定的格式不正確")
    out = {}
    for k, x in v.items():
        x = str(x)
        if k in OV_STYLE_CHOICES and x in OV_STYLE_CHOICES[k]:
            out[k] = x
        elif k == "size" and re.fullmatch(r"\d{1,3}", x):
            out[k] = str(min(200, max(16, int(x))))   # 範圍同 overlay.html
        elif k == "color" and re.fullmatch(r"#?[0-9a-fA-F]{6}", x):
            out[k] = x.lstrip("#").lower()
        else:
            raise P.UserError(f"直播歌詞設定的值不正確：{k}")
    return out


def _clean_queue(v) -> list:
    if not (isinstance(v, list) and len(v) <= 500 and all(isinstance(x, str) and P._SONG_ID_RE.fullmatch(x) for x in v)):
        raise P.UserError("待唱清單的歌曲編號不正確")
    return list(dict.fromkeys(v))   # 同一首不重複


_UI_PREF_CLEAN = {"overlayStyle": _clean_overlay_style, "liveQueue": _clean_queue}


def _ui_prefs_read() -> dict:
    """fork：沒有檔案、內容壞掉是空的；讀不到要報錯，不能當成空的（前端讀出待唱清單、改完整份存回，會把清單清掉）。"""
    try:
        d = json.loads(UI_PREFS.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    except OSError as e:
        raise P.UserError(f"{UI_PREFS.name} 讀不到（{e}）") from e
    return d if isinstance(d, dict) else {}   # 內容是 [] 或 null 時 cur[k] = v 會丟 TypeError，設定再也存不了


@bp.get("/api/ui-prefs")
@_locked   # fork：別的視窗正在存檔時讀，Windows 會回 PermissionError
def ui_prefs_get():
    """2.3.4：介面的音量設定（主音量、麥克風增益、各音軌音量），開程式時沿用上次關閉時的值。"""
    return jsonify(_ui_prefs_read())


@bp.post("/api/ui-prefs")
@_locked   # fork：同時拖多個音量拉桿時，讀改寫不互相蓋掉
def ui_prefs_set():
    b = json_body()
    b = {k: _UI_PREF_CLEAN[k](v) if k in _UI_PREF_CLEAN else v for k, v in b.items()}   # 先全部檢查完，不會只存一半
    cur = _ui_prefs_read()
    for k, v in b.items():
        if k in UI_PREF_KEYS:
            cur[k] = v
    P.keep_corrupt(UI_PREFS, lambda d: isinstance(d, dict))   # 壞掉的讀起來是空的，直接存會蓋掉待唱清單和直播歌詞樣式
    P.atomic_write_text(UI_PREFS, json.dumps(cur, ensure_ascii=False))
    return jsonify(ok=True)


@bp.get("/api/config")
def get_config():
    cfg = P.load_config()
    k = cfg.get("anthropic_api_key") or ""
    cfg["anthropic_api_key"] = (k[:7] + "…" + k[-4:]) if len(k) > 12 else ""
    cfg["has_key"] = bool(k or os.environ.get("ANTHROPIC_API_KEY"))
    return jsonify(cfg)


def _balance(v) -> float | None:
    """fork：設定畫面填的餘額（美元），空白是清掉。NaN／無限大寫進 config.json 後 GET /api/config 會輸出 NaN，
    設定畫面打不開；不是數字原本回 500。"""
    if v in (None, ""):
        return None
    try:
        x = round(float(v), 2)
    except (TypeError, ValueError, OverflowError):
        raise P.UserError("餘額格式不正確") from None
    if not math.isfinite(x):
        raise P.UserError("餘額格式不正確")
    return x


# fork（review-refactor-dimensions.md S6）：設定頁下拉選單的選項；空字串＝照舊用預設。
# 不收任意的 HF repo、本機路徑：設定 API 被別的網頁打到時（配合 XSS）可以換掉模型來源
WHISPER_MODELS = ("large-v3-turbo", "large-v3", "medium", "small", "")
# 分離、音高模型同理：只收程式認得、能下載核對的。設定畫面原樣送回目前的值，所以「和目前一樣」也收（手動填的、舊設定檔的值不會讓存檔失敗）
CHOICES = {
    "separation_model": (P.STD_VOCAL, P.HQ_VOCAL),
    "karaoke_model": (P.DEFAULT_CONFIG["karaoke_model"], P.HQ_KARAOKE),
    "hq_vocal_model": tuple(P.HQ_VOCALS),
    "pitch_model": ("auto", "full", "tiny", "urktv"),
    "karaoke_overlap": (2, 4),
}


def _streaming_apps(v) -> list:
    """fork（S6）：直播軟體的處理程序名稱清單；不是字串清單的話，直播偵測對每個名稱 .lower() 會丟例外。"""
    if not (isinstance(v, list) and len(v) <= 100 and all(isinstance(n, str) and 0 < len(n) <= 260 for n in v)):
        raise P.UserError("直播軟體清單格式不正確")
    return v


@bp.post("/api/config")
@_locked
def set_config():
    body = json_body()
    cfg = P.load_config()
    hq_vocal, pitch_model = P.hq_vocal(cfg), cfg.get("pitch_model")
    for k in P.DEFAULT_CONFIG:
        if k not in body:
            continue
        if k == "balance_usd":
            v = _balance(body[k])
            if v != cfg.get("balance_usd"):
                cfg["balance_usd"], cfg["balance_set_at"] = v, (time.time() if v is not None else None)
            continue
        if k == "balance_set_at":
            continue
        if k == "anthropic_api_key":
            v = body_field(body, k, str, "").strip()
            if v == "" or "…" in v:
                if body.get("clear_key"):
                    cfg[k] = ""
                continue
            cfg[k] = v
        elif k == "whisper_model":   # fork（S6）
            if body[k] != cfg.get(k) and (not isinstance(body[k], str) or body[k] not in WHISPER_MODELS):
                raise P.UserError("歌詞辨識模型不正確")
            cfg[k] = body[k]
        elif k == "streaming_apps":   # fork（S6）
            cfg[k] = _streaming_apps(body[k])
        elif k in CHOICES:
            v = body[k]
            if v != cfg.get(k) and (isinstance(v, bool) or not isinstance(v, (str, int)) or v not in CHOICES[k]):
                raise P.UserError(f"設定的值不正確：{k}")
            cfg[k] = v
        else:
            try:   # 1e400 之類存成 Infinity：之後 GET /api/config 不是標準 JSON，前端讀不到設定
                json.dumps(body[k], allow_nan=False)
            except ValueError:
                raise P.UserError(f"設定的值不正確：{k}") from None
            cfg[k] = body[k]
    P.save_config(cfg)
    if cfg.get("pitch_model") != pitch_model:
        P._PITCH_BAD["on"] = False   # 重新選了旋律分析模型：之前失敗過的再試一次
    if P.hq_vocal(cfg) != hq_vocal:
        P._HQ_FAIL["vocal"] = 0   # 換了模型：前一個連續失敗而停用的不算
        if P._uses_hq(cfg, "vocal_quality") and not P.live_status(cfg)["hold"]:
            P.start_hqv_download()   # 馬上開始下載；直播中等下一首歌或下次開程式
    return get_config()


@bp.post("/api/jobs/<jid>/move")
def job_move(jid):
    """調整排隊順序（往前／往後一個）。"""
    delta = num_arg(json_body().get("delta") or 0, int, "delta")
    if not jobs.move(jid, delta):
        raise P.UserError("無法移動（可能已經開始處理）")
    return jsonify(ok=True)


@bp.post("/api/jobs/<jid>/top")
def job_top(jid):
    """移到佇列最前面。"""
    if not jobs.to_front(jid):
        raise P.UserError("無法移動（可能已經開始處理）")
    return jsonify(ok=True)


@bp.get("/api/debug/stacks")
def debug_stacks():
    """疑難排解用：列出每個執行緒目前停在哪一行。"""
    import traceback as tb
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for tid, frame in sys._current_frames().items():
        out.append(f"--- {names.get(tid, tid)}\n" + "".join(tb.format_stack(frame)[-12:]))
    return current_app.response_class("\n".join(out), mimetype="text/plain; charset=utf-8")


@bp.post("/api/jobs/<jid>/cancel")
def job_cancel(jid):
    """停止處理（例如歌詞辨識卡很久）。已經完成的步驟會保留。"""
    q = jobs if jobs.get(jid) else vjobs
    if not q.cancel(jid):
        raise P.UserError("這個工作已經結束了")
    j = q.get(jid) or {}
    if j.get("label") == "youtube":   # 還在排隊的 YouTube 下載被取消：歌名標成「已取消下載」，之後可以重新下載
        gen = P.library_gen()   # 先取：寫入槽拿不到時可能正在接用別的歌曲庫，之後才取會把新歌曲庫當成同一個
        with P.library_write_slot() as w:
            if w:
                _mark_dl_cancelled(j["song"])
        if not w:   # fork（70）：搬移中，搬完再寫到新的位置（不讓這個請求等幾分鐘；不寫的話重開會自動重新下載）
            threading.Thread(target=_mark_dl_cancelled_after_move, args=(j["song"], gen), daemon=True).start()
    return jsonify(ok=True)


def _mark_dl_cancelled(sid: str) -> None:
    try:
        d = P.song_dir(sid)
        if not P.read_meta(d).get("steps", {}).get("import"):
            P.set_dl_state(d, "cancelled")
    except Exception:
        pass


def _mark_dl_cancelled_after_move(sid: str, gen: int = 0) -> None:
    with P.library_writer_since(gen) as same:
        if not same:   # fork（2.3.6 審查）：等的是接用別的歌曲庫：同編號的不是這首
            return
        _mark_dl_cancelled(sid)


def _to_front(sid: str, j: dict) -> tuple[str, str] | None:
    """排隊中的工作移到最前面，回傳 (工作, what)；已經不在排隊就回 None。"""
    if j.get("label") in ("unfinished", "resume"):   # resume：上游 2.3.6 的自動補排，同樣在 LIVE_BACKGROUND
        meta = P.read_meta(P.song_dir(sid))
        steps = resume_steps(meta) if j.get("label") == "resume" else unfinished_steps(meta)
        jid = _reprioritize_unfinished(sid, j["id"], steps)
        return (jid, "process") if jid else None
    return (j["id"], "moved") if jobs.to_front(j["id"]) else None


def _reprioritize_unfinished(sid: str, old: str, steps: list[str] | None = None) -> str | None:
    """fork（複審 P3-4）：「全部歌曲升級高品質分離」排的（和 2.3.6 開程式自動補排的 resume）在 LIVE_BACKGROUND，只移到最前面直播中還是會暫停；
    取消後改用單首優先處理的步驟標籤重排到最前面（unfinished 一律是分離＋旋律）。已經不在排隊就回 None。"""
    if not jobs.cancel(old, queued_only=True):   # 剛好開始了就不動
        if (jobs.get(old) or {}).get("status") == "running":   # Codex r6-2：不能再往下補排一份
            raise P.UserError("這首正在處理中")
        return None
    jid = submit_unfinished(sid, steps or ["separate", "pitch"])
    jobs.to_front(jid)
    return jid


_PRIORITIZE_LOCK = threading.Lock()   # fork（Codex r6-2）：連按兩次時，第二次要看得到第一次重排的工作


@bp.post("/api/songs/<sid>/prioritize")
def prioritize(sid):
    """2.1.1「優先處理」：這首歌排到處理佇列最前面。
    已經在排隊 → 移到最前面；還沒排（沒下載完、沒分離完、旋律沒分析完、還沒升級高品質分離）→ 補排並放最前面。"""
    with _PRIORITIZE_LOCK:
        return _prioritize(sid)


def _prioritize(sid):
    d = P.song_dir(sid)
    meta = P.read_meta(d)
    mine = [j for j in jobs.active() if j.get("song") == sid and j.get("kind") == "process"]

    def moved_to_front(js):
        if any(j["status"] == "running" for j in js):
            raise P.UserError("這首正在處理中")
        for j in js:
            moved = _to_front(sid, j) if j["status"] == "queued" else None
            if moved:
                return jsonify(job=moved[0], what=moved[1])
    # fork：歌詞自動對齊不算：分離、旋律、升級還沒排的照樣補排
    if r := moved_to_front([j for j in mine if j.get("label") != "align"]):
        return r
    st = meta.get("steps") or {}
    if not st.get("import"):
        url = meta.get("source_url")
        if not url:
            raise P.UserError("這首歌沒有音檔，請重新匯入")
        P.YT_PAUSE.update(on=False, reason="")
        P.set_dl_state(d, "queued")
        jid = yt_submit(sid, url)
        what = "download"
    elif not st.get("separate") or not st.get("pitch"):
        steps = [s for s in ("separate", "pitch") if not st.get(s)]
        if not st.get("separate"):
            steps = ["separate", "pitch"]
        jid = submit_unfinished(sid, steps)
        what = "process"
    elif meta.get("separation") == "uvr" and meta.get("vocal_model") != "bs_roformer" \
            and P.hqv_ready() and P.vocal_model(P.load_config()) in P.HQV_SETS:
        jid = submit_upgrade(sid)
        what = "upgrade"
    elif r := moved_to_front(mine):
        return r
    else:
        raise P.UserError("這首已經處理完成，不需要再處理")
    jobs.to_front(jid)
    return jsonify(job=jid, what=what)


@bp.get("/api/jobs/<jid>")
def job(jid):
    q = jobs if jobs.get(jid) else vjobs
    j = q.get(jid)
    if not j:
        abort(404)
    j["ahead"] = q.position(jid)
    return jsonify(j)


@bp.get("/api/usage")
def usage():
    return jsonify(C.summary())


EXTERNAL_URLS = ("https://www.twitch.tv/leihustore", "https://github.com/lydek/Leihu-singsing", RELEASES_URL,
                 # 分享錄音：各平台的發文／上傳頁
                 "https://www.facebook.com", "https://www.instagram.com", "https://x.com/compose/post",
                 "https://www.threads.com")


@bp.post("/api/yt-unlock")
@_locked   # fork：和 set_config 共用設定鎖，讀改寫 config.json 不互相蓋掉
def yt_unlock():
    """開啟 YouTube 下載與歌單批次匯入（存在設定檔裡，之後更新版本也維持開啟）。"""
    cfg = P.load_config()
    cfg["yt_enabled"] = True
    P.save_config(cfg)
    return jsonify(ok=True)


def _user_paused() -> bool:
    """fork：使用者要不要全部暫停。搬移歌曲庫時佇列一定停著，那時看設定裡記的。"""
    return bool(P.load_config().get("queue_paused")) if P.STORAGE.get("held") else jobs.paused


@bp.post("/api/jobs/pause-all")
@_locked   # fork：狀態和設定一起換，搬移結束時才不會只看到換了一半的
def jobs_pause_all():
    """2.1.1「全部暫停」：處理歌曲的工作都先停（處理中的那首在下一個進度點停下、讓出顯示卡）。
    on 省略時切換。錄音評分、匯出、KEY 轉換照常。"""
    body = request.get_json(force=True, silent=True)
    on = body.get("on") if isinstance(body, dict) else None   # 沒有 body、不是物件都當成切換
    on = (not _user_paused()) if on is None else bool(on)
    if P.STORAGE.get("held"):   # fork：搬移還沒做完先記著，搬完才照做；現在就繼續的話，排隊的歌會全部排到搬移前面
        P.save_config({**P.load_config(), "queue_paused": on})
    else:
        jobs.set_paused(on)
    return jsonify(paused=on)


@bp.post("/api/live/override")
def live_override():
    """「直播中也照常處理」：接下來一小時不管直播偵測。"""
    P.live_override(3600)
    return jsonify(ok=True)


@bp.post("/api/open-url")
def open_url():
    """用系統預設瀏覽器開啟開發者頁面（只允許固定的幾個網址）。"""
    url = body_field(json_body(), "url", str, "").rstrip("/")
    if url not in EXTERNAL_URLS:
        raise P.UserError("不允許開啟這個網址")
    import webbrowser
    if not P.spawned("browser", url):
        webbrowser.open(url)
    return jsonify(ok=True)


@bp.post("/api/reveal")
def reveal():
    """在檔案總管裡顯示匯出的檔案（只允許下載資料夾裡的練唱台資料夾）。"""
    path = Path(body_field(json_body(), "path", str, "")).resolve()
    base = (P.downloads_dir() / P.APP_NAME).resolve()
    if base not in path.parents or not path.exists():
        raise P.UserError("找不到這個檔案")
    import subprocess
    if P.spawned("reveal", str(path)):
        pass
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
    return jsonify(ok=True)
