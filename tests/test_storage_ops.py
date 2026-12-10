"""review-refactor-dimensions.md T3：搬移、刪除舊位置、接用歌曲庫的成功路徑真的跑一次（不換成 lambda）。

設定檔、歌曲庫、模型都放在 tmp_path；move_storage／adopt_storage 改掉的 P.LIB、P.MODELS 由 monkeypatch 還原。"""

from __future__ import annotations

import json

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
