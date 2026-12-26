"""第 8 批 8c：AMD 顯示卡實驗（PyTorch ROCm＋CTranslate2 ROCm）。

規則：ROCm 環境裡，載過 torch 的行程不在 CPU 上跑 CTranslate2（OpenMP #15 會中止整個行程），
CPU 的歌詞辨識交給不載 torch 的 WHISPER_CPU_POOL；NVIDIA、CPU 版完全照舊。
"""

from __future__ import annotations

import importlib.util
import json
import os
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
    (True, {"hold": False}, 600.0),     # ROCm：10 分鐘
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


def test_nvidia_wins_over_amd(inst, ri, hip, monkeypatch):
    hip[:] = DEV_BOX
    monkeypatch.setattr(inst, "_wmi_nvidia", lambda: ("NVIDIA GeForce RTX 4070", 560.94))
    monkeypatch.setattr(ri, "hip_devices", lambda _i: pytest.fail("有 NVIDIA 時不偵測 AMD"))
    _argv(monkeypatch)
    assert inst.detect_gpu()[0] in ("cu128", "cu126")
    assert not rocm.CHOICE_FILE.exists()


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


def test_every_download_is_pinned(ri):
    for _, size, sha in [*ri.WHEELS, ri.CT2_ZIP, ri.CT2_WHEEL]:
        assert size > 0 and len(sha) == 64 and int(sha, 16) >= 0
    assert all(u.startswith("https://") for u, _, _ in [*ri.WHEELS, ri.CT2_ZIP])
    assert ri._wanted()["torch"] == "2.15.0+rocm10.2.0" and ri._wanted()["rocm"] == "10.2.0"
