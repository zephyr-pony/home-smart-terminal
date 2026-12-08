"""验证离线 TTS 真的不碰网络（D154）。

做法：在容器里跑，用 `TTS_BACKEND=offline` 建 TTS，然后把 socket 连接全部
打成「必定失败」——如果它偷偷去连微软，就会立刻抛异常；本地 VITS 完全不受影响。
最后检查是否真的拿到了 WAV/mp3 字节。

用法（容器里）：
    docker exec -e TTS_BACKEND=offline -e PYTHONPATH=/app xiaoma \
        python3 /app/scripts/check_offline_tts.py
"""
import asyncio
import socket
import sys
import time

sys.path.insert(0, "/app")


def _block_network():
    """把出站连接全部堵死，模拟真断网。"""
    original = socket.socket.connect
    original_ex = socket.socket.connect_ex

    def blocked(self, address, *args, **kwargs):
        raise OSError("network blocked for offline test: %r" % (address,))

    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    return original, original_ex


def main():
    from tts import build_tts

    print("TTS_BACKEND =", __import__("config").TTS_BACKEND)

    client = build_tts()
    print("后端 =", type(client).__name__)

    text = "峰哥，现在中午一点，今天没有别的提醒了。"

    async def run_once(value):
        t0 = time.monotonic()
        first = None
        chunks = []
        async for chunk in client.iter_bytes(value):
            if first is None:
                first = time.monotonic() - t0
            chunks.append(chunk)
        return b"".join(chunks), first, time.monotonic() - t0

    data, first, total = asyncio.run(run_once(text))
    print("首包 %.2fs  整句 %.2fs  %d 字节" % (
        first if first is not None else -1, total, len(data)))

    # 注意 `iter_bytes` 给的是**设备链路**格式：WAV 原始字节，交给 device_audio
    # 转 Opus；网页那条走 `synthesize_bytes`，出的是 mp3 + audio/mpeg。
    if data.startswith(b"RIFF"):
        print("设备链路格式: WAV ✅")
    elif data.startswith(b"ID3") or data[:1] == b"\xff":
        print("设备链路格式: MP3 ✅")
    else:
        print("设备链路格式: 未知 ❌ %r" % data[:12])
        return 1

    web = asyncio.run(client.synthesize_bytes("网页链路也要能出声。"))
    print("网页链路: %d 字节 mime=%s %s" % (
        len(web), client.mime,
        "✅" if (client.mime == "audio/mpeg" and web[:3] == b"ID3")
        or (client.mime == "audio/wav" and web.startswith(b"RIFF"))
        else "❌ 格式与 mime 不符"))

    # 真正断网再测一遍：堵死 socket 之后还能不能再合成
    original, original_ex = _block_network()
    try:
        async def again():
            return b"".join([c async for c in client.iter_bytes("断网了也要说话。")])
        data2 = asyncio.run(again())
        print("断网后再合成: %d 字节 %s" % (
            len(data2), "✅" if data2 else "❌"))
    finally:
        socket.socket.connect = original
        socket.socket.connect_ex = original_ex
    return 0


if __name__ == "__main__":
    sys.exit(main())
