# 從 pipeline.py 搬出。
# pipeline._load_part 把這個檔案載入 pipeline 的命名空間，等於這段程式寫在 pipeline.py 裡；不能單獨 import。


def _stem_kind(name: str) -> str | None:
    marks = re.findall(r"\((vocals|instrumental|instrument|other|no vocals)\)", name.lower())
    return marks[-1] if marks else None


def _outputs(result, outdir: Path) -> list[Path]:
    paths = []
    for r in result or []:
        p = Path(r)
        if not p.is_absolute():
            p = outdir / p
        paths.append(p)
    if not paths:
        paths = list(outdir.glob("*.wav"))
    return paths


def _pick(paths: list[Path], kind: str) -> Path:
    for p in paths:
        if _stem_kind(p.name) == kind:
            return p
    alt = {"instrumental": ("instrument", "other", "no vocals")}.get(kind, ())
    for p in paths:
        if _stem_kind(p.name) in alt:
            return p
    raise RuntimeError(f"分離結果裡找不到 {kind}：{[p.name for p in paths]}")


# 主唱／合音分離的高品質模型（Mel-Band Roformer，aufr33／viperx）。
# 合音多、或有和聲吟唱的歌，標準模型常把合音留在主唱軌，旋律會在兩個聲部之間亂跳；這個模型分得乾淨很多。
# 用 PyTorch 運算：有顯示卡約幾十秒，只有 CPU 會非常慢（一首歌可能要十幾分鐘），所以「自動」只在顯示卡可用時才用。
HQ_KARAOKE = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"
# 2.1.0：高品質的人聲／伴奏分離模型（BS-Roformer，viperx）。MVSEP 排行榜人聲 10.87／伴奏 17.17 dB，
# 比原本的 MDX-NET Inst HQ 3（9.38／15.68）乾淨很多；伴奏殘留的人聲和主唱軌殘留的鼓都明顯減少
HQ_VOCAL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
_HQ_VOCAL_YAML = "model_bs_roformer_ep_317_sdr_12.9755.yaml"
# fork：設定（hq_vocal_model）可以改選 anvuew 微調的小模型。實測六種語言 24 首：人聲和 ep317 差 +0.20 dB，盲聽、歌詞辨識分不出差別，
# 分離快 35%。GPL-3.0：只從作者頁面下載，不放進安裝檔。audio-separator 的名單裡沒有它，見 gpu_worker.t_separate
HQ_VOCAL_ANVUEW = "bs_roformer_ft1_anvuew_sdr_12.55.ckpt"
_HQ_VOCAL_ANVUEW_YAML = "bs_roformer_ft1_anvuew_sdr_12.55.yaml"
# 兩個都跑、結果平均（gpu_worker.t_separate）：同樣 24 首人聲比 ep317 多 0.36 dB（24 首都較高），整首分離多花約四成時間，
# 顯示卡記憶體峰值幾乎不變（依序跑，保留量多 0.1 GB）。HQ_VOCAL_AVG 只是代號，不是檔案
HQ_VOCAL_AVG = "average"
HQV_PARTS = {HQ_VOCAL_AVG: (HQ_VOCAL, HQ_VOCAL_ANVUEW)}
HQ_VOCALS = {"ep317": HQ_VOCAL, "anvuew": HQ_VOCAL_ANVUEW, "average": HQ_VOCAL_AVG}   # 設定值 → 模型


# 模型下載來源：Hugging Face 的鏡像在台灣比 GitHub 快很多，放第一個；失敗或太慢再換 GitHub。
# 每個檔案都核對大小與 SHA-256（與 GitHub 原檔一致），鏡像就算被換掉也不會用到錯的檔案。
_HF_UVR = "https://huggingface.co/Politrees/UVR_resources/resolve/main/models/"
_RAW_CFG = "https://raw.githubusercontent.com/TRvlvr/application_data/main/mdx_model_data/mdx_c_configs/"
_GH_UVR = "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/"
_GH_AS = "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/"
_HQ_YAML = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956_config.yaml"
_HF_ANVUEW = "https://huggingface.co/anvuew/BS-RoFormer/resolve/24988f47270cb3529b62c4f3bbb8234f4586de9b/"   # 釘住 revision，2026-12-25 核對過
# fork：旋律分析模型（MIT，URKTV 微調自 CN_ChiTu 的 FCPE）。釘住 revision，2026-12-25 下載核對過
PITCH_ONNX = "urktv-pitch-fast-v2.onnx"
MODEL_FILES = {   # 檔名 → (大小, SHA-256, 下載網址…)
    PITCH_ONNX: (47798721, "4bd11666ec5fb5758ba014bc20072b68d202ce2b5a14caa219de105ef4a8140a", [
        "https://huggingface.co/urktv/urktv-pitch/resolve/a9a9a182f517fcaacd873db1c677bb9c9a7c6de9/" + PITCH_ONNX]),
    "UVR-MDX-NET-Inst_HQ_3.onnx": (66759214, "317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc", [
        _HF_UVR + "MDXNet/UVR-MDX-NET-Inst_HQ_3.onnx", _GH_UVR + "UVR-MDX-NET-Inst_HQ_3.onnx"]),
    "UVR_MDXNET_KARA_2.onnx": (52786726, "bf32e15105a09c0f7dddd2b67346146334d6f3ecb399ed7638eba2ab07cbf5f4", [
        _HF_UVR + "MDXNet/UVR_MDXNET_KARA_2.onnx", _GH_UVR + "UVR_MDXNET_KARA_2.onnx"]),
    HQ_KARAOKE: (913096801, "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813", [
        _HF_UVR + "Roformer/MelBand/" + HQ_KARAOKE, _GH_UVR + HQ_KARAOKE, _GH_AS + HQ_KARAOKE]),
    # O12：釘住大小與 SHA-256（2026-11-21 下載核對過）
    _HQ_YAML: (1726, "b35077d94861f068097cce1a5e54633c055e7dcc2613eade4e4dc7c7c9c3f48b", [_GH_AS + _HQ_YAML]),
    # 2.1.1：Hugging Face 的資料夾是 BandSplit（2.1.0 寫成 BSRoformer → 404）；再多一個 GitHub 來源
    HQ_VOCAL: (639331213, "5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa", [
        _HF_UVR + "Roformer/BandSplit/" + HQ_VOCAL, _GH_UVR + HQ_VOCAL, _GH_AS + HQ_VOCAL]),
    _HQ_VOCAL_YAML: (2273, "2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f", [
        _GH_AS + _HQ_VOCAL_YAML, _RAW_CFG + _HQ_VOCAL_YAML]),
    HQ_VOCAL_ANVUEW: (204493312, "60347271e8493fdff28ef558c3b2297afb869a1f4462594ed548038264bec395", [_HF_ANVUEW + HQ_VOCAL_ANVUEW]),
    _HQ_VOCAL_ANVUEW_YAML: (1969, "033e57abee226a480ef410e0631b9fe00e8b7bc9a3bb5fe55659d0b43a238701", [_HF_ANVUEW + "config.yaml"]),
}
# audio-separator 第一次載入模型時要的設定檔；raw.githubusercontent 不通時改走 jsDelivr
# 釘住 commit 並核對檢查碼（O12）：抓 main 分支的話內容會變，檢查碼就對不上。
# 2026-11-21 核對過：main 上的三個檔和這個 commit 的大小、SHA-256 相同
_DATA_COMMIT = "3826b05b570dbd4fbedbc807758803b35348ba1b"
_RAW = f"https://raw.githubusercontent.com/TRvlvr/application_data/{_DATA_COMMIT}/"
_JSD = f"https://cdn.jsdelivr.net/gh/TRvlvr/application_data@{_DATA_COMMIT}/"
MODEL_DATA = {   # 檔名 → (大小, SHA-256, 下載網址…)
    "download_checks.json": (28267, "d3622e1fa19c161d3cf704927711b453d593a3f1eb0f2e0838c3136907935151",
                             [_RAW + "filelists/download_checks.json", _JSD + "filelists/download_checks.json"]),
    "vr_model_data.json": (4380, "6a2021b9aa355c10f845b68c73944d47bd9e1fdf37b8a584b14ce8f88b09bb2f",
                           [_RAW + "vr_model_data/model_data_new.json", _JSD + "vr_model_data/model_data_new.json"]),
    "mdx_model_data.json": (15358, "1aca8f9bcc57233bc714029663a9ec2345d9c7721f91e5e08f46392a879c6a9a",
                            [_RAW + "mdx_model_data/model_data_new.json", _JSD + "mdx_model_data/model_data_new.json"]),
}
HQ_FILES = {k: MODEL_FILES[k] for k in (HQ_KARAOKE, _HQ_YAML)}
HQ_DL = {"state": "idle", "got": 0, "total": HQ_FILES[HQ_KARAOKE][0], "error": ""}
_hq_lock = threading.Lock()
HQV_FILES = {k: MODEL_FILES[k] for k in (HQ_VOCAL, _HQ_VOCAL_YAML)}
HQV_SETS = {HQ_VOCAL: HQV_FILES, HQ_VOCAL_ANVUEW: {k: MODEL_FILES[k] for k in (HQ_VOCAL_ANVUEW, _HQ_VOCAL_ANVUEW_YAML)}}   # 模型 → 要下載的檔案
HQV_SETS[HQ_VOCAL_AVG] = {**HQV_SETS[HQ_VOCAL], **HQV_SETS[HQ_VOCAL_ANVUEW]}   # 放最後：單一模型能用時不靠它退回
HQV_DL = {"state": "idle", "got": 0, "total": HQV_FILES[HQ_VOCAL][0], "error": ""}


STD_VOCAL = "UVR-MDX-NET-Inst_HQ_3.onnx"
_HQ_FAIL = {"vocal": 0, "kara": 0}   # 這次執行中高品質模型失敗幾次；連續失敗 2 次就先不用（重開練唱台再試）


def hq_disabled(cfg: dict) -> bool:
    """fork（Codex r5-3）：設定要用的高品質模型，有一個這次執行已經停用（連續失敗 2 次），補做高品質分離也只會用標準模型。
    只看目前設定要用的（Codex r6-1：人聲失敗兩次後改成標準，主唱的高品質分離補做照做）。"""
    return ((_uses_hq(cfg, "vocal_quality") and _HQ_FAIL["vocal"] >= 2)
            or (_uses_hq(cfg, "karaoke_quality") and _HQ_FAIL["kara"] >= 2))


def _hq_fail_note(d: Path, what: str, e: Exception) -> None:
    msg = f"高品質{what}分離模型無法使用，這首改用標準模型：{str(e)[:160]}"
    with _META_LOCK:
        meta = read_meta(d)
        meta["notes"] = [x for x in meta.get("notes", []) if not x.startswith(f"高品質{what}分離模型無法使用")] + [msg]
        write_meta(d, meta)
_MODEL_CHECKED: set = set()


def _check_model_file(name: str) -> None:
    """模型載入失敗時核對檔案（大小、SHA-256），不對就刪掉讓下次重新下載。每個模型一次執行只核對一次。"""
    if name in HQV_PARTS:
        for part in HQV_PARTS[name]:
            _check_model_file(part)
        return
    spec = MODEL_FILES.get(name)
    p = MODELS / "uvr" / name
    if not spec or not p.exists() or name in _MODEL_CHECKED:
        return
    _MODEL_CHECKED.add(name)
    size, sha, _ = spec
    try:
        bad = (size and p.stat().st_size != size) or (sha and _sha256(p) != sha)
    except OSError:
        bad = False
    if bad:
        print(f"[separate] 模型檔 {name} 核對不正確，已刪除，下次會重新下載", flush=True)
        p.unlink(missing_ok=True)
        # fork（Codex r5-1）：只重設這個模型自己的下載狀態。原本兩組都設成 idle：另一組還在下載時被當成沒在下載，
        # 搬移歌曲庫的檢查就會放行，下載繼續寫舊位置
        tr = {**dict.fromkeys(HQV_SETS, HQV_DL), HQ_KARAOKE: HQ_DL}.get(name)
        if tr is not None and tr.get("state") != "downloading":
            tr.update(state="idle")
    # 設定檔（yaml）也一起看：下載到錯誤頁面時會是 HTML
    for cfgname, (csize, csha, _) in MODEL_FILES.items():
        if cfgname.endswith(".yaml") and name.rsplit(".", 1)[0] in cfgname:
            cp = MODELS / "uvr" / cfgname
            try:
                if cp.exists() and ((csha and _sha256(cp) != csha) or cp.read_bytes()[:20].lstrip().startswith(b"<")):
                    print(f"[separate] 設定檔 {cfgname} 不正確，已刪除", flush=True)
                    cp.unlink(missing_ok=True)
            except OSError:
                pass


def hq_vocal(cfg: dict) -> str:
    """設定選的高品質人聲分離模型。"""
    return HQ_VOCALS.get(cfg.get("hq_vocal_model"), HQ_VOCAL)


def hqv_ready() -> bool:
    """有能用的高品質人聲分離模型。選的那個還沒下載好時，先用下載過的另一個（vocal_model）。"""
    return any(_files_ready(f) for f in HQV_SETS.values())


def hq_ready() -> bool:
    """高品質模型已經完整下載（大小完全正確才算，避免下載到一半的檔案被當成可用）。"""
    return _files_ready(HQ_FILES)


def _files_ready(files: dict) -> bool:
    uvr = MODELS / "uvr"
    for name, (size, sha, _) in files.items():
        p = uvr / name
        try:
            n = p.stat().st_size   # 只 stat 一次：ensure_model 可能剛好在刪壞掉的 yaml，消失就當成還沒好
        except OSError:
            return False
        if (size and n != size) or n == 0:
            return False
        if not _small_file_ok(p, size, sha):
            return False   # 唯讀：狀態輪詢會呼叫這裡，刪檔重抓交給 ensure_model（在模型鎖裡）
    return True


def _small_file_ok(p: Path, size: int | None, sha: str | None) -> bool:
    """小於 1 MB 的設定檔（yaml）也核對 SHA-256（O12：舊版沒核對就下載過）；大檔只看大小。讀不到當成不符。"""
    if not (sha and size and size < (1 << 20)):
        return True
    try:
        return _sha256(p) == sha
    except OSError:
        return False


class _SlowSource(Exception):
    pass


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _open(url: str, start: int = 0, end: int | None = None, timeout: int = 30):
    import urllib.request
    hdr = {"User-Agent": USER_AGENT}
    if start or end is not None:
        hdr["Range"] = f"bytes={start}-{'' if end is None else end - 1}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout)


_LINGER: dict[str, list] = {}   # fork（38）：取消時 5 秒內沒結束的下載執行緒（卡在 read），下次下載同一個檔案前先等它們
_LINGER_LOCK = threading.Lock()


def fetch_file(urls: list[str], dst: Path, size: int | None = None, sha256: str | None = None,
               progress=None, conns: int = 4) -> None:
    """下載檔案：大檔分成幾段同時下載（單一連線被限速時快很多），每段都能續傳；
    一個來源連不上或中斷就換下一個來源。完成後核對大小與 SHA-256 才改成正式檔名。
    progress(已下載, 總大小, 速度) 每半秒呼叫一次；它丟出例外（例如按了停止）就中止下載。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    legacy = dst.with_name(dst.name + ".part")
    if dst.exists():
        if not size or dst.stat().st_size == size:
            return
        if not legacy.exists():
            dst.replace(legacy)            # 舊版直接寫正式檔名、下載到一半的檔案：接著續傳
        else:
            dst.unlink()

    if not size or size < (16 << 20):      # 小檔：一次下載
        last = None
        for url in urls:
            try:
                with _open(url) as r, open(legacy, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                if size and legacy.stat().st_size != size:
                    raise IOError(f"檔案大小不對（{legacy.stat().st_size} / {size}）")
                if sha256 and _sha256(legacy) != sha256:
                    raise IOError("檢查碼不符")
                legacy.replace(dst)
                return
            except Exception as e:
                last = e
                legacy.unlink(missing_ok=True)
                log_error(f"download {dst.name} {url}", e)
        raise last or IOError("下載失敗")

    with _LINGER_LOCK:
        old = _LINGER.pop(str(dst), [])
    for t in old:   # 它們的 stop 已經設了，讀完那段（最多 30 秒逾時）就離開，不會再寫入；還開著 .partK 時接不起來
        t.join()
    seg = -(-size // conns)
    ranges = [(k * seg, min(size, (k + 1) * seg)) for k in range(conns)]
    parts = [dst.with_name(f"{dst.name}.part{k}") for k in range(conns)]
    if legacy.exists():                    # 1.4.5～1.4.9 的單一續傳檔：當作第一段的開頭
        if not parts[0].exists():
            with open(legacy, "r+b") as f:
                f.truncate(min(legacy.stat().st_size, seg))
            legacy.replace(parts[0])
        else:
            legacy.unlink()
    stop = threading.Event()
    errors: list[Exception] = []
    pref = [0]                             # 目前最好用的來源，其他段落也跟著用
    dead: set[str] = set()                 # 確定沒有這個檔案的來源（404 等）：之後所有段落都不再用
    lock = threading.Lock()

    def have(k: int) -> int:
        return parts[k].stat().st_size if parts[k].exists() else 0

    def alive() -> list[int]:
        with lock:
            return [i for i, u in enumerate(urls) if u not in dead]

    def next_src(ui: int) -> int:
        """從 ui 的下一個開始，找一個還能用的來源。"""
        ok = alive()
        if not ok:
            return ui
        for step in range(1, len(urls) + 1):
            if (ui + step) % len(urls) in ok:
                return (ui + step) % len(urls)
        return ui

    def worker(k: int) -> None:
        a, b = ranges[k]
        fails, ui = 0, pref[0]
        while not stop.is_set():
            got = have(k)
            if got >= b - a:
                if got > b - a:
                    with open(parts[k], "r+b") as f:
                        f.truncate(b - a)
                return
            if urls[ui % len(urls)] in dead:
                ui = next_src(ui)
            url = urls[ui % len(urls)]
            wrote = 0
            try:
                with _open(url, a + got, b) as r:
                    if r.status != 206:
                        raise IOError(f"來源不支援分段下載（HTTP {r.status}）")
                    with open(parts[k], "ab") as f:
                        w0, n0 = time.time(), 0
                        while not stop.is_set():
                            chunk = r.read(256 << 10)
                            if not chunk or stop.is_set():   # fork（38）：讀這段的期間按了停止，不寫
                                break
                            f.write(chunk)
                            n0 += len(chunk)
                            wrote += len(chunk)
                            if time.time() - w0 > 30:   # 這個來源慢到不行（每段 < 30 KB/s）：有別的來源就換
                                if n0 < 30e3 * 30 and len(alive()) > 1:
                                    raise _SlowSource()
                                w0, n0 = time.time(), 0
                    if not wrote and not stop.is_set():
                        # fork：回 206 後一個位元組都沒給，算一次失敗、等一下再試（原本不停頓地重連，每條執行緒佔滿一個核心）
                        raise OSError("來源回應後沒有資料")
                fails = 0
            except _SlowSource:
                ui = next_src(ui)          # 太慢：換來源，不算失敗
                pref[0] = ui
            except Exception as e:
                code = getattr(e, "code", None)
                if code in (403, 404, 410):   # 這個來源沒有這個檔案：永久剔除，不要來回切換
                    with lock:
                        dead.add(url)
                    log_error(f"download {dst.name}：來源沒有這個檔案（HTTP {code}），不再使用 {url}", e)
                    if not alive():
                        errors.append(IOError(f"所有下載來源都找不到 {dst.name}"))
                        stop.set()
                        return
                    ui = next_src(ui)
                    pref[0] = ui
                    continue
                fails = 0 if wrote else fails + 1   # 有下載到東西（例如中途斷線）不算連續失敗
                ui = next_src(ui)          # 換下一個來源
                pref[0] = ui
                log_error(f"download {dst.name}[{k}] {url}", e)
                if fails >= 3 * max(1, len(alive())):
                    errors.append(e)
                    stop.set()
                    return
                stop.wait(2)

    threads = [threading.Thread(target=worker, args=(k,), daemon=True) for k in range(conns)]
    for t in threads:
        t.start()
    start_got, t0 = sum(have(k) for k in range(conns)), time.time()
    try:
        while any(t.is_alive() for t in threads):
            for t in threads:
                t.join(0.5 / conns)
            if progress:
                got = sum(have(k) for k in range(conns))
                progress(got, size, (got - start_got) / max(0.5, time.time() - t0))
    except BaseException:
        stop.set()
        for t in threads:
            t.join(5)
        stuck = [t for t in threads if t.is_alive()]
        if stuck:   # 還卡在 read：記下來，下次下載同一個檔案前先等它們（fork，38）
            with _LINGER_LOCK:
                _LINGER.setdefault(str(dst), []).extend(stuck)
        raise
    if errors:
        raise errors[0]
    with open(parts[0], "ab") as f:        # 接起來
        for p in parts[1:]:
            with open(p, "rb") as g:
                shutil.copyfileobj(g, f, 1 << 22)
            p.unlink()
    if parts[0].stat().st_size != size or (sha256 and _sha256(parts[0]) != sha256):
        parts[0].unlink(missing_ok=True)
        raise IOError(f"{dst.name} 下載不完整（檢查碼不符），下次會重新下載")
    parts[0].replace(dst)


_MODEL_DATA_LOCK = threading.Lock()


def ensure_model_data() -> None:
    """audio-separator 需要的模型設定檔；壞掉（例如下載到一半）就重新下載。"""
    with _MODEL_DATA_LOCK:   # fork：背景下載高品質模型和處理歌曲會同時呼叫，小檔的暫存檔名固定，同時下載會互相蓋掉
        _ensure_model_data()


def _ensure_model_data() -> None:
    uvr = MODELS / "uvr"
    for name, (size, sha, urls) in MODEL_DATA.items():
        p = uvr / name
        if p.exists() and _sha256(p) == sha:
            continue
        p.unlink(missing_ok=True)   # 舊版從 main 抓的、下載到一半的、內容不符的：都改抓固定版本（O12）
        try:
            fetch_file(urls, p, size, sha)
        except Exception as e:
            log_error(f"model data {name}", e)
            # 不交給 audio-separator 自己下載：它從 main 抓、不核對檢查碼（O12）
            raise UserError(f"下載分離模型的設定檔失敗（{name}），請確認網路連線後再試") from e


_model_locks: dict = {}
# fork（review-refactor-dimensions.md S2）：這次執行核對過 SHA-256 的大模型檔：路徑 → _file_key
_VERIFIED: dict = {}


def _file_key(st) -> tuple | None:
    """同一個檔案才沿用核對結果：大小、修改時間，加上檔案識別（Windows 是檔案 ID）。換成另一個同大小、
    保留修改時間的檔案（複製工具會保留）也要重新核對（Codex 全面審查）。
    檔案系統給不出識別（st_ino 是 0）時回傳 None：認不出是不是同一個檔案，每次都核對（Codex 再審）。"""
    return (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino) if st.st_ino else None


def _model_file_ok(p: Path, size: int | None, sha: str | None) -> bool:
    """fork（S2）：大模型檔（.ckpt、.onnx）原本只看大小。接用別人的資料夾、手動複製來的檔案大小一樣但內容不同時，
    會悄悄用垃圾權重分離；torch 2.6 以前的環境（以前就裝好的）載入 .ckpt 還會執行裡面的 pickle。
    每次執行第一次用之前核對一次（900 MB 約 2 秒）；檔案換過（換成別的檔案，或大小、修改時間變了）再核對。小檔照原本每次核對。"""
    if not (sha and size and size >= (1 << 20)):
        return _small_file_ok(p, size, sha)
    try:
        st = p.stat()
        key = _file_key(st)
        if key and _VERIFIED.get(str(p)) == key:
            return True
        ok = _sha256(p) == sha
    except OSError:
        return False
    if ok and key:
        _VERIFIED[str(p)] = key
    return ok


def ensure_model(name: str, progress=None) -> None:
    """確認分離模型已經完整下載；沒有或不完整就從最快的來源下載。"""
    if name in HQV_PARTS:
        for part in HQV_PARTS[name]:
            ensure_model(part, progress)
        return
    if name != PITCH_ONNX:   # 旋律分析模型用不到分離模型的設定檔：那邊下載不到時不受影響
        ensure_model_data()
    spec = MODEL_FILES.get(name)
    if not spec:
        return                             # 不認得的模型：交給 audio-separator 自己下載
    size, sha, urls = spec
    p = MODELS / "uvr" / name
    with _model_locks.setdefault(name, threading.Lock()):   # 兩首同時處理時不要重複下載同一個模型
        if p.exists() and (not size or p.stat().st_size == size):
            if _model_file_ok(p, size, sha):   # fork（S2）：大檔也核對
                return
            p.unlink()   # O12：大小對但內容不符（舊版沒核對就下載過；S2：接用、手動複製來的）：刪掉重抓（fetch_file 只看大小）
        fetch_file(urls, p, size, sha, progress)
        with contextlib.suppress(OSError):   # fork（S2）：fetch_file 下載完已經核對過，不再算一次
            if key := _file_key(p.stat()):
                _VERIFIED[str(p)] = key


def _hq_model_ok(name: str) -> bool:
    """fork（S2，Codex 再審）：高品質模型在這首用之前核對 SHA-256（hq_ready 只看大小）。大小對但內容不符：刪掉、
    在背景重新下載，這首先用標準模型；不在歌曲工作裡重抓約 900 MB（離線時這首也不會因此失敗）。"""
    if name in HQV_PARTS:
        return all([_hq_model_ok(part) for part in HQV_PARTS[name]])   # 串列：壞掉的每個都刪掉重抓
    size, sha, _ = MODEL_FILES[name]
    p = MODELS / "uvr" / name
    with _model_locks.setdefault(name, threading.Lock()):
        if _model_file_ok(p, size, sha):
            return True
        p.unlink(missing_ok=True)
    print(f"[separate] 高品質模型 {name} 核對不正確，已刪除，在背景重新下載；這首先用標準模型", flush=True)
    (start_hqv_download if name in HQV_SETS else start_hq_download)()
    return False


def start_hq_download() -> None:
    """在背景下載高品質主唱分離模型（約 900 MB），不佔用處理歌曲的佇列。"""
    _start_download(HQ_FILES, HQ_DL, hq_ready)


def start_hqv_download() -> None:
    """在背景下載設定選的高品質人聲／伴奏分離模型。"""
    files = HQV_SETS[hq_vocal(load_config())]
    _start_download(files, HQV_DL, lambda: _files_ready(files), lambda ok: _hqv_finished(files, ok))


def _hqv_finished(files: dict, ok: bool) -> None:
    if ok:
        _HQ_FAIL["vocal"] = 0   # 剛下載好的還沒試過：前一個模型失敗的次數不算它的
    cfg = load_config()
    if HQV_SETS[hq_vocal(cfg)] is not files and _uses_hq(cfg, "vocal_quality") and not live_status(cfg)["hold"]:
        start_hqv_download()   # 下載期間改選了另一個：接著下載；直播中等下一首歌或下次開程式


def _start_download(files: dict, tracker: dict, ready, finished=None) -> None:
    if NO_BACKGROUND:
        return
    with _hq_lock:
        if tracker["state"] == "downloading" or ready():
            return
        with _LIB_CV:   # fork（70）：搬移中不開始（下載完的檔案會留在舊位置）；和 set_moving 同一把鎖，搬移開始後一定看得到這次的「下載中」
            if STORAGE["moving"]:
                return
            tracker.update(state="downloading", error="", got=0, total=sum(size for size, _, _ in files.values()))

    def run():
        try:
            done = 0   # 兩模型平均有兩個大檔：進度累加，不要下到第二個時倒退
            for name in files:
                ensure_model(name, lambda got, total, spd, done=done: tracker.update(got=done + got))
                done += files[name][0]
            tracker.update(state="done", got=tracker["total"])
            ok = True
        except Exception as e:
            tracker.update(state="error", error=f"{type(e).__name__}: {e}")
            ok = False
        if finished:
            finished(ok)
    threading.Thread(target=run, daemon=True).start()


def hq_status() -> dict:
    if HQ_DL["state"] in ("idle", "done") and hq_ready():
        return {"state": "ready"}
    return dict(HQ_DL)


def hqv_status() -> dict:
    if HQV_DL["state"] in ("idle", "done") and hqv_ready():
        return {"state": "ready"}
    if HQV_DL["state"] == "error" and _files_ready(HQV_SETS[hq_vocal(load_config())]):   # fork：下載失敗後換回已經有的模型
        return {"state": "ready"}
    return dict(HQV_DL)


NO_GPU_NOTE = "（沒有偵測到顯示卡，這首用標準模式）"


HQ_MIN_VRAM = 6e9   # fork（22）：auto 模式下顯示卡記憶體不到這個就用標準模型（BS-Roformer 放不下）；暫定，未實測


LOW_VRAM_NOTE = f"（顯示卡記憶體不到 {HQ_MIN_VRAM / 1e9:.0f} GB，用標準模型）"   # fork（2.4.0 審查 C）；每段各自標，「高品質分離」只改主唱那段


def hq_vram_ok() -> bool:
    """顯示卡記憶體夠不夠用高品質模型。還不知道記憶體大小時照舊（不擋）；不會為了問而開顯示卡處理程式。"""
    vram = (gpu_info(block=False) or {}).get("vram")
    return not vram or vram >= HQ_MIN_VRAM


def _uses_hq(cfg: dict, key: str) -> bool:
    """fork（22、Codex r6-1）：這個設定會不會用高品質模型。vocal_model、karaoke_model、wants_hq、hq_models_ready、
    hq_disabled、separate_uvr 共用，判斷一致。"""
    q = cfg.get(key, "auto")
    return q == "high" or (q == "auto" and cuda_ok() and hq_vram_ok())


def vocal_model(cfg: dict) -> str:
    """要用的人聲／伴奏分離模型。高品質模型還沒下載好時，這首先用標準模型，模型在背景下載。"""
    if _uses_hq(cfg, "vocal_quality") and _HQ_FAIL["vocal"] < 2:   # fork（22）：6 GB 門檻；2.3.5：連續失敗 2 次先不用
        if hqv_ready():
            want = hq_vocal(cfg)
            other = next((m for m, f in HQV_SETS.items() if m != want and _files_ready(f)), None)
            if other and not _files_ready(HQV_SETS[want]):   # fork：剛換成另一個模型、還沒下載好：先用手上的，不退回標準模型
                start_hqv_download()
                return other
            return want
        start_hqv_download()
    return cfg["separation_model"]


def karaoke_model(cfg: dict) -> str:
    """要用的主唱／合音分離模型。高品質模型還沒下載好時，這首先用標準模型，模型在背景下載。"""
    if _uses_hq(cfg, "karaoke_quality") and _HQ_FAIL["kara"] < 2:
        if hq_ready():
            return HQ_KARAOKE
        start_hq_download()
    return cfg["karaoke_model"]


def free_gpu() -> None:
    """把 PyTorch 暫存的顯示卡記憶體還回去。不還的話，後面的歌詞辨識（CTranslate2）可能記憶體不夠，
    Windows 會改用很慢的共用記憶體，看起來就像卡在「判斷歌詞語言」。"""
    import gc
    gc.collect()
    if "torch" in sys.modules:
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
        except Exception:
            pass


_AUTOCAST = {"bad": False}


FINE_HARMONY = 0.5   # 合音能量達到主唱的一半以上，建議用最精細的方式再分一次


def harmony_ratio(d: Path) -> float | None:
    """主唱有聲音的段落裡，合音和主唱的音量比（0＝幾乎沒有合音，1＝和主唱一樣大聲）。"""
    lead = read_audio(stem_path(d, "lead"), sr=PITCH_SR, mono=True, fallback=False)
    back = read_audio(stem_path(d, "back"), sr=PITCH_SR, mono=True, fallback=False)
    n = min(len(lead), len(back)) // 1600 * 1600
    if n < 1600 * 10:
        return None
    lr = np.sqrt(np.mean(lead[:n].reshape(-1, 1600) ** 2, axis=1))
    br = np.sqrt(np.mean(back[:n].reshape(-1, 1600) ** 2, axis=1))
    voiced = lr > max(1e-4, 0.15 * float(np.percentile(lr, 95)))
    if voiced.sum() < 10:
        return None
    return round(float(np.sqrt(np.sum(br[voiced] ** 2) / np.sum(lr[voiced] ** 2))), 3)


LEAD_FIX_V = 3   # 主唱補回的判斷方式版本：改了判斷方式就加一，舊歌會重新檢查一次
# 3（2.3.6）：整段搬回只算有歌詞的地方；沒有歌詞的間奏、前奏、尾奏不搬（以前會被搬到主唱，關掉主唱時那段跟著變小聲）
SPLIT_NOTE = "主唱和合音可能沒分好"


def _lyric_spans(d: Path) -> list[tuple[float, float]]:
    """有時間的歌詞句子（開始、結束秒數）；整句括號的（和聲、旁白）不算。每句最多算 8 秒。"""
    p = d / "lyrics.lrc"
    if not p.exists():
        return []
    try:
        rows = [r for r in parse_lrc(p.read_text(encoding="utf-8", errors="ignore")) if r["t"] is not None]
    except Exception:
        return []
    out = []
    for i, r in enumerate(rows):
        tx = r["text"].strip()
        if not tx or re.fullmatch(r"[（(].*[)）]", tx) or ":" in tx[:8] or "：" in tx[:8]:
            continue   # 空白、整句括號、「作詞：」這類資訊行
        end = rows[i + 1]["t"] if i + 1 < len(rows) else r["t"] + 5
        # 2.3.6：依字數估這句大概唱多久，句子後面接間奏時不會把間奏也算進這句
        cjk = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", tx))
        words = len(re.findall(r"[A-Za-z']+", tx))
        end = min(end, r["t"] + 8, r["t"] + 1.5 + 0.5 * cjk + 0.45 * words)
        if end - r["t"] >= 1.0:
            out.append((r["t"], end))
    return out


def _span_mask(spans, n: int, pad: float = 0.0) -> np.ndarray:
    """每 0.1 秒一格：這格在不在歌詞句子裡（前後多算 pad 秒）。"""
    m = np.zeros(n, dtype=bool)
    for st, en in spans or []:
        m[max(0, int((st - pad) * 10)):min(n, int((en + pad) * 10) + 1)] = True
    return m


def _lead_gap_gain(lead_m: np.ndarray, back_m: np.ndarray, sr: int,
                   spans: list[tuple[float, float]] | None = None) -> tuple[np.ndarray | None, float, dict]:
    """找出主唱被分到合音的地方，回傳（每個樣本要搬回主唱的比例 0～1、搬了幾秒、統計）。
    1. 「主唱幾乎沒聲音、合音卻很大聲」持續 8 秒以上（整段疊錄的副歌，例如〈牛仔很忙〉）。
    2. 有時間歌詞時，再逐句看：明明在唱歌詞，主唱卻幾乎整句沒聲音、合音很大聲 → 那句搬回主唱
       （對唱、多人輪流唱的歌，常常一兩句被分到合音）。
    短短幾秒、又不在歌詞句子裡的，通常是真的合音（間奏和聲、前奏哼唱），不動。
    統計裡 weak 是「主唱有聲音、但比合音小很多」的句數：這種沒辦法整句搬，只提醒。"""
    stats = {"lines": 0, "moved_lines": 0, "weak": 0}
    H = sr // 10
    n = min(len(lead_m), len(back_m)) // H * H
    if n < H * 50:
        return None, 0.0, stats
    lr = np.sqrt(np.mean(lead_m[:n].reshape(-1, H) ** 2, axis=1))
    br = np.sqrt(np.mean(back_m[:n].reshape(-1, H) ** 2, axis=1))
    k = np.ones(15) / 15   # 1.5 秒平滑：一個字、一口氣的空檔不算
    ls = np.sqrt(np.convolve(lr ** 2, k, "same"))
    bs = np.sqrt(np.convolve(br ** 2, k, "same"))
    ref = float(np.percentile(np.maximum(ls, bs), 95))
    if ref <= 1e-5:
        return None, 0.0, stats
    blk = np.zeros(len(ls), dtype=np.float32)
    if not spans:
        return None, 0.0, stats   # 2.3.6：沒有歌詞時間就不搬（分不出是唱歌詞還是間奏的和聲、樂器）
    sung = _span_mask(spans, len(ls), pad=0.5)
    cand = (bs > 0.12 * ref) & (ls < 0.1 * bs) & sung
    i = 0
    while i < len(cand):
        if not cand[i]:
            i += 1
            continue
        j = i
        while j < len(cand) and cand[j]:
            j += 1
        if j - i >= 80:
            blk[max(0, i - 3):min(len(cand), j + 3)] = 1.0   # 前後各多 0.3 秒，接縫不會吃字
        i = j
    if spans:
        k2 = np.ones(5) / 5   # 逐句用 0.5 秒平滑
        ls2 = np.sqrt(np.convolve(lr ** 2, k2, "same"))
        bs2 = np.sqrt(np.convolve(br ** 2, k2, "same"))
        for st, en in spans:
            a, z = int(st * 10), int(en * 10)
            if z > len(ls2) or z - a < 10:
                continue
            act = np.maximum(ls2[a:z], bs2[a:z]) > 0.1 * ref
            if act.sum() < 10:   # 這句幾乎沒唱到（歌詞時間不準或間奏）
                continue
            stats["lines"] += 1
            miss = float(((ls2[a:z] < 0.1 * bs2[a:z]) & act).sum() / act.sum())
            weak = float(((ls2[a:z] < 0.5 * bs2[a:z]) & act).sum() / act.sum())
            if miss >= 0.8:
                stats["moved_lines"] += 1
                blk[max(0, a - 2):min(len(blk), z + 2)] = 1.0
            elif weak >= 0.6:
                stats["weak"] += 1
    sec = float(blk.sum()) / 10
    if sec < 1.0:
        return None, 0.0, stats
    fade = np.convolve(blk, np.ones(3) / 3, "same")   # 0.3 秒淡入淡出
    g = np.interp(np.arange(len(lead_m)), np.arange(len(fade)) * H + H / 2, fade).astype(np.float32)
    return g, sec, stats


BLOCK_FIX_V = 1   # 沒有歌詞可以參考的歌，用聲音判斷主唱在不在合音軌（2.4.5）。改了判斷方式就加一


def _no_lyric_ref(meta: dict) -> bool:
    """沒有歌詞、或歌詞是自動辨識的（只聽主唱軌，主唱被分走的段落本來就辨識不到）：歌詞時間不能當依據。"""
    return meta.get("lyrics_source") in (None, "whisper")


def _sung_blocks(lead_m: np.ndarray, back_m: np.ndarray, sr: int, skip=()) -> list[tuple[float, float]]:
    """2.4.5：不靠歌詞，找出「真正的主唱整段在合音軌」的地方。分離模型偶爾會把主唱的副歌、甚至整首歌當成合音
    （〈思念是一種病〉的副歌、整首〈斑馬斑馬〉）。條件：主唱連續 5 秒以上沒聲音，合音
    （1）和主唱平常唱歌一樣大聲，而且（2）一直在換咬字（唱歌詞）。
    間奏的和聲、哼唱通常比較小聲，或拉長音「喔～啊～」、咬字變化小，不會被選到。"""
    H = sr // 10
    n = min(len(lead_m), len(back_m)) // H
    if n < 50:
        return []
    rms = lambda x: np.sqrt(np.mean(x[:n * H].reshape(n, H) ** 2, axis=1))
    lr, br = rms(lead_m), rms(back_m)
    k = np.ones(15) / 15
    ls, bs = (np.sqrt(np.convolve(v ** 2, k, "same")) for v in (lr, br))
    ref = float(np.percentile(np.maximum(ls, bs), 95))
    if ref <= 1e-5:
        return []
    cand = (bs > 0.12 * ref) & (ls < 0.1 * bs)
    for a, b in skip:
        cand[max(0, int(a * 10)):max(0, int(b * 10) + 1)] = False
    act = lr > 0.1 * ref
    level = float(np.sqrt(np.mean(lr[act] ** 2))) if act.sum() >= 100 else 0.0   # 主唱平常多大聲；幾乎沒有主唱＝0
    hop, blocks, i = 320, [], 0
    while i < n:
        if not cand[i]:
            i += 1
            continue
        j = i
        while j < n and cand[j]:
            j += 1
        if j - i >= 50:
            import librosa   # fork：有可疑的段落才載入（伺服器行程平常不載入，見 leihu/audio_io.py）
            y = back_m[i * H:j * H]
            if sr != PITCH_SR:
                y = librosa.resample(np.asarray(y, dtype=np.float32), orig_sr=sr, target_sr=PITCH_SR)
            mf = librosa.feature.mfcc(y=y, sr=PITCH_SR, n_mfcc=13, hop_length=hop)[1:]
            e = librosa.feature.rms(y=y, hop_length=hop)[0][:mf.shape[1]]
            v = (e > 0.2 * np.percentile(e, 95))[4:]
            move = float(np.abs(mf[:, 4:] - mf[:, :-4]).mean(axis=0)[v].mean()) if v.any() else 0.0
            loud = float(np.sqrt(np.mean(br[i:j] ** 2))) >= 0.85 * level
            blocks.append((i, j, loud and move >= 9.8))
        i = j
    hit = [(a, b) for a, b, ok in blocks if ok]
    if not hit:
        return []
    if not level:   # 整首幾乎沒有主唱：多數段落在唱歌詞才算（只剩和聲的伴奏版不算），是的話整首都搬
        return [(0.0, n / 10)] if len(hit) >= 3 and len(hit) > 0.6 * len(blocks) else []
    return [(max(0.0, a / 10 - 0.3), b / 10 + 0.3) for a, b in hit]


def lead_gap_check(d: Path, lead_m: np.ndarray, back_m: np.ndarray, sr: int) -> tuple[np.ndarray | None, float, dict]:
    """fork：_lead_gap_gain 加上使用者指定當合音的段落（back_ranges）。判斷前先把這些段落在兩軌都當成沒聲音
    （直接改傳進來的兩個陣列）：主唱本來就是空的，不能算成「主唱被分到合音」，也不能帶著旁邊真正的和聲一起搬。"""
    meta = read_meta(d)
    ranges = _back_ranges(meta)
    cut = [slice(max(0, int(a * sr)), max(0, int(b * sr))) for a, b in ranges]
    for s in cut:
        lead_m[s] = 0
        back_m[s] = 0
    # 大半在指定段落裡的句子不逐句檢查：露在段落外的句尾也是合音，不能只憑那一點就判斷主唱整句不見
    spans = [(st, en) for st, en in _lyric_spans(d) or []
             if sum(max(0.0, min(en, b) - max(st, a)) for a, b in ranges) <= (en - st) / 2]
    g, sec, stats = _lead_gap_gain(lead_m, back_m, sr, spans)
    if _no_lyric_ref(meta):   # 2.4.5：沒有歌詞可以參考：用聲音判斷
        blocks = _sung_blocks(lead_m, back_m, sr, ranges)
        if blocks:
            g = np.zeros(len(lead_m), dtype=np.float32) if g is None else g
            f = max(1, int(0.15 * sr))
            for a, b in blocks:
                i, j = int(a * sr), min(len(g), int(b * sr))
                w = np.ones(j - i, dtype=np.float32)
                r = np.linspace(0, 1, min(f, len(w) // 2), dtype=np.float32)
                w[:len(r)], w[len(w) - len(r):] = r, r[::-1]
                g[i:j] = np.maximum(g[i:j], w)
            sec = float((g > 0.5).sum()) / sr
    if g is not None and cut:
        for s in cut:   # 接縫的淡入淡出、整句搬都會蓋到段落裡面，這裡再清一次
            g[s] = 0
        sec = float((g > 0).sum()) / sr
        if sec < 1.0:   # 剩不到 1 秒：和 _lead_gap_gain 一樣不搬（不重寫兩軌、不作廢 KEY 版本）；先比較再四捨五入，0.96 秒不會進位成 1.0
            g, sec = None, 0.0
        else:
            sec = round(sec, 1)
    return g, sec, stats


def _split_text(weak: int, auto: bool) -> str:
    if auto:
        return (f"{SPLIT_NOTE}：有 {weak} 句主唱聲音很小、合音很大（疊錄、對唱或多人合唱的歌常見），"
                "已自動改用合唱模式（旋律用主唱＋合音一起分析）。如果這首其實是一個人唱，可以用「重新分離… → 改回一般歌」")
    return (f"{SPLIT_NOTE}：有 {weak} 句主唱聲音很小、合音很大（疊錄、對唱或多人合唱的歌常見）。"
            "可以試「重新分離… → 高品質分離」；多人輪流唱的歌可以選「合唱模式」")


def user_vocal_mode(meta: dict) -> bool:
    """使用者自己選過一般歌／合唱歌。fork（2.4.0 審查 B）：2.3.x 以前選的只留下 vocal_mode 這個 key（值是 "all" 或 null，
    沒有 vocal_mode_user），也算；自動切換的有 vocal_mode_auto，不算。"""
    return bool(meta.get("vocal_mode_user")) or ("vocal_mode" in meta and not meta.get("vocal_mode_auto"))


def _split_note(d: Path, stats: dict) -> bool:
    """很多句「主唱比合音小很多」：2.3.7 起直接改用合唱模式（主唱＋合音一起分析旋律），不用使用者自己去按。
    使用者自己選過一般歌／合唱歌的不動。回傳這次有沒有自動切到合唱模式（有的話要重新分析旋律）。"""
    switched = False
    with _META_LOCK:
        meta = read_meta(d)
        notes = [x for x in meta.get("notes", []) if SPLIT_NOTE not in x]
        if stats["lines"] >= 6 and stats["weak"] >= max(3, 0.25 * stats["lines"]):
            if not user_vocal_mode(meta) and meta.get("vocal_mode") != "all":
                meta["vocal_mode"] = "all"
                meta["vocal_mode_auto"] = True
                meta["group_auto_pending"] = True   # 下一次分析旋律時用合唱模式（step_pitch 清掉）
                if (meta.get("steps") or {}).get("pitch"):
                    # fork（2.4.0 審查 A）：旋律要用合唱模式重新分析。標 pitch_stale，工作沒跑完就關程式或失敗時，
                    # 背景掃描的補做旋律會接續（leadfix 不進佇列保存）
                    meta["pitch_stale"] = True
                switched = True
            notes.append(_split_text(stats["weak"], bool(meta.get("vocal_mode_auto"))))
        meta["notes"] = notes
        meta["split_suspect"] = stats["weak"]
        write_meta(d, meta)
    if switched:
        print(f"[separate] {d.name}：{stats['weak']} 句主唱很小、合音很大，自動改用合唱模式", flush=True)
    return switched


def auto_group_old(d: Path) -> bool:
    """2.3.7 以前就留下「主唱和合音可能沒分好」提醒的歌：照新規則直接改用合唱模式。回傳有沒有改。"""
    meta = read_meta(d)
    weak = int(meta.get("split_suspect") or 0)
    if not any(SPLIT_NOTE in x for x in meta.get("notes", [])) or weak < 3:
        return False
    return _split_note(d, {"lines": max(6, weak), "weak": weak})


def fix_lead_gaps(d: Path) -> float:
    """主唱被誤分到合音的段落、句子搬回主唱（合音那段同時拿掉）。回傳搬了幾秒；沒有就不改檔。"""
    finish_stem_swap(d)
    lp, bp = stem_path(d, "lead"), stem_path(d, "back")
    if not lp.exists() or not bp.exists():
        return 0.0
    lead, back = read_audio(lp, fallback=False), read_audio(bp, fallback=False)
    n = min(lead.shape[-1], back.shape[-1])
    lead, back = lead[..., :n], back[..., :n]
    g, sec, stats = lead_gap_check(d, lead.mean(axis=0), back.mean(axis=0), SR)
    if g is not None:
        # fork（69、70）：改分軌之前先標記：舊的 KEY 版本是用修正前的分軌做的、旋律要重新分析（step_pitch 做完才清）。
        # 換分軌途中失敗或被關掉，最多多做一次 KEY 版本和旋律，不會把舊的當成有效
        invalidate_variants(d)
        update_meta(d, pitch_stale=True)
        # 原地運算省一份整首暫存；back *= 1 - g 和 back * (1 - g) 逐位元相同（back -= back * g 不同）
        lead += back * g
        back *= 1 - g
        meta = read_meta(d)   # 搬回主唱的地方可能在已經取消的合音段裡：之後再指定同一段要能重新搬
        now = _back_ranges(meta)
        update_meta(d, back_ranges_done=[r for r in _back_ranges(meta, "back_ranges_done") if r in now])
        _replace_stems(d, {"lead": lead, "back": back})   # 兩軌一起換
        invalidate_variants(d)   # 換的期間做好的 KEY 版本（移調在換之前就開始了）也是舊的
        print(f"[separate] 主唱有 {sec:.0f} 秒（{stats['moved_lines']} 句歌詞）被分到合音，已搬回主唱", flush=True)
    _split_note(d, stats)
    update_meta(d, lead_fix=LEAD_FIX_V, lead_fix_sec=round(sec, 1), lead_fix_lrc=_lrc_stamp(d), block_fix=BLOCK_FIX_V)
    return sec


def lead_fix_job(song_id: str, after=None):
    """舊歌：主唱被分到合音的段落搬回主唱，再重新分析旋律（不用重新分離）。"""
    def run(report):
        d = song_dir(song_id)
        report("檢查主唱有沒有被分到合音", 0.05)
        # fork（69）：上次分軌改了、旋律還沒分析完就停止的，這次就算沒有要搬的也重新分析旋律
        moved = fix_lead_gaps(d)
        if moved > 0:
            measure_stem_loudness(d)   # 主唱和合音變了，卡拉OK 的音量也要重算
        getattr(report, "stems_done", lambda: None)()   # 之後只分析旋律
        meta = read_meta(d)
        if moved > 0 or meta.get("pitch_stale") or meta.get("group_auto_pending"):
            step_pitch(d, load_config(), report)
            if after:
                after(song_id)
    return run


def _lrc_stamp(d: Path) -> float:
    """歌詞「時間」的指紋：只改字（例如修正轉繁體的用字）不算換歌詞，不用重新檢查主唱。"""
    import zlib
    spans = _lyric_spans(d)
    if not spans:
        return 0.0
    key = ",".join(f"{round(a * 2)}-{round(b * 2)}" for a, b in spans)
    return float(zlib.crc32(key.encode()))


def lead_fix_needed(meta: dict) -> bool:
    """還沒用目前的判斷方式檢查過，或檢查之後歌詞換過（逐句檢查要用新的歌詞時間）。"""
    stp = meta.get("steps") or {}
    if not (stp.get("separate") and meta.get("separation") == "uvr" and meta.get("id")):
        return False
    if meta.get("lead_fix") != LEAD_FIX_V or (_no_lyric_ref(meta) and meta.get("block_fix") != BLOCK_FIX_V):
        return True
    return meta.get("lead_fix_lrc", 0.0) != _lrc_stamp(song_dir(meta["id"]))


def fine_job(song_id: str, after=None):
    """精細分離：用最精細的設定（重疊 4 次）重新分離主唱與合音，再重新分析旋律。歌詞、錄音不變。"""
    def run(report):
        d = song_dir(song_id)
        cfg = dict(load_config())
        cfg["karaoke_overlap"] = 4
        if cfg.get("karaoke_quality") == "standard":
            cfg["karaoke_quality"] = "auto"
        full = hq_models_ready(cfg)   # 高品質模型都在：這次就等於直播後的補做
        lrc = (d / "lyrics.lrc").exists()
        fit_before = lyrics_timing_fit(d) if lrc else None
        used_light = step_separate(d, cfg, report)
        getattr(report, "gpu_done", lambda: None)()
        getattr(report, "stems_done", lambda: None)()
        step_pitch(d, cfg, report)
        # fork（70）：依實際的分離方式。顯示卡卡住、中途改用 CPU＋標準模型時不算補做完成
        update_meta(d, fine_suggest=False, fine_done=True, fine_queued=False,
                    **({"live_light": False} if full and not used_light else {}))
        if lrc:
            try:
                check_lyrics_after_reseparate(d, fit_before)
            except Exception as e:
                log_error("check_lyrics_after_reseparate", e)
        if after:
            try:
                after(song_id)
            except Exception as e:
                log_error("fine_job after", e)
    return run


def _autocast_ok() -> bool:
    """顯示卡支援快速的半精度運算（RTX 20 系列以後）時，高品質分離用混合精度，速度約快一倍、結果幾乎相同。
    GTX 10 系列以前的顯示卡半精度反而比較慢，維持原本的方式。"""
    if _AUTOCAST["bad"] or not cuda_ok():
        return False
    if not IN_WORKER:
        return ((gpu_info() or {}).get("cc") or 0) >= 7
    try:
        import torch
        return torch.cuda.get_device_capability(0)[0] >= 7
    except Exception:
        return False


_PROG_TLS = threading.local()   # 每個執行緒目前的分離進度（2.1.1：兩首同時分離時各回報各的）
_PROG_PATCHED = {"done": False}
_prog_lock = threading.Lock()


def _patch_tqdm() -> None:
    """把 audio-separator 內部的 tqdm 換成會依執行緒回報進度的版本（只換一次，之後不再還原）。"""
    with _prog_lock:
        if _PROG_PATCHED["done"]:
            return
        import importlib

        def tq(it=None, *a, **k):
            cur = getattr(_PROG_TLS, "cur", None)
            if cur is None or it is None:
                return it if it is not None else iter(())
            return cur.wrap(it)
        for name in _sep_progress.MODS:
            try:
                m = importlib.import_module("audio_separator.separator.architectures." + name)
                m.tqdm = tq
            except Exception:
                pass
        _PROG_PATCHED["done"] = True


class _sep_progress:
    """audio-separator 內部用 tqdm 跑每一段，換成會回報進度的版本，畫面上就看得到分離跑到哪裡；
    按停止時 report 會丟出例外，也能在分離到一半時停下來。"""
    MODS = ("mdx_separator", "mdxc_separator", "vr_separator")

    def __init__(self, label: str, report, start: float, span: float):
        self.best, self.t0 = 0.0, time.time()
        self.cb = lambda p, eta: report(f"{label} {p * 100:.0f}%{eta}", start + span * p)

    def eta(self, p: float) -> str:
        el = time.time() - self.t0
        if p < 0.05 or el < 5:
            return ""
        left = el * (1 - p) / p
        return f"（約剩 {left / 60:.0f} 分鐘）" if left >= 90 else f"（約剩 {max(5, round(left / 5) * 5):.0f} 秒）"

    def wrap(self, it):
        try:
            n = len(it)
        except Exception:
            n = 0

        def gen():
            for i, x in enumerate(it):
                if n:
                    p = i / n
                    if p >= self.best:
                        self.best = p
                        self.cb(p, self.eta(p))
                yield x
        return gen()

    def __enter__(self):
        _patch_tqdm()
        self.prev = getattr(_PROG_TLS, "cur", None)
        _PROG_TLS.cur = self
        return self

    def __exit__(self, *exc):
        _PROG_TLS.cur = self.prev
        return False


def _dl_report(report, label: str, frac: float):
    last = [0.0]

    def cb(got, total, spd):
        if time.time() - last[0] >= 0.5:
            last[0] = time.time()
            report(f"下載{label} {got / 1e6:.0f}／{total / 1e6:.0f} MB（{spd / 1e6:.1f} MB/s）", frac)
    return cb


def _separate(model: str, inp: Path, tmp: Path, overlap: int, autocast: bool,
              label: str, report, start: float, span: float, cpu: bool = False, lean: bool = False) -> list[Path]:
    """用一個分離模型分一次（2.1.1：在顯示卡子程式裡跑，主程式不載入 CUDA）。lean：省記憶體模式（fork）。"""
    import gpu_worker as G
    outs = G.call("separate", model, str(inp), str(tmp), overlap, autocast, label, start, span, progress=report, cpu=cpu,
                  lean=lean)
    return [Path(p) for p in outs]


def separate_uvr(d: Path, cfg: dict, report) -> bool:
    """回傳這次是不是沒用到高品質：途中高品質失敗改用標準模型，或高品質這次執行已經停用（fork，Codex r5-3）。"""
    tmp = d / "_sep"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        return _separate_uvr(d, cfg, report, tmp)
    finally:   # 失敗、停止、延後也清掉暫存分軌（一首幾百 MB），不留在歌曲資料夾裡
        shutil.rmtree(tmp, ignore_errors=True)


def _separate_uvr(d: Path, cfg: dict, report, tmp: Path) -> bool:
    (MODELS / "uvr").mkdir(parents=True, exist_ok=True)
    overlap = 4 if cfg.get("karaoke_overlap") == 4 else 2
    cpu = bool(cfg.get("_cpu"))   # 直播中：只用 CPU
    lean = bool(cfg.get("low_memory"))   # fork：省記憶體模式
    autocast = False if cpu else _autocast_ok()

    report("準備人聲分離模型", 0.07)
    vmodel = vocal_model(cfg)
    if vmodel in HQV_SETS and not _hq_model_ok(vmodel):   # fork（S2）：同大小的壞檔：這首先用標準模型
        vmodel = cfg.get("separation_model") or STD_VOCAL
    vhq = vmodel in HQV_SETS
    # 要高品質、這次卻用了標準模型（這次執行已停用、模型還在下載、壞檔）：直播補做的標記要留著，模型好了再補一次
    missed = not vhq and _uses_hq(cfg, "vocal_quality")
    ensure_model(vmodel, _dl_report(report, "人聲分離模型", 0.07))
    vlabel = "分離人聲與伴奏" + ("（直播中：CPU 輕量處理，下播後自動補做高品質分離）" if cpu else "") + ("（高品質）" if vhq else NO_GPU_NOTE if not cpu and not cuda_ok() else LOW_VRAM_NOTE if not cpu and not hq_vram_ok() else "（高品質模型下載中，這首先用標準模型）" if HQV_DL["state"] == "downloading" else "")
    report(vlabel, 0.08)
    # 2.3.7：沒有顯示卡自動用標準，歌曲下方也寫出原因。fork（2.4.0 審查 C）：分離品質一律自動之後，
    # 顯示卡記憶體不到門檻（22）也改用標準，同樣寫出原因
    if not vhq and not cpu and (not cuda_ok() or not hq_vram_ok()):
        with _META_LOCK:
            meta = read_meta(d)
            # fork（2.4.2.1）：AMD 加速版（ROCm）也用高品質，原文只寫 NVIDIA
            msg = ("沒有偵測到顯示卡，這首用標準模式分離（高品質人聲分離模型需要 NVIDIA 或支援的 AMD 顯示卡）" if not cuda_ok() else
                   f"顯示卡記憶體不到 {HQ_MIN_VRAM / 1e9:.0f} GB，人聲與伴奏用標準模式分離（高品質模型放不下）")
            if msg not in meta.get("notes", []):
                meta["notes"] = meta.get("notes", []) + [msg]
                write_meta(d, meta)
    mix = decode_mix(d, tmp)
    try:
        try:
            outs = _separate(vmodel, mix, tmp, overlap, autocast, vlabel, report, 0.08, 0.26, cpu, lean)
        except JobCancelled:
            raise
        except Exception as e:
            if not (vhq and autocast) or "out of memory" in str(e).lower() or "GpuStalled" in type(e).__name__ or _no_worker(e):
                raise
            log_error("autocast vocal separation", e)
            outs = _separate(vmodel, mix, tmp, overlap, False, vlabel, report, 0.08, 0.26, cpu, lean)
            # fork（22）：一般精度重試成功才算混合精度的問題（兩種都失敗交給下面退回標準模型）；
            # 之後（含這首的第二段）都改用一般精度
            _AUTOCAST["bad"] = True
            autocast = False
    except JobCancelled:
        raise
    except Exception as e:
        # fork（36）：和別首重疊處理時記憶體不夠，交給佇列一次一首重做，不在這裡退回標準模型
        if not vhq or type(e).__name__ == "GpuStalled" or _overlap_oom(e) or _no_worker(e):
            raise
        # 2.3.5：高品質人聲分離模型載入或執行失敗（模型檔損壞、顯示卡不支援…）：改用標準模型，不要整首退回聲像分離。
        # 模型檔核對不過就刪掉，下次會重新下載
        print(f"[separate] 高品質人聲分離失敗，改用標準模型：{type(e).__name__}: {e}", flush=True)
        log_error("hq vocal separation", e)
        if "out of memory" not in str(e).lower():   # fork：顯示卡記憶體不夠不是模型的問題，不計次（同下面的主唱分離）
            _check_model_file(vmodel)
            now = hq_vocal(load_config())
            if vmodel == now or not _files_ready(HQV_SETS[now]):   # fork：處理途中改選了另一個、也下載好了：不算新模型失敗
                _HQ_FAIL["vocal"] += 1
            _hq_fail_note(d, "人聲", e)
        vmodel, vhq, missed = cfg.get("separation_model") or STD_VOCAL, False, True
        vlabel = "分離人聲與伴奏（高品質模型失敗，這首先用標準模型）"
        report(vlabel, 0.08)
        ensure_model(vmodel, _dl_report(report, "人聲分離模型", 0.07))
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        mix = decode_mix(d, tmp)   # 剛才的暫存檔一起清掉了
        outs = _separate(vmodel, mix, tmp, overlap, autocast, vlabel, report, 0.08, 0.26, cpu, lean)
    vname = "bs_roformer" if vhq else "mdx"   # 之後可以找出還沒用新模型處理的歌（fork：三軌換好才寫進 meta）
    voc = tmp / "vocals_only.wav"
    _pick(outs, "vocals").replace(voc)
    inst_p = _pick(outs, "instrumental")

    kara = karaoke_model(cfg)
    if kara == HQ_KARAOKE and not _hq_model_ok(kara):   # fork（S2）：同大小的壞檔：這首先用標準模型
        kara = cfg["karaoke_model"]
    hq = kara == HQ_KARAOKE
    missed = missed or (not hq and _uses_hq(cfg, "karaoke_quality"))
    waiting = not hq and HQ_DL["state"] == "downloading"
    label = "把人聲分成主唱與合音" + ("（高品質）" if hq else NO_GPU_NOTE if not cpu and not cuda_ok() else LOW_VRAM_NOTE if not cpu and not hq_vram_ok() else "（高品質模型下載中，這首先用標準模型）" if waiting else "")
    if not hq:   # 高品質的在上面由 _hq_model_ok 核對（fork，S2）
        ensure_model(kara, _dl_report(report, "主唱分離模型", 0.35))
    report(label, 0.35)

    def run_kara(kara, label, ac):
        outs = _separate(kara, voc, tmp, overlap, ac, label, report, 0.35, 0.18, cpu, lean)
        return [p for p in outs if p != voc and p != inst_p]
    try:
        try:
            outs2 = run_kara(kara, label, autocast)
        except JobCancelled:
            raise
        except Exception as e:
            if _stalled(e) or not (hq and autocast) or "out of memory" in str(e).lower() or _no_worker(e):
                raise
            log_error("autocast separation", e)
            outs2 = run_kara(kara, label, False)
            # 混合精度在這張顯示卡上出問題：之後都改用一般精度（fork：一般精度重試成功才算，兩種都失敗不是精度的問題）
            _AUTOCAST["bad"] = True
    except JobCancelled:
        raise
    except Exception as e:
        # fork：顯示卡卡住交給 step_separate 改用 CPU（原本會在顯示卡上改用標準模型、不設 live_light）；
        # 36：重疊處理時記憶體不夠交給佇列重做
        if not hq or _stalled(e) or _overlap_oom(e) or _no_worker(e):
            raise
        # 高品質模型下載失敗或顯示卡記憶體不夠：改用標準模型，不要整首失敗
        print(f"[separate] 高品質主唱分離失敗，改用標準模型：{type(e).__name__}: {e}", flush=True)
        if "out of memory" not in str(e).lower():
            _check_model_file(HQ_KARAOKE)
            _HQ_FAIL["kara"] += 1
            _hq_fail_note(d, "主唱", e)
        kara, missed = cfg["karaoke_model"], True
        report("把人聲分成主唱與合音（標準）", 0.35)
        ensure_model(kara, _dl_report(report, "主唱分離模型", 0.35))
        outs2 = run_kara(kara, "把人聲分成主唱與合音（標準）", autocast)
    lead_p = _pick(outs2, "vocals")
    back_p = _pick(outs2, "instrumental")

    n = sf.info(str(mix)).frames
    update_meta(d, back_ranges_done=[], back_ranges_v=None)   # fork：新的分軌還沒套用過合音段落（中斷了由背景掃描補做）
    # 三軌一起換：寫到一半失敗（磁碟滿、檔案被鎖）不會留下新主唱配舊伴奏
    _replace_stems(d, {name: fit_length(read_audio(p), n)
                       for name, p in (("lead", lead_p), ("back", back_p), ("inst", inst_p))})
    # fork（2.3.6 審查）：模型名稱等三軌真的換好才寫。之前先寫，分離途中失敗、保留舊分軌（F1）時 meta 會記成新模型，
    # 「全部歌曲升級高品質分離」「優先處理」就以為升級過了
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        meta = read_meta(d)
        meta["vocal_model"] = vname
        meta["karaoke"] = kara
        write_meta(d, meta)
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        fix_lead_gaps(d)   # 2.3.2：疊錄的副歌被整段分到合音 → 搬回主唱
    except Exception as e:
        log_error("fix_lead_gaps", e)
    # 合音比重：合音越多，主唱和合音越難分乾淨，更精細的分離越有幫助
    try:
        h = harmony_ratio(d)
        used_hq = kara == HQ_KARAOKE
        update_meta(d, harmony=h, sep_overlap=overlap if used_hq else None,
                    fine_suggest=bool(used_hq and overlap < 4 and h is not None and h >= FINE_HARMONY))
    except Exception as e:
        log_error("harmony ratio", e)
    return missed


def separate_dsp(d: Path, report) -> None:
    """沒有 AI 模型時的備援：依聲像位置分離（中央=主唱）。"""
    import librosa
    from scipy.ndimage import uniform_filter1d

    report("以聲像位置分離（備援模式）", 0.1)
    mix = np.clip(read_mix(d), -1.0, 1.0)   # fork：保留的原檔解碼後可能超過滿刻度，mix.flac 存檔時會截斷
    n = mix.shape[1]
    N, H = 2048, 512
    L = librosa.stft(mix[0], n_fft=N, hop_length=H)
    R = librosa.stft(mix[1], n_fft=N, hop_length=H)
    P = np.abs(L) ** 2 + np.abs(R) ** 2 + 1e-12
    cross = L * np.conj(R)
    center = 2 * cross.real / P
    sim = 2 * np.abs(cross) / P
    f = librosa.fft_frequencies(sr=SR, n_fft=N)[:, None]
    band = np.where(f < 110, 0, np.where(f < 220, (f - 110) / 110,
                    np.where(f > 9000, np.maximum(0.25, 1 - (f - 9000) / 6000), 1)))
    x = np.clip((center - 0.67) / 0.25, 0, 1)
    x = x * x * (3 - 2 * x)
    ml = uniform_filter1d((x * band).astype(np.float32), 3, axis=1)
    vb = ((f > 180) & (f < 7000)).astype(np.float32)
    yy = np.clip((sim - 0.45) / 0.3, 0, 1)
    mb = uniform_filter1d(((1 - x) * yy * vb * (center > 0)).astype(np.float32), 3, axis=1)
    report("合成分軌", 0.3)
    lead = librosa.istft(ml * (L + R) / 2, hop_length=H, length=n)
    bl = librosa.istft(mb * L, hop_length=H, length=n)
    br = librosa.istft(mb * R, hop_length=H, length=n)
    back = np.stack([bl, br])
    inst = mix - lead[None, :] - back
    update_meta(d, back_ranges_done=[], back_ranges_v=None)   # fork：新的分軌還沒套用過合音段落（中斷了由背景掃描補做）
    _replace_stems(d, {"lead": np.stack([lead, lead]), "back": back, "inst": inst})   # fork：三軌一起換


def is_acapella(d: Path) -> bool:
    """伴奏軌幾乎沒有聲音 → 原曲本來就是清唱／純人聲。"""
    try:
        def rms(name):
            y, _ = sf.read(str(stem_path(d, name)), dtype="float32", always_2d=True)
            return float(np.sqrt(np.mean(y ** 2)) + 1e-9)
        lead, inst = rms("lead"), rms("inst")
        return inst / lead < 0.12
    except Exception:
        return False


def step_separate(d: Path, cfg: dict, report) -> bool:
    """fork（69）：回傳這次實際上是不是沒用到要求的品質：用輕量設定（CPU＋標準模型）分離（顯示卡卡住時會中途改用），
    或要求高品質、卻因為高品質模型失敗改用了標準模型（Codex r5-3）。呼叫端依這個決定 live_light 能不能清掉。"""
    notes = []
    method = "dsp"
    light = bool(cfg.get("_cpu"))
    finish_stem_swap(d)   # 上次換到一半的先換完：這次的暫存檔同名，中途失敗的話就再也換不完，留下一新一舊
    # fork（70）：分離會寫分軌，先讓 KEY 版本失效（刪不掉時留記號）、標記旋律待重做（step_pitch 做完才清），
    # 中途失敗或被關掉也不會把舊的當成有效；中途停止時背景會補做旋律
    invalidate_variants(d)
    with _META_LOCK:
        meta = read_meta(d)
        meta["pitch_stale"] = True
        # fork（Codex r2-4、r5-2）：上一次分離留下的說明在開始時清掉；做完時不再清，
        # 這次分離途中寫的（2.3.5 的「高品質…分離模型無法使用」）才留得住、畫面看得到
        meta["notes"] = [x for x in meta.get("notes", []) if "分離" not in x]
        write_meta(d, meta)
    # 已經有 AI 分軌時，AI 分離失敗就停下來保留它；聲像分離品質差很多，蓋掉就回不來了
    keep_ai = meta.get("separation") == "uvr" and stem_path(d, "lead").exists()
    if module_status()["uvr"]:
        try:
            try:
                missed = separate_uvr(d, cfg, report)
            except Exception as e:
                if type(e).__name__ != "GpuStalled" or cfg.get("_cpu"):
                    raise
                # 2.3.2：顯示卡被其他程式佔滿、分離沒有進度 → 改用 CPU＋標準模型重做，之後自動補做高品質分離
                print("[gpu] 顯示卡太忙，這首改用 CPU＋標準模型分離（之後自動補做高品質分離）", flush=True)
                cfg = dict(cfg, **LIGHT_CFG)
                light = True
                update_meta(d, live_light=True)
                report("顯示卡太忙：改用 CPU 輕量處理（之後自動補做高品質分離）", 0.08)
                missed = separate_uvr(d, cfg, report)
            method = "uvr"
            # fork（Codex r5-3）：這次途中高品質失敗改用標準模型、或高品質這次執行已停用，不算補做完成。
            # 看實際發生的事，不重算設定（重算會和 vocal_model 的判斷不一致）
            light = light or bool(missed)
        except JobCancelled:
            raise   # fork（22）：停止、讓位不是分離失敗，不改跑聲像分離
        except Exception as e:
            if _overlap_oom(e) or _no_worker(e):
                raise   # fork（36）：交給佇列一次一首重做；第 7 批：處理程式開不起來直接失敗
            traceback.print_exc()
            if keep_ai:
                raise UserError(f"AI 分離失敗，保留原本的分軌：{e}") from e
            notes.append(f"AI 分離失敗，改用聲像分離：{e}")
            separate_dsp(d, report)
    else:
        notes.append("沒有安裝 audio-separator，使用聲像分離（品質較差）")
        separate_dsp(d, report)
    invalidate_variants(d)   # fork：分離期間做好的 KEY 版本（移調在分離之前就開始了）也是舊的
    apply_back_ranges(d)
    acap = is_acapella(d)   # 要讀音訊，先在鎖外面算好
    with _META_LOCK:   # 讀出到寫回之間不讓別的執行緒改這首歌的資料
        meta = read_meta(d)
        meta["steps"]["separate"] = True
        meta["separation"] = method
        meta["acapella"] = acap
        meta["notes"] = meta.get("notes", []) + notes
        write_meta(d, meta)
    return light or method == "dsp"   # 聲像分離不算做到要求的品質：live_light 要留著


BACK_RANGES_V = 1   # 沒有這個記號的歌：2.4.3 以前指定的段落可能被自動檢查搬回主唱過，要重新套用一次


def range_num(x) -> bool:
    """合音段落的秒數：API 和讀 meta.json 用同一個規則。True、False 在 Python 也是 int，不算數字。"""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) <= 1e9


def _back_ranges(meta: dict, key: str = "back_ranges") -> list[tuple[float, float]]:
    raw = meta.get(key)
    # fork：接用的歌曲庫裡型別不一定對，不是兩個數字的段落略過，不要讓分離、對齊整個失敗
    return [(float(r[0]), float(r[1])) for r in (raw if isinstance(raw, list) else [])
            if isinstance(r, (list, tuple)) and len(r) == 2 and all(map(range_num, r))]


def _back_mask(ranges: list[tuple[float, float]], n: int) -> np.ndarray:
    """每個樣本要搬到合音的比例（0～1），每段頭尾 0.08 秒淡入淡出。"""
    mask = np.zeros(n, np.float32)
    fade = int(0.08 * SR)
    for a, b in ranges:
        i, j = max(0, int(a * SR)), min(n, int(b * SR))
        if j <= i:
            continue
        m = np.ones(j - i, np.float32)
        f = min(fade, (j - i) // 2)
        if f:
            m[:f] = np.linspace(0, 1, f)
            m[-f:] = np.linspace(1, 0, f)
        mask[i:j] = np.maximum(mask[i:j], m)
    return mask


def apply_back_ranges(d: Path) -> bool:
    """2.4.3：使用者指定「這段整段當合音」（meta["back_ranges"] = [[開始秒, 結束秒], ...]）：
    主唱軌在這段的聲音全部搬到合音軌。例如〈醉清風〉男聲 RAP：卡拉OK（伴奏＋合音）要聽得到、主唱軌和旋律線不要有。
    每次重新分離後都會自動再做一次。
    fork：目前的分軌已經搬過的段落記在 meta["back_ranges_done"]（重新分離時清掉），重送同樣的設定、工作中斷後重跑
    都不會把淡入淡出的地方再搬一次。
    shortcut: 換完分軌、還沒記下之前被強制關閉，重跑時淡入淡出處會多搬一次；要完全避免得把分軌和 meta 一起換。"""
    meta = read_meta(d)
    rs, done = _back_ranges(meta), _back_ranges(meta, "back_ranges_done")
    if all(r in done for r in rs):
        if meta.get("back_ranges") and meta.get("back_ranges_v") != BACK_RANGES_V:
            update_meta(d, back_ranges_v=BACK_RANGES_V)   # fork：早就搬好了，記下來，背景掃描不用每次開程式再排一次
        return False
    finish_stem_swap(d)   # fork：開程式時檔案被鎖住、沒換完的：一新一舊的分軌再搬一次，那一段會兩軌都沒有。還是換不了就讓工作失敗
    lp, bp = stem_path(d, "lead"), stem_path(d, "back")
    if not lp.exists():
        return False
    lead = read_audio(lp, fallback=False)   # fork（70）：讀自己的分軌不改用 ffmpeg
    back = read_audio(bp, fallback=False) if bp.exists() else np.zeros_like(lead)
    n = min(lead.shape[-1], back.shape[-1])
    lead, back = lead[..., :n], back[..., :n]
    done += [r for r in rs if r not in done]
    old, new = _back_mask(_back_ranges(meta, "back_ranges_done"), n), _back_mask(done, n)
    # 目前的主唱是原本的 (1 - old) 倍，要變成 (1 - new) 倍
    moved = lead * np.divide(new - old, 1 - old, out=np.zeros_like(old), where=old < 1)
    # fork（69、70）：和主唱補回一樣，改分軌前先讓 KEY 版本失效、標記旋律待重做，兩軌一起換
    invalidate_variants(d)
    update_meta(d, pitch_stale=True)
    _replace_stems(d, {"lead": lead - moved, "back": back + moved})
    update_meta(d, back_ranges_done=done, back_ranges_v=BACK_RANGES_V)
    invalidate_variants(d)   # 換的期間做好的 KEY 版本也是舊的
    print(f"[separate] {d.name}：{len(rs)} 段指定為合音，主唱搬到合音軌", flush=True)
    return True


def back_ranges_job(song_id: str, after=None):
    """把指定為合音的段落重新套用到目前的分軌，再重新分析旋律。"""
    def run(report):
        d = song_dir(song_id)
        report("把指定的段落搬到合音", 0.1)
        applied = apply_back_ranges(d)
        getattr(report, "stems_done", lambda: None)()   # 之後只分析旋律
        if applied or read_meta(d).get("pitch_stale"):
            step_pitch(d, load_config(), report)
            if after:
                after(song_id)
    return run
