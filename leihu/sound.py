"""soundfile 的替身：讀檔前先看格式和長度，其他和 soundfile 一樣（用法：from leihu import sound as sf）。

歌曲庫可以是別人給的（接用歌曲庫）：裡面的分軌、錄音不能不看就交給 libsndfile，它看內容、不看副檔名，
有漏洞的舊格式改名成 .flac 也會照樣解析（見 leihu/audio_io.py 的 _for_libsndfile）。
使用者匯入的檔案走 pipeline.read_audio，讀不了時還會改用 ffmpeg；這裡只報錯。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import soundfile

from leihu.audio_io import _for_libsndfile, check_length


class SoundFile(soundfile.SoundFile):
    _held = None   # libsndfile 透過它讀的檔案（_Tail），關的時候一起關

    def __init__(self, file, mode: str = "r", *args, **kw):
        if mode == "r":
            try:
                f = open(file, "rb")  # noqa: SIM115  _Tail 要一直開著
            except OSError as e:
                raise soundfile.LibsndfileError(2, f"讀不到 {file}：") from e   # 2：System error，和 libsndfile 自己開檔失敗相同
            src = None
            try:
                src = _for_libsndfile(f, Path(file))
            finally:
                if src is None or isinstance(src, str):
                    f.close()
            if src is None:
                raise soundfile.SoundFileRuntimeError(f"不是直接讀取的音訊格式：{file}")
            if not isinstance(src, str):
                self._held = f
            file = src
        try:
            super().__init__(file, mode, *args, **kw)
        except BaseException:
            self.close()   # 打不開也要放掉檔案，不然 Windows 上刪不掉、搬不走
            raise

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._held:
                self._held.close()


def read(file, dtype: str = "float64", always_2d: bool = False, to: int = 0):
    """to：讀完要轉成的取樣率，只用來算長度（低取樣率的檔案轉完才變大），不會在這裡轉。"""
    with SoundFile(file) as f:
        check_length(f, to, slow=2)   # 速度最慢 50%：移調版本的分軌會是原曲的兩倍長
        return f.read(dtype=dtype, always_2d=always_2d), f.samplerate


def info(file):
    with SoundFile(file) as f:
        return SimpleNamespace(samplerate=f.samplerate, channels=f.channels, frames=f.frames, subtype=f.subtype,
                               duration=f.frames / f.samplerate)


def direct(path, to: int) -> bool:
    """可以把路徑直接交給自己開檔的套件，不用先解碼。那些套件整檔讀進記憶體、轉成 to 的取樣率，太長的也不行。"""
    try:
        with SoundFile(path) as f:
            check_length(f, to)
            return f._held is None
    except (OSError, soundfile.SoundFileError):
        return False


def __getattr__(name: str) -> Any:
    return getattr(soundfile, name)
