# 上游前端改動的判斷紀錄

做法見 `UPSTREAM-SYNC.md`。結論：**已有**／**移植**／**不要**；還沒決定的寫「待決定」。

後端：這個分支的後端還是 v2.3.5。上游 2.3.6～2.4.2 的後端改動在 `claude/sync-upstream-2.4.2` 分支，而且那邊的後端已拆成 `leihu/` 套件（例如 `leihu/core/lyrics_search.py` 的 `dismiss_notes`、`is_info_note`，`leihu/core/voice_align.py` 的 `align_lines_to_words`、`local_align_job`，`leihu/core/separation.py` 的 `auto_group_old`，路由在 `leihu/web/library.py`、`leihu/web/lyrics.py`），和這個分支的 `app.py`／`pipeline.py` 結構不同。標「要後端」的項目，要等那個分支合進來，或一併移植。

## v2.3.5 → v2.4.2（2026-12-12 判斷）

| 上游版本 | 上游 commit | 內容 | 類型 | 結論 | 新前端要動的地方／證據 | 要後端 | 大小 |
|---|---|---|---|---|---|---|---|
| 2.3.6 | bf3f34f | 版號、logo 一行、help.html | 版號／文案 | 不要（版號由 `/api/status` 帶） | — | — | — |
| 2.4.0 | 96eea6f | 播放列分兩排（`.transport2`） | 新功能 | 移植 | `PracticeView.vue`；CSS 放 `src/styles/upstream-240.css`（舊前端還在用 `static/style.css`） | 否 | 中 |
| 2.4.0 | 96eea6f | 「顯示 ▾」「⋯」「歌曲庫⋯」彈出選單，旋律、假名、歌詞待修等收進選單 | 新功能 | 移植 | `PracticeView.vue`、`LibView.vue`；開關狀態放 `lib/pops.ts`（同時只開一個，點外面或 Esc 收起） | 否 | 中 |
| 2.4.0 | 96eea6f | 「調整歌詞」按鈕，打開才顯示歌詞微調列（store `adjRow`，直播固定顯示） | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | A、B、取消循環合成一顆 `#loop-btn` | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 聲音模式分段鈕（原曲／卡拉OK／練唱） | 新功能 | 移植 | `PracticeView.vue`，沿用 PRESETS | 否 | 小 |
| 2.4.0 | 96eea6f, 9b4d245 | 歌曲列：編輯、刪除獨立按鈕，下拉只剩「重新分離…」（高品質／合唱歌／改回一般歌），`#rp-dlg`；舊歌說明裡「重新處理 → 只重新辨識歌詞」改寫 | 新功能 | 移植（9b4d245 的最終版） | `SongRow.vue`、新 `ReprocessDialog.vue`、`PracticeView.vue` 的 `#lyr-rp` | 否 | 中 |
| 2.4.0 | 96eea6f | 處理佇列：排隊中的歌預設收起，「展開排隊清單（N 首）」 | 新功能 | 移植 | `JobsList.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 「關於開發者」頁籤移到設定裡（`#cfg-about`） | 新功能 | 移植 | `App.vue`、`SettingsDialog.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 設定：分離品質改成說明方塊，沒顯示卡時提示（`#qual-note`，看 `modules.cuda`） | 新功能 | 移植（只有前端） | `SettingsDialog.vue`：品質選單藏起來、存檔一律送 `auto`；音高模型、模型名稱藏起來但值照存；說明文字先拿掉「處理時會顯示原因」（要後端的 `NO_GPU_NOTE`） | 是（強制 auto、`NO_GPU_NOTE` 在 `pipeline.py`） | 小 |
| 2.4.0 | 96eea6f | 日文假名選單整列 `#kana-row` 隨語言顯示 | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 只能開一個練唱台（Windows 具名互斥鎖） | 新功能 | 待決定 | 不在新前端，`desktop.py` | 是 | 小 |
| 2.4.0 | bcea326 | 「歌詞待修」搬到播放列「調整歌詞」右邊；直播模式才顯示 `#lv-flag` | 新功能 | 移植 | `PracticeView.vue`、CSS | 否 | 小 |
| 2.4.0 | 401d932 | 主唱很多句被分到合音時自動改用合唱模式（使用者選過的不動） | 自動化 | 待決定 | 前端不用動 | 是（`app.py`、`pipeline.py` 的 `auto_group_old`） | 中 |
| 2.4.0 | 330a40a | 版號、help.html | 版號／文案 | 不要 | — | — | — |
| 2.4.1 | 2b390f3 | 歌曲說明加 ✕ 單則收掉；「歌曲庫⋯」加「清除所有說明」 | 新功能 | 移植 | `SongRow.vue`、`LibView.vue` 的 `#notes-clear`；後端一併移植到這個分支的 `app.py`、`pipeline.py`（`dismiss_notes`、`is_info_note`），`notes/dismiss` 沒給 `texts` 時回 400（同 fork 2.4.2 同步分支的修正） | 是（已移植） | 小 |
| 2.4.1 | 2b390f3 | 告知類說明（「已自動…」）用灰字 `.note.info`；打開練唱後自動收掉 | 新功能 | 移植 | `SongRow.vue`；CSS 放 `src/styles/upstream-241.css` | 是（已移植：`GET /api/songs/<id>` 呼叫 `dismiss_notes`） | 小 |
| 2.4.1 | 2b390f3, 96eea6f | Claude 未設定時不顯示右上角 Claude chip | bug 修正 | 移植 | `App.vue` 的 `#claude-chip` 用 `v-if` | 否 | 小 |
| 2.4.1 | c7a8d20 | 版號、help.html | 版號／文案 | 不要 | — | — | — |
| 2.4.2 | 14b2db1, 7e15e06 | 本機逐字對齊（免費）；Claude 對齊改成只判斷每句位置、秒數由程式對準歌聲並回傳 `ratio`；辨識時存逐字時間；對齊演算法修正；`aligned` 來源不顯示「建議找線上歌詞」；對齊後沒有逐字時間的句子標 `autoChars = true` | 新功能＋bug 修正 | 待決定（整包一起做或都不做） | `LyricsPanel.vue`、`lyricsPanel.ts`（`alignLocal`、`afterAlign`）、`SongRow.vue:17` | 是（`POST /api/songs/<id>/align/local`、`claude_align` 改寫，`pipeline.py` 約 250 行） | 大 |
| 2.4.2 | 2237533 | 旋律上的字太擠時往下放，不會被推出畫面 | bug 修正 | 移植 | `engine.ts` 的 `drawCharLyrics` | 否 | 小 |
| 2.4.2 | 7e15e06 | 「這個字對準」（`#lv-char`、九宮格 5） | 新功能 | 待決定（有逐字時間才有用） | `PracticeView.vue`、`lyricsPanel.ts`、`engine.ts` 快捷鍵、`SettingsDialog.vue` 說明 | 否 | 中 |
| 2.4.2 | bf19b65 | 逐字調整拖不動一句的第一個／最後一個字 | bug 修正 | 已有 | `engine.ts:918` 用 `S.lines.indexOf(l)`，修法等效 | 否 | — |
| 2.4.2 | bf19b65 | 逐字調整提示 6 秒後自動收起，點一下也收 | 新功能 | 移植 | `PracticeView.vue`；`static/style.css` 不改（舊前端的提示仍是 `pointer-events: none`），改用行內樣式 | 否 | 小 |
| 2.4.2 | b18d838 | 歌詞文字框平常隱藏逐字時間標記（改字或改時間時自動接回），「顯示逐字時間」勾選 | 新功能 | 待決定 | `LyricsPanel.vue`、`lyricsPanel.ts`（`lrcClean`／`lrcMerge`；不能照搬原版的 `value` setter） | 否 | 中 |
| 2.4.2 | b18d838 | 歌詞文字框搜尋（Enter／Shift+Enter、▲▼、共 N 處） | 新功能 | 待決定 | `LyricsPanel.vue`、`lyricsPanel.ts` | 否 | 小～中 |
| 2.4.2 | 8f4f4ff, bed2936 | 逐字微調視窗（一次看三句、字方塊拖曳、鍵盤微調、移到前後句、循環三句、變速）；只有點上方時間列才跳播放位置 | 新功能 | 待決定 | 新元件（上游約 230 行），`LyricsPanel.vue` 的 `#ft-open`、CSS | 否 | 大 |
| 2.4.2 | bed2936 | 逐字調整模式只有點上方句子列才跳播放位置；提示文案改寫 | bug 修正 | 移植 | `engine.ts` 的 `rollDown`／`rollMove`、`PracticeView.vue` | 否 | 小 |
| 2.4.2 | 9898076 | 版號、help.html | 版號／文案 | 不要 | — | — | — |

初版誤列了「2.4.0 沒設定 Claude 就隱藏歌詞對齊區塊」：96eea6f 的 `c.hidden = !ready` 是右上角 Claude chip，已併入 2.4.1 那列，上表已刪。

2.4.0 設定的「強制 auto」只做了前端：這個分支的後端（v2.3.5 `pipeline.py`）沒有 `NO_GPU_NOTE`，舊設定檔裡的 `high`／`standard` 要等使用者開設定存一次才會改回 `auto`。

`static/help.html` 不在新前端裡，上面各版本的說明文字變動沒有逐項列。
