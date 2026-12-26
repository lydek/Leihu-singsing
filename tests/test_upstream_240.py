"""上游 2.4.0 同步時 fork 的調整，和同步後審查（Codex CLI、另一個 Opus 審查者，2026-12-04）的修正 A～E。"""

from __future__ import annotations


def test_upgrade_separation_downloads_when_gpu_ok(app_module, monkeypatch):
    """顯示卡夠、模型還沒下載：照舊開始下載，請使用者下載完再按一次。"""
    import pipeline as P

    started = []
    monkeypatch.setattr(P, "hqv_ready", lambda: False)
    monkeypatch.setattr(P, "start_hqv_download", lambda: started.append(1))
    monkeypatch.setattr(P, "cuda_ok", lambda: True)
    monkeypatch.setattr(P, "hq_vram_ok", lambda: True)
    r = app_module.app.test_client().post("/api/upgrade-separation")
    assert r.status_code == 400 and "還在下載" in r.get_json()["error"], r.get_json()
    assert started
