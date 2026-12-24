"""重新分離相關的名稱只用一套：重新分離、高品質分離、升級高品質分離、精細分離、合唱模式。
同步上游時舊名稱可能跟著回來，這裡會擋下來。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
OLD = re.compile("精細處理|最高品質|細修|升級分離|重做全部|一鍵重做|重新分軌|合唱歌模式|合唱歌分離|高品質人聲模型|高品質模式|補做高品質(?!分離)|升級高品質(?!分離)|升級全部歌曲")


@pytest.mark.parametrize("pattern", [
    "*.py", "leihu/**/*.py", "frontend/src/**/*.ts", "frontend/src/**/*.vue",
    "static/timing.html", "static/overlay.html", "installer/*.ns[ih]", "setup/*.ps1",
])
def test_old_separation_names_are_gone(pattern):
    files = [p for p in ROOT.glob(pattern) if p.name != "Changelog.vue"]   # 版本紀錄照當時的名稱
    assert files
    left = []
    for p in files:
        text = p.read_text("utf-8-sig")
        if p.name == "SongRow.vue":   # noteText 把存在歌曲資料裡的舊說明換成新名稱，舊名稱只能出現在這裡
            text, n = re.subn(r"const noteText = .*?;\r?\n(?=</script>)", "", text, flags=re.S)
            assert n == 1
        left += [f"{p.relative_to(ROOT)}: {line.strip()[:80]}" for line in text.splitlines() if OLD.search(line)]
    assert not left, "\n".join(left)
