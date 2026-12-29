# 從 pipeline.py 搬出。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


def ffmpeg_path() -> str | None:
    """找 ffmpeg：系統安裝的，或 imageio-ffmpeg 附帶的。並放進 PATH，讓 audio-separator 也找得到。"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        src = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None
    bindir = ROOT / "bin"
    bindir.mkdir(exist_ok=True)
    dst = bindir / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        shutil.copy2(src, dst)
    os.environ["PATH"] = str(bindir) + os.pathsep + os.environ.get("PATH", "")
    return str(dst)


YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")


def clean_youtube_url(url: str) -> str:
    from urllib.parse import parse_qs, urlparse
    url = (url or "").strip()
    u = urlparse(url if "://" in url else "https://" + url)
    host = (u.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        raise UserError("這不是 YouTube 網址")
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif u.path.startswith(("/shorts/", "/live/")):
        vid = u.path.split("/")[2]
    else:
        vid = (parse_qs(u.query).get("v") or [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        raise UserError("網址裡找不到影片編號，請貼上單一影片的網址")
    return f"https://www.youtube.com/watch?v={vid}"


# ---------------------------------------------------------------- 批次匯入（多個網址、歌單、歌名搜尋、Excel）

BATCH_MAX = 1000   # 一次最多幾首（表單可能有好幾百首）


def _ydl():
    _wait_ytdlp(lambda *a: None)   # fork：背景正在更新 yt-dlp 時先等它，換檔案的途中載入會失敗
    import yt_dlp
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                             "extract_flat": "in_playlist", "socket_timeout": 20})


def _entry(e: dict) -> dict:
    vid = e.get("id") or ""
    return {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": e.get("title") or "",
            "duration": e.get("duration"), "channel": e.get("channel") or e.get("uploader") or ""}


def _playlist_id(line: str) -> str | None:
    from urllib.parse import parse_qs, urlparse
    u = urlparse(line if "://" in line else "https://" + line)
    if (u.hostname or "").lower() not in YOUTUBE_HOSTS:
        return None
    lid = (parse_qs(u.query).get("list") or [""])[0]
    # RD 開頭是 YouTube 自動產生的「合輯」，不是真的歌單：只取那一首
    if lid and not lid.startswith("RD") and (u.path.startswith("/playlist") or lid):
        return lid
    return None


def resolve_line(line: str) -> list[dict]:
    """把一行輸入變成要下載的影片清單：影片網址、歌單網址，或「歌手 歌名」（到 YouTube 搜尋第一筆）。"""
    line = re.sub(r"\s+", " ", line.replace("\t", " ")).strip()
    if not line:
        return []
    is_url = re.match(r"^(https?://)?([\w-]+\.)*(youtube\.com|youtu\.be)/", line, re.I)
    with _ydl() as ydl:
        if is_url and _playlist_id(line):
            info = ydl.extract_info(f"https://www.youtube.com/playlist?list={_playlist_id(line)}", download=False)
            items = [_entry(e) for e in (info.get("entries") or []) if e and e.get("id")]
            for it in items:
                it["from"] = f"歌單：{info.get('title') or ''}"
            return items[:BATCH_MAX]
        if is_url:
            url = clean_youtube_url(line)
            try:
                info = ydl.extract_info(url, download=False, process=False)
                it = _entry(info)
            except Exception:
                it = {"id": url[-11:], "url": url, "title": "", "duration": None, "channel": ""}
            return [it]
        info = ydl.extract_info(f"ytsearch1:{line}", download=False)
        items = [_entry(e) for e in (info.get("entries") or []) if e and e.get("id")]
        for it in items:
            it["from"] = f"搜尋：{line}"
        return items[:1]


def resolve_lines(lines: list, rows=None) -> list[dict]:
    """多行一起解析（同時查 4 行）。每一行的結果依原本順序排好；失敗的行也會列出來，附上原因。
    rows：從表單讀到的資料（以 line 對應）。表單有 YouTube 網址的直接用，不去搜尋；
    歌曲庫裡已經有同一個網址的歌，標成「更新資訊」（套用表單的歌手、曲名、KEY，不重新下載）。"""
    from concurrent.futures import ThreadPoolExecutor
    if isinstance(rows, list):   # 表單：每一列各自對應（同名的歌也不會混在一起）
        pairs = [(str(r.get("line") or "").strip(), r, r.get("row") or i + 2) for i, r in enumerate(rows) if isinstance(r, dict)]
        pairs = [p for p in pairs if p[0]][:BATCH_MAX]
    else:
        rows = rows or {}
        pairs = [(l, rows.get(l) or {}, None) for l in (str(x).strip() for x in lines) if l][:BATCH_MAX]
    by_url = {m.get("source_url"): m for m in list_songs() if m.get("source_url") and (m.get("steps") or {}).get("import")}
    # 已經下載好或正在排隊的算重複；之前下載失敗／取消的不算（勾選後會用原本那一項重新下載）
    existing = {m.get("source_url"): m.get("title") for m in list_songs()
                if m.get("source_url") and ((m.get("steps") or {}).get("import") or m.get("dl_state") not in ("failed", "cancelled"))}

    def one(pair):
        line, row, rowno = pair
        meta = {k: row.get(k) for k in ("artist", "song", "key", "lang", "category") if row.get(k) not in (None, "")}
        try:
            if row.get("url"):
                items = [{"id": row["url"][-11:], "url": row["url"], "title": row.get("song") or line,
                          "duration": None, "channel": row.get("artist") or "", "from": "表單網址"}]
            else:
                items = resolve_line(line)
            return [dict(it, input=line, sheet=meta or None, row=rowno) for it in items] \
                or [{"input": line, "error": "找不到符合的影片", "row": rowno}]
        except UserError as e:
            return [{"input": line, "error": str(e), "row": rowno}]
        except Exception as e:
            log_error(f"resolve({line})", e)
            return [{"input": line, "error": f"查詢失敗：{type(e).__name__}", "row": rowno}]
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = list(pool.map(one, pairs))
    out, seen = [], set()
    for g in groups:
        for it in g:
            if it.get("url"):
                it["dup"] = existing.get(it["url"]) or ("（清單裡重複）" if it["url"] in seen else None)
                old = by_url.get(it["url"])
                if old and it.get("sheet") and it["url"] not in seen:   # 舊歌：用表單資料更新
                    it["dup"] = None
                    it["update"] = {"id": old["id"], "title": old.get("title")}
                seen.add(it["url"])
            out.append(it)
    return out[:BATCH_MAX]


def _unescape_formula(s: str) -> str:
    """匯出 CSV 時 = + - @ 開頭的歌手、曲名前面加了 '（exporter.songlist_csv），匯回來時拿掉。"""
    return s[1:] if s[:1] == "'" and s[1:].lstrip().startswith(("=", "+", "-", "@")) else s


SHEET_MAX_COLS = 100   # 歌單只用到前面幾欄
SHEET_MAX_XML = 20 << 20   # 工作表、共用字串解壓後的上限
SHEET_MAX_ROWS = 20 * BATCH_MAX   # 有內容的列讀到這麼多就停：幾十 KB 的 .xlsx 可以有近百萬列，全部留著會吃掉 1 GB 以上
SHEET_MAX_CELL = 1000   # 一個共用字串最多幾個字：很長的可以被幾十萬格引用，每格各存一份就會吃光記憶體。其他寫法每格的字都在檔案裡，檔案大小已經限制了


def _find_youtube(text: str) -> str:
    """fork：這一格裡第一個單一影片的 YouTube 網址，沒有就是空的。
    前面的網域不寫進正規式：碰到很長的一格文字，時間會是字數的平方。找到後再往前補齊，other.youtube.com、evil-youtube.com
    才不會被當成 YouTube；前面是 / @ ?u= 的是別的網址的一部分，也不算。有寫 https:// 的照樣用：Google 試算表匯出的連結會包成
    google.com/url?q=https://www.youtube.com/…，要的就是裡面那支影片。
    網址只到網址會用的字為止：後面緊接著括號、逗號、中文，或再接一個網址都可以。"""
    import string
    for m in re.finditer(r"youtu(be\.com|\.be)/[\w./?=&%#@:~+-]+", text, re.I | re.A):
        before = text[max(0, m.start() - 100):m.start()]
        head = before.rstrip(string.ascii_letters + string.digits + "._-")
        if re.search(r"(?<!:/)/$|[@%#]$|[?&][\w.-]*=?$", head):
            continue
        with contextlib.suppress(UserError):   # 頻道、歌單：同一格後面可能還有影片
            return clean_youtube_url(before[len(head):] + m.group().rstrip(".:"))
    return ""


def read_sheet(data: bytes, name: str) -> list[dict]:
    """讀 Excel（.xlsx）或 CSV。認得「歌手」「曲名」「備註／KEY」「語言」和 YouTube 網址欄：
    回傳每一列 {line, artist, song, key, lang, url}。line 是給搜尋用的「歌手 曲名」（沒有網址時才會去搜尋）。"""
    import csv
    import io
    ext = Path(name).suffix.lower()
    rows: list[list[str]] = []
    nums: list[int] = []   # 每一列在表單裡是第幾列（給使用者對照）
    if ext == ".xlsx":
        import zipfile
        import zlib
        import xml.etree.ElementTree as ET
        # CRC、壓縮資料、檔名壞掉，有密碼、不支援的版本和壓縮方式，XML 壞掉、宣告不認得或不支援的編碼
        broken = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, LookupError, ValueError, ET.ParseError)
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except broken:
            raise UserError("讀不到這個 Excel 檔，請另存成 .xlsx 或 .csv 再試")

        def xml(name: str):   # fork：XML 壞掉原本丟 ParseError（500）
            try:
                # Excel 只用這兩種。bzip2、LZMA 一次會解出整塊，下面的上限擋不住（Python 3.11.17 才修，3.11.9 之後沒有 Windows 安裝檔）
                if z.getinfo(name).compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise NotImplementedError
                with z.open(name) as f:   # 檔頭寫的大小可以是假的：邊解壓邊限制，不會先吃掉幾百 MB 記憶體
                    raw = f.read(SHEET_MAX_XML + 1)
                if len(raw) > SHEET_MAX_XML:
                    raise UserError("這個 Excel 檔太大，請只保留歌單需要的欄位和列再匯入")
                # Excel 不會寫 DOCTYPE。有的話可以自訂實體，幾百 KB 展開成幾 GB，上面的上限擋不住：不交給解析器，直接找這串字。
                # 拿掉 \0 是為了 UTF-16；其他編碼的這幾個字和 ASCII 不一樣的話，Expat 本來就不收
                if b"<!DOCTYPE" in raw.replace(b"\0", b""):
                    raise NotImplementedError
                return ET.fromstring(raw)
            except broken:
                raise UserError("讀不到這個 Excel 檔，請另存成 .xlsx 或 .csv 再試") from None
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in xml("xl/sharedStrings.xml").findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])).strip()[:SHEET_MAX_CELL].strip())   # 前後沒有空白，下面的 strip() 才不會每格複製一份
        sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not sheets:
            raise UserError("Excel 檔裡沒有工作表")
        first = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in sheets else sheets[0]
        no = 0
        for r in xml(first).iter("{%s}row" % ns["m"]):
            try:
                no = int(r.get("r") or no + 1)   # 規格允許省略 r，接在前一列後面
            except ValueError:
                raise UserError("讀不到這個 Excel 檔，請另存成 .xlsx 或 .csv 再試") from None
            cells = {}
            col = 0
            for c in r.findall("m:c", ns):
                ref = re.match(r"([A-Z]+)", c.get("r") or "")
                if ref:
                    col = 0
                    for ch in ref.group(1)[:4]:   # 欄位代號不設上限的話，幾百位元組的檔案就能吃光記憶體
                        col = col * 26 + ord(ch) - 64
                else:   # fork：規格允許省略 r，接在前一格後面（原本省略時都算 A 欄，r="" 丟 AttributeError）
                    col += 1
                if col > SHEET_MAX_COLS:
                    continue
                t, v = c.get("t"), c.find("m:v", ns)
                if t == "s" and v is not None:
                    try:
                        if (i := int(v.text)) < 0:   # 負的會從後面數，變成別首歌的字
                            raise IndexError
                        val = shared[i]
                    except (IndexError, ValueError, TypeError):
                        raise UserError("讀不到這個 Excel 檔，請另存成 .xlsx 或 .csv 再試") from None
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
                else:
                    val = v.text if v is not None else ""
                cells[col] = (val or "").strip()
            if any(cells.values()):
                rows.append([cells.get(i, "") for i in range(1, max(cells) + 1)])
                nums.append(no)
                if len(rows) >= SHEET_MAX_ROWS:
                    break
    elif ext in (".csv", ".txt", ".tsv"):
        text = None
        for enc in ("utf-8-sig", "cp950", "gbk"):   # cp950：台灣 Excel 存的 Big5，比 big5 多「恒」「碁」等字
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise UserError("讀不到這個檔案的文字編碼")
        dialect = "excel-tab" if ext == ".tsv" or ("\t" in text and "," not in text) else "excel"
        try:
            for no, r in enumerate(csv.reader(io.StringIO(text), dialect=dialect), 1):
                r = [c.strip() for c in r]
                if any(r):
                    rows.append(r)
                    nums.append(no)
                    if len(rows) >= SHEET_MAX_ROWS:
                        break
        except csv.Error:   # 例如一格超過 131,072 個字（多半是引號沒有成對）
            raise UserError("讀不到這個檔案：有一格的文字太長，或引號沒有成對。請檢查後再匯入") from None
    elif ext == ".xls":
        raise UserError("舊版 Excel（.xls）請先另存成 .xlsx 或 .csv")
    else:
        raise UserError("只支援 .xlsx、.csv 或 .txt")
    if not rows:
        return []
    head = [c.lower() for c in rows[0]]
    find = lambda keys: next((i for i, c in enumerate(head) if any(k in c for k in keys)), None)
    ai = find(["歌手", "演唱", "藝人", "artist", "singer"])
    ti = find(["曲名", "歌名", "歌曲", "標題", "title", "song", "name"])
    ki = find(["key", "升降", "調"])
    if ki is None:
        ki = find(["備註", "note", "memo"])   # 雷虎的歌單：備註欄放的是升降 KEY
    li = find(["語言", "language", "lang"])
    ui = find(["ytlink", "youtube", "yt"])
    cell = lambda r, i: r[i].strip() if i is not None and i < len(r) else ""
    out = []
    if ai is not None or ti is not None:
        for r, rowno in zip(rows[1:], nums[1:]):
            if len(out) >= BATCH_MAX:
                break
            artist, song = _unescape_formula(cell(r, ai)), _unescape_formula(cell(r, ti))
            if not (artist or song):
                continue
            # 先看網址欄，沒有再找整列
            url = next(filter(None, map(_find_youtube, ([cell(r, ui)] if ui is not None else []) + r)), "")
            lang = sheet_language(cell(r, li))
            out.append({"line": " ".join(x for x in (artist, song) if x), "artist": artist, "song": song,
                        "key": parse_key(cell(r, ki)), "lang": lang[0] if lang else None,
                        "category": lang[1] if lang else None, "url": url, "row": rowno})
    else:
        out = [{"line": " ".join(c for c in r if c)} for r in rows[:BATCH_MAX]]
    return out[:BATCH_MAX]
