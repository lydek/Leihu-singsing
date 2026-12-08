"""fork（第 8 批，docs/batch8-plan.md）：標準分軌的 ONNX 模型在沒有 NVIDIA 的電腦上改走 ONNX Runtime DirectML。
實驗開關，環境變數 LEIHU_DIRECTML=1 才啟用；預設照舊用 CPU。"""

from __future__ import annotations

import os

DIRECTML = ["DmlExecutionProvider", "CPUExecutionProvider"]


def providers(current) -> list[str] | None:
    """current 是 audio-separator 自己選的 onnx_execution_provider。開關打開、不是 CPU 處理程式（直播中、顯示卡
    卡住後的重做都不佔顯示卡）、audio-separator 選的是 CPU（有 NVIDIA 時照舊用 CUDA）、onnxruntime 有 DirectML
    時回傳要改用的 provider；其他情況回傳 None，照原本的。"""
    if os.environ.get("LEIHU_DIRECTML") != "1" or os.environ.get("LEIHU_CPU_WORKER"):
        return None
    from leihu import rocm
    # 8c：ROCm 版 torch 時 audio-separator 找不到 CUDAExecutionProvider，傳進來的是 None，也當成 CPU
    if list(current or []) != ["CPUExecutionProvider"] and not (current is None and rocm.active()):
        return None
    import onnxruntime as ort
    if "DmlExecutionProvider" not in ort.get_available_providers():
        print("[gpu] 有設定 LEIHU_DIRECTML=1，但裝的不是 onnxruntime-directml，標準分軌照舊用 CPU", flush=True)
        return None
    print("[gpu] 標準分軌改用 DirectML（實驗，LEIHU_DIRECTML=1）", flush=True)
    return list(DIRECTML)
