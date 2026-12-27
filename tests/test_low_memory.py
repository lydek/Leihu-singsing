"""省記憶體模式（設定 low_memory，預設關）。

- 關：行為和原本完全一樣（Whisper 照 device="auto"、compute_type="default"；分離照用 ONNX Runtime 的記憶體池）；
- 開：分離時這次載入的 ONNX 模型不用 CPU 記憶體池（結果逐位元相同，峰值少 1.2～1.6 GB）；
  沒有 NVIDIA（CTranslate2 看不到 CUDA 裝置）時 Whisper 直接用 int8（峰值少約 1.6 GB，難唱的歌可能漏幾句）。
"""

from __future__ import annotations

import contextlib
import sys
import types

import numpy as np
import pytest
import soundfile as sf

CPU = ["CPUExecutionProvider"]


def test_default_off_and_saved_by_settings(app_module):
    import pipeline as P

    assert P.DEFAULT_CONFIG["low_memory"] is False
    c = app_module.app.test_client()
    assert c.get("/api/config").get_json()["low_memory"] is False
    try:
        assert c.post("/api/config", json={"low_memory": True}).get_json()["low_memory"] is True
        assert P.load_config()["low_memory"] is True
    finally:   # app_module 整個測試共用同一份資料夾：還原，不影響後面的測試
        c.post("/api/config", json={"low_memory": False})


# ---------------------------------------------------------------- Whisper


@pytest.mark.parametrize("low, cuda, want", [
    (False, 0, ("auto", "default")),   # 關：照原本
    (True, 0, ("cpu", "int8")),        # 開、沒有 NVIDIA：直接 int8
    (True, 1, ("auto", "default")),    # 開、有 NVIDIA：照用顯示卡
])
def test_whisper_model_low_memory(monkeypatch, app_module, low, cuda, want):
    import pipeline as P

    seen = []

    class Model:
        def __init__(self, name, device, compute_type, download_root):
            seen.append((device, compute_type))
            self.model = types.SimpleNamespace(device="cpu")   # 不是 cuda：不會再試算一小段

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: cuda))
    P._whisper_model({"low_memory": low})
    assert seen == [want]


def test_whisper_model_low_memory_load_fails_once(monkeypatch, app_module):
    """開、沒有 NVIDIA：本來就直接用 CPU int8，載入失敗（離線、模型壞掉）只試一次就告訴使用者，不重試一樣的載入。"""
    import pipeline as P

    seen = []

    class Model:
        def __init__(self, name, device, compute_type, download_root):
            seen.append((device, compute_type))
            raise OSError("offline")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 0))
    with pytest.raises(P.UserError):
        P._whisper_model({"low_memory": True})
    assert seen == [("cpu", "int8")]


# ---------------------------------------------------------------- 分離


def _fake_ort():
    """假的 onnxruntime（測試環境沒裝推論套件）：記下建 session 時記憶體池開不開。"""
    mod = types.ModuleType("onnxruntime")

    class SessionOptions:
        def __init__(self):
            self.enable_cpu_mem_arena = True   # ONNX Runtime 的預設

    class InferenceSession:
        def __init__(self, path, providers=None, sess_options=None):
            self.arena = (sess_options or SessionOptions()).enable_cpu_mem_arena

    mod.SessionOptions, mod.InferenceSession = SessionOptions, InferenceSession
    return mod


def _t_separate(tmp, lean):
    """假的 audio-separator：load_model 和真的一樣用 ort.InferenceSession(..., sess_options=...) 建 session。"""
    import gpu_worker as G

    made = []

    class Sep:
        def __init__(self, **kw):
            self.model_instance = None
            self.onnx_execution_provider = list(CPU)

        def load_model(self, model_filename):
            import onnxruntime as ort
            made.append(ort.InferenceSession(model_filename, providers=self.onnx_execution_provider,
                                             sess_options=ort.SessionOptions()))

        def separate(self, inp):
            return []

    sep = types.ModuleType("audio_separator.separator")
    sep.Separator = Sep
    P = types.SimpleNamespace(MODELS=tmp, SR=44100, HQ_VOCAL_ANVUEW="hq.ckpt", _sep_progress=lambda *a: contextlib.nullcontext(),
                              _outputs=lambda o, d: o)
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
        mp.setitem(sys.modules, "audio_separator.separator", sep)
        G.t_separate(P, lambda *a: None, "UVR-MDX-NET-Inst_HQ_3.onnx", "in.wav", str(tmp), 2, False, "分離", 0.0, 1.0,
                     lean=lean)
    return made


def test_t_separate_low_memory_turns_off_arena_only_for_that_load(tmp_path, monkeypatch):
    """開：這次載入的 session 不用記憶體池，載入完 ort.InferenceSession 換回原本的（子程式還會做別的工作）；
    下一次沒開就照用記憶體池。"""
    mod = _fake_ort()
    monkeypatch.setitem(sys.modules, "onnxruntime", mod)
    monkeypatch.delenv("LEIHU_DIRECTML", raising=False)
    orig = mod.InferenceSession
    assert [s.arena for s in _t_separate(tmp_path, True)] == [False]
    assert mod.InferenceSession is orig
    assert [s.arena for s in _t_separate(tmp_path, False)] == [True]


@pytest.mark.parametrize("low", [False, True])
def test_separate_uvr_passes_low_memory_to_both_models(app_module, monkeypatch, tmp_path, low):
    """人聲分離和主唱分離兩個模型都照設定傳 lean 給子程式。"""
    import pipeline as P

    seen = []

    class Stop(Exception):
        pass

    def separate(model, inp, tmp, overlap, autocast, label, report, start, span, cpu=False, lean=False):
        seen.append((model, lean))
        if model == "k.onnx":
            raise Stop   # 只看參數，不往下做
        out = []
        for kind in ("Vocals", "Instrumental"):
            p = tmp / f"{model}_({kind}).wav"
            p.write_bytes(b"")
            out.append(p)
        return out

    sf.write(str(tmp_path / "mix.flac"), np.zeros((441, 2)), 44100)
    for name, value in (("_separate", separate), ("ensure_model", lambda *a, **k: None),
                        ("vocal_model", lambda cfg: "v.onnx"), ("karaoke_model", lambda cfg: "k.onnx"),
                        ("_autocast_ok", lambda: False)):
        monkeypatch.setattr(P, name, value)
    with pytest.raises(Stop):
        P.separate_uvr(tmp_path, {"low_memory": low}, lambda *a: None)
    assert seen == [("v.onnx", low), ("k.onnx", low)]
