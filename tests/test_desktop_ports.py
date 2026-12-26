"""desktop.find_instance：找已在跑的練唱台不能逐一等空埠逾時（Windows 每個空埠要等 2 秒，10 個就是 20 秒）。"""

from __future__ import annotations

import importlib
import sys

import pytest


@pytest.fixture
def desktop(monkeypatch):
    out, err = sys.stdout, sys.stderr
    monkeypatch.chdir(".")  # desktop 匯入時會 chdir 到程式資料夾
    mod = importlib.import_module("desktop")
    mod._log.flush()
    sys.stdout, sys.stderr = out, err  # 匯入時把 stdout/stderr 導到 logs/desktop.log
    return mod


def test_start_server_limits_openblas_threads(desktop, monkeypatch, tmp_path):
    """7b-1 R3：伺服器（和它開的子程式）預設 OPENBLAS_NUM_THREADS=4；殼層設過的值優先。"""
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    envs = []
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: envs.append(k["env"]))
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    desktop.start_server(8765)
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "2")
    desktop.start_server(8765)
    assert [e["OPENBLAS_NUM_THREADS"] for e in envs] == ["4", "2"]
