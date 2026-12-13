"""tests/contract/compare_upstream.py 的預期差異規則：只放行登記的那個差異本身（Codex r4-7）。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "contract"))
import compare_upstream as C


def _job(i, kind="process", label="fine", song="songnew001"):
    return {"created": "<time>", "error": None, "id": f"<id{i}>", "kind": kind, "label": label, "order": i,
            "progress": 0.0, "song": song, "status": "queued", "step": "排隊中"}


def _status(jobs, total):
    return {"status": 200, "body": {"jobs": jobs, "queued_total": total, "paused": False}}


def _cases(jobs, total, upload="<id9>", yt="<id8>"):
    """status_end，加上建立被刪的兩首歌的案例（D4 用它們的編號核對多出來的工作是誰的）。"""
    return {"status_end": _status(jobs, total), "song_upload": {"status": 200, "body": {"id": upload}},
            "youtube_add": {"status": 200, "body": {"id": yt}}}


MINE = [_job(0), _job(1, "export", "mixdown")]
UPSTREAM = [_job(0), _job(1, "process", "all", "<id9>"), _job(2, "export", "mixdown"), _job(3, "process", "youtube", "<id8>")]


def test_d4_accepts_exactly_the_two_deleted_songs_jobs():
    _, expected, unexpected = C.compare(_cases(MINE, 1), _cases(UPSTREAM, 3))
    assert unexpected == {} and list(expected) == ["D4"]


def test_d4_rejects_other_jobs_disappearing():
    """別首歌的工作整批消失（這一邊的清單空了、queued_total 0）不能被 D4 放行。"""
    _, expected, unexpected = C.compare(_cases([], 0), _cases(UPSTREAM, 3))
    assert "status_end" in unexpected and "D4" not in expected


def test_d4_rejects_wrong_total_or_kind():
    _, _, u1 = C.compare(_cases(MINE, 1), _cases(UPSTREAM, 4))   # 少 3 不是 2
    up = copy.deepcopy(UPSTREAM)
    up[1]["kind"] = "variant"   # 多出來的不是 process 工作
    _, _, u2 = C.compare(_cases(MINE, 1), _cases(up, 3))
    assert "status_end" in u1 and "status_end" in u2


def test_d4_other_fields_still_compared():
    """核對通過只換掉 jobs、queued_total，其他欄位的差異照樣列出。"""
    mine = _cases(MINE, 1)
    mine["status_end"]["body"]["paused"] = True
    _, expected, unexpected = C.compare(mine, _cases(UPSTREAM, 3))
    assert "D4" in expected and unexpected == {"status_end": ["~ /body/paused: false -> true"]}


def test_d4_rejects_jobs_of_other_songs():
    """複審 P3-6：多出來的 all、youtube 不是被刪的那兩首歌的（fork 沒取消刪掉的歌的工作，又丟了別首的）不能放行。"""
    _, expected, unexpected = C.compare(_cases(MINE, 1), _cases(UPSTREAM, 3, upload="<id7>"))
    assert "status_end" in unexpected and "D4" not in expected
    up = copy.deepcopy(UPSTREAM)
    up[1]["song"], up[3]["song"] = "<id8>", "<id9>"   # 標籤和歌對調
    _, expected, unexpected = C.compare(_cases(MINE, 1), _cases(up, 3))
    assert "status_end" in unexpected and "D4" not in expected

def _front(lines, path="static/app.js"):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n" + "\n".join(lines) + "\n"


def test_leak_front_l6_only_allows_listed_paths():
    """2.3.5.1 審查 L6 的登記：只放行現在清單裡的路徑；整個資料夾的遞迴刪除只能是「拿掉」（Codex 審查 P2）。"""
    nsi = "installer/leihu.nsi"
    ok = ['+    RMDir /r "$INSTDIR\\library"', '-    RMDir /r "$INSTDIR"', '+    RMDir "$INSTDIR"', '+  Delete "$INSTDIR\\app.py"']
    assert C.leak_front(_front(ok, nsi)) == []
    for bad in ['+    RMDir /r "$INSTDIR"', '+    Delete "$INSTDIR\\personal.txt"', '+    RMDir /r "$INSTDIR\\Music"']:
        assert C.leak_front(_front([bad], nsi)), bad


def test_leak_front_caps_generic_lines():
    """逐行原字比對的通用行有次數上限：別的地方多出同樣的 +} 也要抓到（Codex 審查 P2）。"""
    cap = next(c[0] for f, rx, *c in C.OWN_CHANGES if f == "static/app.js" and rx == r"\+\}")   # 上限隨登記的函式結尾增加
    assert C.leak_front(_front(["+}"] * cap)) == []
    assert C.leak_front(_front(["+}"] * (cap + 1)))
    assert C.leak_front(_front(["+    unregisteredChange();"]))

def test_leak_front_caps_nsi_lines_too():
    """Codex 擴大審查 P2：路徑對了但多一行也要抓到，例如全新重裝多刪一次歌曲庫。剛好等於上限照樣放行。"""
    nsi = "installer/leihu.nsi"
    two = ['+    RMDir /r "$INSTDIR\\library"', '+    RMDir /r "$INSTDIR\\setlists"']
    assert C.leak_front(_front(two, nsi)) == []
    assert C.leak_front(_front([*two, '+    RMDir /r "$INSTDIR\\library"'], nsi))


@pytest.mark.parametrize("field", ["key", "offset"])
def test_leak_front_s1_rules_do_not_swallow_other_changes_on_the_line(field):
    """b3999f7..54eba45 Codex 全面審查：S1 的登記原本用 .* 放行同一行其他部分，上游改了同一行別的地方
    （例如速度顯示）、fork 漏移也不會報。現在只放行登記時的整行。"""
    app = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text("utf-8")
    mine = next(ln for ln in app.splitlines() if f"${{Number(t.{field})}}" in ln and "innerHTML" in ln)
    theirs = mine.replace(f"${{Number(t.{field})}}", f"${{t.{field}}}")   # 上游：沒轉成數字
    assert C.leak_front(_front(["+" + mine, "-" + theirs])) == []
    for sign, s in (("+", mine), ("-", theirs)):
        for at in (len(s) // 2, len(s) - 5):   # 舊規則的 .* 放行的是中段和行尾
            line = sign + s[:at] + "X" + s[at:]
            assert C.leak_front(_front([line])), line


# 8d 登記的說明頁新增行（新增側）。說明頁改由 frontend/src/help 產生後，static/help.html 不再有這幾行，測試直接用登記時的整行
_8D_MINE = [
    '    <tr><td>硬碟空間</td><td>有 NVIDIA 顯示卡約 7 GB；AMD 顯示卡加速版約 8 GB；沒有約 4 GB。之後每首歌約 50–100 MB</td></tr>',
    '    <tr><td>顯示卡</td><td>選配。有 NVIDIA 顯示卡（驅動程式要支援 CUDA 12.6 以上），或 AMD Radeon RX 7000、9000 系列等獨立顯示卡時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>',
    '  <p>可以，所有功能都一樣。支援的 AMD 顯示卡會用顯示卡加速（見下一題）；沒有顯示卡加速時分離和辨識比較慢：一首 4 分鐘的歌大約 5–15 分鐘（有顯示卡約 1 分鐘）。</p>',
    '  <h3>有 AMD 顯示卡可以用嗎</h3>',
    '  <p>可以。安裝或「修復與更新」偵測到 Radeon RX 7000、9000 系列等支援的 AMD 獨立顯示卡時，會自動安裝 AMD 顯示卡加速版（多下載約 1.8 GB，安裝資料夾多約 4.2 GB），高品質分離、旋律和歌詞辨識都用顯示卡。目前只在 RX 9070 XT 上實測過；安裝時顯示卡測試沒有通過會自動改裝 CPU 版，之後不再自動嘗試。內顯不會自動安裝；架構是 gfx1152、gfx1153 的內顯就算以 <code>--gpu=rocm</code> 安裝，歌詞辨識也只能用 CPU。要換回 CPU 版，在 PowerShell 執行 <code>&amp; "$env:LOCALAPPDATA\\LeihuLiantai\\python\\python.exe" "$env:LOCALAPPDATA\\LeihuLiantai\\installer.py" --repair --gpu=cpu</code>；要改用（或再試一次）AMD 顯示卡加速版，把最後的 <code>--gpu=cpu</code> 換成 <code>--gpu=rocm</code>。</p>',
]


@pytest.mark.parametrize("mine", _8D_MINE)
def test_leak_front_8d_help_rules_are_whole_lines(mine):
    """8d 的 Codex 審查：說明頁 AMD 段落的登記原本是固定開頭接 .*，同一行的 CUDA 需求、指令被改掉也不會報。"""
    path = "static/help.html"
    assert C.leak_front(_front(["+" + mine], path)) == []
    for at in range(1, len(mine)):
        line = "+" + mine[:at] + "X" + mine[at:]
        assert C.leak_front(_front([line], path)), line


# 上游 v2.4.0 被 8d 改掉的三行（刪除側）。測試不讀 git 標籤：CI 是淺層 clone
_8D_THEIRS = [
    "    <tr><td>硬碟空間</td><td>有 NVIDIA 顯示卡約 7 GB；沒有約 4 GB。之後每首歌約 50–100 MB</td></tr>",
    "    <tr><td>顯示卡</td><td>選配。有 NVIDIA 顯示卡（驅動程式要支援 CUDA 12.6 以上）時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>",
    "  <p>可以，所有功能都一樣，只是分離和辨識比較慢：一首 4 分鐘的歌大約 5–15 分鐘（有顯示卡約 1 分鐘）。</p>",
]


@pytest.mark.parametrize("theirs", _8D_THEIRS)
def test_leak_front_8d_help_removed_lines_are_whole_lines(theirs):
    """8d 的 Codex 再審：刪除側的規則也只能放行上游原本的整行（上游改了 CUDA 需求要報）。"""
    path = "static/help.html"
    assert C.leak_front(_front(["-" + theirs], path)) == []
    for at in range(1, len(theirs)):
        line = "-" + theirs[:at] + "X" + theirs[at:]
        assert C.leak_front(_front([line], path)), line


def test_leak_front_hunk_lines_that_look_like_headers():
    """Codex 擴大審查 P2：hunk 裡新增 ++x; 或刪掉 --x; 的那一行長得像檔頭（+++、---），不能跳過。"""
    assert C.leak_front(_front(["+++missingPortCounter;"]))
    assert C.leak_front(_front(["---missingPortCounter;"]))
    two_files = _front(["+}"]) + _front(["+}"], "static/help.html")
    assert any("static/help.html" in p for p in C.leak_front(two_files))

def test_unchecked_lists_changed_files_outside_front(monkeypatch):
    """Codex 擴大審查 P2：FRONT 以外、fork 改過的上游檔案列在報告裡，安裝流程的檔案已經在 FRONT。"""
    names = "app.py\ninstaller.py\nsetup/install.ps1\nstatic/app.js\nstatic/help.html\ninstaller/leihu.nsi\nrequirements-win.txt\n"
    monkeypatch.setattr(C, "_git", lambda *a: names)
    assert C.unchecked("v2.3.5") == ["app.py", "installer.py", "static/app.js", "static/help.html"]   # 說明頁是建置產生的、舊前端已凍結，都不逐行比


def test_leak_check_skips_generated_help(monkeypatch):
    """說明頁由 frontend/src/help 建置產生：漏移檢查的 git diff 要排除它，其他前端檔照樣逐行比。"""
    calls = []
    monkeypatch.setattr(C, "_git", lambda *a: calls.append(a) or "abc")   # merge-base 和 ref 同一個：只跑前端那段
    C.leak_check("v2.4.2", None)
    diff = next(a for a in calls if a[0] == "diff")
    assert ":!static/help.html" in diff and "static" in diff
    assert ":!static/app.js" in diff and ":!static/index.html" in diff   # 舊前端已凍結（legacy-frontend-retirement-plan.md 第 1 階段）


def test_front_unseen_reports_upstream_frontend_changes_not_yet_seen(monkeypatch, tmp_path):
    """sub agent 審查第 3 輪：舊前端凍結後不逐行比，改成檢查 frontend/UPSTREAM 有沒有看到這一版，不然漏移檢查擋不住沒看過的上游前端改動。"""
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "UPSTREAM").write_text("v2.4.2\n", "utf-8")
    monkeypatch.setattr(C, "ROOT", tmp_path)
    log = {"out": "static/app.js\n\nstatic/app.js\nstatic/help.html\n"}
    calls = []

    def git(*a):
        calls.append(a)
        return a[1] if a[0] == "rev-parse" else log["out"]

    monkeypatch.setattr(C, "_git", git)
    [p] = C.front_unseen("v2.4.3")
    assert "v2.4.2..v2.4.3" in p and "static/app.js、static/help.html" in p and "UPSTREAM-SYNC" in p
    assert set(C.FRONT_SKIP) <= set(calls[-1])     # git log 限定在不逐行比的前端檔
    monkeypatch.setattr(C, "leak_front", lambda diff: [])
    assert C.leak_check("v2.4.3", "v2.4.3") == [p]  # --leak 有接上這項檢查（since 和 ref 同一個：後端那段直接結束）
    log["out"] = ""
    assert C.front_unseen("v2.4.3") == []            # 上游這幾版沒動前端
    assert C.front_unseen("v2.4.2") == []            # 已經看過這一版
    (tmp_path / "frontend" / "UPSTREAM").unlink()
    assert "frontend/UPSTREAM" in C.front_unseen("v2.4.3")[0]


def _rule(name):
    return next(ok for n, _, ok in C.RULES if n == name)


def test_s3_only_allows_take_get_headers_and_raw_hash():
    """S3：只放行 send_file 的兩個標頭和原始位元組的 sha256；內容、狀態碼、其他案例照樣比對。"""
    ok = _rule("S3")
    for d in ('- /headers/Accept-Ranges="bytes"', '- /headers/Cache-Control="no-cache, max-age=0"',
              '~ /sha256: "378eadaac8200891" -> "b030fd14f3b55e2c"'):
        assert ok("take_get", d)
        assert not ok("take_audio", d)
    for d in ('~ /body/id: "a" -> "b"', "~ /status: 200 -> 404", '- /headers/Content-Type="application/json"'):
        assert not ok("take_get", d)
