"""fork（第 8 批 8c、8d）：AMD 顯示卡加速（ROCm）的偵測、安裝、移除。
函式的 I 是 installer.py 的 _SELF（讀 installer 目前的 download、pip、probe、say 等）；這裡不 import installer，
它是直接執行的腳本。"""

from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from urllib.parse import unquote

from leihu import rocm

_AMD = "https://stable.repo.amd.com/rocm"
# (網址, 位元組, sha256)。AMD 的索引沒有 #sha256=：下面是從 AMD 索引以 HTTPS 下載後算的（第一次下載時信任；
# 8c 的 2026-12-08、8d 新增的架構 2026-12-11）。每個架構都要的放 WHEELS，依架構的放 ARCH_FILES
WHEELS = [
    (f"{_AMD}/pytorch/whl-next/torch/torch-2.15.0%2Brocm10.2.0-cp311-cp311-win_amd64.whl",
     117599396, "999db5fc31cfcaca237d17252cfc8e14201b69c73bea9dbe225cd2c8e39176ad"),
    (f"{_AMD}/pytorch/whl-next/torchvision/torchvision-0.29.2%2Brocm10.2.0-py3-none-win_amd64.whl",
     860424, "b779886d8fc9962839e68618a62d01fedbbe54c45d975fb0059d6547349cfc93"),
    (f"{_AMD}/pytorch/whl-next/torchaudio/torchaudio-2.11.1%2Brocm10.2.0-py3-none-win_amd64.whl",
     2097480, "e12d026782b1ce67292a8001dcbbb6b6789e8e705f8dcec2e188516dfe4dc726"),
    (f"{_AMD}/core/whl-next/rocm-sdk-core/rocm_sdk_core-10.2.0-py3-none-win_amd64.whl",
     829862637, "29bee175603f9fee6824027adf227a994be77e34d398f1700a817cbd17aa722f"),
    (f"{_AMD}/core/whl-next/rocm-sdk-libraries/rocm_sdk_libraries-10.2.0-py3-none-win_amd64.whl",
     124764403, "68371e193500750f3b6b5f441097457c15204dc6edccd6dc808e8aa40c9d0ca6"),
    (f"{_AMD}/core/whl-next/rocm-bootstrap/rocm_bootstrap-0.3.0-py3-none-any.whl",
     30532, "62d0160ecdd86f7132dbab9aec257cb2c96327df2592b0633aa6bb56399cc095"),
    # 只有 sdist（提供 rocm_sdk 模組，torch 的 _rocm_init 會用到）：要現場建置
    (f"{_AMD}/core/whl-next/rocm/rocm-10.2.0.tar.gz",
     29416, "1ed367cf6fcaeb183ac2cb930605320c6486888881b7d523c998f521f328f027"),
]
_T = f"{_AMD}/pytorch/whl-next"
_C = f"{_AMD}/core/whl-next"


def _torch_dev(a: str) -> str:
    return (f"{_T}/amd-torch-device-{a}/amd_torch_device_{a.replace('-', '_')}"
            "-2.15.0%2Brocm10.2.0-cp311-cp311-win_amd64.whl")


def _vision_dev(a: str) -> str:
    return f"{_T}/amd-torchvision-device-{a}/amd_torchvision_device_{a}-0.29.2%2Brocm10.2.0-py3-none-win_amd64.whl"


def _sdk_dev(a: str) -> str:
    return f"{_C}/rocm-sdk-device-{a}/rocm_sdk_device_{a}-10.2.0-py3-none-win_amd64.whl"


# 支援的架構照 torch 2.15.0+rocm10.2.0 的 METADATA 列的 device-gfx*：
# 架構 → (系列套件, amd-torch-device, amd-torchvision-device, rocm-sdk-device 的 (位元組, sha256))
ARCH_FILES = {
    "gfx1100": ("gfx110x", (50058317, "6578a3ef8ff11f54920a16aad57bd3e6e9fab044dd15e26ad878dce844ab9ba1"),
                (137966, "6cd4d064ca4cc1383d2221470e6eb67ef76fc91e8b08881eecbb42cf0b2d09f6"),
                (214012344, "3b7e70b6ac994570c3167efd1347501c05fdce81a0c1a52b5befd83a4cab13c7")),
    "gfx1101": ("gfx110x", (50035948, "5841fb9a3ebf48ba297f1b77de07688b239655935e358ffc3194e499db1ccf97"),
                (138132, "13c01e31b8c582dc9938c10fbd570d03a9a0f5d0ac26acd2197dd284197b415d"),
                (209798459, "4f6d0be252216e5788625591289f2219637a803665e0c15df457ec3a88bd4a85")),
    "gfx1102": ("gfx110x", (50242223, "e23f69c3158dd120a3859e0dd97da74f3a32f45d629e23d2070448c6f28101a7"),
                (138225, "fbf87f72731878856ead2ad1555b8b77493eee4d57929438aa5a6a5b58ffe64b"),
                (206558136, "a48583e408ca559c4c95e4f371a618e8a8a6c62c6750a793072ed175775e2f08")),
    "gfx1103": ("gfx110x", (50223669, "fa1bbb2f362ab6801387383b8223bf97d05861625948ea2ccf535406ac759459"),
                (138488, "cf3ac42512ddc22aa41bd250de541f4988294b75a19aa88778405e5e06ec3908"),
                (61816077, "165258731283637f22890956683f5cdd8667252bd6c76c017d218155809e4e93")),
    "gfx1150": ("gfx115x", (49966159, "7f726e03975538781399184e211c24e2ed6e6bf3b1dcc9eedbb0210096aac6cc"),
                (134340, "c9649a4be820905bb6c66e4936c492734f05d5c50ac1dddb5124093239d5f887"),
                (151820365, "59aceffd5d45bf14b273eb0c000729700bb48f64fb6229ca02248630cd2fcb4d")),
    "gfx1151": ("gfx115x", (49781213, "48059b3dbc42dfb2ebddea347e376d5586aaaf27a60130ac1dad780809c835af"),
                (134013, "21648a97840f2839c428a3020d315737a9ec9d1d92c49e97ab4b136139eecf80"),
                (154942082, "5fd52d1e0a18cd5a8a0598e11157ae448b8ff7b4c350603d894453d291ebf286")),
    "gfx1152": ("gfx115x", (49966138, "7015f1d75e4246b43fcb4e4aa0f75e96744ee485ffc53e9202f1c8cac6f8ed0f"),
                (134357, "581b3e7ed8936c24dfc43f39807bd01109720fd708e5957437c55efbe1659079"),
                (149855137, "f07554cb5b69946b8bff6136ec9a2ff9088a80211cd1ddb8188cb2344af78597")),
    "gfx1153": ("gfx115x", (49966234, "6350b3420b650d988f0c9237470f4b66f61812782356c15ac4885db038aae89e"),
                (134363, "b173f90abcf6fcea45224207e1bf6a8957229eb7472766e36e39be85aa07e3f1"),
                (150002357, "1ab618b084a2c63d70a75c8d91b07f789597b32ac2c2ad291efd51a9858cdcab")),
    "gfx1200": ("gfx12-0", (50671804, "b98d0fc22a66b39f59f66d9af12be9b721ee67856cf19ee7ff8c5b20a35c0e12"),
                (129941, "6f0a7f7a1ef5cb1ef5c435a82d998804ddffb19dc2017a3a8d66ae722474d1af"),
                (391471794, "7f1145898c2c7789c96696dcfa7fba2b94326e97fdbfb677ddc6ac6b11c4d3d0")),
    "gfx1201": ("gfx12-0", (50744361, "e9e49eac5d961b85861e7cd4723a2cf5d3e852f85802dbd1d6140cbe10423faf"),
                (129969, "e351bce951f979066ab8b173f951c09ddd115e5392e1660563bca845f4014d2a"),
                (322351969, "1a002f3552287c49886f57afc8868db34603cd7189fd3431256dc7c724e57577")),
}
FAMILY = {
    "gfx110x": (307045455, "364798d6f90c1990f1a38f8600cc5d5276d8a9a1a25118380e20414e129f8e1b"),
    "gfx115x": (231677459, "4b3e3a84fceed984d3dc67c0721ffc394362ef779bc926c9a78fc01bbb6b1e5c"),
    "gfx12-0": (171974544, "4d509a814dcb6ed57f551439f64a4028046f0703238058cbe977742a2bb1f6a2"),
}
ARCHS = {a: v[0] for a, v in ARCH_FILES.items()}
OLD_ARCH = "gfx1201"   # 8c 的選擇檔沒有記架構：那時只支援 RX 9070 系列
# CTranslate2 4.9.2 的 Windows ROCm 版編了哪些架構（python/tools/prepare_build_environment_windows_rocm.sh 的
# PYTORCH_ROCM_ARCH）。不在裡面的不裝 rocm-ct2，歌詞辨識照 NoGpuCt2 改派到 CPU
CT2_ARCHS = frozenset({"gfx1030", "gfx1031", "gfx1032", "gfx1035", "gfx1100", "gfx1101", "gfx1102", "gfx1103",
                       "gfx1150", "gfx1151", "gfx1200", "gfx1201"})
# ROCm 版 CTranslate2 只放在官方 v4.9.2 release 的 zip 裡（第 8 節決定 3：從官方 zip 解出，兩層都核對）
CT2_ZIP = ("https://github.com/OpenNMT/CTranslate2/releases/download/v4.9.2/rocm-python-wheels-Windows.zip",
           193976433, "7fcd67104e0d36fff10f94cd145af5c686fb6943b1c562173a96c4346cd46b7c")
CT2_WHEEL = ("temp-windows/ctranslate2-4.9.2-cp311-cp311-win_amd64.whl",
             21887133, "2fc7e3a5d21140a6871f19c68705eaa7b252b91c24bc2db4f57cd813e1c2e3db")
CT2_VERSION = "4.9.2"
# 上面用 --no-deps 裝；torch 需要的一般套件從 PyPI 裝，不經過 AMD 索引（它鏡像的 numpy 是舊版）
# numpy、pillow 是 torchvision 要的：少了 torch_ok() 不過，安裝中斷後重跑會重新下載整套
TORCH_DEPS = ["filelock", "fsspec", "jinja2", "networkx", "sympy", "typing-extensions", "numpy", "pillow"]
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

# 用驅動裝在 System32 的 HIP（完整路徑，不讓搜尋路徑上的同名 DLL 先載入）列出每張 AMD 顯示卡：不用先下載，內顯的名稱常常
# 只是「AMD Radeon(TM) Graphics」也認得出架構。hipDeviceProp_t 的版面隨 HIP 版本改，名稱固定在開頭、
# 架構用 regex 找；屬性 16 是 hipDeviceAttributeIntegrated，讀不到時是 None。最後一行印 JSON
HIP_PROBE = (
    "import ctypes, json, os, re\n"
    "def run():\n"
    "    sysdir = os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')\n"
    "    for dll in ('amdhip64_7.dll', 'amdhip64_6.dll'):\n"
    "        try:\n"
    "            h = ctypes.WinDLL(os.path.join(sysdir, dll))\n"
    "        except OSError:\n"
    "            continue\n"
    "        n = ctypes.c_int()\n"
    "        if h.hipInit(0) or h.hipGetDeviceCount(ctypes.byref(n)):\n"
    "            continue\n"
    "        props = getattr(h, 'hipGetDevicePropertiesR0600', None) or h.hipGetDeviceProperties\n"
    "        out = []\n"
    "        for i in range(n.value):\n"
    "            b = ctypes.create_string_buffer(8192)\n"
    "            if props(b, i):\n"
    "                continue\n"
    "            m = re.search(rb'gfx[0-9a-f]+', b.raw)\n"
    "            v = ctypes.c_int()\n"
    "            ig = None if h.hipDeviceGetAttribute(ctypes.byref(v), 16, i) else bool(v.value)\n"
    "            out.append({'i': i, 'name': b.raw[:256].split(b'\\0')[0].decode('utf-8', 'replace').strip(),\n"
    "                        'arch': m.group().decode() if m else '', 'igpu': ig})\n"
    "        return out\n"
    "    return []\n"
    "print(json.dumps(run(), ensure_ascii=False))\n"
)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _name(url: str) -> str:
    return unquote(url.rsplit("/", 1)[1])


def wheels(arch: str) -> list[tuple[str, int, str]]:
    """這個架構要下載的檔案：共用的、架構的 amd-torch-device 與系列套件、torchvision 的 device 套件、rocm-sdk-device。"""
    fam, torch_dev, vision_dev, sdk_dev = ARCH_FILES[arch]
    return [*WHEELS, (_torch_dev(arch), *torch_dev), (_torch_dev(fam), *FAMILY[fam]),
            (_vision_dev(arch), *vision_dev), (_sdk_dev(arch), *sdk_dev)]


def needs_ct2(arch: str | None = None) -> bool:
    return (arch or chosen_arch()) in CT2_ARCHS


def _wanted(arch: str | None = None) -> dict[str, str]:
    """{套件名稱: 版本}，從檔名讀。"""
    out = {}
    for url, _, _ in wheels(arch or chosen_arch()):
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


def has_songs(d: Path) -> bool:
    """有人把歌曲庫放在套件資料夾裡：不能整個刪。套件自己沒有這個檔名。有讀不到的資料夾，不知道有沒有，當成有。"""
    def stop(e: OSError):
        raise e
    try:   # 不用 rglob：讀不到的資料夾它會直接跳過
        return d.is_dir() and any(f.lower() == "meta.json" for _, _, files in os.walk(d, onerror=stop) for f in files)
    except OSError:
        return True


def _packages(d: Path) -> list[Path]:
    """這個資料夾裡要移除的：沒有歌就是整個；有歌只算 CTranslate2 本身，留著的話顯示卡子程式還會載入它。"""
    return [p for p in ([d / "ctranslate2"] if has_songs(d) else [d]) if p.exists()]


def _remove(d: Path) -> None:
    for p in _packages(d):
        if not has_songs(p):   # CTranslate2 裡面也有歌、讀不到：留著，_packages 還看得到它，不會當成清乾淨了
            shutil.rmtree(p, ignore_errors=True)


def leftovers(sp: Path) -> list[str]:
    """還留著的 ROCm 套件和資料夾。中斷的安裝可能只剩其中幾個，所以全部都看。"""
    return [*_rocm_dists(), *(str(p) for d in (*_ct2_dirs(), *(sp / t for t in TOPS)) for p in _packages(d))]


def uninstall(I) -> bool:
    """換回 CPU 等其他版本前呼叫：移除 ROCm 套件、ROCm 版 CTranslate2。還有殘留（pip 失敗、檔案被鎖住）時回傳 False。"""
    names = _rocm_dists()
    if names:
        I.pip("uninstall", "-y", *names)
    for d in (*_ct2_dirs(), *(I.SP / t for t in TOPS)):
        _remove(d)
    left = leftovers(I.SP)
    if left:
        I.say(f"  ! AMD 顯示卡加速（ROCm）的套件沒有移除乾淨：{'、'.join(left)}。請關掉練唱台後重新執行")
        return False
    I.say("  已移除 AMD 顯示卡加速（ROCm）的套件")
    return True


# ---------------------------------------------------------------- 選擇


def chosen() -> bool:
    return rocm.choice().get("gpu") == "rocm"


def chosen_arch() -> str:
    a = rocm.choice().get("arch")
    return a if a in ARCHS else OLD_ARCH


def _write(c: dict) -> None:
    rocm.CHOICE_FILE.write_text(json.dumps(c), "utf-8")


def remember(on: bool, arch: str = OLD_ARCH, device: int = 0) -> None:
    """安裝時的選擇。installed.json 安裝中會先刪掉、ROCm 安裝會先移除 torch，都不能拿來判斷上次選了什麼。"""
    if on:
        _write({"gpu": "rocm", "arch": arch, "device": device})
    else:
        rocm.CHOICE_FILE.unlink(missing_ok=True)


def opt_out() -> None:
    """--gpu=cpu：之後的修復、更新不自動裝 ROCm 版。"""
    _write({"gpu": "cpu"})


def mark_failed() -> None:
    """顯示卡運算測試沒過：裝回 CPU 版，之後不自動再試（每次都會多下載約 1.8 GB）。"""
    _write({"gpu": "cpu", "rocm_failed": chosen_arch()})


def hip_devices(I) -> list[dict]:
    """[{"i", "name", "arch", "igpu"}]。沒有 AMD 驅動、子程式當掉或輸出不對都是空清單。"""
    ok, out = I.probe(HIP_PROBE, mask=False)   # 編號要和選擇檔、rocm.visible_env 一致：不套用上次選的遮罩
    try:
        devs = json.loads(out) if ok else []
        devs = [d for d in devs if isinstance(d.get("i"), int) and isinstance(d.get("arch"), str)]
    except (ValueError, TypeError, AttributeError):
        devs = []
    I.LOG.write(f"HIP devices: {devs}\n")
    return [{"i": d["i"], "name": str(d.get("name") or d["arch"]), "arch": d["arch"], "igpu": d.get("igpu")}
            for d in devs]


def _use(d: dict) -> tuple[str, str]:
    remember(True, d["arch"], d["i"])   # 之後的檢查子程式、練唱台的顯示卡子程式只用這張（rocm.visible_env）
    return "rocm", f"{d['name']}（{d['arch']}）：安裝 AMD 顯示卡加速版（PyTorch ROCm）"


def _cards(devs: list[dict]) -> str:
    return "、".join(f"{d['name']}（{d['arch']}）" for d in devs)


def select(I) -> tuple[str, str]:
    """--gpu=rocm，或上次選了 rocm：有支援的顯示卡就用（內顯也可以；獨立顯示卡優先），記住、回傳 rocm。"""
    devs = hip_devices(I)
    ok = [d for d in devs if d["arch"] in ARCHS]
    if not ok:
        remember(False)
        return "cpu", f"沒有 AMD 顯示卡加速支援的顯示卡（偵測到：{_cards(devs) or '沒有 AMD 顯示卡'}），安裝 CPU 版"
    return _use(next((d for d in ok if d["igpu"] is False), ok[0]))


def auto(I) -> tuple[str, str] | None:
    """沒有 NVIDIA 時呼叫：有支援架構的 AMD 獨立顯示卡就裝 ROCm 版。
    沒有 AMD 顯示卡回傳 None，照原本的 CPU 說明。"""
    c = rocm.choice()   # 先看選擇檔：不自動裝的就不用載入驅動偵測（驅動卡住時要等到逾時）
    if c.get("rocm_failed"):
        return "cpu", (f"AMD 顯示卡（{c['rocm_failed']}）上次顯示卡運算測試沒有通過，安裝 CPU 版。"
                       "更新顯示卡驅動程式後，從開始選單執行「修復（強制使用 AMD 顯示卡加速）」可以再試一次")
    if c.get("gpu") == "cpu":
        return "cpu", "依先前的選擇（--gpu=cpu）安裝 CPU 版"
    devs = hip_devices(I)
    if not devs:
        return None
    card = next((d for d in devs if d["arch"] in ARCHS and d["igpu"] is False), None)
    if card:
        return _use(card)
    igpu = [d for d in devs if d["arch"] in ARCHS]
    if igpu:
        return "cpu", (f"{_cards(igpu)} 是內顯，不自動安裝 AMD 顯示卡加速版，安裝 CPU 版。"
                       "要用的話，從開始選單執行「修復（強制使用 AMD 顯示卡加速）」")
    return "cpu", f"{_cards(devs)} 不支援顯示卡加速，安裝 CPU 版（處理會比較慢）"


# ---------------------------------------------------------------- 安裝


def ct2_check(I, d: Path | None = None, gpu: bool = True) -> tuple[bool, str]:
    """gpu=False：只看版本和載入位置。安裝時用：看不到顯示卡（舊驅動）要留給 check_gpu_kernels 改裝 CPU 版，
    這裡先失敗的話 main 會直接中止，選擇檔還留著 rocm，每次修復都卡在同一步。"""
    return I.probe(CT2_CHECK, d or rocm.CT2_DIR, CT2_VERSION, "1" if gpu else "0")


def ct2_ok(I, d: Path | None = None, gpu: bool = True) -> bool:
    return ct2_check(I, d, gpu)[0]


def _drop_ct2(I) -> bool:
    """8d：CTranslate2 沒有編這個架構，歌詞辨識要照 NoGpuCt2 改派到 CPU。換卡後留著的舊版要清乾淨：
    刪不掉（檔案被鎖住）時顯示卡子程式還會載入它、在沒有 kernel 的卡上跑（Codex 審查）。"""
    for d in _ct2_dirs():
        _remove(d)
    left = [str(p) for d in _ct2_dirs() for p in _packages(d)]
    if left:
        I.say(f"  ! 舊的 ROCm 版 CTranslate2 沒有移除乾淨：{'、'.join(left)}。請關掉練唱台後重新執行")
    return not left


def install(I) -> bool:
    """install_torch("rocm")。下載的檔案都核對 sha256，有一個不符就停止、不安裝。"""
    arch, ct2 = chosen_arch(), needs_ct2()
    if not ct2 and not _drop_ct2(I):
        return False
    have = _installed()
    if all(have.get(n) == v for n, v in _wanted(arch).items()) and I.torch_ok():
        if not ct2 or ct2_ok(I, gpu=False):   # 看不看得到顯示卡由 check_gpu_kernels、verify 判斷
            I.say(f"  PyTorch 已是正確版本（{have['torch']}）")
            I.progress(1, "PyTorch 已安裝")
            return True
        I.say("  ROCm 版 CTranslate2 不完整，重新安裝…")
        return install_ct2(I)
    todo = wheels(arch)
    total = sum(size for _, size, _ in todo) + (CT2_ZIP[1] if ct2 else 0)
    I.say(f"  下載 AMD 顯示卡加速版 PyTorch（ROCm 10.2，{arch}），約 {total / 1e9:.1f} GB…")
    files, done = [], 0
    try:
        for url, size, sha in todo:
            n = _name(url)
            files.append(I.download(url, I.DL / n, sha, n.split("-")[0], (done / total, (done + size) / total)))
            done += size
    except Exception as e:
        I.say(f"  ! 下載失敗（{e}），沒有安裝。請確認網路連線後重新執行，已下載的部分會接著下載")
        return False
    whl = _fetch_ct2(I) if ct2 else None   # 也要在移除現有的 torch 之前下載、核對完：失敗時原本的環境不變
    if ct2 and whl is None:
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
    if ct2 and not install_ct2(I, whl):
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
            _remove(old)
        elif not has_songs(old):
            old.rename(d)
    _remove(new)
    whl = whl or _fetch_ct2(I)
    if whl is None:
        return False
    if I.pip("install", "--no-deps", "--target", str(new), str(whl)) or not ct2_ok(I, new, gpu=False):
        _remove(new)
        I.say("  ! ROCm 版 CTranslate2 安裝失敗（紀錄在 logs\\install.log）")
        return False
    if any(map(has_songs, (d, new, old))):   # 裡面有歌：資料夾不能換掉、改名，只換 CTranslate2 本身
        _remove(d)
        if (d / "ctranslate2").exists():
            _remove(new)
            I.say(f"  ! 舊的 ROCm 版 CTranslate2 沒有移除乾淨：{d / 'ctranslate2'}。請關掉練唱台後重新執行")
            return False
        shutil.copytree(new / "ctranslate2", d / "ctranslate2")
        _remove(new)
        _remove(old)
    else:
        if d.exists():
            d.rename(old)
        new.rename(d)
        _remove(old)
    (I.DL / _name(CT2_ZIP[0])).unlink(missing_ok=True)
    whl.unlink(missing_ok=True)
    return True
