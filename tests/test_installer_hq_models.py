"""安裝頁的「先下載高品質分離模型」：勾了而且有顯示卡加速才下載；沒勾、或裝 CPU 版都不下載。不連網路。"""

from __future__ import annotations

import importlib.util
import re
import shutil
import sys
import types
from pathlib import Path

import pytest

import pipeline as P

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def installer(tmp_path, monkeypatch):
    shutil.copy2(ROOT / "installer.py", tmp_path / "installer.py")
    spec = importlib.util.spec_from_file_location("installer_hq", tmp_path / "installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # 假的 pipeline：真的執行 probe 收到的程式碼，記下要下載的檔名；清單用真的 pipeline 的（漏設定檔就抓得到）
    fetched: list[str] = []
    fake = types.SimpleNamespace(HQ_FILES=P.HQ_FILES, HQV_FILES=P.HQV_FILES, ensure_model=fetched.append)
    mod.state = {"fetched": fetched, "ok": True, "progress": [], "gpu": (True, "ok"), "watch": []}

    def probe(code, *a, **k):
        if "total_memory" in code:   # 顯示卡記憶體檢查
            return mod.state["gpu"]
        if "ensure_model" in code and "HQ" in code:
            monkeypatch.setitem(sys.modules, "pipeline", fake)
            exec(code, {"sys": sys})  # noqa: S102  installer.py 自己的程式碼，不是外部輸入
            return mod.state["ok"], "ok" if mod.state["ok"] else "連線失敗"
        return True, "ok"
    monkeypatch.setattr(mod, "probe", probe)
    monkeypatch.setattr(mod, "progress", lambda f, *a, **k: mod.state["progress"].append(f))
    monkeypatch.setattr(mod, "say", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_watch", lambda d, expect, label, part: (mod.state["watch"].append(part), lambda: None)[1])
    monkeypatch.setattr(mod, "model_ok", lambda p: True)   # 標準模型已經在：只看歌詞辨識和高品質模型
    monkeypatch.setattr(mod, "models_root", lambda: tmp_path / "models")
    yield mod
    mod.LOG.close()


@pytest.mark.parametrize(("tag", "argv", "want"), [
    ("cu128", ["installer.py", "--hq-models"], True),
    ("rocm", ["installer.py", "--hq-models"], True),
    ("cpu", ["installer.py", "--hq-models"], False),   # 沒有顯示卡加速：用不到，不下載
    ("cu128", ["installer.py"], False),                # 沒勾：開程式後照舊在背景下載
])
def test_prefetch_hq_models_only_when_checked_and_gpu(installer, monkeypatch, tag, argv, want):
    monkeypatch.setattr(installer.sys, "argv", argv)
    installer.prefetch_models(tag)
    fetched = installer.state["fetched"]
    # 要下載 hq_ready／hqv_ready 檢查的每個檔（模型和各自的設定檔），不然開程式後還是當成沒下載好
    assert set(fetched) == ((set(P.HQ_FILES) | set(P.HQV_FILES)) if want else set())
    assert installer.state["progress"][-1] == 1
    assert (0.6 in installer.state["progress"]) is want   # 勾了：歌詞辨識模型到 60%，剩下給高品質模型
    assert installer.state["watch"] == ([(0.2, 0.6), (0.6, 1)] if want else [(0.2, 1)])


@pytest.mark.parametrize("gpu", [(True, "lowvram"), (True, "nogpu"), (False, "逾時（卡住）")])
def test_skip_hq_models_when_app_would_not_use_them(installer, monkeypatch, gpu):
    """顯示卡記憶體不到 6 GB、或 PyTorch 用不了顯示卡：程式不會用高品質模型，安裝時也不下載。"""
    monkeypatch.setattr(installer.sys, "argv", ["installer.py", "--hq-models"])
    installer.state["gpu"] = gpu
    installer.prefetch_models("cu128")
    assert installer.state["fetched"] == []
    assert installer.state["progress"][-1] == 1


def test_hq_models_size_matches_model_files(installer):
    total = sum(P.MODEL_FILES[m][0] for m in (*P.HQ_FILES, *P.HQV_FILES))
    assert abs(installer.HQ_MODELS_SIZE - total) < 5e6   # 換模型時記得改：進度條用它估算


def test_hq_download_failure_does_not_fail_install(installer, monkeypatch):
    monkeypatch.setattr(installer.sys, "argv", ["installer.py", "--hq-models"])
    installer.state["ok"] = False
    installer.prefetch_models("cu128")   # 不丟例外：開程式後照舊在背景下載
    assert installer.state["progress"][-1] == 1


@pytest.mark.parametrize("ok", [True, False])
def test_pitch_model_is_downloaded_and_failure_is_not_fatal(installer, monkeypatch, ok):
    """旋律分析模型交給 ensure_model（核對 SHA-256，已經有就不下載）；失敗時照樣裝完（第一次匯入歌曲時會再試）。"""
    monkeypatch.setattr(installer.sys, "argv", ["installer.py"])
    said, asked = [], []

    def ensure_model(name):
        asked.append(name)
        if not ok:
            raise OSError("連線失敗")

    def probe(code, *args, **k):
        if "ensure_model" not in code:
            return True, "ok"
        monkeypatch.setitem(sys.modules, "pipeline", types.SimpleNamespace(ensure_model=ensure_model))
        try:   # 真的執行傳過去的程式碼；參數照 installer.probe：argv[1] 是程式資料夾，之後才是 args
            exec(code, {"sys": types.SimpleNamespace(argv=["-c", str(ROOT), *map(str, args)])})  # noqa: S102  installer.py 自己的程式碼
        except OSError as e:
            return False, str(e)
        return True, "ok"
    monkeypatch.setattr(installer, "say", said.append)
    monkeypatch.setattr(installer, "probe", probe)
    installer.prefetch_models("cpu")
    assert asked == [installer.PITCH_MODEL]
    assert any(("✓" if ok else "✗") + " 旋律分析模型" in s for s in said)
    assert installer.state["progress"][-1] == 1


def test_hq_models_flag_flows_from_nsis_to_installer():
    nsi = (ROOT / "installer" / "leihu.nsi").read_text("utf-8")
    ps1 = (ROOT / "setup" / "install.ps1").read_text("utf-8-sig")
    assert re.search(r"(?m)^Page custom HqModelsPage HqModelsLeave", nsi)
    init = re.search(r"(?ms)^Function \.onInit$(.*?)^FunctionEnd", nsi).group(1)
    assert re.search(r'(?m)^\s*StrCpy \$HqModels "1"', init)   # 預設勾選；靜默安裝也照預設
    leave = re.search(r"(?ms)^Function HqModelsLeave$(.*?)^FunctionEnd", nsi).group(1)
    assert "${NSD_GetState} $HqCheck" in leave and 'StrCpy $HqModels "0"' in leave   # 取消勾選要記下來
    assert re.search(r"(?m)^\s*\$\{NSD_OnBack\} HqModelsLeave", nsi)   # 按「上一步」再回來不會又勾回去
    assert re.search(r'-HqModels"', nsi) and re.search(r'install\.ps1" -AppDir "\$INSTDIR"\$1', nsi)
    assert "[switch]$HqModels" in ps1
    # 修復捷徑不帶：修復時不多下載 1.5 GB，開程式後照舊在背景下載
    assert not [ln for ln in nsi.splitlines() if "CreateShortCut" in ln and "HqModels" in ln]
    assert re.search(r'\$HqModels\) \{ \$args2 \+= @\("--hq-models"\)', ps1)
