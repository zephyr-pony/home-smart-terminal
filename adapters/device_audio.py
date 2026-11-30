"""把一句话变成设备能播的 Opus 包（D96 阶段③）。

链路：edge-tts（mp3）→ ffmpeg 直接转 Ogg/Opus（24k 单声道、60ms 帧、24kbps）
→ 拆包下发。

为什么不在 Python 里自己编 Opus：ctypes 调 libopus 的编码器 2026-11-29 在真机上
踩了两次——输出缓冲区按 `c_char_p` 传会丢结果，`handle` 不按 `c_void_p` 传会被
截成 32 位、直接段错误把服务打挂。ffmpeg 一条命令就够，只留解码用 ctypes
（那条路走着稳）。

**边合成边转码**（2026-11-30）：edge-tts 的 mp3 是分块出的，直接写进 ffmpeg 的
stdin；ffmpeg 出一页 Ogg 就拆一包发一包。原来是「整句 mp3 收完 → 一起转 → 再发」，
首包要等整句合成（1 秒以上）；流式之后首包 0.4–0.6 秒。接口没变，还是
`synthesize_opus(text, tts_client)` 这个 async generator，调用方不用改。
"""
import asyncio
import shutil

from adapters import opus_codec

SAMPLE_RATE = 24000
FRAME_MS = 60
BITRATE = 24000
# ffmpeg 一次读多少：一页 Ogg 通常几百字节，4K 足够，也不会把首包攒住
READ_SIZE = 4096
# Ogg 一页装多久的音频。ffmpeg 默认攒满 1 秒才写一页（`-page_duration` 默认
# 1000000µs），流式下发时首包就被这 1 秒音频卡住了；120ms（两帧）既把首包提前，
# 页头开销也只有 6% 左右（60ms 一页是 14%，省不出更多延迟）。
PAGE_MS = 120


def ffmpeg_available():
    """镜像里有没有 ffmpeg（转码要用）。"""
    return shutil.which("ffmpeg") is not None


def _spawn_ffmpeg(sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS, bitrate=BITRATE):
    return asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0",
        "-c:a", "libopus",
        "-b:a", str(int(bitrate)),
        "-ar", str(int(sample_rate)),
        "-ac", "1",
        "-frame_duration", str(int(frame_ms)),
        "-application", "voip",
        "-page_duration", str(int(PAGE_MS) * 1000),
        "-f", "ogg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def _once(data):
    """把一段字节包成 async 迭代器（批量入口复用流式通道）。"""
    if data:
        yield data


async def _transcode(chunks, sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS,
                     bitrate=BITRATE):
    """mp3 字节块流 → Opus 包流。ffmpeg 边吃边吐，出一包 yield 一包。"""
    process = await _spawn_ffmpeg(
        sample_rate=sample_rate, frame_ms=frame_ms, bitrate=bitrate)

    async def pump():
        """把上游的 mp3 块写进 ffmpeg；上游结束就关 stdin，让 ffmpeg 收尾。"""
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                process.stdin.write(chunk)
                await process.stdin.drain()
        finally:
            try:
                process.stdin.close()
            except Exception:
                pass

    pump_task = asyncio.ensure_future(pump())
    # stderr 必须有人读：ffmpeg 报错多的时候管道写满会把它卡住，整句就没声了
    err_task = asyncio.ensure_future(process.stderr.read())
    reader = opus_codec.OggPacketReader()
    sent = 0
    try:
        while True:
            data = await process.stdout.read(READ_SIZE)
            if not data:
                break
            for packet in reader.feed(data):
                if packet.startswith(b"OpusHead") or packet.startswith(b"OpusTags"):
                    continue
                sent += 1
                yield packet
        err = await err_task
        code = await process.wait()
        await pump_task          # 合成侧的异常在这里浮出来（别让它悄悄消失）
        if code != 0:
            detail = (err or b"").decode("utf-8", "ignore").strip()[:200]
            raise RuntimeError("ffmpeg 转 Opus 失败（%d）：%s" % (
                code, detail or "无输出",
            ))
        if not sent:
            raise RuntimeError("TTS 没返回音频")
    finally:
        for task in (pump_task, err_task):
            if not task.done():
                task.cancel()
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await process.wait()
            except Exception:
                pass


async def mp3_to_opus_packets(mp3, sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS,
                              bitrate=BITRATE):
    """mp3 字节 → Opus 包列表（24k 单声道，60ms 一帧）。"""
    if not mp3:
        return []
    return [
        packet async for packet in _transcode(
            _once(mp3), sample_rate=sample_rate, frame_ms=frame_ms,
            bitrate=bitrate,
        )
    ]


async def synthesize_opus(text, tts_client, sample_rate=SAMPLE_RATE,
                          frame_ms=FRAME_MS):
    """一句话 → Opus 包（async generator）。合成失败会抛，由调用方决定降级。

    有 `iter_bytes` 就边合成边转（设备链路正常路径）；只有 `synthesize_bytes`
    的老实现/测试替身退回整段——两条路拆包和下发的行为一致。
    """
    text = (text or "").strip()
    if not text:
        return
    if hasattr(tts_client, "iter_bytes"):
        chunks = tts_client.iter_bytes(text)
    else:
        async def once():
            mp3 = await tts_client.synthesize_bytes(text)
            if mp3:
                yield mp3
        chunks = once()
    async for packet in _transcode(
            chunks, sample_rate=sample_rate, frame_ms=frame_ms):
        yield packet
