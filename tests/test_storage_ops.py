"""review-refactor-dimensions.md T3：搬移、刪除舊位置、接用歌曲庫的成功路徑真的跑一次（不換成 lambda）。

設定檔、歌曲庫、模型都放在 tmp_path；move_storage／adopt_storage 改掉的 P.LIB、P.MODELS 由 monkeypatch 還原。"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

SONG_A, SONG_B = "opstest001", "opstest002"


class Cancelled(Exception):
    pass


@pytest.fixture
def storage(app_module, monkeypatch, tmp_path):
    import pipeline as P

    # 歌曲庫、模型放在不同的上層資料夾：刪上層資料夾時，四個「正在使用」的檢查各自要擋
    lib, models, tgt = tmp_path / "a" / "lib", tmp_path / "b" / "models", tmp_path / "new"
    for sid in (SONG_A, SONG_B):
        (lib / sid / "takes").mkdir(parents=True)
        (lib / sid / "meta.json").write_text(json.dumps({"id": sid, "title": sid}), "utf-8")
        (lib / sid / "takes" / "20261210-1200-abcd.wav").write_bytes(sid.encode() * 1000)
    (lib / SONG_A / "song.mp3.part").write_bytes(b"half")   # 下載到一半的暫存檔
    (lib / SONG_B / "x.tmp").write_bytes(b"tmp")
    (models / "uvr").mkdir(parents=True)
    (models / "uvr" / "m.onnx").write_bytes(b"model" * 100)
    tgt.mkdir()
    monkeypatch.setattr(P, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(P, "LIB", lib)
    monkeypatch.setattr(P, "MODELS", models)
    monkeypatch.setattr(P, "DEFAULT_LIB", lib)   # 都在預設位置：是這份練唱台自己的
    monkeypatch.setattr(P, "DEFAULT_MODELS", models)
    monkeypatch.setattr(P, "ROOT", tmp_path / "app")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))   # 不能讀到這台電腦上原版的設定
    monkeypatch.setattr(P, "_SONG_CACHE", {})   # list_songs 會把這裡的假歌留在快取
    return P, lib, models, tgt


def _files(d):
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_move_storage_copies_and_switches(storage):
    P, lib, models, tgt = storage
    before_lib, before_models = _files(lib), _files(models)
    steps = []
    out = P.move_storage(str(tgt), ["library", "models"], lambda msg, p: steps.append((msg, p)))
    assert out == {"library": str(tgt / "library"), "models": str(tgt / "models")}
    copied = _files(tgt / "library")
    assert copied == {k: v for k, v in before_lib.items() if not k.endswith((".part", ".tmp"))}
    assert f"{SONG_A}/song.mp3.part" not in copied and f"{SONG_B}/x.tmp" not in copied
    assert _files(tgt / "models") == before_models
    cfg = json.loads(P.CONFIG_PATH.read_text("utf-8"))
    assert cfg["library_dir"] == str(tgt / "library") and cfg["models_dir"] == str(tgt / "models")
    assert cfg["storage_old"] == [str(lib), str(models)]
    assert (tgt / "library", tgt / "models") == (P.LIB, P.MODELS)   # 馬上改用新位置
    assert _files(lib) == before_lib and _files(models) == before_models   # 舊的那份不刪
    assert steps[-1] == ("完成", 1.0)


@pytest.mark.parametrize("what", ["library", "models"])
@pytest.mark.parametrize("sub", ["static", "models", "leihu/core", "python"])
def test_move_storage_refuses_the_program_folder(storage, sub, what):
    """程式資料夾裡面：解除安裝、全新重裝會整個刪掉，選「保留歌曲庫」也留不住。"""
    P, lib, models, _tgt = storage
    with pytest.raises(P.UserError, match="程式資料夾"):
        P.move_storage(str(P.ROOT / sub), [what], lambda *a: None)
    assert (lib, models) == (P.LIB, P.MODELS) and not P.ROOT.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的路徑寫法")
def test_move_storage_sees_through_other_spellings_of_the_path(storage):
    r"""\\?\ 開頭是同一個位置的另一種寫法：程式資料夾、原本的歌曲庫裡面照樣要擋（Codex 審查）。"""
    P, lib, _models, _tgt = storage
    (P.ROOT / "static").mkdir(parents=True)
    for place, why in ((P.ROOT / "static", "程式資料夾"), (P.ROOT / "還沒有的", "程式資料夾"), (lib, "原本的資料夾")):
        with pytest.raises(P.UserError, match=why):
            P.move_storage("\\\\?\\" + str(place), ["library"], lambda *a: None)
    assert lib == P.LIB


def test_move_storage_back_to_the_default_location(storage, monkeypatch):
    """預設位置就在程式資料夾裡面（解除安裝另外處理）：搬到別的磁碟之後可以搬回來。"""
    P, _lib, _models, _tgt = storage
    monkeypatch.setattr(P, "DEFAULT_LIB", P.ROOT / "library")
    monkeypatch.setattr(P, "DEFAULT_MODELS", P.ROOT / "models")
    P.move_storage(str(P.ROOT), ["library", "models"], lambda *a: None)
    assert (P.ROOT / "library", P.ROOT / "models") == (P.LIB, P.MODELS)


def test_move_storage_cancel_removes_partial_copy(storage):
    P, lib, _models, tgt = storage

    def report(msg, p):
        if msg.startswith("搬移中"):
            raise Cancelled   # 使用者按停止：佇列從 report 丟例外
    with pytest.raises(Cancelled):
        P.move_storage(str(tgt), ["library", "models"], report)
    assert list(tgt.iterdir()) == []   # 新位置的半成品清掉，下次可以再選同一個位置
    assert not P.CONFIG_PATH.exists() and lib == P.LIB   # 設定不變，照常用舊的


def test_move_storage_cancel_during_second_item_removes_both(storage, monkeypatch):
    P, lib, _models, tgt = storage
    real = P.shutil.copystat

    def copystat(s, d, **kw):
        if (tgt / "models") in P.Path(d).parents:
            raise Cancelled   # 小檔案不會再呼叫 report：改在搬模型的第一個檔案停
        return real(s, d, **kw)
    monkeypatch.setattr(P.shutil, "copystat", copystat)
    with pytest.raises(Cancelled):
        P.move_storage(str(tgt), ["library", "models"], lambda *a: None)
    assert list(tgt.iterdir()) == []   # 先搬好的歌曲庫也要清
    assert not P.CONFIG_PATH.exists() and lib == P.LIB


def test_delete_old_storage_after_move(storage):
    P, lib, models, tgt = storage
    P.move_storage(str(tgt), ["library", "models"], lambda *a: None)
    P.delete_old_storage(str(lib))
    assert not lib.exists() and models.exists()
    assert json.loads(P.CONFIG_PATH.read_text("utf-8"))["storage_old"] == [str(models)]   # 另一個舊位置之後還能刪


@pytest.mark.parametrize("which", ["library", "library_parent", "inside_library", "models", "models_parent", "inside_models"])
def test_delete_old_storage_refuses_location_in_use(storage, which):
    P, lib, models, _tgt = storage
    path = {"library": lib, "library_parent": lib.parent, "inside_library": lib / SONG_A,
            "models": models, "models_parent": models.parent, "inside_models": models / "uvr"}[which]
    P.save_config({"storage_old": [str(path)]})   # 設定被改過、或搬回原位：記錄裡的舊位置正是現在用的
    before, before_models = _files(lib), _files(models)
    with pytest.raises(P.UserError, match="目前正在使用"):
        P.delete_old_storage(str(path))
    assert _files(lib) == before and _files(models) == before_models


def test_delete_old_storage_only_recorded_locations(storage, tmp_path):
    P, *_ = storage
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(P.UserError, match="只能刪除搬移前的舊位置"):
        P.delete_old_storage(str(other))
    assert other.exists()


def test_other_install_keeps_its_library_and_models(storage, tmp_path):
    """接用另一份練唱台（原版、舊版 fork）的歌曲庫再搬走：不能刪它的歌曲庫，也不依賴它的模型。"""
    P, _lib, _models, tgt = storage
    other = tmp_path / "LeihuLiantai"
    (other / "library" / SONG_A).mkdir(parents=True)
    (other / "library" / SONG_A / "meta.json").write_text("{}", "utf-8")
    (other / "models" / "uvr").mkdir(parents=True)
    (other / "desktop.py").touch()
    assert P.adopt_storage(str(other)) == {"library": str(other / "library"), "songs": 1}
    assert "models_dir" not in json.loads(P.CONFIG_PATH.read_text("utf-8"))   # 那一份解除安裝時會刪掉它的模型
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert P.storage_info()["old"] == []   # 不出現「刪除舊位置」
    with pytest.raises(P.UserError, match="別的練唱台可能還在用"):
        P.delete_old_storage(str(other / "library"))
    assert (other / "library" / SONG_A / "meta.json").exists()


def _external(tmp_path):
    """原版把歌曲庫搬到程式資料夾以外：旁邊沒有程式檔，看不出是誰的。"""
    ext = tmp_path / "Music" / "library"
    (ext / SONG_A).mkdir(parents=True)
    (ext / SONG_A / "meta.json").write_text("{}", "utf-8")
    return ext


def _refused(P, path):
    before = _files(path)
    assert str(path) not in P.storage_info()["old"]   # 不出現「刪除舊位置」
    with pytest.raises(P.UserError, match="別的練唱台可能還在用"):
        P.delete_old_storage(str(path))   # 只藏按鈕不夠
    assert _files(path) == before


def test_adopted_library_is_never_deleted(storage, tmp_path):
    """接用原版放在外面的歌曲庫再搬走：原版還在用，之後新增的錄音也不在搬走的那份裡。"""
    P, _lib, _models, tgt = storage
    ext = _external(tmp_path)
    P.adopt_storage(str(ext))
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    (ext / SONG_A / "new.wav").write_bytes(b"new take")
    _refused(P, ext)


@pytest.mark.parametrize("fork", [False, True], ids=["原版", "另一份 fork"])
def test_copied_config_does_not_give_the_right_to_delete(storage, tmp_path, monkeypatch, fork):
    """從另一份練唱台複製 config.json 過來：裡面的歌曲庫位置和舊位置清單都是那一份的。"""
    P, _lib, _models, tgt = storage
    ext = _external(tmp_path)
    cfg = {"library_dir": str(ext), "storage_old": [str(ext)]}
    if fork:   # 那一份自己搬過去的：紀錄齊全，但不是這一份
        with monkeypatch.context() as m:
            m.setattr(P, "ROOT", tmp_path / "other-fork")
            cfg |= {"storage_own": {str(ext): P._dir_id(ext)}, "storage_print": {str(ext): P._storage_print(ext)}}
    P.save_config(cfg)
    with pytest.raises(P.UserError):
        P.delete_old_storage(str(ext))
    P._apply_storage()
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    _refused(P, ext)


def test_own_moved_library_can_be_deleted_until_adopted(storage, tmp_path):
    """自己搬過去的可以刪；同一個位置之後改成接用來的就不行。"""
    P, lib, _models, tgt = storage
    first, second = tgt / "library", tmp_path / "new2" / "library"
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    P.move_storage(str(second.parent), ["library"], lambda *a: None)
    assert P.storage_info()["old"] == [str(lib), str(first)]
    P.delete_old_storage(str(first))
    assert not first.exists()
    cfg = json.loads(P.CONFIG_PATH.read_text("utf-8"))   # 刪掉就忘記：別的練唱台之後可能用同一個位置
    assert list(cfg["storage_own"]) == [str(second)] and list(cfg["storage_print"]) == [str(lib)]
    P.adopt_storage(str(second))
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    _refused(P, second)


def _changed(P, path):
    before = _files(path)
    with pytest.raises(P.UserError, match="別的練唱台可能還在用"):
        P.delete_old_storage(str(path))
    assert _files(path) == before


@pytest.mark.parametrize("change", ["new take", "edited", "deleted", "replaced"])
def test_old_location_used_by_someone_else_is_not_deleted(storage, tmp_path, change):
    """搬走以後，原版接用舊位置（加了錄音、改了歌詞、刪了歌），或在同一個路徑重新建了歌曲庫。"""
    P, _lib, _models, tgt = storage
    a = tgt / "library"
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    P.move_storage(str(tmp_path / "new2"), ["library"], lambda *x: None)
    meta = a / SONG_A / "meta.json"
    if change == "new take":
        (a / SONG_A / "takes" / "new.wav").write_bytes(b"new")
    elif change == "edited":
        meta.write_bytes(meta.read_bytes()[::-1])   # 大小一樣
    elif change == "deleted":
        meta.unlink()
    else:   # 內容、時間都一樣，但不是同一個資料夾
        a.rename(tmp_path / "away")
        P.shutil.copytree(tmp_path / "away", a)
    _changed(P, a)


def test_library_replaced_while_in_use_is_not_ours(storage, tmp_path):
    """自己搬過去的位置，還在用的時候被換成別的練唱台的歌曲庫：之後搬走也不能刪。"""
    P, _lib, _models, tgt = storage
    a = tgt / "library"
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    a.rename(tmp_path / "away")
    P.shutil.copytree(tmp_path / "away", a)
    P.move_storage(str(tmp_path / "new2"), ["library"], lambda *x: None)
    _refused(P, a)


def test_only_real_partial_downloads_are_skipped(storage):
    """只略過下載到一半的暫存檔。名稱中間有 .part 的是使用者的檔案：沒複製到的話，刪舊位置就永久遺失。"""
    P, lib, _models, tgt = storage
    mine = ["lyrics.part2.lrc", "notes.partial.txt", "a.partner", "x.part1.rar", "tmp.txt", "original.tmp", "original.part"]   # 最後兩個：匯入的檔案就叫這個副檔名
    temp = ["original.webm.part", "original.wav.tmp", "v.mp4.part", "v.f137.mp4.part-Frag3", "v.f137.mp4.part-Frag3.part", "meta.json.0a1b2c3d.tmp"]
    for n in mine + temp:
        (lib / SONG_A / n).write_bytes(n.encode())
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    P.delete_old_storage(str(lib))
    left = {p.name for p in (tgt / "library" / SONG_A).iterdir()}
    assert set(mine) <= left and not left & set(temp)


@pytest.mark.parametrize("step", ["搬移中", "核對檔案", "完成"])
def test_changes_during_the_move_are_not_deleted(storage, step):
    """搬移途中另一份練唱台在舊位置錄音：新位置沒有那一段，不能刪舊的。"""
    P, lib, _models, tgt = storage

    def report(msg, _p):
        if msg.startswith(step):
            (lib / SONG_A / "takes" / "new.wav").write_bytes(b"new")
    P.move_storage(str(tgt), ["library"], report)
    assert (lib / SONG_A / "takes" / "new.wav").exists() and not (tgt / "library" / SONG_A / "takes" / "new.wav").exists()
    _changed(P, lib)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 才會因為檔案開著而刪不掉")
@pytest.mark.parametrize("recorded", [False, True])
def test_old_location_with_an_open_file_is_left_whole(storage, recorded):
    """有檔案被其他程式開著：一個都不刪，關掉後可以再刪。中間多了錄音就不刪了。"""
    P, lib, _models, tgt = storage
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    before = _files(lib)
    with open(lib / SONG_A / "meta.json", "rb"), pytest.raises(P.UserError, match="刪不掉"):
        P.delete_old_storage(str(lib))
    assert _files(lib) == before
    if recorded:
        (lib / SONG_A / "takes" / "new.wav").write_bytes(b"new")
        _changed(P, lib)
    else:
        P.delete_old_storage(str(lib))
        assert not lib.exists() and [p.name for p in lib.parent.iterdir()] == []


def test_new_files_during_the_delete_are_kept(storage, monkeypatch):
    """比對完、還沒刪之前多了錄音：放回原處，不刪。"""
    P, lib, _models, tgt = storage
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    real = P.Path.rename

    def rename(self, target):
        if self == lib:
            (lib / SONG_A / "takes" / "new.wav").write_bytes(b"new")
        return real(self, target)
    monkeypatch.setattr(P.Path, "rename", rename)
    with pytest.raises(P.UserError, match="別的練唱台可能還在用"):
        P.delete_old_storage(str(lib))
    assert (lib / SONG_A / "takes" / "new.wav").exists() and (lib / SONG_B / "meta.json").exists()


def test_delete_old_location_does_not_follow_links(storage, tmp_path):
    """舊位置裡有連到原版的連結（mklink /J）：只拿掉連結。"""
    winapi = pytest.importorskip("_winapi")
    P, lib, _models, tgt = storage
    ext = _external(tmp_path)
    winapi.CreateJunction(str(ext), str(lib / "linked"))
    before = _files(ext)
    P.move_storage(str(tgt), ["library"], lambda *x: None)
    P.delete_old_storage(str(lib))
    assert not lib.exists() and _files(ext) == before


def test_old_location_with_another_install_inside_is_not_deleted(storage):
    """原版裝在這份的模型資料夾裡面：搬走模型後不能連它一起刪。"""
    P, _lib, models, tgt = storage
    (models / "Original").mkdir()
    (models / "Original" / "desktop.py").touch()
    P.move_storage(str(tgt), ["models"], lambda *a: None)
    with pytest.raises(P.UserError, match="另一份練唱台"):
        P.delete_old_storage(str(models))
    assert (models / "Original" / "desktop.py").exists()


def test_own_program_folder_is_not_another_install(storage, tmp_path, monkeypatch):
    """從自己的程式資料夾搬走：照樣可以刪舊位置。"""
    P, _lib, _models, tgt = storage
    own = tmp_path / "app"   # 新位置 tgt 在它外面：程式資料夾裡面不能搬進去
    (own / "library" / SONG_A).mkdir(parents=True)
    (own / "library" / SONG_A / "meta.json").write_text("{}", "utf-8")
    (own / "desktop.py").touch()
    monkeypatch.setattr(P, "ROOT", own)
    monkeypatch.setattr(P, "LIB", own / "library")
    monkeypatch.setattr(P, "DEFAULT_LIB", own / "library")
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert P.storage_info()["old"] == [str(own / "library")]
    P.delete_old_storage(str(own / "library"))
    assert not (own / "library").exists()


def _installed(folder, version):
    """假的練唱台安裝資料夾，裡面有一首歌。"""
    (folder / "library" / SONG_A).mkdir(parents=True)
    (folder / "library" / SONG_A / "meta.json").write_text("{}", "utf-8")
    (folder / "desktop.py").touch()
    (folder / "VERSION").write_text(version + "\n", "utf-8")


def _original(tmp_path, moved=None, kind="library"):
    """裝在預設位置的假原版；moved 是它的設定裡搬過去的歌曲庫（kind="library"）或模型。"""
    folder = tmp_path / "appdata" / "LeihuLiantai"
    _installed(folder, "2.4.4")
    if moved:
        (folder / "config.json").write_text(json.dumps({f"{kind}_dir": str(moved)}), "utf-8")
    return folder


def _refuses_adopt(P, *paths):
    for path in paths:
        with pytest.raises(P.UserError, match="原版雷虎練唱台正在用"):
            P.adopt_storage(str(path))
    assert not P.CONFIG_PATH.exists()


@pytest.mark.parametrize("relative", [False, True], ids=["絕對路徑", "相對路徑"])
def test_adopt_refuses_the_original_library(storage, tmp_path, relative):
    """原版的歌曲庫（在它的資料夾裡，或它搬到別處的）接用後兩邊會改同一批檔案。"""
    P, lib, *_ = storage
    moved = _external(tmp_path)
    original = tmp_path / "appdata" / "LeihuLiantai"
    _original(tmp_path, os.path.relpath(moved, original) if relative else moved)   # 相對路徑以原版資料夾為準
    _refuses_adopt(P, original, original / "library", moved.parent)
    assert lib == P.LIB


def test_adopt_refuses_original_library_behind_a_junction(storage, tmp_path):
    """原版的 library 是連到別處的連結（mklink /J）、設定裡沒有 library_dir。"""
    winapi = pytest.importorskip("_winapi")
    P, *_ = storage
    original = _original(tmp_path)
    real = tmp_path / "Music" / "library"
    real.parent.mkdir()
    (original / "library").rename(real)
    winapi.CreateJunction(str(real), str(original / "library"))
    _refuses_adopt(P, original, original / "library", real)


@pytest.mark.skipif(sys.platform != "win32", reason="\\\\?\\ 是 Windows 的路徑寫法")
def test_adopt_refuses_original_library_written_as_long_path(storage, tmp_path):
    P, *_ = storage
    moved = _external(tmp_path)
    original = _original(tmp_path, moved)
    _refuses_adopt(P, f"\\\\?\\{moved}", f"\\\\?\\{original / 'library'}")


def test_adopt_refuses_original_library_moved_into_own_folder(storage, tmp_path, monkeypatch):
    """原版把歌曲庫搬到這份的預設歌曲庫：要先比原版的，才輪到豁免自己的。"""
    P, *_ = storage
    moved = tmp_path / "app" / "library"   # app＝這份練唱台的資料夾
    (moved / SONG_A).mkdir(parents=True)
    (moved / SONG_A / "meta.json").write_text("{}", "utf-8")
    monkeypatch.setattr(P, "DEFAULT_LIB", moved)
    _original(tmp_path, moved)
    _refuses_adopt(P, moved)


def test_adopt_own_default_library_under_an_original(storage, tmp_path, monkeypatch):
    """這份裝在原版資料夾底下：自己的預設歌曲庫照樣可以接用。"""
    P, *_ = storage
    original = tmp_path / "KTV"
    _installed(original, "2.4.4")
    _installed(original / "Fork", "2.4.4.1")
    own = original / "Fork" / "library"
    monkeypatch.setattr(P, "DEFAULT_LIB", own)
    assert P.adopt_storage(str(own))["library"] == str(own)


@pytest.mark.parametrize("case", ["原版資料夾", "設定指到、還不存在", "設定指到、空的", "沒設、原版的是連結"])
@pytest.mark.parametrize("kind", ["library", "models"])
def test_move_refuses_where_the_original_keeps_it(storage, tmp_path, kind, case):
    """搬進原版的歌曲庫或模型位置，兩邊會共用同一批檔案；原版那裡是空的、還不存在也一樣。"""
    P, lib, models, _tgt = storage
    moved = tmp_path / "Music" / kind
    linked = case == "沒設、原版的是連結"
    if linked or case == "設定指到、空的":
        moved.mkdir(parents=True)
    original = _original(tmp_path, None if linked else moved, kind)
    shutil.rmtree(original / "library")
    if linked:
        pytest.importorskip("_winapi").CreateJunction(str(moved), str(original / kind))
    label = {"library": "歌曲庫", "models": "模型"}[kind]
    with pytest.raises(P.UserError, match=f"{label}的新位置和原版雷虎練唱台"):
        P.move_storage(str(original if case == "原版資料夾" else moved.parent), [kind], lambda *a: None)
    assert (lib, models) == (P.LIB, P.MODELS) and not P.CONFIG_PATH.exists()


@pytest.mark.parametrize("key, theirs, kind, target", [
    ("library", "ext/library", "library", "ext/library"),             # 目的地在原版歌曲庫裡
    ("library", "outer/library/sub", "library", "outer"),             # 目的地包住原版（還不存在的）歌曲庫
    ("library", "ext/songs", "models", "ext/songs"),                  # 模型搬進原版歌曲庫裡
    ("models", "ext/models", "library", "ext/models"),                # 歌曲庫搬進原版模型資料夾裡
    ("library", "NonExist/library", "library", "NonExist/ghost/.."),  # 「..」的寫法
    ("library", "NonExist/library", "library", "NonExist."),          # Windows 寫檔時去掉結尾的點
    ("library", "outer/library/sub", "library", "outer/ghost/.."),    # 「..」＋包住：resolve 過的路徑只比一個方向
], ids=["在裡面", "包住", "模型進歌曲庫", "歌曲庫進模型", "點點", "結尾的點", "點點＋包住"])
def test_move_refuses_overlap_with_the_original(storage, tmp_path, key, theirs, kind, target):
    P, *_ = storage
    _original(tmp_path, tmp_path / theirs, key)
    with pytest.raises(P.UserError, match="正在用的資料夾重疊"):
        P.move_storage(str(tmp_path / target), [kind], lambda *a: None)
    assert not P.CONFIG_PATH.exists()


def test_adopt_refuses_original_folder_holding_songs_itself(storage, tmp_path):
    """歌曲直接放在原版資料夾裡：選的就是原版資料夾本身。"""
    P, *_ = storage
    custom = tmp_path / "KTV"
    _installed(custom, "2.4.4")
    shutil.rmtree(custom / "library")
    (custom / SONG_A).mkdir()
    (custom / SONG_A / "meta.json").write_text("{}", "utf-8")
    _refuses_adopt(P, custom)


@pytest.mark.parametrize("kind, points", [("library", "."), ("models", "."), ("library", "sub"), ("library", "..")],
                         ids=["歌曲庫", "模型", "指到裡面", "指到上層"])
def test_old_location_the_original_points_at_is_not_deleted(storage, tmp_path, kind, points):
    """Fork 搬走後舊位置的檔案沒人改過，但原版的設定指到這裡：刪掉就是刪原版的。"""
    P, lib, models, tgt = storage
    old = {"library": lib, "models": models}[kind]
    before = _files(old)
    P.move_storage(str(tgt), [kind], lambda *a: None)
    _original(tmp_path, old / points, kind)
    assert P.storage_info()["old"] == []
    with pytest.raises(P.UserError, match="還在用這裡的檔案"):
        P.delete_old_storage(str(old))
    assert _files(old) == before


@pytest.mark.parametrize("name", ["config.json", "VERSION"])
def test_original_that_cannot_be_read_is_not_treated_as_safe(storage, tmp_path, monkeypatch, name):
    """原版的設定被防毒、備份程式鎖住：不知道它用哪個資料夾，不能當成沒有重疊，不然會刪到原版的歌曲庫。"""
    P, lib, _models, tgt = storage
    before = _files(lib)
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    original = _original(tmp_path, lib)
    assert P.adopt_storage(str(tgt))["library"] == str(tgt / "library")
    config, real, fails = P.CONFIG_PATH.read_bytes(), Path.read_text, [10 ** 9]

    def locked(self, *a, **k):
        if self == original / name and fails[0] > 0:
            fails[0] -= 1
            raise PermissionError(13, "使用中")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", locked)
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    assert P.storage_info()["old"] == []
    for go in (lambda: P.delete_old_storage(str(lib)), lambda: P.adopt_storage(str(tgt)),
               lambda: P.move_storage(str(tmp_path / "別處"), ["library"], lambda *a: None)):
        with pytest.raises(P.UserError, match="讀不到原版"):
            go()
    assert _files(lib) == before and P.CONFIG_PATH.read_bytes() == config
    fails[0] = 3   # 只鎖一下：等一下就讀得到
    with pytest.raises(P.UserError, match="還在用這裡的檔案"):
        P.delete_old_storage(str(lib))
    assert _files(lib) == before


def test_old_default_locations_can_be_deleted_with_original_installed(storage, tmp_path):
    """原版用預設設定：Fork 搬離自己的預設位置後照樣刪得掉舊的。"""
    P, lib, models, tgt = storage
    _original(tmp_path)
    P.move_storage(str(tgt), ["library", "models"], lambda *a: None)
    assert set(P.storage_info()["old"]) == {str(lib), str(models)}
    for old in (lib, models):
        P.delete_old_storage(str(old))
        assert not old.exists()


@pytest.mark.parametrize("version, own", [("2.4.3.5", False), ("2.4.4", True)], ids=["早期 fork 資料夾", "原版底下的自己預設位置"])
@pytest.mark.parametrize("kind, attr", [("library", "LIB"), ("models", "MODELS")])
def test_move_still_allows_old_fork_folder_and_own_default(storage, tmp_path, monkeypatch, kind, attr, version, own):
    P, *_ = storage
    folder = tmp_path / "KTV"
    _installed(folder, version)
    shutil.rmtree(folder / "library")
    dest = folder / "Fork" if own else folder
    if own:
        monkeypatch.setattr(P, f"DEFAULT_{attr}", dest / kind)
    P.move_storage(str(dest), [kind], lambda *a: None)
    assert dest / kind == getattr(P, attr)


@pytest.mark.parametrize("own", ["library", "models"])
def test_original_installed_inside_own_default_folder_is_refused(storage, own):
    """只豁免自己的預設資料夾本身：裝在它底下的原版照樣不能接用、不能搬進去。"""
    P, lib, models, _tgt = storage
    other = {"library": lib, "models": models}[own] / "Original"
    _installed(other, "2.4.4")
    _refuses_adopt(P, other, other / "library")
    kind = "models" if own == "library" else "library"   # 同一種搬進自己裡面，會先被「新位置不能在原本的資料夾裡面」擋下
    with pytest.raises(P.UserError, match="正在用的資料夾重疊"):
        P.move_storage(str(other), [kind], lambda *a: None)


@pytest.mark.parametrize("version", ["2.4.4", "1.6"])
def test_adopt_refuses_original_installed_under_own_folder(storage, tmp_path, version):
    """只豁免自己的預設歌曲庫：裝在這份資料夾底下的原版照擋（上游早期版號是 2 段）。"""
    P, *_ = storage
    other = tmp_path / "app" / "Original"
    _installed(other, version)
    _refuses_adopt(P, other, other / "library")


def test_adopt_refuses_custom_original_whose_library_is_a_junction(storage, tmp_path):
    """原版裝在自訂資料夾，library 連到別處：照使用者選的路徑看得出是它的。"""
    winapi = pytest.importorskip("_winapi")
    P, *_ = storage
    custom = tmp_path / "KTV"
    _installed(custom, "2.4.4")
    real = tmp_path / "Music" / "library"
    real.parent.mkdir()
    (custom / "library").rename(real)
    winapi.CreateJunction(str(real), str(custom / "library"))
    _refuses_adopt(P, custom, custom / "library")


def test_adopt_refuses_junction_into_custom_original(storage, tmp_path):
    """從別處連到自訂資料夾原版的 library：照實際位置看得出是它的。"""
    winapi = pytest.importorskip("_winapi")
    P, *_ = storage
    custom = tmp_path / "KTV"
    _installed(custom, "2.4.4")
    link = tmp_path / "shortcut"
    winapi.CreateJunction(str(custom / "library"), str(link))
    _refuses_adopt(P, link)


def _dangling(winapi, target, link):
    """link 是連結，指到的 target 還不存在。"""
    target.mkdir(parents=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    winapi.CreateJunction(str(target), str(link))
    target.rmdir()


def test_overlap_is_seen_through_links_to_folders_not_there_yet(storage, tmp_path):
    """連結指到的資料夾還不存在（外接硬碟上的還沒建）：之後建好就是同一個，兩個方向都要擋。"""
    winapi = pytest.importorskip("_winapi")
    P, *_ = storage
    original = _original(tmp_path)
    shutil.rmtree(original / "library")
    real = tmp_path / "Music" / "library"
    _dangling(winapi, real, original / "library")   # 原版的是連結，這份要搬進它指到的位置裡
    with pytest.raises(P.UserError, match="正在用的資料夾重疊"):
        P.move_storage(str(real), ["models"], lambda *a: None)
    assert not P._original_uses(tmp_path / "Music" / "別的")

    (original / "config.json").write_text(json.dumps({"library_dir": str(tmp_path / "Real" / "library" / "sub")}), "utf-8")
    link = tmp_path / "D" / "library"
    _dangling(winapi, tmp_path / "Real" / "library", link)   # 這份的目的地是連結，指到的位置包住原版的
    assert P._original_uses(link) and not P._original_uses(tmp_path / "D" / "models")


def test_links_pointing_at_each_other_do_not_crash(storage, tmp_path):
    winapi = pytest.importorskip("_winapi")
    P, lib, *_ = storage
    a, b = tmp_path / "loop1", tmp_path / "loop2"
    _dangling(winapi, b, a)
    winapi.CreateJunction(str(a), str(b))
    with pytest.raises((OSError, RuntimeError)):
        a.resolve(strict=True)
    _original(tmp_path, a / "library")
    assert P._original_uses(a / "library") and not P._original_uses(tmp_path / "別處")
    assert not P._inside(a, lib) and not P._inside(lib, a)


def test_adopt_refusal_says_where_to_copy(storage, tmp_path, monkeypatch):
    """複製到這份正在用的歌曲庫；正在用的就是原版的（以前接用過）就改指預設位置。"""
    P, lib, *_ = storage   # lib 同時是目前和預設的歌曲庫
    library = _original(tmp_path) / "library"
    moved_to = tmp_path / "songs"
    monkeypatch.setattr(P, "LIB", moved_to)
    with pytest.raises(P.UserError) as e:
        P.adopt_storage(str(library))
    assert f"複製到 {moved_to}，同名的資料夾不要覆蓋。" in str(e.value)
    monkeypatch.setattr(P, "LIB", library)
    with pytest.raises(P.UserError) as e:
        P.adopt_storage(str(library))
    assert f"複製到 {lib}，" in str(e.value) and "再到「儲存位置」接用它" in str(e.value)


def test_adopt_early_fork_library(storage, tmp_path):
    """早期 fork 和原版用同一個資料夾（VERSION 4 段）：說明頁教人直接選它的 library，搬過位置的也一樣。"""
    P, *_ = storage
    old = tmp_path / "appdata" / "LeihuLiantai"
    _installed(old, "2.4.3.5")
    moved = _external(tmp_path)
    (old / "config.json").write_text(json.dumps({"library_dir": str(moved)}), "utf-8")
    for path in (old / "library", moved):
        assert P.adopt_storage(str(path))["library"] == str(path)


@pytest.mark.parametrize("used", [True, False], ids=["原版在用", "複製來的"])
def test_adopt_takes_models_only_when_the_original_does_not_use_them(storage, tmp_path, monkeypatch, used):
    """歌曲庫不是原版的、旁邊的模型是原版正在用的：只換歌曲庫。"""
    P, _lib, models, _tgt = storage
    uses = P._original_uses

    def unlocked(p):   # 原版的檔案被鎖住時要等幾秒：不能鎖著設定等
        assert not P.CONFIG_LOCK._is_owned()
        return uses(p)
    monkeypatch.setattr(P, "_original_uses", unlocked)
    x = tmp_path / "X"
    (x / "library" / SONG_A).mkdir(parents=True)
    (x / "library" / SONG_A / "meta.json").write_text("{}", "utf-8")
    (x / "models" / "uvr").mkdir(parents=True)
    _original(tmp_path, (x if used else tmp_path / "elsewhere") / "models", "models")
    out = P.adopt_storage(str(x))
    assert x / "library" == P.LIB
    assert (models if used else x / "models") == P.MODELS
    assert ("models" in out) is not used


def test_adopt_storage_switches_library_and_models(storage, tmp_path):
    P, _lib, _models, _tgt = storage
    root = tmp_path / "from-old-pc"
    (root / "library" / SONG_A).mkdir(parents=True)
    (root / "library" / SONG_A / "meta.json").write_text(json.dumps({"id": SONG_A, "title": "舊電腦"}), "utf-8")
    (root / "models" / "uvr").mkdir(parents=True)
    out = P.adopt_storage(f'"{root}"')   # 從檔案總管複製的路徑會帶引號
    assert out == {"library": str(root / "library"), "songs": 1, "models": str(root / "models")}
    cfg = json.loads(P.CONFIG_PATH.read_text("utf-8"))
    assert cfg["library_dir"] == str(root / "library") and cfg["models_dir"] == str(root / "models")
    assert (root / "library", root / "models") == (P.LIB, P.MODELS)
    assert [s["id"] for s in P.list_songs()] == [SONG_A]


def test_adopt_storage_library_folder_itself(storage, tmp_path):
    P, *_ = storage
    lib2 = tmp_path / "songs-only"
    (lib2 / SONG_B).mkdir(parents=True)
    (lib2 / SONG_B / "meta.json").write_text(json.dumps({"id": SONG_B}), "utf-8")
    out = P.adopt_storage(str(lib2))
    assert out == {"library": str(lib2), "songs": 1}
    assert "models_dir" not in json.loads(P.CONFIG_PATH.read_text("utf-8"))
    assert lib2 == P.LIB


def test_adopt_storage_without_models(storage, tmp_path):
    P, *_ = storage
    root = tmp_path / "usb"   # 外接硬碟只複製了歌曲庫
    (root / "library" / SONG_A).mkdir(parents=True)
    (root / "library" / SONG_A / "meta.json").write_text(json.dumps({"id": SONG_A}), "utf-8")
    assert P.adopt_storage(str(root)) == {"library": str(root / "library"), "songs": 1}
    assert "models_dir" not in json.loads(P.CONFIG_PATH.read_text("utf-8"))   # 不能指到不存在的模型資料夾
