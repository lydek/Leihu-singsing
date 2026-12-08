"""--deterministic 時，sandbox.py 在每個子程式的 -c 前面 import 這個模組（比 gpu_worker.serve() 早）：
關掉 torchcrepe 的隨機抖動、固定 CTranslate2 的亂數種子。順序有關係（docs/batch8c-plan.md 第 3.4 節）：

1. 先 rocm.worker_setup()：ROCm 版 CTranslate2 的資料夾放進 sys.path、不載 torch 的子程式擋掉 torch。
   太晚的話會先載到 site-packages 的 4.8.2，或在不載 torch 的子程式裡載了 torch（OMP #15）。
2. 不載 torch 的子程式不碰 torchcrepe（它會 import torch）。其他子程式先載 torch，ROCm 版 CTranslate2 才找得到 HIP 的 DLL。
3. 最後才 import ctranslate2。
"""

import os

try:
    from leihu import rocm
except ImportError:   # 上游、舊版本沒有
    rocm = None
if rocm is not None:
    rocm.worker_setup()
if os.environ.get("LEIHU_NO_TORCH") != "1":
    import torchcrepe.convert as _c

    _c.dither = lambda cents: cents
import ctranslate2 as _ct

_ct.set_random_seed(0)
