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
# Opus 的应用模式（D148）：`voip` 是为 8–16kbps 电话设计的，会**砍高频、压动态**，
# 本地 TTS 接上后听感明显发虚（实测高频 -2.7dB、峰值 -1.4dB）。
# `lowdelay` 下同样的 24kbps 几乎无损（高频/峰值与源一致），代价是编码延迟略高
# （几毫秒级，对每秒几十包的对话无感）。
AUDIO_APPLICATION = "lowdelay"
# ffmpeg 一次读多少：一页 Ogg 通常几百字节，4K 足够，也不会把首包攒住
READ_SIZE = 4096
# Ogg 一页装多久的音频。ffmpeg 默认攒满 1 秒才写一页（`-page_duration` 默认
# 1000000µs），流式下发时首包就被这 1 秒音频卡住了；120ms（两帧）既把首包提前，
# 页头开销也只有 6% 左右（60ms 一页是 14%，省不出更多延迟）。
PAGE_MS = 120

# 短句 Opus 缓存（D117）：唤醒应答、固定提示这些每次一模一样的句子，没必要每回都
# 走一遍 edge-tts。只收 ≤ CACHE_MAX_CHARS 的句子，最多留 CACHE_MAX_ITEMS 条；
# 一条 4 字的话约 30–40KB，上限撑死一两 MB。
CACHE_MAX_CHARS = 24
CACHE_MAX_ITEMS = 32
_phrase_cache = {}


def _remember(key, packets):
    """正常播完才存；超出上限先丢最早的那条（dict 保插入序）。"""
    _phrase_cache[key] = tuple(packets)
    while len(_phrase_cache) > CACHE_MAX_ITEMS:
        _phrase_cache.pop(next(iter(_phrase_cache)))


def cached_phrases():
    """已缓存的短句（测试与排查用）。"""
    return [key[2] for key in _phrase_cache]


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
        "-application", AUDIO_APPLICATION,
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

    **短句存一份 Opus 缓存（D117）**：唤醒应答这类固定短句每次都要走一遍
    edge-tts（首包 1 秒以上），而内容是固定的。只缓存 ≤ `CACHE_MAX_CHARS` 的句子，
    正常播完才存；被中途取消（打断/断线）的半截不存。
    """
    text = (text or "").strip()
    if not text:
        return
    key = None
    if len(text) <= CACHE_MAX_CHARS:
        key = (sample_rate, frame_ms, text)
        cached = _phrase_cache.get(key)
        if cached:
            for packet in cached:
                yield packet
            return
    if hasattr(tts_client, "iter_bytes"):
        chunks = tts_client.iter_bytes(text)
    else:
        async def once():
            mp3 = await tts_client.synthesize_bytes(text)
            if mp3:
                yield mp3
        chunks = once()
    collected = []
    finished = False
    try:
        async for packet in _transcode(
                chunks, sample_rate=sample_rate, frame_ms=frame_ms):
            if key is not None:
                collected.append(packet)
            yield packet
        finished = True
    finally:
        if finished and key is not None and collected:
            _remember(key, collected)
