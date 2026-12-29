"""C 組的安全與防止資料遺失修正：M4、M5、config／歌單壞檔、O12、O13、O14。"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def installer(tmp_path):
    """installer.py 載入時會在自己的資料夾開 logs/install.log：複製到暫存資料夾再載入，不寫到 repo。"""
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_under_test", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    mod.LOG.close()


def _raise(e):
    raise e


# ---------------------------------------------------------------- M5：usage.json 壞掉不能被覆寫


@pytest.fixture
def usage(app_module):
    import claude_api as C

    yield C
    for f in [C.USAGE_PATH, *C.USAGE_PATH.parent.glob("usage.json.*.bad")]:
        f.unlink(missing_ok=True)


class _Usage:
    input_tokens, output_tokens = 10, 20


def test_m5_corrupt_usage_is_kept(usage):
    usage.USAGE_PATH.write_text("{壞掉", "utf-8")
    assert usage.summary()["total"]["calls"] == 0  # summary 唯讀：和原本一樣當成沒有紀錄
    assert usage.USAGE_PATH.read_text("utf-8") == "{壞掉"
    usage.record("claude-x", _Usage(), "test", "")
    bad = list(usage.USAGE_PATH.parent.glob("usage.json.*.bad"))
    assert len(bad) == 1 and bad[0].read_text("utf-8") == "{壞掉"
    assert len(json.loads(usage.USAGE_PATH.read_text("utf-8"))["calls"]) == 1


def test_m5_wrong_shape_is_kept(usage):
    usage.USAGE_PATH.write_text('{"calls": 3}', "utf-8")
    usage.record("claude-x", _Usage(), "test", "")
    assert [b.read_text("utf-8") for b in usage.USAGE_PATH.parent.glob("usage.json.*.bad")] == ['{"calls": 3}']


def test_m5_rename_failure_keeps_file_and_reply(usage, monkeypatch):
    usage.USAGE_PATH.write_text("{壞掉", "utf-8")
    real = Path.replace
    monkeypatch.setattr(Path, "replace", lambda self, t: _raise(PermissionError("被鎖住")) if self == usage.USAGE_PATH
                        else real(self, t))
    entry = usage.record("claude-x", _Usage(), "test", "")
    assert entry["input_tokens"] == 10  # 回覆照常交給呼叫端
    monkeypatch.undo()
    assert usage.USAGE_PATH.read_text("utf-8") == "{壞掉"


def test_m5_unreadable_usage_is_not_overwritten(usage, monkeypatch):
    usage.USAGE_PATH.write_text('{"calls": [{"time": 1}]}', "utf-8")

    def locked():
        raise PermissionError("檔案正被使用")

    monkeypatch.setattr(usage, "_load", locked)
    entry = usage.record("claude-x", _Usage(), "test", "")
    assert entry["input_tokens"] == 10  # 回覆照常交給呼叫端
    assert usage.USAGE_PATH.read_text("utf-8") == '{"calls": [{"time": 1}]}'


# ---------------------------------------------------------------- config.json、setlist.json 壞掉不能被覆寫


@pytest.fixture
def config(app_module):
    import pipeline as P

    yield P
    for f in [P.CONFIG_PATH, *P.CONFIG_PATH.parent.glob("config.json.*.bad")]:
        f.unlink(missing_ok=True)


def test_corrupt_config_is_kept(config):
    P = config
    P.CONFIG_PATH.write_text('{"anthropic_key": "sk-x", 壞', "utf-8")
    cfg = P.load_config()  # 壞掉時讀起來是預設值（和上游相同）
    cfg["font"] = "kai"
    P.save_config(cfg)
    bad = [b.read_text("utf-8") for b in P.CONFIG_PATH.parent.glob("config.json.*.bad")]
    assert bad == ['{"anthropic_key": "sk-x", 壞']
    assert json.loads(P.CONFIG_PATH.read_text("utf-8"))["font"] == "kai"


def test_corrupt_config_is_not_logged(config):
    P = config
    log = P.DATA / "logs" / "lyrics.log"
    P.CONFIG_PATH.write_text('{"anthropic_key": "sk-secret-123", 壞', "utf-8")
    P.save_config({"a": 1})
    assert "sk-secret-123" not in (log.read_text("utf-8") if log.exists() else "")  # log 不能有壞檔內容（金鑰）


def test_non_utf8_config_is_kept(config):
    P = config
    P.CONFIG_PATH.write_bytes(b'{"a": "\xff\xfe"}')  # 不是有效的 UTF-8：也算內容壞掉
    P.save_config({"a": 1})
    assert [b.read_bytes() for b in P.CONFIG_PATH.parent.glob("config.json.*.bad")] == [b'{"a": "\xff\xfe"}']
    assert json.loads(P.CONFIG_PATH.read_text("utf-8")) == {"a": 1}


def test_unreadable_config_is_not_overwritten(config, monkeypatch):
    P = config
    P.CONFIG_PATH.write_text('{"a": 1}', "utf-8")
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: _raise(PermissionError("被鎖住"))
                        if self == P.CONFIG_PATH else real(self))
    with pytest.raises(P.UserError):
        P.save_config({"a": 2})
    monkeypatch.undo()
    assert P.CONFIG_PATH.read_text("utf-8") == '{"a": 1}'


def test_corrupt_setlist_is_kept(app_module):
    p = app_module.SETLIST_PATH
    p.write_text("[壞掉", "utf-8")
    try:
        assert app_module.app.test_client().post("/api/setlist/clear").status_code == 200
        assert [b.read_text("utf-8") for b in p.parent.glob("setlist.json.*.bad")] == ["[壞掉"]
        assert json.loads(p.read_text("utf-8")) == {"started": None, "items": []}
    finally:
        for f in [p, *p.parent.glob("setlist.json.*.bad")]:
            f.unlink(missing_ok=True)


@pytest.fixture
def categories(app_module, monkeypatch, tmp_path):
    """自己的歌曲庫：一首「日文」的歌。回傳 categories.json。"""
    import pipeline as P

    monkeypatch.setattr(P, "LIB", tmp_path / "library")
    monkeypatch.setattr(P, "_SONG_CACHE", {})
    d = P.LIB / "catsong01"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": d.name, "title": "t", "steps": {}, "category": "日文"}), "utf-8")
    return P._cats_path()


def test_corrupt_categories_are_kept(app_module, categories):
    """壞掉時讀起來是空清單：新增一個分類就把原本的全部蓋掉。"""
    categories.write_text('["日文", "中文", 壞', "utf-8")
    r = app_module.app.test_client().post("/api/categories", json={"action": "add", "name": "英文"})
    assert r.get_json() == ["英文"]
    assert [b.read_text("utf-8") for b in categories.parent.glob("categories.json.*.bad")] == ['["日文", "中文", 壞']
    assert json.loads(categories.read_text("utf-8")) == ["英文"]


def _make_unreadable(monkeypatch, path, times=99):
    """檔案在，但被別的程式鎖住讀不到。times：前幾次讀不到。"""
    left = [times]

    def locked(self):
        if self == path and left[0]:
            left[0] -= 1
            raise PermissionError("被鎖住")

    for name in ("read_bytes", "read_text"):
        real = getattr(Path, name)
        monkeypatch.setattr(Path, name, lambda self, *a, _real=real, **k: locked(self) or _real(self, *a, **k))


def _song_category(categories):
    return json.loads((categories.parent / "catsong01" / "meta.json").read_text("utf-8"))["category"]


EDITS = [{"action": "add", "name": "英文"}, {"action": "rename", "name": "日文", "new": "英文"}, {"action": "delete", "name": "日文"}]


@pytest.mark.parametrize("times", [99, 1])   # 1：剛好第一次讀的時候被鎖住，存檔時又讀得到
@pytest.mark.parametrize("edit", EDITS, ids=lambda e: e["action"])
def test_unreadable_categories_change_nothing(app_module, categories, monkeypatch, edit, times):
    categories.write_text('["日文", "中文"]', "utf-8")
    with monkeypatch.context() as m:
        _make_unreadable(m, categories, times)
        r = app_module.app.test_client().post("/api/categories", json=edit)
    assert r.status_code == 400 and "categories.json" in r.get_json()["error"]
    assert categories.read_text("utf-8") == '["日文", "中文"]'
    assert _song_category(categories) == "日文"


@pytest.mark.parametrize("edit", EDITS[1:], ids=lambda e: e["action"])
def test_songs_keep_their_category_when_the_list_cannot_be_saved(app_module, categories, monkeypatch, edit):
    import pipeline as P

    categories.write_text('["日文", "中文"]', "utf-8")
    monkeypatch.setattr(P, "save_categories", lambda cats: _raise(P.UserError("存不了")))
    assert app_module.app.test_client().post("/api/categories", json=edit).status_code == 400
    assert _song_category(categories) == "日文"


@pytest.fixture
def batch(app_module, categories, config, monkeypatch):
    """匯入一首有分類的歌：回傳（送出匯入，已排下載的歌曲編號）。"""
    from leihu.web import library

    config.save_config(dict(config.load_config(), yt_enabled=True))   # 沒開 YouTube 下載時一律 400，測不到東西
    sent = []
    monkeypatch.setattr(library, "yt_submit", lambda sid, url: sent.append(sid))
    items = [{"url": "https://www.youtube.com/watch?v=abcdefghijk", "sheet": {"song": "a", "category": "英文"}}]
    return lambda: app_module.app.test_client().post("/api/youtube/batch", json={"items": items}), sent


def test_batch_import_stops_before_adding_when_categories_are_unreadable(categories, batch, monkeypatch):
    post, sent = batch
    categories.write_text('["日文"]', "utf-8")
    with monkeypatch.context() as m:
        _make_unreadable(m, categories)
        r = post()
    assert r.status_code == 400 and "categories.json" in r.get_json()["error"]
    assert not sent and [d.name for d in categories.parent.iterdir() if d.is_dir()] == ["catsong01"]


def test_batch_import_still_downloads_when_the_category_list_cannot_be_saved(categories, batch, monkeypatch):
    """建好歌曲才報錯：歌曲停在「排隊下載」但沒有工作，重新匯入又會被當成已經在排而跳過。"""
    import pipeline as P

    post, sent = batch
    monkeypatch.setattr(P, "save_categories", lambda cats: _raise(P.UserError("存不了")))
    assert post().get_json()["added"] == 1
    assert len(sent) == 1 and P.read_meta(P.song_dir(sent[0]))["category"] == "英文"


@pytest.fixture
def ui_prefs(app_module, monkeypatch, tmp_path):
    from leihu.web import system

    monkeypatch.setattr(system, "UI_PREFS", tmp_path / "ui_prefs.json")
    return system.UI_PREFS


def test_corrupt_ui_prefs_are_kept(app_module, ui_prefs):
    """壞掉時讀起來是空的：拖一下音量就把待唱清單、直播歌詞樣式蓋掉。"""
    raw = '{"liveQueue": ["e2esong01"], 壞'
    ui_prefs.write_text(raw, "utf-8")
    client = app_module.app.test_client()
    assert client.get("/api/ui-prefs").get_json() == {}
    for v in (0.5, 0.6):   # 第二次存的時候檔案已經是好的：只留一份壞檔
        assert client.post("/api/ui-prefs", json={"masterVol": v}).status_code == 200
    assert [b.read_text("utf-8") for b in ui_prefs.parent.glob("ui_prefs.json.*.bad")] == [raw]
    assert json.loads(ui_prefs.read_text("utf-8")) == {"masterVol": 0.6}


def test_unreadable_ui_prefs_are_an_error(app_module, ui_prefs, monkeypatch):
    """讀不到不能當成空的：前端讀出待唱清單、改完整份存回，會把清單清掉。"""
    ui_prefs.write_text('{"liveQueue": ["e2esong01"]}', "utf-8")
    client = app_module.app.test_client()
    with monkeypatch.context() as m:
        _make_unreadable(m, ui_prefs)
        for r in (client.get("/api/ui-prefs"), client.post("/api/ui-prefs", json={"masterVol": 0.5})):
            assert r.status_code == 400 and "ui_prefs.json" in r.get_json()["error"]
    assert ui_prefs.read_text("utf-8") == '{"liveQueue": ["e2esong01"]}'


def test_reading_ui_prefs_waits_for_the_save(app_module, ui_prefs):
    """別的視窗正在存檔時讀，Windows 會回 PermissionError：實測約 1% 讀到空的。"""
    import threading

    import pipeline as P

    ui_prefs.write_text('{"masterVol": 0.5}', "utf-8")
    got = []
    t = threading.Thread(target=lambda: got.append(app_module.app.test_client().get("/api/ui-prefs").get_json()))
    with P.CONFIG_LOCK:
        t.start()
        t.join(0.5)
        assert not got
    t.join(10)
    assert got == [{"masterVol": 0.5}]


# ---------------------------------------------------------------- M4：匯出檔名不能被截斷


def test_m4_out_path_keeps_dots(app_module):
    import share as SH

    base = Path("x") / "S.H.E 中國話_我的演唱_20261121-1200"
    assert SH.out_path(base, ".mp3").name == "S.H.E 中國話_我的演唱_20261121-1200.mp3"
    assert SH.out_path(base, "_成績卡.png").name == "S.H.E 中國話_我的演唱_20261121-1200_成績卡.png"
    assert base.with_suffix(".mp3").name == "S.H.mp3"  # 原本的寫法：S.H.E 的每首歌、每次錄音都撞名、互相覆寫


def test_m4_take_export_numbering_keeps_dots(app_module, monkeypatch):
    """2.3.3 的「同一次錄音匯出過就加編號」和 M4 一起：檢查和產生檔名都不能被歌名裡的「.」截斷。"""
    import json as _json
    import shutil

    import pipeline as P
    import share as SH

    sid, tid = "m4export01", "20261121-1200"
    d = P.LIB / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(_json.dumps({"id": sid, "title": "S.H.E 中國話"}), "utf-8")
    from leihu.web import takes

    monkeypatch.setattr(SH, "load_take", lambda d, tid: {})
    monkeypatch.setattr(takes, "_need_variant", lambda d, sid, tid: None)  # 只看檔名，不產生 KEY 版本
    folder = P.downloads_dir() / P.APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    c = app_module.app.test_client()
    try:
        first = c.post(f"/api/songs/{sid}/takes/{tid}/export", json={"formats": ["png", "mp3"]}).get_json()["files"]
        assert [Path(f).name for f in first] == [f"S.H.E 中國話_我的演唱_{tid}_成績卡.png", f"S.H.E 中國話_我的演唱_{tid}.mp3"]
        Path(first[1]).write_bytes(b"x")  # 上一次匯出的 mp3 還在：這次要加編號，不覆蓋
        again = c.post(f"/api/songs/{sid}/takes/{tid}/export", json={"formats": ["png", "mp3"]}).get_json()["files"]
        assert [Path(f).name for f in again] == [
            f"S.H.E 中國話_我的演唱_{tid} (2)_成績卡.png",
            f"S.H.E 中國話_我的演唱_{tid} (2).mp3",
        ]
    finally:
        shutil.rmtree(d, ignore_errors=True)
        for f in folder.glob("S.H.E 中國話_*"):
            f.unlink()


# ---------------------------------------------------------------- O12：模型設定檔釘版本、核對檢查碼


def test_o12_model_configs_are_pinned_and_checked(app_module):
    import pipeline as P

    for name, (size, sha, urls) in {**P.MODEL_DATA, P._HQ_YAML: P.MODEL_FILES[P._HQ_YAML]}.items():
        assert size and len(sha or "") == 64, f"{name} 沒有大小或檢查碼"
        assert not any("/main/" in u or "@main/" in u for u in urls), f"{name} 抓的是會變動的 main 分支"


def test_o12_fetch_file_rejects_wrong_checksum(tmp_path, monkeypatch, app_module):
    import pipeline as P

    monkeypatch.setattr(P, "_open", lambda url, *a: io.BytesIO(b"tampered"))
    with pytest.raises(IOError):
        P.fetch_file(["http://x/a.json"], tmp_path / "a.json", 8, "0" * 64)
    assert not (tmp_path / "a.json").exists()
    P.fetch_file(["http://x/a.json"], tmp_path / "a.json", 8, hashlib.sha256(b"tampered").hexdigest())
    assert (tmp_path / "a.json").read_bytes() == b"tampered"


def test_o12_model_data_download_passes_checksum(tmp_path, monkeypatch, app_module):
    import pipeline as P

    calls = {}
    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "fetch_file", lambda urls, p, size=None, sha256=None: calls.update({p.name: (size, sha256)}))
    P.ensure_model_data()
    assert calls == {name: (size, sha) for name, (size, sha, _) in P.MODEL_DATA.items()}


def test_o12_existing_model_data_is_verified(tmp_path, monkeypatch, app_module):
    import pipeline as P

    def sha(b):
        return hashlib.sha256(b).hexdigest()

    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "MODEL_DATA", {"ok.json": (2, sha(b"{}"), ["u"]), "old.json": (2, sha(b"[]"), ["u"])})
    (tmp_path / "uvr").mkdir()
    (tmp_path / "uvr" / "ok.json").write_bytes(b"{}")
    (tmp_path / "uvr" / "old.json").write_bytes(b"{}")  # 能解析，但不是釘住的內容（例如舊版從 main 抓的）
    calls = []
    monkeypatch.setattr(P, "fetch_file", lambda urls, p, size=None, sha256=None: calls.append((p.name, p.exists())))
    P.ensure_model_data()
    assert calls == [("old.json", False)]  # 只重抓不符的那個，抓之前先刪掉

    monkeypatch.setattr(P, "fetch_file", lambda *a, **k: _raise(OSError("檢查碼不符")))
    with pytest.raises(P.UserError):  # 下載失敗就停止，不交給 audio-separator 從 main 下載
        P.ensure_model_data()


def test_o12_small_config_file_is_checked_by_sha(tmp_path, monkeypatch, app_module):
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    (tmp_path / "uvr").mkdir()
    body = b"model: a\n"
    files = {"c.yaml": (len(body), hashlib.sha256(body).hexdigest(), ["u"])}
    (tmp_path / "uvr" / "c.yaml").write_bytes(body)
    assert P._files_ready(files)
    (tmp_path / "uvr" / "c.yaml").write_bytes(b"model: b\n")  # 同樣大小、內容不同
    assert not P._files_ready(files)
    assert (tmp_path / "uvr" / "c.yaml").exists()  # 唯讀：狀態輪詢會呼叫，不刪檔

    # 重抓在 ensure_model（模型鎖裡）：大小對但內容不符的先刪掉，fetch_file 才不會因為大小相同就略過
    monkeypatch.setattr(P, "MODEL_FILES", files)
    monkeypatch.setattr(P, "ensure_model_data", lambda: None)
    calls = []
    monkeypatch.setattr(P, "fetch_file", lambda urls, p, size, sha, progress=None: calls.append(p.exists()))
    P.ensure_model("c.yaml")
    assert calls == [False]
    (tmp_path / "uvr" / "c.yaml").write_bytes(body)
    P.ensure_model("c.yaml")
    assert calls == [False]  # 內容相符就不重抓


# ---------------------------------------------------------------- O13：PyTorch 套件沒有檢查碼就不直接下載


def test_o13_wheel_without_checksum_is_refused(installer, monkeypatch):
    import urllib.request

    inst = installer

    def page(sha: str):
        def urlopen(req, timeout=None):
            name = req.full_url.rstrip("/").split("/")[-1]
            fname = f"{name}-{inst.TORCH[name]}%2Bcpu-cp311-cp311-win_amd64.whl"
            return io.BytesIO(f'<a href="{fname}{sha}">x</a>'.encode())

        return urlopen

    monkeypatch.setattr(urllib.request, "urlopen", page(""))
    with pytest.raises(RuntimeError, match="沒有檢查碼"):
        inst._wheel_links("cpu")
    monkeypatch.setattr(urllib.request, "urlopen", page("#sha256=" + "a" * 64))
    assert [sha for _, _, sha in inst._wheel_links("cpu")] == ["a" * 64] * len(inst.TORCH)


def test_o13_install_torch_needs_checksums(installer, monkeypatch):
    inst = installer
    calls = []
    monkeypatch.setattr(inst, "installed_versions", lambda: {})
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    monkeypatch.setattr(inst.time, "sleep", lambda s: None)
    # 清單沒有檢查碼（不重試）、或清單一直抓不到（重試 3 次）：停止，不改走 pip
    # （pip 預設遇到沒有檢查碼的連結也會安裝）
    for err, tries in ((inst.NoChecksum("清單裡的 torch 沒有檢查碼"), 1), (OSError("連不上"), 3)):
        n = []
        monkeypatch.setattr(inst, "_wheel_links", lambda tag, err=err, n=n: n.append(1) or _raise(err))
        assert inst.install_torch("cpu") is False
        assert len(n) == tries
    assert calls == []
    # 清單有檢查碼、但直接下載失敗：改走 pip，帶同樣的檢查碼加 --require-hashes
    links = [(f"https://x/{k}.whl", f"{k}-{v}.whl", c * 64) for (k, v), c in zip(inst.TORCH.items(), "abc", strict=True)]
    monkeypatch.setattr(inst, "_wheel_links", lambda tag: links)
    monkeypatch.setattr(inst, "download", lambda *a, **k: _raise(OSError("下載中斷")))
    assert inst.install_torch("cpu") is True
    args = calls[0]
    assert "--require-hashes" in args
    req = Path(args[args.index("-r") + 1]).read_text("utf-8").splitlines()
    assert req == [f"{k}=={v}+cpu --hash=sha256:{c * 64}" for (k, v), c in zip(inst.TORCH.items(), "abc", strict=True)]


def test_o13_wheel_links_retry_recovers(installer, monkeypatch):
    inst = installer
    monkeypatch.setattr(inst.time, "sleep", lambda s: None)
    n = []
    links = [("https://x/torch.whl", "torch.whl", "a" * 64)]
    monkeypatch.setattr(inst, "_wheel_links", lambda tag: n.append(1) or (links if len(n) == 3 else _raise(OSError("暫時連不上"))))
    assert inst._verified_links("cpu") == links  # 前兩次失敗、第三次成功
    assert len(n) == 3


def test_files_ready_when_file_disappears(tmp_path, monkeypatch, app_module):
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    (tmp_path / "uvr").mkdir()
    (tmp_path / "uvr" / "c.yaml").write_bytes(b"x")
    real = Path.stat

    def stat(self, *a, **k):  # 存在檢查之後、讀大小時剛好被 ensure_model 刪掉
        if self.name == "c.yaml":
            raise FileNotFoundError(self)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "stat", stat)
    assert P._files_ready({"c.yaml": (1, None, ["u"])}) is False  # 當成還沒好，/api/status 不會 500


# ---------------------------------------------------------------- O14：install.ps1 核對 Python 安裝檔


def test_o14_install_ps1_checks_python_zip():
    ps1 = (ROOT / "setup" / "install.ps1").read_text("utf-8-sig")
    assert "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b" in ps1
    assert ps1.count("Get-Python $tmp") == 2  # 第一次下載和壓縮檔損壞重下，兩處都要核對
    assert 'Get-File "https://www.python.org' not in ps1
    assert "Get-FileHash -Path" not in ps1  # 暫存路徑含 [ ] 時會被當成萬用字元，要用 -LiteralPath


def test_o14_install_ps1_checks_get_pip():
    ps1 = (ROOT / "setup" / "install.ps1").read_text("utf-8-sig")
    assert "pypa/get-pip/c7135ee10cd1b1fcb8fbf63d5d0004885cba7aa4/public/get-pip.py" in ps1
    assert "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98" in ps1
    assert "Get-GetPip $gp" in ps1
    assert "bootstrap.pypa.io" not in ps1  # 會變動的網址、下載完直接執行


@pytest.mark.skipif(shutil.which("powershell") is None, reason="要 Windows PowerShell")
@pytest.mark.parametrize("fn, url, sha", [("Get-Python", "PyZipUrl", "PyZipSha"), ("Get-GetPip", "GetPipUrl", "GetPipSha")])
def test_o14_install_ps1_download_flow(tmp_path, fn, url, sha):
    """實際執行 install.ps1 裡的下載函式（Get-File 換成寫固定內容的假函式，不連網）：
    檢查碼相符才回來、兩次不符就停止並刪掉檔案；路徑含 [ ] 也能核對。"""
    body = (ROOT / "setup" / "install.ps1").read_text("utf-8-sig")
    func = re.search(r"^function " + fn + r"\(\$out\) \{.*?^\}$", body, re.S | re.M).group(0)
    good = b"print('ok')\n"
    dest = tmp_path / "a[1]"
    dest.mkdir()
    driver = tmp_path / "driver.ps1"
    driver.write_text("\n".join([
        '$ErrorActionPreference = "Stop"',
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8",  # 例外訊息是中文：CI 的地區編碼不是 UTF-8
        f'${url} = "https://example.invalid/x"',
        f'${sha} = "{hashlib.sha256(good).hexdigest()}"',
        "$script:n = 0",
        "function Say($m) {}",
        "function Get-File($u, $out) { $script:n++; [IO.File]::WriteAllBytes($out, [Convert]::FromBase64String($env:PAYLOAD)) }",
        func,
        '$out = Join-Path $env:DEST "file.bin"',
        f'try {{ {fn} $out; "ok $script:n $(Test-Path -LiteralPath $out)" }} '
        f'catch {{ "fail $script:n $(Test-Path -LiteralPath $out) | $($_.Exception.Message)" }}',
    ]), "utf-8-sig")

    def run(payload: bytes) -> str:
        # 不帶 PSModulePath：在 PowerShell 7 裡跑 pytest 時（GitHub Actions 的預設），它指向 7 的模組，
        # Windows PowerShell 5.1 會載到不相容的 Microsoft.PowerShell.Utility，Get-FileHash 就失敗
        env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        env.update(PAYLOAD=base64.b64encode(payload).decode(), DEST=str(dest))
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=env)
        return r.stdout.strip().splitlines()[-1] + (f" ｜stderr：{r.stderr.strip()[-300:]}" if r.stderr.strip() else "")

    assert run(good) == "ok 1 True"
    got = run(b"tampered")
    assert got.startswith("fail 2 False | "), got  # 重下一次，還是不符就停止，檔案刪掉（不會被執行）


def test_batch_import_is_refused_after_switching_library(batch, app_module, monkeypatch):
    """「更新資訊」記的是歌曲編號：查完後換到另一個歌曲庫（例如備份），不能改到那邊同編號的歌。"""
    import pipeline as P
    from leihu.web import library

    changed = []
    monkeypatch.setattr(library, "apply_sheet", lambda sid, *a: changed.append(sid))
    monkeypatch.setattr(library, "prerender_key", lambda sid: None)
    monkeypatch.setattr(P, "resolve_lines", lambda *a: [])
    client = app_module.app.test_client()
    gen = client.post("/api/youtube/resolve", json={"lines": ["x"]}).get_json()["gen"]
    body = {"items": [{"url": "https://www.youtube.com/watch?v=abcdefghijk", "update": "samesongid", "sheet": {"song": "a"}}], "gen": gen}
    assert client.post("/api/youtube/batch", json=body).get_json()["updated"] == 1
    monkeypatch.setitem(P.STORAGE, "adopt_gen", gen + 1)
    r = client.post("/api/youtube/batch", json=body)
    assert r.status_code == 400 and "換過歌曲庫或重新開啟過程式" in r.get_json()["error"]
    assert changed == ["samesongid"]


def test_library_number_is_not_reused_after_a_restart():
    """接用一次加 1、從 0 開始的話，重開後會和重開前畫面上記的一樣，擋不住另一個歌曲庫的清單。"""
    import subprocess
    import sys

    import pipeline as P

    # 兩次啟動的時間一樣（電腦校時往回調）也不能一樣，接用過幾次之後也不能碰到
    code = "import time; time.time = lambda: 1e9; import pipeline as P; print('gen', P.library_gen())"
    a, b = (int(subprocess.run([sys.executable, "-c", code], cwd=P.ROOT, capture_output=True, text=True).stdout.split("gen ")[-1]) for _ in range(2))
    assert abs(a - b) > 1000 and max(a, b) < 2 ** 53 - 1000   # 畫面用 JavaScript 的數字送回來
