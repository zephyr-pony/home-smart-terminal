"""把一句话变成设备能播的 Opus 包（D96 阶段③）。

链路：edge-tts（mp3）→ ffmpeg 直接转 Ogg/Opus（24k 单声道、60ms 帧、24kbps）
→ 拆包下发。

为什么不在 Python 里自己编 Opus：ctypes 调 libopus 的编码器 2026-11-29 在真机上
踩了两次——输出缓冲区按 `c_char_p` 传会丢结果，`handle` 不按 `c_void_p` 传会被
截成 32 位、直接段错误把服务打挂。ffmpeg 一条命令就够，只留解码用 ctypes
（那条路走着稳）。

为什么先把整句合成完：一句话的 mp3 几十 KB，内存无压力；延迟大头是 edge-tts
本身，不是这 50ms 的转码。真嫌慢再改成边合成边转，接口不用变。
"""
import asyncio
import shutil

from adapters import opus_codec

SAMPLE_RATE = 24000
FRAME_MS = 60
BITRATE = 24000


def ffmpeg_available():
    """镜像里有没有 ffmpeg（转码要用）。"""
    return shutil.which("ffmpeg") is not None


async def mp3_to_opus_packets(mp3, sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS,
                               bitrate=BITRATE):
    """mp3 字节 → Opus 包列表（24k 单声道，60ms 一帧）。"""
    if not mp3:
        return []
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0",
        "-c:a", "libopus",
        "-b:a", str(int(bitrate)),
        "-ar", str(int(sample_rate)),
        "-ac", "1",
        "-frame_duration", str(int(frame_ms)),
        "-application", "voip",
        "-f", "ogg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate(mp3)
    if process.returncode != 0:
        detail = (err or b"").decode("utf-8", "ignore").strip()[:200]
        raise RuntimeError("ffmpeg 转 Opus 失败（%d）：%s" % (
            process.returncode, detail or "无输出",
        ))
    return opus_codec.audio_packets(out)


async def synthesize_opus(text, tts_client, sample_rate=SAMPLE_RATE,
                          frame_ms=FRAME_MS):
    """一句话 → Opus 包（async generator）。合成失败会抛，由调用方决定降级。"""
    text = (text or "").strip()
    if not text:
        return
    mp3 = await tts_client.synthesize_bytes(text)
    if not mp3:
        raise RuntimeError("TTS 没返回音频")
    for packet in await mp3_to_opus_packets(
            mp3, sample_rate=sample_rate, frame_ms=frame_ms):
        yield packet
