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
    """用鍵盤的方式把焦點移到按鈕上（:focus-visible）：先按一下 Tab，瀏覽器和 dialogs.ts 才把接下來的焦點當成鍵盤操作。"""
    page.keyboard.press("Tab")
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
    """「顯示 ▾」裡的「每句評分」和「我的演唱」的勾選框是同一個設定（新前端移植時漏掉）。"""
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
    _space_loops_then_pauses(page)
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


def test_queued_song_that_loads_on_retry_leaves_the_queue(page):
    """按「下一首」時分軌讀不到，按播放重試成功：這首移出待唱清單，唱完換下一首，不會又載入同一首。"""
    queue = [SID1, SID2]

    def prefs(route):
        if route.request.method == "GET":
            return route.fulfill(json={**route.fetch().json(), "liveQueue": queue})
        queue[:] = (route.request.post_data_json or {}).get("liveQueue", queue)
        route.fulfill(json={})

    page.route("**/api/ui-prefs", prefs)
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    page.goto("/")
    page.click("#live-toggle")
    page.click("#lq-next")
    expect = _expect()
    expect(page.locator("#toast")).to_contain_text("這首還留在待唱清單")
    expect(page.locator("#p-title")).to_contain_text(SONGS[SID1])
    assert queue == [SID1, SID2]
    page.unroute("**/audio/inst*")
    page.click("#play")
    expect(page.locator("#lq-list .lq-item")).to_have_count(1)
    assert queue == [SID2]
    expect(page.locator("#p-title")).to_contain_text(SONGS[SID2], timeout=10000)   # 只有 1 秒，唱完自動載入下一首
    expect(page.locator("#lq-list .lq-item")).to_have_count(0)
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


def test_live_queue_buttons_line_up(page):
    """待唱清單：第一首不能往前、最後一首不能往後，按鈕變灰但位置留著，每一列上下對齊、大小一樣。"""
    page.route("**/api/ui-prefs", lambda r: r.fulfill(json={**r.fetch().json(), "liveQueue": [SID1, SID2]}) if r.request.method == "GET" else r.fulfill(json={}))
    page.goto("/")
    page.click("#live-toggle")
    rows = page.locator("#lq-list .lq-item")
    _expect()(rows).to_have_count(2)
    boxes, off = page.evaluate("""() => { const rows = [...document.querySelectorAll("#lq-list .lq-acts")].map(a => [...a.children]);
        return [rows.map(r => r.map(b => { const x = b.getBoundingClientRect(); return [x.left, x.width, x.height]; })), rows.map(r => r.map(b => b.disabled))]; }""")
    assert boxes[0] == boxes[1]
    assert len({(w, h) for _, w, h in boxes[0]}) == 1
    assert off == [[True, True, False, False], [False, False, True, False]]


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


def test_fine_tune_mark_line_ok_without_moving_buttons(page):
    """逐字微調：沒把握的句子聽過沒問題，按「這句沒問題」就算檢查過；警告文字不把「這句照旋律重新分配」擠到下一行。"""
    page.set_viewport_size({"width": 905, "height": 889})
    resolved: list[dict] = []
    page.route("**/api/songs/*/align/check", lambda r: r.fulfill(json={
        "lines": [{"line": 0, "reasons": ["聲學比對分數很低", "轉音"], "low": [0]}], "texts": ["測試"]}))
    page.route("**/api/songs/*/align/check/resolve", lambda r: resolved.append(json.loads(r.request.post_data)) or r.fulfill(json={"ok": True}))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#adj-btn")
    page.click("#ft-open")
    why, ok = page.locator("#ft-sel-why"), page.locator("#ft-ok")
    _expect()(why).to_have_text("這個字沒把握：聲學比對分數很低、轉音")
    now, redist = page.locator("#ft-now").bounding_box(), page.locator("#ft-redist").bounding_box()
    assert now["y"] == redist["y"]
    assert _box(page, "#ft-check-prev")["top"] == _box(page, "#ft-check")["top"]
    page.click("#ft-check-prev")   # 只有這一句：往回跳還是這一句
    _expect()(why).to_have_text("這個字沒把握：聲學比對分數很低、轉音")
    ok.click()
    _expect()(why).to_have_text("")
    _expect()(page.locator("#ft-check-prev")).to_be_hidden()
    _expect()(ok).to_be_hidden()   # 沒有要檢查的句子了
    assert resolved == [{"text": "測試", "line": 0}]


def test_fine_tune_play_button_shows_state_next_to_edit_buttons(page):
    """逐字微調：播放中按鈕變成「暫停」、其他按鈕不跟著移動；播放和微調的按鈕都在畫布下面，不用上下跑。"""
    page.set_viewport_size({"width": 905, "height": 889})
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#adj-btn")
    page.click("#ft-open")
    play = page.locator("#ft-play")
    _expect()(play).to_have_text("▶ 播放這三句")
    before = page.locator("#ft-loop").bounding_box()
    play.click()
    _expect()(play).to_have_text("❚❚ 暫停")
    assert page.locator("#ft-loop").bounding_box() == before
    play.click()
    _expect()(play).to_have_text("▶ 播放這三句")
    assert _box(page, "#ft-cv")["bottom"] <= _box(page, "#ft-play")["top"]
    assert _box(page, "#ft-now")["top"] - _box(page, "#ft-play")["bottom"] < 100


def _drag(page, sel, x0, x1, y):
    box = page.locator(sel).bounding_box()
    page.mouse.move(box["x"] + x0, box["y"] + y)
    page.mouse.down()
    page.mouse.move(box["x"] + x1, box["y"] + y, steps=4)
    page.mouse.up()


def test_fine_tune_ab_loop_drag_and_undo(page):
    """逐字微調：拖曳字以外的地方移動播放線、設 A–B 只循環一段、改錯了按「復原」或 Ctrl+Z；按鈕變字不會移動別的按鈕、不換行。"""
    page.set_viewport_size({"width": 905, "height": 889})
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#adj-btn")
    page.click("#ft-open")
    ab, undo, t = page.locator("#ft-ab"), page.locator("#ft-undo"), page.locator("#ft-sel-t")
    expect(undo).to_be_disabled()
    assert _box(page, "#ft-undo")["top"] == _box(page, "#ft-redist")["top"] == _box(page, "#ft-now")["top"]
    prev = page.locator("#ft-prev").bounding_box()
    foot = page.locator("#ft-cv").bounding_box()["height"] - 8
    ab.click()
    expect(ab).to_have_text("設 B")
    assert page.locator("#ft-prev").bounding_box() == prev
    page.click("#ft-ab-x")   # 按錯了：不用設完 B 就能取消
    expect(ab).to_have_text("循環 A–B")
    assert page.locator("#ft-prev").bounding_box() == prev
    ab.click()
    _drag(page, "#ft-cv", 100, 260, foot)   # 下方時間列：播放位置往後移，再按 L 設 B
    page.keyboard.press("l")
    expect(ab).to_have_text("取消 A–B")
    expect(page.locator("#ft-play")).to_have_text("▶ 播放 A–B")
    assert page.locator("#ft-prev").bounding_box() == prev
    tune = page.locator("#ft .ab-tune .num")
    a = tune.first.text_content()
    page.click("#ft [data-ab='A+']")
    expect(tune.first).not_to_have_text(a)
    page.click("#ft [data-ab='A-']")
    expect(tune.first).to_have_text(a)
    page.click("#ft-loop")
    expect(ab).to_have_text("循環 A–B")
    expect(tune).to_have_count(0)
    expect(page.locator("#ft-loop")).to_have_attribute("aria-pressed", "true")
    page.keyboard.down("Shift")
    _drag(page, "#ft-cv", 60, 200, 150)
    page.keyboard.up("Shift")
    expect(ab).to_have_text("取消 A–B")
    before = t.text_content()
    page.keyboard.press("Shift+ArrowRight")
    expect(t).not_to_have_text(before)
    page.keyboard.press("Control+z")
    expect(t).to_have_text(before)
    expect(page.locator("#ft")).to_be_visible()
    page.click("#ft-plus")
    expect(t).not_to_have_text(before)
    undo.click()
    expect(t).to_have_text(before)
    expect(undo).to_be_disabled()


def test_roll_drag_moves_the_playhead_without_scrolling(page):
    """旋律卷軸：拖曳時畫面不捲動，播放線跟著滑鼠；滑鼠停在同一點再動一下，播放位置不會自己越跑越遠；放在線上游標會變。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    roll, seek = page.locator("#roll"), page.locator("#seek")
    box = roll.bounding_box()
    head = 40 + (box["width"] - 40) * 0.3   # 播放線固定在左側三成
    page.mouse.move(box["x"] + head, box["y"] + 60)
    _expect()(roll).to_have_css("cursor", "col-resize")
    page.mouse.down()
    x = box["x"] + head + 30
    page.mouse.move(x, box["y"] + 60, steps=3)
    page.wait_for_timeout(100)
    first = float(seek.input_value())
    assert first > 0
    for i in range(6):
        page.mouse.move(x + (i % 2), box["y"] + 60)
    page.mouse.move(x, box["y"] + 60)
    page.wait_for_timeout(100)
    assert float(seek.input_value()) == first
    page.mouse.up()
    page.wait_for_timeout(100)
    assert float(seek.input_value()) == first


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


def test_fine_tune_ab_tune_stays_inside_the_three_lines(page):
    """關掉循環、只設了 A：一直按「A 延後」不會把 A 推到畫面外，之後微移一個字也不會把 A 取消。"""
    _fake_lyrics(page, SID1, "\n".join(f"[00:{t}.00]第{t}句" for t in (10, 14, 18, 22, 26)) + "\n")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#adj-btn")
    page.click("#ft-open")
    page.click("#ft-loop")
    page.click("#ft-ab")
    page.locator("#ft [data-ab='A+']").evaluate("b => { for (let i = 0; i < 1000; i++) b.click(); }")   # 一次 0.05 秒
    m, s = page.locator("#ft .ab-tune .num").text_content().split(":")
    assert int(m) * 60 + float(s) < 22
    page.click("#ft-plus")
    _expect()(page.locator("#ft-ab")).to_have_text("設 B")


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
    page.evaluate("document.querySelector('.to-top').style.display = ''")   # 捲下去才打開：浮動的「最上面」也不能被 Tab 走到
    assert page.evaluate("(e => { e.focus(); return document.activeElement !== e; })(document.querySelector('.to-top'))")
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    expect(page.locator("#ft-open")).to_be_focused()
    assert not page.evaluate("document.querySelector('#app > main').inert")


def _fake_local_align(page) -> None:
    """按「本機對齊」馬上做完，伺服器上的歌詞算是對齊好的。"""
    page.route("**/align/local", lambda r: r.fulfill(json={"job": "e2ealign"}))
    page.route("**/api/jobs/e2ealign", lambda r: r.fulfill(json={"id": "e2ealign", "status": "done", "step": "", "progress": 1}))
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "source": "aligned"}) if r.request.method == "GET" else r.fallback())


def test_auto_aligned_song_shows_when_it_was_aligned(page):
    """自動逐字對齊不改歌詞來源：匯入、線上歌詞也要顯示已經對齊過（2.4.5）。"""
    got = {"source": "import", "align_method": "mms", "aligned_at": 1766900000}
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), **got}))
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#align-done")).to_contain_text("這首已經用「本機對齊」對齊過（")
    got.update(align_method=None, aligned_at=None)
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#align-local")).to_have_count(1)
    _expect()(page.locator("#align-done")).to_have_count(0)


def test_unchecked_lines_are_shown_when_the_song_is_opened(page):
    """自動對齊過、還有沒把握的句子：開歌就看得到幾句，也能直接打開逐字微調；不能只寫「不用再對齊」。"""
    got = {"source": "online", "align_method": "mms", "aligned_at": 1766900000, "check_n": 2}
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), **got}))
    page.goto("/")
    _open_song(page, SID1)
    expect = _expect()
    expect(page.locator("#align-done")).to_contain_text("還有 2 句沒把握")
    expect(page.locator("#align-done")).not_to_contain_text("不用再對齊")
    _kb_focus(page, "#align-ft")
    page.keyboard.press("Enter")
    expect(page.locator("#ft")).to_be_visible()


def test_fine_tune_returns_the_focus_when_its_button_is_gone(page):
    """沒把握的句子都處理完，打開視窗的「逐字微調」就不見了：關掉後焦點要留在歌詞面板，不掉到頁面上。"""
    left = {"check_n": 1}
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "source": "online", "align_method": "mms", "aligned_at": 1766900000, **left}))
    page.route("**/api/songs/*/align/check", lambda r: r.fulfill(json={"lines": [{"line": 0, "reasons": ["轉音"], "low": [0]}][:left["check_n"]], "texts": ["測試"]}))
    page.route("**/api/songs/*/align/check/resolve", lambda r: left.update(check_n=0) or r.fulfill(json={"ok": True}))
    expect = _expect()
    page.goto("/")
    _open_song(page, SID1)
    _kb_focus(page, "#align-ft")
    page.keyboard.press("Enter")
    expect(page.locator("#ft-ok")).to_be_enabled()   # 清單讀好、選到那個字才能按
    page.locator("#ft-ok").press("Enter")
    expect(page.locator("#ft-ok")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    expect(page.locator("#align-ft")).to_have_count(0)
    expect(page.locator("#lyr-tab-get")).to_be_focused()
    _wait_audio(page)
    _watch_play(page)
    page.keyboard.press("Space")   # 分頁按鈕用不到空白鍵：照樣播放
    _played(page, True)


def test_space_plays_after_a_window_opened_by_mouse_is_closed_with_esc(page):
    """滑鼠打開逐字微調、設定，按 Esc 關掉：焦點回到那顆按鈕，空白鍵照樣播放，不會又打開。鍵盤打開的，空白鍵還是按按鈕。"""
    got = {"source": "online", "align_method": "mms", "aligned_at": 1766900000, "check_n": 1}
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), **got}))
    expect, box = _expect(), page.locator("#ft")
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    _watch_play(page)
    page.click("#align-ft")
    expect(box).to_be_visible()
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    expect(page.locator("#align-ft")).to_be_focused()
    page.keyboard.press("Space")
    _played(page, True)
    expect(box).to_be_hidden()
    page.keyboard.press("Tab")   # 改用鍵盤操作
    _kb_focus(page, "#align-ft")
    page.keyboard.press("Enter")
    expect(box).to_be_visible()
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    page.keyboard.press("Space")
    expect(box).to_be_visible()


def test_pasted_lyrics_survive_opening_another_song(page):
    """貼好正確歌詞、還沒對齊就去開別首：回來時框裡還是貼的字。"""
    page.goto("/")
    _open_song(page, SID1)
    page.evaluate("document.querySelector('#ref-lyrics').value = '我貼的第一句\\n第二句'; document.querySelector('#ref-lyrics').dispatchEvent(new Event('input'))")
    page.click("#back")
    _open_song(page, SID2)
    _expect()(page.locator("#ref-lyrics")).not_to_have_value("我貼的第一句\n第二句")
    page.click("#back")
    _open_song(page, SID1)
    _expect()(page.locator("#ref-lyrics")).to_have_value("我貼的第一句\n第二句")
    _expect()(page.locator("#align-state")).to_contain_text("還沒對齊")


def test_other_songs_say_which_song_is_being_aligned(page):
    """甲歌在對齊時，乙歌的對齊按鈕不能按：旁邊要說是哪一首在對齊，做完就能按。"""
    done = []
    page.route(f"**/api/songs/{SID1}/align/local", lambda r: r.fulfill(json={"job": "e2ealign"}))
    page.route("**/api/jobs/e2ealign", lambda r: r.fulfill(json={"id": "e2ealign", "status": "cancelled" if done else "queued",
                                                               "step": "排隊中", "progress": 0, "ahead": 2}))
    page.goto("/")
    _open_song(page, SID1)
    expect, state = _expect(), page.locator("#align-state")
    page.evaluate("document.querySelector('#ref-lyrics').value = '一句'; document.querySelector('#ref-lyrics').dispatchEvent(new Event('input'))")
    page.evaluate("document.querySelector('#align-local').click()")
    expect(state).to_have_text("排隊中，前面還有 2 個工作")
    page.click("#back")
    _open_song(page, SID2)
    expect(state).to_have_text(re.compile("正在對齊「.+」，做完才能對這首"))
    expect(page.locator("#align-local")).to_be_disabled()
    done.append(1)
    expect(page.locator("#align-local")).to_be_enabled()
    expect(state).not_to_contain_text("正在對齊")


def test_align_result_opens_fine_tune(page):
    """對齊完成後，結果旁邊的按鈕直接打開逐字微調視窗；關掉後焦點回到按鈕，復原對齊後按鈕收掉。"""
    _fake_local_align(page)
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    btn = page.locator("#align-ft")
    expect(btn).to_have_count(0)
    page.click("#align-local")
    expect(page.locator("#align-done")).to_contain_text("這首已經用「本機對齊」對齊過")   # 2.4.5
    _kb_focus(page, "#align-ft")
    page.keyboard.press("Enter")
    expect(page.locator("#ft")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#ft")).to_be_hidden()
    expect(btn).to_be_focused()
    page.get_by_role("button", name="復原", exact=True).click()
    expect(btn).to_have_count(0)


ROUGH = "[00:00.50]新歌詞\n"


def _apply_untimed(page, skipped=False, offline=False) -> dict:
    """開歌、套用一份沒有時間的歌詞，停在「逐字強制對齊」。回傳的 job 改成 done 就是對齊完；
    skipped：沒有寫入；offline：等工作的請求在做完那一刻斷線。"""
    done = "[00:00.80]<00:00.80>新<00:00.90>歌<00:01.00>詞\n"
    state: dict = {"job": "running", "applied": False, "puts": []}
    cand = {"track": "新", "artist": "", "source": "LRCLIB", "duration": 1, "plain": "新歌詞", "preview": "新歌詞"}

    def lyrics(r) -> None:
        if r.request.method == "PUT":
            state["puts"].append(r.request.post_data_json["lrc"])
            return r.fulfill(json={"ok": True})
        if not state["applied"]:
            return r.fallback()
        r.fulfill(json={**r.fetch().json(), "lrc": done if state["job"] == "done" and not skipped else ROUGH})

    def apply(r) -> None:
        state["applied"] = True
        r.fulfill(json={"lrc": ROUGH, "how": "粗略", "job": "e2eauto"})

    def job_state() -> dict:
        why = {"step": "歌詞和歌聲對不上", "skipped": True} if skipped and state["job"] == "done" else {}
        return {"id": "e2eauto", "kind": "process", "label": "align", "song": SID1, "status": state["job"], "step": "逐字強制對齊",
                "progress": 0, "error": None, "created": 1, **why}

    def status(r) -> None:
        j = r.fetch().json()
        r.fulfill(json={**j, "jobs": [*j["jobs"], *([job_state()] if state["applied"] else [])]})

    page.route("**/lyrics/search*", lambda r: r.fulfill(json={"query": "", "queries": [], "results": [cand]}))
    page.route("**/lyrics/apply", apply)
    page.route(f"**/api/songs/{SID1}/lyrics", lyrics)
    page.route("**/api/status*", status)
    page.route("**/api/jobs/e2eauto", lambda r: r.abort() if offline and state["job"] == "done" else r.fulfill(json=job_state()))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#adj-btn")
    page.click("#lv-search")
    page.locator("#ls-dlg .ls-item button").first.click()
    expect(page.locator("#lrc")).to_have_value(ROUGH)
    expect(page.locator("#align-state")).to_have_text("逐字強制對齊")
    return state


def _expect_aligned(page, state) -> None:
    expect = _expect()
    expect(page.locator("#lrc")).to_have_value(re.compile("<00:00.80>新"), timeout=8000)
    expect(page.locator("#align-state")).to_contain_text("對齊完成")
    expect(page.locator("#lv-undo")).to_have_count(1)   # 自己套用的：還可以退回套用前的歌詞
    page.wait_for_timeout(1000)
    assert state["puts"] == []   # 伺服器已經存好，再存一次會蓋掉別的視窗剛改的


@pytest.mark.parametrize("case", ["aligned", "edited", "mismatch"])
def test_untimed_lyrics_are_aligned_after_applying(page, case):
    """套用沒有時間的歌詞：先放粗略的時間，伺服器對齊完自動換上；等待期間改過歌詞、歌詞和歌聲對不上時不換。"""
    expect = _expect()
    state = _apply_untimed(page, skipped=case == "mismatch")
    if case == "edited":
        page.locator("#lrc-view").evaluate("e => { e.value = '[00:00.30]自己改的'; e.dispatchEvent(new Event('input')); }")
        expect(page.locator("#lrc")).to_have_value(re.compile("自己改的"))
        page.wait_for_timeout(1000)   # 不用等了：不能在背景一直問到對齊做完
        polls = []
        page.on("request", lambda r: polls.append(r.url) if "/api/jobs/" in r.url else None)
        page.wait_for_timeout(1500)
        assert polls == []
    state["job"] = "done"   # 對不上、期間被別的視窗改過：伺服器回「沒有做」和原因
    if case == "aligned":
        _expect_aligned(page, state)
        expect(page.locator("#align-ft")).to_have_count(1)
    elif case == "mismatch":
        expect(page.locator("#align-state")).to_contain_text("歌詞和歌聲對不上")
        expect(page.locator("#lrc")).to_have_value(ROUGH)
    else:
        page.wait_for_timeout(1500)
        assert "自己改的" in page.locator("#lrc").input_value()
        expect(page.locator("#align-state")).not_to_contain_text("逐字強制對齊")


@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.parametrize("case", ["char", "first"])
def test_alignment_waits_for_an_edit_in_progress(page, case, keep):
    """對齊完時正在旋律上改字、或第一句的時間打到一半：不能換掉，改的才不會不見。改完存使用者的；取消才換上對齊結果。"""
    expect = _expect()
    state = _apply_untimed(page)
    if case == "char":
        page.click("#lyr-edit")
        page.wait_for_function(OPEN_CHAR_EDIT)
        box, text, old = page.locator("#char-edit"), "改", None
    else:
        page.click("#lyr-tab-time")
        box, text, old = page.locator("#fl-time"), "0:00.7", "0:00.50"
    box.fill(text)
    state["job"] = "done"
    page.wait_for_timeout(2000)
    expect(page.locator("#lrc")).to_have_value(ROUGH)
    expect(box).to_have_value(text)
    if keep:
        box.press("Enter")
        expect(page.locator("#lrc")).to_have_value(re.compile("改" if case == "char" else r"^\[00:00\.70\]"))
        page.wait_for_timeout(1500)
        assert len(state["puts"]) == 1 and "<00:00.80>新" not in page.locator("#lrc").input_value()
        return
    if old:
        box.fill(old)
    else:
        box.press("Escape")
    _expect_aligned(page, state)
    if case == "first":
        expect(box).to_have_value("0:00.80")   # 游標還在框裡，也要換成新的時間


def test_editing_lyrics_while_waiting_says_alignment_is_dropped(page):
    """還在對齊時改了歌詞：不會換上對齊結果，要說一聲，不能只是進度消失。"""
    expect = _expect()
    _apply_untimed(page)
    page.click("#lyr-tab-time")
    page.fill("#fl-time", "0:00.7")
    page.press("#fl-time", "Enter")
    expect(page.locator("#lrc")).to_have_value(re.compile(r"^\[00:00\.70\]"))
    expect(page.locator("#align-state")).to_contain_text("歌詞改過了")


# 雙擊旋律上的字：字畫在哪裡要看旋律，從左上往右下找到第一個打得開輸入框的位置
OPEN_CHAR_EDIT = """() => {
  const c = document.getElementById("roll"), b = c.getBoundingClientRect(), box = document.getElementById("char-edit");
  for (let y = 4; y < b.height && box.hidden; y += 6)
    for (let x = 4; x < b.width && box.hidden; x += 6)
      c.dispatchEvent(new MouseEvent("dblclick", { clientX: b.left + x, clientY: b.top + y, bubbles: true }));
  return !box.hidden;
}"""


def test_character_being_edited_is_saved_to_its_own_song(page, server):
    """旋律上改字改到一半，快捷鍵或別的視窗換了歌：打好的字存進原本那首，輸入框不能留到新的歌、寫進它的歌詞。"""
    puts = []

    def lyrics(r) -> None:
        if r.request.method != "PUT":
            return r.fallback()
        puts.append((SID1 if SID1 in r.request.url else SID2, r.request.post_data_json["lrc"]))
        r.fulfill(json={"ok": True})

    page.route("**/api/songs/*/lyrics", lyrics)
    with page.expect_response(lambda r: "/api/status" in r.url):   # 第一次輪詢只記下遠端開歌的序號
        page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#adj-btn")
    page.click("#lyr-edit")
    page.wait_for_function(OPEN_CHAR_EDIT)
    page.fill("#char-edit", "改")
    _remote_open(server, SID2)
    expect(page.locator("#p-title")).to_contain_text(SONGS[SID2], timeout=15_000)
    expect(page.locator("#char-edit")).to_be_hidden()
    page.wait_for_timeout(1200)   # 自動存檔等 0.8 秒
    assert [sid for sid, _ in puts] == [SID1] and "改" in puts[0][1]


def test_first_line_time_being_typed_is_dropped_when_song_changes(page, server):
    """「第一句開始」打到一半，別的視窗換了歌：框裡換成新的那首，離開輸入框時不能平移它的歌詞。"""
    puts = []

    def lyrics(r) -> None:
        if r.request.method != "PUT":
            return r.fallback()
        puts.append(r.request.url)
        r.fulfill(json={"ok": True})

    page.route("**/api/songs/*/lyrics", lyrics)
    with page.expect_response(lambda r: "/api/status" in r.url):   # 第一次輪詢只記下遠端開歌的序號
        page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#lyr-tab-time")
    page.locator("#fl-time").press_sequentially("9")
    expect(page.locator("#fl-time")).to_be_focused()
    draft = page.locator("#fl-time").input_value()
    _remote_open(server, SID2)
    expect(page.locator("#p-title")).to_contain_text(SONGS[SID2], timeout=15_000)
    expect(page.locator("#fl-time")).not_to_have_value(draft)
    page.locator("#fl-time").blur()
    page.wait_for_timeout(1200)   # 自動存檔等 0.8 秒
    assert puts == []


@pytest.mark.parametrize("case", ["tapping", "fine-tune", "offline"])
def test_alignment_that_cannot_be_shown_yet_is_shown_later(page, case):
    """對齊完的那一刻不能換（打點中、逐字微調開著、連線斷了一下）：之後要補換，不然一存就蓋掉對齊結果。"""
    expect = _expect()
    state = _apply_untimed(page, offline=case == "offline")
    if case == "tapping":
        page.click("#lyr-tab-time")
        page.click("#tap-start")
    elif case == "fine-tune":
        page.click("#ft-open")
        expect(page.locator("#ft")).to_be_visible()
    state["job"] = "done"
    if case != "offline":
        page.wait_for_timeout(2000)
        expect(page.locator("#lrc")).to_have_value(ROUGH)
    if case == "tapping":
        page.click("#tap-stop")
    elif case == "fine-tune":
        expect(page.locator("#ft")).to_be_visible()   # 不能換到一半把視窗關掉
        page.keyboard.press("Escape")
    _expect_aligned(page, state)
    if case == "offline":   # 上面故意斷線的那一次，瀏覽器自己會記一筆
        page.errors[:] = [e for e in page.errors if "ERR_FAILED" not in e]


@pytest.mark.parametrize("case", ["idle", "tapping", "edited"])
def test_alignment_queued_elsewhere_reaches_the_open_song(page, case):
    """匯入後在背景找到的歌詞對齊完：開著的這首換上新時間，不然之後一存就蓋掉對齊結果。
    打點中先不換，結束後再換；歌詞改過就不換。"""
    done = "[00:00.80]<00:00.80>新<00:00.90>歌\n"
    state = {"done": False}
    puts = []

    def status(r) -> None:
        j = r.fetch().json()
        job = {"id": "e2ebg", "kind": "process", "label": "align", "song": SID1, "status": "done", "step": "完成", "progress": 1, "error": None, "created": 1}
        r.fulfill(json={**j, "jobs": [*j["jobs"], *([job] if state["done"] else [])]})

    def lyrics(r) -> None:
        if r.request.method == "PUT":
            puts.append(r.request.post_data_json["lrc"])
            state["lrc"] = puts[-1]   # 對齊完才存的也一樣：存進去之後，伺服器上就是這一份
            return r.fulfill(json={"ok": True})
        j = r.fetch().json()
        r.fulfill(json={**j, "lrc": state.get("lrc", j["lrc"])})

    page.route("**/api/status*", status)
    page.route(f"**/api/songs/{SID1}/lyrics", lyrics)
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#adj-btn")
    before = page.locator("#lrc").input_value()
    assert before and before != done
    if case == "edited":
        page.locator("#lrc-view").evaluate("e => { e.value = '[00:00.30]自己改的'; e.dispatchEvent(new Event('input')); }")
    elif case == "tapping":
        page.click("#lyr-tab-time")
        page.click("#tap-start")
    else:
        with page.expect_response(lambda r: r.request.method == "GET" and r.url.endswith("/lyrics")):   # 改過、存好、重讀過
            page.click("#lv-plus")
        expect(page.locator("#lv-undo")).to_have_count(1)
    saved = len(puts)
    state.update(done=True, lrc=done)
    if case != "idle":
        page.wait_for_event("response", lambda r: "/api/status" in r.url)
        page.wait_for_timeout(500)
        assert ("自己改的" if case == "edited" else before) in page.locator("#lrc").input_value()
    if case == "edited":   # 停手 2 秒後存好，之後再輪詢也不換
        page.wait_for_timeout(2500)
        page.wait_for_event("response", lambda r: "/api/status" in r.url)
        page.wait_for_timeout(500)
        assert puts and "自己改的" in page.locator("#lrc").input_value()
    if case == "tapping":
        page.click("#tap-stop")
    if case != "edited":
        expect(page.locator("#lrc")).to_have_value(done, timeout=8000)
        expect(page.locator("#lv-undo")).to_have_count(0)   # 復原點是舊歌詞的：退回去會蓋掉對齊結果
        page.wait_for_timeout(1000)
        assert len(puts) == saved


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
    _space_loops_then_pauses(page)
    expect(page.locator("#ft")).to_be_visible()


def test_select_focus_ring_stays_inside(page):
    """下拉選單打開時，系統選單緊貼框的下緣：焦點框要畫在框內，不會被蓋住下半。"""
    page.goto("/")
    page.click("#btn-settings")
    page.locator("#settings select:visible").first.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    offset, width = page.evaluate("""() => { const e = document.activeElement, c = getComputedStyle(e);
        return e.tagName === "SELECT" ? [parseFloat(c.outlineOffset), parseFloat(c.outlineWidth)] : [e.tagName, 0]; }""")
    assert (offset, width) == (-2, 2)


def test_dragging_sentences_does_not_take_over_the_playhead(page):
    """開著「在旋律上拖字」：播放線和句子標記疊在一起時，抓到的是播放線，歌詞時間不變；只點一下標記是跳到那一句，也不改歌詞；
    標記被播放線壓住時，抓它右邊的文字照樣可以拖句子。"""
    puts = []
    page.route("**/api/songs/*/lyrics", lambda r: r.continue_() if r.request.method == "GET" else puts.append(json.loads(r.request.post_data)["lrc"]) or r.fulfill(json={}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#disp-btn")
    expect(page.locator("#disp-pop")).not_to_contain_text("拖句子")   # 播放中直接拖句子的選項拿掉了，拖句子只在這個模式
    page.keyboard.press("Escape")
    if not page.locator("#lyr-edit").is_visible():
        page.click("#adj-btn")
    page.click("#lyr-edit")
    seek, box = page.locator("#seek"), page.locator("#roll").bounding_box()
    head = 40 + (box["width"] - 40) * 0.3   # 播放線固定在左側三成；這首的句子從 0 秒開始，標記正好在它底下
    page.mouse.move(box["x"] + head, box["y"] + 10)
    expect(page.locator("#roll")).to_have_css("cursor", "col-resize")
    _drag(page, "#roll", head, head + 40, 10)
    expect(seek).not_to_have_value("0")
    expect(page.locator("#time")).not_to_have_text("0:00.0 / 0:01")
    page.wait_for_timeout(100)
    _drag(page, "#roll", head - 40, head - 40, 10)   # 標記現在在播放線左邊 40 px：點一下
    expect(seek).to_have_value("0")
    page.wait_for_timeout(900)   # 自動儲存等 0.7 秒
    assert puts == []
    _drag(page, "#roll", head + 15, head + 55, 10)
    expect(seek).to_have_value("0")
    page.wait_for_timeout(900)
    assert len(puts) == 1 and not puts[0].startswith("[00:00.00]")


def test_seek_bar_keeps_moving_after_it_was_clicked(page):
    """進度條點過之後焦點還在上面，播放時照樣要跟著走（原本有焦點就不更新，條子卡住、歌還在播）。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    box = page.locator("#seek").bounding_box()
    page.mouse.click(box["x"] + box["width"] * 0.1, box["y"] + box["height"] / 2)
    assert page.evaluate("document.activeElement.id") == "seek"
    page.evaluate("document.getElementById('play').click()")   # 不移動焦點
    page.wait_for_function("+document.getElementById('seek').value > 0.6", timeout=3000)


def test_right_button_on_the_seek_bar_does_not_freeze_it(page):
    """在進度條上按右鍵、拖出去才放開：條子照樣跟著走，歌播完會停（原本會一直當成還按著）。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    box = page.locator("#seek").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down(button="right")
    page.mouse.move(box["x"] + 5, box["y"] - 200)
    page.mouse.up(button="right")
    page.keyboard.press("Escape")
    page.evaluate("document.getElementById('play').click()")
    page.wait_for_function("+document.getElementById('seek').value > 0.6", timeout=3000)
    _expect()(page.locator("#play")).to_have_text("播放", timeout=3000)


def test_sliders_recover_when_the_release_is_lost(page):
    """按著進度條時切走視窗（Alt+Tab），在別的視窗放開：收不到放開，條子照樣跟著走、歌播完會停。分享視窗的試聽進度條也一樣。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)

    def hold(sel):
        box = page.locator(sel).bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.1, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.evaluate("dispatchEvent(new Event('blur'))")

    hold("#seek")
    page.evaluate("document.getElementById('play').click()")
    page.wait_for_function("+document.getElementById('seek').value > 0.6", timeout=3000)
    _expect()(page.locator("#play")).to_have_text("播放", timeout=3000)
    page.mouse.up()
    page.locator("#takes .take").first.click()
    page.click("#share-take")
    _expect()(page.locator("#sh-pos")).to_be_enabled(timeout=15_000)
    hold("#sh-pos")
    page.evaluate("document.getElementById('sh-play').click()")
    page.wait_for_function("+document.getElementById('sh-pos').value > 0.4", timeout=3000)
    page.mouse.up()


def test_canvas_and_splitter_drags_end_when_the_release_is_lost(page):
    """旋律卷軸、分隔線：按著時切走視窗、在外面放開，回來時滑鼠沒按著就不再跟著拖。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    hover = """([sel, x, y]) => document.querySelector(sel).dispatchEvent(new PointerEvent('pointermove', { bubbles: true, buttons: 0, pointerId: 1, clientX: x, clientY: y }))"""
    for sel, at, dx, dy, state in (("#roll", 0.3, 60, 0, "document.getElementById('seek').value"),   # 播放線在左側三成；這首只有 1 秒，拖太遠會頂到底
                                   ("#split", 0.5, 0, 60, "Math.round(document.getElementById('roll').getBoundingClientRect().height)")):
        box = page.locator(sel).bounding_box()
        x, y = box["x"] + 40 + (box["width"] - 40) * at, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx / 3, y + dy / 3, steps=3)
        page.wait_for_timeout(100)
        before = page.evaluate(state)
        assert sel != "#roll" or 0 < float(before) < 0.9, before
        page.evaluate(hover, [sel, x + dx, y + dy])
        page.wait_for_timeout(100)
        assert page.evaluate(state) == before, sel
        page.mouse.up()


def test_keys_work_after_clicking_the_seek_bar(page):
    """點過進度條後焦點在上面：空白鍵照樣播放，← → 照樣是 3 秒；別的滑桿（音量）的方向鍵還是調滑桿自己。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    _wait_audio(page)
    seek = page.locator("#seek")
    seek.click()
    expect(seek).not_to_have_value("0")
    page.keyboard.press("ArrowLeft")
    expect(seek).to_have_value("0")
    page.keyboard.press("ArrowRight")
    expect(seek).to_have_value("1")
    page.keyboard.press("ArrowLeft")
    _watch_play(page)
    page.keyboard.press("Space")
    _played(page, True)
    page.keyboard.press("ArrowLeft")
    page.click("#disp-btn")
    size = page.locator("#lyr-size")
    size.focus()
    before = int(size.input_value())
    page.keyboard.press("ArrowRight")
    expect(size).to_have_value(str(before + 1))
    expect(seek).to_have_value("0")


def test_seek_to_the_end_while_playing_stops_there(page):
    """播放中把進度拖到最後：放開後停在結尾，不會繞回開頭再播（開著「自動跳過前奏」時會跳到第一句）；按著還沒放開可以再拖回來接著播。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    _wait_audio(page)
    box, play = page.locator("#seek").bounding_box(), page.locator("#play")
    y = box["y"] + box["height"] / 2
    end = box["x"] + box["width"] - 4
    play.click()
    page.mouse.move(box["x"] + box["width"] * 0.5, y)
    page.mouse.down()
    page.mouse.move(end, y, steps=3)
    page.wait_for_timeout(400)
    expect(page.locator("#time")).to_have_text("0:01.0 / 0:01")
    expect(play).to_have_text("暫停")
    page.mouse.move(box["x"] + box["width"] * 0.1, y, steps=3)
    expect(play).to_have_text("暫停")
    page.mouse.move(end, y, steps=3)
    page.mouse.up()
    expect(play).to_have_text("播放", timeout=600)
    expect(page.locator("#time")).to_have_text("0:01.0 / 0:01")
    assert float(page.locator("#seek").input_value()) > 0.9


def test_loop_can_be_cancelled_before_setting_b(page):
    """練唱畫面的「循環 A–B」按錯了：只設了 A 時旁邊有 ✕ 直接取消，不用設完 B；設好 B 之後按同一顆取消，✕ 收起來。
    設好後 A、B 的秒數用 −／＋ 微調，不用重設。按鈕換字、秒數出現都不會移動時間軸和別的按鈕。"""
    page.set_viewport_size({"width": 1025, "height": 800})
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    _wait_audio(page)
    loop, x = page.locator("#loop-btn"), page.locator("#loop-x")
    expect(x).to_have_count(0)
    others = ["#disp-btn", "#adj-btn", "#lyr-flag", "#play", "#seek"]
    places = lambda: [{k: round(v) for k, v in _box(page, q).items()} for q in others]   # noqa: E731
    before = places()
    loop.click()
    expect(loop).to_have_text("設 B")
    assert places() == before
    x.click()
    expect(loop).to_have_text("循環 A–B")
    expect(x).to_have_count(0)
    loop.click()
    page.locator("#seek").evaluate("e => { e.value = 0.8; e.dispatchEvent(new Event('input')); }")
    loop.click()
    expect(loop).to_have_text("取消 A–B")
    expect(x).to_have_count(0)
    tune = page.locator(".ab-tune .num")
    expect(tune).to_have_text(["0:00.0", "0:00.8"])
    page.click("[data-ab='B-']")
    page.click("[data-ab='A+']")
    expect(tune).to_have_text(["0:00.1", "0:00.7"])
    expect(page.locator("#seek")).to_have_value("0.1")   # 停著時：從新的 A 開始播
    page.click("[data-ab='B-']")
    page.click("[data-ab='B-']")   # A、B 至少隔 0.5 秒
    expect(tune).to_have_text(["0:00.1", "0:00.6"])
    assert places() == before
    loop.click()
    expect(page.locator("#skip-intro")).to_be_visible()
    expect(loop).to_have_text("循環 A–B")


def test_ab_loop_can_be_set_at_the_end_of_the_song(page):
    """播完停在歌尾才按「循環 A–B」：A 往前留 0.5 秒，再按一次設得了 B（原本 A 就在歌尾，B 永遠設不下去）。"""
    expect = _expect()
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.locator("#seek").evaluate("e => { e.value = e.max; e.dispatchEvent(new Event('input')); }")
    page.click("#loop-btn")
    page.click("#loop-btn")
    expect(page.locator("#loop-btn")).to_have_text("取消 A–B")
    expect(page.locator(".ab-tune .num")).to_have_text(["0:00.5", "0:01.0"])


def test_help_floating_button_keeps_focus_without_the_back_link(page):
    """直接從檔案開啟說明頁時沒有「回到程式」：用鍵盤按「最上面」，焦點移到分頁，不掉到頁面上。"""
    page.goto("/static/help.html")
    page.evaluate("document.getElementById('back').hidden = true; scrollTo(0, 900)")
    page.get_by_role("button", name="回到最上面").focus()
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.closest('nav.tabs') !== null")


def test_repeated_clicks_do_not_select_text(page):
    """連點勾選項、按鈕：文字不被反白；一般說明文字照樣可以選取複製。"""
    page.goto("/")
    page.click("#btn-settings")
    page.get_by_role("tab", name="處理品質").click()

    def picked(sel, n):
        page.locator(sel).scroll_into_view_if_needed()   # 只露出一半時，第一下的焦點會讓畫面捲動，後面幾下就點到別的地方
        box = page.locator(sel).bounding_box()
        page.evaluate("getSelection().removeAllRanges()")
        page.mouse.click(box["x"] + 30, box["y"] + box["height"] - 8, click_count=n)
        return page.evaluate("getSelection().toString()").strip()

    for sel in ("label:has(#cfg-autofine)", "label:has(#cfg-lowmem)", "#settings [role=tab][aria-selected=true]"):
        assert [picked(sel, 2), picked(sel, 3)] == ["", ""], sel
    assert picked("#set-pane-process .field:has(#cfg-upgrade) > .hint", 2)


def test_compact_button_shows_for_small_saving_and_asks_twice(page):
    """以前要超過 200 MB 才有按鈕；壓縮不能復原，第一下只變成確認。"""
    expect = _expect()
    page.goto("/")
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    button = page.locator("#storage-compact")
    expect(button).to_have_text("壓縮分軌節省空間")
    expect(page.locator("#cfg-compress")).not_to_be_checked()
    posts = []
    page.route("**/api/storage/compact", lambda r: (posts.append(r.request.post_data_json), r.fulfill(json={"job": "x"})))   # 不真的排進佇列
    button.click()
    expect(button).to_have_text("確定壓縮？無法復原")
    expect(button).to_have_text("壓縮分軌節省空間")   # 3 秒後取消
    button.click()
    page.click("#cfg-close")
    page.click("#btn-settings")
    expect(button).to_have_text("壓縮分軌節省空間")   # 關掉設定也取消
    button.click()
    expect(button).to_have_text("確定壓縮？無法復原")
    assert not posts
    button.click()
    expect(button).to_be_hidden()
    assert posts == [{"reduce_stems": True}]


def test_lyrics_sources_can_be_turned_off(page):
    """網易雲、酷狗預設開著；關掉後存得進去，重開設定還是關的。搜尋區只列出真的會去找的網站。"""
    expect = _expect()
    page.goto("/")

    sites = page.locator("#ls-box h3 .hint")
    expect(sites).to_have_text("LRCLIB、網易雲、酷狗，需連網")

    def shown(netease, kugou):
        page.click("#btn-settings")
        page.click("#set-tab-lyrics")
        expect(page.locator("#cfg-netease")).to_be_checked(checked=netease)
        expect(page.locator("#cfg-kugou")).to_be_checked(checked=kugou)
    try:
        shown(True, True)
        page.uncheck("#cfg-kugou")
        page.click("#cfg-save")
        expect(page.locator("#settings")).to_be_hidden()
        expect(sites).to_have_text("LRCLIB、網易雲，需連網")   # 不用重新整理
        shown(True, False)
        page.uncheck("#cfg-netease")
        page.check("#cfg-kugou")
        page.click("#cfg-save")
        expect(page.locator("#settings")).to_be_hidden()
        shown(False, True)
    finally:   # 伺服器是整個測試檔共用的
        page.request.post("/api/config", data={"lyrics_netease": True, "lyrics_kugou": True})


def test_compact_button_follows_the_library_in_use(page):
    """設定開著時改用另一份歌曲庫：估算要重查，不能拿舊歌曲庫的數字去按不能復原的壓縮。查詢失敗時也不留按鈕。"""
    expect = _expect()
    answers = [{"songs": 7, "bytes": 1e9, "saving": 5e8}, {"songs": 3, "bytes": 1e9, "saving": 0}]
    page.route("**/api/storage", lambda r: r.fulfill(json=answers.pop(0)) if answers else r.fulfill(status=500, json={"error": "x"}))
    page.route("**/api/storage/adopt", lambda r: r.fulfill(json={"library": "D:\\x", "songs": 3}))
    page.goto("/")
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    button = page.locator("#storage-compact")
    expect(button).to_be_visible()
    expect(page.locator("#storage-info")).to_contain_text("7 首")
    page.click("#st-open")
    page.fill("#st-target", "D:\\x")
    page.click("#st-adopt")
    page.click("#st-adopt")
    expect(page.locator("#storage-info")).to_contain_text("3 首")
    expect(button).to_be_hidden()
    answers.append({"songs": 3, "bytes": 1e9, "saving": 5e8})
    page.click("#st-open")
    page.click("#st-close")
    expect(button).to_be_visible()
    page.click("#st-open")
    page.click("#st-close")
    expect(page.locator("#storage-info")).to_have_text("")
    expect(button).to_be_hidden()
    page.errors[:] = [e for e in page.errors if "500" not in e]   # 故意讓查詢失敗


def test_late_answer_for_the_previous_library_is_dropped(page):
    """歌曲庫很大時查詢較慢：改用另一份之後，前一份的答案才到，不能蓋掉新的數字和按鈕。"""
    expect = _expect()
    held = []
    page.route("**/api/storage", lambda r: r.fulfill(json={"songs": 3, "bytes": 1e9, "saving": 0}) if held else held.append(r))
    page.route("**/api/storage/adopt", lambda r: r.fulfill(json={"library": "D:\\x", "songs": 3}))
    page.goto("/")
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    page.click("#st-open")
    page.fill("#st-target", "D:\\x")
    page.click("#st-adopt")
    page.click("#st-adopt")
    expect(page.locator("#storage-info")).to_contain_text("3 首")
    with page.expect_response("**/api/storage") as late:
        held[0].fulfill(json={"songs": 7, "bytes": 1e9, "saving": 5e8})
    late.value.finished()
    page.wait_for_timeout(200)   # 讓畫面有機會處理晚到的答案
    expect(page.locator("#storage-info")).to_contain_text("3 首")
    expect(page.locator("#storage-compact")).to_be_hidden()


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


def test_choosing_models_in_settings(page):
    """設定可以選人聲分離、旋律分析的模型；預設不變，換了模型，用另一個模型分析的歌才標「更新旋律分析」。"""
    expect = _expect()
    algo: dict = {"n": 2, "song": 2, "hqv": {"state": "ready"}}

    def status(route):   # 測試的伺服器沒有顯示卡、不一定有 onnxruntime
        r = route.fetch()
        st = r.json()
        st["pitch_algo"], st["hqv"] = algo["n"], algo["hqv"]
        route.fulfill(response=r, json=st)

    def songs(route):
        r = route.fetch()
        route.fulfill(response=r, json=[dict(s, pitch_algo=algo["song"]) for s in r.json()])
    page.route("**/api/status*", status)
    page.route("**/api/songs", songs)
    page.goto("/")
    expect(page.locator(".song")).to_have_count(len(SONGS))
    marks = page.locator(".song").get_by_text("更新旋律分析")
    expect(marks).to_have_count(0)

    def shown(hqv, pitch):
        page.click("#btn-settings")
        page.click("#set-tab-process")
        expect(page.locator("#cfg-hqv")).to_have_value(hqv)
        expect(page.locator("#cfg-pitch")).to_have_value(pitch)
    try:
        shown("ep317", "auto")
        page.select_option("#cfg-hqv", "anvuew")
        page.select_option("#cfg-pitch", "urktv")
        algo["n"] = 100   # 存好之後伺服器回報的版本
        page.click("#cfg-save")
        expect(page.locator("#settings")).to_be_hidden()
        expect(marks).to_have_count(len(SONGS))
        shown("anvuew", "urktv")
        page.click("#cfg-close")
        algo["song"] = 100   # 用 urktv 分析過，再換回 CREPE
        for algo["n"], n in ((100, 0), (2, len(SONGS))):
            with page.expect_response("**/api/status*"):
                page.reload()
            expect(page.locator(".song")).to_have_count(len(SONGS))
            expect(marks).to_have_count(n)
        algo["hqv"] = None   # 沒有顯示卡、顯示卡記憶體不夠：用不到，不給選
        page.click("#btn-settings")
        expect(page.locator("#cfg-hqv")).to_be_disabled()
        expect(page.locator("#cfg-pitch")).to_be_enabled()
    finally:
        page.request.post("/api/config", data={"hq_vocal_model": "ep317", "pitch_model": "auto"})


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


def test_batch_delete_asks_again_after_the_selection_changes(page):
    """Codex 全面審查：批次刪錄音按了第一次，又改勾選：要重新確認，不能直接刪掉後來勾的。"""
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    takes = {"takes": [{"id": x * 8, "score": 80, "status": "done", "created": 1700000000 + i, "duration": 30, "key": 0, "speed": 1}
                       for i, x in enumerate("abc")]}
    page.route(re.compile(rf"/api/songs/{SID1}$"), lambda r: r.fulfill(json=r.fetch().json() | takes))
    sent = []
    page.route("**/takes/delete", lambda r: (sent.append(r.request.post_data_json["ids"]), r.fulfill(json={"ok": True}))[1])
    page.reload()
    _open_song(page, SID1)
    row, btn = page.locator("#takes .take"), page.locator("#tk-del")
    expect(row).to_have_count(3)
    page.click("#tk-select")
    row.nth(0).click()
    btn.click()
    expect(btn).to_contain_text("確定刪除")
    row.nth(1).click()
    expect(btn).to_have_text("刪除選取的 2 筆", timeout=1500)   # 3 秒後本來就會自己變回去，不能等那麼久
    btn.click()
    page.click("#tk-all")
    expect(btn).to_have_text("刪除選取的 3 筆", timeout=1500)
    assert sent == []
    btn.click()
    btn.click()
    page.wait_for_function("() => document.querySelector('#tk-tools').style.display === 'none'")
    assert [len(x) for x in sent] == [3]


def test_setlist_deletes_the_ticked_songs_even_if_another_window_deleted_some(page):
    """Codex 全面審查：別的視窗剛刪掉第一首，這裡照舊畫面勾第二首：刪的是勾的那首。"""
    expect = _expect()
    page.goto("/")
    page.request.post("/api/setlist/clear")
    try:
        for x in "甲乙丙":
            assert page.request.post("/api/setlist/add", data={"id": x, "title": x}).ok
        page.click("#lib-more-btn")
        page.click("#lib-setlist")
        items = page.locator("#sl-items label")
        expect(items).to_have_count(3)
        page.request.post("/api/setlist/remove", data={"idx": [0]})   # 另一個視窗
        items.nth(1).click()
        page.click("#sl-del")
        page.click("#sl-del")
        expect(items).to_have_count(1)
        expect(items).to_contain_text("丙")
        expect(page.locator("#toast")).to_have_text("已刪除 1 首")
        page.request.post("/api/setlist/remove", data={"idx": [0]})   # 勾的那首已經被另一個視窗刪掉
        items.click()
        page.click("#sl-del")
        page.click("#sl-del")
        expect(items).to_have_count(0)
        expect(page.locator("#toast")).to_have_text("勾的歌已經在別的視窗刪掉了")
    finally:
        page.request.post("/api/setlist/clear")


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
    expect(page.locator("#fl-time")).to_be_visible()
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
    _fake_local_align(page)
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    page.click("#live-toggle" if live else "#adj-btn")
    page.click("#lv-search")
    expect(page.locator("#ls-dlg #ls-q")).to_be_focused()   # 打開就能打字搜尋，不是停在「貼上正確歌詞」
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
    if live:                              # 直播歌單在直播模式只有這裡找得到；旋律區藏起來，沒有東西可以拖
        expect(page.locator("#lyr-edit")).to_have_count(0)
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


def _five_second_song(page, **extra) -> None:
    """第一首換成 5 秒：唱到底會自動停止錄音、不到 2 秒的錄音不會存。"""
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes(2 * 8000 * 5))
    page.route(re.compile(r"/audio(/|$)"), lambda r: r.fulfill(body=wav.getvalue(), content_type="audio/wav"))
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={**r.fetch().json(), "duration": 5.0, **extra}))


def test_result_button_goes_to_that_take(page):
    """「看結果」跳到剛錄的那一筆：別的視窗又錄了一筆時，它不在清單最上面。"""
    import pipeline

    take = {"start": 0, "key": 0, "speed": 1, "duration": 3, "status": "done", "algo": pipeline.TAKE_ALGO}   # 舊版評分的錄音會自動重新評分
    takes = [{**take, "id": "other", "created": 2, "acc": 0.1}, {**take, "id": "mine", "created": 1, "acc": 0.9}]

    _five_second_song(page, takes=takes)
    page.route(f"**/api/songs/{SID1}/takes", lambda r: r.fulfill(json={"id": "mine", "job": "e2erec"}))
    page.route("**/takes/mine", lambda r: r.fulfill(json=takes[1]))
    waiting = [{"status": "scoring", "acc": None}]
    page.route("**/api/jobs/e2erec", lambda r: r.fulfill(json={"id": "e2erec", "step": "排隊中", "progress": 0, "ahead": 1,
                                                             "status": "queued" if waiting else "done"}))
    page.goto("/")
    expect = _expect()
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:05")
    page.evaluate(FAKE_MIC)
    page.click("#rec-quick")
    expect(page.locator("#rec-quick")).to_contain_text("停止")
    page.wait_for_timeout(2500)
    takes[1].update(waiting[0])
    page.click("#rec-quick")
    expect(page.locator("#takes .take").nth(1)).to_contain_text("排隊中，前面還有 1 個工作")   # 還沒輪到評分
    takes[1].update(status="done", acc=0.9)
    waiting.clear()
    page.click("#rec-result")
    expect(page.locator("#rec-result")).to_have_text("看結果 90%")
    expect(page.locator("#takes .take").nth(1)).to_be_focused()


def test_desktop_is_told_even_if_the_page_is_ready_late(page):
    """設定載得慢，桌面版的「準備好了」先到：畫面掛上時還是要告訴它現在沒有東西沒存。"""
    page.add_init_script("window.busy = []; window.pywebview = { api: { set_busy: async w => { window.busy.push(w); } } };")
    held: list = []
    page.route("**/api/ui-prefs", lambda r: held.append(r))
    page.goto("/")
    page.evaluate("dispatchEvent(new Event('pywebviewready'))")
    page.wait_for_timeout(200)
    assert held and page.evaluate("window.busy") == []
    held[0].continue_()
    page.wait_for_function("window.busy.length")
    assert page.evaluate("window.busy") == [""]


def test_unsaved_recording_is_guarded_until_sent_or_dropped(page):
    """錄音還沒存到之前：告訴桌面版（關視窗會問）、擋離開頁面、更新和說明；重傳或說不要了才放行。直播模式也看得到那一列（M6）。"""
    expect = _expect()
    page.add_init_script("window.busy = []; window.pywebview = { api: { set_busy: async w => { window.busy.push(w); } } };")
    _status(page, update={"latest": "9.9.9", "can_install": True, "state": "idle", "progress": 0, "url": "https://example.com"})
    _five_second_song(page)
    sent: list[str] = []
    page.route(f"**/api/songs/{SID1}/takes", lambda r: sent.append(r.request.method) or r.fulfill(status=400, json={"error": f"磁碟滿了 #{len(sent)}"}))
    may_leave = lambda: page.evaluate("dispatchEvent(new Event('beforeunload', { cancelable: true }))")   # noqa: E731
    page.goto("/")
    page.evaluate("dispatchEvent(new Event('pywebviewready'))")
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:05")
    assert may_leave()
    page.evaluate(FAKE_MIC)
    page.click("#rec-quick")
    expect(page.locator("#rec-quick")).to_contain_text("停止")
    assert not may_leave()
    page.click("#update-chip")
    expect(page.locator("#toast")).to_contain_text("正在錄音：存好再更新")
    page.wait_for_timeout(2500)
    page.click("#rec-quick")
    lost = page.locator("#take-lost")
    expect(lost).to_contain_text("有 1 段錄音還沒存到")
    page.click("#take-drop")
    expect(page.locator("#take-drop")).to_contain_text("確定")
    page.click("#take-resend")
    expect(page.locator("#toast")).to_contain_text("磁碟滿了 #2")
    expect(page.locator("#take-drop")).to_have_text("不要了", timeout=1000)   # 又失敗一次：剛才按的不算，要重新問
    assert sent == ["POST", "POST"] and not may_leave()
    page.click("#nav-help")
    expect(page.locator("#toast")).to_contain_text("再看說明")
    page.click("#live-toggle")
    expect(lost).to_be_visible()
    page.click("#take-drop")
    expect(lost).to_be_visible()   # 按第一次只是問
    page.click("#take-drop")
    expect(lost).to_have_count(0)
    assert may_leave()
    busy = page.evaluate("window.busy")
    assert busy[0] == busy[-1] == "" and {"正在錄音", "錄音還在上傳", "有錄音還沒存到"} <= set(busy), busy
    page.errors[:] = [e for e in page.errors if "400" not in e]   # 只拿掉上面故意失敗的


@pytest.mark.parametrize("other", [False, True])
def test_deleting_a_song_drops_its_unsaved_recording(page, other):
    """錄音沒存到就把那首歌刪掉：確認時算進筆數，刪完一起放掉，不會一直擋著說明、更新、換歌曲庫。
    別首也有沒存到的：沒有歌開著、進不了練唱畫面時，還是按得到「不要了」。"""
    expect = _expect()
    _five_second_song(page)
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={}) if r.request.method == "DELETE" else r.fallback())
    page.route(f"**/api/songs/{SID1}/takes", lambda r: r.fulfill(status=400, json={"error": "找不到這首歌"}))
    page.goto("/")
    _open_song(page, SID1)
    expect(page.locator("#time")).to_contain_text("/ 0:05")
    page.evaluate(FAKE_MIC)
    page.click("#rec-quick")
    expect(page.locator("#rec-quick")).to_contain_text("停止")
    page.wait_for_timeout(2500)
    page.click("#rec-quick")
    lost = page.locator("#take-lost")
    expect(lost).to_be_visible()
    if other:
        page.click("#nav-lib")
        _open_song(page, SID2)
        expect(page.locator("#time")).to_contain_text("/ 0:01")
        page.route(f"**/api/songs/{SID2}", lambda r: r.fulfill(json={}) if r.request.method == "DELETE" else r.fallback())
        expect(lost).to_contain_text("有 1 段")
    page.click("#nav-lib")
    row = page.locator(".song", has_text=SONGS[SID2 if other else SID1])
    row.get_by_role("button", name="更多").click()
    row.get_by_role("button", name="刪除", exact=True).click()
    row.get_by_role("button", name="確定刪除？" if other else "確定刪除？含 2 筆錄音", exact=True).click()   # 第一首原本就有一筆
    expect(page.locator("#toast")).to_contain_text("已刪除")
    expect(page.locator("#nav-practice")).to_be_disabled()
    if other:
        page.click("#take-drop")
        page.click("#take-drop")
    expect(lost).to_have_count(0)
    page.click("#nav-help")
    page.wait_for_url("**/help.html")
    page.errors[:] = [e for e in page.errors if "400" not in e]   # 只拿掉上面故意失敗的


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


def _put_lyrics(server: str, sid: str, lrc: str) -> None:
    req = urllib.request.Request(f"{server}/api/songs/{sid}/lyrics", method="PUT",  # noqa: S310  本機伺服器
                                 data=json.dumps({"lrc": lrc}).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req).read()  # noqa: S310


def _get_lyrics(server: str, sid: str) -> str:
    return json.loads(urllib.request.urlopen(f"{server}/api/songs/{sid}/lyrics").read())["lrc"]  # noqa: S310  本機伺服器


@pytest.fixture
def lyrics(server):
    """這個測試用的歌詞；做完放回原本的（伺服器整輪共用）。"""
    old = _get_lyrics(server, SID1)
    yield lambda lrc: _put_lyrics(server, SID1, lrc)
    _put_lyrics(server, SID1, old)


TAP_LRC = "".join(f"[00:00.{i}0]第{i}句\n" for i in range(1, 7))


def _start_tap(page) -> None:
    _long_song(page)   # 只有 1 秒的歌一下就播完：播完後空白鍵不打點
    page.click("#lyr-tab-time")
    page.click("#tap-start")
    page.locator("#p-title").click()   # 焦點離開按鈕：空白鍵才是打點


def test_holding_space_taps_only_one_line(page, lyrics):
    """按住空白鍵不放只算一句，不會連續打掉後面幾句（project-audit-2.4.4.2.md M2）。"""
    lyrics(TAP_LRC)
    _start_tap(page)
    for _ in range(4):
        page.keyboard.down(" ")   # 沒放開又按：瀏覽器標成 repeat
    page.keyboard.up(" ")
    _expect()(page.locator("#tap-next")).to_have_text("第2句")
    page.on("dialog", lambda d: d.accept() if "確定還原" in d.message else d.dismiss())   # 還原：不會有存檔拖到測試結束後才送到
    page.click("#tap-stop")
    _expect()(page.locator("#toast")).to_contain_text("已還原")


@pytest.mark.parametrize("leave", ["live", "song"])
@pytest.mark.parametrize("answers", [[True], [False, True], [False, False]], ids=["keep", "restore", "escape"])
def test_leaving_while_tapping_asks_first(page, server, lyrics, leave, answers):
    """打到一半進直播模式或換歌：先問要保留還是還原；之後按空白鍵不會再改歌詞（M15）。
    還原要再確定一次：Esc 等於「取消」，連按也不會把打好的時間丟掉（L11）。"""
    lyrics(TAP_LRC)
    asked = []
    keep = answers != [False, True]
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if answers[len(asked) - 1] else d.dismiss()))
    _start_tap(page)
    page.keyboard.press(" ")
    if leave == "live":
        page.click("#live-toggle")
    else:
        page.click("#nav-lib")
        _open_song(page, SID2)
    _expect()(page.locator("#tapbox")).to_be_hidden()
    assert len(asked) == len(answers) and "已經打了 1／6 句" in asked[0]
    if leave == "live":
        page.evaluate("document.activeElement.blur()")
        before = page.locator("#lrc").input_value()
        assert (before == TAP_LRC) != keep
        page.keyboard.press(" ")
        assert page.locator("#lrc").input_value() == before
        page.click("#live-toggle")
    page.wait_for_timeout(300)
    assert (_get_lyrics(server, SID1) == TAP_LRC) != keep


@pytest.mark.parametrize("button, path", [("#st-go", "move"), ("#st-adopt", "adopt")])
def test_storage_change_while_tapping_saves_first(page, server, lyrics, button, path):
    """打到一半按搬移、改用別的歌曲庫：先問，選保留的先存好才送出（搬移中不能存歌詞）。"""
    lyrics(TAP_LRC)
    asked, saved = [], []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
    page.route(f"**/api/storage/{path}", lambda r: (saved.append(_get_lyrics(server, SID1)), r.fulfill(json={"library": "D:\\x", "songs": 3})))
    _start_tap(page)
    page.keyboard.press(" ")
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    page.click("#st-open")
    page.fill("#st-target", "D:\\x")
    page.click(button)
    page.click(button)
    _expect()(page.locator("#storage-dlg")).to_be_hidden()
    assert len(asked) == 1 and "已經打了 1／6 句" in asked[0]
    assert len(saved) == 1 and saved[0] != TAP_LRC


def _status(page, **extra) -> None:
    """在 /api/status 的回應裡加上這些欄位。"""
    page.route("**/api/status*", lambda r: r.fulfill(json={**r.fetch().json(), **extra}))


def test_fine_tune_canvas_has_colors_with_the_melody_hidden(page):
    """關掉旋律後重開，逐字微調的畫布照樣有顏色：顏色原本只有主畫面的旋律會讀（M3）。"""
    page.goto("/")
    page.evaluate("localStorage.setItem('showMel', 'false')")
    page.reload()
    _open_song(page, SID1)
    _expect()(page.locator("#mel-toggle")).to_have_text("隱藏")
    page.click("#adj-btn")
    page.click("#ft-open")
    canvas = page.locator("#ft canvas").first
    _expect()(canvas).to_be_visible()
    page.wait_for_timeout(300)
    colored = canvas.evaluate("""c => { const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data; let n = 0;
        for (let i = 0; i < d.length; i += 4) if (d[i + 3] && (d[i] || d[i + 1] || d[i + 2])) n++; return n; }""")
    assert colored > 100


def test_lead_private_can_be_turned_off_outside_live_mode(page):
    """「原唱只給我聽」離開直播模式後還在作用：一般練唱畫面看得到、關得掉（M14）。"""
    expect = _expect()
    page.goto("/")
    page.evaluate("localStorage.setItem('leadPrivate', 'true')")
    page.reload()
    _open_song(page, SID1)
    page.click("#lead-private-off")
    expect(page.locator("#lead-private-off")).to_have_count(0)
    assert page.evaluate("localStorage.getItem('leadPrivate')") == "false"


def test_queue_button_shows_the_real_count(page):
    """排隊超過 30 首時伺服器只送前 30 首：標題和展開按鈕寫總數（M17）。"""
    jobs = [{"id": f"q{i}", "kind": "process", "status": "queued", "song": SID1, "progress": 0, "step": "", "order": i} for i in range(30)]
    _status(page, jobs=jobs, queued_total=45)
    page.goto("/")
    _expect()(page.locator("#jobs-toggle")).to_contain_text("45 首")
    _expect()(page.locator("#jobs-sum")).to_contain_text("排隊 45 首")


@pytest.mark.parametrize(("vram", "want"), [(17179869184, "AMD"), (8589934592, "不到 10 GB")])
def test_parallel_note_says_the_real_reason(page, vram, want):
    """AMD 顯示卡記憶體夠也不同時分離：不能寫成「16 GB，不到 10 GB」（M16）。"""
    _status(page, vram=vram, parallel_ok=False)
    page.goto("/")
    page.click("#btn-settings")
    note = page.locator("#cfg-parallel-note")
    _expect()(note).to_contain_text(want)
    assert not ("16 GB" in note.text_content() and "不到 10 GB" in note.text_content())


def test_clear_key_needs_two_clicks(page):
    """「清除金鑰」按一次只改文字，再按一次才清（L12）。"""
    sent = []
    page.route("**/api/config", lambda r: r.fallback() if r.request.method == "GET" else (sent.append(r.request.post_data_json), r.fulfill(json={"ok": True})))
    page.goto("/")
    page.click("#btn-settings")
    page.get_by_role("tab", name="Claude").click()
    page.click("#cfg-clear-key")
    _expect()(page.locator("#cfg-clear-key")).to_contain_text("確定")
    assert not sent
    with page.expect_response(lambda r: r.request.method != "GET" and r.url.endswith("/api/config")):
        page.click("#cfg-clear-key")
    _expect()(page.locator("#cfg-clear-key")).to_have_count(0)   # 存好就關掉設定
    assert [b.get("clear_key") for b in sent] == [True]
    # 品質一律自動：舊設定的 high／standard 存檔時改回 auto。標準品質的模型名稱畫面上沒有，不送，伺服器保留原本的
    assert sent[0]["vocal_quality"] == sent[0]["karaoke_quality"] == "auto" and not {"separation_model", "karaoke_model"} & set(sent[0])


def test_arrow_keys_with_a_modifier_do_not_seek(page):
    """Alt+→、Ctrl+→ 不是「往後 3 秒」（L29）。"""
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.locator("#p-title").click()
    at = page.locator("#seek").input_value
    before = at()
    for k in ("Control+ArrowRight", "Alt+ArrowRight"):
        page.keyboard.press(k)
    page.wait_for_timeout(200)
    assert at() == before
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(200)
    assert at() != before


def test_offline_message_is_in_chinese(page):
    """伺服器沒有回應時，提示不是瀏覽器的英文 Failed to fetch（L10）。"""
    page.goto("/")
    page.wait_for_timeout(300)
    page.route("**/api/songs", lambda r: r.abort())
    page.click("#nav-lib")
    _expect()(page.locator("#toast")).to_contain_text("連不上練唱台")
    page.errors[:] = [e for e in page.errors if "ERR_FAILED" not in e]   # 只拿掉上面故意斷線的


def test_song_language_can_be_set_in_the_lyrics_panel(page, lyrics):
    """「這首的辨識語言」「重新辨識歌詞」（上游 2.4.5 拿掉，fork 保留）：指定成中文就不標日文讀音，重開還在；沒存到要退回原本的選項。"""
    lyrics("[00:00.00]夜に駆ける")
    token = {"p": [["夜", "よる"], ["に", ""], ["駆", "か"], ["ける", ""]]}
    page.route("**/api/furigana", lambda r: r.fulfill(json={"state": {"state": "ready"}, "ruby": {"夜に駆ける": [token]}}))
    expect = _expect()
    page.goto("/")
    _open_song(page, SID1)
    lang, kanji = page.locator("#lyr-lang"), page.locator("#lyr-now .base ruby[data-b]")
    page.click("#lyr-tab-get")
    try:
        expect(kanji).to_have_count(2)
        lang.select_option("zh")
        expect(kanji).to_have_count(0)
        page.reload()
        _open_song(page, SID1)
        expect(lang).to_have_value("zh")
        expect(kanji).to_have_count(0)
        lang.select_option("ja")
        expect(kanji).to_have_count(2)
        sent = []                         # 改完語言可以只重新辨識歌詞，不連人聲一起重新分離
        page.route(f"**/api/songs/{SID1}/process", lambda r: (sent.append(r.request.post_data_json), r.fulfill(json={"job": "x"})))
        page.click("#lyr-redo")
        expect(page.locator("#toast")).to_contain_text("已加入處理佇列")
        assert sent == [{"steps": ["lyrics"]}]
        page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(status=400, json={"error": "存不進去"}) if r.request.method == "PATCH" else r.fallback())
        lang.select_option("zh")
        expect(page.locator("#toast")).to_contain_text("存不進去")
        expect(lang).to_have_value("ja")
        expect(kanji).to_have_count(2)
        page.unroute(f"**/api/songs/{SID1}")
        page.errors[:] = [e for e in page.errors if "400" not in e]   # 只拿掉上面故意失敗的
    finally:
        page.request.patch(f"/api/songs/{SID1}", data={"lyrics_language": None})


@pytest.mark.parametrize("save", [False, True])
def test_reading_can_be_edited_with_the_keyboard(page, lyrics, save):
    """日文讀音用鍵盤也能改：Tab 到目前這句的漢字、按 Enter；取消或存好之後焦點回到那個字（L15）。"""
    lyrics("[00:00.00]夜に駆ける")
    token = {"p": [["夜", "よる"], ["に", ""], ["駆", "か"], ["ける", ""]]}
    page.route("**/api/furigana", lambda r: r.fulfill(json={"state": {"state": "ready"}, "ruby": {"夜に駆ける": [token]}}))
    page.goto("/")
    _open_song(page, SID1)
    kanji = page.locator("#lyr-now .base ruby[data-b]").first
    _expect()(kanji).to_have_attribute("role", "button")
    kanji.focus()
    page.keyboard.press("Tab")
    _expect()(page.locator("#lyr-now .base ruby[data-b]").nth(1)).to_be_focused()
    page.keyboard.press("Shift+Tab")
    _expect()(kanji).to_be_focused()
    page.keyboard.press("Enter")
    box = page.locator(".kana-pop input.kana-edit")
    _expect()(box).to_be_focused()
    if save:
        box.fill("ヤ")
        page.keyboard.press("Enter")
        _expect()(kanji.locator("rt")).to_have_text("や")   # 那一行重畫過
        page.wait_for_timeout(150)
    else:
        page.keyboard.press("Escape")
    _expect()(kanji).to_be_focused()


def test_holding_enter_on_a_reading_opens_it_once(page, lyrics):
    """在漢字上按住 Enter：小視窗只開一次，不會一直開關、把讀音存起來。"""
    lyrics("[00:00.00]夜に駆ける")
    token = {"p": [["夜", "よる"], ["に", ""], ["駆", "か"], ["ける", ""]]}
    page.route("**/api/furigana", lambda r: r.fulfill(json={"state": {"state": "ready"}, "ruby": {"夜に駆ける": [token]}}))
    page.goto("/")
    _open_song(page, SID1)
    kanji = page.locator("#lyr-now .base ruby[data-b]").first
    _expect()(kanji).to_have_attribute("role", "button")
    kanji.focus()
    for _ in range(5):   # 第二次起是按住不放的重複
        page.keyboard.down("Enter")
        _expect()(page.locator(".kana-pop input.kana-edit")).to_be_focused(timeout=1000)
    page.keyboard.up("Enter")


def test_enter_opens_a_reading_after_a_cancelled_click(page, lyrics):
    """在漢字上按下滑鼠、拖開才放開：焦點留在那個字，按 Enter 照樣打開（只有空白鍵要留給播放）。"""
    lyrics("[00:00.00]夜に駆ける")
    token = {"p": [["夜", "よる"], ["に", ""], ["駆", "か"], ["ける", ""]]}
    page.route("**/api/furigana", lambda r: r.fulfill(json={"state": {"state": "ready"}, "ruby": {"夜に駆ける": [token]}}))
    page.goto("/")
    _open_song(page, SID1)
    kanji = page.locator("#lyr-now .base ruby[data-b]").first
    _expect()(kanji).to_have_attribute("role", "button")
    kanji.hover()
    page.mouse.down()
    _expect()(kanji).to_be_focused()
    page.locator("#play").hover()
    page.mouse.up()
    box = page.locator(".kana-pop input.kana-edit")
    for k in ("Control+Enter", "Alt+Enter"):   # 和一般按鈕一樣：加了修飾鍵的不算
        page.keyboard.press(k)
        _expect()(box).to_have_count(0)
    page.keyboard.press("Enter")
    _expect()(box).to_be_focused()


def test_alt_arrow_on_the_progress_bar_is_left_to_the_browser(page):
    """焦點在進度條時按 Alt+←：不跳 3 秒，也不擋瀏覽器的上一頁（L29）。"""
    page.goto("/")
    _open_song(page, SID1)
    page.evaluate("addEventListener('keydown', e => { window.eaten = e.defaultPrevented; e.preventDefault(); })")
    page.focus("#seek")
    page.keyboard.press("Alt+ArrowLeft")
    assert page.evaluate("window.eaten") is False
    page.keyboard.press("ArrowRight")
    assert page.evaluate("window.eaten") is True


def test_cannot_record_right_after_clicking_update(page):
    """按了更新、伺服器還沒回應時按錄音：安裝檔會直接結束程式，不能開始錄（M6）。"""
    _status(page, update={"latest": "9.9.9", "can_install": True, "state": "idle", "progress": 0, "url": "https://example.com"})
    held: list = []
    page.route("**/api/update/install", lambda r: held.append(r))   # 先扣住，最後才回
    page.goto("/")
    _open_song(page, SID1)
    page.click("#update-chip")
    page.click("#update-chip")
    _expect()(page.locator("#update-chip")).to_contain_text("下載更新")
    page.click("#rec")
    _expect()(page.locator("#toast")).to_contain_text("更新完再錄音")
    held[0].fulfill(json={"ok": True})   # 不回的話，測試結束解除攔截時會真的送到伺服器，回 400


def test_failed_lyrics_save_is_sent_again_when_changing_song(page, server, lyrics):
    """歌詞存檔失敗：換歌時再送一次；還是失敗的話，重新開這首看到的是自己改的，不是伺服器上的舊內容（M1）。"""
    expect, mine = _expect(), "[00:00.30]自己改的"
    lyrics("[00:00.20]原本的")
    fails: list[str] = []

    def fail(r) -> None:
        if r.request.method != "PUT":
            return r.fallback()
        fails.append(r.request.url)
        return r.fulfill(status=500, json={"error": "請求失敗（500）"})
    page.route("**/api/songs/*/lyrics", fail)
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    page.locator("#lrc-view").fill(mine)
    expect(page.locator("#toast")).to_contain_text("請求失敗（500）")
    for sid in (SID2, SID1):   # 換歌、再換回來都還是存不進去
        page.click("#nav-lib")
        _open_song(page, sid)
    expect(page.locator("#lrc-view")).to_have_value(mine)
    assert len(fails) >= 3 and _get_lyrics(server, SID1) == "[00:00.20]原本的"
    page.unroute("**/api/songs/*/lyrics", fail)
    page.click("#nav-lib")
    _open_song(page, SID2)
    assert _get_lyrics(server, SID1) == mine
    page.errors[:] = [e for e in page.errors if not (e.startswith("console: ") and "status of 500" in e)]   # 只拿掉上面故意回的 500


def test_unsaved_lyrics_are_guarded_until_saved(page, lyrics):
    """改了歌詞還沒存好（等著存、存檔失敗）：告訴桌面版（關視窗會問）、擋離開頁面；存到了才放行。"""
    expect, fail = _expect(), lambda r: r.fulfill(status=500, json={"error": "磁碟滿了"}) if r.request.method == "PUT" else r.fallback()
    lyrics("[00:00.20]原本的")
    page.add_init_script("window.busy = []; window.pywebview = { api: { set_busy: async w => { window.busy.push(w); } } };")
    may_leave = lambda: page.evaluate("dispatchEvent(new Event('beforeunload', { cancelable: true }))")   # noqa: E731
    page.route("**/api/songs/*/lyrics", fail)
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    assert may_leave()
    page.locator("#lrc-view").fill("[00:00.30]自己改的")
    assert not may_leave()
    expect(page.locator("#toast")).to_contain_text("磁碟滿了")
    assert not may_leave() and page.evaluate("window.busy").pop() == "歌詞還沒存好"
    page.unroute("**/api/songs/*/lyrics", fail)
    page.locator("#lrc-view").fill("[00:00.40]再改一次")
    expect(page.locator("#toast")).to_contain_text("歌詞已儲存")
    assert may_leave() and page.evaluate("window.busy").pop() == ""
    page.errors[:] = [e for e in page.errors if "status of 500" not in e]   # 只拿掉上面故意回的


@pytest.mark.parametrize("keep", [True, False], ids=["mine", "theirs"])
def test_saving_asks_when_another_window_saved_first(page, server, lyrics, keep):
    """兩個視窗開著同一首，另一個先存了：這個視窗用舊內容改一句再存，要先問，不能直接蓋掉。"""
    lyrics("[00:00.20]原本的")
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if keep else d.dismiss()))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    lyrics("[00:00.30]別的視窗改的")
    with page.expect_event("dialog"):
        page.locator("#lrc-view").fill("[00:00.40]這個視窗改的")
    want = "[00:00.40]這個視窗改的" if keep else "[00:00.30]別的視窗改的"
    _expect()(page.locator("#lrc-view")).to_have_value(want)
    page.wait_for_function("dispatchEvent(new Event('beforeunload', { cancelable: true }))")   # 存好了
    assert _get_lyrics(server, SID1) == want and len(asked) == 1 and "別的視窗" in asked[0]
    page.errors[:] = [e for e in page.errors if "status of 409" not in e]   # 衝突時伺服器回的


@pytest.mark.parametrize("live", [False, True], ids=["practice", "live"])
def test_alignment_held_back_by_an_edit_can_be_used_later(page, lyrics, live):
    """對齊期間歌詞改過：留著改過的，說明原因，旁邊有「改用對齊結果」（直播模式的對話框裡也有）；換上後按鈕收掉，還能復原。"""
    expect, kept, aligned = _expect(), [True], "[00:00.50]對齊的"
    lyrics("[00:00.20]原本的")
    page.route("**/align/local", lambda r: r.fulfill(json={"job": "e2ealign"}))
    page.route("**/api/jobs/e2ealign", lambda r: r.fulfill(json={"id": "e2ealign", "status": "done", "step": "沒有換上", "progress": 1, "skipped": True}))
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "aligned": True}) if kept and r.request.method == "GET" else r.fallback())

    def use(r):
        assert r.request.post_data_json == {"which": "aligned", "expect": "[00:00.20]原本的"}
        kept.clear()
        r.fulfill(json={"lrc": aligned, "source": "aligned"})
    page.route("**/lyrics/use", use)
    page.goto("/")
    _open_song(page, SID1)
    page.click("#live-toggle" if live else "#adj-btn")
    page.click("#lv-search")
    box = page.locator("#ls-dlg")
    box.locator("#align-local").click()
    expect(box.locator("#align-state")).to_contain_text("沒有換上")
    expect(page.locator("#lrc")).to_have_value("[00:00.20]原本的")
    box.locator("#use-aligned").click()
    expect(page.locator("#lrc")).to_have_value(aligned)
    expect(page.locator("#use-aligned")).to_have_count(0)
    page.click("#lsd-close")
    if live:
        page.click("#live-toggle")
    page.locator("#lrc-undo").click()
    expect(page.locator("#lrc")).to_have_value("[00:00.20]原本的")
    page.errors[:] = [e for e in page.errors if "status of 409" not in e]   # 上面的「換上」是假的，伺服器還是原本的


def test_paid_alignment_saved_nowhere_can_be_copied(page, lyrics):
    """付過費的對齊結果，歌曲庫和下載資料夾都寫不進去：留在畫面上，換了歌也還能複製；複製之前不能更新、不能開說明頁。"""
    expect, aligned = _expect(), "[00:00.50]對齊的"
    lyrics("[00:00.20]原本的")
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', { value: { writeText: async t => { window.copied = t; } } })")   # 不動到真的剪貼簿
    page.route("**/claude/align", lambda r: r.fulfill(json={"lrc": aligned, "saved": False, "why": "歌詞檔正被別的程式使用", "path": "", "usage": None}))
    _status(page, update={"latest": "9.9.9", "can_install": True, "state": "idle", "progress": 0, "url": "https://example.com"})
    installs: list[str] = []
    page.route("**/api/update/install", lambda r: installs.append(r.request.method) or r.fulfill(json={}))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-get")
    page.click("#align")
    expect(page.locator("#align-state")).to_contain_text("「複製對齊結果」")
    page.click("#nav-lib")
    _open_song(page, SID2)
    for sel, what in (("#update-chip", "再更新"), ("#nav-help", "再看說明")):
        page.click(sel)
        expect(page.locator("#toast")).to_contain_text(f"按「複製對齊結果」，{what}")
    expect(page.locator("#update-chip")).not_to_contain_text("確定更新")
    assert not installs and "/static/help" not in page.url
    page.click("#copy-lost")
    expect(page.locator("#toast")).to_contain_text("已複製")
    expect(page.locator("#copy-lost")).to_have_count(0)
    assert page.evaluate("window.copied") == aligned
    page.click("#update-chip")   # 複製走了：照常問要不要更新
    expect(page.locator("#update-chip")).to_contain_text("確定更新")


def test_unsaved_coach_text_can_be_copied(page):
    """付過費的練習建議沒能存進錄音：換到別首歌也還留著；複製之前不能更新、不能換到說明頁。"""
    expect = _expect()
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', { value: { writeText: async t => { window.copied = t; } } })")   # 不動到真的剪貼簿
    page.route("**/claude/coach", lambda r: r.fulfill(json={"text": "多練高音", "saved": False, "usage": None}))
    _status(page, update={"latest": "9.9.9", "can_install": True, "state": "idle", "progress": 0, "url": "https://example.com"})
    page.goto("/")
    _open_song(page, SID1)
    page.locator("#takes .take").first.click()
    page.click("#coach")
    expect(page.locator("#toast")).to_contain_text("「複製練習建議」")
    page.click("#nav-lib")
    _open_song(page, SID2)
    for sel, what in (("#update-chip", "再更新"), ("#nav-help", "再看說明")):
        page.click(sel)
        expect(page.locator("#toast")).to_contain_text(f"「複製練習建議」，{what}")
    expect(page.locator("#update-chip")).not_to_contain_text("確定更新")
    assert "/static/help" not in page.url
    page.click("#copy-coach")
    expect(page.locator("#coach-lost")).to_have_count(0)
    assert page.evaluate("window.copied") == f"〈{SONGS[SID1]}〉\n多練高音"
    page.click("#update-chip")
    expect(page.locator("#update-chip")).to_contain_text("確定更新")


def test_no_update_or_help_while_claude_is_answering(page, lyrics):
    """Claude 還在對齊（付過費）：不能更新、不能換到說明頁；回來之後就可以。"""
    expect, held = _expect(), []
    lyrics("[00:00.20]原本的")
    page.route("**/claude/align", lambda r: held.append(r))
    _status(page, update={"latest": "9.9.9", "can_install": True, "state": "idle", "progress": 0, "url": "https://example.com"})
    installs: list[str] = []
    page.route("**/api/update/install", lambda r: installs.append(r.request.method) or r.fulfill(json={}))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-get")
    page.click("#align")
    expect(page.locator("#align-state")).to_contain_text("逐字比對中")
    for sel, what in (("#update-chip", "好了再更新"), ("#nav-help", "好了再看說明")):
        page.click(sel)
        expect(page.locator("#toast")).to_contain_text(what)
    expect(page.locator("#update-chip")).not_to_contain_text("確定更新")
    assert not installs and "/static/help" not in page.url and len(held) == 1
    held[0].fulfill(json={"lrc": "[00:00.50]對齊的", "saved": True, "usage": None})
    expect(page.locator("#align-state")).to_contain_text("對齊完成")
    page.click("#update-chip")
    expect(page.locator("#update-chip")).to_contain_text("確定更新")


@pytest.mark.parametrize("swap", [True, False], ids=["swap", "keep"])
def test_replacing_lyrics_asks_when_another_window_saved(page, server, lyrics, swap):
    """這個視窗沒有改、別的視窗存過：匯入歌詞檔前要先問，不能直接蓋掉（外部審查第三輪）。"""
    expect, box, asked = _expect(), page.locator("#lrc-view"), []
    lyrics("[00:00.20]原本的")
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if swap else d.dismiss()))
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    lyrics("[00:00.30]別的視窗改的")
    with page.expect_event("dialog"):
        page.set_input_files("#lrc-file", IMPORTED)
    want = "匯入的" if swap else "別的視窗改的"
    expect(box).to_have_value(re.compile(want))
    assert want in _get_lyrics(server, SID1) and len(asked) == 1 and "別的視窗" in asked[0]
    page.errors[:] = [e for e in page.errors if "status of 409" not in e]   # 衝突時伺服器回的


IMPORTED = {"name": "a.lrc", "mimeType": "text/plain", "buffer": "[00:00.90]匯入的".encode()}


def test_keeping_another_windows_lyrics_cancels_the_import(page, server, lyrics):
    """改了還沒存就匯入歌詞檔，這時才發現別的視窗改過、選留著那一份：不能接著匯入蓋掉它；再匯入一次才換（外部審查）。"""
    expect, box = _expect(), page.locator("#lrc-view")
    lyrics("[00:00.20]原本的")
    page.on("dialog", lambda d: d.dismiss())
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    lyrics("[00:00.30]別的視窗改的")
    box.fill("[00:00.40]這個視窗改的")
    page.set_input_files("#lrc-file", IMPORTED)
    expect(page.locator("#toast")).to_contain_text("再按一次")
    expect(box).to_have_value("[00:00.30]別的視窗改的")
    assert _get_lyrics(server, SID1) == "[00:00.30]別的視窗改的"
    page.set_input_files("#lrc-file", [])
    page.set_input_files("#lrc-file", IMPORTED)
    expect(box).to_have_value(re.compile("匯入的"))
    page.errors[:] = [e for e in page.errors if "status of 409" not in e]   # 衝突時伺服器回的


@pytest.mark.parametrize("swap", [True, False], ids=["swap", "keep"])
def test_edits_made_while_lyrics_are_being_replaced_are_asked_about(page, server, lyrics, swap):
    """匯入送出後、伺服器回應前又改了歌詞：先問，不會無聲消失；畫面和伺服器最後一致（外部審查）。"""
    expect, box, held, puts, asked = _expect(), page.locator("#lrc-view"), [], [], []
    lyrics("[00:00.20]原本的")
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if swap else d.dismiss()))
    page.on("request", lambda r: r.method == "PUT" and puts.append(r.url))
    page.route("**/lyrics/import", lambda r: held.append(r.fetch()) or held.append(r))   # 伺服器已經換了，回應還沒到
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    with page.expect_request("**/lyrics/import"):
        page.set_input_files("#lrc-file", IMPORTED)
    box.fill("[00:00.50]等的時候改的")
    page.wait_for_timeout(2300)   # 自動儲存的時間到了
    assert len(held) == 2 and puts == [] and asked == []
    held[1].fulfill(response=held[0])
    want = "匯入的" if swap else "等的時候改的"
    expect(box).to_have_value(re.compile(want))
    page.wait_for_function("dispatchEvent(new Event('beforeunload', { cancelable: true }))")   # 都存好了
    assert want in _get_lyrics(server, SID1) and len(asked) == 1 and "別的視窗" not in asked[0]
    if swap:
        page.click("#adj-btn")
        page.click("#lv-undo")   # 換掉的還拿得回來
        expect(box).to_have_value("[00:00.50]等的時候改的")


@pytest.mark.parametrize("keys", [("End", "x", "Backspace"), ("Home", *["ArrowRight"] * 6, "Backspace", "Backspace", "0", "1")])
def test_word_times_survive_a_typo_that_is_corrected(page, lyrics, keys):
    """沒顯示逐字時間時，打錯字或改時間改到一半、再改回來：逐字時間還在（M13）。"""
    lrc = "[00:01.00]<00:01.00>你<00:01.20>好<00:01.40>"
    lyrics(lrc)
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    box = page.locator("#lrc-view")
    box.click()
    for k in keys:
        page.keyboard.press(k)
    _expect()(box).to_have_value("[00:01.00]你好")
    assert page.locator("#lrc").input_value() == lrc


def test_pasted_word_times_survive_switching_the_view(page, lyrics):
    """沒顯示逐字時間時貼上含逐字時間的歌詞，切換顯示再切回來、接著打字：逐字時間還在（Codex 審查）。"""
    lrc = "[00:01.00]<00:01.00>你<00:01.20>好<00:01.40>"
    lyrics("")
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-text")
    box = page.locator("#lrc-view")
    box.fill(lrc)
    page.click("#lrc-raw")
    page.click("#lrc-raw")
    _expect()(box).to_have_value("[00:01.00]你好")
    box.press("Control+End")
    page.keyboard.type("\n二")
    assert page.locator("#lrc").input_value() == lrc + "\n二"


@pytest.mark.parametrize("button", ["#fl-now", "#from-cur", "#from-next"])
def test_holding_enter_on_an_align_button_counts_once(page, lyrics, button):
    """按住 Enter 不放，「對準目前位置」這類按鈕只對準一次，不會一直往後改（Codex 審查）。"""
    lyrics(TAP_LRC)
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#lyr-tab-time")
    page.evaluate("""() => { window.clicks = 0; document.querySelector(".lyr-panel").addEventListener("click", () => window.clicks++, true); }""")
    page.locator(button).focus()
    for _ in range(4):
        page.keyboard.down("Enter")   # 沒放開又按：瀏覽器標成 repeat
    page.keyboard.up("Enter")
    assert page.evaluate("window.clicks") == 1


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


def _space_loops_then_pauses(page) -> None:
    """逐字微調視窗：Space 開始播放；「循環三句」開著，播到歌曲結尾（這首只有 1 秒）會跳回去接著播；再按一次 Space 才停。"""
    page.keyboard.press("Space")
    page.wait_for_function("document.getElementById('play').textContent === '暫停'")
    page.wait_for_timeout(1500)
    _expect()(page.locator("#ft-play")).to_have_text("❚❚ 暫停")
    page.keyboard.press("Space")
    _expect()(page.locator("#ft-play")).to_have_text("▶ 播放這三句")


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


def _many_songs(page, n: int) -> None:
    def songs(r) -> None:
        base = r.fetch().json()[0]
        r.fulfill(json=[{**base, "id": f"x{i}", "title": f"第{i:02d}首", "artist": "A" if i < 25 else "B", "notes": []} for i in range(n)])

    page.route("**/api/songs", songs)


def test_stored_old_note_wording_is_shown_with_the_new_names(page):
    """舊版存進歌曲資料的說明：畫面上換成現在的名稱，關掉時照樣送原文（後端用原文比對）。"""
    old = ["可以按「用最高品質人聲分離重新辨識」，或可以開「合唱模式」", "多人輪流唱的歌可以選「合唱歌分離」",
           "沒有偵測到顯示卡，這首用標準模式分離（高品質模式需要 NVIDIA 顯示卡）"]
    sent = []
    page.route("**/api/songs", lambda r: r.fulfill(json=[{**r.fetch().json()[0], "notes": old}]))
    page.route("**/notes/dismiss", lambda r: (sent.append(r.request.post_data_json), r.fulfill(json={"ok": True})))
    page.goto("/")
    notes = page.locator(".song .note > span")
    _expect()(notes).to_have_text(["可以按「重新分離… → 高品質分離」，或可以選「合唱模式」", "多人輪流唱的歌可以選「合唱模式」",
                                   "沒有偵測到顯示卡，這首用標準模式分離（高品質人聲分離模型需要 NVIDIA 顯示卡）"])
    page.locator(".song .note-x").last.click()
    _expect()(notes).to_have_count(2)
    assert sent == [{"texts": [old[2]]}]


def test_library_is_a_table_with_pages(page):
    """歌多時一直往下捲找不到歌：改成表格，一頁 20 首，可以換頁、改每頁筆數（會記住）；全選照樣是全部的歌。"""
    expect = _expect()
    _many_songs(page, 45)
    page.goto("/")
    rows, pagers = page.locator(".song"), page.locator(".lib-pager")
    expect(pagers).to_have_count(2)   # 清單上面、下面各一組
    pager, foot = pagers.first, pagers.last
    prev, nxt = (foot.get_by_role("button", name=n) for n in ("上一頁", "下一頁"))
    expect(rows).to_have_count(20)
    expect(pager).to_contain_text("1–20／45")
    expect(prev).to_be_disabled()
    assert page.locator(".song-table").evaluate("t => new Set([...t.querySelectorAll('.song')].map(e => e.querySelector('.c-len').getBoundingClientRect().left)).size") == 1   # 欄位對齊
    nxt.click()
    expect(pager).to_contain_text("21–40／45")
    expect(foot).to_contain_text("21–40／45")
    top = page.evaluate("document.querySelector('.lib-pager').getBoundingClientRect().top - document.querySelector('header.bar').getBoundingClientRect().bottom")
    assert 0 <= top < 40, top   # 換頁後回到清單開頭，上面那組不被導覽列蓋住
    y = page.evaluate("scrollY")
    pager.get_by_role("button", name="上一頁").click()
    expect(foot).to_contain_text("1–20／45")
    pager.get_by_role("button", name="下一頁").click()
    expect(foot).to_contain_text("21–40／45")
    assert page.evaluate("scrollY") == y   # 按上面那組時畫面不動，可以連續按
    nxt.press("Enter")
    expect(rows).to_have_count(5)
    expect(nxt).to_be_disabled()
    expect(prev).to_be_focused()   # 到底了、按鈕停用：焦點移到另一顆，不掉到頁面上
    prev.press("Enter")
    prev.press("Enter")
    expect(prev).to_be_disabled()
    expect(nxt).to_be_focused()
    assert page.evaluate("scrollY") <= y   # 移焦點時不會又捲到清單下面
    nxt.click()
    nxt.click()
    expect(rows).to_have_count(5)
    page.click("#lib-pick")
    page.get_by_label("全選 45 首").check()
    expect(page.locator("#pick-bar")).to_contain_text("已選 45 首")
    page.select_option("#lib-sort", "artist")   # 換排序回第一頁
    expect(pager).to_contain_text("1–20／45")
    nxt.click()
    expect(page.locator(".artist-head")).to_have_text(["A", "B"])   # A 切在兩頁中間，第二頁開頭再放一次
    foot.get_by_label("每頁筆數").select_option("50")
    expect(pager.get_by_label("每頁筆數")).to_have_value("50")
    expect(rows).to_have_count(45)
    page.reload()
    expect(rows).to_have_count(45)


@pytest.mark.parametrize("path", ["/", "/static/help.html"])
def test_floating_button_returns_to_the_top(page, path):
    """清單、說明頁很長，捲到中間或最下面要回到最上面得滾很久。"""
    expect = _expect()
    page.set_viewport_size({"width": 835, "height": 700})
    _many_songs(page, 45)
    page.goto(path)
    page.locator(".song, h2").first.wait_for()
    top = page.get_by_role("button", name="回到最上面")
    expect(top).to_have_count(0)   # 還在上面時不出現
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    expect(top).to_be_visible()
    if path == "/":   # 捲到底時不蓋住分頁和最後一首歌的按鈕
        a, others = top.bounding_box(), [page.locator(s).last.bounding_box() for s in (".lib-pager select", ".song .acts")]
        assert all(o["y"] + o["height"] <= a["y"] or o["x"] + o["width"] <= a["x"] for o in others), (a, others)
    top.click()
    page.wait_for_function("scrollY === 0")
    expect(top).to_have_count(0)
    page.evaluate("scrollTo(0, 900)")
    top.focus()
    page.keyboard.press("Enter")   # 用鍵盤按：按鈕消失後焦點不能掉到頁面上
    page.wait_for_function("scrollY === 0")
    assert page.evaluate("document.activeElement.closest('header.bar, .top') !== null")
    page.evaluate("scrollTo(0, 900)")
    top.focus()
    page.keyboard.press("Home")   # 焦點停在按鈕上、自己捲回去也一樣
    page.wait_for_function("scrollY === 0")
    expect(top).to_have_count(0)
    assert page.evaluate("document.activeElement.closest('header.bar, .top') !== null")


def test_space_plays_after_clicking_the_floating_button(page):
    """練唱畫面用滑鼠點「最上面」：焦點不能搬到分頁按鈕上，不然空白鍵變成按那個分頁，歌不會播。"""
    page.set_viewport_size({"width": 1100, "height": 700})
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    page.get_by_role("button", name="回到最上面").click()
    page.wait_for_function("scrollY === 0")
    _expect()(page.get_by_role("button", name="回到最上面")).to_have_count(0)
    _watch_play(page)
    page.keyboard.press("Space")
    _played(page, True)


def test_buttons_that_hide_themselves_pass_the_focus_on(page):
    """用鍵盤按了就消失的按鈕（取消 A 的 ✕、最後一句「這句沒問題」）：焦點移到旁邊的按鈕，不掉到頁面上。滑鼠點的：空白鍵照舊播放。"""
    page.route("**/api/songs/*/align/check", lambda r: r.fulfill(json={"lines": [{"line": 0, "reasons": ["轉音"], "low": [0]}], "texts": ["測試"]}))
    page.route("**/api/songs/*/align/check/resolve", lambda r: r.fulfill(json={"ok": True}))
    expect = _expect()
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#loop-btn")
    page.locator("#loop-x").press("Enter")
    expect(page.locator("#loop-btn")).to_be_focused()
    page.click("#loop-btn")
    page.click("#loop-x")
    _watch_play(page)
    page.keyboard.press("Space")
    _played(page, True)
    expect(page.locator("#loop-btn")).to_have_text("循環 A–B")
    page.click("#adj-btn")
    page.click("#ft-open")
    page.click("#ft-ab")
    page.locator("#ft-ab-x").press("Enter")
    expect(page.locator("#ft-ab")).to_be_focused()
    page.locator("#ft-ok").press("Enter")
    expect(page.locator("#ft-ok")).to_be_hidden()
    expect(page.locator("#ft-play")).to_be_focused()


def test_moving_a_word_to_the_other_line_passes_the_focus_on(page):
    """逐字微調用鍵盤按「首字給上一句」：移過去之後這顆停用，焦點移到「尾字給下一句」（按了就搬回來），反過來也一樣。滑鼠點的：空白鍵照舊播放。"""
    page.route(f"**/api/songs/{SID1}/lyrics", lambda r: r.fulfill(json={**r.fetch().json(), "lrc": "[00:00.00]第一句\n[00:00.50]第二句\n"} if r.request.method == "GET" else {}))
    expect = _expect()
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.click("#adj-btn")
    page.click("#ft-open")
    page.click("#ft-next")
    to_prev, to_next = page.locator("#ft-to-prev"), page.locator("#ft-to-next")
    expect(to_prev).to_be_enabled()
    to_prev.press("Enter")
    expect(to_prev).to_be_disabled()
    expect(to_next).to_be_focused()
    to_next.press("Enter")
    expect(to_next).to_be_disabled()
    expect(to_prev).to_be_focused()
    to_prev.click()
    expect(to_prev).to_be_disabled()
    page.keyboard.press("Space")
    expect(page.locator("#ft-play")).to_have_text("❚❚ 暫停")


@pytest.mark.parametrize("width", [835, 1280])
def test_floating_button_does_not_cover_the_last_song(page, width):
    """20 首以下沒有分頁列墊著，捲到底時「最上面」不能蓋住最後一首的按鈕。"""
    page.set_viewport_size({"width": width, "height": 700})
    _many_songs(page, 20)
    page.goto("/")
    _expect()(page.locator(".song")).to_have_count(20)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    top = page.get_by_role("button", name="回到最上面")
    _expect()(top).to_be_visible()
    a, last = top.bounding_box(), page.locator(".song .acts").last.bounding_box()
    assert last["y"] + last["height"] <= a["y"], (a, last)


def test_short_library_has_no_pager(page):
    page.goto("/")
    _expect()(page.locator(".song").first).to_be_visible()
    _expect()(page.locator(".lib-pager")).to_have_count(0)


def test_help_contents_stay_beside_the_text(page):
    """視窗 835 px 寬時，說明頁旁邊的目錄跑到上面變成一排，看起來像舊版。"""
    page.set_viewport_size({"width": 835, "height": 800})
    page.goto("/static/help.html")
    side, main = (page.locator(f"#t-start {s}").bounding_box() for s in ("nav.side", ".main"))
    assert side["x"] + side["width"] <= main["x"]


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


def test_batch_file_says_why_it_failed_and_all_follows_the_rows(page):
    """匯入清單檔後搜尋失敗：原因寫在對話框裡，不停在「正在 YouTube 搜尋…」；自己取消一首後「全選」不再打勾。"""
    expect, sent = _expect(), []
    found = [{"url": f"u{i}", "title": f"歌{i}", "duration": 200} for i in range(2)]

    def resolve(r) -> None:
        sent.append(1)
        r.fulfill(json={"items": found}) if len(sent) == 1 else r.fulfill(status=400, json={"error": "搜尋不到，等一下再試"})

    sheets = []
    page.route("**/api/youtube/sheet", lambda r: sheets.append(r) or r.fulfill(json={"lines": ["晴天", "七里香"], "rows": [{"song": "晴天"}, {"song": "七里香"}]}))
    page.route("**/api/youtube/resolve", resolve)
    page.goto("/")
    expect(page.locator(".song").first).to_be_visible()
    page.evaluate("document.body.classList.add('yt-on')")   # 測試伺服器沒開 YouTube 下載
    page.click("#batch-open")
    csv = {"name": "a.csv", "mimeType": "text/csv", "buffer": "晴天".encode()}
    page.set_input_files("#batch-file", csv)
    expect(page.locator(".batch-item")).to_have_count(2)
    every, rows = page.locator("#batch-all"), page.locator(".batch-item input[type=checkbox]")
    expect(every).to_be_checked()
    rows.first.uncheck()
    expect(every).not_to_be_checked()
    every.check()
    expect(rows.first).to_be_checked()
    page.set_input_files("#batch-file", csv)
    expect(page.locator("#batch-msg")).to_have_text("搜尋不到，等一下再試")
    expect(page.locator("#batch-resolve")).to_be_enabled()
    held = []
    page.unroute("**/api/youtube/resolve")
    page.route("**/api/youtube/resolve", lambda r: held.append(r))
    page.fill("#batch-text", "晴天")
    page.click("#batch-resolve")
    page.set_input_files("#batch-file", csv)   # 查詢途中匯入：兩邊共用一份清單，不同時跑
    expect(page.locator("#toast")).to_contain_text("上一次的還沒好")
    expect(page.locator("#batch-add")).to_be_disabled()   # 畫面上還是上一份清單
    assert (len(sheets), len(held)) == (2, 1)
    held[0].fulfill(json={"items": [{"input": "晴天", "error": "找不到"}]})
    expect(page.locator(".batch-item")).to_have_count(1)
    expect(every).not_to_be_checked()   # 沒有可以選的
    expect(every).to_be_disabled()
    page.errors[:] = [e for e in page.errors if "status of 400" not in e]   # 上面故意回的


def test_exporting_does_not_block_leaving_the_page(page):
    """匯出、搬歌曲庫還沒做完：用瀏覽器開的時候程式還在跑，不擋離開頁面。桌面版關視窗時由 desktop.py 自己問伺服器，網頁不用講。"""
    jobs = [{"id": f"e2e{k}", "kind": k, "status": "running", "song": SID1, "label": "x", "step": "", "progress": 0.5, "created": 1, "order": 1} for k in ("export", "storage")]
    page.route("**/api/status*", lambda r: r.fulfill(json={**r.fetch().json(), "jobs": jobs}))
    page.add_init_script("window.busy = []; window.pywebview = { api: { set_busy: async w => { window.busy.push(w); } } };")
    page.goto("/")
    _expect()(page.locator("#jobs")).to_contain_text("50%")   # 狀態已經拿到
    assert page.evaluate("dispatchEvent(new Event('beforeunload', { cancelable: true }))")
    page.evaluate("dispatchEvent(new Event('pywebviewready'))")
    page.wait_for_function("window.busy.length")   # 真的有告訴桌面版
    assert page.evaluate("window.busy.every(w => w === '')")


def _next(page, held: list):
    """等到有請求被扣住，取出來。"""
    for _ in range(100):
        if held:
            return held.pop()
        page.wait_for_timeout(50)
    raise AssertionError("5 秒內沒有送出請求")


def test_batch_keeps_what_was_pasted_while_adding(page):
    """Codex 審查：加入下載佇列還沒回來時，又從歌曲庫貼了另一份歌單：回來時不能把新貼的清掉、關掉對話框。
    剛關掉就又打開：上一次的 close 事件晚到，也不能把新開的關掉。"""
    expect, held = _expect(), []
    page.route("**/api/youtube/resolve", lambda r: r.fulfill(json={"items": [{"url": "u", "title": "歌", "duration": 200}], "gen": 7}))
    page.route("**/api/youtube/batch", lambda r: held.append(r))
    page.goto("/")
    expect(page.locator(".song").first).to_be_visible()
    page.evaluate("document.body.classList.add('yt-on')")   # 測試伺服器沒開 YouTube 下載
    dlg, text = page.locator("#batch-dlg"), page.locator("#batch-text")
    page.click("#batch-open")
    for new in ("七里香", None):
        text.fill("晴天")
        page.click("#batch-resolve")
        expect(page.locator(".batch-item")).to_have_count(1)
        page.click("#batch-add")
        if new:
            page.click("#batch-close")
            page.fill("#yt-url", new)
            page.locator("#yt-url").press("Enter")
            expect(text).to_have_value(new)
        adding = _next(page, held)
        assert adding.request.post_data_json["gen"] == 7   # 哪個歌曲庫查的：換掉的話伺服器會擋下
        adding.fulfill(json={"added": 1, "updated": 0, "skipped": 0})
        expect(page.locator(".batch-item")).to_have_count(0)
        if new:
            expect(dlg).to_be_visible()
            expect(text).to_have_value(new)
            expect(page.locator("#batch-resolve")).to_be_enabled()
    expect(dlg).to_be_hidden()   # 沒有再貼別的：照舊清空、關掉
    page.click("#batch-open")
    expect(text).to_have_value("")


def test_batch_keeps_what_was_pasted_while_searching(page):
    """查詢還沒回來時又貼了另一份歌單：列出來的是舊的，按「加入」不能把還沒查詢的新歌單清掉。"""
    expect, held = _expect(), []
    page.route("**/api/youtube/resolve", lambda r: held.append(r))
    page.route("**/api/youtube/batch", lambda r: r.fulfill(json={"added": 1, "updated": 0, "skipped": 0}))
    page.goto("/")
    expect(page.locator(".song").first).to_be_visible()
    page.evaluate("document.body.classList.add('yt-on')")
    text = page.locator("#batch-text")
    page.click("#batch-open")
    text.fill("晴天")
    page.click("#batch-resolve")
    page.click("#batch-close")
    page.fill("#yt-url", "七里香")
    page.locator("#yt-url").press("Enter")
    expect(text).to_have_value("七里香")
    _next(page, held).fulfill(json={"items": [{"url": "u", "title": "晴天", "duration": 200}]})
    expect(page.locator(".batch-item")).to_have_count(1)
    page.click("#batch-add")
    expect(page.locator(".batch-item")).to_have_count(0)
    expect(page.locator("#batch-dlg")).to_be_visible()
    expect(text).to_have_value("七里香")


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


# ---- 全專案審查（ab08fc4）的修正 ----

def _long_song(page) -> None:
    """第一首當成 60 秒（實際只有 1 秒）：跳轉、按鍵時不會一下就播完。"""
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={**r.fetch().json(), "duration": 60})
               if r.request.method == "GET" else r.fallback())
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#time")).to_contain_text("/ 1:00")


def test_play_loads_the_audio_again_after_a_failure(page):
    """分軌一時讀不到（外接硬碟斷線、檔案剛好被占用）：按「播放」會再載一次，不會一直停在「載入中」。"""
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    page.goto("/")
    _open_song(page, SID1)
    expect = _expect()
    expect(page.locator("#loading")).to_have_text("讀不到分軌檔。按「播放」再試一次")
    page.click("#play")
    expect(page.locator("#toast")).to_have_text("讀不到分軌檔。按「播放」再試一次")   # 還是讀不到：說原因，按鈕回到「播放」
    expect(page.locator("#play")).to_have_text("播放")
    page.unroute("**/audio/inst*")
    _watch_play(page)
    page.click("#play")
    _played(page, True)
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


@pytest.mark.parametrize("where", ["live", "nomel"])
def test_audio_loading_is_visible_without_the_melody(page, where):
    """直播模式、隱藏旋律時，載入進度和失敗原因照樣看得到，也不擋歌詞的按鈕。"""
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    if where == "nomel":
        page.route("**/api/ui-prefs", lambda r: r.fulfill(json={**r.fetch().json(), "showMel": False}) if r.request.method == "GET" else r.fallback())
        page.add_init_script("localStorage.setItem('showMel', 'false')")
    page.goto("/")
    _open_song(page, SID1)
    if where == "live":
        page.click("#live-toggle")
    expect = _expect()
    expect(page.locator(".stage.nomel" if where == "nomel" else "body.live")).to_be_visible()
    expect(page.locator("#roll")).to_be_hidden()
    note, stage = page.locator("#loading"), page.locator(".stage").bounding_box()
    expect(note).to_be_visible()
    expect(note).to_have_text("讀不到分軌檔。按「播放」再試一次")
    box = note.bounding_box()
    assert box["y"] - stage["y"] < 4 and box["height"] < 50   # 上方一小條，不是蓋住整塊
    assert abs(box["x"] + box["width"] / 2 - stage["x"] - stage["width"] / 2) < 4
    page.wait_for_timeout(100)   # 瀏覽器晚一點才記載入失敗
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


def test_shortcuts_after_clicking_a_checkbox_or_picking_from_a_list(page):
    """滑鼠點過勾選框、選過 KEY：空白鍵照樣是播放，← → 照樣跳秒；用鍵盤移過去的才是操作它自己。"""
    _long_song(page)
    expect = _expect()
    skip, play, key = page.locator("#auto-skip"), page.locator("#play"), page.locator("#key-sel")
    was = skip.is_checked()
    for target in (skip, page.locator("label", has=skip)):   # 點框、點文字
        box = target.bounding_box()
        page.mouse.click(box["x"] + box["width"] - 4, box["y"] + box["height"] / 2)
        was = not was
        expect(skip).to_be_checked(checked=was)
        page.keyboard.press("Space")
        expect(play).to_have_text("暫停")
        page.keyboard.press("Space")
        expect(play).to_have_text("播放")
        expect(skip).to_be_checked(checked=was)
    _kb_focus(page, "#play")   # 先移走：焦點本來就在上面的話，不算用鍵盤移過去
    _kb_focus(page, "#auto-skip")
    page.keyboard.press("Space")
    expect(skip).to_be_checked(checked=not was)
    expect(play).to_have_text("播放")

    at = "() => document.getElementById('time').textContent.split(' / ')[0]"
    page.mouse.click(*(lambda b: (b["x"] + b["width"] / 2, b["y"] + b["height"] / 2))(key.bounding_box()))
    page.keyboard.press("Escape")   # 清單開著時按鍵是清單的；收起來後焦點還在下拉選單上
    expect(key).to_be_focused()
    page.evaluate("document.getElementById('seek').value = 0")
    start = page.evaluate(at)
    page.keyboard.press("ArrowRight")
    page.wait_for_function(f"was => ({at})() !== was", arg=start)
    assert key.input_value() == "0"
    _kb_focus(page, "#speed")
    now, speed = page.evaluate(at), page.locator("#speed").input_value()
    page.keyboard.press("ArrowRight")
    assert page.locator("#speed").input_value() != speed
    assert page.evaluate(at) == now


def test_space_resumes_a_paused_tapping(page, lyrics):
    """跟拍打點中暫停：空白鍵先接著播，不會把一句記在停住的時間；播完了不從頭播。"""
    lyrics(TAP_LRC)
    _start_tap(page)
    expect = _expect()
    page.keyboard.press(" ")
    expect(page.locator("#tap-next")).to_have_text("第2句")
    page.click("#play")
    expect(page.locator("#play")).to_have_text("播放")
    page.click("#tap-hit")   # 「這句開始」和空白鍵一樣
    expect(page.locator("#play")).to_have_text("暫停")
    expect(page.locator("#tap-next")).to_have_text("第2句")
    page.click("#play")
    expect(page.locator("#play")).to_have_text("播放")
    page.locator("#p-title").click()
    page.keyboard.press(" ")
    expect(page.locator("#play")).to_have_text("暫停")
    expect(page.locator("#tap-next")).to_have_text("第2句")
    page.keyboard.press(" ")
    expect(page.locator("#tap-next")).to_have_text("第3句")
    page.evaluate("""() => { const s = document.getElementById('seek'); s.value = s.max;
        s.dispatchEvent(new Event('input', { bubbles: true })); s.dispatchEvent(new Event('change', { bubbles: true })); }""")
    expect(page.locator("#play")).to_have_text("播放")   # 播完停下
    page.route("**/variant", lambda r: r.fulfill(json={"ready": True}))
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    page.select_option("#speed", "0.9")   # 換速度時載入失敗：還是播完了，不能從頭播
    expect(page.locator("#loading")).to_have_text("讀不到分軌檔。按「播放」再試一次")
    page.unroute("**/audio/inst*")
    page.locator("#p-title").click()
    page.keyboard.press(" ")
    expect(page.locator("#toast")).to_contain_text("歌播完了")
    page.click("#tap-hit")
    expect(page.locator("#play")).to_have_text("播放")
    expect(page.locator("#tap-next")).to_have_text("第3句")
    page.on("dialog", lambda d: d.accept() if "確定還原" in d.message else d.dismiss())
    page.click("#tap-stop")
    expect(page.locator("#toast")).to_contain_text("已還原")
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


def test_fine_tune_asks_about_a_half_done_tapping(page, lyrics):
    """打點到一半打開逐字微調：先問要保留還是還原、結束打點；不然關掉後的下一下打點會把微調好的時間蓋掉。"""
    lyrics(TAP_LRC)
    _start_tap(page)
    expect, asked = _expect(), []
    page.keyboard.press(" ")
    expect(page.locator("#tap-next")).to_have_text("第2句")
    page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
    page.click("#ft-open2")
    expect(page.locator("#ft-done")).to_be_visible()
    assert len(asked) == 1 and "要保留打好的時間嗎" in asked[0]
    page.click("#ft-done")
    expect(page.locator("#tapbox")).to_be_hidden()


def test_space_while_tapping_keeps_waiting_for_the_audio(page, lyrics):
    """打點時分軌還在載入：再按空白鍵不會取消「載好自動播放」。"""
    lyrics(TAP_LRC)
    held = []
    page.route("**/audio/inst*", lambda r: held.append(r))   # playwright 不收內建方法，要包一層
    page.goto("/")
    _open_song(page, SID1)
    page.click("#lyr-tab-time")
    page.click("#tap-start")
    page.locator("#p-title").click()
    page.keyboard.press(" ")
    _expect()(page.locator("#play")).to_have_text("載入中…")
    _expect()(page.locator("#tap-next")).to_have_text("第1句")
    _watch_play(page)
    for r in held:
        r.continue_()
    _played(page, True)


@pytest.mark.parametrize("how", ["loop", "rec"])
def test_loop_and_record_load_the_audio_again(page, how):
    """載入失敗後按 L 或錄音，也會再載一次。"""
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#loading")).to_have_text("讀不到分軌檔。按「播放」再試一次")
    page.unroute("**/audio/inst*")
    if how == "loop":
        page.keyboard.press("l")
    else:
        page.evaluate("navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream")
        page.click("#rec-quick")
    _wait_audio(page)
    _expect()(page.locator("#loading")).to_be_hidden()
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


def test_deleted_song_leaves_no_loading_message(page):
    """歌刪掉後開直播模式：不再寫著上一首的載入訊息。"""
    page.route("**/audio/inst*", lambda r: r.fulfill(status=404, body=""))
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={}) if r.request.method == "DELETE" else r.fallback())
    page.goto("/")
    _open_song(page, SID1)
    _expect()(page.locator("#loading")).to_have_text("讀不到分軌檔。按「播放」再試一次")
    page.click("#nav-lib")
    row = page.locator(".song", has_text=SONGS[SID1])
    row.get_by_role("button", name="更多").click()
    row.get_by_role("button", name="刪除", exact=True).click()
    row.get_by_role("button", name=re.compile("^確定刪除？")).click()
    _expect()(page.locator("#toast")).to_contain_text("已刪除")
    page.click("#live-toggle")
    page.locator("body.live").wait_for()
    _expect()(page.locator("#loading")).to_be_hidden()
    page.errors[:] = [e for e in page.errors if "status of 404" not in e]   # 上面故意回的


def test_loop_key_without_a_song_does_nothing(page):
    """直播模式還沒開歌：按 L 不出錯，也不說音訊載入中。"""
    page.goto("/")
    page.click("#live-toggle")
    page.locator("body.live").wait_for()
    page.keyboard.press("l")
    page.wait_for_timeout(200)   # 有錯誤的話，fixture 結束時會擋
    toast = page.locator("#toast").inner_text()   # 不用 expect：它會等到通知消失才算過
    assert "音訊載入中" not in toast and "循環" not in toast


def test_deleted_song_leaves_no_loop(page, lyrics):
    """設了循環的歌刪掉後，在直播模式按 L：沒有東西可以取消，不說「已取消循環」。"""
    lyrics("[00:00.10]一\n[00:20.00]二\n")
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={}) if r.request.method == "DELETE" else r.fallback())
    page.goto("/")
    _open_song(page, SID1)
    _wait_audio(page)
    page.keyboard.press("l")
    _expect()(page.locator("#toast")).to_contain_text("循環「一」")
    page.click("#nav-lib")
    row = page.locator(".song", has_text=SONGS[SID1])
    row.get_by_role("button", name="更多").click()
    row.get_by_role("button", name="刪除", exact=True).click()
    row.get_by_role("button", name=re.compile("^確定刪除？")).click()
    _expect()(page.locator("#toast")).to_contain_text("已刪除")
    page.click("#live-toggle")
    page.locator("body.live").wait_for()
    page.keyboard.press("l")
    page.wait_for_timeout(200)
    assert "循環" not in page.locator("#toast").inner_text()   # 不用 expect：它會等到通知消失才算過


def test_import_lists_every_failure_at_the_end(page):
    """一次匯入多首：失敗的歌和原因最後一起說，不會被下一首的「上傳…」蓋掉。"""
    page.route("**/api/songs", lambda r: r.fallback() if r.request.method != "POST" else
               r.fulfill(json={"id": "x"}) if "好.mp3" in r.request.post_data_buffer.decode("utf-8", "replace") else
               r.fulfill(status=400, json={"error": "檔案是空的"}))
    page.goto("/")
    files = [{"name": n, "mimeType": "audio/mpeg", "buffer": b"x"} for n in ("壞.xyz", "空.mp3", "好.mp3", "壞2.xyz", "壞3.xyz", "壞4.xyz")]
    page.set_input_files("#import", files)
    toast = page.locator("#toast")
    _expect()(toast).to_contain_text("已加入 1 首，5 首沒有加入。不支援的格式")
    _expect()(toast).to_contain_text("：壞.xyz、壞2.xyz、壞3.xyz、壞4.xyz；檔案是空的：空.mp3")   # 同樣的原因只說一次
    page.set_input_files("#import", files[:1])   # 只有一首：不用說幾首
    _expect()(toast).to_have_text(re.compile("^不支援的格式.*：壞.xyz$"))
    page.set_input_files("#import", [{**files[0], "name": f"{'很長的檔名' * 5}{i}.xyz"} for i in range(60)])   # 很多首：原因在前，通知不超出視窗
    _expect()(toast).to_contain_text("…等 60 首")
    _fits(page, toast)
    long = [{**files[0], "name": f"{i}{'很長的檔名' * 30}.{ext}"} for ext in ("xyz", "mp3") for i in range(20)]   # 檔名很長、不只一種原因：每種原因都看得到
    page.set_input_files("#import", long)
    _expect()(toast).to_contain_text(re.compile("不支援的格式.*…等 20 首；檔案是空的：.*…等 20 首"))
    _fits(page, toast)
    page.errors[:] = [e for e in page.errors if "status of 400" not in e]   # 上面故意回的


def _fits(page, el) -> None:
    box = el.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= page.viewport_size["height"]


def test_fine_tune_held_nudge_is_one_undo_step(page, lyrics):
    """逐字微調按住 Shift＋→：整段算一步，不會幾秒就把復原紀錄擠光。"""
    lyrics("[00:00.10]<00:00.10>一<00:00.20>二\n[00:20.00]<00:20.00>三<00:20.20>四\n")
    _long_song(page)
    page.click("#adj-btn")
    page.click("#ft-open")
    expect, t, start = _expect(), page.locator("#ft-sel-t"), "0:20.00"
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(t).to_have_text(start)
    page.keyboard.down("Shift")
    for _ in range(5):
        page.keyboard.down("ArrowRight")   # 沒放開又按：瀏覽器標成 repeat
    page.keyboard.up("ArrowRight")
    page.keyboard.up("Shift")
    expect(t).not_to_have_text(start)
    page.keyboard.press("Control+z")
    expect(t).to_have_text(start)
    page.keyboard.press("Control+z")   # 沒有更早的了
    expect(t).to_have_text(start)
    page.wait_for_timeout(1000)   # 排著的存檔送完，fixture 才放回原本的歌詞


def test_dialogs_without_edits_close_from_outside(page):
    """沒有未儲存內容的對話框，點外面都能關（快捷鍵、匯出、重新分離）。"""
    page.goto("/")
    _open_song(page, SID1)
    page.keyboard.press("?")
    dlg = page.locator("#keys-dlg")
    _expect()(dlg).to_be_visible()
    page.mouse.click(5, 5)
    _expect()(dlg).to_be_hidden()
    page.click("#more-btn")
    page.click("#more-reprocess")
    _expect()(page.locator("#rp-dlg")).to_be_visible()
    page.mouse.click(5, 5)
    _expect()(page.locator("#rp-dlg")).to_be_hidden()
    page.evaluate("document.getElementById('export-open').click()")   # 在歌曲庫的選單裡，直接按
    _expect()(page.locator("#export-dlg")).to_be_visible()
    page.fill("#ex-title", "我的歌單")
    page.mouse.click(5, 5)
    _expect()(page.locator("#export-dlg")).to_be_hidden()
    page.evaluate("document.getElementById('export-open').click()")
    _expect()(page.locator("#ex-title")).to_have_value("我的歌單")   # 誤點外面，打好的標題還在


def test_repeated_row_buttons_say_which_row(page):
    """每一列都有的按鈕：螢幕閱讀器聽得出是哪一首、哪一個快捷鍵。"""
    page.route("**/api/songs", lambda r: r.fulfill(json=[{**r.fetch().json()[0], "title": "甲歌", "notes": ["說明"]}]))
    page.goto("/")
    expect = _expect()
    expect(page.get_by_role("button", name="「甲歌」的更多操作")).to_be_visible()
    expect(page.get_by_role("button", name="關閉「甲歌」的說明")).to_be_visible()


def test_share_dialog_stays_open_while_exporting(page):
    """分享視窗正在匯出：Esc 和點外面一樣不關，看得到進度；要關就按「關閉」。"""
    page.route("**/takes/*/export", lambda r: r.fulfill(json={"job": "slow"}))
    page.route("**/api/jobs/slow", lambda r: r.fulfill(json={"id": "slow", "status": "running", "step": "混音", "progress": 0.4}))
    page.goto("/")
    _open_song(page, SID1)
    page.locator("#takes .take").first.click()
    page.click("#share-take")
    dlg = page.locator("#share")
    _expect()(dlg).to_be_visible()
    page.click("#sh-go")
    _expect()(page.locator("#sh-go")).to_be_disabled()
    page.keyboard.press("Escape")
    page.mouse.click(5, 5)
    page.wait_for_timeout(100)
    _expect()(dlg).to_be_visible()
    page.click("#sh-close")
    _expect()(dlg).to_be_hidden()


def test_unplugged_library_is_not_called_empty(page):
    """歌曲庫在沒接上的外接硬碟：寫找不到資料夾，接上後按「重新讀取」就回來。原本寫「歌曲庫是空的」，像是歌全不見了。"""
    gone = {"missing": True}
    page.route("**/api/songs", lambda r: r.fulfill(json=[] if gone else r.fetch().json()))
    page.route("**/api/storage/location", lambda r: r.fulfill(json={**r.fetch().json(), "library_missing": bool(gone.get("missing"))}))
    page.goto("/")
    expect = _expect()
    msg = page.locator("#lib-missing")
    expect(msg).to_contain_text("找不到歌曲庫的資料夾")
    expect(page.locator("#songs")).not_to_contain_text("歌曲庫是空的")
    gone.clear()
    msg.get_by_role("button", name="重新讀取").click()
    expect(msg).to_have_count(0)
    expect(page.locator("#lib-q")).to_be_focused()   # 按鈕不見了：焦點不能掉到空白處
    expect(page.locator("#songs")).to_contain_text("測試歌一")
    page.unroute("**/api/songs")   # 資料夾在、真的沒有歌：照舊
    page.route("**/api/songs", lambda r: r.fulfill(json=[]))
    page.reload()
    expect(page.locator("#songs")).to_contain_text("歌曲庫是空的")
    expect(msg).to_have_count(0)


def test_songs_of_the_previous_library_are_gone_even_if_the_new_one_cannot_be_read(page):
    """Codex 審查：改用別的歌曲庫後讀不到新的清單：舊的歌不能留在畫面上，按「刪除」會刪到新歌曲庫裡同 ID 的歌。"""
    expect = _expect()
    page.route("**/api/storage/adopt", lambda r: r.fulfill(json={"library": "D:\\x", "songs": 3}))
    page.goto("/")
    songs = page.locator("#songs")
    expect(songs).to_contain_text(SONGS[SID1])
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    page.click("#st-open")
    page.fill("#st-target", "D:\\x")
    page.route("**/api/songs", lambda r: r.fulfill(status=500, json={"error": "讀不到"}))
    page.click("#st-adopt")
    page.click("#st-adopt")
    expect(songs).to_contain_text("讀不到歌曲清單")
    expect(songs).not_to_contain_text(SONGS[SID1])
    page.unroute("**/api/songs")
    page.click("#cfg-close")
    songs.get_by_role("button", name="重新讀取").click()
    expect(songs).to_contain_text(SONGS[SID1])
    page.errors[:] = [e for e in page.errors if "500" not in e]   # 故意讓清單讀取失敗


@pytest.mark.parametrize("answer", ["ok", "refused", "error", "lost"])
def test_the_old_library_cannot_be_used_while_switching(page, answer):
    """Codex 審查：改用別的歌曲庫的要求送出後，伺服器可能已經換了：有結果前視窗不能關，不然還能對舊歌曲庫的歌按刪除、編輯。
    回應斷在路上也照換了處理，重讀現在用的那一份；伺服器拒絕（沒有換）時照舊。"""
    expect = _expect()
    held = []
    page.route("**/api/storage/adopt", lambda r: held.append(r))
    page.goto("/")
    songs, dlg, close = page.locator("#songs"), page.locator("#storage-dlg"), page.locator("#st-close")
    expect(songs).to_contain_text(SONGS[SID1])
    page.click("#btn-settings")
    page.click("#set-tab-storage")
    page.click("#st-open")
    page.fill("#st-target", "D:\\x")
    page.click("#st-adopt")
    page.click("#st-adopt")
    expect(close).to_be_disabled()
    expect(page.locator("#st-go")).to_be_disabled()
    page.click("#st-adopt")   # 再按（第一下、確認）不會又送
    page.click("#st-adopt")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    expect(dlg).to_be_visible()
    assert len(held) == 1
    page.route("**/api/songs", lambda r: r.fulfill(json=[{"id": SID1, "title": "新歌曲庫的歌", "steps": {}}]))
    if answer == "lost":
        held[0].abort()
    else:
        held[0].fulfill(**{"ok": {"json": {"library": "D:\\x", "songs": 1}}, "refused": {"status": 400, "json": {"error": "還有工作在處理"}},
                           "error": {"status": 500, "json": {"error": "壞了"}}}[answer])
    if answer == "refused":
        expect(close).to_be_enabled()
        expect(dlg).to_be_visible()
        expect(songs).to_contain_text(SONGS[SID1])
    else:
        expect(dlg).to_be_hidden()
        expect(songs).to_contain_text("新歌曲庫的歌")
        expect(songs).not_to_contain_text(SONGS[SID1])
    expect(page.locator("#toast")).to_contain_text({"ok": "已改用", "refused": "還有工作在處理", "error": "壞了", "lost": "連不上練唱台"}[answer])
    page.errors[:] = [e for e in page.errors if not any(x in e for x in ("status of 400", "status of 500", "ERR_FAILED"))]   # 上面故意失敗的


def test_a_deleted_song_is_gone_even_if_the_list_cannot_be_read_again(page):
    """Codex 審查：刪好後重讀清單失敗：刪掉的歌不能還留在畫面上；說原因，不丟沒人接的例外（page.errors 會記）。"""
    expect = _expect()
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={"ok": True}) if r.request.method == "DELETE" else r.continue_())
    page.goto("/")
    songs = page.locator("#songs")
    expect(songs).to_contain_text(SONGS[SID1])
    page.route("**/api/songs", lambda r: r.fulfill(status=500, json={"error": "讀不到"}))
    page.get_by_role("button", name=f"「{SONGS[SID1]}」的更多操作").click()
    delete = page.locator(f"#row-pop-{SID1} button.danger")
    delete.click()
    delete.click()
    expect(page.locator("#toast")).to_contain_text("讀不到")
    expect(songs).not_to_contain_text(SONGS[SID1])
    expect(songs).to_contain_text(SONGS[SID2])
    page.errors[:] = [e for e in page.errors if "status of 500" not in e]   # 上面故意讓清單讀取失敗


def test_the_queue_cannot_be_cleared_while_its_songs_are_unknown(page):
    """Codex 審查：歌曲清單讀不到時看不到待唱清單有哪些歌：不能按「清空」把看不到的清掉，也不能說歌曲庫裡沒有歌可以抽。"""
    expect = _expect()
    page.route("**/api/ui-prefs", lambda r: r.fulfill(json={**r.fetch().json(), "liveQueue": [SID1, SID2]}) if r.request.method == "GET" else r.abort())
    page.route("**/api/songs", lambda r: r.fulfill(status=500, json={"error": "讀不到"}))
    page.goto("/")
    page.click("#live-toggle")
    expect(page.locator("#lib-missing")).to_have_attribute("role", "alert")
    page.wait_for_timeout(300)   # 等待唱清單從伺服器讀進來
    for button in ("#lq-clear", "#lib-draw", "#lq-next"):
        expect(page.locator(button)).to_be_disabled()
    page.unroute("**/api/songs")
    page.locator("#lib-missing").get_by_role("button", name="重新讀取").click()
    expect(page.locator("#lq-list .lq-item")).to_have_count(2)
    for button in ("#lq-clear", "#lib-draw", "#lq-next"):
        expect(page.locator(button)).to_be_enabled()
    page.errors[:] = [e for e in page.errors if "status of 500" not in e]   # 上面故意讓清單讀取失敗


def test_saved_edit_does_not_look_failed_when_the_list_cannot_be_read(page):
    """review-hub 審查：只改曲名，存好時不跳通知；接著重讀清單失敗，要說是清單沒有更新，不然像是沒存到。"""
    page.route(f"**/api/songs/{SID1}", lambda r: r.fulfill(json={"ok": True}) if r.request.method == "PATCH" else r.continue_())
    page.goto("/")
    _expect()(page.locator("#songs")).to_contain_text(SONGS[SID1])
    page.get_by_role("button", name=f"「{SONGS[SID1]}」的更多操作").click()
    page.locator(f"#row-pop-{SID1}").get_by_role("button", name="編輯").click()
    page.fill("#ed-title", "新曲名")
    page.route("**/api/songs", lambda r: r.fulfill(status=500, body=""))
    page.click("#ed-save")
    _expect()(page.locator("#edit-dlg")).to_be_hidden()
    _expect()(page.locator("#toast")).to_have_text("歌曲清單沒有更新：請求失敗（500）")
    page.errors[:] = [e for e in page.errors if "status of 500" not in e]   # 上面故意讓清單讀取失敗


def test_closing_the_song_menu_cancels_the_pending_delete(page):
    """按一次「刪除」後把選單關掉再打開：要重新按兩次，不會一按就刪。"""
    page.goto("/")
    more = page.get_by_role("button", name=f"「{SONGS[SID1]}」的更多操作")
    delete = page.locator(f"#row-pop-{SID1} button.danger")
    expect = _expect()
    more.click()
    delete.click()
    expect(delete).to_contain_text("確定刪除？")
    page.keyboard.press("Escape")
    expect(delete).to_be_hidden()
    more.click()
    expect(delete).to_have_text("刪除", timeout=1000)   # 3 秒內：不是等它自己取消的
    page.keyboard.press("Escape")


def test_export_song_list_twice_saves_one_file(page):
    """連按兩下「匯出」只匯出一份：還沒存完時按鈕不能按。"""
    sent = []

    def export(route):
        sent.append(1)
        page.wait_for_timeout(300)
        route.fulfill(json={"count": 2, "file": "x"})

    page.route("**/api/export/songlist", export)
    page.goto("/")
    _expect()(page.get_by_text(SONGS[SID1]).first).to_be_visible()
    page.evaluate("document.getElementById('export-open').click()")
    page.dblclick("#ex-go")
    _expect()(page.locator("#export-dlg")).to_be_hidden()
    assert len(sent) == 1


@pytest.mark.parametrize("button", ["exp-go", "sl-save", "sl-xlsx"])
def test_export_buttons_clicked_twice_save_one_file(page, button):
    """匯出歌詞、直播歌單的文字檔和 Excel：連按兩下只存一份，存完可以再按。"""
    sent, wait = [], [300]

    def export(route):
        sent.append(1)
        if wait[0]:
            page.wait_for_timeout(wait[0])
        route.fulfill(json={"ok": True, "path": "x", "file": "x"})

    page.route("**/api/export/setlist", export)
    page.route("**/lyrics/export", export)
    page.goto("/")
    if button == "exp-go":
        _open_song(page, SID1)
        page.click("#adj-btn")
        page.click("#lyr-tab-text")
    else:
        page.click("#lib-more-btn")
        page.click("#lib-setlist")
    for delay in (300, 0):   # 0：第二下之前就存好了，按鈕已經又能按
        wait[0] = delay
        sent.clear()
        page.dblclick(f"#{button}", delay=0 if delay else 60)
        _expect()(page.locator(f"#{button}")).to_be_enabled()
        page.wait_for_timeout(100)
        assert len(sent) == 1, delay


def test_storage_move_done_before_a_reload_is_not_announced_again(page):
    """歌曲庫早就搬完、重新整理頁面：不再跳一次「搬移完成」。開著的時候搬完的照樣通知。"""
    job = {"id": "mv1", "kind": "storage", "status": "done", "song": "", "label": "move", "step": "", "progress": 1}
    jobs = [job]
    page.route("**/api/status*", lambda r: r.fulfill(json={**r.fetch().json(), "jobs": jobs}))
    page.goto("/")
    _expect()(page.get_by_text(SONGS[SID1]).first).to_be_visible()
    page.wait_for_timeout(1500)
    _expect()(page.locator("#toast")).not_to_contain_text("搬移完成")
    jobs.append({**job, "id": "mv2", "status": "running"})
    page.wait_for_timeout(1500)
    jobs[1] = {**job, "id": "mv2"}
    _expect()(page.locator("#toast")).to_contain_text("搬移完成", timeout=10_000)


def test_font_choice_survives_a_failed_settings_request(page):
    """開頁時讀設定失敗（伺服器回 500）：沿用上次選的字體，不要改回預設。"""
    page.add_init_script("localStorage.setItem('font', '\"sans\"')")
    page.route("**/api/config", lambda r: r.fulfill(status=500, json={"error": "x"}))
    page.goto("/")
    _expect()(page.get_by_text(SONGS[SID1]).first).to_be_visible()
    assert page.evaluate("document.documentElement.dataset.font") == "sans"
    page.errors.clear()   # 故意回的 500，瀏覽器會印一行
