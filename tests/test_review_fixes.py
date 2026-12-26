"""antigravity 審查（2026-11-24）對 origin/refactor 仍成立的項目：匯出歌單檔名、全部暫停時的預先下載、
4 GB 顯示卡的忙碌門檻、Claude 對時寫回 steps、usage.json 寫入失敗、搬移核對失敗的清理、ui_prefs.json 非 dict。"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

# ---------------------------------------------------------------- 4 GB 顯示卡的忙碌門檻


def _drive_total(monkeypatch, total_mb, samples):
    """依序餵 nvidia-smi 的結果（已用 MB, 使用率），顯示卡總共 total_mb，回傳每次是否判定忙碌。"""
    import gpu_worker as G
    import pipeline as P

    monkeypatch.setattr(G.POOL, "count", lambda: 0)
    it = iter(samples)
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **kw: SimpleNamespace(stdout="{0}, {2}, {1}\n".format(*next(it), total_mb)))
    for k, v in {"free": None, "total": None, "util": None, "hot": 0, "calm": 0, "busy": "",
                 "stalled_until": 0.0, "ok_at": 0.0, "err": ""}.items():
        monkeypatch.setitem(P.GPU_LOAD, k, v)
    got = []
    for _ in samples:
        P.GPU_LOAD["checked"] = 0.0
        got.append(bool(P.gpu_busy_reason()))
    return got


def test_4gb_card_busy_when_others_use_much_memory(monkeypatch):
    """其他程式佔超過 1.5 GB（剩不到總量減 1.5 GB）照樣判定忙碌。"""
    assert _drive_total(monkeypatch, 4096, [(2700, 10)]) == [True]


def test_large_card_threshold_unchanged(monkeypatch):
    """6 GB 以上的卡維持剩不到 3.5 GB 才算忙（6144-3000 MB ≈ 3.3 GB 忙；6144-2000 MB ≈ 4.3 GB 不忙）。"""
    assert _drive_total(monkeypatch, 6144, [(3000, 10)]) == [True]
    assert _drive_total(monkeypatch, 6144, [(2000, 10)]) == [False]


# ================================================================ 第二輪審查（2026-11-24）


def test_youtube_pause_puts_download_back_in_queue(app_module, monkeypatch):
    """全部暫停時 check() 丟 JobDeferred（JobCancelled 的子類別），原本被 except JobCancelled 先接走，
    當成按了停止：歌停在下載中，不會改回排隊下載。"""
    import shutil

    import gpu_worker as G
    import pipeline as P

    sid = "ytpause01"
    d = P.LIB / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": sid, "dl_state": "downloading"}), "utf-8")

    def step_youtube(d, url, report):
        raise P.JobDeferred("paused")

    def check():
        raise P.JobDeferred("paused")

    monkeypatch.setattr(P, "step_youtube", step_youtube)
    monkeypatch.setattr(G.CURRENT, "check", check, raising=False)
    try:
        with pytest.raises(P.JobDeferred):
            P.youtube_job(sid, "https://youtu.be/x")(lambda *a: None)
        assert P.read_meta(d).get("dl_state") == "queued"
    finally:
        shutil.rmtree(d, ignore_errors=True)
