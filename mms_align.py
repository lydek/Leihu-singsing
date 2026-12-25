# -*- coding: utf-8 -*-
"""2.5.0 歌詞逐字強制對齊（MMS，本機、離線）

和舊的「本機對齊」不同：舊方法先用語音辨識「聽寫」歌詞再拿去比對，聽錯字（同音字、合音、前奏雜音）就會對錯；
這裡不聽寫：歌詞已經知道，直接問聲學模型「這些音（中文轉成拼音）分別落在聲音的哪裡」（CTC 強制對齊）。
〈童話鎮〉實測：平均誤差 175 ms → 85 ms，誤差 0.2 秒內的字 74% → 96%。

方法移植自 E:\\Claude\\code用\\逐字對齊（align_core.py）。
- 模型：Meta MMS 強制對齊模型（torchaudio MMS_FA；約 1.2 GB，第一次用時從 Meta 官方下載到 models\\mms）。
  授權 CC BY-NC 4.0（非商業使用）。
- 中文轉無聲調拼音用 pypinyin（MIT；沒裝會自動用 pip 裝，純 Python、很小）。
- fork：日文的假名換成羅馬拼音，漢字讀音用 pipeline.furigana（SudachiPy，和假名標音同一份字典）。
- fork：台語歌的漢字讀音用 taibun（MIT，字典資料 CC BY-SA 4.0）；沒裝就照國語拼音。
- 這個檔案只在顯示卡子程式（gpu_worker）裡被載入，主程式不用載入 PyTorch。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import unicodedata
from importlib.util import find_spec
from pathlib import Path

import numpy as np

SR = 16000
CJK = re.compile(r"[㐀-鿿\uf900-\ufaff\U00020000-\U0002ffff]")   # fork：相容漢字用碼位寫，直接打字會被正規化成 U+8C48，把韓文、彝文也算進來
KANA = re.compile(r"[぀-ヺー-ヿ]")   # fork：不含「・」：中文歌詞也用它隔開人名
HANGUL = re.compile(r"[가-힣]")
HAN = re.compile(r"[㐀-鿿\U00020000-\U0002ffff]+")   # fork：連續的漢字，含台語常用的擴充字（𠢕、𨑨、𪜶）
# fork：假名一個音拍一個單位，小字、促音、長音併到前一個假名（きゃ、っ、ー 沒有自己的開口）
UNIT_RE = re.compile(r"[A-Za-z0-9']+|[ぁ-ゖァ-ヺ][ゃゅょぁぃぅぇぉゎっャュョァィゥェォヮッー]*|[^\sA-Za-z0-9']")
MODEL_URL = "https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt"
LOW = 0.6   # 把握度低於這個值的字所在的句子標成「需檢查」
# fork：整首的平均比對分數低於這個值＝歌詞和歌聲對不上，自動對齊時不採用。
# 實測 66 首（國語、台語、日文、韓文、英文，聽主唱＋合音）：拿別首的歌詞 728 次最高 0.164；歌詞正確的 57 首過得了，9 首維持粗略的時間
MIN_SCORE = 0.18
# 2.4.4 放寬：原本照〈童話鎮〉調的標準（0.7）用在實際的歌上，七成以上的句子都被標，太多了。
# 唱歌時聲學比對分數本來就偏低，單獨一個「分數很低」或「長音＋轉音」不再單獨標；兩個以上的原因疊在一起才標。
SILENT_RMS, SILENT_COST = 0.001, 6.0   # fork：見 cost_in_silence；音量 0.001～0.004、扣 6～12 分效果都差不多
QUIET_RATIO = 0.03   # fork：見 _silence_level；實測 64 首的第 95 百分位都在 0.041 以上（第 99 只會更高），都還是用 SILENT_RMS
BLANK_COST = 0.05   # fork：見 force_align；0.02～0.1 效果相同，0.2 以上會把長音句尾的字拉到前面
PENALTY = {"查不到讀音": 0.5, "聲學比對分數很低": 0.35, "聲學比對分數很低1": 0.2, "聲學比對分數偏低": 0.1,
           "長音": 0.2, "轉音": 0.15, "合音重疊": 0.25, "主唱聲音很小": 0.45, "和前一字擠在一起": 0.5}
CHECK_V = 2


def still_flagged(reasons) -> bool:
    """舊版（標準比較嚴）存下的需檢查句子，用新標準重新判斷（只有原因清單，所以是近似）。"""
    rs = set(reasons or [])
    if "聲學比對分數很低" in rs:
        rs.discard("聲學比對分數偏低")
    return 1.0 - sum(PENALTY.get(r, 0.0) for r in rs) < LOW

_MODEL: dict = {}
_opencc = None


def model_dir(models: Path) -> Path:
    """模型放在 models\\mms。已經在別的地方下載過（例如獨立的「逐字歌詞對齊」工具）：
    在 models\\mms\\use_dir.txt 寫那個資料夾（裡面有 hub\\checkpoints\\model.pt），就直接用，不用再下載 1.2 GB。"""
    d = models / "mms"
    try:
        alt = Path((d / "use_dir.txt").read_text("utf-8").strip())
        if (alt / "hub" / "checkpoints" / "model.pt").exists():
            return alt
    except Exception:
        pass
    return d


def model_file(models: Path) -> Path:
    return model_dir(models) / "hub" / "checkpoints" / "model.pt"


def can_align(lines: list[str]) -> bool:
    """fork：韓文照字母拼音（_hangul）。
    fork：日文要有讀音字典（SudachiPy）才能用；沒有假名時「々」照舊算不認得的字。
    fork：注音照 _BOPOMOFO 拼（台語歌詞常用「ㄟ」）；聲調和台語擴充注音（ㆠ～ㆿ）不拼，沒有自己的時間，但不能因此整首不對齊。
    fork：帶重音符號的拉丁字（canción）、西里爾字母等非中文、非 ASCII 的字母也走舊方法：UNIT_RE 會把一個詞從重音字母切開，
    或整句一個單位都沒有。"""
    ja = any(KANA.search(l) for l in lines)
    if ja and not (find_spec("sudachipy") and find_spec("sudachidict_small")):
        return False
    return not any(c.isalpha() and not c.isascii() and not CJK.match(c) and not HANGUL.match(c) and c not in _BOPOMOFO
                   and not re.match("[ˊˇˋ\u31a0-\u31bf]", c)
                   and not (ja and (c == "々" or KANA.match(c))) for l in lines for c in l)


# ───────────────────────── 套件、模型 ─────────────────────────
def ensure_pypinyin() -> None:
    try:
        import pypinyin  # noqa: F401
        return
    except ImportError:
        pass
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    r = subprocess.run([str(exe), "-m", "pip", "install", "--disable-pip-version-check", "pypinyin==0.55.0"],
                       capture_output=True, text=True, timeout=600,
                       creationflags=0x08000000 if sys.platform == "win32" else 0)
    import importlib
    importlib.invalidate_caches()
    try:
        import pypinyin  # noqa: F401
    except ImportError:
        raise RuntimeError("安裝拼音套件（pypinyin）失敗：" + ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1])


def ensure_model(models: Path, progress=None) -> None:
    """第一次使用：下載對齊模型（約 1.2 GB），先存 .part，完整才改名，中斷不會留下壞檔。"""
    f = model_file(models)
    if f.exists():
        return
    import urllib.request
    f.parent.mkdir(parents=True, exist_ok=True)
    part = f.with_suffix(".part")
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "LeihuLiantai"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done, last = 0, -1
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            out.write(b)
            done += len(b)
            pct = int(done * 100 / total) if total else 0
            if progress and pct != last:
                last = pct
                progress(f"第一次使用：下載對齊模型（約 1.2 GB，只要下載一次） {pct}%", 0.05 + 0.3 * done / max(total, 1))
    if total and done != total:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"對齊模型下載不完整（{done}/{total}）")
    os.replace(part, f)


def _load_model(models: Path, device: str):
    if _MODEL.get("dev") != device:
        os.environ["TORCH_HOME"] = str(model_dir(models))
        from torchaudio.pipelines import MMS_FA as bundle
        m = _MODEL.get("m")
        # fork：模型資料夾可以是接用別人的，不加 weights_only 時 torch.load 會執行檔案裡夾帶的程式
        model = (m if m is not None else bundle.get_model(with_star=True, dl_kwargs={"weights_only": True})).to(device).eval()
        _MODEL.update(m=model, d=bundle.get_dict(star="*"), dev=device)
    return _MODEL["m"], _MODEL["d"]


# ───────────────────────── 文字 → 字母 ─────────────────────────
def line_units(line: str) -> list[tuple[int, str]]:
    """和練唱台 pipeline._unit_spans 一樣的切法（位置一致），只留要對時間的字：中文一字一個、英文一詞一個、
    假名一個音拍一個（fork；併進來的小字、漢字後面的「っ」不發音，沒有自己的時間，畫面會用前後的字內插）。"""
    out = []
    for m in UNIT_RE.finditer(line):
        s = m.group()
        if CJK.match(s) or s == "々" or s in _BOPOMOFO or re.match(r"[A-Za-z0-9']+$", s) or (re.match(r"[가-힯ぁ-ゖァ-ヺ]", s) and s[0] not in "っッ"):
            out.append((m.start(), s))
    return out


# fork：假名的羅馬拼音（赫本式，MMS 訓練資料用的 uroman 也接近這種拼法）
_ROMA = dict(zip("あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわゐゑをん"
                 "がぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽゔゕゖぁぃぅぇぉゃゅょゎ",
                 "a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no ha hi fu he ho ma mi mu me mo "
                 "ya yu yo ra ri ru re ro wa i e o n ga gi gu ge go za ji zu ze zo da ji zu de do ba bi bu be bo pa pi pu pe po "
                 "vu ka ke a i u e o ya yu yo wa".split(), strict=True))
_PARTICLE = {"は": "wa", "へ": "e", "を": "o"}
_BOPOMOFO = dict(zip("ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙㄧㄨㄩㄚㄛㄜㄝㄞㄟㄠㄡㄢㄣㄤㄥㄦ",
                     "b p m f d t n l g k h j q x zh ch sh r z c s i u u a o e e ai e ao ou an en ang eng er".split(), strict=True))

# fork：韓文一個字＝初聲＋中聲＋終聲，照字碼拆開再拼（文化觀光部式；連音不處理，實測兩首句首誤差中位數約 0.09 秒）
_HANGUL = [s.split(",") for s in (
    "g,kk,n,d,tt,r,m,b,pp,s,ss,,j,jj,ch,k,t,p,h",
    "a,ae,ya,yae,eo,e,yeo,ye,o,wa,wae,oe,yo,u,wo,we,wi,yu,eu,ui,i",
    ",g,kk,ks,n,nj,nh,d,l,lg,lm,lb,ls,lt,lp,lh,m,b,bs,s,ss,ng,j,ch,k,t,p,h")]


def _hangul(c: str) -> str:
    k = ord(c) - 0xAC00
    return _HANGUL[0][k // 588] + _HANGUL[1][k % 588 // 28] + _HANGUL[2][k % 28]


def _moras(kana: str) -> list[str]:
    """平假名 → 每個音拍的羅馬拼音：きゃ＝kya、しゃ＝sha、ファ＝fa；促音、長音併到前一拍（不另外發音）。"""
    out: list[str] = []
    for c in kana:
        if c in "っー":
            continue
        r = _ROMA.get(c, "")
        if c in "ゃゅょ" and out and out[-1].endswith("i") and len(out[-1]) > 1:
            head = out[-1][:-1]
            out[-1] = head + (r[1:] if head in ("sh", "ch", "j") else r)
        elif c in "ぁぃぅぇぉ" and out and len(out[-1]) > 1:
            out[-1] = out[-1][:-1] + r
        elif r:
            out.append(r)
    return out


def _hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def _readings_ja(line: str, units: list[tuple[int, str]], base: list[str], furigana) -> list[str]:
    """fork：base（中文讀音）裡的漢字換成日文讀音，助詞 は／へ／を 念 wa／e／o。
    一個詞的讀音照字數平均分給每個漢字：字典只給整個詞的讀音。"""
    at: dict[int, str] = {}
    pos = 0
    for tok in furigana(line) or []:
        word = "".join(b for b, _ in tok["p"])
        if tok.get("pt") and word in _PARTICLE:
            at[pos] = _PARTICLE[word]
        for b, rd in tok["p"]:
            if rd:
                ms = _moras(_hira(rd))
                if len(ms) < len(b):   # 音拍比字少（百舌鳥＝もず）：改用字母分，才不會有字沒有讀音
                    ms = "".join(ms)
                for i in range(len(b)):
                    at[pos + i] = "".join(ms[len(ms) * i // len(b):len(ms) * (i + 1) // len(b)])
            pos += len(b)
    return [at.get(p, r) for (p, _), r in zip(units, base)]


_taibun = None


def _taiwanese():
    """fork：漢字→台語白話字（不標聲調）的轉換器；沒裝或載入失敗回傳 None，照國語拼音對。"""
    global _taibun
    if _taibun is None:
        try:
            from taibun import Converter
            _taibun = Converter(system="POJ", format="strip", delimiter="-", sandhi="none")
        except Exception as e:
            print(f"[lyrics] 台語讀音不能用（{type(e).__name__}: {e}）", flush=True)
    return _taibun


def _readings_tw(line: str, units: list[tuple[int, str]], base: list[str], conv) -> list[str]:
    """fork：base（國語拼音）裡的漢字換成台語讀音；字典沒有的字照 base。"""
    at: dict[int, str] = {}
    for m in HAN.finditer(line):   # 相鄰的漢字一起查，才查得到詞
        syl = re.split(r"[-\s]+", conv.get(m.group()).strip("- "))
        if len(syl) != len(m.group()):   # 音節數和字數對不上：一個字一個字查
            syl = [conv.get(c) for c in m.group()]
        for i, s in enumerate(syl):   # ⁿ 變 n、o͘ 變 o；查不到的字會原樣傳回，濾完是空的
            at[m.start() + i] = re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", s).lower())
    return [at.get(p) or r for (p, _), r in zip(units, base)]


def _romanize(units: list[tuple[int, str]]) -> list[str]:
    from pypinyin import lazy_pinyin, Style
    global _opencc
    cjk = [u for _, u in units if CJK.match(u) and not HANGUL.match(u)]
    py = []
    if cjk:
        s = "".join(cjk)
        try:   # pypinyin 的詞庫以簡體為主：繁轉簡後判斷破音字比較準
            if _opencc is None:
                from opencc import OpenCC
                _opencc = OpenCC("t2s")
            s2 = _opencc.convert(s)
            if len(s2) != len(s):
                s2 = s
        except Exception:
            s2 = s
        py = lazy_pinyin(s2, style=Style.NORMAL, v_to_u=True, errors=lambda x: ["a"] * len(x))
    out, k = [], 0
    for _, u in units:
        if HANGUL.match(u):
            r = _hangul(u)
        elif CJK.match(u):
            r = py[k] if k < len(py) else "a"
            k += 1
        elif KANA.match(u):
            r = "".join(_moras(_hira(u)))
        elif u in _BOPOMOFO:
            r = _BOPOMOFO[u]
        else:
            r = u
        r = re.sub(r"[^a-z']", "", r.lower().replace("ü", "u").replace("ê", "e")) or "a"
        out.append(r)
    return out


# ───────────────────────── 聲音 ─────────────────────────
def load_vocal(d: Path, back_ranges=None) -> np.ndarray:
    """主唱人聲 16 kHz 單聲道，back_ranges 的段落把合音軌也加進來（平常是整首，見 mms_align_lines），唱在合音軌的歌詞才對得到。"""
    import soundfile as sf
    import torch
    import torchaudio.functional as AF

    def rd(p):
        y, sr = sf.read(str(p), dtype="float32", always_2d=True)
        return AF.resample(torch.from_numpy(y.mean(axis=1)), sr, SR).numpy()
    lead = next((d / f"lead{e}" for e in (".flac", ".wav") if (d / f"lead{e}").exists()), None)
    if lead is None:
        raise RuntimeError("這首還沒有分離出主唱人聲")
    y = rd(lead)
    back = next((d / f"back{e}" for e in (".flac", ".wav") if (d / f"back{e}").exists()), None)
    if back_ranges and back is not None:
        try:
            mix_back(y, rd(back), back_ranges)
        except Exception as e:   # 合音軌壞掉、被別的程式鎖住：只聽主唱，不要整首對不了
            print(f"[lyrics] 合音軌讀不了（{type(e).__name__}: {e}），只聽主唱", flush=True)
    return y


def mix_back(y: np.ndarray, b: np.ndarray, back_ranges) -> None:
    """把合音軌 b 加進 y 的指定段落（原地）。fork：段落重疊也只加一次（和分軌搬移一樣取聯集）。"""
    n = min(len(y), len(b))
    mask = np.zeros(n, bool)
    for a, z in back_ranges:
        mask[max(0, int(float(a) * SR)):max(0, min(n, int(float(z) * SR)))] = True
    y[:n][mask] += b[:n][mask]


def _silence_level(rms: np.ndarray) -> float:
    """fork：低於這個音量算沒有人聲。整軌很小聲時照大聲處的比例降低。用第 99 百分位：人聲只佔 5% 的歌，第 95 會落在底噪上。"""
    top = np.percentile(rms, 99) if len(rms) else 0.0
    return float(np.clip(QUIET_RATIO * top, 1e-4, SILENT_RMS))   # 1e-4：整軌沒有人聲，只剩底噪


def cost_in_silence(em: np.ndarray, y: np.ndarray, hop: int = 320) -> np.ndarray:
    """fork：沒有人聲的地方（前後各留 0.1 秒），每個字母多扣分（原地改）。
    模型在靜音裡給每個字母的分數反而比有人唱歌時高，對不準的句子會整句塞進結尾的靜音。
    實測 42 首：差 1 秒以上的 178 句 → 150 句，〈志明與春嬌〉結尾 7 句 → 1 句。"""
    n = len(em)
    rms = np.sqrt((np.pad(y, (0, n * hop - len(y))).reshape(n, hop) ** 2).mean(axis=1))
    loud = rms >= _silence_level(rms)
    near = np.convolve(loud, np.ones(11))[5:5 + n] > 0
    em[~near, 1:-1] -= SILENT_COST   # 第一欄是空白、最後一欄是 star，靜音本來就該走這兩個
    return em


def emissions(y: np.ndarray, models: Path, device: str, chunk_s: float = 20.0, ctx_s: float = 2.0):
    """整首每 20 ms 的 log 機率。分段算（不吃光顯示卡記憶體），每段前後多給 2 秒上下文。"""
    import torch
    model, _ = _load_model(models, device)
    hop = 320
    n = len(y)
    total = int(math.ceil(n / hop))
    out = None
    chunk, ctx = int(chunk_s * SR), int(ctx_s * SR)
    chunk -= chunk % hop
    ctx -= ctx % hop
    pos = 0
    with torch.inference_mode():
        while pos < n:
            a, b = max(0, pos - ctx), min(n, pos + chunk + ctx)
            seg = torch.from_numpy(np.ascontiguousarray(y[a:b])).to(device)[None]
            seg = seg / (seg.abs().max() + 1e-6) * 0.9
            em, _ = model(seg)
            em = torch.log_softmax(em, dim=-1)[0].float().cpu().numpy()
            if out is None:
                out = np.zeros((total, em.shape[1]), dtype=np.float32)
            f0 = (pos - a) // hop
            nf = min(chunk // hop, total - pos // hop)
            take = em[f0:f0 + nf]
            out[pos // hop: pos // hop + len(take)] = take
            if len(take) < nf:
                out[pos // hop + len(take): pos // hop + nf] = em[-1]
            pos += chunk
    return out, n / SR / total


# ───────────────────────── 對齊 ─────────────────────────
def force_align(em, frame_s: float, lines: list[str], models: Path, device: str, skip=(), readings=None):
    """回傳每個字 dict(line, pos, text, start, end, ctc, nlet)。skip：不對齊的句子（例如這版沒唱的句子）。
    readings（fork）：把漢字的國語拼音換成別的讀音的函式 (句子, 單位, 拼音) -> 讀音。"""
    import torch
    import torchaudio.functional as AF
    _, dic = _load_model(models, device)
    star = dic["*"]
    targets, owner, units = [], [], []
    for li, line in enumerate(lines):
        if li in skip:
            continue
        us = line_units(line)
        if not us:
            continue
        targets.append(star)
        owner.append(None)
        roma = _romanize(us)
        if readings:
            roma = readings(line, us, roma)
        for (pos, txt), r in zip(us, roma):
            ui = len(units)
            units.append({"line": li, "pos": pos, "text": txt, "start": 0.0, "end": 0.0, "ctc": 0.0, "nlet": 0, "reasons": []})
            for ch in r:
                if ch in dic:
                    targets.append(dic[ch])
                    owner.append(ui)
                    units[ui]["nlet"] += 1
    targets.append(star)
    owner.append(None)
    if not units:
        return []
    if len(targets) * 2 > em.shape[0]:
        import pipeline as P
        raise P.UserError("歌詞太長、音檔太短，無法對齊")   # fork：不是當掉：顯示原因，auto_align 不用每次開程式再試
    # fork：句子中間的停頓每格扣一點分（句和句之間走 star，不扣）。不扣的話停頓不用代價，句首的字會飄到前面一兩秒的雜音上。
    # 實測 21 首 735 句：句首差 0.3 秒以上的 87 句 → 69 句，重複副歌的逐字間隔也更一致
    em = em.copy()
    em[:, 0] -= BLANK_COST
    ali, sc = AF.forced_align(torch.from_numpy(em)[None], torch.tensor([targets], dtype=torch.int32), blank=0)
    spans = AF.merge_tokens(ali[0], sc[0].exp())
    per: dict = {}
    for sp, ow in zip(spans, owner):
        if ow is not None:
            per.setdefault(ow, []).append(sp)
    missing = []
    for ui, u in enumerate(units):
        sps = per.get(ui)
        if not sps:
            missing.append(ui)
            continue
        u["start"] = sps[0].start * frame_s
        u["end"] = u["ctc_end"] = sps[-1].end * frame_s
        u["ctc"] = float(np.mean([s.score for s in sps]))
    for ui in missing:   # 查不到讀音的字：放在前後兩字中間，把握度記 0
        u = units[ui]
        p = next((units[j] for j in range(ui - 1, -1, -1) if j not in missing), None)
        nx = next((units[j] for j in range(ui + 1, len(units)) if j not in missing), None)
        a = p["ctc_end"] if p else (nx["start"] - 0.3 if nx else 0.0)
        b = nx["start"] if nx else a + 0.3
        u["start"] = max(0.0, a if b - a < 0.6 else b - 0.3)
        u["end"] = u["ctc_end"] = max(u["start"] + 0.05, b)
        u["reasons"].append("查不到讀音")
    return units


def _rms(d: Path, name: str):
    import soundfile as sf
    p = next((d / f"{name}{e}" for e in (".flac", ".wav") if (d / f"{name}{e}").exists()), None)
    if p is None:
        return None
    try:
        y, sr = sf.read(str(p), dtype="float32", always_2d=True)
    except (OSError, sf.SoundFileError):   # 同 load_vocal：讀不了就當作沒有這一軌
        return None
    y = y.mean(axis=1)
    hop = int(sr * 0.01)
    n = len(y) // hop
    return np.sqrt((y[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)


def refine(units: list[dict], d: Path, notes: list, back_ranges=None) -> None:
    """結束時間、把握度（權重依〈童話鎮〉實測：各原因出現時該字的平均誤差）。"""
    for i in range(1, len(units)):
        if units[i]["start"] < units[i - 1]["start"] + 0.03:
            units[i]["start"] = units[i - 1]["start"] + 0.03
    lead, back = _rms(d, "lead"), _rms(d, "back")
    if lead is not None and back is not None:
        # fork：對齊聽的是主唱＋合音的段落，判斷也用兩軌合起來的音量。平常是整首，所以「合音重疊」只有聲像分離的歌還會出現
        for a, z in back_ranges or []:
            i, j = max(0, int(float(a) * 100)), min(len(lead), len(back), int(float(z) * 100))
            if j > i:
                lead[i:j] = np.hypot(lead[i:j], back[i:j])
                back[i:j] = 0
    faint = 4 * _silence_level(lead) if lead is not None else 0.0   # fork：一般的歌是 0.004；整軌很小聲的跟著降，不會每句都標
    for i, u in enumerate(units):
        nxt = units[i + 1] if i + 1 < len(units) else None
        if nxt is not None and nxt["line"] == u["line"]:
            u["end"] = nxt["start"]
            continue
        lim = min(u["start"] + 2.5, nxt["start"] - 0.05 if nxt else u["start"] + 2.5)
        end = max(u["end"], u["start"] + 0.15)
        if lead is not None:
            seg = lead[int(u["start"] / 0.01):int(lim / 0.01)]
            if len(seg):
                on = np.where(seg > max(seg.max() * 0.12, 1e-4))[0]
                if len(on):
                    end = max(end, u["start"] + (on[-1] + 1) * 0.01)
        u["end"] = min(max(end, u["start"] + 0.1), lim)
    for i, u in enumerate(units):
        rs, score = [], 1.0
        P_ = PENALTY
        if "查不到讀音" in u["reasons"]:
            rs.append("查不到讀音"); score -= P_["查不到讀音"]
        elif u["ctc"] < 0.15:
            rs.append("聲學比對分數很低"); score -= P_["聲學比對分數很低"] if u["nlet"] != 1 else P_["聲學比對分數很低1"]
        elif u["ctc"] < 0.25:
            rs.append("聲學比對分數偏低"); score -= P_["聲學比對分數偏低"] if u["nlet"] != 1 else 0.05
        if u["end"] - u["start"] > 1.2:
            rs.append("長音"); score -= P_["長音"]
        inside = [m for a, b, m in notes if u["start"] + 0.08 < a < u["end"] - 0.05]
        if len(inside) >= 2 and max(inside) - min(inside) >= 2:
            rs.append("轉音"); score -= P_["轉音"]
        if lead is not None and back is not None:
            k0 = int(u["start"] / 0.01)
            k1 = max(k0 + 5, int(u["end"] / 0.01))
            le = float(lead[k0:k1].mean()) if k1 <= len(lead) and k1 > k0 else 0.0
            be = float(back[k0:k1].mean()) if k1 <= len(back) and k1 > k0 else 0.0
            if be > 0.6 * le and be > 0.01:
                rs.append("合音重疊"); score -= P_["合音重疊"]
            if le < faint:
                rs.append("主唱聲音很小"); score -= P_["主唱聲音很小"]
        if i and units[i - 1]["line"] == u["line"] and u["start"] - units[i - 1]["start"] < 0.07:
            rs.append("和前一字擠在一起"); score -= P_["和前一字擠在一起"]
        u["conf"] = round(max(0.0, min(1.0, score)), 2)
        u["reasons"] = rs


def mean_score(units: list[dict]) -> float:
    """整首的平均比對分數（fork）。"""
    return float(np.mean([u.get("ctc", 0.0) for u in units])) if units else 0.0


def align(d: Path, lines: list[str], models: Path, notes: list, back_ranges=None, skip=(), progress=None,
          device: str | None = None, furigana=None) -> list[dict]:
    """整首對齊。回傳每個字 dict(line, pos, text, start, end, ctc, conf, reasons)。
    furigana（fork）：查日文讀音的函式（pipeline.furigana），歌詞有假名時才用。"""
    import torch
    prog = progress or (lambda s, p: None)
    ensure_pypinyin()
    ensure_model(models, prog)
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    prog("讀取主唱人聲", 0.4)
    y = load_vocal(d, back_ranges)
    prog("計算每個字的位置（" + ("顯示卡" if device == "cuda" else "CPU，約半分鐘") + "）", 0.5)
    try:
        em, frame_s = emissions(y, models, device)
    except RuntimeError as e:   # 顯示卡記憶體不夠：改用 CPU，慢一點但能完成
        if device != "cuda" or "out of memory" not in str(e).lower():
            raise
        torch.cuda.empty_cache()
        device = "cpu"
        em, frame_s = emissions(y, models, device)
    em = cost_in_silence(em, y)
    prog("強制對齊", 0.85)
    # fork：漢字的國語、日文（有假名）、台語讀音都對一次，留分數高的（聲音只算一次，多對一次不到 1 秒）。
    # 有假名不一定是日文歌：中文歌夾一句日文、台語歌詞用「の」；實測 7 首國語歌的國語分數都比台語高，2 首台語歌相反
    # 粵語歌不必加粵拼：實測 12 首都過 MIN_SCORE，11 首的國語拼音分數比粵拼高（粵拼高的那首，每句開頭差不到 0.3 秒）
    readings, tries = [None], []
    if furigana and any(KANA.search(l) for l in lines):
        readings.append(lambda *a: _readings_ja(*a, furigana))
    if any(HAN.search(l) for l in lines) and (tw := _taiwanese()):
        readings.append(lambda *a: _readings_tw(*a, tw))
    for rd in readings:
        try:
            tries.append(force_align(em, frame_s, lines, models, device, skip=set(skip), readings=rd))
        except Exception as e:   # 查讀音失敗、拼音太長：用其他讀音；全部不行才算失敗
            if rd is readings[-1] and not tries:
                raise
            print(f"[lyrics] 有一種讀音沒有對成（{type(e).__name__}: {e}），用其他讀音", flush=True)
    units = max(tries, key=mean_score)
    refine(units, d, notes, back_ranges)
    return [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in u.items() if k in
             ("line", "pos", "text", "start", "end", "ctc", "conf", "reasons")} for u in units]
