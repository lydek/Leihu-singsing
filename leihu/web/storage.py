"""佔用空間、2.3.0 歌曲庫／模型搬移。"""
from __future__ import annotations

import contextlib
import threading
import time
from pathlib import Path

from flask import Blueprint, jsonify, request

import pipeline as P

from .background import save_queue
from .common import jobs, json_body, vjobs
from .update import UPDATE

bp = Blueprint("storage", __name__)


@bp.get("/api/storage")
def storage():
    return jsonify(P.storage_report())


@bp.post("/api/storage/compact")
def storage_compact():
    """壓縮還沒壓縮過的分軌（三軌降位元，有損）、刪掉不需要的原始檔。排進處理佇列，和處理歌曲不會同時進行。
    以前同一個請求是無損轉換：要明確帶 reduce_stems，更新前就開著的舊頁面才不會沒有警告就變成有損。"""
    b = request.get_json(force=True, silent=True)   # 舊頁面不帶內容：也要看得到下面的說明，不是「請求失敗」
    if not isinstance(b, dict) or b.get("reduce_stems") is not True:
        return jsonify(error="壓縮分軌無法復原，請重新整理頁面後再按一次"), 400
    j = jobs.find("process", "", "compact")
    if j:
        return jsonify(job=j)
    busy = vjobs.song_queued_or_running   # fork（A7）：這首有 KEY 轉換排隊中或執行中就先不壓縮
    before: dict = {}
    jid = jobs.submit("process", "", lambda report: P.compact_library(report, busy, before), label="compact")
    return jsonify(job=jid)


# ---------------------------------------------------------------- 2.3.0 歌曲庫／模型搬移
@bp.get("/api/storage/location")
def storage_location():
    return jsonify(P.storage_info())


# fork（2.3.6 審查）：搬移、接用歌曲庫的檢查和登記一次只讓一個請求做（兩個搬移同時進來會都通過檢查，
# 第二個把「已經暫停」記成原本的狀態，搬完佇列就一直停著）
_STORAGE_OP = threading.Lock()
MOVE_WAIT = 600   # fork（69）：搬移前等 KEY 轉換、背景寫入做完的上限（秒），超過就放棄搬移
ADOPT_WAIT = 30   # 接用現有歌曲庫是畫面上直接等的請求，等短一點


@contextlib.contextmanager
def _library_frozen(report, timeout: float):
    """fork（69）：搬移、接用歌曲庫前擋住新的寫入（HTTP、背景工作、KEY 轉換），等正在寫的做完；超過 timeout 秒
    就放棄（原本 KEY 轉換等 600 秒後照樣開始搬）。主佇列不用等：搬移本身就在主佇列裡，輪到它時其他工作都停了。"""
    P.set_moving(True)
    vjobs.freeze(True)
    try:
        t0 = time.time()
        while any(j["status"] == "running" for j in vjobs.active()) or not P.wait_library_idle(0.5):
            report("等待 KEY 轉換和背景工作寫完", 0.0)
            if time.time() - t0 > timeout:
                raise P.UserError("還有 KEY 轉換或背景工作在寫入歌曲庫，請稍後再試（歌曲庫沒有變動）")
            time.sleep(0.5)
        yield
    finally:
        P.set_moving(False)
        vjobs.freeze(False)


@bp.post("/api/storage/move")
def storage_move():
    """把歌曲庫（和可選的模型）搬到新位置。排進處理佇列：等手上的工作停下來才開始；
    搬移中處理佇列暫停、會寫進歌曲庫的操作先擋住，搬完照使用者最後按的「全部暫停」或「繼續」。"""
    b = json_body()
    target = str(b.get("target") or "").strip()
    what = [k for k in ("library", "models") if b.get(k)]
    if not target:
        raise P.UserError("請選擇或輸入新的位置")
    if not what:
        raise P.UserError("請至少選一項要搬移的東西")
    if not _STORAGE_OP.acquire(blocking=False):
        raise P.UserError("正在處理另一個搬移或切換歌曲庫的要求，請稍後再試")
    try:
        return _submit_move(target, what)
    finally:
        _STORAGE_OP.release()


def _submit_move(target: str, what: list[str]):
    if P.STORAGE["moving"] or jobs.find("storage", "", "move"):
        raise P.UserError("已經在搬移中")
    if UPDATE["state"] in ("downloading", "installing"):   # 安裝檔下載完會關掉程式：搬到一半會留在兩邊各一半
        raise P.UserError("正在更新程式，更新完再搬移")
    if "models" in what and (P.HQ_DL.get("state") == "downloading" or P.HQV_DL.get("state") == "downloading"):
        raise P.UserError("模型還在下載中，下載完成後再搬移")
    with P.CONFIG_LOCK:
        P.STORAGE["held"] = True   # 到 restore() 為止，「全部暫停」「繼續」只記在設定裡（jobs_pause_all）
        jobs.set_paused(True, persist=False)   # 處理中的歌先停下、讓出歌曲庫；暫時的，不寫進設定

    def restore():   # 搬移途中按過「全部暫停」或「繼續」：照使用者最後按的（存在設定裡），不是開始搬移時的狀態
        with P.CONFIG_LOCK:   # 同時按「繼續」時不會讀到舊設定、又停回去
            jobs.set_paused(bool(P.load_config().get("queue_paused")), persist=False)
            P.STORAGE["held"] = False   # 最後才改：/api/status 不拿鎖，中間讀到的還是使用者按的

    def run(report):
        try:
            with _library_frozen(report, MOVE_WAIT):
                # fork（70）：排隊期間可能開始了背景下載模型；搬移中不會再開始新的（_start_download 和 set_moving 同一把鎖）
                if "models" in what and (P.HQ_DL.get("state") == "downloading" or P.HQV_DL.get("state") == "downloading"):
                    raise P.UserError("模型還在下載中，下載完成後再搬移（歌曲庫沒有變動）")
                out = P.move_storage(target, what, report)
            _restart_workers()   # 顯示卡處理程式重開，才會用新的模型位置
            print(f"[storage] 搬移完成：{out}", flush=True)
        finally:
            restore()
    # fork（69）：還沒開始就被停止時，上面先暫停的佇列要恢復（原本會一直停在全部暫停，而且已經寫進設定）
    jid = jobs.submit("storage", "", run, label="move", on_cancel=restore)
    return jsonify(job=jid)


def _cancel_old_download(d: Path) -> None:
    """舊歌曲庫裡排隊中的下載也記成取消，之後接回來重開才不會自己又下載。"""
    try:
        meta = P.read_meta(d)
        if meta and not meta.get("steps", {}).get("import"):
            P.set_dl_state(d, "cancelled")
    except Exception as e:
        P.log_error("cancel old download", e)


@bp.post("/api/storage/adopt")
def storage_adopt():
    """改用已經有歌曲庫的資料夾（換電腦、外接硬碟），不複製檔案。"""
    if not _STORAGE_OP.acquire(blocking=False):
        raise P.UserError("正在處理另一個搬移或切換歌曲庫的要求，請稍後再試")
    try:
        return _adopt()
    finally:
        _STORAGE_OP.release()


def _adopt():
    if P.STORAGE["moving"] or jobs.any_running() or jobs.find("storage", "", "move"):   # fork：排隊中的搬移也算
        raise P.UserError("還有工作在處理，請先按「全部暫停」等它停下來，或等處理完再切換")
    if UPDATE["state"] in ("downloading", "installing"):   # 安裝檔下載完會關掉程式：切換到一半會停在兩邊之間
        raise P.UserError("正在更新程式，更新完再切換")
    b = json_body()
    jobs.freeze(True)   # fork（70）：切換期間主佇列也不開始新的工作（排隊中的評分、匯出會抓住舊路徑）
    try:
        with _library_frozen(lambda *a: None, ADOPT_WAIT):   # KEY 轉換、背景寫入也要等（原本只看主佇列）
            if jobs.any_running():   # 凍結之前就開始的（fork A6）
                raise P.UserError("還有工作在處理，請先按「全部暫停」等它停下來，或等處理完再切換")
            before = P.LIB.resolve()
            out = P.adopt_storage(str(b.get("path") or ""))
            # 排隊中的工作開始時才取路徑：換了歌曲庫還留著，會覆寫新歌曲庫裡同編號的歌（例如備份的那一份）
            if Path(out.get("library") or "").resolve() != before:
                # 換成另一個歌曲庫的次數：等搬移結束才寫的收尾（例如取消下載的記號）看到它變了就不寫（不是同一首歌）。
                # 要在取消工作之前：取消時的收尾（自動對齊的記號）也看它
                P.new_library_gen()
                # fork（2.3.6 審查）：KEY 轉換（vjobs）和整個歌曲庫的工作（壓縮）也是開始時才取路徑，一起取消；
                # 和歌曲庫無關的（例如安裝日文假名套件）照舊排著
                for j in jobs.active():
                    if j["status"] == "queued" and (j["song"] or j["label"] == "compact") \
                            and jobs.cancel(j["id"], queued_only=True) and j["song"] and j["label"] == "youtube":
                        _cancel_old_download(before / j["song"])
                for j in vjobs.active():
                    if j["status"] == "queued":
                        vjobs.cancel(j["id"], queued_only=True)
                jobs.forget_touched()   # 沒處理完的歌在新歌曲庫照樣自動補做
                save_queue(force=True)   # 不等背景那 3 秒：馬上關掉的話，舊工作會在新歌曲庫復活
        _restart_workers()   # 佇列還凍結時關：解凍後才關的話，剛開始的工作用的程式會被殺掉
    finally:
        jobs.freeze(False)
    return jsonify(out)


def _restart_workers():
    """fork（A3）：關掉所有處理程式池，下次用到時重開，才會用新的歌曲庫、模型位置。失敗不影響搬移的結果，但要記下來。"""
    try:
        import gpu_worker as G
        G.shutdown_all()
    except Exception as e:
        P.log_error("搬移後重開處理程式", e)


@bp.post("/api/storage/delete-old")
def storage_delete_old():
    b = json_body()
    if not _STORAGE_OP.acquire(blocking=False):   # 和搬移、接用歌曲庫同時改 storage_old 會互相蓋掉
        raise P.UserError("正在處理另一個搬移或切換歌曲庫的要求，請稍後再試")
    try:
        # 搬移是背景工作，送出後就放開 _STORAGE_OP：排隊中、搬移中都不刪（目的地可能在舊位置底下）
        if P.STORAGE["moving"] or jobs.find("storage", "", "move"):
            raise P.UserError("正在搬移歌曲庫或模型，搬完再刪除舊位置")
        if UPDATE["state"] in ("downloading", "installing"):   # 安裝檔會關掉程式：刪到一半會留下半個資料夾
            raise P.UserError("正在更新程式，更新完再刪除舊位置")
        P.delete_old_storage(str(b.get("path") or ""))
    finally:
        _STORAGE_OP.release()
    return jsonify(ok=True)
