"""fork（第 8 批 8c、8d，docs/batch8c-plan.md、batch8d-plan.md）：AMD 顯示卡加速（PyTorch ROCm＋CTranslate2 ROCm）。
裝的是 ROCm 版 PyTorch（版本有 +rocm，安裝時偵測到支援的 AMD 顯示卡或 --gpu=rocm）才有作用；NVIDIA、CPU 版完全照舊。

規則：ROCm 環境裡，載過 torch 的行程不在 CPU 上跑 CTranslate2。torch 的 libomp140 和 CTranslate2 的
libiomp5md 衝突，CTranslate2 一用 CPU 運算就是 OMP: Error #15，整個行程中止（docs/batch8b-plan.md 第 5.4 節）。
CPU 的歌詞辨識交給不載 torch 的處理程式（gpu_worker.WHISPER_CPU_POOL）。"""

from __future__ import annotations

import functools
import json
import os
import sys
from pathlib import Path

# 放在內嵌 Python 的資料夾裡，不放 ROOT：數值基準的沙盒只複製程式碼，ROOT 底下的找不到；
# setup/install.ps1 重建 python 資料夾時和 ROCm 版 torch 一起消失、一起重裝
CT2_DIR = Path(sys.prefix) / "rocm-ct2"            # ROCm 版 CTranslate2 4.9.2（顯示卡子程式用）
# 安裝時的選擇（installed.json 安裝中會刪掉，不能靠它）：{"gpu": "rocm", "arch", "device"}，
# 或 {"gpu": "cpu"}（--gpu=cpu）、{"gpu": "cpu", "rocm_failed": 架構}（顯示卡運算測試沒過）
CHOICE_FILE = Path(sys.prefix) / "leihu-gpu.json"
# 第 8 節決定 5：顯示卡處理程式閒置多久才結束。新的子程式第一次跑旋律多約 40 秒（評分冷 44.6 秒、熱 3.9 秒），
# 唱一首歌一定超過原本的 30 秒；留著子程式只多佔約 0.7 GB 顯示卡記憶體
IDLE_EXIT = 600.0


class CpuWhisperNeeded(Exception):  # noqa: N818  名稱會當成 RemoteError 的種類傳回主程式
    """這個行程不能在 CPU 上跑 CTranslate2，要交給不載 torch 的處理程式。直接繼承 Exception：
    不能被 t_whisper、_whisper_model 的 except RuntimeError 退回吃掉。
    主程式改派時用 CPU int8：這是顯示卡載入、運算失敗後的退回，和原本在同一個行程裡退回的精度相同。"""


class NoGpuCt2(CpuWhisperNeeded):  # noqa: N818
    """顯示卡子程式的 CTranslate2 看不到顯示卡（rocm-ct2 不見、顯示卡被藏起來）：改派時照一般 CPU 流程，
    不指定 int8（沒有 ROCm 的電腦這時是 device="auto" 選到 CPU，用預設精度）。"""


def choice() -> dict:
    try:
        c = json.loads(CHOICE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return c if isinstance(c, dict) else {}


@functools.cache
def active() -> bool:
    """裝的是 ROCm 版 PyTorch。讀套件資訊，不 import torch（主程式、安裝程式都能用）。"""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return "+rocm" in version("torch")
    except PackageNotFoundError:
        return False


def torch_loaded() -> bool:
    # 不能用 "torch" in sys.modules：不載 torch 的子程式是把它設成 None 擋掉的，鍵還在
    return sys.modules.get("torch") is not None


def worker_setup() -> None:
    """子程式一開始呼叫（gpu_worker.serve 在設 CT2_CUDA_ALLOCATOR、import pipeline 之前）。可以重複呼叫：
    數值基準的沙盒會在 serve 之前先呼叫一次（tests/numeric/child_det.py）。"""
    if os.environ.get("LEIHU_NO_TORCH") == "1":
        sys.modules["torch"] = None   # 意外的 import torch 變成 ImportError，不會等到運算時才中止整個行程
    if not active():
        return
    if os.environ.get("LEIHU_CPU_WORKER"):
        # CPU 處理程式：HIP_VISIBLE_DEVICES 有值時 HIP 優先看它，CUDA_VISIBLE_DEVICES=-1 就藏不住顯示卡
        # （開發機實測：CUDA=-1 加 HIP=1 看得到 1 號；使用者自己設的也一樣）。直播中的旋律分析會跑到顯示卡上（Codex 再審）
        os.environ["HIP_VISIBLE_DEVICES"] = "-1"
    else:
        os.environ.update(visible_env())   # 8d：子程式自己的環境，不會傳回主程式
    # ROCm 版遇到 cuda_malloc_async 會丟 "The asynchronous CUDA allocator requires CUDA >= 11.2"
    if os.environ.get("CT2_CUDA_ALLOCATOR", "cuda_malloc_async") == "cuda_malloc_async":
        os.environ["CT2_CUDA_ALLOCATOR"] = "cub_caching"
    # CPU 處理程式用 site-packages 的 4.8.2；ROCm 版 CTranslate2 靠先 import 的 torch 找 HIP 的 DLL
    if not os.environ.get("LEIHU_CPU_WORKER") and CT2_DIR.is_dir() and str(CT2_DIR) not in sys.path:
        sys.path.insert(0, str(CT2_DIR))


def visible_env() -> dict[str, str]:
    """8d：安裝時選的顯示卡不是 0 號（例如內顯排在前面）：讓子程式只看得到那張。使用者自己設了 HIP_VISIBLE_DEVICES
    就照使用者的。只給子程式用，不寫進主程式、安裝程式的 os.environ：安裝程式 --launch 開的練唱台、程式內更新開的
    安裝程式都會繼承，偵測到的編號就變成遮罩後的，寫回選擇檔後下次啟動選錯卡（Codex 審查）。"""
    dev = choice().get("device")
    if type(dev) is int and dev > 0 and "HIP_VISIBLE_DEVICES" not in os.environ:
        return {"HIP_VISIBLE_DEVICES": str(dev)}
    return {}


def idle_exit(default: float) -> float:
    """顯示卡處理程式（主程式的 gpu_worker.POOL）閒置多久結束。不是 ROCm、直播中都照 default：直播時把記憶體還回去。"""
    if not active():
        return default
    P = sys.modules.get("pipeline")   # 主程式一定載過；不在這裡 import（回收執行緒裡載入整個 pipeline）
    try:
        if P is None or P.live_status()["hold"]:
            return default
    except Exception:
        return default
    return IDLE_EXIT


def guard_cpu_whisper() -> None:
    """要在這個行程裡建 CPU 的 WhisperModel 之前呼叫。"""
    if active() and torch_loaded():
        raise CpuWhisperNeeded("載過 PyTorch 的行程不能在 CPU 上跑歌詞辨識（OpenMP 衝突），改交給不載 PyTorch 的處理程式")


def guard_gpu_ct2() -> None:
    """顯示卡子程式沒載到 ROCm 版 CTranslate2（rocm-ct2 不見）時，device="auto" 會在 CPU 上建模型、辨識時才中止。"""
    if active() and torch_loaded():
        import ctranslate2
        if not ctranslate2.get_cuda_device_count():
            raise NoGpuCt2("顯示卡子程式的 CTranslate2 看不到顯示卡（rocm-ct2 不見，或顯示卡被藏起來），"
                           "改交給不載 PyTorch 的處理程式")


def log_devices(torch) -> None:
    """t_probe 用：列出所有顯示卡。device 0 不是記憶體最大的那張時提示 HIP_VISIBLE_DEVICES（第 8 節決定 4）。"""
    if not active():
        return
    mem = [torch.cuda.get_device_properties(i).total_memory for i in range(torch.cuda.device_count())]
    names = [torch.cuda.get_device_name(i) for i in range(len(mem))]
    print("[gpu] 顯示卡：" + "、".join(f"{i}: {n} {m / 1e9:.1f} GB" for i, (n, m) in enumerate(zip(names, mem, strict=True))),
          flush=True)
    if mem and max(range(len(mem)), key=mem.__getitem__) != 0:
        print("[gpu] 用的是 0 號顯示卡，不是記憶體最大的那張；要改用別張，可以設環境變數 HIP_VISIBLE_DEVICES＝編號",
              flush=True)
