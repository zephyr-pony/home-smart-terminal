"""把一句话变成设备能播的 Opus 包（D96 阶段③）。

链路：edge-tts（mp3）→ ffmpeg 解成 24k 单声道 PCM → libopus 编 60ms 帧。

为什么用 ffmpeg 解 mp3：镜像里已经有它（打印/Office 转换也在用），不值得为
mp3 再引一个解码库；一句话一次调用，50ms 左右。

为什么不是流式：现在先把整句 mp3 拿到手再解码（一句话几十 KB，内存无压力），
首句延迟的主要成本是 edge-tts 本身、不是解码。真嫌慢再改成边合成边解，
接口不用变（`synthesize_opus` 是 async generator）。
"""
import asyncio
import shutil

from adapters import opus_codec

SAMPLE_RATE = 24000
FRAME_MS = 60


def ffmpeg_available():
    """镜像里有没有 ffmpeg（解 mp3 要用）。"""
    return shutil.which("ffmpeg") is not None


async def mp3_to_pcm(mp3, sample_rate=SAMPLE_RATE):
    """mp3 字节 → 16-bit 小端单声道 PCM（默认 24k）。"""
    if not mp3:
        return b""
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0",
        "-f", "s16le", "-acodec", "pcm_s16le",
        "-ac", "1", "-ar", str(sample_rate),
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate(mp3)
    if process.returncode != 0:
        detail = (err or b"").decode("utf-8", "ignore").strip()[:200]
        raise RuntimeError("ffmpeg 解码 mp3 失败（%d）：%s" % (
            process.returncode, detail or "无输出",
        ))
    return out


def encode_frames(pcm, sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS):
    """PCM → Opus 包。生成器，逐帧产出（一句话几十到几百帧）。"""
    if not pcm:
        return
    encoder = opus_codec.OpusEncoder(
        sample_rate=sample_rate, channels=1, frame_ms=frame_ms,
    )
    try:
        for frame in opus_codec.pcm_frames(pcm, encoder.frame_bytes):
            packet = encoder.encode(frame)
            if packet:
                yield packet
    finally:
        encoder.close()


async def synthesize_opus(text, tts_client, sample_rate=SAMPLE_RATE,
                          frame_ms=FRAME_MS):
    """一句话 → Opus 包（async generator）。合成失败会抛，由调用方决定降级。"""
    text = (text or "").strip()
    if not text:
        return
    mp3 = await tts_client.synthesize_bytes(text)
    if not mp3:
        raise RuntimeError("TTS 没返回音频")
    pcm = await mp3_to_pcm(mp3, sample_rate=sample_rate)
    for packet in encode_frames(pcm, sample_rate=sample_rate, frame_ms=frame_ms):
        yield packet
