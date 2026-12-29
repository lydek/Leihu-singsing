"""處理工作的種類集中在 pipeline 的 JOB_KINDS，每種只有一個送出的函式：從哪裡排的，做的事都一樣。"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

SID = "jobkind001"


@pytest.fixture
def env(app_module, monkeypatch):
    """一首處理完的歌、只排隊不執行的空佇列；回傳（P、佇列、執行記錄、改歌曲資料）。"""
    import pipeline as P
    from leihu.web import common

    for q in (common.jobs, common.vjobs):
        monkeypatch.setattr(q, "state", {})
        monkeypatch.setattr(q, "pending", [])
        monkeypatch.setattr(q, "running", {})
    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)

    def meta(**kw):
        base = {"id": SID, "created": 1, "separation": "uvr", "vocal_model": "mdx",
                "steps": {"import": True, "separate": True, "pitch": True}}
        (d / "meta.json").write_text(json.dumps({**base, **kw}), "utf-8")

    meta()
    ran = []
    monkeypatch.setattr(P, "process_song", lambda sid, steps, **k: lambda report: ran.append(",".join(steps)))
    monkeypatch.setattr(common, "prerender_key", lambda sid: ran.append("prerender"))
    monkeypatch.setattr(P, "search_lyrics_later", lambda *a, **k: ran.append("search"))
    monkeypatch.setattr(P, "hq_disabled", lambda cfg: False)
    monkeypatch.setattr(P, "hqv_ready", lambda: True)
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    monkeypatch.setattr(P, "hq_models_ready", lambda cfg: True)
    monkeypatch.setattr(P, "start_hqv_download", lambda: None)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: P.HQ_VOCAL)
    monkeypatch.setattr(P, "list_songs", lambda: [P.read_meta(d)])
    yield P, common.jobs, ran, meta
    shutil.rmtree(d, ignore_errors=True)


def _run_only_job(jobs, label):
    [(jid, fn)] = jobs.pending
    assert jobs.state[jid]["label"] == label
    fn(lambda *a, **k: None)


def _post(app_module, path, **body):
    r = app_module.app.test_client().post(path, json=body)
    assert r.status_code == 200, r.get_json()


# ---------------------------------------------------------------- 種類表


def test_label_sets_come_out_of_the_table(app_module):
    """直播中暫停、可以重疊處理的種類和改成一張表之前相同。"""
    import pipeline as P

    assert {"upgrade", "fine", "compact", "max", "leadfix", "resume", "unfinished"} == P.LIVE_BACKGROUND
    assert {"all", "youtube", "upgrade", "fine", "max"} == P.PIPELINE_LABELS


@pytest.mark.parametrize(("label", "restore", "stems"), [
    ("all", True, True), ("back", True, True), ("youtube", False, True), ("leadfix", False, True),
    ("align", False, False), ("separate,pitch", True, True), ("import,lyrics", True, True),
    ("pitch", True, False), ("pitch,lyrics", True, False),
    ("", False, True), ("separate,", False, True), ("沒登記的", False, True),   # 不認得：不排回，移調照樣等
    ("pitch,align", False, False),
])
def test_job_kind_of_every_label_form(app_module, label, restore, stems):
    import pipeline as P

    k = P.job_kind(label)
    assert (k["restore"], k["stems"]) == (restore, stems)


# ---------------------------------------------------------------- 高品質重做（upgrade）


def _by_button(app_module, B):
    _post(app_module, "/api/upgrade-separation")


def _by_prioritize(app_module, B):
    _post(app_module, f"/api/songs/{SID}/prioritize")


def _by_live_light(app_module, B):
    B._live_light_scan(set())


def _by_restart(app_module, B):
    B._resubmit(SID, "upgrade")


@pytest.mark.parametrize("submit", [_by_button, _by_prioritize, _by_live_light, _by_restart])
def test_upgrade_remakes_the_preset_key_wherever_it_was_queued(env, app_module, submit):
    """重新分離會清掉移調版本。原本只有下播後補做、重開後排回的會重做預設 KEY，按鈕排的不會。"""
    from leihu.web import background as B

    _P, jobs, ran, meta = env
    if submit is _by_live_light:
        meta(live_light=True)
    submit(app_module, B)
    _run_only_job(jobs, "upgrade")
    assert ran == ["separate,pitch", "prerender"]


@pytest.mark.parametrize("status", ["queued", "running"])
@pytest.mark.parametrize("submit", [_by_button, _by_prioritize])
def test_waiting_alignment_does_not_block_the_upgrade(env, app_module, submit, status):
    """歌詞自動對齊還在排隊、執行中：不算這首正在處理，升級照樣排進去。"""
    _P, jobs, _ran, _meta = env
    jid = jobs.submit("process", SID, lambda r: None, label="align")
    jobs.update(jid, status=status)
    submit(app_module, None)
    assert sorted(jobs.state[j]["label"] for j, _ in jobs.pending) == ["align", "upgrade"]


def test_prioritize_still_moves_a_waiting_alignment(env, app_module):
    """分離、旋律都做完：只剩自動對齊在排，照舊移到最前面。"""
    _P, jobs, _ran, meta = env
    meta(vocal_model="bs_roformer")
    jobs.submit("process", "other", lambda r: None, label="all")
    jid = jobs.submit("process", SID, lambda r: None, label="align")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/prioritize").get_json()
    assert r["what"] == "moved" and jobs.pending[0][0] == r["job"] == jid


def _hq_disabled(monkeypatch, P):
    """連續失敗 2 次，這次開程式先停用。"""
    monkeypatch.setattr(P, "hq_disabled", lambda cfg: True)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: "standard.onnx")
    return "停用"


def _hq_file_gone(monkeypatch, P):
    """只失敗 1 次、還沒停用，但檔案核對不符被刪掉，正在重新下載。"""
    monkeypatch.setattr(P, "hqv_ready", lambda: False)
    monkeypatch.setattr(P, "hq_models_ready", lambda cfg: False)
    monkeypatch.setattr(P, "vocal_model", lambda cfg: "standard.onnx")
    return "還在下載"


@pytest.mark.parametrize("broken", [_hq_disabled, _hq_file_gone])
@pytest.mark.parametrize(("submit", "status"), [
    (_by_button, "error"), (_by_prioritize, "error"), (_by_live_light, "done"),
    (_by_restart, "error"),   # 直播中處理過的歌也一樣：分不出是誰排的，要說原因
])
def test_upgrade_is_not_redone_with_the_standard_model(env, app_module, monkeypatch, submit, status, broken):
    """排隊期間高品質不能用了：不用標準模型重做一次。自動補做的安靜跳過（標記留著），其他的要說原因。"""
    from leihu.web import background as B

    P, jobs, ran, meta = env
    meta(live_light=submit in (_by_live_light, _by_restart))
    submit(app_module, B)
    why = broken(monkeypatch, P)
    [(jid, fn)] = jobs.pending
    jobs._work(jid, fn)   # 和真的佇列一樣執行，看最後的狀態
    assert jobs.state[jid]["status"] == status and ran == []
    assert (why in (jobs.state[jid]["error"] or "")) is (status == "error")


def test_a_batch_that_cannot_upgrade_reports_once(env, monkeypatch):
    """全部歌曲升級高品質分離排了很多首：第一首說明原因，後面排隊的升級一起取消；別種工作照留。"""
    from leihu.web import common

    P, jobs, ran, _ = env
    for i in range(3):
        common.submit_upgrade(f"jobkind00{i + 2}")
    other = jobs.submit("process", SID, lambda r: None, label="fine")
    _hq_disabled(monkeypatch, P)
    jid, fn = jobs.pending.pop(0)
    jobs.running[jid] = "gpu"
    jobs.update(jid, status="running")
    jobs._work(jid, fn)
    assert {j["id"]: j["status"] for j in jobs.active()} == {other: "queued", jid: "error"}
    assert "後面排隊的 2 首升級高品質分離也取消了" in jobs.state[jid]["error"] and ran == []
    assert "不會自動補排" in jobs.state[jid]["error"]   # 取消了的不在 queue.json，不能讓人以為重開就好
    # 說明裡寫的按鈕名稱，要和設定頁、說明頁上的一樣
    src = Path(__file__).parents[1] / "frontend" / "src"
    name = re.search(r'id="cfg-upgrade"[^>]*>\s*([^<]+?)\s*<', (src / "components/dialogs/SettingsDialog.vue").read_text("utf-8"))[1]
    assert f"到設定按「{name}」" in jobs.state[jid]["error"]
    assert f"<td>{name}</td>" in (src / "help/HelpPage.vue").read_text("utf-8")


def test_manual_upgrade_runs_when_only_the_karaoke_model_is_disabled(env, app_module, monkeypatch):
    P, jobs, ran, _ = env
    _by_button(app_module, None)
    monkeypatch.setattr(P, "hq_disabled", lambda cfg: True)   # vocal_model 還是高品質
    _run_only_job(jobs, "upgrade")
    assert ran == ["separate,pitch", "prerender"]


def test_failed_prerender_does_not_fail_the_job(env, monkeypatch):
    from leihu.web import common

    P, jobs, ran, _ = env
    logged = []
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append(where))
    monkeypatch.setattr(common, "prerender_key", lambda sid: (_ for _ in ()).throw(RuntimeError("壞了")))
    common.submit_upgrade(SID)
    _run_only_job(jobs, "upgrade")
    assert ran == ["separate,pitch"] and logged == ["submit_upgrade prerender"]


# ---------------------------------------------------------------- 步驟清單


@pytest.mark.parametrize(("steps", "want"), [
    (["separate", "pitch"], ["separate,pitch", "prerender"]),
    (["pitch"], ["pitch"]),
    (["separate", "pitch", "lyrics"], ["separate,pitch,lyrics", "prerender"]),
])
def test_redo_does_the_same_before_and_after_restart(env, app_module, steps, want):
    """處理完的歌按「重新分離」「重新分析旋律」：重開後排回的，原本會多搜尋一次歌詞。"""
    from leihu.web import background as B

    _P, jobs, ran, _ = env
    _post(app_module, f"/api/songs/{SID}/process", steps=steps)
    _run_only_job(jobs, ",".join(steps))
    assert ran == want
    jobs.pending.clear()
    jobs.state.clear()
    ran.clear()
    B._resubmit(SID, ",".join(steps))
    _run_only_job(jobs, ",".join(steps))
    assert ran == want


@pytest.mark.parametrize(("body", "change"), [
    ({"steps": ["pitch", "lyrics"], "vocal_mode": "all"}, {"steps": ["pitch", "lyrics"], "vocal_mode": "lead"}),
    ({"steps": ["lyrics"]}, "ja"),
])
def test_redo_with_another_choice_while_running_is_queued_again(env, app_module, body, change):
    """重做到一半改了合唱模式或辨識語言再按一次：正在跑的是照舊的選擇做的，要另外排一次。沒改的不重複排。"""
    P, jobs, _ran, _ = env
    client, url = app_module.app.test_client(), f"/api/songs/{SID}/process"
    press = lambda b: client.post(url, json=b).get_json()["job"]   # noqa: E731
    first = press(body)
    assert press(body) == first   # 還在排隊
    [(jid, fn)] = jobs.pending
    jobs.pending.clear()
    jobs.state[jid]["status"] = "running"
    fn(lambda *a, **k: None)
    assert press(body) == first and not jobs.pending   # 正在做、選擇相同
    if isinstance(change, str):
        P.update_meta(P.LIB / SID, lyrics_language=change)
        change = body
    second = press(change)
    assert second != first and [j for j, _ in jobs.pending] == [second]
    assert press(change) == second   # 排著的還沒開始：用同一個


@pytest.mark.parametrize("unfinished", [{"steps": {"import": True}}, {"separation": "dsp"}])
def test_restored_unfinished_song_still_looks_for_lyrics(env, unfinished):
    """沒處理完（或 AI 分離失敗、改用聲像分離）的歌按「優先處理」後重開：照舊補做完順便找歌詞。"""
    from leihu.web import background as B

    _P, jobs, ran, meta = env
    meta(**unfinished)
    B._resubmit(SID, "separate,pitch")
    _run_only_job(jobs, "separate,pitch")
    assert ran == ["separate,pitch", "search", "prerender"]


def test_high_quality_redo_with_another_choice_while_running_is_queued_again(env, monkeypatch):
    """高品質重做也一樣：做到一半改了辨識語言再按一次，要另外排。"""
    from leihu.web import common

    P, jobs, _ran, _ = env
    monkeypatch.setattr(P, "hq_ready", lambda: True)
    monkeypatch.setattr(P, "hqv_ready", lambda: True)
    monkeypatch.setattr(P, "process_song", lambda *a, **k: lambda report: None)
    monkeypatch.setattr(common, "prerender_key", lambda sid: None)
    first = common.queue_max(SID)
    [(jid, fn)] = jobs.pending
    jobs.pending.clear()
    jobs.state[jid]["status"] = "running"
    fn(lambda *a, **k: None)
    assert common.queue_max(SID) == first and not jobs.pending
    P.update_meta(P.LIB / SID, lyrics_language="ja")
    assert common.queue_max(SID) != first and len(jobs.pending) == 1


def test_score_cancelled_while_waiting_is_recorded(env, app_module):
    """還在排隊就停止評分：錄音不能一直停在「評分中」。原本有成績的重新評分照舊。刪歌時一起取消的，歌照樣刪得掉。"""
    P, jobs, _ran, _ = env
    client, td = app_module.app.test_client(), P.LIB / SID / "takes"
    td.mkdir(exist_ok=True)
    for tid, status, want in (("t1", "scoring", "error"), ("t2", "done", "done")):
        (td / f"{tid}.json").write_text(json.dumps({"id": tid, "status": status, "created": 1}), "utf-8")
        (td / f"{tid}.wav").write_bytes(b"RIFF")
        jid = client.post(f"/api/songs/{SID}/takes/{tid}/rescore", json={}).get_json()["job"]
        assert jobs.cancel(jid)
        assert json.loads((td / f"{tid}.json").read_text("utf-8"))["status"] == want
    client.post(f"/api/songs/{SID}/takes/t2/rescore", json={})
    assert client.delete(f"/api/songs/{SID}").status_code == 200


def test_unfinished_song_pressed_again_while_running_is_not_queued_twice(env, app_module, monkeypatch):
    """沒處理完的歌補做到一半，按「重新分離」：選擇沒變就是同一個，改了辨識語言才另外排。"""
    from leihu.web import common

    P, jobs, _ran, meta = env
    meta(steps={"import": True})
    monkeypatch.setattr(common, "_STARTED_WITH", {})
    client = app_module.app.test_client()
    press = lambda: client.post(f"/api/songs/{SID}/process", json={"steps": ["separate", "pitch"]}).get_json()["job"]   # noqa: E731
    first = common.submit_unfinished(SID, ["separate", "pitch"])
    [(jid, fn)] = jobs.pending
    jobs.pending.clear()
    jobs.state[jid]["status"] = "running"
    fn(lambda *a, **k: None)
    assert press() == first and not jobs.pending
    P.update_meta(P.LIB / SID, lyrics_language="ja")
    assert press() != first and len(jobs.pending) == 1


def test_new_recording_cancelled_before_it_is_scored_is_an_error(env, app_module):
    """剛上傳、還在排隊就停止評分：不能一直停在「評分中」。"""
    import io

    P, jobs, _ran, _ = env
    r = app_module.app.test_client().post(f"/api/songs/{SID}/takes", data={"file": (io.BytesIO(b"RIFF" + bytes(100)), "a.wav")}).get_json()
    assert jobs.cancel(r["job"])
    assert json.loads((P.LIB / SID / "takes" / f"{r['id']}.json").read_text("utf-8"))["status"] == "error"
