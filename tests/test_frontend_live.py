"""review-refactor-dimensions.md F5：錄音上傳遇到搬移中。

F5：錄音上傳遇到「搬移中」要等搬完再送，不能丟掉（前端靠伺服器訊息開頭認出）。
主畫面的其他項目（F2、F4、F6–F12、F15）已移到 frontend/scripts/check-*.mts 和 tests/e2e（舊前端已移除）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "frontend" / "src" / "lib" / "api.ts").read_text("utf-8")


# ---------------------------------------------------------------- F5


def test_take_upload_recognises_the_servers_moving_message(app_module, monkeypatch):
    """前端靠訊息開頭認出「搬移中被擋」；伺服器改了訊息，搬移中唱完的錄音又會被丟掉。"""
    import pipeline as P

    prefix = re.search(r'e\.message\.startsWith\("([^"]+)"\)', API).group(1)
    monkeypatch.setitem(P.STORAGE, "moving", True)
    with pytest.raises(P.UserError) as ei, P.library_writer(wait=False):
        pass
    assert str(ei.value).startswith(prefix)
    assert app_module.app.test_client().post("/api/songs/x/takes").get_json()["error"].startswith(prefix)
