# 從 pipeline.py 搬出。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


def vocal_energy_phrases(d: Path, gap: float = 0.35, min_len: float = 0.3) -> list[tuple[float, float]]:
    """2.3.2：還沒分析旋律時，用「主唱＋合音」的音量找有在唱的段落。
    主唱被分到合音的副歌也算得到，所以拿來對歌詞時間不會因為主唱分錯而對歪。"""
    try:
        y = read_audio(stem_path(d, "lead"), sr=PITCH_SR, mono=True, fallback=False)
        b = stem_path(d, "back")
        if b.exists():
            yb = read_audio(b, sr=PITCH_SR, mono=True, fallback=False)
            n = min(len(y), len(yb))
            y = y[:n] + yb[:n]
    except Exception:
        return []
    H = int(PITCH_SR * 0.02)
    n = len(y) // H * H
    if n < H * 50:
        return []
    r = np.sqrt(np.mean(y[:n].reshape(-1, H) ** 2, axis=1))
    r = np.convolve(r, np.ones(3) / 3, "same")
    ref = float(np.percentile(r, 95))
    if ref <= 1e-5:
        return []
    on = r > 0.3 * ref   # 實測 6 首：和旋律分析結果對歌詞時間的準度相當
    out, i = [], 0
    while i < len(on):
        if not on[i]:
            i += 1
            continue
        j = i
        while j < len(on) and on[j]:
            j += 1
        a, e = i * 0.02, j * 0.02
        if out and a - out[-1][1] < gap:
            out[-1] = (out[-1][0], e)
        else:
            out.append((a, e))
        i = j
    return [(a, e) for a, e in out if e - a >= min_len]


def voice_phrases(d, gap: float = 0.35, min_len: float = 0.3) -> list[tuple[float, float]]:
    """從旋律分析結果找出「有在唱」的段落 (開始, 結束)。還沒分析旋律時改用主唱＋合音的音量。"""
    if isinstance(d, _PhraseStub):
        return d.phrases
    try:
        pj = json.loads((d / "pitch.json").read_text("utf-8"))
    except Exception:
        return vocal_energy_phrases(d, gap, min_len) if isinstance(d, Path) else []
    hop = pj.get("hop", HOP_S)
    on = np.array([v is not None for v in pj["midi"]])
    out, i, n = [], 0, len(on)
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < n and on[j]:
            j += 1
        a, b = i * hop, j * hop
        if out and a - out[-1][1] < gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
        i = j
    return [(a, b) for a, b in out if b - a >= min_len]


def align_synced_to_voice(lines: list[dict], d: Path, cand_dur: float | None, dur: float | None) -> tuple[list[dict], str]:
    """網站的時間軸和這首歌對不上（版本長度不同、前奏不同）時，找最能對上主唱開口位置的整體位移（與速度比例）。"""
    r = voice_fit([l["t"] for l in lines], d, cand_dur, dur) if lines else None
    if not r:
        return lines, ""
    sc, off = r
    out = [{**l, "t": round(max(0.0, l["t"] * sc + off), 2)} for l in lines]
    return out, f"依主唱的聲音位置調整了網站的時間軸（{off:+.1f} 秒{'、速度比例 %.3f' % sc if sc != 1.0 else ''}）"


def voice_fit(times: list[float], d: Path, cand_dur: float | None = None, dur: float | None = None):
    """回傳 (速度比例, 位移秒數)；和原本的時間差不多就回傳 None。"""
    ph = voice_phrases(d)
    if not ph or not times:
        return None
    onsets = np.array([a for a, _ in ph])
    ts = np.array(times, dtype=float)
    scales = [1.0]
    if cand_dur and dur and 0.8 < dur / cand_dur < 1.25:
        scales.append(dur / cand_dur)

    if len(onsets) < 2:
        return None

    def fit(t):
        k = np.clip(np.searchsorted(onsets, t), 1, len(onsets) - 1)
        dist = np.minimum(np.abs(t - onsets[k - 1]), np.abs(t - onsets[k]))
        return float(np.exp(-(dist ** 2) / (2 * 0.3 ** 2)).sum())
    base = fit(ts)
    best = (base, 1.0, 0.0)
    t0 = float(ts.min())
    # 1.6.8：MV 版前奏常常長很多，範圍放寬（2.3.5：往後最多 120 秒）；先每 0.25 秒粗找，再在最佳位置附近每 0.02 秒細找
    # 2.3.5：不能把任何一句移到 0 秒以前——以前會被擠在 0 秒、好幾句黏在一起（〈オーケストラ〉前 6 句）
    for sc in scales:
        lo = max(-60.0, -t0 * sc - 0.3)
        hi = 120.0   # THE FIRST TAKE、現場版開頭常有一分鐘以上的講話（〈オーケストラ〉約 66 秒）
        coarse = max(((fit(ts * sc + off), float(off)) for off in np.arange(lo, hi + 0.01, 0.25)))
        for off in np.arange(max(lo, coarse[1] - 0.5), coarse[1] + 0.501, 0.02):
            v = fit(ts * sc + off)
            if v > best[0] + 1e-9:
                best = (v, sc, round(float(off), 2))
    v, sc, off = best
    # 明顯比原本的時間軸更貼合主唱才調整，避免把本來就對的時間軸亂移
    if v < base + max(1.0, 0.08 * len(ts)) or (abs(off) < 0.15 and sc == 1.0):
        return None
    return sc, off


def lyrics_shift(d: Path, times: list[float]) -> tuple[float, float]:
    """目前的歌詞整體和歌聲差了好幾秒時，依主唱開口位置找出整體位移與速度比例（畫面套用，逐字時間一起移動）。
    不需要調整時回傳 (1, 0)。"""
    ts = [float(t) for t in times if t is not None]
    if len(ts) < 3:
        raise UserError("含時間的歌詞太少，沒辦法自動校正")
    if not (d / "pitch.json").exists():
        raise UserError("這首歌還沒分析旋律，沒辦法依歌聲校正")
    meta = read_meta(d)
    return voice_fit(ts, d, None, meta.get("duration")) or (1.0, 0.0)


def align_by_voice(lines: list[str], d: Path, bonus: float = 0.6) -> list[dict]:
    """只有文字的歌詞：依每句的字數，找出最符合「有唱歌的時間長度」的分句位置（動態規劃）。

    候選的句子開頭是主唱開口的位置（段落開頭、音符開頭）；每句預期唱的時間和字數成正比。
    和語言無關，但只是估計，通常還需要用「本機對齊」或「調整歌詞」微調。"""
    try:
        pj = json.loads((d / "pitch.json").read_text("utf-8"))
    except Exception:
        pj = None
    if not pj or not lines:
        return [{"t": round(3.5 * i, 2), "text": t} for i, t in enumerate(lines)]
    hop = pj.get("hop", HOP_S)
    on = np.array([v is not None for v in pj["midi"]], dtype=float)
    cumv = np.concatenate([[0.0], np.cumsum(on)]) * hop          # 累積「有唱歌」的秒數
    strong = {round(a, 2) for a, _ in voice_phrases(d)}
    cands = sorted(strong | {round(n[0], 2) for n in pj.get("notes", [])})
    if len(cands) < len(lines):
        return [{"t": round(3.5 * i, 2), "text": t} for i, t in enumerate(lines)]
    C = np.array(cands)
    is_strong = np.array([c in strong for c in cands])
    V = np.array([cumv[min(len(cumv) - 1, int(t / hop))] for t in C])
    end_v = cumv[-1]
    w = np.array([max(1, len(_norm(t))) for t in lines], float)
    e = w * (end_v / w.sum())                                     # 每句預期的有聲秒數
    N, M = len(lines), len(C)
    cost = np.full((N, M), 1e18)
    back = np.zeros((N, M), int)
    cost[0] = 0.02 * V - bonus * is_strong
    for i in range(1, N):
        prev = cost[i - 1]
        for k in range(i, M):
            js = np.arange(max(i - 1, k - 80), k)
            c = prev[js] + (V[k] - V[js] - e[i - 1]) ** 2 / (e[i - 1] + 0.5)
            j = int(np.argmin(c))
            cost[i, k] = c[j] - bonus * is_strong[k]
            back[i, k] = js[j]
    last = cost[N - 1] + 0.3 * (end_v - V - e[N - 1]).clip(min=0) ** 2 / (e[N - 1] + 0.5)
    k = int(np.argmin(last))
    idx = [k]
    for i in range(N - 1, 0, -1):
        k = back[i, k]
        idx.append(k)
    idx.reverse()
    return [{"t": round(max(0.0, float(C[k]) - 0.1), 2), "text": t} for k, t in zip(idx, lines)]


# ── 2.4.2：歌詞對齊改成「逐字對到辨識出的字的時間」，再把每句開頭對準主唱開口的位置 ──────────────────
WORDS_FILE = "lyrics_words.json"


def save_words(d: Path, words) -> None:
    """辨識時每個字（詞）的開始、結束秒數存起來，對齊歌詞用。"""
    rows = [[round(float(w.start or 0), 3), round(float(w.end or 0), 3), w.word] for w in words if (w.word or "").strip()]
    atomic_write_text(d / WORDS_FILE, json.dumps(rows, ensure_ascii=False))


def load_words(d: Path) -> list[tuple[float, float, str]]:
    """有存逐字時間就用；舊歌沒有的話，用辨識出的句子時間平均分給每個字（比較不準）。"""
    p = d / WORDS_FILE
    if p.exists():
        try:
            return [(float(a), float(b), str(w)) for a, b, w in json.loads(p.read_text("utf-8"))]
        except Exception:
            pass
    auto = d / "lyrics_auto.lrc"
    rec = [l for l in parse_lrc(auto.read_text("utf-8")) if l["t"] is not None] if auto.exists() else []
    out = []
    for i, l in enumerate(rec):
        end = rec[i + 1]["t"] if i + 1 < len(rec) else l["t"] + 4
        end = l["t"] + (end - l["t"]) * 0.85
        out.append((l["t"], end, l["text"]))
    return out


def _unit_spans(line: str) -> list[tuple[int, str]]:
    """一句裡要對時間的單位：中日韓文一個字一個單位，英文一個字（詞）一個單位。回傳 (在原句的位置, 比對用文字)。"""
    out = []
    for m in re.finditer(r"[A-Za-z0-9']+|[^\sA-Za-z0-9']", line):
        n = _norm(m.group())
        if n:
            out.append((m.start(), n))
    return out


def _onsets(d: Path) -> tuple[np.ndarray, np.ndarray]:
    """主唱開口的位置：樂句開頭（強）和每個音符開頭（弱）。"""
    strong = np.array(sorted(a for a, _ in voice_phrases(d)), dtype=float)
    weak = np.array([], dtype=float)
    try:
        pj = json.loads((d / "pitch.json").read_text("utf-8"))
        weak = np.array(sorted(float(n[0]) for n in pj.get("notes", [])), dtype=float)
    except Exception:
        pass
    return strong, weak


def snap_to_voice(t: float, strong: np.ndarray, weak: np.ndarray, lo: float, hi: float) -> float:
    """把一句的開頭移到附近主唱開口的位置：先找前後 0.3 秒內的樂句開頭，沒有再找 0.2 秒內的音符開頭；都沒有就不動。"""
    for arr, back, fwd in ((strong, 0.3, 0.3), (weak, 0.2, 0.2)):
        if not len(arr):
            continue
        c = arr[(arr >= max(lo, t - back)) & (arr <= min(hi, t + fwd))]
        if len(c):
            return float(c[np.argmin(np.abs(c - t))]) - 0.05
    return t


def _global_align(a: list[str], b: list[str], sub_pen=None) -> list[tuple[int, int, int]]:
    """兩串字的全域對齊（Needleman–Wunsch）：相同 +3、不同（當作聽錯的字）-1、跳過 -1。
    sub_pen：每個 a 的字聽錯時另外的扣分（句子第一個字設高一點：打平時寧可跳過，
    不要把上一句尾巴聽錯的字配給下一句的第一個字）。回傳對上的 (a 的位置, b 的位置, 是否完全相同)，照順序。"""
    n, m = len(a), len(b)
    if n * m > ALIGN_MAX_CELLS:   # fork（2.4.2 同步）：見 ALIGN_MAX_CELLS
        raise UserError(ALIGN_TOO_LONG)
    M, S, G = 3.0, -1.0, -1.0
    sp = np.zeros(n) if sub_pen is None else np.asarray(sub_pen, dtype=float)
    score = np.zeros((n + 1, m + 1), dtype=np.float64)
    score[:, 0] = np.arange(n + 1) * G
    score[0, :] = np.arange(m + 1) * G
    bv = np.array([ord(c) for c in b], dtype=np.int64)
    for i in range(1, n + 1):
        sub = np.where(bv == ord(a[i - 1]), M, S - sp[i - 1])
        row = np.maximum(score[i - 1, :-1] + sub, score[i - 1, 1:] + G)
        cur = np.empty(m + 1)
        cur[0] = score[i, 0]
        best = cur[0]
        for j in range(1, m + 1):   # 往右（跳過 b 的字）
            best = max(row[j - 1], best + G)
            cur[j] = best
        score[i] = cur
    out = []
    i, j = n, m
    while i > 0 and j > 0:
        same = a[i - 1] == b[j - 1]
        if abs(score[i, j] - (score[i - 1, j - 1] + (M if same else S - sp[i - 1]))) < 1e-9:
            out.append((i - 1, j - 1, int(same)))
            i, j = i - 1, j - 1
        elif abs(score[i, j] - (score[i - 1, j] + G)) < 1e-9:
            i -= 1
        else:
            j -= 1
    out.reverse()
    return out


def word_stream(words) -> tuple[list[str], list[float]]:
    """辨識結果拆成一個一個字（英文拆成字母），每個字的開始時間。"""
    stream, stimes = [], []
    for a, b, w in words:
        us = _unit_spans(w) or []
        k = len(us)
        # 辨識的字開始時間常常把前面的空白也算進去（偏早）：每個字最多佔 0.4 秒，從結束往回算
        a = max(a, b - 0.4 * max(1, k))
        for i, (_, n) in enumerate(us):
            for ch in n:   # 英文詞也拆成字母比對
                stream.append(ch)
                stimes.append(a + (b - a) * i / max(1, k))
    return stream, stimes


# fork（2.4.2 同步）：_global_align 是 (字數+1)×(辨識字數+1) 的 float64 矩陣、內層是 Python 迴圈，
# 超過這個格數約 160 MB、要跑數十秒（一般歌約 1e6～3e6 格）
ALIGN_MAX_CELLS = 2e7
ALIGN_TOO_LONG = "歌詞或辨識結果太長，沒辦法逐字對齊"


def check_align_size(lines: list[str], words) -> None:
    """fork（2.4.2 同步）：和 align_lines_to_words 一樣算字數，太長先擋（Claude 對齊在送出前檢查，不要付了費才失敗）。"""
    n = sum(len(u) for line in lines for _, u in _unit_spans(line))
    m = sum(len(u) for _, _, w in words for _, u in (_unit_spans(w) or []))
    if n * m > ALIGN_MAX_CELLS:
        raise UserError(ALIGN_TOO_LONG)


def align_lines_to_words(lines: list[str], d: Path, words=None, hints: list | None = None,
                         anchors: list | None = None) -> tuple[list[dict], float]:
    """把正確歌詞逐字對到辨識出的字上（動態規劃比對），沒對到的字用前後內插，
    每句開頭再對準主唱開口的位置。hints：Claude 判斷每句大概在哪個時間（沒把握的句子用）。
    anchors（2.4.3 Claude 精準對齊）：每句 [(句中第幾個字, 辨識結果第幾個字), ...]（都從 0 起算），
    有給就用 Claude 的逐字配對取代程式比對。
    回傳 (每句 {t, text, chars:[(位置, 秒)]}, 對到的字的比例)。"""
    words = load_words(d) if words is None else words
    stream, stimes = word_stream(words)
    units = []          # (句子編號, 在原句的位置, 比對用文字)
    for li, line in enumerate(lines):
        for pos, n in _unit_spans(line):
            units.append((li, pos, n))
    cand, owner = [], []
    for ui, (_, _, n) in enumerate(units):
        for ch in n:
            cand.append(ch)
            owner.append(ui)
    ut = [None] * len(units)
    matched = 0
    heard_lines = set()
    line_exact = [False] * len(units)   # 這個字是不是「完全相同」對上的
    if anchors is not None and stream:
        line_units = {}
        for ui, (li, _, _) in enumerate(units):
            line_units.setdefault(li, []).append(ui)
        pairs = []
        for li, al in enumerate(anchors[:len(lines)]):
            us = line_units.get(li, [])
            for a in al or []:
                try:
                    k, sj = int(a[0]), int(a[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if 0 <= k < len(us) and 0 <= sj < len(stream):
                    pairs.append((us[k], sj))
        pairs.sort()
        # 照順序：辨識位置要遞增，不遞增的配對丟掉（最長遞增子序列）
        import bisect
        tails, tail_i, prev = [], [], [-1] * len(pairs)
        for i, (_, sj) in enumerate(pairs):
            k = bisect.bisect_left(tails, sj)
            if k == len(tails):
                tails.append(sj); tail_i.append(i)
            else:
                tails[k] = sj; tail_i[k] = i
            prev[i] = tail_i[k - 1] if k else -1
        keep, i = [], tail_i[-1] if tail_i else -1
        while i >= 0:
            keep.append(pairs[i]); i = prev[i]
        for ui, sj in keep:
            if ut[ui] is None:
                ut[ui] = stimes[sj]
                line_exact[ui] = True
                same = stream[sj] in units[ui][2]
                matched += same
                if same:
                    heard_lines.add(units[ui][0])
    elif stream and cand:
        # 2.4.2：整首從頭到尾一起比對（全域動態規劃），照演唱順序一個字一個字對。
        # 以前先抓「最長一段相同的字」，副歌重複時常整段對到後面那次（〈半途而廢〉第二句跑到 1:40）。
        # 同音錯字（辨識成別的字）也算對上，用它的時間；只有完全相同的字算進「對到的比例」。
        first = [ci == 0 or units[owner[ci]][0] != units[owner[ci - 1]][0] for ci in range(len(cand))]
        pairs = _global_align(cand, stream, [0.5 if f else 0.0 for f in first])
        exact = {ci for ci, _, same in pairs if same}
        heard_lines = {units[owner[ci]][0] for ci in exact}

        for ci, sj, same in pairs:
            # 聽錯的字只有夾在對上的字旁邊（前後 2 個字內）才採用時間：大段漏聽的地方硬配對的字時間不可靠
            if not same and not any(ci + k in exact for k in (-2, -1, 1, 2)):
                continue
            ui = owner[ci]
            if ut[ui] is None:
                ut[ui] = stimes[sj]
                matched += same
                line_exact[ui] = True   # 對上或旁邊有對上的聽錯字：時間可信（例如「不後悔」聽成「不够坏」）
    ratio = matched / max(1, len(units))
    # 每句對到的比例：太低的句子改用 Claude 的提示（有的話）
    per_line = {}
    for ui, (li, _, _) in enumerate(units):
        per_line.setdefault(li, [0, 0])
        per_line[li][1] += 1
        per_line[li][0] += ut[ui] is not None
    online = _online_hints(d, lines, units, ut, per_line)
    if not hints:
        hints = online
    elif online:   # Claude 沒給時間的句子，用線上歌詞補
        hints = [h if h is not None else (online[i] if i < len(online) else None) for i, h in enumerate(hints)]
    hinted = set()
    if hints:
        for li, h in enumerate(hints):
            ok, tot = per_line.get(li, [0, 0])
            if h is None or (tot and ok / tot >= 0.4):
                continue
            idx = [ui for ui, u in enumerate(units) if u[0] == li]
            for j, ui in enumerate(idx):
                ut[ui] = None
            if idx:
                ut[idx[0]] = float(h)
                hinted.add(li)
    # 句首的字時間離同一句後面的字太遠（辨識把下一句的第一個字黏在前一句尾巴，
    # 或前奏裡聽到的「那個」被當成第一句開頭，〈再見王子〉）：當作沒對到，讓它從後面推回來。
    # 2.4.3：句首連續好幾個字一起跑太前面也算——找句子前半段裡最後一個大空隙，空隙前面的字比後面少就丟掉
    for li in range(len(lines) if anchors is None else 0):   # Claude 逐字配對過的不用再猜
        idx = [ui for ui, u in enumerate(units) if u[0] == li and ut[ui] is not None]
        cut = -1
        for k in range(len(idx) - 1):
            if k + 1 >= len(idx) - (k + 1):   # 空隙前面的字已經不比後面少：不是句首黏字
                break
            gap = ut[idx[k + 1]] - ut[idx[k]]
            if gap <= 1.0 + 0.4 * (idx[k + 1] - idx[k] - 1):
                continue
            if k == 0:
                cut = k   # 只有一個字跑掉：照舊直接丟
                continue
            # 好幾個字一起：可能只是句中真的停頓（兩句合成一句，〈醉清風〉「月色正朦朧 與清風…」中間停 3.5 秒），
            # 要空隙大到不像換氣（6 秒以上），或有提示時間說這句其實從空隙後面才開始，才丟
            h = hints[li] if hints and li < len(hints) else None
            if h is not None:   # 有這句的參考時間：看句首比較接近空隙前還是空隙後
                if abs(h - ut[idx[k + 1]]) < abs(h - ut[idx[0]]):
                    cut = k
            elif gap > 6.0:
                cut = k
        for k in range(cut + 1):
            ut[idx[k]] = None
    # 時間要遞增：比前一個已知時間早的當作沒對到
    last = -1.0
    for ui in range(len(units)):
        if ut[ui] is not None:
            if ut[ui] < last:
                ut[ui] = None
            else:
                last = ut[ui]
    known = [(ui, t) for ui, t in enumerate(ut) if t is not None]
    if not known:
        return [], 0.0
    for ui in range(len(units)):   # 沒對到的字：前後內插；最前面、最後面每字 0.3 秒
        if ut[ui] is not None:
            continue
        prev = next((k for k in reversed(known) if k[0] < ui), None)
        nxt = next((k for k in known if k[0] > ui), None)
        li = units[ui][0]
        same_p = prev and units[prev[0]][0] == li
        same_n = nxt and units[nxt[0]][0] == li
        if prev and nxt and (same_p == same_n):
            ut[ui] = prev[1] + (nxt[1] - prev[1]) * (ui - prev[0]) / (nxt[0] - prev[0])
        elif nxt and (same_n or not prev):
            # 句子開頭幾個字沒對到：從同一句後面對到的字往前推（每字約 0.3 秒，不早於前一個已知時間）
            ut[ui] = max(prev[1] + 0.05 if prev else 0.0, nxt[1] - 0.3 * (nxt[0] - ui))
        else:
            # 句尾幾個字沒對到：接在同一句前面對到的字後面（不晚於下一個已知時間）
            ut[ui] = min(nxt[1] - 0.05 if nxt else 1e9, prev[1] + 0.3 * (ui - prev[0]))
    strong, weak = _onsets(d)
    out, prev_t = [], -1.0
    for li, line in enumerate(lines):
        idx = [ui for ui, u in enumerate(units) if u[0] == li]
        if not idx:
            t = prev_t + 0.5
            out.append({"t": round(max(t, 0.0), 2), "text": line, "chars": []})
            prev_t = t
            continue
        t0 = ut[idx[0]]
        nxt_t = ut[idx[-1]] + 0.3
        if li in hinted:
            # 有提示時間（Claude 或線上歌詞）的句子：直接用，只在附近 0.25 秒內對準開口
            t = snap_to_voice(t0, strong, weak, max(prev_t + 0.3, t0 - 0.25), min(nxt_t, t0 + 0.25))
            t = max(t, prev_t + 0.3, 0.0)
            chars = [(units[ui][1], round(max(ut[ui], t), 2)) for ui in idx]
            if sum(line_exact[ui] for ui in idx) < 0.7 * len(idx):
                chars = []
            out.append({"t": round(t, 2), "text": line, "chars": chars})
            prev_t = t
            continue
        if li not in heard_lines and len(strong):
            # 整句都沒聽到（時間是內插出來的）：改放到附近、還沒被用掉的樂句開頭
            nxt_line = next((ut[[ui for ui, u in enumerate(units) if u[0] == lj][0]]
                             for lj in range(li + 1, len(lines)) if lj in heard_lines), t0 + 8)
            c = strong[(strong > prev_t + 0.8) & (strong < nxt_line - 0.8)]
            if len(c):
                t0 = float(c[np.argmin(np.abs(c - t0))])
                nxt_t = nxt_line
        t = snap_to_voice(t0, strong, weak, prev_t + 0.3, nxt_t)
        t = max(t, prev_t + 0.3, 0.0)
        chars, last_c = [], t
        for j, ui in enumerate(idx):
            ct = t if j == 0 else max(ut[ui], last_c + 0.05)
            chars.append((units[ui][1], round(ct, 2)))
            last_c = ct
        # 一句裡有可信時間的字不到七成：逐字時間大多是猜的，不寫，讓練唱台照旋律音符分配（長音、疊字比較準）
        if sum(line_exact[ui] for ui in idx) < 0.7 * len(idx):
            chars = []
        out.append({"t": round(t, 2), "text": line, "chars": chars})
        prev_t = t
    for i in range(len(out) - 1):   # 一句的字不能跑到下一句開始之後：超過就等比例壓回來
        l, nt = out[i], out[i + 1]["t"]
        cs = l["chars"]
        if cs and cs[-1][1] >= nt - 0.05 and len(cs) > 1:
            span = max(0.1, nt - 0.1 - l["t"])
            old = max(0.01, cs[-1][1] - l["t"])
            l["chars"] = [(p, round(l["t"] + (ct - l["t"]) * span / old, 2)) for p, ct in cs]
    return out, ratio


def _online_hints(d: Path, lines: list[str], units, ut, per_line) -> list | None:
    """2.4.3：辨識沒聽清楚的句子（常見是合音很重的副歌，〈再見王子〉的「再見吧我的王子」），
    改用線上歌詞的時間當提示。先拿聽得清楚的句子比對：線上歌詞跟這首的時間差要穩定（同一個版本）才採用，並扣掉固定的差。"""
    f = d / "lyrics_online.lrc"
    if not f.exists():
        return None
    try:
        rows = [l for l in parse_lrc(f.read_text("utf-8")) if l.get("t") is not None]
    except Exception:
        return None
    if not rows:
        return None
    # 用每句的第一段（空白前）去比：使用者常把線上歌詞的兩句合成一句（〈醉清風〉「月色正朦朧 與清風把酒相送」）
    a = [_norm(x.strip().split()[0]) if x.strip() else "" for x in lines]
    b = [_norm(r["text"].strip().split()[0]) if r["text"].strip() else "" for r in rows]
    # 每句聽得清楚時（七成以上的字有時間）的開頭時間，拿來確認配對
    heard = {}
    for li in range(len(lines)):
        ok, tot = per_line.get(li, [0, 0])
        if tot and ok / tot >= 0.7:
            first = next((ut[ui] for ui, u in enumerate(units) if u[0] == li and ut[ui] is not None), None)
            if first is not None:
                heard[li] = first
    # 照順序配對（同一句歌詞會重複好幾次，所以不能只看文字）：文字一樣才能配，
    # 聽得清楚的句子時間也要差不多（3 秒內）才配，而且這種配對分數比較高
    n, m = len(a), len(b)
    def sc(i, j):
        if not a[i] or a[i] != b[j]:
            return 0
        if i in heard and abs(heard[i] - float(rows[j]["t"])) < 3:
            return 2
        return 1   # 沒聽清楚，或聽到的開頭可能是誤認（〈醉清風〉「還有沒有」前面黏了一個「有」）
    D = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            v = sc(i, j)
            D[i][j] = max(D[i + 1][j], D[i][j + 1], (D[i + 1][j + 1] + v) if v else 0)
    hints = [None] * len(lines)
    i = j = 0
    while i < n and j < m:
        v = sc(i, j)
        if v and D[i][j] == D[i + 1][j + 1] + v:
            hints[i] = float(rows[j]["t"]); i += 1; j += 1
        elif D[i][j] == D[i + 1][j]:
            i += 1
        else:
            j += 1
    diffs = [heard[li] - h for li, h in enumerate(hints) if h is not None and li in heard and abs(heard[li] - h) < 3]
    if len(diffs) < 4:
        return None
    med = float(np.median(diffs))
    if float(np.median([abs(x - med) for x in diffs])) > 0.4:
        return None   # 時間差不穩定：可能是不同版本（現場版、剪輯版），不採用
    return [None if h is None else h + med for h in hints]


def lines_to_lrc(out: list[dict]) -> str:
    """逐字時間寫成 Enhanced LRC：[句子開始]<字的時間>字<字的時間>字…"""
    rows = []
    for l in out:
        text = l["text"]
        if not l.get("chars"):
            rows.append(f"[{fmt_lrc_time(l['t'])}]{text}")
            continue
        body, cur = [], 0
        for pos, ct in l["chars"]:
            body.append(text[cur:pos])
            body.append(f"<{fmt_lrc_time(ct)}>")
            cur = pos
        body.append(text[cur:])
        rows.append(f"[{fmt_lrc_time(l['t'])}]" + "".join(body))
    return "\n".join(rows) + "\n"


def ensure_words(d: Path, cfg: dict, report) -> None:
    """舊歌沒有存逐字時間：重新辨識一次（只為了取得每個字的時間，不會改掉目前的歌詞）。"""
    if (d / WORDS_FILE).exists():
        return
    if not module_status()["whisper"]:   # fork（2.4.2 同步）：同 step_lyrics，沒裝時給看得懂的訊息
        raise UserError("沒有安裝 faster-whisper，無法辨識歌詞")
    if not stem_path(d, "lead").exists():   # fork（2.4.2 同步）：analysis_vocal 讀不到主唱會丟一般例外
        raise UserError("這首歌還沒分離好，等處理完再對齊")
    import gpu_worker as G
    meta = read_meta(d)
    song_lang = meta.get("lyrics_language")
    want = song_lang if song_lang is not None else (cfg.get("lyrics_language") or "")
    y16 = analysis_vocal(d)
    overlapping = getattr(G.CURRENT, "overlapping", None)   # fork（36）：同 step_lyrics，重疊處理時 OOM 交給佇列
    r = G.call("whisper", np.ascontiguousarray(y16, dtype=np.float32), cfg, want, song_lang is not None,
               raise_oom=bool(overlapping and overlapping()), progress=report)
    from types import SimpleNamespace
    save_words(d, [SimpleNamespace(**w) for w in r["words"]])


CHECK_FILE = "lyrics_check.json"   # 強制對齊後「需檢查」的句子（逐字微調視窗用）


def rough_noted(meta: dict) -> bool:
    """說明寫著目前這份線上歌詞的時間是估的。自動套用的說明裡有歌名、歌手：和目前這份不同的是上一份留下來的，不算
    （shortcut: 換成同名同歌手的另一個版本分不出來，照舊當成估的，只是少了參考）。"""
    info = meta.get("lyrics_online")
    own = f"（{info['track'] or ''}／{info.get('artist') or ''}，" if isinstance(info, dict) and "track" in info else ""
    return any(any(h in n for h in ROUGH_NOTES) and (own in n or not n.startswith("已自動套用線上歌詞（"))
               for n in map(str, meta.get("notes") or []))


def align_hints(d: Path, lines: list[str]) -> dict[int, float]:
    """2.4.5：線上歌詞（或匯入的歌詞檔）裡同一句的時間，給強制對齊當參考。{第幾句: 秒}
    只用原始的線上歌詞；對齊過、手動改過的 lyrics.lrc 不用（可能就是要重對的那份）。"""
    import difflib
    def text(name: str) -> str | None:
        try:
            return (d / name).read_text("utf-8")
        except (OSError, ValueError):   # fork：沒有這個檔、被別的程式鎖住、不是 UTF-8：只是參考，沒有也能對
            return None

    # fork：一起讀：讀完來源才被換成時間是估的那一份的話，會把估的當成參考
    meta, online, now = read_song(lambda: (read_meta(d), text("lyrics_online.lrc"), text("lyrics.lrc")))
    info = meta.get("lyrics_online")
    # fork：歌詞原本沒有時間，這份的時間是估的。舊版沒有記 rough：看說明，或自動對齊過（只對沒有時間的歌詞做，不改來源；
    # 2.4.4.2 以前只記 align_method）。不然會拿以前的對齊結果當參考，對錯的句子改不過來
    rough = isinstance(info, dict) and info.get("rough") or meta.get("lyrics_source") == "online" and (meta.get("aligned_at") or meta.get("align_method")) \
        or rough_noted(meta)
    refs = [] if rough else [online]
    if meta.get("lyrics_source") == "import" and not meta.get("import_rough", True):   # 舊版匯入的沒有記，分不出來：不用
        refs.append(now)   # fork：匯入前套用過的線上歌詞還在，但沒有時間、或是另一首的：改用匯入的
    mine = [_norm(t) or f"\0{i}" for i, t in enumerate(lines)]
    out = {}
    for r in refs:
        ref = [(l["t"], n) for l in parse_lrc(r or "") if l.get("t") is not None and (n := _norm(l["text"]))]
        got = {m.a + k: float(ref[m.b + k][0])
               for m in difflib.SequenceMatcher(None, mine, [k for _, k in ref], autojunk=False).get_matching_blocks() for k in range(m.size)}
        if len(got) > len(out):
            out = got
        if len(out) >= max(6, len(lines) / 2):   # fork：另一首的也可能剛好有幾句一樣：對得上的不到一半，就看匯入的有沒有比較多
            break
    return out


SINGER_RE = re.compile(r"^\s*([^\s:：]{1,8})\s*[:：]")


def _sung(lines: list[str], meta: dict) -> list[str]:
    """fork：不會唱的字換成空白再判斷語言、對齊（位置不變，寫回時還是原本的文字）：
    [副歌]、[Chorus] 這類方括號裡的字、「作詞：某某」整行，和合唱歌句首的「男：」「歌手名：」。
    只認固定的幾個字、這首的歌手（全名、姓、兩個字以上的簡稱）、或三句以上不同歌詞都用的開頭（「我說：」除外）：
    「腦子卻回覆說：」是歌詞，要唱。"""
    online = meta.get("lyrics_online")
    names = [meta.get("artist"), meta.get("yt_artist"), online.get("artist") if isinstance(online, dict) else None]
    singers = [_norm(n) for s in names if isinstance(s, str) for n in re.split(r"\W+", s)]
    from mms_align import is_credit
    lines = [re.sub(r"\[[^\]]*\]", lambda m: " " * len(m[0]), l) for l in lines]
    used: dict = {}
    for l in lines:
        if m := SINGER_RE.match(l):
            used.setdefault(_norm(m[1]), set()).add(_norm(l))

    def blank(l: str) -> str:
        m = SINGER_RE.match(l)
        who = _norm(m[1]) if m else ""
        # 「和聲：某某」是製作資訊；兩句以上不同的「和聲：啦啦」是歌詞。shortcut: 只有一句時分不出來，當成製作資訊（句首用內插）
        backing = who in ("和声", "和聲", "合声", "合聲") and len(used[who]) > 1
        if _CREDIT.match(l) and not backing:
            return " " * len(l)
        if who and (backing or who in ("男", "女", "合", "男女", "合唱", "all", "both")
                    or any(n.startswith(who) or len(who) > 1 and who in n for n in singers)
                    or len(used[who]) >= 3 and who[-1] not in "说问道想讲喊叫" and not is_credit(l)):
            return " " * m.end() + l[m.end():]
        return l
    # 「Mixing Engineer: José」：mms_align 本來就會跳過這種行，但留著的話，名字的重音字母會讓整首不能對
    return [" " * len(l) if is_credit(l) else l for l in map(blank, lines)]


def mms_align_lines(d: Path, lines: list[str], skip=(), report=None, strict: bool = False,
                    use_hints: bool = True) -> tuple[list[dict], list[dict]]:
    """2.5.0 強制對齊（MMS）：歌詞已知，直接找每個字的發音落在哪裡，不先聽寫。
    回傳 (每句 {t, text, chars}, 需檢查的句子 [{line, reasons, low:[字的位置]}])。
    skip 的句子（這版沒唱）和對不到字的句子：時間照前後句推算、沒有逐字時間。
    strict（fork，自動對齊、Claude 對齊用）：歌詞和歌聲對不上（多半是別首、別的版本）時丟 UserError。
    use_hints（fork）：自動對齊不用線上歌詞的時間當參考：那些歌詞原本沒有時間，存的是粗略分配的。"""
    import gpu_worker as G
    import mms_align as M
    meta = read_meta(d)
    sung = _sung(lines, meta)
    if not M.can_align(sung):
        raise UserError("帶重音符號或西里爾字母的歌詞，以及還沒有讀音字典的日文歌詞，先用舊的對齊方式")
    with _model_locks.setdefault("mms", threading.Lock()):   # fork：顯示卡和 CPU 的子程式同時第一次用時，不會各自下載、寫到同一個暫存檔
        M.ensure_model(MODELS, report)
    cpu = bool(live_status()["hold"])   # 直播中不搶顯示卡
    # fork：整首都聽主唱＋合音：疊唱、對唱的歌聲常被分到合音軌，只聽主唱會對到沒聲音的地方。
    # 實測 66 首：對得上的 53 → 57 首，句首差 0.3 秒內 83.6% → 86.3%，拿別首的歌詞一樣都不會過。
    # 聲像分離（沒有 AI 模型）的合音軌混著伴奏：只加使用者指定的段落；合唱模式照樣整首
    ranges = [[0, 1e9]] if meta.get("separation") != "dsp" or meta.get("vocal_mode") == "all" \
        else [list(r) for r in _back_ranges(meta)] or None
    units = G.call("mms", str(d), sung, list(skip), ranges, cpu, align_hints(d, lines) if use_hints else {},
                   progress=report, cpu=cpu)
    if strict and M.mean_score(units) < M.MIN_SCORE:
        raise UserError(f"歌詞和歌聲對不上（比對分數 {M.mean_score(units):.2f}）")
    by = {}
    for u in units:
        by.setdefault(u["line"], []).append(u)
    out, check = [], []
    for li, line in enumerate(lines):
        us = by.get(li) or []
        if us:
            out.append({"t": round(us[0]["start"], 2), "text": line,
                        "chars": [(u["pos"], round(u["start"], 2)) for u in us]})
            low = [u for u in us if u.get("conf", 1) < M.LOW]
            if low:
                rs = sorted({r for u in low for r in u.get("reasons") or []})
                check.append({"line": li, "reasons": rs,
                              # fork：前端的位置用 UTF-16 算，罕用字（𠢕、𨑨）佔兩格
                              "low": [len(line[:u["pos"]].encode("utf-16-le")) // 2 for u in low]})
        else:
            out.append({"t": None, "text": line, "chars": []})
            # fork：夾在歌詞中間、被當成製作名單沒有對的（「放一段錄音：喂喂喂」）可能是歌詞：列出來讓使用者看。
            # 開頭那一串前面最多是歌名、歌手，結尾的後面沒有歌詞，都不列；[副歌] 這種本來就不唱
            if not sung[li].strip() and re.sub(r"\[[^\]]*\]", "", line).strip() and li not in set(skip) \
                    and sum(k < li for k in by) >= 3 and any(k > li for k in by):
                check.append({"line": li, "reasons": ["看起來是製作名單，沒有對時間"], "low": []})
    # 沒有時間的句子：放在前後句之間
    known = [i for i, o in enumerate(out) if o["t"] is not None]
    if not known:
        raise UserError("對不到任何字：主唱人聲可能是空的")
    for i, o in enumerate(out):
        if o["t"] is not None:
            continue
        p = max((k for k in known if k < i), default=None)
        n = min((k for k in known if k > i), default=None)
        if p is None:
            o["t"] = max(0.0, out[n]["t"] - 3.0 * (n - i))
            continue
        base = out[p]["chars"][-1][1]   # fork：從前一句最後一個字起算，不是句首（不然會插到前一句還在唱的地方）
        if n is None:
            o["t"] = round(base + 3.0 * (i - p), 2)
        else:
            o["t"] = round(base + max(0.0, out[n]["t"] - base) * (i - p) / (n - p), 2)
    return out, check


def save_check(d: Path, check: list[dict], lines: list[str]) -> bool:
    """回傳有沒有存到。fork：寫不進去（被防毒、雲端同步開著）只記錄、不丟例外：這時歌詞已經換好，
    不能因此回報失敗、丟掉 Claude 對齊已經付費的結果。上一份清單是舊歌詞的，盡量刪掉。"""
    import mms_align as M
    try:
        atomic_write_text(d / CHECK_FILE, json.dumps({"v": M.CHECK_V, "lines": check, "texts": lines}, ensure_ascii=False))
        return True
    except OSError as e:
        log_error("save_check", e)
        with contextlib.suppress(OSError):
            (d / CHECK_FILE).unlink(missing_ok=True)
        return False


def clear_check(d: Path) -> None:
    """fork：換整份歌詞，上一份的「需檢查」清單不算數。檔案被別的程式（防毒、雲端同步）開著刪不掉時
    改寫成空清單（會重試），還是不行就只記錄。"""
    try:
        (d / CHECK_FILE).unlink(missing_ok=True)
    except OSError:
        save_check(d, [], [])


def lyrics_too_long(lines: list[str]) -> bool:
    """fork（2.4.2 同步）：逐字對齊的計算量是字數×辨識字數。"""
    return len(lines) > 400 or sum(map(len, lines)) > 6000


ALIGN_SUBMIT = None   # fork：leihu.web.common 設定：把對齊工作排進處理佇列 (歌曲編號, 工作) -> 工作編號


def auto_align(d: Path, lrc: str):
    """fork：剛套用的歌詞原本沒有時間（lrc 裡的只是粗略分配）時，回傳自動逐字對齊的工作。
    不能用強制對齊的語言、太長（多半不是歌詞）、模型還沒下載（1.2 GB，不自動下載）時回傳 None，留著粗略的時間。
    align_wait 記下還沒對齊的是哪一份歌詞：做完、不用做、使用者按停止才清掉，中途關掉程式、對齊程式當掉的由背景掃描補排。"""
    import mms_align as M
    # 不用 parse_lrc：它會去掉方括號裡的字（[副歌]），寫回時就不見了
    lines = [l for l in (re.sub(r"^\[\d+:\d+(?:\.\d+)?\]|<\d+:\d+(?:\.\d+)?>", "", l).strip() for l in lrc.splitlines()) if l]
    if not lines or lyrics_too_long(lines) or not M.can_align(_sung(lines, read_meta(d))) or not M.model_file(MODELS).exists():
        return None
    align, stamp, gen = local_align_job(d.name, lines, only_if=lrc), lyrics_crc(lrc), library_gen()

    def clear(m: dict):
        if m.get("align_wait") != stamp:   # 已經換成另一份歌詞的記號
            return False
        del m["align_wait"]

    def forget() -> None:
        with contextlib.suppress(UserError, OSError):   # 歌剛被刪掉；寫不進去時下次多對一次
            mutate_meta(song_dir(d.name), clear)

    def done() -> None:
        write_after_move(gen, forget)   # 換了歌曲庫：同編號的是另一份，它的記號不能動

    def run(report):
        try:
            align(report)
        except JobDeferred:   # 讓位：之後會重跑
            raise
        except (JobCancelled, JobSkipped) as e:
            if not getattr(e, "retry", False):
                done()
            raise
        done()
    run.on_cancel = done   # 還在排隊就按停止
    update_meta(d, align_wait=stamp)
    return run


def lyrics_crc(lrc: str) -> int:
    import zlib
    return zlib.crc32(lrc.encode())


class LyricsChanged(UserError):
    """fork：歌詞已經不是畫面上那份（別的視窗或背景處理又存過），先不換；leihu.web 回 409，畫面問過再送。"""


def fixed_lyrics(name: str, text: str, meta: dict) -> str:
    """讀歌詞時順便修正的內容（GET /lyrics 會存回去）。"""
    if name == "lyrics_auto.lrc" or (name == "lyrics.lrc" and meta.get("lyrics_source") in (None, "whisper")):
        text = strip_hallucinations(text)   # 辨識結果裡「優優獨播劇場」之類的幻覺句子
    if is_japanese(text):   # 1.5 以前把日文歌詞轉成了台灣繁體（来→來）：改回日文字形並存回去
        text = tw_to_ja(text)
    return text


def lyrics_differ(d: Path, known: list[str]) -> bool:
    """現在的歌詞不是 known 裡的任何一份；讀的時候順便修正的不算改過。要在 _META_LOCK 裡叫。"""
    meta = read_meta(d)
    same = lambda x: {x, fixed_lyrics("lyrics.lrc", x, meta)}   # noqa: E731
    return same(_read_lyrics(d)).isdisjoint(set().union(*map(same, known)))


def expect_lyrics(d: Path, known: list[str] | None) -> str:
    """換歌詞之前叫：現在的歌詞不是 known 裡的任何一份就丟 LyricsChanged（known 是 None 就不比對）。回傳現在的歌詞。"""
    with _META_LOCK:
        if known is not None and lyrics_differ(d, known):
            raise LyricsChanged("別的視窗剛改過這首歌詞")
        AUTO_ALIGNED.pop(d.name, None)   # 要換歌詞，或從現在這份開始對齊：之前的自動對齊不算「等待期間」的了
        return _read_lyrics(d)


# fork：對齊期間歌詞改過，結果不換上去、另外留著給使用者決定（Claude 對齊要花錢，不能丟掉）
ALIGNED_FILE = "lyrics_aligned.json"
ALIGN_FIELDS = {"align_method": (str,), "align_ratio": (int, float), "align_check": (int,), "aligned_at": (int, float),
                "align_auto": (bool,)}


NOT_ALIGNED = ("online", "import", "whisper")   # 這幾種來源的歌詞不是按對齊做出來的


def forget_align(meta: dict) -> None:
    """歌詞換成另一份：上一份的對齊紀錄（用哪種方式、什麼時候、幾句需檢查）不算數。"""
    for k in ALIGN_FIELDS:
        meta.pop(k, None)


# 有歌詞之後就過時的說明（都在叫人去找歌詞、貼歌詞）
NO_LYRICS_NOTES = ("歌詞辨識沒有完成", "已停止辨識歌詞", "沒有找到相符的線上歌詞", "線上歌詞搜尋失敗", "已先留白")


def drop_notes(meta: dict, also: tuple[str, ...] = ()) -> None:
    """fork：歌詞換好了：拿掉過時的說明，和含有 also 任何一段的。"""
    meta["notes"] = [x for x in meta.get("notes", []) if not any(h in x for h in (*NO_LYRICS_NOTES, *also))]


def write_aligned(d: Path, m: dict, r: dict) -> bool:
    """把對齊的結果 r（lrc、source、fields、check、lines）換成目前的歌詞，在 mutate_meta 裡叫：歌詞和來源一起換，m 也在這裡寫好，
    之後不用再寫（fn 回傳 False）。source 是 None 就不改來源（自動對齊）。回傳「需檢查」清單有沒有存到。
    先寫來源、再寫歌詞，歌詞寫不進去就把來源改回來：只換到歌詞的話，來源還是線上歌詞，之後存檔會蓋掉線上歌詞那一份。"""
    was = read_meta(d)   # 退回磁碟上那份：m 可能已經先改了別的（說明、lyrics_pending）
    m["steps"] = {**(m.get("steps") or {}), "lyrics": True}
    drop_notes(m)
    forget_align(m)
    m.update(r["fields"])
    if r["source"]:
        m["lyrics_source"] = r["source"]
    write_meta(d, m)
    try:
        atomic_write_text(d / "lyrics.lrc", r["lrc"])
    except BaseException:
        with contextlib.suppress(OSError):
            write_meta(d, was)
        raise
    if r["check"] is None:   # 這次沒做成強制對齊，上一次的需檢查清單不算數
        clear_check(d)
    listed = r["check"] is None or save_check(d, r["check"], r["lines"]) or not r["check"]
    if not listed:   # 不回報清單裡找不到的句數
        m.pop("align_check", None)
        with contextlib.suppress(OSError):   # 歌詞和來源都換好了，不能因此算失敗
            write_meta(d, m)
    return listed


def hold_aligned(d: Path, r: dict) -> Path | None:
    """對齊的結果先不換上，留給「改用對齊結果」。之前留著的那份（可能是 Claude 的）複製到 lyrics_history/，回傳複製到哪裡。
    先複製再一次取代：寫不進去（丟 OSError）、做到一半程式被關掉，之前那份都還在。"""
    cur, old = d / ALIGNED_FILE, None
    with _META_LOCK:   # Claude 對齊寫不進歌詞檔時，是在 mutate_meta 外面叫的
        try:
            if cur.exists():
                old = _aligned_backup(d)
                _retry_locked(lambda: shutil.copyfile(cur, old))
            atomic_write_text(cur, json.dumps(r, ensure_ascii=False))
        except BaseException:   # 不只 OSError：半個 emoji 寫不成 UTF-8 是 UnicodeEncodeError
            if old:
                with contextlib.suppress(OSError):
                    old.unlink(missing_ok=True)
            raise
        return old


def _aligned_backup(d: Path) -> Path:
    h = d / "lyrics_history"
    h.mkdir(exist_ok=True)
    return h / f"{time.strftime('aligned_%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.json"


# 每首歌：自動對齊把哪一份歌詞換成了哪一份。只換時間，不算使用者改過歌詞
AUTO_ALIGNED: dict[str, dict[str, str]] = {}


def save_aligned(d: Path, m: dict, r: dict, before: str | None) -> bool | None:
    """手動對齊做完時在 mutate_meta 裡叫。before 是開始對齊時的歌詞（None 就不比對）：期間改過就不換，結果另外留著、回傳 None；
    其他同 write_aligned。"""
    if r["lrc"] == _read_lyrics(d) and m.get("lyrics_source") in ("claude", "aligned"):
        return write_aligned(d, m, r)   # 和現在這份對齊結果一樣（連按兩次、兩個視窗各按一次）：更新紀錄和清單就好，留著的那份（可能是付費的）不動
    if before is None or not lyrics_differ(d, [before, AUTO_ALIGNED.get(d.name, {}).get(before, before)]):
        # 現在這份也是剛對齊好、沒動過的（可能是付費的）：先留著，「復原」和「改用對齊結果」才換得回來
        with keep_aligned(d, m, mark=False) as kept:
            listed = write_aligned(d, m, r)
        if not kept:
            drop_aligned(d)
        return listed
    hold_aligned(d, r)
    return None


def _aligned_fields(got: dict) -> dict:
    return {k: got[k] for k, types in ALIGN_FIELDS.items() if type(got.get(k)) in types}


def _aligned_check(check, lines) -> bool:
    return (isinstance(check, list) and all(isinstance(x, dict) for x in check)
            and isinstance(lines, list) and all(isinstance(x, str) for x in lines))


@contextlib.contextmanager
def keep_aligned(d: Path, m: dict, mark: bool = True, hold: bool = True):
    """別份歌詞（自己改的、切換來源）可能蓋掉剛換上、還沒動過的對齊結果：寫歌詞檔、meta 包在裡面（在 _META_LOCK 裡），結果先留著。
    as 的值是有沒有留。有一個寫不進去時，歌詞、來源和留著的都回到原樣，不然之前留著的那份換不回來，重試幾次就多幾份。
    mark：歌詞檔換掉之前先把來源記成手動。歌詞換了、來源沒換到的話，下次重試會把換上的那份當成對齊結果留下來，真正的就找不回來；
    來源還是線上歌詞的，之後存檔會蓋掉線上歌詞那一份。
    hold 是 False：在現在這份上接著改的，不用留，只先記來源。"""
    was, old, marked = copy.deepcopy(m), None, False
    cur = d / "lyrics.lrc"
    text = cur.read_text("utf-8", errors="replace") if cur.exists() else None
    hold = hold and m.get("lyrics_source") in ("claude", "aligned")   # 換上後動過的就不是了（來源是 manual）
    if hold:
        import mms_align as M
        try:
            got = loads_untrusted((d / CHECK_FILE).read_text("utf-8"))
            check, lines = got["lines"], got["texts"]
            if got.get("v", 1) < M.CHECK_V:   # 換回來時會存成新標準的清單：舊標準標的現在就要篩
                check = [c for c in check if M.still_flagged(c.get("reasons"))]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):   # 沒有清單
            check, lines = None, []
        if not _aligned_check(check, lines):   # 接用的歌曲庫裡的內容不一定對：照存的話，之後整份都換不回來
            check, lines = None, []
        old = hold_aligned(d, {"lrc": _read_lyrics(d), "source": m["lyrics_source"], "fields": _aligned_fields(m), "check": check, "lines": lines})
    try:
        if mark and m.get("lyrics_source") != "manual":
            write_meta(d, {**was, "lyrics_source": "manual"})
            marked = True
        yield hold
    except BaseException:
        with contextlib.suppress(OSError):
            if text is None:
                cur.unlink(missing_ok=True)
            elif cur.read_text("utf-8", errors="replace") != text:
                atomic_write_text(cur, text)
            if marked:
                write_meta(d, was)   # 改不回來就不放回之前那份：現在這份已經留好，來源是手動，重試不會再留一次
            if old:
                _replace_retry(old, d / ALIGNED_FILE)
            elif hold:
                (d / ALIGNED_FILE).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def online_copy(d: Path, lrc: str):
    """線上歌詞那一份跟著換：先寫它，再寫目前的歌詞（包在裡面）。寫不進去時目前的歌詞還沒動；裡面失敗就把它放回原樣。"""
    copy = d / "lyrics_online.lrc"
    old = copy.read_text("utf-8", errors="replace") if copy.exists() else None
    atomic_write_text(copy, lrc)
    try:
        yield
    except BaseException:
        with contextlib.suppress(OSError):
            copy.unlink() if old is None else atomic_write_text(copy, old)
        raise


def drop_aligned(d: Path) -> None:
    """留著的對齊結果不算數了（換成另一份歌詞、又對齊了一次）：收掉。檔案移到 lyrics_history/（Claude 的付過費）；移不動就照舊留著。"""
    with contextlib.suppress(OSError):
        if (d / ALIGNED_FILE).exists():
            _replace_retry(d / ALIGNED_FILE, _aligned_backup(d))


def lf(text: str) -> str:
    """fork：換行一律 \\n。\\r 寫進檔案再讀回來會變成別的內容（多空行），下一次存檔就被當成別的視窗改過。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def is_held(d: Path, lrc: str) -> bool:
    """lrc 就是留著的對齊結果。"""
    try:
        return lf(loads_untrusted((d / ALIGNED_FILE).read_text("utf-8"))["lrc"]) == lrc
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def use_aligned(d: Path, known: list[str] | None) -> dict:
    """「改用對齊結果」：換上之前留著的那一份，回傳它。"""
    r: dict = {}

    def swap(m: dict) -> bool:
        try:   # 接用的歌曲庫裡的檔案，內容不一定對
            got = loads_untrusted((d / ALIGNED_FILE).read_text("utf-8"))
            r.update({k: got[k] for k in ("lrc", "source", "fields", "check", "lines")})
            r["lrc"] = lf(r["lrc"])
            r["fields"] = {k: v for k, v in r["fields"].items() if k in ALIGN_FIELDS}
            ok = (r["source"] in ("aligned", "claude") and r["fields"] == _aligned_fields(r["fields"])
                  and _aligned_check([] if r["check"] is None else r["check"], r["lines"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            ok = False
        if not ok or not m:
            raise UserError("沒有這份歌詞")
        expect_lyrics(d, known)
        with keep_aligned(d, m, mark=False) as kept:   # 現在的也是剛對齊好的（兩次對齊一起跑）：換它留著
            m["lyrics_pending"] = False
            write_aligned(d, m, r)
        if not kept:
            with contextlib.suppress(OSError):   # 已經換上了：刪不掉也不能算失敗
                (d / ALIGNED_FILE).unlink(missing_ok=True)
        return False   # write_aligned 寫好了

    mutate_meta(d, swap)
    return r


def local_align_job(song_id: str, lines: list[str], only_if: str | None = None, before: str | None = None):
    """本機對齊（不用 Claude、不花錢）。2.5.0：先用強制對齊（MMS，最準）；不能用時（西里爾字母、模型下載失敗…）改用舊方法：
    語音辨識的逐字時間比對，每句開頭對準主唱開口。
    only_if（fork，auto_align 用）：歌詞還是這個內容才寫入（期間使用者改過就不換），只用強制對齊，對不好就維持原樣；
    沒有寫入時丟 JobSkipped，說明原因。
    before（fork，自己按的對齊用）：排進佇列時的歌詞；做完時已經改過就不換，結果留著等使用者決定。"""
    gen = library_gen()

    def run(report):
        if only_if is not None:   # fork：排隊期間換了歌曲庫（同編號的不是這首）、模型被刪掉（不自動下載）：不做
            import mms_align as M
            if library_gen() != gen or not M.model_file(MODELS).exists():
                raise JobSkipped("歌曲庫換過了，或對齊模型已經刪除")
        d = song_dir(song_id)
        changed = JobSkipped("歌詞在等待期間改過了")
        if only_if is not None and _read_lyrics(d) != only_if:   # 先看一次：已經換掉的歌詞不用再跑一次對齊
            raise changed
        cfg = load_config()
        check, why, crashed = None, "對齊失敗", False
        instead = "改用舊方法" if only_if is None else "維持原本的時間"
        try:
            report("逐字強制對齊", 0.03)
            out, check = mms_align_lines(d, lines, report=report, strict=only_if is not None, use_hints=only_if is None)
        except JobCancelled:   # fork：按了停止（或讓位重排）不能當成強制對齊失敗、改跑舊方法
            raise
        except UserError as e:
            why, crashed = str(e), _no_worker(e)   # 處理程式開不起來：下次還可能成功
            print(f"[lyrics] {d.name}：強制對齊不能用（{e}），{instead}", flush=True)
        except Exception as e:
            crashed = True
            log_error("mms align", e)
            print(f"[lyrics] {d.name}：強制對齊失敗（{type(e).__name__}: {e}），{instead}", flush=True)
        if check is None and only_if is not None:
            skipped = JobSkipped(why)
            skipped.retry = crashed   # 不是歌詞的問題（記憶體不夠、處理程式被關掉）：auto_align 留著記號，之後再試
            raise skipped
        if check is None:
            report("取得每個字的時間（舊歌要重新聽一次，約 1 分鐘）", 0.05)
            ensure_words(d, cfg, report)
            report("逐字對齊歌詞", 0.95)
            out, ratio = align_lines_to_words(lines, d)
            if not out:
                raise UserError("辨識結果裡找不到可以對齊的字，請改用「依歌聲自動校正」或手動對準")
            fields = {"align_method": "words", "align_ratio": round(ratio, 2)}
            done = f"對到 {ratio:.0%} 的字"
        else:
            fields = {"align_method": "mms", "align_check": len(check)}
            done = f"{len(check)} 句建議檢查" if check else "每句都有把握"
        fields["aligned_at"] = time.time()
        if only_if is not None:
            fields["align_auto"] = True   # 來源不變：_clean_meta 才分得出不是原版留下的紀錄
        lrc = lines_to_lrc(out)
        report("寫入歌詞", 0.98)   # 對齊途中按了停止：這裡就停下，不寫入（之後才發現取消會變成「已取消」卻換了歌詞）

        saved = False
        listed = True   # 有沒把握的句子時，清單有沒有存到

        def save(m):   # fork（A2）：歌詞和來源在同一把鎖裡一起換；meta 已經被刪掉（歌刪了）就都不寫
            nonlocal listed, saved
            if not m or (only_if is not None and _read_lyrics(d) != only_if):
                return False
            r = {"lrc": lrc, "source": "aligned" if only_if is None else None, "fields": fields, "check": check, "lines": lines}
            if only_if is None:
                listed = save_aligned(d, m, r, before)
                saved = listed is not None
                return False   # 換上的話 write_aligned 寫好了
            # fork：自動對齊：歌詞來源不變，只換時間；歌曲庫裡的說明跟著改
            m["notes"] = [x.replace(ROUGH_HOW, AUTO_HOW).replace(OLD_ROUGH_HOW, AUTO_HOW) for x in m.get("notes", [])]
            # 同 put_lyrics：線上歌詞那一份也換，切換來源再切回來才不會變回粗略的時間
            with online_copy(d, lrc) if m.get("lyrics_source") == "online" else contextlib.nullcontext():
                listed = write_aligned(d, m, r)
            AUTO_ALIGNED[song_id] = {only_if: lrc}
            saved = True
            return False

        meta = mutate_meta(d, save)
        if not saved and (only_if is not None or meta):
            print(f"[lyrics] {d.name}：對齊期間歌詞改過了，不換", flush=True)
            raise changed if only_if is not None else JobSkipped("對齊完成，但等待期間歌詞改過，沒有換上；要換的話按「換歌詞」裡的「改用對齊結果」")
        if not listed:
            done = f"有 {len(check)} 句沒把握，但需檢查清單沒有存到"
        print(f"[lyrics] {d.name}：本機逐字對齊完成，{done}", flush=True)
        with contextlib.suppress(JobCancelled):   # fork：歌詞已經換好，這時才按停止或全部暫停：照做完算，不能回報沒換上
            report(f"對齊完成（{done}）", 1.0)
    return run


UNTIMED = "歌詞檔沒有時間"   # fork：import_lyrics 的說明以這句開頭時，/lyrics/import 接著自動逐字對齊


def import_lyrics(d: Path, text: str, cfg: dict, filename: str = "", known: list[str] | None = None) -> tuple[str, str]:
    """匯入歌詞檔（LRC、SRT 或純文字）。純文字依辨識結果的時間自動對上每一句。回傳 (lrc, 說明)。
    known（fork）：同 expect_lyrics，寫入前在鎖裡比對。"""
    text = lrc_times((text or "").replace("\ufeff", "").strip())
    if not text:
        raise UserError("歌詞檔是空的")
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext == "srt" or re.search(r"\d+:\d+:\d+[,.]\d+\s*-->", text):
        lrc, how = srt_to_lrc(text), "已從 SRT 字幕轉成 LRC，使用字幕的時間"
    elif re.search(r"\[\d+:\d+(?:\.\d+)?\]", text) and timed_lines(text := clean_lrc(text)):
        lrc, how = text + "\n", "使用歌詞檔裡的時間"
    else:
        # fork：只有製作資訊或少數幾句有時間的，也當成沒有時間（同線上歌詞）。
        # [ti:歌名] 和時間標記不是歌詞：留著會佔掉一句的時間、寫進歌詞檔
        if re.search(r"\[\d+:\d+(?:\.\d+)?\]", text):
            text = plain_text(text)
        lines = [re.sub(r"\[\d+:[\d:.]*\]", "", l).strip() for l in text.splitlines() if not LRC_HEAD.match(l.strip())]
        lines = [l for l in lines if l]
        auto = d / "lyrics_auto.lrc"
        if auto.exists() and recognition_reliable(read_meta(d)):
            lrc = to_lrc(align_to_recognized(lines, d))
            how = UNTIMED + "，已依辨識結果自動對上每一句"
        elif (d / "pitch.json").exists():
            lrc = to_lrc(align_by_voice(lines, d))
            how = UNTIMED + "，已依主唱有聲音的段落分配每一句，可以用「本機對齊」或「調整歌詞」微調"
        else:
            lrc = to_lrc(align_to_recognized(lines, d))
            how = UNTIMED + "，暫時每句間隔 3.5 秒，可以用「跟拍打點」或 Claude 對齊調整"
    if not lrc.strip():
        raise UserError("讀不到歌詞內容，請確認檔案格式（LRC、SRT 或 TXT）")
    if cfg.get("convert_to_taiwan", True) and re.search(r"[\u4e00-\u9fff]", lrc):
        lrc = to_taiwan(lrc)
    if is_japanese(lrc):   # fork：同 GET /lyrics：讀歌詞時會換成日文字形寫回，先換好，自動對齊才不會當成歌詞改過了
        lrc = tw_to_ja(lrc)
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換
        expect_lyrics(d, known)
        meta = read_meta(d)
        with keep_aligned(d, meta) as kept:   # fork：剛對齊好的先留著，按「復原」才換得回來
            atomic_write_text(d / "lyrics.lrc", lrc)
            forget_align(meta)
            meta["steps"]["lyrics"] = True
            meta["lyrics_source"] = "import"
            meta["import_rough"] = how.startswith(UNTIMED)   # 時間是估的：align_hints 不當參考
            meta["lyrics_pending"] = False
            drop_notes(meta)
            write_meta(d, meta)
        clear_check(d)
        if not kept:
            drop_aligned(d)
    return lrc, how


OLD_ROUGH_HOW = "依主唱有聲音的段落分配時間（建議用「對準目前位置」和逐句調整微調）"   # 2.4.4.2 以前寫進歌曲資料的說法
ROUGH_HOW = "依主唱有聲音的段落分配時間（建議用「本機對齊」或「調整歌詞」微調）"
AUTO_HOW = "已自動逐字對齊"   # 自動對齊後換掉上面兩種
ROUGH_NOTES = (ROUGH_HOW, OLD_ROUGH_HOW, AUTO_HOW)   # 說明裡有這些：線上歌詞原本沒有時間


def apply_candidate(d: Path, cand: dict, only_if_empty: bool = False, known: list[str] | None = None) -> tuple[str, str] | None:
    """套用一筆線上歌詞。長度相符的同步歌詞直接用；否則用辨識結果的時間對齊。回傳 (lrc, 說明)。
    only_if_empty（背景自動套用）：寫入前在鎖裡再確認還沒有歌詞，對齊期間使用者存了歌詞就不寫、回傳 None。
    known（fork）：同 expect_lyrics，寫入前在鎖裡比對。"""
    meta = read_meta(d)
    dur = meta.get("duration")
    synced = cand.get("synced") or ""
    rows = timed_lines(synced)
    timed = [l for l in rows if l["t"] is not None]
    plain_lines = [l.strip() for l in (cand.get("plain") or "").splitlines() if l.strip()] or plain_text(synced).splitlines()
    diff = abs(cand["duration"] - dur) if (cand.get("duration") and dur) else None
    reliable = recognition_reliable(meta) and (d / "lyrics_auto.lrc").exists()
    if timed and (diff is None or diff <= 3):
        # 1.6.8：長度相同，前奏卻可能不同（MV 版、剪輯版），整體差好幾秒；依主唱開口位置檢查並校正
        lines, how = align_synced_to_voice(timed, d, cand.get("duration"), dur)
        how = how or "使用網站提供的時間軸"
    elif timed:
        # 網站有時間軸、但版本長度不同：不靠辨識結果，改依主唱的聲音位置整體平移
        lines, how = align_synced_to_voice(timed, d, cand.get("duration"), dur)
        how = how or "使用網站提供的時間軸（版本長度不同，可能需要用「對準目前位置」微調）"
    else:
        if reliable:
            lines = align_to_recognized(plain_lines, d)
            how = "依辨識結果的時間自動對齊"
        else:
            lines = align_by_voice(plain_lines, d)
            how = ROUGH_HOW
    if timed:   # fork：中間沒有時間的句子留在原本的位置，不能不見；最前面的照舊不要（多半是歌名、歌手）
        moved = iter(lines)
        first = next(i for i, l in enumerate(rows) if l["t"] is not None)
        lines = [l if l["t"] is None else next(moved) for l in rows[first:]]
    lrc = to_lrc(lines)
    if is_japanese(lrc):   # fork：同 import_lyrics
        lrc = tw_to_ja(lrc)
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料；歌詞檔和來源一起換
        cur = d / "lyrics.lrc"
        if only_if_empty and (read_meta(d).get("lyrics_source") or (cur.exists() and cur.read_text("utf-8").strip())):
            return None
        expect_lyrics(d, known)
        meta = read_meta(d)
        # 線上歌詞另外保存，和辨識結果互不影響。fork：先寫它，目前的歌詞最後才換；keep_aligned 同 import_lyrics
        with online_copy(d, lrc), keep_aligned(d, meta) as kept:
            atomic_write_text(d / "lyrics.lrc", lrc)
            forget_align(meta)
            meta["steps"]["lyrics"] = True
            meta["lyrics_source"] = "online"
            meta["lyrics_pending"] = False
            meta["lyrics_online"] = {"source": cand.get("source"), "track": cand.get("track"), "artist": cand.get("artist"),
                                     **({} if timed else {"rough": True})}   # 時間是估的：align_hints 不當參考
            # fork：上一份「時間是估的」的說明也拿掉，不然會算到這一份頭上（_clean_meta）
            drop_notes(meta, ROUGH_NOTES)
            write_meta(d, meta)
        clear_check(d)
        if not kept:
            drop_aligned(d)
    return lrc, how
