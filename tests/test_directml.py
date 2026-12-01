"""第 8 批：標準分軌走 ONNX Runtime DirectML 的實驗開關（docs/batch8-plan.md）。"""

from __future__ import annotations

import contextlib
import importlib.util
import shutil
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DML = ["DmlExecutionProvider", "CPUExecutionProvider"]


@pytest.fixture
def ort(monkeypatch):
    """假的 onnxruntime：測試環境沒裝推論套件；available 決定有沒有 DirectML。"""
    mod = types.ModuleType("onnxruntime")
    mod.available = ["DmlExecutionProvider", "CPUExecutionProvider"]
    mod.get_available_providers = lambda: list(mod.available)
    monkeypatch.setitem(sys.modules, "onnxruntime", mod)
    monkeypatch.delenv("LEIHU_DIRECTML", raising=False)
    monkeypatch.delenv("LEIHU_CPU_WORKER", raising=False)
    return mod


def test_providers_off_by_default(ort):
    from leihu import directml
    assert directml.providers(["CPUExecutionProvider"]) is None


def test_providers_on(ort, monkeypatch, capsys):
    from leihu import directml
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    assert directml.providers(["CPUExecutionProvider"]) == DML
    assert "DirectML" in capsys.readouterr().out


def test_providers_cpu_worker_stays_cpu(ort, monkeypatch):
    """直播中、顯示卡卡住後的重做走 CPU 處理程式：不佔顯示卡。"""
    from leihu import directml
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    monkeypatch.setenv("LEIHU_CPU_WORKER", "1")
    assert directml.providers(["CPUExecutionProvider"]) is None


def test_providers_keeps_cuda(ort, monkeypatch):
    from leihu import directml
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    assert directml.providers(["CUDAExecutionProvider"]) is None


def test_providers_without_directml_package(ort, monkeypatch, capsys):
    """開關打開、但裝的不是 onnxruntime-directml：照 CPU 跑，log 說明原因。"""
    from leihu import directml
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    ort.available = ["AzureExecutionProvider", "CPUExecutionProvider"]
    assert directml.providers(["CPUExecutionProvider"]) is None
    assert "onnxruntime-directml" in capsys.readouterr().out


# ---- t_separate：載入模型時用的 provider

def _separate(monkeypatch, tmp_path, model: str = "UVR-MDX-NET-Inst_HQ_3.onnx") -> list:
    import gpu_worker as G

    seen = []

    class Sep:
        def __init__(self, **kw):
            self.model_instance = None
            self.onnx_execution_provider = ["CPUExecutionProvider"]   # audio-separator 沒有 CUDA 時選的

        def load_model(self, model_filename):
            seen.append(list(self.onnx_execution_provider))

        def separate(self, inp):
            return []

    mod = types.ModuleType("audio_separator.separator")
    mod.Separator = Sep
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", mod)
    P = types.SimpleNamespace(MODELS=tmp_path, SR=44100, MODEL_FILES={},
                              _sep_progress=lambda *a: contextlib.nullcontext(), _outputs=lambda o, d: o)
    G.t_separate(P, lambda *a: None, model, "in.wav", str(tmp_path), 2, False, "分離", 0.0, 1.0)
    return seen


def test_t_separate_unchanged_when_off(ort, monkeypatch, tmp_path):
    assert _separate(monkeypatch, tmp_path) == [["CPUExecutionProvider"]]


def test_t_separate_uses_directml_when_on(ort, monkeypatch, tmp_path):
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    assert _separate(monkeypatch, tmp_path) == [DML]


def test_t_separate_leaves_pytorch_models_alone(ort, monkeypatch, tmp_path, capsys):
    """高品質模型（.ckpt）走 PyTorch、不讀 onnx_execution_provider：不改、也不印「改用 DirectML」。"""
    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    seen = _separate(monkeypatch, tmp_path, "model_bs_roformer_ep_317_sdr_12.9755.ckpt")
    assert seen == [["CPUExecutionProvider"]]
    assert "DirectML" not in capsys.readouterr().out


# ---- 安裝程式：三個 onnxruntime 套件裝在同一個資料夾，裝之前全部移除

@pytest.fixture
def installer(tmp_path):
    """installer.py 載入時會在自己的資料夾開 logs/install.log：複製到暫存資料夾再載入，不寫到 repo。"""
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    shutil.copy2(ROOT / "requirements-win.txt", tmp_path / "requirements-win.txt")   # verify() 的修復讀版本
    spec = importlib.util.spec_from_file_location("installer_under_test", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    mod.LOG.close()


def _ort_calls(calls: list) -> list:
    return [c for c in calls if any(str(x).startswith("onnxruntime") for x in c)]


ALL_ORT = ("uninstall", "-y", "onnxruntime", "onnxruntime-gpu", "onnxruntime-directml")


@pytest.mark.parametrize("tag, pkg", [("cpu", "onnxruntime-directml"), ("cu128", "onnxruntime-gpu")])
def test_install_ort_removes_all_variants_first(installer, monkeypatch, tag, pkg):
    inst = installer
    calls = []
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    assert inst.install_ort(tag) is True
    assert calls == [ALL_ORT, ("install", "--force-reinstall", "--no-deps", f"{pkg}=={inst.ORT_VERSION}")]


def test_install_packages_ends_with_install_ort(installer, monkeypatch):
    inst = installer
    calls = []
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    monkeypatch.setattr(inst, "installed_versions", lambda: {})
    assert inst.install_packages("cpu") is True
    assert _ort_calls(calls) == [ALL_ORT, ("install", "--force-reinstall", "--no-deps",
                                           f"onnxruntime-directml=={inst.ORT_VERSION}")]


def test_verify_repair_removes_all_variants(installer, monkeypatch, tmp_path):
    """人聲分離檢查失敗時的自動修復：原本是另一個 onnxruntime 套件也不會混裝。"""
    inst = installer
    calls = []
    failed = []
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    monkeypatch.setattr(inst, "models_root", lambda: tmp_path)

    def probe(code, *a, **k):
        if "audio_separator" in code and not failed:
            failed.append(1)
            return False, "DLL load failed"
        return True, "ok"
    monkeypatch.setattr(inst, "probe", probe)
    inst.verify("cpu")
    assert _ort_calls(calls) == [ALL_ORT, ("install", "--force-reinstall", "--no-deps",
                                           f"onnxruntime-directml=={inst.ORT_VERSION}")]
