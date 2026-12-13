"""review-refactor-dimensions.md 的 S1、S3：接用別人的歌曲庫時，資料夾裡的 JSON 不可信。
S3：歌曲、錄音的編號會被拿來拼 API 網址，一律用資料夾名、檔名，不用 JSON 裡的 id。
S1：錄音的 key、offset 不能原樣放進 innerHTML。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
node = shutil.which("node")

SID, TID = "dimtest001", "20261210-1200-abcd"
EVIL_SONG_ID = "../jobs/pause-all?"
EVIL_TAKE_ID = "../../../jobs/pause-all?"
XSS = '<img src=x onerror="alert(1)">'
TITLE = "dimtest 歌名"


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    td = d / "takes"
    td.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": EVIL_SONG_ID, "title": TITLE, "created": 1}), "utf-8")
    (td / f"{TID}.json").write_text(json.dumps({"id": EVIL_TAKE_ID, "status": "done", "created": 1,
                                                "key": XSS, "speed": 1.0, "offset": XSS}), "utf-8")
    (td / "bad name.json").write_text(json.dumps({"id": "x", "status": "done", "created": 2}), "utf-8")
    bad = P.LIB / "Bad Folder"
    bad.mkdir(exist_ok=True)
    (bad / "meta.json").write_text(json.dumps({"id": "../jobs/pause-all?", "title": "壞"}), "utf-8")
    yield d
    shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(bad, ignore_errors=True)


# ---------------------------------------------------------------- S3：編號用資料夾名、檔名


def test_song_id_comes_from_folder_name(app_module, song):
    c = app_module.app.test_client()
    listed = [m for m in c.get("/api/songs").get_json() if m.get("title") in (TITLE, "壞")]
    assert [m["id"] for m in listed] == [SID]   # 資料夾名不是合法編號的不列出來（本來就開不了）
    assert c.get(f"/api/songs/{SID}").get_json()["id"] == SID


def test_read_meta_forces_folder_id(app_module, song):
    import pipeline as P

    assert P.read_meta(song)["id"] == SID   # 伺服器端也有用 meta["id"] 找資料夾的地方（separation.py）


def test_take_id_comes_from_file_name(app_module, song):
    c = app_module.app.test_client()
    takes = c.get(f"/api/songs/{SID}").get_json()["takes"]
    assert [t["id"] for t in takes] == [TID]   # 檔名不是合法錄音編號的略過
    assert c.get(f"/api/songs/{SID}/takes/{TID}").get_json()["id"] == TID


def test_corrupt_take_json_is_user_error(app_module, song):
    (song / "takes" / f"{TID}.json").write_text("{壞掉", "utf-8")
    r = app_module.app.test_client().get(f"/api/songs/{SID}/takes/{TID}")
    assert r.status_code == 400 and "錄音資料損壞" in r.get_json()["error"]


@pytest.mark.skipif(os.name != "nt", reason="只有不分大小寫的檔案系統開得了")
def test_uppercase_folder_still_listed(app_module):
    import pipeline as P

    d = P.LIB / "DIMTEST004"
    d.mkdir(exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": "dimtest004", "title": "大寫"}), "utf-8")
    try:
        c = app_module.app.test_client()
        assert [m["id"] for m in c.get("/api/songs").get_json() if m.get("title") == "大寫"] == ["dimtest004"]
        assert c.get("/api/songs/dimtest004").status_code == 200   # 修改前用 JSON 裡的小寫 id 開得了，不能變成藏起來
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_adopt_counts_only_valid_song_folders(app_module, tmp_path, monkeypatch):
    import pipeline as P

    monkeypatch.setattr(P, "save_config", lambda cfg: pytest.fail("不該接用"))   # 修正被改回時不要真的換掉歌曲庫
    (tmp_path / "Bad Folder").mkdir()
    (tmp_path / "Bad Folder" / "meta.json").write_text("{}", "utf-8")
    with pytest.raises(P.UserError, match="找不到任何歌曲"):
        P.adopt_storage(str(tmp_path))   # 列不出來的資料夾不算歌，不能接用成功卻是空的歌曲庫


# ---------------------------------------------------------------- 同一個信任邊界：壞掉的資料不能讓整個歌曲庫打不開


@pytest.fixture
def odd_songs(app_module):
    import pipeline as P

    made = []
    def mk(sid, meta, takes=()):
        d = P.LIB / sid
        (d / "takes").mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(meta, "utf-8")
        for i, t in enumerate(takes):
            (d / "takes" / f"20261210-1200-000{i}.json").write_text(json.dumps(t), "utf-8")
        made.append(d)
    yield mk
    for d in made:
        shutil.rmtree(d, ignore_errors=True)


def test_odd_meta_and_take_values_do_not_break_library(app_module, odd_songs):
    odd_songs("dimtest005", "[]")
    odd_songs("dimtest006", json.dumps({"title": "怪值", "created": "x"}),
              [{"created": "x", "acc": "x"}, {"created": 5, "acc": 0.5}])
    odd_songs("dimtest007", json.dumps({"title": "正常", "created": 1}))
    c = app_module.app.test_client()
    r = c.get("/api/songs")
    assert r.status_code == 200
    ids = {m["id"] for m in r.get_json()}
    assert {"dimtest005", "dimtest006", "dimtest007"} <= ids
    assert next(m for m in r.get_json() if m["id"] == "dimtest006")["best"] == 0.5
    assert c.get("/api/songs/dimtest006").status_code == 200


def test_nan_values_keep_library_json_valid(app_module, odd_songs):
    odd_songs("dimtest008", '{"title": "NaN 歌", "created": NaN, "peak_db": -Infinity}',
              [{"created": 1, "acc": float("nan")}, {"created": 2, "acc": 0.5}])
    c = app_module.app.test_client()
    for url in ("/api/songs", "/api/songs/dimtest008", "/api/songs/dimtest008/takes/20261210-1200-0000"):
        r = c.get(url)
        assert r.status_code == 200, url
        json.loads(r.get_data(as_text=True), parse_constant=lambda x, u=url: pytest.fail(f"{u} 輸出 {x}"))   # 前端 JSON.parse 不接受
    assert next(m for m in c.get("/api/songs").get_json() if m["id"] == "dimtest008")["best"] == 0.5


def test_overflowing_numbers_keep_library_json_valid(app_module, odd_songs):
    """1e309 這種溢位的數字不會經過 parse_constant，json.loads 直接變成 inf，jsonify 照樣輸出 Infinity。"""
    import pipeline as P

    odd_songs("dimtest010", '{"title": "溢位", "created": 1e309, "lufs": -1e309}', [{"created": 2, "acc": 0.5}])
    take = P.LIB / "dimtest010" / "takes" / "20261210-1200-0000.json"
    take.write_text('{"created": 1, "acc": 1e999, "offset": -1e999}', "utf-8")
    # 1.6.1 以前疊在一起的壞檔走修復那條路，也要一樣處理
    odd_songs("dimtest011", '{"id": "x", "title": "疊在一起", "created": 1e309}{"id": "x"}')
    c = app_module.app.test_client()
    for url in ("/api/songs", "/api/songs/dimtest010", "/api/songs/dimtest010/takes/20261210-1200-0000",
                "/api/songs/dimtest011"):
        r = c.get(url)
        assert r.status_code == 200, url
        json.loads(r.get_data(as_text=True), parse_constant=lambda x, u=url: pytest.fail(f"{u} 輸出 {x}"))
    assert P.read_meta(P.LIB / "dimtest011")["title"] == "疊在一起"


def test_odd_field_types_do_not_break_library_or_batch(app_module, odd_songs):
    import pipeline as P

    odd_songs("dimtest009", json.dumps({"title": 5, "artist": ["a"], "created": "x", "last_opened": "x",
                                        "sung": "x", "lufs": "x", "steps": "x", "notes": ["ok", 3]}))
    odd_songs("dimtest010", json.dumps({"title": "正常", "notes": "x", "created": 1}))
    c = app_module.app.test_client()
    songs = {m["id"]: m for m in c.get("/api/songs").get_json()}
    m = songs["dimtest009"]
    assert m["title"] == "5" and m["artist"] == "['a']" and m["notes"] == ["ok"] and songs["dimtest010"]["notes"] == []
    assert [P.usage_score(x) for x in songs.values()]   # 大量重新處理的排序：一首怪值不能讓整批失敗
    assert c.get("/api/songs/dimtest009").status_code == 200


def test_song_deleted_between_listing_and_reading_is_skipped(app_module, odd_songs):
    import pipeline as P

    odd_songs("dimtest011", "{}")
    (P.LIB / "dimtest011" / "meta.json").unlink()
    assert P._song_entry(P.LIB / "dimtest011") is None   # 原本回傳沒有 id 的空白歌，前端與 s["id"] 會壞


# ---------------------------------------------------------------- S1：key、offset 不能原樣進 innerHTML

_DOM_STUBS = """
const html = [];
function node() {
  const n = { set innerHTML(v) { html.push(v); }, get innerHTML() { return ""; },
              replaceChildren() { html.push(""); },   // 清空清單也記一筆，和以前的 innerHTML = "" 一樣
              prepend() {}, appendChild() {}, setAttribute() {}, dataset: {} };
  return n;
}
const document = { createElement: () => node() };
const $ = () => node();
const S = { song: { id: "s" }, take: null };
const TK = { on: false, picked: new Set() };
const syncTakeTools = () => {}, bindDelete = () => {};
const fmt = (t, dec = 1) => String(t);
const fmtKey = k => (k > 0 ? "+" : k < 0 ? "−" : "") + Math.abs(k);
"""


def _js_fn(js: str, name: str) -> str:
    from jsslice import js_fn

    return js_fn(js, name)


@pytest.mark.skipif(not node, reason="沒有 node")
def test_take_key_and_offset_are_not_html():
    js = (ROOT / "static" / "app.js").read_text("utf-8")
    t = json.dumps({"id": TID, "created": 1, "status": "done", "acc": 0.5, "mean": 1, "speed": 1,
                    "duration": 3, "key": XSS, "offset": XSS, "lines": []})
    code = (_DOM_STUBS + _js_fn(js, "renderTakes") + _js_fn(js, "renderTakeDetail")
            + f"const t = {t};\nrenderTakes([t]);\nS.take = t; renderTakeDetail();\n"
              "console.log(JSON.stringify(html));\n")
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    html = json.loads(r.stdout)
    assert len(html) == 3 and "已自動對齊" in html[2]   # 清單清空、一筆錄音、詳細資料（offset 那段）
    assert not any("<img" in h for h in html)
