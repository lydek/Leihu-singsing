"""第 5 批：分離的退回。

22：第一段分離（人聲／伴奏）也有兩層退回（混合精度失敗改一般精度、高品質失敗改標準模型；高品質退回 2.3.5 上游已做，
fork 只改「一般精度成功才標記混合精度不能用」和重疊處理的記憶體不夠）；停止、讓位不改跑聲像分離；
auto 模式顯示卡記憶體不到 6 GB 用標準模型。36：和別首重疊處理時顯示卡記憶體不夠，交給佇列一次一首重做，不自己退回。
3.6：長歌的旋律分析逾時依音訊長度放寬。

都是用假的分離（_separate）測流程；顯示卡上真的記憶體不夠、6 GB 門檻要在筆電實測。
"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID = "septest001"
N = 4410


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True}}), "utf-8")
    P.save_stem(d, "mix", np.full((2, N), 0.3, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def fake_sep(monkeypatch, app_module):
    """假的 _separate：fail(model, autocast) 回傳要丟的例外（或 None）；記下每次呼叫的模型與混合精度。"""
    import soundfile as sf

    import pipeline as P

    calls, rules = [], {}

    def _separate(model, inp, tmp, overlap, autocast, label, report, start, span, cpu=False, lean=False):
        calls.append((model, autocast))
        e = rules.get("fail", lambda m, a: None)(model, autocast)
        if e:
            raise e
        out = []
        for kind in ("Vocals", "Instrumental"):
            p = tmp / f"{model}_{len(calls)}_({kind}).wav"
            sf.write(str(p), np.full((N, 2), 0.1, np.float32), P.SR)
            out.append(p)
        return out

    monkeypatch.setattr(P, "_separate", _separate)
    monkeypatch.setattr(P, "ensure_model", lambda name, progress=None: None)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: P.HQ_VOCAL)
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: cfg["karaoke_model"])
    monkeypatch.setattr(P, "_autocast_ok", lambda: True)
    monkeypatch.setattr(P, "fix_lead_gaps", lambda d: 0.0)
    monkeypatch.setattr(P, "harmony_ratio", lambda d: None)
    monkeypatch.setitem(P._AUTOCAST, "bad", False)
    # 2.3.5：高品質失敗次數是整個程式共用的，不重設的話前一個測試的失敗會讓之後的 vocal_model 改用標準模型
    monkeypatch.setattr(P, "_HQ_FAIL", {"vocal": 0, "kara": 0})
    monkeypatch.setattr(P, "_check_model_file", lambda name: None)
    monkeypatch.setattr(P, "_model_file_ok", lambda path, size, sha: True)   # S2：模型檔核對通過（假的分離不讀模型檔）
    return calls, rules


CFG = {"separation_model": "std_vocal.onnx", "karaoke_model": "std_kara.onnx"}


def _overlapping(monkeypatch, on):
    import gpu_worker as G

    monkeypatch.setattr(G.CURRENT, "overlapping", lambda: on, raising=False)


# ---------------------------------------------------------------- 22：第一段的兩層退回


def test_first_stage_hq_failure_falls_back_to_standard(song, fake_sep, monkeypatch):
    """高品質人聲分離（BS-Roformer）失敗：改用標準模型，不要整首退回聲像分離。"""
    import pipeline as P

    calls, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("模型載入失敗") if m == P.HQ_VOCAL else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert [m for m, _ in calls[:3]] == [P.HQ_VOCAL, P.HQ_VOCAL, "std_vocal.onnx"]
    meta = P.read_meta(song)
    assert meta["vocal_model"] == "mdx"
    assert any(n.startswith("高品質人聲分離模型無法使用") for n in meta.get("notes", []))   # 2.3.5：歌曲清單上看得到原因
    assert P._HQ_FAIL["vocal"] == 1


@pytest.mark.parametrize("ready", [True, False])
def test_old_model_failing_after_the_switch_does_not_count(song, fake_sep, monkeypatch, ready):
    """處理途中改選另一個高品質模型：舊模型失敗不能讓新的被停用；新的還沒下載好時照用舊的，要算。"""
    import pipeline as P

    _, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("模型載入失敗") if m == P.HQ_VOCAL else None
    _overlapping(monkeypatch, False)
    monkeypatch.setattr(P, "load_config", lambda: {**P.DEFAULT_CONFIG, "hq_vocal_model": "anvuew"})
    monkeypatch.setattr(P, "_files_ready", lambda files: ready)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert P._HQ_FAIL["vocal"] == (0 if ready else 1)


def test_first_stage_autocast_failure_retries_full_precision(song, fake_sep, monkeypatch):
    """混合精度在這張顯示卡上出問題：之後都改用一般精度，這首用高品質重分一次。"""
    import pipeline as P

    calls, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("cuDNN error") if (m == P.HQ_VOCAL and a) else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert calls[:2] == [(P.HQ_VOCAL, True), (P.HQ_VOCAL, False)]
    assert P._AUTOCAST["bad"] is True
    assert P.read_meta(song)["vocal_model"] == "bs_roformer"


def test_first_stage_oom_does_not_mark_autocast_bad(song, fake_sep, monkeypatch):
    """記憶體不夠不是混合精度的問題：不能把混合精度標成壞掉，直接退回標準模型。"""
    import pipeline as P

    calls, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("CUDA out of memory") if m == P.HQ_VOCAL else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert P._AUTOCAST["bad"] is False
    assert [m for m, _ in calls[:2]] == [P.HQ_VOCAL, "std_vocal.onnx"]


@pytest.mark.parametrize("stage", ["vocal", "kara"])
def test_hq_model_is_checked_before_use(song, fake_sep, monkeypatch, stage):
    """fork（S2，b3999f7..54eba45 Codex 全面審查）：高品質模型（hq_ready 只看大小）用之前先核對 SHA-256，
    而且在載入之前；原本高品質主唱模型完全不核對，接用來的同大小壞檔會直接載入。"""
    import pipeline as P

    calls, _ = fake_sep
    hq = P.HQ_VOCAL if stage == "vocal" else P.HQ_KARAOKE
    used_before_check = {}
    monkeypatch.setattr(P, "_model_file_ok", lambda path, size, sha: used_before_check.setdefault(
        path.name, path.name in [m for m, _ in calls]) or True)
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: P.HQ_KARAOKE)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert hq in [m for m, _ in calls]
    assert used_before_check.get(hq) is False   # 有核對，而且在載入之前


@pytest.mark.parametrize("stage", ["vocal", "kara"])
def test_bad_hq_model_falls_back_without_downloading_in_the_job(song, fake_sep, monkeypatch, stage):
    """Codex 再審：同大小的壞檔不在歌曲工作裡重抓約 900 MB（又在退回標準模型的 try 外面，離線時整首失敗）：
    刪掉、在背景重新下載，這首先用標準模型。"""
    import pipeline as P

    calls, _ = fake_sep
    hq = P.HQ_VOCAL if stage == "vocal" else P.HQ_KARAOKE
    started, fetched, removed = [], [], []
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: P.HQ_KARAOKE)
    monkeypatch.setattr(P, "_model_file_ok", lambda path, size, sha: path.name != hq)
    monkeypatch.setattr(P.Path, "unlink", lambda self, missing_ok=False: removed.append(self.name))
    monkeypatch.setattr(P, "start_hqv_download" if stage == "vocal" else "start_hq_download", lambda: started.append(1))
    monkeypatch.setattr(P, "ensure_model", lambda name, progress=None: fetched.append(name))
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    used = [m for m, _ in calls]
    assert hq not in used and hq not in fetched and started == [1] and hq in removed
    assert ("std_vocal.onnx" if stage == "vocal" else "std_kara.onnx") in used


def test_first_stage_cancel_is_not_a_failure(song, fake_sep, monkeypatch):
    import pipeline as P

    calls, rules = fake_sep
    rules["fail"] = lambda m, a: P.JobDeferred("paused")
    with pytest.raises(P.JobDeferred):
        P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert len(calls) == 1 and P._AUTOCAST["bad"] is False


def test_step_separate_does_not_fall_back_to_dsp_on_cancel(song, monkeypatch, app_module):
    """停止、讓位不是分離失敗：原本會改跑聲像分離（載入 librosa、scipy，還寫「AI 分離失敗」的提示）。"""
    import pipeline as P

    def separate_uvr(d, cfg, report):
        raise P.JobCancelled()

    dsp = []
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "separate_dsp", lambda d, report: dsp.append(d))
    with pytest.raises(P.JobCancelled):
        P.step_separate(song, dict(CFG), lambda *a: None)
    assert dsp == []


# ---------------------------------------------------------------- 36：重疊處理時記憶體不夠交給佇列


@pytest.mark.parametrize("stage", ["vocal", "karaoke"])
def test_overlap_oom_is_left_to_the_queue(song, fake_sep, monkeypatch, stage):
    """和別首同時分離時記憶體不夠：不自己退回標準模型，丟給佇列一次一首重做（原本兩首都變成標準品質）。"""
    import pipeline as P

    calls, rules = fake_sep
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: P.HQ_KARAOKE)
    target = P.HQ_VOCAL if stage == "vocal" else P.HQ_KARAOKE
    rules["fail"] = lambda m, a: RuntimeError("CUDA out of memory") if m == target else None
    _overlapping(monkeypatch, True)
    with pytest.raises(RuntimeError, match="out of memory"):
        P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert all(m != "std_vocal.onnx" and m != "std_kara.onnx" for m, _ in calls)
    assert P._HQ_FAIL == {"vocal": 0, "kara": 0}   # 不算高品質模型失敗（2.3.5 連續 2 次就不用）


def test_step_separate_leaves_overlap_oom_to_the_queue(song, monkeypatch, app_module):
    import pipeline as P

    def separate_uvr(d, cfg, report):
        raise RuntimeError("CUDA out of memory")

    dsp = []
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "separate_dsp", lambda d, report: dsp.append(d))
    _overlapping(monkeypatch, True)
    with pytest.raises(RuntimeError):
        P.step_separate(song, dict(CFG), lambda *a: None)
    assert dsp == []
    _overlapping(monkeypatch, False)   # 沒有重疊時照舊退回聲像分離
    P.step_separate(song, dict(CFG), lambda *a: None)
    assert dsp == [song]


def test_lyrics_overlap_oom_is_left_to_the_queue(song, monkeypatch, app_module):
    """歌詞辨識時記憶體不夠也一樣：重疊處理時丟給佇列重做，不寫「辨識沒有完成」。"""
    import pipeline as P

    def step_lyrics(d, cfg, report):
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(P, "step_lyrics", step_lyrics)
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: None)
    _overlapping(monkeypatch, True)
    with pytest.raises(RuntimeError):
        P.process_song(SID, ["lyrics"])(lambda *a: None)
    _overlapping(monkeypatch, False)
    P.process_song(SID, ["lyrics"])(lambda *a: None)
    assert any("辨識沒有完成" in n for n in P.read_meta(song)["notes"])


def test_jobs_tells_whether_running_alongside(app_module):
    """佇列放一個 overlapping() 給分離用：和別首同時在跑、而且這首還沒因為記憶體不夠重做過。"""
    import gpu_worker as G
    import pipeline as P

    seen = []
    q = P.Jobs(pipeline=True)

    def fn(report):
        seen.append(G.CURRENT.overlapping())

    for flags in ({}, {"oom_retry": True}):
        other = q.submit("process", "other00001", lambda r: None, label="youtube")
        jid = q.submit("process", SID, fn, label="all")
        with q.lock:
            q.pending.clear()
            for j in (other, jid):
                q.state[j]["status"] = "running"
                q.running[j] = "gpu"
            q.state[jid].update(flags)
        q._work(jid, fn)
        q.running.clear()
    assert seen == [True, False]


# ---------------------------------------------------------------- 22：auto 模式的 6 GB 門檻


@pytest.mark.parametrize(("vram", "hq"), [(4e9, False), (8e9, True), (None, True)])
def test_auto_quality_checks_vram(monkeypatch, app_module, vram, hq):
    """auto 模式：顯示卡記憶體不到 6 GB 就用標準模型（BS-Roformer 放不下）；還不知道記憶體大小時照舊。"""
    import pipeline as P

    started = []
    monkeypatch.setattr(P, "_HQ_FAIL", {"vocal": 0, "kara": 0})
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "gpu_info", lambda block=True: {"ok": True, "vram": vram} if vram else None)
    monkeypatch.setattr(P, "hqv_ready", lambda: True)
    monkeypatch.setattr(P, "hq_ready", lambda: True)
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append("v"))
    monkeypatch.setattr(P, "start_hq_download", lambda: started.append("k"))
    cfg = dict(CFG, vocal_quality="auto", karaoke_quality="auto")
    assert (P.vocal_model(cfg) == P.HQ_VOCAL) is hq
    assert (P.karaoke_model(cfg) == P.HQ_KARAOKE) is hq
    assert P.wants_hq(cfg) is hq
    assert started == []
    high = dict(cfg, vocal_quality="high")   # 使用者明確選高品質：照用
    assert P.vocal_model(high) == P.HQ_VOCAL


def test_hq_fail_count_still_applies_with_vram_check(monkeypatch, app_module):
    """6 GB 門檻和 2.3.5 的「這次執行高品質連續失敗 2 次先不用」兩個條件都要成立才用高品質。"""
    import pipeline as P

    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "gpu_info", lambda block=True: {"ok": True, "vram": 8e9})
    monkeypatch.setattr(P, "hqv_ready", lambda: True)
    monkeypatch.setattr(P, "hq_ready", lambda: True)
    monkeypatch.setattr(P, "_HQ_FAIL", {"vocal": 2, "kara": 1})
    cfg = dict(CFG, vocal_quality="auto", karaoke_quality="high")
    assert P.vocal_model(cfg) == "std_vocal.onnx"
    assert P.karaoke_model(cfg) == P.HQ_KARAOKE


# ---------------------------------------------------------------- 3.6：長歌的旋律分析逾時


def test_pitch_stall_grows_with_audio_length(app_module):
    """旋律分析沒有中間進度：固定 600 秒時，長歌在 CPU 上會被當成卡住。放寬成音訊長度的 3 倍。"""
    import gpu_worker as G

    short = np.zeros(16000 * 60, np.float32)
    long = np.zeros(16000 * 400, np.float32)
    assert G._stall("pitch", (short,)) == G.STALL["pitch"]
    assert G._stall("pitch", (long,)) == 1200
    assert G._stall("separate", (long,)) == G.STALL["separate"]


def test_whisper_stall_allows_the_first_download(app_module, monkeypatch, tmp_path):
    """第一次辨識會在子程式裡下載約 1.6 GB，中途沒有進度：900 秒在 1.8 MB/s 以下的網路會被當成卡住。下載過的照舊。"""
    import gpu_worker as G
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    y, cfg = np.zeros(16000, np.float32), {}
    assert G._stall("whisper", (y, cfg)) == 3600
    snap = tmp_path / "whisper" / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    assert G._stall("whisper", (y, cfg)) == 3600   # 下載到一半：還沒有 model.bin
    (snap / "model.bin").touch()
    assert G._stall("whisper", (y, cfg)) == G.STALL["whisper"]
    assert G._stall("whisper", (y, {"whisper_model": "medium"})) == 3600   # 換了別的模型
    assert G._stall("whisper", (y, {"whisper_model": "large**"})) == 3600   # 手動填錯的設定：不能丟例外


def test_failure_before_the_task_starts_does_not_keep_a_worker(app_module, monkeypatch):
    """算逾時丟例外時還沒拿處理程式：拿了不還，三次之後其他工作都排不到。"""
    import gpu_worker as G

    pool, got = G.Pool(), []
    monkeypatch.setattr(pool, "_acquire", lambda: got.append(1))
    monkeypatch.setattr(G, "_stall", lambda name, args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        pool.call("whisper", "y")
    assert got == []


# ---------------------------------------------------------------- Codex 審查補的情境


class GpuStalled(Exception):   # 和 gpu_worker.GpuStalled 同名（pipeline 用類別名稱判斷）
    pass


def test_both_precisions_failing_does_not_mark_autocast_bad(song, fake_sep, monkeypatch):
    """模型壞掉之類的錯誤，混合精度和一般精度都會失敗：不是混合精度的問題，不能讓之後每首都停用混合精度。"""
    import pipeline as P

    calls, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("模型檔損壞") if m == P.HQ_VOCAL else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert P._AUTOCAST["bad"] is False
    assert [m for m, _ in calls[:3]] == [P.HQ_VOCAL, P.HQ_VOCAL, "std_vocal.onnx"]


def test_second_stage_uses_full_precision_after_first_stage_retry(song, fake_sep, monkeypatch):
    """第一段改用一般精度成功後，這首的第二段也用一般精度（不要再失敗一次、重分一次）。"""
    import pipeline as P

    calls, rules = fake_sep
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: P.HQ_KARAOKE)
    rules["fail"] = lambda m, a: RuntimeError("cuDNN error") if (m == P.HQ_VOCAL and a) else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert calls == [(P.HQ_VOCAL, True), (P.HQ_VOCAL, False), (P.HQ_KARAOKE, False)]


@pytest.mark.parametrize("stage", ["vocal", "karaoke"])
def test_gpu_stall_is_left_to_step_separate(song, fake_sep, monkeypatch, stage):
    """顯示卡沒有進度（GpuStalled）：不當成高品質失敗在顯示卡上改用標準模型，交給 step_separate 改用 CPU、設 live_light。"""
    import pipeline as P

    calls, rules = fake_sep
    monkeypatch.setattr(P, "karaoke_model", lambda cfg: P.HQ_KARAOKE)
    target = P.HQ_VOCAL if stage == "vocal" else P.HQ_KARAOKE
    rules["fail"] = lambda m, a: GpuStalled("120 秒沒有回應") if m == target else None
    _overlapping(monkeypatch, False)
    with pytest.raises(GpuStalled):
        P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert [m for m, _ in calls].count(target) == 1
    assert P._AUTOCAST["bad"] is False


def test_overlap_judgement_survives_other_song_finishing(song, monkeypatch, app_module):
    """分離那層判定是重疊處理時記憶體不夠，往上丟的途中另一首剛好做完：step_separate 不能改跑聲像分離，
    佇列也要照樣排回去重做（原本 len(running) 變成 1，直接標成錯誤）。"""
    import pipeline as P

    _overlapping(monkeypatch, True)
    err = RuntimeError("CUDA out of memory")
    assert P._overlap_oom(err)
    _overlapping(monkeypatch, False)   # 另一首做完了

    def separate_uvr(d, cfg, report):
        raise err

    dsp = []
    monkeypatch.setattr(P, "module_status", lambda: {"uvr": True})
    monkeypatch.setattr(P, "separate_uvr", separate_uvr)
    monkeypatch.setattr(P, "separate_dsp", lambda d, report: dsp.append(d))
    with pytest.raises(RuntimeError):
        P.step_separate(song, dict(CFG), lambda *a: None)
    assert dsp == []

    q = P.Jobs(pipeline=True)

    def fn(report):
        raise err

    jid = q.submit("process", SID, fn, label="all")
    with q.lock:
        q.pending.clear()
        q.state[jid]["status"] = "running"
        q.running[jid] = "gpu"   # 只剩這首在跑
    monkeypatch.setattr(P, "free_gpu", lambda: None)
    q._work(jid, fn)
    st = q.get(jid)
    assert st["status"] == "queued" and st.get("oom_retry")


# ---------------------------------------------------------------- Codex 審查（2026-11-24）r2-1～r2-3


def test_overlap_still_counts_right_after_other_song_finished(app_module, monkeypatch):
    """r2-1：OOM 從子程式傳回來前另一首剛好做完：第一次判定時只剩一首，原本會當成一般的高品質失敗。
    別首做完後 OVERLAP_GRACE 內仍算重疊；過了就不算。"""
    import pipeline as P

    q = P.Jobs(pipeline=True)
    other = q.submit("process", "other00001", lambda r: None, label="youtube")
    jid = q.submit("process", SID, lambda r: None, label="all")
    with q.lock:
        q.pending.clear()
        for j in (other, jid):
            q.state[j]["status"] = "running"
            q.running[j] = "gpu"
    q._work(other, lambda r: None)   # 另一首做完：finally 從 running 拿掉、記下 overlap_end
    assert list(q.running) == [jid]
    assert q._overlapping(jid) is True
    t0 = P.time.time()
    monkeypatch.setattr(P.time, "time", lambda: t0 + P.OVERLAP_GRACE + 1)
    assert q._overlapping(jid) is False


def test_oom_retry_waits_for_all_running_jobs(app_module):
    """r2-2：記憶體不夠重做的工作，要等上一首的旋律分析（post）也做完才開始，才是真的一次一首。"""
    import pipeline as P

    q = P.Jobs(pipeline=True)
    prev = q.submit("process", "other00001", lambda r: None, label="all")
    with q.lock:
        q.pending.clear()
        q.state[prev]["status"] = "running"
        q.running[prev] = "post"
    retry = {"kind": "process", "label": "all", "song": SID, "oom_retry": True}
    assert q._can_start(dict(retry, oom_retry=False), 2) is True   # 一般工作可以和旋律分析重疊
    assert q._can_start(retry, 2) is False
    q.running.clear()
    assert q._can_start(retry, 2) is True


def test_lyrics_passes_raise_oom_only_when_overlapping(song, monkeypatch, app_module):
    """r2-3：歌詞辨識在子程式裡遇到 OOM 會自己改跑 CPU，佇列不知道要降並行；重疊處理時要求子程式直接丟出來。"""
    import gpu_worker as G
    import pipeline as P

    seen = []

    def fake_call(name, *args, progress=None, **kw):
        seen.append(kw.get("raise_oom"))
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(G, "call", fake_call)
    monkeypatch.setattr(P, "module_status", lambda: {"whisper": True})
    monkeypatch.setattr(P, "analysis_vocal", lambda d: np.zeros(16000, np.float32))
    for on in (True, False):
        _overlapping(monkeypatch, on)
        with pytest.raises(RuntimeError):
            P.step_lyrics(song, dict(CFG), lambda *a: None)
    assert seen == [True, False]


def test_whisper_worker_raises_oom_when_asked(monkeypatch):
    """r2-3：子程式的 t_whisper：raise_oom 為真時 OOM 直接丟出去，不改用 CPU 重跑。"""
    import types

    import gpu_worker as G

    class Model:
        model = types.SimpleNamespace(unload_model=lambda: None)

        def transcribe(self, *a, **k):
            raise RuntimeError("CUDA failed with error out of memory")

    P = types.SimpleNamespace(_whisper_model=lambda cfg, raise_oom=False, cpu_int8=False: Model(),
                              pick_language=lambda *a: ("ja", ""), PITCH_SR=16000)
    with pytest.raises(RuntimeError, match="out of memory"):
        G.t_whisper(P, lambda *a: None, np.zeros(16000, np.float32), {}, "", False, raise_oom=True)


# ---------------------------------------------------------------- 第 1 輪複審（2026-11-24）P3-7、P3-8


def test_oom_retry_waits_for_all_running_jobs_via_next(app_module):
    """複審 P3-7（r2-2）：走 _next：記憶體不夠重做的工作，上一首的旋律分析（post）還在跑時不挑它。"""
    import pipeline as P

    q = P.Jobs(pipeline=True)
    prev = q.submit("process", "other00001", lambda r: None, label="all")
    retry = q.submit("process", SID, lambda r: None, label="all")
    with q.lock:
        q.pending[:] = [(j, f) for j, f in q.pending if j != prev]
        q.state[prev]["status"] = "running"
        q.running[prev] = "post"
        q.state[retry]["oom_retry"] = True
        assert q._next(hold=False, slots=2)[0] is None
        q.running.clear()
        assert q._next(hold=False, slots=2)[0] == retry


@pytest.mark.parametrize("stage", ["load", "detect"])
def test_whisper_model_raises_oom_when_asked(monkeypatch, app_module, stage):
    """複審 P3-7（r2-3）：載入模型、試算一小段（detect_language）時 OOM：raise_oom 為真直接丟出去，
    否則照原本改用 CPU。"""
    import sys
    import types

    import pipeline as P

    class Model:
        def __init__(self, name, device, **kw):
            if device == "auto" and stage == "load":
                raise RuntimeError("CUDA failed with error out of memory")
            self.device = device
            self.model = types.SimpleNamespace(device="cuda" if device == "auto" else "cpu")

        def detect_language(self, *a, **k):
            raise RuntimeError("CUDA failed with error out of memory")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    with pytest.raises(RuntimeError, match="out of memory"):
        P._whisper_model({}, raise_oom=True)
    assert P._whisper_model({}).device == "cpu"


def test_queue_retries_oom_right_after_other_song_finished(app_module, monkeypatch):
    """複審 P3-8：沒經過 _overlap_oom 的 OOM（例如旋律分析），另一首在 OVERLAP_GRACE 內剛做完：
    原本用 len(running) > 1 判定，只剩一首就直接標成錯誤；改用 _overlapping，照樣排回去重做。"""
    import pipeline as P

    q = P.Jobs(pipeline=True)
    jid = q.submit("process", SID, lambda r: None, label="all")

    def fn(report):
        raise RuntimeError("CUDA out of memory")

    with q.lock:
        q.pending.clear()
        q.state[jid].update(status="running", overlap_end=P.time.time())   # 別首剛做完
        q.running[jid] = "gpu"
    monkeypatch.setattr(P, "free_gpu", lambda: None)
    q._work(jid, fn)
    st = q.get(jid)
    assert st["status"] == "queued" and st.get("oom_retry")


@pytest.mark.parametrize("quality, missed", [("high", True), ("standard", False)])
def test_hq_still_downloading_keeps_live_redo_mark(song, fake_sep, monkeypatch, quality, missed):
    """要高品質、高品質模型還在下載（這次沒停用）：這首先用標準模型，回報「沒做到要求的品質」，直播補做的標記留著，
    模型好了再補一次（原本只在連續失敗 2 次停用時才算）。本來就選標準品質的不算。"""
    import pipeline as P

    monkeypatch.setattr(P, "vocal_model", lambda cfg: cfg["separation_model"])   # 高品質模型還沒下載好
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    _overlapping(monkeypatch, False)
    cfg = dict(CFG, vocal_quality=quality, karaoke_quality="standard")
    assert bool(P.separate_uvr(song, cfg, lambda *a: None)) is missed
    assert P._HQ_FAIL == {"vocal": 0, "kara": 0}


def test_ai_separation_forgets_applied_back_ranges(song, fake_sep, monkeypatch):
    """2.4.3：換上新分軌之前清掉「已套用的合音段落」，不然重新分離後 apply_back_ranges 會以為搬過了。"""
    import pipeline as P

    _overlapping(monkeypatch, False)
    P.update_meta(song, back_ranges_done=[[1.0, 2.0]], back_ranges_v=1)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert P.read_meta(song)["back_ranges_done"] == []
    assert P.read_meta(song)["back_ranges_v"] is None   # 2.4.4：套用前中斷的話，背景掃描會補做


def test_vocal_out_of_memory_does_not_disable_the_hq_model(song, fake_sep, monkeypatch):
    """人聲分離顯示卡記憶體不夠：這首改用標準模型，但不計次（計滿兩次高品質會停用到重開）；和主唱分離一樣。"""
    import pipeline as P

    _, rules = fake_sep
    rules["fail"] = lambda m, a: RuntimeError("CUDA out of memory") if m == P.HQ_VOCAL else None
    _overlapping(monkeypatch, False)
    P.separate_uvr(song, dict(CFG), lambda *a: None)
    assert P.read_meta(song)["vocal_model"] == "mdx"
    assert P._HQ_FAIL["vocal"] == 0
