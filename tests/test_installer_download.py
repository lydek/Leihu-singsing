"""installer.download：正常下載、206 續傳、伺服器不支援續傳、重試用完、檢查碼不符。假的 HTTP 層，不連網路。"""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA = b"0123456789" * 10
SHA = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def installer(tmp_path, monkeypatch):
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_dl", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "progress", lambda *a, **k: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    yield mod
    mod.LOG.close()


class _Resp:
    def __init__(self, body: bytes, status: int):
        self.status, self.headers, self._buf = status, {"Content-Length": str(len(body))}, [body, b""]

    def read(self, n=-1):
        return self._buf.pop(0) if self._buf else b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _serve(monkeypatch, *, honor_range: bool = True, fail: int = 0, data: bytes = DATA):
    """回傳 (requests)；前 fail 次丟網路錯誤；honor_range=False 時 Range 請求照樣回整份 200。"""
    seen = []

    def urlopen(req, timeout=None):
        rng = req.headers.get("Range")
        seen.append(rng)
        if len(seen) <= fail:
            raise urllib.error.URLError("斷線")
        if rng and honor_range:
            return _Resp(data[int(rng.split("=")[1].rstrip("-")):], 206)
        return _Resp(data, 200)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return seen


def _dest(tmp_path):
    return tmp_path / "dl" / "f.whl"


def test_download_ok_with_sha(installer, monkeypatch, tmp_path):
    seen = _serve(monkeypatch)
    out = installer.download("https://example.invalid/f.whl", _dest(tmp_path), SHA)
    assert out.read_bytes() == DATA and seen == [None]
    assert not out.with_suffix(".whl.part").exists()


def test_download_resumes_with_206(installer, monkeypatch, tmp_path):
    seen = _serve(monkeypatch)
    dest = _dest(tmp_path)
    dest.parent.mkdir()
    (dest.parent / "f.whl.part").write_bytes(DATA[:30])
    assert installer.download("https://example.invalid/f.whl", dest, SHA).read_bytes() == DATA
    assert seen == ["bytes=30-"]


def test_download_restarts_when_server_ignores_range(installer, monkeypatch, tmp_path):
    """要求續傳卻回 200（整份）：不能接在舊 .part 後面，要從頭寫。"""
    seen = _serve(monkeypatch, honor_range=False)
    dest = _dest(tmp_path)
    dest.parent.mkdir()
    (dest.parent / "f.whl.part").write_bytes(DATA[:30])
    assert installer.download("https://example.invalid/f.whl", dest, SHA).read_bytes() == DATA
    assert seen == ["bytes=30-"]


def test_download_retries_then_succeeds(installer, monkeypatch, tmp_path):
    seen = _serve(monkeypatch, fail=3)
    assert installer.download("https://example.invalid/f.whl", _dest(tmp_path), SHA).read_bytes() == DATA
    assert len(seen) == 4


@pytest.mark.parametrize("sha", [SHA, ""])
def test_download_short_body_resumes_from_break(installer, monkeypatch, tmp_path, sha):
    """回應比 Content-Length 短就結束（連線中斷）：不能當成下載完，要從斷點續傳；沒有檢查碼時半截檔案也不能改名成正式檔。"""
    seen = []

    def urlopen(req, timeout=None):
        rng = req.headers.get("Range")
        seen.append(rng)
        if rng:
            return _Resp(DATA[int(rng.split("=")[1].rstrip("-")):], 206)
        r = _Resp(DATA, 200)
        r._buf = [DATA[:40], b""]   # Content-Length 是整份，實際只送 40 bytes
        return r

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert installer.download("https://example.invalid/f.whl", _dest(tmp_path), sha).read_bytes() == DATA
    assert seen == [None, "bytes=40-"]


def test_download_retries_exhausted_raises(installer, monkeypatch, tmp_path):
    seen = _serve(monkeypatch, fail=99)
    with pytest.raises(urllib.error.URLError):
        installer.download("https://example.invalid/f.whl", _dest(tmp_path), SHA)
    assert len(seen) == 4 and not _dest(tmp_path).exists()


def test_download_sha_mismatch_raises_and_removes_part(installer, monkeypatch, tmp_path):
    _serve(monkeypatch)
    dest = _dest(tmp_path)
    with pytest.raises(RuntimeError, match="檢查碼不符"):
        installer.download("https://example.invalid/f.whl", dest, "0" * 64)
    assert not dest.exists() and not (dest.parent / "f.whl.part").exists()


def test_download_existing_valid_file_skips_network(installer, monkeypatch, tmp_path):
    seen = _serve(monkeypatch)
    dest = _dest(tmp_path)
    dest.parent.mkdir()
    dest.write_bytes(DATA)
    installer.download("https://example.invalid/f.whl", dest, SHA)
    assert seen == []
