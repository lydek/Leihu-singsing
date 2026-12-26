"""第 8 批：標準分軌走 ONNX Runtime DirectML 的實驗開關。"""

from __future__ import annotations

import contextlib
import io
import sys
import types
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

DML = ["DmlExecutionProvider", "CPUExecutionProvider"]


CPU = ["CPUExecutionProvider"]
flag = st.sampled_from([None, "", "0", "1", "true", " 1"])          # LEIHU_DIRECTML
cpu_worker = st.sampled_from([None, "", "1"])                       # LEIHU_CPU_WORKER（gpu_worker 只設 "1"）
providers_now = st.one_of(st.just(CPU), st.none(), st.lists(st.sampled_from(
    ["CPUExecutionProvider", "CUDAExecutionProvider", "DmlExecutionProvider", "AzureExecutionProvider"]), max_size=3))
has_dml = st.booleans()                                             # 裝的是不是 onnxruntime-directml


@contextlib.contextmanager
def env(flag_v, worker_v, dml: bool):
    """假的 onnxruntime（測試環境沒裝推論套件）和兩個環境變數；Hypothesis 每個例子都重設，不用函式範圍的 fixture。"""
    mod = types.ModuleType("onnxruntime")
    mod.get_available_providers = lambda: (["DmlExecutionProvider"] if dml else ["AzureExecutionProvider"]) + CPU
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, "onnxruntime", mod)
        for k, v in (("LEIHU_DIRECTML", flag_v), ("LEIHU_CPU_WORKER", worker_v)):
            if v is None:
                mp.delenv(k, raising=False)
            else:
                mp.setenv(k, v)
        yield


def directml_wanted(flag_v, worker_v, current, dml: bool) -> bool:
    """規格：開關剛好是 "1"、不是 CPU 處理程式（直播中、顯示卡卡住後的重做）、audio-separator 選的是純 CPU
    （有 CUDA 就不動）、而且裝的是 onnxruntime-directml，才改走 DirectML。"""
    return flag_v == "1" and not worker_v and list(current or []) == CPU and dml


@given(flag, cpu_worker, providers_now, has_dml)
@example(None, None, CPU, True)                       # 預設關
@example("1", None, CPU, True)                        # 打開
@example("0", None, CPU, True)                        # "0" 不算打開
@example("true", None, CPU, True)                     # 只有剛好 "1" 才算
@example("1", "1", CPU, True)                         # CPU 處理程式照舊用 CPU
@example("1", None, ["CUDAExecutionProvider", "CPUExecutionProvider"], True)  # 有 NVIDIA 時不動
@example("1", None, CPU, False)                       # 沒裝 DirectML 版
def test_providers_spec(flag_v, worker_v, current, dml):
    from leihu import directml
    with env(flag_v, worker_v, dml), contextlib.redirect_stdout(io.StringIO()):
        got = directml.providers(current)
    assert got == (DML if directml_wanted(flag_v, worker_v, current, dml) else None)


def test_providers_returns_a_copy():
    from leihu import directml
    with env("1", None, True), contextlib.redirect_stdout(io.StringIO()):
        directml.providers(CPU).append("x")
        assert directml.providers(CPU) == DML


@pytest.mark.parametrize("dml, words", [(True, "標準分軌改用 DirectML"), (False, "onnxruntime-directml")])
def test_providers_log(capsys, dml, words):
    """開關打開時 log 說明結果：改用 DirectML，或裝的不是 DirectML 版所以照舊用 CPU。"""
    from leihu import directml
    with env("1", None, dml):
        directml.providers(CPU)
    assert words in capsys.readouterr().out


# ---- t_separate：載入模型時用的 provider

model_name = st.tuples(
    st.sampled_from(["UVR-MDX-NET-Inst_HQ_3", "UVR_MDXNET_KARA_2", "model_bs_roformer_ep_317_sdr_12.9755", "x.onnx"]),
    st.sampled_from([".onnx", ".ONNX", ".Onnx", ".ckpt", ".pth", ".yaml", ".onnx.bak", ""]),
).map("".join)


def _separate(tmp: Path, model: str) -> tuple[list, str]:
    import gpu_worker as G

    seen = []

    class Sep:
        def __init__(self, **kw):
            self.model_instance = None
            self.onnx_execution_provider = list(CPU)   # audio-separator 沒有 CUDA 時選的

        def load_model(self, model_filename):
            seen.append(list(self.onnx_execution_provider))

        def separate(self, inp):
            return []

    mod = types.ModuleType("audio_separator.separator")
    mod.Separator = Sep
    P = types.SimpleNamespace(MODELS=tmp, SR=44100, MODEL_FILES={}, HQ_VOCAL_ANVUEW="hq.ckpt",
                              _sep_progress=lambda *a: contextlib.nullcontext(), _outputs=lambda o, d: o)
    out = io.StringIO()
    with pytest.MonkeyPatch.context() as mp, contextlib.redirect_stdout(out):
        mp.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
        mp.setitem(sys.modules, "audio_separator.separator", mod)
        G.t_separate(P, lambda *a: None, model, "in.wav", str(tmp), 2, False, "分離", 0.0, 1.0)
    return seen, out.getvalue()


@settings(deadline=None)   # 第一個例子要 import gpu_worker
@given(model_name, st.sampled_from([None, "1"]))
@example("UVR-MDX-NET-Inst_HQ_3.onnx", None)                        # 開關關著不改
@example("UVR-MDX-NET-Inst_HQ_3.onnx", "1")                         # 打開改成 DirectML
@example("model_bs_roformer_ep_317_sdr_12.9755.ckpt", "1")          # 高品質模型走 PyTorch：不改、不印
def test_t_separate_only_switches_onnx_models(tmp_path_factory, model, flag_v):
    with env(flag_v, None, True):
        seen, log = _separate(tmp_path_factory.getbasetemp(), model)
    switched = flag_v == "1" and model.lower().endswith(".onnx")
    assert seen == [DML if switched else CPU]
    assert ("DirectML" in log) == switched
