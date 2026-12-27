"""直播與練唱畫面周邊：歌詞疊加、全域快捷鍵、本場歌單、app 視窗、逐句調整視窗。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_from_directory

import exporter as EX  # 2.3.0：匯出歌單、直播歌單回顧
import hotkeys as HK  # 2.0：自訂全域快捷鍵
import pipeline as P

from .common import HOST, PORT, _locked, _safe_name, body_field, json_body, num_arg

bp = Blueprint("live", __name__)


# 1.4.3：直播歌詞（去背）。練唱畫面把目前狀態送來，/overlay 頁面再來讀
OVERLAY = {"sid": None, "title": "", "t": 0.0, "playing": False, "rate": 1.0, "color": True,
           "lines": [], "ver": 0, "at": 0.0, "win": None}


_ov_lock = threading.Lock()


# fork：播放中這麼久沒收到同步（練唱頁當掉），就停住不再往後推。正常 2 秒一次；
# 視窗縮小又靜音時瀏覽器會把計時器降到每分鐘一次，所以要超過 60 秒
OVERLAY_LOST = 70


@bp.get("/overlay")
def overlay_page():
    return send_from_directory(current_app.static_folder, "overlay.html", max_age=0)


def _ov_yields(d: dict) -> bool:
    """fork：直播歌詞正由另一個練唱視窗送，這一筆不收（在 _ov_lock 裡呼叫）。win＝視窗編號，沒帶的一律照收。
    播放中的優先；都在播或都停著時，有動作（開歌、播放、跳轉）的才接手，定時同步和循環跳回（beat）不搶，不然兩首會來回跳。"""
    if not d.get("win") or OVERLAY["sid"] is None or d["win"] == OVERLAY["win"]:
        return False
    if d.get("sid") is None:
        return True   # 別的視窗離開或關掉：不清掉這個視窗的歌
    if time.time() - OVERLAY["at"] >= OVERLAY_LOST:
        return False
    playing = bool(d.get("playing"))
    return bool(d.get("beat")) if playing == OVERLAY["playing"] else not playing


@bp.post("/api/overlay")
def overlay_set():
    d = json_body()
    # fork（A8）：數字先轉，格式不對回 400，歌詞、版本都還沒動
    nums = dict(key=num_arg(d.get("key") or 0, int, "KEY"), t=num_arg(d.get("t") or 0, float, "t"),
                rate=num_arg(d.get("rate") or 1, float, "rate"))
    with _ov_lock:
        # fork：if_sid＝只在直播歌詞目前是這首時才更新。2.4.3.1 以前的頁面離開練唱畫面時帶的，更新後還開著也不能清掉別的視窗：
        # 那些頁面不帶 win，目前的歌詞有 win 就不是它送的
        if "if_sid" in d and (OVERLAY["win"] or d["if_sid"] != OVERLAY["sid"]):
            return jsonify(ok=True)
        if _ov_yields(d):
            return jsonify(ok=True)
        # fork：換了視窗或換了歌卻沒帶歌詞（那個視窗以為送過了）：請它補送整份，收到才換，直播畫面不會先空一下
        if d.get("win") and d.get("sid") is not None and "lines" not in d and (
                d["win"] != OVERLAY["win"] or d["sid"] != OVERLAY["sid"]):
            return jsonify(ok=True, need_lines=True)
        if d.get("sid") != OVERLAY["sid"] and "lines" not in d:
            OVERLAY["lines"] = []
        if "lines" in d:
            OVERLAY["lines"] = d["lines"] if isinstance(d["lines"], list) else []
        if "lines" in d or d.get("sid") != OVERLAY["sid"]:
            OVERLAY["ver"] += 1
        OVERLAY.update(sid=d.get("sid"), title=str(d.get("title") or ""), artist=str(d.get("artist") or ""),
                       playing=bool(d.get("playing")), color=bool(d.get("color", True)), at=time.time(), win=d.get("win"), **nums)
    return jsonify(ok=True)


@bp.get("/api/overlay")
def overlay_get():
    with _ov_lock:
        o = dict(OVERLAY)
    gone = time.time() - o["at"]
    t = o["t"] + (min(gone, OVERLAY_LOST) * o["rate"] if o["playing"] else 0)
    out = {"sid": o["sid"], "title": o["title"], "artist": o.get("artist", ""), "key": o.get("key", 0),
           "t": t, "playing": o["playing"] and gone < OVERLAY_LOST, "rate": o["rate"],
           "color": o["color"], "ver": o["ver"]}
    if request.args.get("ver") != str(o["ver"]):
        out["lines"] = o["lines"]
    return jsonify(out)


# ---------------------------------------------------------------- 全域快捷鍵設定（2.0）
@bp.get("/api/hotkeys")
def hotkeys_get():
    cfg = P.load_config()
    try:
        status = json.loads((P.DATA / "hotkeys_status.json").read_text("utf-8"))
    except (OSError, ValueError):
        status = None   # 不是用桌面版開的（瀏覽器），或還沒註冊過
    return jsonify(actions=[{"id": a, "label": l, "default": d} for a, l, d in HK.ACTIONS],
                   current=HK.current(cfg), enabled=cfg.get("global_hotkeys") is not False, status=status)


@bp.post("/api/hotkeys")
@_locked
def hotkeys_set():
    combos = body_field(json_body(), "combos", dict, {})
    cfg = P.load_config()
    cur = HK.current(cfg)
    for a, v in combos.items():
        if a not in HK.ACTION_IDS:
            continue
        v = str(v or "").strip()
        if v and not HK.parse(v):
            raise P.UserError(f"「{v}」不能當快捷鍵：要加 Ctrl、Alt、Shift 或 Win（F13～F24 可以單獨使用）")
        cur[a] = v
    # 比解析後的按鍵，不比字串：「Ctrl+Alt+X」和「Alt+Ctrl+X」是同一組
    used = [(HK.parse(v) or v, v) for v in cur.values() if v]
    keys = [k for k, _ in used]
    if len(keys) != len(set(keys)):
        dup = next(v for k, v in used if keys.count(k) > 1)
        raise P.UserError(f"「{dup}」設定給了兩個功能，請換一個")
    cfg["hotkeys"] = cur
    P.save_config(cfg)
    return jsonify(current=cur)


@bp.post("/api/hotkeys/pause")
def hotkeys_pause():
    """設定畫面錄新按鍵時，請桌面程式暫時放開全部快捷鍵（不然按下去會直接觸發，畫面收不到）。"""
    f = P.DATA / ".hotkeys_pause"
    if json_body().get("on"):
        f.write_text("1", "utf-8")
    else:
        f.unlink(missing_ok=True)
    return jsonify(ok=True)


# ---------------------------------------------------------------- 本場歌單（1.7）
SETLIST_PATH = P.DATA / "setlist.json"


SETLIST_DIR = P.DATA / "setlists"   # 2.3.0：過去場次的歌單（開始新的一場時把上一場存起來）


_SETLIST_LOCK = threading.Lock()


SETLIST_GAP = 6 * 3600   # 距離上一首超過 6 小時就當成新的一場


def _is_setlist(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("items"), list)


def _setlist_read() -> dict:
    try:
        d = json.loads(SETLIST_PATH.read_text("utf-8"))
        if _is_setlist(d):
            return d
    except (FileNotFoundError, ValueError):
        pass
    except OSError as e:   # 檔案在但暫時讀不到（被別的程式鎖住）：當成空的話，接著存檔會蓋掉這一場
        raise P.UserError("歌單檔暫時讀不到，請再試一次") from e
    return {"started": None, "items": []}


def _setlist_save_current(d: dict) -> None:
    # 壞掉的 setlist.json 讀起來是空歌單，直接寫會蓋掉原本的場次：先改名保留（防止資料遺失）
    P.keep_corrupt(SETLIST_PATH, _is_setlist)
    P.atomic_write_text(SETLIST_PATH, json.dumps(d, ensure_ascii=False))


def _setlist_archive(d: dict) -> None:
    """把一場歌單存進 setlists\（檔名是開始時間），之後還能回顧、匯出。"""
    if not d.get("items"):
        return
    SETLIST_DIR.mkdir(exist_ok=True)
    t = d.get("started") or d["items"][0]["t"]
    P.atomic_write_text(SETLIST_DIR / (time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + ".json"),
                        json.dumps(d, ensure_ascii=False))


def _setlist_load(name: str | None) -> dict:
    if not name:
        return _setlist_read()
    import re
    if not re.fullmatch(r"\d{8}-\d{6}\.json", name or ""):
        raise P.UserError("找不到這一場")
    try:
        d = json.loads((SETLIST_DIR / name).read_text("utf-8"))
    except (OSError, ValueError):
        raise P.UserError("找不到這一場")
    if not _is_setlist(d):
        raise P.UserError("這一場的歌單檔壞掉了，讀不出來")
    return d


@bp.get("/api/setlist")
def setlist_get():
    with _SETLIST_LOCK:
        return jsonify(_setlist_load(request.args.get("file")))


def _setlist_write(name: str | None, d: dict) -> None:
    if name:
        _setlist_load(name)   # 檢查檔名
        P.atomic_write_text(SETLIST_DIR / name, json.dumps(d, ensure_ascii=False))
    else:
        _setlist_save_current(d)


@bp.post("/api/setlist/remove")
def setlist_remove():
    """刪除一場裡勾選的歌（idx：第幾首，從 0 開始）。刪光了就連這一場一起刪。
    fork：畫面改送 t（每首記進歌單的時間）：別的視窗剛刪過幾首的話，同一個序號已經是別首了。"""
    b = json_body()
    name = body_field(b, "file", str, None)
    idx = {int(i) for i in body_field(b, "idx", list, []) if str(i).removeprefix("-").isdecimal()}   # "--1" 之類不算
    ts = [t for t in body_field(b, "t", list, []) if isinstance(t, (int, float))]
    if not idx and not ts:
        raise P.UserError("請先勾選要刪除的歌")
    with _SETLIST_LOCK:
        d = _setlist_load(name)
        n = len(d["items"])
        d["items"] = [it for i, it in enumerate(d["items"]) if i not in idx and (not ts or it.get("t") not in ts)]
        if name and not d["items"]:
            (SETLIST_DIR / name).unlink(missing_ok=True)
        else:
            if not d["items"]:
                d["started"] = None
            _setlist_write(name, d)
    return jsonify(left=len(d["items"]), removed=n - len(d["items"]))


@bp.post("/api/setlist/delete")
def setlist_delete():
    """刪除整場（本場：清空、不保存；過去的場次：刪掉那個檔案）。"""
    b = json_body()
    name = body_field(b, "file", str, None)   # 不是字串回 400；0、false 也不能當成「本場」清空
    with _SETLIST_LOCK:
        if name:
            _setlist_load(name)
            (SETLIST_DIR / name).unlink(missing_ok=True)
        else:
            _setlist_save_current({"started": None, "items": []})
    return jsonify(ok=True)


@bp.get("/api/setlist/history")
def setlist_history():
    """本場＋過去的場次（新的在前），最多 60 場。"""
    out = []
    with _SETLIST_LOCK:
        cur = _setlist_read()
        if cur["items"]:
            out.append({"file": "", "started": cur.get("started") or cur["items"][0]["t"], "count": len(cur["items"]), "current": True})
        if SETLIST_DIR.exists():
            for p in sorted(SETLIST_DIR.glob("*.json"), reverse=True)[:60]:
                try:
                    d = json.loads(p.read_text("utf-8"))
                    if not _is_setlist(d):
                        continue
                    out.append({"file": p.name, "started": d.get("started") or d["items"][0]["t"], "count": len(d["items"])})
                except (OSError, ValueError, KeyError, IndexError):
                    continue
    return jsonify(out)


@bp.post("/api/export/setlist")
def export_setlist():
    """直播歌單回顧：存成文字檔（YouTube 章節或歌單文字，內容由畫面產生）或 Excel。"""
    b = json_body()
    with _SETLIST_LOCK:
        d = _setlist_load(body_field(b, "file", str, None))
    if not d.get("items"):
        raise P.UserError("這一場沒有唱過的歌")
    day = time.strftime("%Y%m%d", time.localtime(d.get("started") or d["items"][0]["t"]))
    if b.get("format") == "xlsx":
        start = num_arg(b["start"], float, "開始時間") if b.get("start") else None   # fork（A8）：不是數字回 400
        p = EX.save_download(f"歌單回顧_{day}.xlsx", EX.setlist_xlsx(d["items"], start))
    else:
        text = str(b.get("text") or "")[:200000]
        if not text.strip():
            raise P.UserError("沒有內容可以存")
        p = EX.save_download(f"{'YouTube章節' if b.get('kind') == 'chapters' else '歌單'}_{day}.txt", text)
    _reveal(p)
    return jsonify(path=str(p))


@bp.post("/api/export/songlist")
def export_songlist():
    """匯出歌單：網頁（給觀眾看）、Excel，或可以用「批次加入」再匯回的 CSV。存到「下載\雷虎練唱台」並在檔案總管裡顯示。"""
    b = json_body()
    fmt = b.get("format", "html")
    cat = b.get("category")
    scope = None if not cat or cat == "__all__" else ("" if cat == "__none__" else str(cat))
    rows = EX.song_rows(scope, ready_only=bool(b.get("ready_only", True)))
    if not rows:
        raise P.UserError("沒有符合條件的歌可以匯出")
    title = str(b.get("title") or "點歌清單").strip()[:60] or "點歌清單"
    day = time.strftime("%Y%m%d")
    # fork：標題當檔名前先清掉 \ / : 等字元（原本 / 會 500、../ 寫到下載資料夾外、: 在 NTFS 寫成替代資料流）
    if fmt == "xlsx":
        p = EX.save_download(_safe_name(f"{title}_{day}.xlsx"), EX.songlist_xlsx(rows, bool(b.get("show_key", True))))
    elif fmt == "csv":
        p = EX.save_download(f"練唱台歌單_{day}.csv", EX.songlist_csv(rows))
    else:
        p = EX.save_download(_safe_name(f"{title}_{day}.html"),
                             EX.songlist_html(rows, title, bool(b.get("show_key", True))))
    _reveal(p)
    return jsonify(path=str(p), count=len(rows))


def _reveal(p: Path) -> None:
    if sys.platform == "win32" and not P.spawned("reveal", str(p)):
        import subprocess
        subprocess.Popen(["explorer", "/select,", str(p)])


@bp.post("/api/setlist/add")
def setlist_add():
    b = json_body()
    now = time.time()
    item = {"t": now, "id": str(b.get("id", ""))[:20], "title": str(b.get("title", ""))[:200],
            "artist": str(b.get("artist", ""))[:120], "key": num_arg(b.get("key") or 0, int, "KEY")}   # fork（A8）
    try:   # 2.3.0：這首開始唱的時間（畫面送來的是累積播放了幾秒），給 YouTube 章節用
        item["s"] = now - max(0.0, min(600.0, float(b.get("played") or 30)))
    except (TypeError, ValueError):
        item["s"] = now - 30
    with _SETLIST_LOCK:
        d = _setlist_read()
        if not d["items"] or now - d["items"][-1]["t"] > SETLIST_GAP:
            _setlist_archive(d)   # 上一場存起來
            d = {"started": item["s"], "items": []}
        last = d["items"][-1] if d["items"] else None
        if not (last and last["id"] == item["id"] and now - last["t"] < 600):   # 同一首十分鐘內不重複記
            d["items"].append(item)
            try:
                with P.library_write_slot() as w:   # fork（70）：搬移中只記在歌單裡，次數寫到舊位置搬完會不見
                    if w:
                        P.mutate_meta(P.song_dir(item["id"]), lambda m: m.update(
                            sung=(m.get("sung") or 0) + 1, last_sung=now))   # A2：鎖由 mutate_meta 拿
            except Exception:
                pass   # 歌曲已刪除或編號不對：只記在歌單裡
        _setlist_save_current(d)
    return jsonify(ok=True)


@bp.post("/api/setlist/clear")
def setlist_clear():
    with _SETLIST_LOCK:
        _setlist_archive(_setlist_read())   # 清空前先存起來，之後還能回顧
        _setlist_save_current({"started": None, "items": []})
    return jsonify(ok=True)


@bp.post("/api/open-overlay")
def open_overlay():
    """用預設瀏覽器開啟直播歌詞預覽（只允許本機的 /overlay）。"""
    q = body_field(json_body(), "query", str, "")
    import re
    import webbrowser
    if not re.fullmatch(r"[A-Za-z0-9=&%._-]*", q):
        raise P.UserError("網址格式不正確")
    url = f"http://{HOST}:{PORT}/overlay?{q}"
    if not P.spawned("browser", url):
        webbrowser.open(url)
    return jsonify(ok=True)


def _app_browser() -> str | None:
    """找 Edge 或 Chrome（Windows 內建 Edge，通常一定找得到）。"""
    if sys.platform != "win32":
        return None
    for env, rel in (("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                     ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
                     ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
                     ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
                     ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe")):
        base = os.environ.get(env)
        if base and (Path(base) / rel).is_file():
            return str(Path(base) / rel)
    return None


@bp.post("/api/open-app")
def open_app():
    """開一個獨立的練唱台視窗（Edge 應用程式模式，沒有網址列）。
    桌面版視窗的聲音由 WebView2 的背景程式播出，Discord「分享應用程式」抓不到；
    這個視窗是一般瀏覽器程式，分享它時畫面和音樂會一起送出。
    用獨立的設定資料夾，所以是自己一個程式，不會混到其他分頁的聲音。"""
    url = f"http://{HOST}:{PORT}/"
    exe = _app_browser()
    if exe:
        prof = P.DATA / ".appwin"
        prof.mkdir(exist_ok=True)
        if not P.spawned("app-window", url):
            subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={prof}", "--window-size=1380,920",
                              "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                              "--disable-sync", "--autoplay-policy=no-user-gesture-required"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import webbrowser
        if not P.spawned("browser", url):
            webbrowser.open(url)
    return jsonify(ok=True, app=bool(exe))


# ---------------------------------------------------------------- 逐句調整的獨立視窗（1.6.5）
# 獨立視窗（/timing）和練唱畫面可能在不同的程式裡（桌面版視窗、Edge 視窗），所以透過伺服器轉送：
# 練唱畫面把歌詞與播放時間送上來，獨立視窗用長輪詢讀；獨立視窗按的按鈕變成指令，練唱畫面用長輪詢收。
# owner 是練唱畫面開視窗時產生的代號，指令只送給開它的那個畫面。
# seen：調整視窗最後一次出現（alive 只看它）；pub：練唱畫面最後一次送狀態（只用來清掉很久沒用的）
TIMING: dict = {"state": {}, "sseq": 0, "cmds": [], "cseq": 0, "seen": {}, "pub": {}}


_TCOND = threading.Condition()


@bp.post("/api/timing/state")
def timing_state_put():
    body = json_body()
    owner = str(body.pop("owner", ""))[:20]
    if not owner:
        raise P.UserError("缺少 owner")
    with _TCOND:
        last = lambda o: max(TIMING["seen"].get(o, 0), TIMING["pub"].get(o, 0))  # noqa: E731
        for o in [o for o in set(TIMING["seen"]) | set(TIMING["pub"]) if time.time() - last(o) > 3600 and o != owner]:   # 很久沒開的調整視窗
            TIMING["seen"].pop(o, None); TIMING["pub"].pop(o, None); TIMING["state"].pop(o, None)
        TIMING["pub"][owner] = time.time()   # 只寫不讀的視窗也要記時間：不然它的狀態永遠清不掉（不算調整視窗還開著）
        st = TIMING["state"].setdefault(owner, {})
        st.update(body)
        TIMING["sseq"] += 1
        st["seq"] = TIMING["sseq"]
        _TCOND.notify_all()
    return jsonify(ok=True)


@bp.get("/api/timing/state")
def timing_state_get():
    owner = request.args.get("owner", "")[:20]
    after = num_arg(request.args.get("after", 0) or 0, int, "after")   # fork（A8）
    with _TCOND:
        TIMING["seen"][owner] = time.time()
        _TCOND.wait_for(lambda: TIMING["state"].get(owner, {}).get("seq", 0) > after, timeout=15)
        st = dict(TIMING["state"].get(owner, {}))
    return jsonify(st)


@bp.post("/api/timing/cmd")
def timing_cmd_put():
    body = json_body()
    owner = str(body.get("owner", ""))[:20]
    with _TCOND:
        TIMING["seen"][owner] = time.time()
        TIMING["cseq"] += 1
        TIMING["cmds"] = TIMING["cmds"][-200:] + [{"seq": TIMING["cseq"], "owner": owner, "cmd": body.get("cmd") or {}}]
        _TCOND.notify_all()
    return jsonify(ok=True)


@bp.get("/api/timing/cmds")
def timing_cmds_get():
    owner = request.args.get("owner", "")[:20]
    after = num_arg(request.args.get("after", -1) or 0, int, "after")   # fork（A8）

    def mine():
        return [c for c in TIMING["cmds"] if c["owner"] == owner and c["seq"] > after]
    with _TCOND:
        if after < 0:   # 第一次：從現在開始收
            return jsonify(seq=TIMING["cseq"], cmds=[], alive=False)
        _TCOND.wait_for(lambda: bool(mine()), timeout=20)
        out = mine()
        alive = time.time() - TIMING["seen"].get(owner, 0) < 40
        return jsonify(seq=max([after] + [c["seq"] for c in out]), cmds=[c["cmd"] for c in out], alive=alive)


@bp.get("/timing")
def timing_page():
    return send_from_directory(P.ROOT / "static", "timing.html", max_age=0)
