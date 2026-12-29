"""歌曲庫：加入歌曲、YouTube 與批次匯入、歌曲資訊、處理、移調、音訊、分類。"""
from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from flask import Blueprint, abort, jsonify, request, send_file

import pipeline as P
import score_sheet as SS  # 1.7：旋律譜匯出
import share as SH

from .common import (
    _downloading,
    _key_speed,
    _locked,
    _no_store,
    _safe_name,
    apply_sheet,
    body_field,
    jobs,
    json_body,
    num_arg,
    prerender_key,
    queue_fine,
    queue_max,
    redo_steps,
    require_hq_vocal,
    submit_all,
    submit_unfinished,
    submit_upgrade,
    unfinished_steps,
    vjobs,
    yt_submit,
    use_variant,
)
from .live import _SETLIST_LOCK, _setlist_read

bp = Blueprint("library", __name__)
_TRASH_LOCK = threading.Lock()   # fork（複審 P3-2）：同時刪兩首歌時不互相 rmtree、誤報刪不掉


@bp.post("/api/youtube/resume")
def youtube_resume():
    """YouTube 限制解除後，繼續下載所有被暫停的歌。"""
    P.YT_PAUSE.update(on=False, reason="")
    n = 0
    for m in sorted(P.pending_downloads(), key=lambda m: m.get("created") or 0):
        if m["dl_state"] == "paused" and not _downloading(m["id"]):
            P.set_dl_state(P.song_dir(m["id"]), "queued")
            P.update_meta(P.song_dir(m["id"]), notes=[])
            yt_submit(m["id"], m["source_url"])
            n += 1
    return jsonify(resumed=n)


# ---------------------------------------------------------------- 歌曲庫

@bp.get("/api/songs")
def songs():
    out = P.list_songs()
    for m in out:   # 2.3.3：「精細分離排隊中」看實際的佇列，不只看歌曲資料裡的標記
        if m.get("fine_queued"):
            m["fine_queued"] = bool(jobs.find("process", m["id"], "fine"))
    return jsonify(out)


@bp.get("/api/songs/search")
def songs_search():
    """歌曲庫搜尋：繁體、簡體互相找得到，另外列出歌名相近的歌。"""
    scope = request.args.get("scope", "all")
    return jsonify(P.search_songs(request.args.get("q", "")[:200], scope if scope in ("name", "lyrics", "all") else "all"))


@bp.post("/api/songs")
def add_song():
    f = request.files.get("file")
    if not f or not f.filename:
        raise P.UserError("沒有收到檔案")
    P.ensure_lib()
    fd, name = tempfile.mkstemp(suffix=Path(f.filename).suffix, dir=P.LIB)
    os.close(fd)  # Windows 上檔案開著就無法搬移
    tmp = Path(name)
    try:
        f.save(tmp)
        sid = P.new_song(f.filename, tmp)
    except BaseException:   # fork：上傳或建立歌曲失敗，不在歌曲庫留下暫存檔（成功時 new_song 已經搬走）
        tmp.unlink(missing_ok=True)
        raise
    cat = request.form.get("category") or None
    if cat in P.load_categories():
        P.update_meta(P.song_dir(sid), category=cat)
    return jsonify(id=sid, job=submit_all(sid))


_YT_ADD_LOCK = threading.Lock()   # 連按兩次「加入」：同一個網址不建兩首


@bp.post("/api/youtube")
def add_youtube():
    with _YT_ADD_LOCK:
        return _add_youtube()


def _add_youtube():
    url = P.clean_youtube_url(body_field(json_body(), "url", str, ""))
    for m in P.list_songs():
        if m.get("source_url") != url:
            continue
        if m.get("steps", {}).get("import"):
            raise P.UserError(f"這首歌已經在歌曲庫裡：{m.get('title')}")
        if _downloading(m["id"]) or m.get("dl_state") == "queued":
            raise P.UserError(f"這首歌已經在下載佇列裡：{m.get('title')}")
        # 之前下載失敗或取消的同一首：直接用原本那一項重新下載，不另外多一項
        P.set_dl_state(P.song_dir(m["id"]), "queued")
        jid = yt_submit(m["id"], url)
        return jsonify(id=m["id"], job=jid, retried=True)
    sid = P.new_youtube_song(url)
    cat = json_body().get("category") or None
    if cat in P.load_categories():
        P.update_meta(P.song_dir(sid), category=cat)
    jid = yt_submit(sid, url)
    return jsonify(id=sid, job=jid)


@bp.post("/api/sheet-template")
def sheet_template():
    """批次加入的「下載範本」：把建議格式的歌單 .csv 存到「下載\雷虎練唱台」並在檔案總管裡顯示
    （視窗程式裡的網頁不能直接下載檔案）。Excel 開啟不會亂碼。"""
    out = P.downloads_dir() / P.APP_NAME / "歌單範本.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(P.ROOT / "static" / "song-list-template.csv", out)
    if sys.platform == "win32" and not P.spawned("reveal", str(out)):
        import subprocess
        subprocess.Popen(["explorer", "/select,", str(out)])
    return jsonify(path=str(out))


@bp.post("/api/youtube/resolve")
def youtube_resolve():
    """批次匯入：把多行輸入（影片網址、歌單網址、歌手＋歌名）解析成影片清單，讓使用者確認。"""
    body = json_body()
    lines = body.get("lines") or []
    if not isinstance(lines, list):
        raise P.UserError("格式不正確")
    gen = P.library_gen()   # fork：查完、確認時可能已經換了歌曲庫，見 _youtube_batch
    if isinstance(body.get("sheet"), list):   # 匯入的表單：每一列直接對應，不經過文字框
        return jsonify(items=P.resolve_lines([], body["sheet"]), gen=gen)
    return jsonify(items=P.resolve_lines([str(x) for x in lines]), gen=gen)


@bp.post("/api/youtube/batch")
def youtube_batch():
    """把確認好的影片依順序加入下載佇列。"""
    with _YT_ADD_LOCK:   # 和單首加入同一把鎖：連按兩次不會把同一批建兩次
        return _youtube_batch()


def _youtube_batch():
    body = json_body()
    if body.get("gen") not in (None, P.library_gen()):   # fork：「更新資訊」記的是歌曲編號，另一個歌曲庫（例如備份）裡同編號的不能改
        raise P.UserError("查完之後換過歌曲庫或重新開啟過程式，請重新查一次再加入")
    cat = body.get("category") or None
    if cat not in P.load_categories(strict=True):   # 讀不到就在建立歌曲前停下
        cat = None
    songs = [m for m in P.list_songs() if m.get("source_url")]
    existing = {m["source_url"] for m in songs
                if m.get("steps", {}).get("import") or m.get("dl_state") == "queued" or _downloading(m["id"])}
    retry = {m["source_url"]: m["id"] for m in songs if m["source_url"] not in existing}   # 失敗／取消過的
    added, skipped = [], 0
    updated = 0
    for it in body_field(body, "items", list, [])[:P.BATCH_MAX]:
        if not isinstance(it, dict):
            raise P.UserError("格式不正確")
        sheet = it.get("sheet") if isinstance(it.get("sheet"), dict) else None
        if it.get("update") and sheet:   # 歌曲庫已經有的歌：只更新資訊，不重新下載
            try:
                apply_sheet(str(it["update"]), sheet, cat)
                prerender_key(str(it["update"]))
                updated += 1
            except Exception as e:
                P.log_error("batch update", e)
            continue
        try:
            url = P.clean_youtube_url(body_field(it, "url", str, ""))
        except P.UserError:
            skipped += 1
            continue
        if url in existing:
            skipped += 1
            continue
        existing.add(url)
        if url in retry:   # 之前下載失敗或取消的同一首：用原本那一項重新下載
            sid = retry[url]
            if sheet:
                apply_sheet(sid, sheet, cat)
            P.set_dl_state(P.song_dir(sid), "queued")
            yt_submit(sid, url)
            added.append(sid)
            continue
        sid = P.new_youtube_song(url, str((sheet or {}).get("song") or it.get("title") or "")[:100])
        if sheet:
            apply_sheet(sid, sheet, cat)
        elif cat:
            P.update_meta(P.song_dir(sid), category=cat)
        yt_submit(sid, url)
        added.append(sid)
    return jsonify(added=len(added), skipped=skipped, updated=updated)


@bp.post("/api/youtube/sheet")
def youtube_sheet():
    f = request.files.get("file")
    if not f:
        raise P.UserError("沒有收到檔案")
    data = f.read(10_000_001)   # fork：只讀到超過上限為止，不把誤選的大檔整個讀進記憶體
    if len(data) > 10_000_000:
        raise P.UserError("檔案太大")
    rows = P.read_sheet(data, f.filename or "")
    return jsonify(lines=[r["line"] for r in rows if r.get("line")], rows=rows)


@bp.post("/api/songs/<sid>/mixdown")
def mixdown(sid):
    """隱藏功能：依目前的 KEY、速度、各軌音量（含音量標準化）匯出混音，例如去掉主唱的伴奏。"""
    d = P.song_dir(sid)
    body = json_body()
    key, speed = _key_speed()
    use_variant(sid)
    if not P.variant_ready(d, key, speed):
        raise P.UserError("這個 KEY／速度的版本還沒準備好，請先播放一次再匯出")
    import numpy as np
    from leihu import sound as sf
    vol = body_field(body, "vol", dict, {})
    gains = {k: min(2.0, max(0.0, num_arg(vol.get(k, 1.0) or 0, float, "音量"))) for k in P.STEMS}
    if not any(gains.values()):
        raise P.UserError("所有音軌都是靜音，沒有東西可以匯出")
    fmt = "wav" if body.get("fmt") == "wav" else "mp3"
    meta = P.read_meta(d)
    kname = f"KEY{key:+d}" if key else "原調"
    sname = f"_{int(round(speed * 100))}%" if abs(speed - 1) > 1e-3 else ""
    vname = "伴奏" if gains["lead"] == 0 else "混音"
    name = f"{_safe_name(meta.get('title', '歌曲'))[:50]}_{vname}_{kname}{sname}.{fmt}"
    with P.EXPORT_LOCK:
        out = P.unique_path(P.downloads_dir() / P.APP_NAME / name)
        P.RESERVED_EXPORTS.add(out)

    def release():
        P.RESERVED_EXPORTS.discard(out)   # 寫出來了就看檔案在不在；沒寫出來把名字讓出來

    def mix_down(report):
        d = P.song_dir(sid)   # fork（70）：開始時才取路徑（排隊期間可能搬移了歌曲庫）
        if not P.variant_ready(d, key, speed):   # fork（70）：排隊期間分軌改過、這個 KEY 版本失效了
            raise P.UserError("這個 KEY／速度的版本已經過期，請重新播放一次再匯出")
        report("混音中", 0.2)
        vd = P.variant_dir(d, key, speed)
        parts, sr = [], P.SR
        for k, g in gains.items():
            if g <= 0:
                continue
            y, sr = sf.read(str(P.stem_path(vd, k)), dtype="float32", always_2d=True)
            y = y.T if y.shape[1] == 2 else np.repeat(y.T, 2, 0)
            parts.append(y * g)
        n = min(p.shape[1] for p in parts)
        mix = sum(p[:, :n] for p in parts)
        if body.get("norm"):   # fork：輪到時才算：排隊期間重新分離過，響度就不一樣了（沒變的話不會重量）
            mix = mix * 10 ** (P.norm_gain_db(P.measure_stem_loudness(d), gains) / 20)
        mix = SH.peak_limit(mix, sr)
        report("輸出檔案", 0.7)
        out.parent.mkdir(parents=True, exist_ok=True)
        SH.export_audio(mix.astype(np.float32), sr, out)

    def run(report):
        try:
            mix_down(report)
        finally:
            release()
    jid = jobs.submit("export", sid, run, label="mixdown", on_cancel=release)
    return jsonify(job=jid, file=str(out))


_LOUD_BUSY: set = set()
_LOUD_LOCK = threading.Lock()


def _refresh_loudness(sid: str, meta: dict) -> bool:
    """meta 裡的響度是分軌改寫以前的：在背景重算，回傳 True。看要回給畫面的那一份 meta：
    重讀的話，中間剛好算完會說成是新的，畫面卻拿到舊數字。"""
    if meta.get("combo_lufs_sig") == P._stems_sig(P.song_dir(sid)):
        return False
    with _LOUD_LOCK:   # fork：同時開兩次也只算一次
        if sid in _LOUD_BUSY:
            return True
        _LOUD_BUSY.add(sid)

    def run():
        try:
            with P.library_writer():   # fork（69）：會寫 meta.json；搬移中等搬完，用新的位置
                P.measure_stem_loudness(P.song_dir(sid))
        except P.UserError:
            pass   # 等的期間歌被刪了
        finally:
            _LOUD_BUSY.discard(sid)
    threading.Thread(target=run, daemon=True, name="loudness-refresh").start()
    return True


@bp.get("/api/songs/<sid>/loudness")
def song_loudness(sid):
    """開歌時響度正在重算（loudness_stale）：畫面用這個問算好了沒，好了就換成新的音量。"""
    d = P.song_dir(sid)
    return jsonify(busy=sid in _LOUD_BUSY, combo_lufs=P.read_meta(d).get("combo_lufs"))


@bp.get("/api/songs/<sid>")
def song(sid):
    # fork（70）：搬移中只讀，下面這些補寫到舊位置，搬完就不見了（下次開啟再補）；沒在搬移時登記成寫入者
    with P.library_write_slot() as w:
        d = P.song_dir(sid)
        meta = P.read_meta(d)
        if w and time.time() - (meta.get("last_opened") or 0) > 3600:   # 記下最近開過的時間（大量重新處理時常唱的先做）
            meta = P.update_meta(d, last_opened=time.time())
        if w and any(P.is_info_note(x) for x in meta.get("notes", [])):   # 2.4.1：打開練唱後，「已自動…」的說明就收掉
            P.dismiss_notes(d, info_only=True)
            meta = P.read_meta(d)
        if w and "acapella" not in meta and P.stem_path(d, "inst").exists() and P.stem_path(d, "lead").exists():
            meta = P.update_meta(d, acapella=P.is_acapella(d))   # 舊歌曲補上清唱判斷
        if w and meta.get("lufs") is None and meta.get("steps", {}).get("import"):
            meta = P.measure_loudness(d)   # 舊歌曲第一次開啟時補量響度（約 1 秒）
        if w and meta.get("steps", {}).get("separate"):
            if not meta.get("combo_lufs"):
                with _LOUD_LOCK:   # fork：背景正在量這首：不同時再量一次，畫面會等它量好
                    busy = sid in _LOUD_BUSY
                    _LOUD_BUSY.add(sid)
                if busy:
                    meta["loudness_stale"] = True
                else:
                    try:
                        meta = P.measure_stem_loudness(d)   # 各音軌組合的響度（只算一次）
                    finally:
                        _LOUD_BUSY.discard(sid)
            else:
                meta["loudness_stale"] = _refresh_loudness(sid, meta)   # 分軌後來變過：先用原本的數字開歌，在背景重算，不讓使用者等
    meta["norm_gain_db"] = P.norm_gain_db(meta)
    meta["norm_target"] = P.TARGET_LUFS
    meta["norm_range"] = [P.NORM_MIN_DB, P.NORM_MAX_DB]
    meta["takes"] = P.list_takes(d, lambda tid: jobs.find("take", sid, tid))
    return jsonify(meta)


@bp.post("/api/songs/<sid>/notes/dismiss")
def dismiss_note(sid):
    """2.4.1：歌曲下方的說明按 ✕ 收掉。"""
    body = json_body()
    texts = body.get("texts")
    if not isinstance(texts, list) or not all(isinstance(x, str) for x in texts):   # fork（2.4.2 同步）：沒給會清掉全部
        raise P.UserError("要收掉的說明格式不正確")
    n = P.dismiss_notes(P.song_dir(sid), texts=texts)
    return jsonify(ok=True, removed=n)


@bp.post("/api/notes/dismiss-all")
def dismiss_all_notes():
    """2.4.1：歌曲庫「⋯ › 清除所有歌曲的說明」：全部歌曲的說明一次收掉。"""
    n = 0
    for s in P.list_songs():
        try:
            n += P.dismiss_notes(P.song_dir(s["id"]))
        except Exception as e:
            P.log_error("dismiss_all_notes", e)
    return jsonify(ok=True, removed=n)


@bp.patch("/api/songs/<sid>")
def rename(sid):
    d = P.song_dir(sid)
    body = json_body()
    changes = {}
    if "title" in body:
        title = body_field(body, "title", str, "").strip()
        if not title:
            raise P.UserError("歌名不能是空的")
        changes["title"] = title[:120]
    if "category" in body:
        cat = body.get("category") or None
        if cat and cat not in P.load_categories():
            raise P.UserError("找不到這個分類")
        changes["category"] = cat
    if "artist" in body:
        changes["artist"] = body_field(body, "artist", str, "").strip()[:80]
    if "title" in body:
        changes["title_locked"] = True
    if "key" in body:   # 預設 KEY：打開這首歌時自動切到這個 KEY，並先做好移調版本
        v = body.get("key")
        if v is None or (isinstance(v, str) and not v.strip()):
            k = 0   # fork（D1）：null、空白＝清除
        else:
            # fork（D1、Codex r4-4）：寫錯的值不再悄悄存成 0；false、[]、{} 原本被 `or ""` 當成空白清掉
            k = None if isinstance(v, (bool, list, dict)) else P.parse_key(str(v))   # str：數字 0 不能被 `or` 當成空白
            if k is None:
                raise P.UserError("KEY 範圍是 ±6")
        changes.update(key=k, key_set_at=time.time())
    if "lyrics_flag" in body:   # 歌詞待修標記（直播中發現不準先標起來，下播再處理）
        changes["lyrics_flag"] = bool(body.get("lyrics_flag"))
    if "lyrics_language" in body:   # 這首歌的辨識語言；null＝依設定
        v = body.get("lyrics_language")
        changes["lyrics_language"] = v if v in ("", "zh", "ja", "en", "ko", "yue") else None
    meta = P.update_meta(d, **changes)
    if "key" in changes:
        prerender_key(sid)
    return jsonify(meta)


@bp.delete("/api/songs/<sid>")
def delete_song(sid):
    d = P.song_dir(sid)
    dl = P._dl_lock(sid)
    if not dl.acquire(blocking=False):   # fork（28 A2）：預先下載中刪掉，下載完會再寫出殘缺的歌
        raise P.UserError("這首歌正在下載，請稍後再刪除")
    trash = P.LIB / ".trash"   # 沒有 meta.json，list_songs 不會把它當成歌
    try:
        with vjobs.lock, jobs.lock:   # 順序和 vjobs 挑工作時查 jobs 一樣（Jobs.wait_for）
            # fork（D2）：執行中的工作接著會寫出殘缺的 meta.json；拒絕時排隊中的工作照舊（28 A5）
            if jobs.song_running(sid) or vjobs.song_running(sid):
                raise P.UserError("這首歌正在處理，請先停止工作再刪除")
            if sid.lower() in P.COMPACTING:   # 壓縮是整個歌曲庫一個工作，佇列裡查不到是哪一首
                raise P.UserError("這首歌正在壓縮分軌，請稍後再刪除")
            # fork（Codex r4-2、r4-3）：還拿著佇列的鎖時先把資料夾移走（同一個磁碟，很快）：放開鎖之後新的工作
            # 找不到這首歌，不會在刪到一半的資料夾裡開始；移不走（檔案被其他程式開著）就整個不刪，排隊的工作照舊
            if not d.exists():   # 複審 P3-2：同一首歌連按兩次刪除，另一個請求已經移走了
                raise P.UserError("找不到這首歌")
            trash.mkdir(exist_ok=True)
            gone = trash / f"{sid}-{os.urandom(3).hex()}"
            try:
                os.replace(d, gone)
            except OSError as e:
                raise P.UserError(f"刪不掉這首歌（檔案可能被其他程式開著）：{e}") from e
            callbacks = jobs.cancel_song(sid)    # fork（D4）：排隊中的改成已取消，不再顯示
            callbacks += vjobs.cancel_song(sid)
        for cb in callbacks:   # 鎖外收尾（例如放掉匯出保留的檔名）
            cb()
    finally:
        dl.release()
    with _TRASH_LOCK:
        # 這次的，加上之前刪不乾淨留下的；另一個刪除可能已經連這次的一起清掉、移掉 .trash
        for p in list(trash.iterdir()) if trash.exists() else []:
            shutil.rmtree(p, ignore_errors=True)
            if p.exists():   # 歌已經從歌曲庫移走了，只是檔案還沒刪乾淨：記在 app.log
                print(f"[library] 刪除歌曲留下的資料夾刪不掉，下次刪除歌曲時再試：{p}", flush=True)
        # 複審 P3-1：清空就移掉 .trash；和別的刪除建立 .trash、移進來的那段互斥。還有刪不掉的、或另一個刪除剛移進來就留著
        with jobs.lock, contextlib.suppress(OSError):
            trash.rmdir()
    return jsonify(ok=True)


@bp.post("/api/songs/<sid>/process")
def reprocess(sid):
    P.song_dir(sid)
    body = json_body()
    steps = body_field(body, "steps", list, None) or ["separate", "pitch", "lyrics"]
    steps = [s for s in steps if s in ("import", "separate", "pitch", "lyrics")]
    if "vocal_mode" in body:   # 合唱模式：旋律與辨識改用主唱＋合音（多人輪流唱的歌）
        P.update_meta(P.song_dir(sid), vocal_mode="all" if body["vocal_mode"] == "all" else None,
                      vocal_mode_user=True, vocal_mode_auto=None)   # 使用者自己選的：之後不再自動切換
    if body.get("max_quality"):
        return jsonify(job=queue_max(sid))
    return jsonify(job=redo_steps(sid, steps))


@bp.post("/api/songs/<sid>/sheet")
def export_sheet(sid):
    """1.7：把旋律＋歌詞畫成一頁頁的圖片（旋律譜），存到下載資料夾。"""
    d = P.song_dir(sid)
    body = json_body()
    meta = P.read_meta(d)
    body.setdefault("title", meta.get("title", ""))
    layout = "A4" if body.get("layout") == "a4" else "手機"
    folder = P.unique_path(P.downloads_dir() / P.APP_NAME / f"{SS.safe_name(meta.get('title', '旋律譜'))} 旋律譜（{layout}）")
    files, tonic = SS.render(d, body, folder)
    return jsonify(files=[str(f) for f in files], folder=str(folder), tonic=tonic)


@bp.get("/api/songs/<sid>/pitch")
def pitch(sid):
    d = P.song_dir(sid)
    p = d / "pitch.json"
    if not p.exists():
        raise P.UserError("這首歌還沒分析旋律")
    return send_file(p, mimetype="application/json", max_age=0)


@bp.post("/api/songs/<sid>/variant")
def variant(sid):
    d = P.song_dir(sid)
    key, speed = _key_speed()
    use_variant(sid)
    if P.variant_ready(d, key, speed):
        return jsonify(ready=True)
    label = f"{key}:{speed}"
    vjobs.cancel_queued("variant", sid, label)   # 連按時，中間不要的 KEY 不用再算
    jid = vjobs.find("variant", sid, label) or vjobs.submit(
        "variant", sid, lambda report: P.step_variant(P.song_dir(sid), key, speed, report), label=label)  # 開始時才取路徑（搬移歌曲庫）
    return jsonify(ready=False, job=jid)


@bp.post("/api/songs/<sid>/fine")
def song_fine(sid):
    """手動排一次精細分離（最精細的主唱分離＋重新分析旋律）。"""
    P.song_dir(sid)
    return jsonify(job=queue_fine(sid))


@bp.get("/api/songs/<sid>/audio/<stem>")
def audio(sid, stem):
    d = P.song_dir(sid)
    if stem not in P.STEMS + ("mix",):
        abort(404)
    key, speed = _key_speed()
    use_variant(sid)
    base = d if stem == "mix" else P.variant_dir(d, key, speed)
    p = P.stem_path(base, stem)
    if not p.exists() or (base != d and P.variant_stale(base)):   # fork（70）：原調分軌改過、還沒重做的 KEY 版本
        abort(404)
    return _no_store(send_file(p, mimetype="audio/flac" if p.suffix == ".flac" else "audio/wav", conditional=True, max_age=0))


@bp.post("/api/songs/<sid>/redownload")
def redownload(sid):
    """下載失敗或取消的 YouTube 歌曲，重新排隊下載。"""
    d = P.song_dir(sid)
    meta = P.read_meta(d)
    url = meta.get("source_url")
    if not url or meta.get("steps", {}).get("import"):
        raise P.UserError("這首歌不需要重新下載")
    P.YT_PAUSE.update(on=False, reason="")   # 使用者手動重試：解除暫停
    if any(j.get("song") == sid and j.get("status") in ("queued", "running") for j in jobs.active()):
        raise P.UserError("這首歌已經在下載佇列裡")
    P.set_dl_state(d, "queued")
    jid = yt_submit(sid, url)
    return jsonify(job=jid)


# ---------------------------------------------------------------- 分類

@bp.get("/api/categories")
def categories():
    return jsonify(P.load_categories())


@bp.post("/api/categories")
@_locked
def edit_categories():
    body = json_body()
    act, name, new = body.get("action"), body_field(body, "name", str, "").strip(), body_field(body, "new", str, "").strip()
    cats = P.load_categories(strict=True)
    if act == "add":
        name = name[:30]   # 先截斷再查重複：不然超過 30 字的兩個名稱截斷後會變成重複的分類
        if not name:
            raise P.UserError("分類名稱不能是空的")
        if name in cats:
            raise P.UserError("已經有這個分類")
        cats.append(name)
    elif act == "rename":
        new = new[:30]
        if name not in cats or not new:
            raise P.UserError("找不到這個分類")
        if new in cats:
            raise P.UserError("已經有這個分類")
        cats[cats.index(name)] = new
    elif act == "delete":
        if name in cats:
            cats.remove(name)
    elif act == "order":   # 重複的名稱只留一個，不然會寫出重複的分類
        order = [c for c in dict.fromkeys(x for x in body_field(body, "order", list, []) if isinstance(x, str)) if c in cats]
        cats = order + [c for c in cats if c not in order]
    else:
        raise P.UserError("不支援的操作")
    P.save_categories(cats)
    if act in ("rename", "delete"):   # 清單存好才改歌曲，存不了時什麼都不變。刪除分類：歌曲不會刪掉，只是變成未分類
        for m in P.list_songs():
            if m.get("category") == name:
                P.update_meta(P.song_dir(m["id"]), category=new if act == "rename" else None)
    return jsonify(cats)


@bp.post("/api/upgrade-separation")
def upgrade_separation():
    """2.1.0：把還沒用新的人聲模型（BS-Roformer）處理過的歌，排進佇列重新分離＋分析旋律（歌詞、錄音不動）。
    排在佇列最後、直播中會暫停，所以可以放著慢慢跑。"""
    require_hq_vocal()
    n, sl = 0, set()
    with _SETLIST_LOCK, contextlib.suppress(P.UserError):   # fork：只用來排順序，歌單檔暫時讀不到也照做
        sl = {i.get("id") for i in _setlist_read()["items"]}
    songs = sorted(P.list_songs(), key=lambda m: (-P.usage_score(m, sl), -(m.get("created") or 0)))   # 常唱的先做
    unfinished = 0
    # fork（Codex r5-4）：只算排隊中、執行中的；active() 也包含最近 10 分鐘做完、失敗的，剛失敗的歌原本會被跳過
    busy = {j.get("song") for j in jobs.active()
            if j.get("kind") == "process" and j.get("status") in ("queued", "running")
            and j.get("label") != "align"}   # fork：歌詞自動對齊不動分軌，不算正在處理
    for s in songs:
        stp = s.get("steps") or {}
        if s["id"] in busy:
            continue   # 已經在排或正在做
        if not stp.get("import"):
            continue   # 音檔還沒下載好（要先下載）
        if not stp.get("separate") or not stp.get("pitch") or s.get("separation") != "uvr":
            # 2.3.5：從來沒分離完（匯入到一半被中斷）、只分析到一半、或 AI 分離失敗改用聲像分離的：也一起補做
            # fork（Codex r5-5）：直播中暫停；2.3.6 審查：已經用高品質模型分離完、只差旋律的只補旋律
            submit_unfinished(s["id"], unfinished_steps(s), label="unfinished")
            n += 1
            unfinished += 1
            continue
        if s.get("vocal_model") == "bs_roformer":
            continue
        submit_upgrade(s["id"])
        n += 1
    return jsonify(queued=n, unfinished=unfinished)
