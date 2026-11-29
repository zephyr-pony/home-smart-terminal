"""Opus 解码：ctypes 直接调 libopus，不引 pip 依赖。

为什么不用 ffmpeg 子进程解码：设备 60ms 一帧、一句话几十帧，起进程比解码本身还贵；
为什么自己写 ctypes：PyPI 上的 opus 包都要自带一份 libopus 或钉死版本，而我们只
需要 `opus_decoder_create` / `opus_decode` 两个函数，二十行就够。

**编码不在这里**：下行出声走 ffmpeg（`adapters/device_audio.py`）。手写 ctypes 编码
2026-11-29 在真机上踩过两次坑——`c_char_p` 传输出缓冲区会丢结果，`handle` 不按
`c_void_p` 传会被截成 32 位直接段错误。ffmpeg 一行命令就够，没必要冒这个险。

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


def iter_ogg_packets(data):
    """从 Ogg 流里拆出每个 Opus 包（按 lacing 规则）。

    ffmpeg 的 `-f ogg` 输出里前两个包是 OpusHead / OpusTags，这里一并返回，
    由调用方过滤——分辨「哪些是要发给设备的音频」不该藏在这个函数里。
    """
    packets = []
    current = bytearray()
    pos = 0
    total = len(data or b"")
    while True:
        start = data.find(b"OggS", pos)
        if start < 0 or start + 27 > total:
            break
        segments = data[start + 26]
        table_end = start + 27 + segments
        if table_end > total:
            break
        table = data[start + 27:table_end]
        body_pos = table_end
        for size in table:
            current.extend(data[body_pos:body_pos + size])
            body_pos += size
            if size < 255:
                if current:
                    packets.append(bytes(current))
                current = bytearray()
        pos = body_pos
    return packets


def audio_packets(data):
    """Ogg 流 → 真正要下发的 Opus 包（去掉 OpusHead / OpusTags）。"""
    return [
        packet for packet in iter_ogg_packets(data)
        if packet and not packet.startswith(b"OpusHead")
        and not packet.startswith(b"OpusTags")
    ]
