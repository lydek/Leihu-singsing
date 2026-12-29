"""desktop.find_instance：找已在跑的練唱台不能逐一等空埠逾時（Windows 每個空埠要等 2 秒，10 個就是 20 秒）。"""

from __future__ import annotations

import importlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def desktop():
    return importlib.import_module("desktop")


def test_importing_desktop_changes_nothing(tmp_path):
    """換工作資料夾、改寫 stdout、開 logs/desktop.log 都在 main() 做：只是 import 不能動到真的記錄檔。"""
    log = ROOT / "logs" / "desktop.log"
    before = log.stat().st_mtime_ns if log.exists() else None
    code = f"import os, sys; sys.path.insert(0, {str(ROOT)!r}); import desktop; print(os.getcwd()); print(sys.stdout is sys.__stdout__)"
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=60, capture_output=True, text=True,
                       encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert r.stdout.splitlines() == [str(tmp_path), "True"], r.stderr
    assert (log.stat().st_mtime_ns if log.exists() else None) == before


def _closed_ports(n: int) -> int:
    """找一段連續 n 個都沒人聽的埠，回傳第一個。"""
    for start in range(47000, 60000, 50):
        if all(_free(p) for p in range(start, start + n)):
            return start
    pytest.skip("找不到連續的空埠")


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def test_no_instance_is_fast_and_skips_http(desktop, monkeypatch):
    asked = []
    monkeypatch.setattr(desktop, "running_instance", lambda p: asked.append(p) or False)
    start = _closed_ports(10)
    t = time.perf_counter()
    assert desktop.find_instance(start) is None
    assert time.perf_counter() - t < 5  # 改之前是 10 × 2 秒
    assert asked == []  # 沒人聽的埠不發 HTTP


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的具名鎖")
def test_second_window_of_the_same_install_is_noticed(desktop, monkeypatch, tmp_path):
    """用真的具名鎖：第一次不算已開啟，第二次要認得出來；換一個安裝資料夾又是另一份。"""
    import ctypes
    import types

    shown = []
    user32 = types.SimpleNamespace(FindWindowW=types.SimpleNamespace(), MessageBoxW=lambda _h, msg, *_: shown.append(msg))
    monkeypatch.setattr(user32, "FindWindowW", type("F", (), {"__call__": lambda self, *a: None})())
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32))
    monkeypatch.setattr(desktop, "_MUTEX", None)
    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    assert not desktop.already_running() and not shown
    assert desktop.already_running() and "已經開啟" in shown[0]
    monkeypatch.setattr(desktop, "ROOT", tmp_path / "other")
    assert not desktop.already_running()


def test_picks_first_listening_port_that_is_this_install(desktop, monkeypatch):
    start = _closed_ports(10)
    socks = []
    for p in (start + 2, start + 5, start + 7):  # 三個埠有程式在聽；只有 +5、+7 是這份練唱台
        s = socket.socket()
        s.bind(("127.0.0.1", p))
        s.listen()
        socks.append(s)
    asked = []
    monkeypatch.setattr(desktop, "running_instance", lambda p: asked.append(p) or p in (start + 5, start + 7))
    try:
        assert desktop.find_instance(start) == start + 5
    finally:
        for s in socks:
            s.close()
    assert asked == [start + 2, start + 5]  # 依埠的順序問，找到就停


def test_logs_do_not_grow_forever(desktop, monkeypatch, tmp_path):
    """兩個記錄檔超過 10 MB 都換新的，舊的留一份；沒超過的接著寫。"""
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: k["stdout"].close())
    for name, use in (("desktop.log", lambda: desktop.open_log("desktop.log").close()), ("app.log", lambda: desktop.start_server(8765))):
        p = tmp_path / "logs" / name
        p.write_bytes(b"x" * 100)
        use()
        assert p.stat().st_size == 100
        p.write_bytes(b"x" * (10 * 1024 * 1024 + 1))
        use()
        assert p.stat().st_size == 0 and (tmp_path / "logs" / f"{name}.old").stat().st_size > 10 * 1024 * 1024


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
