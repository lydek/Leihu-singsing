"""review-refactor-dimensions.md 的低嚴重度項目：S5、S7、S8、A6、A7。"""

from __future__ import annotations

import io
import re
import threading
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

    monkeypatch.setattr(_Resp, "read_upto", 0)   # 類別屬性：測完還原，不留給後面的測試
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


# ---- S8：子程式連回主程式用的 authkey 不放在命令列（同一使用者的其他程式讀得到命令列） ----

def test_worker_authkey_is_not_on_the_command_line(app_module, monkeypatch):
    import subprocess

    import gpu_worker as G

    cmds = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, args, *a, **k):
            cmds.append(args)
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    from multiprocessing.connection import Listener

    pool = G.Pool(cpu=True, notorch=True)   # 不載 torch，開得快
    # 不呼叫 pool._start()：它開的接線、回收執行緒不會結束，還會登記 atexit；這裡只接這一個子程式報到
    pool.listener = Listener(authkey=pool.authkey)
    accept = threading.Thread(target=lambda: pool._hello(pool.listener.accept()), daemon=True)
    accept.start()
    try:
        w = pool._spawn()   # 真的開一個子程式：authkey 從標準輸入傳過去，它要連得回來
        try:
            assert w.alive()
        finally:
            w.kill()
    finally:
        pool.listener.close()
    accept.join(5)
    assert not accept.is_alive()
    spawns = [c for c in cmds if c[1:2] == ["-c"]]   # 結束子程式時還會開 taskkill
    assert len(spawns) == 1
    line = subprocess.list2cmdline(spawns[0])
    assert "gpu_worker.serve(" in line   # tests/numeric/sandbox.py 靠這串字找出子程式的命令
    assert pool.authkey.hex() not in line


# ---- S5：下載失敗時自動更新 yt-dlp：只裝 wheel、不連帶裝其他套件 ----

def test_ytdlp_upgrade_installs_only_the_wheel(app_module, monkeypatch):
    import subprocess

    import pipeline as P

    runs = []
    monkeypatch.setattr(P, "NO_BACKGROUND", False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: runs.append(cmd))
    P._upgrade_ytdlp()
    (cmd,) = runs
    assert cmd[1:6] == ["-m", "pip", "install", "-U", "yt-dlp"]
    assert "--only-binary=:all:" in cmd   # 不下載原始碼套件、不執行建置腳本
    assert "--no-deps" in cmd   # 不連帶更新其他套件（yt-dlp 本身沒有必要的相依套件）
