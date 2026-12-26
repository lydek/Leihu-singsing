"""播放、跳轉、暫停不能「答」一聲：把 AudioContext 換成 OfflineAudioContext，跑真正的播放程式，量輸出。

分軌換成直流訊號：任何沒有淡入淡出的開始或停止，都是相鄰兩個取樣之間整個振幅的跳動，和相位無關。
"""

from __future__ import annotations

import io
import json
import re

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

# createBufferSource 出來的音源記在 window.sources，拆線時標 gone：量有沒有越疊越多。
# 聲道 0、1 是觀眾那邊（ctx.destination）；自己聽的那一路（createMediaStreamDestination）改接到聲道 2、3 一起錄
OFFLINE = """() => {
  window.sources = [];
  window.AudioContext = class extends OfflineAudioContext {
    constructor() { super(4, RATE, RATE); window.off = this; }
    resume() { return Promise.resolve(); }
    createBufferSource() {
      const s = super.createBufferSource(), d = s.disconnect.bind(s);
      s.disconnect = (...a) => { s.gone = true; d(...a); };
      window.sources.push(s); return s;
    }
    createMediaStreamDestination() {
      const g = super.createGain(), split = super.createChannelSplitter(2), merge = super.createChannelMerger(4);
      g.connect(split); split.connect(merge, 0, 2); split.connect(merge, 1, 3); merge.connect(this.destination);
      g.stream = new MediaStream(); return g;
    }
  };
}""".replace("RATE", str(RATE))

# 假的耳機。window.phonesFound(有沒有找到) 之前，列裝置一直不回來；wait=false 時一開始就找得到
PHONES = """wait => {
  window.monPlays = 0;
  HTMLMediaElement.prototype.setSinkId = async () => {};
  HTMLMediaElement.prototype.play = async () => { window.monPlays++; };
  const list = new Promise(ok => { window.phonesFound = yes => ok(yes ? [{ kind: "audiooutput", label: "耳機", deviceId: "phones" }]
    : [{ kind: "audiooutput", label: "喇叭", deviceId: "speaker" }]); });
  if (!wait) window.phonesFound(true);
  navigator.mediaDevices.enumerateDevices = () => list;
}"""

# events：[[秒, [按鈕 id、鍵盤 code 或 "#滑桿 id=值", …]], …]。渲染停在那一刻做動作，再繼續
RENDER = """async events => {
  const off = window.off;
  const slide = (id, v) => { const e = document.querySelector(id); e.value = v; e.dispatchEvent(new Event("input")); };
  const act = a => a.startsWith("#") ? slide(...a.split("=")) : a.startsWith("Arrow") ? document.dispatchEvent(new KeyboardEvent("keydown", { code: a, bubbles: true }))
    : document.getElementById(a).click();
  const run = async actions => { actions.forEach(act); await new Promise(ok => setTimeout(ok, 50)); };
  for (const [t, actions] of events) {
    if (!t) await run(actions);
    else off.suspend(t).then(() => run(actions)).then(() => OfflineAudioContext.prototype.resume.call(off));
  }
  const buf = await off.startRendering();
  await new Promise(ok => setTimeout(ok, 100));   // ended 事件是排進佇列的
  return { out: Array.from(buf.getChannelData(0)), phones: Array.from(buf.getChannelData(2)),
    live: window.sources.filter(s => !s.gone).length };
}"""


def _wav(level: float, seconds: float) -> bytes:
    b = io.BytesIO()
    sf.write(b, np.full((int(RATE * seconds), 2), level, dtype=np.float32), RATE, format="WAV", subtype="FLOAT")
    return b.getvalue()


def _merge(page, url, extra: dict) -> None:
    """伺服器照常回應，JSON 裡換掉幾個欄位。"""
    def handle(route):
        r = route.fetch()
        route.fulfill(response=r, json=r.json() | extra)

    page.route(url, handle)


def _open(page, levels: dict[str, float], seconds: float = 2, phones: str = "", private: bool = False, song: dict | None = None,
          guide: bool = False) -> None:
    """開第一首歌，分軌換成指定大小、長度的直流。
    phones："ok" 耳機接得上、"wait" 一直等（見 PHONES）、"" 沒選自己聽的裝置；private：一開始就開著「原唱只給我聽」；
    song：歌曲資料要換掉的欄位；guide：整首放一個音的導引音。"""
    from playwright.sync_api import expect

    page.add_init_script(f"({OFFLINE})()")
    if phones:
        page.add_init_script(f"({PHONES})({json.dumps(phones == 'wait')})")
        _merge(page, "**/api/config", {"monitor_out": "耳機"})
    if private:
        page.add_init_script("localStorage.setItem('leadPrivate', 'true')")
    if song:
        _merge(page, re.compile(r"/api/songs/e2esong01$"), song)
    if guide:
        _merge(page, "**/api/songs/*/pitch", {"notes": [[0, 1, 60]]})
    page.route("**/api/ui-prefs", lambda r: r.fulfill(json={"lastVol": {"guide": int(guide)}}))   # 音量不存到伺服器，不影響別的測試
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
    """觀眾那邊的輸出、還接著的音源數。自己聽的那一路記在 page.phones。"""
    r = page.evaluate(RENDER, events)
    page.phones = np.array(r["phones"])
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
    _open(page, LEAD_ONLY, phones="wait")
    out, _ = _render(page, events)
    assert _part(out, 0.1, 0.29).min() > 0.15
    cut = events[-1][0] + 0.012   # 限幅器有 6 ms 的前看延遲，再加渲染區塊
    assert _part(out, cut, 0.6).max() == 0


@pytest.mark.parametrize("phones", ["", "ok"], ids=["no-phones", "phones"])
@pytest.mark.parametrize("private", [False, True], ids=["turn-on", "turn-off"])
def test_loudness_change_when_switching_private_does_not_click(page, private, phones):
    """切換「原唱只給我聽」時，音量標準化的目標會跟著變（這裡差 3 dB）：要等舊的淡完、新的還沒開始才換。"""
    _open(page, {"lead": 0, "back": LEVEL, "inst": LEVEL}, phones=phones, private=private,
          song={"combo_lufs": {"111": -14, "011": -17}, "norm_target": -14, "norm_range": [-15, 12]})
    out, _ = _render(page, [[0, ["play"]], [0.3, ["lead-private"]]])
    before, after = _part(out, 0.1, 0.29).mean(), _part(out, 0.9, 0.99).mean()
    assert max(before, after) / min(before, after) == pytest.approx(10 ** (3 / 20), rel=0.02)   # 真的換了音量
    assert np.abs(np.diff(out)).max() < MAX_STEP


def test_private_lead_in_the_phones_does_not_click(page):
    """耳機接上之後：原唱只在耳機那一路，跳轉、暫停一樣淡入淡出。中途換組合（合音關掉），跳轉時耳機的音量也要跟著換。"""
    _open(page, LEAD_ONLY, phones="ok", private=True,
          song={"combo_lufs": {"011": -17, "001": -20}, "norm_target": -14, "norm_range": [-15, 12]})
    out, live = _render(page, [[0, ["play"]], [0.3, ["#vol-back=0"]], [0.35, ["ArrowLeft"]], [0.7, ["play"]]])
    assert np.abs(out).max() == 0
    x = page.phones
    assert _part(x, 0.6, 0.69).mean() / _part(x, 0.1, 0.29).mean() == pytest.approx(10 ** (3 / 20), rel=0.02)
    assert _part(x, 0.74, 0.99).max() == 0
    assert np.abs(np.diff(x)).max() < MAX_STEP
    assert live == 0


def test_private_lead_follows_the_loudness_target_while_playing(page):
    """播放中把合音拉掉，標準化的目標變了：耳機裡的原唱和伴奏一起慢慢跟上，不用等下次跳轉或播放。"""
    _open(page, LEAD_ONLY, phones="ok", private=True,
          song={"combo_lufs": {"011": -17, "001": -20}, "norm_target": -14, "norm_range": [-15, 12]})
    _render(page, [[0, ["play"]], [0.3, ["#vol-back=0"]]])
    x = page.phones
    assert _part(x, 0.97, 0.99).mean() / _part(x, 0.1, 0.29).mean() == pytest.approx(10 ** (3 / 20), rel=0.02)
    assert np.abs(np.diff(x)).max() < MAX_STEP


@pytest.mark.parametrize("phones", ["wait", "ok"])
def test_guide_stays_out_of_the_audience_when_private(page, phones):
    """「原唱只給我聽」時導引音也只給自己（說明頁的承諾）：耳機還沒接好就先不出聲。"""
    _open(page, dict.fromkeys(ALL, 0), phones=phones, private=True, guide=True)
    out, _ = _render(page, [[0, ["play"]]])
    assert np.abs(out).max() == 0
    assert (_part(page.phones, 0.1, 0.9).max() > 0.1) == (phones == "ok")


def test_guide_leaves_the_audience_the_moment_it_turns_private(page):
    _open(page, dict.fromkeys(ALL, 0), phones="wait", guide=True)
    out, _ = _render(page, [[0, ["play"]], [0.3, ["lead-private"]]])
    assert _part(out, 0.1, 0.29).max() > 0.1
    assert _part(out, 0.305, 0.99).max() == 0   # 導引音不經過限幅器，沒有前看延遲


@pytest.mark.parametrize("found", [True, False], ids=["found", "missing"])
@pytest.mark.parametrize("private", [False, True], ids=["from-button", "from-play"])
def test_turning_private_off_while_waiting_for_the_phones(page, private, found):
    """等耳機接好的時候又關掉：晚回來的結果作廢，耳機不播、不跳提示，也不會再重新開始播放一次。"""
    _open(page, ALL, phones="wait", private=private)
    page.evaluate("document.getElementById('play').click()")
    for _ in range(1 if private else 2):
        page.evaluate("document.getElementById('lead-private').click()")
    page.wait_for_timeout(100)
    before = page.evaluate("window.sources.length")
    page.evaluate("yes => window.phonesFound(yes)", found)
    page.wait_for_timeout(200)
    assert page.evaluate("[window.monPlays, window.sources.length]") == [0, before]
    assert "原唱" not in page.locator("#toast").inner_text()


def test_turning_private_off_while_the_phones_start(page):
    """耳機正要開始播的那一刻關掉：不能當成接好了，又重新開始播放一次。"""
    _open(page, ALL, phones="ok", private=True)
    page.evaluate("() => { HTMLMediaElement.prototype.play = () => new Promise(ok => { window.started = ok; }); }")
    page.evaluate("document.getElementById('play').click()")
    page.wait_for_function("!!window.started")
    page.evaluate("document.getElementById('lead-private').click()")
    page.wait_for_timeout(100)
    before = page.evaluate("window.sources.length")
    page.evaluate("window.started()")
    page.wait_for_timeout(200)
    assert page.evaluate("window.sources.length") == before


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
