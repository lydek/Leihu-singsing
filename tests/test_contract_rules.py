"""tests/contract/compare_upstream.py 的預期差異規則：只放行登記的那個差異本身（Codex r4-7）。"""

from __future__ import annotations

import copy
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "contract"))
import compare_upstream as C
import pytest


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


def test_d4_accepts_only_the_forks_queue_order():
    """評分、匯出排到別首的處理前面是預期的；沒有提前、超過自己這首的處理都不是。"""
    own, other, take, export = _job(0), _job(1, "process", "compact", ""), _job(2, "take", "t1"), _job(3, "export", "t1")
    up = [own, other, take, export, UPSTREAM[1], UPSTREAM[3]]
    for mine, ok in (([own, take, export, other], True), ([own, other, take, export], False),
                     ([take, export, own, other], False), ([own, export, take, other], False)):
        _, expected, unexpected = C.compare(_cases(mine, 4), _cases(up, 6))
        assert ("D4" in expected, unexpected == {}) == (ok, ok), mine


def test_expected_queue_order_is_the_real_one(app_module):
    """核對用的 _quick_first 和真的佇列排出來的要一樣，包括好幾首歌交錯的。"""
    import itertools

    import pipeline as P
    kinds = [("process", "a"), ("take", "a"), ("export", "b"), ("process", "b"), ("take", "c"), ("process", "c"), ("compact", "")]
    q = P.Jobs()
    for case in itertools.permutations(kinds, 5):
        q.state, q.pending = {}, []
        for n, (kind, sid) in enumerate(case):
            q.state[n] = {"id": n, "kind": kind, "song": sid, "status": "queued"}
            q.pending.insert(q._place(kind, sid), (n, None))
        want = [q.state[n] for n, _ in q.pending]
        assert C._quick_first([q.state[n] for n in range(len(case))]) == want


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


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    """真的 git repo：上游 v1、v2 兩版，回傳寫檔與 commit 的函式；工作目錄當成 fork。"""
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
                        "-c", "core.autocrlf=false", *a], cwd=tmp_path, check=True, capture_output=True)

    def write(files):
        for f, text in files.items():
            p = tmp_path / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.unlink(missing_ok=True) if text is None else p.write_text(text, "utf-8", newline="\n")

    def release(tag, files):
        write(files)
        git("add", "-A")
        git("commit", "-q", "-m", tag)
        git("tag", tag)

    git("init", "-q")
    monkeypatch.setattr(C, "ROOT", tmp_path)
    return release, write


NSI, REQ = "installer/leihu.nsi", "requirements-win.txt"
V1 = {"VERSION": "2.4.4\n", NSI: '!define VERSION "2.4.4"\nDelete "a"\nDelete "b"\nDelete "a"\n', REQ: "flask==3\n", "static/overlay.html": "x\n", "static/help.html": "h\n"}
V2 = {"VERSION": "2.4.5\n", NSI: '!define VERSION "2.4.5"\nDelete "a"\nDelete "c"\n', REQ: "flask==3\nsoxr==2.4.5\n", "static/new.html": "n\n", "static/help.html": "h2\n"}


FORK = {"VERSION": "2.4.4.2\n", NSI: V1[NSI].replace("2.4.4", "2.4.4.2")}   # 版號寫法不同，不用登記


def test_front_missing_reports_upstream_lines_not_ported(upstream):
    """上游新增的行這裡沒有、刪掉的行還在、新檔案沒拿，都要列出來；只有版號不同的行、說明頁（建置產生）不算。"""
    release, write = upstream
    release("v1", V1)
    release("v2", V2)
    write({**FORK, "static/new.html": None, REQ: V1[REQ]})   # fork 還停在 v1
    got = [p.split("：", 1)[1] for p in C.front_missing("v1", "v2")]
    assert got == ['上游刪掉的這裡還在：Delete "b"', '上游新增的這裡沒有：Delete "c"', "上游新增的這裡沒有：soxr==2.4.5", "上游有改，這裡沒有這個檔案"]


def test_front_missing_ignores_the_forks_own_changes(upstream, monkeypatch):
    """跟上了就沒有漏移：fork 自己多的行、縮排、版號都不用登記；上游少寫一次的行（Delete "a"）、說明頁也不算。
    確認過不要的行寫進 NOT_PORTED。"""
    release, write = upstream
    release("v1", V1)
    release("v2", V2)
    write({"VERSION": "2.4.5.1\n", NSI: '!define VERSION "2.4.5.1"\n!macro Mine\n  Delete "a"\n  Delete "c"\n!macroend\n', "static/overlay.html": "自己的\n", "static/help.html": "h\n"})
    assert C.front_missing("v1", "v2") == []
    write({REQ: "flask==3\n"})
    assert len(C.front_missing("v1", "v2")) == 1
    monkeypatch.setitem(C.NOT_PORTED, "soxr==2.4.5", "不用")
    assert C.front_missing("v1", "v2") == []


def test_front_missing_lines_that_look_like_headers_and_deleted_files(upstream):
    """Codex 擴大審查 P2：新增 ++x; 或刪掉 --x; 的那一行長得像檔頭（+++、---），不能跳過。上游刪掉的檔案這裡還在也要說。"""
    release, write = upstream
    release("v1", {**V1, "hotkeys.py": "--y;\n", "static/old.html": "o\n"})
    release("v2", {**V1, "hotkeys.py": "++x;\n", "static/old.html": None})
    write({"hotkeys.py": "--y;\n", "static/old.html": "o\n"})
    got = [p.split("：", 1)[1] for p in C.front_missing("v1", "v2")]
    assert got == ["上游刪掉的這裡還在：--y;", "上游新增的這裡沒有：++x;", "上游刪掉了，這裡還在"]


@pytest.mark.parametrize("change", [
    {"new": "a\nc\nb\nd\n", "done": "x\na\nc\nmine\nb\nd\n"},                     # 換了順序
    {"new": "a\nd\nb\nc\n", "done": "a\nd\nmine\nb\nc\n"},                        # 一段兩行一起搬（或 d 往前搬）
    {"new": "b\na\nb\nc\nd\n", "done": "b\nmine\na\nb\nc\nd\n"},                 # 別的地方又做一次
    {"new": "a\nb\nb\nc\nd\n", "done": "a\nb\nb\nmine\nc\nd\n"},                 # 緊接著又做一次
])
def test_front_missing_reports_moved_and_repeated_lines(upstream, change):
    """review-hub 審查：安裝檔照順序執行。上游只搬動一行、或再加一行一模一樣的，也要跟上；跟上了、中間多了自己的行不算。"""
    release, write = upstream
    old = "a\nb\nc\nd\n"
    release("v1", {**V1, NSI: old})
    release("v2", {**V1, NSI: change["new"]})
    write({NSI: "mine\n" + old})
    [p] = C.front_missing("v1", "v2")
    assert "上游搬動或又加了一次" in p
    write({NSI: change["done"]})
    assert C.front_missing("v1", "v2") == []


def test_front_missing_moved_lines_follow_not_ported(upstream, monkeypatch):
    release, write = upstream
    release("v1", {**V1, NSI: "a\nb\nc\n"})
    release("v2", {**V1, NSI: "a\nc\nb\n"})
    write({NSI: "a\nb\nc\n"})
    monkeypatch.setitem(C.NOT_PORTED, "b", "不用")
    monkeypatch.setitem(C.NOT_PORTED, "c", "不用")
    assert C.front_missing("v1", "v2") == []


def test_front_missing_reports_python_indentation(upstream):
    """Codex 審查：Python 的縮排有意義。上游只把 return 移到 if 外面，也要跟上；行尾空白、其他檔案的縮排照樣不計。"""
    release, write = upstream
    inside, outside = ("if x:\n    go()\n    return y\n", "if x:\n    go()\nreturn y\n")
    release("v1", {**V1, "hotkeys.py": inside})
    release("v2", {**V1, "hotkeys.py": outside})
    write({"hotkeys.py": inside})
    got = [p.split("：", 1)[1] for p in C.front_missing("v1", "v2")]
    assert got == ["上游刪掉的這裡還在：    return y", "上游新增的這裡沒有：return y"]
    write({"hotkeys.py": outside.replace("go()", "go()  ")})
    assert C.front_missing("v1", "v2") == []


def test_front_missing_compares_the_content_of_binary_files(upstream, monkeypatch):
    """Codex 審查：圖示、字型沒有行可以比，上游換了、這裡還是舊的也要說。fork 刻意用自己的就登記檔案路徑。"""
    release, write = upstream
    icon = "static/icon.ico"
    release("v1", {**V1, icon: "\0old"})
    release("v2", {**V1, icon: "\0new"})
    assert C.front_missing("v1", "v2") == []
    write({icon: "\0old"})
    assert C.front_missing("v1", "v2") == [f"前端／安裝檔 {icon}：上游換了內容，這裡的不一樣"]
    monkeypatch.setitem(C.NOT_PORTED, icon, "fork 自己的圖示")
    assert C.front_missing("v1", "v2") == []


def test_leak_check_uses_the_last_synced_version(upstream, monkeypatch):
    """範圍是上次同步的版本到新版本；已經同步到這一版就沒有要檢查的，--since 可以重查。"""
    release, write = upstream
    monkeypatch.setattr(C, "front_unseen", lambda ref: [])
    release("v1", V1)
    release("v2", V2)
    write(FORK)
    assert C.leak_base("v2", None) == "" and C.leak_check("v2", None) == []   # HEAD 就是 v2
    assert C.leak_base("v2", "v1") == "v1" and len(C.leak_check("v2", "v1")) == 2
    C._git("checkout", "-q", "-f", "-b", "mine", "v1")   # 上次同步的是 v1，之後兩邊各有自己的 commit
    release("f1", FORK)
    assert C.leak_base("v2", None) == C._git("rev-parse", "v1").strip()
    assert len(C.leak_check("v2", None)) == 4   # Delete "b"、Delete "c"、soxr、new.html


def test_absent_lists_new_upstream_files_not_taken(upstream, monkeypatch):
    """review-hub 審查：上游新加的後端檔案不在 FRONT，也沒有被 fork 改過，原本哪裡都不會列出來。"""
    release, write = upstream
    release("v1", V1)
    release("v2", {**V1, "mms.py": "x = 1\n", "tests/t.py": "", "static/new.html": "n\n"})
    assert C.absent("v1", "v2") == []
    write({"mms.py": None, "tests/t.py": None, "static/new.html": None})
    assert [p.split("：")[0] for p in C.absent("v1", "v2")] == ["mms.py"]   # static 由 front_missing 列
    monkeypatch.setattr(C, "front_unseen", lambda ref: [])
    assert sum("mms.py" in p for p in C.leak_check("v2", "v1")) == 1
    monkeypatch.setitem(C.NOT_PORTED, "mms.py", "不用")
    assert C.absent("v1", "v2") == []


def test_unchecked_lists_changed_files_outside_front(monkeypatch):
    """Codex 擴大審查 P2：FRONT 以外、fork 改過的上游檔案列在報告裡，安裝流程的檔案已經在 FRONT。"""
    names = "app.py\ninstaller.py\nsetup/install.ps1\nstatic/app.js\nstatic/help.html\ninstaller/leihu.nsi\nrequirements-win.txt\n"
    monkeypatch.setattr(C, "_git", lambda *a: names)
    assert C.unchecked("v2.3.5") == ["app.py", "installer.py", "static/app.js", "static/help.html"]   # 說明頁是建置產生的、舊前端已移除，都不逐行比（front_unseen 檢查上游改了沒）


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


@pytest.mark.parametrize("cmd", [("numeric/run.py", "a", "b", "c", "d", "--kind=similarity"), ("numeric/baseline.py", "--floor-version=v2"),
                                 ("numeric/compare.py", "a", "b", "--similar", "--floor=x"), ("contract/compare_upstream.py", "--leak", "--sinc=v2"),
                                 ("numeric/compare.py", "a", "b", "--similar=false"),   # 旗標多給值：不能當成有開
                                 ("numeric/baseline.py", "--plan")],   # 要給值的沒給
                         ids=lambda c: c[0])
def test_tools_refuse_options_they_do_not_know(cmd):
    """Codex 審查：打錯或已經刪掉的選項不能當作沒寫，不然跑的不是使用者要的條件，結果卻說通過。"""
    tests = Path(__file__).resolve().parent
    r = subprocess.run([sys.executable, str(tests / cmd[0]), *cmd[1:]], capture_output=True, encoding="utf-8", cwd=tests.parent,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60)
    assert r.returncode == 2 and r.stdout.startswith("不認得或沒給值的選項：--" + cmd[-1][2:].split("=")[0]), r.stdout + r.stderr


@pytest.mark.parametrize("arg", [r"--label=D:\experiments", "--label=..", "--label=../x", "--label=a/b", "--timeout=2h", "--timeout=nan",
                                 "--timeout=0", "--timeout=0.0001", "--timeout=4294967.296", "--device=gpu"])
def test_baseline_checks_its_options_before_deleting_anything(arg, monkeypatch, capsys, tmp_path):
    """Codex 全面審查：標籤是路徑時會刪掉那裡的 run1、run2；秒數、裝置填錯時先刪掉上次錄好的才報錯。"""
    import baseline

    for k in ("INPUTS", "MODELS"):   # 就算沒擋下來，也不會真的開始錄
        monkeypatch.setattr(baseline, k, tmp_path / "none")
    monkeypatch.setattr(sys, "argv", ["baseline.py", "v2.4.4", arg])
    assert baseline.main() == 2 and "選項的值不對" in capsys.readouterr().out
    for timeout in ("60", "4000000"):
        monkeypatch.setattr(sys, "argv", ["baseline.py", "v2.4.4", "--label=desktop-9900x3d_測試.1", f"--timeout={timeout}", "--device=cpu"])
        assert baseline.main() == 2 and "找不到" in capsys.readouterr().out


def test_options_need_their_values(capsys):
    """review-hub 審查：--plan= 後面是空的（指令裡的變數沒有值），等於沒給：不能照預設的計畫跑。"""
    known = ("plan=", "similar")
    with pytest.raises(SystemExit):
        C.PLAN.options(["--plan="], known)
    assert "--plan=" in capsys.readouterr().out
    assert C.PLAN.options(["--plan=x.json", "--similar"], known) == {"plan": "x.json", "similar": ""}
