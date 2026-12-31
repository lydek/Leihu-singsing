"""歌詞：讀寫、假名、Claude 對時、線上搜尋、匯出。"""
from __future__ import annotations

import contextlib
import json
import time
from types import SimpleNamespace

from flask import Blueprint, jsonify, request

import claude_api as C
import pipeline as P

from .common import VERSION, _safe_name, body_field, jobs, json_body, num_arg, submit_back
from .update import claude_request

bp = Blueprint("lyrics", __name__)


@bp.get("/api/songs/<sid>/lyrics")
def get_lyrics(sid):
    with P.library_write_slot() as w:   # fork（70）：搬移中只讀，修正過的歌詞這次不存回（下次開啟再存）
        return P.read_song(lambda: _get_lyrics(sid, w))   # fork：歌詞、來源、對齊紀錄、清單是同一個時間的，不會讀到換到一半的


def _known(body: dict) -> list[str] | None:
    """fork：expect 是這個視窗知道的歌詞內容，檔案現在不是它就是別的視窗又改過，不換（409）。可以是好幾份：重送時上次送的可能其實存到了。
    空字串是「剛才讀到空的」，不是沒帶。"""
    expect = body.get("expect")
    known = [expect] if isinstance(expect, str) else expect
    if known is not None and not (isinstance(known, list) and all(isinstance(x, str) for x in known)):
        raise P.UserError("expect 格式不正確")
    return known and [P.lf(x) for x in known]


def _check_list(d) -> dict:
    """強制對齊後沒把握的句子：lines 是還沒處理的，texts 是對齊時每一句的文字。"""
    f, meta = d / P.CHECK_FILE, P.read_meta(d)
    try:
        data = json.loads(f.read_text("utf-8")) if f.exists() else {"lines": [], "texts": []}
        import mms_align as M
        if data.get("v", 1) < M.CHECK_V and data.get("lines"):   # 舊標準標的（2.4.3 比較嚴）：用現在的標準重新篩一次
            data["lines"] = [c for c in data["lines"] if M.still_flagged(c.get("reasons"))]
        data.pop("done", None)   # fork：處理過的句子，只留給復原用
        # fork：原版換成線上歌詞、匯入時沒有清掉清單：沒有對齊紀錄的不是這一份的
        if meta.get("lyrics_source") in P.NOT_ALIGNED and not meta.get("align_method"):
            data.update(lines=[], texts=[])
        return data
    except Exception:
        return {"lines": [], "texts": []}


def _checks_left(d, lrc: str) -> int:
    """還有幾句沒把握，只算現在的歌詞裡還有的：改好字、刪掉之後就不用檢查了。清單不動，復原後會再算進來。"""
    got = _check_list(d)
    try:
        import mms_align as M
        return M.flags_left(got["lines"], got["texts"], [l["text"] for l in P.parse_lrc(lrc) if l["t"] is not None])
    except Exception:   # 接用的歌曲庫裡的清單，內容不一定對
        return 0


def _get_lyrics(sid, w):
    d = P.song_dir(sid)

    meta = P.read_meta(d)

    def rd(n):
        if not (d / n).exists():
            return ""
        t = (d / n).read_text("utf-8")
        c = P.fixed_lyrics(n, t, meta)
        if c != t and w:   # 在 _META_LOCK 裡重讀歌詞和來源再寫回：同時存進來的手動歌詞不會被當成辨識結果改掉
            P.rewrite_text(d / n, lambda t2: P.fixed_lyrics(n, t2, P.read_meta(d)))
        return c
    lrc = rd("lyrics.lrc")
    return jsonify(lrc=lrc, auto=rd("lyrics_auto.lrc"), online=rd("lyrics_online.lrc"),
                   source=meta.get("lyrics_source"), online_info=meta.get("lyrics_online"),
                   unreliable=not P.recognition_reliable(meta),
                   recognized=meta.get("lyrics_recognized") is not False or (d / "lyrics_auto.lrc").exists(),
                   reasons=(meta.get("lyrics_quality") or {}).get("reasons", []),
                   language=meta.get("language"), song_language=meta.get("lyrics_language"),
                   align_method=meta.get("align_method"), aligned_at=meta.get("aligned_at"),
                   kana_fix=meta.get("kana_fix") or {}, kana_at=meta.get("kana_at") or {},
                   **({"check_n": left} if (left := _checks_left(d, lrc)) else {}),   # fork：還有幾句沒把握，面板開歌時就要看得到
                   **({"aligned": True} if (d / P.ALIGNED_FILE).exists() else {}))   # fork：有沒換上的對齊結果


@bp.post("/api/furigana")
def furigana():
    """日文歌詞的假名標音。字典還沒裝好時先在背景安裝，回傳安裝狀態。"""
    lines = [str(x)[:300] for x in body_field(json_body(), "lines", list, [])][:500]
    if not P.kana_ready():
        P.start_kana_install()
        return jsonify(state=P.kana_status())
    out = {}
    for t in dict.fromkeys(lines):
        try:
            out[t] = P.furigana(t)
        except Exception as e:
            P.log_error("furigana", e)
            out[t] = None
    return jsonify(state={"state": "ready"}, ruby=out)


@bp.post("/api/songs/<sid>/kana")
def set_kana(sid):
    """修改這首歌某個漢字的讀音（每首歌各自記住）；讀音空白＝恢復。
    at：只改這一處（那句歌詞＋第幾次出現＋第幾個字，2.3.3）；沒有 at＝整首歌同字都套用。
    clear_keys：整首套用時，把這個字先前「只改這一處」的設定一起清掉，整首才會一致。"""
    b = json_body()
    base, reading = str(b.get("base") or "").strip()[:40], str(b.get("reading") or "").strip()[:80]
    at = str(b.get("at") or "")[:600]
    if not base and not at:
        raise P.UserError("缺少要修改的字")
    d = P.song_dir(sid)
    with P._META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        meta = P.read_meta(d)
        fix = meta.get("kana_fix") or {}
        pos = meta.get("kana_at") or {}
        if at:
            if reading:
                pos[at] = reading
            else:
                pos.pop(at, None)
        else:
            if reading:
                fix[base] = reading
            else:
                fix.pop(base, None)
            for k in body_field(b, "clear_keys", list, []):   # 這個字先前「只改這一處」的設定（前端算好位置）
                pos.pop(str(k), None)
        meta["kana_fix"], meta["kana_at"] = fix, pos
        P.write_meta(d, meta)
    return jsonify(kana_fix=fix, kana_at=pos)


@bp.post("/api/songs/<sid>/lyrics/use")
def use_lyrics(sid):
    """切換目前使用的歌詞：辨識結果或線上歌詞（兩份各自保存，切換不會互相覆蓋）。
    fork：aligned 是對齊期間歌詞改過、沒有換上的對齊結果。"""
    d = P.song_dir(sid)
    body = json_body()
    which, known = body_field(body, "which", str, None), _known(body)
    if which == "aligned":
        r = P.use_aligned(d, known)
        return jsonify(lrc=r["lrc"], source=r["source"])
    src = {"auto": "lyrics_auto.lrc", "online": "lyrics_online.lrc"}.get(which)
    with P._META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換（辨識完成時一起看）
        if not src or not (d / src).exists():   # fork：在鎖裡讀：別的視窗套用到一半、失敗又換回去的那份不能拿來用
            raise P.UserError("沒有這份歌詞")
        lrc = (d / src).read_text("utf-8")
        P.expect_lyrics(d, known)
        meta = P.read_meta(d)
        with P.keep_aligned(d, meta):   # fork：從剛對齊好的切走：先留著，才切得回來
            P.atomic_write_text(d / "lyrics.lrc", lrc)
            P.forget_align(meta)
            if lrc.strip():
                P.drop_notes(meta)
            meta["lyrics_source"] = "online" if which == "online" else "whisper"
            meta["lyrics_pending"] = False
            meta["steps"]["lyrics"] = True
            P.write_meta(d, meta)
        P.clear_check(d)
    return jsonify(lrc=lrc, source=meta["lyrics_source"])


@bp.put("/api/songs/<sid>/lyrics")
def put_lyrics(sid):
    d = P.song_dir(sid)
    body = json_body()
    lrc = P.lf(body_field(body, "lrc", str, ""))
    clear = body_field(body, "clear_check", bool, False)   # fork：復原到對齊前的歌詞
    manual = body_field(body, "manual", bool, False)   # fork：不是從現在這份改來的（等換歌詞時改的）：不寫進線上歌詞那一份
    retry = body_field(body, "retry", bool, False)   # fork：上次送沒收到回應，其實可能已經存到了
    known = _known(body)
    with P._META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換（辨識完成時一起看）
        P.expect_lyrics(d, known)
        if (manual or clear) and P.is_held(d, lrc):   # fork：復原到換掉前的那份就是留著的對齊結果：來源、需檢查清單一起換回來
            with contextlib.suppress(P.UserError):   # 檔案內容不對：照一般的手動存檔
                P.use_aligned(d, None)
                P.MANUAL_SAVES[sid] = P.MANUAL_SAVES.get(sid, 0) + 1
                return jsonify(ok=True)
        meta = P.read_meta(d)
        # fork：沒改就按「儲存歌詞」：不算手動編輯，不然對齊紀錄、匯入的時間就不算數了。辨識結果照舊：存過就是使用者確認過的。
        # 重送的復原：上次已經把對齊結果換回來了，再存一次會變成手動編輯
        if (retry or not (manual or clear)) and meta.get("lyrics_source") in ("aligned", "claude", "import") and lrc == P._read_lyrics(d):
            P.MANUAL_SAVES[sid] = P.MANUAL_SAVES.get(sid, 0) + 1
            return jsonify(ok=True)
        # fork：原版留下的清單不是這一份的（同 _check_list）：來源改成手動之後就分不出來，現在清掉
        stale = meta.get("lyrics_source") in P.NOT_ALIGNED and not meta.get("align_method")
        online = meta.get("lyrics_source") == "online" and bool(lrc.strip()) and not manual
        # fork：manual 蓋掉的可能是剛對齊好的：先留著。寫不進去就整個不存
        with P.keep_aligned(d, meta, mark=not online, hold=manual) as kept:
            P.atomic_write_text(d / "lyrics.lrc", lrc, throttle=True)   # fork：連續調整不必每次都備份
        P.MANUAL_SAVES[sid] = P.MANUAL_SAVES.get(sid, 0) + 1
        # fork：蓋掉的是別份（自動對齊過的線上歌詞、匯入的）時，它的清單也不算數；本來就是自己改的，是同一份，留著
        if clear or kept or stale or not lrc.strip() or (manual and meta.get("lyrics_source") in P.NOT_ALIGNED):
            P.clear_check(d)
            P.forget_align(meta)
        meta["steps"]["lyrics"] = bool(lrc.strip())
        if online:
            P.atomic_write_text(d / "lyrics_online.lrc", lrc)   # 調整線上歌詞的時間：存回線上歌詞那一份
        else:   # fork：對齊完成後畫面不會自己再存一次，走到這裡都是使用者改的，不用上游的 aligned
            # aligned_at 換歌詞時一定會清；沒有它的是 2.4.4 以前的紀錄，不一定是現在這份的
            if not (meta.get("aligned_at") or meta.get("lyrics_source") in ("aligned", "claude", "manual")):
                meta.pop("align_method", None)
                meta.pop("aligned_at", None)
            meta["lyrics_source"] = "manual"
        if lrc.strip():
            P.drop_notes(meta)
        P.write_meta(d, meta)
    return jsonify(ok=True)


# ---------------------------------------------------------------- Claude（需要連線）

def _ref_lines(body) -> list[str]:
    ref = body.get("text") if isinstance(body, dict) else None   # fork（2.4.2 同步）：不是物件、不是文字回 400，不是 500
    if not isinstance(ref, (str, type(None))):
        raise P.UserError("歌詞格式不正確")
    ref = (ref or "").strip()
    lines = [l.strip() for l in ref.splitlines() if l.strip()]
    if not lines:
        raise P.UserError("先貼上正確的歌詞")
    if P.lyrics_too_long(lines):
        raise P.UserError("歌詞太長：最多 400 行、6000 字")
    return lines


@bp.post("/api/songs/<sid>/claude/align")
@claude_request()
def claude_align(sid):
    """把使用者貼的正確歌詞對到歌聲上。
    2.4.3 精準版：Claude 直接逐字配對——正確歌詞的每個字對到辨識結果的第幾個字
    （同音錯字、漏聽、斷句不同、這個版本沒唱的句子都由 Claude 判斷），程式再用那個字的時間、對準主唱開口。
    用比較強的模型並讓它先想清楚：比較貴（一首約台幣十元上下）也比較久（一兩分鐘），但不用再花時間手動修。"""
    gen = P.library_gen()   # fork：等回覆期間接用了別的歌曲庫就不寫回（同編號的不是這首）
    d = P.song_dir(sid)
    body = json_body()
    ref_lines = _ref_lines(body)
    before = P.expect_lyrics(d, _known(body))   # fork：付費之前先比對；做完換上時再比對一次
    meta = P.read_meta(d)
    words = P.load_words(d)
    if not words:
        raise P.UserError("這首還沒有逐字的辨識結果：先在歌詞面板按「重新辨識歌詞」（不會蓋掉你的歌詞），再用 Claude 校正；也可以直接用「本機對齊」")
    stream, stimes = P.word_stream(words)
    n = len(ref_lines)
    # 辨識結果：照停頓分段，每個字都有編號和秒數
    rec, cur, last = [], [], None
    for j, (ch, t) in enumerate(zip(stream, stimes)):
        if cur and t - last > 0.8:
            rec.append(cur); cur = []
        cur.append(f"{j + 1}{ch}@{t:.2f}")
        last = t
    if cur:
        rec.append(cur)
    # 正確歌詞：每句的字也編號（標點、空白不算）
    lyr = []
    for i, line in enumerate(ref_lines):
        us = P._unit_spans(line)
        lyr.append(f"第{i + 1}句：{line}\n　字：" + " ".join(f"{k + 1}{line[pos:pos + max(1, len(u))]}" for k, (pos, u) in enumerate(us)))
    online = ""
    f = d / "lyrics_online.lrc"
    if f.exists():
        try:
            rows = [l for l in P.parse_lrc(f.read_text("utf-8")) if l.get("t") is not None]
            if rows:
                online = ("\n\n資料三：網路上找到的歌詞時間（可能是別的版本、時間也可能不準，只能參考）：\n"
                          + "\n".join(f"{l['t']:.2f}\t{l['text']}" for l in rows))
        except Exception:
            pass
    tool = {
        "name": "align_chars",
        "description": "回傳正確歌詞每一句的逐字配對。lines 的數量和順序必須和正確歌詞相同。",
        "input_schema": {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "minItems": n, "maxItems": n, "items": {
                    "type": "object",
                    "properties": {
                        "sung": {"type": "boolean", "description": "這個錄音裡有沒有唱這句（別的版本才有、這版沒唱的句子填 false）"},
                        "anchors": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                                    "description": "[這句的第幾個字, 辨識結果的編號]，照順序，能確定的字都要給"},
                        "start": {"type": ["number", "null"], "description": "沒有任何配對時，這句大概從幾秒開始唱（推估）；有配對就填 null"},
                    },
                    "required": ["sung", "anchors", "start"],
                }},
                "notes": {"type": "string", "description": "給使用者看的簡短說明（例如哪幾句這版沒唱、哪裡聽不清楚），繁體中文，沒有就空字串"},
            },
            "required": ["lines", "notes"],
        },
    }
    prompt = (
        "你在幫歌曲練唱工具，把正確歌詞「逐字」對到歌聲上。\n"
        "資料一是語音辨識從主唱人聲聽到的字，照停頓分成一段一段，每個字寫成「編號+字@秒數」。"
        "辨識常見的錯：同音或近音錯字（例如「與」聽成「雨」、「醉」聽成「嘴」）、簡體字、漏聽、"
        "把前奏或間奏的雜音聽成字、合音很重的副歌聽不清楚。\n"
        "資料二是正確歌詞，每句的字也有編號。\n\n"
        "請為正確歌詞的每一句，找出每個字是辨識結果的哪一個字，回傳 [這句的第幾個字, 辨識結果的編號]：\n"
        "1. 完全一樣、簡繁不同、同音近音的錯字，只要位置合理都算配對；能配的字盡量都配，尤其是每句的第一個字。\n"
        "2. 整首要照演唱順序：辨識編號只能越來越大；副歌重複時要對到各自那一次，不要都對到第一次。\n"
        "3. 前奏、間奏裡零星聽到的字（例如歌還沒開始就出現的「那個」）不要拿來配。\n"
        "4. 一句唱到一半停很久是正常的（兩句被寫成一句），不要因此把前半句丟掉。\n"
        "5. 這個錄音沒唱的句子（歌詞來自別的版本）sung 填 false、anchors 留空；"
        "有唱但完全聽不到的句子 sung 填 true、anchors 留空，start 用前後句和資料三推估開始秒數。\n"
        "6. 不確定的字就不要配，程式會用前後的字推算；配錯比不配更糟。\n\n"
        "資料一（辨識結果）：\n" + "\n".join(" ".join(seg) for seg in rec)
        + f"\n\n資料二（正確歌詞，共 {n} 句）：\n" + "\n".join(lyr) + online
    )
    model = P.load_config().get("claude_align_model") or "claude-opus-5-5"
    P.check_align_size(ref_lines, words)   # fork：太長先擋，不要付了費才失敗
    data, usage = C.ask_tool(prompt, tool, 48000, "align", meta.get("title", ""), think=True, model=model)
    res = data.get("lines") or []
    if len(res) != n:
        C.log_raw("align", SimpleNamespace(stop_reason=f"{len(res)}/{n} 句", content=data))   # fork：已經付費，留下內容才查得出原因
        raise P.UserError(f"Claude 回傳了 {len(res)} 句，但歌詞有 {n} 句。再試一次。")
    anchors, hints, unsung = [], [], []
    for i, r in enumerate(res):
        r = r if isinstance(r, dict) else {}   # fork：Claude 回傳的不是物件時當成沒配到，不要 500
        al = []
        for a in r.get("anchors") or []:
            try:
                al.append((int(a[0]) - 1, int(a[1]) - 1))
            except (TypeError, ValueError, IndexError, KeyError):
                pass
        anchors.append(al)
        st = r.get("start")
        hints.append(float(st) if isinstance(st, (int, float)) and not al else None)
        if r.get("sung") is False:
            unsung.append(i + 1)
    out, ratio = P.align_lines_to_words(ref_lines, d, words=words, hints=hints, anchors=anchors)
    if not out:
        raise P.UserError("對齊失敗：辨識結果裡找不到可以對齊的字")
    # 2.5.0：Claude 判斷哪些句子這版有唱，實際時間用強制對齊（最準）；沒唱的句子放在前後句之間
    method, check = "claude", None
    try:
        # fork：對齊可能要先下載模型：登記成寫入者，搬移模型會等它；等回覆期間可能搬移過，重新取路徑
        with P.library_writer_since(gen) as same:
            if same:
                # fork：strict：分數太低（多半對錯地方）時留著 Claude 的時間，不能換掉已經付費的結果
                mout, check = P.mms_align_lines(P.song_dir(sid), ref_lines, skip=[i - 1 for i in unsung], strict=True)
                out = mout   # fork：沒唱的句子也用 mout 內插的時間；混用前面推算的時間，句子順序會亂掉
                method = "claude+mms"
    except P.UserError:
        pass
    except Exception as e:
        P.log_error("mms align (claude)", e)
    lrc = P.lines_to_lrc(out)
    note = str(data.get("notes") or "").strip()
    if unsung:
        note = (f"第 {'、'.join(map(str, unsung))} 句這個版本好像沒有唱，可以考慮刪掉。" + (" " + note if note else "")).strip()
    # Claude 回應要等一陣子，不能整段鎖住；fork：寫回時鎖內重讀，只改 lyrics，不蓋掉期間背景記下的步驟
    # fork：請求本身不算寫入者（security.LONG_READS），寫回時才登記；等回覆期間可能搬移過，搬完再寫、重新取路徑
    with P.library_writer_since(gen) as same:
        # fork：等回覆期間歌被刪掉，照樣回傳（已經付費），跟練唱建議一致。刪歌不拿 _META_LOCK，
        # 檢查通過之後才刪掉時寫檔會找不到資料夾（Codex 全面審查）
        done, why = None, "這首歌已經刪除" if same else "等待期間改用了別的歌曲庫"   # done：True 換上了，False 另外留著，None 都沒有
        r = {"lrc": lrc, "source": "claude", "fields": {"align_method": method, "align_ratio": round(ratio, 2), "aligned_at": time.time()},   # 2.4.2
             "check": check, "lines": ref_lines}

        why_not = lambda other: other if P.library_ready() else "歌曲庫的資料夾不在（外接硬碟請先接上）"  # noqa: E731

        def save(m: dict) -> bool:   # A2：歌詞和來源在同一把鎖裡一起換
            nonlocal done, why
            if not m:   # meta.json 已經被刪掉：歌詞也不寫，不要寫出只有這兩個欄位的 meta
                why = why_not(why)
                return False
            done, why = P.save_aligned(d, m, r, before) is not None, ""
            return False   # 換上的話 write_aligned 寫好了
        try:
            if same:
                d = P.song_dir(sid)
                P.mutate_meta(d, save)
        except (P.UserError, FileNotFoundError) as e:
            done, why = None, why_not("這首歌的資料夾一時讀不到" if isinstance(e, P.LibraryMissing) else "這首歌已經刪除")
        except OSError as e:   # fork：歌詞檔被別的程式（防毒、雲端同步）開著：已經付費，不能回 500，結果另外留著
            P.log_error("claude align save", e)
            done, why = None, why_not("歌詞檔正被別的程式使用")
            with contextlib.suppress(OSError):
                P.hold_aligned(d, r)
                done = False
    more = {} if done else {"saved": False, "why": why}   # 沒有換上；why 是空的就是期間改過歌詞
    if done is None:   # 歌曲庫裡沒有地方存：已經付費，存一份到下載資料夾。path 是空的就是連這裡也寫不進去
        more["path"] = ""
        try:
            more["path"] = _to_downloads(f"{_safe_name(meta.get('title') or '歌詞')}（Claude 對齊）.lrc", lrc)
        except OSError as e:
            P.log_error("claude align rescue", e)
    return jsonify(lrc=lrc, usage=usage, ratio=ratio, note=note, **more)


@bp.get("/api/songs/<sid>/align/check")
def align_check(sid):
    """2.5.0：強制對齊後沒把握的句子（逐字微調視窗標出來）。"""
    return jsonify(_check_list(P.song_dir(sid)))


@bp.post("/api/songs/<sid>/align/check/resolve")
def align_check_resolve(sid):
    """這句已經看過、調整過：從需檢查清單拿掉。fork：拿掉的留在 done，undo 時放回去（逐字微調的「復原」）。"""
    f = P.song_dir(sid) / P.CHECK_FILE
    body = json_body()
    text = body_field(body, "text", str, "")
    line = body_field(body, "line", int, None)   # fork：副歌重複時只拿掉處理的那一句
    src, dst = ("done", "lines") if body_field(body, "undo", bool, False) else ("lines", "done")

    def move(raw: str) -> str:
        try:
            data = json.loads(raw)
            texts = data.get("texts") or []
            hit = [c for c in data.get(src, []) if c["line"] < len(texts) and texts[c["line"]] == text and line in (None, c["line"])]
            if not hit:
                return raw
            data[src] = [c for c in data[src] if c not in hit]
            data[dst] = sorted(data.get(dst, []) + hit, key=lambda c: c["line"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return raw   # fork：清單壞掉就原樣留著，不回 500
        return json.dumps(data, ensure_ascii=False)

    P.rewrite_text(f, move)   # fork（A2）：鎖內讀改寫，同時的另一次 resolve 不會蓋掉
    return jsonify(ok=True)


@bp.post("/api/songs/<sid>/back-ranges")
def set_back_ranges(sid):
    """2.4.3：指定哪幾段整段當合音（例如男聲 RAP），馬上套用到目前的分軌並重新分析旋律；之後重新分離也會自動套用。"""
    d = P.song_dir(sid)
    # fork：格式不對回 400，不是 500
    raw = body_field(json_body(), "ranges", list, [])
    if len(raw) > 200 or any(not isinstance(r, list) or len(r) != 2 for r in raw):
        raise P.UserError("ranges 格式不正確")
    # True、False 轉得成 1.0、0.0：保留原樣，讓 range_num 擋下
    rs = [[x if isinstance(x, bool) else round(num_arg(x, float, "ranges"), 2) for x in r] for r in raw]
    if not all(P.range_num(x) for r in rs for x in r):
        raise P.UserError("ranges 格式不正確")
    rs = [r for r in rs if r[1] > r[0]]
    P.update_meta(d, back_ranges=rs)
    # fork：標籤不用上游的 "pitch"：這個工作會改分軌（stems_busy 要擋 KEY 轉換），重開後也要重新套用
    jid = submit_back(sid)
    return jsonify(job=jid, ranges=rs)


@bp.post("/api/songs/<sid>/align/local")
def local_align(sid):
    """2.4.2：本機對齊（不用 Claude、不花錢）。舊歌第一次要重新聽一次取得逐字時間，所以排進處理佇列。"""
    body = json_body()
    lines = _ref_lines(body)
    before = P.expect_lyrics(P.song_dir(sid), _known(body))   # fork：做完換上時再比對一次
    jid = jobs.submit("process", sid, P.local_align_job(sid, lines, before=before), label="align")
    return jsonify(job=jid)


@bp.get("/api/songs/<sid>/lyrics/search")
def lyrics_search(sid):
    """手動搜尋：LRCLIB＋網易雲＋酷狗（設定裡關掉的不搜；原文與簡體各搜一次），依和辨識結果的相似度排序。"""
    d = P.song_dir(sid)
    q = (request.args.get("q") or "").strip()
    if not q and not P.lyric_queries(P.read_meta(d)):
        raise P.UserError("請輸入歌名或歌手再搜尋")
    tried, results = P.find_candidates(d, P.load_config(), q)
    return jsonify(query=q or (tried[0] if tried else ""), queries=tried, results=results)


@bp.get("/api/songs/<sid>/lyrics/candidates")
def lyrics_candidates(sid):
    gen = P.library_gen()   # 連網搜尋要等一陣子：期間接用了別的歌曲庫就不寫回（同編號的不是這首）
    d = P.song_dir(sid)
    p = d / "lyrics_candidates.json"
    meta = P.read_meta(d)
    if not p.exists() and meta.get("lyrics_source") in (None, "whisper") and (d / "lyrics_auto.lrc").exists():
        try:   # 1.1 之前匯入的歌：第一次開啟時補做線上歌詞比對
            pre = P.fetch_candidates(meta)   # 上網搜尋不佔寫入槽：不擋搬移、接用歌曲庫
            # fork（70）：搬移中不補做（寫到舊位置搬完會不見，下次開啟再補）
            with P.library_write_slot() as w:
                if w and P.library_gen() == gen:
                    d = P.song_dir(sid)   # 搜尋期間可能搬移過：重新取路徑
                    p = d / "lyrics_candidates.json"
                    P.find_and_store_candidates(d, P.load_config(), pre=pre)
                    meta = P.read_meta(d)
        except Exception:
            pass
    try:
        cands = P.loads_untrusted(p.read_text("utf-8")) if p.exists() else []
    except (OSError, ValueError):   # 檔案壞掉或讀不到：當成沒有候選，不讓歌詞面板整個打不開
        cands = []
    return jsonify(pending=bool(meta.get("lyrics_pending")), results=cands,
                   recognized=P.recognized_text(d)[:300])


@bp.post("/api/songs/<sid>/lyrics/autoshift")
def lyrics_autoshift(sid):
    """1.6.8：依主唱開口位置，算出目前歌詞整體要移多少秒（由畫面套用）。"""
    times = body_field(json_body(), "times", list, [])[:2000]
    times = [None if t is None else num_arg(t, float, "times") for t in times]   # lyrics_shift 會略過 None
    sc, off = P.lyrics_shift(P.song_dir(sid), times)
    return jsonify(scale=sc, offset=off)


@bp.post("/api/songs/<sid>/lyrics/apply")
def lyrics_apply(sid):
    d = P.song_dir(sid)
    body = json_body()
    cand = body_field(body, "candidate", dict, {})
    for k, kind in (("synced", str), ("plain", str), ("duration", (int, float))):
        body_field(cand, k, kind, None)   # 只檢查型別：不對丟 400
    if isinstance(cand.get("duration"), bool):
        raise P.UserError("duration 格式不正確")
    if not (cand.get("synced") or cand.get("plain")):
        raise P.UserError("這筆歌詞沒有內容")
    lrc, how = P.apply_candidate(d, cand, known=_known(body))
    return jsonify(lrc=lrc, how=how, **({} if P.timed_lines(cand.get("synced") or "") else _auto_align(d, lrc)))


def _auto_align(d, lrc: str) -> dict:
    """fork：歌詞沒有時間：排一個自動逐字對齊的工作，畫面等它做完再換上。不能自動做時不加這個欄位。"""
    run = P.auto_align(d, lrc)
    return {"job": P.ALIGN_SUBMIT(d.name, run)} if run else {}


@bp.post("/api/songs/<sid>/lyrics/import")
def lyrics_import(sid):
    d = P.song_dir(sid)
    body = json_body()
    text = body_field(body, "text", str, "")
    lrc, how = P.import_lyrics(d, text, P.load_config(), body_field(body, "name", str, ""), known=_known(body))
    return jsonify(lrc=lrc, how=how, **(_auto_align(d, lrc) if how.startswith(P.UNTIMED) else {}))


@bp.post("/api/songs/<sid>/lyrics/keep")
def lyrics_keep(sid):
    d = P.song_dir(sid)
    P.update_meta(d, lyrics_pending=False)
    return jsonify(ok=True)


# ---------------------------------------------------------------- 匯出歌詞

def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _to_downloads(name: str, text: str, encoding: str = "utf-8") -> str:
    folder = P.downloads_dir() / P.APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    with P.EXPORT_LOCK:   # fork：兩個視窗同時存同一首：看檔名和寫檔之間不能插進別人，不然後面的會蓋掉前面的
        path = P.unique_path(folder / name)
        path.write_text(text, encoding=encoding)
    return str(path)


@bp.post("/api/songs/<sid>/lyrics/export")
def export_lyrics(sid):
    d = P.song_dir(sid)
    body = json_body()
    fmt = body_field(body, "fmt", str, "lrc").lower()
    if fmt not in ("lrc", "txt", "srt"):
        raise P.UserError("格式只支援 LRC、TXT、SRT")
    text = body.get("lrc")
    if text is not None and not isinstance(text, str):
        raise P.UserError("lrc 格式不正確")
    if text is None:
        p = d / "lyrics.lrc"
        text = p.read_text("utf-8") if p.exists() else ""
    lines = P.parse_lrc(text)
    if not any(l["text"] for l in lines):
        raise P.UserError("這首歌還沒有歌詞可以匯出")
    meta = P.read_meta(d)
    if fmt == "lrc":
        head = f"[ti:{meta.get('title', '')}]\n[re:{P.APP_NAME} {VERSION}]\n"
        body = "\n".join(l for l in text.splitlines() if not __import__("re").match(r"^\[(ti|ar|al|re|by|offset|length):", l))
        out = head + body.strip() + "\n"   # 保留逐字時間標記
    elif fmt == "txt":
        rows = [r for r in map(P.parse_lrc, text.splitlines()) if r]   # fork：沒有時間的句子留在原本的位置，不排到最後
        out = "\n".join(l["text"] for l in P._in_order(rows)) + "\n"
    else:
        timed = [l for l in lines if l["t"] is not None]
        if not timed:
            raise P.UserError("SRT 需要有時間的歌詞")
        dur = float(meta.get("duration") or 0)
        rows = []
        for i, l in enumerate(timed):
            end = timed[i + 1]["t"] if i + 1 < len(timed) else (min(l["t"] + 5, dur) if dur else l["t"] + 5)
            end = max(end - 0.05, l["t"] + 0.5)
            rows.append(f"{i + 1}\n{_srt_time(l['t'])} --> {_srt_time(end)}\n{l['text']}\n")
        out = "\n".join(rows)
    return jsonify(path=_to_downloads(f"{_safe_name(meta.get('title', '歌詞'))}.{fmt}", out, "utf-8-sig" if fmt in ("txt", "srt") else "utf-8"))
