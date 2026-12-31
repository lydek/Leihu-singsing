"""程式內更新：查 GitHub 最新版本、下載並執行安裝檔。"""
from __future__ import annotations

import contextlib
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from flask import Blueprint, jsonify, request

import pipeline as P

from .common import RELEASES_URL, VERSION

bp = Blueprint("update", __name__)


# GitHub 上有比較新的版本時，latest 是新版的版本號。can_install＝可以在程式裡一鍵更新；
# state：""、downloading（下載安裝檔中，progress 0～1）、installing（已啟動安裝檔）、error
UPDATE = {"latest": None, "url": RELEASES_URL, "can_install": False, "state": "", "progress": 0.0, "error": ""}


_UPDATE_ASSET: dict = {}   # 新版安裝檔：name、url、size、digest


_update_lock = threading.Lock()


_claude_now: set[str] = set()   # 還在等 Claude 的付費請求（_update_lock 保護）


@contextlib.contextmanager
def claude_request(*fields: str):
    """fork：等付費的 Claude 結果時不能更新（安裝會關掉程式），更新中也不送新的請求。
    同一首歌的對齊、同一筆錄音的建議一次只送一個：兩個視窗都按、或重新整理後又按，會付兩次錢，後回來的建議還會蓋掉先回來的。
    fields：除了網址，JSON 的哪幾欄不同才算不同的請求。畫面有各自的檢查，但管不到別的視窗。"""
    body = request.get_json(force=True, silent=True)
    key = repr((P.library_gen(), request.path, *(body.get(f) for f in fields if isinstance(body, dict)))).casefold()   # Windows 檔名不分大小寫
    with _update_lock:
        if UPDATE["state"] in ("downloading", "installing"):
            raise P.UserError("正在更新，裝好會自動關閉再開啟：更新完再試")
        if key in _claude_now:
            raise P.UserError("這個已經送給 Claude 了，請等它回應")
        _claude_now.add(key)
    try:
        yield
    finally:
        with _update_lock:
            _claude_now.discard(key)


ASSET_PREFIX = "https://github.com/lydek/Leihu-singsing/releases/download/"


def _ver(s: str) -> tuple:
    # fork 的版號有 4 段（2.3.2.1）：只看前 3 段的話 fork 的新版會被當成和 2.3.2 一樣
    return tuple(int(x) for x in re.findall(r"\d+", s)[:4])


def _installed_copy() -> bool:
    """是用安裝檔裝的（有內建的 Python 和解除安裝程式）。開發用的原始碼資料夾不做自動更新。
    測試版（.test-install）也不做：更新會裝上正式版的安裝檔，寫正式版的登錄檔與捷徑。"""
    return sys.platform == "win32" and (P.ROOT / "python" / "pythonw.exe").exists() \
        and (P.ROOT / "uninstall.exe").exists() and not (P.ROOT / ".test-install").exists()


def check_update() -> None:
    """啟動時到 GitHub 查一次最新版本，有新版就在畫面上方提示。沒網路或查不到就什麼都不顯示。"""
    time.sleep(5)
    try:
        r = P._http_json("https://api.github.com/repos/lydek/Leihu-singsing/releases/latest",
                         {"Accept": "application/vnd.github+json"})
        tag = str(r.get("tag_name") or "")
        if _ver(tag) <= _ver(VERSION):
            return
        # 安裝檔要有 GitHub 提供的 SHA-256 檢查碼，下載完才能確認檔案完整、沒被換掉
        asset = next((a for a in r.get("assets") or [] if str(a.get("name", "")).endswith("-Setup.exe")
                      and str(a.get("browser_download_url", "")).startswith(ASSET_PREFIX)
                      and str(a.get("digest") or "").startswith("sha256:")), None)
        if asset:
            _UPDATE_ASSET.update(name=asset["name"], url=asset["browser_download_url"],
                                 size=int(asset.get("size") or 0), digest=asset["digest"])
        UPDATE.update(latest=tag.lstrip("vV"),   # 下載頁連結固定用 releases/latest（開啟網址有白名單）
                      can_install=bool(asset) and _installed_copy())
        print(f"[update] 有新版本 {tag}（目前 {VERSION}，一鍵更新：{UPDATE['can_install']}）", flush=True)
    except Exception as e:
        P.log_error("check_update", e)


CLOSE_WAIT = 30   # 安裝前等寫入做完的上限（秒）


def _download_and_install() -> None:
    """下載新版安裝檔、核對檢查碼，再用安靜模式執行。安裝檔會先關閉程式，裝完自動重新開啟。"""
    import hashlib
    import urllib.request
    a = _UPDATE_ASSET
    try:
        folder = Path(tempfile.gettempdir()) / "LeihuLiantai-update"
        folder.mkdir(exist_ok=True)
        name = Path(a["name"]).name   # 檔名來自 GitHub 回應：去掉路徑，不寫到暫存資料夾外面
        exe, part = folder / name, folder / (name + ".part")
        h, got = hashlib.sha256(), 0
        req = urllib.request.Request(a["url"], headers={"User-Agent": P.USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 16):
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                UPDATE["progress"] = round(min(got / a["size"], 1.0), 3) if a["size"] else 0.0
        if f"sha256:{h.hexdigest()}" != a["digest"]:
            part.unlink(missing_ok=True)
            raise P.UserError("下載的安裝檔不完整（檢查碼不符），請再試一次或到下載頁手動下載")
        part.replace(exe)
        UPDATE.update(state="installing", progress=1.0)
        print(f"[update] 啟動安裝檔 {exe}", flush=True)
        # /S＝安靜模式（沿用已下載的套件與模型，只更新需要的部分）；/D 一定要放最後、不能加引號
        cmd = f'"{exe}" /S /D={P.ROOT}'
        # 安裝檔會直接結束這個程式：正在寫錄音、歌曲資料的等它寫完，等不到就不更新，不然檔案會壞掉。佇列也現在就存（平常每 3 秒存一次）
        from .background import save_queue
        P.STORAGE["closing"] = True   # 預先下載會停下來，不用等它（重開後會再下載）
        with P._LIB_CV:   # 等的時候照常收錄音；等完到不收之間不放開鎖，不會再插進一個錄音
            if not P.wait_library_idle(CLOSE_WAIT):
                raise P.UserError("還有錄音或歌曲資料沒寫完，所以沒有更新。等它寫完，重新開啟練唱台再更新一次")
            P.STORAGE["installing"] = True
        if save_queue() is False:   # 防毒、備份程式鎖住 queue.json：關掉的話，剛排的工作就不見了
            raise P.UserError("處理清單存不進去，所以沒有更新。請重新開啟練唱台再更新一次")
        flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：程式關閉時安裝檔不會跟著結束
        if P.spawned("installer", cmd):
            return
        try:
            proc = subprocess.Popen(cmd, creationflags=flags | 0x01000000, close_fds=True)   # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            proc = subprocess.Popen(cmd, creationflags=flags, close_fds=True)
        # 安裝檔會先關掉這個程式：等得到它結束，就是沒有裝成。不改回來的話，到重開之前都不能再更新或搬移歌曲庫
        proc.wait()
        raise P.UserError("安裝沒有完成。請重新開啟練唱台再更新一次，或到下載頁手動下載安裝檔")
    except Exception as e:
        P.STORAGE["closing"] = P.STORAGE["installing"] = False
        UPDATE.update(state="error", error=str(e) if isinstance(e, P.UserError) else f"更新失敗：{e}")
        P.log_error("update", e)


@bp.post("/api/update/install")
def update_install():
    """畫面上按「更新」：在背景下載並執行新版安裝檔。"""
    if not UPDATE["can_install"]:
        raise P.UserError("這個版本沒辦法在程式裡更新，請到下載頁下載新版安裝檔")
    from .common import jobs
    from .storage import _STORAGE_OP   # 和送出搬移同一把鎖：檢查和開始下載之間不會插進一個搬移
    if not _STORAGE_OP.acquire(blocking=False):
        raise P.UserError("正在處理搬移或切換歌曲庫的要求，請稍後再試")
    try:
        # 安裝會關掉程式：搬到一半（或排隊中）的歌曲庫、模型會留在兩邊各一半
        if P.STORAGE["moving"] or jobs.find("storage", "", "move"):
            raise P.UserError("正在搬移歌曲庫或模型，搬完再更新")
        with _update_lock:
            if UPDATE["state"] in ("downloading", "installing"):
                return jsonify(ok=True)
            if _claude_now:
                raise P.UserError("Claude 還沒處理完：好了再更新，更新會關閉程式")
            UPDATE.update(state="downloading", progress=0.0, error="")
    finally:
        _STORAGE_OP.release()
    threading.Thread(target=_download_and_install, daemon=True, name="update").start()
    return jsonify(ok=True)
