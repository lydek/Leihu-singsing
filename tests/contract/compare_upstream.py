r"""上游（基準）與目前這一邊的契約比對（docs/refactor-port-plan.md 3.7）。

用同一組契約案例（test_contract.py 的 CASES）在沙盒裡跑基準版本（serve_upstream.py），
逐案例和目前這一邊的快照（snapshots/contract.json）比 JSON 結構，依 RULES 把差異分成「預期」和「未預期」，
報告寫到 tests/private/upstream/<名稱>/contract-report.md。有未預期差異或異常時結束代碼是 1。

用法（repo 根目錄）：python tests/contract/compare_upstream.py [git 參照，預設 v2.3.2] [--twice]
--record：錄 contract.json。用 serve_upstream.py 跑指定的已 commit 參照，得到候選結果；
  快照已經存在時，再現場跑 --base=<參照>（預設 v2.3.2）比對，所有差異都符合 RULES 才覆寫，否則 exit 1、保留原快照。
  快照還不存在時（第一次建立基準）直接寫入。只能用在步驟 1 之前（serve_upstream.py 要改得到 app 的背景函式）。
--rebase：和 --record 一起用，重建基準本身（參照就是 --base，例如測試工具改了快照格式）：和舊快照的差異列在報告裡，
  不擋寫入。沒有 --rebase 時，重錄基準本身遇到未登記的差異一樣不寫入。
--twice：同一個版本連跑兩次，結果要完全相同（穩定性檢查）；不同就列為異常，--record 也不寫入。
報告一定有「異常與沙盒條件」一節：伺服器 log 的 Traceback、顯示卡退回／改用 CPU 的訊息、沙盒替換了什麼、
哪些替換目標在這個版本找不到、對外連線、沒有案例的路由、兩次結果不同的案例。沒有就寫「無」。
--leak：漏移檢查（upstream-sync-plan.md 第 7 節步驟 5）。前端與安裝檔和上游比只能剩 OWN_CHANGES（FRONT_SKIP 除外：
  上游改了這些檔案，frontend/UPSTREAM 要已經看到 <參照>）；
  上游在 --since..<參照> 之間新增到 app.py、pipeline.py 的名稱，重構版都要找得到（刻意不移植的列在 NOT_PORTED）。
  --since=<參照> 預設是上次的同步點（git merge-base HEAD <參照>）；已經 merge -s ours 過的版本要自己給（例如 v2.1.0 是 v2.0.0）。
--code=<資料夾>：不從 git 匯出，直接比對這份程式碼（名稱用資料夾名稱；例如檢查比對工具抓不抓得到故意改過的地方）。
數值比對是另一支工具：tests/numeric/baseline.py（舊的 --numeric 依賴 2.0.0 重構版的 ml-worker，已拿掉）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT), str(ROOT / "tests"), str(ROOT / "tests" / "numeric")]

from test_contract import CASES, SNAPSHOT, run_contract  # noqa: E402

OUT = ROOT / "tests" / "private" / "upstream"

BASE = "v2.3.2"  # 第一階段的基準（refactor-port-plan.md 3.8）

D4_CASES = ("status_end", "status_live", "status_override", "status_paused")
D4_NOTE = "~ /body/jobs: 已核對：上游多 2 個刪掉的歌的 process 工作（all、youtube），其他工作相同，queued_total 少 2"
D4_SONGS = {"all": "song_upload", "youtube": "youtube_add"}   # 多出來的工作標籤 → 建立被刪的那首歌的案例


def _body_id(c) -> str | None:
    body = c.get("body") if isinstance(c, dict) else None
    return body.get("id") if isinstance(body, dict) else None


def _align_d4(case: str, snap_c, res_c, deleted: dict | None = None):
    """D4（下一版第 2 批）：上游的 /api/status 還列著被刪掉的兩首歌的排隊工作。只有多出來的剛好是那 2 個
    process 工作（all、youtube）、其他工作逐一相同、queued_total 剛好多 2 時，才把上游那兩個欄位換成這一邊的，
    並回傳 D4_NOTE（記成預期差異）；不符合就原樣回傳，差異照常列為未預期（Codex r4-7）。
    deleted：標籤 → 被刪的那首歌遮蔽後的編號（基準的 song_upload、youtube_add 回應），多出來的工作要剛好是
    那兩首歌的（複審 P3-6）。"""
    if case not in D4_CASES:
        return res_c, None
    try:
        sj, rj = snap_c["body"]["jobs"], res_c["body"]["jobs"]
        st, rt = snap_c["body"]["queued_total"], res_c["body"]["queued_total"]
    except (KeyError, TypeError):
        return res_c, None

    def key(j):   # id、order、created 是遮蔽過的流水號或時間，兩邊的編號會因為少了工作而錯開
        return json.dumps({k: v for k, v in j.items() if k not in ("id", "order", "created")}, sort_keys=True,
                          ensure_ascii=False)

    rest = list(rj)
    for j in sj:
        k = key(j)
        hit = next((n for n, r in enumerate(rest) if key(r) == k), None)
        if hit is None:
            return res_c, None
        rest.pop(hit)
    ok = (len(rest) == 2 and all(r.get("kind") == "process" and r.get("status") == "queued" for r in rest)
          and sorted(r.get("label") for r in rest) == ["all", "youtube"]
          and all(r.get("song") is not None and r.get("song") == (deleted or {}).get(r.get("label")) for r in rest)
          and [key(r) for r in rj if r not in rest] == [key(j) for j in sj] and rt - st == 2)
    if not ok:
        return res_c, None
    body = dict(res_c["body"], jobs=sj, queued_total=st)
    return dict(res_c, body=body), D4_NOTE


# 預期差異：(名稱, 說明, 判斷函式(案例, 差異字串) -> bool)。差異字串的格式見 diff()：
# "+ /路徑=值"（基準沒有、目前有）、"- /路徑=值"（基準有、目前沒有）、"~ /路徑: 基準 -> 目前"
# 從空的開始：舊分支的 S15、D1、R2、D2/D4 是 2.0.0 重構版的差異，D1 還用案例名稱字首整個放行，留著會蓋掉真的差異。
# 每加一條都要寫明問題編號和原因；判斷式只放行那個差異本身，不要用案例名稱整個放行。
RULES: list[tuple[str, str, object]] = [
    (
        "F1",
        "fork：GitHub 專案與更新連結改指向 lydek/Leihu-singsing，開啟網址的白名單不再有上游專案網址"
        "（docs/refactor-port-plan.md 3.15）",
        lambda c, d: c == "open_url",
    ),
    (
        "D4",
        "下一版第 2 批：刪掉的歌的排隊工作改成已取消，不再列在 /api/status。"
        "song_delete_uploaded、song_delete_youtube 刪掉的兩首歌的 all、youtube 工作從清單消失，queued_total 少 2。"
        "Codex r4-7：原本只看欄位名稱，別首的工作整批消失也會放行；改成 compare() 先核對（_align_d4：上游多出來的"
        "剛好是 2 個 process 的 all／youtube、其他工作逐一相同、queued_total 剛好少 2），核對通過才記成這一條",
        lambda c, d: c in D4_CASES and d == D4_NOTE,
    ),
    (
        "S15",
        "下一版第 3 批：404、405、400（壞掉的 JSON）等 HTTP 錯誤改回 {\"error\": \"請求失敗（代碼）\"}，不回 HTML；"
        "狀態碼不變",
        lambda c, d: re.fullmatch(r'~ /content_type: "(application/json|text/html; charset=utf-8)" -> '
                                  r'"(application/json|text/html; charset=utf-8)"', d) is not None
        or re.fullmatch(r'[+-] /body=\{"error": "請求失敗（[0-9]{3}）"\}', d) is not None,
    ),
    (
        "D1",
        "下一版第 3 批：PATCH 歌曲帶不合法的 KEY（文字、1.5、true）回 400，不再悄悄存成 0",
        lambda c, d: c in ("song_patch_key_text", "song_patch_key_float", "song_patch_key_bool")
        and re.match(r"(~ /status: (400 -> 200|200 -> 400)|[+-] /body/|[+-] /files/DATA/~library/songnew001/meta\.json=)", d)
        is not None,
    ),
    (
        "D1-後續",
        "D1 的連帶差異：上面三個案例不再把 songnew001 的 KEY 改成 0，之後案例讀到的 KEY 維持 2",
        lambda c, d: re.fullmatch(
            r"~ (/body(\[\d+\])?|/files/DATA/~library/songnew001/meta\.json)/key: (2 -> 0|0 -> 2)", d
        ) is not None,
    ),
    (
        "M1",
        "fork：省記憶體模式（low_memory，預設關）：GET／POST /api/config 的回應和存下的 config.json 多這一個設定鍵",
        lambda c, d: re.fullmatch(r"\+ (/body|/files/DATA/~?config\.json)/low_memory=false", d) is not None,
    ),
    (
        "歌詞來源",
        "fork：網易雲、酷狗可以關掉（lyrics_netease、lyrics_kugou，預設開）：設定多這兩個鍵",
        lambda c, d: re.fullmatch(r"\+ (/body|/files/DATA/~?config\.json)/lyrics_(netease|kugou)=true", d) is not None,
    ),
    (
        "分軌壓縮",
        "fork：新歌的分軌降位元（compress_stems，預設關，docs/stem-compression-plan.md）：設定多這一個鍵",
        lambda c, d: re.fullmatch(r"\+ (/body|/files/DATA/~?config\.json)/compress_stems=false", d) is not None,
    ),
    (
        "模型選擇",
        "fork：高品質人聲分離可以選模型（hq_vocal_model，預設和上游相同）：設定多這一個鍵；/api/status 多目前的旋律版本",
        lambda c, d: re.fullmatch(r"\+ (/body|/files/DATA/~?config\.json)/hq_vocal_model=\"ep317\"|\+ /body/pitch_algo=2", d) is not None,
    ),
    (
        "分軌壓縮-空間",
        "fork：可以省的空間改成「壓縮分軌」後的估計：沒標記的三軌 FLAC 也算；1.3 以前的移調版本（v_k）整個刪掉，"
        "裡面的 WAV 從 convertible 改算 removable",
        lambda c, d: c == "storage" and re.match(r"~ /body/(convertible|removable|saving): ", d) is not None,
    ),
    (
        "F2",
        "fork（2.4.0.1 審查）：「全部歌曲升級高品質分離」先看顯示卡再下載模型；沙盒固定沒有顯示卡，"
        "所以不再開始下載約 640 MB 的模型、回「還在下載」，改回不會用高品質的原因（狀態碼同樣是 400）",
        lambda c, d: c == "upgrade_separation_not_ready" and d == (
            '~ /body/error: "高品質人聲模型（約 640 MB）還在下載，下載完成後再按一次" -> '
            '"目前不會用高品質模型（沒有偵測到顯示卡），升級高品質分離不會有差別"'),
    ),
    (
        "S3",
        "fork（7b25765，維度審查 S3）：GET 錄音資料改成讀出來、id 換成網址上的錄音編號再 jsonify，不再 send_file："
        "內容相同，但沒有 send_file 的 Accept-Ranges、Cache-Control 標頭，序列化不同所以原始位元組的 sha256 不同"
        "（上游 2.4.2 同步時錄快照才發現：那次沒有重錄快照）",
        lambda c, d: c == "take_get" and (
            d in ('- /headers/Accept-Ranges="bytes"', '- /headers/Cache-Control="no-cache, max-age=0"')
            or re.fullmatch(r'~ /sha256: "[0-9a-f]{16}" -> "[0-9a-f]{16}"', d) is not None),
    ),
    (
        "L1",
        "fork（2.4.3 同步審查）：套用候選、匯入歌詞、切換後第一次手動儲存一定把舊歌詞備份到 lyrics_history（上游 2 分鐘內不再備份），"
        "剛手動調好的版本才找得回來。只放行「+」（只有 fork 有）：fork 的節流條件比上游嚴，備份時機一定涵蓋上游，"
        "出現「-」（上游有、fork 沒有）就是漏移",
        lambda c, d: c in ("lyrics_apply", "lyrics_import", "lyrics_put")
        and re.match(r"\+ /files/DATA/\+library/songnew001/lyrics_history/lyrics_<ts>\.lrc(#\d+)?=", d) is not None,
    ),
    (
        "Q1",
        "fork：匯出音質（低切移到對齊音量之前、殘響改立體聲並留尾音、限幅器只在峰值後放開）。試聽人聲變雙聲道、"
        "快取標籤 v2 改 v3，混音試聽檔的雜湊和音量數值跟著變",
        lambda c, d: (c == "take_mixprep" and (
            re.fullmatch(r'~ /body/vocal: ".*/vocal/v2_1_light\?t=<t>" -> ".*/vocal/v3_1_light\?t=<t>"', d) is not None
            or re.match(r"(\+ \S+\.vocal_v3_1_light|- \S+\.vocal_v2_1_light)\.wav=", d) is not None))
        or (c in ("take_preview", "take_preview_file") and re.fullmatch(
            r"~ (/files/DATA/\+library/songnew001/takes/20000101-000000-fix1\.preview\.wav)?"
            r"/audio/(pcm_sha256|peak_db|rms_db|rms_db_16\[\d+\]): .*", d) is not None),
    ),
]

# 刻意不移植的上游名稱 → 原因（refactor 從 v2.3.2 開始，目前沒有）
NOT_PORTED: dict[str, str] = {
    "_step_separate": "2.4.4 用它在分離結束時清掉 _sep；fork 的 separate_uvr 在 finally 裡已經會清",
    "_k_filter": "2.4.4 用它把整首一次濾波；fork 的 _block_power 改用 _block_cross 分段濾波，沒有人用了",
}
# 目前這一邊對前端、安裝檔的改動：(檔案, 改動行要符合的 regex)；和上游比，其他改動行都算漏移
# 安裝流程的 install.ps1、build.sh 和依賴清單也照上游同步，一起逐行檢查（Codex 擴大審查）
FRONT = ["static", "hotkeys.py", "VERSION", "installer/leihu.nsi", "setup/install.ps1", "installer/build.sh", "requirements.txt", "requirements-win.txt"]
# 說明頁改由 frontend/src/help 建置產生（內文擠在同一行），不能逐行比：不逐行檢查，列在「沒逐行核對」裡，上游改了手動移植到 .vue。
# 下面 OWN_CHANGES 裡 static/help.html 的規則留著當登記紀錄，leak_check 不會再用到
# 舊前端 static/index.html、app.js 已從 fork 移除：上游還在改這兩個檔，
# 照 frontend/UPSTREAM-SYNC.md 看上游 tag 之間改了什麼，判斷後移植到 frontend/src（front_unseen 檢查有沒有看過）
FRONT_SKIP = ["static/help.html", "static/index.html", "static/app.js"]
# 第三欄：這條最多放行幾行（目前對上游的實際行數）。寬的規則和逐行原字比對的通用行（例如 +}）沒有它的話，
# 同一個檔案裡多出同類的行也會被放行。同步上游後行數變了：確認多出來的是自己的改動，再更新這裡的數字
OWN_CHANGES: list[tuple[str, str] | tuple[str, str, int]] = [
    # fork 版號 2.4.4.x（3.15）；只升 fork 序號時不用改這裡（T13）
    ("VERSION", r"-2\.4\.4", 1),
    ("VERSION", r"\+2\.4\.4\.\d+", 1),
    ("static/help.html", r"[-+].*2\.4\.2.*", 8),  # 標題、版號、安裝檔名
    # 視窗標題寫「雷虎練唱台 Fork」，和原版分得出來
    ("static/timing.html", r"[-+]<title>逐句調整 · 雷虎練唱台( Fork)?</title>", 2),
    ("static/overlay.html", r"[-+]<title>雷虎練唱台( Fork)? 直播歌詞</title>", 2),
    ("setup/install.ps1", r'[-+]\$Host\.UI\.RawUI\.WindowTitle = "雷虎練唱台( Fork)? 安裝中…（請勿關閉）"', 2),
    # 第 8 批 8d：AMD 顯示卡加速轉正式；整行比對，改到同一行的其他內容也會報漏移
    ("static/help.html", r'\-\ \ \ \ <tr><td>硬碟空間</td><td>有\ NVIDIA\ 顯示卡約\ 7\ GB；沒有約\ 4\ GB。之後每首歌約\ 50–100\ MB</td></tr>', 1),
    ("static/help.html", r'\-\ \ \ \ <tr><td>顯示卡</td><td>選配。有\ NVIDIA\ 顯示卡（驅動程式要支援\ CUDA\ 12\.6\ 以上）時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>', 1),
    ("static/help.html", r'\+\ \ \ \ <tr><td>硬碟空間</td><td>有\ NVIDIA\ 顯示卡約\ 7\ GB；AMD\ 顯示卡加速版約\ 8\ GB；沒有約\ 4\ GB。之後每首歌約\ 50–100\ MB</td></tr>', 1),
    ("static/help.html", r'\+\ \ \ \ <tr><td>顯示卡</td><td>選配。有\ NVIDIA\ 顯示卡（驅動程式要支援\ CUDA\ 12\.6\ 以上），或\ AMD\ Radeon\ RX\ 7000、9000\ 系列等獨立顯示卡時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>', 1),
    ("static/help.html", r'\-\ \ <p>可以，所有功能都一樣，只是分離和辨識比較慢：一首\ 4\ 分鐘的歌大約\ 5–15\ 分鐘（有顯示卡約\ 1\ 分鐘）。</p>', 1),
    ("static/help.html", r'\+\ \ <p>可以，所有功能都一樣。支援的\ AMD\ 顯示卡會用顯示卡加速（見下一題）；沒有顯示卡加速時分離和辨識比較慢：一首\ 4\ 分鐘的歌大約\ 5–15\ 分鐘（有顯示卡約\ 1\ 分鐘）。</p>', 1),
    ("static/help.html", r'\+\ \ <h3>有\ AMD\ 顯示卡可以用嗎</h3>', 1),
    ("static/help.html", r'\+\ \ <p>可以。安裝或「修復與更新」偵測到\ Radeon\ RX\ 7000、9000\ 系列等支援的\ AMD\ 獨立顯示卡時，會自動安裝\ AMD\ 顯示卡加速版（多下載約\ 1\.8\ GB，安裝資料夾多約\ 4\.2\ GB），高品質分離、旋律和歌詞辨識都用顯示卡。目前只在\ RX\ 9070\ XT\ 上實測過；安裝時顯示卡測試沒有通過會自動改裝\ CPU\ 版，之後不再自動嘗試。內顯不會自動安裝；架構是\ gfx1152、gfx1153\ 的內顯就算以\ <code>\-\-gpu=rocm</code>\ 安裝，歌詞辨識也只能用\ CPU。要換回\ CPU\ 版，在\ PowerShell\ 執行\ <code>\&amp;\ "\$env:LOCALAPPDATA\\LeihuLiantai\\python\\python\.exe"\ "\$env:LOCALAPPDATA\\LeihuLiantai\\installer\.py"\ \-\-repair\ \-\-gpu=cpu</code>；要改用（或再試一次）AMD\ 顯示卡加速版，把最後的\ <code>\-\-gpu=cpu</code>\ 換成\ <code>\-\-gpu=rocm</code>。</p>', 1),
    # 安裝檔：版號與測試版開關（3.14、3.15）
    ("installer/leihu.nsi", r"[-+]\s*!define (APPNAME|VERSION|REGKEY|INSTNAME|OUTNAME) .*", 11),
    ("installer/leihu.nsi", r"\+!(ifdef TEST_BUILD|else|endif)", 3),
    ("installer/leihu.nsi", r"\+\s*;.*", 18),
    ("installer/leihu.nsi", r"[-+](OutFile|InstallDir|VIProductVersion) .*", 6),
    ("installer/leihu.nsi", r"\+\s*Delete \"\$INSTDIR\\\.test-install\"", 1),
    # 下一版第 4 批 38：停止程式時路徑用環境變數傳給 PowerShell、用 StartsWith 比對
    ("installer/leihu.nsi", r"-\s*nsExec::Exec .*ExecutablePath -like '\$\{DIR\}\\python\\\*'.*", 1),
    ("installer/leihu.nsi", r"\+\s*System::Call 'kernel32::SetEnvironmentVariable\(t \"LEIHU_STOP_DIR\".*", 1),
    ("installer/leihu.nsi", r"\+\s*nsExec::Exec .*StartsWith\(\$\$env:LEIHU_STOP_DIR.*", 1),
    # 2.3.5.1 審查 L6：解除安裝、全新重裝只刪自己裝的項目（RemoveProgramFiles、RemoveRestOfProgram），
    # 不裝進放了別的東西的資料夾。只放行現在清單裡的路徑；
    # 上游的遞迴刪除（RMDir /r）只放行「拿掉」；新增的一律用 fork.nsh 的 RemoveDir（不順著連結刪、裡面有另一份練唱台就留著）
    ("installer/leihu.nsi", r'\+!include "FileFunc\.nsh"', 1),
    ("installer/leihu.nsi", r"\+!macro (RemoveProgramFiles|RemoveRestOfProgram)", 2),
    ("installer/leihu.nsi", r"\+!macroend", 2),
    ("installer/leihu.nsi", r"\+\s*", 4),
    ("installer/leihu.nsi", r'-\s*RMDir /r "\$INSTDIR\\(python|downloads|static|leihu|setup|bin|__pycache__|\.webview|\.appwin|models|logs)"', 18),
    ("installer/leihu.nsi", r'\+\s*!insertmacro RemoveDir "(python|downloads|static|leihu|setup|bin|__pycache__|\.webview|\.appwin|models|logs|library|setlists)"', 13),
    ("installer/leihu.nsi", r'-\s*RMDir /r "\$INSTDIR"', 1),
    ("installer/leihu.nsi", r'\+\s*RMDir "\$INSTDIR"', 1),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(app|desktop|installer|pipeline|claude_api|share|score_sheet|hotkeys|gpu_worker|exporter|mms_align)\.py"', 11),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(requirements-win\.txt|installed\.json|版權與使用聲明\.txt|LICENSE\.md|使用說明\.html|VERSION|\.test-install|uninstall\.exe|\.hotkeys_pause|\.duet_cleaned|\.hui_fixed|\.twp_fixed\.json|\.song_cache\.json|spawn\.log)"', 13),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(config|usage|setlist|ui_prefs|queue|hotkeys_status)\.json\*"', 6),
    # 舊前端已移除：「更新」不清 static，舊版留下的兩個檔、static\v2\assets 裡檔名會變的檔案要另外刪
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\static\\(index\.html|app\.js|v2\\assets\\\*\.\*)"', 3),
    # 正式版也和原版分開安裝：判斷都在 installer/fork.nsh，這裡只有呼叫；捷徑和登錄檔確認是自己的才刪
    ("installer/leihu.nsi", r"\+!define MUI_PAGE_CUSTOMFUNCTION_LEAVE DirectoryLeave", 1),
    ("installer/leihu.nsi", r'\+!include "fork\.nsh"', 1),
    ("installer/leihu.nsi", r"\+\s*Call (FindOldFork|CheckFolder)", 2),
    ("installer/leihu.nsi", r"\+\s*!insertmacro WriteKind", 1),
    ("installer/leihu.nsi", r"\+\s*!insertmacro KeepData", 1),
    ("installer/leihu.nsi", r'\+\s*!insertmacro RemoveIdentity ("雷虎練唱台" "LeihuLiantai"|"\$\{APPNAME\}" "\$\{INSTNAME\}")', 2),
    ("installer/leihu.nsi", r'-\s*(Delete "\$DESKTOP\\\$\{APPNAME\}\.lnk"|RMDir /r "\$SMPROGRAMS\\\$\{APPNAME\}"|DeleteRegKey HKCU "\$\{REGKEY\}")', 3),
    ("installer/leihu.nsi", r'-\s*Delete "\$INSTDIR\\(\*\.py|requirements\*\.txt|\*\.txt|\*\.html|installed\.json|VERSION|\.test-install|uninstall\.exe)"', 9),
    ("installer/leihu.nsi", r"\+\s*!insertmacro (RemoveProgramFiles|RemoveRestOfProgram)", 5),
    ("installer/leihu.nsi", r'\+\s*\$\{(GetFileName|DirState)\} "\$INSTDIR" \$[12]', 2),
    ("installer/leihu.nsi", r"\+\s*\$\{If\} \$2 == 1", 1),
    ("installer/leihu.nsi", r'\+\s*\$\{AndIf\} \$1 != "\$\{INSTNAME\}"', 1),
    ("installer/leihu.nsi", r'\+\s*\$\{AndIfNot\} \$\{FileExists\} "\$INSTDIR\\(VERSION|\.test-install|setup\\install\.ps1|installed\.json|\.kept-data)"', 5),
    ("installer/leihu.nsi", r'\+\s*MessageBox MB_ICONSTOP "這個資料夾裡已經有其他檔案：.*', 1),
    ("installer/leihu.nsi", r'\+\s*Abort "請選其他安裝位置"', 1),
    ("installer/leihu.nsi", r"\+\s*\$\{EndIf\}", 6),
    # 解除安裝問要不要刪歌曲庫：預設按鈕、安靜模式都改成「否」（project-audit-2.4.4.2.md M4、M19）
    ("installer/leihu.nsi", r'-\s*MessageBox MB_YESNO\|MB_ICONQUESTION "要一併刪除歌曲庫、錄音與設定（含 API 金鑰）嗎？.*" IDYES all', 1),
    ("installer/leihu.nsi", r'\+\s*MessageBox MB_YESNO\|MB_ICONQUESTION\|MB_DEFBUTTON2 "要一併刪除歌曲庫、錄音與設定（含 API 金鑰）嗎？.*" /SD IDNO IDYES all', 1),
    # installer/build.sh：程式拆到 leihu/ 要一起打包（3.19）；-INPUTCHARSET UTF8、LEIHU_TEST 建測試版（3.14、3.16）；逐行原字比對、限次數
    ("installer/build.sh", r"\+mkdir -p payload/leihu/web payload/leihu/core && cp \.\./leihu/\*\.py payload/leihu/ && cp \.\./leihu/web/\*\.py payload/leihu/web/ && cp \.\./leihu/core/\*\.py payload/leihu/core/", 1),
    ("installer/build.sh", r"-LANG=C\.UTF-8 LC_ALL=C\.UTF-8 makensis -V2 leihu\.nsi", 1),
    ("installer/build.sh", r"\+# -INPUTCHARSET UTF8：leihu\.nsi 是不含 BOM 的 UTF-8；Windows 版 makensis 不指定時用系統的 ANSI 編碼讀（Bad text encoding）", 1),
    ("installer/build.sh", r"\+# LEIHU_TEST=1：建測試版（名稱、安裝位置、登錄檔和正式版分開，見 leihu\.nsi 的 TEST_BUILD）", 1),
    ("installer/build.sh", r'\+DEFS=""', 1),
    ("installer/build.sh", r'\+if \[ "\$\{LEIHU_TEST:-\}" = "1" \]; then DEFS="-DTEST_BUILD"; fi', 1),
    ("installer/build.sh", r"\+LANG=C\.UTF-8 LC_ALL=C\.UTF-8 makensis -V2 -INPUTCHARSET UTF8 \$DEFS leihu\.nsi", 1),
    # 第 7 批 7b-1：伺服器讀音訊直接用 soxr，寫進依賴清單
    ("requirements.txt", r"\+soxr", 1),
    ("requirements.txt", r"[-+]torch(>=2\.6)?", 2),   # 2.6 以前 weights_only=True 也擋不住惡意模型檔（CVE-2025-32434）
    ("requirements.txt", r"[-+]audio-separator\[cpu\]>=0\.(30|47\.0)", 2),   # anvuew 要用；和 requirements-win.txt 釘的版本一致
    # 2.4.3 審查：強制對齊要用；requirements-win.txt 上游已經有
    ("requirements.txt", r"\+pypinyin", 1),
    # Q4：台語歌詞逐字對齊的讀音
    ("requirements.txt", r"\+taibun", 1),
    ("requirements-win.txt", r"\+taibun==1\.1\.8", 1),
    ("requirements-win.txt", r"\+soxr==1\.1\.0", 1),
    # setup/install.ps1：2.3.5.1 審查 L7（路徑含 [ ]：-LiteralPath、先下載到暫存再搬、.NET 解壓）、O14（Python 與
    # get-pip.py 釘版本並核對 SHA-256）、下一版第 4 批 38（停止程式用 StartsWith）；逐行原字比對、限次數
    ("setup/install.ps1", r"-function Say\(\$m\) \{ Write-Host \$m; Add-Content -Path \$log -Value \$m -Encoding UTF8 \}", 1),
    ("setup/install.ps1", r"\+function Say\(\$m\) \{ Write-Host \$m; Add-Content -LiteralPath \$log -Value \$m -Encoding UTF8 \}", 1),
    ("setup/install.ps1", r"\+  # -OutFile 遇到含 \[ \] 的路徑會失敗（跳脫也沒用）：先下載到暫存資料夾，再用 -LiteralPath 搬過去", 1),
    ("setup/install.ps1", r'\+  \$part = Join-Path \$env:TEMP \("leihu-dl-" \+ \[guid\]::NewGuid\(\)\.ToString\("N"\)\)', 1),
    ("setup/install.ps1", r"-    try \{ Invoke-WebRequest -Uri \$url -OutFile \$out -UseBasicParsing -ErrorAction Stop; return \}", 1),
    ("setup/install.ps1", r"\+    try \{", 1),
    ("setup/install.ps1", r"\+      Invoke-WebRequest -Uri \$url -OutFile \$part -UseBasicParsing -ErrorAction Stop", 1),
    ("setup/install.ps1", r"\+      Move-Item -LiteralPath \$part -Destination \$out -Force -ErrorAction Stop", 1),
    ("setup/install.ps1", r"\+      return", 1),
    ("setup/install.ps1", r"\+    \}", 3),   # 3：2.3.6 審查的 Get-File catch 多一個
    ("setup/install.ps1", r"\+# Python 安裝檔固定版本，下載後核對 SHA-256（O14）：下載不完整或被換掉就重下，兩次都不對就停止安裝", 1),
    ("setup/install.ps1", r'\+\$PyZipUrl = "https://www\.python\.org/ftp/python/3\.11\.9/python-3\.11\.9-embed-amd64\.zip"', 1),
    ("setup/install.ps1", r'\+\$PyZipSha = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"', 1),
    ("setup/install.ps1", r"\+function Get-Python\(\$out\) \{", 1),
    ("setup/install.ps1", r"\+  for \(\$i = 1; \$i -le 2; \$i\+\+\) \{", 2),
    ("setup/install.ps1", r"\+    Get-File \$PyZipUrl \$out", 1),
    ("setup/install.ps1", r"\+    if \(\(Get-FileHash -LiteralPath \$out -Algorithm SHA256\)\.Hash -eq \$PyZipSha\) \{ return \}", 1),
    ("setup/install.ps1", r'\+    Say "  Python 安裝檔檢查碼不符（下載不完整或被換掉），重新下載…"', 1),
    ("setup/install.ps1", r"\+    Remove-Item -LiteralPath \$out -Force -ErrorAction SilentlyContinue", 2),
    ("setup/install.ps1", r"\+  \}", 2),
    ("setup/install.ps1", r'\+  throw "Python 安裝檔檢查碼不符，請確認網路連線後重新執行安裝程式"', 1),
    ("setup/install.ps1", r"\+\}", 3),
    ("setup/install.ps1", r"\+", 3),
    ("setup/install.ps1", r"\+# 解壓用 \.NET，不用 Expand-Archive：它的目的資料夾遇 \[ \] 會解錯地方；從 PowerShell 7 開出來時", 1),
    ("setup/install.ps1", r"\+# 還會載到 PS7 的模組而直接失敗", 1),
    ("setup/install.ps1", r"\+function Expand-Python\(\$zip, \$dir\) \{", 1),
    ("setup/install.ps1", r"\+  Add-Type -AssemblyName System\.IO\.Compression\.FileSystem", 1),
    ("setup/install.ps1", r"\+  \$archive = \[IO\.Compression\.ZipFile\]::OpenRead\(\$zip\)", 1),
    ("setup/install.ps1", r"\+  try \{", 1),
    ("setup/install.ps1", r"\+    foreach \(\$entry in \$archive\.Entries\) \{", 1),
    ("setup/install.ps1", r"\+      if \(-not \$entry\.Name\) \{ continue \}   # 資料夾項目", 1),
    ("setup/install.ps1", r"\+      \$out = \[IO\.Path\]::Combine\(\$dir, \$entry\.FullName\)", 1),
    ("setup/install.ps1", r"\+      \[void\]\[IO\.Directory\]::CreateDirectory\(\[IO\.Path\]::GetDirectoryName\(\$out\)\)", 1),
    ("setup/install.ps1", r"\+      \[IO\.Compression\.ZipFileExtensions\]::ExtractToFile\(\$entry, \$out, \$true\)", 1),
    ("setup/install.ps1", r"\+  \} finally \{ \$archive\.Dispose\(\) \}", 1),
    ("setup/install.ps1", r"\+# get-pip\.py 會被直接執行：釘住 pypa/get-pip 的 commit（2026-11-03 版，2026-11-21 下載核對過），核對 SHA-256 才執行", 1),
    ("setup/install.ps1", r'\+\$GetPipUrl = "https://raw\.githubusercontent\.com/pypa/get-pip/c7135ee10cd1b1fcb8fbf63d5d0004885cba7aa4/public/get-pip\.py"', 1),
    ("setup/install.ps1", r'\+\$GetPipSha = "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98"', 1),
    ("setup/install.ps1", r"\+function Get-GetPip\(\$out\) \{", 1),
    ("setup/install.ps1", r"\+    Get-File \$GetPipUrl \$out", 1),
    ("setup/install.ps1", r"\+    if \(\(Get-FileHash -LiteralPath \$out -Algorithm SHA256\)\.Hash -eq \$GetPipSha\) \{ return \}", 1),
    ("setup/install.ps1", r'\+    Say "  get-pip\.py 檢查碼不符（下載不完整或被換掉），重新下載…"', 1),
    ("setup/install.ps1", r'\+  throw "get-pip\.py 檢查碼不符，請確認網路連線後重新執行安裝程式"', 1),
    ("setup/install.ps1", r'-    Where-Object \{ \$_\.ExecutablePath -like "\$AppDir\\python\\\*" \} \|', 1),
    ("setup/install.ps1", r'\+    Where-Object \{ \$_\.ExecutablePath -and \$_\.ExecutablePath\.StartsWith\("\$AppDir\\python\\", \[StringComparison\]::OrdinalIgnoreCase\) \} \|', 1),
    ("setup/install.ps1", r"-  if \(Test-Path \$py\) \{", 1),
    ("setup/install.ps1", r"\+  if \(Test-Path -LiteralPath \$py\) \{", 1),
    ("setup/install.ps1", r'-      Remove-Item \(Join-Path \$AppDir "python"\) -Recurse -Force -ErrorAction SilentlyContinue', 1),
    ("setup/install.ps1", r'\+      Remove-Item -LiteralPath \(Join-Path \$AppDir "python"\) -Recurse -Force -ErrorAction SilentlyContinue', 1),
    ("setup/install.ps1", r"-  if \(-not \(Test-Path \$py\)\) \{", 1),
    ("setup/install.ps1", r"\+  if \(-not \(Test-Path -LiteralPath \$py\)\) \{", 1),
    ("setup/install.ps1", r"-    Remove-Item \$tmp -Force -ErrorAction SilentlyContinue", 2),
    ("setup/install.ps1", r'-    Get-File "https://www\.python\.org/ftp/python/3\.11\.9/python-3\.11\.9-embed-amd64\.zip" \$tmp', 1),
    ("setup/install.ps1", r'-    try \{ Expand-Archive -Path \$tmp -DestinationPath \(Join-Path \$AppDir "python"\) -Force -ErrorAction Stop \}', 1),
    ("setup/install.ps1", r"\+    Remove-Item -LiteralPath \$tmp -Force -ErrorAction SilentlyContinue", 2),
    ("setup/install.ps1", r"\+    Get-Python \$tmp", 1),
    ("setup/install.ps1", r'\+    try \{ Expand-Python \$tmp \(Join-Path \$AppDir "python"\) \}', 1),
    ("setup/install.ps1", r'-      Remove-Item \$tmp, \(Join-Path \$AppDir "python"\) -Recurse -Force -ErrorAction SilentlyContinue', 1),
    ("setup/install.ps1", r'-      Get-File "https://www\.python\.org/ftp/python/3\.11\.9/python-3\.11\.9-embed-amd64\.zip" \$tmp', 1),
    ("setup/install.ps1", r'-      Expand-Archive -Path \$tmp -DestinationPath \(Join-Path \$AppDir "python"\) -Force -ErrorAction Stop', 1),
    ("setup/install.ps1", r'\+      Remove-Item -LiteralPath \$tmp, \(Join-Path \$AppDir "python"\) -Recurse -Force -ErrorAction SilentlyContinue', 1),
    ("setup/install.ps1", r"\+      Get-Python \$tmp", 1),
    ("setup/install.ps1", r'\+      Expand-Python \$tmp \(Join-Path \$AppDir "python"\)', 1),
    ("setup/install.ps1", r'-    if \(-not \(Test-Path \$py\)\) \{ throw "Python 解壓縮失敗" \}', 1),
    ("setup/install.ps1", r'\+    if \(-not \(Test-Path -LiteralPath \$py\)\) \{ throw "Python 解壓縮失敗" \}', 1),
    ("setup/install.ps1", r'-    Set-Content -Path \(Join-Path \$AppDir "python\\python311\._pth"\) -Encoding ASCII -Value @\(', 1),
    ("setup/install.ps1", r'\+    Set-Content -LiteralPath \(Join-Path \$AppDir "python\\python311\._pth"\) -Encoding ASCII -Value @\(', 1),
    ("setup/install.ps1", r'-    Get-File "https://bootstrap\.pypa\.io/get-pip\.py" \$gp', 1),
    ("setup/install.ps1", r'-    & \$py \$gp --no-warn-script-location 2>&1 \| ForEach-Object \{ "\$_" \} \| Add-Content -Path \$log -Encoding UTF8', 1),
    ("setup/install.ps1", r"\+    Get-GetPip \$gp", 1),
    ("setup/install.ps1", r'\+    & \$py \$gp --no-warn-script-location 2>&1 \| ForEach-Object \{ "\$_" \} \| Add-Content -LiteralPath \$log -Encoding UTF8', 1),
    # 2.3.6 同步後的審查（2026-12-02）：install.ps1 的 Get-File 下載失敗清掉暫存檔（第 15 項）；逐行原字比對、限次數
    ("setup/install.ps1", r'-    catch \{ Say "  下載失敗（第 \$i 次）：\$\(\$_\.Exception\.Message\)"; Start-Sleep -Seconds 3 \}', 1),
    ("setup/install.ps1", r"\+    catch \{", 1),
    ("setup/install.ps1", r"\+      Remove-Item -LiteralPath \$part -Force -ErrorAction SilentlyContinue   # fork（2\.3\.6 審查）：不留半個暫存檔", 1),
    ("setup/install.ps1", r'\+      Say "  下載失敗（第 \$i 次）：\$\(\$_\.Exception\.Message\)"; Start-Sleep -Seconds 3', 1),
    # 顯示卡字眼分 NVIDIA／AMD、修復捷徑分成 NVIDIA 與 AMD 兩個；安裝頁「先下載高品質分離模型」勾選（-HqModels → --hq-models）
    ("installer/leihu.nsi", r'\+!include\ "nsDialogs\.nsh"', 1),
    ("installer/leihu.nsi", r'\-!define\ MUI_WELCOMEPAGE_TEXT\ "雷虎練唱台會把歌曲分成主唱、合音、伴奏，畫出主唱旋律並辨識歌詞，讓你調\ KEY、放慢速度練唱。\$\\r\$\\n\$\\r\$\\n安裝時會自動下載\ Python、AI\ 套件與模型，約\ 3–5\ GB，依網路速度需要\ 15–40\ 分鐘。有\ NVIDIA\ 顯示卡時會自動安裝顯示卡加速版。\$\\r\$\\n\$\\r\$\\n安裝過程會開啟一個黑色視窗顯示進度，請不要關閉它。"', 1),
    ("installer/leihu.nsi", r'\+!define\ MUI_WELCOMEPAGE_TEXT\ "雷虎練唱台會把歌曲分成主唱、合音、伴奏，畫出主唱旋律並辨識歌詞，讓你調\ KEY、放慢速度練唱。\$\\r\$\\n\$\\r\$\\n安裝時會自動下載\ Python、AI\ 套件與模型，約\ 3–5\ GB；顯示卡記憶體\ 6\ GB\ 以上時預設再多下載約\ 1\.5\ GB\ 的高品質分離模型（可以取消勾選），依網路速度需要\ 15–40\ 分鐘。有\ NVIDIA\ 或支援的\ AMD\ 顯示卡時會自動安裝顯示卡加速版。\$\\r\$\\n\$\\r\$\\n安裝過程會開啟一個黑色視窗顯示進度，請不要關閉它。"', 1),
    ("installer/leihu.nsi", r"\+Page\ custom\ HqModelsPage\ HqModelsLeave", 1),
    ("installer/leihu.nsi", r"\+Var\ HqModels", 1),
    ("installer/leihu.nsi", r"\+Var\ HqCheck", 1),
    ("installer/leihu.nsi", r'\+\ \ StrCpy\ \$HqModels\ "1"', 1),
    ("installer/leihu.nsi", r"\+Function\ HqModelsPage", 1),
    ("installer/leihu.nsi", r'\+\ \ !insertmacro\ MUI_HEADER_TEXT\ "AI\ 模型"\ "選擇安裝時要先下載的模型"', 1),
    ("installer/leihu.nsi", r"\+\ \ nsDialogs::Create\ 1018", 1),
    ("installer/leihu.nsi", r"\+\ \ Pop\ \$0", 1),
    ("installer/leihu.nsi", r"\+\ \ \$\{If\}\ \$0\ ==\ error", 1),
    ("installer/leihu.nsi", r"\+\ \ \ \ Abort", 1),
    ("installer/leihu.nsi", r'\+\ \ \$\{NSD_CreateCheckbox\}\ 0\ 0\ 100%\ 24u\ "先下載高品質分離模型（約\ 1\.5\ GB；有\ NVIDIA\ 或支援的\ AMD\ 顯示卡、顯示卡記憶體\ 6\ GB\ 以上時才下載）"', 1),
    ("installer/leihu.nsi", r"\+\ \ Pop\ \$HqCheck", 1),
    ("installer/leihu.nsi", r'\+\ \ \$\{If\}\ \$HqModels\ ==\ "1"', 2),
    ("installer/leihu.nsi", r"\+\ \ \ \ \$\{NSD_Check\}\ \$HqCheck", 1),
    ("installer/leihu.nsi", r"\+\ \ \$\{NSD_OnBack\}\ HqModelsLeave", 1),
    ("installer/leihu.nsi", r"\+\ \ nsDialogs::Show", 1),
    ("installer/leihu.nsi", r"\+FunctionEnd", 2),
    ("installer/leihu.nsi", r"\+Function\ HqModelsLeave", 1),
    ("installer/leihu.nsi", r"\+\ \ \$\{NSD_GetState\}\ \$HqCheck\ \$0", 1),
    ("installer/leihu.nsi", r"\+\ \ \$\{If\}\ \$0\ ==\ \$\{BST_CHECKED\}", 1),
    ("installer/leihu.nsi", r'\+\ \ \ \ StrCpy\ \$HqModels\ "1"', 1),
    ("installer/leihu.nsi", r"\+\ \ \$\{Else\}", 1),
    ("installer/leihu.nsi", r'\+\ \ \ \ StrCpy\ \$HqModels\ "0"', 1),
    ("installer/leihu.nsi", '\\-\\ \\ ExecWait\\ \'"\\$PS"\\ \\-NoProfile\\ \\-ExecutionPolicy\\ Bypass\\ \\-File\\ "\\$INSTDIR\\\\setup\\\\install\\.ps1"\\ \\-AppDir\\ "\\$INSTDIR"\'\\ \\$0', 1),
    ("installer/leihu.nsi", r'\+\ \ StrCpy\ \$1\ ""', 1),
    ("installer/leihu.nsi", r'\+\ \ \ \ StrCpy\ \$1\ "\ \-HqModels"', 1),
    ("installer/leihu.nsi", '\\+\\ \\ ExecWait\\ \'"\\$PS"\\ \\-NoProfile\\ \\-ExecutionPolicy\\ Bypass\\ \\-File\\ "\\$INSTDIR\\\\setup\\\\install\\.ps1"\\ \\-AppDir\\ "\\$INSTDIR"\\$1\'\\ \\$0', 1),
    ("installer/leihu.nsi", '\\-\\ \\ CreateShortCut\\ "\\$SMPROGRAMS\\\\\\$\\{APPNAME\\}\\\\\\$\\{APPNAME\\}\\ 修復（強制使用顯示卡加速）\\.lnk"\\ "\\$PS"\\ \'\\-NoProfile\\ \\-ExecutionPolicy\\ Bypass\\ \\-File\\ "\\$INSTDIR\\\\setup\\\\install\\.ps1"\\ \\-AppDir\\ "\\$INSTDIR"\\ \\-Repair\\ \\-Gpu\\ cu128\'\\ "\\$INSTDIR\\\\static\\\\icon\\.ico"\\ 0', 1),
    ("installer/leihu.nsi", r'\+\ \ Delete\ "\$SMPROGRAMS\\\$\{APPNAME\}\\\$\{APPNAME\}\ 修復（強制使用顯示卡加速）\.lnk"', 1),
    ("installer/leihu.nsi", '\\+\\ \\ CreateShortCut\\ "\\$SMPROGRAMS\\\\\\$\\{APPNAME\\}\\\\\\$\\{APPNAME\\}\\ 修復（強制使用\\ NVIDIA\\ 顯示卡加速）\\.lnk"\\ "\\$PS"\\ \'\\-NoProfile\\ \\-ExecutionPolicy\\ Bypass\\ \\-File\\ "\\$INSTDIR\\\\setup\\\\install\\.ps1"\\ \\-AppDir\\ "\\$INSTDIR"\\ \\-Repair\\ \\-Gpu\\ cu128\'\\ "\\$INSTDIR\\\\static\\\\icon\\.ico"\\ 0', 1),
    ("installer/leihu.nsi", '\\+\\ \\ CreateShortCut\\ "\\$SMPROGRAMS\\\\\\$\\{APPNAME\\}\\\\\\$\\{APPNAME\\}\\ 修復（強制使用\\ AMD\\ 顯示卡加速）\\.lnk"\\ "\\$PS"\\ \'\\-NoProfile\\ \\-ExecutionPolicy\\ Bypass\\ \\-File\\ "\\$INSTDIR\\\\setup\\\\install\\.ps1"\\ \\-AppDir\\ "\\$INSTDIR"\\ \\-Repair\\ \\-Gpu\\ rocm\'\\ "\\$INSTDIR\\\\static\\\\icon\\.ico"\\ 0', 1),
    ("setup/install.ps1", r'\-param\(\[Parameter\(Mandatory=\$true\)\]\[string\]\$AppDir,\ \[switch\]\$Repair,\ \[string\]\$Gpu\ =\ ""\)', 1),
    ("setup/install.ps1", r'\+param\(\[Parameter\(Mandatory=\$true\)\]\[string\]\$AppDir,\ \[switch\]\$Repair,\ \[string\]\$Gpu\ =\ "",\ \[switch\]\$HqModels\)', 1),
    ("setup/install.ps1", r'\+\ \ if\ \(\$HqModels\)\ \{\ \$args2\ \+=\ @\("\-\-hq\-models"\)\ \}\ \ \ \#\ 安裝頁勾了「先下載高品質分離模型」', 1),
    # review-refactor-dimensions.md F1、F13：每幀先排下一幀，一次例外不會讓畫面永遠停住；F14：同步請求 5 秒逾時
    ("static/overlay.html", r"-  requestAnimationFrame\(render\);", 1),
    ("static/overlay.html", r"-      r\.text = tx;", 1),
    ("static/overlay.html", r"\+      r\.text = tx;   // fork（F13）：畫好才記.*", 1),
    ("static/overlay.html", r"\+  requestAnimationFrame\(render\);   // fork（F13）：先排下一幀.*", 1),
    ("static/overlay.html", r'-      r\.el\.style\.setProperty\("--p", \(p \* 100\)\.toFixed\(1\) \+ "%"\);', 1),
    ("static/overlay.html", r'\+      const pv = \(p \* 100\)\.toFixed\(1\) \+ "%";', 1),
    ("static/overlay.html", r'\+      if \(r\.p !== pv\) \{ r\.p = pv; r\.el\.style\.setProperty\("--p", pv\); \}   // fork（F13）.*', 1),
    ("static/overlay.html", r'-    const r = await fetch\("/api/overlay" \+ \(ST\.ver != null \? "\?ver=" \+ ST\.ver : ""\), \{ cache: "no-store" \}\);', 1),
    ("static/overlay.html", r'\+    const r = await fetch\("/api/overlay" \+ \(ST\.ver != null \? "\?ver=" \+ ST\.ver : ""\), \{ cache: "no-store", signal: AbortSignal\.timeout \? AbortSignal\.timeout\(5000\) : undefined \}\);   // fork（F14）.*', 1),
    # review-refactor-dimensions.md F2：播放判斷另外每 250 ms 跑；F3：對話框開著、鍵盤移到按鈕上時 Space 不搶；F4：工作列就地更新
    ("static/timing.html", r'\-document\.addEventListener\("keydown",\ e\ =>\ \{\ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.tagName\ !==\ "INPUT"\)\ \{\ e\.preventDefault\(\);\ send\(\{\ a:\ "toggle"\ \}\);\ \}\ \}\);', 1),
    ("static/timing.html", r'\+document\.addEventListener\("keydown",\ e\ =>\ \{', 1),
    ("static/timing.html", r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.matches\?\.\(":is\(button,\ summary,\ \[role=button\]\):focus\-visible"\)\)\ return;\ \ \ //\ fork（F3）：鍵盤移到按鈕上，Space\ 是按那個按鈕；滑鼠點過的照舊播放／暫停', 1),
    ("static/timing.html", r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.tagName\ !==\ "INPUT"\)\ \{\ e\.preventDefault\(\);\ if\ \(!e\.repeat\)\ send\(\{\ a:\ "toggle"\ \}\);\ \}', 1),
    ("static/timing.html", r'\+  if \(e\.key === "Enter" && e\.repeat && e\.target\.dataset\?\.a === "now"\) e\.preventDefault\(\);   // fork：按住 Enter 只對準一次', 1),
    ("static/timing.html", r'\+\}\);', 1),
    # review-refactor-dimensions.md F6～F10、F15：讀音補跑、開歌不卡在存歌詞、歌曲清單序號、字型快取、音高偵測前綴和、「＋」按鈕與 Esc
    # 上一句和後兩句歌詞的對比不到 4.5:1（L14）
    ("static/style.css", r"\-\.lyr\-prev\ \{\ font\-family:\ var\(\-\-lyric\);\ font\-size:\ calc\(15px\ \*\ var\(\-\-ls\)\);\ color:\ var\(\-\-muted\);\ opacity:\ \.7;\ min\-height:\ 1\.5em;\ \}", 1),
    ("static/style.css", r"\+\.lyr\-prev\ \{\ font\-family:\ var\(\-\-lyric\);\ font\-size:\ calc\(15px\ \*\ var\(\-\-ls\)\);\ color:\ var\(\-\-muted\);\ opacity:\ \.9;\ min\-height:\ 1\.5em;\ \}", 1),
    ("static/style.css", r"-#lyr-next3 \{ opacity: \.7; \}", 1),
    ("static/style.css", r"\+#lyr-next3 \{ opacity: \.9; \}", 1),
    ("static/style.css", r'\+\.live\-row\ \{\ position:\ relative;\ \}\ \ \ /\*\ fork（F15）：「＋」是並排的按鈕\ \*/', 1),
    ("static/style.css", r'\-\.live\-song\ \.add\ \{\ position:\ absolute;\ right:\ 6px;\ top:\ 50%;\ transform:\ translateY\(\-50%\);\ width:\ 24px;\ height:\ 24px;\ border\-radius:\ 6px;', 1),
    ("static/style.css", r'\+\.live\-row\ \.add\ \{\ padding:\ 0;\ position:\ absolute;\ right:\ 6px;\ top:\ 50%;\ transform:\ translateY\(\-50%\);\ width:\ 24px;\ height:\ 24px;\ border\-radius:\ 6px;', 1),
    ("static/style.css", r'\-\.live\-song\ \.add:hover\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink,\ \#fff\);\ \}', 1),
    ("static/style.css", r'\+\.live\-row\ \.add:hover\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink,\ \#fff\);\ \}', 1),
    # 上游 2.4.2 同步的 fork 修正：toast 蓋在逐字微調視窗上
    ('static/style.css', r'\-\ \ position:\ fixed;\ left:\ 50%;\ bottom:\ 20px;\ transform:\ translateX\(\-50%\);\ z\-index:\ 30;', 1),
    ('static/style.css', r'\+\ \ position:\ fixed;\ left:\ 50%;\ bottom:\ 20px;\ transform:\ translateX\(\-50%\);\ z\-index:\ 70;\ \ \ /\*\ fork（2\.4\.2\ 同步）：蓋在逐字微調視窗（\.ft\ 60）上面，存檔失敗看得到\ \*/', 1),
    # 2026-12-14 漏移檢查補登記：2.4.2.1（新前端、直播歌詞樣式存伺服器等）與舊前端廢棄計畫的改動。
    # 逐項查過來源都是 fork 的 commit（新增行用 git blame，刪除行是同一段改寫掉的上游原行），沒有漏移植的上游改動；逐行原字比對、限次數
    # installer/build.sh：f02e777 舊前端廢棄計畫第 4 階段：刪除舊前端（static/index.html、app.js）
    ('installer/build.sh', r'\-cp\ \.\./static/index\.html\ \.\./static/app\.js\ \.\./static/style\.css\ \.\./static/help\.html\ \.\./static/overlay\.html\ \.\./static/timing\.html\ \.\./static/icon\.ico\ \.\./static/icon\.png\ \.\./static/kenzi\.png\ \.\./static/linepay\.png\ \.\./static/song\-list\-template\.csv\ payload/static/', 1),
    ('installer/build.sh', r'\+cp\ \.\./static/style\.css\ \.\./static/overlay\.html\ \.\./static/timing\.html\ \.\./static/icon\.ico\ \.\./static/icon\.png\ \.\./static/kenzi\.png\ \.\./static/linepay\.png\ \.\./static/song\-list\-template\.csv\ payload/static/', 1),
    # installer/build.sh：9dcdf69 2.3.5: 新增 Vue 3 + Vite 前端骨架（frontend/），建置到 static/v2，打包安裝檔時自動建置
    ('installer/build.sh', r'\+\#\ 新前端（frontend/）：打包的電腦需要\ Node\.js，安裝的人不需要', 1),
    ('installer/build.sh', r'\+\(cd\ \.\./frontend\ \&\&\ npm\ ci\ \&\&\ npm\ run\ build\)', 1),
    ('installer/build.sh', r'\+cp\ \-r\ \.\./static/v2\ payload/static/', 1),
    # installer/build.sh：安裝檔附上 LICENSE.md 和 Vue 的 MIT 授權全文
    ('installer/build.sh', r'\+cp \.\./frontend/node_modules/vue/LICENSE payload/static/v2/vue-LICENSE\.txt   # Vue 打包進 static/v2，MIT 要求附上授權全文', 1),
    ('installer/build.sh', r'\+cp \.\./LICENSE\.md payload/   # 附加許可要求分享修改版時保留這份檔案和 Required Notice', 1),
    # installer/build.sh：c08e21f 2.4.2.1: 說明頁輸出改回 static/help.html 並 commit 進 repo（Codex 審查）
    ('installer/build.sh', r'\-cp\ \.\./static/help\.html\ payload/使用說明\.html', 1),
    ('installer/build.sh', r'\+cp\ \.\./static/help\.html\ payload/static/\ \&\&\ cp\ \.\./static/help\.html\ payload/使用說明\.html\ \ \ \#\ 說明頁由\ frontend/src/help\ 在上面的\ npm\ run\ build\ 預先輸出成不需要\ JS\ 的靜態頁', 1),
    # 2.4.3 同步時補登記（2.4.2.1 多輪審查修正留下的，PR #88）
    ('static/overlay.html', r'\+\ \ \ \ ST\.ver\ =\ null;\ \ \ //\ 重開後伺服器的版本從頭算：.*', 1),
    ('static/style.css', r'-button:focus-visible, select:focus-visible, input:focus-visible, textarea:focus-visible, \.btn:focus-within \{', 1),
    ('static/style.css', r'\+button:focus-visible, select:focus-visible, input:focus-visible, textarea:focus-visible, \.btn:focus-within, \.take:focus-visible \{', 1),
    # static/overlay.html：4343b3a 2.4.2.1: 待唱清單共用與排序、直播歌詞樣式存伺服器、YouTube 章節第一首
    ('static/overlay.html', r'\-', 1),
    ('static/overlay.html', r'\-const\ Q\ =\ new\ URLSearchParams\(location\.search\);', 1),
    ('static/overlay.html', r'\-const\ NLINES\ =\ \[1,\ 2,\ 3,\ 5\]\.includes\(\+Q\.get\("lines"\)\)\ \?\ \+Q\.get\("lines"\)\ :\ 2;', 1),
    ('static/overlay.html', r'\-const\ SIZE\ =\ Math\.min\(200,\ Math\.max\(16,\ \+Q\.get\("size"\)\ \|\|\ 56\)\);', 1),
    ('static/overlay.html', r'\+//\ fork：網址帶參數時照網址（舊網址、舊版前端）；不帶參數時照伺服器存的設定（/api/ui\-prefs\ 的\ overlayStyle），改了會自動套用', 1),
    ('static/overlay.html', r'\+const\ SAVED\ =\ !location\.search\.replace\("\?",\ ""\);', 1),
    ('static/overlay.html', r'\-document\.documentElement\.style\.setProperty\("\-\-size",\ SIZE\ \+\ "px"\);', 1),
    ('static/overlay.html', r'\-if\ \(hex\(Q\.get\("color"\)\)\)\ document\.documentElement\.style\.setProperty\("\-\-fill",\ hex\(Q\.get\("color"\)\)\);', 1),
    ('static/overlay.html', r'\-if\ \(hex\(Q\.get\("ink"\)\)\)\ document\.documentElement\.style\.setProperty\("\-\-ink",\ hex\(Q\.get\("ink"\)\)\);', 1),
    ('static/overlay.html', r'\-document\.body\.classList\.add\("pos\-"\ \+\ \(\["top",\ "center",\ "bottom"\]\.includes\(Q\.get\("pos"\)\)\ \?\ Q\.get\("pos"\)\ :\ "bottom"\)\);', 1),
    ('static/overlay.html', r'\-document\.body\.classList\.add\("align\-"\ \+\ \(Q\.get\("align"\)\ ===\ "left"\ \?\ "left"\ :\ "center"\)\);', 1),
    ('static/overlay.html', r'\-if\ \(\["green",\ "black"\]\.includes\(Q\.get\("bg"\)\)\)\ document\.body\.classList\.add\("bg\-"\ \+\ Q\.get\("bg"\)\);', 1),
    ('static/overlay.html', r'\-if\ \(\["sans",\ "huninn"\]\.includes\(Q\.get\("font"\)\)\)\ document\.body\.classList\.add\("font\-"\ \+\ Q\.get\("font"\)\);', 1),
    ('static/overlay.html', r'\-const\ INFO\ =\ \["tl",\ "tr",\ "bl",\ "br"\]\.includes\(Q\.get\("info"\)\)\ \?\ Q\.get\("info"\)\ :\ "";', 1),
    ('static/overlay.html', r'\-if\ \(INFO\)\ document\.getElementById\("info"\)\.classList\.add\("info\-"\ \+\ INFO\);', 1),
    ('static/overlay.html', r'\-//\ 依行數排版：1\ 行＝正在唱；2\ 行＝正在唱＋下一句；3\ 行＝上一句＋正在唱＋下一句；5\ 行＝上一句＋正在唱＋後三句', 1),
    ('static/overlay.html', r'\-const\ LAYOUT\ =\ \{\ 1:\ \[0\],\ 2:\ \[0,\ 1\],\ 3:\ \[\-1,\ 0,\ 1\],\ 5:\ \[\-1,\ 0,\ 1,\ 2,\ 3\]\ \}\[NLINES\];', 1),
    ('static/overlay.html', r'\-const\ rows\ =\ LAYOUT\.map\(off\ =>\ \{', 1),
    ('static/overlay.html', r'\-\ \ const\ el\ =\ document\.createElement\("div"\);', 1),
    ('static/overlay.html', r'\-\ \ el\.className\ =\ "ln\ "\ \+\ \(off\ ===\ 0\ \?\ "now"\ :\ off\ <\ 0\ \?\ "side\ prev"\ :\ "side"\);', 1),
    ('static/overlay.html', '\\-\\ \\ if\\ \\(off\\ ===\\ 0\\)\\ el\\.innerHTML\\ =\\ \'<span\\ class="base"></span><span\\ class="fill"\\ aria\\-hidden="true"></span>\';', 1),
    ('static/overlay.html', r'\-\ \ wrap\.appendChild\(el\);', 1),
    ('static/overlay.html', r'\-\ \ return\ \{\ off,\ el,\ text:\ null\ \};', 1),
    ('static/overlay.html', r'\-\}\);', 1),
    ('static/overlay.html', r'\+const\ infoEl\ =\ document\.getElementById\("info"\);', 1),
    ('static/overlay.html', r'\+let\ SIZE\ =\ 56,\ INFO\ =\ "",\ rows\ =\ \[\],\ styleKey\ =\ null;', 1),
    ('static/overlay.html', r'\+function\ applyStyle\(Q\)\ \{', 1),
    ('static/overlay.html', r'\+\ \ const\ NLINES\ =\ \[1,\ 2,\ 3,\ 5\]\.includes\(\+Q\.get\("lines"\)\)\ \?\ \+Q\.get\("lines"\)\ :\ 2;', 1),
    ('static/overlay.html', r'\+\ \ SIZE\ =\ Math\.min\(200,\ Math\.max\(16,\ \+Q\.get\("size"\)\ \|\|\ 56\)\);', 1),
    ('static/overlay.html', r'\+\ \ const\ root\ =\ document\.documentElement\.style;', 1),
    ('static/overlay.html', r'\+\ \ root\.setProperty\("\-\-size",\ SIZE\ \+\ "px"\);', 1),
    ('static/overlay.html', r'\+\ \ hex\(Q\.get\("color"\)\)\ \?\ root\.setProperty\("\-\-fill",\ hex\(Q\.get\("color"\)\)\)\ :\ root\.removeProperty\("\-\-fill"\);', 1),
    ('static/overlay.html', r'\+\ \ hex\(Q\.get\("ink"\)\)\ \?\ root\.setProperty\("\-\-ink",\ hex\(Q\.get\("ink"\)\)\)\ :\ root\.removeProperty\("\-\-ink"\);', 1),
    ('static/overlay.html', r'\+\ \ document\.body\.className\ =\ "";', 1),
    ('static/overlay.html', r'\+\ \ document\.body\.classList\.add\("pos\-"\ \+\ \(\["top",\ "center",\ "bottom"\]\.includes\(Q\.get\("pos"\)\)\ \?\ Q\.get\("pos"\)\ :\ "bottom"\)\);', 1),
    ('static/overlay.html', r'\+\ \ document\.body\.classList\.add\("align\-"\ \+\ \(Q\.get\("align"\)\ ===\ "left"\ \?\ "left"\ :\ "center"\)\);', 1),
    ('static/overlay.html', r'\+\ \ if\ \(\["green",\ "black"\]\.includes\(Q\.get\("bg"\)\)\)\ document\.body\.classList\.add\("bg\-"\ \+\ Q\.get\("bg"\)\);', 1),
    ('static/overlay.html', r'\+\ \ if\ \(\["sans",\ "huninn"\]\.includes\(Q\.get\("font"\)\)\)\ document\.body\.classList\.add\("font\-"\ \+\ Q\.get\("font"\)\);', 1),
    ('static/overlay.html', r'\+\ \ INFO\ =\ \["tl",\ "tr",\ "bl",\ "br"\]\.includes\(Q\.get\("info"\)\)\ \?\ Q\.get\("info"\)\ :\ "";', 1),
    ('static/overlay.html', r'\+\ \ infoEl\.className\ =\ "info"\ \+\ \(INFO\ \?\ "\ info\-"\ \+\ INFO\ :\ ""\);\ \ \ //\ 有沒有顯示（on）下一次輪詢再設', 1),
    ('static/overlay.html', r'\+', 2),
    ('static/overlay.html', r'\+\ \ //\ 依行數排版：1\ 行＝正在唱；2\ 行＝正在唱＋下一句；3\ 行＝上一句＋正在唱＋下一句；5\ 行＝上一句＋正在唱＋後三句', 1),
    ('static/overlay.html', r'\+\ \ const\ LAYOUT\ =\ \{\ 1:\ \[0\],\ 2:\ \[0,\ 1\],\ 3:\ \[\-1,\ 0,\ 1\],\ 5:\ \[\-1,\ 0,\ 1,\ 2,\ 3\]\ \}\[NLINES\];', 1),
    ('static/overlay.html', r'\+\ \ wrap\.textContent\ =\ "";', 1),
    ('static/overlay.html', r'\+\ \ rows\ =\ LAYOUT\.map\(off\ =>\ \{', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ el\ =\ document\.createElement\("div"\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ el\.className\ =\ "ln\ "\ \+\ \(off\ ===\ 0\ \?\ "now"\ :\ off\ <\ 0\ \?\ "side\ prev"\ :\ "side"\);', 1),
    ('static/overlay.html', '\\+\\ \\ \\ \\ if\\ \\(off\\ ===\\ 0\\)\\ el\\.innerHTML\\ =\\ \'<span\\ class="base"></span><span\\ class="fill"\\ aria\\-hidden="true"></span>\';', 1),
    ('static/overlay.html', r'\+\ \ \ \ wrap\.appendChild\(el\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ return\ \{\ off,\ el,\ text:\ null\ \};', 1),
    ('static/overlay.html', r'\+\ \ \}\);', 1),
    ('static/overlay.html', r'\+\}', 3),
    ('static/overlay.html', r'\+applyStyle\(new\ URLSearchParams\(SAVED\ \?\ ""\ :\ location\.search\)\);', 1),
    ('static/overlay.html', r'\+async\ function\ pollStyle\(\)\ \{', 1),
    ('static/overlay.html', r'\+\ \ try\ \{', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ r\ =\ await\ fetch\("/api/ui\-prefs",\ \{\ cache:\ "no\-store",\ signal:\ AbortSignal\.timeout\ \?\ AbortSignal\.timeout\(5000\)\ :\ undefined\ \}\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ if\ \(!r\.ok\)\ throw\ r\.status;\ \ \ //\ 這次讀不到：維持目前的樣式', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ s\ =\ \(await\ r\.json\(\)\)\.overlayStyle\ \|\|\ \{\},\ k\ =\ JSON\.stringify\(s\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ if\ \(k\ !==\ styleKey\)\ \{\ styleKey\ =\ k;\ applyStyle\(new\ URLSearchParams\(s\)\);\ \}', 1),
    ('static/overlay.html', r'\+\ \ \}\ catch\ \{\}\ \ \ //\ 練唱台關掉了：維持目前的樣式，下一輪再讀', 1),
    ('static/overlay.html', r'\+\ \ setTimeout\(pollStyle,\ 2000\);', 1),
    ('static/overlay.html', r'\+if\ \(SAVED\)\ pollStyle\(\);', 1),
    # static/style.css：9f89e28 2.4.2.1: 編輯資訊可改分類、按 Enter 存；新增分類失焦取消；匯入框有歌後縮小；逐字微調速度和主畫面一致；分享視窗記住選項（C 27–31）
    ('static/style.css', r'\+\.drop\.compact\ \{\ padding:\ 6px\ 12px;\ margin\-bottom:\ 10px;\ font\-size:\ 13px;\ \}\ \ \ /\*\ C29（新前端）：已經有歌時縮成一行，拖放照常\ \*/', 1),
    # static/style.css：e0bc7f2 2.4.2.1: 確認一律改按鈕文字、歌曲庫多選
    ('static/style.css', r'\+\.song\ \.pick\ \{\ width:\ 18px;\ height:\ 18px;\ margin:\ 0;\ \}', 1),
    ('static/style.css', r'\+\.pick\-bar\ \{\ padding:\ 8px\ 10px;\ margin:\ 8px\ 0\ 0;\ border:\ 1px\ solid\ var\(\-\-line\);\ border\-radius:\ 10px;\ background:\ var\(\-\-panel\);\ \}', 1),
    # static/style.css：c57d732 2.4.2.1: 說明頁重新編排、聲音模式改名導唱、歌曲列操作收進「⋯」
    ('static/style.css', r'\+\.pop\.menu\.todo\-pop\ \{\ min\-width:\ 300px;\ max\-width:\ 360px;\ font\-size:\ 13px;\ color:\ var\(\-\-ink\);\ \}', 1),
    ('static/style.css', r'\+\.todo\-pop\ button\ \{\ display:\ block;\ \}', 1),
    ('static/style.css', r'\+\.todo\-pop\ small\ \{\ display:\ block;\ margin\-top:\ 2px;\ font\-size:\ 12px;\ color:\ var\(\-\-muted\);\ white\-space:\ normal;\ \}', 1),
    ('static/style.css', r'\+\.todo\-note\ \{\ padding:\ 6px\ 10px;\ \}', 1),
    # static/style.css：a3c69c8 2.4.2.1: 對話框改原生 <dialog>、選單改 popover（modern-web-guidance）
    ('static/style.css', r'\+/\*\ fork：新前端的選單是原生\ popover（頂層，點外面、Esc\ 由瀏覽器關閉），用\ anchor\ positioning\ 貼著按鈕，', 1),
    ('static/style.css', r'\+\ \ \ 放不下就翻到另一邊；舊前端的\ \.pop\ 沒有\ popover\ 屬性，不受影響\ \*/', 1),
    ('static/style.css', r'\+\.pop\[popover\]\ \{\ color:\ var\(\-\-ink\);\ \}', 1),
    ('static/style.css', r'\+\.pop\[popover\]:not\(:popover\-open\)\ \{\ display:\ none;\ \}\ \ \ /\*\ \.pop\ 設了\ display:\ grid，關著時要蓋回去\ \*/', 1),
    ('static/style.css', r'\+@supports\ \(position\-area:\ block\-end\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.pop\[popover\]\ \{\ position:\ fixed;\ inset:\ auto;\ margin:\ 6px\ 0;\ position\-area:\ block\-start\ span\-inline\-start;', 1),
    ('static/style.css', r'\+\ \ \ \ position\-try\-fallbacks:\ flip\-block,\ flip\-inline,\ flip\-block\ flip\-inline;\ \}', 1),
    ('static/style.css', r'\+\ \ \.pop\.down\[popover\]\ \{\ position\-area:\ block\-end\ span\-inline\-end;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\ \.acts\ \.pop\[popover\]\ \{\ position\-area:\ block\-end\ span\-inline\-start;\ \}\ \ \ /\*\ 歌曲列右邊的「⋯」往下、對齊按鈕右緣\ \*/', 1),
    ('static/style.css', r'\+\}', 7),   # 2.4.2.1 審查修正：prefers-reduced-motion 改成多行區塊，多一個 }；大量資料排版的兩個 @media
    ('static/style.css', r'\+@supports\ not\ \(position\-area:\ block\-end\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.pop\[popover\]\ \{\ position:\ fixed;\ inset:\ auto;\ margin:\ 0;\ \}\ \ \ /\*\ lib/pops\.ts\ 的\ place\(\)\ 照按鈕位置設\ left、top\ \*/', 1),
    ('static/style.css', r'\+dialog\.sheet\ \{\ color:\ var\(\-\-ink\);\ margin:\ auto;\ max\-width:\ calc\(100%\ \-\ 32px\);\ \}', 1),
    ('static/style.css', r'\+dialog\.sheet:not\(\[open\]\)\ \{\ display:\ none;\ \}\ \ \ /\*\ \.sheet\ 和\ \.set\-sheet\ 設了\ display，關著時要蓋回去\ \*/', 1),
    ('static/style.css', r'\+dialog\.sheet::backdrop\ \{\ background:\ rgba\(0,0,0,\.4\);\ overflow:\ hidden;\ overscroll\-behavior:\ contain;\ \}', 1),
    ('static/style.css', r'\+dialog:modal\ \{\ overscroll\-behavior:\ contain;\ \}\ \ \ /\*\ 在對話框裡捲到底不帶動後面的頁面\ \*/', 1),
    ('static/style.css', r'\+\.sr\-only\ \{\ position:\ absolute;\ width:\ 1px;\ height:\ 1px;\ overflow:\ hidden;\ clip\-path:\ inset\(50%\);\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.toast\[popover\]\ \{\ inset:\ calc\(var\(\-\-bar\-h,\ 56px\)\ \+\ 8px\)\ auto\ auto\ 50%;\ margin:\ 0;\ border:\ 0;\ overflow:\ visible;\ pointer\-events:\ none;\ \}\ \ \ /\*\ fork：新前端的\ toast\ 是\ popover（頂層，蓋過對話框）；放在導覽列下面，下方常用的按鈕（微調列、直播列）不會被蓋住；上面沒有按鈕，點擊穿過去\ \*/', 1),
    # static/style.css：24a41c8 2.4.2.1: 練唱畫面下方寬螢幕改兩欄、歌詞搜尋的 ▲▼ 不拆行
    ('static/style.css', r'\+/\*\ C26（新前端）：寬螢幕兩欄，左欄混音＋演唱上下疊，右欄歌詞；1fr\ 那一列吃掉歌詞比較長多出來的高度，左欄不會被拉開\ \*/', 1),
    ('static/style.css', r'\+@media\ \(min\-width:\ 900px\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.panels\.two\-col\ \{\ grid\-template\-columns:\ minmax\(300px,\ 2fr\)\ minmax\(360px,\ 3fr\);\ grid\-template\-rows:\ auto\ 1fr;\ \}', 1),
    ('static/style.css', r'\+\ \ \.panels\.two\-col\ >\ \.lyr\-panel\ \{\ grid\-column:\ 2;\ grid\-row:\ 1\ /\ span\ 2;\ \}', 1),
    ('static/style.css', r'\+\.lrc\-tools\ \.find\ \{\ display:\ flex;\ gap:\ 6px;\ align\-items:\ center;\ flex:\ 0\ 1\ auto;\ min\-width:\ 0;\ \}\ \ \ /\*\ C26：搜尋框和\ ▲▼\ 不拆行\ \*/', 1),
    # static/style.css：0001f35 前端：對話框改用原生 dialog（Esc 關閉、背景不能操作、快捷鍵不穿透）、輸入法選字時 Enter／Esc 不再誤送出、toast 蓋在對話框上
    ('static/style.css', r'\-\.modal\ \{\ position:\ fixed;\ inset:\ 0;\ background:\ rgba\(0,0,0,\.4\);\ display:\ grid;\ place\-items:\ center;\ z\-index:\ 20;\ padding:\ 16px;\ \}', 1),
    # static/style.css：c802b94 舊前端廢棄計畫第 5 階段：刪掉舊前端專用的 .modal 規則，改正結論
    ('static/style.css', r'\+/\*\ fork：對話框是原生\ <dialog\ class="sheet">（showModal）；舊前端的\ \.modal\ 外框已隨舊前端刪除\ \*/', 1),
    # static/style.css：4bbb222 2.4.2.1: 編輯資訊的欄位間距補回來、儲存不會連送兩次；新增分類切到別的程式不會被取消；恢復建議音量被打斷時偏移不會先被清掉（sub agent 審查第 1 輪）
    ('static/style.css', r'\+dialog\.sheet\ >\ form\ \{\ display:\ grid;\ gap:\ 12px;\ \}\ \ \ /\*\ C27（新前端）：編輯資訊包成\ form，欄位間距照\ \.sheet\ \*/', 1),
    # static/style.css：40dcbd5 2.4.2.1: 歌曲列選單的第二輪審查修正（Codex、modern-web-guidance）
    ('static/style.css', r'\+\ \ \.pop\.menu\.todo\-pop\ \{\ min\-width:\ 0;\ width:\ min\(360px,\ 100%\);\ \}', 1),
    # static/style.css：4343b3a 2.4.2.1: 待唱清單共用與排序、直播歌詞樣式存伺服器、YouTube 章節第一首
    ('static/style.css', r'\+\.lq\-acts\ \{\ display:\ flex;\ gap:\ 2px;\ \}', 1),
    # static/style.css：98999d4 2.4.2.1: 歌詞逐字微調視窗窄螢幕時標題列整顆換行
    ('static/style.css', r'\-\.ft\-head\ \{\ display:\ flex;\ align\-items:\ center;\ gap:\ 12px;\ padding:\ 10px\ 18px;\ border\-bottom:\ 1px\ solid\ var\(\-\-line\);\ background:\ var\(\-\-panel\);\ \}', 1),
    ('static/style.css', r'\+\.ft\-head\ \{\ display:\ flex;\ align\-items:\ center;\ flex\-wrap:\ wrap;\ gap:\ 6px\ 12px;\ padding:\ 10px\ 18px;\ border\-bottom:\ 1px\ solid\ var\(\-\-line\);\ background:\ var\(\-\-panel\);\ \}', 1),
    ('static/style.css', r'\+\.ft\-head\ >\ \*\ \{\ white\-space:\ nowrap;\ \}\ \ \ /\*\ 窄螢幕時整顆換行，不要把按鈕字擠成一字一行\ \*/', 1),
    # static/style.css：d04929c 2.4.2.1: 微調視窗寬螢幕長歌名先縮成省略號
    ('static/style.css', r'\+\#ft\-song\ \{\ flex:\ 1\ 1\ 8em;\ min\-width:\ 0;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ \}\ \ \ /\*\ 寬螢幕：歌名先縮成省略號，按鈕留在同一列\ \*/', 1),
    # static/style.css：6342ae1 2.4.2.1: 重新分離名稱統一、快捷鍵一覽、匯出音訊維持隱藏
    ('static/style.css', r'\+\.keys\-tbl\ \{\ border\-collapse:\ collapse;\ justify\-self:\ start;\ \}', 1),
    ('static/style.css', r'\+\.keys\-tbl\ td\ \{\ padding:\ 4px\ 12px\ 4px\ 0;\ vertical\-align:\ top;\ \}', 1),
    ('static/style.css', r'\+\.keys\-tbl\ td:first\-child\ \{\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.keys\-tbl\ kbd\ \{\ font:\ inherit;\ border:\ 1px\ solid\ var\(\-\-line\);\ border\-radius:\ 4px;\ padding:\ 0\ 5px;\ \}', 1),
    # static/timing.html：按鈕改名後的空白說明
    ('static/timing.html', r'\-if\ \(!owner\)\ \$\("\#list"\)\.innerHTML\ =\ `<div\ class="empty">請從練唱畫面的「逐句調整開始時間」按「開新視窗逐句調整」開啟這個視窗。</div>`;', 1),
    ('static/timing.html', r'\+if\ \(!owner\)\ \$\("\#list"\)\.innerHTML\ =\ `<div\ class="empty">請從練唱畫面歌詞面板的「對時間」按「逐句調整視窗」開啟這個視窗。</div>`;', 1),
    # static/timing.html：0001f35 前端：對話框改用原生 dialog（Esc 關閉、背景不能操作、快捷鍵不穿透）、輸入法選字時 Enter／Esc 不再誤送出、toast 蓋在對話框上
    ('static/timing.html', r'\-\ \ box\.innerHTML\ =\ "";', 1),
    ('static/timing.html', r'\+\ \ box\.replaceChildren\(\);', 1),
    # static/timing.html：cd3f500 舊前端廢棄計畫第 3 階段（e2e 這批）：鍵盤、焦點、對話框改用 e2e 測新前端；修正滑鼠點過的按鈕按 Space 不播放（F3）
    ('static/timing.html', r'\+//\ fork（F3）：鍵盤移到按鈕上，Space\ 是按那個按鈕；滑鼠點過的照舊播放／暫停。不能看\ :focus\-visible：Chromium\ 在按鍵的當下', 1),
    ('static/timing.html', r'\+//\ 就讓滑鼠點過的按鈕也變成\ :focus\-visible。改成記下滑鼠最後按的按鈕（和\ frontend/src/lib/dialogs\.ts\ 的\ spaceForButton\ 一樣，說明見那裡）', 1),
    ('static/timing.html', r'\+const\ BTN\ =\ ":is\(button,\ summary,\ \[role=button\]\)";', 1),
    ('static/timing.html', r'\+let\ pointing\ =\ false,\ pointerFocus\ =\ null;', 1),
    ('static/timing.html', r'\+document\.addEventListener\("pointerdown",\ e\ =>\ \{\ pointing\ =\ true;\ pointerFocus\ =\ e\.target\.closest\?\.\(BTN\)\ \?\?\ null;\ \},\ true\);', 1),
    ('static/timing.html', r'\+for\ \(const\ t\ of\ \["pointerup",\ "pointercancel"\]\)\ document\.addEventListener\(t,\ \(\)\ =>\ \{\ setTimeout\(\(\)\ =>\ \{\ pointing\ =\ false;\ \}\);\ \},\ true\);', 1),
    ('static/timing.html', r'\+document\.addEventListener\("keydown",\ \(\)\ =>\ \{\ pointing\ =\ false;\ \},\ true\);', 1),
    ('static/timing.html', r'\+document\.addEventListener\("focusin",\ e\ =>\ \{\ pointerFocus\ =\ pointing\ \?\ e\.target\ :\ null;\ \},\ true\);', 1),
    ('static/timing.html', r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.matches\?\.\(BTN\)\ \&\&\ e\.target\ !==\ pointerFocus\)\ return;', 1),
    # static/style.css：2.4.2.1 實測，捲軸樣式、逐字微調視窗開著時頁面不捲動
    ('static/style.css', r'\+/\*\ fork（2\.4\.2\.1\ 實測）：捲軸改成跟主題一致的淡色；頁面以外（歌詞框、清單）用細的\ \*/', 1),
    ('static/style.css', r'\+:root\ \{\ scrollbar\-color:\ color\-mix\(in\ srgb,\ var\(\-\-muted\)\ 45%,\ transparent\)\ transparent;\ \}', 1),
    ('static/style.css', r'\+body\ \*\ \{\ scrollbar\-width:\ thin;\ \}', 1),
    ('static/style.css', r'\+html\.ft\-open\ \{\ overflow:\ hidden;\ \}\ \ \ /\*\ fork（2\.4\.2\.1\ 實測）：逐字微調視窗蓋滿畫面，底下不捲動、不顯示捲軸\ \*/', 1),
    # static/style.css：2.4.2.1 實測，「我的演唱」被很長的麥克風名稱撐開、蓋住歌詞面板（.panel 的欄改成 minmax(0, 1fr)）
    ('static/style.css', r'\+/\*\ fork（2\.4\.2\.1\ 實測）：唯一的一欄不跟著最寬的內容撐開（麥克風名稱很長時\ <select>\ 會把「我的演唱」撐到蓋住歌詞面板）\ \*/', 1),
    ('static/style.css', r'\+\.panel\ \{\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ \}', 1),
    # 2.4.2.1 審查修正（claude/review-fix-2421）：桌機 UI 12 項——淺色對比度、標題列折行、直播版面改 flex、工作卡片折行、
    # 最需要練的句子省略號、快捷鍵 subgrid、prefers-reduced-motion 的 jfade 與捲動、OBS 歌詞只截歌名。整行比對，同一行再改也會報漏移
    ('static/overlay.html', r'\-\ \ \ \ font:\ 700\ calc\(var\(\-\-size\)\ \*\ \.36\)/1\.2\ var\(\-\-font\);\ color:\ \#fff;\ background:\ rgba\(0,\ 0,\ 0,\ \.55\);\ white\-space:\ nowrap;\ max\-width:\ 46vw;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ \}', 1),
    ('static/overlay.html', r'\+\ \ \ \ font:\ 700\ calc\(var\(\-\-size\)\ \*\ \.36\)/1\.2\ var\(\-\-font\);\ color:\ \#fff;\ background:\ rgba\(0,\ 0,\ 0,\ \.55\);\ white\-space:\ nowrap;\ max\-width:\ 46vw;\ overflow:\ hidden;\ \}', 1),
    ('static/overlay.html', r'\-\ \ \.info\ \.k\ \{\ color:\ var\(\-\-fill\);\ font\-size:\ \.85em;\ \}', 1),
    ('static/overlay.html', r'\-\ \ \.info\ \.mark\ \{\ color:\ var\(\-\-fill\);\ \}', 1),
    ('static/overlay.html', r'\+\ \ /\*\ 省略號要掛在文字自己身上（掛在\ flex\ 容器上沒作用）；符號和\ KEY\ 不縮，只截歌名\ \*/', 1),
    ('static/overlay.html', r'\+\ \ \.info\ \.tx\ \{\ min\-width:\ 0;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ \}', 1),
    ('static/overlay.html', r'\+\ \ \.info\ \.k\ \{\ color:\ var\(\-\-fill\);\ font\-size:\ \.85em;\ flex:\ none;\ \}', 1),
    ('static/overlay.html', r'\+\ \ \.info\ \.mark\ \{\ color:\ var\(\-\-fill\);\ flex:\ none;\ \}', 1),
    ('static/style.css', r'\-\ \ \-\-melody:\ \#c06a14;', 1),
    ('static/style.css', r'\+\ \ /\*\ 淺色模式文字對比\ ≥\ 4\.5:1（在\ \-\-bg、\-\-panel\ 上都是；色相不變，只調暗）\ \*/', 1),
    ('static/style.css', r'\+\ \ \-\-melody:\ \#a55b11;', 1),
    ('static/style.css', r'\-\ \ \-\-good:\ \#2c8f5c;', 1),
    ('static/style.css', r'\-\ \ \-\-bad:\ \#cc4237;', 1),
    ('static/style.css', r'\+\ \ \-\-good:\ \#267c50;', 1),
    ('static/style.css', r'\+\ \ \-\-bad:\ \#c53d32;', 1),
    ('static/style.css', r'\-\.bar\ \{', 1),
    ('static/style.css', r'\-\ \ position:\ sticky;\ top:\ 0;\ z\-index:\ 5;\ display:\ flex;\ align\-items:\ center;\ gap:\ 10px;', 1),
    ('static/style.css', r'\+header\.bar\ \{\ \ \ /\*\ 頂部導覽列；只認\ header，麥克風音量條（\.meter\ \.bar）不會套到\ \*/', 1),
    ('static/style.css', r'\+\ \ position:\ sticky;\ top:\ 0;\ z\-index:\ 5;\ display:\ flex;\ flex\-wrap:\ wrap;\ align\-items:\ center;\ gap:\ 10px;\ \ \ /\*\ 窄視窗折成兩行，標題不被拆開\ \*/', 1),
    ('static/style.css', r'\-\.logo\ \{\ font\-family:\ var\(\-\-lyric\);\ font\-size:\ 22px;\ letter\-spacing:\ \.12em;\ \}', 1),
    ('static/style.css', r'\+\.logo\ \{\ font\-family:\ var\(\-\-lyric\);\ font\-size:\ 22px;\ letter\-spacing:\ \.12em;\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.job\ \.lbl,\ \.job\ \.err\ \{\ min\-width:\ 0;\ overflow\-wrap:\ anywhere;\ \}\ \ \ /\*\ 很長的歌名、路徑、錯誤訊息換行，不撐破卡片\ \*/', 1),
    ('static/style.css', r'\-\.detail\ \.line\ \{\ display:\ grid;\ grid\-template\-columns:\ minmax\(0,\ 1fr\)\ auto;\ gap:\ 8px;\ align\-items:\ center;\ \}', 1),
    ('static/style.css', r'\+\.detail\ \.line\ \{\ display:\ grid;\ grid\-template\-columns:\ minmax\(0,\ 1fr\)\ auto\ auto;\ gap:\ 8px;\ align\-items:\ center;\ \}\ \ \ /\*\ 句子、循環、命中率\ \*/', 1),
    ('static/style.css', r'\+/\*\ 句子太長時截斷（按鈕預設\ nowrap；inline\-flex\ 上的\ ellipsis\ 沒作用，改成\ block）\ \*/', 1),
    ('static/style.css', r'\+\.detail\ \.line\ >\ button:first\-child\ \{\ display:\ block;\ min\-width:\ 0;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ text\-align:\ left;\ \}', 1),
    ('static/style.css', r'\-\ \ \.bar\ \{\ padding:\ 8px\ 12px;\ flex\-wrap:\ wrap;\ \}', 1),
    ('static/style.css', r'\+\ \ header\.bar\ \{\ padding:\ 8px\ 12px;\ \}', 1),
    ('static/style.css', r'\+@media\ \(prefers\-reduced\-motion:\ reduce\)\ \{', 1),
    ('static/style.css', r'\+\ \ \*\ \{\ transition:\ none\ !important;\ \}', 1),
    ('static/style.css', r'\+\ \ /\*\ 判定字不跳動、不位移，只停留後淡出（jpop\ 最後一格是透明：直接縮成\ \.01ms\ 會整個看不到判定）；倒數不脈動\ \*/', 1),
    ('static/style.css', r'\+\ \ \.judge\ \.j\ \{\ animation:\ jfade\ 1\.1s\ linear\ forwards\ !important;\ \}', 1),
    ('static/style.css', r'\+\ \ \.lyr\-count\.pulse\ \{\ animation:\ none\ !important;\ \}', 1),
    ('static/style.css', r'\-@media\ \(prefers\-reduced\-motion:\ reduce\)\ \{\ \*\ \{\ transition:\ none\ !important;\ \}\ \}', 1),
    ('static/style.css', r'\+@keyframes\ jfade\ \{\ 0%,\ 75%\ \{\ opacity:\ 1;\ \}\ 100%\ \{\ opacity:\ 0;\ \}\ \}', 1),
    ('static/style.css', r'\+/\*\ \#app\ 排成上下兩塊：標題列折成兩行時，下面自動變矮（原本寫死\ 100vh\ \-\ 56px，折行時底部會被切掉）\ \*/', 1),
    ('static/style.css', r'\+body\.live\ \#app\ \{\ display:\ flex;\ flex\-direction:\ column;\ height:\ 100vh;\ \}', 1),
    ('static/style.css', r'\-\ \ height:\ calc\(100vh\ \-\ 56px\);\ box\-sizing:\ border\-box;\ \}', 1),
    ('static/style.css', r'\+\ \ flex:\ 1;\ min\-height:\ 0;\ width:\ 100%;\ box\-sizing:\ border\-box;\ \}', 1),
    ('static/style.css', r'\-body\.live\ \.stage\ \.lyr\ \{\ flex:\ 1;\ border\-top:\ 0;\ display:\ flex;\ flex\-direction:\ column;\ justify\-content:\ center;\ gap:\ \.35em;\ padding:\ 24px\ 72px;\ \}', 1),
    ('static/style.css', r'\+body\.live\ \.stage\ \.lyr\ \{\ flex:\ 1;\ min\-height:\ 0;\ overflow:\ hidden;\ border\-top:\ 0;\ display:\ flex;\ flex\-direction:\ column;\ justify\-content:\ center;\ gap:\ \.35em;\ padding:\ 24px\ 72px;\ \}', 1),
    ('static/style.css', r'\+@media\ \(max\-height:\ 700px\)\ \{\ body\.live\ \.stage\ \.lyr\ \{\ padding:\ 8px\ 72px;\ \}\ \}\ \ \ /\*\ 矮視窗：只縮上下留白；左右照舊，避開右上角的\ A−／A＋\ \*/', 1),
    ('static/style.css', r'\-@media\ \(max\-width:\ 760px\)\ \{\ body\.live\ main\ \{\ grid\-template\-columns:\ 1fr;\ height:\ auto;\ \}\ body\.live\ \#songs\ \{\ max\-height:\ 30vh;\ \}\ \}', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 760px\)\ \{\ body\.live\ \#app\ \{\ height:\ auto;\ \}\ body\.live\ main\ \{\ grid\-template\-columns:\ 1fr;\ height:\ auto;\ \}\ body\.live\ \#songs\ \{\ max\-height:\ 30vh;\ \}\ \}', 1),
    ('static/style.css', r'\-\.hk\-list\ \{\ display:\ grid;\ gap:\ 4px;\ \}', 1),
    ('static/style.css', r'\-\.hk\-row\ \{\ display:\ grid;\ grid\-template\-columns:\ minmax\(8em,\ 1fr\)\ minmax\(10em,\ auto\)\ auto\ auto\ minmax\(0,\ auto\);\ gap:\ 6px;\ align\-items:\ center;\ \}', 1),
    ('static/style.css', r'\+/\*\ 每列用\ subgrid\ 共用\ \.hk\-list\ 的欄：各列欄寬一致；「被其他程式佔用」放到下一行，不會把那一列往左推\ \*/', 1),
    ('static/style.css', r'\+\.hk\-list\ \{\ display:\ grid;\ gap:\ 4px\ 6px;\ grid\-template\-columns:\ minmax\(8em,\ 1fr\)\ minmax\(12em,\ auto\)\ auto\ auto;\ \}', 1),
    ('static/style.css', r'\+\.hk\-row\ \{\ display:\ grid;\ grid\-column:\ 1\ /\ \-1;\ grid\-template\-columns:\ subgrid;\ row\-gap:\ 2px;\ align\-items:\ center;\ \}', 1),
    ('static/style.css', r'\+\.hk\-row\ \.hk\-st\ \{\ grid\-column:\ 2\ /\ \-1;\ \}', 1),
    ('static/style.css', r'\+\.hk\-row\ \.hk\-st:empty\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\-@media\ \(max\-width:\ 640px\)\ \{\ \.hk\-row\ \{\ grid\-template\-columns:\ 1fr\ auto\ auto;\ \}\ \.hk\-row\ \.lb\ \{\ grid\-column:\ 1\ /\ \-1;\ \}\ \}', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 640px\)\ \{\ \.hk\-list\ \{\ grid\-template\-columns:\ 1fr\ auto\ auto;\ \}\ \.hk\-row\ \.lb,\ \.hk\-row\ \.hk\-st\ \{\ grid\-column:\ 1\ /\ \-1;\ \}\ \}', 1),
    ('static/timing.html', r'\-\ \ \ \ if\ \(el\ \&\&\ \$\("\#follow"\)\.checked\ \&\&\ Date\.now\(\)\ \-\ ST\.userScroll\ >\ 4000\)\ el\.scrollIntoView\(\{\ block:\ "center",\ behavior:\ "smooth"\ \}\);', 1),
    ('static/timing.html', r'\+\ \ \ \ if\ \(el\ \&\&\ \$\("\#follow"\)\.checked\ \&\&\ Date\.now\(\)\ \-\ ST\.userScroll\ >\ 4000\)\ el\.scrollIntoView\(\{\ block:\ "center",\ behavior:\ matchMedia\("\(prefers\-reduced\-motion:\ reduce\)"\)\.matches\ \?\ "auto"\ :\ "smooth"\ \}\);', 1),
    # static/style.css：2.4.4.1 介面檢視：多選列固定、直播通知移到上面、矮視窗縮旋律區、開啟狀態改主題色、長歌名省略
    ('static/style.css', r'\-\.on\ \{\ background:\ var\(\-\-ink\);\ color:\ var\(\-\-bg\);\ border\-color:\ var\(\-\-ink\);\ \}', 1),
    ('static/style.css', r'\+\.on,\ \.ghost\.on:hover\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink\);\ border\-color:\ var\(\-\-accent\);\ \}', 1),
    ('static/style.css', r'\-\.roll\-wrap\ \{\ position:\ relative;\ height:\ clamp\(260px,\ 44vh,\ 460px\);\ \}', 1),
    ('static/style.css', r'\+\.roll\-wrap\ \{\ position:\ relative;\ \-\-lh:\ 90px;\ height:\ clamp\(140px,\ min\(44vh,\ 100vh\ \-\ 315px\ \-\ max\(90px,\ var\(\-\-lh\)\ \*\ var\(\-\-ls,\ 1\)\)\),\ 460px\);\ \}\ \ \ /\*\ fork：矮視窗先縮旋律區，「調整歌詞」那一列才看得到；\-\-lh\ 是三行歌詞的高度，跟著\ A−／A＋\ 放大\ \*/', 1),
    ('static/style.css', r'\+\.stage:has\(\.lyr\.furi\)\ \.roll\-wrap\ \{\ \-\-lh:\ 125px;\ \}\ \ \ /\*\ 標音的行高比較大\ \*/', 1),
    ('static/style.css', r'\-\.pop\.menu\ button\.on\ \{\ background:\ var\(\-\-shade\);\ color:\ var\(\-\-ink\);\ font\-weight:\ 600;\ \}', 1),
    ('static/style.css', r'\+\.pop\.menu\ button\.on\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink\);\ font\-weight:\ 600;\ \}', 1),
    ('static/style.css', r'\-\.cat\.cur\ \.n\ \{\ color:\ inherit;\ opacity:\ \.7;\ \}', 1),
    ('static/style.css', r'\+\.cat\.cur\ \.n\ \{\ color:\ inherit;\ \}', 1),
    ('static/style.css', r'\+/\*\ fork：介面檢視。\-\-bar\-h\ 是頂部導覽列目前的高度（App\.vue\ 量，窄視窗會折成兩行）\ \*/', 1),
    ('static/style.css', r'\-\.cat\.cur\ \{\ background:\ var\(\-\-ink\);\ color:\ var\(\-\-bg\);\ border\-color:\ var\(\-\-ink\);\ \}', 1),
    ('static/style.css', r'\+\.cat\.cur\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink\);\ border\-color:\ var\(\-\-accent\);\ \}', 1),
    ('static/style.css', r'\+\.pick\-bar\ \{\ position:\ sticky;\ top:\ calc\(var\(\-\-bar\-h,\ 56px\)\ \+\ 6px\);\ z\-index:\ 4;\ box\-shadow:\ 0\ \-8px\ 0\ var\(\-\-bg\);\ \}\ \ \ /\*\ 多選：往下捲也按得到；陰影蓋住和導覽列之間的縫\ \*/', 1),
    ('static/style.css', r'\+html:has\(\.pick\-bar\)\ \{\ scroll\-padding\-top:\ calc\(var\(\-\-bar\-h,\ 56px\)\ \+\ 140px\);\ \}\ \ \ /\*\ 鍵盤移到的歌不被多選列蓋住（窄視窗會折成三行）\ \*/', 1),
    ('static/style.css', r'\+\.lib\-right\ \{\ flex\-wrap:\ wrap;\ \}', 1),
    ('static/style.css', r'\+\.p\-head\ h1\ \{\ min\-width:\ 0;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ white\-space:\ nowrap;\ \}\ \ \ /\*\ 長歌名不佔第二行，全名在\ title\ \*/', 1),
    ('static/style.css', r'\+@media\ \(min\-width:\ 641px\)\ \{\ \.p\-head\ \{\ flex\-wrap:\ nowrap;\ \}\ \#p\-chips\ \{\ flex:\ none;\ \}\ \}', 1),
    ('static/style.css', r'\+/\*\ fork：各尺寸檢查\ \*/', 1),
    ('static/style.css', r'\+body:not\(\.live\)\ \#lib\-q\ \{\ flex:\ 1\ 1\ 160px;\ \}\ \ \ /\*\ 搜尋框和旁邊的選單排同一行，不自己掉到第二行；窄視窗換行時佔滿一行\ \*/', 1),
    ('static/style.css', r'\+body\.live\ \.cats\ \{\ flex:\ none;\ \}\ \ \ /\*\ 直的排列時\ flex\-basis\ 會變成高度，把分類按鈕拉高\ \*/', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 760px\)\ \{\ body\.live\ main\ \{\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ \}\ \}\ \ \ /\*\ 長歌名不把頁面撐寬\ \*/', 1),
    ('static/style.css', r'\+/\*\ 內容比視窗高的對話框：最後一列（關閉）固定在下緣，不用捲到底才按得到\ \*/', 1),
    ('static/style.css', r'\+dialog\.sheet:not\(\.set\-sheet\)\ \{\ scroll\-padding\-bottom:\ 64px;\ \}', 1),
    ('static/style.css', r'\+dialog\.sheet:not\(\.set\-sheet\)\ >\ \.row:last\-child,\ dialog\.sheet\ >\ form\ >\ \.row:last\-child\ \{\ position:\ sticky;\ bottom:\ \-18px;\ z\-index:\ 1;\ margin\-bottom:\ \-18px;\ padding:\ 8px\ 0\ 18px;\ background:\ var\(\-\-panel\);\ \}', 1),
    # static/style.css：2.4.4.1 歌詞工具重新分組：歌詞面板改成分頁
    ('static/style.css', r'\+/\*\ fork：歌詞面板的分頁（換歌詞、對時間、文字／匯出）。選取的除了顏色還有底線\ \*/', 1),
    ('static/style.css', r'\+\.lyr\-tabs\ \{\ display:\ flex;\ overflow\-x:\ auto;\ border\-bottom:\ 1px\ solid\ var\(\-\-line\);\ \}', 1),
    ('static/style.css', r'\+\.lyr\-tabs\ button\ \{\ position:\ relative;\ flex:\ none;\ padding:\ 8px\ 14px;\ border:\ 0;\ border\-radius:\ 6px\ 6px\ 0\ 0;\ background:\ none;\ color:\ var\(\-\-muted\);\ \}', 1),
    ('static/style.css', r'\+\.lyr\-tabs\ button:focus\-visible\ \{\ outline\-offset:\ \-2px;\ \}', 1),
    ('static/style.css', r'\+\.lyr\-tabs\ \[aria\-selected="true"\]\ \{\ color:\ var\(\-\-accent\);\ \}', 1),
    ('static/style.css', r'\+\.lyr\-tabs\ \[aria\-selected="true"\]::after\ \{\ content:\ "";\ position:\ absolute;\ inset:\ auto\ 0\ 0;\ border\-bottom:\ 3px\ solid\ var\(\-\-accent\);\ \}', 1),
    ('static/style.css', r'\+\.lyr\-pane,\ \#lsd\-body\ \{\ display:\ grid;\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ gap:\ 16px;\ \}', 1),
    ('static/style.css', r'\+\.lyr\-sec\ \{\ display:\ grid;\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ gap:\ 8px;\ margin:\ 0;\ \}', 1),
    ('static/style.css', r'\+\.lyr\-sec\ h3\ \{\ margin:\ 0;\ font\-size:\ 14px;\ \}', 1),
    # 2.4.4.1 直播歌詞修正（claude/fix-overlay-lyrics）：上色照每個字的實際寬度、改來源尺寸和字型晚到時重算
    ('static/overlay.html', r'\+//\ fork：每個字的左緣佔整行寬度的比例（最後補\ 1），上色照字的實際寬度走：中英混排、注音的字不一樣寬。', 1),
    ('static/overlay.html', r'\+//\ 找不到字時回\ null，改用平均寬度。和\ frontend/src/practice/engine\.ts\ 的\ unitEdges\ 同一套，要一起改', 1),
    ('static/overlay.html', r'\+function\ unitEdges\(base,\ units\)\ \{', 1),
    ('static/overlay.html', r'\+\ \ const\ W\ =\ base\.getBoundingClientRect\(\);', 1),
    ('static/overlay.html', r'\+\ \ if\ \(!units\ \|\|\ !units\.length\ \|\|\ !W\.width\)\ return\ null;', 1),
    ('static/overlay.html', r'\+\ \ const\ nodes\ =\ \[\],\ walk\ =\ document\.createTreeWalker\(base,\ NodeFilter\.SHOW_TEXT\);', 1),
    ('static/overlay.html', r'\+\ \ let\ text\ =\ "",\ at\ =\ 0;', 1),
    ('static/overlay.html', r'\+\ \ while\ \(walk\.nextNode\(\)\)\ if\ \(walk\.currentNode\.parentElement\.tagName\ !==\ "RT"\)\ \{\ nodes\.push\(\[walk\.currentNode,\ text\.length\]\);\ text\ \+=\ walk\.currentNode\.data;\ \}', 1),
    ('static/overlay.html', r'\+\ \ const\ range\ =\ document\.createRange\(\),\ out\ =\ \[\];', 1),
    ('static/overlay.html', r'\+\ \ for\ \(const\ u\ of\ units\)\ \{', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ s\ =\ text\.indexOf\(u,\ at\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ if\ \(s\ <\ 0\)\ return\ null;', 1),
    ('static/overlay.html', r'\+\ \ \ \ at\ =\ s\ \+\ u\.length;', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ \[n,\ o\]\ =\ nodes\.find\(\(\[n,\ o\]\)\ =>\ s\ <\ o\ \+\ n\.data\.length\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ const\ ruby\ =\ s\ ===\ o\ \?\ n\.parentElement\.closest\("ruby"\)\ :\ null;\ \ \ //\ 注音比字寬：從注音的左緣開始', 1),
    ('static/overlay.html', r'\+\ \ \ \ range\.setStart\(n,\ s\ \-\ o\);\ range\.setEnd\(n,\ Math\.min\(n\.data\.length,\ at\ \-\ o\)\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ out\.push\(\(\(ruby\ \|\|\ range\)\.getBoundingClientRect\(\)\.left\ \-\ W\.left\)\ /\ W\.width\);', 1),
    ('static/overlay.html', r'\+\ \ \}', 1),
    ('static/overlay.html', r'\+\ \ out\[0\]\ =\ 0;\ out\.push\(1\);', 1),
    ('static/overlay.html', r'\+\ \ return\ out;', 1),
    ('static/overlay.html', r'\+//\ fork：來源尺寸變了、字型晚到：字級和每個字的位置都要重算', 1),
    ('static/overlay.html', r'\+function\ relayout\(\)\ \{\ rows\.forEach\(r\ =>\ \(r\.text\ =\ null\)\);\ \}', 1),
    ('static/overlay.html', r'\+addEventListener\("resize",\ relayout\);', 1),
    ('static/overlay.html', r'\+document\.fonts\.addEventListener\("loadingdone",\ relayout\);', 1),
    ('static/overlay.html', r'\-\ \ \ \ if\ \(r\.text\ !==\ tx\)\ \{', 1),
    ('static/overlay.html', r'\+\ \ \ \ if\ \(r\.text\ !==\ tx\ \|\|\ r\.line\ !==\ l\)\ \{\ \ \ //\ fork：相鄰兩句文字相同，讀音和逐字的切法也可能不同', 1),
    ('static/overlay.html', r'\+\ \ \ \ \ \ if\ \(r\.off\ ===\ 0\)\ r\.edges\ =\ l\ \?\ unitEdges\(r\.el\.querySelector\("\.base"\),\ l\.u\)\ :\ null;', 1),
    ('static/overlay.html', r'\+\ \ \ \ \ \ r\.line\ =\ l;\ r\.text\ =\ tx;\ \ \ //\ fork（F13）：畫好才記；rubyHTML\ 等丟例外時下一幀重畫，不會停在舊的那句直到換句', 1),
    ('static/overlay.html', r'\-\ \ \ \ \ \ \ \ \ \ p\ =\ k\ ===\ 0\ \?\ 0\ :\ Math\.min\(1,\ Math\.max\(0,\ \(k\ \-\ 1\ \+\ Math\.min\(1,\ Math\.max\(0,\ \(t\ \-\ prevT\)\ /\ Math\.max\(0\.05,\ nextT\ \-\ prevT\)\)\)\)\ /\ n\)\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ \ \ \ \ \ \ const\ f\ =\ Math\.min\(1,\ Math\.max\(0,\ \(t\ \-\ prevT\)\ /\ Math\.max\(0\.05,\ nextT\ \-\ prevT\)\)\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ \ \ \ \ \ \ const\ e\ =\ r\.edges\ \&\&\ r\.edges\.length\ ===\ n\ \+\ 1\ \?\ r\.edges\ :\ null,\ at\ =\ i\ =>\ \(e\ \?\ e\[i\]\ :\ i\ /\ n\);', 1),
    ('static/overlay.html', r'\+\ \ \ \ \ \ \ \ \ \ p\ =\ k\ ===\ 0\ \?\ 0\ :\ at\(k\ \-\ 1\)\ \+\ f\ \*\ \(at\(k\)\ \-\ at\(k\ \-\ 1\)\);', 1),
    # 播放鈕看得出播放中（逐字微調、逐句調整視窗）
    ('static/timing.html', r'\-\ \ <button\ id="b\-play"\ class="primary">播放／暫停</button>', 1),
    ('static/timing.html', r'\+\ \ <button\ id="b\-play"\ class="primary">播放</button>', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ \$\("\#b\-play"\)\.textContent\ =\ ST\.playing\ \?\ "暫停"\ :\ "播放";\ \ \ //\ fork：看得出現在按下去會怎樣', 1),
    ('static/style.css', r'\+\#ft\-play\ \{\ min\-width:\ 8\.5em;\ justify\-content:\ center;\ \}\ \ \ /\*\ 播放、暫停字數不同，旁邊的按鈕不跟著移動\ \*/', 1),
    ('static/style.css', r'\+\#ft\-sel\-why\ \{\ flex:\ 1\ 1\ 8em;\ min\-width:\ 0;\ margin\-left:\ 0;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ white\-space:\ nowrap;\ color:\ var\(\-\-melody\);\ \}', 1),
    ('static/style.css', r'\+\.ab\ \{\ display:\ inline\-flex;\ gap:\ 4px;\ min\-width:\ 6\.8em;\ \}\ \ \ /\*\ 「循環\ A–B」「設\ B\ ✕」「取消\ A–B」寬度不同，旁邊的按鈕不跟著移動、不換行\ \*/', 1),
    ('static/style.css', r'\+select:focus\-visible\ \{\ outline\-offset:\ \-2px;\ \}\ \ \ /\*\ 打開的系統選單緊貼框的下緣，焦點框畫在外面會被蓋住下半\ \*/', 1),
    ('static/style.css', r'\+/\*\ 連點按鈕或勾選項時，文字不要被反白\ \*/', 1),
    ('static/style.css', r'\+button,\ label:has\(input\[type=checkbox\],\ input\[type=radio\]\)\ \{\ user\-select:\ none;\ \}', 1),
    ('static/style.css', r'\+\.ab\ >\ :first\-child\ \{\ flex:\ 1;\ justify\-content:\ center;\ \}', 1),
    ('static/style.css', r'\+\.ab\ \.x\ \{\ padding:\ 5px\ 9px;\ \}', 1),
    ('static/style.css', r'\+\.ab\-tune,\ \.ab\-tune\ >\ span,\ \.ab\-slot\ \{\ display:\ inline\-flex;\ align\-items:\ center;\ gap:\ 4px;\ \}', 1),
    ('static/style.css', r'\+\.ab\-tune\ \{\ gap:\ 10px;\ \}', 1),
    ('static/style.css', r'\+\.ab\-tune\ button\ \{\ width:\ 26px;\ padding:\ 5px\ 0;\ justify\-content:\ center;\ \}', 1),
    ('static/style.css', r'\+\.ab\-slot\ \{\ gap:\ 10px;\ min\-width:\ 250px;\ \}\ \ \ /\*\ 換成\ A–B\ 的秒數時一樣寬，時間軸不會移動\ \*/', 1),
    ('static/style.css', r'\+body\.live\ \.transport\ >\ \.ab,\ body\.live\ \.transport\ >\ \.ab\-slot\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+\.lq\-acts\ button\ \{\ width:\ 26px;\ padding:\ 2px\ 0;\ justify\-content:\ center;\ font\-size:\ 13px;\ line\-height:\ 1\.4;\ \}\ \ \ /\*\ 每列四顆一樣寬，上下對齊\ \*/', 1),
    ('static/style.css', r'\+\.pop\[popover\]:not\(\.menu\)\ \{\ gap:\ 8px;\ \}', 1),
    ('static/style.css', r'\+\.pop\[popover\]\ \.pop\-row\ \{\ min\-height:\ 32px;\ \}\ \ \ /\*\ 滑桿那幾列和按鈕列一樣高，行距才會一致\ \*/', 1),
    ('static/style.css', r'\+/\*\ fork：歌曲庫表格。一首歌一個\ tbody；窄視窗放不下四欄，疊成一首一塊\ \*/', 1),
    ('static/style.css', r'\+\.song\-table\ \{\ width:\ 100%;\ border\-collapse:\ collapse;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.song\ \{\ display:\ table\-row\-group;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ thead\ th\ \{\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ thead\ \{\ border\-bottom:\ 1px\ solid\ var\(\-\-line\);\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ th\ \{\ padding:\ 6px;\ font\-size:\ 12px;\ font\-weight:\ 600;\ text\-align:\ left;\ color:\ var\(\-\-muted\);\ overflow\-wrap:\ normal;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.artist\-head\ th,\ \.song\-table\ \.sim\-head\ th\ \{\ padding\-top:\ 16px;\ font\-size:\ 13px;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ td\ \{\ padding:\ 8px\ 6px;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.c\-song\ \{\ width:\ 45%;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.c\-len\ \{\ font\-size:\ 12px;\ color:\ var\(\-\-muted\);\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.c\-acts\ \{\ width:\ 1px;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.acts\ \{\ flex\-wrap:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.acts\ button\ \{\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.song\-table\ \.c\-note\ \{\ padding\-top:\ 0;\ \}', 1),
    ('static/style.css', r'\+\.lib\-pager\ \{\ justify\-content:\ center;\ margin:\ 12px\ 0;\ scroll\-margin\-top:\ calc\(var\(\-\-bar\-h,\ 56px\)\ \+\ 8px\);\ \}', 1),
    ('static/style.css', r'\+@media\ \(min\-width:\ 761px\)\ \{\ \.song\-table\ \.m\ \{\ min\-width:\ 180px;\ \}\ \}', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 760px\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.song\-table,\ \.song\-table\ tbody,\ \.song\-table\ \.song,\ \.song\-table\ th\ \{\ display:\ block;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ thead\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ \.song\ \{\ padding:\ 8px\ 0;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ \.song\ tr\ \{\ display:\ flex;\ flex\-wrap:\ wrap;\ align\-items:\ center;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ td\ \{\ padding:\ 3px\ 4px;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ \.c\-song\ \{\ flex:\ 1\ 1\ calc\(100%\ \-\ 40px\);\ width:\ auto;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ \.c\-acts,\ \.song\-table\ \.c\-note\ \{\ flex:\ 1\ 1\ 100%;\ width:\ auto;\ \}', 1),
    ('static/style.css', r'\+\ \ \.song\-table\ \.acts\ \{\ flex\-wrap:\ wrap;\ justify\-content:\ flex\-start;\ \}', 1),
    ('static/style.css', r'\+\.to\-top\ \{\ position:\ fixed;\ right:\ 16px;\ bottom:\ 16px;\ z\-index:\ 4;\ background:\ var\(\-\-panel\);\ box\-shadow:\ 0\ 4px\ 16px\ rgb\(0\ 0\ 0\ /\ \.25\);\ \}\ \ \ /\*\ fork：捲下去才出現\ \*/', 1),
    ('static/style.css', r'\+body:not\(\.live\)\ main\ \{\ padding\-bottom:\ 64px;\ \}\ \ \ /\*\ 捲到底時「最上面」不蓋住最後一列的按鈕\ \*/', 1),
    # static/style.css：大量資料下的排版（長字串、清單捲動、長歌詞換行、窄螢幕）
    ('static/style.css', r'\+\.ls\-results\ \{\ max\-height:\ 36vh;\ overflow\-y:\ auto;\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ \}\ \ \ /\*\ 搜尋結果多時自己捲，下面的「貼上正確歌詞」才看得到\ \*/', 1),
    ('static/style.css', r'\+/\*\ fork：大量資料下的排版。很長又不換行的字串（路徑、底線檔名）只能讓自己換行，不能撐寬整列、整個面板\ \*/', 1),
    ('static/style.css', r'\+\.song\ td\ \{\ min\-width:\ 0;\ overflow\-wrap:\ anywhere;\ \}', 1),
    ('static/style.css', r'\+\.ls\-item\ \{\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ overflow\-wrap:\ anywhere;\ \}', 1),
    ('static/style.css', r'\+\.field\ \{\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ \}', 1),
    ('static/style.css', r'\+\.field\ select\ \{\ min\-width:\ 0;\ max\-width:\ 100%;\ \}', 1),
    ('static/style.css', r'\+\.set\-pane\ \{\ grid\-template\-columns:\ minmax\(0,\ 1fr\);\ overflow\-wrap:\ anywhere;\ \}', 1),
    ('static/style.css', r'\+\.set\-pane\ button\ \{\ overflow\-wrap:\ normal;\ \}', 1),
    ('static/style.css', r'\+\.set\-pane\ select\ \{\ min\-width:\ 0;\ max\-width:\ 100%;\ \}', 1),
    ('static/style.css', r'\+\.take\ >\ div,\ \.trow\ \.tx,\ \.coach,\ \#p\-title,\ \.toast,\ \.lyr,\ \#sh\-files\ span\ \{\ min\-width:\ 0;\ overflow\-wrap:\ anywhere;\ \}', 1),
    ('static/style.css', r'\+/\*\ 會一直長的清單各自捲動，不把下面的歌推出好幾個畫面\ \*/', 1),
    ('static/style.css', r'\+\.jobs\ \{\ max\-height:\ 40vh;\ overflow:\ auto;\ \}', 1),
    ('static/style.css', r'\+\.job\ \.num\ \{\ min\-width:\ 4ch;\ text\-align:\ right;\ \}\ \ \ /\*\ 9%\ 變\ 100%\ 時，旁邊的歌名不重新折行、卡片不跳高\ \*/', 1),
    ('static/style.css', r'\+body:not\(\.live\)\ \.lib\-tools\ \{\ align\-items:\ flex\-start;\ \}', 1),
    ('static/style.css', r'\+body:not\(\.live\)\ \.cats\ \{\ max\-height:\ 8\.5rem;\ overflow:\ auto;\ padding:\ 2px;\ \}', 1),
    ('static/style.css', r'\+\.sl\-items\ \{\ max\-height:\ 40vh;\ \}', 1),
    ('static/style.css', r'\+\.sl\-items\ \.num\ \{\ flex:\ none;\ min\-width:\ 11ch;\ white\-space:\ nowrap;\ \}', 1),
    ('static/style.css', r'\+\.sl\-items\ label\ >\ span:last\-child\ \{\ min\-width:\ 0;\ overflow\-wrap:\ anywhere;\ \}', 1),
    ('static/style.css', r'\+\.batch\-item\ \.s\ \{\ white\-space:\ normal;\ overflow\-wrap:\ anywhere;\ \}\ \ \ /\*\ 找不到的原因、已在歌曲庫寫在最後面，不能截掉\ \*/', 1),
    ('static/style.css', r'\+/\*\ 長歌詞：目前這句縮到下一句的大小就不再縮，改成換行（practice/engine\.ts\ 的\ fitLyrNow）\ \*/', 1),
    ('static/style.css', r'\+\.lyr\-now\.wrap\ \{\ display:\ block;\ \}', 1),
    ('static/style.css', r'\+\.lyr\-now\.wrap\ \.base,\ \.lyr\-now\.wrap\ \.fill\ \{\ white\-space:\ normal;\ \}', 1),
    ('static/style.css', r'\+\.lyr\-now\.wrap\ \.fill\ \{\ right:\ 0;\ \}', 1),
    ('static/style.css', r'\+body\.live\ \.stage\ \.lyr\ \{\ justify\-content:\ safe\ center;\ \}\ \ \ /\*\ 放不下時只裁下面，上一句和目前這句留著\ \*/', 1),
    ('static/style.css', r'\+body\.live\ \.stage\ \.lyr\ >\ \*\ \{\ flex\-shrink:\ 0;\ \}\ \ \ /\*\ 長句折行時各行不壓扁、不疊在一起\ \*/', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 900px\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.lyr,\ \.stage\.nomel\ \.lyr,\ body\.live\ \.stage\ \.lyr\ \{\ padding:\ 30px\ 12px\ 10px;\ \}\ \ \ /\*\ 左右留白讓給歌詞，A−／A＋\ 改成佔上面那一條\ \*/', 1),
    ('static/style.css', r'\+@media\ \(max\-width:\ 640px\)\ \{', 1),
    ('static/style.css', r'\+\ \ \.pick\-bar\ \{\ padding:\ 6px\ 8px;\ \}', 1),
    ('static/style.css', r'\+\ \ \.pick\-bar\ select\ \{\ flex:\ 1\ 1\ 8em;\ min\-width:\ 0;\ \}', 1),
    ('static/style.css', r'\+\ \ \.pick\-bar\ \.spacer\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+\ \ \.pick\-bar\ >\ button:last\-child\ \{\ margin\-left:\ auto;\ \}', 1),
    # 全專案審查（ab08fc4）的修正
    ('installer/leihu.nsi', r'\+\ \ \ \ ReadRegStr\ \$1\ HKCU\ "\$\{REGKEY\}"\ "InstallLocation"', 1),
    ('installer/leihu.nsi', r'\+\ \ \ \ \$\{AndIf\}\ \$1\ ==\ \$INSTDIR', 1),
    ('static/style.css', r'\+:is\(\.stage\.nomel,\ body\.live\ \.stage\)\ \.loading\ \{\ inset:\ 0\ 0\ auto;\ margin:\ 0\ auto;\ width:\ fit\-content;\ max\-width:\ calc\(100%\ \-\ 180px\);\ padding:\ 6px\ 12px;\ background:\ var\(\-\-panel\);\ z\-index:\ 4;\ pointer\-events:\ none;\ display:\ block;\ white\-space:\ nowrap;\ overflow:\ hidden;\ text\-overflow:\ ellipsis;\ \}', 1),
    ('installer/leihu.nsi', r'\-\ \ \ \ MessageBox\ MB_ICONEXCLAMATION\ "安裝沒有完成。\$\\r\$\\n\$\\r\$\\n請確認網路連線後重新執行安裝程式，選「是」接著安裝，已下載的部分不會重來。\$\\r\$\\n詳細紀錄：\$INSTDIR\\logs\\install\.log"', 1),
    ('installer/leihu.nsi', r'\+\ \ \ \ \$\{If\}\ \$\{FileExists\}\ "\$SMPROGRAMS\\\$\{APPNAME\}\\\$\{APPNAME\}\ 修復與更新\.lnk"', 1),
    ('installer/leihu.nsi', r'\+\ \ \ \ \ \ MessageBox\ MB_ICONEXCLAMATION\ "安裝沒有完成。\$\\r\$\\n\$\\r\$\\n請確認網路連線後，從開始功能表執行「\$\{APPNAME\}\ 修復與更新」，已下載的部分不會重來。\$\\r\$\\n詳細紀錄：\$INSTDIR\\logs\\install\.log"', 1),
    ('installer/leihu.nsi', r'\+\ \ \ \ \$\{Else\}', 1),
    ('installer/leihu.nsi', r'\+\ \ \ \ \ \ MessageBox\ MB_ICONEXCLAMATION\ "安裝沒有完成。\$\\r\$\\n\$\\r\$\\n請確認網路連線後重新執行安裝程式，選「是」接著安裝，已下載的部分不會重來。\$\\r\$\\n詳細紀錄：\$INSTDIR\\logs\\install\.log"', 1),
    ('requirements-win.txt', r'\-imageio\-ffmpeg==0\.6\.0', 1),
    ('requirements-win.txt', r'\+imageio\-ffmpeg==0\.8\.2', 1),
    ('requirements-win.txt', r'\-pillow==11\.3\.0', 1),
    ('requirements-win.txt', r'\+pillow==13\.0\.0', 1),
    ('static/style.css', r'\-\.rec\.live\ \{\ background:\ var\(\-\-bad\);\ color:\ \#fff;\ border\-color:\ var\(\-\-bad\);\ \}', 1),
    ('static/style.css', r'\+\.rec\.live\ \{\ background:\ var\(\-\-bad\);\ color:\ var\(\-\-panel\);\ border\-color:\ var\(\-\-bad\);\ \}', 1),
    ('static/style.css', r'\-\.stage\.nomel\ \.roll\-wrap,\ \.stage\.nomel\ \.split\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+\.stage\.nomel\ \.split\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+/\*\ fork：上面的亮色是配深色底的，淺色主題看不清楚\ \*/', 1),
    ('static/style.css', r'\+@media\ \(prefers\-color\-scheme:\ light\)\ \{\ \.judge\ \.perfect\ \.g\ \{\ color:\ \#8a6100;\ \}\ \.judge\ \.great\ \.g\ \{\ color:\ \#17744a;\ \}\ \.judge\ \.good\ \.g\ \{\ color:\ \#1d78bb;\ \}\ \.judge\ \.miss\ \.g\ \{\ color:\ \#5b6672;\ \}\ \}', 1),
    ('static/style.css', r'\-body\.live\ \.stage\ \.roll\-wrap,\ body\.live\ \.stage\ \.split\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+body\.live\ \.stage\ \.split\ \{\ display:\ none;\ \}', 1),
    ('static/style.css', r'\+/\*\ fork：旋律區收起來時（隱藏旋律、直播模式），載入進度和提示改放在歌詞上方的中間；不擋\ A−／A＋\ \*/', 1),
    ('static/style.css', r'\+:is\(\.stage\.nomel,\ body\.live\ \.stage\)\ \.roll\-wrap\ \{\ display:\ contents;\ \}', 1),
    ('static/style.css', r'\+:is\(\.stage\.nomel,\ body\.live\ \.stage\)\ \.roll\-wrap\ >\ :not\(\.loading,\ \.roll\-notice\)\ \{\ display:\ none\ !important;\ \}', 1),
    ('static/style.css', r'\+:is\(\.stage\.nomel,\ body\.live\ \.stage\)\ \.roll\-notice\ \{\ top:\ 6px;\ transform:\ translateX\(\-50%\);\ \}', 1),
    ('static/timing.html', r'\-\ \ \#off\ \{\ display:\ none;\ padding:\ 6px\ 10px;\ background:\ var\(\-\-bad\);\ color:\ \#fff;\ font\-size:\ 13px;\ \}', 1),
    ('static/timing.html', r'\+\ \ \#off\ \{\ display:\ none;\ padding:\ 6px\ 10px;\ background:\ var\(\-\-bad\);\ color:\ var\(\-\-panel\);\ font\-size:\ 13px;\ \}', 1),
    ('static/timing.html', r'\-\ \ if\ \(!ST\.lines\.length\)\ \{\ box\.innerHTML\ =\ `<div\ class="empty">這首歌還沒有含時間的歌詞。</div>`;\ return;\ \}', 1),
    ('static/timing.html', r'\+\ \ if\ \(!ST\.lines\.length\)\ \{\ box\.innerHTML\ =\ `<div\ class="empty">\$\{ST\.title\ \?\ "這首歌還沒有含時間的歌詞。"\ :\ "請在練唱畫面打開一首歌。"\}</div>`;\ return;\ \}', 1),
    ('static/timing.html', r'\-\ \ \ \ row\.className\ =\ "row";\ row\.dataset\.i\ =\ i;', 1),
    ('static/timing.html', r'\+\ \ \ \ row\.className\ =\ "row";\ row\.dataset\.i\ =\ i;\ row\.role\ =\ "group";\ row\.ariaLabel\ =\ text;', 1),
    ('static/timing.html', r'\-\ \ \ \ \ \ <button\ data\-a="play"\ title="從這句前\ 1\ 秒播放">▶</button>', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ <button\ data\-a="play"\ title="從這句前\ 1\ 秒播放"\ aria\-label="從這句前\ 1\ 秒播放">▶</button>', 1),
    ('static/timing.html', r'\+const\ BTN\ =\ ":is\(button,\ summary,\ \[role=button\],\ input\[type=checkbox\]\)";', 1),
    ('static/timing.html', r'\+document\.addEventListener\("pointerdown",\ e\ =>\ \{\ pointing\ =\ true;\ pointerFocus\ =\ e\.target\.closest\?\.\(BTN\)\ \?\?\ e\.target\.closest\?\.\("label"\)\?\.control\ \?\?\ null;\ \},\ true\);', 1),
    ('static/timing.html', r'\+\ \ if\ \(e\.code\ ===\ "Space"\)\ \{\ e\.preventDefault\(\);\ if\ \(!e\.repeat\)\ send\(\{\ a:\ "toggle"\ \}\);\ \}', 1),
    ('static/timing.html', r'\-\ \ \ \ \ \ if\ \(r\.lines\ \&\&\ JSON\.stringify\(r\.lines\)\ !==\ JSON\.stringify\(ST\.lines\)\)\ \{', 1),
    ('static/timing.html', r'\-\ \ \ \ \ \ \ \ const\ same\ =\ r\.lines\.length\ ===\ ST\.lines\.length\ \&\&\ r\.lines\.every\(\(l,\ i\)\ =>\ l\[1\]\ ===\ ST\.lines\[i\]\[1\]\);', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ const\ renamed\ =\ r\.title\ !=\ null\ \&\&\ r\.title\ !==\ ST\.title;\ \ \ //\ fork：換到另一首也沒有歌詞的歌，說明也要跟著換', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ if\ \(renamed\)\ ST\.title\ =\ r\.title;', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ if\ \(r\.lines\ \&\&\ \(JSON\.stringify\(r\.lines\)\ !==\ JSON\.stringify\(ST\.lines\)\ \|\|\ renamed\ \&\&\ !r\.lines\.length\)\)\ \{', 1),
    ('static/timing.html', r'\+\ \ \ \ \ \ \ \ const\ same\ =\ r\.lines\.length\ \&\&\ r\.lines\.length\ ===\ ST\.lines\.length\ \&\&\ r\.lines\.every\(\(l,\ i\)\ =>\ l\[1\]\ ===\ ST\.lines\[i\]\[1\]\);', 1),
]

# 伺服器 log 裡代表「這次執行條件和平常不同」的訊息：一律列進報告，不然結果會被誤解
LOG_ALERTS = [
    ("Traceback", "Python 例外"),
    ("改在主程式裡執行", "顯示卡子程式開不起來，改在主程式裡做"),
    ("交給 CPU 處理程式（顯示卡處理程式無法啟動", "顯示卡處理程式開不起來，改交給 CPU 處理程式（第 7 批）"),
    ("改用 CPU", "改用 CPU"),
    ("退回", "退回較低品質的模型或做法"),
    ("改用標準模型", "高品質模型失敗，改用標準模型"),
    ("卡住", "偵測到卡住"),
    ("逾時", "逾時"),
    ("out of memory", "記憶體不足"),
    ("暫存資料夾刪不掉", "測試工具的暫存資料夾沒有刪乾淨"),
    ("上一次逾時留下的行程可能還在跑", "上一次逾時的行程可能還在，這次沒有開始量測"),
    ("could not activate requested provider", "ONNX 沒有啟用要求的執行裝置（例如顯示卡），改用別的"),
    ("Falling back to", "onnxruntime 執行失敗，改用別的執行裝置重試"),
    ("執行中改用", "ONNX session 執行中改用別的執行裝置"),
]
# 案例本身故意造成的 log 訊息：(訊息片段, 原因)。報告照樣列出，但不算異常
LOG_EXPECTED = [
    ("[live] 直播模式開著", "案例 status_live（GET /api/status?live=1）故意開直播模式，之後新的分離、音高分析改用 CPU"),
]
_NAME_PATTERNS = (
    r"^def (\w+)",
    r"^class (\w+)",
    r"^([A-Z_][A-Z0-9_]+) =",
    r'^\s+"(\w+)": ',
    r'@app\.(?:get|post|patch|delete)\("([^"]+)"',
    r"^    def (\w+)",
)


# 測試工具有沒有未 commit 的修改：不算錄出來的結果（快照、摘要），不然先錄的那份會讓後面每份都標成有修改
TOOL_PATHS = ("--", "tests", ":!tests/contract/snapshots", ":!tests/numeric/baselines",
              ":!tests/private")


def scrub(x):
    """要進 git 的摘要：把 repo、暫存資料夾、使用者資料夾的絕對路徑換成 <repo>、<tmp>、<home>（含使用者名稱）。
    報告（tests/private/）保留完整路徑。"""
    if isinstance(x, dict):
        return {scrub(k): scrub(v) for k, v in x.items()}
    if isinstance(x, list):
        return [scrub(v) for v in x]
    if not isinstance(x, str):
        return x
    places = [(str(ROOT), "<repo>"), (tempfile.gettempdir(), "<tmp>"), (os.path.expanduser("~"), "<home>")]
    for p, tag in sorted(places, key=lambda t: -len(t[0])):  # 長的先換（repo 可能在 home 底下）
        parts = [re.escape(s) for s in re.split(r"[\\/]+", p) if s]
        x = re.sub(r"[\\/]+".join(parts), tag, x, flags=re.IGNORECASE)  # 分隔符號：任意數量的 / 或 \（混用、多層跳脫）
    return x


def user_leaks(text: str) -> list[str]:
    """scrub 之後還看得到的使用者資料夾路徑（任何帳號：C:\\Users\\<名稱>、/Users/<名稱>、/home/<名稱>，
    分隔符號混用、多層跳脫都算）。不用使用者名稱當單字比對：名稱是 cpu 之類的常見字時會誤擋。"""
    rx = r"(?i)(?:[a-z]:)?[\\/]+(?:users|home)[\\/]+(?!public\b)[^\\/\s\"'<>:]+"
    return [m.group(0) for m in re.finditer(rx, text)]


assert user_leaks("x C:\\\\Users\\\\alice\\\\y") and user_leaks("/home/bob/x") and not user_leaks("desktop-9900x3d-cpu <home>\\a")


_DROP = object()


def public_view(x, songs: tuple[str, ...]):
    """要進 git 的那份摘要：拿掉真實歌曲的一切資料（以歌曲編號當 key 的項目、編號開頭的比對列與 floor 項目、
    清單裡的編號），只留合成素材的結果。完整的那份寫在 tests/private/baselines/（不進 git）。"""
    heads = tuple(f"{s}{sep}" for s in songs for sep in ("/", " "))

    def hit(v) -> bool:
        return isinstance(v, str) and (v in songs or v.startswith(heads))

    def walk(v):
        if isinstance(v, dict):
            if hit(v.get("item")):
                return _DROP
            return {k: w for k, val in v.items() if not hit(k) and (w := walk(val)) is not _DROP}
        if isinstance(v, list):
            return [w for val in v if not hit(val) and (w := walk(val)) is not _DROP]
        return v

    return walk(x) if songs else x


assert public_view({"songs": {"synth": 1, "real01": 2}, "rows": [{"item": "real01/lead.flac"}, {"item": "sing x"}],
                    "floor": {"real01 音符數差": 1, "songsing01 音符": 2}, "ids": ["real01", "x"]}, ("real01",)) == \
    {"songs": {"synth": 1}, "rows": [{"item": "sing x"}], "floor": {"songsing01 音符": 2}, "ids": ["x"]}


def private_copy(path: Path) -> Path:
    """摘要在本機的完整版：tests/private/baselines/numeric/<同一個檔名>。"""
    return ROOT / "tests" / "private" / "baselines" / path.parent.parent.name / path.name


def write_summary(path: Path, summary: dict, songs: tuple[str, ...] = ()) -> str:
    """寫要進 git 的摘要：先 scrub，再確認沒有使用者名稱、沒有 inf／nan。有問題就不寫，回傳原因（呼叫端列為異常）。
    有真實歌曲（songs＝計畫裡的編號）時，完整版寫到 private_copy(path)，git 那份用 public_view 拿掉歌曲資料。"""
    targets = [(path, public_view(summary, songs) | ({"real_songs": {"count": len(songs), "full": "tests/private/baselines/"}}
                                                       if songs else {}))]
    if songs:
        targets.append((private_copy(path), summary))
    for p, data in targets:
        text = json.dumps(scrub(data), ensure_ascii=False, allow_nan=False, indent=1)
        leaks = user_leaks(text)
        if leaks:
            return f"摘要裡還有使用者名稱，沒有寫入 {p.name}：{leaks[0]!r}"
    for p, data in targets:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(scrub(data), ensure_ascii=False, allow_nan=False, indent=1), "utf-8")
    return ""


def tools_dirty() -> bool:
    return bool(_git("status", "--porcelain", *TOOL_PATHS).strip())


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True
    ).stdout


def leak_front(diff: str) -> list[str]:
    """git diff -U0 的前端／安裝檔改動裡沒有登記在 OWN_CHANGES 的行；有第三欄的規則放行超過那個行數也算。
    每一行歸給第一條符合的規則。"""
    problems: list[str] = []
    used: dict[int, int] = {}
    cur, in_hunk = None, False
    for line in diff.splitlines():
        # 檔頭只出現在 diff 和第一個 @@ 之間：hunk 裡的 +++x;（新增一行 ++x;）是內容，不能當檔頭跳過
        if line.startswith("diff "):
            cur, in_hunk = None, False
            continue
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            if line.startswith("+++ b/") or line.startswith("--- a/"):
                cur = line[6:] if line.startswith("+++ b/") else cur or line[6:]
            continue
        if line[:1] not in ("+", "-"):
            continue
        hit = next((k for k, (f, rx, *_) in enumerate(OWN_CHANGES) if f == cur and re.fullmatch(rx, line)), None)
        if hit is None:
            problems.append(f"前端／安裝檔 {cur}：{line[:150]}")
        else:
            used[hit] = used.get(hit, 0) + 1
    for k, (f, rx, *cap) in enumerate(OWN_CHANGES):
        if cap and used.get(k, 0) > cap[0]:
            problems.append(f"前端／安裝檔 {f}：最多放行 {cap[0]} 行的規則放行了 {used[k]} 行（{rx[:80]}）")
    return problems


def unchecked(ref: str) -> list[str]:
    """上游有、fork 也改過，但不在 FRONT 逐行檢查的檔案（後端程式靠 defmerge 三方合併和測試；FRONT_SKIP 的前端由 front_unseen 檢查）。
    報告列出來：漏移 0 項不代表這些檔案的改動都核對過。"""
    changed = _git("-c", "core.quotepath=off", "diff", "--name-only", "--diff-filter=M", ref, "--", ".", ":!tests", ":!docs").split()
    return [f for f in changed if f in FRONT_SKIP or not any(f == x or f.startswith(x + "/") for x in FRONT)]


def front_unseen(ref: str) -> list[str]:
    """FRONT_SKIP 的前端（凍結的舊前端、建置產生的說明頁）不逐行比，改成檢查 frontend/UPSTREAM 有沒有看到 ref：
    上游在兩版之間改了這些檔案，就是還沒照 frontend/UPSTREAM-SYNC.md 判斷、移植到 frontend/src 的改動。"""
    mark = ROOT / "frontend" / "UPSTREAM"
    seen = mark.read_text("utf-8").strip() if mark.exists() else ""
    if not seen:
        return ["前端：沒有 frontend/UPSTREAM，不知道新前端看過上游哪一版"]
    if _git("rev-parse", seen).strip() == _git("rev-parse", ref).strip():
        return []
    files = sorted(set(_git("-c", "core.quotepath=off", "log", "--format=", "--name-only", f"{seen}..{ref}", "--", *FRONT_SKIP).split()))
    if not files:
        return []
    return [f"前端：上游 {seen}..{ref} 改了 {'、'.join(files)}，新前端還沒看過（frontend/UPSTREAM 是 {seen}）："
            "照 frontend/UPSTREAM-SYNC.md 判斷、移植到 frontend/src，看完把 frontend/UPSTREAM 改成這一版"]


def leak_check(ref: str, since: str | None) -> list[str]:
    """回傳漏移的項目（空的表示沒有）。"""
    problems = leak_front(_git("diff", "-U0", ref, "--", *FRONT, *(":!" + f for f in FRONT_SKIP)))  # 和工作目錄比：移植完、提交前就要能檢查
    problems += front_unseen(ref)
    base = since or _git("merge-base", "HEAD", ref).strip()
    if _git("rev-parse", base).strip() == _git("rev-parse", ref).strip():
        return problems  # 上次同步點就是這個版本：後端沒有新的上游改動要檢查
    added = [
        ln[1:]
        for ln in _git("diff", base, ref, "--", "app.py", "pipeline.py").splitlines()
        if ln.startswith("+") and not ln.startswith("+++")
    ]
    names = {m.group(1) for ln in added for rx in _NAME_PATTERNS if (m := re.search(rx, ln))}
    files = [f for f in _git("ls-files").split() if f.endswith(".py") and not f.startswith("tests/")]
    code = "".join((ROOT / f).read_text("utf-8") for f in files if (ROOT / f).exists())
    for n in sorted(names):
        if n not in code and n not in NOT_PORTED:
            problems.append(f"後端：上游新增的 {n} 在重構版找不到")
    return problems


def export(ref: str) -> tuple[str, Path]:
    """每次都從 git 重新匯出到這個行程自己的資料夾 OUT/<名稱>/exports/<pid>-<時間>（不沿用、不共用：
    解壓中斷、被改過、tag 改指別的 commit、同時跑的另一個工具刪掉，都不會測到錯的程式），行程結束時刪掉。
    完整 commit 寫在 <code>/.leihu-commit，報告用 commit_of() 讀。"""
    full, name = ref_name(ref)
    import atexit
    import time

    from sandbox import clean_stale, owner_text, remove_tree, split_cleanup

    exports = OUT / name / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    cleaned, rest = split_cleanup(clean_stale(exports, "*", allowed=(exports,)))
    EXPORT_CLEANED.extend(f"開始前匯出資料夾：{m}（建立它的行程確定已結束）" for m in cleaned)
    EXPORT_NOTES.extend(f"匯出資料夾：{m}" for m in rest)
    fresh = exports / f"{os.getpid()}-{time.time_ns()}"
    fresh.mkdir()
    (fresh / "owner.pid").write_text(owner_text(), "utf-8")  # 被強制結束時，下一次 export() 會清掉

    def _drop(d=fresh):
        why = remove_tree(d, allowed=(exports,))
        if why:
            print(f"匯出資料夾刪不掉：{d}：{why}", flush=True)

    atexit.register(_drop)
    blob = subprocess.run(["git", "archive", "--format=tar", full], cwd=ROOT, capture_output=True, check=True).stdout
    with tempfile.TemporaryFile() as f:
        f.write(blob)
        f.seek(0)
        with tarfile.open(fileobj=f) as t:
            t.extractall(fresh, filter="data")
    (fresh / ".leihu-commit").write_text(full, "utf-8")
    if (fresh / "frontend").is_dir():  # 新前端的建置結果不在 git：放一頁空殼，page_index 才和建置好的版本一樣（不然是 503）
        (fresh / "static" / "v2").mkdir(parents=True, exist_ok=True)
        (fresh / "static" / "v2" / "index.html").write_text("<!doctype html>\n", "utf-8")
    return name, fresh


EXPORT_NOTES: list[str] = []  # export() 清理舊匯出時發生的問題，報告列為異常
EXPORT_CLEANED: list[str] = []  # export() 清掉的舊匯出（建立它的行程確定已結束），報告寫進執行條件
LOCK_NOTES: list[str] = []  # acquire_recording()：接手上一次沒有正常結束的錄製鎖，報告寫進執行條件


def ref_name(ref: str) -> tuple[str, str]:
    """git 參照的完整 commit 和輸出資料夾名稱（剛好是 tag 就用 tag，否則用 7 碼 commit）。"""
    full = subprocess.run(["git", "rev-parse", f"{ref}^{{commit}}"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()
    tag = subprocess.run(
        ["git", "describe", "--tags", "--exact-match", full], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    return full, tag or full[:7]


def commit_of(code: Path) -> str:
    """export() 匯出的完整 commit；--code 指定的資料夾沒有這個檔，回傳說明。"""
    f = code / ".leihu-commit"
    return f.read_text("utf-8").strip() if f.exists() else "（不是 export() 匯出的，commit 不明）"


def diff(old, new, path: str, out: list[str]) -> None:
    """old＝重構版快照、new＝上游。"""
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(old.keys() | new.keys()):
            p = f"{path}/{k}"
            if k not in new:
                out.append(f"+ {p}={json.dumps(old[k], ensure_ascii=False)[:120]}")
            elif k not in old:
                out.append(f"- {p}={json.dumps(new[k], ensure_ascii=False)[:120]}")
            else:
                diff(old[k], new[k], p, out)
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, (a, b) in enumerate(zip(old, new, strict=False)):
            diff(a, b, f"{path}[{i}]", out)
    elif type(old) is not type(new) or old != new:  # True == 1、1 == 1.0 在 Python 成立，JSON 契約卻不同
        out.append(
            f"~ {path}: {json.dumps(new, ensure_ascii=False)[:120]} -> {json.dumps(old, ensure_ascii=False)[:120]}"
        )


def classify(case: str, d: str) -> str | None:
    for name, _, pred in RULES:
        if pred(case, d):
            return name
    return None


_IDS = {
    "new": "x",
    "old": "x",
    "done": "x",
    "pending": "x",
    "job": "0123456789",
    "take_new": "x",
    "template": "x",
    "uploaded": "x",
    "yt_song": "x",
}


# --code 指到 repo 本身時，.venv、tests/private（模型約 2 GB，junction 會被當成資料夾複製）等不能複製進沙盒
_COPY_IGNORE = shutil.ignore_patterns("config.json", ".git", ".venv", ".pytest_cache", ".ruff_cache", "__pycache__", "private")


def run_once(name: str, code: Path, tag: str) -> dict:
    """用 serve_upstream.py 跑一次 CASES。回傳結果、伺服器 log、沙盒紀錄、路由清單；log 另存在 OUT/name。"""
    tmp = Path(tempfile.mkdtemp(prefix="leihu-upstream-"))
    shim, routes = tmp / "shim.log", tmp / "routes.json"
    try:
        result = run_contract(
            tmp,
            CASES,
            env_extra={
                "PYTHONDONTWRITEBYTECODE": "1",
                "LEIHU_SHIM_LOG": str(shim),
                "LEIHU_ROUTES_OUT": str(routes),
            },
            server=[sys.executable, str(HERE / "serve_upstream.py")],
            # 不複製使用者設定：config.json 的 library_dir、models_dir 會把資料導到沙盒外（fixture 已經寫好測試設定）
            setup=lambda data: shutil.copytree(code, data, dirs_exist_ok=True, ignore=_COPY_IGNORE),
        )
        log = (tmp / "server.log").read_text("utf-8", errors="replace")
        notes = [json.loads(x) for x in shim.read_text("utf-8").splitlines() if x] if shim.exists() else []
        rules = json.loads(routes.read_text("utf-8")) if routes.exists() else None
    finally:
        if (tmp / "server.log").exists():
            shutil.copy2(tmp / "server.log", OUT / name / f"server-{tag}.log")
        shutil.rmtree(tmp, ignore_errors=True)
    (OUT / name / f"contract-{tag}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    return {"result": result, "log": log, "notes": notes, "routes": rules}


def uncovered(routes: list[str] | None) -> list[str]:
    """CASES 沒有打到的路由（規則字串＋方法），排除 /static 和 /api/debug/stacks。拿不到路由清單時回傳說明。"""
    from test_contract import _fill
    from werkzeug.routing import Map, Rule

    if routes is None:
        return ["沙盒沒有寫出路由清單（routes.json），涵蓋率沒有檢查"]
    want = {r for r in routes if not r.startswith(("/static/", "/api/debug/stacks "))}
    by_rule: dict[str, set[str]] = {}
    for r in want:
        rule, method = r.rsplit(" ", 1)
        by_rule.setdefault(rule, set()).add(method)
    adapter = Map([Rule(rule, methods=ms, endpoint=rule) for rule, ms in by_rule.items()]).bind("127.0.0.1")
    hit = set()
    for _, method, path, _ in CASES:
        try:
            hit.add(f"{adapter.match(_fill(path, _IDS).split('?')[0], method=method)[0]} {method}")
        except Exception:  # noqa: S112  打到不存在的路由（404 案例）不算涵蓋
            continue
    return sorted(want - hit)


def alerts(run: dict, label: str, known: list[str]) -> list[str]:
    """一次執行裡所有「條件和平常不同」的地方。LOG_EXPECTED 符合的訊息放進 known（照樣列在報告）。"""
    out = []
    for line in run["log"].splitlines():
        why = next((w for n, w in LOG_EXPECTED if n in line), None)
        if why:
            known.append(f"{label} 伺服器 log：{line.strip()[:200]}（{why}）")
            continue
        for needle, what in LOG_ALERTS:
            if needle in line:
                out.append(f"{label} 伺服器 log（{what}）：{line.strip()[:200]}")
                break
    out += [f"{label} 沙盒：{n['msg']}" for n in run["notes"] if n["kind"] == "missing"]
    for case, rec in run["result"].items():
        for k, v in rec["files"].items():
            if "net_blocked" in k:
                out.append(f"{label} 案例 {case} 想對外連線（已擋下）：{json.dumps(v, ensure_ascii=False)[:200]}")
            if k.endswith("spawn.log"):
                out += [f"{label} 案例 {case} 開了沒有分類的外部程式：{e}" for e in v if e.get("kind") == "spawn"]
    out += [f"{label} 沒有案例的路由：{r}" for r in uncovered(run["routes"])]
    return out


def raw_diff(a: dict, b: dict) -> dict[str, list[str]]:
    """兩份結果逐案例的差異，不套用 RULES（同一版跑兩次的穩定性檢查用）。"""
    a, b = (json.loads(json.dumps(x, ensure_ascii=False)) for x in (a, b))
    out: dict[str, list[str]] = {}
    for case in sorted(a.keys() | b.keys()):
        if case not in a or case not in b:
            out[case] = ["只有一次有這個案例"]
            continue
        d: list[str] = []
        diff(a[case], b[case], "", d)
        if d:
            out[case] = d
    return out


def compare(snap: dict, result: dict) -> tuple[list[str], dict, dict]:
    """snap＝目前這一邊、result＝基準。回傳（完全相同的案例、預期差異、未預期差異）。案例集合不同也算未預期。"""
    same, expected, unexpected = [], {}, {}
    snap, result = (json.loads(json.dumps(x, ensure_ascii=False)) for x in (snap, result))  # 兩邊都用 JSON 的型別（tuple→list）
    deleted = {label: _body_id(result.get(c)) for label, c in D4_SONGS.items()}
    for case in sorted(snap.keys() | result.keys()):
        if case not in snap or case not in result:
            unexpected.setdefault(case, []).append("只有" + ("基準" if case in result else "目前這一邊") + "有這個案例")
            continue
        out: list[str] = []
        res_c, note = _align_d4(case, snap[case], result[case], deleted)
        diff(snap[case], res_c, "", out)
        if note:
            out.append(note)
        if not out:
            same.append(case)
        for d in out:
            rule = classify(case, d)
            (expected.setdefault(rule, []) if rule else unexpected.setdefault(case, [])).append(
                f"{case}: {d}" if rule else d
            )
    return same, expected, unexpected


def meta(name: str, code: Path, runs: int) -> list[str]:
    """報告開頭：被測程式、測試工具、執行環境。"""
    import platform

    tool = _git("rev-parse", "--short", "HEAD").strip()
    dirty = tools_dirty()
    return [
        f"- 被測程式：`{name}`（commit {commit_of(code)}；{code}）",
        f"- 測試工具：commit `{tool}`" + ("，`tests/` 有未 commit 的修改" if dirty else ""),
        f"- Python：{sys.version.split()[0]}（{sys.executable}）",
        f"- 電腦：{platform.platform()}；{platform.processor() or '（CPU 型號讀不到）'}",
        f"- 執行次數：{runs}；時間：{__import__('time').strftime('%Y-%m-%d %H:%M:%S')}",
        "- 沙盒條件：背景工作不執行、不連網、不開外部程式、固定為沒有可用的顯示卡；完整清單在下方「沙盒替換」",
        "- 正規化的盲點：15 位以上的長數字、10 位十六進位字串、執行當下 3 天內的時間會換成佔位字，"
        "這些位置的值改錯看不出來（同一次執行內的引用關係有保留）",
    ]


def main() -> int:  # noqa: C901
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    opt = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "") for a in sys.argv[1:] if a.startswith("--")}
    if "--rebase" in opt:  # 參數錯誤先擋下，不要等到報告寫了「異常：無」之後才加
        if "--code" in opt or "--record" not in opt:
            print("--rebase 只能和 --record 一起用在 git 參照上（--code 的資料夾無法確認是哪個 commit）")
            return 2
        ref_full, base_full = (_git("rev-parse", f"{r}^{{commit}}").strip() for r in (args[0] if args else BASE,
                                                                                    opt.get("--base") or BASE))
        if ref_full != base_full:
            print(f"--rebase 只能重建基準本身：參照 {ref_full[:12]} 和 --base {base_full[:12]} 不是同一個 commit")
            return 2
        # 之後一律用驗證過的完整 commit 匯出（分支、tag 在中途移動也不會匯出別的 commit）
        args = [ref_full, *args[1:]]
        opt["--base"] = base_full
    from sandbox import acquire_recording

    LOCK_NOTES.extend(acquire_recording("compare_upstream.py " + " ".join(sys.argv[1:])))
    if "--code" in opt:
        code = Path(opt["--code"]).resolve()
        name = code.name
        (OUT / name).mkdir(parents=True, exist_ok=True)
    else:
        name, code = export(args[0] if args else BASE)
    runs = [run_once(name, code, "run1")]
    if "--twice" in opt:
        runs.append(run_once(name, code, "run2"))
    result = runs[0]["result"]

    known: list[str] = []
    problems = alerts(runs[0], "第 1 次", known) + EXPORT_NOTES
    if len(runs) > 1:
        problems += alerts(runs[1], "第 2 次", known)
        for c, ds in raw_diff(runs[1]["result"], result).items():  # 同一版：不套用 RULES，要完全相同
            problems.append(f"兩次結果不同的案例 {c}：{ds[0][:200]}")
    stubs = [n["msg"] for n in runs[0]["notes"] if n["kind"] in ("stub", "forced")]

    recording = "--record" in opt
    if recording and SNAPSHOT.exists():
        base_name, base_code = export(opt.get("--base") or BASE)
        if commit_of(base_code) == commit_of(code):  # 同一個 commit 才算重錄基準本身（不看資料夾名稱）
            snap, base_result = json.loads(SNAPSHOT.read_text("utf-8")), result  # 重錄基準本身：和舊快照比
        else:
            base_run = run_once(base_name, base_code, "base")
            problems += alerts(base_run, f"基準 {base_name}", known)
            snap, base_result = result, base_run["result"]
    elif recording:
        snap, base_result = result, result  # 第一次建立基準
    else:
        if not SNAPSHOT.exists():
            print(f"還沒有快照 {SNAPSHOT}：先用 --record 錄一次")
            return 1
        snap, base_result = json.loads(SNAPSHOT.read_text("utf-8")), result
    same, expected, unexpected = compare(snap, base_result)

    title = f"錄製 {name} 的契約快照" if recording else f"基準 {name} 與目前快照的契約比對"
    lines = [
        f"# {title}",
        "",
        *meta(name, code, len(runs)),
        "",
        f"案例 {len(snap)} 個：完全相同 {len(same)}、有差異 {len(snap) - len(same)}；"
        f"未預期差異的案例 {len(unexpected)} 個。",
        "",
        "## 異常",
        "",
        *([f"- {p}" for p in problems] or ["無"]),
        "",
        "## 案例本身造成的訊息（不算異常）",
        "",
        *([f"- {k}" for k in known] or ["無"]),
        "",
    ]
    if unexpected:
        lines += ["## 未預期的差異", ""]
        for case, ds in unexpected.items():
            lines += [f"### {case}", "", "```", *ds, "```", ""]
    if expected:
        lines += ["## 預期的差異", ""]
        for rule, ds in expected.items():
            desc = next(r[1] for r in RULES if r[0] == rule)
            lines += [
                f"### {rule}：{desc}（{len(ds)} 項）",
                "",
                "```",
                *ds[:8],
                *(["……"] if len(ds) > 8 else []),
                "```",
                "",
            ]
    lines += ["## 沙盒替換", "", *[f"- {s}" for s in stubs], ""]
    if LOCK_NOTES or EXPORT_CLEANED:
        lines += ["## 開始前的清理（不算異常）", "", *[f"- {s}" for s in LOCK_NOTES + EXPORT_CLEANED], ""]

    # 重錄基準本身而且明確加了 --rebase（上面已確認參照和 --base 是同一個 commit）：和舊快照的差異只供參考
    rebase = recording and "--rebase" in opt and SNAPSHOT.exists() and commit_of(code) == opt.get("--base")
    blocking = bool(problems) or (bool(unexpected) and not rebase)
    if recording:
        if blocking:
            lines += ["**沒有寫入快照**：有異常或未登記的差異，先處理再錄。", ""]
        else:
            SNAPSHOT.parent.mkdir(exist_ok=True)
            with open(SNAPSHOT, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
            lines += [f"已寫入 {SNAPSHOT.relative_to(ROOT).as_posix()}。", ""]
    report = OUT / name / "contract-report.md"
    report.write_text("\n".join(lines), "utf-8")
    print(
        f"契約{'錄製' if recording else '比對'}：相同 {len(same)}、有差異 {len(snap) - len(same)}、"
        f"未預期 {len(unexpected)} 個案例、異常 {len(problems)} 項"
        + ("（未寫入快照）" if recording and blocking else "")
        + f"；報告：{report}"
    )
    rc = 1 if blocking else 0
    if "--leak" in opt:
        problems = leak_check(args[0] if args else BASE, opt.get("--since") or None)
        body = "\n".join(f"- {p}" for p in problems) or "沒有漏移。"
        kept = "\n".join(f"- `{k}`：{v}" for k, v in NOT_PORTED.items())
        skipped = unchecked(args[0] if args else BASE)
        rest = "\n".join(f"- `{f}`" for f in skipped if f not in FRONT_SKIP) or "沒有。"
        front = "\n".join(f"- `{f}`" for f in skipped if f in FRONT_SKIP) or "沒有。"
        (OUT / name / "leak-report.md").write_text(
            f"# 上游 {name} 漏移檢查\n\n{body}\n\n刻意不移植：\n\n{kept}\n\n"
            f"沒有逐行檢查（fork 改過的上游檔案，靠 defmerge 三方合併和測試）：\n\n{rest}\n\n"
            f"不逐行比的前端（凍結的舊前端、建置產生的說明頁；defmerge 不合併，上游的改動照 frontend/UPSTREAM-SYNC.md "
            f"移植到 frontend/src，上面「前端：」那項檢查 frontend/UPSTREAM 有沒有看到這一版）：\n\n{front}\n", "utf-8"
        )
        print(f"漏移檢查：{len(problems)} 項；報告：{OUT / name / 'leak-report.md'}")
        rc = max(rc, 1 if problems else 0)
    return rc


if __name__ == "__main__":
    sys.exit(main())
