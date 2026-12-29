"""線上歌詞的來源：太長的不收；設定裡關掉的不連。"""

from __future__ import annotations

import base64

import pytest

SITES = ["lrclib", "netease", "kugou"]


def _serve(monkeypatch, P, lyric: str, name: str = "歌", seen: list | None = None):
    """三個網站都回同一份歌詞；LRCLIB 同時放在有時間和沒有時間的欄位。"""
    def http_json(url, headers=None, timeout=8):
        if seen is not None:
            seen.append(url)
        if "lrclib.net/api/get" in url:
            return {"syncedLyrics": lyric, "plainLyrics": lyric}
        if "lrclib.net" in url:
            return [{"id": 1, "trackName": name, "artistName": name, "albumName": name, "syncedLyrics": lyric, "plainLyrics": lyric}]
        if "/search/get/web" in url:
            return {"result": {"songs": [{"id": 1, "name": name, "artists": [{"name": name}], "album": {"name": name}}]}}
        if "/song/lyric" in url:
            return {"lrc": {"lyric": lyric}}
        if "mobilecdn" in url:
            return {"data": {"info": [{"hash": "h", "songname": name, "singername": name, "album_name": name}]}}
        if "krcs" in url:
            return {"candidates": [{"id": 1, "accesskey": "k"}]}
        return {"content": base64.b64encode(lyric.encode()).decode()}
    monkeypatch.setattr(P, "_http_json", http_json)


@pytest.fixture
def P(app_module):
    import pipeline
    return pipeline


def _lyric(P, chars: int) -> str:
    line = "[00:01.00]" + "啦" * 89 + "\n"
    return line * (chars // len(line)) + "啦" * (chars % len(line))


@pytest.mark.parametrize("site", SITES)
def test_overlong_lyrics_are_dropped_before_parsing(P, monkeypatch, site):
    """清理和比對的時間隨長度平方成長，中斷不了：超過上限的當成沒有歌詞，剛好到上限的照收。"""
    cleaned, real = [], P.clean_lrc
    monkeypatch.setattr(P, "clean_lrc", lambda t, *a: cleaned.append(t) or real(t, *a))
    for text, ok in ((_lyric(P, P.LYRIC_MAX), True), (_lyric(P, P.LYRIC_MAX + 1), False),
                     ("[0:1]" * 100 + "啦" * (P.LYRIC_MAX // 100), True), ("[0:1]" * 100 + "啦" * (P.LYRIC_MAX // 100 + 1), False),
                     ("".join(f"[{i}:0:00]" for i in range(85)) + "啦" * (P.LYRIC_MAX // 85 + 1), False),   # 展開後太長；[分:秒:百分秒] 也算
                     ("[" + "9" * 400 + ":01.00]歌", False),   # 分鐘數大到換算不了
                     ("[00:01]<00:" + "9" * 400 + ">歌", False), ("[00:01]<" + "9" * 400 + ":01>歌", False),   # 逐字時間也算
                     ("[0:0:00]" * 85 + "啦" * 250 + "\n[1:0:00]歌\n" + "[0:0:00]" * 50, False),   # 清理掉最後一行後，第一行才展開
                     (("[０:３０:００][２:３０:００]" * 25 + "啦" * 480 + "\n") * 2, False), ("[０:３０:００]啦\n[２:３０:００]啦", True),   # 全形數字的時間：清理時才換成半形
                     ("[1234567890]\n[00:01.123456789012]<00:01.50>歌", True),   # 不是時間的數字、很長的小數：照收
                     ("[00:" + "9" * 400 + "]歌", False), ("[00:01.00]一\n二", True),   # 秒數變成無限大；沒有時間的行照收
                     ("[00:01.00]一\n" + "二" * P.LYRIC_LINE_MAX, True), ("[00:01.00]一\n" + "二" * (P.LYRIC_LINE_MAX + 1), False)):
        _serve(monkeypatch, P, text)
        found = {"lrclib": P.search_lrclib, "netease": P.search_netease, "kugou": P.search_kugou}[site]("歌")
        raw = P.fetch_lyric_by_id({"id": f"{site}:1", "duration": 200})
        assert bool(raw) == ok and any(c["synced"] or c["plain"] for c in found) == ok, (len(text), ok)
    assert all(len(P.plain_text(t)) <= P.LYRIC_MAX + t.count("[") and len(t) <= P.LYRIC_MAX and max(map(len, t.splitlines()), default=0) <= P.LYRIC_LINE_MAX for t in cleaned)


def test_overlong_names_are_cut(P, monkeypatch):
    """歌名、歌手也會進同樣的清理：截短，歌詞照用。"""
    names = []
    real = P.clean_lrc
    monkeypatch.setattr(P, "clean_lrc", lambda t, *a: names.extend(a) or real(t, *a))
    _serve(monkeypatch, P, "[00:01.00]一\n[00:02.00]二", name="(" * 50_000)
    _, found = P.fetch_candidates({"title": "歌"})
    assert P.fetch_lyric_by_id({"id": "kugou:h", "track": "(" * 50_000, "artist": "(" * 50_000})
    assert len(found) == 3 and names
    assert max(len(c[k]) for c in found.values() for k in ("track", "artist", "album")) <= P.LYRIC_NAME_MAX
    assert max(map(len, names)) <= P.LYRIC_NAME_MAX


HOSTS = {"lrclib": "lrclib.net", "netease": "163.com", "kugou": "kugou.com"}


@pytest.mark.parametrize("off", [[], ["netease"], ["kugou"], ["netease", "kugou"]])
def test_sources_turned_off_are_never_contacted(P, monkeypatch, off):
    """關掉的網站，搜尋和背景修正用詞都不連；沒有這個設定的舊 config.json 照開啟處理。"""
    seen = []
    _serve(monkeypatch, P, "[00:01.00]一\n[00:02.00]二", seen=seen)
    monkeypatch.setattr(P, "load_config", lambda: {f"lyrics_{s}": False for s in off})
    _, found = P.fetch_candidates({"title": "歌"})
    assert sorted(k.partition(":")[0] for k in found) == sorted(s for s in SITES if s not in off)
    for s in SITES:
        if s in off:
            with pytest.raises(OSError):   # 和網路失敗一樣：twp_fix_library 不會記成做過
                P.fetch_lyric_by_id({"id": f"{s}:1", "duration": 200})
        else:
            assert P.fetch_lyric_by_id({"id": f"{s}:1", "duration": 200})
    assert {s for s, h in HOSTS.items() if any(h in u for u in seen)} == set(SITES) - set(off)


def test_turning_a_source_off_mid_search_stops_the_next_request(P, monkeypatch):
    """搜尋到一半關掉：後面的關鍵字、單首歌詞都不再送到那個網站，LRCLIB 照常。"""
    seen, cfg = [], {}
    _serve(monkeypatch, P, "[00:01.00]一\n[00:02.00]二", seen=seen)
    inner = P._http_json

    def http_json(url, *a, **k):
        got = inner(url, *a, **k)
        if "/search/get/web" in url or "mobilecdn" in url:   # 第一個請求回來的時候關掉
            cfg.update(lyrics_netease=False, lyrics_kugou=False)
        return got
    monkeypatch.setattr(P, "_http_json", http_json)
    monkeypatch.setattr(P, "load_config", lambda: dict(cfg))
    for search, host in ((P.search_netease, "163.com"), (P.search_kugou, "kugou.com")):
        cfg.clear()
        seen.clear()
        assert search("歌") == [] and len([u for u in seen if host in u]) == 1
    cfg.clear()
    seen.clear()
    _, found = P.fetch_candidates({"title": "歌", "yt_track": "二", "yt_artist": "三"})
    assert list(found) == ["lrclib:1"]
    assert len([u for u in seen if "lrclib" in u]) > 1
    assert all(len([u for u in seen if h in u]) <= 1 for h in ("163.com", "kugou.com")), seen


def test_status_lists_only_sources_turned_off(app_module, P, monkeypatch):
    """搜尋區要列出真的會去找的網站；都開著時沒有這一欄（平常的回應不變）。"""
    c, cfg = app_module.app.test_client(), dict(P.load_config())
    monkeypatch.setattr(P, "load_config", lambda: cfg)
    assert "lyric_sites_off" not in c.get("/api/status").get_json()
    cfg["lyrics_kugou"] = False
    assert c.get("/api/status").get_json()["lyric_sites_off"] == ["kugou"]
