"""fork 的版號（上游版本＋第 4 段序號）與程式內更新：只查 fork 的 release、只接受 fork 的安裝檔。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORK = "https://github.com/lydek/Leihu-singsing"
VERSION = (ROOT / "VERSION").read_text("utf-8").strip()   # 發版只改這裡和下面測試列出的地方；測試不寫死版號
_M = re.fullmatch(r"(\d+\.\d+\.\d+)\.(\d+)", VERSION)
NEXT = f"{_M[1]}.{int(_M[2]) + 1}" if _M else "99.0.0.1"   # 比目前新的 fork 版號；格式錯（例如同步上游忘了加序號）由 test_version_is_fork_version 報


def test_version_is_fork_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", VERSION)   # 上游版本＋第 4 段 fork 序號（VIProductVersion 也只接受 4 段）


def _front_src():
    """新前端的原始碼（frontend/src），說明頁（help/）不算：那邊另外逐行查。"""
    src = ROOT / "frontend" / "src"
    return [p for p in src.rglob("*") if p.suffix in (".ts", ".vue") and p.relative_to(src).parts[0] != "help"]


def test_version_matches_everywhere(app_module):
    """review-refactor-dimensions.md A5、T13：發版要手動改好幾處，漏改任何一處都要失敗。"""
    import pipeline as P

    assert app_module.VERSION == VERSION
    assert f"LeihuLiantai/{VERSION} (+{FORK})" == P.USER_AGENT
    nsi = (ROOT / "installer" / "leihu.nsi").read_text("utf-8")
    assert f'!define VERSION "{VERSION}"' in nsi and 'VIProductVersion "${VERSION}"' in nsi
    # 主畫面左上角：/api/status 回來前顯示 jobs.ts 的預設版號；前端原始碼（說明頁另外查）裡每個 4 段版號都要是目前版本
    text = "\n".join(p.read_text("utf-8") for p in _front_src())
    found = [v for v in re.findall(r"(?<![\d.])\d+(?:\.\d+){3}(?!\.?\d)", text) if v != "127.0.0.1"]
    assert f'version: "{VERSION}"' in (ROOT / "frontend" / "src" / "lib" / "jobs.ts").read_text("utf-8")
    assert found and set(found) == {VERSION}, found
    # 說明頁（frontend/src/help）的標題、安裝檔檔名、頁尾從 VERSION 讀：不能寫死 4 段版號
    help_dir = ROOT / "frontend" / "src" / "help"
    page = (help_dir / "HelpPage.vue").read_text("utf-8")
    assert not re.findall(r"(?<![\d.])\d+(?:\.\d+){3}(?!\.?\d)", page)
    render = (help_dir / "render.ts").read_text("utf-8")
    assert page.count("{{ VERSION }}") >= 4 and "VERSION?raw" in render
    assert re.search(r"<title>[^<]*\$\{VERSION_RAW\.trim\(\)\}[^<]*</title>", render)
    assert not [v for v in re.findall(r"(?<![\d.])\d+(?:\.\d+){3}(?!\.?\d)", render) if v != "127.0.0.1"]
    # 建置出來 commit 的說明頁：標題、安裝檔檔名、頁尾的 4 段版號都要是目前版本（改版號後沒重新建置）
    text = (ROOT / "static" / "help.html").read_text("utf-8")
    found = [v for v in re.findall(r"(?<![\d.])\d+(?:\.\d+){3}(?!\.?\d)", text) if v != "127.0.0.1"]
    assert len(found) >= 5 and set(found) == {VERSION}, found
    # 更新紀錄只寫上游的 3 段版號：最上面那一節要是目前的上游版本（同步上游時漏併更新紀錄）
    log = re.search(r"<h3>(\d+\.\d+\.\d+)</h3>", (help_dir / "Changelog.vue").read_text("utf-8"))
    assert log and log[1] == VERSION.rsplit(".", 1)[0]


def test_titles_say_fork(app_module):
    """標題寫「雷虎練唱台 Fork <版號>」，和原版同時開著也分得出來；同步上游時被換回原版的寫法要抓到。"""
    import desktop

    assert desktop.app_title() == f"雷虎練唱台 Fork {VERSION}"
    files = [ROOT / p for p in ("app.py", "desktop.py", "installer.py", "setup/install.ps1", "static/overlay.html",
                                "static/help.html", "frontend/index.html", "frontend/src/App.vue", "frontend/src/lib/jobs.ts",
                                "frontend/src/help/render.ts", "frontend/src/help/HelpPage.vue")]
    # 名稱後面直接接版號（變數或數字）的，和視窗、頁面標題
    bare = (r"(?:雷虎練唱台|APP_NAME\}) (?:\$?\{+ ?(?:st\.)?(?i:version)|\d+\.)|雷虎練唱台 ?<(?:small|span class=\"ver\")"
            r"|<title>[^<]*雷虎練唱台(?! Fork)|WindowTitle = \"雷虎練唱台(?! Fork)")
    assert [(p.name, m) for p in files for m in re.findall(bare, p.read_text("utf-8-sig"))] == []


def test_repo_urls_point_to_fork(app_module):
    """A5：repo 網址散在好幾個檔案，同步上游時被換回 LeihuTW 的話，更新、外部連結會指到上游。"""
    from leihu.web import common
    from leihu.web import update as U

    assert f"{FORK}/releases/latest" == common.RELEASES_URL and f"{FORK}/releases/download/" == U.ASSET_PREFIX
    code = [*ROOT.glob("*.py"), *(ROOT / "leihu").rglob("*.py"), *_front_src(),
            *(p for p in (ROOT / "static").glob("*.html") if p.name != "help.html")]
    # 原作來源只寫在授權相關的地方：LICENSE.md、installer/license.txt、說明頁的授權段落、release 說明。
    # 比對 repo 名稱而不是 github.com/LeihuTW：api.github.com/repos/LeihuTW/… 也要擋（desktop.py 的 APP_ID 不含 repo 名稱）
    assert [p.relative_to(ROOT).as_posix() for p in code if "LeihuTW/Leihu-singsing" in p.read_text("utf-8")] == []
    # 說明頁逐行查原始檔（建置出來的 static/help.html 整個內文在同一行）
    help_lines = [ln for p in (ROOT / "frontend" / "src" / "help").glob("*.vue") for ln in p.read_text("utf-8").splitlines()]
    assert [ln for ln in help_lines if "LeihuTW/Leihu-singsing" in ln
            and ("註明來源" not in ln or "LeihuTW/Leihu-singsing/" in ln)] == []   # 只有授權段落，而且只連 repo 首頁
    built = (ROOT / "static" / "help.html").read_text("utf-8")
    assert built.count("LeihuTW/Leihu-singsing") == sum(ln.count("LeihuTW/Leihu-singsing") for ln in help_lines)


def test_readme_says_fork_and_links_the_original():
    """授權條款的附加許可：分享修改版要註明來源（作者＋原作網址），也不能讓人以為這是原版。"""
    text = (ROOT / "README.md").read_text("utf-8")
    head, tail = text.split("## 安裝", 1)[0], text.split("## 授權", 1)[1]
    assert head.startswith("# 雷虎練唱台 Fork") and "不是原版" in head
    for part in (head, tail):
        assert "https://github.com/LeihuTW/Leihu-singsing" in part and "雷虎肯茲" in part
    assert "本專案網址" not in tail   # 在這個 repo 裡會變成指 fork


def test_ver_compares_four_parts(app_module):
    v = app_module._ver
    assert v("v2.3.2.2") > v("2.3.2.1") > v("2.3.2")  # 只看 3 段的話 fork 的新版會被當成一樣
    assert v("v2.4.0") > v("2.3.2.1")


@pytest.fixture
def update(app_module, monkeypatch):
    import pipeline as P
    from leihu.web import update as U

    calls = []
    monkeypatch.setattr(U.time, "sleep", lambda s: None)   # A11：替換更新檢查自己用的 time，不靠 app.py 多 import 一次

    def release(tag, url):
        def http_json(u, headers):
            calls.append(u)
            return {"tag_name": tag, "assets": [{"name": f"LeihuLiantai-{tag[1:]}-Setup.exe", "browser_download_url": url,
                                                  "size": 1, "digest": "sha256:" + "a" * 64}]}
        monkeypatch.setattr(P, "_http_json", http_json)

    old = dict(app_module.UPDATE), dict(app_module._UPDATE_ASSET)
    yield app_module, release, calls
    app_module.UPDATE.clear()
    app_module.UPDATE.update(old[0])
    app_module._UPDATE_ASSET.clear()
    app_module._UPDATE_ASSET.update(old[1])


def test_update_checks_fork_releases(update, monkeypatch):
    from leihu.web import update as U

    app, release, calls = update
    monkeypatch.setattr(U, "_installed_copy", lambda: False)
    release(f"v{NEXT}", f"{FORK}/releases/download/v{NEXT}/LeihuLiantai-{NEXT}-Setup.exe")
    app.check_update()
    assert calls == ["https://api.github.com/repos/lydek/Leihu-singsing/releases/latest"]
    assert app.UPDATE["latest"] == NEXT
    assert app._UPDATE_ASSET["url"].startswith(FORK + "/releases/download/")
    assert app.UPDATE["url"] == f"{FORK}/releases/latest"
    assert app.UPDATE["can_install"] is False  # 原始碼資料夾、測試版：不是安裝檔裝的，不能一鍵更新（會用 /D 蓋掉這個資料夾）


def test_update_can_install_only_for_installed_copy(update, monkeypatch):
    from leihu.web import update as U

    app, release, _ = update
    monkeypatch.setattr(U, "_installed_copy", lambda: True)   # check_update 用的是 update 模組裡的名稱
    release("v99.0.0", f"{FORK}/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe")
    app.check_update()
    assert app.UPDATE["can_install"] is True


def test_update_ignores_same_version_and_upstream_assets(update, monkeypatch):
    from leihu.web import update as U

    app, release, _ = update
    monkeypatch.setattr(U, "_installed_copy", lambda: True)   # 安裝檔裝的才看得出「不能一鍵更新」是因為安裝檔不合格
    app.UPDATE["latest"] = None
    app._UPDATE_ASSET.clear()
    release(f"v{app.VERSION}", f"{FORK}/releases/download/v{app.VERSION}/LeihuLiantai-{app.VERSION}-Setup.exe")
    app.check_update()
    assert app.UPDATE["latest"] is None  # 和目前一樣：不提示
    # tag 要比目前新，才會走到安裝檔網址的檢查（review-refactor-dimensions.md T2：原本用舊版號，在比較版本時就 return）
    for url in ("https://github.com/LeihuTW/Leihu-singsing/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe",
                "https://github.com/lydek/Leihu-singsing.evil/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe",
                "http://github.com/lydek/Leihu-singsing/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe",
                "https://evil.example/github.com/lydek/Leihu-singsing/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe"):
        app.UPDATE["latest"] = None
        release("v99.0.0", url)
        app.check_update()
        assert app.UPDATE["latest"] == "99.0.0"  # 有提示新版，只是不能一鍵更新
        assert "url" not in app._UPDATE_ASSET and app.UPDATE["can_install"] is False  # 不是 fork 的安裝檔


@pytest.mark.parametrize(("name", "digest"), [
    ("LeihuLiantai-99.0.0-Setup.exe", "sha1:" + "a" * 40),   # 不是 SHA-256 就沒辦法確認下載的檔案
    ("LeihuLiantai-99.0.0-Setup.exe", None),
    ("LeihuLiantai-99.0.0-Setup.exe.zip", "sha256:" + "a" * 64),   # 不是安裝檔（檔名會拿來當要執行的檔案）
])
def test_update_requires_setup_exe_with_sha256(update, monkeypatch, name, digest):
    import pipeline as P

    app, _, _ = update
    app._UPDATE_ASSET.clear()
    monkeypatch.setattr(P, "_http_json", lambda u, h: {"tag_name": "v99.0.0", "assets": [{
        "name": name, "size": 1, "digest": digest,
        "browser_download_url": f"{FORK}/releases/download/v99.0.0/{name}"}]})
    app.check_update()
    assert app.UPDATE["latest"] == "99.0.0" and "url" not in app._UPDATE_ASSET


def test_update_picks_the_qualifying_asset(update, monkeypatch):
    import pipeline as P

    app, _, _ = update
    app._UPDATE_ASSET.clear()
    good = f"{FORK}/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe"
    monkeypatch.setattr(P, "_http_json", lambda u, h: {"tag_name": "v99.0.0", "assets": [
        {"name": "LeihuLiantai-99.0.0-Setup.exe", "size": 1, "digest": "sha256:" + "b" * 64,
         "browser_download_url": "https://github.com/LeihuTW/Leihu-singsing/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe"},
        {"name": "LeihuLiantai-99.0.0-Setup.exe", "size": 2, "digest": "sha256:" + "a" * 64, "browser_download_url": good}]})
    app.check_update()
    assert {"name": "LeihuLiantai-99.0.0-Setup.exe", "url": good, "size": 2, "digest": "sha256:" + "a" * 64} == app._UPDATE_ASSET


# ---------------------------------------------------------------- 下載、核對、執行安裝檔（review-refactor-dimensions.md T1）


@pytest.fixture
def installer_run(update, monkeypatch, tmp_path):
    """假的下載與啟動：回傳 (跑一次的函式, 記下的啟動命令)。不連網、不真的開安裝檔。"""
    import hashlib
    import io
    import subprocess
    import tempfile
    import urllib.request

    import pipeline as P
    from leihu.web import update as U

    app = update[0]
    assert app._UPDATE_ASSET is U._UPDATE_ASSET and app.UPDATE is U.UPDATE
    started, opened = [], []
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(P, "spawned", lambda kind, cmd: started.append((kind, cmd)) or True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("不該真的開安裝檔"))
    monkeypatch.setattr(P, "log_error", lambda *a, **k: None)
    for k in ("closing", "installing"):   # 裝成功會留著 True：不能影響後面的測試
        monkeypatch.setitem(P.STORAGE, k, False)

    def run(data: bytes | Exception, digest_of: bytes, digest: str | None = None, size: int | None = None):
        def urlopen(req, timeout):
            opened.append(req.full_url)
            if isinstance(data, Exception):
                raise data
            return io.BytesIO(data)
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        app._UPDATE_ASSET.clear()
        if size is None:
            size = 0 if isinstance(data, Exception) else len(data)
        app._UPDATE_ASSET.update(name="LeihuLiantai-99.0.0-Setup.exe", size=size,
                                 url=f"{FORK}/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe",
                                 digest=digest or "sha256:" + hashlib.sha256(digest_of).hexdigest())
        app.UPDATE.update(state="downloading", progress=0.0, error="")
        U._download_and_install()
        return tmp_path / "LeihuLiantai-update"

    return app, run, started, opened


def test_installer_digest_mismatch_is_not_run(installer_run):
    app, run, started, opened = installer_run
    folder = run(b"x" * 200_000, b"something else")
    assert opened == [f"{FORK}/releases/download/v99.0.0/LeihuLiantai-99.0.0-Setup.exe"]
    assert app.UPDATE["state"] == "error" and "檢查碼不符" in app.UPDATE["error"]
    assert started == [] and list(folder.iterdir()) == []  # 不啟動，也不留下 .part 或安裝檔


def test_installer_truncated_digest_is_not_run(installer_run):
    import hashlib

    app, run, started, _ = installer_run
    data = b"x" * 1000
    folder = run(data, data, digest="sha256:" + hashlib.sha256(data).hexdigest()[:-1])   # 完全相等才算：不能用 startswith、in
    assert app.UPDATE["state"] == "error" and started == [] and list(folder.iterdir()) == []


def test_installer_unknown_size_still_installs(installer_run):
    app, run, started, _ = installer_run
    run(b"x" * 1000, b"x" * 1000, size=0)   # GitHub 沒給大小：進度不能除以零
    assert app.UPDATE["state"] == "installing" and len(started) == 1


def test_installer_runs_silently_after_digest_matches(installer_run):
    import pipeline as P

    app, run, started, _ = installer_run
    data = b"x" * 200_000  # 超過一次讀取的 64 KB：檢查碼要涵蓋每一段
    folder = run(data, data)
    exe = folder / "LeihuLiantai-99.0.0-Setup.exe"
    assert app.UPDATE["state"] == "installing" and app.UPDATE["progress"] == 1.0
    assert exe.read_bytes() == data and not (folder / (exe.name + ".part")).exists()
    assert started == [("installer", f'"{exe}" /S /D={P.ROOT}')]  # /D 放最後、不加引號


def test_open_url_whitelist_points_to_fork(app_module):
    assert f"{FORK}" in app_module.EXTERNAL_URLS
    assert not any("LeihuTW" in u for u in app_module.EXTERNAL_URLS)
    # 授權要求註明原作來源：LICENSE.md、安裝檔的版權聲明仍指向原專案
    assert "https://github.com/LeihuTW/Leihu-singsing" in (ROOT / "LICENSE.md").read_text("utf-8")


def test_installer_ships_licence_files():
    """LICENSE.md 的附加許可要求分享修改版時保留它和 Required Notice；Vue（MIT）打包進 static/v2，也要附授權全文。"""
    build = [ln.split("   #")[0] for ln in (ROOT / "installer" / "build.sh").read_text("utf-8").splitlines()]
    assert "cp ../LICENSE.md payload/" in build
    vue = "cp ../frontend/node_modules/vue/LICENSE payload/static/v2/vue-LICENSE.txt"
    assert build.index("cp -r ../static/v2 payload/static/") < build.index(vue)   # 先有 payload/static/v2 才放得進去
    assert "Required Notice:" in (ROOT / "LICENSE.md").read_text("utf-8")


def test_installer_download_error_is_reported(installer_run):
    app, run, started, _ = installer_run
    run(OSError("連線中斷"), b"")
    assert app.UPDATE["state"] == "error" and app.UPDATE["error"].startswith("更新失敗：")   # 不能一直停在「下載中」
    assert started == []


def test_installer_that_exits_without_updating_is_reported(installer_run, monkeypatch):
    """安裝檔會先關掉這個程式：等得到它結束就是沒裝成，要能再按一次更新，不能停在「安裝中」。"""
    import subprocess
    from types import SimpleNamespace

    import pipeline as P

    app, run, _, _ = installer_run
    monkeypatch.setattr(P, "spawned", lambda kind, cmd: False)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: SimpleNamespace(wait=lambda: app.UPDATE["state"] == "installing" or pytest.fail("還沒開始安裝")))
    data = b"x" * 1000
    run(data, data)
    assert app.UPDATE["state"] == "error" and "安裝沒有完成" in app.UPDATE["error"]
    assert not P.STORAGE["installing"] and not P.STORAGE["closing"]   # 程式還開著：錄音要照常收


def test_update_stops_when_the_queue_cannot_be_saved(installer_run, monkeypatch):
    """防毒、備份程式鎖住 queue.json：照樣更新的話，剛排的工作重開後就不見了。"""
    import pipeline as P
    from leihu.web import background

    def locked(*a, **k):
        raise PermissionError(13, "x")

    app, run, started, _ = installer_run
    monkeypatch.setattr(P, "atomic_write_text", locked)
    monkeypatch.setattr(P, "library_ready", lambda: True)
    monkeypatch.setattr(background, "_queue_snapshot", lambda: [{"new": 1}])
    background._QUEUE_READY.set()
    data = b"x" * 1000
    run(data, data)
    assert started == [] and app.UPDATE["state"] == "error" and "處理清單" in app.UPDATE["error"]
    assert not P.STORAGE["installing"] and not P.STORAGE["closing"]


@pytest.mark.parametrize("written", [True, False])
def test_queue_is_saved_before_the_installer_closes_the_program(app_module, monkeypatch, tmp_path, written):
    """安裝檔會直接結束程式：最後 3 秒內排的工作還沒寫進 queue.json，啟動安裝檔之前要先存。
    錄音、歌曲資料一直沒寫完：不更新，不然檔案會壞掉。"""
    import hashlib
    import io
    import urllib.request

    import pipeline as P
    from leihu.web import background
    from leihu.web import update as U

    done, data = [], b"installer"
    monkeypatch.setattr(U.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(U, "_UPDATE_ASSET", {"name": "a.exe", "url": "https://example.invalid/a.exe", "size": len(data),
                                             "digest": "sha256:" + hashlib.sha256(data).hexdigest()})
    monkeypatch.setattr(U, "UPDATE", dict(U.UPDATE))
    monkeypatch.setitem(P.STORAGE, "closing", False)
    monkeypatch.setitem(P.STORAGE, "installing", False)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    monkeypatch.setattr(P, "wait_library_idle", lambda timeout: done.append(("idle", P.STORAGE.get("closing"))) or written)
    monkeypatch.setattr(background, "save_queue", lambda: done.append("queue"))
    monkeypatch.setattr(P, "spawned", lambda kind, cmd: done.append(kind) or True)
    U._download_and_install()
    if written:
        assert (done, U.UPDATE["state"], U.UPDATE["error"]) == ([("idle", True), "queue", "installer"], "installing", "")
    else:   # 預先下載可以繼續
        assert (done, U.UPDATE["state"], P.STORAGE["closing"]) == ([("idle", True)], "error", False) and "沒寫完" in U.UPDATE["error"]


@pytest.mark.parametrize("finishes", [True, False])
def test_recordings_are_still_saved_while_the_update_waits(installer_run, monkeypatch, finishes):
    """等寫入做完最長 30 秒：這段時間錄完的照常存；都寫完、要開安裝檔了才不收。等不到就不更新，也不能一直不收。"""
    import threading

    import pipeline as P
    from leihu.web import update as U

    app, run, _, _ = installer_run
    monkeypatch.setattr(U, "CLOSE_WAIT", 10 if finishes else 0.3)
    seen, done = [], threading.Event()
    monkeypatch.setattr(P, "spawned", lambda kind, cmd: seen.append(("start", P.STORAGE["installing"])) or True)

    with P.library_writer():
        t = threading.Thread(target=lambda: (run(b"x", b"x"), done.set()), daemon=True)
        t.start()
        for _ in range(500):
            if P.STORAGE["closing"] or done.is_set():
                break
            done.wait(0.01)
        if finishes:
            with P.library_writer():   # 等待中又進來一個：不能被鎖住
                seen.append(("wait", P.STORAGE["installing"]))
        else:
            assert done.wait(5)
    assert done.wait(5)
    if finishes:
        assert seen == [("wait", False), ("start", True)] and app.UPDATE["state"] == "installing"
    else:
        assert seen == [] and not P.STORAGE["installing"] and app.UPDATE["state"] == "error"
