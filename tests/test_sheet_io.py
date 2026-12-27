"""批次匯入的歌單解析（pipeline.read_sheet）與旋律譜匯出（score_sheet.render）。
從舊分支 2f3d2f2 搬來，import 改成目前的結構。"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

YT = "https://www.youtube.com/watch?v=ruy-QxDSKLg"


@pytest.fixture(scope="module")
def P(app_module):
    import pipeline

    return pipeline


@pytest.fixture(scope="module")
def sheet(app_module):
    import score_sheet

    return score_sheet


# ---------------------------------------------------------------- read_sheet：CSV


def test_csv_columns_key_language_url(P):
    csv = (
        "歌手,曲名,備註,語言,YT link\n"
        f"周杰倫,告白氣球,+2,國語,{YT}\n"
        ",,,,\n"  # 空列跳過，但列號照原本的表單算
        "鄧麗君,月亮代表我的心,=4,台語,\n"
        "只有歌手,,9,日文,看這裡 youtu.be/ruy-QxDSKLg\n"  # 超過 ±6 的 KEY 不採用；網址欄空的就找整列
    )
    got = P.read_sheet(csv.encode("utf-8-sig"), "歌單.csv")
    assert got == [
        {"line": "周杰倫 告白氣球", "artist": "周杰倫", "song": "告白氣球", "key": 2, "lang": "zh",
         "category": "中文歌", "url": YT, "row": 2},
        {"line": "鄧麗君 月亮代表我的心", "artist": "鄧麗君", "song": "月亮代表我的心", "key": 4, "lang": "zh",
         "category": "台語歌", "url": "", "row": 4},
        {"line": "只有歌手", "artist": "只有歌手", "song": "", "key": None, "lang": "ja", "category": "日文歌",
         "url": YT, "row": 5},
    ]  # fmt: skip


def test_csv_big5_and_tsv(P):
    big5 = "歌手,曲名\n張學友,吻別\n".encode("big5")
    assert [r["line"] for r in P.read_sheet(big5, "a.csv")] == ["張學友 吻別"]
    tsv = b"artist\ttitle\tkey\nA\tB\t-3\n"
    got = P.read_sheet(tsv, "a.txt")  # 有 tab、沒有逗號：當成 tab 分隔
    assert got[0]["line"] == "A B" and got[0]["key"] == -3


def test_csv_without_known_header_is_one_line_per_row(P):
    assert P.read_sheet("周杰倫 告白氣球\n\n鄧麗君,甜蜜蜜\n".encode(), "a.csv") == [
        {"line": "周杰倫 告白氣球"},
        {"line": "鄧麗君 甜蜜蜜"},
    ]
    assert P.read_sheet(b"", "a.csv") == []


def test_rows_capped_at_batch_max(P):
    body = "歌手,曲名\n" + "".join(f"A,{i}\n" for i in range(P.BATCH_MAX + 5))
    assert len(P.read_sheet(body.encode(), "a.csv")) == P.BATCH_MAX


@pytest.mark.parametrize(
    "name, data, msg",
    [
        ("a.xls", b"x", "舊版 Excel"),
        ("a.pdf", b"x", "只支援"),
        ("a.xlsx", b"not a zip", "讀不到這個 Excel 檔"),
    ],
)
def test_unsupported_or_broken_files(P, name, data, msg):
    with pytest.raises(P.UserError, match=msg):
        P.read_sheet(data, name)


# ---------------------------------------------------------------- read_sheet：xlsx

_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _xlsx(rows_xml: str, shared: list[str] | None = None, sheet: str = "xl/worksheets/sheet1.xml") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if shared is not None:
            si = "".join(f"<si><t>{s}</t></si>" for s in shared)
            z.writestr("xl/sharedStrings.xml", f"<sst {_NS}>{si}</sst>")
        z.writestr(sheet, f"<worksheet {_NS}><sheetData>{rows_xml}</sheetData></worksheet>")
    return buf.getvalue()


def test_xlsx_shared_inline_number_and_sparse_cells(P):
    rows = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
        # 第 2 列空白（不在 XML 裡）；第 3 列 B 欄是 inlineStr、C 欄是數字
        '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3" t="inlineStr"><is><t>告白氣球</t></is></c>'
        '<c r="C3"><v>-2</v></c></row>'
        # 只有 C 欄：歌手、曲名都空，這列不算
        '<row r="4"><c r="C4"><v>1</v></c></row>'
        # 從 B 欄開始（A 欄缺）
        '<row r="5"><c r="B5" t="inlineStr"><is><t>只有曲名</t></is></c></row>'
    )
    got = P.read_sheet(_xlsx(rows, ["歌手", "曲名", "KEY", "周杰倫"]), "a.xlsx")
    assert [(r["artist"], r["song"], r["key"], r["row"]) for r in got] == [
        ("周杰倫", "告白氣球", -2, 3),
        ("", "只有曲名", None, 5),
    ]


def test_xlsx_long_shared_string_used_by_many_cells(P, monkeypatch):
    """很長、前後有空白的共用字串被很多格引用：每格各存一份的話，幾百 KB 的檔案就能吃掉幾 GB 記憶體。"""
    import time
    import tracemalloc

    keys = []
    monkeypatch.setattr(P, "parse_key", keys.append)
    rows = '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>' + '<row><c t="s"><v>2</v></c><c t="s"><v>2</v></c></row>' * 3000
    data = _xlsx(rows, ["歌手", "曲名", " " + "字" * 30000 + " "])
    t0 = time.monotonic()
    P.read_sheet(data, "a.xlsx")
    assert time.monotonic() - t0 < 3   # 找網址的正規式碰到很長的一格不能卡住
    keys.clear()
    tracemalloc.start()
    try:
        got = P.read_sheet(data, "a.xlsx")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(got) == len(keys) == P.BATCH_MAX and len(got[0]["artist"]) == P.SHEET_MAX_CELL
    assert peak < 50 << 20, peak >> 20


@pytest.mark.parametrize("name, row, n, limit", [   # limit（MB）：xlsx 主要是 XML 本身
    ("a.xlsx", '<row><c r="CV"/></row>', 0, 35), ("a.xlsx", '<row><c r="CV"><v>1</v></c></row>', 1000, 40),
    ("a.csv", "\n", 0, 5), ("a.csv", "x\n", 1000, 5)])
def test_huge_number_of_rows_does_not_eat_memory(P, monkeypatch, name, row, n, limit):
    """幾十 KB 的 .xlsx 可以有近百萬列：空的不留，有內容的讀夠了就停。"""
    import tracemalloc

    monkeypatch.setattr(P, "SHEET_MAX_ROWS", 2000)
    data = _xlsx(row * 40_000) if name == "a.xlsx" else (row * 100_000).encode()
    tracemalloc.start()
    try:
        got = P.read_sheet(data, name)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(got) == n and peak < limit << 20, peak >> 20


def test_row_numbers_count_the_blank_rows(P):
    """畫面上的「第幾列」要和 Excel 裡看到的一樣：空白列也算；省略 r 的接在前一列後面。"""
    cell = '<c r="A{0}" t="inlineStr"><is><t>{1}</t></is></c>'
    rows = f'<row r="1">{cell.format(1, "曲名")}</row><row><c r="A2"/></row><row>{cell.format(3, "甲")}</row><row/><row>{cell.format(5, "乙")}</row><row r="9">{cell.format(9, "丙")}</row><row>{cell.format(10, "丁")}</row>'
    assert [(r["song"], r["row"]) for r in P.read_sheet(_xlsx(rows), "a.xlsx")] == [("甲", 3), ("乙", 5), ("丙", 9), ("丁", 10)]
    assert [(r["song"], r["row"]) for r in P.read_sheet("曲名\n\n甲\n , \n乙\n".encode(), "a.csv")] == [("甲", 3), ("乙", 5)]


@pytest.mark.parametrize("tail", ["youtu", "youtube.com/"])
def test_long_cells_almost_like_a_link_are_quick(P, tail):
    """看起來快要是網址的長文字：找網址的時間不能是字數的平方。"""
    import time

    word = "字" * (P.SHEET_MAX_CELL - len(tail)) + tail
    rows = '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>' + ("<row>" + '<c t="s"><v>2</v></c>' * 90 + "</row>") * P.BATCH_MAX
    files = [(_xlsx(rows, ["歌手", "曲名", word]), "a.xlsx"),
             (("歌手,曲名\n" + f"{'字' * 60000}{tail},a\n" * 20).encode(), "a.csv")]
    for data, name in files:
        t0 = time.monotonic()
        assert all(r["url"] == "" for r in P.read_sheet(data, name))
        assert time.monotonic() - t0 < 5, name


@pytest.mark.parametrize("cell", ["https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=x", "youtu.be/dQw4w9WgXcQ", "HTTPS://YouTu.be/dQw4w9WgXcQ",
                                  "music.youtube.com/watch?v=dQw4w9WgXcQ", "原曲：https://m.youtube.com/watch?v=dQw4w9WgXcQ 男聲",
                                  "連結=youtu.be/dQw4w9WgXcQ", "https://www.youtube.com/@channel https://youtu.be/dQw4w9WgXcQ",   # 頻道擋不住後面的影片
                                  "(https://youtu.be/dQw4w9WgXcQ)", "看 https://youtu.be/dQw4w9WgXcQ.", "https://youtu.be/dQw4w9WgXcQ男聲",
                                  "https://youtu.be/dQw4w9WgXcQ,https://youtu.be/12345678901", "https://youtube.com/@channel,https://youtu.be/dQw4w9WgXcQ",
                                  "「youtube.com/watch?v=dQw4w9WgXcQ」", "https://www.google.com/url?q=https://www.youtube.com/watch?v=dQw4w9WgXcQ&sa=D"])   # Google 試算表匯出的連結
def test_links_inside_a_cell(P, cell):
    assert [r["url"] for r in P.read_sheet(f'歌手,曲名,備註\n甲,乙,"{cell}"'.encode(), "a.csv")] == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]


@pytest.mark.parametrize("url", ["https://other.youtube.com/watch?v=dQw4w9WgXcQ", "https://evil-youtube.com/watch?v=dQw4w9WgXcQ",
                                 "notyoutube.com/watch?v=dQw4w9WgXcQ", "https://www.notyoutu.be/dQw4w9WgXcQ", "evil_youtube.com/watch?v=dQw4w9WgXcQ",
                                 "https://evil.com/youtube.com/watch?v=dQw4w9WgXcQ", "evil.com/?u=youtube.com/watch?v=dQw4w9WgXcQ",
                                 "evil.com/?a=1&u=youtu.be/dQw4w9WgXcQ", "user@youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/@channel"])
def test_links_to_other_hosts_are_not_taken_for_youtube(P, url):
    """當成網址的話就不會用歌名搜尋，匯進來的可能不是那首歌。"""
    assert [r["url"] for r in P.read_sheet(f"歌手,曲名,ytlink\n甲,乙,{url}".encode(), "a.csv")] == [""]


def test_csv_with_an_endless_cell_says_so(P):
    """引號沒有成對，後面整份檔案變成一格：csv 模組丟的錯誤原本變成 500。"""
    with pytest.raises(P.UserError, match="引號沒有成對"):
        P.read_sheet(("歌手,曲名\n甲,\"乙\n" + "字" * 140_000).encode(), "a.csv")


def _with_shared(shared: bytes) -> bytes:
    """共用字串檔直接給內容的 .xlsx。"""
    rows = '<row><c t="s"><v>0</v></c></row><row><c t="s"><v>1</v></c></row>'
    buf = io.BytesIO(_xlsx(rows))
    with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/sharedStrings.xml", shared)
    return buf.getvalue()


_SST = f"<sst {_NS}><si><t>曲名</t></si><si><t>%s</t></si></sst>"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
@pytest.mark.parametrize("size, times, where", [(200_000, 90, "text"), (4000, 5000, "text"), (4000, 5000, "attribute")])
def test_xlsx_with_custom_entities_is_refused_before_expanding(P, encoding, size, times, where):
    """幾十 KB 的 XML 用自訂實體可以展開成幾百 MB：解壓後的大小上限擋不住。很短、寫在屬性裡、前面有很長的註解也一樣。"""
    import tracemalloc

    refs = "&a;" * times
    body = _SST % refs if where == "text" else f'<sst {_NS} b="{refs}"/>'
    data = _with_shared((f'<?xml version="1.0" encoding="{encoding}"?><!--{"c" * 300_000}--><!DOCTYPE sst [<!ENTITY a "{"x" * size}">]>' + body).encode(encoding))
    tracemalloc.start()
    try:
        with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
            P.read_sheet(data, "a.xlsx")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 5 << 20, peak >> 20


def test_xlsx_xml_encodings(P):
    """UTF-16、開頭很長的註解照樣讀得到；XML 不支援的編碼（Big5）說讀不到，不是 500。"""
    head = '<?xml version="1.0" encoding="{}"?>'
    for shared in ((head.format("utf-16") + _SST % "甲").encode("utf-16"), (f"<!--{'x' * 200_000}-->" + _SST % "甲").encode()):
        assert [r["song"] for r in P.read_sheet(_with_shared(shared), "a.xlsx")] == ["甲"]
    with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
        P.read_sheet(_with_shared((head.format("big5") + _SST % "甲").encode("big5")), "a.xlsx")


def test_xlsx_with_a_broken_file_list_says_so(P):
    """壓縮檔的檔案清單壞掉（版本不支援、檔名不是 UTF-8）：打開時就丟別種錯誤，原本變成 500。"""
    good = _xlsx('<row><c t="inlineStr"><is><t>甲</t></is></c></row>')
    at = good.index(b"PK\x01\x02")
    for where, value in ((6, 99), (9, 8), (46, 0xFF)):   # 需要的版本、檔名是 UTF-8 的旗標、檔名第一個字
        bad = bytearray(good)
        bad[at + 9], bad[at + where] = 8, value
        if where == 9:
            assert P.read_sheet(bytes(bad), "a.xlsx") == [{"line": "甲"}]   # 只多了旗標：照樣讀得到
            continue
        with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
            P.read_sheet(bytes(bad), "a.xlsx")


def test_xlsx_negative_shared_string_index_is_refused(P):
    """從後面數的話會變成別首歌的字。"""
    with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
        P.read_sheet(_xlsx('<row><c t="s"><v>0</v></c></row><row><c t="s"><v>-1</v></c></row>', ["曲名", "甲"]), "a.xlsx")


def test_xlsx_uses_first_sheet_when_no_sheet1(P):
    rows = '<row r="1"><c r="A1" t="inlineStr"><is><t>周杰倫 告白氣球</t></is></c></row>'
    assert P.read_sheet(_xlsx(rows, sheet="xl/worksheets/sheet2.xml"), "a.xlsx") == [{"line": "周杰倫 告白氣球"}]


def test_xlsx_without_worksheet(P):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(P.UserError, match="沒有工作表"):
        P.read_sheet(buf.getvalue(), "a.xlsx")


# ---------------------------------------------------------------- 旋律譜匯出（冒煙測試）


def _pitch_song(d, notes):
    d.mkdir(parents=True, exist_ok=True)
    (d / "pitch.json").write_text(json.dumps({"midi": [60.0, None], "hop": 0.01, "notes": notes}), "utf-8")


def test_render_sheet_pages_and_key(sheet, tmp_path):
    from PIL import Image

    # C 大調音階來回 8 遍（約 40 秒）
    scale = [60, 62, 64, 65, 67, 69, 71, 72]
    notes = [[i * 0.6, i * 0.6 + 0.5, scale[i % 8]] for i in range(64)]
    _pitch_song(tmp_path / "song", notes)
    lines = [
        {"t": 0.0, "end": 9.0, "text": "第一句歌詞", "p": "m",
         "chars": [{"c": c, "t": k * 1.5} for k, c in enumerate("第一句歌詞")]},
        {"t": 10.0, "end": 19.0, "text": "第二句", "p": "f", "chars": []},
        {"t": "壞掉的時間", "text": "略過"},
    ]  # fmt: skip
    out = tmp_path / "out"
    out.mkdir()
    (out / "old.png").write_bytes(b"x")  # 上次匯出的圖會先刪掉
    files, key = sheet.render(
        tmp_path / "song",
        {"title": "測試歌", "artist": "某人", "lines": lines, "notation": "both", "parts": True, "layout": "a4"},
        out,
    )
    assert key == "C"
    assert files and [p.name for p in files] == [f"{i + 1:02d}.png" for i in range(len(files))]
    assert sorted(p.name for p in out.iterdir()) == [p.name for p in files]
    with Image.open(files[0]) as im:
        assert im.size == sheet.LAYOUTS["a4"][:2]


def test_render_sheet_without_lyrics_and_transposed(sheet, tmp_path):
    scale = [60, 62, 64, 65, 67, 69, 71, 72]  # C 大調
    notes = [[i * 0.4, i * 0.4 + 0.3, scale[i % 8]] for i in range(32)]
    _pitch_song(tmp_path / "song", notes)
    files, key = sheet.render(tmp_path / "song", {"key": 2, "tonic": "auto", "layout": "不存在"}, tmp_path / "out")
    assert files and key == "D"  # 移調 +2：C 調變 D 調；不認得的版面用手機版
    from PIL import Image

    with Image.open(files[0]) as im:
        assert im.size == sheet.LAYOUTS["phone"][:2]


def test_render_sheet_without_melody(P, sheet, tmp_path):
    _pitch_song(tmp_path / "song", [[0.0, 0.01, 60]])  # 太短的音符不算
    with pytest.raises(P.UserError, match="還沒有旋律"):
        sheet.render(tmp_path / "song", {}, tmp_path / "out")


# ---------------------------------------------------------------- _chunks：長句切段（M6）


def _chunks_in_subprocess(line: dict, max_chars: int, max_span: float, notes: list | None = None) -> list:
    """在子行程裡跑：回歸時卡住的是子行程（30 秒逾時），不會拖住整個測試。環境變數沿用 conftest 設好的。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import json, sys, score_sheet as SS; "
        f"print(json.dumps([[c['t'], c['end'], ''.join(x['c'] for x in c['chars'])] "
        f"for c in SS._chunks(json.loads(sys.argv[1]), json.loads(sys.argv[2]), {max_chars}, {max_span})]))"
    )
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-c", code, json.dumps(line), json.dumps(notes or [])], cwd=root, env=os.environ.copy(),
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_chunks_terminates_when_cut_equals_segment_start():
    """M6：切點剛好等於段落起點時，會切出空段、再處理同一段，一直重複。"""
    # 逐字時間早於句首（手動調整過時間常見）：兩個字都會被算成句首，句長超過 9 秒要切
    early = {"t": 0.0, "end": 12.0, "text": "ab", "chars": [{"c": "a", "t": -1.0}, {"c": "b", "t": -0.5}]}
    assert _chunks_in_subprocess(early, 20, 9.0) == [[0.0, 12.0, "ab"]]
    # 兩個字同一個時間：切到第二段時，第二個字的時間就是段落起點
    same = {"t": 0.0, "end": 12.0, "text": "abc",
            "chars": [{"c": "a", "t": 0.0}, {"c": "b", "t": 6.0}, {"c": "c", "t": 6.0}]}
    assert _chunks_in_subprocess(same, 1, 100.0) == [[0.0, 6.0, "a"], [6.0, 12.0, "bc"]]


def test_chunks_still_splits_long_line_between_chars():
    line = {"t": 0.0, "end": 12.0, "text": "abcd",
            "chars": [{"c": c, "t": t} for c, t in zip("abcd", (0.0, 3.0, 6.0, 9.0), strict=True)]}
    assert _chunks_in_subprocess(line, 2, 100.0) == [[0.0, 6.0, "ab"], [6.0, 12.0, "cd"]]


def test_chunks_terminates_with_char_just_before_segment_start():
    """5.9995 秒的字比段落起點 6 秒早不到 1 毫秒，仍算進第二段；剩下同時間的字不能當切點。"""
    line = {"t": 0.0, "end": 12.0, "text": "abcd",
            "chars": [{"c": c, "t": t} for c, t in zip("abcd", (0.0, 5.9995, 6.0, 6.0), strict=True)]}
    assert _chunks_in_subprocess(line, 1, 100.0) == [[0.0, 6.0, "a"], [6.0, 12.0, "bcd"]]


def test_chunks_falls_back_to_notes_when_char_cuts_cannot_advance():
    """字的時間都不能當切點時，改用音符之間切。"""
    line = {"t": 0.0, "end": 12.0, "text": "ab", "chars": [{"c": "a", "t": -1.0}, {"c": "b", "t": -0.5}]}
    assert _chunks_in_subprocess(line, 20, 9.0, [[6.0, 7.0, 60]]) == [[0.0, 6.0, "ab"], [6.0, 12.0, ""]]



def test_render_sheet_ignores_unhashable_part_mark(sheet, tmp_path):
    """分段標記不是字串（例如 {}）：當成沒標，不是 TypeError（500）。"""
    _pitch_song(tmp_path / "song", [[0.0, 0.5, 60], [0.6, 1.1, 62]])
    out = tmp_path / "out"
    out.mkdir()
    files, _ = sheet.render(tmp_path / "song", {"lines": [{"t": 0.0, "end": 1.2, "text": "a", "p": {}}]}, out)
    assert files



def test_render_sheet_huge_key_and_bad_char_times(P, sheet, tmp_path):
    """超大的 key 回 400；字的時間不是數字、不是有限數字的句子跳過，不是 500。"""
    _pitch_song(tmp_path / "song", [[0.0, 0.5, 60], [0.6, 1.1, 62]])
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(P.UserError):
        sheet.render(tmp_path / "song", {"key": 10**400}, out)
    lines = [{"t": 0.0, "end": 1.2, "text": "a", "chars": [{"c": "a", "t": "x"}]},
             {"t": 0.0, "end": 1.2, "text": "n", "chars": [{"c": "n", "t": float("nan")}]},
             {"t": float("inf"), "text": "b"}, {"t": 0.0, "end": 1.2, "text": "ok"}]
    files, _ = sheet.render(tmp_path / "song", {"lines": lines}, out)
    assert files


def test_csv_saved_by_taiwanese_excel(P):
    """台灣 Excel 存的 CSV 是 cp950：「恒」「碁」等字 big5 讀不到，會整份失敗或用 GBK 讀成亂碼。"""
    got = P.read_sheet("歌手,曲名\n張恒,宏碁之歌\n".encode("cp950"), "a.csv")
    assert [r["line"] for r in got] == ["張恒 宏碁之歌"]


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_xlsx_with_other_compression_does_not_eat_memory(P, method):
    """bzip2、LZMA 一次解出整塊，SHEET_MAX_XML 擋不住：幾百位元組的檔案就能吃掉幾百 MB。Excel 不會用這兩種。"""
    import tracemalloc

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        z.writestr("xl/worksheets/sheet1.xml", b" " * (60 << 20))
    tracemalloc.start()
    try:
        with pytest.raises(P.UserError, match="讀不到這個 Excel 檔"):
            P.read_sheet(buf.getvalue(), "a.xlsx")
        assert tracemalloc.get_traced_memory()[1] < 5 << 20
    finally:
        tracemalloc.stop()


def test_xlsx_with_a_false_size_does_not_eat_memory(P, monkeypatch):
    """.xlsx 檔頭寫的大小是假的：邊解壓邊限制，不會先把幾百 MB 解出來。"""
    import struct
    import tracemalloc

    monkeypatch.setattr(P, "SHEET_MAX_XML", 1 << 20)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b" " * (60 << 20))
    raw = bytearray(buf.getvalue())
    at = raw.rindex(b"PK\x01\x02")
    raw[at + 24:at + 28] = struct.pack("<I", 1000)   # 中央目錄裡的「解壓後大小」
    tracemalloc.start()
    try:
        with pytest.raises(P.UserError):
            P.read_sheet(bytes(raw), "a.xlsx")
        assert tracemalloc.get_traced_memory()[1] < 20 << 20
    finally:
        tracemalloc.stop()
