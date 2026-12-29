# 從 pipeline.py 搬出。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


def _lrc_rows(lrc: str) -> list[list[dict]]:
    """fork：每一行有字的歌詞；一行可以有好幾個時間（副歌重複）。"""
    return [r for r in map(parse_lrc, lrc_times(lrc).splitlines()) if r and r[0]["text"]]


def _in_order(rows: list[list[dict]]) -> list[dict]:
    """fork：照演唱順序排；沒有時間的句子跟在原本的前一句後面（parse_lrc 會把它們全部排到最後）。"""
    out, prev = [], -1.0
    for r in rows:
        prev = prev if r[0]["t"] is None else r[0]["t"]
        out += [(prev if l["t"] is None else l["t"], l) for l in r]
    return [l for _, l in sorted(out, key=lambda x: x[0])]


def timed_lines(lrc: str) -> list[dict]:
    """fork：有時間的歌詞的每一句，沒有時間的句子也留著（t 是 None）。時間寫成認不得的格式，
    或只有不到一半的行有時間（例如只有製作資訊有）：回傳空的，當成沒有時間的歌詞。
    最前面沒有時間的（歌名、歌手）不算在比例裡：一行原文配一行翻譯的剛好一半，多一行歌名就會不夠；
    比有時間的行還多就不是歌名，照算。
    shortcut: 一行原文配兩行沒有時間的（羅馬拼音＋翻譯）還是當成沒有時間，真的有人遇到再改看間隔。"""
    rows = _lrc_rows(lrc)
    timed = [i for i, r in enumerate(rows) if r[0]["t"] is not None]
    lead = timed[0] if timed else 0
    return _in_order(rows) if 2 * len(timed) >= len(rows) - (lead if lead <= len(timed) else 0) else []


def plain_text(lrc: str) -> str:
    """fork：拿掉時間標記，每行一句；重複的副歌每次都留一句。"""
    return "\n".join(l["text"] for l in _in_order(_lrc_rows(lrc)))


# fork：線上歌詞的長度上限（字數，含時間標記）；不管多短，一行也不能太長。真的歌詞最長約 1 萬字（英文饒舌）。
# 清理、比對的時間隨長度平方成長，而且中斷不了：一行 2 萬個空白要 1 秒多，辨識 600 字比對 5 萬字最久要 1 分鐘
LYRIC_MAX, LYRIC_LINE_MAX, LYRIC_NAME_MAX = 20_000, 1_000, 300


def _online_lyric(text) -> str:
    """fork：線上來源的歌詞，清理之前先過這裡：太長的當成沒有歌詞。一行可以有好幾個時間（副歌重複），展開後的長度也要算。"""
    text = text or ""
    if len(text) > LYRIC_MAX or any(len(l) > LYRIC_LINE_MAX for l in text.splitlines()):
        return ""
    if re.search(r"[\[<](?:\d{10,}:|(?:\d+:){1,2}\d{10,})", text):   # 行、逐字的時間有幾百位數：換算後是無限大，或直接出錯
        return ""
    # [分:秒:百分秒] 一律當成時間來算：lrc_times 看平均間隔決定要不要換，清理掉幾行之後結果可能不同
    lines = parse_lrc(re.sub(r"\[(\d+):([0-5]?\d):(\d{2,3})\]", r"[\1:\2.\3]", half_width_times(text)))
    return text if sum(len(l["text"]) for l in lines) <= LYRIC_MAX else ""


def lyric_site_on(src: str) -> bool:
    """fork：網易雲、酷狗可以在設定裡關掉。"""
    return src == "lrclib" or bool(load_config().get(f"lyrics_{src}", True))


def _site_json(src: str, url: str, headers: dict | None = None):
    """fork：連網易雲、酷狗都走這裡：每次送出前才看設定，搜尋到一半關掉，後面的就不送。
    OSError：和連不上一樣，背景修正舊用詞不記成做過，打開後再補。"""
    if not lyric_site_on(src):
        raise OSError(f"設定裡關掉了這個歌詞來源：{src}")
    return _http_json(url, headers)


def search_lrclib(query: str) -> list[dict]:
    import urllib.parse
    data = _http_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": query}), timeout=12)
    out = []
    for it in data if isinstance(data, list) else []:
        if it.get("instrumental") or not (it.get("plainLyrics") or it.get("syncedLyrics")):
            continue
        synced, plain = clean_lrc(_online_lyric(it.get("syncedLyrics"))), _online_lyric(it.get("plainLyrics"))
        out.append({"source": "LRCLIB", "id": f"lrclib:{it.get('id')}",
                    "track": it.get("trackName") or it.get("name") or "", "artist": it.get("artistName") or "",
                    "album": it.get("albumName") or "", "duration": it.get("duration"),
                    "synced": synced if timed_lines(synced) else "", "plain": plain or plain_text(synced)})
    return out


def search_netease(query: str, limit: int = 6) -> list[dict]:
    """網易雲音樂（中國最大的歌詞來源之一）：先搜尋歌曲，再取每首的同步歌詞。"""
    import urllib.parse
    h = {"Referer": "https://music.163.com/"}
    data = _site_json("netease", "https://music.163.com/api/search/get/web?" +
                      urllib.parse.urlencode({"s": query, "type": 1, "offset": 0, "limit": limit}), h)
    out = []
    for song in ((data or {}).get("result") or {}).get("songs") or []:
        try:
            lyr = _site_json("netease", f"https://music.163.com/api/song/lyric?id={song['id']}&lv=1&kv=1&tv=-1", h)
        except Exception:
            continue
        synced = clean_lrc(_online_lyric(((lyr or {}).get("lrc") or {}).get("lyric")))
        if not synced or "纯音乐" in synced:
            continue
        has_time = bool(timed_lines(synced))
        plain = plain_text(synced)
        out.append({"source": "網易雲音樂", "id": f"netease:{song['id']}", "track": song.get("name") or "",
                    "artist": " / ".join(a.get("name", "") for a in song.get("artists") or []),
                    "album": (song.get("album") or {}).get("name") or "",
                    "duration": round((song.get("duration") or 0) / 1000, 1) or None,
                    "synced": synced if has_time else "", "plain": plain})
    return out


def search_kugou(query: str, limit: int = 5) -> list[dict]:
    """酷狗音樂：先搜尋歌曲，再用歌曲 hash 找歌詞並下載 LRC。"""
    import base64
    import urllib.parse
    # fork（S7）：krcs、lyrics 改走 HTTPS；mobilecdn.kugou.com 的 HTTPS 憑證不是發給這個主機名稱的（2026-12 實測），只能留 http
    data = _site_json("kugou", "http://mobilecdn.kugou.com/api/v3/search/song?" +
                      urllib.parse.urlencode({"format": "json", "keyword": query, "page": 1, "pagesize": limit}))
    out = []
    for song in (((data or {}).get("data") or {}).get("info") or [])[:limit]:
        try:
            dur = int(song.get("duration") or 0)
            cands = _site_json("kugou", "https://krcs.kugou.com/search?" + urllib.parse.urlencode(
                {"ver": 1, "man": "yes", "client": "mobi", "keyword": "", "duration": dur * 1000,
                 "hash": song.get("hash", "")})).get("candidates") or []
            if not cands:
                continue
            c = cands[0]
            lyr = _site_json("kugou", "https://lyrics.kugou.com/download?" + urllib.parse.urlencode(
                {"ver": 1, "client": "pc", "id": c["id"], "accesskey": c["accesskey"], "fmt": "lrc", "charset": "utf8"}))
            raw = base64.b64decode(lyr.get("content") or "").decode("utf-8", "replace")
        except Exception as e:
            log_error("kugou lyric", e)
            continue
        track, artist = (str(song.get(k) or "")[:LYRIC_NAME_MAX] for k in ("songname", "singername"))
        synced = clean_lrc(_online_lyric(raw), track, artist)
        if not synced:
            continue
        plain = plain_text(synced)
        out.append({"source": "酷狗音樂", "id": f"kugou:{song.get('hash')}", "track": track, "artist": artist,
                    "album": song.get("album_name") or "", "duration": dur or None,
                    "synced": synced if timed_lines(synced) else "", "plain": plain})
    return out


# ── 2.3.6：修正 11/13 以前用 s2twp 轉繁體留下的用詞錯誤 ─────────────────────────────
# s2twp 除了轉字形，還會把詞換成台灣「電腦用語」：窗口→視窗、打開→開啟、循環→迴圈、支持→支援、
# 保存→儲存、信息→資訊……歌詞裡的「窗口」「打開」就被改壞。舊的轉換結果沒有留原文，
# 所以重新抓一次當初套用的那份線上歌詞原文，比對「舊轉法」和「現在的轉法」差在哪幾個詞，
# 只把歌詞檔裡還是舊轉法的那幾處改回來（使用者調過的時間、改過的字不會動）。

def has_tw_terms(text: str) -> bool:
    """文字裡有沒有 s2twp 會換成的台灣用語（例如「視窗」「開啟」「迴圈」）。"""
    try:
        from opencc import OpenCC
        return OpenCC("tw2sp").convert(text) != OpenCC("tw2s").convert(text)
    except Exception:
        return False


def fetch_lyric_by_id(cand: dict) -> str:
    """依候選的 id 重新抓歌詞原文（還沒轉繁體的）。抓不到回傳空字串。"""
    import base64
    import urllib.parse
    cid = str(cand.get("id") or "")
    src, _, key = cid.partition(":")
    if src == "lrclib":
        it = _http_json(f"https://lrclib.net/api/get/{key}", timeout=12) or {}
        return clean_lrc(_online_lyric(it.get("syncedLyrics"))) or _online_lyric(it.get("plainLyrics"))
    if src == "netease":
        lyr = _site_json("netease", f"https://music.163.com/api/song/lyric?id={key}&lv=1&kv=1&tv=-1",
                         {"Referer": "https://music.163.com/"}) or {}
        return clean_lrc(_online_lyric((lyr.get("lrc") or {}).get("lyric")))
    if src == "kugou":
        dur = int(float(cand.get("duration") or 0))
        cands = (_site_json("kugou", "https://krcs.kugou.com/search?" + urllib.parse.urlencode(
            {"ver": 1, "man": "yes", "client": "mobi", "keyword": "", "duration": dur * 1000, "hash": key})) or {}
        ).get("candidates") or []
        if not cands:
            return ""
        c = cands[0]
        lyr = _site_json("kugou", "https://lyrics.kugou.com/download?" + urllib.parse.urlencode(
            {"ver": 1, "client": "pc", "id": c["id"], "accesskey": c["accesskey"], "fmt": "lrc", "charset": "utf8"})) or {}
        raw = base64.b64decode(lyr.get("content") or "").decode("utf-8", "replace")
        return clean_lrc(_online_lyric(raw), *(str(cand.get(k) or "")[:LYRIC_NAME_MAX] for k in ("track", "artist")))
    return ""


def twp_fix_pairs(raw: str) -> list[tuple[str, str]]:
    """原文 → (舊轉法的片段, 現在轉法的片段)。片段前後各帶 2 個字，避免改到別處同樣的詞。"""
    from opencc import OpenCC
    old_cc = OpenCC("s2twp")
    pairs: dict = {}
    for line in raw.splitlines():
        text = re.sub(r"\[[^\]]*\]", "", line).strip()
        if not text or is_japanese(text) or not re.search(r"[\u4e00-\u9fff]", text):
            continue
        a, b = old_cc.convert(text), to_taiwan(text)
        if a == b:
            continue
        if len(a) != len(b):          # 長度不同（很少見）：整句對整句
            pairs[a] = b
            continue
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        spans, st = [], diff[0]
        for x, y in zip(diff, diff[1:] + [None]):
            if y is None or y > x + 2:   # 隔太遠的分成不同片段
                spans.append((st, x + 1))
                if y is not None:
                    st = y
        for i1, i2 in spans:
            pa, pb = a[max(0, i1 - 2):i2 + 2], b[max(0, i1 - 2):i2 + 2]
            pairs[pa] = pb
    return sorted(pairs.items(), key=lambda kv: -len(kv[0]))


def apply_pairs(text: str, pairs) -> str:
    for a, b in pairs:
        text = text.replace(a, b)
    return text


def _applied_candidate(d: Path) -> dict | None:
    """找出這首歌當初套用的是哪一份線上歌詞候選（跟歌詞檔裡的句子比對）。"""
    cf = d / "lyrics_candidates.json"
    lf = d / "lyrics_online.lrc"
    if not lf.exists():
        lf = d / "lyrics.lrc"
    if not cf.exists() or not lf.exists():
        return None
    cands = json.loads(cf.read_text("utf-8"))
    mine = [l["text"].strip() for l in parse_lrc(lf.read_text("utf-8")) if l["text"].strip()]
    if not mine or not isinstance(cands, list):
        return None
    best, score = None, 0.0
    for c in cands:
        theirs = {re.sub(r"\[[^\]]*\]", "", x).strip() for x in (c.get("synced") or c.get("plain") or "").splitlines()}
        sc = sum(1 for m in mine if m in theirs) / len(mine)
        if sc > score:
            best, score = c, sc
    return best if score >= 0.5 else None


def twp_fix_song(d: Path) -> int:
    """修正一首歌的舊轉法用詞，回傳改了幾處（0 = 不用改／抓不到原文）。"""
    gen = library_gen()   # fork（2.3.6 審查）：連網期間換成別的歌曲庫，就不寫（同編號的不是這首）
    files = [f for f in (d / "lyrics.lrc", d / "lyrics_online.lrc") if f.exists()]
    texts = {f: f.read_text("utf-8") for f in files}
    if not any(has_tw_terms(t) for t in texts.values()):
        return 0
    cand = _applied_candidate(d)
    if not cand:
        return 0
    raw = fetch_lyric_by_id(cand)
    if not raw:
        return 0
    pairs = twp_fix_pairs(raw)
    if not pairs:
        return 0
    n = 0
    # fork（2.3.6 同步審查 P1）：連網期間使用者或別的工作可能已經存了新的歌詞（存歌詞的地方都在 _META_LOCK 裡寫）。
    # 寫回時在鎖裡重讀目前的檔案再套用，不用連網前讀的內容蓋掉
    # fork（2.3.6 審查）：寫入者只包本機讀寫，不包上面的連網（慢網時會拖住搬移、讓切換歌曲庫逾時）；搬移後用新的位置
    with library_writer_since(gen) as same, _META_LOCK:
        if not same:
            return 0
        d = LIB / d.name
        for f in (d / "lyrics.lrc", d / "lyrics_online.lrc"):
            if not f.exists():
                continue
            t = f.read_text("utf-8")
            t2 = apply_pairs(t, pairs)
            if t2 != t:
                n += sum(t.count(a) for a, _ in pairs)
                atomic_write_text(f, t2)
        cf = d / "lyrics_candidates.json"
        try:
            cands = json.loads(cf.read_text("utf-8"))
            for c in cands:
                for k in ("synced", "plain", "preview"):
                    if isinstance(c.get(k), str):
                        c[k] = apply_pairs(c[k], pairs)
            atomic_write_text(cf, json.dumps(cands, ensure_ascii=False))
        except Exception:
            pass
    return n


def recognized_text(d: Path) -> str:
    p = d / "lyrics_auto.lrc"
    return "\n".join(l["text"] for l in parse_lrc(p.read_text("utf-8"))) if p.exists() else ""


def find_candidates(d: Path, cfg: dict, query: str = "", check=None,
                    budget: float = 45, pre: tuple | None = None) -> tuple[list[str], list[dict]]:
    """用歌名（原文與簡體）到 LRCLIB、網易雲和酷狗搜尋，與辨識結果比對後排序。
    pre：先前已經抓好的（搜尋字串, 原始結果）——2.3.2 匯入時在分離的同時先上網抓，分離完再排序、套用。"""
    tried, found = pre if pre else fetch_candidates(read_meta(d), query, check, budget)
    return rank_candidates(d, cfg, tried, found)


def fetch_candidates(meta: dict, query: str = "", check=None, budget: float = 45) -> tuple[list[str], dict]:
    """只做上網搜尋（不需要分離結果）。"""
    queries = [query] if query else lyric_queries(meta)
    from concurrent.futures import ThreadPoolExecutor, wait as fwait
    tried, found, errors = [], {}, []
    sites = [fn for src, fn in (("lrclib", search_lrclib), ("netease", search_netease), ("kugou", search_kugou)) if lyric_site_on(src)]
    dead = set()                      # 連不上的網站，後面的搜尋就跳過，不要每次都等逾時
    deadline = time.time() + budget   # 整體時間上限：網站很慢時也不會一直卡在這一步
    pool = ThreadPoolExecutor(max_workers=3)
    try:
        for q in queries:
            for qq in dict.fromkeys([q, to_simplified(q)]):
                if time.time() >= deadline:
                    break
                tried.append(qq)
                futs = {pool.submit(fn, qq): fn for fn in sites if fn not in dead}
                pending = set(futs)
                while pending and time.time() < deadline:
                    if check:
                        check()       # 使用者按「停止」時在這裡停下
                    _, pending = fwait(pending, timeout=0.5)
                for f, fn in futs.items():
                    if f in pending:
                        errors.append(f"{fn.__name__}: 逾時")
                        dead.add(fn)
                        continue
                    try:
                        for c in f.result():
                            if c["synced"] or c["plain"]:   # fork：清掉製作資訊後沒有歌詞的不要
                                for k in ("track", "artist", "album"):   # 排序時也會用正規表示式清理
                                    c[k] = str(c.get(k) or "")[:LYRIC_NAME_MAX]
                                found.setdefault(c["id"], c)
                    except Exception as e:
                        errors.append(f"{fn.__name__}: {type(e).__name__}")
                        log_error(f"{fn.__name__}({qq})", e)
                        dead.add(fn)
            if len(found) >= 8 or time.time() >= deadline or len(dead) == len(sites):
                break
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not found and errors and len(dead) == len(sites):
        raise UserError("無法連到歌詞網站，請確認網路後再試。")
    return tried, found


def rank_candidates(d: Path, cfg: dict, tried: list[str], found: dict) -> tuple[list[str], list[dict]]:
    meta = read_meta(d)
    found = {k: dict(v) for k, v in found.items()}   # 不改到呼叫的人手上的原始結果
    reliable = recognition_reliable(meta)
    rec = recognized_text(d) if reliable else ""
    dur = meta.get("duration")
    to_tw = bool(cfg.get("convert_to_taiwan", True))
    out = []
    for c in found.values():
        c["similarity"] = similarity(rec, c["plain"] or c["synced"])
        c["diff"] = round(abs(c["duration"] - dur), 1) if (c.get("duration") and dur) else None
        if to_tw and re.search(r"[\u4e00-\u9fff]", c["plain"] + c["synced"] + c["track"] + c["artist"]) \
                and not is_japanese(c["plain"] + c["synced"]):
            for k in ("plain", "synced", "track", "artist", "album"):
                c[k] = to_taiwan(c[k])
        lines = [l for l in c["plain"].splitlines() if l.strip()]
        c["preview"] = "\n".join(lines[:3])
        c["lines"] = len(lines)
        out.append(c)

    title = _norm(" ".join(filter(None, [meta.get("title"), meta.get("yt_track"), meta.get("yt_artist")])))
    # 2.1.0：有時間軸的候選，拿它的時間軸和這首歌主唱開口的位置比對，算出「吻合度」0～1。
    # 歌名和長度都一樣、但其實是翻唱版、不同剪輯版的，吻合度會明顯比較低，自動套用時就不會挑到
    phrases = voice_phrases(d)
    for c in out:
        c["voice_fit"] = timeline_fit(c, phrases, dur) if (c["synced"] and phrases) else None

    def score(c):
        # 歌名吻合度：候選的歌名（與歌手）有多少字出現在這首歌的標題裡；和辨識結果無關
        tr = _norm(c.get("track") or "")
        c["title_match"] = round(sum(1 for ch in tr if ch in title) / len(tr), 2) if tr and title else 0.0
        pen = min((c["diff"] or 0) / 30, 0.3) if c["diff"] is not None else 0.1
        base = 0.5 * c["title_match"] - pen + (0.08 if c["synced"] else 0)
        if reliable and c["similarity"] is not None:   # 辨識可靠時，相似度才拿來參考
            base += c["similarity"]
        if c.get("voice_fit") is not None:
            base += 0.6 * (c["voice_fit"] - 0.5)   # 吻合的加分、不吻合的扣分（±0.3）
        return -base
    out.sort(key=score)
    return list(dict.fromkeys(tried)), out[:12]


def timeline_fit(c: dict, phrases: list[tuple[float, float]], dur: float | None) -> float | None:
    """候選歌詞的時間軸和這首歌主唱開口位置的吻合度（0～1）。
    依網站的時間軸（長度不同時先依比例與位移對齊，和套用時的做法相同）算每一句開頭離最近一次開口多遠：
    0.3 秒內算吻合，愈遠分數愈低。句子太少時不算。"""
    times = [l["t"] for l in parse_lrc(c["synced"]) if l["t"] is not None and l["text"].strip()]
    if len(times) < 4 or len(phrases) < 2:
        return None
    ts = np.array(times, dtype=float)
    r = None
    try:
        r = voice_fit(times, _PhraseStub(phrases), c.get("duration"), dur)   # 需要整體對齊時先對齊
    except Exception:
        r = None
    if r:
        ts = ts * r[0] + r[1]
    onsets = np.array([a for a, _ in phrases])
    k = np.clip(np.searchsorted(onsets, ts), 1, len(onsets) - 1)
    dist = np.minimum(np.abs(ts - onsets[k - 1]), np.abs(ts - onsets[k]))
    return round(float(np.mean(np.exp(-(dist ** 2) / (2 * 0.35 ** 2)))), 2)


def lyrics_timing_fit(d: Path) -> float | None:
    """目前歌詞的時間軸（不做整體對齊，就是現在顯示的位置）和主唱開口位置的吻合度（0～1）。"""
    try:
        times = [l["t"] for l in lyric_lines(d) if l["text"].strip()]
    except Exception:
        return None
    phrases = voice_phrases(d)
    if len(times) < 4 or len(phrases) < 2:
        return None
    ts = np.array(times, dtype=float)
    onsets = np.array([a for a, _ in phrases])
    k = np.clip(np.searchsorted(onsets, ts), 1, len(onsets) - 1)
    dist = np.minimum(np.abs(ts - onsets[k - 1]), np.abs(ts - onsets[k]))
    return round(float(np.mean(np.exp(-(dist ** 2) / (2 * 0.35 ** 2)))), 2)


def recheck_bad(after: float | None, before: float | None) -> bool:
    """2.1.1：只看「重新分離前後」差多少。歌詞句子常從一段歌聲中間開始，吻合度本來就不高，
    單看分數會把大部分歌都標起來；分離前後明顯變差（掉 0.15 以上）才代表歌聲位置真的變了。"""
    return after is not None and before is not None and before - after >= 0.15


def clear_false_recheck() -> int:
    """2.1.0 的判斷太嚴，把很多歌詞沒問題的歌也標成「建議重新匯入歌詞」：依新的標準重新判斷一次。"""
    n = 0
    for d in LIB.iterdir() if library_ready() else []:
        with library_writer():   # fork（69）：搬移中等搬完，再用新的位置
            d = LIB / d.name
            mp = d / "meta.json"
            if not mp.exists():
                continue
            try:
                m = read_meta(d)
            except Exception:
                continue
            rc = m.get("lyrics_recheck")
            if isinstance(rc, dict) and not recheck_bad(rc.get("fit"), rc.get("before")):
                update_meta(d, lyrics_recheck=None)
                n += 1
    return n


def check_lyrics_after_reseparate(d: Path, before: float | None) -> None:
    """2.1.0：重新分離／分析旋律後，目前的歌詞和新的歌聲位置對不太上 → 標「建議重新匯入歌詞」。
    標記記下當時歌詞檔的時間，之後歌詞有改過（重新匯入、套用線上歌詞、手動調整）就自動消失。"""
    after = lyrics_timing_fit(d)
    bad = recheck_bad(after, before)
    rec = None
    if bad:
        try:
            mt = (d / "lyrics.lrc").stat().st_mtime_ns
        except OSError:
            mt = 0
        rec = {"fit": after, "before": before, "mtime": mt}
    update_meta(d, lyrics_recheck=rec)


class _PhraseStub:
    """讓 voice_fit 直接用算好的開口段落（不用每個候選都重讀 pitch.json）。"""
    def __init__(self, phrases):
        self.phrases = phrases


def recognition_reliable(meta: dict) -> bool:
    """自動辨識的歌詞可不可靠。1.4.7 之前辨識的歌沒有這項資料，視為可靠（維持原本的行為）。"""
    if meta.get("lyrics_recognized") is False and not meta.get("lyrics_quality"):
        return False   # 匯入時沒有自動辨識
    q = meta.get("lyrics_quality")
    return bool(q.get("ok", True)) if isinstance(q, dict) else not meta.get("lyrics_unreliable")


def guess_language(text: str) -> str:
    """從歌詞文字猜語言（沒有自動辨識時用）。"""
    if re.search(r"[\u3040-\u30fa\u30fc-\u30ff]", text):   # fork：同 is_japanese，不含「・」
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    return "en" if re.search(r"[A-Za-z]", text) else ""


def is_info_note(text: str) -> bool:
    """只是告訴使用者「已經自動幫你做了什麼」的說明（不是錯誤、也不用使用者處理）。
    2.4.1：這種說明在打開這首歌練唱後就自動收掉，不會一直掛在歌曲庫。"""
    return text.startswith("已自動") or text.startswith("已用") or "已自動改用合唱模式" in text


def dismiss_notes(d: Path, texts=None, info_only: bool = False) -> int:
    """把歌曲下方的說明收掉：texts＝指定的幾則；info_only＝只收「已自動…」這類說明；都沒給＝全部。回傳收掉幾則。"""
    with _META_LOCK:
        meta = read_meta(d)
        notes = meta.get("notes", [])
        if texts is not None:
            keep = [x for x in notes if x not in set(texts)]
        elif info_only:
            keep = [x for x in notes if not is_info_note(x)]
        else:
            keep = []
        if len(keep) != len(notes):
            meta["notes"] = keep
            write_meta(d, meta)
        return len(notes) - len(keep)


def _lyrics_note(d: Path, note: str | None) -> None:
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        meta = read_meta(d)
        if note and any(h in note for h in NO_LYRICS_NOTES) and _read_lyrics(d).strip():
            note = None   # fork：等搜尋的時候使用者已經放好歌詞，不再叫人去找
        meta["notes"] = [x for x in meta.get("notes", []) if "線上歌詞" not in x] + ([note] if note else [])
        write_meta(d, meta)


def find_and_store_candidates(d: Path, cfg: dict, check=None, apply_first: bool = False, pre=None):
    """回傳要接著做的自動對齊工作（fork，auto_align；套用了沒有時間軸的歌詞時才有），沒有就是 None。"""
    _, cands = find_candidates(d, cfg, check=check, pre=pre)
    meta = read_meta(d)
    # 候選一律保留給使用者看，不再用辨識結果過濾。是否主動提示「有線上歌詞可選」：
    # 辨識可靠時看和辨識結果像不像；辨識不可靠（或沒有辨識）時看歌名和長度。
    if recognition_reliable(meta) and (d / "lyrics_auto.lrc").exists():
        likely = [c for c in cands if c["similarity"] is None or c["similarity"] >= 0.25]
    else:
        likely = [c for c in cands if c.get("title_match", 0) >= 0.5 or (c["diff"] is not None and c["diff"] <= 5)]
    # 和歌聲對不上的（吻合度低於 0.5：一半以上的句子離開口超過 0.5 秒）不自動套用，留給使用者自己挑
    likely = [c for c in likely if c.get("voice_fit") is None or c["voice_fit"] >= 0.5]
    atomic_write_text(d / "lyrics_candidates.json", json.dumps(cands, ensure_ascii=False))
    if meta.get("lyrics_source") in (None, "whisper"):
        update_meta(d, lyrics_pending=bool(likely))
    if not apply_first:
        return
    lrc = d / "lyrics.lrc"
    if meta.get("lyrics_source") or (lrc.exists() and lrc.read_text("utf-8").strip()):
        _lyrics_note(d, None)   # 等搜尋的時候使用者已經自己選好歌詞，不覆蓋
        return
    if not likely:
        _lyrics_note(d, "沒有找到相符的線上歌詞。" + ("可以在練唱畫面的「換歌詞」看看其他候選、" if cands else "可以在練唱畫面")
                     + "貼上歌詞，或用練唱畫面歌詞面板的「重新辨識歌詞」自動辨識。")
        return
    c = likely[0]
    res = apply_candidate(d, c, only_if_empty=True)
    if res is None:
        _lyrics_note(d, None)   # 對齊期間使用者存了歌詞：不覆蓋
        return
    lrc_new, how = res
    lang = guess_language((c.get("plain") or "") + (c.get("synced") or ""))
    if lang and not read_meta(d).get("language"):
        update_meta(d, language=lang)
    _lyrics_note(d, f"已自動套用線上歌詞（{c.get('track') or ''}／{c.get('artist') or ''}，{how}）。"
                    "不對的話可以在練唱畫面的「換歌詞」換其他版本。")
    return None if timed_lines(c.get("synced") or "") else auto_align(d, lrc_new)
