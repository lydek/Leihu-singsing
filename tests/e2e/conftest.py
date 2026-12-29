"""前端煙霧測試用的伺服器與瀏覽器（uv run pytest -m e2e）。

伺服器在子行程跑 `python app.py`，用環境變數隔離（和 tests/conftest.py 同一組 S28 開關）：
資料放這次的暫存資料夾、不跑背景工作、佇列只排隊、不開外部程式；帶 --parent-pid，pytest 被強制結束時伺服器跟著結束。
歌曲庫先放兩首合成的歌（靜音分軌、空旋律），練唱畫面打得開；第一首帶一筆評好分的錄音，分享視窗打得開。
測的是新前端（static/v2）：沒建置時直接失敗（/ 只回 503）。
playwright 在 fixture 裡才 import：平常的 uv run pytest 不用裝 e2e group。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
SONGS = {"e2esong01": "測試歌一", "e2esong02": "測試歌二"}   # test_frontend.py 也用這兩首
TAKE = "20260101-000000-e2e1"   # 第一首的錄音


def _write_song(lib: Path, sid: str, title: str) -> None:
    d = lib / sid
    d.mkdir(parents=True)
    meta = {"id": sid, "title": title, "artist": "", "created": time.time(), "duration": 1.0, "key": 0,
            "separation": "uvr", "steps": {"import": True, "separate": True, "pitch": True, "lyrics": True}}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
    (d / "pitch.json").write_text(json.dumps({"hop": 0.01, "midi": [None] * 100, "notes": []}), "utf-8")
    (d / "lyrics.lrc").write_text("[00:00.00]測試\n", "utf-8")
    silence = np.zeros((44100, 2), dtype=np.float32)
    for stem in ("mix", "lead", "back", "inst"):
        sf.write(d / f"{stem}.wav", silence, 44100)


def _write_take(lib: Path, sid: str) -> None:
    import pipeline  # 在 fixture 裡才 import（tests/conftest.py：測試檔不要在模組頂端 import pipeline）
    td = lib / sid / "takes"
    td.mkdir()
    info = {"created": time.time(), "status": "done", "start": 0, "key": 0, "speed": 1, "duration": 1.0,
            "acc": 0.5, "offset": 0, "lines": [], "algo": pipeline.TAKE_ALGO}   # 舊版評分的錄音一打開就會自動重新評分
    (td / f"{TAKE}.json").write_text(json.dumps(info), "utf-8")
    sf.write(td / f"{TAKE}.wav", np.zeros(44100, dtype=np.float32), 44100)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    if not (ROOT / "static" / "v2" / "index.html").exists():
        pytest.fail("e2e 測新前端：先在 frontend/ 執行 npm ci && npm run build")
    data = tmp_path_factory.mktemp("e2e-data")
    downloads = tmp_path_factory.mktemp("e2e-downloads")
    for sid, title in SONGS.items():
        _write_song(data / "library", sid, title)
    _write_take(data / "library", next(iter(SONGS)))
    port = _free_port()
    env = {**os.environ, "LIANTAI_DATA": str(data), "LIANTAI_DOWNLOADS": str(downloads), "LIANTAI_PORT": str(port),
           "LIANTAI_NO_BACKGROUND": "1", "LIANTAI_NO_JOBS": "1", "LIANTAI_NO_SPAWN": "1", "PYTHONUTF8": "1"}
    log = open(data / "server.log", "wb")  # noqa: SIM115  伺服器結束後才關
    proc = subprocess.Popen([sys.executable, "app.py", "--no-browser", "--parent-pid", str(os.getpid())],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            if proc.poll() is not None:
                break
            try:
                urllib.request.urlopen(f"{url}/api/status", timeout=1).close()  # noqa: S310  本機伺服器
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("伺服器 30 秒內沒有啟動")
        if proc.poll() is not None:
            pytest.fail(f"伺服器啟動失敗：{(data / 'server.log').read_text('utf-8', 'replace')[-2000:]}")
        # 先開一次歌：伺服器第一次用到時才載入的模組要一秒多，電腦忙的時候會讓第一個測試超過 5 秒的等待
        for path in ("", "/lyrics", "/pitch", "/audio/inst"):
            urllib.request.urlopen(f"{url}/api/songs/{next(iter(SONGS))}{path}", timeout=60).read()  # noqa: S310  本機伺服器
        yield url
    finally:
        proc.terminate()
        proc.wait(10)
        log.close()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, server):
    """新的分頁（還沒開網址，測試可以先攔截請求）；console 錯誤和頁面例外收集在 page.errors，測試結束時一律檢查。"""
    ctx = browser.new_context(base_url=server, locale="zh-TW")
    # 「換歌詞」一打開就會搜尋：不連真的歌詞網站（慢、離線會失敗）。測試自己用 page.route 攔的優先
    ctx.route("**/lyrics/search*", lambda r: r.fulfill(json={"query": "", "queries": ["測試"], "results": []}))
    pg = ctx.new_page()
    pg.errors = []
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(f"console: {m.text}"))
    pg.on("pageerror", lambda e: pg.errors.append(f"pageerror: {e}"))
    yield pg
    pg.unroute_all(behavior="ignoreErrors")   # 攔截中的請求在關掉時才回來：不要把錯誤算到下一個測試的 setup
    ctx.close()
    assert not pg.errors, pg.errors
