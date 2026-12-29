"""review-refactor-dimensions.md T6：匯出混音（/api/songs/<sid>/mixdown）真的混出來的結果。

不跑 ffmpeg：一律匯出 wav。分軌是低取樣率的常數訊號（每軌一個固定值），
混音結果＝各軌值 × 增益（0–2）加總 × 音量標準化 × 峰值限制，算得出來。
LIANTAI_NO_JOBS=1 時 Jobs 只排隊：從 jobs.pending 取出排隊的函式自己執行。
"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest

SID = "mixtest001"
SR = 8000
N = 4000
CEIL = 10 ** (-1 / 20)   # peak_limit 預設上限 -1 dBFS
TOL = 2e-3               # 16 位元量化 ＋ 浮點誤差


def _write_stems(P, base, lead=0.0, back=0.0, inst=0.0, n=N):
    for name, v in (("lead", lead), ("back", back), ("inst", inst)):
        P.save_stem(base, name, np.full((2, n), v, np.float32), SR)


@pytest.fixture
def song(app_module):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "title": "測試歌", "steps": {"import": True, "separate": True}}),
                                 "utf-8")
    _write_stems(P, d, lead=0.1, back=0.2, inst=0.3)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def export(song, monkeypatch, app_module):
    """export(vol, query="", **body)：送出匯出、執行排隊的混音，回傳 (回應, 輸出的音訊 (聲道, 取樣數), 取樣率)。"""
    import soundfile as sf

    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    monkeypatch.setattr(common.jobs, "_on_cancel", {})   # 排隊時登記的收尾：直接執行工作不會清掉
    client = app_module.app.test_client()

    def run(vol=None, query="", **body):
        common.jobs.pending.clear()
        r = client.post(f"/api/songs/{SID}/mixdown{query}", json={"vol": vol or {}, "fmt": "wav", **body})
        if r.status_code != 200:
            return r, None, None
        (_, fn), = common.jobs.pending
        fn(lambda *a: None)
        y, sr = sf.read(r.get_json()["file"], dtype="float32", always_2d=True)
        return r, y.T, sr

    return run   # 輸出檔在暫存的下載資料夾，測試結束一起清掉


def _level(y):
    return round(float(y.mean()), 3)


def test_default_gains_sum_all_stems(export):
    r, y, sr = export()
    assert sr == SR and y.shape == (2, N)
    assert _level(y) == pytest.approx(0.6, abs=TOL)   # 0.1 ＋ 0.2 ＋ 0.3
    assert r.get_json()["file"].endswith("_混音_原調.wav")


def test_stem_gains_scale_each_stem(export):
    _, y, _ = export({"lead": 2, "back": 0.5, "inst": 1})
    assert _level(y) == pytest.approx(0.2 + 0.1 + 0.3, abs=TOL)   # 增益 2 的上限值照樣套用


def test_gain_is_clamped_to_0_and_2(export):
    _, y, _ = export({"lead": 5, "back": 0, "inst": 0})
    assert _level(y) == pytest.approx(0.2, abs=TOL)   # 5 → 2：0.1 × 2
    _, y, _ = export({"lead": -3, "back": 1, "inst": 0})
    assert _level(y) == pytest.approx(0.2, abs=TOL)   # 負數 → 0：主唱不進混音


def test_negative_volumes_count_as_muted(export):
    r, _, _ = export({"lead": -1, "back": -2, "inst": -0.5})
    assert r.status_code == 400 and "靜音" in r.get_json()["error"]   # 負數先夾成 0：全部都是靜音


def test_none_or_zero_volume_is_muted(export):
    _, y, _ = export({"lead": None, "back": 0, "inst": 1})
    assert _level(y) == pytest.approx(0.3, abs=TOL)   # `or 0`：None 也是靜音，不是預設的 1


def test_muted_stem_is_not_read_and_does_not_trim(song, export):
    import pipeline as P

    P.save_stem(song, "back", np.full((2, N // 2), 0.2, np.float32), SR)   # 靜音的那軌比較短
    _, y, _ = export({"back": 0})
    assert y.shape[1] == N and _level(y) == pytest.approx(0.4, abs=TOL)   # 長度不被靜音的軌截短
    _, y, _ = export({})
    assert y.shape[1] == N // 2   # 有開的軌，長度取最短的


def test_without_lead_is_named_instrumental(export):
    r, y, _ = export({"lead": 0})
    assert _level(y) == pytest.approx(0.5, abs=TOL)
    assert "_伴奏_" in r.get_json()["file"]
    r, _, _ = export({"lead": 0.01})
    assert "_混音_" in r.get_json()["file"]   # 主唱只要不是 0 就算混音


def test_all_muted_is_rejected(export):
    r, y, _ = export({"lead": 0, "back": 0, "inst": 0})
    assert r.status_code == 400 and y is None
    assert "靜音" in r.get_json()["error"]


def test_mono_stem_becomes_stereo(song, export):
    import pipeline as P

    P.write_wav(song / "inst.wav", np.full(N, 0.3, np.float32), SR)   # 單聲道的舊分軌
    (song / "inst.flac").unlink()
    _, y, _ = export({"lead": 0, "back": 0})
    assert y.shape == (2, N)
    assert _level(y[0:1]) == _level(y[1:2]) == pytest.approx(0.3, abs=TOL)


def test_peak_limit_keeps_output_under_ceiling(song, export):
    import pipeline as P

    _write_stems(P, song, lead=0.9, back=0.0, inst=0.9)   # 加起來 1.8，沒限制會削波成 1.0
    _, y, _ = export()
    assert np.abs(y).max() <= CEIL + 1e-3
    assert np.abs(y).max() > CEIL - 0.02   # 只壓到上限，不是整個壓扁


def test_peak_limit_leaves_quiet_mix_untouched(export):
    _, y, _ = export()
    assert np.abs(y).max() == pytest.approx(0.6, abs=TOL)   # 沒超過上限：原樣


def _set_meta(song, **kw):
    m = json.loads((song / "meta.json").read_text("utf-8"))
    m.update(kw)
    (song / "meta.json").write_text(json.dumps(m), "utf-8")


def test_norm_applies_gain_only_when_asked(song, export):
    import pipeline as P

    _set_meta(song, lufs=-26.0)   # 比目標 -16 小聲 10 dB
    assert P.norm_gain_db(P.read_meta(song)) == 10.0
    _, y, _ = export({"lead": 1, "back": 0, "inst": 0})
    assert _level(y) == pytest.approx(0.1, abs=TOL)   # 沒要 norm：不動
    _, y, _ = export({"lead": 1, "back": 0, "inst": 0}, norm=True)
    assert _level(y) == pytest.approx(0.1 * 10 ** (10 / 20), abs=TOL)


def test_norm_uses_combo_loudness_of_open_stems(song, export):
    _set_meta(song, lufs=-26.0, combo_lufs={"011": -20.0})   # 沒有主唱的組合：差 4 dB
    _, y, _ = export({"lead": 0, "back": 1, "inst": 1}, norm=True)
    assert _level(y) == pytest.approx(0.5 * 10 ** (4 / 20), abs=TOL)
    _, y, _ = export({"lead": 0.4, "back": 1, "inst": 1}, norm=True)   # 主唱 < 0.5 還是算關著
    assert _level(y) == pytest.approx((0.04 + 0.5) * 10 ** (4 / 20), abs=TOL)


def test_equally_loud_stems_always_give_the_same_loudness():
    """主唱和合音一樣大聲時選哪一軌要固定：以前看字串雜湊，重開程式後匯出的音量會不一樣。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = ("import pipeline as P; print(P._combo_key({'100': -10.0, '010': -10.0, '001': -25.0},"
            " {'lead': 0.45, 'back': 0.45, 'inst': 1}))")
    got = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parents[1],
                          env={**os.environ, "PYTHONHASHSEED": str(s)}).stdout.split()[-1] for s in (1, 3)}
    assert got == {"101"}


@pytest.mark.parametrize(("gains", "key"), [
    ({"lead": 0, "back": 1, "inst": 0.5}, "011"),
    ({"lead": 0, "back": 1, "inst": 0.45}, "011"),    # 伴奏還是比合音大聲很多：不能只照合音加到上限（以前從 -1 dB 跳到 +24 dB）
    ({"lead": 0, "back": 1, "inst": 0}, "010"),       # 真的只聽合音：照合音補
    ({"lead": 0.25, "back": 0.9, "inst": 1}, "011"),  # 導唱：主唱只是小聲帶著，和以前一樣不算
    ({"lead": 0, "back": 1, "inst": 0.01}, "011"),    # 伴奏拉到很低也一樣：中途換成照合音的話，伴奏拉低反而變大聲
    ({"lead": 0.45, "back": 1, "inst": 0.45}, "011"),   # 伴奏算進去就夠了，主唱沒有更大聲
    ({"lead": 0.4, "back": 0.4, "inst": 0.4}, "000"),  # 都低於一半：和以前一樣照整首
])
def test_quiet_stem_does_not_set_the_loudness_while_a_louder_one_is_turned_down(gains, key):
    """和前端 comboKey 相同的案例：frontend/scripts/check-engine.mts。"""
    import pipeline as P

    combo = {"100": -15.0, "010": -45.0, "001": -15.2, "110": -15.0, "101": -12.1, "011": -15.0, "111": -12.0}
    assert P._combo_key(combo, gains) == key
    if key == "011":
        assert P.norm_gain_db({"combo_lufs": combo}, gains) == -1.0


def test_norm_boost_is_capped_at_24_db(song, export):
    import pipeline as P

    _write_stems(P, song, lead=0.1, back=0.2, inst=0.003)   # 小聲到加 24 dB 也碰不到限峰值，上限才看得出來
    _set_meta(song, lufs=-40.0)   # 差 26 dB，只加 24 dB（2.4.5 起，以前是 12）
    _, y, _ = export({"lead": 0, "back": 0, "inst": 1}, norm=True)
    assert _level(y) == pytest.approx(0.003 * 10 ** (24 / 20), abs=TOL)


def test_norm_boost_is_still_limited(song, export):
    _set_meta(song, lufs=-40.0)   # 最多加 12 dB（約 3.98 倍）
    _, y, _ = export({"lead": 0, "back": 0, "inst": 1}, norm=True)
    assert np.abs(y).max() <= CEIL + 1e-3   # 0.3 × 3.98 ＝ 1.19，要被限幅壓回上限


def test_uses_key_variant_stems_and_names_key_and_speed(song, export):
    import pipeline as P

    vd = P.variant_dir(song, -3, 0.8)
    vd.mkdir()
    _write_stems(P, vd, lead=0.05, back=0.05, inst=0.05)
    r, y, _ = export(query="?key=-3&speed=0.8")
    assert _level(y) == pytest.approx(0.15, abs=TOL)   # 用 KEY 版本的分軌，不是原調的
    assert r.get_json()["file"].endswith("_混音_KEY-3_80%.wav")


def test_variant_not_ready_is_rejected(export):
    r, _, _ = export(query="?key=4")
    assert r.status_code == 400 and "還沒準備好" in r.get_json()["error"]


def test_mp3_name_and_reservation_released_after_run(song, monkeypatch, app_module):
    import pipeline as P
    import share
    from leihu.web import common

    monkeypatch.setattr(common.jobs, "state", {})
    monkeypatch.setattr(common.jobs, "pending", [])
    monkeypatch.setattr(common.jobs, "_on_cancel", {})   # 排隊時登記的收尾：直接執行工作不會清掉
    monkeypatch.setattr(share, "export_audio", lambda y, sr, out: out.write_bytes(b"x"))   # 不跑 ffmpeg
    r = app_module.app.test_client().post(f"/api/songs/{SID}/mixdown", json={})
    out = P.Path(r.get_json()["file"])
    assert out.suffix == ".mp3" and out in P.RESERVED_EXPORTS   # 預設 mp3；排隊時名字先保留
    (_, fn), = common.jobs.pending
    fn(lambda *a: None)
    assert out.exists() and out not in P.RESERVED_EXPORTS   # 寫完釋放保留
