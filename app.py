"""雷虎練唱台：本機伺服器。執行後用瀏覽器開 http://127.0.0.1:8765

路由和共用狀態在 leihu/web/（依功能分成 Blueprint），這裡只建立 app 和啟動伺服器。
桌面程式（desktop.py）用 `python app.py` 啟動；安裝程式用 `import app; app.VERSION` 檢查程式本體。
契約沙盒（tests/contract/serve_upstream.py）從這個模組替換啟動時的背景工作，所以 main() 用這裡的名稱呼叫。
"""
from __future__ import annotations

import sys
import threading
import webbrowser

import pipeline as P
from leihu import logstamp
from leihu.web import create_app
from leihu.web.background import (
    fix_hui_library,
    hq_prefetch,
    lead_fix_sweep,
    live_light_upgrade,
    loudness_backfill,
    prefetcher,
    queue_saver,
    remove_duet_leftovers,
    restore_queue,
    resume_downloads,
    storage_cleaner,
    twp_fix_library,
    unfinished_sweep,
    watch_parent,
)
from leihu.web.common import HOST, PORT, VERSION

# 以下只給測試讀寫（tests/test_fork_update.py、test_env_overrides.py 等用 app.<名稱>）
from leihu.web.live import SETLIST_DIR, SETLIST_PATH  # noqa: F401
from leihu.web.system import EXTERNAL_URLS  # noqa: F401
from leihu.web.update import _UPDATE_ASSET, UPDATE, _installed_copy, _ver, check_update  # noqa: F401

app = create_app()


def restore():
    """2.4.4：排回上次的佇列要讀整個歌曲庫，放背景做，畫面不用等它。"""
    with P.library_writer():   # fork（69）：搬移、換歌曲庫等排完才開始，不會把舊歌曲庫的工作排進新的
        resume_downloads()
        restore_queue()   # 先排回上次的佇列，queue_saver 才開始存新的


def main():
    logstamp.install()   # fork：app.log 每一行加時間
    try:   # 歌曲庫在沒接上的外接硬碟時照常啟動，設定畫面會提示（library_missing）
        P.ensure_lib()
    except P.UserError as e:
        print(e, flush=True)
    watch_parent()
    if not P.NO_BACKGROUND:
        P.load_song_cache()
        threading.Thread(target=prefetcher, daemon=True, name="prefetch").start()
        threading.Thread(target=loudness_backfill, daemon=True, name="loudness").start()
        threading.Thread(target=live_light_upgrade, daemon=True, name="live-light").start()
        threading.Thread(target=hq_prefetch, daemon=True, name="hq-prefetch").start()
        threading.Thread(target=lead_fix_sweep, daemon=True, name="lead-fix").start()
        threading.Thread(target=restore, daemon=True, name="restore").start()
        threading.Thread(target=queue_saver, daemon=True, name="queue-saver").start()
        threading.Thread(target=unfinished_sweep, daemon=True, name="unfinished").start()
        threading.Thread(target=storage_cleaner, daemon=True, name="storage-cleaner").start()
        threading.Thread(target=remove_duet_leftovers, daemon=True, name="cleanup").start()
        threading.Thread(target=fix_hui_library, daemon=True, name="fix-hui").start()
        threading.Thread(target=twp_fix_library, daemon=True, name="fix-twp").start()
        threading.Thread(target=P.clear_false_recheck, daemon=True, name="recheck").start()
        threading.Thread(target=check_update, daemon=True, name="update").start()
    url = f"http://{HOST}:{PORT}"
    print(f"\n  {P.APP_NAME} Fork {VERSION} 已啟動：{url}\n  關閉這個視窗就會結束程式。\n")
    if "--no-browser" not in sys.argv and not P.spawned("browser", url):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
