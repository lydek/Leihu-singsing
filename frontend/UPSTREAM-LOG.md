# 上游前端改動的判斷紀錄

做法見 `UPSTREAM-SYNC.md`。結論：**已有**／**移植**／**不要**；還沒決定的寫「待決定」。

後端：這個分支從 `origin/refactor` 開，後端已同步到上游 2.4.5（拆成 `leihu/` 套件，加上 fork 的修正），標「要後端」的項目後端都已經有。舊前端（`static/app.js`）已經刪除，下面提到它的是當時的判斷依據。

## v2.3.5 → v2.4.5（2.4.2 以前是 2026-12-12 判斷，之後跟著各版同步判斷）

| 上游版本 | 上游 commit | 內容 | 類型 | 結論 | 新前端要動的地方／證據 | 要後端 | 大小 |
|---|---|---|---|---|---|---|---|
| 2.3.6 | bf3f34f | 版號、logo 一行、help.html | 版號／文案 | 不要（版號由 `/api/status` 帶） | — | — | — |
| 2.4.0 | 96eea6f | 播放列分兩排（`.transport2`） | 新功能 | 移植 | `PracticeView.vue`；樣式在 `static/style.css`（refactor 已有） | 否 | 中 |
| 2.4.0 | 96eea6f | 「顯示 ▾」「⋯」「歌曲庫⋯」彈出選單，旋律、假名、歌詞待修等收進選單 | 新功能 | 移植 | `PracticeView.vue`、`LibView.vue`；開關狀態放 `lib/pops.ts`（同時只開一個，點外面或 Esc 收起） | 否 | 中 |
| 2.4.0 | 96eea6f | 「調整歌詞」按鈕，打開才顯示歌詞微調列（store `adjRow`，直播固定顯示） | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | A、B、取消循環合成一顆 `#loop-btn` | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 聲音模式分段鈕（原曲／卡拉OK／練唱） | 新功能 | 移植 | `PracticeView.vue`，沿用 PRESETS | 否 | 小 |
| 2.4.0 | 96eea6f, 9b4d245 | 歌曲列：編輯、刪除獨立按鈕，下拉只剩「重新分離…」（高品質／合唱歌／改回一般歌），`#rp-dlg`；舊歌說明裡「重新處理 → 只重新辨識歌詞」改寫 | 新功能 | 移植（9b4d245 的最終版） | `SongRow.vue`、新 `ReprocessDialog.vue`、`PracticeView.vue` 的 `#lyr-rp` | 否 | 中 |
| 2.4.0 | 96eea6f | 處理佇列：排隊中的歌預設收起，「展開排隊清單（N 首）」 | 新功能 | 移植 | `JobsList.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 「關於開發者」頁籤移到設定裡（`#cfg-about`） | 新功能 | 移植 | `App.vue`、`SettingsDialog.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 設定：分離品質改成說明方塊，沒顯示卡時提示（`#qual-note`，看 `modules.cuda`） | 新功能 | 移植 | `SettingsDialog.vue`：品質選單藏起來、存檔一律送 `auto`；音高模型、模型名稱藏起來但值照存 | 是（refactor 已有：`leihu/core/separation.py` 的 `NO_GPU_NOTE`） | 小 |
| 2.4.0 | 96eea6f | 日文假名選單整列 `#kana-row` 隨語言顯示 | 新功能 | 移植 | `PracticeView.vue` | 否 | 小 |
| 2.4.0 | 96eea6f | 只能開一個練唱台（Windows 具名互斥鎖） | 新功能 | 已有 | 不在新前端；refactor 的 `desktop.py`（`CreateMutexW`） | 是（refactor 已有） | — |
| 2.4.0 | bcea326 | 「歌詞待修」搬到播放列「調整歌詞」右邊；直播模式才顯示 `#lv-flag` | 新功能 | 移植 | `PracticeView.vue`、CSS | 否 | 小 |
| 2.4.0 | 401d932 | 主唱很多句被分到合音時自動改用合唱模式（使用者選過的不動） | 自動化 | 已有 | 前端不用動 | 是（refactor 已有：`leihu/core/separation.py` 的 `auto_group_old`） | — |
| 2.4.0 | 330a40a | 版號、help.html | 版號／文案 | 不要 | — | — | — |
| 2.4.1 | 2b390f3 | 歌曲說明加 ✕ 單則收掉；「歌曲庫⋯」加「清除所有說明」 | 新功能 | 移植 | `SongRow.vue`、`LibView.vue` 的 `#notes-clear`；後端 refactor 已有（`leihu/web/library.py`、`leihu/core/lyrics_search.py`），`notes/dismiss` 沒給 `texts` 時回 400 | 是（refactor 已有） | 小 |
| 2.4.1 | 2b390f3 | 告知類說明（「已自動…」）用灰字 `.note.info`；打開練唱後自動收掉 | 新功能 | 移植 | `SongRow.vue`；樣式在 `static/style.css`（refactor 已有） | 是（refactor 已有：`GET /api/songs/<id>` 呼叫 `dismiss_notes`） | 小 |
| 2.4.1 | 2b390f3, 96eea6f | Claude 未設定時不顯示右上角 Claude chip | bug 修正 | 移植 | `App.vue` 的 `#claude-chip` 用 `v-if` | 否 | 小 |
| 2.4.1 | c7a8d20 | 版號、help.html | 版號／文案 | 不要 | — | — | — |
| 2.4.2 | 14b2db1, 7e15e06 | 本機逐字對齊（免費）；Claude 對齊改成只判斷每句位置、秒數由程式對準歌聲並回傳 `ratio`；辨識時存逐字時間；對齊演算法修正；`aligned` 來源不顯示「建議找線上歌詞」；對齊後沒有逐字時間的句子標 `autoChars = true` | 新功能＋bug 修正 | 移植 | `LyricsPanel.vue`、`lyricsPanel.ts`（`alignLocal`、`afterAlign`）、`SongRow.vue:17`；後端本分支已有（`leihu/web/lyrics.py`、`leihu/core/voice_align.py`） | 是（本分支已有） | 大 |
| 2.4.2 | 2237533 | 旋律上的字太擠時往下放，不會被推出畫面 | bug 修正 | 移植 | `engine.ts` 的 `drawCharLyrics` | 否 | 小 |
| 2.4.2 | 7e15e06 | 「這個字對準」（`#lv-char`、九宮格 5） | 新功能 | 移植 | `PracticeView.vue`、`lyricsPanel.ts`（`charAdjust`）、`engine.ts` 快捷鍵、`SettingsDialog.vue` 說明 | 否 | 中 |
| 2.4.2 | bf19b65 | 逐字調整拖不動一句的第一個／最後一個字 | bug 修正 | 已有 | `engine.ts:918` 用 `S.lines.indexOf(l)`，修法等效 | 否 | — |
| 2.4.2 | bf19b65 | 逐字調整提示 6 秒後自動收起，點一下也收 | 新功能 | 移植 | `PracticeView.vue`；樣式在 `static/style.css`（refactor 已有） | 否 | 小 |
| 2.4.2 | b18d838 | 歌詞文字框平常隱藏逐字時間標記（改字或改時間時自動接回），「顯示逐字時間」勾選 | 新功能 | 移植 | `LyricsPanel.vue`（`#lrc-view` 用自己的文字，`S.lrc` 從別處改才重畫）、`lyrics.ts` 的 `lrcClean`／`lrcMerge`；`npm test` 檢查 | 否 | 中 |
| 2.4.2 | b18d838 | 歌詞文字框搜尋（Enter／Shift+Enter、▲▼、共 N 處） | 新功能 | 移植 | `LyricsPanel.vue` | 否 | 小～中 |
| 2.4.2 | 8f4f4ff, bed2936 | 逐字微調視窗（一次看三句、字方塊拖曳、鍵盤微調、移到前後句、循環三句、變速）；只有點上方時間列才跳播放位置 | 新功能 | 移植 | `practice/fineTune.ts`、`FineTuneDialog.vue`、`PracticeView.vue` 的 `#ft-open`；含本分支 `static/app.js` 的 fork 修正（換歌／整份歌詞換掉時關閉、歌聲音量快取跟著音訊重算、英文詞跨句隔空白、按鈕上的 Space） | 否 | 大 |
| 2.4.2 | bed2936 | 逐字調整模式只有點上方句子列才跳播放位置；提示文案改寫 | bug 修正 | 移植 | `engine.ts` 的 `rollDown`／`rollMove`、`PracticeView.vue` | 否 | 小 |
| 2.4.2 | 9898076 | 版號、help.html | 版號／文案 | 不要 | — | — | — |
| 2.4.3 | 3f293da, f9b2ff7 | 對齊：句首黏字判斷（只改後端） | bug 修正 | 移植 | 同步 commit（`leihu/core/voice_align.py`） | 否 | — |
| 2.4.3 | e071272 | 照旋律分配字時不用前一句拉長的尾音 | bug 修正 | 移植 | `engine.ts` 的 `distributeChars`；線上歌詞提示在後端 | 否 | 小 |
| 2.4.3 | 1c25f0e | Claude 對齊精準版：進度秒數、說明（`note`）接在狀態後、按鈕提示 | 新功能 | 移植 | `lyricsPanel.ts` 的 `align`、`LyricsPanel.vue`、`HelpPage.vue` | 否 | 小 |
| 2.4.3 | f3b609f | 句子時間比第一個字早 1.5 秒以上時跟著第一個字 | bug 修正 | 移植 | `engine.ts` 的 `followFirstChar`、`autoChars` | 否 | 小 |
| 2.4.3 | dd69c18, e437aee | 手動歌詞保護與自動備份、`back_ranges`（只改後端，沒有介面） | bug 修正＋新功能 | 移植 | 同步 commit；fork 的調整寫在 commit 說明 | 部分（fork 原本只保護辨識期間存的手動版本） | — |
| 2.4.3 | e27cbfa | 強制對齊：逐字微調視窗「下一句需檢查（N）」、沒把握的字紅線和原因、本機對齊完成訊息 | 新功能 | 移植 | `fineTune.ts`、`FineTuneDialog.vue`、`lyricsPanel.ts` 的 `alignLocal` | 否 | 中 |
| 2.4.3 | 3e0edce | 「貼上正確歌詞」框換歌時帶入目前的歌詞 | 新功能 | 移植 | `lyricsPanel.ts` 的 `resetPanel` | 否 | 小 |
| 2.4.3 | 384a4f5 | 對齊、自動分配後不再強制「字在旋律上」；逐字調整只暫時顯示 | 新功能 | 移植 | `PracticeView.vue`（`S.lyrBefore`）、`lyricsPanel.ts` | 否 | 小 |
| 2.4.3 | dfa9eeb | 自動對齊完成時旋律區提示 3 秒 | 新功能 | 移植 | `lyricsPanel.ts` 的 `rollNotice`、`PracticeView.vue` 的 `#roll-notice`；樣式在 `static/style.css` | 否 | 小 |
| 2.4.3 | 76ef854 | 版號、help.html | 版號／文案 | 移植 | 版號 2.4.3.1；版本紀錄和對齊說明在 `frontend/src/help` | 否 | 小 |
| 2.4.4 | 3911d83 | 「需檢查」標準放寬，舊清單用新標準重篩 | 行為調整 | 已有 | 只改後端（同步 commit），前端照讀 `align/check` | 是（同步 commit） | — |
| 2.4.4 | e63f7ae | 移調版本只留預設 KEY：轉換 KEY 的提示、移調說明 | 文案 | 移植 | `engine.ts` 的 `loadAudio`、`PracticeView.vue`；fork 另在 `mixdown` 匯出前先備妥移調版本 | 是（同步 commit） | 小 |
| 2.4.4 | 54be566 | 導引音直接合成波形，不再每個音符開一個振盪器 | 效能 | 移植 | `engine.ts` 的 `renderGuide` | 否 | 小 |
| 2.4.4 | 54be566 | 歌曲清單畫面外的列不排版（`content-visibility`） | 效能 | 移植 | `static/style.css` | 否 | 小 |
| 2.4.4 | 2a357d5 | 版號、help.html | 版號／文案 | 移植 | 版號 2.4.4.1；版本紀錄在 `frontend/src/help/Changelog.vue` | 否 | 小 |
| 2.4.5 | f340193 | 拿掉「這首的辨識語言」「重新辨識歌詞」「逐句調整開始時間」和逐句調整視窗（`/timing`、`/api/timing/*`） | 介面精簡 | 移植 | `LyricsPanel.vue`、`lyricsPanel.ts`、`PracticeView.vue`；「這首的辨識語言」「重新辨識歌詞」不拿掉（fork 保留，日文讀音也要用語言判斷）；fork 對逐句調整的修正（草稿、同步逾時、視窗位置）一起刪除。舊說明裡的名稱在 `SongRow.vue` 的 `noteText` 換掉 | 否 | 中 |
| 2.4.5 | f340193 | 「貼上正確歌詞，自動對齊時間」移到歌詞面板最上面 | 介面 | 移植 | fork 的面板有分頁：放在「換歌詞」（預設分頁）的第一段；「換歌詞」對話框打開就搜尋，搜尋排前面。沒有用上游的 `.align-box` | 否 | 小 |
| 2.4.5 | f340193 | 「自動分配每個字的時間」移到跟拍打點旁邊 | 介面 | 移植 | `LyricsPanel.vue` 的「對時間」分頁 | 否 | 小 |
| 2.4.5 | f340193 | 歌詞面板的「重新分離…」（`#lyr-rp`）拿掉 | 介面精簡 | 已有 | fork 早就只留歌名旁和歌曲庫的入口 | 否 | — |
| 2.4.5 | cf1ffe1 | 開歌時響度正在重算，算好就換成新的音量（`loudness_stale`、`/api/songs/<id>/loudness`）；加大上限 12 → 24 dB | 修正 | 移植 | `practice/engine.ts` 的 `waitLoudness`；音量標準化旁的數字也會跟著變 | 是 | 低 |
| 2.4.5 | 844f1f8 | 已經自動對齊過的歌，在「貼上正確歌詞，自動對齊時間」顯示什麼時候、用哪種方式對齊過 | 新功能 | 移植 | `LyricsPanel.vue`（`#align-done`）、`lyricsPanel.ts` 的 `alignedText`；fork 對齊後不會再存一次，沒有用上游的 `aligned` 參數；復原到對齊前會一起收掉 | 是 | 低 |
| 2.4.5 | 844f1f8 | 換歌時未存的歌詞不會存到別首 | 修正 | 已有 | fork 的歌詞儲存佇列本來就照歌曲分開 | — | — |
| 2.4.5 | c765e19 | 版號、help.html | 版號／文案 | 移植 | 版號 2.4.5.1；版本紀錄照 fork 的位置和名稱改寫，拿掉「改完歌詞馬上換歌」那條（fork 沒有這個問題） | 否 | — |

初版誤列了「2.4.0 沒設定 Claude 就隱藏歌詞對齊區塊」：96eea6f 的 `c.hidden = !ready` 是右上角 Claude chip，已併入 2.4.1 那列，上表已刪。

2.4.0 設定的「強制 auto」：後端讀設定時就把舊設定檔裡的 `high`／`standard` 當成 `auto`（`pipeline.load_config`），不用重新儲存。

`static/help.html` 現在由 `frontend/src/help` 建置產生；上面各版本的說明文字變動沒有逐項列。
