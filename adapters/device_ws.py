"""设备语音协议（D96）：先接协议，语音能力分阶段补。

为什么先做协议层：设备固件是小智的（仓库 `infra/device-firmware/` 只加了两处补丁），
换服务端最便宜的路是**服务端兼容它**，而不是重写固件。协议形状的权威来源是
`scripts/xiaozhi_probe.py`（客户端，会把整轮对话的时间和事件打出来）和上游
`core/handle/*`；这里照抄形状，不抄实现。

阶段划分（每一步都能单独验证）：
  ① 握手 / 状态机 / OTA 应答（本文件）——用探针就能跑，不需要真机
  ② 识别：sherpa-onnx + silero VAD，替掉 `DEVICE_STUB_TEXT`
  ③ 出声：TTS → Opus 帧（服务端要装 libopus 或 ffmpeg），补 `_run_turn` 里标了
     「③」的位置
  ④ 设备能力：MCP 工具透传（拍照、退出会话）、声纹

现在 ②③ 都没有：`DEVICE_STUB_TEXT` 为空时只握手，收到一句话也只回一条空 stt——
**宁可安静，也不假装听懂了**。这一点别改，协议骨架能跑不等于语音链路能跑。
"""
import asyncio
import json
import logging
import re
import time
import uuid

HELLO_TIMEOUT_SECONDS = 15
# 下行音频参数：和小智上游一致（Edge TTS 原生 24k），设备按这个解
DOWNLINK_SAMPLE_RATE = 24000
FRAME_MS = 60
# 一句太长就拆：设备字幕一行放不下，首句也更晚
MAX_SENTENCE_CHARS = 60

_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")

logger = logging.getLogger("xiaoma.device")


def ota_payload(ws_url, token, device_version="", timezone_offset=480,
                now_ms=None):
    """OTA 应答。设备开机、断线重连都会来拿，形状照上游。

    `firmware.version` 回显设备自报的版本、`url` 留空：设备只在「服务端版本
    更新」时才去下载，回显就等于告诉它「不用升级」。乱填一个版本号会让它
    去请求一个不存在的固件地址（真机上表现为开机卡在检查更新）。
    """
    return {
        "server_time": {
            "timestamp": int(now_ms if now_ms is not None else time.time() * 1000),
            "timezone_offset": timezone_offset,
        },
        "firmware": {
            "version": str(device_version or "").strip() or "1.0.0",
            "url": "",
        },
        "websocket": {
            "url": ws_url,
            "token": token or "",
        },
    }


def split_sentences(text, max_chars=MAX_SENTENCE_CHARS):
    """把回复拆成可以一句一句念的片段（逐句下发，首句不用等整段合成完）。"""
    sentences = []
    for chunk in _SENTENCE_RE.findall(str(text or "")):
        chunk = chunk.strip()
        while len(chunk) > max_chars:
            sentences.append(chunk[:max_chars].strip())
            chunk = chunk[max_chars:].strip()
        if chunk:
            sentences.append(chunk)
    return sentences


class DeviceSession:
    """一条设备连接：握手、收上行音频、按事件下发 stt / llm / tts。

    `ask(text)` 是这一轮的处理函数（线上是 `Assistant.process_text`），
    传可调用对象而不是 Assistant 本身：测试里换个假实现就能验证协议。
    """

    def __init__(self, websocket, ask, client_id="device:unknown",
                 stub_text="", log=None):
        self.websocket = websocket
        self._ask = ask
        self.client_id = client_id
        self.stub_text = (stub_text or "").strip()
        self.session_id = ""
        self.device_id = ""
        self.audio_frames = 0
        self.audio_bytes = 0
        self.log = log or logger
        self._turn = None
        self._closed = False

    # ---------- 对外 ----------

    async def run(self):
        await self.websocket.accept()
        hello = await self._read_hello()
        if hello is None:
            await self._close()
            return
        self.session_id = uuid.uuid4().hex
        self.log.info(
            "设备连接 session=%s device=%s", self.session_id, self.device_id
        )
        await self._send({
            "type": "hello",
            "transport": "websocket",
            "session_id": self.session_id,
            "audio_params": {
                "format": "opus",
                "sample_rate": DOWNLINK_SAMPLE_RATE,
                "channels": 1,
                "frame_duration": FRAME_MS,
            },
        })
        await self._loop()
        self.log.info(
            "设备断开 session=%s 上行 %d 帧 / %d 字节",
            self.session_id, self.audio_frames, self.audio_bytes,
        )

    # ---------- 握手与循环 ----------

    async def _read_hello(self):
        try:
            message = await asyncio.wait_for(
                self.websocket.receive(), HELLO_TIMEOUT_SECONDS
            )
        except Exception:
            self.log.info("设备连上但没发 hello（%ds 超时）", HELLO_TIMEOUT_SECONDS)
            return None
        text = message.get("text") or ""
        try:
            payload = json.loads(text)
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get("type") != "hello":
            return None
        self.device_id = str(payload.get("device_id") or "")[:64]
        return payload

    async def _loop(self):
        while not self._closed:
            try:
                message = await self.websocket.receive()
            except Exception:
                break
            if message.get("type") == "websocket.disconnect":
                break
            chunk = message.get("bytes")
            if chunk is not None:
                # ② 之前只计数：Opus 解码 + VAD + 识别是下一步的事
                self.audio_frames += 1
                self.audio_bytes += len(chunk)
                continue
            text = message.get("text")
            if not text:
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if isinstance(payload, dict):
                await self._handle(payload)
        await self._cancel_turn()

    async def _handle(self, payload):
        kind = payload.get("type")
        if kind == "listen":
            state = payload.get("state")
            if state == "start":
                # 新一轮开始：上一轮还没说完就停掉（打断）
                await self._cancel_turn()
            elif state in ("stop", "detect"):
                # detect 是设备自己判「说完了」；服务端 VAD 接上之后要区分
                self._start_turn()
        elif kind == "abort":
            await self._cancel_turn()
            await self._send({
                "type": "tts", "state": "stop", "session_id": self.session_id,
            })
        elif kind in ("hello", "mcp", "iot", "server", "goodbye"):
            # ④ 阶段再做：设备工具（拍照/退出会话）走 MCP 透传
            self.log.debug("设备消息暂不处理：%s", kind)
        else:
            self.log.debug("不认识的消息类型：%s", kind)

    # ---------- 一轮对话 ----------

    def _start_turn(self):
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        self._turn = asyncio.create_task(self._run_turn())

    async def _cancel_turn(self):
        turn, self._turn = self._turn, None
        if turn is None or turn.done():
            return
        turn.cancel()
        try:
            await turn
        except (asyncio.CancelledError, Exception):
            pass

    async def _run_turn(self):
        text = self.stub_text
        if not text:
            # 识别还没接上：只回一条空 stt，不说任何话
            await self._send({
                "type": "stt", "text": "", "session_id": self.session_id,
            })
            return
        await self._send({
            "type": "stt", "text": text, "session_id": self.session_id,
        })
        try:
            result = await asyncio.to_thread(self._ask, text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("设备一轮对话失败：%s", exc)
            result = {"reply": "我这边出了点问题，再说一遍？"}
        reply = str((result or {}).get("reply") or "").strip()
        if (result or {}).get("type") == "device_call":
            # ④ 阶段：这里要按 MCP 协议把工具调用发给设备
            reply = reply or "这个得设备自己来做，我还没接上。"
        if not reply:
            return
        await self._send({
            "type": "llm", "emotion": "neutral", "text": reply,
            "session_id": self.session_id,
        })
        await self._send({
            "type": "tts", "state": "start", "session_id": self.session_id,
        })
        for sentence in split_sentences(reply):
            await self._send({
                "type": "tts", "state": "sentence_start", "text": sentence,
                "session_id": self.session_id,
            })
            # ③ 阶段：在这里把这句话合成成 24k Opus 帧逐包下发
        await self._send({
            "type": "tts", "state": "stop", "session_id": self.session_id,
        })

    # ---------- 底层 ----------

    async def _send(self, payload):
        if self._closed:
            return
        try:
            await self.websocket.send_text(
                json.dumps(payload, ensure_ascii=False)
            )
        except Exception:
            self._closed = True

    async def _close(self):
        self._closed = True
        try:
            await self.websocket.close(code=1002)
        except Exception:
            pass
