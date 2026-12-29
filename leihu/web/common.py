"""路由共用的狀態與函式：版本、埠號、設定檔鎖、處理佇列、移調與下載排程、檔名。"""
from __future__ import annotations

import math
import os
import threading
import time
from functools import partial

from flask import request

import pipeline as P

VERSION = "2.4.5.1"   # fork：上游版本＋第 4 段 fork 序號


HOST, PORT = "127.0.0.1", int(os.environ.get("LIANTAI_PORT", "8765"))


_SETTINGS_LOCK = P.CONFIG_LOCK   # 設定檔、分類清單：讀出→修改→存回 之間不讓別的請求插進來


def _locked(fn):
    import functools

    @functools.wraps(fn)
    def wrap(*a, **k):
        with _SETTINGS_LOCK:
            return fn(*a, **k)
    return wrap


jobs = P.Jobs(live_safe=True, pipeline=True)   # 分離、分析、辨識：直播中暫停，不搶顯示卡
P.ALIGN_SUBMIT = partial(jobs.submit, "process", label="align")


vjobs = P.Jobs(wait_for=lambda st: jobs.stems_busy(st["song"]) or st["song"] in P.COMPACTING)   # 移調／變速另外排隊：不會被分軌、評分卡住，也不會卡住它們
# fork（D6）：同一首歌正在重寫分軌時，這首的移調先等（不然會讀到寫到一半的分軌）


UI_QUEUE_SHOWN = 30


def _jobs_for_ui() -> dict:
    """畫面每秒會問一次進度。排隊的歌有好幾百首時，只送前 30 首（其餘只給數量），
    不然每秒都要傳、畫面也要重畫幾百列，介面會變得很卡。"""
    out, queued = [], 0
    for j in jobs.active() + vjobs.active():
        if j["status"] == "queued" and j["kind"] == "process":
            queued += 1
            if queued > UI_QUEUE_SHOWN:
                continue
        out.append(j)
    return {"jobs": out, "queued_total": queued}


def prerender_key(sid: str) -> str | None:
    """這首歌有預設 KEY（例如表單的 -4）時，先把那個 KEY 的移調版本做好，打開就能直接唱。"""
    d = P.song_dir(sid)
    meta = P.read_meta(d)
    key = meta.get("key") or 0
    use_variant(sid)
    if not key or not meta.get("steps", {}).get("separate") or P.variant_ready(d, key, 1.0):
        return None
    label = f"{key}:1.0"
    return vjobs.find("variant", sid, label) or vjobs.submit(
        "variant", sid, lambda report: P.step_variant(P.song_dir(sid), key, 1.0, report), label=label)  # 開始時才取路徑（搬移歌曲庫）


def after_process(sid: str) -> None:
    """一首歌處理完：先做好預設 KEY 的移調版本；合音多的歌，依設定自動排一次精細分離（排在佇列最後）。"""
    meta = P.read_meta(P.song_dir(sid))
    if meta.get("fine_suggest") and not meta.get("fine_done") and P.load_config().get("auto_fine", True):
        queue_fine(sid)   # 精細分離完才做移調版本（重新分離會清掉舊的移調版本）
    else:
        prerender_key(sid)


def queue_fine(sid: str) -> str:
    jid = jobs.find("process", sid, "fine")
    if jid:
        return jid
    P.update_meta(P.song_dir(sid), fine_queued=True)
    job = P.fine_job(sid, after=prerender_key)

    def run(report):
        try:
            job(report)
        except P.JobDeferred:
            raise   # 直播中先延後：還在佇列裡，標記保留
        except BaseException:
            P.update_meta(P.song_dir(sid), fine_queued=False)   # 失敗或取消：不要一直顯示「排隊中」
            raise
    return jobs.submit("process", sid, run, label="fine")


# fork：每種處理工作只有一個送出的函式，按鈕、背景掃描、重開後排回（background._resubmit）都用它，
# 做完的收尾才會一樣。種類的性質（直播中暫停、排不排回等）在 pipeline 的 JOB_KINDS。
# 例外：主唱補回（leadfix）只有背景掃描會排，做法依掃描結果不同，留在 background；align、compact 只有一個按鈕，留在路由

def _prerender_after(sid: str, where: str) -> None:
    """重新分離會清掉舊的移調版本：重做預設 KEY 的版本。失敗不影響這首歌已經處理好。"""
    try:
        prerender_key(sid)
    except Exception as e:
        P.log_error(f"{where} prerender", e)


def submit_all(sid: str) -> str:
    """整首處理（匯入音檔）。"""
    proc = P.process_song(sid, ["import", "separate", "pitch", "lyrics"])

    def run(report):
        proc(report)
        try:
            after_process(sid)
        except Exception as e:   # 移調預跑等後續工作失敗，不影響這首歌已經處理好
            P.log_error("after_process", e)
    return jobs.submit("process", sid, run, label="all")


_STARTED_WITH: dict[tuple[str, str], tuple] = {}   # （歌曲、標籤）→ 最近一次開始做時的選擇


def _choices(sid: str) -> tuple:
    """使用者選的、開始做才讀的設定：合唱模式（自動切換的不算）、這首的辨識語言。"""
    meta = P.read_meta(P.song_dir(sid))
    return P.user_vocal_mode(meta) and meta.get("vocal_mode"), meta.get("lyrics_language")


def _same_job(sid: str, label: str) -> str | None:
    """使用者按了重做：同樣的已經在排隊就用那一個。fork：已經開始做的，之後改了選擇就要再排一次，不然做出來的是舊的。"""
    jid = jobs.find("process", sid, label, ("queued",))
    if not jid and _STARTED_WITH.get((sid, label)) == _choices(sid):
        jid = jobs.find("process", sid, label, ("running",))
    return jid


def redo_steps(sid: str, steps: list[str]) -> str:
    return _same_job(sid, ",".join(steps)) or submit_steps(sid, steps)


def submit_steps(sid: str, steps: list[str]) -> str:
    """使用者要求重做的步驟，標籤就是步驟。沒處理完的歌要補做用 submit_unfinished（做完會順便找歌詞）。"""
    proc = P.process_song(sid, steps)

    def run(report):
        _STARTED_WITH[sid, ",".join(steps)] = _choices(sid)
        proc(report)
        if "separate" in steps:
            _prerender_after(sid, "submit_steps")
    return jobs.submit("process", sid, run, label=",".join(steps))


# fork：缺高品質模型時訊息裡的下載量：（只缺人聲的 MB，人聲和主唱兩個都缺）
_VOCAL_DL = {P.HQ_VOCAL: ("640", "約 1.5 GB"), P.HQ_VOCAL_ANVUEW: ("200", "約 1.1 GB"), P.HQ_VOCAL_AVG: ("840", "約 1.8 GB")}


def require_hq_vocal() -> None:
    """現在會用高品質人聲分離模型才升級得了；不會用就丟 UserError 說明原因。按下按鈕和輪到這首時都檢查。"""
    # fork（2.4.0.1 審查）：先看顯示卡再下載；沒有顯示卡或記憶體不夠時 vocal_model 永遠不會選高品質，
    # 上游先下載約 640 MB 的模型才擋，是白下載（load_config 一律是 auto，_uses_hq 只看這兩項）
    why = ("沒有偵測到顯示卡" if not P.cuda_ok() else
           f"顯示卡記憶體不到 {P.HQ_MIN_VRAM / 1e9:.0f} GB" if not P.hq_vram_ok() else "")
    if not why:
        if not P.hqv_ready():
            P.start_hqv_download()
            size = _VOCAL_DL[P.hq_vocal(P.load_config())][0]
            raise P.UserError(f"高品質人聲分離模型（約 {size} MB）還在下載，下載完成後再按一次")
        if P.vocal_model(P.load_config()) not in P.HQV_SETS:
            # fork（2.4.0 審查）：模型已經下載好、顯示卡也夠，剩下的原因只有連續失敗先停用（vocal_model）
            why = "高品質人聲分離模型這次開程式已經連續失敗，先停用；重開程式會再試"
    if why:
        raise P.UserError(f"目前不會用高品質模型（{why}），升級高品質分離不會有差別")


def _cancel_queued_upgrades() -> int:
    n = 0
    for j in jobs.in_order():
        if j.get("kind") == "process" and j.get("label") == "upgrade" and j.get("status") == "queued":
            n += jobs.cancel(j["id"], queued_only=True)
    return n


def submit_upgrade(sid: str, auto: bool = False) -> str:
    """用高品質模型重新分離＋分析旋律（歌詞、錄音不動）。auto：直播中先用輕量模型的歌，下播後自動補做。"""
    proc = P.process_song(sid, ["separate", "pitch"])

    def run(report):
        # 排隊期間高品質停用了，或模型檔壞掉正在重新下載：做了也只是標準模型
        if auto:
            cfg = P.load_config()
            if P.hq_disabled(cfg) or not P.hq_models_ready(cfg):
                return   # live_light 標記留著，下次開程式再補做
        else:
            try:
                require_hq_vocal()   # 只看人聲：主唱／合音模型停用時照做，人聲還是會變好
            except P.UserError as e:
                # 後面排的也都做不了：一起取消，整批只留這一則說明，不要幾百首各顯示一次錯誤
                n = _cancel_queued_upgrades()
                raise P.UserError(f"{e}。這首沒有重做" + (f"，後面排隊的 {n} 首升級高品質分離也取消了" if n else "")
                                  + "；重開程式不會自動補排，可以用時到設定按「全部歌曲升級高品質分離」") from e
        proc(report)
        _prerender_after(sid, "submit_upgrade")
    return jobs.submit("process", sid, run, label="upgrade")


def submit_back(sid: str) -> str:
    """把指定為合音的段落套用到目前的分軌，再重新分析旋律。"""
    return jobs.submit("process", sid, P.back_ranges_job(sid, after=prerender_key), label="back")


def submit_unfinished(sid: str, steps: list[str], label: str | None = None) -> str:
    """2.3.5：補做沒處理完的歌（分離、旋律），做完如果還沒有歌詞，就上網找歌詞並套用最相符的版本。
    以前重開練唱台時佇列不會保存，匯入到一半的歌會一直停在「旋律未完成」「無歌詞」。
    label（fork，Codex r5-5）：「全部歌曲升級高品質分離」批次排的用 "unfinished"（在 LIVE_BACKGROUND，直播中暫停）；
    使用者按單首優先處理的照舊用步驟當標籤，直播中照樣做。2.3.6 開程式後自動補排的用 "resume"（上游，同樣直播中暫停）。"""
    proc = P.process_song(sid, steps)

    def run(report, sid=sid, proc=proc):
        _STARTED_WITH[sid, label or ",".join(steps)] = _choices(sid)   # fork：同 submit_steps
        proc(report)
        d = P.song_dir(sid)
        meta = P.read_meta(d)
        if not (d / "lyrics.lrc").exists() and not meta.get("lyrics_source") and not meta.get("lyrics_pending"):
            try:
                P.search_lyrics_later(d, P.load_config(), apply_first=True)
            except Exception as e:
                P.log_error("search_lyrics_later", e)
        prerender_key(sid)
    return jobs.submit("process", sid, run, label=label or ",".join(steps))


def resume_steps(meta: dict) -> list[str]:
    """fork（2.3.6 審查）：自動補做（resume）時，已經用 AI 分離完、只差旋律的歌只補旋律。上游一律重新分離：
    直播中會用 CPU＋標準模型蓋掉已經做好的高品質分軌。"""
    st = meta.get("steps") or {}
    return ["pitch"] if st.get("separate") and meta.get("separation") == "uvr" else ["separate", "pitch"]


def unfinished_steps(meta: dict) -> list[str]:
    """fork（2.3.6 審查）：「全部歌曲升級高品質分離」的補做（unfinished）是要重新分離，但已經用高品質人聲分離模型分離完、
    只差旋律的歌只補旋律（直播中按優先處理會用 CPU 標準模型重新分離，蓋掉高品質分軌）。"""
    st = meta.get("steps") or {}
    done = st.get("separate") and meta.get("separation") == "uvr" and meta.get("vocal_model") == "bs_roformer"
    return ["pitch"] if done else ["separate", "pitch"]


_YT_LOCK = threading.Lock()


def yt_submit(sid: str, url: str) -> str:
    # fork：已經排了就用那一份（剛開程式時，背景排回佇列可能先排到剛加入的歌）；查和排在同一把鎖內，同時按兩次也只排一份
    with _YT_LOCK:
        return jobs.find("process", sid, "youtube") or jobs.submit(
            "process", sid, P.youtube_job(sid, url, after=after_process), label="youtube")


def apply_sheet(sid: str, info: dict, batch_cat: str | None = None) -> None:
    """把表單的歌手、曲名、KEY、語言（＋分類）寫進歌曲資料。曲名有填就鎖住，下載完不會被 YouTube 標題蓋掉。"""
    d = P.song_dir(sid)
    meta = P.read_meta(d)
    ch: dict = {}
    if info.get("song"):
        ch.update(title=str(info["song"])[:120], title_locked=True)
    if info.get("artist"):
        ch["artist"] = str(info["artist"])[:80]
    if info.get("key") is not None:
        k = P.parse_key(info["key"])
        if k is not None and k != (meta.get("key") or 0):
            ch.update(key=k, key_set_at=time.time())
    if info.get("lang") in ("zh", "ja", "en", "ko", "yue"):
        ch["lyrics_language"] = info["lang"]
    raw = info.get("category")   # 表單來的分類：只收文字，長度同新增分類（存進 categories.json 的非文字會讓歌單匯出 500）
    sheet_cat = raw.strip()[:30] if isinstance(raw, str) and raw.strip() else None
    cat = batch_cat or (sheet_cat if not meta.get("category") else None)
    if cat:
        try:
            with _SETTINGS_LOCK:
                cats = P.load_categories(strict=True)
                if cat not in cats:
                    P.save_categories(cats + [cat])
        except (P.UserError, OSError) as e:   # fork：分類清單存不了，歌曲照樣匯入、記著分類；停在這裡會留下沒排到下載的歌
            P.log_error("分類清單沒有存到", e)
        ch["category"] = cat
    if ch:
        P.update_meta(d, **ch)
        if meta.get("dl_state"):   # 還沒下載完：歌名後面繼續標（排隊下載）等狀態
            P.set_dl_state(d, meta["dl_state"])


def _downloading(sid: str) -> bool:
    return jobs.song_queued_or_running(sid)   # fork（A7）


def queue_max(sid: str) -> str:
    """1.6.5：高品質分離（高品質模型＋最精細設定），再重新分析旋律、重新辨識歌詞。
    合唱、合音多的歌，標準處理常把合音算進主唱，旋律線和辨識都會亂；這個選項最慢但最乾淨。
    目前使用的線上／匯入歌詞不會被覆蓋（辨識結果另外保存，可以在歌詞面板切換）。"""
    # fork（2.4.2.1 實測）：有顯示卡時人聲也用高品質模型，兩個都要下載好再做。原本只等主唱／合音模型（約 900 MB），
    # 再按一次時人聲模型才開始下載，這首的人聲就用了標準模型
    vocal = P._uses_hq(P.load_config(), "vocal_quality")
    if not P.hq_ready() or (vocal and not P.hqv_ready()):
        P.start_hq_download()
        if vocal:
            P.start_hqv_download()
        only, both = _VOCAL_DL[P.hq_vocal(P.load_config())]
        size = both if vocal and not P.hq_ready() and not P.hqv_ready() else f"約 {only} MB" if P.hq_ready() else "約 900 MB"
        raise P.UserError(f"高品質分離模型（{size}）還在下載，進度顯示在歌曲庫上方，下載完成後再按一次")
    if jid := _same_job(sid, "max"):
        return jid
    proc = P.process_song(sid, ["separate", "pitch", "lyrics"],
                          cfg_override={"karaoke_quality": "high", "karaoke_overlap": 4})

    def run(report):
        _STARTED_WITH[sid, "max"] = _choices(sid)
        proc(report)
        P.update_meta(P.song_dir(sid), fine_suggest=False, fine_done=True, fine_queued=False)
        try:
            prerender_key(sid)   # 重新分離會清掉舊的移調版本，重做預設 KEY 的版本
        except Exception as e:
            P.log_error("queue_max prerender", e)
    return jobs.submit("process", sid, run, label="max")


def num_arg(value, cast, what: str):
    """fork（A8）：請求裡的數字用這個轉；不是數字丟 UserError（400，說哪個欄位），不是 500。
    不加全域的 ValueError → 400：程式自己的 ValueError 會被說成使用者輸入錯誤。"""
    try:
        v = cast(value)
    except (TypeError, ValueError, OverflowError):
        raise P.UserError(f"{what} 格式不正確") from None
    if isinstance(v, float) and not math.isfinite(v):   # "nan"、"inf" 轉得成 float，之後算時間才炸成 500
        raise P.UserError(f"{what} 格式不正確")
    return v


def json_body() -> dict:
    """請求的 JSON 物件；送來的是陣列、字串之類丟 UserError（400），不是到 .get 才炸成 500。"""
    b = request.get_json(force=True)
    if b is None:   # JSON 的 null：和沒有欄位一樣
        return {}
    if not isinstance(b, dict):   # 先判斷再補 {}：不然 []、false、0、"" 會被 `or {}` 當成空物件放行
        raise P.UserError("請求格式不正確")
    return b


def body_field(body: dict, key: str, kind, default):
    """JSON 欄位：沒有或空值用 default；型別不對丟 UserError（400）。kind 同 isinstance 的第二個參數。"""
    v = body.get(key)
    if v is None or v == "":
        return default
    if not isinstance(v, kind):
        raise P.UserError(f"{key} 格式不正確")
    return v


# ---------------------------------------------------------------- 音訊與移調

def _key_speed():
    try:
        body = json_body() if request.is_json else {}
        key = int(request.args.get("key", body.get("key", 0)))
        speed = float(request.args.get("speed", body.get("speed", 1)))
    except (TypeError, ValueError, OverflowError):   # OverflowError：key=1e999（JSON 讀成 inf）
        raise P.UserError("KEY 或速度格式不正確")
    if not -6 <= key <= 6 or not 0.5 <= speed <= 1.5:
        raise P.UserError("KEY 範圍是 ±6，速度範圍是 50%–150%")
    return key, round(speed, 2)


_VARIANT_USED: dict[str, float] = {}   # 歌曲編號 → 最近一次用到移調／變速版本的時間（清理時不刪正在用的）


def use_variant(sid: str) -> None:
    """fork：要用移調版本前先記下，再看版本在不在：清理不會在中間把它移走（P.clean_song）。"""
    with P.VARIANT_LOCK:
        _VARIANT_USED[sid] = time.time()


def _no_store(resp):
    """音檔本來就在這台電腦上：不要讓內建瀏覽器再存一份到自己的快取（每開一首歌會多寫幾十 MB）。"""
    resp.headers["Cache-Control"] = "no-store"
    return resp


_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _safe_name(name: str) -> str:
    import re
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', " ", name).strip(" .") or "歌詞"   # 控制字元 Windows 檔名也不能用
    if name.split(".")[0].rstrip().upper() in _RESERVED_NAMES:   # Windows 裝置名稱（加副檔名的 CON.lrc 也不行）：前面加底線
        name = "_" + name
    return name[:80]


RELEASES_URL = "https://github.com/lydek/Leihu-singsing/releases/latest"   # fork：更新與下載頁都指向 fork（授權要求的原作來源見 LICENSE.md）
