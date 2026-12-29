"""第 3 批：API 輸入驗證（D1、D3）與錯誤格式統一（S15）。"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

SID = "errtest001"


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "key": 3}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- S15：錯誤一律回 JSON


def _json_error(r, code):
    assert r.status_code == code
    assert r.is_json, r.get_data(as_text=True)[:200]
    assert r.get_json() == {"error": f"請求失敗（{code}）"}


def test_s15_unknown_route_404(client):
    _json_error(client.get("/api/no-such-route"), 404)


def test_s15_missing_take_404(client, song):
    _json_error(client.get(f"/api/songs/{SID}/takes/20990101-000000-none"), 404)


def test_s15_405_keeps_allow_header(client):
    r = client.get("/api/jobs/abc/cancel")
    _json_error(r, 405)
    assert "POST" in r.headers["Allow"]


def test_s15_bad_json_400(client, song):
    r = client.patch(f"/api/songs/{SID}", data="{not json", content_type="application/json")
    _json_error(r, 400)


def test_s15_forbidden_host_403(client):
    _json_error(client.get("/api/status", headers={"Host": "evil.example"}), 403)


def test_s15_unhandled_exception_500_is_logged(client, monkeypatch, caplog):
    import claude_api as C
    import pipeline as P

    logged = []
    monkeypatch.setattr(C, "summary", lambda: 1 / 0)
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append((where, type(e).__name__)))
    _json_error(client.get("/api/usage"), 500)
    assert logged == [("GET /api/usage", "ZeroDivisionError")]
    # traceback 照舊經 app.logger 寫進 app.log（伺服器的 stderr）
    assert any(r.exc_info and r.exc_info[0] is ZeroDivisionError for r in caplog.records)


def test_s15_user_error_keeps_message(client):
    """UserError 維持 400 和原本的訊息（song_dir 找不到歌不是 404）。"""
    r = client.get("/api/songs/BAD!/takes/x")
    assert r.status_code == 400
    assert r.get_json() == {"error": "歌曲編號不正確"}


# ---------------------------------------------------------------- D1：PATCH 歌曲的 KEY


@pytest.mark.parametrize("key", ["abc", 9, 1.5, True, "7", False, [], {}])   # False、[]、{}：Codex r4-4
def test_d1_invalid_key_is_rejected(client, song, key):
    """不合法的 KEY 原本悄悄存成 0、回 200，使用者設的 KEY 就不見了。"""
    import pipeline as P

    r = client.patch(f"/api/songs/{SID}", json={"key": key})
    assert r.status_code == 400
    assert "KEY" in r.get_json()["error"]
    assert P.read_meta(song)["key"] == 3


@pytest.mark.parametrize(("key", "saved"), [("", 0), (None, 0), (0, 0), ("+2", 2), (-6, -6), ("＋３", 3)])
def test_d1_valid_or_empty_key_is_saved(client, song, key, saved, monkeypatch):
    """空字串、null 照舊當成清除；合法的照舊存。"""
    from leihu.web import library

    monkeypatch.setattr(library, "prerender_key", lambda sid: None)  # 不排移調工作
    r = client.patch(f"/api/songs/{SID}", json={"key": key})
    assert r.status_code == 200
    assert r.get_json()["key"] == saved


# ---------------------------------------------------------------- D3：新增錄音的 key、speed、start、duration


def _post_take(client, **form):
    import io

    data = {"file": (io.BytesIO(b"RIFF"), "take.wav"), "start": "0", "key": "0", "speed": "1", "duration": "1"}
    data.update(form)
    return client.post(f"/api/songs/{SID}/takes", data=data, content_type="multipart/form-data")


@pytest.mark.parametrize(
    "form",
    [
        {"key": "x"},
        {"key": "2.5"},
        {"key": "9"},
        {"speed": "abc"},
        {"speed": "0"},
        {"speed": "3"},
        {"start": "nan"},
        {"start": "-1"},
        {"duration": "inf"},
        {"duration": "abc"},
    ],
)
def test_d3_invalid_take_fields_are_rejected_before_saving(client, song, form):
    """不是數字原本回 500；超出範圍照存，之後評分可能除以零。要在存錄音檔之前擋下，不留下檔案。"""
    r = _post_take(client, **form)
    assert r.status_code == 400
    assert r.get_json()["error"]
    assert not (song / "takes").exists() or not any((song / "takes").iterdir())


def test_d3_valid_take_is_accepted(client, song, monkeypatch):
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    r = _post_take(client, start="12.345", key="-2", speed="0.8", duration="30.5")
    assert r.status_code == 200
    info = json.loads((song / "takes" / f"{r.get_json()['id']}.json").read_text("utf-8"))
    assert (info["start"], info["key"], info["speed"], info["duration"]) == (12.345, -2, 0.8, 30.5)


@pytest.mark.parametrize("start", ["-0.060", "-0.090"])
def test_d3_take_at_song_start_is_accepted(client, song, start, monkeypatch):
    """畫面送的是 播放位置 - 0.06×速度，在歌曲開頭錄音會是小幅負值；拒絕的話整段錄音就丟了。"""
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    r = _post_take(client, start=start, speed="1.5")
    assert r.status_code == 200
    info = json.loads((song / "takes" / f"{r.get_json()['id']}.json").read_text("utf-8"))
    assert info["start"] == float(start)


# ---------------------------------------------------------------- 36 留下的輸入驗證（第 4 批一起做）


@pytest.fixture
def keep_config(app_module):
    import pipeline as P

    before = P.load_config()
    yield P
    P.save_config(before)


@pytest.mark.parametrize("v", ["nan", "inf", "-inf", "abc", "1e400"])
def test_balance_rejects_non_finite(client, keep_config, v):
    """NaN／無限大寫進 config.json 後 GET /api/config 會輸出 NaN（不是合法的 JSON），設定畫面打不開；
    不是數字原本回 500。"""
    P = keep_config
    P.save_config({**P.load_config(), "balance_usd": 5.0})
    r = client.post("/api/config", json={"balance_usd": v})
    assert r.status_code == 400
    assert "餘額" in r.get_json()["error"]
    assert P.load_config()["balance_usd"] == 5.0
    client.get("/api/config").get_json()  # 設定畫面讀得到


@pytest.mark.parametrize(("v", "saved"), [("12.345", 12.35), (3, 3), ("", None), (None, None)])
def test_balance_valid_or_empty(client, keep_config, v, saved):
    r = client.post("/api/config", json={"balance_usd": v})
    assert r.status_code == 200
    assert keep_config.load_config()["balance_usd"] == saved


@pytest.mark.parametrize(("site", "touched"), [("cross-site", False), ("same-origin", True), (None, True)])
def test_status_live_ignores_cross_site(client, monkeypatch, site, touched):
    """外站網頁可以用 <img> 一直打 /api/status?live=1，讓背景工作一直暫停：只認本機頁面
    （瀏覽器會帶 Sec-Fetch-Site；本機的其他程式不帶，照常算）。"""
    import pipeline as P

    calls = []
    monkeypatch.setattr(P, "live_touch", lambda: calls.append(1))
    headers = {"Sec-Fetch-Site": site} if site else {}
    assert client.get("/api/status?live=1", headers=headers).status_code == (200 if touched else 403)
    assert bool(calls) is touched


@pytest.mark.parametrize("path", ["/api/songs", "/api/config", "/api/overlay"])
def test_api_get_rejects_cross_site(client, path):
    _json_error(client.get(path, headers={"Sec-Fetch-Site": "cross-site"}), 403)
    for site in ("same-origin", "none"):
        assert client.get(path, headers={"Sec-Fetch-Site": site}).status_code == 200


def test_pages_open_from_other_sites(client):
    """從別的網站點連結開練唱台的頁面是正常操作，只擋 /api/。"""
    assert client.get("/overlay", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


@pytest.mark.parametrize("path", ["/", "/static/help.html", "/api/config"])
def test_pages_cannot_be_framed(client, path):
    r = client.get(path)
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Content-Security-Policy"] == "frame-ancestors 'none'"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_overlay_can_still_be_embedded(client):
    r = client.get("/overlay")
    assert r.status_code == 200 and "X-Frame-Options" not in r.headers and "Content-Security-Policy" not in r.headers


@pytest.mark.parametrize(("port", "origin", "ok"), [
    (80, "http://127.0.0.1", True),
    (80, "http://localhost", True),
    (80, "http://evil.example", False),
    (8765, "http://127.0.0.1", False),
    (8765, "http://127.0.0.1:8765", True),
])
def test_origin_check_without_port_when_port_80(client, monkeypatch, port, origin, ok):
    """LIANTAI_PORT=80 時瀏覽器送的 Origin 不帶埠號，原本寫入類請求都被擋。"""
    from leihu.web import security

    monkeypatch.setattr(security, "PORT", port)
    r = client.post("/api/jobs/nojob/cancel", headers={"Origin": origin})
    assert (r.status_code != 403) is ok


def test_interrupted_take_upload_leaves_no_file(client, song, monkeypatch):
    """錄音存到一半失敗（磁碟滿、連線中斷）：不留下畫面上看不到的 .wav。"""
    from werkzeug.datastructures import FileStorage

    def save(self, dst, buffer_size=16384):
        Path(dst).write_bytes(b"RIFF")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(FileStorage, "save", save)
    r = client.post(f"/api/songs/{SID}/takes", data={"file": (io.BytesIO(b"RIFF"), "a.wav")}, content_type="multipart/form-data")
    assert r.status_code == 500
    assert list((song / "takes").iterdir()) == []


def test_recording_is_on_disk_before_it_is_listed(client, song, monkeypatch):
    """錄音沒辦法重來：改成正式檔名之前先寫到磁碟，剛錄完就斷電也要在。"""
    import pipeline as P

    real, seen = P._flush_to_disk, []
    monkeypatch.setattr(P, "_flush_to_disk", lambda p: (seen.append((p.read_bytes(), [f.suffix for f in p.parent.iterdir()])), real(p))[1])
    r = client.post(f"/api/songs/{SID}/takes", data={"file": (io.BytesIO(b"RIFF"), "a.wav")}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen[0] == (b"RIFF", [".part"])


def test_take_without_its_info_is_not_left_behind(client, song, monkeypatch):
    """錄音檔存好了、資料（.json）寫不進去：清單只看 .json，留著的 .wav 畫面上看不到。"""
    import pipeline as P

    real = P.atomic_write_text
    def write(p, *a, **k):
        if p.parent.name == "takes":
            raise OSError(28, "No space left on device")
        return real(p, *a, **k)
    monkeypatch.setattr(P, "atomic_write_text", write)
    post = lambda: client.post(f"/api/songs/{SID}/takes", data={"file": (io.BytesIO(b"RIFF"), "a.wav")}, content_type="multipart/form-data")   # noqa: E731
    assert post().status_code == 500
    assert list((song / "takes").iterdir()) == []
    unlink, logged = Path.unlink, []
    monkeypatch.setattr(P, "log_error", lambda where, e: logged.append(e.errno))
    monkeypatch.setattr(Path, "unlink", lambda self, **k: (_ for _ in ()).throw(PermissionError(13, "x")) if self.suffix == ".wav" else unlink(self, **k))
    assert post().status_code == 500 and logged == [28]   # 防毒鎖住、刪不掉：記下來的還是磁碟滿


def test_resent_lyrics_do_not_overwrite_a_newer_save(client, song):
    """重送沒存到的歌詞時帶著剛讀到的內容：別的視窗又存過就回 409，不蓋掉；沒帶的照常存（最後存的為準）。"""
    url, f = f"/api/songs/{SID}/lyrics", song / "lyrics.lrc"
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}}), "utf-8")
    assert client.put(url, json={"lrc": "[00:01.00]甲"}).status_code == 200
    r = client.put(url, json={"lrc": "[00:01.00]乙", "expect": "[00:01.00]舊的"})
    assert r.status_code == 409 and f.read_text("utf-8") == "[00:01.00]甲"
    assert client.put(url, json={"lrc": "[00:01.00]乙", "expect": ""}).status_code == 409   # 剛才讀到的是空的，和沒帶不一樣
    for bad in (1, [1], {}):
        assert client.put(url, json={"lrc": "[00:01.00]乙", "expect": bad}).status_code == 400
    assert client.put(url, json={"lrc": "[00:01.00]乙", "expect": ["[00:01.00]舊的", "[00:01.00]乙"]}).status_code == 409
    assert client.put(url, json={"lrc": "[00:01.00]甲", "expect": ["[00:01.00]舊的", "[00:01.00]甲"]}).status_code == 200   # 上次送的其實存到了
    assert client.put(url, json={"lrc": "[00:01.00]乙", "expect": "[00:01.00]甲"}).status_code == 200
    assert client.put(url, json={"lrc": "[00:01.00]丙"}).status_code == 200 and f.read_text("utf-8") == "[00:01.00]丙"


def test_fixes_made_while_reading_are_not_another_window(client, song):
    """讀歌詞時會順便修正再存回去（日文的「來」改回「来」、拿掉辨識的幻覺句子）：同一個視窗接著存，不能說是別的視窗改的。"""
    url, f = f"/api/songs/{SID}/lyrics", song / "lyrics.lrc"
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}}), "utf-8")
    first = "[00:01.00]未來はここにある"
    assert client.put(url, json={"lrc": first}).status_code == 200
    assert client.get(url).json["lrc"] == f.read_text("utf-8") != first
    assert client.put(url, json={"lrc": first + "よ", "expect": first}).status_code == 200
    assert client.put(url, json={"lrc": "別的", "expect": first}).status_code == 409   # 內容真的不同還是要擋
    raw = "[00:01.00]第一句\n[00:09.00]優優獨播劇場——YoYo Television Series Exclusive"
    (song / "lyrics_auto.lrc").write_text(raw, "utf-8")
    assert client.post(url + "/use", json={"which": "auto"}).json["lrc"] == raw
    assert client.get(url).json["lrc"] == f.read_text("utf-8") != raw
    assert client.put(url, json={"lrc": "[00:01.00]改過", "expect": [raw]}).status_code == 200


@pytest.mark.parametrize("sent", ["[00:01.00]一\r\n[00:02.00]二", "[00:01.00]一\r[00:02.00]二"])
def test_carriage_returns_are_not_another_window(client, song, sent):
    """\\r 寫進檔案再讀回來會多空行，下一次存檔就被當成別的視窗改過。"""
    url = f"/api/songs/{SID}/lyrics"
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}}), "utf-8")
    assert client.put(url, json={"lrc": sent}).status_code == 200
    assert client.get(url).json["lrc"] == "[00:01.00]一\n[00:02.00]二"
    assert client.put(url, json={"lrc": "[00:01.00]改過", "expect": sent}).status_code == 200


def test_lyrics_not_based_on_the_online_copy_leave_it_alone(client, song):
    """換上線上歌詞的同時改的是換掉前那份、選了留著：存成手動編輯，不能蓋掉剛換上的線上歌詞；平常調整線上歌詞還是存回那一份。"""
    url, online = f"/api/songs/{SID}/lyrics", song / "lyrics_online.lrc"
    (song / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {}}), "utf-8")
    online.write_text("[00:01.00]線上", "utf-8")
    use = lambda: client.post(url + "/use", json={"which": "online"})   # noqa: E731
    assert use().status_code == 200
    assert client.put(url, json={"lrc": "[00:02.00]線上", "expect": "[00:01.00]線上"}).status_code == 200
    assert online.read_text("utf-8") == "[00:02.00]線上" and client.get(url).json["source"] == "online"
    assert client.put(url, json={"lrc": "[00:03.00]自己的", "expect": "[00:02.00]線上", "manual": True}).status_code == 200
    got = client.get(url).json
    assert (got["lrc"], got["online"], got["source"]) == ("[00:03.00]自己的", "[00:02.00]線上", "manual")
    assert client.put(url, json={"lrc": "x", "manual": "yes"}).status_code == 400
    assert use().json["lrc"] == "[00:02.00]線上"   # 線上那一份還切得回去


def test_log_error_says_where_a_bug_happened(app_module, monkeypatch, tmp_path):
    """程式錯誤要記到是哪一行；給使用者看的錯誤、連線錯誤只記一行。"""
    import urllib.error

    import pipeline as P

    monkeypatch.setattr(P, "DATA", tmp_path)
    for e in (KeyError("x"), P.UserError("請再試一次"), urllib.error.URLError("斷線")):
        try:
            raise e
        except Exception as err:
            P.log_error("t", err)
    text = (tmp_path / "logs" / "lyrics.log").read_text("utf-8")
    assert text.count("test_errors.py") == 1 and len([ln for ln in text.splitlines() if ln.startswith("20")]) == 3


def test_config_that_cannot_be_read_for_a_moment(app_module, monkeypatch, tmp_path):
    """設定檔暫時被別的程式鎖住：沿用上次讀到的，不要變回預設值。"""
    import pipeline as P

    cfg = tmp_path / "config.json"
    cfg.write_text('{"font": "mine"}', "utf-8")
    monkeypatch.setattr(P, "CONFIG_PATH", cfg)
    assert P.load_config()["font"] == "mine"
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "x")) if self == cfg else real(self, *a, **k))
    assert P.load_config()["font"] == "mine"
    with monkeypatch.context() as m:   # 連檔案在不在都查不到
        m.setattr(Path, "exists", lambda self: (_ for _ in ()).throw(PermissionError(13, "x")))
        assert P.load_config()["font"] == "mine"
    P.save_config({"font": "new", "library_dir": str(tmp_path / "lib")})   # 存過之後：沿用的是剛存的，不是更早讀到的（不然清掉的金鑰會回來）
    assert P.load_config()["font"] == "new"
    for k in ("LIB", "MODELS"):
        monkeypatch.setattr(P, k, getattr(P, k))
    P._apply_storage()   # 搬移剛存好新位置就被鎖住：照樣換過去
    assert tmp_path / "lib" == P.LIB


def test_first_config_read_waits_for_the_lock(app_module, monkeypatch, tmp_path):
    """還沒讀到過就被鎖住：等一下再試，不能拿預設值接著存檔、蓋掉原本的設定。"""
    import pipeline as P

    cfg = tmp_path / "config.json"
    cfg.write_text('{"font": "mine"}', "utf-8")
    monkeypatch.setattr(P, "CONFIG_PATH", cfg)
    real, locked = Path.read_text, [1, 1]

    def read(self, *a, **k):
        if self == cfg and locked:
            locked.pop()
            raise PermissionError(13, "x")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read)
    assert P.load_config()["font"] == "mine"


@pytest.mark.parametrize("when", ["reading", "remembering"])
def test_config_saved_while_it_is_being_read(app_module, monkeypatch, tmp_path, when):
    """讀到舊內容、還沒記下來的時候存了新的，接著檔案被鎖住：沿用的是剛存的。"""
    import threading

    import pipeline as P

    saves: list[threading.Thread] = []

    def save() -> None:
        if not saves:
            saves.append(threading.Thread(target=P.save_config, args=({"font": "new"},)))
            saves[0].start()
            saves[0].join(0.5)

    class Seen(dict):   # 第二次 get 是「中間有沒有存過」的檢查：檢查完、寫進去之前存
        n = 0

        def get(self, *a):
            v = dict.get(self, *a)
            self.n += 1
            if when == "remembering" and self.n == 2:
                save()
            return v
    monkeypatch.setattr(P, "_CONFIG_SEEN", Seen())

    cfg = tmp_path / "config.json"
    cfg.write_text('{"font": "old"}', "utf-8")
    monkeypatch.setattr(P, "CONFIG_PATH", cfg)
    real, reads = Path.read_text, []

    def read(self, *a, **k):
        if self != cfg:
            return real(self, *a, **k)
        reads.append(1)
        if len(reads) > 1:
            raise PermissionError(13, "x")
        text = real(self, *a, **k)
        if when == "reading":
            save()
        return text
    monkeypatch.setattr(Path, "read_text", read)
    P.load_config()
    saves[0].join(10)
    assert P.load_config()["font"] == "new"


def test_locked_setlist_does_not_stop_work_that_only_sorts_by_it(client, monkeypatch):
    """歌單檔暫時讀不到：背景掃描、全部升級只拿它排順序，照樣做。"""
    import pipeline as P
    from leihu.web import background, library

    def locked():
        raise P.UserError("歌單檔暫時讀不到，請再試一次")
    listed = []
    for m in (background, library):
        monkeypatch.setattr(m, "_setlist_read", locked)
    monkeypatch.setattr(library, "require_hq_vocal", lambda: None)
    monkeypatch.setattr(P, "list_songs", lambda: listed.append(1) or [])
    background._lead_fix_scan()
    assert listed == [1]
    assert client.post("/api/upgrade-separation").status_code == 200


def test_setlist_that_cannot_be_read_is_not_overwritten(client, monkeypatch, tmp_path):
    """歌單檔暫時讀不到：這次不記，不能當成空歌單接著存檔，蓋掉這一場。"""
    from leihu.web import live

    f = tmp_path / "setlist.json"
    f.write_text('{"started": 1, "items": [{"t": 1, "title": "舊的"}]}', "utf-8")
    monkeypatch.setattr(live, "SETLIST_PATH", f)
    before, real = f.read_bytes(), Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "x")) if self == f else real(self, *a, **k))
    assert client.post("/api/setlist/add", json={"id": SID, "title": "新的"}).status_code == 400
    assert f.read_bytes() == before


def test_recordings_wait_while_the_installer_is_closing_the_program(client, song, monkeypatch):
    """安裝檔隨時會關掉程式：錄音分兩次寫，不收（畫面會再傳）；歌詞一次寫完，照收，不然改的字會隨視窗不見。"""
    import pipeline as P

    P.update_meta(song, steps={})
    monkeypatch.setitem(P.STORAGE, "installing", True)
    r = _post_take(client)
    assert r.status_code == 400 and r.get_json()["error"].startswith("正在安裝更新")   # 畫面看開頭決定要不要再傳
    assert not (song / "takes").exists() or not any((song / "takes").iterdir())
    assert client.put(f"/api/songs/{SID}/lyrics", json={"lrc": "[00:01.00]a"}).status_code == 200
