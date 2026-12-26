"""上游 2.4.3 同步：新行為和 fork 的調整（docs/refactor-port-plan.md 3.21「v2.4.3 同步」）。"""

from __future__ import annotations

import json
import shutil

import pytest
from test_upstream_242 import claude_reply, heard

SID = "upstr24301"
CHECK = {"lines": [{"line": 0, "reasons": ["長音"], "low": [0]}, {"line": 1, "reasons": [], "low": [1]}],
         "texts": ["第一句", "第二句"]}


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t", "steps": {"import": True}}), "utf-8")
    heard(d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


def _mms(lines):
    return [{"t": 1.0 + 4 * i, "text": t, "chars": [(0, 1.0 + 4 * i)]} for i, t in enumerate(lines)]


def test_local_align_job_falls_back_and_clears_the_old_check_list(song, monkeypatch):
    import pipeline as P

    P.save_check(song, CHECK["lines"], CHECK["texts"])

    def broken(*a, **k):
        raise RuntimeError("模型下載失敗")

    monkeypatch.setattr(P, "mms_align_lines", broken)
    P.local_align_job(SID, ["第一句", "第二句"])(lambda *a: None)
    assert P.read_meta(song)["align_method"] == "words" and not (song / P.CHECK_FILE).exists()


def test_claude_align_uses_forced_alignment_for_sung_lines(song, client, monkeypatch):
    import claude_api as C
    import pipeline as P

    reply = claude_reply()
    reply["lines"][1]["sung"] = False
    seen = []
    monkeypatch.setattr(C, "ask_tool", lambda *a, **k: (reply, {}))
    monkeypatch.setattr(P, "mms_align_lines", lambda d, lines, skip=(), **k: seen.append(skip) or (_mms(lines), []))
    r = client.post(f"/api/songs/{SID}/claude/align", json={"text": "第一句\n第二句"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [[1]] and "第 2 句" in r.get_json()["note"]
    assert "[00:05.00]" in r.get_json()["lrc"]   # fork：沒唱的句子也用強制對齊內插的時間
    assert P.read_meta(song)["align_method"] == "claude+mms" and (song / P.CHECK_FILE).exists()
