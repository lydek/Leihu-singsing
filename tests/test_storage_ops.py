"""review-refactor-dimensions.md T3：搬移、刪除舊位置、接用歌曲庫的成功路徑真的跑一次（不換成 lambda）。

設定檔、歌曲庫、模型都放在 tmp_path；move_storage／adopt_storage 改掉的 P.LIB、P.MODELS 由 monkeypatch 還原。"""

from __future__ import annotations

import json

import pytest

SONG_A, SONG_B = "opstest001", "opstest002"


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


def _external(tmp_path):
    """原版把歌曲庫搬到程式資料夾以外：旁邊沒有程式檔，看不出是誰的。"""
    ext = tmp_path / "Music" / "library"
    (ext / SONG_A).mkdir(parents=True)
    (ext / SONG_A / "meta.json").write_text("{}", "utf-8")
    return ext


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
