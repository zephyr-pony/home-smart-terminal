"""语音合成模块 - Edge TTS

两种使用方式：
- CLI/本机：`speak(text)` — 合成 + pygame 播放
- 服务端：`synthesize_bytes(text)` — async 合成返回 mp3 字节（FastAPI 直接 await）
          或 `synthesize_to_file(text, path)` — 同步合成到文件

注意：私有 asyncio loop 一旦创建永不 close（Windows Proactor 下
close 会触发 "Event loop is closed" 警告，历史坑）。
"""
import asyncio
import edge_tts
import tempfile
import os

from agent.speech import plain_text
from config import TTS_VOICE


class TTS:
    # 网页链路按这个类型返回字节；本地后端会覆盖成 audio/wav（无 ffmpeg 时）
    mime = "audio/mpeg"

    def __init__(self, voice=TTS_VOICE):
        """初始化 Edge TTS。

        Args:
            voice: 微软语音角色，默认晓晓（女声）
                   其他可选: zh-CN-YunxiNeural(男声), zh-CN-XiaoyiNeural(女声)
        """
        self.voice = voice
        # 常驻事件循环：仅 CLI 的 speak() 使用；服务端路径不碰它。
        # 不关闭，避免 aiohttp 连接清理时触发 "Event loop is closed" 警告。
        self.loop = None

    def _get_loop(self):
        """懒创建私有事件循环（CLI 播放用）。"""
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
        return self.loop

    # ---------- 服务端：async 合成 ----------

    async def synthesize_bytes(self, text):
        """异步合成语音，返回 mp3 字节（FastAPI async handler 直接 await）。

        Args:
            text: 要合成的文本

        Returns:
            bytes: MP3 音频数据
        """
        if not text or not text.strip():
            return b""
        chunks = []
        async for data in self.iter_bytes(text):
            chunks.append(data)
        return b"".join(chunks)

    async def iter_bytes(self, text):
        """边合成边给 mp3 字节块（设备链路用）。

        edge-tts 的 `stream()` 本身就是按块返回的；先 `synthesize_bytes` 攒成整段、
        再交给 ffmpeg，等于白等一次整句合成。这里直接把块交出去，首包能早半秒。
        """
        if not text or not text.strip():
            return
        text = plain_text(text)
        if not text.strip():
            return
        communicate = edge_tts.Communicate(text, self.voice)
        async for chunk in communicate.stream():
            if chunk["type"] == "audio" and chunk["data"]:
                yield chunk["data"]

    def synthesize_to_file(self, text, output_path):
        """同步合成语音到文件（供后台线程/脚本使用）。

        Args:
            text: 要合成的文本
            output_path: 输出 mp3 文件路径
        """
        if not text or not text.strip():
            return
        self._get_loop().run_until_complete(self._synthesize(text, output_path))

    # ---------- CLI：合成 + 本机播放 ----------

    def speak(self, text):
        """合成并播放语音（CLI/本机用）。

        Args:
            text: 要说的文本
        """
        if not text.strip():
            return

        fd, mp3_path = tempfile.mkstemp(suffix='.mp3')
        os.close(fd)
        try:
            self.synthesize_to_file(text, mp3_path)
            from audio_io import play_audio_file
            play_audio_file(mp3_path)
        except Exception as e:
            print(f"TTS 出错: {e}")
        finally:
            try:
                os.remove(mp3_path)
            except OSError:
                pass

    async def _synthesize(self, text, output_path):
        """异步合成语音到文件。"""
        communicate = edge_tts.Communicate(plain_text(text), self.voice)
        await communicate.save(output_path)


def build_tts():
    """按配置建 TTS：默认 edge，`TTS_BACKEND=local` 且模型可用才换本地。

    本地不可用（没装 sherpa-onnx、模型没下）时**回落 edge 并打一行警告**——
    离线播报是个可选增强，不该因为它把整个服务起不来。
    启动时先合成一句（warmup），把那 0.5 秒的模型加载挪出第一句话。
    """
    from config import TTS_BACKEND

    if str(TTS_BACKEND or "").strip().lower() == "local":
        try:
            from adapters.local_tts import LocalTTS

            client = LocalTTS.from_config()
            client.warmup()
            print("🔈 TTS：本地 VITS（%s）" % client.model_dir)
            return client
        except Exception as exc:  # 模型缺失 / 依赖没装 / 加载失败
            print("⚠️ 本地 TTS 不可用，回落 edge-tts：%s" % exc)
    return TTS()
