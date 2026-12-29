"""啟動時開的背景工作（app.main 啟動；契約沙盒從 app 模組替換掉）。"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import sys
import threading
import time

import pipeline as P

from .common import (
    _VARIANT_USED,
    jobs,
    prerender_key,
    queue_fine,
    queue_max,
    resume_steps,
    submit_all,
    submit_back,
    submit_steps,
    submit_unfinished,
    submit_upgrade,
    unfinished_steps,
    vjobs,
    yt_submit,
)
from .library import _LOUD_BUSY, _LOUD_LOCK
from .live import _SETLIST_LOCK, _setlist_read


def prefetcher() -> None:
    """背景預先下載：佇列裡接下來的兩首 YouTube 歌，趁顯示卡在處理別首時先下載好。"""
    while True:
        time.sleep(3)
        try:
            if P.YT_PAUSE["on"] or jobs.paused:   # fork：全部暫停時 YouTube 下載也停，預先下載跟著停
                continue
            for sid in jobs.upcoming("youtube", 2):
                with P.library_writer():   # fork（69）：搬移中等搬完（下載會寫進歌曲資料夾）
                    P.prefetch_youtube(sid)
        except Exception as e:
            P.log_error("prefetcher", e)


def resume_downloads() -> list[str]:
    """程式關掉時還在排隊的 YouTube 下載，重新開啟後自動接著排隊（失敗、取消的不會自動重試）。
    fork：回傳這次讀不到的（網路磁碟斷線、檔案被鎖住），隔一下要再叫一次；排過的不會重複排。"""
    failed: list[str] = []
    todo: list[dict] = []
    try:
        todo = sorted(P.pending_downloads(failed), key=lambda m: m.get("created") or 0)
    except OSError as e:
        failed.append(str(e))
    except Exception as e:
        P.log_error("resume_downloads", e)
    for m in todo:
        try:
            # fork：排回佇列時畫面已經能用，使用者可能先按了重新下載、加入新歌或取消。清單是剛才讀的，也可能來自快取：
            # 排之前再讀一次，讀清單時剛好失敗的不再排，現在讀不到的下次再試（排下去會馬上失敗，也不會再試）
            if m["dl_state"] == "queued" and m["id"] not in jobs.touched_songs() \
                    and P.read_meta(P.song_dir(m["id"])).get("dl_state") == "queued":
                yt_submit(m["id"], m["source_url"])
        except (P.LibraryMissing, OSError):
            failed.append(m["id"])
        except Exception as e:   # 例如剛好刪掉了：後面的照排
            P.log_error("resume_downloads", e)
    if not P.library_ready():   # 讀到一半斷線：後面的歌看起來像不在
        failed.append(str(P.LIB))
    return failed


# ---------------------------------------------------------------- 啟動

def watch_parent() -> None:
    """桌面版啟動時帶 --parent-pid：視窗程式結束（包含被強制關閉）時，伺服器跟著結束。"""
    if "--parent-pid" not in sys.argv:
        return
    pid = int(sys.argv[sys.argv.index("--parent-pid") + 1])

    def wait():
        if sys.platform == "win32":
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
            if h:
                k.WaitForSingleObject(h, 0xFFFFFFFF)
        else:
            while True:
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
                time.sleep(2)
        os._exit(0)

    threading.Thread(target=wait, daemon=True).start()


def _fix_hui_lrc(t: str) -> str:
    return P.fix_hui_text(t) if "迴" in t and not P.is_japanese(t) else t


def _fix_hui_candidates(raw: str) -> str:
    c = json.loads(raw)
    hit = False
    for x in c if isinstance(c, list) else []:
        if not isinstance(x, dict):
            continue
        for k in ("synced", "plain", "preview"):
            v = x.get(k)
            if isinstance(v, str) and "迴" in v and not P.is_japanese(v):
                v2 = P.fix_hui_text(v)
                if v2 != v:
                    x[k] = v2
                    hit = True
    return json.dumps(c, ensure_ascii=False) if hit else raw


def fix_hui_library() -> None:
    """2.3.6：舊版把歌詞轉繁體時，會把「回」誤改成「迴」（例如「擠回路邊」→「擠迴路邊」）。
    已經存下來的歌詞和線上歌詞候選改回「回」（「輪迴」「巡迴」這類慣用「迴」的詞不動），做一次就留記號。"""
    flag = P.DATA / ".hui_fixed"   # fork（S28）：程式自己的資料放 P.DATA，和 .duet_cleaned 一樣
    if flag.exists():
        return
    n = 0
    try:
        dirs = [d for d in P.LIB.iterdir() if d.is_dir()]
    except OSError:
        return
    for d in dirs:
        with P.library_writer():   # fork（69）：搬移中等搬完，再用新的位置
            d = P.LIB / d.name
            try:
                changed = False
                for f in d.glob("lyrics*.lrc"):
                    # fork（2.3.6 審查）：和存歌詞的請求一樣在鎖裡讀改寫，不蓋掉剛存的（A2：鎖由 rewrite_text 拿）
                    changed |= P.rewrite_text(f, _fix_hui_lrc)
                P.rewrite_text(d / "lyrics_candidates.json", _fix_hui_candidates)
                n += changed
            except Exception as e:
                P.log_error("fix_hui_library", e)
    if n:
        print(f"[lyrics] {n} 首歌的歌詞把誤轉的「迴」改回「回」", flush=True)
    try:
        flag.write_text("1", "utf-8")
    except OSError:
        pass


def twp_fix_library() -> None:
    """2.3.6：11/13 以前抓的線上歌詞，轉繁體時被換成台灣電腦用語（窗口→視窗、打開→開啟、循環→迴圈…）。
    在背景一首一首重新抓當初那份歌詞的原文，只把被改壞的詞改回來。直播中暫停；做完留記號，之後不再跑。
    中途關掉程式，下次從沒做完的繼續。"""
    flag = P.DATA / ".twp_fixed.json"   # fork（S28）：程式自己的資料放 P.DATA，和 .duet_cleaned 一樣
    try:
        st = json.loads(flag.read_text("utf-8")) if flag.exists() else {}
    except Exception:
        st = {}
    if st.get("done"):
        return
    seen = set(st.get("seen") or [])
    _QUEUE_READY.wait()
    time.sleep(60)
    fixed = int(st.get("fixed") or 0)
    retry = False   # fork（2.3.6 同步審查 P2）：有網路暫時失敗、要下次再試的歌，整輪做完也不能記成完成
    try:
        lib0 = P.LIB.resolve()
        dirs = sorted(d for d in P.LIB.iterdir() if d.is_dir())
    except OSError:
        return
    for i, d in enumerate(dirs):
        if d.name in seen:
            continue
        while P.live_status()["hold"]:
            time.sleep(60)
        if P.LIB.resolve() != lib0:
            return   # fork（2.3.6 審查）：搬移或換了歌曲庫：手上是舊的清單，下次開程式從沒做完的繼續（不記完成）
        try:
            # fork（69、2.3.6 審查）：寫入者在 twp_fix_song 寫回時才登記，連網那段不佔著；搬移後用新的位置
            hit = (P.LIB / d.name / "lyrics_candidates.json").exists() and P.twp_fix_song(P.LIB / d.name)
            if P.LIB.resolve() != lib0:
                return   # 連網期間換了歌曲庫：twp_fix_song 沒寫，這首不能記成做過（最後一首時也不能記完成）
            if hit:
                fixed += 1
                print(f"[lyrics] 修正舊版轉繁體改壞的用詞：{d.name}", flush=True)
            seen.add(d.name)
        except (OSError, http.client.HTTPException) as e:   # fork（2.3.6 審查）：回應被截斷（IncompleteRead）也是網路問題
            P.log_error(f"twp_fix {d.name}", e)   # 網路問題：下次開程式再試這首
            if getattr(e, "code", None) in (400, 404, 410):
                seen.add(d.name)    # 網站上已經沒有這份歌詞
            else:
                retry = True
        except Exception as e:
            P.log_error(f"twp_fix {d.name}", e)
            seen.add(d.name)        # 資料有問題的就跳過，不要每次重試
        if i % 20 == 0:
            try:
                P.atomic_write_text(flag, json.dumps({"seen": sorted(seen), "fixed": fixed}))
            except OSError:
                pass
        time.sleep(0.3)
    if P.LIB.resolve() != lib0:
        return
    try:
        P.atomic_write_text(flag, json.dumps({"seen": sorted(seen), "fixed": fixed} if retry else {"done": True, "fixed": fixed}))
    except OSError:
        pass
    if fixed:
        print(f"[lyrics] 共 {fixed} 首歌修正了舊版轉繁體改壞的用詞", flush=True)


def remove_duet_leftovers() -> None:
    """1.7.0 測試版的「男女對唱」已經拿掉：清掉它留下的模型（約 530 MB）、每首歌的男聲／女聲軌與聲部標記。
    只需要做一次，做完留一個記號，之後啟動不用再掃整個歌曲庫。"""
    import shutil
    flag = P.DATA / ".duet_cleaned"
    if flag.exists():
        return
    for pat in ("model_chorus_bs_roformer_ep_267_sdr_24.1275.ckpt*", "config_chorus_male_female_bs_roformer.yaml*"):
        for f in P.MODELS.glob(pat):
            try:
                f.unlink()
            except OSError:
                pass
    try:
        dirs = [d for d in P.LIB.iterdir() if d.is_dir() and P._SONG_ID_RE.fullmatch(d.name.lower())]   # fork：使用者放的備份不碰
    except OSError:
        return
    for d in dirs:
        with P.library_writer():   # fork（69）：搬移中等搬完，再用新的位置
            d = P.LIB / d.name
            found = False
            try:   # fork：只看程式自己的移調版本，使用者放的 v_keep、v2_backup 不碰
                bases = [d, *P._variant_dirs(d)]
            except OSError:   # 沒有權限的資料夾
                continue
            for f in [*d.glob("parts.json"), *(f for b in bases for n in ("male", "female") for f in b.glob(f"{n}.*"))]:
                try:
                    f.unlink() if f.is_file() else shutil.rmtree(f, ignore_errors=True)
                    found = True
                except OSError:
                    pass
            if found and (d / "meta.json").exists():
                try:   # A2：鎖由 mutate_meta 拿；沒有這個欄位就不寫
                    P.mutate_meta(d, lambda m: "parts_stems" in m and (m.pop("parts_stems"), True)[1])
                except Exception as e:
                    P.log_error("remove_duet_leftovers", e)
    try:
        flag.write_text("1", "utf-8")
    except OSError:
        pass


def lead_fix_sweep() -> None:
    """2.3.2：檢查「主唱被分到合音」（疊錄的副歌、對唱、多人輪流唱）。舊歌檢查一次；
    之後每 5 分鐘看一次有沒有新處理好、或歌詞換過的歌（逐句檢查要等歌詞套用後才準）。
    只讀檔判斷，沒有問題的歌直接記下已檢查；有問題的排一個背景工作搬回主唱並重新分析旋律（直播中暫停）。"""
    time.sleep(60)
    while True:
        _lead_fix_scan()
        time.sleep(300)


_LEAD_TRIED: set = set()   # 這次開程式已經檢查過的（歌, 歌詞時間）：失敗的不要每 5 分鐘重讀一次音檔


_PITCH_RETRIED: set[str] = set()   # 這次開程式已經排過補做旋律的歌（pitch_stale）


def _busy(sid: str) -> bool:
    """這首歌有排隊中或處理中的處理工作（任何標籤），或上次的還等著排回去（_LEFT）：背景先排的話會做兩次。"""
    return sid in _left_songs() or jobs.song_queued_or_running(sid, kind="process", skip_cancelling=True)   # fork（A7）


def _submit_leadfix(sid: str, lib0, job=None) -> bool:
    """fork（2.3.6 審查）：排主唱補回（job：改排別的工作，例如重新套用合音段落）。登記成寫入者再排：搬移、切換歌曲庫中，或歌曲庫已經換了（手上是舊的清單）就不排。"""
    with P.library_write_slot() as w:
        if not w or P.LIB.resolve() != lib0:
            return False
        jobs.submit("process", sid, (job or P.lead_fix_job)(sid, after=prerender_key), label="leadfix")
        return True


def _submit_auto_group(sid: str, lib0) -> bool:
    """2.3.7 舊歌改用合唱模式、排重新分析旋律。fork：和 _submit_leadfix 一樣登記成寫入者再改 meta.json、排工作（69、2.3.6 審查）。"""
    with P.library_write_slot() as w:
        if not w or P.LIB.resolve() != lib0:
            return False
        try:
            d = P.song_dir(sid)
        except P.UserError:
            return False   # fork（2.4.0 審查 E）：等直播的期間歌被刪了：跳過這首，不中斷整輪掃描
        if not P.auto_group_old(d):
            return False
        jobs.submit("process", sid, P.process_song(sid, ["pitch"]), label="leadfix")
        return True


def _resume_align(sid: str, lib0) -> bool:
    """fork：上次關掉程式時還沒做完的自動逐字對齊，補排一次。歌詞之後改過（和記號對不上）的不動。
    回傳 True：這首在等對齊，這一輪先不做別的檢查。"""
    with P.library_write_slot() as w:
        if not w or P.LIB.resolve() != lib0:
            return False
        if jobs.song_queued_or_running(sid, kind="process"):   # 按了停止、還在收尾的（_busy 不算）：記號等它做完才清
            return True
        _LEAD_TRIED.add(("align", sid))
        d = P.LIB / sid
        lrc = P._read_lyrics(d)
        run = P.auto_align(d, lrc) if P.read_meta(d).get("align_wait") == P.lyrics_crc(lrc) else None
        if run:
            P.ALIGN_SUBMIT(sid, run)
        return bool(run)


def _lead_fix_scan() -> None:
    try:
        sl = set()
        with _SETLIST_LOCK, contextlib.suppress(P.UserError):   # fork：只用來排順序，歌單檔暫時讀不到也照做
            sl = {i.get("id") for i in _setlist_read()["items"]}
        lib0 = P.LIB.resolve()
        if ("lib", lib0) not in _LEAD_TRIED:   # fork：換了歌曲庫：編號相同的歌（備份）要重新檢查
            _LEAD_TRIED.clear()
            _PITCH_RETRIED.clear()
            _LEAD_TRIED.add(("lib", lib0))
        songs = sorted(P.list_songs(), key=lambda m: (-P.usage_score(m, sl), -(m.get("created") or 0)))
        for s in songs:
            if s.get("align_wait") and ("align", s["id"]) not in _LEAD_TRIED:   # fork：先對齊，下面逐句檢查主唱才有正確的時間
                while P.live_status()["hold"] or P.STORAGE.get("moving"):
                    time.sleep(30)
                if P.LIB.resolve() != lib0:
                    return
                if _busy(s["id"]) or _resume_align(s["id"], lib0):   # 還在處理的下一輪再看
                    continue
            # 2.4.4：指定為合音的段落（例如男聲 RAP）以前可能被下面的檢查搬回主唱：重新套用一次
            if (s.get("back_ranges") and s.get("back_ranges_v") != P.BACK_RANGES_V and (s.get("steps") or {}).get("separate")
                    and ("ranges", s["id"]) not in _LEAD_TRIED):
                while P.live_status()["hold"] or P.STORAGE.get("moving"):
                    time.sleep(30)
                if P.LIB.resolve() != lib0:
                    return   # fork：等的期間搬移或換了歌曲庫，下一輪重新掃
                if not _busy(s["id"]) and _submit_leadfix(s["id"], lib0, P.back_ranges_job):
                    _LEAD_TRIED.add(("ranges", s["id"]))
                continue
            # fork（69、70）：分軌改了、旋律還沒重新分析就停止的歌，排一次工作補做（同一次開程式只排一次，避免一直失敗一直重排）
            if s.get("pitch_stale") and s.get("id") in _PITCH_RETRIED:
                continue   # 這次開程式已經補做過一次（失敗了）：不再走下面的一般檢查一直重排
            stale = s.get("pitch_stale") and (s.get("steps") or {}).get("separate")   # 沒分離完的新歌不用補旋律
            # 2.3.7：以前只留「可以開合唱模式」提醒的歌，直接改用合唱模式重新分析旋律（背景、直播中暫停）
            if (not stale and (s.get("split_suspect") or 0) >= 3 and s.get("vocal_mode") != "all" and not P.user_vocal_mode(s)
                    and s.get("steps", {}).get("pitch") and not P.lead_fix_needed(s)):
                while P.live_status()["hold"] or P.STORAGE.get("moving"):
                    time.sleep(30)
                if P.LIB.resolve() != lib0:
                    return   # fork：等的期間搬移或換了歌曲庫，下一輪重新掃
                if not _busy(s["id"]) and _submit_auto_group(s["id"], lib0):
                    time.sleep(0.5)
                continue
            if not stale and not P.lead_fix_needed(s):
                continue
            while P.live_status()["hold"] or P.STORAGE.get("moving"):
                time.sleep(30)
            if P.LIB.resolve() != lib0:
                return   # fork（2.3.6 審查）：等的期間搬移或換了歌曲庫：手上是舊的清單，下一輪重新掃
            sid = s["id"]
            if _busy(sid):   # fork（2.3.6 審查）：任何排隊中、處理中的處理工作都算（原本列標籤，漏了步驟標籤）
                continue
            if stale:
                if _submit_leadfix(sid, lib0):
                    _PITCH_RETRIED.add(sid)
                continue
            d = P.LIB / sid   # fork：不用 song_dir，掃描期間歌被刪了不中斷整輪
            try:   # 歌詞還在調整中（10 分鐘內改過）：等改完再檢查一次就好，不要每改一次就重讀整首音檔
                if s.get("lead_fix") == P.LEAD_FIX_V and time.time() - (d / "lyrics.lrc").stat().st_mtime < 600:
                    continue
            except OSError:
                pass
            mark = (sid, P._lrc_stamp(d))
            if mark in _LEAD_TRIED:
                continue
            sec = _lead_gap(sid)
            if sec is None:
                _LEAD_TRIED.add(mark)
            elif _submit_leadfix(sid, lib0):   # fork：真的排進去才算試過（搬移中沒排成的下一輪再來）
                _LEAD_TRIED.add(mark)
                print(f"[separate] {s.get('title') or sid}：主唱約 {sec:.0f} 秒被分到合音，排入背景修正", flush=True)
            time.sleep(0.5)
    except Exception as e:
        P.log_error("lead_fix_sweep", e)


def storage_cleaner() -> None:
    """2.4.4：自動清掉歌曲庫裡用不到的檔案（規則見 P.clean_song）。開程式 1 分鐘後清一次，之後每 10 分鐘看一次。
    移調版本：平常閒置 30 分鐘就清；直播中放寬到 12 小時，同一場再唱到不用重算。正在處理的歌不碰。"""
    time.sleep(60)
    while True:
        try:
            _clean_library()
            with P.library_write_slot() as w:   # fork：存到一半不能換歌曲庫（舊清單會記成新歌曲庫的）
                if w:
                    P.list_songs()
                    P.save_song_cache()
        except Exception as e:
            P.log_error("storage_cleaner", e)
        time.sleep(600)


def _clean_library() -> int:
    idle = 12 * 3600 if P.live_status()["hold"] else 1800
    freed = n = 0
    if not P.library_ready():   # fork：歌曲庫在沒接上的外接硬碟
        return 0
    lib0 = P.LIB.resolve()
    for d in list(P.LIB.iterdir()):
        with P.library_write_slot() as w:   # fork（69）：會刪檔：登記成寫入者，搬移不會在刪到一半時開始
            if not w or P.LIB.resolve() != lib0:
                break
            # fork：不是歌曲編號的資料夾（使用者自己放的備份）不碰，和 list_songs 一樣
            if not d.is_dir() or not P._SONG_ID_RE.fullmatch(d.name.lower()) or not (d / "meta.json").exists():
                continue
            sid = d.name.lower()   # fork：佇列和 _VARIANT_USED 用小寫編號登記
            if any(q.song_queued_or_running(sid) for q in (jobs, vjobs)):
                continue
            if jobs.stems_busy(""):   # fork：正在壓縮分軌（沒有登記歌曲編號）；它的暫存檔沿用原檔的修改時間，會被當成過期
                break
            try:
                with P.COMPACT_LOCK:   # fork：上面檢查完才開始的壓縮
                    got = P.clean_song(d, lambda sid=sid: _VARIANT_USED.get(sid, 0.0), idle)
            except Exception as e:
                P.log_error(f"clean {d.name}", e)
                continue
        if got:
            freed += got
            n += 1
    if freed:
        print(f"[storage] 清掉 {n} 首歌用不到的移調版本與暫存，釋放 {freed / 1e6:.0f} MB", flush=True)
    return freed


def unfinished_sweep() -> None:
    """2.3.6：音檔已經下載好、卻沒分離完／沒分析完旋律，而且也不在佇列裡的歌（舊版關掉時佇列沒保存、
    處理到一半被中斷留下來的），開程式後自動補排到佇列最後；之後每 5 分鐘再看一次。
    以前要按「全部歌曲升級高品質分離」才會補做。排成背景工作：直播中暫停，不搶直播的 CPU／顯示卡。被取消下載的不排；
    這次開程式已經補排過一次的（例如失敗了）不會一直重排，重開程式才會再試一次。"""
    _QUEUE_READY.wait()
    time.sleep(20)
    tried: set = set()
    while True:
        try:
            _unfinished_scan(tried)
        except Exception as e:
            P.log_error("unfinished_sweep", e)
        time.sleep(300)


def _unfinished_scan(tried: set) -> int:
    # fork（6b、2.3.6 審查）：搬移、切換歌曲庫中不排新工作，下一輪再看；登記成寫入者，檢查到排完之間不會開始搬移
    with P.library_write_slot() as w:
        return _unfinished_scan_now(tried) if w else 0


def _unfinished_scan_now(tried: set) -> int:
    busy = _left_songs() | jobs.touched_songs()   # 排隊中、處理中，或這次開程式被按過停止的：不自動排（fork A7）。先取 _left_songs，理由同 _queue_snapshot
    todo = []
    gen = P.library_gen()   # fork：換成另一個歌曲庫後，同編號的歌不算排過
    for s in P.list_songs():
        sid = s["id"]
        st = s.get("steps") or {}
        if (gen, sid) in tried or sid in busy or not st.get("import"):
            continue
        if st.get("separate") and st.get("pitch"):
            continue
        if s.get("dl_state") or s.get("dl_cancelled"):
            continue   # 下載排隊中、失敗、被取消的：照原本的下載流程
        todo.append(s)
    todo.sort(key=lambda m: m.get("created") or 0)
    for s in todo:
        tried.add((gen, s["id"]))
        submit_unfinished(s["id"], resume_steps(s), label="resume")   # 背景工作：直播中暫停
    if todo:
        print(f"[job] {len(todo)} 首音檔已下載但還沒處理完的歌，已自動排進佇列："
              + "、".join((m.get("title") or m["id"]) for m in todo[:10])
              + ("…" if len(todo) > 10 else ""), flush=True)
    return len(todo)


def _lead_gap(sid: str) -> float | None:
    """只讀檔判斷主唱有沒有被分到合音。沒有的直接記下已檢查（2.3.7：自動改用合唱模式時排重新分析旋律）、回傳 None；有的回傳要搬幾秒；讀不了回傳 None。"""
    with P.library_writer():   # fork（69）：會寫 meta.json；搬移中等搬完再用新的位置
        try:
            d = P.song_dir(sid)
            lead = P.read_audio(P.stem_path(d, "lead"), sr=P.PITCH_SR, mono=True, fallback=False)
            back = P.read_audio(P.stem_path(d, "back"), sr=P.PITCH_SR, mono=True, fallback=False)
            g, sec, stats = P.lead_gap_check(d, lead, back, P.PITCH_SR)
            if g is None:
                switched = P._split_note(d, stats)
                P.update_meta(d, lead_fix=P.LEAD_FIX_V, lead_fix_sec=0, lead_fix_lrc=P._lrc_stamp(d), block_fix=P.BLOCK_FIX_V)
                if switched and (P.read_meta(d).get("steps") or {}).get("pitch"):   # 2.3.7：自動改用合唱模式，重新分析旋律
                    jobs.submit("process", sid, P.process_song(sid, ["pitch"]), label="leadfix")
                return None
            return sec
        except Exception as e:
            P.log_error("lead_fix_sweep", e)
            return None


def _live_light_scan(tried: set) -> None:
    # fork（2.3.6 審查）：搬移、切換歌曲庫中不排（會排到別的歌曲庫）；登記成寫入者，掃到排完之間不會開始搬移
    with P.library_write_slot() as w:
        if not w:
            return
        for s in P.list_songs():
            sid, key = s["id"], (P.library_gen(), s["id"])   # fork：換了歌曲庫，同編號的歌不算排過
            if not s.get("live_light") or key in tried:
                continue
            if _busy(sid):   # fork（2.3.6 審查）：任何排隊中、處理中的處理工作都算（原本漏了 resume、unfinished、步驟標籤）
                continue
            submit_upgrade(sid, auto=True)
            tried.add(key)


def live_light_upgrade() -> None:
    """直播中匯入、先用輕量模型處理的歌：直播結束後自動用高品質模型重新分離＋分析旋律（歌詞、錄音不動）。
    upgrade 是背景工作，萬一又開播會自動暫停。"""
    time.sleep(90)
    tried: set = set()   # 這次開程式已經排過的（失敗或被按停止就不再自動排）
    while True:
        try:
            cfg = P.load_config()
            # fork（Codex r5-3）：高品質這次執行已停用時不排，等下次開程式再試
            if not P.live_status(cfg)["hold"] and P.hq_models_ready(cfg) and not P.hq_disabled(cfg):
                _live_light_scan(tried)
        except Exception as e:
            P.log_error("live_light_upgrade", e)
        time.sleep(120)


def hq_prefetch() -> None:
    """fork（2.4.2.1 實測）：有顯示卡（NVIDIA 或 AMD 加速版）時，開程式就在背景下載平常會用的高品質分離模型（共約 1.5 GB）。
    原本第一次處理歌曲才開始下載，升級或新裝後的第一首只能先用標準模型。沒有顯示卡、記憶體不夠時不下載；
    直播中先不下載（不和直播搶網路），下播後再開始。"""
    time.sleep(30)
    while True:
        try:
            cfg = P.load_config()
            if not P.live_status(cfg)["hold"]:
                P.gpu_info()   # 等顯示卡探測完（有紀錄時直接回傳）；_uses_hq 要知道有沒有顯示卡、記憶體多大
                if P._uses_hq(cfg, "vocal_quality"):
                    P.start_hqv_download()
                if P._uses_hq(cfg, "karaoke_quality"):
                    P.start_hq_download()
                return
        except Exception as e:
            P.log_error("hq_prefetch", e)
            return
        time.sleep(120)


def _loudness_due(d) -> bool:
    """分軌齊了，但各組合的響度還沒量，或量過之後分軌又改寫過。"""
    meta, sig = P.read_meta(d), P._stems_sig(d)
    return bool(meta.get("steps", {}).get("separate") and sig
                and not (meta.get("combo_lufs") and meta.get("combo_lufs_sig") == sig))


def loudness_backfill() -> None:
    """在背景補量各音軌組合的響度（每首約 2～3 秒）：還沒量過的，還有
    2.4.5：量過之後分軌又改寫過的（主唱搬回、精細分離…），不然播放時照舊的數字調音量，會比別首大聲或小聲。
    平常只看檔案時間，很快；直播中、有處理工作在跑時暫停。"""
    time.sleep(60)
    tried = {}   # fork：量不出來的（檔案壞了）不要每 10 分鐘重算一次，分軌再改寫過才再試
    while True:
        try:
            # fork：只看歌曲編號的資料夾，使用者自己放的備份（「xxx - 複製」）不碰
            with P.library_write_slot() as w:   # 列到一半不能換歌曲庫：舊的可能在已經拔掉的外接硬碟
                dirs = [d for d in P.LIB.iterdir()
                        if d.is_dir() and P._SONG_ID_RE.fullmatch(d.name.lower()) and (d / "meta.json").exists()] if w else []
        except OSError:
            dirs = []
        n = 0
        for d in dirs:
            try:
                with P.library_write_slot() as w:   # fork：讀到壞掉的 meta.json 會修好寫回：搬移中不讀，下一輪再看
                    if d.parent != P.LIB:   # fork：途中改用別的歌曲庫：剩下的是舊的，下一輪再看新的。登記成寫入者之後才比
                        break
                    due = w and _loudness_due(d) and tried.get(d) != P._stems_sig(d)
                if not due:
                    continue
                while P.live_status()["hold"] or P.STORAGE.get("moving") \
                        or any(j["status"] == "running" for j in jobs.active() + vjobs.active()):
                    time.sleep(15)
                with P.library_writer():   # fork（69）：搬移中等搬完，再用新的位置
                    d = P.LIB / d.name
                    # fork：等的期間開過這首、已經在量或量好了就跳過；這裡在量時開這首歌，也不會同時再量一次
                    with _LOUD_LOCK:
                        if d.name in _LOUD_BUSY:
                            continue
                        _LOUD_BUSY.add(d.name)
                    try:
                        if not _loudness_due(d):
                            continue
                        tried[d] = P._stems_sig(d)
                        P.measure_stem_loudness(d)
                    finally:
                        _LOUD_BUSY.discard(d.name)
                n += 1
                time.sleep(1)
            except Exception as e:
                P.log_error("loudness_backfill", e)
        if n:
            print(f"[loudness] 重新量了 {n} 首歌的音量", flush=True)
        time.sleep(600)


# ---------------------------------------------------------------- 佇列跨重開保存（2.3.3）
# 佇列只存在記憶體裡：以前重開練唱台，還在排的匯入、精細分離、高品質分離、重新處理都會不見，
# 歌曲停在「旋律未完成」或一直顯示「排隊中」。現在每 3 秒把排隊中的工作（歌曲＋種類）存到檔案，
# 重開後照原本的順序排回去。YouTube 下載、主唱檢查、下播後補做高品質分離本來就會自己接續，不在這裡。
QUEUE_FILE = P.DATA / "queue.json"   # fork（S28）：使用者資料放 DATA；沒設 LIANTAI_DATA 時和上游一樣是程式資料夾
_QUEUE_READY = threading.Event()
_LEFT: list[dict] = []   # fork：要排回去、但那首歌一時讀不到的工作：照樣留在 queue.json，retry_left 會再試
_OURS: set[str] = set()   # fork：這裡自己排回去的工作（編號），不算使用者排的


def _left_songs() -> set[str]:
    return {it["song"] for it in _LEFT[:]}


def _restorable(label: str) -> bool:
    return P.job_kind(label)["restore"]   # fork：哪些要排回登記在 P.JOB_KINDS；登記了卻沒有 _resubmit 分支，測試會失敗


def _queue_snapshot() -> list[dict]:
    # 先取 _LEFT：排回去是先排、再從 _LEFT 拿掉，後取的話可能兩邊都沒有。使用者自己做完、停掉的不存（下一次重試前就關掉程式的話，
    # 重開又會排回去），也要先篩：剛排回去、還沒記進 _OURS 的看起來像使用者排的，後面看佇列時一定還在
    out, seen, left = [], set(), [it for it in _LEFT[:] if not _superseded(it["song"], it["label"])]
    for st in jobs.in_order():   # fork（A6）：一次在鎖內取好複本
        key = (st.get("song"), st.get("label"))
        if (st.get("kind") == "process" and st.get("song") and _restorable(st.get("label") or "")
                and st.get("status") in ("queued", "running") and not st.get("cancel") and key not in seen):
            seen.add(key)
            out.append({"song": st["song"], "label": st["label"]})
    return out + [it for it in left if (it["song"], it["label"]) not in seen]


_SAVE_LOCK = threading.Lock()   # 取快照和寫檔一起做：較舊的快照不能晚寫、蓋掉較新的


def save_queue(force: bool = False) -> bool:
    """佇列寫進 queue.json。上次的還沒排回來之前不寫（會蓋掉它）；force：換了歌曲庫，上次的不要了。"""
    if force:
        _LEFT.clear()
        _QUEUE_READY.set()
    if not _QUEUE_READY.is_set():
        return True
    if not P.library_ready():   # 外接硬碟中途斷線：排著的會一個個失敗，存成空的話接回來重開就沒得繼續
        return True
    with _SAVE_LOCK:
        try:
            text = json.dumps(_queue_snapshot(), ensure_ascii=False)
            if not QUEUE_FILE.exists() or QUEUE_FILE.read_text("utf-8") != text:
                P.atomic_write_text(QUEUE_FILE, text)
        except Exception as e:
            P.log_error("queue_saver", e)
            return False
    return True


def queue_saver() -> None:
    _QUEUE_READY.wait()
    while True:
        save_queue()
        time.sleep(3)


def _resubmit(sid: str, label: str) -> str | None:
    """fork：回傳排了哪個工作（編號）；沒有排是 None。"""
    d = P.song_dir(sid)
    if jobs.find("process", sid, label):
        return None
    meta = P.read_meta(d)
    if label == "back":
        return submit_back(sid)
    if label == "fine":
        return None if meta.get("fine_done") else queue_fine(sid)
    if label == "max":
        try:
            return queue_max(sid)
        except P.UserError:
            return None   # 高品質分離模型不在了：不排
    if label == "upgrade":
        return submit_upgrade(sid)   # fork：queue.json 分不出是誰排的，當成使用者排的：能做就做，不能做要說原因
    if label == "resume":
        return submit_unfinished(sid, resume_steps(meta), label="resume")
    if label == "unfinished":   # fork（Codex r5-5）：全部歌曲升級高品質分離排的補做，重開後照樣直播中暫停
        return submit_unfinished(sid, unfinished_steps(meta), label="unfinished")
    if label == "all":
        return submit_all(sid)
    parts = label.split(",")
    st = meta.get("steps") or {}
    # 聲像分離的（AI 分離失敗）也算沒處理完，和「全部歌曲升級高品質分離」一樣
    done = st.get("separate") and st.get("pitch") and meta.get("separation") == "uvr"
    if "import" not in parts and "lyrics" not in parts and not done:
        return submit_unfinished(sid, parts)   # 補做分離／旋律，做完沒歌詞的順便找線上歌詞
    return submit_steps(sid, parts)   # fork：已經處理完的歌是使用者要求重做，和重開前一樣只做這些步驟


def _active_labels(sid: str) -> dict[str, str]:
    """這首歌排隊中、執行中的處理工作：工作編號 → 標籤。取消了的可能還在佇列裡，不算。"""
    return {j["id"]: j.get("label") or "" for j in jobs.in_order()
            if j.get("kind") == "process" and j.get("song") == sid
            and j.get("status") in ("queued", "running") and not j.get("cancel")}


def read_queue() -> list | None:
    """上次還在排的工作。檔案在但暫時讀不到（防毒、備份程式鎖住）回 None：當成空的話，接著存檔會把清單蓋掉。"""
    try:
        return json.loads(QUEUE_FILE.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    except OSError:
        return None


def _steps(label: str) -> frozenset | None:
    """一般處理和補做（resume、unfinished）要做哪些步驟；有自己做法的（升級、精細分離等）是 None。"""
    return P.job_kind(label)["needs"] if label in ("resume", "unfinished") or label not in P.JOB_KINDS else None


def _superseded(sid: str, label: str) -> bool:
    """fork：上次的這個工作不用再排：排回來時畫面已經能用，使用者這次開程式可能自己動過同一首。只看工作紀錄，不讀歌曲。
    同一種還在排、做完了或剛停掉；停掉的是步驟相同的另一種（按「優先處理」和自動補做）；或排的、做完的已經包含同樣的步驟
    （再排會重做一次分離，或用一般設定蓋掉高品質的結果）。其他的照排，不能漏。"""
    need, steps, covers = P.job_kind(label)["needs"], _steps(label), set()
    for j in jobs.of_song(sid):
        if j["id"] in _OURS or j["status"] == "error" or j.get("skipped"):   # skipped：工作自己決定不做，沒有做到
            continue
        if j["label"] == label:
            return True
        if j["status"] != "cancelled" and not j.get("cancel"):
            covers |= P.job_kind(j["label"])["covers"]
        elif steps and _steps(j["label"]) == steps:
            return True
    return bool(need) and need <= covers


def _requeue(it: dict) -> bool:
    """把上次的一個工作排回去，回傳有沒有排。歌曲一時讀不到（網路磁碟斷線、檔案被鎖住）丟 LibraryMissing、OSError。"""
    try:
        sid, label = str(it["song"]), str(it["label"])
        if _superseded(sid, label):
            return False
        before = _active_labels(sid)
        jid = _resubmit(sid, label)
        if jid and jid not in before:   # 只記自己排的：同時間使用者排的不算
            _OURS.add(jid)
        return True
    except (P.LibraryMissing, OSError):
        raise
    except Exception as e:
        P.log_error("restore_queue", e)
        return False


def retry_left(gen: int) -> bool:
    """上次讀不到的再試一次，回傳還有沒有。一個一個登記成寫入者：一首讀很久時，換歌曲庫不用等整批。"""
    for it in _LEFT[:]:
        with P.library_writer_since(gen) as same:
            if not same:   # 換了歌曲庫：同編號的不是同一首
                return False
            try:
                _requeue(it)
            except (P.LibraryMissing, OSError):
                continue
            _LEFT.remove(it)
    return bool(_LEFT)


def restore_queue(saved: list | None = None) -> bool:
    """重開後把上次還在排的工作照順序排回去（只看 queue.json），回傳有沒有歌曲一時讀不到、要用 retry_left 再試的。saved：已經讀好的。"""
    try:
        if saved is None:
            saved = read_queue() or []
        n = 0
        for it in saved:
            try:
                n += _requeue(it)
            except (P.LibraryMissing, OSError):
                _LEFT.append({"song": str(it["song"]), "label": str(it["label"])})
        if _LEFT:
            P.log_error("restore_queue", OSError(f"{len(_LEFT)} 個工作的歌曲一時讀不到，讀得到再排回去"))
        # 舊版留下的「精細分離排隊中」標記（佇列早就不見了）：清掉標記，不自動補排，
        # 免得一次冒出幾十首已經處理好的歌重跑；歌曲清單會改回「建議精細分離」按鈕，要做再按
        for m in P.list_songs():
            if m.get("fine_queued") and not jobs.find("process", m["id"], "fine"):
                P.update_meta(P.song_dir(m["id"]), fine_queued=False)
        if n:
            print(f"[job] 上次關掉時還在排的 {n} 個工作已重新排回佇列", flush=True)
    except Exception as e:
        P.log_error("restore_queue", e)
    finally:
        _QUEUE_READY.set()
    return bool(_LEFT)
