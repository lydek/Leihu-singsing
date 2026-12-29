"""第 8 批 8c：AMD 顯示卡實驗（PyTorch ROCm＋CTranslate2 ROCm）。

規則：ROCm 環境裡，載過 torch 的行程不在 CPU 上跑 CTranslate2（OpenMP #15 會中止整個行程），
CPU 的歌詞辨識交給不載 torch 的 WHISPER_CPU_POOL；NVIDIA、CPU 版完全照舊。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from leihu import rocm

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def on(monkeypatch):
    """假裝裝的是 ROCm 版 torch。"""
    monkeypatch.setattr(rocm, "active", lambda: True)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setattr(rocm, "active", lambda: False)


@pytest.fixture
def torch_loaded(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))


@pytest.fixture
def torch_restored(monkeypatch):
    """worker_setup 會直接改 sys.modules["torch"]：先登記，測試結束還原。"""
    monkeypatch.setitem(sys.modules, "torch", sys.modules.get("torch", types.ModuleType("torch")))


# ---------------------------------------------------------------- 判斷 ROCm 環境


@given(st.from_regex(r"\A[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{1,2}\Z"),
       st.one_of(st.none(), st.sampled_from(["cpu", "cu126", "cu128", "rocm10.2.0", "rocm6.4", "xpu"])))
@example("2.15.0", "rocm10.2.0")
@example("2.11.0", "cu128")
@example("2.11.0", "cpu")
def test_active_only_for_rocm_torch(base, local):
    import importlib.metadata as md

    ver = base + (f"+{local}" if local else "")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(md, "version", lambda name: ver)
        rocm.active.cache_clear()
        try:
            assert rocm.active() is bool(local and local.startswith("rocm"))
        finally:
            rocm.active.cache_clear()


def test_active_false_without_torch(monkeypatch):
    import importlib.metadata as md

    def missing(name):
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr(md, "version", missing)
    rocm.active.cache_clear()
    try:
        assert rocm.active() is False
    finally:
        rocm.active.cache_clear()


def test_dirs_live_with_the_python_not_root():
    """沙盒只把程式碼複製到暫存的 app/ 當 ROOT：放在 ROOT 底下的話沙盒裡找不到。"""
    assert rocm.CT2_DIR.parent == Path(sys.prefix)
    assert rocm.CHOICE_FILE.parent == Path(sys.prefix)


# ---------------------------------------------------------------- 子程式設定


def _setup_env(monkeypatch, tmp_path, *, cpu=False, notorch=False, ct2=True):
    for k in ("CT2_CUDA_ALLOCATOR", "LEIHU_CPU_WORKER", "LEIHU_NO_TORCH"):
        monkeypatch.delenv(k, raising=False)
    if cpu:
        monkeypatch.setenv("LEIHU_CPU_WORKER", "1")
    if notorch:
        monkeypatch.setenv("LEIHU_NO_TORCH", "1")
    d = tmp_path / "rocm-ct2"
    if ct2:
        d.mkdir()
    monkeypatch.setattr(rocm, "CT2_DIR", d)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return d


def test_worker_setup_gpu_worker(on, monkeypatch, tmp_path, torch_restored):
    d = _setup_env(monkeypatch, tmp_path)
    rocm.worker_setup()
    rocm.worker_setup()   # 沙盒會在 serve 之前先呼叫一次
    assert os.environ["CT2_CUDA_ALLOCATOR"] == "cub_caching"
    os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")   # serve 原本那行
    assert os.environ["CT2_CUDA_ALLOCATOR"] == "cub_caching"
    assert sys.path[0] == str(d) and sys.path.count(str(d)) == 1
    assert sys.modules["torch"] is not None


def test_worker_setup_cpu_worker_keeps_site_packages_ct2(on, monkeypatch, tmp_path, torch_restored):
    d = _setup_env(monkeypatch, tmp_path, cpu=True)
    rocm.worker_setup()
    assert str(d) not in sys.path


def test_worker_setup_missing_dir(on, monkeypatch, tmp_path, torch_restored):
    d = _setup_env(monkeypatch, tmp_path, ct2=False)
    rocm.worker_setup()
    assert str(d) not in sys.path


def test_worker_setup_no_torch_blocks_import(on, monkeypatch, tmp_path, torch_restored):
    _setup_env(monkeypatch, tmp_path, cpu=True, notorch=True)
    rocm.worker_setup()
    assert sys.modules["torch"] is None
    with pytest.raises(ImportError):
        import torch  # noqa: F401
    assert not rocm.torch_loaded()


def test_worker_setup_off_changes_nothing(off, monkeypatch, tmp_path, torch_restored):
    d = _setup_env(monkeypatch, tmp_path)
    before = list(sys.path)
    rocm.worker_setup()
    assert "CT2_CUDA_ALLOCATOR" not in os.environ
    assert sys.path == before and str(d) not in sys.path


# ---------------------------------------------------------------- guard


def test_guard_only_when_rocm_and_torch_loaded(monkeypatch):
    for active, torch_mod, raises in ((True, types.ModuleType("torch"), True), (True, None, False),
                                      (False, types.ModuleType("torch"), False)):
        monkeypatch.setattr(rocm, "active", lambda a=active: a)
        monkeypatch.setitem(sys.modules, "torch", torch_mod)
        if raises:
            with pytest.raises(rocm.CpuWhisperNeeded):
                rocm.guard_cpu_whisper()
        else:
            rocm.guard_cpu_whisper()
    assert not issubclass(rocm.CpuWhisperNeeded, RuntimeError)   # 不會被 except RuntimeError 的退回吃掉


# ---------------------------------------------------------------- pipeline._whisper_model


def _fake_whisper(monkeypatch, cuda=1, load_fails=False):
    seen = []

    class Model:
        def __init__(self, name, device, compute_type, download_root):
            seen.append((device, compute_type))
            if device == "auto" and load_fails:
                raise RuntimeError("hipErrorNoBinaryForGpu")
            self.model = types.SimpleNamespace(device="cpu")   # 不是 cuda：不試算

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: cuda))
    return seen


def test_whisper_model_no_rocm_ct2_in_gpu_worker(on, torch_loaded, monkeypatch, app_module):
    """顯示卡子程式沒載到 ROCm 版 CTranslate2：建任何模型之前就丟出，交給主程式改派。"""
    import pipeline as P

    seen = _fake_whisper(monkeypatch, cuda=0)
    with pytest.raises(rocm.NoGpuCt2):
        P._whisper_model({})
    assert seen == []


def test_whisper_model_no_cpu_fallback_in_torch_process(on, torch_loaded, monkeypatch, app_module, capsys):
    import pipeline as P

    seen = _fake_whisper(monkeypatch, cuda=1, load_fails=True)
    with pytest.raises(rocm.CpuWhisperNeeded):
        P._whisper_model({})
    assert seen == [("auto", "default")]


def test_whisper_model_off_falls_back_as_before(off, torch_loaded, monkeypatch, app_module, capsys):
    import pipeline as P

    seen = _fake_whisper(monkeypatch, cuda=0, load_fails=True)
    P._whisper_model({})
    assert seen == [("auto", "default"), ("cpu", "int8")]


def test_whisper_model_cpu_int8(off, monkeypatch, app_module):
    import pipeline as P

    seen = _fake_whisper(monkeypatch)
    P._whisper_model({}, cpu_int8=True)
    assert seen == [("cpu", "int8")]


def test_no_torch_worker_builds_cpu_model(on, monkeypatch, tmp_path, torch_restored, app_module):
    """串接：WHISPER_CPU_POOL 的子程式擋掉 torch 後，CPU 路徑要建得出模型，不能被自己的 guard 擋掉。"""
    import pipeline as P

    _setup_env(monkeypatch, tmp_path, cpu=True, notorch=True)
    rocm.worker_setup()
    seen = _fake_whisper(monkeypatch, cuda=0)
    P._whisper_model({})
    seen.clear()
    P._whisper_model({}, cpu_int8=True)
    assert seen == [("cpu", "int8")]


# ---------------------------------------------------------------- gpu_worker.t_whisper


def test_t_whisper_does_not_rerun_on_cpu_in_torch_process(on, torch_loaded, monkeypatch):
    import gpu_worker as G

    built = []

    class Model:
        model = types.SimpleNamespace(unload_model=lambda: None)

        def transcribe(self, *a, **k):
            raise RuntimeError("HIP error")

    got = {}

    def whisper_model(cfg, raise_oom=False, cpu_int8=False):
        got.update(raise_oom=raise_oom, cpu_int8=cpu_int8)
        return Model()

    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=lambda *a, **k: built.append(k)))
    P = types.SimpleNamespace(_whisper_model=whisper_model, pick_language=lambda *a: ("zh", ""), PITCH_SR=16000)
    with pytest.raises(rocm.CpuWhisperNeeded):
        G.t_whisper(P, lambda *a: None, np.zeros(16000, np.float32), {}, "", False, cpu_int8=True)
    assert built == [] and got == {"raise_oom": False, "cpu_int8": True}


# ---------------------------------------------------------------- 主程式改派


@pytest.fixture
def G(app_module, monkeypatch):
    import gpu_worker as G

    monkeypatch.setattr(G, "_BROKEN", {"until": 0.0, "why": ""})
    monkeypatch.setattr(G.CURRENT, "cpu_fallback", None, raising=False)
    return G


def _pools(G, monkeypatch, gpu):
    calls = []

    def pool(tag):
        def call(name, *a, **k):
            calls.append((tag, name, k.get("cpu_int8")))
            return f"{tag}-result"
        return call

    monkeypatch.setattr(G.POOL, "call", gpu if callable(gpu) else pool("gpu"))
    monkeypatch.setattr(G.CPU_POOL, "call", pool("cpu"))
    monkeypatch.setattr(G.WHISPER_CPU_POOL, "call", pool("whisper-cpu"))
    return calls


def test_whisper_cpu_goes_to_no_torch_pool(on, G, monkeypatch):
    calls = _pools(G, monkeypatch, gpu=None)
    assert G.call("whisper", "y", cpu=True) == "whisper-cpu-result"
    assert G.call("pitch", "y", cpu=True) == "cpu-result"   # 其他工作照舊
    assert calls == [("whisper-cpu", "whisper", None), ("cpu", "pitch", None)]


def test_whisper_first_worker_failure_and_broken_window(on, G, monkeypatch, capsys):
    def gpu(name, *a, **k):
        raise G.WorkerFailed("顯示卡處理程式啟動失敗")

    calls = _pools(G, monkeypatch, gpu)
    assert G.call("whisper", "y") == "whisper-cpu-result"   # 第一次：call 直接呼叫 _cpu_fallback
    assert G.call("whisper", "y") == "whisper-cpu-result"   # 之後 10 分鐘（_BROKEN）
    assert G.call("separate", "y") == "cpu-result"
    assert [c[0] for c in calls] == ["whisper-cpu", "whisper-cpu", "cpu"]


def test_cpu_whisper_needed_is_rerouted_with_int8(on, G, monkeypatch, capsys):
    def gpu(name, *a, **k):
        raise G.RemoteError("CpuWhisperNeeded", "沒有 ROCm 版 CTranslate2")

    calls = _pools(G, monkeypatch, gpu)
    assert G.call("whisper", "y", raise_oom=False) == "whisper-cpu-result"
    assert calls == [("whisper-cpu", "whisper", True)]
    assert "[gpu] whisper：沒有 ROCm 版 CTranslate2" in capsys.readouterr().out


def test_no_gpu_ct2_is_rerouted_like_plain_cpu(on, G, monkeypatch, capsys):
    """看不到顯示卡（rocm-ct2 不見、--device=cpu 藏起來）：照一般 CPU 流程，不指定 int8（ROCm 數值基準實測抓到）。"""
    def gpu(name, *a, **k):
        raise G.RemoteError("NoGpuCt2", "看不到顯示卡")

    calls = _pools(G, monkeypatch, gpu)
    assert G.call("whisper", "y") == "whisper-cpu-result"
    assert calls == [("whisper-cpu", "whisper", None)]


def test_worker_does_not_print_traceback_for_reroute(monkeypatch):
    """改派是訊號不是錯誤：子程式不印 traceback（數值基準會把 log 的 traceback 列為異常）。"""
    import inspect

    import gpu_worker as G

    src = inspect.getsource(G.serve)
    assert "isinstance(e, rocm.CpuWhisperNeeded)" in src and issubclass(rocm.NoGpuCt2, rocm.CpuWhisperNeeded)


def test_other_remote_errors_unchanged(on, G, monkeypatch):
    def gpu(name, *a, **k):
        raise G.RemoteError("ValueError", "壞掉")

    calls = _pools(G, monkeypatch, gpu)
    with pytest.raises(G.RemoteError, match="壞掉"):
        G.call("whisper", "y")
    assert calls == []


def test_off_never_touches_no_torch_pool(off, G, monkeypatch, capsys):
    calls = _pools(G, monkeypatch, gpu=None)

    def boom(*a, **k):
        raise AssertionError("不是 ROCm 時不能用 WHISPER_CPU_POOL")

    monkeypatch.setattr(G.WHISPER_CPU_POOL, "call", boom)
    assert G.call("whisper", "y", cpu=True) == "cpu-result"
    G._BROKEN.update(until=1e18, why="x")
    assert G.call("whisper", "y") == "cpu-result"
    assert [c[0] for c in calls] == ["cpu", "cpu"]


def test_no_torch_pool_env(G):
    p = G.WHISPER_CPU_POOL
    assert p.cpu and p.notorch and not G.CPU_POOL.notorch and not G.POOL.notorch


class _Stop(Exception):
    pass


@pytest.mark.parametrize("active, pipeline, want", [
    (False, {"hold": False}, 30.0),     # NVIDIA、CPU：照舊
    (True, {"hold": False}, 180.0),     # ROCm：3 分鐘
    (True, {"hold": True}, 30.0),       # ROCm 直播中：照 30 秒
    (True, None, 30.0),                 # 主程式沒載 pipeline（不在回收執行緒裡載入它）
    (True, RuntimeError("查不到"), 30.0),
])
def test_idle_exit(monkeypatch, active, pipeline, want):
    monkeypatch.setattr(rocm, "active", lambda: active)
    if pipeline is None:
        monkeypatch.delitem(sys.modules, "pipeline", raising=False)
    else:
        def live(cfg=None):
            if isinstance(pipeline, Exception):
                raise pipeline
            return pipeline

        monkeypatch.setitem(sys.modules, "pipeline", types.SimpleNamespace(live_status=live))
    assert rocm.idle_exit(30.0) == want


class _IdleWorker:
    busy = False

    def __init__(self, idle, obeys_exit=True, dead=False):
        self.last = __import__("time").time() - idle
        self.sent, self.waits, self.kills, self.ended = [], [], 0, dead

        def wait(t):   # 收到 exit 後在等待中自己結束；不理的話等到逾時、要被強制結束
            self.waits.append(t)
            if not obeys_exit:
                raise subprocess.TimeoutExpired("worker", t)
            self.ended = True

        self.conn = types.SimpleNamespace(send=self.sent.append)
        self.proc = types.SimpleNamespace(wait=wait)

    def alive(self):
        return not self.ended

    def kill(self):
        self.kills += 1
        self.ended = True


def _reaper_rounds(G, monkeypatch, n):
    """讓 _reaper 跑 n 輪就停（time.sleep 第 n＋1 次丟 _Stop）。"""
    import time as _time

    calls = {"n": 0}

    def sleep(_s):
        calls["n"] += 1
        if calls["n"] > n:
            raise _Stop

    monkeypatch.setattr(G, "time", types.SimpleNamespace(sleep=sleep, time=_time.time))


@pytest.mark.parametrize("cpu, limit, idle, kept", [
    (False, 600.0, 100, True),    # ROCm 的顯示卡處理程式：閒置 100 秒還留著
    (False, 600.0, 700, False),
    (False, 30.0, 100, False),    # 不是 ROCm 或直播中：照 30 秒
    (True, 600.0, 100, False),    # CPU 處理程式一律 30 秒
    (False, 600.0, 10, True),
])
def test_reaper_idle_limit(G, monkeypatch, cpu, limit, idle, kept):
    _reaper_rounds(G, monkeypatch, 1)
    monkeypatch.setattr(rocm, "idle_exit", lambda default: limit)
    pool = G.Pool(cpu=cpu)
    w = _IdleWorker(idle)
    pool.workers = [w]
    with pytest.raises(_Stop):
        pool._reaper()
    assert (w in pool.workers) is kept
    assert w.alive() is kept   # 不只移出名單：子程式真的結束了


@pytest.mark.parametrize("obeys, kills", [(True, 0), (False, 1)])
def test_reaper_sends_exit_then_kills(G, monkeypatch, obeys, kills):
    _reaper_rounds(G, monkeypatch, 1)
    monkeypatch.setattr(rocm, "idle_exit", lambda default: default)
    pool = G.Pool()
    w = _IdleWorker(100, obeys_exit=obeys)
    pool.workers = [w]
    with pytest.raises(_Stop):
        pool._reaper()
    assert w.sent == [("exit",)] and w.waits == [10] and w.kills == kills and not w.alive()


def test_reaper_crossing_30s_between_checks_keeps_worker(G, monkeypatch):
    """第一次看還沒閒置 30 秒（不查直播狀態），回鎖內時剛好超過：不能用 30 秒回收，留到下一輪照延長的期限判斷。"""
    clock = iter(1000.0 + 0.2 * i for i in range(100))   # 每問一次時間就過 0.2 秒
    calls = {"n": 0}

    def sleep(_s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise _Stop

    monkeypatch.setattr(G, "time", types.SimpleNamespace(sleep=sleep, time=lambda: next(clock)))
    monkeypatch.setattr(rocm, "idle_exit", lambda default: 600.0)
    pool = G.Pool()
    w = _IdleWorker(0)
    w.last = 1000.0 - 29.9
    pool.workers = [w]
    with pytest.raises(_Stop):
        pool._reaper()
    assert w in pool.workers and w.alive()


def test_reaper_drops_dead_workers_before_live_query(G, monkeypatch):
    """死掉的子程式先移出名單再查直播狀態：查詢慢時，派工才看得到空位、開新的子程式。"""
    _reaper_rounds(G, monkeypatch, 1)
    seen = []
    pool = G.Pool()
    monkeypatch.setattr(rocm, "idle_exit", lambda default: seen.append(len(pool.workers)) or 600.0)
    dead, idle = _IdleWorker(100, dead=True), _IdleWorker(100)
    pool.workers = [dead, idle]
    with pytest.raises(_Stop):
        pool._reaper()
    assert seen == [1] and pool.workers == [idle]


def test_reaper_reclaims_when_live_starts(G, monkeypatch):
    """留著的子程式（ROCm、沒有直播）在開播後的下一輪就結束，把記憶體還給直播。"""
    _reaper_rounds(G, monkeypatch, 2)
    limits = [600.0, 30.0]   # 第 1 輪沒有直播、第 2 輪開播
    monkeypatch.setattr(rocm, "idle_exit", lambda default: limits.pop(0))
    pool = G.Pool()
    w = _IdleWorker(100)
    pool.workers = [w]
    with pytest.raises(_Stop):
        pool._reaper()
    assert not limits and w not in pool.workers and not w.alive()


def test_reaper_live_query_does_not_block_shutdown(G, monkeypatch):
    """查直播狀態（可能要掃描程式清單好幾秒）時不能鎖著 pool：派工、shutdown 要能進行。"""
    import threading

    _reaper_rounds(G, monkeypatch, 1)
    entered, release = threading.Event(), threading.Event()

    def slow(default):
        entered.set()
        release.wait(10)
        return 30.0   # 查完剛好開播：這個子程式到期了，但它已經被 shutdown 收走

    monkeypatch.setattr(rocm, "idle_exit", slow)
    pool = G.Pool()
    w = _IdleWorker(700)
    pool.workers = [w]
    errors = []

    def run():
        try:
            pool._reaper()
        except _Stop:
            pass
        except Exception as e:   # 例如對已經不在名單的子程式 list.remove() 丟 ValueError，回收執行緒就死了
            errors.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    try:
        assert entered.wait(5)
        done = threading.Event()
        threading.Thread(target=lambda: (pool.shutdown(), done.set()), daemon=True).start()
        assert done.wait(2), "查直播狀態時 shutdown 被鎖住"
        assert pool.generation == 1 and pool.count() == 0
    finally:
        release.set()
        t.join(5)
    assert not t.is_alive() and errors == []
    assert w.sent == [] and w.kills == 1   # 只有 shutdown 收過一次，回收執行緒沒有再送 exit


@pytest.mark.parametrize("notorch", [True, False])
def test_spawn_passes_no_torch_env(G, monkeypatch, notorch):
    """真正開子程式的那一步：只有不載 torch 的處理程式帶 LEIHU_NO_TORCH=1（數值基準的 child_det 不經過這裡）。"""
    seen = {}

    def popen(cmd, **k):
        seen.update(k["env"])
        raise _Stop

    monkeypatch.setattr(G.subprocess, "Popen", popen)
    pool = G.Pool(cpu=True, notorch=notorch)
    pool._start()
    try:
        with pytest.raises(_Stop):
            pool._spawn()
    finally:
        pool.listener.close()
    assert seen.get("LEIHU_CPU_WORKER") == "1"
    assert (seen.get("LEIHU_NO_TORCH") == "1") is notorch


def test_serve_blocks_torch_before_connecting(G, monkeypatch):
    """serve 一開始就擋 torch（在連回主程式、收任何工作之前），不靠數值基準的 child_det 先呼叫 worker_setup。"""
    import multiprocessing.connection as mc

    monkeypatch.setenv("LEIHU_NO_TORCH", "1")
    monkeypatch.setattr(rocm, "active", lambda: False)
    state = {}

    def client(*a, **k):
        state["torch"] = sys.modules.get("torch", "missing")
        raise _Stop

    monkeypatch.setattr(mc, "Client", client)
    had, old = "torch" in sys.modules, sys.modules.get("torch")
    try:
        with pytest.raises(_Stop):
            G.serve(("localhost", 0), "00", os.getpid())
    finally:
        if had:
            sys.modules["torch"] = old
        else:
            sys.modules.pop("torch", None)
    assert state["torch"] is None


# ---------------------------------------------------------------- 其他執行時的改動


def test_directml_accepts_none_only_on_rocm(monkeypatch, capsys):
    from leihu import directml

    monkeypatch.setenv("LEIHU_DIRECTML", "1")
    monkeypatch.delenv("LEIHU_CPU_WORKER", raising=False)
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(
        get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"]))
    monkeypatch.setattr(rocm, "active", lambda: False)
    assert directml.providers(None) is None
    assert directml.providers(["CPUExecutionProvider"]) == directml.DIRECTML
    monkeypatch.setattr(rocm, "active", lambda: True)
    assert directml.providers(None) == directml.DIRECTML
    assert directml.providers(["CUDAExecutionProvider"]) is None


def test_parallel_off_on_rocm(monkeypatch, app_module):
    import pipeline as jobs  # leihu/core/jobs.py 是載入到 pipeline 裡的

    monkeypatch.setattr(jobs, "gpu_info", lambda block=False: {"ok": True, "vram": 16 * 1024 ** 3})
    monkeypatch.setattr(rocm, "active", lambda: False)
    assert jobs.parallel_ok()
    monkeypatch.setattr(rocm, "active", lambda: True)
    assert not jobs.parallel_ok()


# ---------------------------------------------------------------- 數值基準沙盒的 child_det


def _child_det(tmp_path, *, notorch: bool, with_rocm: bool) -> dict:
    """在另一個 Python 跑 child_det（它 import 時就做事），假的 torchcrepe、ctranslate2 記下載入順序。"""
    fake = tmp_path / "fake"
    (fake / "torchcrepe").mkdir(parents=True)
    (fake / "torchcrepe" / "__init__.py").write_text("", "utf-8")
    (fake / "torchcrepe" / "convert.py").write_text(
        "import sys\nsys.ORDER.append(('torchcrepe', sys.modules.get('torch', 'absent')))\ndither = None\n", "utf-8")
    (fake / "torch.py").write_text("", "utf-8")
    (fake / "ctranslate2.py").write_text(
        "import sys\nsys.ORDER.append(('ctranslate2', repr(sys.modules.get('torch', 'absent'))[:20]))\n"
        "def set_random_seed(s):\n    sys.ORDER.append(('seed', s))\n", "utf-8")
    if not with_rocm:   # 舊版本：有 leihu 套件但沒有 rocm
        (fake / "leihu").mkdir()
        (fake / "leihu" / "__init__.py").write_text("", "utf-8")
    path = [str(fake)] + ([str(ROOT)] if with_rocm else []) + [str(ROOT / "tests" / "numeric")]
    code = ("import sys, json; sys.ORDER = []; sys.path[:0] = json.loads(sys.argv[1]); import child_det; "
            "print(json.dumps({'order': [list(map(str, x)) for x in sys.ORDER], "
            "'torch': repr(sys.modules.get('torch', 'absent'))[:20]}))")
    env = {k: v for k, v in os.environ.items() if k not in ("LEIHU_NO_TORCH", "LEIHU_CPU_WORKER")}
    if notorch:
        env["LEIHU_NO_TORCH"] = "1"
    r = subprocess.run([sys.executable, "-c", code, json.dumps(path)], capture_output=True, text=True, env=env,
                       cwd=tmp_path, check=True)
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_child_det_no_torch_worker(tmp_path):
    out = _child_det(tmp_path, notorch=True, with_rocm=True)
    assert out["torch"] == "None"   # worker_setup 先擋掉，沒有載入 torch
    assert [x[0] for x in out["order"]] == ["ctranslate2", "seed"]


def test_child_det_gpu_worker_loads_torch_before_ct2(tmp_path):
    out = _child_det(tmp_path, notorch=False, with_rocm=True)
    assert [x[0] for x in out["order"]] == ["torchcrepe", "ctranslate2", "seed"]
    assert out["order"][2] == ["seed", "0"]


def test_child_det_without_leihu_rocm(tmp_path):
    out = _child_det(tmp_path, notorch=False, with_rocm=False)
    assert [x[0] for x in out["order"]] == ["torchcrepe", "ctranslate2", "seed"]


@pytest.mark.parametrize("onnx", [True, False])
def test_child_hook_loads_only_the_pitch_model_in_use(monkeypatch, onnx):
    """urktv 不載 torchcrepe（會連 torch 一起載入，算進基準的時間和記憶體）；CREPE 不需要 onnxruntime。"""
    import runpy

    tasks = {"pitch": lambda P, progress, y16, cfg, strict: (y16, cfg, strict)}
    monkeypatch.setitem(sys.modules, "gpu_worker", types.SimpleNamespace(TASKS=tasks))
    ort, crepe = types.SimpleNamespace(InferenceSession=object), types.SimpleNamespace(predict=None)
    monkeypatch.setitem(sys.modules, "onnxruntime", ort if onnx else None)
    monkeypatch.setitem(sys.modules, "torchcrepe", None if onnx else crepe)   # None：import 就失敗
    runpy.run_path(str(ROOT / "tests" / "numeric" / "child_hook.py"))
    cfg = {"_onnx": True} if onnx else {}
    assert tasks["pitch"](types.SimpleNamespace(__file__="p"), None, "y", cfg, True) == ("y", cfg, True)
    assert (ort if onnx else crepe)._leihu_hooked


# ---------------------------------------------------------------- 安裝程式


@pytest.fixture
def inst(tmp_path, monkeypatch):
    """installer.py 載入時會在自己的資料夾開 logs/install.log：複製到暫存資料夾再載入（同 test_security）。"""
    d = tmp_path / "app"
    d.mkdir()
    shutil.copy2(ROOT / "installer.py", d / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_rocm_test", d / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sp = tmp_path / "site-packages"
    sp.mkdir()
    monkeypatch.setattr(mod, "SP", sp)
    monkeypatch.setattr(mod, "DL", tmp_path / "downloads")
    monkeypatch.setattr(rocm, "CT2_DIR", tmp_path / "py" / "rocm-ct2")
    monkeypatch.setattr(rocm, "CHOICE_FILE", tmp_path / "py" / "leihu-gpu.json")
    (tmp_path / "py").mkdir()
    yield mod
    mod.LOG.close()


@pytest.fixture
def ri():
    from leihu import rocm_install

    return rocm_install


def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["installer.py", *args])


def _dev(i, arch, igpu=False, name=None):
    return {"i": i, "name": name or f"AMD Radeon {arch}", "arch": arch, "igpu": igpu}


# 開發機實測的組合：0 號 RX 9070 XT、1 號 Ryzen 內顯
DEV_BOX = [_dev(0, "gfx1201", name="AMD Radeon RX 9070 XT"), _dev(1, "gfx1036", True, "AMD Radeon(TM) Graphics")]


@pytest.fixture
def hip(inst, ri, monkeypatch):
    """假的驅動 HIP 偵測結果；不讓 HIP_VISIBLE_DEVICES 留到別的測試。"""
    monkeypatch.delenv("HIP_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(inst, "_smi_candidates", lambda: [])
    monkeypatch.setattr(inst, "_wmi_nvidia", lambda: ("", None))
    devs = []
    monkeypatch.setattr(ri, "hip_devices", lambda _i: list(devs))
    return devs


def test_detect_rocm_writes_choice(inst, ri, hip, monkeypatch):
    hip[:] = DEV_BOX
    _argv(monkeypatch, "--repair", "--gpu=rocm")
    assert inst.detect_gpu()[0] == "rocm"
    assert ri.chosen() and rocm.choice() == {"gpu": "rocm", "arch": "gfx1201", "device": 0}
    _argv(monkeypatch, "--repair")   # 之後不帶 --gpu：沿用
    assert inst.detect_gpu()[0] == "rocm"
    assert "HIP_VISIBLE_DEVICES" not in os.environ


def test_detect_rocm_unsupported_card(inst, ri, hip, monkeypatch):
    hip[:] = [_dev(0, "gfx1030", name="AMD Radeon RX 6800 XT")]
    _argv(monkeypatch, "--gpu=rocm")
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and "RX 6800 XT" in desc and "gfx1030" in desc
    assert not ri.chosen()


def test_detect_cpu_clears_choice(inst, ri, hip, monkeypatch):
    ri.remember(True)
    _argv(monkeypatch, "--gpu=cpu")
    assert inst.detect_gpu()[0] == "cpu"
    assert not ri.chosen()


def test_choice_survives_torch_removed_and_marker_missing(inst, ri, hip, monkeypatch):
    """ROCm 安裝移除 torch 後中斷：沒有 installed.json、也沒有 +rocm 的 torch，不帶 --gpu 仍要沿用。"""
    hip[:] = [_dev(0, "gfx1201", name="AMD Radeon RX 9070")]
    monkeypatch.setattr(inst, "installed_versions", lambda: {})
    ri.remember(True)
    _argv(monkeypatch, "--repair")
    assert inst.detect_gpu()[0] == "rocm"


# ---------------------------------------------------------------- 8d：自動偵測


@pytest.mark.parametrize("arch", ["gfx1100", "gfx1101", "gfx1102", "gfx1103", "gfx1150", "gfx1151", "gfx1152",
                                  "gfx1153", "gfx1200", "gfx1201"])
def test_auto_installs_rocm_for_supported_discrete_card(inst, ri, hip, monkeypatch, arch):
    hip[:] = [_dev(0, arch)]
    _argv(monkeypatch, "--repair")
    tag, desc = inst.detect_gpu()
    assert tag == "rocm" and arch in desc and "實驗" not in desc
    assert rocm.choice() == {"gpu": "rocm", "arch": arch, "device": 0}


def test_auto_picks_discrete_card_behind_igpu(inst, ri, hip, monkeypatch):
    """內顯是 0 號、獨立顯示卡是 1 號：記下 1 號，之後的檢查子程式都只看得到它。
    安裝程式自己的 os.environ 不設：--launch 開的練唱台、它再開的安裝程式會繼承，偵測到的編號就變了（Codex 審查）。"""
    hip[:] = [_dev(0, "gfx1036", True), _dev(1, "gfx1100", name="AMD Radeon RX 7900 XTX")]
    _argv(monkeypatch)
    assert inst.detect_gpu()[0] == "rocm"
    assert rocm.choice() == {"gpu": "rocm", "arch": "gfx1100", "device": 1}
    assert "HIP_VISIBLE_DEVICES" not in os.environ
    assert rocm.visible_env() == {"HIP_VISIBLE_DEVICES": "1"}


def test_probe_masks_checks_but_not_detection(inst, ri, monkeypatch):
    """檢查子程式（顯示卡運算測試、verify）只看得到選的那張；偵測子程式不遮，編號才和選擇檔一致。"""
    monkeypatch.delenv("HIP_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(inst, "PY", Path(sys.executable))
    ri.remember(True, "gfx1100", 1)
    code = "import os\nprint(os.environ.get('HIP_VISIBLE_DEVICES'))"
    assert inst.probe(code) == (True, "1")
    assert inst.probe(code, mask=False) == (True, "None")
    seen = []
    monkeypatch.setattr(inst, "probe", lambda *a, **k: seen.append(k) or (True, "[]"))
    ri.hip_devices(inst._SELF)
    assert seen == [{"mask": False}]


def test_user_mask_is_kept(inst, ri, hip, monkeypatch):
    """使用者自己設了 HIP_VISIBLE_DEVICES：照使用者的，安裝程式、子程式都不改。"""
    monkeypatch.setenv("HIP_VISIBLE_DEVICES", "0,2")
    hip[:] = [_dev(0, "gfx1036", True), _dev(1, "gfx1100")]
    _argv(monkeypatch)
    assert inst.detect_gpu()[0] == "rocm"
    assert os.environ["HIP_VISIBLE_DEVICES"] == "0,2" and rocm.visible_env() == {}


@pytest.mark.parametrize("c", [{"gpu": "cpu"}, {"gpu": "cpu", "rocm_failed": "gfx1100"}])
def test_auto_does_not_probe_when_not_installing(inst, ri, hip, monkeypatch, c):
    """不自動裝的就不載入驅動偵測（驅動卡住時要等到逾時）。"""
    rocm.CHOICE_FILE.write_text(json.dumps(c), "utf-8")
    monkeypatch.setattr(ri, "hip_devices", lambda _i: pytest.fail("不用偵測"))
    _argv(monkeypatch)
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and ("gfx1100" in desc if "rocm_failed" in c else "--gpu=cpu" in desc)


@pytest.mark.parametrize("igpu", [True, None])   # None：讀不到是不是內顯，當成內顯
def test_auto_skips_igpu_but_forced_installs(inst, ri, hip, monkeypatch, igpu):
    hip[:] = [_dev(0, "gfx1150", igpu, "AMD Radeon 890M Graphics")]
    _argv(monkeypatch)
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and "890M" in desc and "修復（強制使用 AMD 顯示卡加速）" in desc
    assert not rocm.CHOICE_FILE.exists()
    _argv(monkeypatch, "--gpu=rocm")
    assert inst.detect_gpu()[0] == "rocm" and rocm.choice()["arch"] == "gfx1150"


def test_forced_prefers_discrete_card(inst, ri, hip, monkeypatch):
    """--gpu=rocm、兩張都支援：內顯排在前面也選獨立顯示卡。"""
    hip[:] = [_dev(0, "gfx1150", True), _dev(1, "gfx1100")]
    _argv(monkeypatch, "--gpu=rocm")
    assert inst.detect_gpu()[0] == "rocm"
    assert rocm.choice() == {"gpu": "rocm", "arch": "gfx1100", "device": 1}


def test_auto_without_amd_keeps_old_cpu_message(inst, ri, hip, monkeypatch):
    _argv(monkeypatch)
    assert inst.detect_gpu() == ("cpu", "沒有偵測到 NVIDIA 或支援的 AMD 顯示卡，安裝 CPU 版（處理會比較慢）")
    hip[:] = [_dev(0, "gfx1030", name="AMD Radeon RX 6800")]
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and "RX 6800" in desc and not rocm.CHOICE_FILE.exists()


def test_nvidia_wins_over_amd(inst, ri, hip, monkeypatch):
    hip[:] = DEV_BOX
    monkeypatch.setattr(inst, "_wmi_nvidia", lambda: ("NVIDIA GeForce RTX 4070", 560.94))
    monkeypatch.setattr(ri, "hip_devices", lambda _i: pytest.fail("有 NVIDIA 時不偵測 AMD"))
    _argv(monkeypatch)
    assert inst.detect_gpu()[0] in ("cu128", "cu126")
    assert not rocm.CHOICE_FILE.exists()


def test_failed_gpu_test_is_not_retried_automatically(inst, ri, hip, monkeypatch):
    """顯示卡運算測試沒過：裝回 CPU、記下來；之後的修復、更新不再自動下載，加 --gpu=rocm 才再試。"""
    hip[:] = DEV_BOX
    _argv(monkeypatch)
    assert inst.detect_gpu()[0] == "rocm"
    monkeypatch.setattr(inst, "probe", lambda *a, **k: (False, "hipErrorNoBinaryForGpu"))
    monkeypatch.setattr(inst, "pip", lambda *a, **k: 0)
    monkeypatch.setattr(inst, "install_torch", lambda t: True)
    assert inst.check_gpu_kernels("rocm") == "cpu"
    assert rocm.choice() == {"gpu": "cpu", "rocm_failed": "gfx1201"} and not ri.chosen()
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and "修復（強制使用 AMD 顯示卡加速）" in desc
    _argv(monkeypatch, "--gpu=rocm")
    assert inst.detect_gpu()[0] == "rocm" and ri.chosen()


def test_forced_cpu_opts_out_of_auto(inst, ri, hip, monkeypatch):
    hip[:] = DEV_BOX
    _argv(monkeypatch, "--gpu=cpu")
    assert inst.detect_gpu()[0] == "cpu"
    _argv(monkeypatch, "--repair")
    tag, desc = inst.detect_gpu()
    assert tag == "cpu" and "--gpu=cpu" in desc


class _FakeHip:
    """假的 amdhip64：每張卡 (名稱, 架構, Integrated 屬性的回傳碼, 值)；props_fail 的編號讀不到屬性。"""

    def __init__(self, cards, props_fail=()):
        self.cards, self.props_fail = cards, props_fail

    def hipInit(self, flags):
        return 0

    def hipGetDeviceCount(self, ref):
        ref._obj.value = len(self.cards)
        return 0

    def hipGetDevicePropertiesR0600(self, buf, i):
        if i in self.props_fail:
            return 1
        name, arch = self.cards[i][:2]
        raw = name.encode().ljust(256, b"\0") + b"\0" * 400 + arch.encode() + b":sramecc-\0"
        buf.raw = raw.ljust(len(buf.raw), b"\0")
        return 0

    def hipDeviceGetAttribute(self, ref, attr, i):
        assert attr == 16
        rc, v = self.cards[i][2:]
        ref._obj.value = v
        return rc


@pytest.mark.parametrize("dlls, want", [
    ({"amdhip64_7.dll": _FakeHip([("AMD Radeon RX 9070 XT", "gfx1201", 0, 0), ("AMD Radeon(TM) Graphics", "gfx1036", 0, 1)])},
     [{"i": 0, "name": "AMD Radeon RX 9070 XT", "arch": "gfx1201", "igpu": False},
      {"i": 1, "name": "AMD Radeon(TM) Graphics", "arch": "gfx1036", "igpu": True}]),
    ({"amdhip64_6.dll": _FakeHip([("AMD Radeon 890M Graphics", "gfx1150", 1, 0)])},   # 只有 _6、讀不到 Integrated
     [{"i": 0, "name": "AMD Radeon 890M Graphics", "arch": "gfx1150", "igpu": None}]),
    ({"amdhip64_7.dll": _FakeHip([("A", "gfx1100", 0, 0), ("B", "gfx1101", 0, 0)], props_fail=(0,))},
     [{"i": 1, "name": "B", "arch": "gfx1101", "igpu": False}]),
    ({}, []),   # 沒有 AMD 驅動
])
def test_hip_probe_code_with_fake_driver(monkeypatch, capsys, ri, dlls, want):
    """真的執行 HIP_PROBE 的程式碼，只把 ctypes.WinDLL 換成假的；DLL 要從 System32 的完整路徑載入。"""
    import ctypes as real

    loaded = []

    def windll(path):
        loaded.append(path)
        name = os.path.basename(path)
        if name not in dlls:
            raise OSError(name)
        return dlls[name]

    monkeypatch.setenv("SystemRoot", r"X:\Win")
    fake = types.SimpleNamespace(**{k: getattr(real, k) for k in ("c_int", "byref", "create_string_buffer")},
                                 WinDLL=windll)
    monkeypatch.setitem(sys.modules, "ctypes", fake)
    exec(ri.HIP_PROBE, {"__name__": "hip_probe"})  # noqa: S102
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == want
    assert loaded and all(p.startswith(os.path.join(r"X:\Win", "System32")) for p in loaded)


def test_hip_probe_runs_without_amd_driver(inst, ri, monkeypatch):
    """真的跑偵測子程式：沒有 AMD 驅動（CI）時回空清單，有的話每張卡都有架構和名稱。不能讓安裝程式中止。"""
    monkeypatch.setattr(inst, "PY", Path(sys.executable))
    devs = ri.hip_devices(inst._SELF)
    assert isinstance(devs, list)
    assert all(d["name"] and d["arch"].startswith("gfx") and d["igpu"] in (True, False, None) for d in devs)


@pytest.mark.parametrize("out", [(False, "Traceback"), (True, "不是 JSON"), (True, '{"i": 0}'), (True, "[1]"),
                                 (False, "逾時（卡住）")])
def test_hip_probe_bad_output_is_no_device(inst, ri, monkeypatch, out):
    monkeypatch.setattr(inst, "probe", lambda *a, **k: out)
    assert ri.hip_devices(inst._SELF) == []


def test_old_choice_file_means_gfx1201(inst, ri):
    """8c 的選擇檔只有 {"gpu": "rocm"}，那時只支援 RX 9070 系列。"""
    rocm.CHOICE_FILE.write_text('{"gpu": "rocm"}', "utf-8")
    assert ri.chosen() and ri.chosen_arch() == "gfx1201"
    rocm.CHOICE_FILE.write_text('{"gpu": "rocm", "arch": "gfx9999"}', "utf-8")   # 不認得的架構：不能 KeyError
    assert ri.chosen_arch() == "gfx1201" and ri.wheels(ri.chosen_arch())


@pytest.mark.parametrize("arch", sorted({"gfx1100", "gfx1101", "gfx1102", "gfx1103", "gfx1150", "gfx1151",
                                         "gfx1152", "gfx1153", "gfx1200", "gfx1201"}))
def test_wheels_per_arch(ri, arch):
    """torch 2.15.0+rocm10.2.0 的 METADATA：device-gfxXXXX 要 amd-torch-device-gfxXXXX 和系列套件；
    amd-torch-device-gfxXXXX 要 rocm-sdk-device-gfxXXXX；torchvision 另有 device 套件。"""
    names = {ri._norm(ri._name(u).split("-")[0]) for u, _, _ in ri.wheels(arch)}
    fam = {"gfx110": "gfx110x", "gfx115": "gfx115x", "gfx120": "gfx12-0"}[arch[:6]]   # 照 METADATA 另寫一份，不讀 ARCHS
    assert ri.ARCHS[arch] == fam
    assert {f"amd-torch-device-{arch}", f"amd-torch-device-{fam}", f"amd-torchvision-device-{arch}",
            f"rocm-sdk-device-{arch}", "torch", "rocm-sdk-core"} <= names
    assert not any(other in n for n in names for other in ri.ARCHS if other != arch and n.endswith(other))
    for u, size, sha in ri.wheels(arch):
        assert u.startswith("https://") and size > 0 and len(sha) == 64 and int(sha, 16) >= 0
    assert ri._wanted(arch)[f"amd-torch-device-{arch}"] == "2.15.0+rocm10.2.0"


def test_ct2_only_for_built_archs(ri):
    """CTranslate2 4.9.2 的 Windows ROCm 版沒有編 gfx1152、gfx1153（PYTORCH_ROCM_ARCH）。"""
    assert {a for a in ri.ARCHS if not ri.needs_ct2(a)} == {"gfx1152", "gfx1153"}


def test_install_without_ct2_arch_skips_ct2(inst, ri, monkeypatch, tmp_path):
    """gfx1152：不下載 CTranslate2 的 zip、不建 rocm-ct2，留著的舊資料夾清掉（歌詞辨識走 NoGpuCt2 改派到 CPU）。"""
    ri.remember(True, "gfx1152", 0)
    _dists(monkeypatch, ri, {})
    shutil.copy2(ROOT / "requirements-win.txt", inst.ROOT / "requirements-win.txt")
    (rocm.CT2_DIR / "old").mkdir(parents=True)
    got = []
    monkeypatch.setattr(inst, "download", lambda url, dest, sha, label="", part=(0, 1): got.append(url) or dest)
    monkeypatch.setattr(inst, "pip", lambda *a, **k: 0)
    monkeypatch.setattr(inst, "say", lambda *a: None)
    monkeypatch.setattr(ri, "install_ct2", lambda *a: pytest.fail("這個架構不裝 ROCm 版 CTranslate2"))
    assert ri.install(inst._SELF)
    assert ri.CT2_ZIP[0] not in got and any("gfx1152" in u for u in got)
    assert not rocm.CT2_DIR.exists()


def test_install_without_ct2_arch_fails_when_old_ct2_is_locked(inst, ri, monkeypatch):
    """舊的 rocm-ct2 刪不掉（檔案被鎖住）：不能回報成功，否則顯示卡子程式還會載入它。"""
    ri.remember(True, "gfx1153", 0)
    (rocm.CT2_DIR / "ctranslate2").mkdir(parents=True)
    monkeypatch.setattr(ri.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(ri, "_installed", lambda: pytest.fail("清不掉就停"))
    msgs = []
    monkeypatch.setattr(inst, "say", msgs.append)
    assert ri.install(inst._SELF) is False
    assert any("沒有移除乾淨" in m for m in msgs)


def test_verify_without_ct2_arch_skips_gpu_whisper_check(inst, ri, monkeypatch):
    ri.remember(True, "gfx1153", 0)
    monkeypatch.setattr(inst, "CHECKS", [])
    monkeypatch.setattr(inst, "models_root", lambda: Path("不存在"))
    monkeypatch.setattr(ri, "ct2_check", lambda *a, **k: pytest.fail("這個架構沒有 ROCm 版 CTranslate2"))
    msgs = []
    monkeypatch.setattr(inst, "say", msgs.append)
    assert inst.verify("rocm")
    assert any("歌詞辨識" in m and "CPU" in m for m in msgs)


@pytest.mark.parametrize("dev, env, cpu, want", [
    (1, None, False, "1"), (0, None, False, None), (2, "0", False, "0"), (True, None, False, None),
    # CPU 處理程式：HIP_VISIBLE_DEVICES 有值時 CUDA_VISIBLE_DEVICES=-1 藏不住顯示卡，一律設 -1（Codex 再審）
    (1, None, True, "-1"), (0, None, True, "-1"), (0, "0,2", True, "-1"),
])
def test_worker_setup_sets_visible_device(on, monkeypatch, tmp_path, dev, env, cpu, want):
    """選擇檔記的顯示卡不是 0 號：子程式一開始設 HIP_VISIBLE_DEVICES；使用者自己設了就不蓋掉。"""
    if cpu:
        monkeypatch.setenv("LEIHU_CPU_WORKER", "1")
    else:
        monkeypatch.delenv("LEIHU_CPU_WORKER", raising=False)
    monkeypatch.setattr(rocm, "CHOICE_FILE", tmp_path / "leihu-gpu.json")
    rocm.CHOICE_FILE.write_text(json.dumps({"gpu": "rocm", "arch": "gfx1100", "device": dev}), "utf-8")
    monkeypatch.setattr(rocm, "CT2_DIR", tmp_path / "none")
    if env is None:
        monkeypatch.delenv("HIP_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("HIP_VISIBLE_DEVICES", env)
    monkeypatch.setenv("CT2_CUDA_ALLOCATOR", "cub_caching")
    rocm.worker_setup()
    assert os.environ.get("HIP_VISIBLE_DEVICES") == want


@pytest.mark.parametrize("text", ["", "{壞掉", "[]", '"x"'])
def test_choice_tolerates_bad_file(monkeypatch, tmp_path, text):
    monkeypatch.setattr(rocm, "CHOICE_FILE", tmp_path / "leihu-gpu.json")
    if text:
        rocm.CHOICE_FILE.write_text(text, "utf-8")
    assert rocm.choice() == {}


@pytest.mark.parametrize("marker", [None, "{壞掉", "[]", '"x"'])
def test_main_survives_any_marker(inst, monkeypatch, tmp_path, marker):
    monkeypatch.setattr(inst, "ROOT", tmp_path / "app")
    if marker is not None:
        (tmp_path / "app" / "installed.json").write_text(marker, "utf-8")
    _fake_steps(inst, monkeypatch)
    _argv(monkeypatch, "--repair")
    assert inst.main() == 0
    assert json.loads((tmp_path / "app" / "installed.json").read_text("utf-8"))["torch"] == "cpu"


def _fake_steps(inst, monkeypatch, **over):
    steps = {"stage": lambda *a: None, "progress": lambda *a: None, "stop_app": lambda: None,
             "clean_stale": lambda: None, "detect_gpu": lambda: ("cpu", "測試"), "install_torch": lambda tag: True,
             "check_gpu_kernels": lambda tag: tag, "install_packages": lambda tag: True,
             "prefetch_models": lambda tag: None, "verify": lambda tag: True, **over}
    for k, v in steps.items():
        monkeypatch.setattr(inst, k, v)


@pytest.mark.parametrize("tag", ["cu128", "rocm"])
def test_check_gpu_kernels_failed_downgrade_stops(inst, ri, monkeypatch, tag):
    """現有的 bug：測試失敗後已經移除 torch，改裝也失敗時原本回傳原來的 tag、照樣往下裝。"""
    ri.remember(tag == "rocm")
    monkeypatch.setattr(inst, "probe", lambda *a, **k: (False, "no kernel image"))
    monkeypatch.setattr(inst, "pip", lambda *a, **k: 0)
    monkeypatch.setattr(inst, "install_torch", lambda t: False)
    assert inst.check_gpu_kernels(tag) is None
    assert not ri.chosen()


def test_main_stops_when_downgrade_fails(inst, monkeypatch, tmp_path):
    monkeypatch.setattr(inst, "ROOT", tmp_path / "app")
    _fake_steps(inst, monkeypatch, detect_gpu=lambda: ("rocm", "測試"), check_gpu_kernels=lambda tag: None,
                install_packages=lambda tag: pytest.fail("不能往下裝"))
    _argv(monkeypatch)
    assert inst.main() == 1
    assert not (tmp_path / "app" / "installed.json").exists()


def _dists(monkeypatch, ri, have: dict):
    monkeypatch.setattr(ri, "_installed", lambda: dict(have))


@pytest.mark.parametrize("have", [
    {"rocm-sdk-libraries": "10.2.0"}, {"rocm-bootstrap": "0.3.0"}, {"amd-torch-device-gfx1201": "2.15.0+rocm10.2.0"},
    {"amd-torchvision-device-gfx1201": "0.29.2"}, {"rocm": "10.2.0"}, {"torch": "2.15.0+rocm10.2.0"},
])
def test_leftovers_any_single_rocm_package(inst, ri, monkeypatch, have):
    _dists(monkeypatch, ri, {"numpy": "2.2.6", "torch": "2.11.0+cpu", **have})
    assert ri.leftovers(inst.SP)


def test_leftovers_dirs_and_clean(inst, ri, monkeypatch):
    _dists(monkeypatch, ri, {"torch": "2.11.0+cpu", "ctranslate2": "4.8.2"})
    assert ri.leftovers(inst.SP) == []
    for d in (rocm.CT2_DIR.with_name("rocm-ct2.old"), inst.SP / "_rocm_sdk_core"):
        d.mkdir(parents=True)
        assert ri.leftovers(inst.SP)
        d.rmdir()


def test_install_torch_cpu_uninstalls_rocm_first(inst, ri, monkeypatch):
    order = []
    monkeypatch.setattr(ri, "leftovers", lambda sp: ["rocm-sdk-core"])
    monkeypatch.setattr(ri, "uninstall", lambda _i: order.append("uninstall") or True)
    monkeypatch.setattr(inst, "installed_versions", lambda: order.append("check") or
                        {k: f"{v}+cpu" for k, v in inst.TORCH.items()})
    monkeypatch.setattr(inst, "torch_ok", lambda: True)
    assert inst.install_torch("cpu")
    assert order == ["uninstall", "check"]


def test_install_torch_rocm_goes_to_rocm_install(inst, ri, monkeypatch):
    monkeypatch.setattr(ri, "install", lambda _i: "rocm-installed")
    assert inst.install_torch("rocm") == "rocm-installed"


def test_uninstall_removes_packages_and_dirs(inst, ri, monkeypatch):
    have = {"rocm-sdk-core": "10.2.0", "amd-torch-device-gfx1201": "2.15.0+rocm10.2.0",
            "torch": "2.15.0+rocm10.2.0", "numpy": "2.2.6"}
    monkeypatch.setattr(ri, "_installed", lambda: dict(have))
    calls = []

    def pip(*a, **k):
        calls.append(a)
        for n in a[2:]:
            have.pop(n, None)
        return 0

    monkeypatch.setattr(inst, "pip", pip)
    for d in (rocm.CT2_DIR, rocm.CT2_DIR.with_name("rocm-ct2.new"), inst.SP / "rocm_sdk"):
        (d / "x").mkdir(parents=True)
    assert ri.uninstall(inst._SELF) is True
    assert calls and calls[0][:2] == ("uninstall", "-y")
    assert {"rocm-sdk-core", "amd-torch-device-gfx1201", "torch"} <= set(calls[0][2:])
    assert "numpy" not in calls[0]
    assert not rocm.CT2_DIR.exists() and not (inst.SP / "rocm_sdk").exists()
    assert not rocm.CT2_DIR.with_name("rocm-ct2.new").exists()


def test_uninstall_failure_stops_cpu_install(inst, ri, monkeypatch):
    """pip 移除失敗（套件還在）：uninstall 回傳 False，install_torch("cpu") 不往下裝、不回報成功。"""
    _dists(monkeypatch, ri, {"rocm-sdk-core": "10.2.0", "torch": f"{inst.TORCH['torch']}+cpu"})
    monkeypatch.setattr(inst, "pip", lambda *a, **k: 1)
    monkeypatch.setattr(inst, "installed_versions", lambda: pytest.fail("沒清乾淨不能往下裝"))
    msgs = []
    monkeypatch.setattr(inst, "say", msgs.append)
    assert ri.uninstall(inst._SELF) is False
    assert inst.install_torch("cpu") is False
    assert any("沒有移除乾淨" in m and "rocm-sdk-core" in m for m in msgs)


def test_uninstall_locked_dir_is_failure(inst, ri, monkeypatch):
    _dists(monkeypatch, ri, {})
    monkeypatch.setattr(inst, "say", lambda *a: None)
    (inst.SP / "rocm_sdk").mkdir()
    monkeypatch.setattr(ri.shutil, "rmtree", lambda *a, **k: None)   # 檔案被鎖住：ignore_errors 刪不掉
    assert ri.uninstall(inst._SELF) is False


@pytest.mark.parametrize("fail", ["zip", "wheel_sha"])
def test_install_ct2_fetch_failure_leaves_env_untouched(inst, ri, monkeypatch, tmp_path, fail):
    """最後一份下載（CTranslate2 的 zip）或內層 wheel 的檢查碼不符：沒有任何 pip 安裝、移除。"""
    import zipfile

    _dists(monkeypatch, ri, {})
    monkeypatch.setattr(inst, "say", lambda *a: None)
    z = tmp_path / "ct2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(ri.CT2_WHEEL[0], b"wheel")

    def download(url, dest, sha, label="", part=(0, 1)):
        if url == ri.CT2_ZIP[0]:
            if fail == "zip":
                raise RuntimeError("連線中斷")
            dest.parent.mkdir(parents=True, exist_ok=True)
            return shutil.copy2(z, dest) and dest
        return dest

    calls = []
    monkeypatch.setattr(inst, "download", download)
    monkeypatch.setattr(inst, "_sha", lambda p: "0" * 64)
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    assert ri.install(inst._SELF) is False
    assert calls == []


def test_install_stops_on_checksum_mismatch(inst, ri, monkeypatch):
    _dists(monkeypatch, ri, {})
    calls = []
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)

    def bad(url, dest, sha, label="", part=(0, 1)):
        raise RuntimeError(f"{dest.name} 下載不完整（檢查碼不符）")

    monkeypatch.setattr(inst, "download", bad)
    monkeypatch.setattr(inst, "say", lambda *a: None)
    assert ri.install(inst._SELF) is False
    assert calls == []


def test_every_download_is_pinned(ri):
    for _, size, sha in [*ri.WHEELS, ri.CT2_ZIP, ri.CT2_WHEEL]:
        assert size > 0 and len(sha) == 64 and int(sha, 16) >= 0
    assert all(u.startswith("https://") for u, _, _ in [*ri.WHEELS, ri.CT2_ZIP])
    assert ri._wanted()["torch"] == "2.15.0+rocm10.2.0" and ri._wanted()["rocm"] == "10.2.0"


def test_install_only_repairs_ct2_when_rest_ok(inst, ri, monkeypatch):
    _dists(monkeypatch, ri, ri._wanted())
    monkeypatch.setattr(inst, "torch_ok", lambda: True)
    monkeypatch.setattr(ri, "ct2_ok", lambda _i, d=None, gpu=True: False)
    monkeypatch.setattr(ri, "install_ct2", lambda _i: "ct2-only")
    monkeypatch.setattr(inst, "download", lambda *a, **k: pytest.fail("不該重新下載 PyTorch"))
    assert ri.install(inst._SELF) == "ct2-only"


def _fake_ct2_download(inst, ri, monkeypatch, tmp_path, ok=True):
    """假的 zip 下載與 pip --target：裝出一個有記號的資料夾。"""
    import zipfile

    z = tmp_path / "ct2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(ri.CT2_WHEEL[0], b"wheel")
    monkeypatch.setattr(inst, "download", lambda url, dest, sha, label="", part=(0, 1): shutil.copy2(z, dest) and dest)
    monkeypatch.setattr(inst, "_sha", lambda p: ri.CT2_WHEEL[2])

    def pip(*a, **k):
        target = Path(a[a.index("--target") + 1])
        (target / "ctranslate2").mkdir(parents=True)
        (target / "ctranslate2" / "NEW").write_text("", "utf-8")
        return 0

    monkeypatch.setattr(inst, "pip", pip)
    monkeypatch.setattr(ri, "ct2_ok", lambda _i, d=None, gpu=True: ok)
    monkeypatch.setattr(inst, "say", lambda *a: None)
    inst.DL.mkdir(parents=True, exist_ok=True)


def test_install_ct2_replaces_existing_dir(inst, ri, monkeypatch, tmp_path):
    _fake_ct2_download(inst, ri, monkeypatch, tmp_path)
    (rocm.CT2_DIR / "broken").mkdir(parents=True)
    (rocm.CT2_DIR.with_name("rocm-ct2.new") / "half").mkdir(parents=True)   # 上次中斷
    assert ri.install_ct2(inst._SELF)
    assert (rocm.CT2_DIR / "ctranslate2" / "NEW").exists() and not (rocm.CT2_DIR / "broken").exists()
    assert not rocm.CT2_DIR.with_name("rocm-ct2.new").exists()
    assert not rocm.CT2_DIR.with_name("rocm-ct2.old").exists()


def test_install_ct2_restores_old_after_interruption(inst, ri, monkeypatch, tmp_path):
    _fake_ct2_download(inst, ri, monkeypatch, tmp_path, ok=False)   # 新的裝壞：舊的要留著
    (rocm.CT2_DIR.with_name("rocm-ct2.old") / "good").mkdir(parents=True)   # 上次換到一半：CT2_DIR 不在
    assert not ri.install_ct2(inst._SELF)
    assert (rocm.CT2_DIR / "good").exists()
    assert not rocm.CT2_DIR.with_name("rocm-ct2.new").exists()


def _fake_pkg(d: Path, version: str, cuda: int):
    (d / "ctranslate2").mkdir(parents=True)
    (d / "ctranslate2" / "__init__.py").write_text(
        f"__version__ = {version!r}\ndef get_cuda_device_count():\n    return {cuda}\n", "utf-8")
    (d / "torch.py").write_text("", "utf-8")   # 測試環境沒有 torch；檢查程式會先 import torch


@pytest.mark.parametrize("version, cuda, gpu, ok", [
    ("4.9.2", 1, True, True), ("4.8.2", 1, True, False), ("4.9.2", 0, True, False),
    ("4.9.2", 0, False, True), ("4.8.2", 0, False, False),
])
def test_ct2_check_real_probe(inst, ri, monkeypatch, tmp_path, version, cuda, gpu, ok):
    monkeypatch.setattr(inst, "PY", Path(sys.executable))
    d = tmp_path / "ct2"
    _fake_pkg(d, version, cuda)
    got, out = ri.ct2_check(inst._SELF, d, gpu)
    assert got is ok, out


def test_old_driver_rocm_install_reaches_cpu_downgrade(inst, ri, monkeypatch, tmp_path):
    """舊驅動（CTranslate2 看不到顯示卡）：install_torch("rocm") 要成功，交給 check_gpu_kernels 改裝 CPU 版、
    清掉選擇檔；不能在 install_ct2 就失敗、讓 main 中止（選擇檔留著 rocm，每次修復都卡住）。"""
    import zipfile

    ri.remember(True)
    _dists(monkeypatch, ri, {})
    shutil.copy2(ROOT / "requirements-win.txt", inst.ROOT / "requirements-win.txt")
    monkeypatch.setattr(inst, "PY", Path(sys.executable))
    monkeypatch.setattr(inst, "say", lambda *a: None)
    z = tmp_path / "ct2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(ri.CT2_WHEEL[0], b"wheel")

    def download(url, dest, sha, label="", part=(0, 1)):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(z, dest) if url == ri.CT2_ZIP[0] else dest.write_bytes(b"whl")
        return dest

    calls = []

    def pip(*a, **k):
        calls.append(a)
        if "--target" in a:
            _fake_pkg(Path(a[a.index("--target") + 1]), ri.CT2_VERSION, 0)
        return 0

    monkeypatch.setattr(inst, "download", download)
    monkeypatch.setattr(inst, "_sha", lambda p: ri.CT2_WHEEL[2])
    monkeypatch.setattr(inst, "pip", pip)
    assert inst.install_torch("rocm")
    assert (rocm.CT2_DIR / "ctranslate2").is_dir()
    deps = next(a for a in calls if "filelock" in a)
    assert "numpy==2.4.6" in deps and "pillow==13.0.0" in deps   # torchvision 要的，照 requirements-win.txt 釘住

    monkeypatch.setattr(inst, "probe", lambda *a, **k: (False, "no ROCm-capable device"))
    downgraded = []
    monkeypatch.setattr(inst, "install_torch", lambda t: downgraded.append(t) or True)
    assert inst.check_gpu_kernels("rocm") == "cpu"
    assert downgraded == ["cpu"] and not ri.chosen()


def test_ct2_check_empty_dir_fails(inst, ri, monkeypatch, tmp_path):
    """資料夾是空的：不能默默載入別處的 ctranslate2 還算通過。"""
    monkeypatch.setattr(inst, "PY", Path(sys.executable))
    other = tmp_path / "other"
    _fake_pkg(other, "4.9.2", 1)
    monkeypatch.setenv("PYTHONPATH", str(other))
    d = tmp_path / "empty"
    d.mkdir()
    (d / "torch.py").write_text("", "utf-8")
    assert ri.ct2_check(inst._SELF, d)[0] is False


def test_installer_progress_survives_cp950_stdout(tmp_path):
    """直接從 PowerShell 執行 installer.py、輸出被導向時是 cp950：進度列的「░」不能讓安裝中止。"""
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    code = ("import importlib.util, sys\n"
            "s = importlib.util.spec_from_file_location('inst_cp950', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
            "m.progress(0.5, '測試'); m.say('完成')\n")
    env = dict(os.environ, PYTHONIOENCODING="cp950", PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path / "installer.py")],
                       capture_output=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr.decode("cp950", "replace")
    assert "完成".encode("cp950") in r.stdout


def test_install_ort_rocm_uses_directml(inst, monkeypatch):
    calls = []
    monkeypatch.setattr(inst, "pip", lambda *a, **k: calls.append(a) or 0)
    inst.install_ort("rocm")
    assert any(f"onnxruntime-directml=={inst.ORT_VERSION}" in a for a in calls[-1])
    inst.install_ort("cu128")
    assert any(f"onnxruntime-gpu=={inst.ORT_VERSION}" in a for a in calls[-1])


def test_clean_stale_rocm_tops(inst, monkeypatch, capsys):
    f = inst.SP / "_rocm_sdk_core" / "bin" / "amdhip64.dll"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"x")
    inst.clean_stale()
    assert not f.exists()


@pytest.mark.parametrize("top", ["nvidia", "~orch"])
def test_clean_stale_keeps_a_library_inside_a_package_folder(inst, top):
    """有人把歌曲庫放在套件資料夾裡接用：更新清舊檔時不能把歌、錄音刪掉。"""
    song = inst.SP / top / "library" / "aaaaaaaaaa"
    (song / "takes").mkdir(parents=True)
    files = [song / "meta.json", song / "lead.flac", song / "takes" / "t.wav"]
    for f in files:
        f.write_bytes(b"x")
    inst.clean_stale()
    assert all(f.exists() for f in files)


def test_clean_stale_keeps_folders_it_cannot_read(inst, monkeypatch):
    """防毒、備份程式暫時擋住裡面的資料夾：不知道有沒有歌，整個留著。"""
    (inst.SP / "~orch" / "library").mkdir(parents=True)
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p=".": (_ for _ in ()).throw(PermissionError(13, "x")) if str(p).endswith("library") else real(p))
    monkeypatch.setattr(inst.shutil, "rmtree", lambda d, **k: pytest.fail(f"不能刪 {d}"))
    inst.clean_stale()


def test_repair_shortcuts_force_nvidia_or_amd():
    """開始選單的「強制使用顯示卡加速」修復分成 NVIDIA 和 AMD 兩個；舊版只有一個，固定裝 NVIDIA 版，升級時要刪掉。"""
    nsi = (Path(__file__).resolve().parents[1] / "installer" / "leihu.nsi").read_text("utf-8")
    assert re.search(r"修復（強制使用 NVIDIA 顯示卡加速）\.lnk\" \"\$PS\" .*install\.ps1.* -Repair -Gpu cu128'", nsi)
    assert re.search(r"修復（強制使用 AMD 顯示卡加速）\.lnk\" \"\$PS\" .*install\.ps1.* -Repair -Gpu rocm'", nsi)
    assert re.search(r'^\s*Delete "\$SMPROGRAMS\\\$\{APPNAME\}\\\$\{APPNAME\} 修復（強制使用顯示卡加速）\.lnk"', nsi, re.M)


@pytest.mark.parametrize("how", ["uninstall", "drop", "install"])
def test_songs_put_inside_the_ct2_folder_are_kept(inst, ri, monkeypatch, tmp_path, how):
    """有人把歌曲庫放在 rocm-ct2 裡：移除、重裝都只動 CTranslate2 本身。上次換到一半留下的 .old 也一樣。"""
    _fake_ct2_download(inst, ri, monkeypatch, tmp_path)
    _dists(monkeypatch, ri, {})
    monkeypatch.setattr(inst, "say", lambda *a: None)
    dirs = (rocm.CT2_DIR, rocm.CT2_DIR.with_name("rocm-ct2.old"), rocm.CT2_DIR.with_name("rocm-ct2.new"), inst.SP / "rocm_sdk")
    songs = [d / "library" / "0123456789" / "meta.json" for d in dirs]
    for i, f in enumerate(songs):   # 編號相同、內容不同：不能合併到別的資料夾
        f.parent.mkdir(parents=True)
        f.write_text(str(i), "utf-8")
    for d in dirs[:3]:
        (d / "ctranslate2").mkdir()
        (d / "ctranslate2" / "OLD").write_text("", "utf-8")
    assert {"uninstall": ri.uninstall, "drop": ri._drop_ct2, "install": ri.install_ct2}[how](inst._SELF)
    assert [f.read_text("utf-8") for f in songs] == ["0", "1", "2", "3"]
    assert not any((d / "ctranslate2" / "OLD").exists() for d in dirs[:3])
    assert [(d / "ctranslate2" / "NEW").exists() for d in dirs[:3]] == [how == "install", False, False]


@pytest.mark.parametrize("how", ["uninstall", "drop", "install"])
def test_ct2_that_cannot_be_removed_is_reported(inst, ri, monkeypatch, tmp_path, how):
    """防毒、備份程式擋住 ctranslate2 裡的資料夾，不知道有沒有歌：留著，但不能說清乾淨了，也不能裝到一半丟例外。"""
    _fake_ct2_download(inst, ri, monkeypatch, tmp_path)
    _dists(monkeypatch, ri, {})
    said = []
    monkeypatch.setattr(inst, "say", said.append)
    (rocm.CT2_DIR / "ctranslate2" / "locked").mkdir(parents=True)
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p=".": (_ for _ in ()).throw(PermissionError(13, "x")) if str(p).endswith("locked") else real(p))
    assert not {"uninstall": ri.uninstall, "drop": ri._drop_ct2, "install": ri.install_ct2}[how](inst._SELF)
    assert (rocm.CT2_DIR / "ctranslate2" / "locked").exists() and "沒有移除乾淨" in said[-1]


def test_songs_in_the_old_ct2_folder_are_not_moved(inst, ri, monkeypatch, tmp_path):
    """上次換到一半，只剩有歌的 .old：不能改名成 rocm-ct2，歌曲庫的位置會跑掉。"""
    _fake_ct2_download(inst, ri, monkeypatch, tmp_path)
    song = rocm.CT2_DIR.with_name("rocm-ct2.old") / "library" / "0123456789" / "meta.json"
    song.parent.mkdir(parents=True)
    song.write_text("{}", "utf-8")
    assert ri.install_ct2(inst._SELF)
    assert song.exists() and (rocm.CT2_DIR / "ctranslate2" / "NEW").exists()
