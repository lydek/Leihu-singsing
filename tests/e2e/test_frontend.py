"""前端煙霧測試：只測高價值路徑（開頁、切頁、選單、暫停列、分享視窗）。每個測試結束時都檢查沒有 console 錯誤、頁面例外
（conftest.py 的 page fixture）。static/ 照上游同步，fork 修的前端問題在這裡留回歸測試。"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import pytest

pytestmark = pytest.mark.e2e

SONGS = {"e2esong01": "測試歌一", "e2esong02": "測試歌二"}   # conftest.py 放進歌曲庫的兩首
SID1, SID2 = SONGS


def _expect():
    from playwright.sync_api import expect

    return expect


def _open_song(page, sid: str) -> None:
    page.evaluate("id => openSong(id)", sid)
    _expect()(page.locator("#view-practice")).to_be_visible()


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


def test_switching_song_closes_share(page):
    """換歌時（遠端、快捷鍵、待唱清單）分享視窗開著也要關掉：分享的是上一首的錄音。"""
    page.goto("/")
    _open_song(page, SID1)
    page.evaluate("document.querySelector('#share').hidden = false")
    _expect()(page.locator("#share")).to_be_visible()
    _open_song(page, SID2)
    _expect()(page.locator("#share")).to_be_hidden()
    _expect()(page.locator("#p-title")).to_contain_text(SONGS[SID2])

def test_judge_toggle_in_display_menu(page):
    """「顯示 ▾」裡的「每句評分」和「我的演唱」的勾選框是同一個設定（新前端移植時漏掉，legacy-frontend-retirement-plan.md 第 2 階段補上）。
    用歌曲庫的「練唱」開歌，新舊前端都能跑。"""
    page.goto("/")
    expect = _expect()
    page.locator(".song", has_text=SONGS[SID1]).get_by_role("button", name="練唱", exact=True).click()
    page.click("#disp-btn")
    btn, box = page.locator("#judge-btn"), page.locator("#judge-on")
    expect(btn).to_have_class(re.compile(r"\bon\b"))   # 預設開著
    expect(box).to_be_checked()
    btn.click()
    expect(btn).not_to_have_class(re.compile(r"\bon\b"))
    expect(box).not_to_be_checked()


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
