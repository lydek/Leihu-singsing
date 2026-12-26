"""review-perf-b3999f7（origin/refactor @ b3999f7 效能與問題審查）的回歸測試。每段標題是報告裡的編號。"""

from __future__ import annotations

import json

import pytest

# ---------------------------------------------------------------- #3：顯示卡探測丟例外不寫快取


@pytest.fixture
def probe_env(app_module, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "MODELS", tmp_path)
    monkeypatch.setattr(P, "_GPU_INFO", None)
    monkeypatch.setattr(P, "CUDA_NOTE", P.CUDA_NOTE)
    monkeypatch.setattr(P, "_torch_version", lambda: "2.0-test")
    return tmp_path


def test_probe_exception_is_not_cached(probe_env, monkeypatch):
    """逾時、子程式掛掉：這次執行當成沒有顯示卡，但不寫 gpu_probe.json，下次開程式重新探測。"""
    import gpu_worker as G
    import pipeline as P

    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise TimeoutError("probe timed out")

    monkeypatch.setattr(G.POOL, "call", boom)
    info = P.gpu_info()
    assert info["ok"] is False
    assert not (probe_env / "gpu_probe.json").exists()
    assert P.gpu_info() is info and len(calls) == 1   # 這次執行不再探測


def test_probe_result_without_gpu_is_cached(probe_env, monkeypatch):
    """探測正常跑完、確定沒有顯示卡：照舊寫進快取。"""
    import gpu_worker as G
    import pipeline as P

    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: {"ok": False, "note": "沒有 CUDA", "cc": None})
    P.gpu_info()
    cached = json.loads((probe_env / "gpu_probe.json").read_text("utf-8"))
    assert cached["ok"] is False and cached["torch"] == "2.0-test"
    monkeypatch.setattr(P, "_GPU_INFO", None)   # 下次開程式：沿用，不再探測
    monkeypatch.setattr(G.POOL, "call", lambda *a, **k: pytest.fail("探測正常跑完的結果要沿用"))
    assert P.gpu_info()["ok"] is False
