"""设备语音协议（D96）：先接协议，语音能力分阶段补。

为什么先做协议层：设备固件是小智的（仓库 `infra/device-firmware/` 只加了两处补丁），
换服务端最便宜的路是**服务端兼容它**，而不是重写固件。协议形状的权威来源是
`scripts/xiaozhi_probe.py`（客户端，会把整轮对话的时间和事件打出来）和上游
`core/handle/*`；这里照抄形状，不抄实现。

阶段划分（每一步都能单独验证）：
  ① 握手 / 状态机 / OTA 应答——用探针就能跑，不需要真机
  ② 识别：sherpa-onnx SenseVoice int8 + libopus 解码（`adapters/device_asr.py`、
     `adapters/opus_codec.py`）；`DEVICE_STUB_TEXT` 只在验协议时用
  ③ 出声：edge-tts → ffmpeg 转 Ogg/Opus 24k/60ms（`adapters/device_audio.py`）
  ④ 设备能力：唤醒词文本、结束会话（`handle_exit_intent`）、声纹认人、MCP 透传（拍照/音量）

没有模型/没有 libopus 时**不回话**：只回一条空 stt。宁可安静，也不假装听懂了。
出声失败只降级成字幕，不要让一轮对话因此断掉。
"""
import asyncio
import concurrent.futures
import json
import logging
import re
import threading
import time
import uuid

from agent.speech import plain_text

HELLO_TIMEOUT_SECONDS = 15
# 下行音频参数：和小智上游一致（Edge TTS 原生 24k），设备按这个解
DOWNLINK_SAMPLE_RATE = 24000
FRAME_MS = 60
# 一句太长就拆：设备字幕一行放不下，首句也更晚
MAX_SENTENCE_CHARS = 60
# 最多缓存 30 秒上行音频：麦克风卡住时别把内存吃光
MAX_AUDIO_FRAMES = 30 * 1000 // FRAME_MS
# 同时预合成几句话：一句 edge-tts 1–3 秒，最多只要「下一句」提前开跑。
# 别开大——2026-11-29 实测 4 路并发时偶发单句 12 秒的长尾，反而拖慢整轮；
# 深预合成对体感没有帮助（设备还在念上一句）。
AUDIO_PREFETCH = 2
# 单句合成上限：edge-tts 偶发挂住，超过这个时间就放弃这句的音频（字幕照发），
# 不能让一轮对话永远卡住。
AUDIO_TIMEOUT_SECONDS = 15
# 多久没声音就让设备回待机（和小智上游的 idle_after_voice_time 对齐）：
# 不回落的话设备会一直开着麦克风往上传，费电也占着上行。
IDLE_AFTER_VOICE_SECONDS = 15
# 回声判定的时间窗：刚念完这段时间里，识别结果与「念过的那句」高度重合时，
# 当成设备自己收回去的声音丢掉（2026-12-01 真机：唤醒应答被识别成用户提问）。
ECHO_WINDOW_SECONDS = 8.0
# 待机心跳：固件 `Protocol::IsTimeout()` 是「距上次收到服务端数据超过 120 秒」就判
# 通道超时——待机时我们一句话不说，于是隔 2 分钟再喊唤醒词，设备会先重连，而且在
# 这条重连路径上**丢掉唤醒词文本**（真机 2026-11-29 踩到：没有 `>> 小马`，我们也就没
# 回「在呢」）。定期发一条无害的 `session idle` 把那个时间戳刷新掉。
# 60 秒一次，留足余量；设备正在聆听时不发（见 `_heartbeat_loop` 的静默判断）。
HEARTBEAT_SECONDS = 60
HEARTBEAT_QUIET_SECONDS = 30
# realtime 模式下没有 VAD 时的兜底：攒够这么久就先识别这一轮（会切碎长句，
# 但比「用户说完了设备一直不说话」强）。正常情况都该带上 silero VAD。
REALTIME_FALLBACK_MS = 8000
# 最后一个 Opus 包发出去到 `tts stop` 之间留的余量：设备要缓冲、要起播，
# stop 早到一点就会把最后一句砍掉。0.35 秒够补这个差。
TTS_STOP_MARGIN_SECONDS = 0.35
# 下发音频时比播放快这么多。发太快设备的抖动缓冲会被撑爆（真机表现为「跳着说、
# 少字」），发太慢又会断音。0.45 秒够扛局域网抖动，喊停也能在 0.5 秒内停住。
PLAYBACK_LEAD_SECONDS = 0.45
# 打断（播报中喊「停」）：连续这么多毫秒的语音就送去识别一次。
# 原来 300ms + 1.5 秒冷却，真机上喊几声「停」都赶不上一次识别（2026-11-30），
# 缩短间隔、把窗口拉长，宁可多跑几次识别（RTF 0.03，一次几十毫秒）。
# 2026-12-01 真机又踩到一次：200ms 就送识别只拿到**半个音节**，「停」被识成「行」，
# 连喊三声（240ms / 240ms / 240ms）才停。单字大约 350–450ms，等说完整再送。
BARGE_IN_SPEECH_MS = 400
# 但也不能死等 400ms：「停」短、用户说完就没了，静音后 `speech_ms` 不再增长。
# 话已说完且超过这个时长（够一两个字）就送识别，别再攒。
BARGE_IN_MIN_SPEECH_MS = 240
# 识别没命中打断词之后的冷却：同一句话别反复送识别
BARGE_IN_COOLDOWN_SECONDS = 1.0
# 喊停之后安静这么久，上行的帧全丢掉：那几个字（和 tts stop 前后的回声）
# 不能再变成下一轮提问
BARGE_IN_IGNORE_SECONDS = 0.8
# 送去识别的音频长度：2.2 秒。窗口太短时用户那声「停」只占一小段，
# 前面全是我们自己的回声，识别出来常是「行」「钱」这类噪声。
BARGE_IN_FRAMES = 36
# 算打断的话。判据放在**识别文本**上而不是「VAD 觉得有人说话」——扬声器漏音
# 也会让 VAD 有反应，那种音频识别出来是「。」，不该把自己打断。
INTERRUPT_WORDS = (
    "停", "别说了", "别说", "不用了", "不要了", "闭嘴", "打住", "安静",
)
INTERRUPT_EXCEPTIONS = ("别停", "不要停", "不用停")
# 只剩一个字的「停」识别最不稳：整句合成时「停」都会被听成「平」，真机上一声
# 「停」听成「行」（2026-12-01）。这几个是实测的常见结果，配合「很短的一声」
# 才认，长句子里的「行」「听」不受影响。
SHORT_STOP_LOOKALIKES = "停平皮听亭顶行挺定"
# 一声「停」的语音时长上限：超过这个就不是「短促一声」，按普通内容处理
SHORT_STOP_MS = 700
# 真听到了但一个字都没识别出来：说一句，别让用户对着空气等
EMPTY_SPEECH_REPLY = "没听清，再说一遍？"
# 没认出声纹、又选了 brief 策略时回的那一句（D110）
UNKNOWN_SPEAKER_REPLY = "没听出是谁，先不聊了。"
# 声纹至少要这么久才算得准：不到 1 秒的「关灯」音素太少，认不出很正常，不能据此
# 把人挡掉（D88 的已知风险：短句准确率明显低）。按 60ms 一帧取整。
MIN_IDENTIFY_FRAMES = max(1, 1000 // FRAME_MS)
# 「记住我的声音」这类话不能被声纹门槛挡住：先有鸡还是先有蛋——新来的人还没登记，
# 认不出就被 ignore 掉，就永远登记不上（D110）。
ENROLL_HINTS = ("记住我的声音", "记下我的声音", "录入我的声音", "登记我的声音")
# 唤醒应答的防重复窗口：detect 时已经答过「在呢」，紧接着转成一轮的「小马」
# 别再答一遍（第二次应答会把用户下一句的开头盖掉）
WAKE_ACK_REPEAT_SECONDS = 5
# 唤醒应答延后（D158）。设备是**本地唤醒**的：喊「小马」那段音频不会上传，
# 唤醒那一刻服务端一帧都没有，所以立刻应答等于「谁来都应」。延后这么久，
# 期间 VAD 报出有人说话就不应答——那一轮由声纹决定答不答，电视/短视频
# 因此一句话也听不到。只喊一声「小马」就等的，照旧在延后之后应答。
WAKE_ACK_DELAY_SECONDS = 0.7
# 「已经有人开始说话了」的判据：VAD 累计语音时长到这么多就认为不是干等。
# 太短会被开门声/咳嗽骗过（那一轮反正还会再验一次声纹，代价只是少一句「在呢」）。
WAKE_GATE_SPEECH_MS = 200
# 多终端抢答（D100）：几台终端听到同一句唤醒词时只让第一台应答，其他同步闭嘴。
# 窗口只覆盖「同一句话」——2 秒后再报唤醒的是另一次搭话，不该被压下去。
WAKE_ARBITRATION_SECONDS = 2.0
# 被压下去的那台，这段时间内的第一轮直接丢掉（说完了也不答）。超过这个时间
# 还没开口，说明人不在它跟前，恢复正常——别让它从此变成聋子。
WAKE_MUTE_SECONDS = 8.0
# 提醒播完之后，下一轮对话把「刚提醒的是哪条任务」带上（和网页点通知的绑定一致，
# 网页那边是 10 分钟）。人一般听完就回一句「完成了」；过期就不猜了。
REMINDER_BIND_SECONDS = 10 * 60
# MCP 透传（D96 阶段④）：向设备要工具清单（initialize + tools/list）的等待时间。
# 设备只回一行 JSON，正常情况下 1 秒内就到。
MCP_TIMEOUT_SECONDS = 8
# 执行设备工具：拍照 = 抓取 + 编码 + 上传 + 视觉识别，网关忙时 7–10 秒，留足余量
DEVICE_TOOL_TIMEOUT_SECONDS = 45

_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")

# 全进程一份：哪台终端抢到了这次唤醒（D100）。
# 所有 DeviceSession 跑在同一个事件循环里，但读写仍加锁——测试和多 worker
# 部署时不会因为「读一半被改」出现两台同时应答。
_wake_claim_lock = threading.Lock()
_wake_claim = {"session": "", "at": 0.0}


def claim_wake(session_id, now=None):
    """这台终端该不该应答这次唤醒。True = 它抢到了（或没人抢）。

    判据只看「2 秒内有没有别的会话先报过唤醒」：设备报的是同一句话，谁先到
    谁答；后到的闭嘴。不做音量/距离判断——设备不上报这些，猜反而会答错房间。
    """
    now = now or time.monotonic()
    with _wake_claim_lock:
        if (_wake_claim["session"]
                and _wake_claim["session"] != session_id
                and now - _wake_claim["at"] < WAKE_ARBITRATION_SECONDS):
            return False
        _wake_claim["session"] = session_id
        _wake_claim["at"] = now
        return True


def reset_wake_claim():
    """测试用：清掉抢答状态。"""
    with _wake_claim_lock:
        _wake_claim["session"] = ""
        _wake_claim["at"] = 0.0
# 设备工具名带点（`self.camera.take_photo`），OpenAI 的 function name 只认
# `[a-zA-Z0-9_-]`；上游小智也是把点换成下划线再给模型的。
_TOOL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")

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


def normalize_tool_name(name):
    """`self.camera.take_photo` → `self_camera_take_photo`（给模型看的名字）。"""
    cleaned = _TOOL_NAME_RE.sub("_", str(name or "").strip())
    return cleaned[:64]


# 不交给模型的设备工具：改 Wi-Fi 会切断这条连接（配置信息还可能在语音里听错），
# 改「长按说话」会改掉用户的操作习惯——这两件得用户自己动手，不靠一句话。
HIDDEN_DEVICE_TOOLS = ("self.system.reconfigure_wifi", "self.set_press_to_talk")


def device_tools_to_openai(tools):
    """设备 `tools/list` → (OpenAI schema 列表, 归一化名 → 设备原名)。

    设备上报的就是 MCP 的形状（name / description / inputSchema），字段不用猜。
    """
    schemas = []
    raw_names = {}
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        raw = str(tool.get("name") or "").strip()
        if raw in HIDDEN_DEVICE_TOOLS:
            continue
        name = normalize_tool_name(raw)
        if not name or name in raw_names:
            continue
        parameters = tool.get("inputSchema")
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            parameters = {"type": "object", "properties": {}}
        raw_names[name] = raw
        schemas.append({
            "type": "function",
            "function": {
                "name": name,
                "description": str(tool.get("description") or "")[:1024],
                "parameters": parameters,
            },
        })
    return schemas, raw_names


def tool_result_text(result):
    """设备工具返回 → 给模型看的一段文字。

    拍照回来的是我们自己视觉模型写的一句口语（字符串），直接用；结构化结果
    原样转 JSON 交给模型（比如 `self.get_device_status` 的设备状态），
    不要在这里替模型挑字段。
    """
    if isinstance(result, str):
        return result.strip()
    if result is None:
        return ""
    if isinstance(result, bool):
        return "成功" if result else "失败"
    if isinstance(result, (int, float)):
        return str(result)
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            texts = [str(part.get("text") or "") for part in content
                     if isinstance(part, dict)]
            joined = "".join(text for text in texts if text).strip()
            if joined:
                return joined
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(result)


def _is_interrupt(text):
    """这句话是在叫停吗（播报中才用）。空文本/纯标点一律不算。"""
    spoken = "".join(
        char for char in str(text or "")
        if char.isalnum() or "\u4e00" <= char <= "\u9fff"
    )
    if not spoken:
        return False
    if any(word in spoken for word in INTERRUPT_EXCEPTIONS):
        return False
    return any(word in spoken for word in INTERRUPT_WORDS)


def _is_short_stop(text, speech_ms):
    """很短的一声，识别成一个字时，是不是在喊停。

    单字最容易被听错（「停」→「平」「行」），而播报中冒出一个孤零零的字，
    除了「停」没有别的合理意思。长句子不适用——那里面的「行」「听」是正常内容。
    """
    core = "".join(
        char for char in str(text or "")
        if "\u4e00" <= char <= "\u9fff"
    )
    return (len(core) == 1 and core in SHORT_STOP_LOOKALIKES
            and 0 < int(speech_ms or 0) <= SHORT_STOP_MS)


def _normalize_speech(text):
    """去掉标点和空格，只留字：比对「是不是自己念过的那句」用。"""
    return "".join(
        char for char in str(text or "")
        if char.strip() and char not in "，。！？、,.!?~～ "
    )


def _has_content(text):
    """有没有能当话听的字：中文或字母数字（标点、空白不算）。"""
    for char in str(text or ""):
        if char.isalnum() or "\u4e00" <= char <= "\u9fff":
            return True
    return False


def split_sentences(text, max_chars=MAX_SENTENCE_CHARS):
    """按句切；长句优先在逗号处断开，纯标点片段直接丢掉。

    以前是硬切 60 字，切出来会剩一个 `"` 这种碎片：念不出来、还占一条字幕
    （真机上就是「跳着说」的一部分原因）。
    """
    sentences = []
    for chunk in _SENTENCE_RE.findall(str(text or "")):
        chunk = chunk.strip()
        while len(chunk) > max_chars:
            cut = max(chunk.rfind(mark, 0, max_chars)
                      for mark in "，,、：:；; 　")
            if cut <= 0:
                cut = max_chars
            else:
                cut += 1
            piece = chunk[:cut].strip()
            if _has_content(piece):
                sentences.append(piece)
            chunk = chunk[cut:].strip()
        if chunk and _has_content(chunk):
            sentences.append(chunk)
    return sentences


def take_sentences(buffer, max_chars=MAX_SENTENCE_CHARS):
    """从流式缓冲里取「已经说得完」的句子，返回 (句子列表, 剩下的半句)。

    完整 = 到句末标点/换行；或者已经长到一句的上限（模型一口气说 60 字没有
    标点，不能一直攒着不播）。剩下的半句留在缓冲里，等后面的字。
    """
    text = str(buffer or "")
    cut = max(text.rfind(mark) for mark in "。！？!?；;\n")
    if cut < 0:
        if len(text) < max_chars:
            return [], text
        cut = max_chars - 1
    return split_sentences(text[:cut + 1]), text[cut + 1:]


class ReplyStream:
    """模型边生成、这边边播：把增量文字攒成整句送进播报队列。

    `feed` 由 agent loop 在 worker 线程里调用，只碰字符串；句子经
    `call_soon_threadsafe` 投回事件循环，由 `_speak_stream` 顺序播放。
    只用于「这一轮确定没有写入」的最终回答（见 `stream_from_round`）。
    """

    def __init__(self, loop):
        self._loop = loop
        self.queue = asyncio.Queue()
        self.text = ""
        self._buffer = ""
        self._closed = False
        self._lock = threading.Lock()

    def feed(self, delta):
        text = str(delta or "")
        if not text:
            return
        with self._lock:
            if self._closed:
                return
            self._buffer += text
            self.text += text
            sentences, self._buffer = take_sentences(self._buffer)
        for sentence in sentences:
            self._loop.call_soon_threadsafe(self.queue.put_nowait, sentence)

    def finish(self, remainder=""):
        """一轮结束：补上最终回复里没流到的部分，然后关队列（事件循环里调）。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._buffer += str(remainder or "")
            self.text += str(remainder or "")
            sentences, self._buffer = take_sentences(self._buffer)
            if self._buffer.strip() and _has_content(self._buffer):
                sentences.append(self._buffer.strip())
            self._buffer = ""
        for sentence in sentences:
            self.queue.put_nowait(sentence)
        self.queue.put_nowait(None)

    def pending(self, final_text):
        """最终回复里还没播的部分。

        正常情况流式文字是最终回复的前缀（没有写入时 verify 只可能因为长数字
        改整句，而那种句子前面已经被闸门拦下了）；对不上就整段补播，宁可重复
        一句，也别缺内容。
        """
        text = str(final_text or "")
        if text.startswith(self.text):
            return text[len(self.text):]
        return text


class _AudioStream:
    """一句话的音频：合成在后台跑，包一出来就进队列，`next_packet` 边到边取。

    为什么不用「等整句合成完再返回列表」：edge-tts 整句合成 + ffmpeg 转码要 1 秒
    以上，等完才开始发，首包就晚了一秒多。这里首包一到就能下发，队列只缓存已经
    转好的几包（几十 KB），不吃内存。
    """

    def __init__(self, source, slots=None, log=None):
        self._queue = asyncio.Queue()
        self._log = log
        self._task = asyncio.ensure_future(self._fill(source, slots))

    async def _fill(self, source, slots):
        try:
            async for packet in _iter_source(source, slots):
                if packet:
                    self._queue.put_nowait(packet)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # 只放字幕，别把整轮对话搞崩：后面的包不来，这一句就提前结束
            if self._log is not None:
                self._log.warning("出声失败（这句只发字幕）：%s", exc)
        finally:
            self._queue.put_nowait(None)

    async def next_packet(self, timeout=None):
        """下一个包；流结束返回 None。超时抛 asyncio.TimeoutError。"""
        if timeout is None:
            return await self._queue.get()
        return await asyncio.wait_for(self._queue.get(), timeout)

    def cancel(self):
        if not self._task.done():
            self._task.cancel()


async def _iter_source(source, slots):
    """在并发额度内迭代一句话的 Opus 包（没额度就直接跑）。"""
    if source is None:
        return
    if slots is None:
        async for packet in source:
            yield packet
        return
    async with slots:
        async for packet in source:
            yield packet


class DeviceSession:
    """一条设备连接：握手、收上行音频、按事件下发 stt / llm / tts。

    `ask(text)` 是这一轮的处理函数（线上是 `Assistant.process_text`），
    传可调用对象而不是 Assistant 本身：测试里换个假实现就能验证协议。
    """

    def __init__(self, websocket, ask, client_id="device:unknown",
                 stub_text="", transcribe=None, speak_audio=None,
                 wake_words=(), wake_ack="", endpointer=None, barge_in=None,
                 identify=None, enroll=None, vision=None, stream_reply=True,
                 room="", log=None, unknown_voice="answer",
                 speaker_enrolled=None, wake_ack_delay=WAKE_ACK_DELAY_SECONDS,
                 identify_seconds=None):
        self.websocket = websocket
        self._ask = ask
        self.client_id = client_id
        self.stub_text = (stub_text or "").strip()
        # transcribe(frames) → 文本；None 表示这台机器还听不到（没模型/libopus）
        self._transcribe = transcribe
        # speak_audio(text) → async iterator[bytes]（Opus 包）；None = 只发字幕
        self._speak_audio = speak_audio
        # 唤醒词（阶段④）：设备唤醒后先把这个词发上来，当成命令去答就错了
        self.wake_words = [word.strip() for word in (wake_words or ()) if word.strip()]
        self.wake_ack = (wake_ack or "").strip()
        # 唤醒应答延后多久（D158）；0 = 一唤醒就说，退回旧行为
        self.wake_ack_delay = max(0.0, float(wake_ack_delay or 0.0))
        # 声纹判定要多少音频（秒）：短于这个时长就认不出，按「认不出」处理。
        # None = 起一轮时仍用模块常量 MIN_IDENTIFY_FRAMES（1 秒）。
        if identify_seconds is None:
            self.identify_frames = MIN_IDENTIFY_FRAMES
        else:
            self.identify_frames = max(
                1, int(round(max(0.1, float(identify_seconds)) * 1000)) // FRAME_MS
            )
        # 「说完了」判断（realtime 模式）：None = 没有 VAD，退回按固定时长切
        self._endpointer = endpointer
        # 播报中判「喊停」的第二个 VAD（和上面那个分开，免得状态互相污染）
        self._barge_in = barge_in
        # 喊停之后的一小段时间里丢掉上行：那几个字（「停」）的尾音和 tts stop 前后的
        # 回声都不能变成下一轮提问（2026-12-01 真机：刚停下来又问了一句「停」）
        self._ignore_audio_until = 0.0
        # 声纹（④）：identify(frames) → {"speaker_id", "name"} / None；
        # enroll(name, frames) → 登记结果。都可能是 None（没模型/没接）。
        self._identify = identify
        self._enroll = enroll
        # 没认出声纹怎么处理（D110）：answer 照常答 / ignore 静默回待机 /
        # brief 回一句就停。`speaker_enrolled()` 用来判断「库里有没有人」——
        # 一个人都没有时认不出是必然的，别把全家挡在外面。
        self.unknown_voice = str(unknown_voice or "answer").strip().lower()
        self._speaker_enrolled = speaker_enrolled
        # 设备工具（MCP 透传，④）：vision={"url","token"} 让设备拍完照把图 POST 回来。
        # 没有它也能跑，只是拍照会失败（设备自己会报错，模型如实说）。
        self._vision = dict(vision or {})
        # 设备报上来的工具：OpenAI schema + 归一化名→设备原名（点换成下划线）
        self._device_tools = []
        self._device_raw_names = {}
        self._mcp_pending = {}
        self._mcp_id = 0
        self._mcp_task = None
        self._event_loop = None
        # 刚播报过的提醒：下一轮带上 task_id / item_id，「完成了」「扔了」才落对地方
        self._reminder_ref = None
        # 流式播报（B 方案）：只对「确定没有写入」的最终回答边生成边播；
        # 播放管线出问题时设 DEVICE_STREAM_REPLY=0 就退回整段播报。
        self.stream_reply = bool(stream_reply)
        self._barge_frames = []
        self._barge_frames_limit = BARGE_IN_FRAMES
        self._barge_task = None
        self._barge_cooldown_until = 0.0
        self._realtime = False
        self._fallback_ms = 0
        # 本轮上行帧数：真机「唤醒之后一句话都不答」时，靠它分清是设备没送音频，
        # 还是送了但 VAD/识别没成（2026-12-01 真机排查用，一行日志，很便宜）
        self._rx_frames = 0
        self._ack_task = None
        # 唤醒应答的「延后闸门」（D158）：唤醒后先等一小会儿，看有没有人接着说话
        self._gate_task = None
        # 上次唤醒应答的时刻（detect 时）；防止同一句「小马」再触发一次应答
        self._acked_at = 0.0
        # 抢答输了：到这个时刻之前的这一轮直接丢掉（D100）
        self._skip_turn_until = 0.0
        # 这一轮的计时（首包日志用）：开始、识别完成
        self._turn_t0 = 0.0
        self._turn_asr_done = 0.0
        # 刚念过的文本 / 念完的时刻：用来认出「自己的声音被收回来」（_is_echo）
        self._spoken_text = ""
        self._spoken_at = 0.0
        # 我们在出声（提醒播报）：这时设备上行的都是扬声器回声，不能收
        self._speaking = False
        # `_speak` 的嵌套层数（应答 + 一轮不会嵌套，但提醒里可能）
        self._playback = 0
        # 被打断：`_speak` 每发一包都看它
        self._interrupt = False
        # 预合成并发闸门在 run() 里建：Python 3.9 的 Semaphore 构造时要拿事件循环
        self._audio_slots = None
        self.session_id = ""
        self.device_id = ""
        # 这台终端在哪间屋（多终端，D100）：由服务端按位置表填，提醒分流用
        self.room = str(room or "").strip()
        # 固件的 hello 里没有 device_id，身份在 Device-Id 头里（server 把它拼成
        # "device:<id>" 传进来）；不从这儿取，日志里永远是 "device=?"。
        if self.client_id.startswith("device:"):
            tag = self.client_id.split(":", 1)[1]
            if tag and tag != "unknown":
                self.device_id = tag
        self.audio_frames = 0
        self.audio_bytes = 0
        self._frames = []
        self._dropped_frames = 0
        self.log = log or logger
        self._turn = None
        self._idle_task = None
        self._heartbeat_task = None
        # 后台预热任务（唤醒应答的音频）：连接时起，断开时取消
        self._warm_tasks = []
        # 最近一次收到设备消息的时刻（心跳用它判断链路是不是闲着）
        self._last_rx = 0.0
        self._closed = False

    # ---------- 对外 ----------

    async def run(self):
        await self.websocket.accept()
        self._event_loop = asyncio.get_running_loop()
        self._audio_slots = asyncio.Semaphore(AUDIO_PREFETCH)
        hello, pending = await self._read_hello()
        if hello is None:
            await self._close()
            return
        self.session_id = uuid.uuid4().hex
        self._last_rx = time.monotonic()
        # 用 print 不用 logger：项目里 `logging` 没配 handler，INFO 在容器日志里
        # 看不到（只剩 WARNING 以上）。设备连接/断开是运维要盯的信号，别让它消失。
        print("🔌 设备连接 session=%s device=%s"
              % (self.session_id, self.device_id or "?"), flush=True)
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
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        # 唤醒应答先合成好（D117）：它是固定的一句（「在呢，你说。」），每次喊唤醒词
        # 都要现合成一遍，实测首包 1.0–1.3 秒。连接时预热一次，之后从缓存直接发。
        if self.wake_ack and self._speak_audio is not None:
            self._warm_tasks.append(asyncio.ensure_future(self._warm_ack()))
        # 设备报了自己会 MCP（features.mcp）：要工具清单，拍照/音量这些就由它在本地做。
        # 不阻塞握手——清单没拿到之前只是没有设备工具，对话照常。
        if (hello.get("features") or {}).get("mcp"):
            self._mcp_task = asyncio.create_task(self._mcp_setup())
        # 握手期间排队的消息（重连时可能先到）现在按原序补处理
        for kind, item in pending:
            if kind == "bytes":
                self._remember_audio(item)
                self._touch()
            else:
                await self._handle(item)
        await self._loop()
        if self._mcp_task is not None:
            self._mcp_task.cancel()
        for future in list(self._mcp_pending.values()):
            if not future.done():
                future.cancel()
        self._mcp_pending.clear()
        print("🔌 设备断开 session=%s 上行 %d 帧 / %d 字节"
              % (self.session_id, self.audio_frames, self.audio_bytes), flush=True)

    # ---------- 握手与循环 ----------

    async def _read_hello(self):
        """等 hello。期间已收到的音频/控制消息先存着，握手完再按原序处理。

        真机重连时可能先把它攒着的唤醒词音频、`listen` 事件发上来（2026-11-29 见过
        连上又断）。上来就要求「第一条必须是 hello」会把整段唤醒丢掉，所以这里
        只等 hello，其余消息排队，不当成错误。
        """
        pending = []
        deadline = time.monotonic() + HELLO_TIMEOUT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print("⚠️ 设备连上但 %d 秒没发 hello" % HELLO_TIMEOUT_SECONDS,
                      flush=True)
                return None, pending
            try:
                message = await asyncio.wait_for(
                    self.websocket.receive(), remaining
                )
            except asyncio.TimeoutError:
                print("⚠️ 设备连上但 %d 秒没发 hello" % HELLO_TIMEOUT_SECONDS,
                      flush=True)
                return None, pending
            except Exception:
                return None, pending
            if message.get("type") == "websocket.disconnect":
                return None, pending
            chunk = message.get("bytes")
            if chunk is not None:
                # 音频也排队：单把音频立刻塞进 _frames 会打乱「start 清空 →
                # 音频 → stop 成一轮」的顺序，握手后反而丢了这一段。
                pending.append(("bytes", chunk))
                continue
            text = message.get("text") or ""
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("type") == "hello":
                self.device_id = str(payload.get("device_id") or self.device_id)[:64]
                return payload, pending
            pending.append(("json", payload))

    def _remember_audio(self, chunk):
        self._last_rx = time.monotonic()
        self.audio_frames += 1
        self.audio_bytes += len(chunk)
        if len(self._frames) < MAX_AUDIO_FRAMES:
            self._frames.append(chunk)
        else:
            self._dropped_frames += 1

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
                self._on_audio_frame(chunk)
                continue
            text = message.get("text")
            if not text:
                continue
            self._last_rx = time.monotonic()
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if isinstance(payload, dict):
                await self._handle(payload)
        await self._cancel_turn()
        self._cancel_wake_gate()
        if self._ack_task is not None:
            self._ack_task.cancel()
        if self._barge_task is not None:
            self._barge_task.cancel()
        if self._idle_task is not None:
            self._idle_task.cancel()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()

    def _on_audio_frame(self, chunk):
        """收到一帧上行音频。

        auto/manual 模式：设备自己会发 stop，这里只攒帧。
        realtime 模式：设备一直上行，靠 VAD 判「说完了」，且**不能**每帧都重置
        待机计时——那样麦克风会永远开着。只有真有人说话才重置。
        """
        # 我们正在出声：realtime 下设备照样上行，但那些是我们自己播出来的声音
        # （AEC 之后的残余）。仍攒着——唤醒应答之后用户可能紧接着就说下一句；
        # 一轮结束时 `_after_turn` 会清掉，不会变成下一轮。同时拿它们判「喊停」。
        self._rx_frames += 1
        if self._rx_frames == 1:
            print("⬆️ 上行音频开始（首帧）", flush=True)
        if time.monotonic() < self._ignore_audio_until:
            # 刚被喊停：这一小段是「停」的尾音和 tts stop 前后的回声，不算新问题
            self._last_rx = time.monotonic()
            return
        if self._playing:
            self._remember_audio(chunk)
            self._feed_barge_in(chunk)
            # 唤醒应答还在念，用户就接着说下一句了（「小马，今天天气怎么样」）：
            # 这一段也要照常判「说完了」，否则那句话就白说了。
            if self._ack_playing and self._realtime and self._endpointer is not None:
                try:
                    if self._endpointer.feed(chunk):
                        self._start_turn()
                except Exception as exc:
                    self.log.warning("应答期间的 VAD 出错：%s", exc)
                    self._endpointer = None
            return
        self._remember_audio(chunk)
        if self._endpointer is None:
            if not self._realtime:
                # 没有 VAD 的 auto 模式：只能每帧续命，宁可麦克风开着，也别把话切掉
                self._touch()
            else:
                # 没有 VAD 时的兜底：攒够一段就先识别，总比一直不说话强
                self._fallback_ms += FRAME_MS
                if self._fallback_ms >= REALTIME_FALLBACK_MS:
                    self._start_turn()
            return
        # VAD 两种模式都跑。auto 模式（AEC 关掉时固件报的）原以为设备会自己发 stop，
        # 真机上它**从来不发**（2026-12-01：连续两次唤醒后只上行、不识别，15 秒后
        # 回待机）。所以「说完了」一律由服务端判，设备真发 stop 时也照收（不冲突）。
        try:
            done = self._endpointer.feed(chunk)
        except Exception as exc:
            self.log.warning("VAD 出错，这一轮按兜底时长切：%s", exc)
            self._endpointer = None
            return
        if done:
            self._start_turn()
        elif self._endpointer.speaking:
            # 只在「这一帧真的在说话」时续待机：heard_speech 是闩，用它等于每帧都续，
            # 设备就永远不回待机（2026-12-01 真机）
            self._touch()

    @property
    def _ack_playing(self):
        return self._ack_task is not None and not self._ack_task.done()

    @property
    def _playing(self):
        """这一轮还在进行（想事、合成、出声都算）：设备这时上行的不是新问题。"""
        return (
            self._playback > 0
            or self._speaking
            or (self._turn is not None and not self._turn.done())
        )

    def _feed_barge_in(self, chunk):
        """播报中听到人说话：只有真识别出「停」这类话才打断。

        判据放在**识别结果**上，而不是「VAD 觉得有人在说话」：扬声器漏一点音，
        VAD 也会说有语音，但那段音频识别出来是「。」。用 VAD 直接打断，等于
        让设备被自己的声音打断。
        """
        if self._barge_in is None or self._transcribe is None:
            return
        self._barge_frames.append(chunk)
        if len(self._barge_frames) > self._barge_frames_limit:
            self._barge_frames.pop(0)
        if time.monotonic() < self._barge_cooldown_until:
            return
        if self._barge_task is not None and not self._barge_task.done():
            return
        try:
            self._barge_in.feed(chunk)
        except Exception as exc:
            self.log.warning("打断判断不可用：%s", exc)
            self._barge_in = None
            return
        if self._barge_in.speech_ms < BARGE_IN_MIN_SPEECH_MS:
            return
        # 还在说：等这一声说完整（400ms）。已经安静下来（speaking=False）就别等了，
        # 否则短促的「停」永远到不了 400ms，用户喊破嗓子也不打断。
        if (self._barge_in.speech_ms < BARGE_IN_SPEECH_MS
                and self._barge_in.speaking):
            return
        self._barge_task = asyncio.ensure_future(self._run_barge_in())

    async def _run_barge_in(self):
        frames = list(self._barge_frames)
        speech_ms = 0
        if self._barge_in is not None:
            speech_ms = self._barge_in.speech_ms
            self._barge_in.reset()
        try:
            text = await asyncio.to_thread(self._transcribe, frames)
        except asyncio.CancelledError:
            raise
        except Exception:
            text = ""
        text = str(text or "").strip()
        # 把检测到的语音时长也打出来：没触发打断时，分得清是「没听见人说话」
        # 还是「听见了但没识别成『停』」
        print("✋ 播报中听到：%s（%dms）" % (
            text or "（没听清）", speech_ms,
        ), flush=True)
        if not (_is_interrupt(text) or _is_short_stop(text, speech_ms)):
            # 不是喊停：冷却一会儿再听，别把同一句话反复送识别
            self._barge_cooldown_until = time.monotonic() + BARGE_IN_COOLDOWN_SECONDS
            return
        await self._stop_playback()

    async def _stop_playback(self):
        """立刻停住播报（喊停/打断）。设备收到 tts stop 就切聆听、丢掉缓冲。"""
        self._interrupt = True
        self._barge_frames = []
        if self._barge_in is not None:
            self._barge_in.reset()
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        # 喊停那几个字不能再当成新问题：清帧、重置收尾判断，再静默一小段把
        # 「停」的尾音和 tts stop 前后的回声丢掉（真机：刚停下又问一句「停。」）。
        self._frames = []
        self._dropped_frames = 0
        self._fallback_ms = 0
        if self._endpointer is not None:
            self._endpointer.reset()
        self._ignore_audio_until = time.monotonic() + BARGE_IN_IGNORE_SECONDS
        print("✋ 打断播报", flush=True)
        await self._send({
            "type": "tts", "state": "stop", "session_id": self.session_id,
        })

    async def speak_reminder(self, text, task_id=None, task_title="",
                             item_id=None, item_name=""):
        """服务端主动播报一条提醒：打断这一轮，念完回待机（连接不关）。

        提醒和「用户问一句」走同一条下行；区别只在于没有 stt、也没进模型。
        念完后清掉音频和收尾状态——播报期间设备上行的都是我们自己的回声。

        `task_id` / `item_id` 是这条提醒对应的那一条：记下来，下一轮把它当
        「刚提醒的那条」交给模型。没有它，用户听完说「完成了」「扔了」时，
        模型只能先 task_list / item_list 或猜一条。
        """
        if self._closed:
            # 半开连接：让调用方把它当成「没送出去」，网页/推送还能接住
            raise RuntimeError("设备连接已断开")
        await self._cancel_turn()
        if self._ack_task is not None:
            self._ack_task.cancel()
        self._speaking = True
        try:
            self._frames = []
            self._dropped_frames = 0
            if self._endpointer is not None:
                self._endpointer.reset()
            # `_speak` 返回时音频已经放完了（它自己等到快放完才发 tts stop）
            await self._speak(text)
            # 念完**不立刻回待机**：留一个话口，「办完了」「扔了」就接在后面。
            # 2026-11-30 真机：刚播完就发 idle，用户还没来得及回，麦克风已经关了，
            # 只能再喊一次「小马」。15 秒没人说话由 `_touch` 的待机计时收尾，
            # 耗电和以前一样（设备本来就按 15 秒静音回待机）。
        finally:
            self._speaking = False
            self._frames = []
            if self._endpointer is not None:
                self._endpointer.reset()
            self._touch()
        self._bind_reminder(task_id, task_title, item_id, item_name)

    def _bind_reminder(self, task_id=None, task_title="", item_id=None,
                      item_name=""):
        """记下刚播报的是哪一条；没有 id 就清掉旧的，别让上一条继续占着。"""
        kind, ref_id, label = "", 0, ""
        for candidate_kind, raw_id, raw_label in (
            ("task", task_id, task_title),
            ("item", item_id, item_name),
        ):
            try:
                tid = int(raw_id or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid > 0:
                kind, ref_id, label = candidate_kind, tid, str(raw_label or "").strip()
                break
        if not kind:
            self._reminder_ref = None
            return
        self._reminder_ref = {
            "kind": kind,
            "id": ref_id,
            "label": label[:80],
            "at": time.monotonic(),
        }

    def _reminder_ids(self):
        """这一轮该带上的 (task_id, item_id)：过期就丢掉，不猜。"""
        refn = self._reminder_ref
        if not refn:
            return 0, 0
        if time.monotonic() - refn["at"] > REMINDER_BIND_SECONDS:
            self._reminder_ref = None
            return 0, 0
        if refn["kind"] == "task":
            return refn["id"], 0
        if refn["kind"] == "item":
            return 0, refn["id"]
        return 0, 0

    async def _go_standby(self):
        """让设备回待机（麦克风关、连接留）。

        设备是收到 `tts stop` 才从「说话中」切「聆听中」的，而 `session idle` 只在
        聆听态才认。所以等它切过去再发，别在它还在说话时白发一条。
        """
        if self._closed:
            return
        await asyncio.sleep(0.5)
        if self._closed:
            return
        await self._send({
            "type": "session", "state": "idle", "session_id": self.session_id,
        })

    def _start_wake_ack(self, heard):
        """唤醒应答。不能建成「一轮」：设备紧接着发 listen start，会被取消掉。

        D158 起**不再立刻出声**：设备本地唤醒时我们还没有任何音频，谁来都属于
        「不知道是谁」。先挂一个延后闸门，见 `_wake_gate`。
        """
        if not self.wake_ack:
            return
        if heard and not self._is_wake_word(heard):
            return
        if self._ack_task is not None and not self._ack_task.done():
            return
        if self.wake_ack_delay <= 0:
            # 显式关掉延后（DEVICE_WAKE_ACK_DELAY=0）：保留旧的一唤醒就应答
            self._acked_at = time.monotonic()
            self._ack_task = asyncio.ensure_future(self._speak(self.wake_ack))
            return
        if self._gate_task is not None and not self._gate_task.done():
            return
        self._gate_task = asyncio.ensure_future(self._wake_gate())

    async def _wake_gate(self):
        """等一小会儿再应答：这段窗口里有人说话就闭嘴（D158）。

        为什么要这个窗口：唤醒词是设备在本地认的，Mic 在此之前不开，所以喊「小马」
        那段音频我们根本拿不到——**不存在「唤醒前验声纹」的可能**。能做的是等
        用户真正开口，用那句话验声纹；验不过就一句不吭。代价是只喊一声「小马」
        就等的人，要等 `wake_ack_delay` 才听到「在呢」。
        """
        deadline = time.monotonic() + self.wake_ack_delay
        while time.monotonic() < deadline:
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                return
            if self._closed:
                return
            if self._speech_started():
                # 已经开口了：这一轮交给 `_run_turn`，验完声纹要么直接答、要么静默
                print("🤐 唤醒后已经在说话，先不应答（等声纹判）", flush=True)
                return
        if self._closed or self._playing:
            return
        self._acked_at = time.monotonic()
        self._ack_task = asyncio.ensure_future(self._speak(self.wake_ack))

    def _cancel_wake_gate(self):
        """这一轮已经开始了：延后的应答不该再插进来（D158）。"""
        task = self._gate_task
        self._gate_task = None
        if task is not None and not task.done():
            task.cancel()

    def _speech_started(self):
        """这一段里 VAD 有没有报出「真的在说话」。"""
        endpointer = self._endpointer
        if endpointer is None:
            return False
        try:
            return endpointer.speech_ms >= WAKE_GATE_SPEECH_MS
        except Exception:
            return False

    async def _heartbeat_loop(self):
        """待机时定期发 `session idle`，把设备的「通道超时」计时刷掉。

        固件按「距上次收到服务端数据 > 120 秒」判超时，而待机时我们本就一句话不说。
        设备在空闲态收到 `session idle` 不会改变状态（只在聆听态才回待机），
        所以这条既是心跳又无害；链路刚有动静（30 秒内）就不发，别打断正在聆听的人。
        """
        while not self._closed:
            try:
                await asyncio.sleep(HEARTBEAT_SECONDS)
            except asyncio.CancelledError:
                return
            if self._closed:
                return
            if time.monotonic() - self._last_rx < HEARTBEAT_QUIET_SECONDS:
                continue
            try:
                await self._send({
                    "type": "session", "state": "idle",
                    "session_id": self.session_id,
                })
            except Exception:
                return

    async def _handle(self, payload):
        kind = payload.get("type")
        if kind == "listen":
            state = payload.get("state")
            # 设备侧事件很少，打一行便于对照真机日志（日志是唯一的观测通道）
            heard = str(payload.get("text") or "").strip()
            mode = str(payload.get("mode") or "").strip()
            print("🎧 设备 listen=%s%s%s" % (
                state,
                (" mode=%s" % mode) if mode else "",
                (" 文本=%s" % heard) if heard else "",
            ), flush=True)
            if state == "start":
                # 新一轮开始：上一轮还没说完就停掉（打断），音频重新攒
                await self._cancel_turn()
                self._frames = []
                self._dropped_frames = 0
                self._fallback_ms = 0
                self._rx_frames = 0
                # AEC 开着时固件用 realtime：它一直上行、从不发 stop，
                # 「说完了」得由我们判断（见 adapters/device_vad.py）
                self._realtime = mode == "realtime"
                if self._endpointer is not None:
                    self._endpointer.reset()
                self._touch()
            elif state == "detect":
                # 唤醒词：设备在说「我醒了」，紧接着会发 start 开始收话。
                # 这里不能起一轮（马上会被 start 取消），只回应答。
                if claim_wake(self.device_id or self.session_id):
                    self._start_wake_ack(heard)
                else:
                    # 同一句话另一台先答了：不应答、不乱看，把这一轮让出去（D100）
                    self._skip_turn_until = time.monotonic() + WAKE_MUTE_SECONDS
                    print("🤫 唤醒抢答：另一台先应答，这台（%s）先闭嘴" % (
                        self.session_id[:8],), flush=True)
            elif state == "stop":
                # auto / manual 模式下设备自己也会发 stop（按 BOOT、或它自己的 VAD 判完）。
                # 服务端 VAD 往往已经起了同一轮——这时再起一次会把正在说的回复取消掉，
                # 或者空跑一句「没听清」。还起过轮就照常跑（唤醒词那条路就是这么来的）。
                if self._turn is not None and not self._turn.done():
                    return
                self._start_turn()
        elif kind == "abort":
            await self._cancel_turn()
            if self._ack_task is not None:
                self._ack_task.cancel()
            await self._send({
                "type": "tts", "state": "stop", "session_id": self.session_id,
            })
        elif kind == "mcp":
            # 设备对我们 MCP 请求的应答（tools/call 是异步回来的）
            self._on_mcp(payload.get("payload") or {})
        elif kind in ("hello", "iot", "server", "goodbye"):
            self.log.debug("设备消息暂不处理：%s", kind)
        else:
            self.log.debug("不认识的消息类型：%s", kind)

    # ---------- 设备工具（MCP 透传，④）----------

    async def _mcp_setup(self):
        """要一遍设备工具清单；initialize 顺带把看图回调地址交给它。

        用旧版 `initialize`（2024-11-05）而不是 `server/discover`：这块固件两条都
        支持，旧版能在握手时把 vision 地址一次配好，`tools/call` 就不用每次带。
        """
        vision = {}
        if self._vision.get("url"):
            vision = {
                "url": self._vision["url"],
                "token": self._vision.get("token") or "",
            }
        if vision:
            # 设备拍照后往这个地址传，出错时对不上是地址还是网络
            print("🛠 看图地址：%s" % vision["url"], flush=True)
        else:
            print("⚠️ 没配看图地址：设备拍照会传不上来", flush=True)
        try:
            await self._mcp_request("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {"vision": vision} if vision else {},
                "clientInfo": {"name": "xiaoma", "version": "1.0"},
            })
            tools = []
            cursor = ""
            # tools/list 可能分页（固件单页上限 8KB）；设备工具不多，五页足够
            for _ in range(5):
                page = await self._mcp_request(
                    "tools/list", {"cursor": cursor} if cursor else {},
                )
                if not isinstance(page, dict):
                    break
                tools.extend(page.get("tools") or [])
                cursor = str(page.get("nextCursor") or "")
                if not cursor:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("🛠 设备工具没拿到：%s（不影响对话）" % exc, flush=True)
            return
        schemas, raw_names = device_tools_to_openai(tools)
        self._device_tools = schemas
        self._device_raw_names = raw_names
        print("🛠 设备工具（%d）：%s" % (
            len(raw_names), "、".join(raw_names.values()) or "无",
        ), flush=True)

    async def _mcp_request(self, method, params=None, timeout=MCP_TIMEOUT_SECONDS):
        """发一条 MCP 请求，等设备带同一个 id 的应答。"""
        if self._closed:
            raise RuntimeError("设备已断开")
        self._mcp_id += 1
        request_id = self._mcp_id
        future = asyncio.get_running_loop().create_future()
        self._mcp_pending[request_id] = future
        try:
            await self._send({
                "type": "mcp",
                "session_id": self.session_id,
                "payload": {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                },
            })
            return await asyncio.wait_for(future, timeout)
        finally:
            self._mcp_pending.pop(request_id, None)

    async def call_device_tool(self, name, arguments=None,
                               timeout=DEVICE_TOOL_TIMEOUT_SECONDS):
        """让设备执行一个工具（拍照等），返回给它看的一段文字。"""
        result = await self._mcp_request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )
        text = tool_result_text(result)
        # 设备侧失败（比如照片传不上来）只有这一行能看见，别吞掉
        print("🛠 设备工具 %s -> %s" % (
            name, str(text).replace("\n", " ")[:160],
        ), flush=True)
        return text

    def _device_execute(self, name, args):
        """给 agent loop 用的同步入口（那一轮跑在 worker 线程里）。"""
        raw = self._device_raw_names.get(name)
        if not raw:
            return "错误：设备没有这个工具。"
        loop = self._event_loop
        if loop is None or loop.is_closed():
            return "错误：设备连接已断开。"
        future = asyncio.run_coroutine_threadsafe(
            self.call_device_tool(raw, args or {}), loop,
        )
        try:
            # 设备工具本身有超时；这里多留几秒给线程调度，别把它先掐了
            return future.result(timeout=DEVICE_TOOL_TIMEOUT_SECONDS + 5)
        except concurrent.futures.TimeoutError:
            future.cancel()
            return "错误：设备没有响应。"
        except Exception as exc:
            return "错误：%s" % (str(exc) or "设备没有执行")

    def _on_mcp(self, message):
        """设备应答 → 唤醒等它的那个请求。"""
        if not isinstance(message, dict):
            return
        future = self._mcp_pending.get(message.get("id"))
        if future is None or future.done():
            self.log.debug("设备 MCP 应答没有对应请求：%s", message.get("id"))
            return
        error = message.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else error
            future.set_exception(RuntimeError(str(detail or "设备拒绝了这次调用")))
        else:
            future.set_result(message.get("result"))

    # ---------- 待机回落 ----------

    def _touch(self):
        """有声音（或新一轮开始）就重置待机计时。

        设备自己是「听到唤醒词 → 开麦上传」，不会自己安静下来；服务端不下发
        `session idle` 它就一直是聆听态、麦克风常开（实测约 3.7KB/s 上行）。
        """
        if self._closed:
            return
        if self._idle_task is not None and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = asyncio.create_task(self._idle_later())

    async def _idle_later(self):
        try:
            await asyncio.sleep(IDLE_AFTER_VOICE_SECONDS)
        except asyncio.CancelledError:
            return
        if self._closed:
            return
        # 正在说话/回答/播提醒时不打断，等这一轮收尾（它结束时还会再排一次）
        if self._speaking:
            return
        if self._turn is not None and not self._turn.done():
            return
        self._frames = []
        # 回待机的这一刻把本轮上行帧数报出来：0 = 设备根本没送音频（真机排查用）
        print("💤 回待机（本轮上行 %d 帧）" % self._rx_frames, flush=True)
        self._rx_frames = 0
        await self._send({
            "type": "session", "state": "idle", "session_id": self.session_id,
        })

    # ---------- 一轮对话 ----------

    def _start_turn(self):
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        # 用户直接开口问了：唤醒应答不该再念下去（两路 TTS 会互相插话）
        if self._ack_task is not None and not self._ack_task.done():
            self._ack_task.cancel()
        self._turn = asyncio.create_task(self._run_turn())
        # 这一轮结束后重新开始计时：用户不再说话就回待机
        self._turn.add_done_callback(self._after_turn)

    def _after_turn(self, _task):
        """一轮结束：把这一轮的音频和收尾判断都清掉。

        realtime 下设备在播报期间照样上行（它只在最开始发一次 `start`，之后回聆听
        不会再发），这些帧是我们自己播出来的回声。不清掉，下一轮会把它们当成
        用户的话再说一遍（真机上表现为连着答三遍「。」）。
        """
        self._frames = []
        self._dropped_frames = 0
        self._fallback_ms = 0
        if self._endpointer is not None:
            self._endpointer.reset()
        self._touch()

    async def _cancel_turn(self):
        turn, self._turn = self._turn, None
        if turn is None or turn.done():
            return
        turn.cancel()
        try:
            await turn
        except (asyncio.CancelledError, Exception):
            pass

    def _unknown_allowed(self, frames, text=""):
        """没认出声纹时，这一轮要不要照常回答（D110）。

        只在「确实有人登记过、这段音频够长、识别没出错」时才拦。条件里任何一个
        不成立，认不出都不等于「不是家里人」——把主人挡在门外，比被电视吵一句
        糟得多。要求登记声音的那一句也放行，否则新来的人永远登记不上。

        「够长」是 `identify_frames`（服务端按 `DEVICE_SPEAKER_MIN_SECONDS` 传，
        默认 0.5 秒）：2026-12-09 实测 0.5 秒已经分得开，1 秒会把电视的短句漏过去。
        """
        if self.unknown_voice not in ("ignore", "brief"):
            return True
        if any(hint in (text or "") for hint in ENROLL_HINTS):
            return True
        if len(frames) < self.identify_frames:
            return True
        if self._speaker_enrolled is None:
            return True
        try:
            return not self._speaker_enrolled()
        except Exception:
            return True

    async def _run_turn(self):
        frames, self._frames = self._frames, []
        # 这一轮开始了，延后应答就别再抢话（D158）：要么由这一轮验完声纹再答，
        # 要么这一轮直接被声纹拦掉——两种都不该再插一句「在呢」。
        self._cancel_wake_gate()
        # 抢答输给别的房间那台：这一轮（同一句话）不出声，直接回待机（D100）。
        # 只吞「唤醒后紧接的那一轮」，超过窗口的不受影响，免得它变成聋子。
        if self._skip_turn_until and time.monotonic() < self._skip_turn_until:
            self._skip_turn_until = 0.0
            if self._endpointer is not None:
                self._endpointer.reset()
            print("🤫 这一轮让给先应答的那台（%d 帧不回）" % len(frames), flush=True)
            await self._send({
                "type": "session", "state": "idle",
                "session_id": self.session_id,
            })
            return
        # 这一轮从「VAD 判完」开始计时：首包日志用它算「说完到出声」
        self._turn_t0 = time.monotonic()
        self._turn_asr_done = 0.0
        text = self.stub_text
        heard = bool(frames) and self._transcribe is not None and not text
        if heard:
            try:
                text = await asyncio.to_thread(self._transcribe, frames)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("识别失败：%s", exc)
                text = ""
            self._turn_asr_done = time.monotonic()
        text = str(text or "").strip()
        if text and not _has_content(text):
            # 只有标点（「。」这种）：ASR 从噪声里挤出来的，别当成一句话去问模型
            text = ""

        if text and self._is_echo(text):
            # 自己刚念过的声音被收回来了（真机：唤醒应答「在呢，你说。」）。
            # 不当作提问、不发给设备、不跑模型——否则白花一轮，还会把用户真正
            # 的问题打断（听起来就是「答一半、等很久」）。
            print("🔁 回声，这一轮丢掉：%s" % text[:30], flush=True)
            return

        if not text:
            # 没有识别能力就不假装听懂；真听到了但没听清，就说一句
            print("📝 识别：%s（%d 帧）" % ("没听清" if heard else "没听到",
                                         len(frames)), flush=True)
            await self._send({
                "type": "stt", "text": "", "session_id": self.session_id,
            })
            if heard:
                await self._speak(EMPTY_SPEECH_REPLY)
            return

        print("📝 识别：%s" % text[:80], flush=True)
        await self._send({
            "type": "stt", "text": text, "session_id": self.session_id,
        })

        # 声纹先算（D158）：连「只喊了一声小马」那一轮也要判——电视/短视频喊
        # 「小马」不该得到应答，而那一轮能拿去验的音频正是这两个字。
        speaker = None
        identify_failed = False
        can_identify = self._identify is not None and bool(frames)
        if can_identify:
            try:
                speaker = await asyncio.to_thread(self._identify, frames)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("声纹识别失败（这一轮不认人）：%s", exc)
                speaker = None
                identify_failed = True

        # 没认出声纹：按策略决定要不要答（D110）。识别过程本身失败不算「不是家里人」，
        # 照常回答——否则声纹服务抖一下，人就被晾在那儿。
        unknown_blocked = (
            can_identify and speaker is None and not identify_failed
            and not self._unknown_allowed(frames, text)
        )

        # ④ 唤醒词：设备醒来后先把命中的词发上来（"小马"/"小马小马"…）。
        # 这是「我在听」的信号，不是请求——当命令去答会变成「谁是小马」。
        if self._is_wake_word(text):
            if unknown_blocked:
                print("🙅 唤醒词不是家里人的声音，不应答（%d 帧）" % len(frames),
                      flush=True)
                if self._endpointer is not None:
                    self._endpointer.reset()
                await self._send({
                    "type": "session", "state": "idle",
                    "session_id": self.session_id,
                })
                return
            # 刚应答过就别再答一遍：用户常常是「小马」说完紧接着说下一句，
            # 第二次应答会把开头几个字盖掉（2026-11-30 真机：
            # 「小马，今天有什么提醒」只到「有什么提醒？」）。
            if self.wake_ack and time.monotonic() - self._acked_at > WAKE_ACK_REPEAT_SECONDS:
                await self._speak(self.wake_ack)
            return

        if unknown_blocked:
            if self.unknown_voice == "brief":
                await self._speak(UNKNOWN_SPEAKER_REPLY)
            print("🙅 没认出声纹，这一轮不回答（%d 帧）：%s" % (
                len(frames), text[:30]), flush=True)
            if self._endpointer is not None:
                self._endpointer.reset()
            await self._send({
                "type": "session", "state": "idle",
                "session_id": self.session_id,
            })
            return

        stream = None
        speak_task = None
        if self.stream_reply and self._speak_audio is not None \
                and self._event_loop is not None:
            stream = ReplyStream(self._event_loop)
            speak_task = asyncio.create_task(self._speak_stream(stream))
        try:
            try:
                task_id, item_id = self._reminder_ids()
                result = await asyncio.to_thread(
                    self._ask, text, speaker, self._device_tools,
                    self._device_execute, task_id, item_id,
                    stream.feed if stream is not None else None,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("设备一轮对话失败：%s", exc)
                result = {"reply": "我这边出了点问题，再说一遍？"}
            result = result or {}
            # 这条提醒办完/取消/删掉就不必再绑着，免得下一句又被拉回那条
            if result.get("action") in ("complete", "cancel", "delete"):
                self._reminder_ref = None
            reply = str(result.get("reply") or "").strip()
            if result.get("type") == "device_call":
                call = result.get("device_call") or {}
                name = str(call.get("name") or "")
                if name in ("handle_exit_intent", "speaker_enroll"):
                    if stream is not None:
                        # 这一轮交给设备/会话层，没有要播的回答
                        stream.finish("")
                        await speak_task
                        speak_task = None
                    if name == "handle_exit_intent":
                        # 结束会话：把告别念完再回待机（连着 WebSocket，提醒照样能到）
                        arguments = call.get("arguments") or {}
                        goodbye = str(arguments.get("say_goodbye") or "").strip() \
                            or "好，先这样，有事叫我。"
                        await self._speak(goodbye)
                        await self._go_standby()
                        return
                    arguments = call.get("arguments") or {}
                    await self._enroll_speaker(
                        str(arguments.get("name") or "").strip(), frames
                    )
                    return
                # ④ 剩下的设备能力（拍照等）还没接：如实说，别假装拍了
                reply = reply or "这个得设备自己来做，我还没接上。"

            if stream is not None:
                if stream.text:
                    stream.finish(stream.pending(reply))
                    await speak_task
                    speak_task = None
                else:
                    # 模型没流（决策轮就直接答、或这一轮没走流式）：退回整段播报，
                    # 多句一起预合成的老路径照旧，别为了流式丢掉下一句的提前合成。
                    speak_task.cancel()
                    try:
                        await speak_task
                    except asyncio.CancelledError:
                        pass
                    speak_task = None
                    if reply:
                        await self._speak(reply)
            elif reply:
                await self._speak(reply)
        finally:
            if speak_task is not None and not speak_task.done():
                speak_task.cancel()

    async def _enroll_speaker(self, name, frames):
        """登记声纹：用的是**这一轮**的录音，所以用户说完就录好了。"""
        if not name:
            await self._speak("我还没听清怎么称呼你，再说一遍「记住我的声音，我叫……」？")
            return
        if self._enroll is None:
            await self._speak("这台机器还没装声纹，现在记不住声音。")
            return
        try:
            await asyncio.to_thread(self._enroll, name, frames)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("声纹登记失败：%s", exc)
            await self._speak("这次没录成，再说一遍「记住我的声音，我叫%s」？" % name)
            return
        await self._speak("记住了，%s。以后听出是你，我就这么叫你。" % name)

    def _is_wake_word(self, text):
        if not self.wake_words:
            return False
        spoken = _normalize_speech(text)
        if not spoken:
            return False
        return any(_normalize_speech(word) == spoken for word in self.wake_words)

    def _is_echo(self, text):
        """这句是不是我们自己刚念过的声音（回声）。

        2026-12-01 真机：唤醒应答「在呢，你说。」被麦克风收回来，识别成一句用户
        提问，白跑一轮模型（+7 秒），而且那一轮的回复会被用户真正的问题打断——
        听起来就是「答一半、等很久」。判据放在**识别文本**上而不是 VAD：设备自己
        的播报在 AEC 之后仍然清楚可辨，VAD 分不出。
        """
        spoken = _normalize_speech(text)
        if len(spoken) < 4 or not self._spoken_text:
            return False
        if time.monotonic() - self._spoken_at > ECHO_WINDOW_SECONDS:
            return False
        return spoken in self._spoken_text

    async def _speak(self, text):
        """按句下发播报：字幕逐句，音频跟着每句走。

        **每句的首包一到就播**（2026-11-30 改成流式）：edge-tts 出第一块 mp3，
        ffmpeg 转出一包 Opus 就发，不再等整句合成完（那句要 1 秒以上）。

        下一句的合成同时开跑（最多 `AUDIO_PREFETCH` 句），但**下发顺序不变**——
        设备听到的仍然是原句序。

        **`tts stop` 要等音频快放完才发**：设备收到它就切「聆听中」，还压在缓冲里
        的音频会被丢掉。本机局域网发得比播放快得多，发完就发 stop 等于把最后一句
        砍掉（2026-11-29 真机：用户听到「说一半停了」）。
        """
        self._interrupt = False
        self._playback += 1
        self._barge_frames = []
        if self._barge_in is not None:
            self._barge_in.reset()
        # 字幕和音频都念纯文本：模型爱用 **加粗** 和列表，念出来是「星号」
        text = plain_text(text)
        state = {"started": False, "duration": 0.0, "playing_since": None}
        streams = []
        try:
            await self._send({
                "type": "llm", "emotion": "neutral", "text": text,
                "session_id": self.session_id,
            })
            sentences = split_sentences(text)
            try:
                # 整段回答已知：每句的合成都直接开跑（并发由 _audio_slots 收口），
                # 下发顺序不变。流式那一路按「到一句播一句」走，见 `_speak_stream`。
                streams = [self._render(sentence) for sentence in sentences]
                for sentence, stream in zip(sentences, streams):
                    if self._interrupt:
                        break
                    await self._play_one(sentence, stream, state)
            finally:
                for stream in streams:
                    stream.cancel()
            return await self._finish_playback(state)
        finally:
            self._playback -= 1
            if self._playback <= 0:
                self._barge_frames = []
                if self._barge_in is not None:
                    self._barge_in.reset()
            # 记下刚念过的这句：设备可能把自己播出来的声音收回来（_is_echo）
            self._spoken_text = _normalize_speech(text)
            self._spoken_at = time.monotonic()

    async def _speak_stream(self, stream):
        """流式播报：模型还在生成，这边到一句播一句。

        只用于「这一轮确定没有写入」的最终回答（`stream_from_round`）：没有写入时
        verify 不会因为日期改整句，长数字则已经在模型侧被闸门拦下（`SafeDelta`）。
        一句都没收到时什么都不发，也不发 `tts start`——设备不该切到「说话中」干等。
        """
        self._interrupt = False
        self._playback += 1
        self._barge_frames = []
        if self._barge_in is not None:
            self._barge_in.reset()
        state = {"started": False, "duration": 0.0, "playing_since": None}
        tasks = []
        try:
            async def queued():
                while True:
                    sentence = await stream.queue.get()
                    if sentence is None:
                        return
                    yield sentence

            pending = None
            llm_sent = False
            streams = []
            spoken = []
            async for sentence in queued():
                if self._interrupt:
                    break
                # 流式这一路逐句过来，同样去掉 Markdown 记号再上屏/合成
                sentence = plain_text(sentence)
                if not sentence.strip():
                    continue
                spoken.append(sentence)
                if not llm_sent:
                    # 固件的 llm 事件只取 emotion；字幕走每句的 sentence_start。
                    # 等真有句子再发：一句都没有时（工具调用、被闸门拦下）不要
                    # 先冒一条 llm，调用方会退回整段播报，那会重复。
                    await self._send({
                        "type": "llm", "emotion": "neutral", "text": "",
                        "session_id": self.session_id,
                    })
                    llm_sent = True
                # 先开合成、再等上一句放完：模型还在生成时这句话的音频已经在转，
                # 轮到它时常常第一包已经在队列里。
                audio = self._render(sentence)
                streams.append(audio)
                if pending is not None:
                    await pending
                pending = asyncio.ensure_future(
                    self._play_one(sentence, audio, state)
                )
                tasks.append(pending)
            if pending is not None and not self._interrupt:
                await pending
            return await self._finish_playback(state)
        finally:
            for audio in streams:
                audio.cancel()
            for task in tasks:
                if not task.done():
                    task.cancel()
            self._playback -= 1
            if self._playback <= 0:
                self._barge_frames = []
                if self._barge_in is not None:
                    self._barge_in.reset()
            # 流式这一路也是「我们念过的话」：设备收回来时同样要认出来（_is_echo）
            self._spoken_text = _normalize_speech("".join(spoken))
            self._spoken_at = time.monotonic()

    async def _play_one(self, sentence, stream, state):
        """等这一句的首包，发字幕 + 音频；之后来一包发一包。`state` 整段共享。"""
        packet = await self._await_first(stream)
        if self._interrupt:
            return
        if not state["started"]:
            state["started"] = True
            # 逐轮首包耗时：验收清单里「说完到出声」靠它，D98 的优化也靠它前后对比
            if self._turn_t0:
                now = time.monotonic()
                print("⏱ 首包 %.2fs（识别 %.2fs）" % (
                    now - self._turn_t0,
                    (self._turn_asr_done or now) - self._turn_t0,
                ), flush=True)
                self._turn_t0 = 0.0
            await self._send({
                "type": "tts", "state": "start", "session_id": self.session_id,
            })
        # 字幕和声音一起出：合成慢的时候（edge-tts 偶发几秒长尾），
        # 先弹字幕会让人盯着文字干等（真机反馈「文字先出来，等很久才有声」）。
        await self._send({
            "type": "tts", "state": "sentence_start", "text": sentence,
            "session_id": self.session_id,
        })
        while packet is not None:
            if self._interrupt:
                break
            if state["playing_since"] is None:
                state["playing_since"] = time.monotonic()
            await self.websocket.send_bytes(packet)
            state["duration"] += FRAME_MS / 1000.0
            # 只比播放快一点点：一口气灌进去会把设备的抖动缓冲撑爆
            ahead = state["duration"] - (
                time.monotonic() - state["playing_since"]
            )
            if ahead > PLAYBACK_LEAD_SECONDS:
                await asyncio.sleep(ahead - PLAYBACK_LEAD_SECONDS)
            try:
                packet = await stream.next_packet(AUDIO_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                self.log.warning(
                    "合成中途卡住（%ds），这句剩下的不再等", AUDIO_TIMEOUT_SECONDS)
                break

    async def _finish_playback(self, state):
        """等最后一句放得差不多，再发 `tts stop`；没播过就什么都不发。"""
        if not state["started"]:
            return 0.0
        if self._interrupt:
            # 喊停：stop 已经由 `_stop_playback` 发过了，别再重复、也别等
            return state["duration"]
        if state["playing_since"] is not None:
            # 已经放掉的时间不算，剩下的等它放完；多留一点余量给设备缓冲
            remaining = state["duration"] + TTS_STOP_MARGIN_SECONDS \
                - (time.monotonic() - state["playing_since"])
            if remaining > 0:
                await asyncio.sleep(remaining)
        await self._send({
            "type": "tts", "state": "stop", "session_id": self.session_id,
        })
        return state["duration"]

    async def _await_first(self, stream):
        """等这一句的首包；超时/合成失败都退化成「只发字幕」，不拖住整轮。"""
        try:
            return await stream.next_packet(AUDIO_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            stream.cancel()
            self.log.warning("合成超时（%ds），这句只发字幕", AUDIO_TIMEOUT_SECONDS)
            return None

    def _render(self, sentence):
        """开跑一句话的合成，返回边到边取的句柄（**不等**合成完）。

        并发上限是 `AUDIO_PREFETCH`：只让「下一句」提前开跑。2026-11-29 实测 4 路
        并发时偶发单句 12 秒的长尾，反而拖慢整轮；深预合成对体感也没有帮助——
        设备还在念上一句。
        """
        if self._audio_slots is None:
            self._audio_slots = asyncio.Semaphore(AUDIO_PREFETCH)
        source = None if self._speak_audio is None else self._speak_audio(sentence)
        return _AudioStream(source, self._audio_slots, self.log)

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

    async def _warm_ack(self):
        """把唤醒应答的音频先合成进缓存（只留包，不发）。

        失败就算了：真正播报时还会再合成一次，不能因为预热失败就没声音。
        """
        try:
            async for _packet in self._speak_audio(self.wake_ack):
                pass
        except Exception:
            pass

    async def _close(self):
        self._closed = True
        for task in self._warm_tasks:
            task.cancel()
        self._warm_tasks = []
        try:
            await self.websocket.close(code=1002)
        except Exception:
            pass
