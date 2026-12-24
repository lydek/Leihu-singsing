"""播放、跳轉、暫停不能「答」一聲：把 AudioContext 換成 OfflineAudioContext，跑真正的播放程式，量輸出。

分軌換成直流訊號：任何沒有淡入淡出的開始或停止，都是相鄰兩個取樣之間整個振幅的跳動，和相位無關。
"""

from __future__ import annotations

import io

import numpy as np
import pytest
import soundfile as sf

pytestmark = pytest.mark.e2e

RATE = 48000
LEVEL = 0.2   # 每一軌的直流大小；三軌相加 0.6，還碰不到限幅器
ALL = {"lead": LEVEL, "back": LEVEL, "inst": LEVEL}
LEAD_ONLY = {"lead": LEVEL, "back": 0, "inst": 0}
# 5 ms 淡入淡出時每個取樣最多變 0.6 / 240 ≈ 0.0027；沒有淡出是整個 0.2～0.6 一次跳掉
MAX_STEP = 0.01

# createBufferSource 出來的音源記在 window.sources，拆線時標 gone：量有沒有越疊越多
OFFLINE = """() => {
  window.sources = [];
  window.AudioContext = class extends OfflineAudioContext {
    constructor() { super(2, RATE, RATE); window.off = this; }
    resume() { return Promise.resolve(); }
    createBufferSource() {
      const s = super.createBufferSource(), d = s.disconnect.bind(s);
      s.disconnect = (...a) => { s.gone = true; d(...a); };
      window.sources.push(s); return s;
    }
  };
}""".replace("RATE", str(RATE))

# events：[[秒, [按鈕 id 或鍵盤 code, …]], …]。渲染停在那一刻做動作，再繼續
RENDER = """async events => {
  const off = window.off;
  const act = a => a.startsWith("Arrow") ? document.dispatchEvent(new KeyboardEvent("keydown", { code: a, bubbles: true }))
    : document.getElementById(a).click();
  for (const [t, actions] of events) {
    if (!t) { actions.forEach(act); continue; }
    off.suspend(t).then(async () => {
      actions.forEach(act);
      await new Promise(ok => setTimeout(ok, 50));
      OfflineAudioContext.prototype.resume.call(off);
    });
  }
  const out = (await off.startRendering()).getChannelData(0);
  await new Promise(ok => setTimeout(ok, 100));   // ended 事件是排進佇列的
  return { out: Array.from(out), live: window.sources.filter(s => !s.gone).length };
}"""


def _wav(level: float, seconds: float) -> bytes:
    b = io.BytesIO()
    sf.write(b, np.full((int(RATE * seconds), 2), level, dtype=np.float32), RATE, format="WAV", subtype="FLOAT")
    return b.getvalue()


def _open(page, levels: dict[str, float], seconds: float = 2, monitor: str = "") -> None:
    """開第一首歌，分軌換成指定大小、長度的直流。monitor：設定裡「自己聽的裝置」，列裝置永遠不回來（耳機一直接不上線）。"""
    from playwright.sync_api import expect

    page.add_init_script(f"({OFFLINE})()")
    if monitor:
        page.add_init_script("navigator.mediaDevices.enumerateDevices = () => new Promise(() => {})")

        def config(route):
            r = route.fetch()
            route.fulfill(response=r, json=r.json() | {"monitor_out": monitor})

        page.route("**/api/config", config)
    page.route("**/api/songs/*/audio/*", lambda r: r.fulfill(
        body=_wav(levels[r.request.url.split("/audio/")[1].split("?")[0]], seconds), content_type="audio/wav"))
    page.goto("/")
    page.locator(".song", has_text="測試歌一").get_by_role("button", name="練唱", exact=True).click()
    expect(page.locator("#time")).to_contain_text("/ 0:01")


def _open_share(page, **kw) -> None:
    from playwright.sync_api import expect

    page.route("**/mixprep*", lambda r: r.fulfill(json={
        "vocal": "/api/songs/e2esong01/audio/lead", "back": "/api/songs/e2esong01/audio/back",
        "inst": "/api/songs/e2esong01/audio/inst", "start": 0, "key": 0, "speed": 1, "master_db": 0,
        "balance": {"vocal_db": 0, "back_db": 0, "inst_db": 0}}))
    _open(page, ALL, **kw)
    page.locator("#takes .take").first.click()
    page.click("#share-take")
    expect(page.locator("#sh-play")).to_be_enabled()


def _render(page, events) -> tuple[np.ndarray, int]:
    r = page.evaluate(RENDER, events)
    return np.array(r["out"]), r["live"]


def _part(x: np.ndarray, a: float, b: float) -> np.ndarray:
    return np.abs(x[int(a * RATE):int(b * RATE)])


def _check(x: np.ndarray, sound=(), silent=()) -> None:
    for a, b in sound:
        assert _part(x, a, b).min() > 0.5, ("該有聲音", a, b)
    for a, b in silent:
        assert _part(x, a, b).max() == 0, ("該安靜", a, b)
    assert np.abs(np.diff(x)).max() < MAX_STEP


def test_play_seek_and_pause_do_not_click(page):
    _open(page, ALL)
    out, live = _render(page, [
        [0, ["play"]], [0.3, ["ArrowLeft"]],
        [0.344, ["ArrowLeft"]],   # 上一次跳轉的音源剛要出聲（還在淡入）就又跳
        # 0.512 秒：0.512 + 0.06 的浮點數比取樣點大一點，淡入節點一開始不是 0 的話會漏一個全音量的取樣
        [0.512, ["ArrowLeft"] * 8], [0.7, ["play"]], [0.75, ["play"]]])
    # 每次跳轉、暫停都要留下一段安靜（舊的停了、新的還沒開始）：跳轉沒作用的話這裡會有聲音
    _check(out, sound=((0.1, 0.29), (0.42, 0.5), (0.6, 0.69), (0.9, 0.99)),
           silent=((0.34, 0.36), (0.385, 0.405), (0.55, 0.57), (0.735, 0.75)))
    # 停止排在 20 ms 之後（即時播放時讀到的時間會落後，排在「現在」的淡出會變成硬切；離線量不到落後，只確認有留）
    assert _part(out, 0.715, 0.724).min() > 0.5
    assert live == 3   # 連按跳轉之後只剩目前三軌，舊的都拆掉了


def test_stems_that_end_by_themselves_do_not_click(page):
    """音源自己播完（「我的錄音」常停在唱到一半的地方）。"""
    _open(page, ALL, seconds=0.4)
    out, live = _render(page, [[0, ["play"]]])
    _check(out, sound=((0.1, 0.45),), silent=((0.48, 0.9),))
    assert live == 0


def test_pause_just_before_the_end_does_not_click(page):
    _open(page, ALL, seconds=0.4)
    out, _ = _render(page, [[0, ["play"]], [0.435, ["play"]]])   # 音源 0.46 秒播完，停止會排在 0.457
    _check(out, sound=((0.1, 0.45),), silent=((0.48, 0.9),))


@pytest.mark.parametrize("events", [
    [[0, ["play"]], [0.3, ["lead-private"]]],
    [[0, ["play"]], [0.3, ["play"]], [0.305, ["lead-private"]]],   # 剛暫停、原唱還在淡出就打開
], ids=["playing", "fading"])
def test_lead_leaves_the_audience_the_moment_it_turns_private(page, events):
    """「原唱只給我聽」：按下的當下觀眾那邊就沒有原唱，不淡出，也不等耳機接好（這裡耳機一直接不上線）。"""
    _open(page, LEAD_ONLY, monitor="耳機")
    out, _ = _render(page, events)
    assert _part(out, 0.1, 0.29).min() > 0.15
    cut = events[-1][0] + 0.012   # 限幅器有 6 ms 的前看延遲，再加渲染區塊
    assert _part(out, cut, 0.6).max() == 0


def test_share_preview_does_not_click(page):
    _open_share(page)
    out, live = _render(page, [[0, ["sh-play"]], [0.3, ["sh-to-me"]], [0.6, ["sh-play"]], [0.7, ["sh-play"]]])
    _check(out, sound=((0.1, 0.29), (0.4, 0.59), (0.85, 0.99)), silent=((0.34, 0.355), (0.65, 0.74)))
    assert live == 3


def test_share_preview_that_ends_by_itself_does_not_click(page):
    _open_share(page, seconds=0.4)
    out, live = _render(page, [[0, ["sh-play"]]])
    _check(out, sound=((0.1, 0.44),), silent=((0.47, 0.9),))
    assert live == 0
