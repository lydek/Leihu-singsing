"""review-refactor-dimensions.md 的低嚴重度項目：S5、S7、S8、A6、A7。"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _Resp(io.BytesIO):
    read_upto = 0

    def read(self, n=-1):
        out = super().read(n)
        _Resp.read_upto = max(_Resp.read_upto, self.tell())
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _serve(monkeypatch, body: bytes, seen: list | None = None):
    import urllib.request

    def urlopen(req, timeout=None):
        if seen is not None:
            seen.append(req.full_url)
        return _Resp(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


# ---- S7：線上歌詞的回應有大小上限；酷狗能走 HTTPS 的都走 HTTPS ----

def test_http_json_rejects_oversized_response(app_module, monkeypatch):
    import pipeline as P

    monkeypatch.setattr(_Resp, "read_upto", 0)
    _serve(monkeypatch, b'"' + b"a" * (2 * P.HTTP_JSON_MAX) + b'"')
    with pytest.raises(ValueError, match="太大"):
        P._http_json("https://example.invalid/x")
    assert _Resp.read_upto == P.HTTP_JSON_MAX + 1   # 只讀到超過上限的那一個位元組，不整份讀進記憶體


def test_http_json_reads_response_at_the_limit(app_module, monkeypatch):
    import pipeline as P

    body = b'"' + b"a" * (P.HTTP_JSON_MAX - 2) + b'"'
    _serve(monkeypatch, body)
    assert len(P._http_json("https://example.invalid/x")) == P.HTTP_JSON_MAX - 2


def test_kugou_lyrics_use_https_where_the_server_supports_it():
    src = (ROOT / "leihu/core/lyrics_search.py").read_text(encoding="utf-8")
    plain = set(re.findall(r'"http://([\w.-]+)/', src))
    # mobilecdn.kugou.com 的 HTTPS 憑證不是發給這個主機名稱的（2026-12 實測），只能留 http
    assert plain == {"mobilecdn.kugou.com"}


def test_kugou_lyric_download_goes_over_https(app_module, monkeypatch):
    import base64

    import pipeline as P

    seen = []

    def http_json(url, headers=None, timeout=8):
        seen.append(url)
        if "krcs" in url:
            return {"candidates": [{"id": 1, "accesskey": "k"}]}
        return {"content": base64.b64encode("[00:01.00]啦".encode()).decode()}

    monkeypatch.setattr(P, "_http_json", http_json)
    P.fetch_lyric_by_id({"id": "kugou:h", "duration": 200})
    assert len(seen) == 2 and all(u.startswith("https://") for u in seen), seen
