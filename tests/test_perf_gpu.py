"""tests/perf/baseline.py 的顯示卡記憶體取樣：沒有 nvidia-smi（AMD、Intel 顯示卡）時改讀 Windows 的 GPU Process Memory 計數器。"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def P():
    spec = importlib.util.spec_from_file_location("perf_baseline", ROOT / "tests" / "perf" / "baseline.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_proc_mem_sums_only_the_tree(P):
    items = [("pid_10_luid_0x00000000_0x00017f32_phys_0", 0, 1500 * 2**20),
             ("pid_10_luid_0x00000000_0x0000abcd_phys_0", 0, 20 * 2**20),   # 同一個行程在另一張卡
             ("pid_11_luid_0x00000000_0x00017f32_phys_0", 1, 300 * 2**20),   # PDH_CSTATUS_NEW_DATA 也算
             ("pid_12_luid_0x00000000_0x00017f32_phys_0", 0, 999 * 2**20),   # 別的程式
             ("pid_13_luid_0x00000000_0x00017f32_phys_0", 0xC0000BBA, 5 * 2**20),  # 讀不到的值不算
             ("_Total", 0, 9999 * 2**20)]
    assert P.proc_mem_mb(items, {10, 11, 13}) == 1820


MiB = 2**20
pid_name = st.builds("pid_{}_luid_0x00000000_0x{:08x}_phys_{}".format,
                     st.integers(1, 40), st.integers(0, 2**32 - 1), st.integers(0, 1))
junk_name = st.sampled_from(["_Total", "", "pid__luid_0x0_phys_0", "pidx_10_luid", "luid_0x0_pid_10_phys_0", "pid_10"])
item = st.tuples(st.one_of(pid_name, junk_name),
                 st.sampled_from([0, 1, 2, 0x800007D2, 0xC0000BBA]),        # 只有 0、1 是讀得到的值
                 st.integers(0, 64 * 2**30))
pids = st.sets(st.integers(1, 40), max_size=10)


@given(st.lists(item, max_size=30), pids)
@example([("luid_0x0_pid_10_phys_0", 0, MiB)], {10})   # pid 不在開頭不算
@example([("pid_10", 0, MiB)], {10})                    # 後面沒有底線不算
def test_proc_mem_counts_only_valid_tree_items(P, items, tree):
    """只算 pid 在行程樹裡、狀態 0／1 的 instance；名稱不是 pid_<數字>_ 開頭的一律不算。"""
    def pid(n: str) -> int | None:   # pid_<數字>_ 開頭（後面一定還有底線）才算
        parts = n.split("_")
        return int(parts[1]) if len(parts) >= 3 and parts[0] == "pid" and parts[1].isdigit() else None

    want = sum(v for n, s, v in items if s in (0, 1) and pid(n) in tree)
    assert P.proc_mem_mb(items, tree) == round(want / MiB)


@given(st.lists(item, max_size=30), pids, pids, st.randoms())
def test_proc_mem_order_free_and_monotonic(P, items, a, b, rnd):
    shuffled = list(items)
    rnd.shuffle(shuffled)
    assert P.proc_mem_mb(shuffled, a) == P.proc_mem_mb(items, a)
    assert P.proc_mem_mb(items, a | b) >= P.proc_mem_mb(items, a)   # 行程樹多了行程，記憶體不會變少


def test_per_phase_without_util(P):
    gpus = [{"t": 1.0, "mem_mb": 1845, "util": None, "src": "pdh"}, {"t": 2.0, "mem_mb": 73, "util": None, "src": "pdh"}]
    ph = P.per_phase([{"name": "separate", "start": 0.0, "end": 3.0, "ok": True}], [], gpus)["separate"]
    assert ph["gpu_mem_mb"] == 1845
    assert ph["gpu_util"] is None


def test_reader_falls_back_to_counters(P, monkeypatch):
    monkeypatch.setattr(P, "gpu_sample", lambda: None)
    seen = []

    class Fake:
        def __call__(self, pids):
            seen.append(pids)
            return {"t": 0.0, "mem_mb": 7, "util": None, "src": "pdh"}

        def close(self):
            seen.append("closed")

    monkeypatch.setattr(P, "GpuProcMem", Fake)
    monkeypatch.setattr(P, "descendants", lambda root: [(root + 1, "python.exe")])
    read = P.gpu_reader()
    assert read(100)["mem_mb"] == 7
    read.close()   # run_one 取樣結束時呼叫
    assert seen == [{100, 101}, "closed"]


def test_reader_prefers_nvidia_smi(P, monkeypatch):
    monkeypatch.setattr(P, "gpu_sample", lambda: {"t": 0.0, "mem_mb": 512.0, "util": 3.0, "src": "nvidia-smi"})
    monkeypatch.setattr(P, "GpuProcMem", lambda: pytest.fail("有 nvidia-smi 時不該讀計數器"))
    assert P.gpu_reader()(100)["src"] == "nvidia-smi"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 計數器")
def test_counters_on_this_machine(P):
    try:
        read = P.GpuProcMem()
    except OSError:
        pytest.skip("這台電腦沒有 GPU Process Memory 計數器")
    try:
        g = read({os.getpid()})
        assert g is not None and g["src"] == "pdh" and g["mem_mb"] >= 0
    finally:
        read.close()
    assert not read.q
    read.close()   # 重複呼叫不會出錯
