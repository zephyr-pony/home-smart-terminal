"""语音合成：默认 Edge TTS，本地 VITS 兜底（D151）；可强制离线（D154）。

两种使用方式：
- CLI/本机：`speak(text)` — 合成 + pygame 播放
- 服务端：`synthesize_bytes(text)` — async 合成返回 mp3 字节（FastAPI 直接 await）
          或 `synthesize_to_file(text, path)` — 同步合成到文件

三个档位（`TTS_BACKEND`）：
- `edge`（默认）：edge 主用，失败切本地。给连得上微软的部署。
- `local`：本地 VITS 主用，起不来回落 edge。
- `offline`：**只用本地，绝不出网**。给断网/离线部署——不试 edge，
  没有那 10 秒连接超时，第一句就出声。模型不在就启动即报错，不假装能说。

edge 是云接口，断网时默认要等 `connect_timeout`（10 秒）才失败，所以
`TTS_EDGE_CONNECT_TIMEOUT` 可调，兜底更快落地。

注意：私有 asyncio loop 一旦创建永不 close（Windows Proactor 下
close 会触发 "Event loop is closed" 警告，历史坑）。
"""
import asyncio
import edge_tts
import tempfile
import time
import os

from agent.speech import plain_text
from config import TTS_EDGE_CONNECT_TIMEOUT, TTS_VOICE


class TTS:
    # 网页链路按这个类型返回字节；本地后端会覆盖成 audio/wav（无 ffmpeg 时）
    mime = "audio/mpeg"

    def __init__(self, voice=TTS_VOICE, connect_timeout=TTS_EDGE_CONNECT_TIMEOUT):
        """初始化 Edge TTS。

        Args:
            voice: 微软语音角色，默认晓晓（女声）
                   其他可选: zh-CN-YunxiNeural(男声), zh-CN-XiaoyiNeural(女声)
            connect_timeout: 连不上微软时多久放弃（秒）。默认 10 是 edge-tts
                   的出厂值，断网时要干等 10 秒才轮到本地兜底；部署在弱网里
                   可调到 3–4 秒。
        """
        self.voice = voice
        try:
            timeout = int(connect_timeout)
        except (TypeError, ValueError):
            timeout = 0
        # 0 / 负数 / 怪值都退回出厂 10 秒：edge_tts 对非正数会直接报错
        self.connect_timeout = timeout if timeout > 0 else 10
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
        communicate = edge_tts.Communicate(
            text, self.voice, connect_timeout=self.connect_timeout)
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
        communicate = edge_tts.Communicate(
            plain_text(text), self.voice, connect_timeout=self.connect_timeout)
        await communicate.save(output_path)


# ---- 兜底包装（D151）----
# edge-tts 平时够好，但它是云接口：断网、微软接口抖动时整句就没声。
# 不给它加重试——重试还是同一条路，失败时该换源。
FALLBACK_RETRY_SECONDS = 60


class FallbackTTS:
    """先走主后端，失败时切到本地 VITS；接口和 `tts.TTS` 对齐。

    三条约束：
    - **兜底懒加载**：本地模型只在第一次真正需要时进内存，平时用 edge 不占。
    - **已经出声的这一轮不重来**：`iter_bytes` 吐出音频后再失败，只能让这一轮
      断掉；下一轮再走兜底。重头念一遍比断掉更难听。
    - **熔断 60 秒**：edge 刚失败过就别再等一次连接超时，这段时间直接走本地；
      过了窗口再试 edge。
    """

    def __init__(self, primary, backup_factory, retry_seconds=FALLBACK_RETRY_SECONDS):
        self.primary = primary
        self._backup_factory = backup_factory
        self._backup = None
        self._backup_failed = False
        self._retry_seconds = retry_seconds
        self._skip_primary_until = 0.0
        self._active = primary

    @property
    def mime(self):
        """最近一次真正出声的后端的格式（网页响应头要跟着兜底切换）。"""
        return getattr(self._active, "mime", "audio/mpeg")

    def _backup_client(self):
        if self._backup is not None:
            return self._backup
        if self._backup_failed or self._backup_factory is None:
            return None
        try:
            self._backup = self._backup_factory()
            return self._backup
        except Exception as exc:
            self._backup_failed = True
            print("⚠️ 本地 TTS 兜底也起不来：%s" % exc)
            return None

    def _use_backup(self):
        return time.monotonic() < self._skip_primary_until

    def _on_primary_failure(self, exc):
        if not self._use_backup():
            print("⚠️ 主 TTS 失败，%d 秒内改用本地：%s" % (self._retry_seconds, exc))
        self._skip_primary_until = time.monotonic() + self._retry_seconds

    async def iter_bytes(self, text):
        if self._use_backup():
            backup = self._backup_client()
            if backup is not None:
                async for chunk in backup.iter_bytes(text):
                    yield chunk
                self._active = backup
                return
        started = False
        try:
            async for chunk in self.primary.iter_bytes(text):
                started = True
                yield chunk
        except Exception as exc:
            self._on_primary_failure(exc)
            if started:
                raise
            backup = self._backup_client()
            if backup is None:
                raise
            async for chunk in backup.iter_bytes(text):
                yield chunk
            self._active = backup
            return
        self._active = self.primary

    async def synthesize_bytes(self, text):
        if self._use_backup():
            backup = self._backup_client()
            if backup is not None:
                data = await backup.synthesize_bytes(text)
                self._active = backup
                return data
        try:
            data = await self.primary.synthesize_bytes(text)
        except Exception as exc:
            self._on_primary_failure(exc)
            backup = self._backup_client()
            if backup is None:
                raise
            data = await backup.synthesize_bytes(text)
            self._active = backup
            return data
        self._active = self.primary
        return data

    def synthesize_to_file(self, text, output_path):
        """同步落文件（CLI 用）。"""
        data = self._run(self.synthesize_bytes(text))
        with open(output_path, "wb") as handle:
            handle.write(data)

    def speak(self, text):
        """合成并播放（CLI）。后缀按实际格式选，WAV 不会被当成 mp3 打开。"""
        if not text or not text.strip():
            return
        try:
            data = self._run(self.synthesize_bytes(text))
            if not data:
                return
            suffix = ".wav" if str(self.mime).endswith("wav") else ".mp3"
            fd, path = tempfile.mkstemp(suffix=suffix)
            os.close(fd)
            try:
                with open(path, "wb") as handle:
                    handle.write(data)
                from audio_io import play_audio_file
                play_audio_file(path)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        except Exception as exc:
            print("TTS 出错: %s" % exc)

    @staticmethod
    def _run(coro):
        """在没有事件循环的同步调用里跑协程（CLI）；有循环就借一个线程。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()


def _local_backup_factory():
    """模型明显不在就返回 None：宁可没有兜底，也别等真失败时才发现起不来。"""
    try:
        from adapters import local_tts
        from config import TTS_LOCAL_MODEL_DIR

        if not local_tts.find_model_file(TTS_LOCAL_MODEL_DIR):
            return None
        return local_tts.from_config
    except Exception:
        return None


def build_tts():
    """按配置建 TTS（D151 / D154）。

    三个档位：
    - `edge`（默认）：edge 主用 + 本地兜底。断了网会先等一次连接超时再切，
      这是「在线部署别丢音色」的折中。
    - `local`：本地主用，起不来回落 edge。
    - `offline`：**只用本地，绝不碰网络**。断网/离线部署用这个：
      不试 edge，没有那 10 秒超时，第一句就直接出声。
      模型不在时**启动即报错**——不能假装能说（和 `DEVICE_TOKEN` 同一个原则：
      答应的事做不到，比当场说做不到更糟）。

    本地不可用时：
    - local 主用 → 回落 edge 并打一行警告（服务照常起）；
    - edge 主用 → 不装兜底，日志里说明一句。
    """
    from config import TTS_BACKEND

    backend = str(TTS_BACKEND or "").strip().lower()

    if backend in ("local", "offline"):
        from adapters import local_tts

        try:
            client = local_tts.from_config()
            client.warmup()
        except Exception as exc:
            # offline 是「承诺离线可用」的档位：起不来就别起，别让用户
            # 以为装了本地声音、实际一句都说不出。
            if backend == "offline":
                raise RuntimeError(
                    "TTS_BACKEND=offline 但本地模型起不来：%s。"
                    "先跑 scripts/fetch_tts_model.py 下模型，"
                    "或把 TTS_BACKEND 改回 edge。" % exc
                )
            print("⚠️ 本地 TTS 不可用，回落 edge-tts：%s" % exc)
            return TTS()
        print("🔈 TTS：本地 VITS%s（%s）" % (
            "，纯离线" if backend == "offline" else "", client.model_dir))
        return client

    factory = _local_backup_factory()
    if factory is None:
        print("🔈 TTS：edge-tts（本地模型没下，不做兜底）")
        return TTS()
    print("🔈 TTS：edge-tts（断网时用本地 VITS 兜底，连接超时 %ds）"
          % TTS_EDGE_CONNECT_TIMEOUT)
    return FallbackTTS(TTS(), factory)
