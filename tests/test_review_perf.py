"""review-perf-b3999f7（origin/refactor @ b3999f7 效能與問題審查）的回歸測試。每段標題是報告裡的編號。"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from test_upstream_242 import claude_reply, heard

SID = "perfrev01"

# ---------------------------------------------------------------- #3：顯示卡探測丟例外不寫快取


@pytest.fixture
def probe_env(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "_GPU_INFO", None)
    monkeypatch.setattr(P, "CUDA_NOTE", P.CUDA_NOTE)
    monkeypatch.setattr(P, "_torch_version", lambda: "2.0-test")
    return tmp_path


def test_probe_exception_is_not_cached(probe_env, monkeypatch):
    """逾時、子程式掛掉：這次執行當成沒有顯示卡，但不寫 gpu_probe.json，下次開程式重新探測。"""
    import gpu_worker as G
    import pipeline as P

    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise TimeoutError("probe timed out")

    monkeypatch.setattr(G.POOL, "call", boom)
    info = P.gpu_info()
    assert info["ok"] is False
    assert not (probe_env / "gpu_probe.json").exists()
    assert P.gpu_info() is info and len(calls) == 1   # 這次執行不再探測


def test_probe_result_without_gpu_is_cached(probe_env, monkeypatch):
    """裝的是 CPU 版 PyTorch、確定沒有顯示卡可用：照舊寫進快取。"""
    import gpu_worker as G
    import pipeline as P

    monkeypatch.setattr(P, "_torch_version", lambda: "2.0+cpu")
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: {"ok": False, "note": "沒有 CUDA", "cc": None})
    P.gpu_info()
    cached = json.loads((probe_env / "gpu_probe.json").read_text("utf-8"))
    assert cached["ok"] is False and cached["torch"] == "2.0+cpu"
    monkeypatch.setattr(P, "_GPU_INFO", None)   # 下次開程式：沿用，不再探測
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: pytest.fail("探測正常跑完的結果要沿用"))
    assert P.gpu_info()["ok"] is False


@pytest.mark.parametrize("first", ["看不到顯示卡", "4 GB 的卡"])
def test_gpu_is_probed_again_when_it_comes_back_or_is_replaced(probe_env, monkeypatch, first):
    """上次開程式時獨顯剛好關著、或之後換了別張卡：下次開程式要重新探測，不能一直用 CPU、一直當成 4 GB。"""
    import gpu_worker as G
    import pipeline as P

    small = {"ok": True, "note": "", "cc": 8, "name": "小卡", "vram": 4 << 30}
    big = {**small, "name": "大卡", "vram": 12 << 30}
    monkeypatch.setattr(P, "_torch_version", lambda: "2.0+cu128")
    monkeypatch.setattr(P, "_gpu_cards", lambda: ["PCI\\A"])
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: small if "4 GB" in first else {"ok": False, "note": "", "cc": None})
    P.gpu_info()
    monkeypatch.setattr(P, "_GPU_INFO", None)   # 下次開程式
    monkeypatch.setattr(P, "_gpu_cards", lambda: ["PCI\\B" if "4 GB" in first else "PCI\\A"])
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: big)
    assert P.gpu_info()["name"] == "大卡"
    monkeypatch.setattr(P, "_GPU_INFO", None)
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: pytest.fail("同一張卡、能用的結果要沿用"))
    assert P.gpu_info()["name"] == "大卡"


def test_gpu_cards_can_be_listed(app_module):
    import pipeline as P

    cards = P._gpu_cards()
    assert cards == P._gpu_cards() and all(c.startswith("PCI") for c in cards)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的 API")
def test_only_real_gpu_cards_are_listed(app_module, monkeypatch):
    """遠端桌面、虛擬螢幕不算顯示卡；同一張卡接兩個螢幕只算一張。"""
    import ctypes

    import pipeline as P

    ids = ["PCI\\B", "ROOT\\RDP", "PCI\\A", "PCI\\B"]

    def enum(_name, n, dev, _flags):
        if n < len(ids):
            dev._obj.id = ids[n]
        return n < len(ids)

    monkeypatch.setattr(ctypes.windll.user32, "EnumDisplayDevicesW", enum)
    assert P._gpu_cards() == ["PCI\\A", "PCI\\B"]


def test_negative_cache_left_by_old_probe_exception_is_probed_again(probe_env, monkeypatch):
    """b3999f7..54eba45 Codex 全面審查：舊版探測逾時也寫了 ok:false，同一版 torch 永遠不再探測。
    更新後讀到這種（沒有 probed 標記的）紀錄，重新探測一次。"""
    import gpu_worker as G
    import pipeline as P

    (probe_env / "gpu_probe.json").write_text(json.dumps({"ok": False, "note": "", "cc": None, "torch": "2.0-test"}), "utf-8")
    calls = []
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: calls.append(a) or {"ok": True, "note": "", "cc": 8, "name": "GPU", "vram": 8 << 30})
    assert P.gpu_info()["ok"] is True and len(calls) == 1



def test_status_poll_does_not_wait_for_a_running_probe(probe_env, monkeypatch):
    """Codex 再審：背景探測拿著 _GPU_INFO_LOCK 等子程式（最久 3 分鐘）時，gpu_info(block=False) 不能跟著等：
    狀態輪詢、設定頁都呼叫它。舊的負紀錄重新探測後，更新上來的使用者第一次開都會走到這裡。"""
    import threading

    import pipeline as P

    held, done = threading.Event(), threading.Event()

    def holder():
        with P._GPU_INFO_LOCK:
            held.set()
            done.wait(10)

    th = threading.Thread(target=holder, daemon=True)
    th.start()
    held.wait(5)
    out = []
    caller = threading.Thread(target=lambda: out.append(P.gpu_info(block=False)), daemon=True)
    caller.start()
    caller.join(2)
    finished = not caller.is_alive()
    done.set()
    th.join(5)
    caller.join(5)
    assert finished and out == [None]

# ---------------------------------------------------------------- #2：只連網、最後才寫的長請求不佔整段寫入者


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "duration": 30.0, "steps": {"import": True}}),
                                 "utf-8")
    heard(d)   # 2.4.2：Claude 對齊要有辨識結果和逐字時間
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def take(song):
    td = song / "takes"
    td.mkdir()
    t = {"id": "t1", "status": "done", "acc": 0.5, "mean": 0.0, "spread": 0.0, "key": 0, "speed": 1.0, "lines": []}
    (td / "t1.json").write_text(json.dumps(t), "utf-8")
    (td / "t1.wav").write_bytes(b"x")
    return td


def _writers():
    import pipeline as P

    return P._LIB_WRITERS[0]


def _spy_writers(monkeypatch, name):
    """包住 P.<name>：記下每次寫檔時的寫入者數。"""
    import pipeline as P

    real, seen = getattr(P, name), []
    monkeypatch.setattr(P, name, lambda *a, **k: (seen.append(_writers()), real(*a, **k))[1])
    return seen


def test_claude_align_does_not_hold_library_writer(song, monkeypatch, app_module):
    """等 Claude 回覆（10–60 秒）期間不算寫入者：搬移歌曲庫不用等它、不會因此擋住所有寫入。"""
    import claude_api as C

    base, seen = _writers(), []
    wrote = _spy_writers(monkeypatch, "atomic_write_text")
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (seen.append(_writers()), (claude_reply(), {}))[1])
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [base]
    assert wrote and set(wrote) == {base + 1}   # 寫回時登記成寫入者：搬移複製途中不會寫進舊位置
    assert (song / "lyrics.lrc").exists()


def test_claude_coach_does_not_hold_library_writer(take, monkeypatch, app_module):
    import claude_api as C

    base, seen = _writers(), []
    wrote = _spy_writers(monkeypatch, "write_take_info")
    monkeypatch.setattr(C, "ask_text", lambda *a, **k: (seen.append(_writers()), ("建議", {}))[1])
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [base]
    assert wrote == [base + 1]
    assert json.loads((take / "t1.json").read_text("utf-8"))["coach"] == "建議" and "saved" not in r.get_json()


def test_youtube_resolve_does_not_hold_library_writer(app_module, monkeypatch):
    import pipeline as P

    real = P.load_config
    monkeypatch.setattr(P, "load_config", lambda: {**real(), "yt_enabled": True})
    base, seen = _writers(), []
    monkeypatch.setattr(P, "resolve_lines", lambda lines, rows=None: seen.append(_writers()) or [])
    r = app_module.app.test_client().post("/api/youtube/resolve", json={"lines": ["歌手 歌名"]})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [base]


def test_long_request_is_still_blocked_while_moving(song, monkeypatch, app_module):
    """搬移中進來的照舊直接擋掉。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: pytest.fail("搬移中不該送出 Claude 請求"))
    monkeypatch.setitem(P.STORAGE, "moving", True)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句"})
    assert r.status_code == 400
    assert "搬移" in r.get_json()["error"]


def test_claude_align_writes_to_moved_library(song, monkeypatch, app_module, tmp_path):
    """等回覆期間歌曲庫搬到別的位置：寫回新位置，不寫進舊資料夾。"""
    import claude_api as C
    import pipeline as P

    new_lib = tmp_path / "library"

    def ask_tool(*a, **k):
        shutil.copytree(P.LIB, new_lib)
        monkeypatch.setattr(P, "LIB", new_lib)
        return claude_reply(), {}

    monkeypatch.setattr(C, "ask_tool", ask_tool)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert (new_lib / SID / "lyrics.lrc").exists()
    assert not (song / "lyrics.lrc").exists()


@pytest.mark.parametrize("kind", ["align", "coach"])
def test_claude_reply_not_written_after_adopting_another_library(take, monkeypatch, app_module, kind):
    """等回覆期間接用了別的歌曲庫（STORAGE["adopt_gen"] 變了）：同編號的不是這首，不寫回，結果照樣回傳。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setitem(P.STORAGE, "adopt_gen", P.STORAGE.get("adopt_gen", 0))

    def adopted():
        P.STORAGE["adopt_gen"] += 1

    if kind == "align":
        monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (adopted(), (claude_reply(), {}))[1])
        r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
        assert r.status_code == 200, r.get_data(as_text=True)
        got = r.get_json()   # 沒有存進歌曲庫：要說，不能當成存好了；付費的結果在下載資料夾
        assert got["saved"] is False and "別的歌曲庫" in got["why"] and Path(got["path"]).read_text("utf-8") == got["lrc"] != ""
        assert not (take.parent / "lyrics.lrc").exists()
        assert "lyrics_source" not in json.loads((take.parent / "meta.json").read_text("utf-8"))
    else:
        monkeypatch.setattr(C, "ask_text", lambda *a, **k: (adopted(), ("建議", {}))[1])
        r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert (r.get_json()["text"], r.get_json().get("saved")) == ("建議", False)   # 沒有存：要說，畫面才會留著
        assert "coach" not in json.loads((take / "t1.json").read_text("utf-8"))


@pytest.mark.parametrize("call", ["align", "coach"])
def test_update_and_paid_claude_requests_exclude_each_other(take, monkeypatch, app_module, call):
    """別的視窗在等付費的 Claude 結果時不能開始更新（安裝會關掉程式）；更新中也不送新的請求。失敗了要還回來。"""
    import claude_api as C
    import pipeline as P
    from leihu.web import update as U

    client, started, asked = app_module.app.test_client(), [], []
    monkeypatch.setitem(U.UPDATE, "can_install", True)
    monkeypatch.setitem(U.UPDATE, "state", "")
    monkeypatch.setattr(U, "_download_and_install", lambda: started.append(1))

    def ask(*a, **k):
        asked.append(client.post("/api/update/install"))
        raise P.UserError("連不上")

    monkeypatch.setattr(C, "ask_tool", ask)
    monkeypatch.setattr(C, "ask_text", ask)
    url, body = f"/api/songs/{SID}/claude/{call}", {"text": "一\n二"} if call == "align" else {"take": "t1"}
    assert "連不上" in client.post(url, json=body).get_json()["error"]
    assert asked[0].status_code == 400 and "Claude 還沒處理完" in asked[0].get_json()["error"]
    assert (started, U.UPDATE["state"]) == ([], "")
    assert client.post("/api/update/install").status_code == 200 and U.UPDATE["state"] == "downloading"
    r = client.post(url, json=body)
    assert r.status_code == 400 and "正在更新" in r.get_json()["error"] and len(asked) == 1


def test_the_same_take_is_not_analysed_twice_at_once(take, monkeypatch, app_module):
    """別的視窗正在分析這筆錄音：第二次在付費之前就擋下，不會後回來的蓋掉先回來的。別筆照常；完成、失敗都要放開。"""
    import claude_api as C
    import pipeline as P

    for f in ("t1.json", "t1.wav"):
        shutil.copy(take / f, take / f.replace("t1", "t2"))
    client, url, paid, during = app_module.app.test_client(), f"/api/songs/{SID}/claude/coach", [], []

    def ask(*a, **k):
        paid.append(1)
        if len(paid) == 1:   # 第一次還在等回覆：同一筆再問一次，再問別筆，最後這次失敗
            during.extend(client.post(url, json={"take": t}) for t in ("t1", "t2", "T1"))
            raise P.UserError("連不上")
        return "建議", {}

    monkeypatch.setattr(C, "ask_text", ask)
    assert "連不上" in client.post(url, json={"take": "t1"}).get_json()["error"]
    assert during[0].status_code == 400 and "已經送給 Claude 了" in during[0].get_json()["error"]
    assert (during[1].get_json()["text"], len(paid)) == ("建議", 2)
    assert during[2].status_code == 400   # Windows 檔名不分大小寫：T1 就是 t1
    for _ in range(2):   # 失敗過、完成過之後都可以再分析
        assert client.post(url, json={"take": "t1"}).get_json()["text"] == "建議"


def test_the_same_song_is_not_aligned_twice_at_once(song, monkeypatch, app_module):
    """重新整理後又按、兩個視窗都按「用 Claude 對齊」：第二次在付費之前就擋下；失敗、完成後都可以再按。"""
    import claude_api as C
    import pipeline as P

    client, url, paid, during = app_module.app.test_client(), f"/api/songs/{SID}/claude/align", [], []
    body = {"text": "第一句\n第二句"}

    def ask(*a, **k):
        paid.append(1)
        if len(paid) == 1:
            during.extend(client.post(url, json=j) for j in (body, {**body, "take": "t1"}))   # 對齊不看 take
            raise P.UserError("連不上")
        return claude_reply(), {}

    monkeypatch.setattr(C, "ask_tool", ask)
    assert "連不上" in client.post(url, json=body).get_json()["error"]
    assert all(r.status_code == 400 and "已經送給 Claude 了" in r.get_json()["error"] for r in during) and len(paid) == 1
    for _ in range(2):
        assert client.post(url, json=body).status_code == 200


def test_wrong_line_count_from_claude_is_logged(song, monkeypatch, app_module, tmp_path):
    """Claude 回的句數不對：已經付費，內容留在 logs/claude.log 才查得出原因。"""
    import claude_api as C
    import pipeline as P

    monkeypatch.setattr(P, "DATA", tmp_path)
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句\n第三句"})
    assert r.status_code == 400 and "歌詞有 3 句" in r.get_json()["error"]
    log = (tmp_path / "logs" / "claude.log").read_text("utf-8")
    assert "align stop=2/3 句" in log and repr(claude_reply())[:40] in log


@pytest.mark.parametrize("first", ["先練第二句", ""], ids=["has text", "empty"])
def test_paid_text_is_kept_when_asking_again_fails(monkeypatch, app_module, tmp_path, first):
    """建議寫到一半就到長度上限，重問時斷線：第一次已經付費，寫出來的照樣給；什麼都沒寫出來才算失敗。"""
    from types import SimpleNamespace as N

    import claude_api as C
    import pipeline as P

    entry = {"input_tokens": 1, "output_tokens": 2, "cost_usd": 0.5}
    replies, limits = [(N(stop_reason="max_tokens", content=[N(type="text", text=first)]), entry)], []

    def call(kwargs, *a):
        limits.append(kwargs["max_tokens"])
        if not replies:
            raise P.UserError("連不上")
        return replies.pop()

    monkeypatch.setattr(P, "DATA", tmp_path)
    monkeypatch.setattr(C, "_call", call)
    if first:
        text, got = C.ask_text("p", 100, "coach")
        assert text.startswith(first) and "被截斷" in text and got == entry
    else:
        with pytest.raises(P.UserError, match="連不上"):
            C.ask_text("p", 100, "coach")
    assert limits == [100, 400]   # 真的有加長再問一次


@pytest.mark.parametrize(("first", "second", "want"), [
    ("寫到一半", "", "寫到一半……"),   # 重問的額度都花在思考：留著第一次寫出來的
    ("寫到一半", "完整的建議", "完整的建議"),
    ("", "完整的建議", "完整的建議"),
    ("", "", None),
])
def test_empty_second_answer_does_not_replace_the_first(monkeypatch, app_module, tmp_path, first, second, want):
    from types import SimpleNamespace as N

    import claude_api as C
    import pipeline as P

    entry = {"input_tokens": 1, "output_tokens": 2, "cost_usd": 0.5}
    replies = [N(stop_reason=why, content=[N(type="thinking")] + ([N(type="text", text=t)] if t else []))
               for t, why in ((first, "max_tokens"), (second, "end_turn" if second else "max_tokens"))]
    monkeypatch.setattr(P, "DATA", tmp_path)
    monkeypatch.setattr(C, "_call", lambda *a: (replies.pop(0), entry))
    if want is None:   # 沒有內容不能當成建議存起來
        with pytest.raises(P.UserError, match="沒有寫出內容"):
            C.ask_text("p", 100, "coach")
        return
    text, got = C.ask_text("p", 100, "coach")
    assert text.startswith(want) and ("被截斷" in text) == (not second)
    assert (got["input_tokens"], got["cost_usd"]) == (2, 1.0)   # 兩次都有計費


def test_claude_coach_reply_survives_song_deleted_meanwhile(take, monkeypatch, app_module):
    """M7：等回覆期間整首歌被刪掉，建議照樣回傳（已經付費）。"""
    import claude_api as C

    def ask_text(*a, **k):
        shutil.rmtree(take.parent)
        return "建議", {}

    monkeypatch.setattr(C, "ask_text", ask_text)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": "t1"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert (r.get_json()["text"], r.get_json().get("saved")) == ("建議", False)


def test_claude_coach_reply_survives_a_failed_write(take, monkeypatch, app_module):
    """錄音資料寫不進去（被防毒開著、磁碟滿了）：建議照樣回傳（已經付費），並說沒有存起來。"""
    import claude_api as C
    import pipeline as P

    def locked(*a, **k):
        raise PermissionError(13, "被別的程式使用")

    monkeypatch.setattr(C, "ask_text", lambda *a, **k: ("建議", {}))
    client, url = app_module.app.test_client(), f"/api/songs/{SID}/claude/coach"
    with monkeypatch.context() as m:
        m.setattr(P, "atomic_write_text", locked)
        r = client.post(url, json={"take": "t1"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == {"text": "建議", "usage": {}, "saved": False}
    assert client.post(url, json={"take": "t1"}).get_json() == {"text": "建議", "usage": {}}
    assert json.loads((take / "t1.json").read_text("utf-8"))["coach"] == "建議"


def test_claude_align_holds_off_a_move_while_aligning(song, monkeypatch, app_module):
    """強制對齊可能要先下載模型：這段時間算寫入者，搬移模型要等它，不會複製到下載一半的檔案。"""
    import claude_api as C
    import pipeline as P

    seen = []

    def align(d, lines, **k):
        seen.append(P.wait_library_idle(0))
        raise P.UserError("x")
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    monkeypatch.setattr(P, "mms_align_lines", align)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200 and seen == [False] and P.wait_library_idle(0)


def test_claude_align_reply_survives_song_deleted_meanwhile(song, monkeypatch, app_module):
    """等回覆期間整首歌被刪掉：對好的歌詞照樣回傳（已經付費），跟練唱建議一致。"""
    import claude_api as C

    def ask_tool(*a, **k):
        shutil.rmtree(song)
        return claude_reply(), {}

    monkeypatch.setattr(C, "ask_tool", ask_tool)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    got = r.get_json()
    assert got["saved"] is False and "已經刪除" in got["why"] and Path(got["path"]).read_text("utf-8") == got["lrc"] != ""
    assert not song.exists()


def test_claude_align_reply_does_not_call_an_unreadable_song_deleted(song, monkeypatch, app_module):
    """Codex 審查：等回覆期間網路磁碟斷線，歌曲庫讀得到、這首歌的資料夾讀不到：結果照樣另外存，不說歌已經刪除。"""
    import claude_api as C

    stat = os.stat

    def bad_stat(p, *a, **k):
        if isinstance(p, (str, os.PathLike)) and os.fspath(p) == str(song):
            raise OSError(22, "指定的網路名稱無法使用", str(song), 64)
        return stat(p, *a, **k)

    def ask_tool(*a, **k):
        monkeypatch.setattr(os, "stat", bad_stat)
        return claude_reply(), {}

    monkeypatch.setattr(C, "ask_tool", ask_tool)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    got = r.get_json()
    assert r.status_code == 200 and got["saved"] is False and "一時讀不到" in got["why"], got
    assert Path(got["path"]).read_text("utf-8") == got["lrc"] != ""


@pytest.mark.parametrize("how", ["gone", "error", "denied", "late"])
def test_claude_align_reply_names_the_missing_library_drive(song, monkeypatch, app_module, tmp_path, how):
    """等回覆期間外接硬碟斷線：結果照樣存到下載資料夾，原因寫硬碟，不說歌已經刪除。
    error：寫到一半才斷線，Windows 丟的不一定是 FileNotFoundError。denied：連查資料夾在不在都丟例外。
    late：確認歌還在之後、讀 meta.json 之前才斷線。"""
    import claude_api as C
    import pipeline as P

    lib = tmp_path / "usb"
    shutil.copytree(P.LIB, lib)
    monkeypatch.setattr(P, "LIB", lib)

    def fail(*a, **k):
        raise OSError(22, "裝置未就緒")

    def ask_tool(*a, **k):
        if how == "late":
            real = P.mutate_meta
            monkeypatch.setattr(P, "mutate_meta", lambda d, fn: (shutil.rmtree(lib), real(d, fn))[1])
            return claude_reply(), {}
        shutil.rmtree(lib)
        if how != "gone":
            monkeypatch.setattr(P, "song_dir", fail)
        if how == "denied":
            is_dir = Path.is_dir
            monkeypatch.setattr(Path, "is_dir", lambda self: fail() if self == lib else is_dir(self))
        return claude_reply(), {}

    monkeypatch.setattr(C, "ask_tool", ask_tool)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    got = r.get_json()
    assert got["saved"] is False and "外接硬碟" in got["why"] and Path(got["path"]).read_text("utf-8") == got["lrc"] != ""


@pytest.mark.parametrize("gone", ["folder", "meta", "writing"])
def test_claude_align_reply_survives_song_deleted_after_the_check(song, monkeypatch, app_module, gone):
    """b3999f7..54eba45 Codex 全面審查：寫回前重新取路徑通過之後才被刪掉（刪歌不拿 _META_LOCK），
    照樣回傳，不回 500、也不寫出殘缺的 meta.json。meta：刪到一半，資料夾還在、meta.json 已經刪掉（歌詞也不寫）。
    writing：讀完 meta、正要寫歌詞時才刪掉（A2 之後只有這個時序會走到 FileNotFoundError）。"""
    import claude_api as C
    import pipeline as P

    real, n = P.song_dir, [0]

    def song_dir(sid):
        d = real(sid)
        n[0] += 1
        if n[0] == 2 and gone != "writing":   # 第一次在請求開頭，第二次是寫回前的檢查
            shutil.rmtree(d) if gone == "folder" else (d / "meta.json").unlink()
        return d

    monkeypatch.setattr(P, "song_dir", song_dir)
    real_write = P.atomic_write_text

    def atomic_write_text(path, *a, **k):
        if gone == "writing" and path == song / "lyrics.lrc":
            shutil.rmtree(song)
        return real_write(path, *a, **k)

    monkeypatch.setattr(P, "atomic_write_text", atomic_write_text)
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (claude_reply(), {}))
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    got = r.get_json()
    assert got["saved"] is False and "已經刪除" in got["why"] and Path(got["path"]).read_text("utf-8") == got["lrc"] != ""
    assert not (song / "meta.json").exists()
    assert not (song / "lyrics.lrc").exists()


# ---------------------------------------------------------------- 安全小修：yt-dlp 網址、歌單上傳


class _Spawned(Exception):
    pass


@pytest.fixture
def ytdlp_args(app_module, monkeypatch):
    """step_youtube 開 yt-dlp 時的參數（不真的執行）。"""
    import importlib.util
    import subprocess

    import pipeline as P

    seen = []
    real_find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: object() if n == "yt_dlp" else real_find(n, *a))
    monkeypatch.setattr(P, "ffmpeg_path", lambda: "C:/ff/ffmpeg.exe")

    def popen(args, **k):
        seen.append(args)
        raise _Spawned()

    monkeypatch.setattr(subprocess, "Popen", popen)
    return seen


def test_ytdlp_url_is_not_an_option(ytdlp_args, tmp_path):
    """meta.json 的 source_url 被改成 yt-dlp 的選項（接用別人的歌曲庫）：不開 yt-dlp。"""
    import pipeline as P

    with pytest.raises(P.UserError):
        P.step_youtube(tmp_path, "--exec=calc.exe", lambda *a: None)
    assert ytdlp_args == []


def test_ytdlp_url_comes_after_double_dash(ytdlp_args, tmp_path):
    import pipeline as P

    with pytest.raises(_Spawned):
        P.step_youtube(tmp_path, "https://youtu.be/abcdefghijk", lambda *a: None)
    assert ytdlp_args[0][-2:] == ["--", "https://www.youtube.com/watch?v=abcdefghijk"]


@pytest.mark.parametrize(("size", "ok"), [(10_000_000, True), (10_000_001, False)])
def test_sheet_upload_size_limit(app_module, monkeypatch, size, ok):
    import io

    import pipeline as P

    real = P.load_config
    monkeypatch.setattr(P, "load_config", lambda: {**real(), "yt_enabled": True})
    got = []
    monkeypatch.setattr(P, "read_sheet", lambda data, name: got.append(len(data)) or [])
    r = app_module.app.test_client().post("/api/youtube/sheet", data={"file": (io.BytesIO(b"x" * size), "a.csv")},
                                          content_type="multipart/form-data")
    assert (r.status_code == 200) is ok, r.get_data(as_text=True)
    assert got == ([size] if ok else [])


def test_sheet_upload_reads_only_up_to_limit(app_module, monkeypatch):
    """誤選大檔：只讀到超過上限的那 1 個位元組為止，不整個讀進記憶體。"""
    import io

    from werkzeug.datastructures import FileStorage

    import pipeline as P

    real = P.load_config
    monkeypatch.setattr(P, "load_config", lambda: {**real(), "yt_enabled": True})
    reads = []
    monkeypatch.setattr(FileStorage, "read", lambda self, *a: reads.append(len(b := self.stream.read(*a))) or b,
                        raising=False)
    r = app_module.app.test_client().post("/api/youtube/sheet", data={"file": (io.BytesIO(b"x" * 10_000_100), "a.csv")},
                                          content_type="multipart/form-data")
    assert r.status_code == 400
    assert reads and max(reads) <= 10_000_001
