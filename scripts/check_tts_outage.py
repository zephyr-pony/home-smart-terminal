"""验证 edge 档位断网时兜底要多久（D154）。

这是「断网也能用」的另一半：默认档位是 edge，断网时它会先尝试连微软。
edge-tts 出厂 `connect_timeout=10`，也就是**首句要干等 10 秒**才轮到本地。
这个脚本量出真实数字，好决定 `TTS_EDGE_CONNECT_TIMEOUT` 该设多少。

做法：把出站连接指向一个**必定超时**的地址（黑洞），模拟断网。
"""
import asyncio
import socket
import sys
import time

sys.path.insert(0, "/app")


def block(delay_seconds=0):
    """让 connect 指向不可达地址；可选先 sleep 模拟超时等待。"""
    original = socket.socket.connect

    def blocked(self, address, *args, **kwargs):
        if delay_seconds:
            time.sleep(delay_seconds)
        raise OSError("network blocked: %r" % (address,))

    socket.socket.connect = blocked
    return original


def main():
    from tts import TTS, build_tts

    for timeout in (10, 4, 2):
        original = block(delay_seconds=0)
        try:
            client = TTS(connect_timeout=timeout)
            t0 = time.monotonic()
            error = None
            try:
                asyncio.run(client.synthesize_bytes("断网测试。"))
            except Exception as exc:
                error = exc
            elapsed = time.monotonic() - t0
            print("connect_timeout=%2ds -> 失败用了 %.2fs（%s）" % (
                timeout, elapsed, type(error).__name__ if error else "没失败?"))
        finally:
            socket.socket.connect = original

    # 整条兜底链路：edge 慢了多久才轮到本地
    original = block(delay_seconds=0)
    try:
        client = build_tts()
        if not hasattr(client, "primary"):
            print("当前档位不是 edge（%s），跳过兜底计时" % type(client).__name__)
            return 0
        t0 = time.monotonic()
        data = asyncio.run(client.synthesize_bytes("断网了，用本地声音。"))
        elapsed = time.monotonic() - t0
        print("edge 断网 -> 本地兜底：%.2fs，%d 字节，mime=%s" % (
            elapsed, len(data), client.mime))
    finally:
        socket.socket.connect = original
    return 0


if __name__ == "__main__":
    sys.exit(main())
