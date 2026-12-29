# 從 pipeline.py 搬出。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


DL_SUFFIX = {"queued": "（排隊下載）", "failed": "（下載失敗）", "cancelled": "（已取消下載）", "paused": "（暫停下載）"}
_DL_RE = re.compile("（(?:排隊下載|下載失敗|已取消下載|暫停下載)）$")

# YouTube 暫時限制這個 IP（429、要求登入確認不是機器人）時，暫停後面所有的下載，不再繼續送請求；
# 使用者確認後按「繼續下載」才會接著下載。只記在記憶體：程式重開時暫停的歌會留著「重新下載」按鈕。
YT_PAUSE: dict = {"on": False, "at": 0.0, "reason": ""}
_RATE_LIMIT_RE = re.compile(r"HTTP Error 429|Too Many Requests|Sign in to confirm you(?:'|’)re not a bot|"
                            r"confirm you(?:'|’)re not a bot|rate[- ]limit|try again later", re.I)


class YouTubeRateLimited(UserError):
    pass


def set_dl_state(d: Path, state: str | None) -> None:
    with _META_LOCK:
        meta = read_meta(d)
        base = _DL_RE.sub("", meta.get("title") or "").strip()
        if base.startswith("YouTube 下載"):
            base = ""
        if state == "cancelled":
            meta["dl_cancelled"] = True   # 預先下載剛好在進行中時，下載完也要維持「已取消」
        elif state == "queued":
            meta.pop("dl_cancelled", None)
        if state:
            meta["dl_state"] = state
            meta["title"] = (base or "YouTube 影片") + DL_SUFFIX[state]
        else:
            meta.pop("dl_state", None)
            meta["title"] = base or "YouTube 歌曲"
        write_meta(d, meta)


def pending_downloads(failed: list | None = None) -> list[dict]:
    """還沒下載完成的 YouTube 歌曲（程式關掉時還在排隊的、失敗的、取消的）。
    舊版沒有記錄狀態：歌名結尾是（排隊下載）的就當作排隊中，有錯誤訊息的當作失敗。failed：見 list_songs。"""
    out = []
    for m in list_songs(failed):
        if not m.get("source_url") or (m.get("steps") or {}).get("import"):
            continue
        st = m.get("dl_state")
        if not st:
            title = m.get("title") or ""
            if not (title.endswith("（排隊下載）") or title.startswith("YouTube 下載")):
                continue
            try:
                d = song_dir(m["id"])
                with _META_LOCK:   # fork：清單是剛才讀的，中間可能按了取消：現在有狀態就用那個，不要蓋掉
                    st = read_meta(d).get("dl_state")
                    if not st:
                        st = "failed" if m.get("notes") else "queued"
                        set_dl_state(d, st)
            except (UserError, OSError) as e:   # fork：這首一時讀不到：其他首照樣接著下載
                log_error("pending_downloads", e)
                if failed is not None:
                    failed.append(m["id"])
                continue
        out.append({**m, "dl_state": st})
    return out


def new_youtube_song(url: str, title: str = "") -> str:
    return _blank_song((title or "YouTube 影片") + DL_SUFFIX["queued"], source_url=url, dl_state="queued")


_YTDLP_UP: dict = {"thread": None}


def _upgrade_ytdlp(report=lambda *a: None) -> None:
    """更新 yt-dlp，等它做完。fork：等的時候每秒呼叫一次 report，按了停止、要搬歌曲庫就不等了；
    pip 不結束，讓它在背景裝完：裝到一半結束會變成沒有 yt-dlp。"""
    if NO_BACKGROUND:
        return
    with _DL_LOCKS_GUARD:
        t = _YTDLP_UP["thread"]
        if not (t and t.is_alive()):   # 上次沒等完的還在裝：接著等它，不同時跑兩個 pip
            t = _YTDLP_UP["thread"] = threading.Thread(target=_pip_ytdlp, daemon=True, name="yt-dlp-pip")
            t.start()
    _wait_ytdlp(report)


def _wait_ytdlp(report) -> None:
    """fork：背景的 pip 還在換 yt-dlp（舊版已經移除、新版還沒放好）時先等它，不然會以為沒有安裝。"""
    while (t := _YTDLP_UP["thread"]) and t.is_alive():
        t.join(1)
        report("正在更新 yt-dlp", 0.02)


def _pip_ytdlp() -> None:
    import subprocess
    # fork（review-refactor-dimensions.md S5）：只裝 wheel（不下載原始碼套件、不執行建置腳本），不連帶更新其他套件；
    # yt-dlp 有 py3-none-any 的 wheel、沒有必要的相依套件（2026-12 查 PyPI）。仍然信任 PyPI 上的 yt-dlp：它本身就會被執行
    try:   # 更新失敗（逾時、pip 開不起來）就用原本的 yt-dlp 再試一次，錯誤訊息照 yt-dlp 的
        subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp", "--only-binary=:all:", "--no-deps",
                        "--disable-pip-version-check"], capture_output=True, timeout=300,
                       creationflags=0x08000000 if sys.platform == "win32" else 0)   # 不要跳出黑色視窗
    except (subprocess.TimeoutExpired, OSError) as e:
        log_error("更新 yt-dlp 失敗", e)


YT_TIMEOUT = 1800   # fork（S8）：yt-dlp 整體逾時（秒），網路卡住時不會一直占著下載佇列


def _kill_tree(p) -> None:
    """fork（S8）：結束子程序和它開的子程序（yt-dlp 轉檔時會再開 ffmpeg），並等它結束。"""
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=0x08000000, timeout=15)
        except (subprocess.TimeoutExpired, OSError):   # taskkill 卡住、開不起來：至少先結束它本身，不要一直占著佇列；它開的 ffmpeg 到練唱台關掉才會跟著結束
            p.kill()
    else:
        p.kill()
    try:
        p.wait(10)
    except Exception:
        p.kill()


def _find_original(d: Path) -> Path | None:
    """fork：下載好的原始檔。檔名多一個點的是暫存檔（original.webm.part、original.temp.m4a），不算。
    webm 轉到一半的 original.opus 從檔名看不出來：呼叫前要先確定下載已經完成（downloaded、prefetched、沒有 dl_state）。"""
    return next((f for f in d.glob("original.*") if f.name.count(".") == 1), None)


def step_youtube(d: Path, url: str, report) -> None:
    import importlib.util
    import subprocess

    import gpu_worker as G
    # fork：重開後恢復、預先下載、重新下載都直接用 meta.json 的 source_url（接用別人的歌曲庫時可能被改過）
    url = clean_youtube_url(url)
    _wait_ytdlp(report)   # 上一首失敗時開始的更新，按了停止後還在裝
    if importlib.util.find_spec("yt_dlp") is None:
        raise UserError("沒有安裝 yt-dlp，無法從 YouTube 下載")
    ff = ffmpeg_path()
    if not ff:
        raise UserError("找不到 ffmpeg，無法轉換 YouTube 音訊")

    def attempt() -> tuple[int, str, str]:
        for f in d.glob("original.*"):   # fork：上次中斷留下的，不能當成這次下載好的；刪不掉就不下載，匯入時分不出是哪一個
            _retry_locked(f.unlink)
        args = [sys.executable, "-m", "yt_dlp", "--no-playlist", "-f", "bestaudio/best",
                # fork：保留 YouTube 原本的編碼（Opus、AAC），不重新壓縮；兩種都不是的才會轉成 MP3，用最高音質
                "-x", "--audio-format", "best", "--audio-quality", "0", "--ffmpeg-location", str(Path(ff).parent),
                # 路徑裡的 % 要寫成 %%，不然 yt-dlp 會當成輸出範本（例如歌曲庫在 D:\100%歌）
                "-o", str(d).replace("%", "%%") + os.sep + "original.%(ext)s", "--force-overwrites", "--no-simulate",
                "--newline", "--progress", "--progress-template", "download:PROG %(progress._percent_str)s",
                "--print", "before_dl:TITLE %(title)s",
                "--print", "before_dl:META %(track)s\t%(artist)s\t%(uploader)s", "--no-warnings",
                "--", url]   # fork：網址放在 -- 後面，不會被當成選項
        flags = 0x08000000 if sys.platform == "win32" else 0   # 不要跳出黑色視窗
        # fork（S8）：stderr 併進 stdout。分開讀時 stderr 寫滿管線緩衝區，會和讀 stdout 的迴圈互相卡住
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", creationflags=flags,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        G._bind_to_job(p)   # 練唱台關掉時，它和它開的 ffmpeg 跟著結束，不會在背景繼續下載
        timed_out = []
        timer = threading.Timer(YT_TIMEOUT, lambda: (timed_out.append(True), _kill_tree(p)))
        timer.daemon = True
        timer.start()
        title, other = "", []
        # fork（Codex r5-6）：讀輸出放在另一個執行緒，這裡每秒檢查一次停止／暫停（report 會丟例外）。
        # 原本只在收到 PROG 時呼叫 report：yt-dlp 卡在取得資料、或 ffmpeg 轉檔沒有輸出時按停止沒反應，要等逾時
        lines: queue.Queue = queue.Queue()

        def pump():
            for ln in p.stdout:
                lines.put(ln)
            lines.put(None)
        threading.Thread(target=pump, daemon=True, name="yt-dlp-out").start()
        last = ("取得影片資訊", 0.01)   # 和開始前的進度訊息相同，沒有輸出時照樣顯示這句
        try:
            while True:
                try:
                    line = lines.get(timeout=1.0)
                except queue.Empty:
                    report(*last)
                    continue
                if line is None:
                    break
                line = line.strip()
                if line.startswith("TITLE "):
                    title = line[6:]
                    if not read_meta(d).get("title_locked"):
                        update_meta(d, title=title[:120])
                elif line.startswith("META "):
                    track, artist, uploader = (line[5:].split("\t") + ["", "", ""])[:3]
                    clean = lambda v: "" if v in ("NA", "None") else v.strip()
                    update_meta(d, yt_track=clean(track), yt_artist=clean(artist), yt_uploader=clean(uploader))
                elif line.startswith("PROG "):
                    m = re.search(r"([\d.]+)%", line)
                    if m:
                        frac = float(m.group(1)) / 100
                        last = (f"從 YouTube 下載音訊 {frac * 100:.0f}%", 0.01 + 0.05 * frac)
                        report(*last)
                elif line:
                    other.append(line)   # 錯誤訊息（原本的 stderr）和其他輸出，判斷失敗原因用
            p.wait()
        finally:
            timer.cancel()
            if p.poll() is None:   # 按了停止（report 丟例外）或出錯：yt-dlp 不能留在背景繼續下載
                _kill_tree(p)
        if timed_out:
            raise UserError(f"YouTube 下載超過 {YT_TIMEOUT // 60} 分鐘沒有完成，已停止。可以稍後再試")
        return p.returncode, title, "\n".join(other[-50:])

    if YT_PAUSE["on"]:
        raise YouTubeRateLimited("YouTube 下載暫停中")
    report("取得影片資訊", 0.01)
    code, title, err = attempt()
    if code and _RATE_LIMIT_RE.search(err):   # 被限制時不要再更新 yt-dlp 重試，避免送更多請求
        raise YouTubeRateLimited(err.strip()[-200:])
    if code:
        if re.search(r"Private video|Video unavailable|This video is unavailable|members-only|"
                     r"confirm your age|age-restricted|age restricted", err):
            raise UserError(f"這部影片無法下載（可能是私人、會員限定或需要登入）：{err.strip()[-200:]}")
        report("下載失敗，更新 yt-dlp 後重試", 0.02)
        _upgrade_ytdlp(report)
        code, title, err = attempt()
        if code and _RATE_LIMIT_RE.search(err):
            raise YouTubeRateLimited(err.strip()[-200:])
        if code:
            raise UserError(f"YouTube 下載失敗：{err.strip()[-240:]}")
    if not _find_original(d):
        raise UserError("YouTube 下載完成，但找不到音訊檔")
    meta = read_meta(d)
    yt = (title or "YouTube 歌曲")[:120]
    if meta.get("title_locked"):   # 從表單匯入：曲名、歌手用表單的寫法
        update_meta(d, yt_title=yt, source_url=url)
    else:
        artist, song = split_artist_title(yt, meta.get("yt_track", ""), meta.get("yt_artist", ""))
        update_meta(d, title=(song or yt)[:120], artist=(meta.get("artist") or artist)[:80], yt_title=yt,
                    source_url=url)
    set_dl_state(d, None)


# 預先下載：顯示卡在處理這首歌的時候，背景先把佇列裡接下來的 YouTube 歌下載好（網路和顯示卡同時工作）。
# 每首歌一把鎖，同一首不會同時被預先下載和正式處理。
_DL_LOCKS: dict = {}
_DL_LOCKS_GUARD = threading.Lock()


def _dl_lock(song_id: str) -> threading.Lock:
    with _DL_LOCKS_GUARD:
        return _DL_LOCKS.setdefault(song_id, threading.Lock())


def prefetch_youtube(song_id: str) -> bool:
    """先下載一首還在排隊的 YouTube 歌（只下載，不處理）。回傳有沒有真的下載。"""
    lock = _dl_lock(song_id)
    if not lock.acquire(blocking=False):
        return False
    try:
        d = song_dir(song_id)
        meta = read_meta(d)
        if YT_PAUSE["on"] or STORAGE.get("closing") or meta.get("steps", {}).get("import") or meta.get("prefetched") \
                or meta.get("prefetch_failed") or meta.get("dl_state") != "queued" or not meta.get("source_url"):
            return False
        checked = [time.monotonic()]

        def cancelled() -> bool:
            return bool(read_meta(d).get("dl_cancelled"))

        def report(*_):
            if time.monotonic() - checked[0] >= 1:   # 下載進度一秒有很多行：最多一秒讀一次檔
                checked[0] = time.monotonic()
                if cancelled():
                    raise JobDeferred()
            if STORAGE["moving"] or STORAGE.get("closing"):
                raise JobDeferred()   # 搬移歌曲庫、安裝更新要開始了：停下來（下載可能超過搬移願意等的時間），之後再下載

        def requeue():   # 還沒處理，維持「排隊」；下載途中被取消的，維持「已取消」
            with _META_LOCK:   # 讀和寫中間按了停止的話，"queued" 會把取消標記拿掉
                set_dl_state(d, "cancelled" if read_meta(d).get("dl_cancelled") else "queued")
        try:
            step_youtube(d, meta["source_url"], report)
        except JobDeferred:
            requeue()
            if cancelled():   # 取消了就不會再處理：下載到一半的不要留著占空間
                for f in d.glob("original.*"):
                    with contextlib.suppress(OSError):
                        _retry_locked(f.unlink)
            return False
        except YouTubeRateLimited as e:
            if not YT_PAUSE["on"]:
                YT_PAUSE.update(on=True, at=time.time(), reason=str(e))
                log_error("youtube rate limited (prefetch)", e)
            requeue()
            return False
        except Exception as e:   # 預先下載失敗沒關係，輪到這首時會再正式下載一次（失敗才標示）
            log_error(f"prefetch {song_id}", e)
            update_meta(d, prefetch_failed=True)
            requeue()
            return False
        update_meta(d, prefetched=True)
        requeue()   # 程式重開也會接著處理
        return True
    finally:
        lock.release()


def _cancel_requested() -> bool:
    """fork：這個工作的使用者按了停止（佇列放在 CURRENT 的檢查函式會丟 JobCancelled；只是暫停的話丟 JobDeferred）。"""
    import gpu_worker as G
    check = getattr(G.CURRENT, "check", None)
    try:
        if check:
            check()
    except JobDeferred:   # 子類別要先接：全部暫停不是停止
        return False
    except JobCancelled:
        return True
    return False


def youtube_job(song_id: str, url: str, after=None):
    """after(song_id)：整首處理完後要做的事（例如先把預設 KEY 的移調版本做好）。"""
    steps = ["import", "separate", "pitch", "lyrics"]
    process = process_song(song_id, steps)
    downloaded = False   # fork：這個工作下載成功過；讓位後佇列重跑同一個 run 時不再下載

    def run(report):
        nonlocal downloaded
        d = song_dir(song_id)
        update_meta(d, notes=[])
        lock, locked = _dl_lock(song_id), False
        try:
            try:
                # 正在預先下載這首時等它下載完；分段等，停止、全部暫停才有反應
                locked = lock.acquire(timeout=0.5)
                while not locked:
                    report("等預先下載完成", 0.02)
                    locked = lock.acquire(timeout=0.5)
                meta = read_meta(d)
                imported = meta.get("steps", {}).get("import") and mix_path(d).exists()
                # fork：預先下載好的歌，還沒輪到就先按了「重新分離」：不再下載，只補沒做完的步驟，不蓋掉已經分好的
                if imported and not downloaded and not any(d.glob("original.*")):
                    downloaded = True
                    steps[:] = [s for s in steps if s == "import" or not meta["steps"].get(s)]   # process 用的是同一份
                # 重跑時：下載好的原始檔還沒匯入，或已經匯入（原始檔已刪掉或改名）
                if downloaded and (_find_original(d) or imported):
                    report("已下載完成", 0.06)
                    if meta.get("dl_state"):   # fork（Codex 審查）：上一次重跑在這裡讓位時標回了排隊下載
                        # 判斷和清除在同一把鎖：剛按了停止（旗標已設、路由可能已寫「已取消」）就不清，不蓋掉已取消
                        with _META_LOCK:
                            if not _cancel_requested() and not read_meta(d).get("dl_cancelled"):
                                set_dl_state(d, None)
                elif meta.get("prefetched") and _find_original(d):
                    report("已預先下載完成", 0.06)
                    update_meta(d, prefetched=False)
                    set_dl_state(d, None)
                else:
                    step_youtube(d, url, report)
                downloaded = True
            finally:
                if locked:
                    lock.release()
        except JobDeferred:
            # fork：讓位途中按了停止，停止的路由已經標成已取消，不能再改回排隊。判定和寫回在同一把鎖：
            # 中間才按停止的話，路由寫的 "cancelled" 會排在後面
            with _META_LOCK:
                if not _cancel_requested() and not read_meta(d).get("dl_cancelled"):
                    set_dl_state(d, "queued")   # 暫停：之後會重新下載，不算取消
            raise
        except JobCancelled:
            set_dl_state(d, "cancelled")
            raise
        except YouTubeRateLimited as e:
            if not YT_PAUSE["on"]:
                YT_PAUSE.update(on=True, at=time.time(), reason=str(e))
                log_error("youtube rate limited", e)
            set_dl_state(d, "paused")
            update_meta(d, notes=["YouTube 暫時限制下載，已暫停。過幾小時後按「繼續下載」或「重新下載」。"])
            return   # 不算錯誤：後面排隊的歌也會照樣停下來，不會再連到 YouTube
        except Exception as e:
            set_dl_state(d, "failed")
            update_meta(d, notes=[f"{e}　可以按「重新下載」再試一次，或刪除這一項。"])
            raise
        process(report)
        if after:
            try:
                after(song_id)
            except Exception as e:
                log_error("youtube_job after", e)
    return run
