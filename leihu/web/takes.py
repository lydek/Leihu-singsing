"""錄音：評分、匯出與分享、Claude 建議。"""
from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import time
import uuid

from flask import Blueprint, abort, jsonify, request, send_file

import claude_api as C
import pipeline as P
import share as SH

from .common import _no_store, _safe_name, body_field, jobs, json_body, use_variant, vjobs
from .update import claude_request

bp = Blueprint("takes", __name__)


# ---------------------------------------------------------------- 錄音

@bp.post("/api/songs/<sid>/takes")
def add_take(sid):
    d = P.song_dir(sid)
    f = request.files.get("file")
    if not f:
        raise P.UserError("沒有收到錄音")
    # fork：安裝檔隨時會直接關掉程式，音檔和資料分兩次寫，中間被關掉就不見了：不收，畫面留著錄音再傳（libMoving）。
    # 歌詞之類的照收：一次就寫完，擋下來反而會隨視窗一起不見。在這之前進來的已經登記成寫入者，更新會等它
    if P.STORAGE.get("installing"):
        raise P.UserError("正在安裝更新，裝好會自動重新開啟")
    # fork（D3）：存錄音檔之前先驗證。不是數字原本回 500，超出範圍照存（之後評分可能除以零）
    try:
        start, duration = float(request.form.get("start", 0)), float(request.form.get("duration", 0))
        key, speed = int(request.form.get("key", 0)), float(request.form.get("speed", 1))
    except (TypeError, ValueError):
        raise P.UserError("錄音的開始時間、長度、KEY 或速度格式不正確") from None
    # start 可以小幅負值：畫面送 播放位置 - 0.06×速度（最小 -0.09），在歌曲開頭錄音就是負的
    if not (math.isfinite(start) and math.isfinite(duration) and start >= -0.5 and duration >= 0):
        raise P.UserError("錄音的開始時間或長度不正確")
    if not -6 <= key <= 6 or not 0.5 <= speed <= 1.5:
        raise P.UserError("KEY 範圍是 ±6，速度範圍是 50%–150%")
    td = d / "takes"
    td.mkdir(exist_ok=True)
    tid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    part = td / f"{tid}.wav.part"
    info = {
        "id": tid, "created": time.time(), "status": "scoring",
        "start": start, "key": key, "speed": speed, "duration": duration,
    }
    try:   # 上傳中斷、磁碟滿時不留下畫面上看不到的錄音檔（清單只看 .json）
        f.save(part)
        P._flush_to_disk(part)   # fork：錄音沒辦法重來，剛錄完就斷電也要在
        part.replace(td / f"{tid}.wav")
        P.atomic_write_text(td / f"{tid}.json", json.dumps(info, ensure_ascii=False))
    except BaseException:
        for p in (part, td / f"{tid}.wav"):
            with contextlib.suppress(OSError):   # 刪不掉（防毒鎖住）也要回報原本的錯誤
                p.unlink(missing_ok=True)
        raise
    jid = _submit_score(sid, tid)
    return jsonify(id=tid, job=jid)


def _submit_score(sid, tid):
    gen = P.library_gen()

    def cancelled():   # fork：排隊時就被停止的不會進 _score，也要記下來，不然錄音一直停在「評分中」
        with contextlib.suppress(Exception):   # 因為刪除歌曲而取消的：資料夾已經不在
            _score_failed(P.song_dir(sid), tid, P.JobCancelled("已取消"))
    return jobs.submit("take", sid, lambda report: _score(P.song_dir(sid), tid, report), label=tid,   # 開始時才取路徑
                       on_cancel=lambda: P.write_after_move(gen, cancelled))


def _score(d, tid, report):
    """評分；失敗時把原因寫回錄音資料，畫面才不會一直停在「評分中」。"""
    try:
        P.score_take(d, tid, report)
    except Exception as e:
        _score_failed(d, tid, e)
        raise


def _score_failed(d, tid, e):
    cancelled = isinstance(e, P.JobCancelled)

    def failed(info):
        # 已經評分完成的錄音按「重新評分」又取消：原本的成績照舊，不改成失敗（不然不能試聽、分享）
        if not (cancelled and info.get("status") in ("done", "empty")):
            info.update(status="error", error=f"評分失敗：{e}")
    try:   # 重讀和寫回在同一把鎖裡：不蓋掉剛存進去的 Claude 建議。讀不到（None）會丟例外，不寫；錄音已刪也不寫（M7）
        P.update_take_info(d / "takes", tid, failed, default=None)
    except Exception:
        pass


def _take_paths(sid, tid):
    d = P.song_dir(sid)
    if not isinstance(tid, str) or not tid or not all(c.isalnum() or c == "-" for c in tid):   # fork（2.3.6 審查）：空的也不行
        abort(404)
    return d, d / "takes" / f"{tid}.json", d / "takes" / f"{tid}.wav"


@contextlib.contextmanager
def _deleted_take_404(j, w):
    """fork（9、Codex r4-6）：讀錄音、算人聲的途中錄音被刪掉回 404，不是 500。讀 JSON 丟 FileNotFoundError，
    soundfile 讀 WAV 丟 LibsndfileError（RuntimeError，複審 P2-2）。錄音還在、是別的錯誤照原本的錯誤處理。"""
    try:
        yield
    except (OSError, RuntimeError):
        if j.exists() and w.exists():
            raise
        abort(404)


def _read_take(j, w) -> dict:
    try:
        with _deleted_take_404(j, w):
            t = P.loads_untrusted(j.read_text("utf-8"))
    except ValueError:
        t = None
    if not isinstance(t, dict):
        raise P.UserError("錄音資料損壞，讀不出來")
    return t


@bp.get("/api/songs/<sid>/takes/<tid>")
def get_take(sid, tid):
    _, j, w = _take_paths(sid, tid)
    t = _read_take(j, w)
    t["id"] = tid   # fork（S3）：接用的歌曲庫裡 id 不可信（會被拿來拼 API 網址），用網址上的錄音編號
    return jsonify(t)


@bp.post("/api/songs/<sid>/takes/<tid>/rescore")
def rescore_take(sid, tid):
    _, j, w = _take_paths(sid, tid)
    if not (j.exists() and w.exists()):
        abort(404)
    jid = jobs.find("take", sid, tid) or _submit_score(sid, tid)
    return jsonify(job=jid)


# ---------------------------------------------------------------- 匯出／分享錄音（1.4）

def _share_opts():
    b = json_body()
    def num(k, lo, hi):
        try:
            v = float(b.get(k, 0))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return max(lo, min(hi, v)) if math.isfinite(v) else 0.0   # "nan" 夾起來會變成上限
    reverb = b.get("reverb")
    fmts = [f for f in body_field(b, "formats", list, ["mp3"]) if isinstance(f, str)]
    return {"vocal_db": num("vocal_db", -40, 12), "back_db": num("back_db", -40, 6), "inst_db": num("inst_db", -40, 6),
            "reverb": reverb if isinstance(reverb, str) and reverb in SH.REVERB else "light", "polish": bool(b.get("polish", True)),
            # 去掉重複：["png", "png"] 也要走只做成績卡的快速路徑
            "formats": list(dict.fromkeys(f for f in fmts if f in ("mp3", "wav", "mp4", "png"))) or ["mp3"],
            "range": "take" if b.get("range") == "take" else "full"}


def _need_variant(d, sid, tid):
    """匯出要用錄音當時的 KEY／速度版本；還沒有就先排隊產生。"""
    info = SH.load_take(d, tid)
    key, speed = SH.variant_needed(d, info)
    use_variant(sid)
    if P.variant_ready(d, key, speed):
        return None
    label = f"{key}:{speed}"
    return vjobs.find("variant", sid, label) or vjobs.submit(
        "variant", sid, lambda report: P.step_variant(P.song_dir(sid), key, speed, report), label=label)  # 開始時才取路徑


_MIXPREP_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_MIXPREP_GUARD = threading.Lock()


def _mixprep_lock(sid: str, tid: str) -> threading.Lock:
    """同一筆錄音的試聽人聲一次只做一個：連按切換人聲美化時，不會一邊在寫、另一邊把它刪掉。"""
    with _MIXPREP_GUARD:
        return _MIXPREP_LOCKS.setdefault((sid, tid), threading.Lock())


@bp.post("/api/songs/<sid>/takes/<tid>/mixprep")
def take_mixprep(sid, tid):
    """即時試聽用：回傳處理好的人聲（和伴奏一樣長）、合音／伴奏的網址，以及自動平衡的建議音量。"""
    d, j, w = _take_paths(sid, tid)
    opts = _share_opts()
    with _deleted_take_404(j, w):
        need = _need_variant(d, sid, tid)
        if need:
            return jsonify(need_job=need)
        info = SH.load_take(d, tid)
        key, speed = SH.variant_needed(d, info)
        back = P.stem_path(P.variant_dir(d, key, speed), "back")
        sr, n = sf_info(back)
        tag = f"v3_{int(opts['polish'])}_{opts['reverb']}"   # v3：人聲處理改了（低切順序、立體聲殘響），舊的暫存要重做
        vp = d / "takes" / f"{tid}.vocal_{tag}.wav"
        with _mixprep_lock(sid, tid):
            if not vp.exists():
                if not P.write_take_audio(d / "takes", tid, vp, SH.vocal_track(d, tid, opts, sr, n), sr):
                    abort(404)   # fork（9）：處理期間錄音被刪掉了
                # 新的寫好才刪其他設定的舊檔：寫到一半失敗時，畫面還在用的舊檔不會先不見
                for old in (d / "takes").glob(f"{tid}.vocal_*.wav"):
                    if old != vp:
                        old.unlink(missing_ok=True)
            mtime = int(vp.stat().st_mtime)
            if time.time() - mtime > 3600:   # fork：還在用的更新時間，一天沒用的才會被自動清掉
                with contextlib.suppress(OSError):   # 改不了屬性的檔案照樣能試聽
                    os.utime(vp)
        balance = SH.suggest_balance(d, tid, opts) if request.args.get("balance") else None
    q = f"key={key}&speed={speed}"
    start = (float(info.get("start", 0)) + float(info.get("offset", 0))) / speed
    return jsonify(vocal=f"/api/songs/{sid}/takes/{tid}/vocal/{tag}?t={mtime}",
                   back=f"/api/songs/{sid}/audio/back?{q}", inst=f"/api/songs/{sid}/audio/inst?{q}",
                   start=round(start, 3), key=key, speed=speed, master_db=SH.master_db(d, key, speed),
                   balance=balance)


def sf_info(path):
    from leihu import sound as sf
    i = sf.info(str(path))
    return i.samplerate, i.frames


@bp.get("/api/songs/<sid>/takes/<tid>/vocal/<tag>")
def take_vocal(sid, tid, tag):
    d, _, _ = _take_paths(sid, tid)
    p = d / "takes" / f"{tid}.vocal_{tag}.wav"
    if not all(c.isalnum() or c == "_" for c in tag) or not p.exists():
        abort(404)
    return _no_store(send_file(p, mimetype="audio/wav", max_age=0))


@bp.post("/api/songs/<sid>/takes/delete")
def delete_takes(sid):
    """批次刪除錄音。"""
    ids = body_field(json_body(), "ids", list, [])
    n = 0
    for tid in ids:
        _, _, w = _take_paths(sid, str(tid))
        P.delete_take_files(w.parent, str(tid))
        n += 1
    return jsonify(deleted=n)


@bp.post("/api/songs/<sid>/takes/<tid>/preview")
def take_preview(sid, tid):
    d, j, w = _take_paths(sid, tid)
    with _deleted_take_404(j, w):
        need = _need_variant(d, sid, tid)
        if need:
            return jsonify(need_job=need)
        y, sr, _ = SH.mix_take(d, tid, _share_opts())
    if not P.write_take_audio(d / "takes", tid, d / "takes" / f"{tid}.preview.wav", y, sr):
        abort(404)   # fork（9）：處理期間錄音被刪掉了
    return jsonify(url=f"/api/songs/{sid}/takes/{tid}/preview.wav?t={int(time.time() * 1000)}")


@bp.get("/api/songs/<sid>/takes/<tid>/preview.wav")
def take_preview_file(sid, tid):
    d, _, _ = _take_paths(sid, tid)
    p = d / "takes" / f"{tid}.preview.wav"
    if not p.exists():
        abort(404)
    return _no_store(send_file(p, mimetype="audio/wav", max_age=0))


@bp.post("/api/songs/<sid>/takes/<tid>/export")
def take_export(sid, tid):
    d, j, w = _take_paths(sid, tid)
    opts = _share_opts()
    with _deleted_take_404(j, w):   # 複審 P2-2：錄音剛被刪掉回 404
        if opts["formats"] != ["png"]:   # 只匯出成績卡不需要伴奏
            need = _need_variant(d, sid, tid)
            if need:
                return jsonify(need_job=need)
        SH.load_take(d, tid)
    title = P.read_meta(d).get("title", "我的演唱")
    base = P.downloads_dir() / P.APP_NAME / f"{_safe_name(title)[:50]}_我的演唱_{tid[:13]}"
    # 2.3.3：同一次錄音匯出過，這次的檔名加上編號、不覆蓋上次的。
    # fork：檢查和產生檔名都用 SH.out_path（M4：歌名有「.」時 with_suffix 會截斷檔名）
    sib = tuple("." + f for f in ("wav", "mp3", "mp4") if f in opts["formats"]) + (("_成績卡.png",) if "png" in opts["formats"] else ())
    def taken(b):
        return any(q.exists() or q in P.RESERVED_EXPORTS for q in (SH.out_path(b, s) for s in sib))
    with P.EXPORT_LOCK:
        if taken(base):
            n = 2
            while taken(base.with_name(f"{base.name} ({n})")):
                n += 1
            base = base.with_name(f"{base.name} ({n})")
        reserved = [SH.out_path(base, s) for s in sib]
        P.RESERVED_EXPORTS.update(reserved)
    files = ([str(SH.out_path(base, "_成績卡.png"))] if "png" in opts["formats"] else []) + \
        [str(SH.out_path(base, "." + f)) for f in ("wav", "mp3", "mp4") if f in opts["formats"]]

    def release():
        P.RESERVED_EXPORTS.difference_update(reserved)   # 寫出來了就看檔案在不在；沒寫出來把名字讓出來

    def run(report):
        try:
            return SH.export_take(P.song_dir(sid), tid, opts, base, report)   # 開始時才取路徑
        finally:
            release()
    jid = jobs.submit("export", sid, run, label=tid, on_cancel=release)
    return jsonify(job=jid, files=files)


@bp.get("/api/songs/<sid>/takes/<tid>/audio")
def take_audio(sid, tid):
    _, _, w = _take_paths(sid, tid)
    if not w.exists():
        abort(404)
    return send_file(w, mimetype="audio/wav", conditional=True, max_age=0)


@bp.delete("/api/songs/<sid>/takes/<tid>")
def delete_take(sid, tid):
    _, _, w = _take_paths(sid, tid)
    P.delete_take_files(w.parent, tid)   # 含試聽用的暫存人聲
    return jsonify(ok=True)


@bp.post("/api/songs/<sid>/claude/coach")
@claude_request("take")
def claude_coach(sid):
    gen = P.library_gen()   # fork：等回覆期間接用了別的歌曲庫就不寫回（同編號的不是這首）
    d = P.song_dir(sid)
    tid = json_body().get("take")
    if not isinstance(tid, str) or not tid:   # fork（2.3.6 審查）：沒給或不是字串：照舊回 400，不是 500
        raise P.UserError("找不到這次錄音")
    _, j, w = _take_paths(sid, tid)
    if not j.exists():
        raise P.UserError("找不到這次錄音")
    t = _read_take(j, w)   # fork：檔案壞了、讀的時候剛好刪掉，都寫出原因，不是 500
    if t.get("acc") is None:
        raise P.UserError("這次錄音還沒評分完成")
    title = P.read_meta(d).get("title", "")
    rows = "\n".join(f"{l['t']:.1f}s\t{l['text']}\t命中 {l['acc'] * 100:.0f}%\t平均偏差 {l['mean']:+.0f} 音分"
                     for l in t.get("lines", []))
    prompt = (
        f"你是聲樂老師。學生用練唱工具唱了〈{title}〉，以下是音準分析結果。\n"
        f"移調 {t['key']:+d} 半音，速度 {t['speed'] * 100:.0f}%，"
        f"{'比原唱低一個八度' if t.get('octave', 0) < 0 else '比原唱高一個八度' if t.get('octave', 0) > 0 else '與原唱同八度'}。\n"
        f"整體：音準命中率 {t['acc'] * 100:.0f}%（±50 音分內），平均偏差 {t['mean']:+.0f} 音分（正值偏高、負值偏低），"
        f"平均絕對偏差 {t['spread']:.0f} 音分。\n"
        "逐句：\n" + (rows or "（沒有歌詞時間，無逐句資料）") + "\n\n"
        "請用台灣繁體中文，寫 200 字以內的練習建議：先講整體傾向，再挑最需要練的 2–3 句，"
        "說明可能原因（例如起音偏低、高音撐不住、尾音下墜）和具體練法。不要用條列以外的格式，不要客套。"
    )
    text, usage = C.ask_text(prompt, 3000, "coach", title)
    # fork：請求本身不算寫入者（security.LONG_READS），寫回時才登記；等回覆期間可能搬移過，用新的 LIB。
    # 不用 song_dir：歌被刪了要照樣回傳建議（write_take_info 看到錄音不在就不寫）
    saved = False   # 換了歌曲庫、錄音刪掉了、寫不進去：都要說沒存到，畫面才會留著付過費的建議
    with P.library_writer_since(gen) as same:
        if same:   # 等回覆期間可能重新評分過：重讀、只補建議，不用舊資料蓋掉（A2：鎖由 update_take_info 拿）
            # fork（M7）：等 Claude 回覆期間錄音可能被刪掉，照樣回傳建議
            try:
                saved = P.update_take_info(P.LIB / sid / "takes", tid, lambda x: x.__setitem__("coach", text), default=t)
            except OSError as e:   # fork：檔案被別的程式開著、磁碟滿了、硬碟斷線：已經付費，不能回 500
                P.log_error("claude coach save", e)
    return jsonify(text=text, usage=usage, **({} if saved else {"saved": False}))
