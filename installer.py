"""雷虎練唱台 安裝／修復程式（Windows）。

由安裝程式（install.ps1）在 Python 準備好之後執行，也可以從開始選單的「修復與更新」執行：
    python\\python.exe installer.py [--repair] [--launch]

做的事：
  1. 關閉正在執行的雷虎練唱台
  2. 偵測 NVIDIA 或支援的 AMD 顯示卡，安裝相符的 PyTorch（CUDA 12.8／12.6、ROCm 或 CPU 版）
  3. 安裝其餘套件，並固定 ONNX Runtime 1.22（CUDA 12）
  4. 清掉舊版殘留檔案，檢查每個元件都能正常載入
  5. 預先下載 AI 模型
紀錄寫在 logs\\install.log。
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

# fork（8c）：沒經過 install.ps1（它設 PYTHONIOENCODING=utf-8）而輸出被導向時，繁中 Windows 用 cp950，
# 進度列的「░」會 UnicodeEncodeError 讓安裝中止；印不出來的字改成「?」
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(errors="replace")

ROOT = Path(__file__).resolve().parent
PY = Path(sys.executable).with_name("python.exe")
PYW = Path(sys.executable).with_name("pythonw.exe")
SP = Path(sys.prefix) / "Lib" / "site-packages"
(ROOT / "logs").mkdir(exist_ok=True)
LOG = open(ROOT / "logs" / "install.log", "a", encoding="utf-8", buffering=1)
if str(ROOT) not in sys.path:   # 內嵌 Python 的 ._pth 不一定會加腳本所在的資料夾
    sys.path.insert(0, str(ROOT))
from leihu import rocm, rocm_install  # noqa: E402  fork（8c、8d）：AMD 顯示卡加速（ROCm）


class _Self:
    """rocm_install 用：讀這個模組目前的函式（直接執行時模組名稱是 __main__，測試會換掉其中幾個）。"""

    def __getattr__(self, name):
        return globals()[name]


_SELF = _Self()

TORCH = {"torch": "2.11.0", "torchaudio": "2.11.0", "torchvision": "0.26.0"}
ORT_VERSION = "1.22.0"
SEP_MODELS = ["UVR-MDX-NET-Inst_HQ_3.onnx", "UVR_MDXNET_KARA_2.onnx"]
WHISPER = "large-v3-turbo"
CONFIG_WAIT = 60.0   # 秒；同 pipeline.CONFIG_WAIT
HQ_MODELS_ARG = "--hq-models"   # 安裝頁勾了「先下載高品質分離模型」（install.ps1 -HqModels）

if sys.platform == "win32":
    import ctypes
    ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)   # DLL 錯誤不要跳視窗卡住


_bar = {"on": False, "base": 0.0, "span": 0.0, "pct": -1, "detail": ""}



def models_root() -> Path:
    """2.3.0：模型可以搬到別的位置（config.json 的 models_dir）。
    fork：檔案暫時讀不到（防毒、備份程式鎖住）就等，同 pipeline._config_text；一直讀不到丟 OSError。
    當成沒搬過的話，會把 1.7 GB 的模型下載到預設位置。"""
    end = time.monotonic() + CONFIG_WAIT
    while True:
        try:
            d = json.loads((ROOT / "config.json").read_text("utf-8")).get("models_dir")
            return Path(d) if d else ROOT / "models"
        except (FileNotFoundError, ValueError, AttributeError, TypeError):   # 沒有設定檔，或內容壞掉、不是物件
            return ROOT / "models"
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.2)

def _clear_bar() -> None:
    if _bar["on"]:
        print("\r" + " " * 100 + "\r", end="", flush=True)
        _bar["on"] = False


def say(msg: str = "") -> None:
    _clear_bar()
    print(msg, flush=True)
    LOG.write(msg + "\n")


def _title(text: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(text)
        except Exception:
            pass


def stage(n: int, total: int, title: str, start: float, end: float) -> None:
    """開始一個步驟；start/end 是這個步驟在總進度中的範圍（0–100）。"""
    say(f"\n[{n}/{total}] {title}")
    _bar.update(base=start, span=end - start)
    progress(0, title)


def progress(frac: float, detail: str = "") -> None:
    """在同一行更新總進度條，並把百分比顯示在視窗標題。"""
    frac = max(0.0, min(1.0, frac))
    pct = int(_bar["base"] + _bar["span"] * frac)
    detail = (detail or _bar["detail"])[:46]
    if pct == _bar["pct"] and detail == _bar["detail"] and _bar["on"]:
        return
    _bar.update(pct=pct, detail=detail)
    filled = pct * 30 // 100
    line = f"  總進度 [{'█' * filled}{'░' * (30 - filled)}] {pct:3d}%  {detail}"
    print("\r" + line.ljust(98), end="", flush=True)
    _bar["on"] = True
    _title(f"雷虎練唱台 Fork 安裝中 {pct}%（請勿關閉）")
    try:
        (ROOT / "logs" / "progress.json").write_text(json.dumps({"percent": pct, "detail": detail}, ensure_ascii=False), "utf-8")
    except OSError:
        pass


RUN_TIMEOUT = 7200   # fork（O21）：pip 等子程序的整體逾時（秒）。PyTorch 約 2.8 GB，慢的網路也要留足時間


def _kill_tree(p: subprocess.Popen) -> None:
    """逾時：連同子程序一起結束。"""
    try:
        ok = subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, timeout=15).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        ok = False
    if not ok:   # taskkill 被擋住、卡住：至少結束它本身，不要永遠等下去
        p.kill()


def run(args: list[str], quiet: bool = True, on_line=None) -> int:
    LOG.write("> " + " ".join(args) + "\n")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PIP_DISABLE_PIP_VERSION_CHECK="1",
               PIP_NO_WARN_SCRIPT_LOCATION="1")
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", env=env)
    import queue
    import threading
    timed_out = []
    lines: queue.Queue = queue.Queue()

    def pump():   # 另一個執行緒讀：結束不掉的子程序還拿著輸出時，讀的人會一直等
        for ln in p.stdout:
            lines.put(ln)
        lines.put(None)

    def kill():   # 網路卡住時不會永遠停在這裡
        timed_out.append(True)
        _kill_tree(p)
        lines.put(None)
    threading.Thread(target=pump, daemon=True).start()
    timer = threading.Timer(RUN_TIMEOUT, kill)
    timer.daemon = True
    timer.start()
    try:
        for line in iter(lines.get, None):
            line = line.rstrip()
            LOG.write("  " + line + "\n")
            if on_line:
                on_line(line)
            if not quiet or line.startswith("ERROR"):
                say("  " + line[:150])
        code = p.wait()
    finally:
        timer.cancel()
    if timed_out:
        say(f"  ! 執行超過時間限制，已停止：{' '.join(args[:4])}")
        return code or 1
    return code


def pip(*args: str, on_line=None) -> int:
    return run([str(PY), "-m", "pip", *args], on_line=on_line)


def powershell(script: str, **env: str) -> str:
    """env：傳給腳本的值（腳本裡用 $env:名稱 讀）。路徑一律這樣傳，不嵌進腳本字串（fork，38：
    路徑含「'」時腳本會語法錯誤，也能被注入指令）。"""
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", enc], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=dict(os.environ, **env), timeout=120)
    except subprocess.TimeoutExpired:   # WMI 卡住時不讓安裝程式一直停著：當成沒有輸出（找不到程序／顯示卡）
        LOG.write("powershell timeout\n")
        return ""
    return r.stdout.strip()


def probe(code: str, *args, timeout: int = 90, mask: bool = True) -> tuple[bool, str]:
    """另開程序執行一小段檢查；逾時就連同子程序一起結束。
    fork（M3）：路徑一律用 argv 傳，不嵌進程式碼字串（使用者名稱含「'」時會 SyntaxError，也能被注入程式碼）：
    子程序的 sys.argv[1] 固定是 ROOT，args 從 sys.argv[2] 開始。
    fork（8d）：mask 時子程序只看得到選擇檔記的 AMD 顯示卡（rocm.visible_env）；偵測顯示卡時不遮。"""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", **(rocm.visible_env() if mask else {}))
    p = subprocess.Popen([str(PY), "-c", "import sys; sys.path.insert(0, sys.argv[1])\n" + code,
                          str(ROOT), *map(str, args)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", env=env)
    try:
        out, _ = p.communicate(timeout=timeout)
        LOG.write(f"probe exit {p.returncode}: {out[-1500:]}\n")
        last = (out or "").strip().splitlines()
        return p.returncode == 0, last[-1] if last else ""
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        with contextlib.suppress(subprocess.TimeoutExpired):   # 它開的程式還沒結束的話，輸出不會關：不等
            p.communicate(timeout=10)
        return False, "逾時（卡住）"


# ---------------------------------------------------------------- 步驟

def stop_app() -> None:
    out = powershell(
        "$ErrorActionPreference='SilentlyContinue'; $ProgressPreference='SilentlyContinue';"
        "$all = Get-CimInstance Win32_Process;"
        "$keep = @(); $p = %d; while ($p) { $keep += $p; $p = ($all | Where-Object ProcessId -eq $p).ParentProcessId; if ($keep.Count -gt 8) { break } };"
        "$all | Where-Object { ($_.Name -like 'python*.exe') -and ($keep -notcontains $_.ProcessId) -and "
        # fork（38）：路徑用環境變數傳、用 StartsWith 比對。嵌進單引號字串時路徑含「'」會語法錯誤，-like 還會把 [ ] 當萬用字元
        "$_.ExecutablePath -and $_.ExecutablePath.StartsWith($env:LEIHU_PREFIX, [StringComparison]::OrdinalIgnoreCase) }"
        " | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }"
        % os.getpid(), LEIHU_PREFIX=str(Path(sys.prefix)) + os.sep)
    if out:
        say(f"  已關閉正在執行的雷虎練唱台（{out.count(chr(10)) + 1} 個程序）")
        time.sleep(2)


def _smi_candidates() -> list[str]:
    win = os.environ.get("SystemRoot", r"C:\Windows")
    pf = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", r"C:\Program Files")
    c = [shutil.which("nvidia-smi") or "",
         rf"{win}\System32\nvidia-smi.exe", rf"{win}\Sysnative\nvidia-smi.exe",
         rf"{pf}\NVIDIA Corporation\NVSMI\nvidia-smi.exe"]
    # 新版驅動也會放一份在 DriverStore
    c += [str(x) for x in Path(rf"{win}\System32\DriverStore\FileRepository").glob("nv*/nvidia-smi.exe")]
    return [x for x in dict.fromkeys(c) if x and Path(x).exists()]


def _driver_to_cuda(driver: float) -> tuple[int, int]:
    """NVIDIA 驅動版本 → 最高支援的 CUDA 版本（Windows）。"""
    for need, cuda in ((580.0, (13, 0)), (570.0, (12, 8)), (560.7, (12, 6)), (550.0, (12, 4)), (527.4, (12, 0))):
        if driver >= need:
            return cuda
    return (11, 0)


def _wmi_nvidia() -> tuple[str, float | None]:
    """用 Windows 的顯示卡資訊（不需要 nvidia-smi）找 NVIDIA 顯示卡和驅動版本。"""
    out = powershell("Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name + '|' + $_.DriverVersion }")
    LOG.write("WMI video: " + out.replace("\n", " ; ") + "\n")
    for line in out.splitlines():
        name, _, ver = line.partition("|")
        if "nvidia" in name.lower():
            digits = "".join(ver.split(".")[-2:]) if ver.count(".") >= 3 else ""
            drv = float(f"{digits[-5:-2]}.{digits[-2:]}") if len(digits) >= 5 and digits.isdigit() else None
            return name.strip(), drv
    return "", None


def detect_gpu() -> tuple[str, str]:
    """回傳 (PyTorch 套件來源標籤, 說明)。偵測過程全部寫進 install.log。"""
    forced = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--gpu=")), "")
    if forced == "rocm":   # fork（8c）：AMD 顯示卡加速
        return rocm_install.select(_SELF)
    if not forced and rocm_install.chosen():   # 選了之後更新沿用
        tag, why = rocm_install.select(_SELF)
        if tag != "cpu":
            return tag, why
        LOG.write(f"上次選了 ROCm，這次不能用：{why}；改偵測 NVIDIA 顯示卡\n")   # 例如換成 NVIDIA 卡
    if forced in ("cu128", "cu126", "cpu"):
        if forced == "cpu":
            rocm_install.opt_out()   # 8d：之後不自動裝 ROCm
        else:
            rocm_install.remember(False)
        return forced, f"依指定安裝 {forced} 版"
    gpu, cuda, driver, cap = "", None, None, None
    for exe in _smi_candidates():
        try:
            r = subprocess.run([exe, "--query-gpu=name,driver_version", "--format=csv,noheader"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            full = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=30).stdout
            LOG.write(f"nvidia-smi {exe}: rc={r.returncode} {r.stdout.strip()} {r.stderr.strip()[:200]}\n")
        except Exception as e:
            LOG.write(f"nvidia-smi {exe}: {type(e).__name__}: {e}\n")
            continue
        first = r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
        if "," in first:
            gpu, _, dv = first.partition(",")
            gpu = gpu.strip()
            try:
                driver = float(".".join(dv.strip().split(".")[:2]))
            except ValueError:
                pass
        m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", full)
        if m:
            cuda = (int(m.group(1)), int(m.group(2)))
        if gpu and cap is None:
            try:   # 顯示卡架構（例如 6.1＝GTX 10 系列、8.6＝RTX 30 系列、12.0＝RTX 50 系列）；舊驅動不支援這個欄位
                rc = subprocess.run([exe, "--query-gpu=compute_cap", "--format=csv,noheader"], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=30)
                mc = re.match(r"\s*(\d+)\.(\d+)", rc.stdout or "")
                if rc.returncode == 0 and mc:
                    cap = (int(mc.group(1)), int(mc.group(2)))
                LOG.write(f"compute_cap: rc={rc.returncode} {rc.stdout.strip()}\n")
            except Exception as e:
                LOG.write(f"compute_cap: {type(e).__name__}: {e}\n")
        if gpu or cuda:
            break
    if not gpu:   # 找不到 nvidia-smi 或它執行失敗：改看 Windows 的顯示卡清單
        gpu, driver = _wmi_nvidia()
    if not gpu:   # fork（8d）：沒有 NVIDIA 時，支援的 AMD 獨立顯示卡自動裝 ROCm 版
        return rocm_install.auto(_SELF) or ("cpu", "沒有偵測到 NVIDIA 或支援的 AMD 顯示卡，安裝 CPU 版（處理會比較慢）")
    if cuda is None and driver:
        cuda = _driver_to_cuda(driver)
    say(f"  偵測到 {gpu}（驅動 {driver or '版本不明'}，支援 CUDA {'%d.%d' % cuda if cuda else '不明'}"
        f"{'，架構 %d.%d' % cap if cap else ''}）")
    if cap is not None and cap < (5, 0):
        return "cpu", f"{gpu} 太舊，PyTorch 已不支援，安裝 CPU 版（處理會比較慢）"
    if cap is not None and cap < (7, 5):
        # GTX 10 系列以前（Pascal、Maxwell、Volta）：CUDA 12.8 版的 PyTorch 已不支援，只能用 12.6 版
        if cuda is None or cuda >= (12, 6):
            return "cu126", f"{gpu}，安裝顯示卡加速版（CUDA 12.6，支援較舊的顯示卡）"
        return "cpu", (f"{gpu} 的驅動程式太舊（支援到 CUDA {cuda[0]}.{cuda[1]}），先安裝 CPU 版。"
                       "更新顯示卡驅動後執行「修復與更新」即可改用顯示卡")
    if cuda is None:   # 有 NVIDIA 卡但讀不到版本：裝相容性較好的 12.6 版，安裝後再確認能不能用
        return "cu126", f"{gpu}：讀不到驅動版本，先安裝 CUDA 12.6 版"
    if cuda >= (12, 8):
        return "cu128", f"{gpu}，安裝顯示卡加速版（CUDA 12.8）"
    if cuda >= (12, 6):
        return "cu126", f"{gpu}，安裝顯示卡加速版（CUDA 12.6）"
    return "cpu", (f"{gpu} 的驅動程式太舊（支援到 CUDA {cuda[0]}.{cuda[1]}），先安裝 CPU 版。"
                   "更新顯示卡驅動後執行「修復與更新」即可改用顯示卡")


def installed_versions() -> dict:
    import importlib.metadata as md
    out = {}
    for name in list(TORCH) + ["onnxruntime", "onnxruntime-gpu"]:
        try:
            out[name] = md.version(name)
        except md.PackageNotFoundError:
            pass
    return out


DL = ROOT / "downloads"   # 安裝檔暫存（中斷後重裝可以接著下載）


def _fmt_mb(n: float) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _part_complete(e: Exception, have: int, tmp: Path, sha256: str, last: bool) -> bool:
    """fork：下載失敗後要不要直接用 .part。上次中斷在改名前、.part 已經下載完時，從檔尾續傳會回 416：
    核對正確就用（回 True）；不正確就刪掉，下次從頭下載。最後一次還是失敗就丟出原本的錯誤。"""
    if have and getattr(e, "code", None) == 416:
        if not sha256 or _sha(tmp) == sha256:
            return True
        tmp.unlink(missing_ok=True)
    if last:
        raise e
    return False


def download(url: str, dest: Path, sha256: str = "", label: str = "", part: tuple[float, float] = (0, 1)) -> Path:
    """下載檔案並更新進度條；中斷過的檔案會從斷點續傳，下載完核對 SHA-256。"""
    import urllib.request
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    if dest.exists() and (not sha256 or _sha(dest) == sha256):
        return dest
    dest.unlink(missing_ok=True)
    for attempt in range(4):
        have = tmp.stat().st_size if tmp.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": "LeihuLiantai-installer",
                                                   **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:   # 伺服器不支援續傳：從頭來
                    have = 0
                total = have + int(r.headers.get("Content-Length") or 0)
                with open(tmp, "ab" if have else "wb") as f:
                    done, t0 = have, time.time()
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        speed = (done - have) / max(0.5, time.time() - t0)
                        frac = done / total if total else 0
                        progress(part[0] + (part[1] - part[0]) * frac,
                                 f"{label} {_fmt_mb(done)}/{_fmt_mb(total)}  {speed / 1e6:.1f} MB/s")
                if total and done < total:   # 伺服器提早結束連線：當成網路錯誤，下一輪從斷點續傳
                    raise OSError("連線中斷")
            break
        except Exception as e:
            LOG.write(f"download {url} attempt {attempt + 1}: {e}\n")
            if _part_complete(e, have, tmp, sha256, last=attempt == 3):
                break
            time.sleep(3)
    if sha256 and _sha(tmp) != sha256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{dest.name} 下載不完整（檢查碼不符），請重新執行安裝")
    tmp.replace(dest)
    return dest


class NoChecksum(RuntimeError):
    """PyTorch 套件清單沒有檢查碼。pip 用同一份清單，也沒辦法核對，所以不能改走 pip。"""


def _wheel_links(tag: str) -> list[tuple[str, str, str]]:
    """從 PyTorch 官方套件清單找出三個 wheel 的網址與檢查碼。"""
    import urllib.parse
    import urllib.request
    out = []
    for name, ver in TORCH.items():
        index = f"https://download.pytorch.org/whl/{tag}/{name}/"
        html = urllib.request.urlopen(urllib.request.Request(index, headers={"User-Agent": "LeihuLiantai-installer"}),
                                      timeout=60).read().decode("utf-8", "replace")
        fname = f"{name}-{ver}%2B{tag}-cp311-cp311-win_amd64.whl"
        m = re.search(r'href="([^"]*' + re.escape(fname) + r')(?:#sha256=([0-9a-f]{64}))?"', html)
        if not m:
            raise RuntimeError(f"清單裡找不到 {fname}")
        if not m.group(2):   # 沒有檢查碼：直接下載和 pip 都沒辦法核對，停止安裝（O13）
            raise NoChecksum(f"清單裡的 {fname} 沒有檢查碼")
        out.append((urllib.parse.urljoin(index, m.group(1)), urllib.parse.unquote(fname), m.group(2)))
    return out


def torch_ok() -> bool:
    ok, out = probe("import torch, torchvision, torchaudio; print(torch.__version__)", timeout=180)
    return ok


GPU_TEST = ("import torch; assert torch.cuda.is_available(), 'CUDA 無法使用'; "
            "x = torch.ones(64, device='cuda'); print(torch.cuda.get_device_name(0), float((x * 2).sum()))")


def check_gpu_kernels(tag: str) -> str | None:
    """實際在顯示卡上跑一個小運算。這張卡不被這個版本支援（no kernel image）時，改裝 12.6 版，再不行就改 CPU 版。
    fork（8c）：改裝也失敗時回傳 None（原本回傳原來的 tag：torch 已經移除了，main 卻照樣往下裝、寫完成標記）。"""
    while tag != "cpu":
        ok, out = probe(GPU_TEST)
        if ok:
            say(f"  ✓ 顯示卡運算測試通過（{out}）")
            return tag
        nxt = "cu126" if tag == "cu128" else "cpu"
        say(f"  ! 顯示卡運算測試失敗（{out[:160]}），改裝{'CUDA 12.6 版' if nxt == 'cu126' else ' CPU 版'}…")
        if tag == "rocm":
            rocm_install.mark_failed()   # 下次修復不再自動試 ROCm（ROCm 套件由 install_torch("cpu") 移除）
        pip("uninstall", "-y", *TORCH)
        if not install_torch(nxt):
            return None
        tag = nxt
    return tag


def _verified_links(tag: str) -> list[tuple[str, str, str]]:
    """套件清單（含檢查碼）。連不上重試 3 次；沒有檢查碼（NoChecksum）不重試。"""
    for attempt in range(3):
        try:
            return _wheel_links(tag)
        except NoChecksum:
            raise
        except Exception as e:
            LOG.write(f"wheel links {tag} attempt {attempt + 1}: {e}\n")
            if attempt == 2:
                raise
            time.sleep(3)
    raise AssertionError("unreachable")


def _download_wheels(links: list[tuple[str, str, str]]) -> list[Path]:
    files = []
    for i, (url, fname, sha) in enumerate(links):
        # torch 本體佔了絕大部分，給它進度條的 85%
        part = (0, 0.85) if i == 0 else (0.85 + 0.05 * (i - 1), 0.85 + 0.05 * i)
        files.append(download(url, DL / fname, sha, fname.split("-")[0], part))
    return files


def install_torch(tag: str) -> bool:
    # fork（8c）：換成其他版本前先移除 ROCm 的東西（-Gpu cpu 不會經過 check_gpu_kernels；中斷的安裝可能只剩一部分）
    if tag != "rocm" and rocm_install.leftovers(SP) and not rocm_install.uninstall(_SELF):
        return False   # 沒清乾淨就不往下裝、不寫完成標記
    if tag == "rocm":
        return rocm_install.install(_SELF)
    want = {k: f"{v}+{tag}" for k, v in TORCH.items()}
    have = installed_versions()
    if all(have.get(k) == v for k, v in want.items()):
        if torch_ok():
            say(f"  PyTorch 已是正確版本（{want['torch']}）")
            progress(1, "PyTorch 已安裝")
            return True
        say("  PyTorch 檔案不完整（可能是上次安裝中斷），重新安裝…")
    say(f"  下載 PyTorch {TORCH['torch']}（{tag}）{'，約 2.8 GB' if tag != 'cpu' else '，約 200 MB'}…")
    try:
        links = _verified_links(tag)
    except Exception as e:   # O13：拿不到含檢查碼的清單，直接下載和 pip 都沒辦法核對：停止
        say(f"  ! 取得 PyTorch 套件清單失敗（{e}），沒有檢查碼就不安裝。請確認網路連線後重新執行")
        return False
    try:
        files = _download_wheels(links)
    except Exception as e:
        say(f"  直接下載失敗（{e}），改由 pip 下載（核對同樣的檢查碼）…")
        files = []
    progress(0.95, "安裝 PyTorch 套件")
    if files:
        code = pip("install", "--force-reinstall", "--no-deps", *map(str, files))
    else:
        # O13：pip 預設遇到沒有檢查碼的連結也會安裝，所以用清單的檢查碼加 --require-hashes
        req = DL / f"torch-{tag}-hashes.txt"
        req.parent.mkdir(parents=True, exist_ok=True)
        req.write_text("".join(f"{k}=={v}+{tag} --hash=sha256:{sha}\n"
                               for (k, v), (_, _, sha) in zip(TORCH.items(), links, strict=True)), "utf-8")
        code = pip("install", "--force-reinstall", "--no-deps", "--require-hashes", "-r", str(req),
                   "--index-url", f"https://download.pytorch.org/whl/{tag}",
                   on_line=lambda l: progress(0.5, l.strip()[:46]) if "Downloading" in l else None)
    if code and tag == "cu128":
        say("  CUDA 12.8 版安裝失敗，改試 CUDA 12.6 版…")
        return install_torch("cu126")
    if code == 0:
        # 上面用 --no-deps 只裝了 PyTorch 本體；接下來的顯示卡測試要 import torch，
        # 先補裝它需要的套件（typing_extensions、sympy 等），不然全新安裝會被誤判成顯示卡不能用而降級成 CPU 版
        if pip("install", *[f"{k}=={v}" for k, v in want.items()]):
            say("  ! PyTorch 需要的套件沒有裝好，稍後安裝其他套件時會再補上")
        for f in files:   # 裝好了就刪掉暫存的安裝檔，省下約 3 GB
            f.unlink(missing_ok=True)
        progress(1, "PyTorch 安裝完成")
    return code == 0


def install_packages(tag: str) -> bool:
    # 鎖住 PyTorch 版本，避免其他套件把它換掉
    cons = ROOT / "logs" / "_constraints.txt"
    have = installed_versions()
    cons.write_text("\n".join(f"{k}=={have[k]}" for k in TORCH if k in have) + "\n", "utf-8")
    say("  安裝其他套件（分離、音高、歌詞辨識、YouTube、視窗介面）…")
    # 內嵌版 Python 會忽略 PYTHONPATH，pip 的隔離建置環境找不到 setuptools；
    # 先裝好 setuptools，再用 --no-build-isolation 建置唯一沒有預編譯檔的 proxy_tools（純 Python）
    pip("install", "setuptools", "wheel")
    pip("install", "--no-build-isolation", "proxy_tools==0.1.0")
    seen = {"n": 0}

    def on_line(line: str) -> None:
        m = re.match(r"\s*(Collecting|Requirement already satisfied:)\s+([A-Za-z0-9_.\-]+)", line)
        if m:
            seen["n"] += 1
            progress(min(0.92, seen["n"] / 95), f"套件：{m.group(2)}")
        elif "Downloading" in line:
            mm = re.search(r"Downloading\s+(\S+)\s*\(([^)]+)\)", line)
            if mm:
                progress(min(0.92, seen["n"] / 95), f"下載 {mm.group(1).split('/')[-1][:28]} {mm.group(2)}")
        elif line.startswith("Installing collected packages"):
            progress(0.93, "安裝中…")

    code = pip("install", "-r", str(ROOT / "requirements-win.txt"), "-c", str(cons), "--upgrade-strategy",
               "only-if-needed", on_line=on_line)
    if code:
        say("  第一次安裝沒有成功，改用不隔離的建置方式重試…")
        code = pip("install", "--no-build-isolation", "-r", str(ROOT / "requirements-win.txt"), "-c", str(cons),
                   "--upgrade-strategy", "only-if-needed")
    if code:
        return False
    pip("install", "-U", "yt-dlp")   # YouTube 常改版，下載工具保持最新
    # faster-whisper 會帶進 CPU 版 onnxruntime；換成固定版本（顯示卡用 CUDA 12 版）
    return install_ort(tag)


def install_ort(tag: str) -> bool:
    """fork（第 8 批）：三個 onnxruntime 套件都裝在同一個 onnxruntime 資料夾，先全部移除再裝，不會混裝。
    沒有 NVIDIA 時裝 DirectML 版：CPU 的輸出和 CPU 版逐位元相同，設定 LEIHU_DIRECTML=1 才會用顯示卡。"""
    pkg = "onnxruntime-gpu" if tag in ("cu128", "cu126") else "onnxruntime-directml"   # 8c：rocm 也裝 DirectML 版
    pip("uninstall", "-y", "onnxruntime", "onnxruntime-gpu", "onnxruntime-directml")
    return pip("install", "--force-reinstall", "--no-deps", f"{pkg}=={ORT_VERSION}") == 0


def clean_stale() -> None:
    """刪掉套件資料夾裡不屬於目前版本的殘留檔案（之前更新時被鎖住沒刪掉的舊 DLL）。"""
    import importlib.metadata as md
    owned = set()
    for dist in md.distributions():
        for f in dist.files or []:
            owned.add((SP / f).resolve())
    removed = 0
    # fork（8c）：ROCm 的頂層資料夾換回 CPU 後沒有套件擁有，和 nvidia 一樣照清
    always = ("nvidia", *rocm_install.TOPS)
    for top in ("torch", "torchvision", "torchaudio", "onnxruntime", *always):
        d = SP / top
        if not d.exists() or rocm_install.has_songs(d):   # fork：裡面有歌（有人把歌曲庫放進來）就整個留著；套件沒有這個檔名
            continue
        root = d.resolve()
        if top not in always and not any(root in o.parents for o in owned):
            continue
        for f in d.rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts and f.resolve() not in owned:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
        for sub in sorted((x for x in d.rglob("*") if x.is_dir()), key=lambda x: -len(x.parts)):
            try:
                sub.rmdir()
            except OSError:
                pass
    for junk in SP.glob("~*"):
        if not rocm_install.has_songs(junk):
            shutil.rmtree(junk, ignore_errors=True)
    if removed:
        say(f"  清除舊版殘留檔案 {removed} 個")


def clean_downloads() -> None:
    """刪掉安裝檔暫存。裡面有歌（有人把歌曲庫放進來接用過）就留著；有讀不到的資料夾，不知道有沒有，也留著。"""
    if not rocm_install.has_songs(DL):
        shutil.rmtree(DL, ignore_errors=True)


CHECKS = [   # (名稱, 檢查程式, 壞掉時要重裝的套件)
    ("PyTorch", "import torch; print(torch.__version__, 'GPU' if torch.cuda.is_available() else 'CPU')", "torch"),
    ("torchvision", "import torch, torchvision; print(torchvision.__version__)", "torch"),
    ("人聲分離", "import torch, audio_separator.separator.architectures.mdx_separator as m, onnxruntime as o; "
                 "print(o.__version__, o.get_available_providers()[0])", ["audio-separator", "onnx", "onnx2torch-py313"]),
    ("歌詞辨識", "import torch, ctranslate2, faster_whisper; print('GPU' if ctranslate2.get_cuda_device_count() else 'CPU')",
     ["faster-whisper", "ctranslate2"]),
    ("音高分析", "import torchcrepe; print('ok')", ["torchcrepe"]),
    ("視窗介面", "import webview; print('ok')", ["pywebview", "pythonnet"]),
    ("日文假名標音", "import sudachipy, sudachidict_small; print('ok')", ["sudachipy", "sudachidict_small"]),
    ("歌詞讀音與圖片", "import PIL.Image, pypinyin, taibun; print('ok')", ["pillow", "pypinyin", "taibun"]),
    # fork（7b-1、2.3.6 審查）：讀音訊直接用 soxr（leihu/audio_io.py），import app 不會載入，另外檢查
    ("程式本體", "import app, soxr; print(app.VERSION)", ["flask", "numpy", "scipy", "soundfile", "soxr", "librosa", "pedalboard",
                                                           "opencc-python-reimplemented", "anthropic", "imageio-ffmpeg"]),
]


def _pinned(pkgs: list[str]) -> list[str]:
    req = {}
    for line in (ROOT / "requirements-win.txt").read_text("utf-8").splitlines():
        m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s;#]+)", line)
        if m:
            req[m.group(1).lower()] = m.group(2)
    return [f"{p}=={req[p.lower()]}" if p.lower() in req else p for p in pkgs]


def verify(tag: str) -> bool:
    """檢查每個元件；壞掉的自動重裝一次再檢查（處理安裝中斷造成的半套檔案）。"""
    ok_all = True
    for i, (name, code, fix) in enumerate(CHECKS):
        progress(i / len(CHECKS), f"檢查 {name}")
        ok, out = probe(code)
        if not ok:
            say(f"  ! {name} 無法載入（{out}），自動修復…")
            if fix == "torch":
                pip("uninstall", "-y", *TORCH)
                install_torch(tag)
            else:
                pip("install", "--force-reinstall", "--no-deps", *_pinned(fix))
                if name == "人聲分離":
                    install_ort(tag)
            ok, out = probe(code)
        say(f"  {'✓' if ok else '✗'} {name}：{out}")
        ok_all &= ok or name == "視窗介面"
    if tag == "rocm" and not rocm_install.needs_ct2():   # fork（8d）：CTranslate2 沒有編這個架構
        say("  - 歌詞辨識（顯示卡）：這張顯示卡沒有 ROCm 版 CTranslate2，歌詞辨識用 CPU")
    elif tag == "rocm":   # fork（8c）：顯示卡子程式用的 ROCm 版 CTranslate2；修復要重建 rocm-ct2，不是重裝 CPU 用的 4.8.2
        ok, out = rocm_install.ct2_check(_SELF)
        if not ok:
            say(f"  ! 歌詞辨識（顯示卡） 無法使用（{out}），自動修復…")
            rocm_install.install_ct2(_SELF)
            ok, out = rocm_install.ct2_check(_SELF)
        say(f"  {'✓' if ok else '✗'} 歌詞辨識（顯示卡）：{out}")
        ok_all &= ok
    model = models_root() / "uvr" / SEP_MODELS[0]
    if tag in ("cu128", "cu126") and model.exists():
        ok, out = probe("import torch, onnxruntime as o; s=o.InferenceSession(sys.argv[2], providers=['CUDAExecutionProvider','CPUExecutionProvider']); print(s.get_providers()[0])", model)
        say(f"  {'✓' if ok and 'CUDA' in out else '!'} 人聲分離使用：{out}")
    progress(1, "檢查完成")
    return ok_all


def _dir_size(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.exists() else 0


def _watch(d: Path, expect: float, label: str, part: tuple[float, float]):
    """背景監看資料夾大小，換算成下載進度。回傳停止用的函式。"""
    import threading
    stop = threading.Event()
    base = _dir_size(d)

    def loop():
        while not stop.wait(1.0):
            got = _dir_size(d) - base
            progress(part[0] + (part[1] - part[0]) * min(0.98, got / expect), f"{label} {_fmt_mb(got)}/{_fmt_mb(expect)}")
    threading.Thread(target=loop, daemon=True).start()
    return stop.set


def model_ok(path: Path) -> bool:
    """模型檔存在、大小合理，而且 ONNX 能讀得起來（排除下載到一半的壞檔）。"""
    if not path.exists() or path.stat().st_size < 10_000_000:
        return False
    ok, _ = probe("import onnxruntime as o; o.InferenceSession(sys.argv[2], providers=['CPUExecutionProvider']); print('ok')",
                  path, timeout=120)
    return ok


def prefetch_models(tag: str = "cpu") -> None:
    uvr = models_root() / "uvr"
    uvr.mkdir(parents=True, exist_ok=True)
    missing = []
    for m in SEP_MODELS:
        if not model_ok(uvr / m):
            if (uvr / m).exists():
                say(f"  模型 {m} 不完整，刪除後重新下載")
                (uvr / m).unlink(missing_ok=True)
            missing.append(m)
    if missing:
        say("  下載人聲分離模型（約 120 MB，優先從 Hugging Face 鏡像分段下載）…")
        stop = _watch(uvr, 60e6 * len(missing), "人聲分離模型", (0, 0.2))
        # 用練唱台自己的下載程式：Hugging Face 鏡像＋GitHub 備援、多段同時下載、可續傳、核對檢查碼
        ok, out = probe("import pipeline\nfor m in sys.argv[2:]:\n    pipeline.ensure_model(m)\nprint('ok')", *missing,
                        timeout=3600)
        # 備援（fork，M3：路徑用 argv 傳）：argv[2] 模型資料夾、argv[3] 輸出資料夾、argv[4:] 模型名稱
        sep = ("import pipeline\nfrom audio_separator.separator import Separator\n"
               "s = Separator(model_file_dir=sys.argv[2], output_dir=sys.argv[3])\nfor m in sys.argv[4:]:\n")
        if not ok:   # 萬一失敗，改用 audio-separator 內建的下載（GitHub）
            ok, out = probe(sep + "    s.download_model_and_data(m)\nprint('ok')", uvr, ROOT / "logs", *missing,
                            timeout=3600)
        if not ok:   # 舊版 audio-separator 沒有 download_model_and_data，改用 load_model 觸發下載
            ok, out = probe(sep + "    s.load_model(model_filename=m)\nprint('ok')", uvr, ROOT / "logs", *missing,
                            timeout=3600)
        stop()
        ok = ok and all(model_ok(uvr / m) for m in missing)
        say(f"  {'✓' if ok else '✗'} 人聲分離模型{'' if ok else '下載失敗，第一次匯入歌曲時會再試：' + out}")
    else:
        say("  ✓ 人聲分離模型已存在")
    progress(0.2, "歌詞辨識模型")
    hq = tag != "cpu" and HQ_MODELS_ARG in sys.argv   # 沒有顯示卡加速時用不到高品質模型：不下載
    wend = 0.6 if hq else 1
    wdir = models_root() / "whisper"
    say(f"  下載歌詞辨識模型 {WHISPER}（約 1.6 GB，已下載的部分會接著下載）…")
    stop = _watch(wdir, max(1e8, 1.62e9 - _dir_size(wdir)), "歌詞辨識模型", (0.2, wend))
    ok, out = probe("from faster_whisper.utils import download_model; "
                    "download_model(sys.argv[2], cache_dir=sys.argv[3]); print('ok')", WHISPER, wdir, timeout=3600)
    stop()
    if hq:
        progress(wend, "高品質分離模型")
    else:
        progress(1, "模型準備完成")
    say(f"  {'✓' if ok else '✗'} 歌詞辨識模型{'' if ok else '下載失敗，第一次匯入歌曲時會再試：' + out}")
    if hq:
        prefetch_hq_models((wend, 1))
        progress(1, "模型準備完成")


def prefetch_hq_models(part: tuple[float, float]) -> None:
    """安裝時勾了「先下載高品質分離模型」：先下載好，開程式後不用再等背景下載（第一首也不會先用標準模型）。
    用練唱台自己的下載程式（核對檢查碼、可續傳）；已經下載好的會跳過。失敗不算安裝失敗，開程式後照舊在背景下載。"""
    # 程式只在顯示卡能跑 PyTorch、記憶體 HQ_MIN_VRAM（6 GB）以上時用高品質模型（separation._uses_hq）：用不到就不下載。
    # 不用 pipeline.hq_vram_ok()：安裝時還沒有顯示卡資訊的快取，它會當成夠用
    # 可以用時列出要下載的檔案和大小：hq_ready／hqv_ready 檢查的同一份清單（模型和各自的設定檔，人聲模型照設定選的），
    # 少一個開程式後就不算下載好
    ok, out = probe("import json, torch, pipeline\n"
                    "if not torch.cuda.is_available(): print('nogpu')\n"
                    "elif torch.cuda.get_device_properties(0).total_memory < pipeline.HQ_MIN_VRAM: print('lowvram')\n"
                    "else: print(json.dumps({m: pipeline.MODEL_FILES[m][0] or 0 for m in (\n"
                    "    *pipeline.HQV_SETS[pipeline.hq_vocal(pipeline.load_config())], *pipeline.HQ_FILES)}))", timeout=300)
    if out == "lowvram":
        say("  顯示卡記憶體不到 6 GB，用不到高品質分離模型，不下載")
        return
    if not ok or not out.startswith("{"):
        say(f"  顯示卡測試沒有通過，先不下載高品質分離模型（開程式後能用時會在背景下載）：{out}")
        return
    sizes = json.loads(out)
    total = sum(sizes.values())
    uvr = models_root() / "uvr"
    uvr.mkdir(parents=True, exist_ok=True)
    say(f"  下載高品質分離模型（約 {total / 1e9:.1f} GB，已下載的部分會接著下載）…")
    stop = _watch(uvr, max(1e8, total - sum(f.stat().st_size for m in sizes for f in uvr.glob(m + "*") if f.is_file())),
                  "高品質分離模型", part)
    ok, out = probe(f"import pipeline\nfor m in {list(sizes)}:\n"
                    "    pipeline.ensure_model(m)\nprint('ok')", timeout=3600)
    stop()
    say(f"  {'✓' if ok else '✗'} 高品質分離模型{'' if ok else '下載失敗，開程式後會在背景再下載：' + out}")


def launch() -> None:
    subprocess.Popen([str(PYW if PYW.exists() else PY), str(ROOT / "desktop.py")], cwd=str(ROOT),
                     creationflags=0x00000008 | 0x00000200)


def main() -> int:
    repair = "--repair" in sys.argv
    version = (ROOT / "VERSION").read_text("utf-8").strip() if (ROOT / "VERSION").exists() else "?"
    say(f"\n===== 雷虎練唱台 Fork {version} {'修復與更新' if repair else '安裝'}　{time.strftime('%Y-%m-%d %H:%M')} =====")
    done_file = ROOT / "installed.json"
    if done_file.exists():
        try:
            prev = json.loads(done_file.read_text("utf-8"))
            say(f"  偵測到已安裝的版本：{prev.get('version')}（{prev.get('torch')}），這次會更新並檢查")
        except (ValueError, AttributeError):   # fork（8c）：內容不是物件時 prev.get 是 AttributeError
            pass
    elif any(SP.glob("torch*")) or any(SP.glob("flask*")):
        say("  偵測到上次安裝沒有完成，這次會清除不完整的檔案並接著安裝（已下載好的部分不會重來）")
    # 安裝中先拿掉完成標記；中途被關掉時，下次就知道要修復
    done_file.unlink(missing_ok=True)
    total = 6
    stage(1, total, "準備", 0, 2)
    stop_app()
    try:   # fork：設定檔一直讀不到就先停：後面檢查「程式本體」也會讀它，會當成套件壞掉、整批重裝
        models_root()
    except OSError as e:
        say(f"\n設定檔讀不到（{e}），可能被防毒或備份程式鎖住，安裝沒有完成。請稍後重新執行安裝程式，選「是」接著安裝。")
        return 1
    clean_stale()
    tag, desc = detect_gpu()
    say("  " + desc)
    stage(2, total, "安裝 PyTorch", 2, 45)
    if not install_torch(tag):
        say("\n安裝 PyTorch 失敗。請確認網路連線後重新執行，已下載的部分會接著下載。")
        return 1
    if tag == "cu128" and "+cu126" in installed_versions().get("torch", ""):
        tag = "cu126"
    tag = check_gpu_kernels(tag)
    if tag is None:
        say("\n顯示卡運算測試失敗，改裝的版本也沒有裝好。請確認網路連線後重新執行，已下載的部分會接著下載。")
        return 1
    # 程式的顯示卡探測結果只看 PyTorch 版本：更新驅動後修復（PyTorch 同版）要重新探測，不沿用「不能用」的舊結果
    try:
        (models_root() / "gpu_probe.json").unlink(missing_ok=True)
    except OSError:   # 模型在沒接上的外接硬碟：下次開程式照舊用快取
        pass
    stage(3, total, "安裝其他套件", 45, 70)
    if not install_packages(tag):
        say("\n套件安裝失敗。請確認網路連線後重新執行。")
        return 1
    clean_stale()
    stage(4, total, "下載 AI 模型", 70, 94)
    prefetch_models(tag)
    stage(5, total, "檢查", 94, 99)
    ok = verify(tag)
    # 其他元件壞掉只是部分功能不能用；程式本體載不進來就是沒裝好（不寫完成標記，安裝程式顯示失敗、下次接著修復）
    if not ok and not probe(next(code for name, code, _ in CHECKS if name == "程式本體"))[0]:
        say("\n程式本體無法載入，安裝沒有完成。請重新執行安裝程式，選「是」接著安裝。紀錄在 logs\\install.log。")
        return 1
    stage(6, total, "完成", 99, 100)
    done_file.write_text(json.dumps(
        {"version": version, "torch": tag, "time": time.strftime("%Y-%m-%d %H:%M")}, ensure_ascii=False), "utf-8")
    clean_downloads()
    progress(1, "完成")
    if not ok:
        say("有元件檢查沒有通過，程式仍可開啟，但部分功能可能無法使用。紀錄在 logs\\install.log。")
    say("雷虎練唱台已準備好。")
    if "--launch" in sys.argv:
        launch()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        import traceback
        say(traceback.format_exc())
        code = 1
    if "--pause" in sys.argv:
        input("\n按 Enter 關閉這個視窗…")
    sys.exit(code)
