"""review-refactor-dimensions.md 的 S1、S3：接用別人的歌曲庫時，資料夾裡的 JSON 不可信。
S3：歌曲、錄音的編號會被拿來拼 API 網址，一律用資料夾名、檔名，不用 JSON 裡的 id。
S1：錄音的 key、offset 不能原樣放進 innerHTML。"""

from __future__ import annotations

import json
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


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    td = d / "takes"
    td.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": EVIL_SONG_ID, "title": "t", "created": 1}), "utf-8")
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
    listed = [m for m in c.get("/api/songs").get_json() if m.get("title") in ("t", "壞")]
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


# ---------------------------------------------------------------- S1：key、offset 不能原樣進 innerHTML

_DOM_STUBS = """
const html = [];
function node() {
  const n = { set innerHTML(v) { html.push(v); }, get innerHTML() { return ""; },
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
    start = js.index(f"function {name}(")
    return js[start:js.index("\n}\n", start) + 3]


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
    assert len(html) >= 2 and not any("<img" in h for h in html)
