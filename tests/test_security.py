"""C 組的安全與防止資料遺失修正：M4、M5、config／歌單壞檔、O12、O13、O14。"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------- config.json、setlist.json 壞掉不能被覆寫


@pytest.fixture
def config(app_module):
    import pipeline as P

    yield P
    for f in [P.CONFIG_PATH, *P.CONFIG_PATH.parent.glob("config.json.*.bad")]:
        f.unlink(missing_ok=True)


def test_corrupt_config_is_not_logged(config):
    P = config
    log = P.DATA / "logs" / "lyrics.log"
    P.CONFIG_PATH.write_text('{"anthropic_key": "sk-secret-123", 壞', "utf-8")
    P.save_config({"a": 1})
    assert "sk-secret-123" not in (log.read_text("utf-8") if log.exists() else "")  # log 不能有壞檔內容（金鑰）
