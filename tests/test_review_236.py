"""2.3.6 同步後的審查（另一個審查者，2026-12-02）找到的問題。每段標題是報告的編號。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest
from test_upstream_235 import N

ROOT = Path(__file__).resolve().parents[1]
SID = "rev2360001"


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True}}), "utf-8")
    P.save_stem(d, "mix", np.full((2, N), 0.3, np.float32))
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 4：LIANTAI_DATA 相對路徑


def test_4_desktop_resolves_relative_data_dir_before_chdir(tmp_path):
    """相對路徑要照啟動時的工作目錄轉，不是程式資料夾（desktop 一 import 就 chdir 到程式資料夾）。"""
    out = tmp_path / "out.txt"
    code = (f"import os, sys; sys.path.insert(0, {str(ROOT)!r}); os.environ['LIANTAI_DATA'] = 'rel-data'\n"
            "try:\n    import desktop\nexcept BaseException:\n    pass\n"
            f"open({str(out)!r}, 'w', encoding='utf-8').write(os.environ['LIANTAI_DATA'])\n")
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=60, capture_output=True)
    assert Path(out.read_text("utf-8")) == (tmp_path / "rel-data").resolve()


# ---------------------------------------------------------------- 顯示卡一次做幾個工作


@pytest.mark.parametrize(("big", "most"), [(False, 1), (True, 2)])
def test_small_cards_run_one_gpu_task_at_a_time(app_module, monkeypatch, big, most):
    """第一首分離完就讓下一首開始（gpu_done），接著才對齊歌詞：記憶體不到 10 GB、AMD 的顯示卡上，
    下一首的分離要等對齊做完，兩個不能同時用顯示卡。"""
    import time

    import gpu_worker as G
    import pipeline as P

    lock, now, peak = threading.Lock(), [], []

    def call(name, *a, **k):
        with lock:
            now.append(name)
            peak.append(len(now))
        time.sleep(0.2)
        with lock:
            now.remove(name)

    monkeypatch.setattr(P, "parallel_ok", lambda: big)
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    monkeypatch.setitem(G._BROKEN, "until", 0.0)
    monkeypatch.setattr(G, "POOL", types.SimpleNamespace(call=call))
    ts = [threading.Thread(target=G.call, args=(n,)) for n in ("mms", "separate")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert len(peak) == 2 and max(peak) == most


# ---------------------------------------------------------------- 12～14


def test_12_empty_or_non_string_take_id(song, app_module):
    c = app_module.app.test_client()
    assert c.post(f"/api/songs/{SID}/takes/delete", json={"ids": [""]}).status_code == 404
    r = c.post(f"/api/songs/{SID}/claude/coach", json={"take": 5})
    assert r.status_code == 400 and r.get_json()["error"] == "找不到這次錄音"


def test_13_writelines_is_stamped(app_module):
    import io

    from leihu import logstamp

    buf = io.StringIO()
    s = logstamp.Stamped(buf)
    s.writelines(["a\n", "b\n"])
    lines = buf.getvalue().splitlines()
    assert len(lines) == 2 and all(len(x) > 15 and x.endswith(("a", "b")) and x[2] == "-" for x in lines)
