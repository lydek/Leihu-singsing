"""實際建出小安裝檔來跑：fork 正式版、測試版、原版各裝各的，不互相蓋掉，也不刪到別人的捷徑和登錄檔。

用真的 leihu.nsi 和 fork.nsh，只換掉會碰到這台電腦的地方（桌面、開始功能表、LocalAppData、登錄檔都改到暫存位置），
打包的內容換成幾個小檔案，不下載套件。沒有 NSIS（makensis）的電腦跳過。
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAKENSIS = shutil.which("makensis") or next(
    (str(p) for v in ("ProgramFiles(x86)", "ProgramFiles") if (p := Path(os.environ.get(v, "")) / "NSIS" / "makensis.exe").exists()), None)
NEEDED = bool(os.environ.get("LEIHU_NEED_NSIS"))   # 建安裝檔的 CI 會設：沒有 NSIS 要失敗、不是跳過，也跑會開視窗的測試
pytestmark = pytest.mark.skipif(not NEEDED and (sys.platform != "win32" or not MAKENSIS), reason="要 Windows 和 NSIS（makensis）")

OURS = (ROOT / "VERSION").read_text("utf-8").strip()
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
FORK, TEST, ORIG = ("雷虎練唱台 Fork 版", "LeihuLiantaiFork"), ("雷虎練唱台 測試版", "LeihuLiantaiTest"), ("雷虎練唱台", "LeihuLiantai")


class Pc:
    """一台假的電腦：桌面、開始功能表、LocalAppData 是資料夾，登錄檔是自己的一個機碼。"""

    def __init__(self, base: Path, key: str, exes: dict[str, Path]):
        self.local, self.desktop, self.menu, self.key, self.exes = base / "local", base / "desktop", base / "menu", key, exes

    def install(self, kind: str, folder: Path | None = None) -> int:
        return subprocess.run(f'"{self.exes[kind]}" /S' + (f" /D={folder}" if folder else ""), timeout=60).returncode

    def uninstall(self, folder: Path) -> int:
        return subprocess.run(f'"{folder / "uninstall.exe"}" /S _?={folder}', timeout=60).returncode

    def location(self, who) -> str | None:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{self.key}\{who[1]}") as k:
                return winreg.QueryValueEx(k, "InstallLocation")[0]
        except FileNotFoundError:
            return None

    def shortcuts(self, who) -> tuple[bool, bool]:
        return (self.desktop / f"{who[0]}.lnk").exists(), (self.menu / who[0]).exists()

    def claim(self, who, folder: Path) -> None:
        """假裝 who 裝在 folder：寫登錄檔、放捷徑。"""
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{self.key}\{who[1]}") as k:
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(folder))
        (self.desktop / f"{who[0]}.lnk").write_bytes(b"x")
        (self.menu / who[0]).mkdir(exist_ok=True)
        (self.menu / who[0] / "x.lnk").write_bytes(b"x")


def _fake(folder: Path, version: bytes | None = None, marker: str | None = None, program: bool = True) -> Path:
    """假的安裝：不用真的裝，判斷只看這幾個檔案。"""
    (folder / "library" / "0123456789").mkdir(parents=True)
    (folder / "library" / "0123456789" / "meta.json").write_text("{}", "utf-8")
    if program:
        (folder / "desktop.py").write_text("old", "utf-8")
        (folder / "installed.json").write_text("{}", "utf-8")
    if version is not None:
        (folder / "VERSION").write_bytes(version)
    if marker is not None:
        (folder / ".test-install").write_text(marker, "utf-8")
    return folder


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """建正式版和測試版的小安裝檔。桌面等位置寫死在安裝檔裡，所以整個檔案共用，每個測試前清空。"""
    base = tmp_path_factory.mktemp("nsis")
    key = rf"Software\LeihuInstallerTest-{uuid.uuid4().hex}"
    src = base / "installer"
    for d in ("payload/static", "payload/setup", "payload/leihu", "out"):
        (src / d).mkdir(parents=True)
    ask = "要一併刪除歌曲庫"
    for name in ("leihu.nsi", "fork.nsh"):
        nsi = (ROOT / "installer" / name).read_text("utf-8")
        assert UNINSTALL in nsi and (name != "leihu.nsi" or nsi.count(ask) == 1)
        nsi = nsi.replace(UNINSTALL, key).replace("SetCompressor /SOLID lzma", "SetCompress off").replace("Sleep 1500", "Sleep 1")
        if name == "leihu.nsi":   # 解除安裝問要不要刪歌曲庫：直接按 Enter、安靜模式都是「否」
            assert re.search(rf'MB_DEFBUTTON2 "{ask}.*" /SD IDNO IDYES all$', nsi, re.MULTILINE)
        else:   # 放不進檔案的訊息安靜模式也會跳出來：測試時不等人按。留下哪些資料夾的訊息安靜模式看不到：改寫進檔案
            nsi, n = re.subn(r'(MessageBox MB_ICONSTOP "有檔案被其他程式.*")$', r"\1 /SD IDOK", nsi, flags=re.MULTILINE)
            assert n == 1
            nsi, n = re.subn(r'(MessageBox MB_ICONSTOP "寫不進安裝資料夾.*")$', r"\1 /SD IDOK", nsi, flags=re.MULTILINE)
            assert n == 1
            nsi, n = re.subn(r'MessageBox MB_ICONINFORMATION ("這些程式資料夾裡放了歌.*") /SD IDOK',
                             lambda m: f'FileOpen $0 "{base / "local" / "kept.txt"}" w\n    FileWriteUTF16LE $0 {m[1]}\n    FileClose $0', nsi)
            assert n == 1
        # 真的安裝會開一個 PowerShell 視窗顯示進度；測試跑幾十次，改成背景執行
        nsi, n = re.subn(r"ExecWait ('\"\$PS\".*') \$0", r"nsExec::Exec \1\n  Pop $0", nsi)
        assert n == (name == "leihu.nsi")
        for var, d in (("$LOCALAPPDATA", "local"), ("$DESKTOP", "desktop"), ("$SMPROGRAMS", "menu")):
            assert var in nsi, var
            nsi = nsi.replace(var, str(base / d))
        (src / name).write_text(nsi, "utf-8")
    shutil.copy2(ROOT / "installer" / "license.txt", src)
    shutil.copy2(ROOT / "static" / "icon.ico", src / "payload" / "static")
    shutil.copy2(ROOT / "VERSION", src / "payload")
    shutil.copy2(ROOT / "LICENSE.md", src / "payload")   # 解除安裝要一起刪掉
    (src / "payload" / "desktop.py").write_text("new", "utf-8")
    (src / "payload" / "leihu" / "__init__.py").write_text("", "utf-8")
    (src / "payload" / "setup" / "install.ps1").write_text(
        "param($AppDir, [switch]$HqModels)\nSet-Content -LiteralPath (Join-Path $AppDir 'installed.json') '{}'\nexit 0\n", "utf-8-sig")
    exes = {}
    for kind, defs in (("fork", []), ("test", ["-DTEST_BUILD"]), ("all", []), ("wipe", [])):
        if kind == "all":   # 解除安裝問要不要刪歌曲庫：安靜模式改答「是」
            s = (src / "leihu.nsi").read_text("utf-8")
            assert s.count("/SD IDNO IDYES") == 1
            (src / "leihu.nsi").write_text(s.replace("/SD IDNO IDYES", "/SD IDYES IDYES"), "utf-8")
        if kind == "wipe":   # 問要更新還是全新重裝：安靜模式改答「否」（全新重裝）
            s = (src / "leihu.nsi").read_text("utf-8")
            s = s.replace("/SD IDYES IDYES all", "/SD IDNO IDYES all")
            assert s.count("/SD IDYES") == 2
            (src / "leihu.nsi").write_text(s.replace("/SD IDYES", "/SD IDNO"), "utf-8")
        r = subprocess.run([MAKENSIS, "-V2", "-INPUTCHARSET", "UTF8", *defs, "leihu.nsi"], cwd=src, capture_output=True, timeout=120)
        assert r.returncode == 0, (r.stdout + r.stderr).decode("utf-8", "replace")[-1500:]
        out = next((src / "out").glob("*.exe"))
        exes[kind] = out.rename(base / f"{kind}.exe")
    return base, key, exes


@pytest.fixture
def pc(built):
    import winreg
    base, key, exes = built
    p = Pc(base, key, exes)
    for d in (p.local, p.desktop, p.menu):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
    yield p
    for k in (*(rf"{key}\{who[1]}" for who in (FORK, TEST, ORIG)), key):
        with contextlib.suppress(FileNotFoundError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, k)


# 資料夾的狀態 → 哪一種安裝檔可以裝進去
FOLDERS = {
    "空的": ({"program": False}, {"fork", "test"}),
    "只剩歌曲庫": ({"program": False}, set()),   # 看不出是誰的：可能是原版搬到這裡的
    "舊版 fork": ({"version": b"2.4.3.1\r\n"}, {"fork"}),
    "測試版": ({"version": b"2.4.3.1", "marker": "雷虎練唱台 測試版 2.4.3.1"}, {"test"}),
    "正式版裝進測試版": ({"version": b"2.4.3.1", "marker": "雷虎練唱台 測試版 2.4.2.1"}, {"test"}),   # 發生過：只有測試版能修好它
    "原版": ({"version": b"2.4.4\n"}, set()),
    "原版裝進測試版": ({"version": b"2.4.4", "marker": "雷虎練唱台 測試版 2.4.2.1"}, set()),
    "版號不見": ({}, set()),
    "版號不見的測試版": ({"marker": "雷虎練唱台 測試版 2.4.2.1"}, set()),
    "版號空白": ({"version": b""}, set()),
    "版號壞掉": ({"version": b"\x00\x00\x00\x00"}, set()),
    "版號只有一個數字": ({"version": b"4"}, set()),
    "版號夾文字": ({"version": b"2.4.x.1"}, set()),
    "版號少一段": ({"version": b"2.4..3.1"}, set()),
    "版號多一個點": ({"version": b".2.4.3.1"}, set()),
    "版號有第二行": ({"version": b"2.4.3.1\r\ninvalid"}, set()),
}


@pytest.mark.parametrize("state", FOLDERS)
def test_only_installs_over_its_own_kind(pc, state):
    files, ok = FOLDERS[state]
    for kind in ("fork", "test"):
        d = pc.local / f"{kind} dir"
        if state == "空的":
            d.mkdir()
        else:
            _fake(d, **files)
        before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
        code = pc.install(kind, d)
        assert (code == 0) == (kind in ok), (kind, code)
        if kind in ok:
            assert (d / "VERSION").read_text("utf-8").strip() == OURS and (d / "uninstall.exe").exists()
            assert (d / ".test-install").exists() == (kind == "test")
        else:   # 擋下來時什麼都沒動
            assert {p: p.read_bytes() for p in d.rglob("*") if p.is_file()} == before
        assert state == "空的" or (d / "library" / "0123456789" / "meta.json").exists()


@pytest.mark.parametrize("left", ["app.py", "setup/install.ps1", "python/python.exe"])
def test_leftover_program_without_version_is_refused(pc, left):
    """版號不見、程式檔也只剩一部分：看不出是哪一種，不能當成只剩歌曲庫。"""
    d = _fake(pc.local / "x", program=False)
    (d / left).parent.mkdir(exist_ok=True)
    (d / left).write_text("old", "utf-8")
    assert pc.install("fork", d) != 0 and pc.install("test", d) != 0
    assert (d / left).read_text("utf-8") == "old" and not (d / "uninstall.exe").exists()


def test_leftover_test_marker_is_removed_by_the_release(pc):
    """只剩測試版標記：正式版裝進去後不能還被當成測試版（不能一鍵更新，也不能再裝正式版）。"""
    d = pc.local / "x"
    d.mkdir()
    (d / ".test-install").write_text("雷虎練唱台 測試版 2.4.2.1", "utf-8")
    assert pc.install("fork", d) == 0
    assert not (d / ".test-install").exists()
    assert pc.install("fork", d) == 0


@pytest.mark.parametrize("kind, name, written", [
    ("fork", "自己取的 名字", ["VERSION"]), ("test", "自己取的 名字", [".test-install", "VERSION"]),
    ("fork", "自己取的 名字", [".copying"]), ("test", "自己取的 名字", [".test-install"]), ("test", TEST[1], [".test-install"])])
def test_interrupted_install_can_continue(pc, kind, name, written):
    """剛開始解壓就中斷：下一次要接得回去。"""
    d = pc.local / name
    d.mkdir()
    for n in written:
        (d / n).write_text(OURS, "utf-8")
    assert pc.install(kind, d) == 0 and (d / "uninstall.exe").exists()


@pytest.mark.parametrize("mine", ["leihu/a.txt", "static/app.js", "a.txt"])
def test_copying_mark_does_not_open_a_folder_with_other_files(pc, mine):
    """別的資料夾裡剛好有 .copying：還有其他檔案就不能裝進去，會刪到使用者的東西。"""
    d = pc.local / "work"
    (d / mine).parent.mkdir(parents=True, exist_ok=True)
    (d / mine).write_bytes(b"mine")
    (d / ".copying").write_text("", "utf-8")
    before = _data(d)
    assert pc.install("fork", d) != 0 and _data(d) == before


def test_marker_is_written_before_the_version():
    """測試版裝到一半只有版號、沒有標記的話，會被當成正式版。"""
    nsh = (ROOT / "installer" / "fork.nsh").read_text("utf-8")
    assert nsh.index('FileOpen $0 "$INSTDIR\\.test-install"') < nsh.index('File "payload\\VERSION"')


def test_reinstall_from_scratch_keeps_songs_and_settings(pc):
    """全新重裝：清掉舊程式，歌曲庫、錄音、設定、歌單、模型和自己放的檔案都不動。"""
    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    keep = {"library/0123456789/takes/a.wav": b"wav", "config.json": b'{"anthropic_api_key":"x"}', "ui_prefs.json": b"{}", "setlist.json": b"[]",
            "setlists/a.json": b"[]", "models/uvr/m.onnx": b"m", "my.txt": b"mine", "my-folder/a.txt": b"mine"}
    for n, b in {**keep, "python/python.exe": b"old", "python/Lib/old.py": b"old", "leihu/old.py": b"old"}.items():
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_bytes(b)
    assert pc.install("wipe", d) == 0
    assert not (d / "python").exists() and not (d / "leihu" / "old.py").exists()   # 真的走了全新重裝
    assert (d / "desktop.py").read_text("utf-8") == "new"
    assert {n: (d / n).read_bytes() for n in keep} == keep


@pytest.mark.parametrize("folder", ["python", "setup", "static", "downloads", "models"])
def test_wipe_and_uninstall_keep_songs_put_inside_program_folders(pc, folder):
    """舊版可以接用放在程式資料夾裡的歌曲庫：全新重裝、解除安裝（保留歌曲庫）都不能刪掉。"""
    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    song = d / folder / "library" / "0123456789"
    song.mkdir(parents=True)
    (song / "meta.json").write_text("{}", "utf-8")
    (song / "original.wav").write_bytes(b"wav")
    (d / "python").mkdir(exist_ok=True)
    (d / "python" / "python.exe").write_bytes(b"old")
    (d / "bin").mkdir()
    (d / "bin" / "old.txt").write_bytes(b"old")
    assert pc.install("wipe", d) == 0
    assert not (d / "bin").exists()   # 沒有歌的照樣清掉
    assert (song / "original.wav").read_bytes() == b"wav"
    assert pc.uninstall(d) == 0 and not (d / "desktop.py").exists()
    assert (song / "original.wav").read_bytes() == b"wav"
    assert (pc.local / "kept.txt").read_text("utf-16-le").split("：")[1].split() == [str(d / folder)]   # 說明留下了哪個資料夾
    assert pc.install("fork", d) == 0 and (d / "uninstall.exe").exists()   # 裝得回同一個資料夾
    assert (song / "original.wav").read_bytes() == b"wav"


@pytest.mark.parametrize("folder", ["python", "static"])
def test_reinstall_after_deleting_everything_but_songs_in_program_folders(pc, folder):
    """自訂名稱的資料夾，解除安裝選「一併刪除」：只剩程式資料夾裡的歌，也要裝得回去。"""
    d = pc.local / "sing"
    assert pc.install("all", d) == 0
    song = d / folder / "library" / "0123456789"
    song.mkdir(parents=True)
    (song / "meta.json").write_text("{}", "utf-8")
    assert pc.uninstall(d) == 0 and {p.name for p in d.iterdir()} == {folder, "uninstall.exe", ".kept-data"}
    assert pc.install("fork", d) == 0 and (song / "meta.json").exists()


@pytest.mark.parametrize("kind", ["fork", "wipe"])
def test_update_keeps_songs_put_inside_the_code_folder(pc, kind):
    """程式碼資料夾更新時整個換新；有人把歌曲庫放進去接用過的話，不能跟著刪掉。"""
    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    song = d / "leihu" / "library" / "0123456789"
    song.mkdir(parents=True)
    (song / "meta.json").write_text("{}", "utf-8")
    (song / "original.wav").write_bytes(b"wav")
    (d / "python").mkdir()
    (d / "python" / "python.exe").write_bytes(b"old")
    shutil.copytree(d / "leihu", d / "leihu.none")   # 自己留的備份，meta.json 一模一樣：不能因此當成沒有歌
    assert pc.install(kind, d) == 0
    assert (song / "original.wav").read_bytes() == b"wav" and (d / "leihu" / "__init__.py").exists()
    assert (d / "desktop.py").read_text("utf-8") == "new"


@contextlib.contextmanager
def _locked(file: Path):
    """別的程式開著、不分享：讀不到、寫不進、刪不掉。"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(str(file), 0x80000000, 0, None, 3, 0, None)
    assert h != wintypes.HANDLE(-1).value
    try:
        yield
    finally:
        k32.CloseHandle(wintypes.HANDLE(h))


def test_locked_program_file_stops_the_update(pc):
    """更新時有程式檔一直被別的程式開著：不能略過它、當成裝好了（版號新、程式舊）。只鎖一下子的，等它放開。"""
    import threading

    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    with _locked(d / "desktop.py"):
        assert pc.install("fork", d) != 0
    assert (d / "desktop.py").read_text("utf-8") == "old" and not (d / "uninstall.exe").exists()
    assert (d / ".copying").exists()   # 程式檔不齊：練唱台和「修復與更新」看到它會說明
    hold = _locked(d / "desktop.py")
    hold.__enter__()
    threading.Timer(4, lambda: hold.__exit__(None, None, None)).start()
    assert pc.install("fork", d) == 0
    assert (d / "desktop.py").read_text("utf-8") == "new" and not (d / ".copying").exists()


def test_nothing_is_replaced_when_the_unfinished_mark_cannot_be_written(pc):
    """「程式檔還沒放完」的標記寫不進去：先停，舊的程式原封不動。"""
    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    (d / ".copying").write_text("", "utf-8")
    before = _data(d)
    with _locked(d / ".copying"):
        assert pc.install("fork", d) != 0
    assert _data(d) == before


@pytest.mark.parametrize("kind", ["fork", "wipe"])
def test_running_program_is_not_closed_when_nothing_can_be_replaced(pc, kind):
    """標記寫不進去就停：練唱台還開著，不能先把它關掉。寫得進去才關。"""
    d = _fake(pc.local / FORK[1], version=b"2.4.3.1")
    (d / ".copying").write_text("", "utf-8")
    (d / "python").mkdir()
    exe = shutil.copy2(Path(os.environ["SYSTEMROOT"]) / "System32" / "PING.EXE", d / "python" / "python.exe")
    app = subprocess.Popen([str(exe), "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        with _locked(d / ".copying"):
            assert pc.install(kind, d) != 0
        assert app.poll() is None
        assert pc.install(kind, d) == 0
        assert app.wait(10) is not None
    finally:
        app.kill()
        app.wait()


def test_unreadable_version_is_refused(pc):
    """VERSION 被別的程式鎖住、讀不到：不能當成空資料夾。"""
    d = _fake(pc.local / "x", version=b"2.4.3.1")
    with _locked(d / "VERSION"):
        assert pc.install("fork", d) != 0
    assert (d / "desktop.py").read_text("utf-8") == "old"


@pytest.mark.parametrize("kind", ["fork", "test"])
def test_stops_when_the_marker_cannot_be_changed(pc, kind):
    """測試版標記刪不掉或寫不進去：裝下去會認錯是哪一種，要停下來；放開後可以接著裝。"""
    d = pc.local / "x"
    d.mkdir()
    (d / ".test-install").write_text("雷虎練唱台 測試版 2.4.2.1", "utf-8")
    with _locked(d / ".test-install"):
        assert pc.install(kind, d) != 0
    assert not (d / "VERSION").exists() and not (d / "desktop.py").exists()
    assert pc.install(kind, d) == 0 and (d / ".test-install").exists() == (kind == "test")


SONG = "library/0123456789/meta.json"


def _data(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("left", [SONG, "models/uvr/m.onnx", "config.json", "ui_prefs.json", "setlist.json", "setlists/a.json"])
@pytest.mark.parametrize("name", ["music", FORK[1]])
def test_refuses_data_of_unknown_origin(pc, name, left):
    """看不出是誰的歌曲庫、模型、歌單、設定：可能是原版搬到這裡的，或設定檔記著原版歌曲庫的位置。裝進去就會改到、刪到原版的。"""
    d = pc.local / name
    (d / left).parent.mkdir(parents=True)
    (d / left).write_bytes(b"{}")
    before = _data(d)
    for kind in ("fork", "test"):
        assert pc.install(kind, d) != 0
    assert _data(d) == before


def _used(pc, kind: str, d: Path) -> None:
    """裝好、用過：有歌、有設定、有模型。"""
    assert pc.install(kind, d) == 0
    for n in (SONG, "config.json", "models/uvr/m.onnx"):
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_bytes(b"{}")


@pytest.mark.parametrize("moved", [False, True], ids=["歌曲庫在裡面", "歌曲庫搬走了"])
def test_kept_data_can_be_installed_again(pc, moved):
    """自己裝過、解除安裝時保留的：裝回來照常，之後選「一併刪除」也刪得掉。"""
    d = pc.local / "自己取的 名字"
    _used(pc, "fork", d)
    if moved:   # 歌曲庫搬到別的磁碟：這裡只剩記著新位置的設定檔
        shutil.rmtree(d / "library")
    assert pc.uninstall(d) == 0 and (d / SONG).exists() != moved and (d / "config.json").exists() and not (d / "models").exists()
    assert pc.install("test", d) != 0   # 是正式版保留的
    assert pc.install("all", d) == 0
    (d / ".twp_fixed.json.tmp").write_bytes(b"{")   # 寫到一半留下的也要刪
    assert pc.uninstall(d) == 0
    assert [p.name for p in d.iterdir()] == ["uninstall.exe"]   # 測試直接在原地執行它（_?=），刪不掉自己


@pytest.mark.parametrize("change", ["換掉歌曲庫", "多一首歌", "多一段錄音", "改了歌", "蓋掉設定檔", "多了模型"])
def test_kept_data_changed_by_someone_else_is_refused(pc, change):
    """保留之後，那裡被別的練唱台用過或換掉：不能再當成自己的。"""
    d = pc.local / "x"
    _used(pc, "fork", d)
    assert pc.uninstall(d) == 0
    if change == "換掉歌曲庫":
        (d / "library").rename(pc.local / "away")
        shutil.copytree(pc.local / "away", d / "library")
    elif change == "多一首歌":
        (d / "library" / "abcdef0123").mkdir()
    elif change == "多一段錄音":   # library 自己的修改時間不變
        (d / "library" / "0123456789" / "takes").mkdir()
        (d / "library" / "0123456789" / "takes" / "new.wav").write_bytes(b"new")
    elif change == "改了歌":   # 大小不變
        (d / SONG).write_bytes(b"[]")
    elif change == "蓋掉設定檔":
        (pc.local / "config.json").write_bytes(b"[]")
        shutil.copy2(pc.local / "config.json", d / "config.json")
    else:
        (d / "models").mkdir()
    before = _data(d)
    assert pc.install("fork", d) != 0 and _data(d) == before


def test_start_menu_link_is_not_followed(pc):
    """開始功能表資料夾裡有連結：解除安裝、更新時換名稱都不能刪到對面。"""
    import _winapi
    orig, d = _fake(pc.local / "original", version=b"2.4.4"), _fake(pc.local / FORK[1], version=b"2.4.3.1")
    before = _data(orig)
    pc.claim(ORIG, d)   # 舊版 fork：登記在原版的名稱下，更新時會拿掉
    _winapi.CreateJunction(str(orig / "library"), str(pc.menu / ORIG[0] / "linked"))
    assert pc.install("fork", d) == 0
    _winapi.CreateJunction(str(orig / "library"), str(pc.menu / FORK[0] / "linked"))
    assert pc.uninstall(d) == 0
    assert _data(orig) == before
    assert not list(pc.menu.glob("*/*.lnk"))   # 捷徑都拿掉了


@pytest.mark.parametrize("link", ["library", "library/linked", "models/linked", "setlists/linked", "static/linked"])
def test_uninstall_does_not_follow_links(pc, link):
    """資料夾裡有連到原版的連結（mklink /J）：只拿掉連結，不刪到對面。資料夾名稱有 cmd 的特殊字元也一樣。"""
    import _winapi
    orig, d = _fake(pc.local / ORIG[1], version=b"2.4.4"), pc.local / "100% a&b ^ !x! '"
    before = _data(orig)
    assert pc.install("all", d) == 0
    (d / link).parent.mkdir(exist_ok=True)
    _winapi.CreateJunction(str(orig / "library"), str(d / link))
    assert pc.uninstall(d) == 0
    assert _data(orig) == before and [p.name for p in d.iterdir()] == ["uninstall.exe"]


@pytest.mark.parametrize("sub", ["LeihuLiantaiFork", "library/LeihuLiantaiFork"])
def test_does_not_install_inside_another_copy(pc, sub):
    """在選資料夾頁選到原版的資料夾，會變成裝在它裡面：原版解除安裝會連這裡一起刪掉。"""
    orig = _fake(pc.local / ORIG[1], version=b"2.4.4")
    before = _data(orig)
    for kind in ("fork", "test"):
        assert pc.install(kind, orig / sub) != 0
    assert _data(orig) == before


@pytest.mark.parametrize("where", ["models", "library", "python"])
def test_does_not_delete_another_copy_inside(pc, where):
    """原版放在 Fork 會整個刪掉的資料夾裡（登錄檔沒有記，例如手動複製的）：留著那個資料夾，其他照常刪。"""
    d = pc.local / FORK[1]
    _used(pc, "all", d)
    orig = _fake(d / where / "Original", version=b"2.4.4")
    (d / "python").mkdir(exist_ok=True)
    (d / "python" / "python.exe").write_bytes(b"x")
    before = _data(orig)
    assert pc.install("wipe", d) == 0 and _data(orig) == before
    assert pc.install("all", d) == 0 and pc.uninstall(d) == 0
    assert _data(orig) == before
    assert {p.name for p in d.iterdir()} == {where, "uninstall.exe", ".kept-data"}   # python 裡也有歌，一樣要記


def test_another_copy_beside_the_program_does_not_block_uninstall(pc):
    """用「瀏覽」把原版裝進 Fork 的資料夾：在自己的子資料夾裡，解除安裝 Fork 本來就不會碰到。"""
    d = pc.local / FORK[1]
    assert pc.install("all", d) == 0
    orig = _fake(d / ORIG[1], version=b"2.4.4")
    pc.claim(ORIG, orig)
    before = _data(orig)
    assert pc.uninstall(d) == 0 and not (d / "desktop.py").exists()
    assert _data(orig) == before


def test_explicit_folder_is_not_redirected(pc):
    """命令列指定資料夾（/D=），剛好是新的預設資料夾：照指定的裝，不改去更新舊版 fork。"""
    old = _fake(pc.local / ORIG[1], version=b"2.4.3.1")
    pc.claim(ORIG, old)
    before = _data(old)
    assert pc.install("fork", pc.local / FORK[1]) == 0
    assert pc.location(FORK) == str(pc.local / FORK[1]) and _data(old) == before and pc.location(ORIG) == str(old)


def test_one_click_update_replaces_the_old_name(pc):
    """舊版 fork 和原版同名：一鍵更新（/S /D=原資料夾）後只留新名稱的捷徑和一筆解除安裝。"""
    d = _fake(pc.local / ORIG[1], version=b"2.4.3.1")
    pc.claim(ORIG, d)
    old = d / "static" / "v2" / "assets" / "App-old.js"
    old.parent.mkdir(parents=True)
    old.write_text("old", "utf-8")
    timing = d / "static" / "timing.html"
    timing.write_text("old", "utf-8")
    module = d / "leihu" / "core" / "renamed.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("old", "utf-8")
    assert pc.install("fork", d) == 0
    assert not module.exists()   # 改名、拿掉的程式檔
    assert not old.exists()   # 前端每版的檔名都不同：舊的不會一直累積
    assert not timing.exists()   # 2.4.5 拿掉的逐句調整視窗
    assert pc.location(FORK) == str(d) and pc.shortcuts(FORK) == (True, True)
    assert pc.location(ORIG) is None and pc.shortcuts(ORIG) == (False, False)


@pytest.mark.parametrize("version, folder", [(b"2.4.3.1", ORIG[1]), (b"2.4.4", FORK[1])])
def test_default_folder_finds_the_old_fork(pc, version, folder):
    """沒指定資料夾：舊版 fork 登記在原版的名稱下，要找得到它，不然會另外裝一份、歌曲庫是空的。那裡是原版時用自己的資料夾。"""
    old = _fake(pc.local / ORIG[1], version=version)
    pc.claim(ORIG, old)
    assert pc.install("fork") == 0
    assert pc.location(FORK) == str(pc.local / folder)
    assert (pc.location(ORIG) is None) == (folder == ORIG[1])
    assert pc.install("fork") == 0 and pc.location(FORK) == str(pc.local / folder)   # 再裝一次還是同一個


def test_installing_and_removing_leaves_the_original_alone(pc):
    orig = _fake(pc.local / ORIG[1], version=b"2.4.4")
    pc.claim(ORIG, orig)
    fork, test = pc.local / FORK[1], pc.local / TEST[1]
    assert pc.install("fork", fork) == 0 and pc.install("test", test) == 0
    assert [pc.location(w) for w in (ORIG, FORK, TEST)] == [str(orig), str(fork), str(test)]
    assert pc.uninstall(test) == 0
    assert pc.location(TEST) is None and pc.shortcuts(TEST) == (False, False)
    assert pc.uninstall(fork) == 0
    assert pc.location(FORK) is None and pc.shortcuts(FORK) == (False, False)
    assert pc.location(ORIG) == str(orig) and pc.shortcuts(ORIG) == (True, True)
    assert (orig / "desktop.py").read_text("utf-8") == "old"


def test_removing_the_old_folder_keeps_the_new_install(pc):
    """一鍵更新留在舊資料夾，之後又手動裝到新資料夾：解除安裝舊的那份，不能刪掉新的捷徑和解除安裝。"""
    old, new = _fake(pc.local / ORIG[1], version=b"2.4.3.1"), pc.local / FORK[1]
    pc.claim(ORIG, old)
    assert pc.install("fork", old) == 0 and pc.install("fork", new) == 0
    assert pc.uninstall(old) == 0
    assert not (old / "desktop.py").exists() and (old / "library" / "0123456789" / "meta.json").exists()
    assert pc.location(FORK) == str(new) and pc.shortcuts(FORK) == (True, True)
    assert pc.uninstall(new) == 0
    assert pc.location(FORK) is None and pc.shortcuts(FORK) == (False, False)


class Page:
    """開小安裝檔的視窗、走到選資料夾頁；只對自己開的程序送訊息。"""

    def __init__(self, exe: Path):
        import ctypes
        self.u = ctypes.WinDLL("user32")
        self.u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        self.u.GetDlgItem.restype = ctypes.c_void_p
        self.p = subprocess.Popen([str(exe)])
        try:
            self.main = self._wait(self._windows)[0]
            self._press(self.main, 1)   # 歡迎頁
            self._wait(lambda: any("RichEdit" in self._cls(h) for h in self._children(self.main)))
            self._press(self.main, 1)   # 授權頁
            self._wait(lambda: self._edit() and self.folder)   # 欄位先出現，文字晚一點才填
        except BaseException:   # 還沒交給 page，這裡不關就沒有人會關
            self.close()
            raise

    def _wait(self, f):
        end = time.time() + 15
        while time.time() < end:
            if r := f():
                return r
            time.sleep(0.05)
        raise AssertionError("安裝視窗沒有反應")

    def _enum(self, call) -> list[int]:
        import ctypes
        out: list[int] = []
        call(ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda h, _: out.append(h) or 1))
        return out

    def _windows(self) -> list[int]:
        import ctypes

        def mine(h):
            pid = ctypes.c_ulong()
            self.u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(pid))
            return pid.value == self.p.pid and self.u.IsWindowVisible(ctypes.c_void_p(h)) and self._cls(h) == "#32770"
        return [h for h in self._enum(lambda cb: self.u.EnumWindows(cb, None)) if mine(h)]

    def _children(self, w) -> list[int]:
        import ctypes
        return self._enum(lambda cb: self.u.EnumChildWindows(ctypes.c_void_p(w), cb, None))

    def _cls(self, h) -> str:
        import ctypes
        b = ctypes.create_unicode_buffer(64)
        self.u.GetClassNameW(ctypes.c_void_p(h), b, 64)
        return b.value

    def _text(self, h) -> str:
        import ctypes
        b = ctypes.create_unicode_buffer(2048)
        self.u.SendMessageW(h, 0x000D, 2048, ctypes.addressof(b))   # WM_GETTEXT
        return b.value

    def _press(self, w, button: int) -> None:
        import ctypes
        self.u.PostMessageW(ctypes.c_void_p(w), 0x0111, button, ctypes.c_void_p(self.u.GetDlgItem(ctypes.c_void_p(w), button)))   # WM_COMMAND

    def _edit(self):
        import ctypes
        return next((h for h in self._children(self.main) if self._cls(h) == "Edit" and self.u.IsWindowVisible(ctypes.c_void_p(h))), None)

    @property
    def folder(self) -> str:
        return self._text(self._edit())

    @folder.setter
    def folder(self, path: Path) -> None:
        import ctypes
        b = ctypes.create_unicode_buffer(str(path))
        self.u.SendMessageW(self._edit(), 0x000C, 0, ctypes.addressof(b))   # WM_SETTEXT

    def next(self) -> str:
        """按「下一步」：回傳跳出來的訊息；空的＝到下一頁了。"""
        self._press(self.main, 1)
        self._wait(lambda: len(self._windows()) > 1 or not self._edit())
        return " ".join(self._text(h) for h in self._children(self._box()) if self._cls(h) == "Static").strip() if self._box() else ""

    def _box(self):
        return next((h for h in self._windows() if h != self.main), None)

    def answer(self, button: int) -> None:
        self._press(self._box(), button)
        self._wait(lambda: not self._box())

    def close(self) -> None:
        self.p.kill()
        self.p.wait()


@pytest.fixture
def page(pc):
    opened = []
    yield lambda kind="fork": opened.append(Page(pc.exes[kind])) or opened[-1]
    for w in opened:
        w.close()


windows = pytest.mark.skipif(not NEEDED, reason="會開安裝視窗：設 LEIHU_NEED_NSIS=1 才跑")


@windows
def test_folder_page_refuses_the_original_and_lets_you_choose_again(pc, page):
    orig = _fake(pc.local / ORIG[1], version=b"2.4.4")
    pc.claim(ORIG, orig)
    w = page()
    assert w.folder == str(pc.local / FORK[1])   # 預設就是自己的資料夾
    w.folder = orig
    assert "原版" in w.next()
    w.answer(2)   # 只有一個按鈕的訊息：關掉
    assert w._edit()   # 留在這一頁
    w.folder = pc.local / FORK[1]
    assert w.next() == ""


@windows
def test_folder_page_offers_to_leave_the_originals_folder(pc, page):
    old = _fake(pc.local / ORIG[1], version=b"2.4.3.1")
    pc.claim(ORIG, old)
    w = page()
    assert w.folder == str(old)   # 找得到舊版 fork
    assert "原版雷虎練唱台的預設資料夾" in w.next()
    w.answer(6)   # 是：換到自己的資料夾，留在這一頁給人確認
    w._wait(lambda: w.folder == str(pc.local / FORK[1]))
    assert w.next() == ""
    w = page()
    w.next()
    w.answer(7)   # 否：照樣裝在這裡
    w._wait(lambda: not w._edit())
