"""review-refactor-dimensions.md A1、A3、A4：同一件事只留一個入口，之後改的時候不會漏一處。

A3：搬移、接用歌曲庫後要重開所有處理程式池；原本三個池在兩處各寫一次，外加 except Exception: pass。
A1：等一陣子才寫回的，確認「還是同一個歌曲庫」原本 4 處各自照抄讀 STORAGE["adopt_gen"]、接用時直接改字典。
A8：請求裡的數字不是數字時原本丟 ValueError、回 500；改成 400 並說哪個欄位格式不對。
A4：直播中暫停的背景工作標籤，重開後要排回去的名單原本另外抄一份，漏過 resume（2.3.6 同步審查）。"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------- A8


def test_num_arg_turns_bad_numbers_into_user_errors(app_module):
    import pipeline as P
    from leihu.web.common import num_arg

    assert num_arg("3", int, "KEY") == 3 and num_arg(2.5, float, "x") == 2.5
    for bad, cast in (("abc", int), ("1.5", int), (None, float), ([], int), (float("inf"), int),
                      ("nan", float), ("inf", float), (float("-inf"), float)):   # nan、inf 轉得成 float，算時間時才炸
        with pytest.raises(P.UserError, match="KEY 格式不正確"):
            num_arg(bad, cast, "KEY")


# ---------------------------------------------------------------- A2：web 層不直接拿 _META_LOCK、_TAKE_LOCK


@pytest.fixture
def a2_song(app_module):
    import json
    import shutil

    import pipeline as P

    d = P.LIB / "a2test0001"
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", "steps": {"import": True}}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_mutate_meta_writes_only_when_asked(a2_song):
    import pipeline as P

    m = P.mutate_meta(a2_song, lambda m: m.update(sung=1))
    assert m["sung"] == 1 and P.read_meta(a2_song)["sung"] == 1
    before = (a2_song / "meta.json").read_bytes()
    assert P.mutate_meta(a2_song, lambda m: (m.update(sung=2), False)[1])["sung"] == 2
    assert (a2_song / "meta.json").read_bytes() == before   # fn 回傳 False：不寫回
    (a2_song / "meta.json").unlink()
    seen = []
    P.mutate_meta(a2_song, lambda m: seen.append(dict(m)) or False)
    assert seen == [{}] and not (a2_song / "meta.json").exists()   # 歌剛被刪：fn 收到空的，可以不寫


def test_rewrite_text_writes_only_changes(a2_song):
    import pipeline as P

    f = a2_song / "lyrics.lrc"
    assert P.rewrite_text(f, lambda t: t + "x") is False   # 沒有這個檔
    f.write_text("迴", "utf-8")
    mtime = f.stat().st_mtime_ns
    assert P.rewrite_text(f, lambda t: t) is False and f.stat().st_mtime_ns == mtime
    assert P.rewrite_text(f, lambda t: "回") is True and f.read_text("utf-8") == "回"


def test_update_take_info_rereads_and_skips_deleted_takes(a2_song):
    import json

    import pipeline as P

    td = a2_song / "takes"
    td.mkdir()
    (td / "t1.json").write_text(json.dumps({"acc": 0.9}), "utf-8")
    (td / "t1.wav").write_bytes(b"x")
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="好"), default={"acc": 0.1})
    assert json.loads((td / "t1.json").read_text("utf-8")) == {"acc": 0.9, "coach": "好"}   # 用重讀的，不用 default
    (td / "t1.json").write_text("{壞掉", "utf-8")
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="二"), default={"acc": 0.1})
    assert json.loads((td / "t1.json").read_text("utf-8")) == {"acc": 0.1, "coach": "二"}
    (td / "t1.wav").unlink()
    assert P.update_take_info(td, "t1", lambda t: t.update(coach="三"), default={}) is False   # 錄音已經刪掉：不寫


def test_setlist_add_counts_the_song(a2_song, app_module, monkeypatch, tmp_path):
    """A2 換成 mutate_meta 之後：歌單記一首，那首歌的 sung 加一、記下時間（原本沒有測試）。"""
    import pipeline as P
    from leihu.web import live

    monkeypatch.setattr(live, "SETLIST_PATH", tmp_path / "setlist.json")
    monkeypatch.setattr(live, "SETLIST_DIR", tmp_path / "setlists")
    P.update_meta(a2_song, sung=2)
    r = app_module.app.test_client().post("/api/setlist/add", json={"id": a2_song.name, "title": "t"})
    assert r.status_code == 200
    m = P.read_meta(a2_song)
    assert m["sung"] == 3 and m["last_sung"] > 0


def test_duet_cleanup_drops_parts_stems_only_when_present(app_module, monkeypatch, tmp_path):
    """A2 換成 mutate_meta 之後：刪掉對唱殘檔的歌拿掉 parts_stems；沒有這個欄位的不重寫 meta（原本沒有測試）。"""
    import json

    import pipeline as P
    from leihu.web import background as B

    lib, data = tmp_path / "lib", tmp_path / "data"
    data.mkdir()
    for sid, meta in (("duet000001", {"id": "duet000001", "parts_stems": None}), ("duet000002", {"id": "duet000002"})):
        (lib / sid).mkdir(parents=True)
        (lib / sid / "male.wav").write_bytes(b"x")
        (lib / sid / "meta.json").write_text(json.dumps(meta), "utf-8")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "DATA", data)
    monkeypatch.setattr(P, "MODELS", tmp_path / "models")
    untouched = (lib / "duet000002" / "meta.json").read_bytes()
    B.remove_duet_leftovers()
    assert "parts_stems" not in P.read_meta(lib / "duet000001")   # 值是 None 也要拿掉
    assert not (lib / "duet000001" / "male.wav").exists()
    assert (lib / "duet000002" / "meta.json").read_bytes() == untouched
