"""review-refactor-dimensions.md F5：錄音上傳遇到搬移中。

F5：錄音上傳遇到「搬移中」要等搬完再送，不能丟掉（前端靠伺服器訊息開頭認出）。
主畫面的其他項目（F2、F4、F6–F12、F15）已移到 frontend/scripts/check-*.mts 和 tests/e2e（舊前端已移除）。
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "frontend" / "src" / "lib" / "api.ts").read_text("utf-8")


# ---------------------------------------------------------------- F5


def test_take_upload_recognises_the_servers_moving_message(app_module, monkeypatch):
    """前端靠訊息開頭認出「搬移中被擋」；伺服器改了訊息，搬移中唱完的錄音又會被丟掉。"""
    import pipeline as P

    known = re.compile(re.search(r"/(\^[^/]+)/\.test\(e\.message\)", API).group(1))
    monkeypatch.setitem(P.STORAGE, "moving", True)
    with pytest.raises(P.UserError) as ei, P.library_writer(wait=False):
        pass
    assert known.match(str(ei.value))
    client = app_module.app.test_client()
    assert known.match(client.post("/api/songs/x/takes").get_json()["error"])
    monkeypatch.setitem(P.STORAGE, "moving", False)   # 安裝更新中也一樣
    monkeypatch.setitem(P.STORAGE, "installing", True)
    monkeypatch.setattr(P, "song_dir", lambda sid: None)
    r = client.post("/api/songs/x/takes", data={"file": (io.BytesIO(b"RIFF"), "t.wav")}, content_type="multipart/form-data")
    assert known.match(r.get_json()["error"])
