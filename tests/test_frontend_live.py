"""review-refactor-dimensions.md F3、F5：調整視窗的 Space 快捷鍵、錄音上傳遇到搬移中。

F3：Space 快捷鍵蓋掉鍵盤移到按鈕上的按鍵（static/timing.html）。
F5：錄音上傳遇到「搬移中」要等搬完再送，不能丟掉（前端靠伺服器訊息開頭認出）。
主畫面的其他項目（F2、F4、F6–F12、F15）已移到 frontend/scripts/check-*.mts 和 tests/e2e（舊前端已移除）。
從原始碼切出程式，配上假的 DOM 用 node 跑。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jsslice import js_listener

ROOT = Path(__file__).resolve().parents[1]
node = shutil.which("node")
pytestmark = pytest.mark.skipif(not node, reason="沒有 node")
API = (ROOT / "frontend" / "src" / "lib" / "api.ts").read_text("utf-8")
TIMING = (ROOT / "static" / "timing.html").read_text("utf-8")


def _run(code: str) -> dict:
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- F3


def _keys(listener: str, env: str, presses: str) -> dict:
    stubs = """
let handler = null;
const document = { addEventListener: (t, f) => { if (t === "keydown") handler = f; }, activeElement: null };
const el = (tag, keyboard) => ({ tagName: tag,
  matches: sel => (/button/.test(sel) && tag === "BUTTON" || /checkbox/.test(sel) && tag === "INPUT") && (!sel.includes(":focus-visible") || keyboard) });
function press(code, target, repeat = false) {
  document.activeElement = target;
  let prevented = false;
  handler({ code, key: code, repeat, target, preventDefault: () => (prevented = true), ctrlKey: false, altKey: false, metaKey: false });
  return prevented;
}
"""
    return _run(stubs + env + listener + presses)


def test_timing_window_space_on_a_keyboard_focused_button():
    """滑鼠最後按的按鈕（pointerFocus）照舊播放／暫停，其他按鈕是按那個按鈕；實際瀏覽器裡的行為見 e2e
    test_timing_window_space_on_buttons（Chromium 在按鍵當下讓滑鼠點過的按鈕也變成 :focus-visible，這裡模擬不到）。
    勾選框也一樣：鍵盤移過去的是勾選，滑鼠點過的是播放（見 test_timing_window_space_after_clicking_a_checkbox）。"""
    env = 'const sent = [];\nconst send = c => sent.push(c.a);\nconst BTN = ":is(button, summary, [role=button], input[type=checkbox])";\nlet pointerFocus = null;\n'
    presses = """
const mouse = el("BUTTON", true);
pointerFocus = mouse;
const r = [press("Space", el("BUTTON", true)), press("Space", mouse), press("Space", el("INPUT", true))];
console.log(JSON.stringify({ r, sent }));
"""
    out = _keys(js_listener(TIMING, 'document.addEventListener("keydown", e => {', "static/timing.html"), env, presses)
    assert out == {"r": [False, True, False], "sent": ["toggle"]}


def test_timing_window_held_keys_count_once():
    """按住空白鍵只切換一次播放；按住 Enter 只有「對準」不重複，±0.1 照樣連續微調。"""
    env = 'const sent = [];\nconst send = c => sent.push(c.a);\nconst BTN = ":is(button, summary, [role=button])";\nlet pointerFocus = null;\n'
    presses = """
const btn = a => ({ ...el("BUTTON", true), dataset: { a } });
const page = el("BODY", false);
const r = [press("Space", page), press("Space", page, true), press("Enter", btn("now")), press("Enter", btn("now"), true), press("Enter", btn("p"), true)];
console.log(JSON.stringify({ r, sent }));
"""
    out = _keys(js_listener(TIMING, 'document.addEventListener("keydown", e => {', "static/timing.html"), env, presses)
    assert out == {"r": [True, True, False, True, False], "sent": ["toggle"]}


# ---------------------------------------------------------------- F5


def test_take_upload_recognises_the_servers_moving_message(app_module, monkeypatch):
    """前端靠訊息開頭認出「搬移中被擋」；伺服器改了訊息，搬移中唱完的錄音又會被丟掉。"""
    import pipeline as P

    prefix = re.search(r'e\.message\.startsWith\("([^"]+)"\)', API).group(1)
    monkeypatch.setitem(P.STORAGE, "moving", True)
    with pytest.raises(P.UserError) as ei, P.library_writer(wait=False):
        pass
    assert str(ei.value).startswith(prefix)
    assert app_module.app.test_client().post("/api/songs/x/takes").get_json()["error"].startswith(prefix)
