"""歌詞：讀寫、假名、Claude 對時、線上搜尋、匯出。"""
from __future__ import annotations

import json

from flask import Blueprint, jsonify, request

import claude_api as C
import pipeline as P

from .common import VERSION, _safe_name, body_field, jobs, json_body, num_arg

bp = Blueprint("lyrics", __name__)


@bp.get("/api/songs/<sid>/lyrics")
def get_lyrics(sid):
    with P.library_write_slot() as w:   # fork（70）：搬移中只讀，修正過的歌詞這次不存回（下次開啟再存）
        return _get_lyrics(sid, w)


def _get_lyrics(sid, w):
    d = P.song_dir(sid)

    meta = P.read_meta(d)

    def rd(n):
        if not (d / n).exists():
            return ""
        def fix(t, m):
            if n == "lyrics_auto.lrc" or (n == "lyrics.lrc" and m.get("lyrics_source") in (None, "whisper")):
                t = P.strip_hallucinations(t)   # 辨識結果裡「優優獨播劇場」之類的幻覺句子
            if P.is_japanese(t):   # 1.5 以前把日文歌詞轉成了台灣繁體（来→來）：改回日文字形並存回去
                t = P.tw_to_ja(t)
            return t
        t = (d / n).read_text("utf-8")
        c = fix(t, meta)
        if c != t and w:   # 在 _META_LOCK 裡重讀歌詞和來源再寫回：同時存進來的手動歌詞不會被當成辨識結果改掉
            P.rewrite_text(d / n, lambda t2: fix(t2, P.read_meta(d)))
        return c
    meta = P.read_meta(d)
    return jsonify(lrc=rd("lyrics.lrc"), auto=rd("lyrics_auto.lrc"), online=rd("lyrics_online.lrc"),
                   source=meta.get("lyrics_source"), online_info=meta.get("lyrics_online"),
                   unreliable=not P.recognition_reliable(meta),
                   recognized=meta.get("lyrics_recognized") is not False or (d / "lyrics_auto.lrc").exists(),
                   reasons=(meta.get("lyrics_quality") or {}).get("reasons", []),
                   language=meta.get("language"), song_language=meta.get("lyrics_language"),
                   kana_fix=meta.get("kana_fix") or {}, kana_at=meta.get("kana_at") or {})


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
    """切換目前使用的歌詞：辨識結果或線上歌詞（兩份各自保存，切換不會互相覆蓋）。"""
    d = P.song_dir(sid)
    which = body_field(json_body(), "which", str, None)
    src = {"auto": "lyrics_auto.lrc", "online": "lyrics_online.lrc"}.get(which)
    if not src or not (d / src).exists():
        raise P.UserError("沒有這份歌詞")
    lrc = (d / src).read_text("utf-8")
    with P._META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換（辨識完成時一起看）
        P.atomic_write_text(d / "lyrics.lrc", lrc)
        meta = P.read_meta(d)
        meta["lyrics_source"] = "online" if which == "online" else "whisper"
        meta["lyrics_pending"] = False
        meta["steps"]["lyrics"] = True
        P.write_meta(d, meta)
    return jsonify(lrc=lrc, source=meta["lyrics_source"])


@bp.put("/api/songs/<sid>/lyrics")
def put_lyrics(sid):
    d = P.song_dir(sid)
    lrc = body_field(json_body(), "lrc", str, "")
    with P._META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換（辨識完成時一起看）
        P.atomic_write_text(d / "lyrics.lrc", lrc)
        P.MANUAL_SAVES[sid] = P.MANUAL_SAVES.get(sid, 0) + 1
        meta = P.read_meta(d)
        meta["steps"]["lyrics"] = bool(lrc.strip())
        if meta.get("lyrics_source") == "online" and lrc.strip():
            P.atomic_write_text(d / "lyrics_online.lrc", lrc)   # 調整線上歌詞的時間：存回線上歌詞那一份
        else:
            meta["lyrics_source"] = "manual"
        if lrc.strip():
            meta["notes"] = [x for x in meta.get("notes", []) if "歌詞辨識沒有完成" not in x]
        P.write_meta(d, meta)
    return jsonify(ok=True)


# ---------------------------------------------------------------- Claude（需要連線）

ALIGN_TOOL = {
    "name": "match_lines",
    "description": "回傳每一行正確歌詞對到的辨識句子編號，順序和行數都必須與正確歌詞相同。",
    "input_schema": {
        "type": "object",
        "properties": {
            "matches": {"type": "array", "items": {"type": "integer", "minimum": 0},
                        "description": "第 i 個數字＝正確歌詞第 i 行開始唱的那一句辨識結果的編號；沒有聽到這句就填 0"},
        },
        "required": ["matches"],
    },
}


def _ref_lines(body) -> list[str]:
    ref = body.get("text") if isinstance(body, dict) else None   # fork（2.4.2 同步）：不是物件、不是文字回 400，不是 500
    if not isinstance(ref, (str, type(None))):
        raise P.UserError("歌詞格式不正確")
    ref = (ref or "").strip()
    lines = [l.strip() for l in ref.splitlines() if l.strip()]
    if not lines:
        raise P.UserError("先貼上正確的歌詞")
    if len(lines) > 400 or sum(map(len, lines)) > 6000:   # fork（2.4.2 同步）：逐字對齊的計算量是字數×辨識字數
        raise P.UserError("歌詞太長：最多 400 行、6000 字")
    return lines


@bp.post("/api/songs/<sid>/claude/align")
def claude_align(sid):
    """把使用者貼的正確歌詞對到歌聲上。
    2.4.2：Claude 只判斷「每一行對到哪一句辨識結果」（它擅長的：同音錯字、斷句不同、漢字與假名），
    精確的秒數交給程式：逐字對到辨識出的字的時間，每句開頭再對準主唱開口的位置。"""
    gen = P.library_gen()   # fork：等回覆期間接用了別的歌曲庫就不寫回（同編號的不是這首）
    d = P.song_dir(sid)
    ref_lines = _ref_lines(request.get_json(force=True))
    meta = P.read_meta(d)
    auto = d / "lyrics_auto.lrc"
    heard = [l for l in P.parse_lrc(auto.read_text("utf-8")) if l["t"] is not None] if auto.exists() else []
    if not heard:
        raise P.UserError("這首還沒有辨識結果可以比對：先在歌詞面板按「重新辨識歌詞」，或改用「本機對齊」")
    n = len(ref_lines)
    tool = json.loads(json.dumps(ALIGN_TOOL))
    tool["input_schema"]["properties"]["matches"]["minItems"] = n
    tool["input_schema"]["properties"]["matches"]["maxItems"] = n
    tool["input_schema"]["properties"]["matches"]["items"]["maximum"] = len(heard)
    prompt = (
        "你在幫歌曲練唱工具對齊歌詞。\n"
        "資料一是語音辨識從歌聲聽到的句子（編號、開始秒數、文字）：可能有同音錯字、簡繁或漢字假名不同、"
        "斷句和正確歌詞不一樣（一句被拆成兩句、兩句被併成一句）、漏聽。\n"
        "資料二是正確歌詞，每行一句，順序就是演唱順序。\n\n"
        "請為資料二的每一行，找出它「開始唱」的地方落在資料一的哪一句，回傳那一句的編號；"
        "兩行被併在同一句辨識結果裡時，兩行都填那一句的編號；完全沒聽到的行填 0。"
        "編號要照演唱順序不減少；重複的段落（副歌）要對到各自出現的位置，不要都對到第一次。"
        f"用 match_lines 工具回傳，matches 必須剛好 {n} 個整數。\n\n"
        "資料一：\n" + "\n".join(f"{i + 1}\t{l['t']:.1f}\t{l['text']}" for i, l in enumerate(heard))
        + f"\n\n資料二（共 {n} 行）：\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(ref_lines))
    )
    words = P.load_words(d)   # fork：送出前先讀好，等回覆期間歌被刪掉或搬走時，回覆後讀不到
    P.check_align_size(ref_lines, words)   # fork：太長先擋，不要付了費才失敗
    data, usage = C.ask_tool(prompt, tool, min(16000, 2000 + 12 * n), "align", meta.get("title", ""))
    matches = data.get("matches") or []
    if len(matches) != n:
        raise P.UserError(f"Claude 回傳了 {len(matches)} 個結果，但歌詞有 {n} 行。再試一次。")
    hints = [heard[m - 1]["t"] if isinstance(m, int) and 0 < m <= len(heard) else None for m in matches]
    out, ratio = P.align_lines_to_words(ref_lines, d, words=words, hints=hints)   # 旋律、分軌讀不到時只是不對準開口
    if not out:
        raise P.UserError("對齊失敗：辨識結果裡找不到可以對齊的字")
    lrc = P.lines_to_lrc(out)
    # Claude 回應要等一陣子，不能整段鎖住；fork：寫回時鎖內重讀，只改 lyrics，不蓋掉期間背景記下的步驟
    # fork：請求本身不算寫入者（security.LONG_READS），寫回時才登記；等回覆期間可能搬移過，搬完再寫、重新取路徑
    with P.library_writer_since(gen) as same:
        if not same:
            return jsonify(lrc=lrc, usage=usage, ratio=ratio)
        # fork：等回覆期間歌被刪掉，照樣回傳（已經付費），跟練唱建議一致。刪歌不拿 _META_LOCK，
        # 檢查通過之後才刪掉時寫檔會找不到資料夾（Codex 全面審查）
        try:
            d = P.song_dir(sid)
            P.mutate_meta(d, lambda m: _save_aligned(d, m, lrc, ratio))   # A2：歌詞和來源在同一把鎖裡一起換
        except (P.UserError, FileNotFoundError):
            pass
    return jsonify(lrc=lrc, usage=usage, ratio=ratio)


@bp.post("/api/songs/<sid>/align/local")
def local_align(sid):
    """2.4.2：本機對齊（不用 Claude、不花錢）。舊歌第一次要重新聽一次取得逐字時間，所以排進處理佇列。"""
    lines = _ref_lines(request.get_json(force=True))
    P.song_dir(sid)
    jid = jobs.submit("process", sid, P.local_align_job(sid, lines), label="align")
    return jsonify(job=jid)


def _save_aligned(d, m: dict, lrc: str, ratio: float) -> bool:
    if not m:   # meta.json 已經被刪掉：歌詞也不寫，不要寫出只有這兩個欄位的 meta
        return False
    P.atomic_write_text(d / "lyrics.lrc", lrc)
    m["steps"] = {**(m.get("steps") or {}), "lyrics": True}
    m["lyrics_source"] = "claude"
    m["align_ratio"] = round(ratio, 2)   # 2.4.2
    return True


@bp.get("/api/songs/<sid>/lyrics/search")
def lyrics_search(sid):
    """手動搜尋：LRCLIB＋網易雲＋酷狗（原文與簡體各搜一次），依和辨識結果的相似度排序。"""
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
    cand = body_field(json_body(), "candidate", dict, {})
    for k, kind in (("synced", str), ("plain", str), ("duration", (int, float))):
        body_field(cand, k, kind, None)   # 只檢查型別：不對丟 400
    if isinstance(cand.get("duration"), bool):
        raise P.UserError("duration 格式不正確")
    if not (cand.get("synced") or cand.get("plain")):
        raise P.UserError("這筆歌詞沒有內容")
    lrc, how = P.apply_candidate(d, cand)
    return jsonify(lrc=lrc, how=how)


@bp.post("/api/songs/<sid>/lyrics/import")
def lyrics_import(sid):
    d = P.song_dir(sid)
    body = json_body()
    lrc, how = P.import_lyrics(d, body_field(body, "text", str, ""), P.load_config(), body_field(body, "name", str, ""))
    return jsonify(lrc=lrc, how=how)


@bp.post("/api/songs/<sid>/lyrics/keep")
def lyrics_keep(sid):
    d = P.song_dir(sid)
    P.update_meta(d, lyrics_pending=False)
    return jsonify(ok=True)


# ---------------------------------------------------------------- 匯出歌詞

def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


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
        out = "\n".join(l["text"] for l in lines) + "\n"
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
    folder = P.downloads_dir() / P.APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    path = P.unique_path(folder / f"{_safe_name(meta.get('title', '歌詞'))}.{fmt}")
    path.write_text(out, encoding="utf-8-sig" if fmt in ("txt", "srt") else "utf-8")
    return jsonify(path=str(path))
