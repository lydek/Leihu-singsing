"""匯出人聲與限幅器：低切在對齊音量之前、立體聲殘響、殘響尾音、限幅器只在峰值後放開。"""

from __future__ import annotations

import json
import sys

import numpy as np
import pytest

SR = 48000


@pytest.fixture
def share_module(app_module):
    import share

    return share


def _voice(seconds=2.0):
    t = np.arange(int(SR * seconds)) / SR
    return (0.1 * np.sin(2 * np.pi * 220 * t) * (1 + 0.8 * np.sin(2 * np.pi * 1.5 * t))).astype(np.float32)


def _take(d, voc, start=0.0):
    import soundfile as sf

    (d / "takes").mkdir(exist_ok=True)
    (d / "takes" / "t1.json").write_text(json.dumps({"status": "done", "acc": 1.0, "start": start}), "utf-8")
    sf.write(str(d / "takes" / "t1.wav"), voc, SR, subtype="FLOAT")


def test_export_without_pedalboard_has_no_reverb_tail(share_module, tmp_path, monkeypatch):
    """沒裝 pedalboard：不做美化、殘響，照樣能匯出，也不能多出 1.5 秒的空白尾音。"""
    monkeypatch.setitem(sys.modules, "pedalboard", None)
    _take(tmp_path, _voice(1.0), start=1.0)
    assert share_module.vocal_track(tmp_path, "t1", {"reverb": "hall"}, SR, 10 * SR).shape == (10 * SR,)
    z = np.zeros((2, 10 * SR), np.float32)
    monkeypatch.setattr(share_module, "_stems", lambda d, info: (z, z, SR, 0, 1.0))
    y, _, timing = share_module.mix_take(tmp_path, "t1", {"range": "take", "reverb": "light"})
    assert y.shape == (2, SR) and timing["dur"] == pytest.approx(1.0) and np.abs(y).max() > 0.1
