# 從 pipeline.py 搬出（tests/tools/split_moves.py，docs/pipeline-split-plan.md 方式一）。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


def process_song(song_id: str, steps: list[str], cfg_override: dict | None = None):
    lrc_before = _read_lyrics(LIB / song_id)   # 排入時的歌詞：之後手動儲存的版本，辨識完不覆蓋
    saves_before = MANUAL_SAVES.get(song_id, 0)
    restored = getattr(RESTORING, "on", False)   # 重開後排回來的：不知道手動歌詞是不是排入之後存的

    def run(report):
        d = song_dir(song_id)
        cfg = dict(load_config(), **(cfg_override or {}))
        meta = read_meta(d)
        recheck = "import" not in steps and ("separate" in steps or "pitch" in steps) and (d / "lyrics.lrc").exists()
        fit_before = lyrics_timing_fit(d) if recheck else None   # 重新分離前，歌詞和舊的歌聲位置吻合度
        # fork：讓位後佇列從頭重跑這個工作時，已經匯入完成（有 mix、原始檔在 step_import 結尾刪掉了）不再匯入
        redo = "import" in steps and (not stem_path(d, "mix").exists() or any(d.glob("original.*")))
        if redo or not meta["steps"].get("import"):
            step_import(d, report)
        # 2.3.2：匯入時（不自動辨識）先上網抓歌詞，和分離同時進行；分離完先套用歌詞，
        # 再用歌詞逐句檢查主唱有沒有被分到合音、搬回來，最後才分析旋律——一次做好，不用事後再補一輪。
        early = None
        if ("lyrics" in steps and "import" in steps and "separate" in steps
                and not cfg.get("auto_recognize_lyrics", False)
                and not (d / "lyrics.lrc").exists() and not meta.get("lyrics_source")):
            early = _early_lyrics(read_meta(d))
        if "separate" in steps:
            # 2.3.2：直播中不管是匯入、優先處理或重新處理，都改用 CPU＋標準模型（不碰顯示卡），下播後自動補做
            light = live_light_cfg(cfg)
            if light:   # 直播中匯入：先用輕量模型，直播結束後自動補做高品質分離
                cfg.update(light)
                update_meta(d, live_light=True)
                report("直播中：改用輕量模型分離（下播後自動補做高品質分離）", 0.1)
            used_light = step_separate(d, cfg, report)
            # fork（69）：依實際的分離方式。補做時顯示卡又卡住、中途改用 CPU＋標準模型，還要再補做高品質分離
            if not light and not used_light and meta.get("live_light"):
                update_meta(d, live_light=False)   # 高品質分離補做完成
            recognize = "lyrics" in steps and not ("import" in steps and not cfg.get("auto_recognize_lyrics", False))
            if not recognize:   # 接下來只剩分析旋律、存檔：下一首可以先開始分離
                getattr(report, "gpu_done", lambda: None)()
            measure_stem_loudness(d)   # 各音軌響度，播放時依開著的音軌調整音量
        if early is not None:
            early = _apply_early_lyrics(d, cfg, early, report)
        getattr(report, "stems_done", lambda: None)()   # 之後只分析旋律、歌詞
        if "pitch" in steps:
            step_pitch(d, cfg, report)
        if recheck:
            try:
                check_lyrics_after_reseparate(d, fit_before)
            except Exception as e:
                log_error("check_lyrics_after_reseparate", e)
        if early:
            pass   # 歌詞已經在分離後套用（或確定找不到），不用再排背景搜尋
        elif "lyrics" in steps and "import" in steps and not cfg.get("auto_recognize_lyrics", False):
            # 1.6.5：匯入時預設不自動辨識（準度不穩、又佔顯示卡），直接套用線上搜尋到的第一個版本
            report("排入線上歌詞搜尋（背景進行）", 0.97)
            with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
                meta = read_meta(d)
                meta["steps"]["lyrics"] = True
                meta["lyrics_recognized"] = False
                meta["notes"] = [x for x in meta.get("notes", []) if "歌詞" not in x and "辨識" not in x] + [
                    "正在背景搜尋線上歌詞，找到後會自動套用。"]
                write_meta(d, meta)
            search_lyrics_later(d, cfg, apply_first=True)
        elif "lyrics" in steps:
            try:
                step_lyrics(d, dict(cfg, _lrc_before=lrc_before, _manual_saves=saves_before,
                                    _keep_manual=restored), report)   # 歌詞相關的提示由 step_lyrics 自己更新
            except JobDeferred:
                raise
            except JobCancelled:
                with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
                    meta = read_meta(d)
                    meta["notes"] = [x for x in meta.get("notes", []) if "歌詞" not in x] + [
                        "已停止辨識歌詞。可以在練唱畫面貼上或搜尋歌詞，或用練唱畫面歌詞面板的「重新辨識歌詞」再試一次。"]
                    write_meta(d, meta)
                raise
            except Exception as e:
                if _overlap_oom(e):
                    raise   # fork（36）：重疊處理時記憶體不夠，交給佇列一次一首重做，不算辨識失敗
                traceback.print_exc()
                with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
                    meta = read_meta(d)
                    meta["notes"] = [x for x in meta.get("notes", []) if "歌詞" not in x] + [
                        f"歌詞辨識沒有完成：{e}。可以在練唱畫面貼上歌詞。"]
                    write_meta(d, meta)
            # 線上歌詞搜尋要等網站回應（網站忙的時候可能要幾十秒），改在背景做，不卡住下一首歌的處理
            report("排入線上歌詞搜尋（背景進行）", 0.97)
            search_lyrics_later(d, cfg)
    return run


_LYRICS_POOL = None
_EARLY_POOL = None


def _early_lyrics(meta: dict):
    """在背景先上網搜尋歌詞（只抓資料，不需要分離結果）。回傳 Future。"""
    global _EARLY_POOL
    from concurrent.futures import ThreadPoolExecutor
    if _EARLY_POOL is None:
        _EARLY_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lyrics-early")
    return _EARLY_POOL.submit(fetch_candidates, meta, "", None, 45)


def _apply_early_lyrics(d: Path, cfg: dict, fut, report) -> bool:
    """分離完：等先前的歌詞搜尋（最多再等 45 秒），套用最相符的版本，再逐句檢查主唱。
    回傳 True＝這一步處理完了（套用、或確定沒有相符的）；False＝搜尋失敗，交回原本的背景搜尋。"""
    report("套用線上歌詞、檢查主唱有沒有被分到合音", 0.62)
    import gpu_worker as G
    check = getattr(G.CURRENT, "check", None)
    end = time.time() + 45
    while not fut.done() and time.time() < end:
        if check:
            check()
        time.sleep(0.3)
    if not fut.done():
        return False
    try:
        pre = fut.result()
        run = find_and_store_candidates(d, cfg, apply_first=True, pre=pre)
    except Exception as e:
        log_error("early lyrics", e)
        return False
    if run:   # fork：歌詞沒有時間：先逐字對齊，下面逐句檢查主唱才有正確的時間可以用
        try:
            run(lambda step, p: report(step, 0.62))
        except JobDeferred:   # 讓位後從頭重跑時已經有歌詞，不會再走到這裡：對齊另外排
            if ALIGN_SUBMIT:
                ALIGN_SUBMIT(d.name, run)
            raise
        except JobCancelled:
            raise
        except JobSkipped:   # 歌詞和歌聲對不上：留著粗略的時間
            pass
        except Exception as e:   # 例如歌詞檔被別的程式鎖住：留著粗略的時間，匯入照常做完
            log_error("early align", e)
    with _META_LOCK:
        meta = read_meta(d)
        meta["steps"]["lyrics"] = True
        meta.setdefault("lyrics_recognized", False)
        write_meta(d, meta)
    if (d / "lyrics.lrc").exists():
        moved = 0.0
        try:
            moved = fix_lead_gaps(d)   # 有歌詞了：逐句檢查一次（分離時只看得到整段的）
        except Exception as e:
            log_error("fix_lead_gaps(early)", e)
        # fork：剛把句子從合音搬回主唱，或自動改用合唱模式：前面對齊時聽到的主唱不完整（不管有沒有對上），再對一次。
        # 歌詞可能已經換成對齊過的，舊的 run 會以為使用者改過，要用現在的歌詞重做一個
        if run and ALIGN_SUBMIT and (moved or meta.get("vocal_mode") != "all" and read_meta(d).get("vocal_mode") == "all"):
            again = auto_align(d, _read_lyrics(d))
            if again:
                ALIGN_SUBMIT(d.name, again)
    return True


def search_lyrics_later(d: Path, cfg: dict, apply_first: bool = False) -> None:
    """在背景依序搜尋線上歌詞（一次一首），結果出來後歌曲庫會標「有線上歌詞可選」。
    apply_first：沒有自動辨識的歌，直接套用最符合的第一個版本。"""
    global _LYRICS_POOL
    from concurrent.futures import ThreadPoolExecutor
    if _LYRICS_POOL is None:
        _LYRICS_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lyrics-search")

    gen = library_gen()   # 排隊期間切換到另一份歌曲庫（可能有同編號的歌）：不寫進那份

    def run():
        align = None
        # fork（69）：搬移中等搬完，再用新的位置。上網搜尋（最久 45 秒）不佔寫入者：不然這段時間「改用現有歌曲庫」會等到逾時
        err = None
        try:
            with library_writer_since(gen) as same:
                dd = LIB / d.name
                if not same or not dd.exists():
                    return
                meta = read_meta(dd)
            pre = fetch_candidates(meta)
        except Exception as e:
            traceback.print_exc()   # 沒有網路或網站不通時，維持辨識結果
            pre, err = None, e
        with library_writer_since(gen) as same:
            dd = LIB / d.name
            if not same or not dd.exists():
                return
            try:
                if err is None:
                    align = find_and_store_candidates(dd, cfg, apply_first=apply_first, pre=pre)
            except Exception as e:
                traceback.print_exc()
                err = e
            if err is not None and apply_first:
                _lyrics_note(dd, f"線上歌詞搜尋失敗（{err}）。可以在練唱畫面用「換歌詞」再試一次，或用練唱畫面歌詞面板的「重新辨識歌詞」自動辨識。")
        if align and ALIGN_SUBMIT:   # fork：套用了沒有時間的歌詞：排進處理佇列逐字對齊，不在這個背景執行緒搶顯示卡
            ALIGN_SUBMIT(d.name, align)
    _LYRICS_POOL.submit(run)
