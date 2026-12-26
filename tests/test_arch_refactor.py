"""review-refactor-dimensions.md A1、A3、A4：同一件事只留一個入口，之後改的時候不會漏一處。

A3：搬移、接用歌曲庫後要重開所有處理程式池；原本三個池在兩處各寫一次，外加 except Exception: pass。
A1：等一陣子才寫回的，確認「還是同一個歌曲庫」原本 4 處各自照抄讀 STORAGE["adopt_gen"]、接用時直接改字典。
A8：請求裡的數字不是數字時原本丟 ValueError、回 500；改成 400 並說哪個欄位格式不對。
A4：直播中暫停的背景工作標籤，重開後要排回去的名單原本另外抄一份，漏過 resume（2.3.6 同步審查）。"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------- A8


def test_num_arg_turns_bad_numbers_into_user_errors(app_module):
    import pipeline as P
    from leihu.web.common import num_arg

    assert num_arg("3", int, "KEY") == 3 and num_arg(2.5, float, "x") == 2.5
    for bad, cast in (("abc", int), ("1.5", int), (None, float), ([], int), (float("inf"), int),
                      ("nan", float), ("inf", float), (float("-inf"), float)):   # nan、inf 轉得成 float，算時間時才炸
        with pytest.raises(P.UserError, match="KEY 格式不正確"):
            num_arg(bad, cast, "KEY")
