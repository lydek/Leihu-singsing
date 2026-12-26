"""第 2 批：M7 與 9 的試聽檔。評分、Claude 建議、試聽在處理期間錄音被刪掉，
不能再寫回 JSON 或 wav，不然留下孤兒檔（錄音清單裡出現沒有錄音檔的紀錄）。"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID, TID = "taketest01", "20261123-1200-abcd"


@pytest.fixture
def take(app_module):
    import soundfile as sf

    import pipeline as P

    d = P.LIB / SID
    td = d / "takes"
    td.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "t"}), "utf-8")
    (td / f"{TID}.json").write_text(json.dumps({"id": TID, "status": "scoring", "acc": 0.5, "mean": 0.0,
                                                "spread": 0.0, "key": 0, "speed": 1.0}), "utf-8")
    sf.write(str(td / f"{TID}.wav"), np.zeros(1600, dtype=np.float32), 16000)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _delete(app_module):
    assert app_module.app.test_client().delete(f"/api/songs/{SID}/takes/{TID}").status_code == 200


def _leftovers(d):
    return sorted(p.name for p in (d / "takes").iterdir())


def test_claude_coach_does_not_recreate_deleted_take(app_module, take, monkeypatch):
    """M7：等 Claude 回覆期間錄音被刪掉，建議照樣回傳（已經付費），但不寫回 JSON。"""
    import claude_api as C

    def ask_text(*a, **k):
        _delete(app_module)
        return "多練高音", {"cost": 0}

    monkeypatch.setattr(C, "ask_text", ask_text)
    r = app_module.app.test_client().post(f"/api/songs/{SID}/claude/coach", json={"take": TID})
    assert r.status_code == 200
    assert r.get_json()["text"] == "多練高音"
    assert _leftovers(take) == []

def test_batch_delete_removes_all_take_files(app_module, take):
    """批次刪除和單筆刪除刪掉同樣的檔案（JSON、錄音、暫存人聲、試聽檔）。"""
    td = take / "takes"
    (td / f"{TID}.vocal_v2_1_light.wav").write_bytes(b"x")
    (td / f"{TID}.preview.wav").write_bytes(b"x")
    r = app_module.app.test_client().post(f"/api/songs/{SID}/takes/delete", json={"ids": [TID]})
    assert r.get_json() == {"deleted": 1}
    assert _leftovers(take) == []
