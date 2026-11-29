"""Opus 解码：ctypes 直接调 libopus，不引 pip 依赖。

为什么不走 ffmpeg 子进程：设备 60ms 一帧、一句话几十帧，起进程比解码本身还贵；
为什么自己写 ctypes：PyPI 上的 opus 包都要自带一份 libopus 或钉死版本，而我们只
需要 `opus_decoder_create` / `opus_decode` 两个函数，二十行就够。

libopus 不存在时 `available()` 返回 False——调用方要如实告诉用户「听不到」，
不能把音频悄悄丢掉当成「没说话」。
"""
import ctypes
import ctypes.util

SAMPLE_RATE = 16000
CHANNELS = 1
FRAME_MS = 60
FRAME_SAMPLES = SAMPLE_RATE // 1000 * FRAME_MS  # 60ms @16k = 960

_lib = None
_loaded = False


def _load():
    global _lib, _loaded
    if _loaded:
        return _lib
    _loaded = True
    names = []
    found = ctypes.util.find_library("opus")
    if found:
        names.append(found)
    names += ["libopus.so.0", "libopus.so", "libopus.0.dylib", "opus.dll"]
    for name in names:
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        lib.opus_decoder_create.restype = ctypes.c_void_p
        lib.opus_decoder_create.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
        ]
        lib.opus_decode.restype = ctypes.c_int
        lib.opus_decode.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int,
        ]
        lib.opus_decoder_destroy.restype = None
        lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
        _lib = lib
        return _lib
    return None


def available():
    """这台机器上能不能解码（镜像里有 libopus0 就行）。"""
    return _load() is not None


class OpusDecoder:
    """解 16k 单声道 Opus 包，返回 16-bit 小端 PCM。"""

    def __init__(self, sample_rate=SAMPLE_RATE, channels=CHANNELS):
        lib = _load()
        if lib is None:
            raise RuntimeError("libopus 不可用（镜像里要装 libopus0）")
        self.lib = lib
        self.sample_rate = sample_rate
        self.channels = channels
        self.max_samples = sample_rate // 1000 * FRAME_MS
        error = ctypes.c_int(0)
        self.handle = lib.opus_decoder_create(
            sample_rate, channels, ctypes.byref(error)
        )
        if error.value != 0 or not self.handle:
            self.handle = None
            raise RuntimeError("opus_decoder_create 失败：%d" % error.value)

    def decode(self, packet):
        if not packet:
            return b""
        buffer = (ctypes.c_int16 * (self.max_samples * self.channels))()
        samples = self.lib.opus_decode(
            self.handle, bytes(packet), len(packet),
            buffer, self.max_samples, 0,
        )
        if samples < 0:
            raise RuntimeError("opus_decode 失败：%d" % samples)
        raw = bytes(buffer)
        return raw[:samples * self.channels * 2]

    def close(self):
        if self.handle:
            self.lib.opus_decoder_destroy(self.handle)
            self.handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def decode_frames(frames):
    """把一串 Opus 包解成一整段 PCM；坏包跳过，不让一帧毁掉整句。"""
    decoder = OpusDecoder()
    try:
        chunks = []
        for packet in frames:
            try:
                chunks.append(decoder.decode(packet))
            except RuntimeError:
                continue
        return b"".join(chunks)
    finally:
        decoder.close()
