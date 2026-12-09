r"""錄一個版本在這台電腦上的效能基準（docs/refactor-port-plan.md 3.8）。

每首歌跑 N 次（次數寫在測試計畫的 perf 段落；沒給計畫是 3 次）tests/perf/run_perf.py，同時每 0.25 秒取樣那個行程和它底下所有子孫行程的記憶體
（working set、private bytes；內嵌 Python 沒有 psutil，用 Windows API），有 nvidia-smi 時每秒記顯示卡記憶體與使用率
（整張卡，含其他程式；所以另外記 idle_before 時的值當底）；沒有 nvidia-smi（AMD、Intel 顯示卡）時每秒讀 Windows 的
GPU Process Memory 計數器，只算被測程式行程樹的專用記憶體，沒有使用率。各階段取中位數，並列出最小、最大值看變異。

歌曲：
- 合成歌（一定會跑）：tests/private/numeric/inputs/sing.flac 接 7 次（約 3.6 分鐘），沒有授權問題，兩台電腦都能用；
- 真實歌曲：測試計畫（--plan，見 tests/numeric/plan.py）perf 段落指定的音檔，用路徑和 sha256 指定，不掃描資料夾。
  摘要只記編號、sha256、長度，不記檔名（檔名常是歌名）。
報告和 log 在 tests/private/upstream/<版本>/perf/<標籤>[-<計畫名稱>]/（不進 git）；
摘要寫到 tests/perf/baselines/<版本>-<標籤>[-<計畫名稱>].json（進 git）。同一時間只能錄一個基準（sandbox.acquire_recording）。
報告一定有「異常」（結束代碼、run.py 回報的問題、log 的 Traceback／改用 CPU／改在主程式裡執行／退回／卡住／逾時／
記憶體不足、子程式載入了別份程式），沒有就寫「無」；也列出執行條件和實際用的模型。

用法（repo 根目錄，用已安裝版本的內嵌 Python）：
  <python> tests/perf/baseline.py [git 參照，預設 v2.3.2] [--label=<這台電腦的名稱>] [--plan=<測試計畫 JSON>] [--quality=auto|standard]
  [--timeout=<每次執行的秒數上限，預設 7200>] [--device=auto|cpu] [--low-memory]
--low-memory：打開省記憶體模式（設定 low_memory；平常預設關），--label 要另外取名，不和預設的摘要混在一起。
有異常時結束代碼是 1。
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests" / "numeric"), str(ROOT / "tests" / "contract")]

import plan as PLAN  # noqa: E402  tests/numeric/plan.py
from baseline import KILL, TIMEOUT, device_report, kill_tree, log_alerts, machine  # noqa: E402  tests/numeric/baseline.py
from compare_upstream import EXPORT_CLEANED, EXPORT_NOTES, OUT, _git, commit_of, export, tools_dirty, write_summary  # noqa: E402

PRIVATE = ROOT / "tests" / "private"
MODELS = PRIVATE / "models"
SUMMARY = HERE / "baselines"
KEYS = ("ws_mb", "private_mb")


class _Mem(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS_EX
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _Entry(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def mem(pid: int) -> dict | None:
    """一個行程的記憶體（MiB，2^20 位元組；欄位名稱沿用 _mb）；行程已經結束、打不開就是 None。"""
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000 | 0x0010, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    if not h:
        return None
    m = _Mem()
    m.cb = ctypes.sizeof(m)
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(h), ctypes.byref(m), m.cb)
    k.CloseHandle(wintypes.HANDLE(h))
    return {"ws_mb": round(m.WorkingSetSize / 2**20), "private_mb": round(m.PrivateUsage / 2**20)} if ok else None


def descendants(root: int) -> list[tuple[int, str]]:
    """root 底下所有子孫行程的 (pid, 執行檔名)，用 Toolhelp32 行程快照。"""
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    e = _Entry()
    e.dwSize = ctypes.sizeof(e)
    kids: dict[int, list[tuple[int, str]]] = {}
    ok = k.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(e))
    while ok:
        kids.setdefault(e.th32ParentProcessID, []).append((e.th32ProcessID, e.szExeFile))
        ok = k.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(e))
    k.CloseHandle(wintypes.HANDLE(snap))
    # shortcut: 父行程結束後 pid 被重用時，不相干的行程可能被算進來；取樣只有幾分鐘、子行程都由被測程式自己起，先不處理
    out, seen, todo = [], {root}, [root]
    while todo:
        for pid, exe in kids.get(todo.pop(), []):
            if pid not in seen:
                seen.add(pid)
                out.append((pid, exe))
                todo.append(pid)
    return out


def sample(root: int) -> dict:
    """主程式、子孫行程合計、兩者合計的記憶體。"""
    s = mem(root) or dict.fromkeys(KEYS, 0)
    kids = [(exe, m) for pid, exe in descendants(root) if (m := mem(pid))]
    c = {k: sum(m[k] for _, m in kids) for k in KEYS}
    return {"t": time.time(), "main": s, "children": c, "total": {k: s[k] + c[k] for k in KEYS},
            "procs": sorted({exe for exe, _ in kids})}


def gpu_sample() -> dict | None:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5)
        used, util = (float(x) for x in r.stdout.strip().splitlines()[0].split(","))
        return {"t": time.time(), "mem_mb": used, "util": util, "src": "nvidia-smi"}
    except Exception:  # 沒有 nvidia-smi 或讀不到：不記
        return None


GPU_SRC = {"nvidia-smi": "nvidia-smi 的整張卡（含其他程式，看 idle_before 當底），使用率 %",
           "pdh": "Windows「GPU Process Memory」計數器的專用記憶體，只算被測程式和它的子程式（不含其他程式；沒有使用率）"}


class _PdhItem(ctypes.Structure):  # PDH_FMT_COUNTERVALUE_ITEM_W，值用 PDH_FMT_LARGE
    _fields_ = [("name", wintypes.LPWSTR), ("status", wintypes.DWORD), ("value", ctypes.c_longlong)]


def proc_mem_mb(items, pids: set[int]) -> int:
    """GPU Process Memory 的 (instance 名稱, 狀態, 位元組) 裡，pids 這些行程在各顯示卡上的合計（MiB）。
    instance 名稱是 pid_<pid>_luid_<…>_phys_<n>；狀態 0、1（PDH_CSTATUS_VALID_DATA、NEW_DATA）才算。"""
    total = 0
    for name, status, value in items:
        m = re.match(r"pid_(\d+)_", name or "")
        if m and int(m[1]) in pids and status in (0, 1):
            total += value
    return round(total / 2**20)


class GpuProcMem:
    """沒有 nvidia-smi 時（AMD、Intel 顯示卡）讀 Windows 的 GPU Process Memory 計數器（內嵌 Python 沒有 pywin32，用 PDH API）。"""

    def __init__(self):
        self.pdh = ctypes.windll.pdh
        self.q, self.c = wintypes.HANDLE(), wintypes.HANDLE()
        if (self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.q))
                or self.pdh.PdhAddEnglishCounterW(self.q, r"\GPU Process Memory(*)\Dedicated Usage", 0, ctypes.byref(self.c))):
            self.close()
            raise OSError("讀不到 GPU Process Memory 計數器")

    def close(self) -> None:
        """關掉 PDH query（可以重複呼叫）。"""
        if self.q:
            self.pdh.PdhCloseQuery(self.q)
            self.q = wintypes.HANDLE()

    def __call__(self, pids: set[int]) -> dict | None:
        if self.pdh.PdhCollectQueryData(self.q):
            return None
        size, n = wintypes.DWORD(0), wintypes.DWORD(0)
        self.pdh.PdhGetFormattedCounterArrayW(self.c, 0x400, ctypes.byref(size), ctypes.byref(n), None)  # 先問要多大
        buf = ctypes.create_string_buffer(size.value or 1)
        if self.pdh.PdhGetFormattedCounterArrayW(self.c, 0x400, ctypes.byref(size), ctypes.byref(n), buf):
            return None  # 兩次呼叫之間行程變多（PDH_MORE_DATA）等：這一秒不記
        arr = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
        items = [(arr[i].name, arr[i].status, arr[i].value) for i in range(n.value)]
        return {"t": time.time(), "mem_mb": proc_mem_mb(items, pids), "util": None, "src": "pdh"}


def gpu_reader():
    """每秒取樣顯示卡的函式（參數是被測程式的 pid）：有 nvidia-smi 用它；沒有就讀 Windows 計數器；都讀不到就不記。
    讀計數器時回傳的函式有 close()，取樣結束要呼叫（run_one）。"""
    if gpu_sample() is not None:
        return lambda root: gpu_sample()
    try:
        read = GpuProcMem()
    except OSError:
        return lambda root: None

    def sample(root: int) -> dict | None:
        return read({root, *(pid for pid, _ in descendants(root))})

    sample.close = read.close
    return sample


def synth_song() -> Path:
    """sing.flac 接 7 次的合成歌（每次重做，內容固定）。"""
    import numpy as np
    import soundfile as sf

    src = PRIVATE / "numeric" / "inputs" / "sing.flac"
    dst = PRIVATE / "perf" / "synth_sing_x7.flac"
    dst.parent.mkdir(parents=True, exist_ok=True)
    y, sr = sf.read(str(src), dtype="float32", always_2d=True)
    sf.write(str(dst), np.concatenate([y] * 7), sr, subtype="PCM_24")
    return dst


RUN_STATE = {"stopped": True, "kill_note": ""}  # run_one 最後一次逾時處理的結果


def ok_run(r: dict) -> bool:
    """成功的一次：結束代碼 0、有 run.json、不是中途中斷、工作都做完（run_perf 的 invalid 是空的）、
    這一次的 log 沒有異常（改用 CPU、退回標準模型等會讓時間不能比）。統計、啟動時間、摘要都用這個條件。"""
    return (r["rc"] == 0 and bool(r["run"]) and not r["run"].get("incomplete") and not r["run"].get("invalid", ["沒有 invalid 欄位"])
            and not r.get("alerts"))


def run_one(code: Path, song: Path, out: Path, quality: str, timeout: float, device: str = "auto",
            low_memory: bool = False) -> tuple[int | None, list[dict], list[dict], str]:
    """跑一次 run_perf.py 並取樣；超過 timeout 秒就結束整個行程樹，結束代碼回傳 None。"""
    log = out.with_suffix(".log")
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.Popen(
            [sys.executable, "-I", str(HERE / "run_perf.py"), str(code), str(song), str(MODELS), str(out),
             f"--quality={quality}", f"--device={device}"] + (["--low-memory"] if low_memory else []),
            stdout=f, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1"),
        )
        mems: list[dict] = []
        gpus: list[dict] = []
        stop = threading.Event()
        read_gpu = gpu_reader()

        def gpu_loop():
            while not stop.wait(1.0):
                if (g := read_gpu(p.pid)) is not None:
                    gpus.append(g)

        th = threading.Thread(target=gpu_loop, daemon=True)
        th.start()
        t0 = time.time()
        kill_note = ""
        timed_out = False
        stopped = True
        while p.poll() is None:
            if time.time() - t0 > timeout:
                timed_out = True
                stopped, kill_note = kill_tree(p)
                break
            mems.append(sample(p.pid))
            time.sleep(0.25)
        stop.set()
        th.join(timeout=5)
        if not th.is_alive():  # 取樣執行緒還卡在讀計數器時不關，免得關到正在用的 query
            getattr(read_gpu, "close", lambda: None)()
    if timed_out:  # 結束行程樹的結果寫回 log 檔（報告另外列在異常）
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"\n[baseline] 逾時，{'已結束整個行程樹' if stopped else '未確認全部停止'}"
                    f"{'：' + kill_note if kill_note else ''}\n")
    RUN_STATE["stopped"], RUN_STATE["kill_note"] = stopped, kill_note
    return (None if timed_out else p.returncode), mems, gpus, log.read_text("utf-8", errors="replace")


def per_phase(phases: list[dict], mems: list[dict], gpus: list[dict]) -> dict:
    out = {}
    for ph in phases:
        inside = [m for m in mems if ph["start"] <= m["t"] <= ph["end"]]
        g = [x for x in gpus if ph["start"] <= x["t"] <= ph["end"]]
        out[ph["name"]] = {
            "seconds": round(ph["end"] - ph["start"], 2),
            "ok": ph["ok"],
            "samples": len(inside),
            **{f"{grp}_{k}": max((m[grp][k] for m in inside), default=None) for grp in ("main", "children", "total")
               for k in KEYS},
            "procs": sorted({x for m in inside for x in m["procs"]}),
            "gpu_mem_mb": max((x["mem_mb"] for x in g), default=None),
            "gpu_util": max((x["util"] for x in g if x["util"] is not None), default=None),
        }
    return out


def stats(vals: list) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "—"
    med = statistics.median(vals)
    return f"{med:g}" if len(vals) == 1 else f"{med:g}（{min(vals):g}～{max(vals):g}）"


def gpu_tasks(log: str) -> list[str]:
    """log 裡每個顯示卡子程式工作的時間，例如「separate 13.2」。"""
    return [f"{m[1]} {m[2]}" for m in re.finditer(r"\[gpu\] (\w+) 完成（([\d.]+) 秒）", log)]


def main() -> int:  # noqa: C901
    sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    opt = dict(a[2:].split("=", 1) if "=" in a else (a[2:], "1") for a in sys.argv[1:] if a.startswith("--"))
    ref = args[0] if args else "v2.3.2"
    label = opt.get("label") or platform.node().lower()
    if "runs" in opt:
        print("--runs 已改成測試計畫：--plan=<JSON>（次數和歌曲都寫在計畫裡，見 tests/numeric/plan.py）")
        return 2
    plan = PLAN.load(opt["plan"], "perf") if opt.get("plan") else None
    runs = plan["runs"] if plan else 3
    quality = opt.get("quality", "auto")
    if not (PRIVATE / "numeric" / "inputs" / "sing.flac").exists() or not MODELS.exists():
        print("找不到 tests/private/numeric/inputs/sing.flac 或 tests/private/models（見計畫 3.8）")
        return 2
    from sandbox import acquire_recording

    notes = acquire_recording("perf/baseline.py " + " ".join(sys.argv[1:]))
    sub = f"{label}-{plan['name']}" if plan else label  # 不同計畫的輸出、摘要不互相覆蓋
    name, code = export(ref)
    notes += EXPORT_CLEANED
    if plan:
        notes.append(f"測試計畫 {plan['name']}（{plan['path'].name}）：每首 {runs} 次；真實歌曲 "
                     + f"{len(plan['songs'])} 首")
    base = OUT / name / "perf" / sub
    base.mkdir(parents=True, exist_ok=True)
    # 合成歌的「人聲」是 make_inputs 產生的旋律，高品質人聲模型（BS-RoFormer）整首歸成伴奏、評分沒有歌聲（8c 實測，
    # CPU、顯示卡結果一樣）；auto 時合成歌固定用標準品質，和沒有顯示卡時一樣，各環境才能比
    synth_q = "standard" if quality == "auto" else quality
    if synth_q != quality:
        notes.append("合成歌固定用標準分離品質（高品質人聲模型認不出合成的人聲）；真實歌曲照 " + quality)
    songs = [("synth", synth_song(), "合成（sing.flac × 7）", synth_q)]
    songs += [(s["id"], s["path"], f"測試計畫 {plan['name']}", quality) for s in (plan["songs"] if plan else [])]
    problems: list[str] = list(EXPORT_NOTES)
    results: dict[str, dict] = {}
    first_log = ""
    first_run = None
    all_logs: dict[str, str] = {}  # 每一次的 log：實際裝置逐次列
    gpu_srcs: set[str] = set()  # 顯示卡記憶體用哪種方式量（GPU_SRC）
    for sid, song, source, song_q in songs:
        sha = hashlib.sha256(song.read_bytes()).hexdigest()
        rec = {"sha256": sha, "source": source, "runs": []}
        for i in range(1, runs + 1):
            out = base / f"{sid}-run{i}"
            if out.exists():  # 不能讀到上一次留下的 run.json、phases.json
                import shutil

                shutil.rmtree(out)
            print(f"{sid} 第 {i} 次 → {out}", flush=True)
            rc, mems, gpus, log = run_one(code, song, out, song_q, float(opt.get("timeout", TIMEOUT)),
                                          opt.get("device", "auto"), "low-memory" in opt)
            gpu_srcs |= {g["src"] for g in gpus}
            if rc is None:
                from sandbox import clean_stale, mark_keep

                stopped = RUN_STATE["stopped"]
                problems += [f"{sid} 第 {i} 次超過 {opt.get('timeout', TIMEOUT)} 秒沒有結束，"
                             + ("已結束整個行程樹" if stopped else "未確認全部停止，沙盒保留") + "，結果不完整",
                             *([RUN_STATE["kill_note"]] if RUN_STATE["kill_note"] else []),
                             *(clean_stale() if stopped else [mark_keep(log, KILL["tree"], RUN_STATE["kill_note"])])]
            label_i = f"{sid} 第 {i} 次"
            all_logs[label_i] = log
            if rc:
                problems.append(f"{label_i} run_perf.py 結束代碼 {rc}（log：{out.with_suffix('.log')}）")
            rj = json.loads((out / "run.json").read_text("utf-8")) if (out / "run.json").exists() else None
            if rj is None:
                problems.append(f"{label_i} 沒有產生 run.json，結果不完整")
            else:
                problems += [f"{label_i}：{p}" for p in rj["problems"]]
            alerts = log_alerts(log, label_i)
            problems += alerts
            phases = json.loads((out / "phases.json").read_text("utf-8")) if (out / "phases.json").exists() else []
            r = {"rc": rc, "phases": per_phase(phases, mems, gpus), "gpu_tasks": gpu_tasks(log), "run": rj, "alerts": alerts}
            rec["runs"].append(r)
            (out / "samples.json").write_text(json.dumps({"mem": mems, "gpu": gpus}), "utf-8")
            if first_run is None and ok_run(r):
                first_run, first_log = rj, log
            if not RUN_STATE["stopped"]:  # 這首後面的次數也取消（外層再停掉後面的歌）
                break
        results[sid] = rec
        if not RUN_STATE["stopped"]:  # 殘留的行程會吃 CPU／顯示卡，後面的效能數字不能信
            problems.append(f"{sid} 逾時後沒確認行程都停了，後面的歌曲和次數全部取消")
            break
    mach = machine()
    tool = _git("rev-parse", "--short", "HEAD").strip()
    dirty = tools_dirty()
    env = (first_run or {}).get("environment") or {}
    probe = env.get("gpu_probe") or {}
    rep = [
        f"# 效能基準：{name}（{label}）",
        "",
        f"- 被測程式：`{name}`（commit {commit_of(code)}；{code}）",
        f"- 測試工具：commit `{tool}`" + ("，`tests/` 有未 commit 的修改" if dirty else ""),
        f"- Python：{sys.version.split()[0]}（{sys.executable}）",
        f"- 電腦：{mach['cpu']}（{mach['logical_cpus']} 個邏輯處理器）；{mach['ram_gb']} GB RAM；{mach['os']}",
        f"- 顯示卡：{mach['gpus']}；nvidia-smi：{mach['nvidia_smi']}",
        f"- 每首歌跑 {runs} 次；分離品質：{quality}；時間：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        "- 數字是中位數（括號是最小～最大）。時間單位秒、記憶體 MiB（2^20 位元組）；記憶體是各階段裡取樣到的最大值"
        "（每 0.25 秒取樣，working set／private bytes）。main＝被測程式的主程式，children＝它底下所有子程式",
        "- 顯示卡記憶體（每秒取樣）：" + ("；".join(GPU_SRC[s] for s in sorted(gpu_srcs))
                                   or "沒有取樣到（沒有 nvidia-smi，也讀不到 Windows 計數器）"),
        "",
        "## 異常",
        "",
        *([f"- {p}" for p in problems] or ["無"]),
        "",
        "## 執行條件（和平常使用不同的地方）",
        "",
        *[f"- {c}" for c in notes],
        *([f"- {c}" for c in (first_run or {}).get("conditions", [])] or ["（沒有 run.json，讀不到）"]),
        "",
        "## 實際使用的裝置與模型",
        "",
        f"- 顯示卡探測（子程式）：{json.dumps(probe, ensure_ascii=False) if probe else '沒有探測結果'}"
        "（只代表探測用的小運算能不能在顯示卡上跑；每一步實際用的裝置看下面的「實際裝置」）",
        *device_report(all_logs),
        f"- ONNX Runtime 可用的 provider：{env.get('onnx_providers')}",
        "- 套件：" + "、".join(f"{k} {v}" for k, v in env.items() if k not in ("onnx_providers", "gpu_probe", "executable")),
        "- log 的「[gpu] 顯示卡處理程式」是子程式的名稱，不代表一定用顯示卡",
    ]
    for sid, rec in results.items():
        songs_used = {json.dumps((r["run"] or {}).get("song", {}), ensure_ascii=False) for r in rec["runs"]}
        rep += [f"- {sid}：" + "；".join(sorted(songs_used))]
    dev = sorted({ln.strip()[:160] for ln in first_log.splitlines()
                  if re.search(r"(?i)\[cuda\]|\[ctranslate2\].*warning|\[separate\]", ln)})
    rep += [f"- log：{d}" for d in dev[:10]]
    startup = [r["run"]["startup"] for rec in results.values() for r in rec["runs"] if ok_run(r) and r["run"].get("startup")]
    rep += [
        "",
        "## 啟動",
        "",
        f"- import pipeline、share：{stats([s['import_pipeline_share'] for s in startup])} 秒；"
        f"import app：{stats([s['import_app'] for s in startup])} 秒（不含開伺服器、背景執行緒）",
    ]
    order = ["idle_before", "import", "separate", "pitch", "lyrics", "variant", "score", "export", "idle_after"]
    for sid, rec in results.items():
        dur = next(((r["run"] or {}).get("song", {}).get("duration") for r in rec["runs"] if r["run"]), None)
        rep += ["", f"## {sid}（{dur} 秒，sha256 {rec['sha256'][:12]}，{rec['source']}）", "",
                "| 階段 | 時間 | main ws | main private | children ws | children private | total private | 顯示卡記憶體 | 顯示卡使用率 |",
                "|---|---|---|---|---|---|---|---|---|"]
        for ph in order:
            # 只算成功的那幾次：結束代碼 0、有 run.json、這個階段沒有丟例外
            vals = [r["phases"][ph] for r in rec["runs"] if ok_run(r) and ph in r["phases"] and r["phases"][ph]["ok"]]
            if not vals:
                rep.append(f"| {ph} | 沒有成功的資料 | | | | | | | |")
                continue
            if len(vals) < len(rec["runs"]):
                ph = f"{ph}（{len(vals)}／{len(rec['runs'])} 次成功）"
            col = lambda k, vals=vals: stats([v[k] for v in vals])  # noqa: E731
            rep.append(f"| {ph} | {col('seconds')} | {col('main_ws_mb')} | {col('main_private_mb')} | "
                       f"{col('children_ws_mb')} | {col('children_private_mb')} | {col('total_private_mb')} | "
                       f"{col('gpu_mem_mb')} | {col('gpu_util')} |")
        rep += ["", "顯示卡子程式每個工作的時間（log 的「[gpu] … 完成」，每次一行）：", ""]
        rep += [f"- 第 {i} 次：{'、'.join(r['gpu_tasks']) or '（沒有）'}" for i, r in enumerate(rec["runs"], 1)]
    (base / "perf-report.md").write_text("\n".join(rep), "utf-8")
    SUMMARY.mkdir(exist_ok=True)
    summary = {
        "version": name,
        "label": label,
        "tool_commit": tool + ("+dirty" if dirty else ""),
        "machine": mach,
        "environment": {k: v for k, v in env.items() if k != "executable"},  # 不放含使用者名稱的路徑
        "commit": commit_of(code),
        "models": (first_run or {}).get("models"),
        "conditions": notes + ((first_run or {}).get("conditions") or []),
        "plan": {"name": plan["name"], "runs": runs, "songs": [s["id"] for s in plan["songs"]]} if plan else None,
        "quality": quality,
        "units": {"*_mb": "MiB（2^20 位元組）", "gpu_mem_mb": f"MiB（{'、'.join(sorted(gpu_srcs)) or '沒有取樣'}）", "gpu_util": "%", "seconds": "秒"},
        "runs_per_song": runs,
        "problems": problems,
        "songs": {sid: {"sha256": rec["sha256"], "source": rec["source"],
                        "runs": [{"ok": ok_run(r), "rc": r["rc"], "incomplete": bool((r["run"] or {}).get("incomplete")),
                                  "problems": (r["run"] or {}).get("problems", ["沒有 run.json"]),
                                  "invalid": (r["run"] or {}).get("invalid"), "alerts": r["alerts"],
                                  "phases": r["phases"], "gpu_tasks": r["gpu_tasks"],
                                  "startup": (r["run"] or {}).get("startup"), "song": (r["run"] or {}).get("song")}
                                 for r in rec["runs"]]}
                  for sid, rec in results.items()},
    }
    out_json = SUMMARY / f"{name}-{sub}.json"
    why = write_summary(out_json, summary, tuple(s["id"] for s in plan["songs"]) if plan else ())
    if why:
        problems.append(why)
        (base / "perf-report.md").write_text("\n".join(rep) + f"\n\n## 摘要沒有寫入\n\n- {why}\n", "utf-8")
        print(f"摘要沒有寫入（{out_json} 不是這一次的結果）：{why}")
    print("\n".join(rep))
    print(f"報告：{base / 'perf-report.md'}；摘要：{out_json}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
