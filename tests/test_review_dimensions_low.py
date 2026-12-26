"""review-refactor-dimensions.md 的低嚴重度項目：S5、S7、S8、A6、A7。"""

from __future__ import annotations

import pytest

# ---- S6：設定 API 收到的歌詞辨識模型、直播軟體清單要先檢查 ----

@pytest.fixture
def cfg_client(app_module, monkeypatch):
    import pipeline as P

    saved = []
    monkeypatch.setattr(P, "save_config", lambda cfg: saved.append(dict(cfg)))
    return app_module.app.test_client(), saved


@pytest.mark.parametrize("value", ["large-v3-turbo", "large-v3", "medium", "small", ""])
def test_whisper_model_from_the_settings_page_is_accepted(cfg_client, value):
    client, saved = cfg_client
    assert client.post("/api/config", json={"whisper_model": value}).status_code == 200
    assert saved[-1]["whisper_model"] == value   # 空字串：設定檔裡手動填了別的，下拉選單對不到時送出的值（照舊用預設）
