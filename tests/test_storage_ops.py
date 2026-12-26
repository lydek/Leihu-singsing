"""review-refactor-dimensions.md T3：搬移、刪除舊位置、接用歌曲庫的成功路徑真的跑一次（不換成 lambda）。

設定檔、歌曲庫、模型都放在 tmp_path；move_storage／adopt_storage 改掉的 P.LIB、P.MODELS 由 monkeypatch 還原。"""

from __future__ import annotations

import json
import sys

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
    mine = ["lyrics.part2.lrc", "notes.partial.txt", "a.partner", "x.part1.rar", "tmp.txt"]
    temp = ["v.mp4.part", "v.f137.mp4.part-Frag3", "v.f137.mp4.part-Frag3.part", "meta.json.0a1b2c3d.tmp"]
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
    (tmp_path / "library" / SONG_A).mkdir(parents=True)
    (tmp_path / "library" / SONG_A / "meta.json").write_text("{}", "utf-8")
    (tmp_path / "desktop.py").touch()
    monkeypatch.setattr(P, "ROOT", tmp_path)
    monkeypatch.setattr(P, "LIB", tmp_path / "library")
    monkeypatch.setattr(P, "DEFAULT_LIB", tmp_path / "library")
    P.move_storage(str(tgt), ["library"], lambda *a: None)
    assert P.storage_info()["old"] == [str(tmp_path / "library")]
    P.delete_old_storage(str(tmp_path / "library"))
    assert not (tmp_path / "library").exists()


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
