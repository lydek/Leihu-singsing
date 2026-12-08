"""fork（第 8 批 8c，docs/batch8c-plan.md 第 4 節）：AMD 顯示卡實驗（--gpu=rocm）的安裝、移除。
函式的 I 是 installer.py 的 _SELF（讀 installer 目前的 download、pip、probe、say 等）；這裡不 import installer，
它是直接執行的腳本。"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path
from urllib.parse import unquote

from leihu import rocm

_AMD = "https://stable.repo.amd.com/rocm"
# (網址, 位元組, sha256)。AMD 的索引沒有 #sha256=：下面是 2026-12-08 從 AMD 索引以 HTTPS 下載後算的（第一次下載時信任）
WHEELS = [
    (f"{_AMD}/pytorch/whl-next/torch/torch-2.15.0%2Brocm10.2.0-cp311-cp311-win_amd64.whl",
     117599396, "999db5fc31cfcaca237d17252cfc8e14201b69c73bea9dbe225cd2c8e39176ad"),
    (f"{_AMD}/pytorch/whl-next/torchvision/torchvision-0.29.2%2Brocm10.2.0-py3-none-win_amd64.whl",
     860424, "b779886d8fc9962839e68618a62d01fedbbe54c45d975fb0059d6547349cfc93"),
    (f"{_AMD}/pytorch/whl-next/torchaudio/torchaudio-2.11.1%2Brocm10.2.0-py3-none-win_amd64.whl",
     2097480, "e12d026782b1ce67292a8001dcbbb6b6789e8e705f8dcec2e188516dfe4dc726"),
    (f"{_AMD}/pytorch/whl-next/amd-torch-device-gfx1201/"
     "amd_torch_device_gfx1201-2.15.0%2Brocm10.2.0-cp311-cp311-win_amd64.whl",
     50744361, "e9e49eac5d961b85861e7cd4723a2cf5d3e852f85802dbd1d6140cbe10423faf"),
    (f"{_AMD}/pytorch/whl-next/amd-torch-device-gfx12-0/"
     "amd_torch_device_gfx12_0-2.15.0%2Brocm10.2.0-cp311-cp311-win_amd64.whl",
     171974544, "4d509a814dcb6ed57f551439f64a4028046f0703238058cbe977742a2bb1f6a2"),
    (f"{_AMD}/pytorch/whl-next/amd-torchvision-device-gfx1201/"
     "amd_torchvision_device_gfx1201-0.29.2%2Brocm10.2.0-py3-none-win_amd64.whl",
     129969, "e351bce951f979066ab8b173f951c09ddd115e5392e1660563bca845f4014d2a"),
    (f"{_AMD}/core/whl-next/rocm-sdk-core/rocm_sdk_core-10.2.0-py3-none-win_amd64.whl",
     829862637, "29bee175603f9fee6824027adf227a994be77e34d398f1700a817cbd17aa722f"),
    (f"{_AMD}/core/whl-next/rocm-sdk-device-gfx1201/rocm_sdk_device_gfx1201-10.2.0-py3-none-win_amd64.whl",
     322351969, "1a002f3552287c49886f57afc8868db34603cd7189fd3431256dc7c724e57577"),
    (f"{_AMD}/core/whl-next/rocm-sdk-libraries/rocm_sdk_libraries-10.2.0-py3-none-win_amd64.whl",
     124764403, "68371e193500750f3b6b5f441097457c15204dc6edccd6dc808e8aa40c9d0ca6"),
    (f"{_AMD}/core/whl-next/rocm-bootstrap/rocm_bootstrap-0.3.0-py3-none-any.whl",
     30532, "62d0160ecdd86f7132dbab9aec257cb2c96327df2592b0633aa6bb56399cc095"),
    # 只有 sdist（提供 rocm_sdk 模組，torch 的 _rocm_init 會用到）：要現場建置
    (f"{_AMD}/core/whl-next/rocm/rocm-10.2.0.tar.gz",
     29416, "1ed367cf6fcaeb183ac2cb930605320c6486888881b7d523c998f521f328f027"),
]
# ROCm 版 CTranslate2 只放在官方 v4.9.2 release 的 zip 裡（第 8 節決定 3：從官方 zip 解出，兩層都核對）
CT2_ZIP = ("https://github.com/OpenNMT/CTranslate2/releases/download/v4.9.2/rocm-python-wheels-Windows.zip",
           193976433, "7fcd67104e0d36fff10f94cd145af5c686fb6943b1c562173a96c4346cd46b7c")
CT2_WHEEL = ("temp-windows/ctranslate2-4.9.2-cp311-cp311-win_amd64.whl",
             21887133, "2fc7e3a5d21140a6871f19c68705eaa7b252b91c24bc2db4f57cd813e1c2e3db")
CT2_VERSION = "4.9.2"
# 上面用 --no-deps 裝；torch 需要的一般套件從 PyPI 裝，不經過 AMD 索引（它鏡像的 numpy 是舊版）
# numpy、pillow 是 torchvision 要的：少了 torch_ok() 不過，安裝中斷後重跑會重新下載整套
TORCH_DEPS = ["filelock", "fsspec", "jinja2", "networkx", "sympy", "typing-extensions", "numpy", "pillow"]
CARDS = re.compile(r"Radeon\s+RX\s+9070", re.I)   # gfx1201。第 8 節決定 2：只列量過的
# site-packages 底下 ROCm 套件的頂層資料夾（py-rocm 對過）。amd-torch* 裝在 torch/、torchvision/ 底下
TOPS = ("_rocm_sdk_core", "_rocm_sdk_libraries", "rocm_sdk", "rocm_sdk_core", "rocm_sdk_libraries", "rocm_bootstrap")
TORCH_NAMES = ("torch", "torchvision", "torchaudio")

# 顯示卡子程式能用 ROCm 版 CTranslate2：版本對、真的從那個資料夾載入（空資料夾時會默默載入 site-packages 的
# 4.8.2）、看得到顯示卡（argv[4] 是 1 才檢查）。probe() 只看結束代碼，所以不符合就以非 0 結束。
# argv[2] 資料夾、argv[3] 版本。路徑用 normcase 比：Windows 不分大小寫
CT2_CHECK = (
    "import os\nd = os.path.realpath(sys.argv[2])\nsys.path.insert(0, d)\n"
    "import torch  # noqa: F401  ROCm 版 CTranslate2 靠 torch 找 HIP 的 DLL\nimport ctranslate2 as c\n"
    "f = os.path.realpath(c.__file__)\n"
    "if not os.path.normcase(f).startswith(os.path.normcase(d) + os.sep):\n    sys.exit(f'載入的是 {f}，不是 {d}')\n"
    "if c.__version__ != sys.argv[3]:\n    sys.exit(f'版本是 {c.__version__}，應為 {sys.argv[3]}')\n"
    "n = c.get_cuda_device_count()\n"
    "if sys.argv[4] == '1' and n < 1:\n    sys.exit('看不到顯示卡')\n"
    "print(c.__version__, '顯示卡', n, os.path.dirname(f))\n"
)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _name(url: str) -> str:
    return unquote(url.rsplit("/", 1)[1])


def _wanted() -> dict[str, str]:
    """{套件名稱: 版本}，從檔名讀。"""
    out = {}
    for url, _, _ in WHEELS:
        n = _name(url)
        base = n[: -len(".tar.gz")] if n.endswith(".tar.gz") else n
        dist, ver = base.split("-")[:2]
        out[_norm(dist)] = ver
    return out


def _installed() -> dict[str, str]:
    import importlib.metadata as md
    return {_norm(d.metadata["Name"]): d.version for d in md.distributions() if d.metadata["Name"]}


def _rocm_dists() -> list[str]:
    return sorted(n for n, v in _installed().items()
                  if n in ("rocm", "rocm-bootstrap") or n.startswith(("rocm-sdk-", "amd-torch"))
                  or (n in TORCH_NAMES and "+rocm" in v))


def _ct2_dirs() -> tuple[Path, Path, Path]:
    d = rocm.CT2_DIR
    return d, d.with_name(d.name + ".new"), d.with_name(d.name + ".old")


def leftovers(sp: Path) -> list[str]:
    """還留著的 ROCm 套件和資料夾。中斷的安裝可能只剩其中幾個，所以全部都看。"""
    return [*_rocm_dists(), *(str(d) for d in (*_ct2_dirs(), *(sp / t for t in TOPS)) if d.exists())]


def uninstall(I) -> bool:
    """換回 CPU 等其他版本前呼叫：移除 ROCm 套件、ROCm 版 CTranslate2。還有殘留（pip 失敗、檔案被鎖住）時回傳 False。"""
    names = _rocm_dists()
    if names:
        I.pip("uninstall", "-y", *names)
    for d in (*_ct2_dirs(), *(I.SP / t for t in TOPS)):
        shutil.rmtree(d, ignore_errors=True)
    left = leftovers(I.SP)
    if left:
        I.say(f"  ! AMD 顯示卡實驗（ROCm）的套件沒有移除乾淨：{'、'.join(left)}。請關掉練唱台後重新執行")
        return False
    I.say("  已移除 AMD 顯示卡實驗（ROCm）的套件")
    return True


# ---------------------------------------------------------------- 選擇


def chosen() -> bool:
    try:
        return json.loads(rocm.CHOICE_FILE.read_text("utf-8")).get("gpu") == "rocm"
    except (OSError, ValueError, AttributeError):
        return False


def remember(on: bool) -> None:
    """安裝時的選擇。installed.json 安裝中會先刪掉、ROCm 安裝會先移除 torch，都不能拿來判斷上次選了什麼。"""
    if on:
        rocm.CHOICE_FILE.write_text(json.dumps({"gpu": "rocm"}), "utf-8")
    else:
        rocm.CHOICE_FILE.unlink(missing_ok=True)


def select(I) -> tuple[str, str]:
    """--gpu=rocm，或上次選了 rocm：檢查顯示卡，通過就記住、回傳 rocm。"""
    out = I.powershell("Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }")
    I.LOG.write("WMI video (rocm): " + out.replace("\n", " ; ") + "\n")
    amd = [x.strip() for x in out.splitlines() if re.search(r"\b(AMD|Radeon)\b", x, re.I)]
    card = next((x for x in amd if CARDS.search(x)), "")
    if not card:
        remember(False)
        return "cpu", f"AMD 顯示卡實驗只支援 Radeon RX 9070 系列（偵測到：{'、'.join(amd) or '沒有 AMD 顯示卡'}），安裝 CPU 版"
    remember(True)
    return "rocm", f"{card}：安裝 AMD 顯示卡實驗版（PyTorch ROCm）"


# ---------------------------------------------------------------- 安裝


def ct2_check(I, d: Path | None = None, gpu: bool = True) -> tuple[bool, str]:
    """gpu=False：只看版本和載入位置。安裝時用：看不到顯示卡（舊驅動）要留給 check_gpu_kernels 改裝 CPU 版，
    這裡先失敗的話 main 會直接中止，選擇檔還留著 rocm，每次修復都卡在同一步。"""
    return I.probe(CT2_CHECK, d or rocm.CT2_DIR, CT2_VERSION, "1" if gpu else "0")


def ct2_ok(I, d: Path | None = None, gpu: bool = True) -> bool:
    return ct2_check(I, d, gpu)[0]


def install(I) -> bool:
    """install_torch("rocm")。下載的檔案都核對 sha256，有一個不符就停止、不安裝。"""
    have = _installed()
    if all(have.get(n) == v for n, v in _wanted().items()) and I.torch_ok():
        if ct2_ok(I, gpu=False):   # 看不看得到顯示卡由 check_gpu_kernels、verify 判斷
            I.say(f"  PyTorch 已是正確版本（{have['torch']}）")
            I.progress(1, "PyTorch 已安裝")
            return True
        I.say("  ROCm 版 CTranslate2 不完整，重新安裝…")
        return install_ct2(I)
    total = sum(size for _, size, _ in WHEELS) + CT2_ZIP[1]
    I.say(f"  下載 AMD 顯示卡實驗版 PyTorch（ROCm 10.2），約 {total / 1e9:.1f} GB…")
    files, done = [], 0
    try:
        for url, size, sha in WHEELS:
            n = _name(url)
            files.append(I.download(url, I.DL / n, sha, n.split("-")[0], (done / total, (done + size) / total)))
            done += size
    except Exception as e:
        I.say(f"  ! 下載失敗（{e}），沒有安裝。請確認網路連線後重新執行，已下載的部分會接著下載")
        return False
    whl = _fetch_ct2(I)   # 也要在移除現有的 torch 之前下載、核對完：失敗時原本的環境不變
    if whl is None:
        return False
    I.progress(done / total, "安裝 PyTorch（ROCm）")
    I.pip("uninstall", "-y", *TORCH_NAMES, *_rocm_dists())
    # rocm 的 sdist 要現場建置：內嵌 Python 忽略 PYTHONPATH，隔離建置環境找不到 setuptools（同 proxy_tools）
    I.pip("install", "setuptools", "wheel")
    if I.pip("install", "--force-reinstall", "--no-deps", "--no-build-isolation", *map(str, files)):
        I.say("  ! PyTorch（ROCm）安裝失敗")
        return False
    if I.pip("install", *I._pinned(TORCH_DEPS)):
        I.say("  ! PyTorch 需要的套件沒有裝好，稍後安裝其他套件時會再補上")
    if not install_ct2(I, whl):
        return False
    for f in files:
        f.unlink(missing_ok=True)
    I.progress(1, "PyTorch（ROCm）安裝完成")
    return True


def _fetch_ct2(I) -> Path | None:
    """下載官方 zip、解出 cp311 的 wheel，兩層都核對 sha256。失敗時回傳 None，還沒動到任何已安裝的東西。"""
    url, _, sha = CT2_ZIP
    member, _, wsha = CT2_WHEEL
    whl = I.DL / Path(member).name
    try:
        z = I.download(url, I.DL / _name(url), sha, "CTranslate2（ROCm）", (0.9, 0.98))
        with zipfile.ZipFile(z) as zf, zf.open(member) as src, open(whl, "wb") as dst:
            shutil.copyfileobj(src, dst)
        if I._sha(whl) != wsha:
            raise RuntimeError(f"{whl.name} 檢查碼不符")
    except Exception as e:
        whl.unlink(missing_ok=True)
        I.say(f"  ! ROCm 版 CTranslate2 下載失敗（{e}），沒有安裝。請確認網路連線後重新執行")
        return None
    return whl


def install_ct2(I, whl: Path | None = None) -> bool:
    """ROCm 版 CTranslate2 裝到 CT2_DIR：先裝到 .new 檢查，再換掉舊的（Windows 不能改名蓋過非空的資料夾）。
    whl：install() 已經下載、核對好的 wheel；沒給就現在下載（修復）。"""
    d, new, old = _ct2_dirs()
    if old.exists():   # 上次換到一半
        if d.exists():
            shutil.rmtree(old, ignore_errors=True)
        else:
            old.rename(d)
    shutil.rmtree(new, ignore_errors=True)
    whl = whl or _fetch_ct2(I)
    if whl is None:
        return False
    if I.pip("install", "--no-deps", "--target", str(new), str(whl)) or not ct2_ok(I, new, gpu=False):
        shutil.rmtree(new, ignore_errors=True)
        I.say("  ! ROCm 版 CTranslate2 安裝失敗（紀錄在 logs\\install.log）")
        return False
    if d.exists():
        d.rename(old)
    new.rename(d)
    shutil.rmtree(old, ignore_errors=True)
    (I.DL / _name(CT2_ZIP[0])).unlink(missing_ok=True)
    whl.unlink(missing_ok=True)
    return True
