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
        "下一版第 2 批：刪掉的歌的排隊工作改成已取消，不再列在 /api/status（docs/next-version-plan.md）。"
        "song_delete_uploaded、song_delete_youtube 刪掉的兩首歌的 all、youtube 工作從清單消失，queued_total 少 2。"
        "Codex r4-7：原本只看欄位名稱，別首的工作整批消失也會放行；改成 compare() 先核對（_align_d4：上游多出來的"
        "剛好是 2 個 process 的 all／youtube、其他工作逐一相同、queued_total 剛好少 2），核對通過才記成這一條",
        lambda c, d: c in D4_CASES and d == D4_NOTE,
    ),
    (
        "S15",
        "下一版第 3 批：404、405、400（壞掉的 JSON）等 HTTP 錯誤改回 {\"error\": \"請求失敗（代碼）\"}，不回 HTML；"
        "狀態碼不變（docs/next-version-plan.md）",
        lambda c, d: re.fullmatch(r'~ /content_type: "(application/json|text/html; charset=utf-8)" -> '
                                  r'"(application/json|text/html; charset=utf-8)"', d) is not None
        or re.fullmatch(r'[+-] /body=\{"error": "請求失敗（[0-9]{3}）"\}', d) is not None,
    ),
    (
        "D1",
        "下一版第 3 批：PATCH 歌曲帶不合法的 KEY（文字、1.5、true）回 400，不再悄悄存成 0（docs/next-version-plan.md）",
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
        "F2",
        "fork（2.4.0.1 審查）：「用高品質人聲模型重做全部歌曲」先看顯示卡再下載模型；沙盒固定沒有顯示卡，"
        "所以不再開始下載約 640 MB 的模型、回「還在下載」，改回不會用高品質的原因（狀態碼同樣是 400）",
        lambda c, d: c == "upgrade_separation_not_ready" and d == (
            '~ /body/error: "高品質人聲模型（約 640 MB）還在下載，下載完成後再按一次" -> '
            '"目前不會用高品質模型（沒有偵測到顯示卡），升級不會有差別"'),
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
]

# 刻意不移植的上游名稱 → 原因（refactor 從 v2.3.2 開始，目前沒有）
NOT_PORTED: dict[str, str] = {}
# 目前這一邊對前端、安裝檔的改動：(檔案, 改動行要符合的 regex)；和上游比，其他改動行都算漏移
# 安裝流程的 install.ps1、build.sh 和依賴清單也照上游同步，一起逐行檢查（Codex 擴大審查）
FRONT = ["static", "hotkeys.py", "VERSION", "installer/leihu.nsi", "setup/install.ps1", "installer/build.sh", "requirements.txt", "requirements-win.txt"]
# 說明頁改由 frontend/src/help 建置產生（內文擠在同一行），不能逐行比：不逐行檢查，列在「沒逐行核對」裡，上游改了手動移植到 .vue。
# 下面 OWN_CHANGES 裡 static/help.html 的規則留著當登記紀錄，leak_check 不會再用到
# 舊前端 static/index.html、app.js 已凍結（docs/legacy-frontend-retirement-plan.md 第 1 階段）：上游的前端改動不再同步進來，
# 照 frontend/UPSTREAM-SYNC.md 看上游 tag 之間改了什麼，判斷後移植到 frontend/src。OWN_CHANGES 裡這兩個檔的規則同樣只留當紀錄
FRONT_SKIP = ["static/help.html", "static/index.html", "static/app.js"]
# 第三欄：這條最多放行幾行（目前對上游的實際行數）。寬的規則和逐行原字比對的通用行（例如 +}）沒有它的話，
# 同一個檔案裡多出同類的行也會被放行。同步上游後行數變了：確認多出來的是自己的改動，再更新這裡的數字
OWN_CHANGES: list[tuple[str, str] | tuple[str, str, int]] = [
    # fork 版號 2.4.2.x（3.15）；只升 fork 序號時不用改這裡（T13）
    ("VERSION", r"-2\.4\.2", 1),
    ("VERSION", r"\+2\.4\.2\.\d+", 1),
    ("static/help.html", r"[-+].*2\.4\.2.*", 8),  # 標題、版號、安裝檔名
    # 第 8 批 8d：AMD 顯示卡加速轉正式（docs/batch8d-plan.md）；整行比對，改到同一行的其他內容也會報漏移
    ("static/help.html", r'\-\ \ \ \ <tr><td>硬碟空間</td><td>有\ NVIDIA\ 顯示卡約\ 7\ GB；沒有約\ 4\ GB。之後每首歌約\ 50–100\ MB</td></tr>', 1),
    ("static/help.html", r'\-\ \ \ \ <tr><td>顯示卡</td><td>選配。有\ NVIDIA\ 顯示卡（驅動程式要支援\ CUDA\ 12\.6\ 以上）時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>', 1),
    ("static/help.html", r'\+\ \ \ \ <tr><td>硬碟空間</td><td>有\ NVIDIA\ 顯示卡約\ 7\ GB；AMD\ 顯示卡加速版約\ 8\ GB；沒有約\ 4\ GB。之後每首歌約\ 50–100\ MB</td></tr>', 1),
    ("static/help.html", r'\+\ \ \ \ <tr><td>顯示卡</td><td>選配。有\ NVIDIA\ 顯示卡（驅動程式要支援\ CUDA\ 12\.6\ 以上），或\ AMD\ Radeon\ RX\ 7000、9000\ 系列等獨立顯示卡時，處理速度會快很多；沒有也能用，只是比較慢</td></tr>', 1),
    ("static/help.html", r'\-\ \ <p>可以，所有功能都一樣，只是分離和辨識比較慢：一首\ 4\ 分鐘的歌大約\ 5–15\ 分鐘（有顯示卡約\ 1\ 分鐘）。</p>', 1),
    ("static/help.html", r'\+\ \ <p>可以，所有功能都一樣。支援的\ AMD\ 顯示卡會用顯示卡加速（見下一題）；沒有顯示卡加速時分離和辨識比較慢：一首\ 4\ 分鐘的歌大約\ 5–15\ 分鐘（有顯示卡約\ 1\ 分鐘）。</p>', 1),
    ("static/help.html", r'\+\ \ <h3>有\ AMD\ 顯示卡可以用嗎</h3>', 1),
    ("static/help.html", r'\+\ \ <p>可以。安裝或「修復與更新」偵測到\ Radeon\ RX\ 7000、9000\ 系列等支援的\ AMD\ 獨立顯示卡時，會自動安裝\ AMD\ 顯示卡加速版（多下載約\ 1\.8\ GB，安裝資料夾多約\ 4\.2\ GB），高品質分離、旋律和歌詞辨識都用顯示卡。目前只在\ RX\ 9070\ XT\ 上實測過；安裝時顯示卡測試沒有通過會自動改裝\ CPU\ 版，之後不再自動嘗試。內顯不會自動安裝；架構是\ gfx1152、gfx1153\ 的內顯就算以\ <code>\-\-gpu=rocm</code>\ 安裝，歌詞辨識也只能用\ CPU。要換回\ CPU\ 版，在\ PowerShell\ 執行\ <code>\&amp;\ "\$env:LOCALAPPDATA\\LeihuLiantai\\python\\python\.exe"\ "\$env:LOCALAPPDATA\\LeihuLiantai\\installer\.py"\ \-\-repair\ \-\-gpu=cpu</code>；要改用（或再試一次）AMD\ 顯示卡加速版，把最後的\ <code>\-\-gpu=cpu</code>\ 換成\ <code>\-\-gpu=rocm</code>。</p>', 1),
    ("static/index.html", r"[-+].*id=\"ver\">2\.4\.2(\.\d+)?<.*", 2),
    # 更新提示改連 fork 的 release（3.15）
    ("static/index.html", r"[-+].*href=\"https://github\.com/(LeihuTW|lydek)/Leihu-singsing/releases/latest\".*", 2),
    # 安裝檔：版號與測試版開關（3.14、3.15）
    ("installer/leihu.nsi", r"[-+]\s*!define (APPNAME|VERSION|REGKEY|INSTNAME|OUTNAME) .*", 11),
    ("installer/leihu.nsi", r"\+!(ifdef TEST_BUILD|else|endif)", 5),
    ("installer/leihu.nsi", r"\+\s*;.*", 10),
    ("installer/leihu.nsi", r"[-+](OutFile|InstallDir|VIProductVersion) .*", 6),
    ("installer/leihu.nsi", r"\+\s*File(Open|Write|Close) \$0.*", 3),
    ("installer/leihu.nsi", r"\+\s*Delete \"\$INSTDIR\\\.test-install\"", 1),
    # E 組步驟 1：程式拆到 leihu/，修復與解除安裝時清掉舊的（3.19）
    ("installer/leihu.nsi", r"\+\s*RMDir /r \"\$INSTDIR\\leihu\"", 1),
    # 下一版第 4 批 38：停止程式時路徑用環境變數傳給 PowerShell、用 StartsWith 比對（next-version-plan.md）
    ("installer/leihu.nsi", r"-\s*nsExec::Exec .*ExecutablePath -like '\$\{DIR\}\\python\\\*'.*", 1),
    ("installer/leihu.nsi", r"\+\s*System::Call 'kernel32::SetEnvironmentVariable\(t \"LEIHU_STOP_DIR\".*", 1),
    ("installer/leihu.nsi", r"\+\s*nsExec::Exec .*StartsWith\(\$\$env:LEIHU_STOP_DIR.*", 1),
    # 下一版第 2 批 D2：刪除處理中、下載中的歌回 400，顯示錯誤（next-version-plan.md）
    ("static/app.js", r"[-+]\s*(try \{ )?await api\(`/api/songs/\$\{s\.id\}`, \{ method: \"DELETE\" \}\);.*", 2),
    # Codex r5-7：羅馬拼音 nn 後面接母音時第二個 n 屬於下一個音節（2.3.5 的 roma2hira，next-version-plan.md）
    ("static/app.js", r"[-+]\s*if \(c === \"n\" && .*\{ out \+= \"ん\"; i \+= .*", 3),
    ("static/app.js", r"\+\s*// fork（Codex r5-7）：nn .*", 1),
    # 複審 P3-5：讀不到顯示卡用量時畫面提示一次（next-version-plan.md）
    ("static/app.js", r"\+.*gpuErrWas.*", 3),
    # 第 7 批：顯示卡處理程式開不起來、暫時改用 CPU 時狀態列和 toast 提示（/api/status 的 gpu_fallback）
    ("static/app.js", r"\+.*(gpuFbWas|syncGpuFallback|fbSum|fbBar|fbOnly).*", 11),
    # 2.3.5.1 審查 L6：解除安裝、全新重裝只刪自己裝的項目（RemoveProgramFiles、RemoveRestOfProgram），
    # 不裝進放了別的東西的資料夾（docs/review-issues-2.3.5.1.md）。只放行現在清單裡的路徑；
    # 整個資料夾的遞迴刪除（RMDir /r "$INSTDIR"）只放行「拿掉」，新增的只能是不遞迴的 RMDir
    ("installer/leihu.nsi", r'\+!include "FileFunc\.nsh"', 1),
    ("installer/leihu.nsi", r"\+!macro (RemoveProgramFiles|RemoveRestOfProgram)", 2),
    ("installer/leihu.nsi", r"\+!macroend", 2),
    ("installer/leihu.nsi", r"\+\s*", 2),
    ("installer/leihu.nsi", r'[-+]\s*RMDir /r "\$INSTDIR\\(python|downloads|static|leihu|setup|bin|__pycache__|\.webview|\.appwin|models|logs)"', 28),
    ("installer/leihu.nsi", r'\+\s*RMDir /r "\$INSTDIR\\(library|setlists)"', 2),
    ("installer/leihu.nsi", r'-\s*RMDir /r "\$INSTDIR"', 1),
    ("installer/leihu.nsi", r'\+\s*RMDir "\$INSTDIR"', 1),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(app|desktop|installer|pipeline|claude_api|share|score_sheet|hotkeys|gpu_worker|exporter)\.py"', 10),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(requirements-win\.txt|installed\.json|版權與使用聲明\.txt|使用說明\.html|VERSION|\.test-install|uninstall\.exe|\.hotkeys_pause|\.duet_cleaned|\.hui_fixed|\.twp_fixed\.json|spawn\.log)"', 11),
    ("installer/leihu.nsi", r'\+\s*Delete "\$INSTDIR\\(config|usage|setlist|ui_prefs|queue|hotkeys_status)\.json\*"', 6),
    ("installer/leihu.nsi", r'-\s*Delete "\$INSTDIR\\(\*\.py|requirements\*\.txt|\*\.txt|\*\.html|installed\.json|VERSION|\.test-install|uninstall\.exe)"', 9),
    ("installer/leihu.nsi", r"\+\s*!insertmacro (RemoveProgramFiles|RemoveRestOfProgram)", 5),
    ("installer/leihu.nsi", r'\+\s*\$\{(GetFileName|DirState)\} "\$INSTDIR" \$[12]', 2),
    ("installer/leihu.nsi", r"\+\s*\$\{If\} \$2 == 1", 1),
    ("installer/leihu.nsi", r'\+\s*\$\{AndIf\} \$1 != "\$\{INSTNAME\}"', 1),
    ("installer/leihu.nsi", r'\+\s*\$\{AndIfNot\} \$\{FileExists\} "\$INSTDIR\\(setup\\install\.ps1|installed\.json|library\\\*\.\*|ui_prefs\.json)"', 4),
    ("installer/leihu.nsi", r'\+\s*MessageBox MB_ICONSTOP "這個資料夾裡已經有其他檔案：.*', 1),
    ("installer/leihu.nsi", r'\+\s*Abort "請選其他安裝位置"', 1),
    ("installer/leihu.nsi", r"\+\s*\$\{EndIf\}", 1),
    # 2.3.5.1 審查 M1（與 Codex 第 3 輪）：歌詞自動儲存記下歌曲和內容、切歌前先存、手動儲存排同一條；逐行原字比對、限次數
    ("static/app.js", r"\+  await flushLyrics\(\);   // 還沒送出的歌詞時間先存好，下面讀到的才是新的", 1),
    ("static/app.js", r"-let saveTimer = null;", 1),
    ("static/app.js", r"\+/\* 排程時就記下歌曲和內容：700 ms 內切歌的話，不能把現在這首的歌詞存回去 \*/", 1),
    ("static/app.js", r"\+let saveTimer = null, savePending = null, saving = Promise\.resolve\(\);", 1),
    ("static/app.js", r"\+  const id = S\.song\.id;", 1),
    ("static/app.js", r"\+  if \(savePending && savePending\.id !== id\) flushLyrics\(\);", 1),
    ("static/app.js", r"-  saveTimer = setTimeout\(async \(\) => \{", 1),
    ("static/app.js", r'-    try \{ await api\(`/api/songs/\$\{S\.song\.id\}/lyrics`, \{ method: "PUT", json: \{ lrc: \$\("#lrc"\)\.value \} \}\); reloadLyrState\(\)\.catch\(\(\) => \{\}\); toast\("歌詞已儲存", 1500\); \}', 1),
    ("static/app.js", r"-    catch \(e\) \{ toast\(e\.message\); \}", 1),
    ("static/app.js", r"-  \}, 700\);", 1),
    ("static/app.js", r'\+  savePending = \{ id, lrc: \$\("#lrc"\)\.value \};', 1),
    ("static/app.js", r"\+  saveTimer = setTimeout\(flushLyrics, 700\);", 1),
    ("static/app.js", r"\+\}", 6),   # 函式結尾的 } 都算在這條：flushLyrics 1 行＋F2、F4 新增的 playbackTick、syncChildren、jobFill 3 行＋F12 的 startMic 1 行＋F9 的 fonts 等 1 行
    ("static/app.js", r"\+function flushLyrics\(\) \{", 1),
    ("static/app.js", r"\+  clearTimeout\(saveTimer\);", 1),
    ("static/app.js", r"\+  const p = savePending;", 1),
    ("static/app.js", r"\+  if \(!p\) return saving;", 1),
    ("static/app.js", r"\+  savePending = null;", 1),
    ("static/app.js", r'\+  const lrc = S\.song\?\.id === p\.id \? \$\("#lrc"\)\.value : p\.lrc;', 1),
    ("static/app.js", r"\+  saving = saving\.then\(async \(\) => \{", 1),
    ("static/app.js", r"\+    try \{", 1),
    ("static/app.js", r"\+      if \(S\.song\?\.id === p\.id\) reloadLyrState\(\)\.catch\(\(\) => \{\}\);", 1),
    ("static/app.js", r'\+      toast\("歌詞已儲存", 1500\);', 1),
    ("static/app.js", r"\+  \}\);", 1),
    ("static/app.js", r"\+  return saving;", 1),
    ("static/app.js", r'-\$\("#lrc-save"\)\.onclick = async \(\) => \{', 1),
    ("static/app.js", r'-  try \{ await api\(`/api/songs/\$\{S\.song\.id\}/lyrics`, \{ method: "PUT", json: \{ lrc: \$\("#lrc"\)\.value \} \}\); reloadLyrState\(\)\.catch\(\(\) => \{\}\); toast\("歌詞已儲存"\); \}', 1),
    ("static/app.js", r"-  catch \(e\) \{ toast\(e\.message\); \}", 1),
    ("static/app.js", r'\+\$\("#lrc-save"\)\.onclick = \(\) => \{   // 和自動儲存排同一條：還沒送完的舊內容不能晚到、蓋掉這次的', 1),
    ("static/app.js", r'\+  savePending = \{ id: S\.song\.id, lrc: \$\("#lrc"\)\.value \};', 1),
    ("static/app.js", r"\+  return flushLyrics\(\);", 1),
    # 2.3.5.1 審查 M2（與 Codex 第 1、2 輪）：錄音記下錄的是哪一首，上傳、清單、評分、載入時切歌了就不畫；逐行原字比對、限次數
    ("static/app.js", r"-                  key: S\.key, speed: S\.speed, t0: performance\.now\(\), keep: true, quiet: false \};", 1),
    ("static/app.js", r"\+                  songId: S\.song\.id, key: S\.key, speed: S\.speed, t0: performance\.now\(\), keep: true, quiet: false \};", 1),
    ("static/app.js", r"-  const rec = \{ mr, chunks: \[\], start: cur\(\) - 0\.06 \* S\.speed, key: S\.key, speed: S\.speed,", 1),
    ("static/app.js", r"\+  const rec = \{ mr, chunks: \[\], start: cur\(\) - 0\.06 \* S\.speed, songId: S\.song\.id, key: S\.key, speed: S\.speed,", 1),
    ("static/app.js", r'-    const res = await api\(`/api/songs/\$\{S\.song\.id\}/takes`, \{ method: "POST", body: fd \}\);', 1),
    ("static/app.js", r"\+    // 上傳到錄音當時的那首（錄音中切歌時 S\.song 已經換了）", 1),
    ("static/app.js", r'\+    const res = await api\(`/api/songs/\$\{r\.songId\}/takes`, \{ method: "POST", body: fd \}\);', 1),
    ("static/app.js", r"-    await refreshTakes\(res\.id\);", 1),
    ("static/app.js", r"\+    await refreshTakes\(S\.song\?\.id === r\.songId \? res\.id : undefined\);", 1),
    ("static/app.js", r"-  const song = await api\(`/api/songs/\$\{S\.song\.id\}`\);", 1),
    ("static/app.js", r"\+  const sid = S\.song\.id;", 2),
    ("static/app.js", r"\+  const song = await api\(`/api/songs/\$\{sid\}`\);", 1),
    ("static/app.js", r"\+  if \(S\.song\?\.id !== sid\) return;   // 等回應時切歌了：不要把上一首的清單畫上去", 1),
    ("static/app.js", r"-    const r = await api\(`/api/songs/\$\{S\.song\.id\}/takes/\$\{id\}/rescore`, \{ json: \{\} \}\);", 1),
    ("static/app.js", r"\+    const sid = S\.song\.id;", 1),
    ("static/app.js", r"\+    const r = await api\(`/api/songs/\$\{sid\}/takes/\$\{id\}/rescore`, \{ json: \{\} \}\);", 1),
    ("static/app.js", r"\+    if \(S\.song\?\.id !== sid\) return;   // 評分期間切歌了：不要用新的歌查舊的錄音", 1),
    ("static/app.js", r"-  const t = await api\(`/api/songs/\$\{S\.song\.id\}/takes/\$\{id\}`\);", 1),
    ("static/app.js", r"\+  const t = await api\(`/api/songs/\$\{sid\}/takes/\$\{id\}`\);", 1),
    ("static/app.js", r"\+  if \(S\.song\?\.id !== sid\) return;   // 等回應時切歌了", 1),
    ("static/app.js", r"-    const r = await fetch\(`/api/songs/\$\{S\.song\.id\}/takes/\$\{id\}/audio`\);", 1),
    ("static/app.js", r"-    S\.takeBuf = await ac\(\)\.decodeAudioData\(await r\.arrayBuffer\(\)\);", 1),
    ("static/app.js", r"\+    const r = await fetch\(`/api/songs/\$\{sid\}/takes/\$\{id\}/audio`\);", 1),
    ("static/app.js", r"\+    const buf = await ac\(\)\.decodeAudioData\(await r\.arrayBuffer\(\)\);", 1),
    ("static/app.js", r"\+    if \(S\.song\?\.id !== sid\) return;", 1),
    ("static/app.js", r"\+    S\.takeBuf = buf;", 1),
    ("static/app.js", r"\+  if \(S\.song\?\.id !== sid\) return;   // 音訊載入失敗也一樣：不要拿這次錄音的位置去移動新的那首", 1),
    # installer/build.sh：程式拆到 leihu/ 要一起打包（3.19）；-INPUTCHARSET UTF8、LEIHU_TEST 建測試版（3.14、3.16）；逐行原字比對、限次數
    ("installer/build.sh", r"\+mkdir -p payload/leihu/web payload/leihu/core && cp \.\./leihu/\*\.py payload/leihu/ && cp \.\./leihu/web/\*\.py payload/leihu/web/ && cp \.\./leihu/core/\*\.py payload/leihu/core/", 1),
    ("installer/build.sh", r"-LANG=C\.UTF-8 LC_ALL=C\.UTF-8 makensis -V2 leihu\.nsi", 1),
    ("installer/build.sh", r"\+# -INPUTCHARSET UTF8：leihu\.nsi 是不含 BOM 的 UTF-8；Windows 版 makensis 不指定時用系統的 ANSI 編碼讀（Bad text encoding）", 1),
    ("installer/build.sh", r"\+# LEIHU_TEST=1：建測試版（名稱、安裝位置、登錄檔和正式版分開，見 leihu\.nsi 的 TEST_BUILD）", 1),
    ("installer/build.sh", r'\+DEFS=""', 1),
    ("installer/build.sh", r'\+if \[ "\$\{LEIHU_TEST:-\}" = "1" \]; then DEFS="-DTEST_BUILD"; fi', 1),
    ("installer/build.sh", r"\+LANG=C\.UTF-8 LC_ALL=C\.UTF-8 makensis -V2 -INPUTCHARSET UTF8 \$DEFS leihu\.nsi", 1),
    # 第 7 批 7b-1：伺服器讀音訊直接用 soxr，寫進依賴清單（batch7b-plan.md 3.2）
    ("requirements.txt", r"\+soxr", 1),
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
    # 2.3.6 同步後的審查（2026-12-02）：app.js 的 reloadLyrState 回應回來時已經切歌就不套（第 3 項）；
    # install.ps1 的 Get-File 下載失敗清掉暫存檔（第 15 項）；逐行原字比對、限次數
    ("setup/install.ps1", r'-    catch \{ Say "  下載失敗（第 \$i 次）：\$\(\$_\.Exception\.Message\)"; Start-Sleep -Seconds 3 \}', 1),
    ("setup/install.ps1", r"\+    catch \{", 1),
    ("setup/install.ps1", r"\+      Remove-Item -LiteralPath \$part -Force -ErrorAction SilentlyContinue   # fork（2\.3\.6 審查）：不留半個暫存檔", 1),
    ("setup/install.ps1", r'\+      Say "  下載失敗（第 \$i 次）：\$\(\$_\.Exception\.Message\)"; Start-Sleep -Seconds 3', 1),
    ("static/app.js", r"-  const lyr = await api\(`/api/songs/\$\{S\.song\.id\}/lyrics`\);", 1),
    ("static/app.js", r'\+\ \ const\ sid\ =\ S\.song\?\.id,\ gen\ =\ libGen;', 1),   # 2.4.2 同步：加 libGen
    ("static/app.js", r"\+  if \(!sid\) return;", 1),
    ("static/app.js", r"\+  const lyr = await api\(`/api/songs/\$\{sid\}/lyrics`\);", 1),
    ("static/app.js", r'\+\ \ if\ \(S\.song\?\.id\ !==\ sid\ \|\|\ libGen\ !==\ gen\)\ return;\ \ \ //\ fork（2\.3\.6\ 審查）：等回應時切歌了，不要把上一首的歌詞狀態蓋到這首（2\.4\.2\ 同步：接用了別的歌曲庫也一樣）', 1),
    # 降記憶體第 1 批：分享試聽的快取鍵含歌曲（換歌同 KEY 播到上一首伴奏）、關掉分享和換歌時放掉試聽音訊；逐行原字比對、限次數
    ("static/app.js", r"-  S\.bufs = \{\}; S\.dur = 0;   // 上一首的音訊先清掉：新的這首還沒載好（或載入失敗）時按播放，不會播到上一首", 1),
    ("static/app.js", r"\+  S\.bufs = \{\}; S\.guide = null; S\.dur = 0;   // 上一首的音訊先清掉：新的這首還沒載好（或載入失敗）時按播放，不會播到上一首", 1),
    ("static/app.js", r'\+  \$\("#sh-close"\)\.click\(\);   // 分享的是上一首的錄音：關掉、放掉試聽音訊，載入中的試聽也作廢（遠端、快捷鍵、待唱清單換歌時視窗可能開著）', 1),
    ("static/app.js", r"-    const key = `\$\{r\.key\}:\$\{r\.speed\}`;", 1),
    ("static/app.js", r"\+    const key = `\$\{S\.song\.id\}:\$\{r\.key\}:\$\{r\.speed\}`;   // 含歌曲：換歌後同 KEY／速度不能沿用上一首的伴奏", 1),
    ("static/app.js", r"-      SH\.bufs = \{ key, back: same \? S\.bufs\.back : await fetchBuf\(r\.back\), inst: same \? S\.bufs\.inst : await fetchBuf\(r\.inst\) \};", 1),
    ("static/app.js", r"\+      const back = same \? S\.bufs\.back : await fetchBuf\(r\.back\), inst = same \? S\.bufs\.inst : await fetchBuf\(r\.inst\);", 1),
    ("static/app.js", r"\+      if \(req !== SH\.req\) return;   // 載入中關掉分享：不要再把音訊放回 SH\.bufs", 1),
    ("static/app.js", r"\+      SH\.bufs = \{ key, back, inst \};", 1),
    ("static/app.js", r"-    SH\.bufs\.vocal = await fetchBuf\(r\.vocal\);", 1),
    ("static/app.js", r"\+    const vocal = await fetchBuf\(r\.vocal\);", 1),
    ("static/app.js", r"\+    SH\.bufs\.vocal = vocal;", 1),
    ("static/app.js", r'-\$\("#sh-close"\)\.onclick = \(\) => \{ shStop\(\); SH\.req\+\+; \$\("#share"\)\.hidden = true; \};', 1),
    ("static/app.js", r'\+\$\("#sh-close"\)\.onclick = \(\) => \{ shStop\(\); SH\.req\+\+; SH\.bufs = \{\}; \$\("#share"\)\.hidden = true; \};   // 放掉試聽音訊', 1),
    # 省記憶體模式（low_memory）：設定頁的開關，讀取、儲存各一行；逐行原字比對、限次數
    ("static/app.js", r'\+  \$\("#cfg-lowmem"\)\.checked = !!cfg\.low_memory;   // fork：省記憶體模式', 1),
    ("static/app.js", r'\+      low_memory: \$\("#cfg-lowmem"\)\.checked,   // fork：省記憶體模式', 1),
    ("static/index.html", r'\+      <label class="row"><input id="cfg-lowmem" type="checkbox"> 省記憶體模式（電腦記憶體不夠時打開）：分離稍慢；'
                          r'沒有 NVIDIA 顯示卡時歌詞辨識比較快，但難唱的歌可能漏幾句</label>', 1),
    # 2.4.0 同步後審查：選單的 Esc 改掛在 document（點按鈕打開後焦點在按鈕上）；暫停時佇列列不藏，才能展開排隊清單
    ("static/app.js", r'-  \$\(pop\)\.addEventListener\("keydown", e => \{ if \(e\.key === "Escape"\) \{ closePops\(\); \$\(btn\)\.focus\(\); \} \}\);', 1),
    ("static/app.js", r"\+// fork（2\.4\.0 審查）：點按鈕打開後焦點還在按鈕上，Esc 掛在選單上收不到；改掛在 document", 1),
    ("static/app.js", r'\+document\.addEventListener\("keydown", e => \{', 2),   # F15 的 Esc 多 1 行
    ("static/app.js", r'\+  const open = e\.key === "Escape" && POPS\.find\(\(\[, pop\]\) => !\$\(pop\)\.hidden\);', 1),
    ("static/app.js", r"\+  if \(open\) \{ closePops\(\); \$\(open\[0\]\)\.focus\(\); \}", 1),
    ("static/app.js", r"\+\}\);", 2),   # F15 的 Esc 多 1 行
    ("static/app.js", r'-  \$\("#jobs-bar"\)\.hidden = paused \|\| !proc\.length;', 1),
    ("static/app.js", r'\+  \$\("#jobs-bar"\)\.hidden = !proc\.length;   // fork（2\.4\.0 審查）：暫停時也留著，才能展開、整理排隊清單；「全部暫停」在顯示卡備援那段藏', 1),
    # b3999f7 效能審查 #4：逐句調整視窗關掉後清掉 owner，tpSync 跟著停；沒回應的次數放進 TP，重開時歸零
    ("static/app.js", r"-const TP = \{ owner: null, seq: -1, polling: false, lines: \"\", sent: null, last: 0, busy: false \};", 1),
    ("static/app.js", r"\+const TP = \{ owner: null, seq: -1, polling: false, lines: \"\", sent: null, last: 0, busy: false, idle: 0 \};", 1),
    ("static/app.js", r'-  TP\.lines = ""; TP\.sent = null;', 1),
    ("static/app.js", r'\+  TP\.lines = ""; TP\.sent = null; TP\.idle = 0;', 1),
    ("static/app.js", r"-  let idle = 0;", 1),
    ("static/app.js", r"-      if \(r\.alive \|\| r\.cmds\.length\) idle = 0; else if \(\+\+idle > 4\) break;   // 視窗關掉約一分鐘後停止", 1),
    ("static/app.js", r"\+      if \(r\.alive \|\| r\.cmds\.length\) TP\.idle = 0; else if \(\+\+TP\.idle > 4\) \{ TP\.owner = null; break; \}"
                      r"   // 視窗關掉約一分鐘後停止，tpSync 也跟著停（fork）", 1),
    # review-refactor-dimensions.md S1：接用的歌曲庫裡錄音的 key、offset 不可信，轉成數字才放進 innerHTML
    ("static/app.js", r'\-\ \ \ \ el\.innerHTML\ =\ `<div><div\ class="sub">\$\{when\}・KEY\ \$\{t\.key\ >\ 0\ \?\ "\+"\ :\ ""\}\$\{t\.key\}・\$\{Math\.round\(t\.speed\ \*\ 100\)\}%・\$\{fmt\(t\.duration\ \|\|\ 0,\ 0\)\}</div>', 1),
    ("static/app.js", r'\+\ \ \ \ el\.innerHTML\ =\ `<div><div\ class="sub">\$\{when\}・KEY\ \$\{t\.key\ >\ 0\ \?\ "\+"\ :\ ""\}\$\{Number\(t\.key\)\}・\$\{Math\.round\(t\.speed\ \*\ 100\)\}%・\$\{fmt\(t\.duration\ \|\|\ 0,\ 0\)\}</div>', 1),
    ("static/app.js", r'\-\ \ box\.innerHTML\ =\ khHtml\ \+\ `<div\ class="hint">命中率是落在原唱\ ±50\ 音分內的比例（換音時早晚\ 0\.1\ 秒內都算對）。已自動對齊\ \$\{t\.offset\ >\ 0\ \?\ "\+"\ :\ ""\}\$\{t\.offset\}s\ 的錄音延遲\$\{t\.octave\ \?\ "，並換算八度"\ :\ ""\}。</div>', 1),
    ("static/app.js", r'\+\ \ box\.innerHTML\ =\ khHtml\ \+\ `<div\ class="hint">命中率是落在原唱\ ±50\ 音分內的比例（換音時早晚\ 0\.1\ 秒內都算對）。已自動對齊\ \$\{t\.offset\ >\ 0\ \?\ "\+"\ :\ ""\}\$\{Number\(t\.offset\)\}s\ 的錄音延遲\$\{t\.octave\ \?\ "，並換算八度"\ :\ ""\}。</div>', 1),
    # review-refactor-dimensions.md F1、F13：每幀先排下一幀，一次例外不會讓畫面永遠停住；F14：同步請求 5 秒逾時
    ("static/app.js", r"-  requestAnimationFrame\(frame\);", 1),
    ("static/app.js", r"\+  requestAnimationFrame\(frame\);   // fork（F1）：先排下一幀.*", 1),
    ("static/app.js", r'-  fetch\("/api/(timing/state|overlay)", \{ method: "POST", headers: \{ "Content-Type": "application/json" \}, body: JSON\.stringify\(body\) \}\)', 2),
    ("static/app.js", r'\+  fetch\("/api/(timing/state|overlay)", \{ method: "POST", headers: \{ "Content-Type": "application/json" \}, body: JSON\.stringify\(body\), signal: AbortSignal\.timeout\?\.\(5000\) \}\)   // fork（F14）.*', 2),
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
    ("static/app.js", r'\+//\ fork（F4）：工作列沿用同一個節點、只更新會變的部分；原本每秒清空重建，按到一半的點擊會被丟掉、鍵盤焦點掉回\ body', 1),
    ("static/app.js", r'\+const\ JOBEL\ =\ new\ Map\(\);\ \ \ //\ 工作\ id\ →\ 畫面上的那一列', 1),
    ("static/app.js", r'\+function\ syncChildren\(box,\ els\)\ \{\ \ \ //\ 只動有變的位置：沒變的節點留在原地', 1),
    ("static/app.js", r'\+\ \ for\ \(const\ c\ of\ \[\.\.\.box\.children\]\)\ if\ \(!els\.includes\(c\)\)\ c\.remove\(\);', 1),
    ("static/app.js", r'\+\ \ els\.forEach\(\(el,\ i\)\ =>\ \{\ if\ \(box\.children\[i\]\ !==\ el\)\ box\.insertBefore\(el,\ box\.children\[i\]\ \|\|\ null\);\ \}\);', 1),
    ("static/app.js", r'\+function\ jobFill\(el,\ j\)\ \{', 1),
    ("static/app.js", r'\+\ \ const\ pct\ =\ Math\.round\(j\.progress\ \*\ 100\)\ \+\ "%";', 1),
    ("static/app.js", r'\+\ \ \$\("\.num",\ el\)\.textContent\ =\ j\.status\ ===\ "error"\ \?\ ""\ :\ pct;', 1),
    ("static/app.js", r'\+\ \ \$\("\.meter\ i",\ el\)\.style\.width\ =\ pct;', 1),
    ("static/app.js", r'\+\ \ const\ stop\ =\ \$\("\.job\-stop",\ el\);', 1),
    ("static/app.js", r'\+\ \ if\ \(stop\)\ stop\.disabled\ =\ /停止中/\.test\(j\.step\ \|\|\ ""\);', 1),
    ("static/app.js", r'\+\ \ \$\("\.lbl",\ el\)\.textContent\ =\ `\$\{j\.status\ ===\ "queued"\ \&\&\ j\.order\ !=\ null\ \?\ `\#\$\{j\.order\ \+\ 1\}\ `\ :\ ""\}\$\{j\.label\ ===\ "compact"\ \?\ "整理歌曲檔案"\ :\ j\.kind\ ===\ "storage"\ \?\ "搬移歌曲庫"\ :\ songTitle\(j\.song\)\}：\$\{j\.status\ ===\ "queued"\ \?\ "排隊中"\ :\ j\.step\}`;', 1),
    ("static/app.js", r'\+\ \ if\ \(j\.error\)\ \$\("\.err",\ el\)\.textContent\ =\ j\.error;', 1),
    ("static/app.js", r'\-\ \ const\ box\ =\ \$\("\#jobs"\);', 1),
    ("static/app.js", r'\-\ \ box\.innerHTML\ =\ "";', 1),
    ("static/app.js", r'\+\ \ const\ box\ =\ \$\("\#jobs"\),\ els\ =\ \[\];\ \ \ //\ fork（F4）：先收集，最後只動有變的位置', 1),
    ("static/app.js", r'\+\ \ \ \ const\ shape\ =\ j\.status\ \+\ \(j\.error\ \?\ ":e"\ :\ ""\);\ \ \ //\ fork（F4）：狀態沒變就沿用同一列（按鈕、錯誤訊息的位置都一樣）', 1),
    ("static/app.js", r'\+\ \ \ \ const\ old\ =\ JOBEL\.get\(j\.id\);', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(old\ \&\&\ old\.dataset\.shape\ ===\ shape\)\ \{\ jobFill\(old,\ j\);\ els\.push\(old\);\ continue;\ \}', 1),
    ("static/app.js", r'\+\ \ \ \ el\.dataset\.shape\ =\ shape;\ JOBEL\.set\(j\.id,\ el\);', 1),
    ("static/app.js", r'\-\ \ \ \ \ \ stop\.disabled\ =\ /停止中/\.test\(j\.step\ \|\|\ ""\);', 1),
    ("static/app.js", r'\-\ \ \ \ \$\("\.lbl",\ el\)\.textContent\ =\ `\$\{j\.status\ ===\ "queued"\ \&\&\ j\.order\ !=\ null\ \?\ `\#\$\{j\.order\ \+\ 1\}\ `\ :\ ""\}\$\{j\.label\ ===\ "compact"\ \?\ "整理歌曲檔案"\ :\ j\.kind\ ===\ "storage"\ \?\ "搬移歌曲庫"\ :\ songTitle\(j\.song\)\}：\$\{j\.status\ ===\ "queued"\ \?\ "排隊中"\ :\ j\.step\}`;', 1),
    ("static/app.js", r'\-\ \ \ \ if\ \(j\.error\)\ \$\("\.err",\ el\)\.textContent\ =\ j\.error;', 1),
    ("static/app.js", r'\-\ \ \ \ box\.appendChild\(el\);', 2),
    ("static/app.js", r'\+\ \ \ \ jobFill\(el,\ j\);', 1),
    ("static/app.js", r'\+\ \ \ \ els\.push\(el\);', 2),
    ("static/app.js", r'\-\ \ \ \ box\.appendChild\(more\);', 1),
    ("static/app.js", r'\+\ \ \ \ els\.push\(more\);', 1),
    ("static/app.js", r'\+\ \ syncChildren\(box,\ els\);\ \ \ //\ fork（F4）', 1),
    ("static/app.js", r'\+\ \ for\ \(const\ \[id,\ el\]\ of\ JOBEL\)\ if\ \(!els\.includes\(el\)\)\ JOBEL\.delete\(id\);', 1),
    ("static/app.js", r'\-function\ frame\(\)\ \{', 1),
    ("static/app.js", r'\-\ \ requestAnimationFrame\(frame\);\ \ \ //\ fork（F1）：先排下一幀：中間任何一步丟一次例外，畫面、A\-B\ 循環、歌曲結束偵測、直播歌詞同步都不會停住', 1),
    ("static/app.js", r'\+//\ fork（F2）：歌曲結束、A\-B\ 循環、直播歌單、預先準備下一首、直播歌詞同步不能只靠畫面更新：視窗被蓋住時畫面更新會暫停，啟動時另外每\ 250\ ms\ 跑一次', 1),
    ("static/app.js", r'\+function\ playbackTick\(\)\ \{', 1),
    ("static/app.js", r'\-\ \ micFrame\(\);', 1),
    ("static/app.js", r'\+function\ frame\(\)\ \{', 1),
    ("static/app.js", r'\+\ \ requestAnimationFrame\(frame\);\ \ \ //\ fork（F1）：先排下一幀：中間任何一步丟一次例外，畫面、A\-B\ 循環、歌曲結束偵測、直播歌詞同步都不會停住', 1),
    ("static/app.js", r'\+\ \ playbackTick\(\);', 1),
    ("static/app.js", r'\+\ \ micFrame\(\);', 1),
    ("static/app.js", r'\+\ \ if\ \(\$\("\.modal:not\(\[hidden\]\)"\)\)\ return;\ \ \ //\ fork（F3）：對話框開著時不跳歌、不播放', 1),
    ("static/app.js", r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ document\.activeElement\?\.matches\(":is\(button,\ summary,\ \[role=button\]\):focus\-visible"\)\)\ return;\ \ \ //\ fork（F3）：鍵盤移到按鈕上，Space\ 是按那個按鈕；滑鼠點過的照舊播放／暫停', 1),
    ("static/app.js", r'\+setInterval\(playbackTick,\ 250\);\ \ \ //\ fork（F2）', 1),
    ("static/timing.html", r'\-document\.addEventListener\("keydown",\ e\ =>\ \{\ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.tagName\ !==\ "INPUT"\)\ \{\ e\.preventDefault\(\);\ send\(\{\ a:\ "toggle"\ \}\);\ \}\ \}\);', 1),
    ("static/timing.html", r'\+document\.addEventListener\("keydown",\ e\ =>\ \{', 1),
    ("static/timing.html", r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.matches\?\.\(":is\(button,\ summary,\ \[role=button\]\):focus\-visible"\)\)\ return;\ \ \ //\ fork（F3）：鍵盤移到按鈕上，Space\ 是按那個按鈕；滑鼠點過的照舊播放／暫停', 1),
    ("static/timing.html", r'\+\ \ if\ \(e\.code\ ===\ "Space"\ \&\&\ e\.target\.tagName\ !==\ "INPUT"\)\ \{\ e\.preventDefault\(\);\ send\(\{\ a:\ "toggle"\ \}\);\ \}', 1),
    ("static/timing.html", r'\+\}\);', 1),
    # review-refactor-dimensions.md F5：錄音上傳暫時失敗時重試；F11：試聽只留一條更新迴圈；F12：麥克風開啟中不重複開
    ("static/app.js", r'\-\ \ if\ \(!r\.ok\)\ throw\ new\ Error\(\(data\ \&\&\ data\.error\)\ \|\|\ `請求失敗（\$\{r\.status\}）`\);', 1),
    ("static/app.js", r'\+\ \ if\ \(!r\.ok\)\ throw\ Object\.assign\(new\ Error\(\(data\ \&\&\ data\.error\)\ \|\|\ `請求失敗（\$\{r\.status\}）`\),\ \{\ status:\ r\.status\ \}\);\ \ \ //\ fork（F5）：附上狀態碼，呼叫端才分得出伺服器拒絕還是暫時連不上', 1),
    ("static/app.js", r'\+\ \ if\ \(S\.micStarting\)\ return;\ \ \ //\ fork（F12）：開啟中再按一次不開第二條串流（第一條會沒人關，麥克風指示燈一直亮）', 1),
    ("static/app.js", r'\+\ \ S\.micStarting\ =\ true;', 1),
    ("static/app.js", r'\+async\ function\ openMic\(\)\ \{', 1),
    ("static/app.js", r'\-\ \ \ \ \ \ store\.set\("micId",\ ""\);\ \$\("\#mic\-dev"\)\.value\ =\ "";\ return\ startMic\(\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ store\.set\("micId",\ ""\);\ \$\("\#mic\-dev"\)\.value\ =\ "";\ return\ openMic\(\);\ \ \ //\ fork（F12）：startMic\ 還在開啟中，直接重開', 1),
    ("static/app.js", r'\+const\ TAKE_RETRY\ =\ \[3,\ 10,\ 30,\ 60\];\ \ \ //\ fork（F5）：上傳失敗後等幾秒再試', 1),
    ("static/app.js", r'\-\ \ \ \ const\ res\ =\ await\ api\(`/api/songs/\$\{r\.songId\}/takes`,\ \{\ method:\ "POST",\ body:\ fd\ \}\);', 1),
    ("static/app.js", r'\+\ \ \ \ //\ fork（F5）：伺服器暫時連不上或出錯時留著錄音、過一下再傳，不要唱完就沒了；伺服器明確拒絕（4xx）才放棄', 1),
    ("static/app.js", r'\+\ \ \ \ let\ res;', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ try\ \{\ res\ =\ await\ api\(`/api/songs/\$\{r\.songId\}/takes`,\ \{\ method:\ "POST",\ body:\ fd\ \}\);\ break;\ \}', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ catch\ \(e\)\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \}', 1),
    ("static/app.js", r'\+\ \ \ \ \}', 3),   # F15 的「＋」按鈕多 1 行
    ("static/app.js", r'\-\ \ requestAnimationFrame\(shTick\);', 2),
    ("static/app.js", r'\+\ \ cancelAnimationFrame\(SH\.raf\);\ SH\.raf\ =\ requestAnimationFrame\(shTick\);\ \ \ //\ fork（F11）：重播時先取消舊的那條，連按跳轉才不會一按多一條', 1),
    ("static/app.js", r'\+\ \ SH\.raf\ =\ requestAnimationFrame\(shTick\);\ \ \ //\ fork（F11）', 1),
    # review-refactor-dimensions.md F6～F10、F15：讀音補跑、開歌不卡在存歌詞、歌曲清單序號、字型快取、音高偵測前綴和、「＋」按鈕與 Esc
    ("static/app.js", r'\+let\ loadSongsSeq\ =\ 0;\ \ \ //\ fork（F8）：慢的舊回應不能蓋掉新的（例如刪歌後被刪的歌又出現）', 1),
    ("static/app.js", r'\+\ \ const\ seq\ =\ \+\+loadSongsSeq;', 1),
    ("static/app.js", r'\+\ \ if\ \(seq\ !==\ loadSongsSeq\)\ return;', 1),
    ("static/app.js", r'\+\ \ if\ \(e\.key\ !==\ "Escape"\ \|\|\ e\.defaultPrevented\ \|\|\ e\.isComposing\)\ return;\ \ \ //\ isComposing：輸入法組字中按\ Esc\ 是取消組字', 1),
    ("static/app.js", r'\+\ \ const\ top\ =\ \$\$\("\.modal:not\(\[hidden\]\)"\)\.pop\(\);', 1),
    ("static/app.js", '\\+\\ \\ const\\ x\\ =\\ top\\ \\&\\&\\ \\$\\(\'\\[id\\$="\\-close"\\],\\ \\#ytn\\-ok\',\\ top\\);', 1),
    ("static/app.js", r'\+\ \ if\ \(x\ \&\&\ !x\.disabled\)\ \{\ e\.preventDefault\(\);\ x\.click\(\);\ \}', 1),
    ("static/app.js", r'\-\ \ \ \ \ \ openSong\(pick\.id\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ openSong\(pick\.id\)\.catch\(e\ =>\ toast\(e\.message\)\);\ \ \ //\ fork（F15）', 1),
    ("static/app.js", r'\+\ \ \ \ const\ row\ =\ document\.createElement\("div"\);\ \ \ //\ fork（F15）：「＋」改成並排的按鈕（原本是按鈕裡的\ span，鍵盤到不了）', 1),
    ("static/app.js", r'\+\ \ \ \ row\.className\ =\ "live\-row";', 1),
    ("static/app.js", r'\-\ \ \ \ el\.innerHTML\ =\ `<span\ class="t"></span><span\ class="a"></span>\$\{ok\ \?\ `<span\ class="add"\ role="button"\ title="加進待唱清單">＋</span>`\ :\ ""\}`;', 1),
    ("static/app.js", r'\+\ \ \ \ el\.innerHTML\ =\ `<span\ class="t"></span><span\ class="a"></span>`;', 1),
    ("static/app.js", r'\-\ \ \ \ el\.onclick\ =\ e\ =>\ \{', 1),
    ("static/app.js", r'\-\ \ \ \ \ \ if\ \(e\.target\.classList\.contains\("add"\)\)\ \{\ e\.stopPropagation\(\);\ return\ queueAdd\(s\.id\);\ \}', 1),
    ("static/app.js", r'\-\ \ \ \ \ \ openSong\(s\.id\)\.then\(\(\)\ =>\ renderSongs\(\)\);', 1),
    ("static/app.js", r'\-\ \ \ \ \};', 1),
    ("static/app.js", r'\-\ \ \ \ frag\.appendChild\(el\);', 1),
    ("static/app.js", r'\+\ \ \ \ el\.onclick\ =\ \(\)\ =>\ openSong\(s\.id\)\.then\(\(\)\ =>\ renderSongs\(\)\)\.catch\(e\ =>\ toast\(e\.message\)\);\ \ \ //\ fork（F15）：開不起來要說', 1),
    ("static/app.js", r'\+\ \ \ \ row\.appendChild\(el\);', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(ok\)\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ const\ add\ =\ document\.createElement\("button"\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ add\.className\ =\ "add";\ add\.title\ =\ "加進待唱清單";\ add\.textContent\ =\ "＋";', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ add\.setAttribute\("aria\-label",\ `把「\$\{s\.title\}」加進待唱清單`\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ add\.onclick\ =\ \(\)\ =>\ queueAdd\(s\.id\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ row\.appendChild\(add\);', 1),
    ("static/app.js", r'\+\ \ \ \ frag\.appendChild\(row\);', 1),
    ("static/app.js", '\\-\\ \\ \\ \\ \\$\\(\'\\[data\\-a="open"\\]\',\\ el\\)\\.onclick\\ =\\ \\(\\)\\ =>\\ openSong\\(s\\.id\\);', 1),
    ("static/app.js", '\\+\\ \\ \\ \\ \\$\\(\'\\[data\\-a="open"\\]\',\\ el\\)\\.onclick\\ =\\ \\(\\)\\ =>\\ openSong\\(s\\.id\\)\\.catch\\(e\\ =>\\ toast\\(e\\.message\\)\\);\\ \\ \\ //\\ fork（F15）', 1),
    ("static/app.js", r'\-\ \ await\ flushLyrics\(\);\ \ \ //\ 還沒送出的歌詞時間先存好，下面讀到的才是新的', 1),
    ("static/app.js", r'\-\ \ \ \ if\ \(FURI\.busy\)\ return;', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(FURI\.busy\)\ \{\ FURI\.again\ =\ true;\ return;\ \}\ \ \ //\ fork（F6）：上一批還沒回來：記著，做完補跑（例如讀音還沒回來就切歌）', 1),
    ("static/app.js", r'\-\ \ \ \ if\ \(retry\)\ setTimeout\(requestFuri,\ 4000\);', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(FURI\.again\)\ \{\ FURI\.again\ =\ false;\ requestFuri\(\);\ \}\ \ \ //\ fork（F6）', 1),
    ("static/app.js", r'\+\ \ \ \ else\ if\ \(retry\)\ setTimeout\(requestFuri,\ 4000\);', 1),
    ("static/app.js", r'\+let\ nsq\ =\ new\ Float64Array\(4097\);\ \ \ //\ fork（F10）：平方的前綴和', 1),
    ("static/app.js", r'\-\ \ let\ e\ =\ 0;\ for\ \(let\ i\ =\ 0;\ i\ <\ W;\ i\+\+\)\ e\ \+=\ buf\[i\]\ \*\ buf\[i\];', 1),
    ("static/app.js", r'\+\ \ //\ fork（F10）：m（兩段的平方和）改用前綴和直接算，每個\ lag\ 只剩一個乘加（原本三個），結果相同', 1),
    ("static/app.js", r'\+\ \ if\ \(nsq\.length\ <\ W\ \+\ 1\)\ nsq\ =\ new\ Float64Array\(W\ \+\ 1\);', 1),
    ("static/app.js", r'\+\ \ for\ \(let\ i\ =\ 0;\ i\ <\ W;\ i\+\+\)\ nsq\[i\ \+\ 1\]\ =\ nsq\[i\]\ \+\ buf\[i\]\ \*\ buf\[i\];', 1),
    ("static/app.js", r'\+\ \ const\ e\ =\ nsq\[W\];', 1),
    ("static/app.js", r'\-\ \ \ \ let\ r\ =\ 0,\ m\ =\ 0;', 1),
    ("static/app.js", r'\-\ \ \ \ for\ \(let\ j\ =\ 0,\ n\ =\ W\ \-\ t;\ j\ <\ n;\ j\+\+\)\ \{\ const\ a\ =\ buf\[j\],\ b\ =\ buf\[j\ \+\ t\];\ r\ \+=\ a\ \*\ b;\ m\ \+=\ a\ \*\ a\ \+\ b\ \*\ b;\ \}', 1),
    ("static/app.js", r'\+\ \ \ \ let\ r\ =\ 0;', 1),
    ("static/app.js", r'\+\ \ \ \ for\ \(let\ j\ =\ 0,\ n\ =\ W\ \-\ t;\ j\ <\ n;\ j\+\+\)\ r\ \+=\ buf\[j\]\ \*\ buf\[j\ \+\ t\];', 1),
    ("static/app.js", r'\+\ \ \ \ const\ m\ =\ nsq\[W\ \-\ t\]\ \+\ \(e\ \-\ nsq\[t\]\);', 1),
    ("static/app.js", r'\-\ \ g\.font\ =\ "12px\ "\ \+\ getComputedStyle\(document\.body\)\.fontFamily;\ g\.textBaseline\ =\ "middle";', 1),
    ("static/app.js", r'\+\ \ g\.font\ =\ "12px\ "\ \+\ fonts\(\)\.body;\ g\.textBaseline\ =\ "middle";', 1),
    ("static/app.js", r'\+//\ fork（F9）：字型只在切換字型時重讀；每幀讀\ getComputedStyle，又緊接在改畫面之後，會強制重算樣式', 1),
    ("static/app.js", r'\+const\ FONTS\ =\ \{\ key:\ null,\ body:\ "",\ lyric:\ ""\ \};', 1),
    ("static/app.js", r'\+function\ fonts\(\)\ \{', 1),
    ("static/app.js", r'\+\ \ const\ k\ =\ document\.documentElement\.dataset\.font\ \|\|\ "";', 1),
    ("static/app.js", r'\+\ \ if\ \(FONTS\.key\ !==\ k\)\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ FONTS\.key\ =\ k;\ FONTS\.body\ =\ getComputedStyle\(document\.body\)\.fontFamily;', 1),
    ("static/app.js", r'\+\ \ \ \ FONTS\.lyric\ =\ getComputedStyle\(document\.documentElement\)\.getPropertyValue\("\-\-lyric"\);', 1),
    ("static/app.js", r'\+\ \ \}', 1),
    ("static/app.js", r'\+\ \ return\ FONTS;', 1),
    ("static/app.js", r'\-\ \ g\.font\ =\ `\$\{fs\}px\ \$\{getComputedStyle\(document\.documentElement\)\.getPropertyValue\("\-\-lyric"\)\}`;', 1),
    ("static/app.js", r'\+\ \ g\.font\ =\ `\$\{fs\}px\ \$\{fonts\(\)\.lyric\}`;', 1),
    ("static/style.css", r'\+\.live\-row\ \{\ position:\ relative;\ \}\ \ \ /\*\ fork（F15）：「＋」是並排的按鈕\ \*/', 1),
    ("static/style.css", r'\-\.live\-song\ \.add\ \{\ position:\ absolute;\ right:\ 6px;\ top:\ 50%;\ transform:\ translateY\(\-50%\);\ width:\ 24px;\ height:\ 24px;\ border\-radius:\ 6px;', 1),
    ("static/style.css", r'\+\.live\-row\ \.add\ \{\ padding:\ 0;\ position:\ absolute;\ right:\ 6px;\ top:\ 50%;\ transform:\ translateY\(\-50%\);\ width:\ 24px;\ height:\ 24px;\ border\-radius:\ 6px;', 1),
    ("static/style.css", r'\-\.live\-song\ \.add:hover\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink,\ \#fff\);\ \}', 1),
    ("static/style.css", r'\+\.live\-row\ \.add:hover\ \{\ background:\ var\(\-\-accent\);\ color:\ var\(\-\-accent\-ink,\ \#fff\);\ \}', 1),
    # review-refactor-dimensions.md F12、F15 第 1 輪審查：麥克風開啟中換裝置會重開、開啟中再按不處理；輸入法組字中按 Esc 不關對話框
    ("static/app.js", r'\+\ \ if\ \(S\.micStarting\)\ \{\ S\.micRedo\ =\ true;\ return;\ \}\ \ \ //\ fork（F12\ 審查）：開啟中換裝置：開好之後用新的裝置重開', 1),
    ("static/app.js", r'\-\$\("\#mic"\)\.onclick\ =\ \(\)\ =>\ \(S\.mic\ \?\ stopMic\(\)\ :\ startMic\(\)\);', 1),
    ("static/app.js", r'\+\$\("\#mic"\)\.onclick\ =\ \(\)\ =>\ \{', 1),
    ("static/app.js", r'\+\ \ if\ \(S\.micStarting\)\ return;\ \ \ //\ fork（F12\ 審查）：開啟中再按不處理；這時關掉，開到一半的還是會把畫面設成已開啟', 1),
    ("static/app.js", r'\+\ \ S\.mic\ \?\ stopMic\(\)\ :\ startMic\(\);', 1),
    ("static/app.js", r'\+\};', 1),
    ("static/app.js", r'\+\ \ try\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ do\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ S\.micRedo\ =\ false;', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ await\ openMic\(\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ if\ \(S\.micRedo\ \&\&\ S\.mic\)\ stopMic\(\);', 1),
    ("static/app.js", r'\+\ \ \ \ \}\ while\ \(S\.micRedo\);', 1),
    ("static/app.js", r'\+\ \ \}\ finally\ \{\ S\.micStarting\ =\ false;\ \}', 1),
    # d42ad9b..HEAD 審查第 2 輪：開同一首等它的歌詞存完、存歌詞 15 秒逾時；麥克風後備不洗掉新選的；搬移中上傳錄音一直等、提示時間、不留原始取樣
    ("static/app.js", r'\+//\ fork（F15）：對話框按\ Esc\ 關閉：按最上層那個對話框自己的「關閉／取消」，收尾和按按鈕一樣。', 1),
    ("static/app.js", r'\+//\ 最上層看\ DOM\ 順序：會疊在別的對話框上面的，打開時要搬到\ body\ 最後（像\ storage\-dlg）', 1),
    ("static/app.js", r'\+\ \ //\ 還沒送出的歌詞時間先存好，下面讀到的才是新的；fork（F7）：存歌詞卡住時最多等\ 2\ 秒，按了不會沒反應（沒存完的在背景繼續送）。', 1),
    ("static/app.js", r'\+\ \ //\ fork（F7\ 審查）：要開的就是還在存的那首時等存完（每次最多\ 15\ 秒）：不然讀到舊的，改完再存會蓋掉剛才的修改', 1),
    ("static/app.js", r'\+\ \ const\ flush\ =\ flushLyrics\(\);', 1),
    ("static/app.js", r'\+\ \ await\ \(LYR_SAVING\.has\(id\)\ \?\ flush\ :\ Promise\.race\(\[flush,\ new\ Promise\(ok\ =>\ setTimeout\(ok,\ 2000\)\)\]\)\);', 1),
    ("static/app.js", r'\+const\ LYR_SAVING\ =\ new\ Map\(\);\ \ \ //\ fork（F7\ 審查）：每首歌還沒存完的歌詞次數；openSong\ 要開的這首還在存就等它', 1),
    ("static/app.js", r'\+\ \ LYR_SAVING\.set\(p\.id,\ \(LYR_SAVING\.get\(p\.id\)\ \|\|\ 0\)\ \+\ 1\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ //\ fork（F7\ 審查）：15\ 秒沒回應就放棄，後面排著的存檔與開歌才不會一直等', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ await\ api\(`/api/songs/\$\{p\.id\}/lyrics`,\ \{\ method:\ "PUT",\ json:\ \{\ lrc\ \},\ signal:\ AbortSignal\.timeout\?\.\(15000\)\ \}\);', 1),
    ("static/app.js", r'\+\ \ \ \ \}\ catch\ \(e\)\ \{\ toast\(e\.name\ ===\ "TimeoutError"\ \?\ "歌詞存檔沒有回應，可能沒有存到"\ :\ e\.message\);\ \}', 1),
    ("static/app.js", r'\+\ \ \ \ finally\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ const\ n\ =\ LYR_SAVING\.get\(p\.id\)\ \-\ 1;', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ if\ \(n\)\ LYR_SAVING\.set\(p\.id,\ n\);\ else\ LYR_SAVING\.delete\(p\.id\);', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(S\.micRedo\)\ return;\ \ \ //\ fork（F12\ 審查）：開啟中換了裝置：startMic\ 會用新選的重開，不退回系統預設、不洗掉新選的', 1),
    ("static/app.js", r'\+const\ TAKE_MOVE_WAIT\ =\ 30;\ \ \ //\ fork（F5\ 審查）：搬移歌曲庫中（要幾分鐘）每\ 30\ 秒再試，搬完就收，不算次數', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ r\.pcm\ =\ null;\ \ \ //\ fork（F5\ 審查）：等著重傳時只留\ wav\ 的\ Blob，不留原始取樣（5\ 分鐘約\ 60\ MB）', 1),
    ("static/app.js", r'\+\ \ \ \ ch\ =\ null;', 1),
    ("static/app.js", r'\+\ \ \ \ for\ \(let\ i\ =\ 0;\ ;\ \)\ \{', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ const\ why\ =\ e\ instanceof\ TypeError\ \?\ "連不上練唱台"\ :\ e\.message;', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ const\ moving\ =\ e\.status\ ===\ 400\ \&\&\ e\.message\.startsWith\("正在搬移歌曲庫"\);\ \ \ //\ fork（F5\ 審查）：搬移中被擋，搬完就會收', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ if\ \(!moving\ \&\&\ \(i\ >=\ TAKE_RETRY\.length\ \|\|\ \(e\.status\ \&\&\ e\.status\ <\ 500\)\)\)\ throw\ new\ Error\(`錄音沒有存到：\$\{why\}`\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ const\ wait\ =\ moving\ \?\ TAKE_MOVE_WAIT\ :\ TAKE_RETRY\[i\+\+\];', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ toast\(`錄音還沒存到，\$\{wait\}\ 秒後再傳一次（\$\{why\}）`,\ wait\ \*\ 1000\);', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ \ \ await\ new\ Promise\(ok\ =>\ setTimeout\(ok,\ wait\ \*\ 1000\)\);', 1),
    # d42ad9b..HEAD 審查第 4 輪：工作列搬動有焦點的那列後把焦點放回去
    ("static/app.js", r'\+\ \ const\ f\ =\ document\.activeElement;\ \ \ //\ fork（F4\ 審查）：搬動的那列裡有焦點時，搬完放回去（DOM\ 搬動會讓焦點掉回\ body）', 1),
    ("static/app.js", r'\+\ \ if\ \(f\ \&\&\ f\ !==\ document\.activeElement\ \&\&\ box\.contains\(f\)\)\ f\.focus\(\{\ preventScroll:\ true\ \}\);', 1),
    # d42ad9b..774d269 的 Codex CLI 審查：錄音等著重傳時改用了別的歌曲庫就不傳；不另外留著 wav
    ("static/app.js", r'\+//\ fork（Codex\ 審查）：這個視窗接用過幾次別的歌曲庫。錄音等著重傳時變了就不傳：同編號的不一定是同一首', 1),
    ("static/app.js", r'\+//\ shortcut:\ 只認這個視窗做的接用，別的分頁接用時擋不到；要擋得讓伺服器回傳歌曲庫世代、上傳時一起送', 1),
    ("static/app.js", r'\+let\ libGen\ =\ 0;', 1),
    ("static/app.js", r'\+\ \ const\ gen\ =\ libGen;\ \ \ //\ fork（Codex\ 審查）', 1),
    ("static/app.js", r'\-\ \ \ \ const\ wav\ =\ encodeWav\(ch,\ sr\);', 1),
    ("static/app.js", r'\-\ \ \ \ fd\.append\("file",\ new\ Blob\(\[wav\],\ \{\ type:\ "audio/wav"\ \}\),\ "take\.wav"\);', 1),
    ("static/app.js", r'\+\ \ \ \ fd\.append\("file",\ new\ Blob\(\[encodeWav\(ch,\ sr\)\],\ \{\ type:\ "audio/wav"\ \}\),\ "take\.wav"\);\ \ \ //\ fork（Codex\ 審查）：不另外留著\ wav，等著重傳時只有\ Blob\ 一份', 1),
    ("static/app.js", r'\+\ \ \ \ \ \ if\ \(libGen\ !==\ gen\)\ throw\ new\ Error\("錄音沒有存到：錄音之後改用了別的歌曲庫"\);', 1),
    ("static/app.js", r'\+\ \ \ \ libGen\+\+;\ \ \ //\ fork（Codex\ 審查）：等著重傳的錄音不再傳', 1),
    # b3999f7..54eba45 的 Codex CLI 全面審查：直播歌單每次最多算 1.5 秒（計時器被節流成每秒一次也算得到）
    ("static/app.js", r'\-\ \ const\ dt\ =\ LIVE\.lastTick\ \?\ Math\.min\(0\.5,\ \(now\ \-\ LIVE\.lastTick\)\ /\ 1000\)\ :\ 0;', 1),
    ("static/app.js", r'\+\ \ //\ fork（Codex\ 全面審查）：上限\ 1\.5\ 秒：視窗藏起來又靜音時計時器每秒才一次，原本的\ 0\.5\ 秒會少算一半；睡眠喚醒的大跳躍照樣不算', 1),
    ("static/app.js", r'\+\ \ const\ dt\ =\ LIVE\.lastTick\ \?\ Math\.min\(1\.5,\ \(now\ \-\ LIVE\.lastTick\)\ /\ 1000\)\ :\ 0;', 1),
    # b3999f7..54eba45 的 Codex CLI 全面審查：Claude 對齊回來時換了歌或歌曲庫就不套用到現在的畫面
    ("static/app.js", r'\+\ \ const\ song\ =\ S\.song,\ gen\ =\ libGen;\ \ \ //\ fork（Codex\ 全面審查）：等回覆期間換了歌或歌曲庫，結果不能套到現在的畫面再存', 1),
    ("static/app.js", r'\-\ \ \ \ const\ r\ =\ await\ api\(`/api/songs/\$\{S\.song\.id\}/claude/align`,\ \{\ json:\ \{\ text\ \}\ \}\);', 1),
    ("static/app.js", r'\+\ \ \ \ const\ r\ =\ await\ api\(`/api/songs/\$\{song\.id\}/claude/align`,\ \{\ json:\ \{\ text\ \}\ \}\);', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(libGen\ !==\ gen\)\ \{\ st\.textContent\ =\ "";\ return\ toast\("對齊結果沒有套用：等待期間改用了別的歌曲庫"\);\ \}', 1),
    ("static/app.js", r'\+\ \ \ \ if\ \(S\.song\?\.id\ !==\ song\.id\)\ \{\ st\.textContent\ =\ "";\ return\ toast\(`「\$\{song\.title\ \|\|\ song\.id\}」對齊完成，已儲存`\);\ \}', 1),
    # 上游 2.4.2 同步的 fork 修正（next-version-plan.md「上游 2.4.2 同步」）：逐字微調視窗換歌、換歌詞時關掉，
    # 歌聲音量依音訊重算，先排下一幀（F1），Space 不搶鍵盤移到的按鈕（F3）；本機對齊每次等待後重查歌與歌曲庫；toast 蓋在視窗上
    ('static/app.js', r'\-\ \ if\ \(FT\.env\ \&\&\ FT\.envSpeed\ ===\ S\.speed\)\ return\ FT\.env;', 1),
    ('static/app.js', r'\+\ \ if\ \(FT\.env\ \&\&\ FT\.envSpeed\ ===\ S\.speed\ \&\&\ FT\.envBuf\ ===\ b\)\ return\ FT\.env;\ \ \ //\ fork（2\.4\.2\ 同步）：換歌後同速度也要重算', 1),
    ('static/app.js', r'\-\ \ FT\.env\ =\ env;\ FT\.envSpeed\ =\ S\.speed;', 1),
    ('static/app.js', r'\+\ \ FT\.env\ =\ env;\ FT\.envSpeed\ =\ S\.speed;\ FT\.envBuf\ =\ b;', 1),
    ('static/app.js', r'\-function\ ftLoopFrame\(\)\ \{\ ftDraw\(\);\ if\ \(!\$\("\#ft"\)\.hidden\)\ FT\.raf\ =\ requestAnimationFrame\(ftLoopFrame\);\ \}', 1),
    ('static/app.js', r'\+function\ ftLoopFrame\(\)\ \{\ if\ \(!\$\("\#ft"\)\.hidden\)\ FT\.raf\ =\ requestAnimationFrame\(ftLoopFrame\);\ ftDraw\(\);\ \}\ \ \ //\ fork（F1）：先排下一幀，畫一次出錯不會整個停住', 1),
    ('static/app.js', r'\+\ \ if\ \(k\ ===\ "Space"\ \&\&\ document\.activeElement\?\.matches\(":is\(button,\ summary,\ \[role=button\]\):focus\-visible"\)\)\ return;\ \ \ //\ fork（F3）：鍵盤移到按鈕上，Space\ 是按那個按鈕', 1),
    ('static/app.js', r'\+\ \ if\ \(!\$\("\#ft"\)\.hidden\)\ closeFineTune\(\);\ \ \ //\ fork（2\.4\.2\ 同步）：逐字微調視窗開著時換歌，先關掉（還原的循環點下面會清掉）', 1),
    ('static/app.js', r'\+\ \ if\ \(!\$\("\#ft"\)\.hidden\)\ closeFineTune\(\);\ \ \ //\ fork（2\.4\.2\ 同步）：整份歌詞換掉（對齊、套用候選完成）時，微調視窗的句子編號就不對了', 1),
    ('static/app.js', r'\-\ \ const\ sid\ =\ S\.song\.id;', 1),
    ('static/app.js', r'\+\ \ const\ sid\ =\ S\.song\.id,\ gen\ =\ libGen;\ \ \ //\ fork（2\.4\.2\ 同步）：每次等待後都要還是同一首、同一個歌曲庫，才套用、自動存檔', 1),
    ('static/app.js', r'\+\ \ const\ here\ =\ \(\)\ =>\ S\.song\?\.id\ ===\ sid\ \&\&\ libGen\ ===\ gen;', 1),
    ('static/app.js', r'\-\ \ \ \ await\ waitJob\(job,\ j\ =>\ \(st\.textContent\ =\ j\.step\ \|\|\ "本機對齊中…"\)\);', 1),
    ('static/app.js', r'\-\ \ \ \ if\ \(!S\.song\ \|\|\ S\.song\.id\ !==\ sid\)\ return;', 1),
    ('static/app.js', r'\+\ \ \ \ await\ waitJob\(job,\ j\ =>\ \{\ if\ \(here\(\)\)\ st\.textContent\ =\ j\.step\ \|\|\ "本機對齊中…";\ \}\);', 1),
    ('static/app.js', r'\+\ \ \ \ if\ \(!here\(\)\)\ return;', 2),
    ('static/app.js', r'\+\ \ \ \ if\ \(!lyr\ \|\|\ !here\(\)\)\ return;', 1),
    ('static/app.js', r'\-\ \ \}\ catch\ \(e\)\ \{\ st\.textContent\ =\ e\.cancelled\ \?\ "已取消"\ :\ e\.message;\ \}', 1),
    ('static/app.js', r'\+\ \ \}\ catch\ \(e\)\ \{\ if\ \(here\(\)\)\ st\.textContent\ =\ e\.cancelled\ \?\ "已取消"\ :\ e\.message;\ \}', 1),
    ('static/style.css', r'\-\ \ position:\ fixed;\ left:\ 50%;\ bottom:\ 20px;\ transform:\ translateX\(\-50%\);\ z\-index:\ 30;', 1),
    ('static/style.css', r'\+\ \ position:\ fixed;\ left:\ 50%;\ bottom:\ 20px;\ transform:\ translateX\(\-50%\);\ z\-index:\ 70;\ \ \ /\*\ fork（2\.4\.2\ 同步）：蓋在逐字微調視窗（\.ft\ 60）上面，存檔失敗看得到\ \*/', 1),
    # Codex 審查（2.4.2 同步後）：逐字微調視窗把英文詞移到上一句／下一句時保留空白（上游 8f4f4ff）；逐行原字比對、限次數
    ("static/app.js", r'\+const\ ftNeedSp\ =\ \(a,\ b\)\ =>\ !\[a,\ b\]\.some\(u\ =>\ new\ RegExp\(`\[\$\{CJK\}\]`\)\.test\(u\.c\)\ \|\|\ isPunct\(u\.c\)\);\ \ \ //\ fork（2\.4\.2\ 同步）：兩邊都是英文等的詞才隔空白', 1),
    ("static/app.js", r'\-\ \ if\ \(dir\ <\ 0\)\ \{\ const\ lastU\ =\ o\.chars\[o\.chars\.length\ \-\ 1\];\ if\ \(lastU\)\ lastU\.sp\ =\ false;\ o\.chars\.push\(\{\ \.\.\.u,\ sp:\ false\ \}\);\ \}', 1),
    ("static/app.js", r'\-\ \ else\ \{\ o\.chars\.unshift\(\{\ \.\.\.u,\ sp:\ false\ \}\);\ \}', 1),
    ("static/app.js", r'\+\ \ if\ \(dir\ <\ 0\)\ \{\ const\ lastU\ =\ o\.chars\[o\.chars\.length\ \-\ 1\];\ if\ \(lastU\)\ lastU\.sp\ =\ ftNeedSp\(lastU,\ u\);\ o\.chars\.push\(\{\ \.\.\.u,\ sp:\ false\ \}\);\ \}\ \ \ //\ fork：英文詞移過去不黏在一起', 1),
    ("static/app.js", r'\+\ \ else\ \{\ const\ first\ =\ o\.chars\[0\];\ o\.chars\.unshift\(\{\ \.\.\.u,\ sp:\ !!first\ \&\&\ ftNeedSp\(u,\ first\)\ \}\);\ \}', 1),
    # sub agent 審查第 1 輪（2.4.2 同步後）：關掉逐字微調視窗時放掉歌聲音量快取抓著的音訊；逐行原字比對、限次數
    ("static/app.js", r'\+\ \ FT\.env\ =\ FT\.envBuf\ =\ null;\ \ \ //\ fork（2\.4\.2\ 同步）：放掉歌聲音量快取抓著的音訊，換歌清掉\ S\.bufs\ 後上一首才真的釋放', 1),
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
TOOL_PATHS = ("--", "tests", ":!tests/contract/snapshots", ":!tests/numeric/baselines", ":!tests/perf/baselines",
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
    """摘要在本機的完整版：tests/private/baselines/<numeric|perf>/<同一個檔名>。"""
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
