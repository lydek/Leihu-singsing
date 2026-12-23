"""前端煙霧測試：只測高價值路徑（開頁、切頁、選單、暫停列、分享視窗、快捷鍵與焦點、直播清單）。每個測試結束時都檢查沒有 console 錯誤、頁面例外
（conftest.py 的 page fixture）。測的是新前端（static/v2，conftest.py 要求先建置），只用畫面上的元素和 HTTP API 操作。"""

from __future__ import annotations

import io
import json
import re
import time
import urllib.request
import wave
from itertools import pairwise
from urllib.parse import urlparse

import pytest

pytestmark = pytest.mark.e2e

SONGS = {"e2esong01": "測試歌一", "e2esong02": "測試歌二"}   # conftest.py 放進歌曲庫的兩首
SID1, SID2 = SONGS


def _expect():
    from playwright.sync_api import expect

    return expect


def _open_song(page, sid: str) -> None:
    """在歌曲庫按那首歌的「練唱」。"""
    page.locator(".song", has_text=SONGS[sid]).get_by_role("button", name="練唱", exact=True).click()
    _expect()(page.locator("#p-title")).to_contain_text(SONGS[sid])


def _remote_open(server: str, sid: str) -> None:
    """遠端開歌（/api/remote/open，給本機程式用，不帶 Origin）：畫面在下一次輪詢時換歌。"""
    req = urllib.request.Request(f"{server}/api/remote/open", data=json.dumps({"id": sid}).encode(),  # noqa: S310  本機伺服器
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).close()  # noqa: S310  本機伺服器


def _kb_focus(page, selector: str) -> None:
    """用鍵盤的方式把焦點移到按鈕上（:focus-visible）：先按一下 Shift，瀏覽器才把接下來的焦點當成鍵盤操作。"""
    page.keyboard.press("Shift")
    page.locator(selector).focus()
    assert page.locator(selector).evaluate("e => e.matches(':focus-visible')"), selector


def _watch_play(page) -> None:
    """記下「播放」鈕文字的每一次變化。這幾首只有 1 秒：等一下再看現在的文字的話，錯誤開始播放的也早就播完了。"""
    page.evaluate("""() => { const p = document.getElementById("play"); window.playLog = [];
        new MutationObserver(() => window.playLog.push(p.textContent)).observe(p, { childList: true, characterData: true, subtree: true }); }""")


def _played(page, want: bool) -> None:
    """從上次看到現在有沒有開始播放（「播放」鈕換成「暫停」或「載入中…」）；有的話等它播完停下。看完清空紀錄。"""
    if want:
        page.wait_for_function("window.playLog.some(t => t !== '播放')")
        page.wait_for_function("document.getElementById('play').textContent === '播放'", timeout=10_000)
    else:
        page.wait_for_timeout(300)
        log = page.evaluate("window.playLog")
        assert all(t == "播放" for t in log), log
    page.evaluate("window.playLog = []")


def test_home_loads(page):
    page.goto("/")
    expect = _expect()
    expect(page.locator("#view-lib")).to_be_visible()
    for title in SONGS.values():
        expect(page.get_by_text(title).first).to_be_visible()
    page.wait_for_timeout(500)  # 讓第一輪 /api/status 輪詢跑完，錯誤才收得到


def test_settings_and_help_round_trip(page, server):
    page.goto("/")
    expect = _expect()
    page.click("#btn-settings")
    expect(page.locator("#settings")).to_be_visible()
    for tab in page.locator("#settings [role=tab]").all():
        tab.click()
    page.click("#cfg-close")
    expect(page.locator("#settings")).to_be_hidden()
    page.click("#nav-help")
    page.wait_for_url("**/static/help.html")
    page.click("#back")
    page.wait_for_url(f"{server}/")
    expect(page.locator("#view-lib")).to_be_visible()


@pytest.mark.parametrize(("btn", "pop", "song"), [
    ("#disp-btn", "#disp-pop", True),
    ("#more-btn", "#more-pop", True),
    ("#lib-more-btn", "#lib-more-pop", False),
])
@pytest.mark.parametrize("inside", [False, True], ids=["focus-on-button", "focus-in-menu"])
def test_menu_escape_closes_and_refocuses(page, btn, pop, song, inside):
    """fork 09911c2：點按鈕打開選單後焦點在按鈕上，Esc 也要關掉選單（上游把 Esc 掛在選單上）；
    焦點移進選單裡時按 Esc，焦點要回到按鈕（不然會停在已經藏起來的選單裡）。"""
    page.goto("/")
    expect = _expect()
    if song:
        _open_song(page, SID1)
    page.click(btn)
    expect(page.locator(pop)).to_be_visible()
    expect(page.locator(btn)).to_have_attribute("aria-expanded", "true")
    if inside:
        page.locator(f"{pop} button").first.focus()
        expect(page.locator(btn)).not_to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(pop)).to_be_hidden()
    expect(page.locator(btn)).to_have_attribute("aria-expanded", "false")
    expect(page.locator(btn)).to_be_focused()


def test_paused_keeps_queue_toggle(page):
    """fork 09911c2：全部暫停時佇列列不藏，「展開排隊清單」看得到；「全部暫停」藏起來，改用「繼續處理」。"""

    def fake_status(route):
        st = route.fetch().json()
        st["live"] = {**(st.get("live") or {}), "paused": True}
        st["jobs"] = [
            {"id": "e2ejob1", "kind": "process", "status": "running", "song": SID1, "label": SONGS[SID1],
             "step": "分離人聲", "progress": 0.3, "created": 2, "order": 0},
            {"id": "e2ejob2", "kind": "process", "status": "queued", "song": SID2, "label": SONGS[SID2],
             "step": "", "progress": 0, "created": 1, "order": 1},
        ]
        route.fulfill(content_type="application/json", body=json.dumps(st))

    page.route("**/api/status*", fake_status)
    page.goto("/")
    expect = _expect()
    expect(page.locator("#jobs-paused")).to_be_visible()
    expect(page.locator("#jobs-resume")).to_be_visible()
    expect(page.locator("#jobs-toggle")).to_be_visible()
    expect(page.locator("#jobs-toggle")).to_contain_text("1 首")
    expect(page.locator("#jobs-pause")).to_be_hidden()


def test_switching_song_closes_share(page, server):
    """換歌時（遠端、快捷鍵、待唱清單）分享視窗開著也要關掉：分享的是上一首的錄音。用遠端開歌換。"""
    with page.expect_response(lambda r: "/api/status" in r.url):   # 第一次輪詢只記下遠端開歌的序號，之後的請求才會開歌
        page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.locator("#takes .take").first.click()
    page.click("#share-take")
    expect(page.locator("#share")).to_be_visible()
    _remote_open(server, SID2)
    expect(page.locator("#p-title")).to_contain_text(SONGS[SID2], timeout=15_000)   # 沒有工作時每 5 秒才輪詢一次
    expect(page.locator("#share")).to_be_hidden()


def test_judge_toggle_in_display_menu(page):
    """「顯示 ▾」裡的「每句評分」和「我的演唱」的勾選框是同一個設定（新前端移植時漏掉，legacy-frontend-retirement-plan.md 第 2 階段補上）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#disp-btn")
    btn, box = page.locator("#judge-btn"), page.locator("#judge-on")
    expect(btn).to_have_class(re.compile(r"\bon\b"))   # 預設開著
    expect(box).to_be_checked()
    btn.click()
    expect(btn).not_to_have_class(re.compile(r"\bon\b"))
    expect(box).not_to_be_checked()
    expect(btn).to_have_text("已關閉")      # 按鈕寫目前的狀態，名稱（aria-label）不變
    expect(btn).to_have_attribute("aria-label", "每句評分")


def test_char_edit_restores_lyrics_on_melody_after_resizing(page):
    """逐字調整時暫時把字顯示在旋律上，關掉後回到原本的設定；中途拉「旋律上的字級」也一樣（上游的行為）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    show, edit, on = page.locator("#lyr-show"), page.locator("#lyr-edit"), re.compile(r"\bon\b")

    def set_show(want: bool) -> None:
        page.click("#disp-btn")
        if bool(on.search(show.get_attribute("class") or "")) != want:
            show.click()
        page.keyboard.press("Escape")

    for want in (False, True):
        set_show(want)
        if not edit.is_visible():
            page.click("#adj-btn")
        edit.click()
        expect(show).to_have_class(on)
        page.locator("#lyr-size").evaluate("e => { e.value = 30; e.dispatchEvent(new Event('input', { bubbles: true })); }")
        edit.click()
        (expect(show).to_have_class if want else expect(show).not_to_have_class)(on)


def test_queue_reorder_keeps_focus(page):
    """fork（F4 審查）：用鍵盤按排隊清單的 ▲▼，那一列被搬動後焦點還在那顆按鈕上，不會掉回 body、要從頭 Tab。
    哪一列被搬動看瀏覽器和框架的做法，所以兩個方向各按一次。"""
    jobs = {
        "e2ejob2": {"id": "e2ejob2", "kind": "process", "status": "queued", "song": SID2, "label": SONGS[SID2],
                    "step": "", "progress": 0, "created": 2},
        "e2ejob3": {"id": "e2ejob3", "kind": "process", "status": "queued", "song": SID1, "label": SONGS[SID1],
                    "step": "", "progress": 0, "created": 3},
    }
    order = ["e2ejob2", "e2ejob3"]

    def fake_status(route):
        st = route.fetch().json()
        st["jobs"] = [{"id": "e2ejob1", "kind": "process", "status": "running", "song": SID1, "label": SONGS[SID1],
                       "step": "分離人聲", "progress": 0.3, "created": 1, "order": None}]
        st["jobs"] += [{**jobs[j], "order": n} for n, j in enumerate(order)]
        route.fulfill(content_type="application/json", body=json.dumps(st))

    def fake_move(route):
        jid = urlparse(route.request.url).path.split("/")[-2]
        i = order.index(jid)
        order.insert(max(0, min(len(order) - 1, i + json.loads(route.request.post_data)["delta"])), order.pop(i))
        route.fulfill(content_type="application/json", body="{}")

    page.route("**/api/status*", fake_status)
    page.route("**/api/jobs/*/move", fake_move)
    page.goto("/")
    expect = _expect()
    page.click("#jobs-toggle")
    rows = page.locator("#jobs .job")
    def row(n):   # 用標籤找列，不用位置：輪詢回應晚到時順序可能暫時翻回去
        return rows.filter(has_text=f"#{n} {SONGS[SID1]}")

    expect(rows.nth(2)).to_contain_text(f"#2 {SONGS[SID1]}")
    focused = "(() => { const a = document.activeElement; return [a.textContent, a.closest('.job')?.textContent || ''] })()"
    for before, arrow, after in [(2, "▲", 1), (1, "▼", 2)]:
        row(before).locator(".job-mv", has_text=arrow).focus()
        page.keyboard.press("Enter")
        expect(rows.nth(after)).to_contain_text(f"#{after} {SONGS[SID1]}")
        text, job = page.evaluate(focused)
        assert text == arrow and f"#{after} {SONGS[SID1]}" in job, (arrow, text, job)
    order.remove("e2ejob3")            # 有焦點的那列做完、消失了：不把焦點塞到別的地方
    expect(rows).to_have_count(2)
    assert page.evaluate("document.activeElement === document.body")


def test_timing_window_poll_stops_and_reopen_restarts_count(page):
    """fork：逐句調整視窗關掉後，連續 5 次輪詢都說視窗不在就停，同步也跟著停（不再定時 POST）；
    快停之前重開，要從頭數，不能把新開的視窗當成已關掉（舊前端 test_review_perf 的兩個 timing 測試）。"""
    held, posts = [], []
    page.route("**/api/timing/cmds*", lambda r: held.append(r))   # 先扣住，由測試一次回一個
    page.route("**/api/timing/state", lambda r: posts.append(1) or r.fulfill(content_type="application/json", body="{}"))
    page.on("popup", lambda p: p.close())   # 調整視窗本身不在這裡測

    def answer() -> bool:
        """回下一次輪詢「視窗不在」；2 秒內沒有下一次輪詢就回傳 False。"""
        for _ in range(40):
            if held:
                held.pop(0).fulfill(content_type="application/json", body=json.dumps({"seq": 0, "cmds": [], "alive": False}))
                return True
            page.wait_for_timeout(50)
        return False

    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-time")
    page.click("#timing-pop")
    assert all(answer() for _ in range(3))
    page.click("#timing-pop")          # 還在輪詢時重開
    n = 0
    while answer():
        n += 1
    assert n == 5, n                   # 沒有從頭數時，再 2 次就停
    sent = len(posts)
    page.wait_for_timeout(6000)        # 同步在沒變化時也每 5 秒送一次
    assert len(posts) == sent, (sent, len(posts))


def test_practice_keys_respect_keyboard_focus_and_dialogs(page):
    """fork（F3）：練唱畫面鍵盤移到按鈕上時，Space 是按那個按鈕，不是播放／暫停；滑鼠點過的按鈕（包括選單選完把焦點還回去的
    按鈕）、沒有焦點時照舊播放。對話框開著時方向鍵不跳（舊前端 test_space_on_a_keyboard_focused_button_presses_the_button）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    seek = page.locator("#seek")
    expect(page.locator("#time")).to_contain_text("/ 0:01")   # 音訊載好了：跳轉才有長度可以跳
    _watch_play(page)
    _kb_focus(page, "#disp-btn")
    page.keyboard.press("Space")
    expect(page.locator("#disp-pop")).to_be_visible()
    _played(page, False)
    page.keyboard.press("Escape")
    page.click("#btn-settings")
    expect(page.locator("#settings")).to_be_visible()
    page.locator("#cfg-close").focus()   # 對話框裡的按鈕（不是輸入框：輸入框本來就不處理快捷鍵）
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(300)
    expect(seek).to_have_value("0")
    page.click("#cfg-close")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("ArrowRight")    # 對話框關掉之後照常：往後 3 秒（這首只有 1 秒，到結尾）
    expect(seek).to_have_value("1")
    page.keyboard.press("ArrowLeft")
    expect(seek).to_have_value("0")
    page.click("#loop-btn")              # 滑鼠點過的按鈕：Space 照舊播放
    assert not page.locator("#loop-btn").evaluate("e => e === document.activeElement && e.matches(':focus-visible')")
    page.keyboard.press("Space")
    _played(page, True)
    page.click("#more-btn")              # 滑鼠在選單裡選了一項：選單在 click 時把焦點還給「⋯」（popPick）
    page.click("#more-keys")
    expect(page.locator("#more-pop")).to_be_hidden()
    page.click("#keys-close")
    assert page.evaluate("document.activeElement.id") == "more-btn"
    page.keyboard.press("Space")         # 照舊播放，不是重開選單
    _played(page, True)
    expect(page.locator("#more-pop")).to_be_hidden()
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Space")         # 沒有焦點：播放
    _played(page, True)


def test_fine_tune_keys_yield_to_focused_buttons_and_dialogs(page):
    """逐字微調視窗（#ft）開著時鍵盤給它用，但鍵盤移到視窗裡的按鈕上時 Space 是按那個按鈕（fork F3）；對話框蓋在上面時
    方向鍵、Esc 給對話框（Codex 審查）（舊前端 test_fine_tune_space_on_a_keyboard_focused_button、
    test_fine_tune_keys_yield_to_a_dialog_on_top）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:01")
    page.click("#adj-btn")
    page.click("#ft-open")
    ft, sel, loop = page.locator("#ft"), page.locator("#ft-sel-c"), page.locator("#ft-loop")
    expect(ft).to_be_visible()
    expect(sel).to_have_text("測")
    _watch_play(page)
    on = loop.get_attribute("aria-pressed")
    off = {"true": "false", "false": "true"}[on]
    _kb_focus(page, "#ft-loop")
    page.keyboard.press("Space")
    expect(loop).to_have_attribute("aria-pressed", off)
    _played(page, False)
    loop.click()                         # 滑鼠點過的按鈕：Space 照舊播放這三句
    expect(loop).to_have_attribute("aria-pressed", on)
    page.keyboard.press("Space")
    _played(page, True)
    expect(loop).to_have_attribute("aria-pressed", on)
    # 有對話框蓋在微調視窗上面：用一個一般的 <dialog>，Esc 由瀏覽器關（ModalDialog 的 Esc 要按它自己的關閉鈕）
    page.evaluate("""document.body.insertAdjacentHTML("beforeend", '<dialog id="e2e-dlg">上面的對話框</dialog>');
        document.getElementById("e2e-dlg").showModal();""")
    dlg = page.locator("#e2e-dlg")
    assert page.evaluate("document.activeElement.id") == "e2e-dlg"   # 不是輸入框：輸入框本來就不處理快捷鍵
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()
    expect(ft).to_be_visible()
    expect(sel).to_have_text("測")
    page.keyboard.press("ArrowRight")    # 對話框關掉之後照常：選下一個字
    expect(sel).to_have_text("試")


def test_live_list_add_button_and_open_errors(page):
    """fork（F15）：直播模式的歌曲清單，「＋」是並排的按鈕（原本是按鈕裡的 span，鍵盤到不了），沒處理好的歌沒有；
    開歌失敗要說（舊前端 test_live_list_add_is_its_own_button_and_open_errors_are_shown）。"""
    queue: list[str] = []

    def songs(route):
        data = route.fetch().json()
        data.append({"id": "e2esong09", "title": "還沒處理", "artist": "", "key": 0, "steps": {"import": True}})
        route.fulfill(content_type="application/json", body=json.dumps(data))

    def prefs(route):   # 待唱清單存在伺服器：這裡用假的，不留給後面的測試
        if route.request.method == "GET":
            route.fulfill(content_type="application/json", body=json.dumps({**route.fetch().json(), "liveQueue": queue}))
            return
        body = json.loads(route.request.post_data or "{}")
        if "liveQueue" not in body:
            route.continue_()
            return
        queue[:] = body["liveQueue"]
        route.fulfill(content_type="application/json", body="{}")

    page.route("**/api/songs", songs)
    page.route("**/api/ui-prefs", prefs)
    page.route(re.compile(rf".*/api/songs/{SID2}$"), lambda r: r.fulfill(
        status=500, content_type="application/json", body=json.dumps({"error": "測試：開不起來"})))
    page.goto("/")
    expect = _expect()
    expect(page.locator("#lib-pick")).to_be_visible()
    page.click("#live-toggle")
    expect(page.locator("#lib-pick")).to_have_count(0)   # 多選列在直播模式不顯示，按鈕也不放
    rows = page.locator("#songs .live-row")
    row = rows.filter(has_text=SONGS[SID1])
    expect(row.locator(":scope > button")).to_have_count(2)
    add = row.locator(":scope > button.add")
    expect(add).to_have_attribute("aria-label", f"把「{SONGS[SID1]}」加進待唱清單")
    expect(row.locator(".live-song")).not_to_contain_text("＋")
    raw = rows.filter(has_text="還沒處理")
    expect(raw.locator(":scope > button")).to_have_count(1)
    expect(raw.locator(".live-song")).to_be_disabled()
    _kb_focus(page, f"#songs .live-row:has-text('{SONGS[SID1]}') > button.add")
    page.keyboard.press("Enter")
    expect(page.locator("#toast")).to_have_text("已加入待唱清單（第 1 首）")
    assert queue == [SID1], queue
    rows.filter(has_text=SONGS[SID2]).locator(".live-song").click()
    expect(page.locator("#toast")).to_have_text("測試：開不起來")
    expect(page.locator("#view-lib")).to_be_visible()
    page.errors[:] = [e for e in page.errors if "status of 500" not in e]   # 上面故意回 500：瀏覽器會記一筆載入失敗


def test_toast_shown_before_a_dialog_stays_on_top(page):
    """toast 顯示中才打開的對話框會蓋住它（頂層依顯示順序）：ModalDialog 打開時把 toast 重新顯示一次，排到最上面（sub agent 審查；
    舊前端 test_toast_already_shown_moves_above_a_dialog_opened_later）。對話框開著時外面的元素是 inert，點擊判定會略過 toast，
    看不出誰在上面：改記下 toast 每次顯示時開著的對話框。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Control+z")     # 沒有可以復原的修改：跳 toast
    toast = page.locator("#toast")
    expect(toast).to_have_text("沒有可以復原的歌詞修改")
    toast.evaluate("""t => { const show = t.showPopover.bind(t); window.shownOver = [];
        t.showPopover = () => { window.shownOver.push(document.querySelector("dialog:modal")?.id ?? null); show(); }; }""")
    page.keyboard.press("?")             # 快捷鍵一覽
    expect(page.locator("#keys-dlg")).to_be_visible()
    assert page.evaluate("window.shownOver") == ["keys-dlg"]
    expect(toast).to_be_visible()


def test_timing_window_space_on_buttons(page):
    """逐句調整視窗（static/timing.html）：鍵盤移到按鈕上時 Space 是按那個按鈕，滑鼠點過的按鈕、沒有焦點時照舊播放／暫停
    （fork F3；Chromium 在按鍵當下讓滑鼠點過的按鈕也變成 :focus-visible，不能靠它分辨）。"""
    sent: list[str] = []
    page.route("**/api/timing/cmd", lambda r: sent.append(json.loads(r.request.post_data)["cmd"]["a"])
               or r.fulfill(content_type="application/json", body="{}"))

    def wait_sent(want: list[str]) -> None:
        for _ in range(40):
            if sent == want:
                return
            page.wait_for_timeout(50)
        assert sent == want, sent

    page.goto("/timing")
    _kb_focus(page, "#b-back")
    page.keyboard.press("Space")         # 按「−5 秒」
    wait_sent(["seekrel"])
    page.click("#b-back")
    wait_sent(["seekrel", "seekrel"])
    page.keyboard.press("Space")         # 滑鼠點過的按鈕：播放／暫停，不再按一次
    wait_sent(["seekrel", "seekrel", "toggle"])
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Space")
    wait_sent(["seekrel", "seekrel", "toggle", "toggle"])


def test_sing_panel_stays_inside_with_long_mic_name(page):
    """2.4.2.1 實測：麥克風名稱很長時，「我的演唱」的內容超出面板、蓋到右邊的歌詞面板。.panel 是 grid，唯一的那一欄
    跟著最寬的內容撐開，而 <select> 有多寬看最長的選項。兩欄版面（寬 900 以上）左欄最窄時，面板裡的東西都要在面板內。"""
    page.set_viewport_size({"width": 950, "height": 800})
    page.goto("/")
    _open_song(page, SID1)
    page.locator("#mic-dev").evaluate("""s => { const o = document.createElement("option");
        o.value = "e2e-long"; o.textContent = "麥克風 (2- Versati go AM310G2) (07ca:1003) 很長的裝置名稱"; s.append(o); }""")
    out = page.locator("#mic-dev").evaluate("""s => { const p = s.closest(".panel"), r = p.getBoundingClientRect();
        return [...p.querySelectorAll("*")].filter(e => e.getClientRects().length && e.getBoundingClientRect().right > r.right + 0.5)
            .map(e => e.id || e.className || e.tagName); }""")
    assert out == []


def test_fine_tune_locks_page_scroll(page):
    """2.4.2.1 實測：逐字微調視窗蓋滿畫面，但底下的練唱畫面還能捲動，右邊多一條用不到的捲軸。開著時頁面不捲動，關掉後恢復。"""
    page.set_viewport_size({"width": 950, "height": 600})   # 練唱畫面比視窗高，頁面有捲軸
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    overflow = "() => getComputedStyle(document.documentElement).overflowY"
    assert page.evaluate(overflow) != "hidden"
    page.click("#adj-btn")
    page.click("#ft-open")
    expect(page.locator("#ft")).to_be_visible()
    assert page.evaluate(overflow) == "hidden"
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    assert page.evaluate(overflow) != "hidden"


def test_fine_tune_moves_focus_in_and_back(page):
    """逐字微調視窗不是原生 dialog：打開時焦點要進到「播放這三句」，底下設成 inert；關掉後焦點回到開它的按鈕（審查：原本掉在 body）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#adj-btn")
    page.click("#ft-open")
    expect(page.locator("#ft")).to_be_visible()
    expect(page.locator("#ft-play")).to_be_focused()
    assert page.evaluate("document.querySelector('#app > main').inert")
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    expect(page.locator("#ft-open")).to_be_focused()
    assert not page.evaluate("document.querySelector('#app > main').inert")


def test_align_result_opens_fine_tune(page):
    """對齊完成後，結果旁邊的按鈕直接打開逐字微調視窗；關掉後焦點回到按鈕，復原對齊後按鈕收掉。"""
    page.route("**/align/local", lambda r: r.fulfill(json={"job": "e2ealign"}))
    page.route("**/api/jobs/e2ealign", lambda r: r.fulfill(json={"id": "e2ealign", "status": "done", "step": "", "progress": 1}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    btn = page.locator("#align-ft")
    expect(btn).to_have_count(0)
    page.click("#align-local")
    _kb_focus(page, "#align-ft")
    page.keyboard.press("Enter")
    expect(page.locator("#ft")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    expect(btn).to_be_focused()
    page.get_by_role("button", name="復原", exact=True).click()
    expect(btn).to_have_count(0)


def test_fine_tune_opened_by_keyboard_space_plays(page):
    """用鍵盤打開逐字微調視窗後按 Space：播放這三句，視窗不能被關掉（審查：焦點原本放在「完成」，Space 就按下「完成」）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:01")
    page.click("#adj-btn")
    _kb_focus(page, "#ft-open")
    page.keyboard.press("Enter")
    expect(page.locator("#ft")).to_be_visible()
    expect(page.locator("#ft-play")).to_be_focused()
    _watch_play(page)
    page.keyboard.press("Space")
    _played(page, True)
    expect(page.locator("#ft")).to_be_visible()



def test_settings_tabs_arrow_keys(page):
    """設定的分頁列：方向鍵左右切換分頁、焦點跟著走；Alt+← 留給瀏覽器，不攔截也不換分頁。"""
    page.goto("/")
    expect = _expect()
    page.click("#btn-settings")
    tabs = page.locator("#settings [role=tab]")
    first, second = tabs.nth(0), tabs.nth(1)
    first.click()
    page.keyboard.press("ArrowRight")
    expect(second).to_have_attribute("aria-selected", "true")
    expect(second).to_be_focused()
    prevented = second.evaluate("""e => !e.dispatchEvent(new KeyboardEvent("keydown",
        { key: "ArrowLeft", altKey: true, bubbles: true, cancelable: true }))""")
    assert prevented is False
    expect(second).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowLeft")
    expect(first).to_have_attribute("aria-selected", "true")
    expect(first).to_be_focused()


def test_take_row_keyboard_space_selects_once(page):
    """錄音列用鍵盤：Space 選這筆，不是播放；按住不放（自動重複）只選一次、只送一次請求。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.wait_for_load_state("networkidle")
    reqs = []
    page.on("request", lambda r: reqs.append(r.url) if r.method == "GET" and re.search(r"/takes/[^/]+$", urlparse(r.url).path) else None)
    _watch_play(page)
    _kb_focus(page, "#takes .take")
    for _ in range(3):
        page.keyboard.down(" ")
    page.keyboard.up(" ")
    expect(page.locator("#takes .take").first).to_have_class(re.compile(r"\bsel\b"))
    page.wait_for_timeout(300)
    assert len(reqs) == 1, reqs
    _played(page, False)


def _box(page, selector: str) -> dict:
    return page.locator(selector).evaluate("e => { const r = e.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, width: r.width }; }")


def test_pick_bar_stays_below_header_when_scrolled(page):
    """介面檢視：多選時往下捲，「全選／刪除／完成」那一列跟著捲走，要捲回最上面才按得到。"""
    page.set_viewport_size({"width": 1000, "height": 260})
    page.goto("/")
    _expect()(page.locator(".song").first).to_be_visible()
    page.click("#lib-pick")
    before = _box(page, "#pick-bar")["top"]
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_function("window.scrollY > 0")
    assert page.evaluate("window.scrollY") > before - _box(page, "header.bar")["bottom"], "頁面不夠長，測不到"
    bar = _box(page, "#pick-bar")
    assert bar["top"] >= _box(page, "header.bar")["bottom"]
    assert bar["bottom"] <= 260


def test_live_toast_does_not_cover_live_bar(page):
    """介面檢視：直播模式的常用按鈕在畫面最下面，通知也在最下面，剛好蓋住「卡拉OK」「原唱只給我聽」。"""
    page.set_viewport_size({"width": 960, "height": 640})
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Control+z")     # 沒有可以復原的修改：跳 toast
    _expect()(page.locator("#toast")).to_be_visible()
    toast = _box(page, "#toast")
    assert toast["top"] >= _box(page, "header.bar")["bottom"]
    assert toast["bottom"] < _box(page, "#live-bar")["top"]


@pytest.mark.parametrize(("width", "height"), [(960, 640), (1280, 720)])
def test_adjust_row_visible_in_short_window(page, width, height):
    """介面檢視：視窗最小（960×640）或歌名很長時，「調整歌詞」打開的那一列掉到畫面外。"""
    page.set_viewport_size({"width": width, "height": height})
    page.goto("/")
    _open_song(page, SID1)
    page.locator("#p-title").evaluate("e => { e.textContent = '很長的歌名'.repeat(30); }")
    page.click("#adj-btn")
    _expect()(page.locator(".adj-row")).to_be_visible()
    page.evaluate("window.scrollTo(0, 0)")
    assert _box(page, ".adj-row")["bottom"] <= height
    if width == 960:                     # 最小視窗：按鈕排成一行，最後一個不會折到下一行
        assert _box(page, "#lv-search")["top"] == _box(page, "#lv-now")["top"]
    for _ in range(10):                  # 歌詞放到最大（2 倍）也看得到
        page.click("#lyr-bigger")
    page.evaluate("window.scrollTo(0, 0)")
    assert _box(page, ".adj-row")["bottom"] <= height


def test_narrow_library_and_mic_select(page):
    """介面檢視：手機寬度時歌曲庫的搜尋列撐出畫面；視窗 960 寬時麥克風選單被旁邊的說明擠到看不到名稱。"""
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto("/")
    _expect()(page.locator(".song").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.set_viewport_size({"width": 960, "height": 640})
    _open_song(page, SID1)
    assert _box(page, "#mic-dev")["width"] >= 200


def test_lyrics_panel_tabs(page):
    """歌詞面板的分頁：一次只顯示一頁，方向鍵切換、焦點跟著走；重新整理後停在上次那一頁。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    get, time, text = (page.locator(f"#lyr-tab-{k}") for k in ("get", "time", "text"))
    expect(page.locator("#align-local")).to_be_visible()
    get.click()
    expect(page.locator("#time")).to_contain_text("/ 0:01")   # 音訊載好了：總長度不會再變
    at = page.locator("#time").inner_text()
    page.keyboard.press("ArrowRight")
    expect(time).to_be_focused()
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    assert page.locator("#time").inner_text() == at   # 方向鍵只切分頁，不會同時快轉
    expect(time).to_have_attribute("aria-selected", "true")
    expect(page.locator("#timing-box")).to_be_visible()
    expect(page.locator("#align-local")).to_be_hidden()
    page.keyboard.press("End")
    expect(text).to_be_focused()
    expect(page.locator("#lrc-view")).to_be_visible()
    page.reload()
    _open_song(page, SID1)
    expect(text).to_have_attribute("aria-selected", "true")


@pytest.mark.parametrize("live", [False, True], ids=["practice", "live"])
def test_change_lyrics_dialog(page, live):
    """微調列的「換歌詞」：整個「換歌詞」分頁搬進對話框，關掉再搬回去；對齊完從對話框打開逐字微調時，對話框要先關掉，不能蓋在上面。"""
    page.route("**/lyrics/search*", lambda r: r.fulfill(json={"query": "", "queries": ["測試"], "results": []}))
    page.route("**/align/local", lambda r: r.fulfill(json={"job": "e2ealign"}))
    page.route("**/api/jobs/e2ealign", lambda r: r.fulfill(json={"id": "e2ealign", "status": "done", "step": "", "progress": 1}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#live-toggle" if live else "#adj-btn")
    page.click("#lv-search")
    dlg = page.locator("#ls-dlg")
    for x in ("#ls-q", "#align-local", "#lrc-import", "#lyr-redo"):
        expect(dlg.locator(x)).to_be_visible()
    page.click("#align-local")
    page.click("#align-ft")
    expect(dlg).to_be_hidden()
    expect(page.locator("#ft")).to_be_visible()
    expect(page.locator("#ft-play")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#lv-search")).to_be_focused()
    expect(page.locator(".lyr-panel #ls-q")).to_have_count(1)
    if not live:                          # 視窗很矮、搜尋結果很多：「關閉」固定在下緣，套用後自己關掉
        cand = {"track": "新", "artist": "", "source": "LRCLIB", "duration": 1, "plain": "新", "preview": "一\n二\n三"}
        page.unroute("**/lyrics/search*")
        page.route("**/lyrics/search*", lambda r: r.fulfill(json={"query": "", "queries": [], "results": [cand] * 8}))
        page.route("**/lyrics/apply", lambda r: r.fulfill(json={"lrc": "[00:00.50]新", "how": "測試"}))
        page.set_viewport_size({"width": 960, "height": 640})
        page.click("#lv-search")
        expect(dlg.locator(".ls-item")).to_have_count(8)
        assert _box(page, "#lsd-close")["bottom"] <= _box(page, "#ls-dlg")["bottom"] <= 640
        dlg.locator(".ls-item button").first.click()
        expect(dlg).to_be_hidden()
        expect(page.locator("#lrc")).to_have_value("[00:00.50]新")
    if live:                              # 這兩個在直播模式只有這裡找得到；旋律區藏起來，沒有東西可以拖
        expect(page.locator("#lyr-edit")).to_have_count(0)
        expect(page.locator("#lv-pop")).to_be_visible()
        expect(page.locator("#lv-setlist")).to_be_visible()


def test_edit_song_from_practice(page):
    """歌名旁的「編輯」：存檔後練唱畫面的歌名跟著改（練唱中的歌是另外抓的物件，重讀歌曲庫不會改到）。"""
    sent = []

    def patch(r) -> None:
        if r.request.method != "PATCH":
            return r.fallback()
        sent.append(r.request.post_data_json)
        r.fulfill(json={})

    page.route(f"**/api/songs/{SID1}", patch)
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#p-edit")
    page.fill("#ed-title", "改過的歌名")
    page.click("#ed-save")
    expect(page.locator("#p-title")).to_have_text("改過的歌名")
    assert sent == [{"title": "改過的歌名"}]


# 假的麥克風（一個振盪器），window.asked 記開了幾次；window.recLog 記錄音按鈕出現過的字
FAKE_MIC = """() => { window.asked = 0; navigator.mediaDevices.getUserMedia = async () => {
    window.asked++; const c = new AudioContext(), d = c.createMediaStreamDestination(); c.createOscillator().connect(d); return d.stream; }; }"""
REC_LOG = """() => { window.recLog = []; const b = document.getElementById("rec-quick");
    new MutationObserver(() => window.recLog.push(b.textContent.trim())).observe(b, { characterData: true, subtree: true, childList: true }); }"""


def test_record_button_opens_mic(page):
    """播放列的「錄音」：麥克風沒開時先打開再開始錄。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:01")
    page.evaluate(FAKE_MIC)
    page.route("**/takes**", lambda r: r.fulfill(json={}) if r.request.method == "POST" else r.fallback())
    page.evaluate(REC_LOG)
    page.click("#rec-quick")
    page.wait_for_function("window.recLog.includes('■ 停止')")
    assert page.evaluate("window.asked") == 1
    expect(page.locator("#mic")).to_have_text("關閉麥克風")


def test_result_button_goes_to_that_take(page):
    """「看結果」跳到剛錄的那一筆：別的視窗又錄了一筆時，它不在清單最上面。"""
    import pipeline

    take = {"start": 0, "key": 0, "speed": 1, "duration": 3, "status": "done", "algo": pipeline.TAKE_ALGO}   # 舊版評分的錄音會自動重新評分
    takes = [{**take, "id": "other", "created": 2, "acc": 0.1}, {**take, "id": "mine", "created": 1, "acc": 0.9}]

    def song(r) -> None:
        r.fulfill(json={**r.fetch().json(), "takes": takes, "duration": 5.0})

    wav = io.BytesIO()                    # 唱到底會自動停止錄音、不到 2 秒的錄音不會存：換成 5 秒的伴奏
    with wave.open(wav, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes(2 * 8000 * 5))
    page.route(re.compile(r"/audio(/|$)"), lambda r: r.fulfill(body=wav.getvalue(), content_type="audio/wav"))
    page.route(f"**/api/songs/{SID1}", song)
    page.route(f"**/api/songs/{SID1}/takes", lambda r: r.fulfill(json={"id": "mine", "job": "e2erec"}))
    page.route("**/takes/mine", lambda r: r.fulfill(json=takes[1]))
    page.route("**/api/jobs/e2erec", lambda r: r.fulfill(json={"id": "e2erec", "status": "done", "step": "", "progress": 1}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:05")
    page.evaluate(FAKE_MIC)
    page.click("#rec-quick")
    expect(page.locator("#rec-quick")).to_contain_text("停止")
    page.wait_for_timeout(2500)
    page.click("#rec-quick")
    page.click("#rec-result")
    expect(page.locator("#rec-result")).to_have_text("看結果 90%")
    expect(page.locator("#takes .take").nth(1)).to_be_focused()


def test_lyrics_text_is_readonly_while_tapping(page):
    """跟拍打點用的是開始時的歌詞：打點中改的字會被下一下蓋掉，所以先不給改。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#lyr-tab-time")
    page.click("#tap-start")
    page.click("#lyr-tab-text")
    expect(page.locator("#lrc-view")).not_to_be_editable()
    page.click("#tap-stop")
    expect(page.locator("#lrc-view")).to_be_editable()


def test_record_request_dropped_when_leaving(page):
    """等麥克風權限時回到歌曲庫：權限下來後不能在背景開始錄音（那裡看不到停止鈕）。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:01")
    page.evaluate("""() => { navigator.mediaDevices.getUserMedia = () => new Promise(ok => { window.grant = () => {
        const c = new AudioContext(), d = c.createMediaStreamDestination(); c.createOscillator().connect(d); ok(d.stream); }; }); }""")
    page.evaluate(REC_LOG)
    page.click("#rec-quick")
    page.wait_for_function("!!window.grant")
    page.click("#back")
    page.evaluate("window.grant()")
    expect(page.locator("#mic")).to_have_text("關閉麥克風")
    page.wait_for_timeout(300)
    expect(page.locator("#rec-quick")).to_contain_text("錄音")
    assert "■ 停止" not in page.evaluate("window.recLog")   # 錄一下又停也不行


@pytest.mark.parametrize("live", [False, True], ids=["practice", "live"])
def test_adjust_toast_and_undo(page, live):
    """視窗檢查：按「這句對準」後的提示蓋住旁邊的按鈕；「復原」只在下面的歌詞面板，直播模式完全找不到。"""
    page.set_viewport_size({"width": 960, "height": 640})
    page.route("**/lyrics", lambda r: r.fulfill(json={}) if r.request.method == "PUT" else r.fallback())
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#live-toggle" if live else "#adj-btn")
    before = page.locator("#lrc").input_value()
    page.click("#lv-plus")
    expect(page.locator("#toast")).to_be_visible()
    assert page.locator("#toast").evaluate("e => getComputedStyle(e).pointerEvents") == "none"   # 提示蓋到的按鈕照樣按得到
    row = _box(page, ".adj-row")
    assert _box(page, "#toast")["bottom"] < row["top"]
    assert _box(page, "#lv-undo")["bottom"] <= row["bottom"] <= 640
    page.click("#lv-undo")
    expect(page.locator("#lrc")).to_have_value(before)
    expect(page.locator("#lv-undo")).to_have_count(0)


def test_library_and_live_layout(page):
    """視窗檢查：搜尋框自己掉到第二行；直播模式的分類按鈕被拉高、手機寬度遇到長歌名整頁變寬。"""
    page.set_viewport_size({"width": 1280, "height": 720})
    page.goto("/")
    _expect()(page.locator(".song").first).to_be_visible()
    assert _box(page, "#lib-q")["top"] == _box(page, "#lib-pick")["top"]
    page.set_viewport_size({"width": 390, "height": 844})
    page.click("#live-toggle")
    page.locator(".live-song .t").first.evaluate("e => { e.textContent = '很長的歌名'.repeat(20); }")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert page.locator(".cat").first.evaluate("e => e.offsetHeight") < 40


@pytest.mark.parametrize("mode", ["left", "live", "other-window"])
def test_live_hold_toast(page, mode):
    """離開直播模式後，伺服器還會多算幾秒「直播模式開著」：那時不能再跳「直播中」。別的視窗開著直播模式時照常提示。"""
    hold = {"on": False}

    def status(r) -> None:
        j = r.fetch().json()
        j["update"] = {"latest": "9.9", "url": "#", "state": "downloading", "progress": 0}   # 更新中每秒查一次，不用等 5 秒
        j["live"] = {"hold": hold["on"], "reason": "直播模式開著" if hold["on"] else "", "apps": []}
        r.fulfill(json=j)

    page.route("**/api/status*", status)
    page.goto("/")
    expect = _expect()
    expect(page.locator(".song").first).to_be_visible()
    if mode != "other-window":
        page.click("#live-toggle")
    page.wait_for_event("response", lambda r: "/api/status" in r.url)
    if mode == "left":
        page.click("#live-toggle")
    hold["on"] = True
    page.wait_for_event("response", lambda r: "/api/status" in r.url)
    page.wait_for_event("response", lambda r: "/api/status" in r.url)
    expect(page.locator("#toast")).to_be_hidden() if mode == "left" else expect(page.locator("#toast")).to_contain_text("直播中")


# 上色邊界和字的左緣差多少（px）。行是英文、中文混排：每個字不一樣寬
_FILL_GAP = """([sel, word]) => {
  const el = document.querySelector(sel), base = el.querySelector(".base"), n = base.firstChild, r = document.createRange(), s = n.data.indexOf(word);
  r.setStart(n, s); r.setEnd(n, s + 1);
  const W = base.getBoundingClientRect();
  return W.left + W.width * parseFloat(el.style.getPropertyValue("--p")) / 100 - r.getBoundingClientRect().left;
}"""
_MIXED = ["I", "love", "you", "我", "想", "你", "everyday"]
_MIXED_TEXT = "I love you 我想你 everyday"


def _post_overlay(server: str, **body) -> None:
    req = urllib.request.Request(f"{server}/api/overlay", data=json.dumps(body).encode(),  # noqa: S310  本機伺服器
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).close()  # noqa: S310  本機伺服器


def _wait_overlay(page, server: str, want: tuple, timeout: float = 8) -> None:
    """等伺服器上的直播歌詞變成 want（歌、句數）。不用 wait_for_function：條件是 async 時它不等結果，一律當成立。"""
    end, got = time.monotonic() + timeout, None
    while time.monotonic() < end:
        with urllib.request.urlopen(f"{server}/api/overlay", timeout=5) as r:  # noqa: S310  本機伺服器
            d = json.load(r)
        got = (d["sid"], len(d["lines"]))
        if got == want:
            return
        page.wait_for_timeout(100)
    pytest.fail(f"直播歌詞是 {got}，應該是 {want}")


def _wait_audio(page) -> None:
    """歌詞比音訊先畫出來；音訊載好之前總長是 0，拖進度會被拉回 0。"""
    _expect()(page.locator("#time")).to_contain_text("/ 0:01")


def test_overlay_fill_follows_character_widths_and_refits_on_resize(page, server):
    """直播歌詞：上色照每個字的實際寬度走（原本用字數平均，中英混排會塗到後面還沒唱的字）；改來源尺寸時長句重算字級。"""
    line = {"t": 1, "end": 8, "text": _MIXED_TEXT, "c": list(range(1, 8)), "u": _MIXED, "r": None}
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.goto("/overlay?font=sans&size=100")
    for t, word in ((4.0, "我"), (6.0, "你"), (7.0, "everyday")):   # 剛好開始唱這個字
        _post_overlay(server, sid="x", t=t, playing=False, lines=[line])
        page.wait_for_function("t => ST.base.t === t && rows[0].text", arg=t)
        page.wait_for_timeout(100)
        assert abs(page.evaluate(_FILL_GAP, [".now", word])) < 3, word
    # 日文注音：注音比字寬，字的左緣不是平均分的
    ja = {"t": 1, "end": 4, "text": "の志を", "c": [1, 2, 3], "u": ["の", "志", "を"], "r": [["の", ""], ["志", "こころざし"], ["を", ""]]}
    _post_overlay(server, sid="x", t=3.0, playing=False, lines=[ja])
    page.wait_for_function("document.querySelector('.now .base').textContent.endsWith('を')")
    page.wait_for_timeout(100)
    assert abs(page.evaluate("""() => { const el = document.querySelector(".now"), b = el.querySelector(".base"), W = b.getBoundingClientRect();
        const r = document.createRange(); r.selectNode(b.lastChild);
        return W.left + W.width * parseFloat(el.style.getPropertyValue("--p")) / 100 - r.getBoundingClientRect().left; }""")) < 3
    _post_overlay(server, sid="x", t=1.0, playing=False, lines=[line])
    page.wait_for_function("document.querySelector('.now .base').textContent.startsWith('I')")
    page.set_viewport_size({"width": 800, "height": 600})
    page.wait_for_function("document.querySelector('.now').getBoundingClientRect().width <= innerWidth * 0.92 + 1", timeout=3000)
    _post_overlay(server, sid=None)


def test_practice_fill_follows_character_widths_and_reload_clears_overlay(page, server):
    """練唱畫面的上色同一套；重新整理練唱頁時清掉直播歌詞（原本伺服器會一直往後推）。"""
    _post_overlay(server, sid=None)   # 前一個測試的視窗可能播放中就被關掉（不送離開通知），伺服器還留著它的歌
    lrc = "[00:00.00]" + "".join(f"<00:00.{i * 10:02d}>{c}{' ' if c in ('I', 'love', 'you', '你') else ''}" for i, c in enumerate(_MIXED))
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "lrc": lrc}) if r.request.method == "GET" else r.continue_())
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#lyr-now .base")).to_have_text(_MIXED_TEXT)
    _wait_audio(page)
    page.locator("#seek").evaluate("e => { e.value = 0.6; e.dispatchEvent(new Event('input', { bubbles: true })); }")
    page.wait_for_function("parseFloat(document.querySelector('#lyr-now').style.getPropertyValue('--p')) > 50")
    t = float(page.locator("#seek").input_value())
    assert abs(t - 0.6) < 0.02
    assert abs(page.evaluate(_FILL_GAP, ["#lyr-now", "everyday"])) < 6
    _wait_overlay(page, server, (SID1, 1))
    page.reload()
    _wait_overlay(page, server, (None, 0), 3)


def test_wrapped_line_fill_follows_character_widths(page):
    """長句換成好幾行時，逐字上色的邊界也停在正在唱的字的左緣（照各行接起來的長度算，不是只算一行）。"""
    page.set_viewport_size({"width": 700, "height": 900})
    units = _MIXED * 6
    lrc = "[00:00.00]" + "".join(f"<00:00.{i * 2:02d}>{c}{' ' if c in ('I', 'love', 'you', '你', 'everyday') else ''}" for i, c in enumerate(units))
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "lrc": lrc}) if r.request.method == "GET" else r.continue_())
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.wait_for_function("document.getElementById('lyr-now').classList.contains('wrap')")
    # 第二行起、不在行首的字（行首的邊界停在上一行的行尾）
    words = page.evaluate("""units => {
      const n = document.querySelector("#lyr-now .base").firstChild, r = document.createRange(), out = [];
      let at = 0;
      units.forEach((u, i) => { const s = n.data.indexOf(u, at); at = s + u.length; r.setStart(n, s); r.setEnd(n, at); const b = r.getClientRects()[0]; out.push([i, s, b.left, b.top]); });
      return out.filter(([i, , , top]) => i && top > out[0][3] + 5 && Math.abs(out[i - 1][3] - top) < 2);
    }""", units)
    assert len(words) > 5
    for i, at, _left, _top in words[:: len(words) // 5]:
        page.locator("#seek").evaluate("(e, t) => { e.value = t; e.dispatchEvent(new Event('input', { bubbles: true })); }", i * 0.02)
        page.wait_for_timeout(100)
        gap, inside = page.evaluate("""at => {
          const el = document.querySelector("#lyr-now"), n = el.querySelector(".base").firstChild, r = document.createRange(), o = el.getBoundingClientRect();
          r.setStart(n, at); r.setEnd(n, at + 1);
          const b = r.getBoundingClientRect(), pt = el.querySelector(".fill").style.clipPath.match(/polygon\\((.*)\\)/)[1].split(", ");
          const [x, top] = pt[3].split(" ").map(parseFloat), y = b.top - o.top + b.height / 2;
          return [x - (b.left - o.left), y > top];
        }""", at)
        assert abs(gap) < 3 and inside, (i, gap, inside)


def test_practice_fill_counts_punctuation_with_previous_word(page):
    """練唱畫面：標點不單獨上色。標點的時間緊跟在字後面（單字對準之後就是這樣）時，「你，」照樣從 0 秒慢慢塗到 0.6 秒。"""
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "lrc": "[00:00.00]<00:00.00>你<00:00.05>，<00:00.60>我"}) if r.request.method == "GET" else r.continue_())
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#lyr-now .base")).to_have_text("你，我")
    _wait_audio(page)
    page.locator("#seek").evaluate("e => { e.value = 0.3; e.dispatchEvent(new Event('input', { bubbles: true })); }")
    page.wait_for_function("parseFloat(document.querySelector('#lyr-now').style.getPropertyValue('--p')) > 5")
    ratio = page.evaluate("""() => { const el = document.querySelector("#lyr-now"), b = el.querySelector(".base"), r = document.createRange();
        r.setStart(b.firstChild, 0); r.setEnd(b.firstChild, 2);
        return b.getBoundingClientRect().width * parseFloat(el.style.getPropertyValue("--p")) / 100 / r.getBoundingClientRect().width; }""")
    assert abs(ratio - 0.5) < 0.04


def test_overlay_punctuation_and_repeated_sentence(page, server):
    """標點不單獨上色，算進前一個字：那個字照常慢慢上色，不會一開口就塗滿；下一句文字相同、切法不同時，每個字的位置重量。"""
    lines = [{"t": 1, "end": 4, "text": "你，我", "c": [1, 3], "u": ["你", "我"], "r": None},
             {"t": 5, "end": 9, "text": "love you", "c": [5, 6], "u": ["love", "you"], "r": None},
             {"t": 10, "end": 14, "text": "love you", "c": [10, 11], "u": ["lo", "ve you"], "r": None}]
    fill = "parseFloat(document.querySelector('.now').style.getPropertyValue('--p'))"
    page.goto("/overlay?font=sans")
    _post_overlay(server, sid="x", t=1.5, playing=False, lines=lines)
    page.wait_for_function(f"ST.base.t === 1.5 && {fill} > 0")
    assert 10 < page.evaluate(fill) < 25        # 「你，」佔三分之二，唱了四分之一
    for t in (6.0, 11.0):
        _post_overlay(server, sid="x", t=t, playing=False)
        page.wait_for_function("t => ST.base.t === t", arg=t)
        page.wait_for_timeout(100)
        assert abs(page.evaluate(_FILL_GAP, [".now", "you" if t == 6 else "ve"])) < 3, t
    _post_overlay(server, sid=None)


def test_lyrics_relayout_when_font_arrives_late(page, server):
    """字型比歌詞晚到：直播歌詞重算字級（填滿可用寬度），練唱畫面也重畫。"""
    held = []
    page.route("**/*.ttf", lambda r: held.append(r))
    page.set_viewport_size({"width": 1280, "height": 720})
    _post_overlay(server, sid="x", t=1, playing=False, lines=[
        {"t": 0, "end": 9, "text": "Every single night and every day I keep on dreaming about you and me", "c": [], "u": [], "r": None}])
    page.goto("/overlay?font=huninn&size=80", wait_until="commit")
    size = "document.querySelector('.now').style.fontSize"
    page.wait_for_function(f"document.querySelector('.now .base') && document.querySelector('.now .base').textContent && {size}")
    before = page.evaluate(size)
    assert held
    for r in held:
        r.continue_()
    page.wait_for_function(f"b => {size} !== b", arg=before, timeout=5000)
    assert abs(page.evaluate("document.querySelector('.now').getBoundingClientRect().width / innerWidth") - 0.92) < 0.01
    _post_overlay(server, sid=None)
    page.unroute("**/*.ttf")
    page.goto("/")
    _open_song(page, SID1)
    base = page.locator("#lyr-now .base")
    _expect()(base).to_have_text("測試")
    _wait_audio(page)
    base.evaluate("e => { e.textContent = '舊的'; }")
    page.evaluate("document.fonts.dispatchEvent(new Event('loadingdone'))")
    _expect()(base).to_have_text("測試")


def test_two_practice_windows_keep_overlay_lyrics(page, server):
    """兩個視窗開同一首歌，其中一個重新整理：直播歌詞還在，另一個視窗接手並補送歌詞。"""
    _post_overlay(server, sid=None)   # 前一個測試的視窗可能播放中就被關掉（不送離開通知），伺服器還留著它的歌
    other = page.context.new_page()
    for pg in (page, other):   # 後開的 other 是正在送直播歌詞的視窗
        pg.goto("/")
        _open_song(pg, SID1)
        _wait_audio(pg)
    _wait_overlay(page, server, (SID1, 1))
    other.reload()
    _wait_overlay(page, server, (None, 0), 3)
    _wait_overlay(page, server, (SID1, 1))   # 停著的視窗每 5 秒同步一次
    page.reload()   # 沒有視窗在練唱：清掉
    _wait_overlay(page, server, (None, 0), 3)
    other.close()


def test_looping_window_does_not_steal_overlay(page, server):
    """兩個視窗都在播、其中一個開著 A-B 循環：每次跳回 A 點不搶走另一個視窗的直播歌詞。"""
    other = page.context.new_page()
    for pg, sid in ((other, SID2), (page, SID1)):
        pg.goto("/")
        _open_song(pg, sid)
        _wait_audio(pg)
        pg.click("#loop-btn")   # 這兩首都只有一秒：都設 0～0.9 秒循環，才會一直在播
        pg.locator("#seek").evaluate("e => { e.value = 0.9; e.dispatchEvent(new Event('input', { bubbles: true })); }")
        pg.click("#loop-btn")
        pg.click("#play")
        _expect()(pg.locator("#play")).to_have_text("暫停")
    _wait_overlay(page, server, (SID1, 1))
    end = time.monotonic() + 4
    while time.monotonic() < end:
        with urllib.request.urlopen(f"{server}/api/overlay", timeout=5) as r:  # noqa: S310  本機伺服器
            assert json.load(r)["sid"] == SID1
        page.wait_for_timeout(100)
    other.close()


def test_queue_scroll_follows_only_moved_row(page):
    """整合審查：排隊清單捲開後，上面的歌一做完，清單就跳回有焦點的那列；在上緣按 ▲ 會多捲快一整個清單高。"""
    order = [f"e2eq{i:02d}" for i in range(24)]

    def fake_status(route):
        st = route.fetch().json()
        st["jobs"] = [{"id": j, "kind": "process", "status": "queued", "song": SID1, "label": j, "step": "", "progress": 0,
                       "created": n, "order": n} for n, j in enumerate(order)]
        route.fulfill(json=st)

    def fake_move(route):
        i = order.index(urlparse(route.request.url).path.split("/")[-2])
        order.insert(i - 1, order.pop(i))   # 這裡只按 ▲
        route.fulfill(json={})

    page.route("**/api/status*", fake_status)
    page.route("**/api/jobs/*/move", fake_move)
    page.goto("/")
    expect = _expect()
    page.click("#jobs-toggle")
    rows, top = page.locator("#jobs .job"), "document.getElementById('jobs').scrollTop"
    expect(rows).to_have_count(24)
    at = "(e => e.getBoundingClientRect().top - document.getElementById('jobs').getBoundingClientRect().top)"
    rows.nth(15).locator(".job-mv", has_text="▲").evaluate(
        f"e => {{ e.focus(); document.getElementById('jobs').scrollTop += {at}(e); }}")   # 按鈕貼齊清單上緣
    before, height = page.evaluate(top), rows.nth(15).evaluate("e => e.offsetHeight")
    button = page.evaluate_handle("document.activeElement")
    page.keyboard.press("Enter")
    page.wait_for_function(f"{top} < {before}")
    assert before - page.evaluate(top) < height * 2, "只往上移一列，不能捲掉一整個清單高"
    assert page.evaluate(f"{at}(document.activeElement)") >= -1
    assert page.evaluate("e => document.activeElement === e && e === document.querySelectorAll('#jobs .job')[14].querySelector('.job-mv')", button)
    assert page.evaluate(f"e => {at}(e.closest('.job'))", button) >= -1, "跟過去要整列露出來，不是只露按鈕"
    page.evaluate(f"{top} = 0")
    order.pop(0)                         # 最上面的做完、消失了，焦點還在下面那列
    expect(rows).to_have_count(23)
    page.wait_for_timeout(100)
    assert page.evaluate(top) == 0


def _fake_lyrics(page, sid: str, lrc: str) -> None:
    """換掉一首歌的歌詞，長度改成 60 秒（測試歌只有 1 秒，跳不到後面的句子）。"""
    page.route(f"**/api/songs/{sid}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "lrc": lrc}))
    page.route(f"**/api/songs/{sid}", lambda r: r.fulfill(json={**r.fetch().json(), "duration": 60}))


def _no_web_font(page) -> None:
    """改用黑體。內建的粉圓載入時（loadingdone）會重量整個歌詞區，蓋掉要測的機制。"""
    page.add_init_script("localStorage.setItem('font', '\"sans\"')")
    page.route("**/api/config", lambda r: r.fulfill(json={**r.fetch().json(), "font": "sans"}))   # 開頁後會用伺服器的設定蓋掉


def _web_font_unused(page) -> bool:
    return page.evaluate("document.documentElement.dataset.font === 'sans' && [...document.fonts].every(f => f.status === 'unloaded')")


def test_wrapped_lyric_color_follows_layout_while_paused(page):
    """整合審查：只看歌詞、暫停時縮放視窗，長句在「換行／一行」之間切換，逐字上色要跟著新的排版。"""
    page.set_viewport_size({"width": 700, "height": 640})
    _no_web_font(page)
    _fake_lyrics(page, SID1, f"[00:10.00]{'長' * 26}\n[00:20.00]下一句\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#disp-btn")
    page.click("#mel-toggle")            # 旋律區看得到的話，它自己的 ResizeObserver 會重畫，測不到
    page.keyboard.press("Escape")
    page.click("#live-toggle")
    _seek_line(page, 14, "長")
    clip = "document.querySelector('#lyr-now .fill').style.clipPath"
    wrapped = "document.getElementById('lyr-now').classList.contains('wrap')"
    page.wait_for_function(f"{wrapped} && {clip}.startsWith('polygon')")
    page.set_viewport_size({"width": 1920, "height": 900})
    page.wait_for_function(f"!{wrapped}")
    page.wait_for_timeout(200)
    assert page.evaluate(clip) == ""
    page.set_viewport_size({"width": 700, "height": 640})
    page.wait_for_function(wrapped)
    page.wait_for_timeout(200)
    assert page.evaluate(clip).startswith("polygon")
    assert _web_font_unused(page)


def test_repeated_line_hides_lines_that_do_not_fit(page):
    """整合審查：連續兩句一樣時「目前這句」的字沒變，後面換上來的長句放不下也沒有隱藏，露出半行。"""
    page.set_viewport_size({"width": 960, "height": 640})   # 直播模式夠寬時歌詞區高度才固定
    long = "很長的歌詞" * 25
    _fake_lyrics(page, SID1, f"[00:10.00]同一句\n[00:20.00]同一句\n[00:30.00]短\n[00:40.00]{long}\n[00:50.00]{long}\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    line = """() => { const e = document.getElementById("lyr-next2"), b = document.getElementById("lyr");
        return { text: e.textContent, hidden: e.style.visibility === "hidden", fits: e.offsetTop + e.offsetHeight <= b.clientHeight + 1 }; }"""
    _seek_line(page, 12, "同一句")
    assert page.evaluate(line) == {"text": "短", "hidden": False, "fits": True}
    # 兩句的字一樣，_seek_line 分不出來；上面已經等到音檔載完，直接跳
    page.locator("#seek").evaluate("e => { e.value = 22; e.dispatchEvent(new Event('input', { bubbles: true })); }")
    page.wait_for_function(f"({line})().text.startsWith('很長')")
    page.wait_for_timeout(200)
    assert page.evaluate(line) == {"text": long, "hidden": True, "fits": False}


def test_category_bar_keeps_scroll_on_reload(page):
    """整合審查：背景工作做完一首會重讀歌曲庫，不能把使用者捲開的分類列拉回目前的分類；切回歌曲庫時照樣要看得到目前的分類。"""
    job = {"id": "e2ecat", "kind": "process", "status": "running", "song": SID1, "label": "", "step": "分離人聲", "progress": 0.5,
           "created": 1, "order": None}
    page.route("**/api/categories", lambda r: r.fulfill(json=[f"很長的分類名稱{i:02d}" for i in range(60)]))
    page.route("**/api/status*", lambda r: r.fulfill(json={**r.fetch().json(), "jobs": [job]}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)               # 先開過一首，等一下才能切到練唱畫面再切回來
    page.click("#nav-lib")
    cur, top = page.locator("#cats .cat", has_text="很長的分類名稱59"), "document.getElementById('cats').scrollTop"
    cur.click()
    expect(cur).to_have_class(re.compile(r"\bcur\b"))
    page.evaluate(f"{top} = 0")
    with page.expect_response(lambda r: r.url.endswith("/api/categories")):
        job["status"] = "done"
    page.wait_for_timeout(200)
    assert page.evaluate(top) == 0
    page.click("#nav-practice")
    page.click("#nav-lib")
    page.wait_for_function(f"{top} > 0")


# ------------------------------------------------------------ 大量資料下的排版
LONG_LYRIC = "很長的歌詞" * 20


def _seek_line(page, t: int, ends: str) -> None:
    """跳到 t 秒，直到「目前這句」換成結尾是 ends 的那句。剛開歌、音檔還沒載完時位置會被歸零，所以重複跳到生效。"""
    page.wait_for_function("""([t, ends]) => { if (document.querySelector('#lyr-now .base').textContent.endsWith(ends)) return true;
        const s = document.querySelector('#seek'); s.value = t; s.dispatchEvent(new Event('input', { bubbles: true })); return false; }""", arg=[t, ends])
    page.wait_for_timeout(200)


def test_unbroken_artist_does_not_widen_song_rows(page):
    """路徑、底線檔名這種不換行的長字串把整列歌曲撐到畫面外。"""
    page.set_viewport_size({"width": 390, "height": 844})
    long = "very_long_unbroken_file_name_" * 6

    def songs(r) -> None:
        j = r.fetch().json()
        for s in j:
            s["artist"] = long
        r.fulfill(json=j)

    page.route("**/api/songs", songs)
    page.goto("/")
    _expect()(page.locator(".song").first).to_contain_text(long)
    assert page.locator(".song").evaluate_all("es => es.every(e => e.getBoundingClientRect().right <= innerWidth && e.scrollWidth <= e.clientWidth)")


@pytest.mark.parametrize(("width", "height"), [(390, 844), (1280, 720)])
def test_long_lyric_line_stays_readable_and_controls_do_not_jump(page, width, height):
    """長句把「目前這句」縮到幾 px；各句長短不同時歌詞區忽高忽低，下面的控制列跟著跳。"""
    page.set_viewport_size({"width": width, "height": height})
    _fake_lyrics(page, SID1, f"[00:10.00]短\n[00:20.00]{LONG_LYRIC}\n[00:30.00]短\n")
    page.goto("/")
    _open_song(page, SID1)
    state = """() => { const size = id => parseFloat(getComputedStyle(document.getElementById(id)).fontSize);
        return { bigger: size("lyr-now") > size("lyr-next"), top: Math.round(document.querySelector(".transport").getBoundingClientRect().top + scrollY) }; }"""
    seen = []
    for t, text in ((12, "短"), (22, LONG_LYRIC), (32, "短")):
        _seek_line(page, t, text)
        seen.append(page.evaluate(state))
    assert all(s["bigger"] for s in seen), seen
    assert len({s["top"] for s in seen}) == 1, seen


def test_lyrics_height_follows_window_height(page):
    """整合審查：只看歌詞時只改視窗高度，歌詞區停在原本的高度，播放列掉到畫面外。"""
    page.set_viewport_size({"width": 1000, "height": 1150})
    _no_web_font(page)
    _fake_lyrics(page, SID1, "[00:10.00]短\n[00:20.00]下一句\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#disp-btn")
    page.click("#mel-toggle")
    page.keyboard.press("Escape")
    _seek_line(page, 12, "短")
    for height, want in ((1150, 640), (620, 347), (1150, 640)):   # style.css：clamp(320px, 56vh, 640px)
        page.set_viewport_size({"width": 1000, "height": height})
        page.wait_for_function("h => Math.abs(document.getElementById('lyr').offsetHeight - h) <= 1", arg=want, timeout=5000)
        assert _box(page, ".transport:not(.transport2)")["bottom"] <= height
    assert _web_font_unused(page)


def test_live_long_lines_do_not_overlap(page):
    """直播模式在矮視窗遇到連續長句，各行被壓扁、字疊在一起。"""
    page.set_viewport_size({"width": 960, "height": 640})
    _fake_lyrics(page, SID1, "".join(f"[00:{t}.00]{LONG_LYRIC}{t}\n" for t in (10, 20, 30, 40)))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    _seek_line(page, 22, "20")
    rows = page.evaluate("""() => ["lyr-prev", "lyr-now", "lyr-next"].map(id => document.getElementById(id))
        .map(e => ({ top: e.offsetTop, height: e.offsetHeight, content: e.scrollHeight }))""")
    assert all(r["content"] <= r["height"] + 4 for r in rows), rows
    assert all(a["top"] + a["height"] <= b["top"] + 1 for a, b in pairwise(rows)), rows


def test_batch_add_button_visible_with_many_results(page):
    """批次查到幾十首時，「加入下載佇列」被推到對話框下面，要捲到底才看得到。"""
    page.set_viewport_size({"width": 1280, "height": 720})
    page.route("**/api/youtube/resolve", lambda r: r.fulfill(json={"items": [{"url": "u", "title": f"歌{i}", "duration": 200} for i in range(50)]}))
    page.goto("/")
    _expect()(page.locator(".song").first).to_be_visible()
    page.evaluate("document.body.classList.add('yt-on')")   # 測試伺服器沒開 YouTube 下載
    page.click("#batch-open")
    page.fill("#batch-text", "晴天")
    page.click("#batch-resolve")
    _expect()(page.locator(".batch-item")).to_have_count(50)
    assert _box(page, "#batch-add")["bottom"] <= _box(page, "#batch-dlg")["bottom"]


def test_long_queue_scrolls_by_itself(page):
    """排隊幾十首時歌曲庫被推到好幾個畫面下面；百分比位數變多時卡片重新折行、跳高。"""
    def status(r) -> None:
        j = r.fetch().json()
        j["jobs"] = [{"id": f"e2ej{i}", "kind": "process", "status": "queued", "song": SID1, "label": f"排隊的歌{i}", "step": "",
                      "progress": 0.09, "created": i, "order": i} for i in range(30)]
        r.fulfill(json=j)

    page.route("**/api/status*", status)
    page.goto("/")
    page.click("#jobs-toggle")
    _expect()(page.locator("#jobs .job")).to_have_count(30)
    assert page.locator("#jobs").evaluate("e => e.offsetHeight <= innerHeight * 0.4 + 1 && e.scrollHeight > e.clientHeight")
    widths = page.locator("#jobs .job .num").first.evaluate("e => { const a = e.offsetWidth; e.textContent = '100%'; return [a, e.offsetWidth]; }")
    assert widths[0] == widths[1], widths


def test_queue_updates_while_list_itself_has_focus(page):
    """整合審查：清單會捲動，裡面沒有可按的按鈕時焦點可以停在清單上，每次更新都丟例外（console 錯誤由 page fixture 檢查）。"""
    n = 0

    def status(r) -> None:
        nonlocal n
        n += 1
        j = r.fetch().json()
        j["jobs"] = [{"id": f"e2ef{i}", "kind": "process", "status": "running", "song": SID1, "label": "", "step": "停止中",
                      "progress": n % 100 / 100, "created": i, "order": i} for i in range(30)]
        r.fulfill(json=j)

    page.route("**/api/status*", status)
    page.goto("/")
    _expect()(page.locator("#jobs .job")).to_have_count(30)
    page.locator("#jobs").focus()
    assert page.evaluate("document.activeElement.id") == "jobs"
    num = page.locator("#jobs .job .num").first
    before = num.text_content()
    _expect()(num).not_to_have_text(before, timeout=10_000)
    assert page.evaluate("document.activeElement.id") == "jobs"


TRANSPORT_TOP = "Math.round(document.querySelector('.transport').getBoundingClientRect().top + scrollY)"


def test_narrow_live_controls_do_not_jump(page):
    """整合審查：寬度 760px 以下的直播模式歌詞區隨內容變高，換句時下面的控制列跟著跳。"""
    page.set_viewport_size({"width": 700, "height": 900})
    _fake_lyrics(page, SID1, f"[00:10.00]短\n[00:20.00]短\n[00:30.00]{LONG_LYRIC}\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    tops = []
    for t, text in ((12, "短"), (32, LONG_LYRIC), (12, "短")):
        _seek_line(page, t, text)
        tops.append(page.evaluate(TRANSPORT_TOP))
    assert len(set(tops)) == 1, tops


def test_lyrics_height_remeasured_while_on_first_line(page):
    """整合審查：停在第一句時改視窗寬度，第一句沒重新排版就量，鎖定值偏小，換句時控制列仍會跳。"""
    page.set_viewport_size({"width": 1400, "height": 900})
    _no_web_font(page)
    _fake_lyrics(page, SID1, f"[00:10.00]{'長' * 55}\n[00:20.00]短\n")
    page.goto("/")
    _open_song(page, SID1)
    _seek_line(page, 12, "長")
    page.set_viewport_size({"width": 390, "height": 900})
    page.wait_for_function("document.getElementById('lyr-now').classList.contains('wrap')")
    page.wait_for_timeout(500)
    first = page.evaluate(TRANSPORT_TOP)
    _seek_line(page, 22, "短")
    assert page.evaluate(TRANSPORT_TOP) == first
    assert _web_font_unused(page)


def test_typing_lyrics_keeps_page_scroll(page):
    """整合審查：捲到最底改歌詞，每打一個字就重量整首歌詞的高度：頁面往上跳，打字也會頓。"""
    page.set_viewport_size({"width": 1000, "height": 700})
    _no_web_font(page)
    _fake_lyrics(page, SID1, f"[00:10.00]短\n[00:20.00]{LONG_LYRIC}\n")
    page.goto("/")
    _open_song(page, SID1)
    _seek_line(page, 12, "短")
    page.click("#lyr-tab-text")
    _expect()(page.locator("#lrc-view")).to_be_visible()
    seen = page.evaluate("""async () => {
        const wait = ms => new Promise(r => setTimeout(r, ms)), frame = () => new Promise(r => requestAnimationFrame(r));
        const v = document.getElementById("lrc-view"), tops = [];
        let locks = 0;
        new MutationObserver(() => locks++).observe(document.getElementById("lyr"), { attributeFilter: ["style"] });
        scrollTo(0, 1e6); await wait(200);
        const start = scrollY;
        for (let i = 0; i < 5; i++) {
            v.value += "字"; v.dispatchEvent(new Event("input", { bubbles: true }));
            await frame(); await frame(); tops.push(scrollY);
        }
        const typing = locks;
        await wait(800); tops.push(scrollY);
        return { start, tops, typing, after: locks };
    }""")
    assert seen["start"] > 0 and set(seen["tops"]) == {seen["start"]}, seen
    assert (seen["typing"], seen["after"]) == (0, 1), seen   # 打字中不量，停手後量一次
    assert _web_font_unused(page)


def test_queue_top_button_by_mouse_keeps_scroll(page):
    """整合審查：滑鼠按 ⤒ 後清單跟著捲到最上面，要連續移好幾首得一直捲回來。"""
    order = [f"e2et{i:02d}" for i in range(24)]

    def status(r) -> None:
        j = r.fetch().json()
        j["jobs"] = [{"id": x, "kind": "process", "status": "queued", "song": SID1, "label": "", "step": "", "progress": 0,
                      "created": n, "order": n} for n, x in enumerate(order)]
        r.fulfill(json=j)

    def top(r) -> None:
        order.insert(0, order.pop(order.index(urlparse(r.request.url).path.split("/")[-2])))
        r.fulfill(json={})

    page.route("**/api/status*", status)
    page.route("**/api/jobs/*/top", top)
    page.goto("/")
    page.click("#jobs-toggle")
    rows = page.locator("#jobs .job")
    _expect()(rows).to_have_count(24)
    button = rows.nth(20).locator(".job-top")
    button.scroll_into_view_if_needed()
    row, before = rows.nth(20).element_handle(), page.locator("#jobs").evaluate("e => e.scrollTop")
    button.click()
    page.wait_for_function("e => document.querySelector('#jobs .job') === e", arg=row)
    page.wait_for_timeout(100)
    assert page.locator("#jobs").evaluate("e => e.scrollTop") > before - row.evaluate("e => e.offsetHeight")


def test_live_mode_keeps_current_category_visible(page):
    """整合審查：開直播模式後分類列變矮，目前選的分類被捲在外面。"""
    page.route("**/api/categories", lambda r: r.fulfill(json=[f"很長的分類名稱{i:02d}" for i in range(60)]))
    page.goto("/")
    cur = page.locator("#cats .cat", has_text="很長的分類名稱59")
    cur.click()
    _expect()(cur).to_have_class(re.compile(r"\bcur\b"))
    page.click("#live-toggle")
    page.wait_for_function("""() => { const b = document.getElementById('cats'), c = b.querySelector('.cur');
        const at = c.getBoundingClientRect().top - b.getBoundingClientRect().top; return at >= -1 && at + c.offsetHeight <= b.clientHeight + 1; }""", timeout=5000)


def test_live_long_previous_line_keeps_current_line_visible(page):
    """整合審查：直播模式上一句很長時折成好幾行，把正在唱的那句推出歌詞區。"""
    page.set_viewport_size({"width": 960, "height": 640})
    _fake_lyrics(page, SID1, f"[00:10.00]{LONG_LYRIC * 2}\n[00:20.00]短\n[00:30.00]下一句\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    _seek_line(page, 22, "短")
    assert page.evaluate("""() => { const b = document.getElementById('lyr').getBoundingClientRect(), n = document.getElementById('lyr-now').getBoundingClientRect();
        return n.top >= b.top - 1 && n.bottom <= b.bottom + 1; }""")


def test_font_change_refits_lyrics_while_paused(page):
    """整合審查：暫停時換字型，長句沿用舊字型量的字級和換行。"""
    page.set_viewport_size({"width": 1280, "height": 720})
    _fake_lyrics(page, SID1, f"[00:10.00]{'iiii ' * 8}\n[00:20.00]下一句\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    _seek_line(page, 12, "iiii")
    page.evaluate("document.documentElement.dataset.font = 'kai'")   # 楷體和黑體只差歌詞字型，版面不會跟著動
    page.wait_for_timeout(500)
    size = "parseFloat(getComputedStyle(document.getElementById('lyr-now')).fontSize)"
    before = page.evaluate(size)
    page.add_style_tag(content='html[data-font="sans"] { --lyric: "Courier New", monospace !important; }')   # 換成寬很多的字型
    page.evaluate("document.documentElement.dataset.font = 'sans'")
    page.wait_for_function(f"x => {size} < x - 3", arg=before, timeout=5000)


def test_lyrics_height_counts_lines_that_start_close_together(page):
    """整合審查：兩句相隔不到 0.05 秒時，量高度量到的是下一句，前面那句長的漏量。"""
    page.set_viewport_size({"width": 390, "height": 900})
    _fake_lyrics(page, SID1, f"[00:10.02]{'長' * 55}\n[00:10.06]短\n[00:20.00]下一句\n")
    page.goto("/")
    _open_song(page, SID1)
    _seek_line(page, 10, "長")
    first = page.evaluate(TRANSPORT_TOP)
    _seek_line(page, 15, "短")
    assert page.evaluate(TRANSPORT_TOP) == first


def test_queue_mouse_up_twice_keeps_row_visible(page):
    """整合審查：滑鼠連按 ▲，捲動錨定多捲一列，移動中的那列跳出清單上緣。"""
    order = [f"e2em{i:02d}" for i in range(24)]

    def status(r) -> None:
        j = r.fetch().json()
        j["jobs"] = [{"id": x, "kind": "process", "status": "queued", "song": SID1, "label": "", "step": "", "progress": 0,
                      "created": n, "order": n} for n, x in enumerate(order)]
        r.fulfill(json=j)

    def move(r) -> None:
        i = order.index(urlparse(r.request.url).path.split("/")[-2])
        order.insert(i - 1, order.pop(i))   # 這裡只按 ▲
        r.fulfill(json={})

    page.route("**/api/status*", status)
    page.route("**/api/jobs/*/move", move)
    page.goto("/")
    page.click("#jobs-toggle")
    rows = page.locator("#jobs .job")
    _expect()(rows).to_have_count(24)
    at = "(e => e.getBoundingClientRect().top - document.getElementById('jobs').getBoundingClientRect().top)"
    row = rows.nth(10).element_handle()
    row.evaluate(f"e => {{ document.getElementById('jobs').scrollTop += {at}(e) - e.offsetHeight - 8; }}")   # 上面留一列多一點
    for index in (9, 8, 7):
        rows.nth(index + 1).locator(".job-mv", has_text="▲").click()
        page.wait_for_function("([e, i]) => document.querySelectorAll('#jobs .job')[i] === e", arg=[row, index])
        page.wait_for_timeout(150)
        seen = row.evaluate(f"e => [{at}(e), {at}(e) + e.offsetHeight, document.getElementById('jobs').clientHeight]")
        assert seen[0] >= -1 and seen[1] <= seen[2] + 1, (index, seen)

def test_live_next_line_is_not_cut_mid_row(page):
    """整合審查：直播模式「下一句」放不下時，下緣露出半行。"""
    page.set_viewport_size({"width": 1000, "height": 620})
    _no_web_font(page)
    _fake_lyrics(page, SID1, f"[00:10.00]短\n[00:20.00]{LONG_LYRIC * 2}\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle")
    _seek_line(page, 12, "短")
    page.wait_for_function("""() => { const b = document.getElementById('lyr').getBoundingClientRect(), n = document.getElementById('lyr-next');
        const line = parseFloat(getComputedStyle(n).lineHeight), r = n.getBoundingClientRect();
        return n.style.maxHeight && n.style.visibility !== 'hidden' && r.height >= line - 1
            && r.bottom <= b.bottom + 1 && Math.abs(r.height / line - Math.round(r.height / line)) < 0.1; }""", timeout=5000)
