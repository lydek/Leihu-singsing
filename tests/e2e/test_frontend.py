"""前端煙霧測試：只測高價值路徑（開頁、切頁、選單、暫停列、分享視窗、快捷鍵與焦點、直播清單）。每個測試結束時都檢查沒有 console 錯誤、頁面例外
（conftest.py 的 page fixture）。測的是新前端（static/v2，conftest.py 要求先建置），只用畫面上的元素和 HTTP API 操作。"""

from __future__ import annotations

import io
import json
import re
import urllib.request
import wave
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
