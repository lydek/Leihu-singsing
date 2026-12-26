"""降記憶體第 1 批：只改記憶體用法，輸出要和改之前逐位元相同。

- write_wav 分塊截斷寫入：和原本整首 np.clip 再 sf.write 寫出的檔案逐位元組相同；
- 主唱補回（fix_lead_gaps、undo_misplaced_lead）原地運算：和原本的 lead + back * g、back * (1 - g) 逐位元相同；
- step_variant 哪一軌先做完就先接回、寫檔：和全部做完再一起接回寫出的檔案逐位元組相同；
  第一軌不等另外兩軌就寫檔；中途停止或某段出錯時版本不算完成，下次只補沒寫到的軌。
"""

from __future__ import annotations

import json
import random
import shutil
import time

import numpy as np
import pytest
import soundfile as sf

# ---------------------------------------------------------------- step_variant

SID = "membatch1"


@pytest.fixture
def song(app_module, monkeypatch):
    import pipeline as P

    d = P.LIB / SID
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": SID, "steps": {"import": True, "separate": True}}), "utf-8")
    rng = np.random.default_rng(2)
    for name in ("lead", "back", "inst", "mix"):
        P.save_stem(d, name, (0.3 * rng.standard_normal((2, 20 * P.SR + 123))).astype(np.float32))   # 每軌 4 段
    monkeypatch.setattr(P, "live_status", lambda *a: {"hold": False})
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _fake_piece(y, sr, key, speed, a, b):
    """代替移調：結果只跟輸入有關；隨機等一下，讓各段完成的順序打亂。"""
    time.sleep(random.random() * 0.02)  # noqa: S311  只用來打亂完成順序，和加密無關
    sa, sb = max(0, a - sr), min(y.shape[1], b + sr)
    return y[:, sa:sb] * np.float32(0.9) + np.float32(key * 1e-3), sa


def test_step_variant_same_files_as_join_all_at_end(song, monkeypatch, tmp_path):
    import pipeline as P

    monkeypatch.setattr(P, "shift_piece", _fake_piece)
    P.step_variant(song, 2, 1.0, lambda *a: None)
    vd = P.variant_dir(song, 2, 1.0)
    assert P.variant_ready(song, 2, 1.0)
    for stem in P.STEMS:   # 改之前：全部段落做完，再依序接回、寫檔
        y, sr = sf.read(str(P.stem_path(song, stem)), dtype="float32", always_2d=True)
        y = np.ascontiguousarray(y.T)
        parts = P.shift_parts(y.shape[1], sr)
        want = tmp_path / f"{stem}{P.STEM_EXT}"
        P.write_wav(want, P.join_pieces([_fake_piece(y, sr, 2, 1.0, a, b) for a, b in parts], parts, y.shape[1], sr, 1.0), sr)
        assert P.stem_path(vd, stem).read_bytes() == want.read_bytes(), stem
