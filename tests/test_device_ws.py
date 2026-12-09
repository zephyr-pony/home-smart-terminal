"""设备语音协议（D96）：OTA 应答、握手、一轮假对话、打断。

不需要真机：协议形状以 `scripts/xiaozhi_probe.py` 为准，这里用 TestClient 当设备。
"""
import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import server
from adapters import device_ws as device_ws_module
from adapters.device_ws import ota_payload, split_sentences


class FakeAssistant:
    def __init__(self, reply="好，明天下午三点提醒你交电费。"):
        self.reply = reply
        self.calls = []

    def process_text(self, text, client_id=None, **kwargs):
        self.calls.append((text, client_id))
        return {"type": "record", "reply": self.reply, "used_tools": ["task_add"]}


class _Recorder:
    """只记下每一轮的文字和声纹，不回答（声纹门槛用）。"""

    def __init__(self):
        self.calls = []

    def process_text(self, text, client_id=None, **kwargs):
        self.calls.append((text, kwargs.get("speaker")))
        return {"type": "chat", "reply": "好。"}


class SlowAssistant:
    """卡在这一轮里，用来验证打断：说不完就该停下，不能继续往下念。"""

    def __init__(self):
        self.release = threading.Event()
        self.calls = []

    def process_text(self, text, client_id=None, **kwargs):
        self.calls.append((text, client_id))
        self.release.wait(5)
        return {"type": "chat", "reply": "这句不该念出来。"}


class _FakeASR:
    """假识别：接住 frames，返回固定文本。"""

    def __init__(self, text):
        self.text = text
        self.frames = []

    def available(self):
        return True

    def transcribe_opus(self, frames):
        self.frames.append(list(frames))
        return self.text


class _BrokenASR:
    def available(self):
        return True

    def transcribe_opus(self, frames):
        raise RuntimeError("模型炸了")


def _configure(monkeypatch, stub="", assistant=None, token="dev-token",
               ws_url="", wake_words="小马,小马小马,你好小马", wake_ack="在呢，你说。",
               wake_ack_delay=0.05):
    monkeypatch.setattr(server, "DEVICE_TOKEN", token)
    monkeypatch.setattr(server, "DEVICE_STUB_TEXT", stub)
    monkeypatch.setattr(server, "DEVICE_WS_URL", ws_url)
    monkeypatch.setattr(server, "DEVICE_WAKE_WORDS", wake_words)
    monkeypatch.setattr(server, "DEVICE_WAKE_ACK", wake_ack)
    # 延后应答（D158）在测试里压到 0.05 秒：断言的是「有没有应答」，不是等多久
    monkeypatch.setattr(server, "DEVICE_WAKE_ACK_DELAY", wake_ack_delay)
    fake = assistant if assistant is not None else FakeAssistant()
    monkeypatch.setattr(server, "assistant", fake)
    return fake


class _FakeEmbedder:
    """假的声纹提取：固定返回一个向量，省掉 28MB 模型。"""

    def __init__(self, vector):
        self.vector = list(vector)

    def available(self):
        return True

    def files_present(self):
        return True

    def embed_opus(self, frames):
        return list(self.vector)

    def embed_pcm(self, pcm, sample_rate=16000):
        return list(self.vector)


class _FakeWebSocket:
    """只收下行：send_text / send_bytes 记下来就行。"""

    def __init__(self):
        self.sent = []
        self.sent_at = []
        self.audio = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))
        self.sent_at.append(time.monotonic())

    async def send_bytes(self, packet):
        self.audio.append(packet)

    async def close(self, code=1000):
        pass


class _FakeEndpointer:
    """假的收尾判断：喂够 N 帧就说「说完了」。"""

    def __init__(self, frames=2):
        self.frames = 0
        self.limit = frames
        self.resets = 0

    def available(self):
        return True

    def reset(self):
        self.frames = 0
        self.resets += 1

    @property
    def heard_speech(self):
        return self.frames > 0

    @property
    def speaking(self):
        # 真实的 Endpointer：这一帧是不是语音。假实现里「还没收尾」就算在说话，
        # 收尾之后（frames 归零）不算——和真机语义一致，待机计时靠它。
        return self.frames > 0

    @property
    def speech_ms(self):
        return 999 if self.frames else 0

    @property
    def silence_ms_since_speech(self):
        return 0

    def feed(self, chunk):
        self.frames += 1
        return self.frames >= self.limit


class _QuietEndpointer:
    """一直安静的 VAD：`speaking` 由构造参数定，永远不收尾。

    auto 模式下我们不用它判「说完了」，只看 `speaking` 决定要不要续待机计时。
    """

    def __init__(self, speaking=False):
        self._speaking = speaking
        self.fed = 0
        self.resets = 0

    def available(self):
        return True

    def reset(self):
        self.fed = 0
        self.resets += 1

    @property
    def speaking(self):
        return self._speaking

    @property
    def heard_speech(self):
        return self._speaking

    @property
    def speech_ms(self):
        return 999 if self._speaking else 0

    @property
    def silence_ms_since_speech(self):
        return 0 if self._speaking else 999

    def feed(self, chunk):
        self.fed += 1
        return False


def _device_headers(token="dev-token"):
    headers = {"device-id": "aa:bb:cc:dd:ee:ff", "protocol-version": "1"}
    if token:
        headers["authorization"] = "Bearer " + token
    return headers


def _hello(ws):
    ws.send_json({
        "type": "hello", "version": 1, "transport": "websocket",
        "audio_params": {
            "format": "opus", "sample_rate": 16000,
            "channels": 1, "frame_duration": 60,
        },
    })
    return ws.receive_json()


def _events_until_tts_stop(ws, limit=20):
    events = []
    for _ in range(limit):
        event = ws.receive_json()
        events.append(event)
        if event.get("type") == "tts" and event.get("state") == "stop":
            break
    return events


def _send_frames(ws, session_id, count=20):
    """发一段够长的音频（≥1 秒）再收尾：声纹门槛按 1 秒算，短了不该拦。"""
    ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
    for _ in range(count):
        ws.send_bytes(b"\x00" * 40)
    ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})


def _events_until_idle(ws, limit=30):
    events = []
    for _ in range(limit):
        event = ws.receive_json()
        events.append(event)
        if event.get("type") == "session" and event.get("state") == "idle":
            break
    return events


# ---------- 纯函数 ----------

def test_ota_payload_echoes_device_version_and_leaves_url_empty():
    payload = ota_payload("ws://192.168.2.40:8208/xiaozhi/v1/", "tok",
                          device_version="1.6.2", now_ms=1000)

    assert payload["firmware"] == {"version": "1.6.2", "url": ""}
    assert payload["websocket"] == {
        "url": "ws://192.168.2.40:8208/xiaozhi/v1/", "token": "tok",
    }
    assert payload["server_time"] == {"timestamp": 1000, "timezone_offset": 480}


def test_ota_payload_without_version_keeps_a_placeholder():
    """设备没报版本时不能回空串：固件会当成「服务端版本更旧」处理。"""
    assert ota_payload("ws://x/y", "tok")["firmware"]["version"] == "1.0.0"


def test_split_sentences_breaks_on_punctuation_and_long_runs():
    assert split_sentences("好。明天下午三点。") == ["好。", "明天下午三点。"]
    assert split_sentences("") == []
    long = "啊" * 70
    assert [len(part) for part in split_sentences(long)] == [60, 10]


def test_split_sentences_prefers_a_comma_and_drops_orphan_punctuation():
    """长句在逗号处断开，别切出「"」这种念不出来的碎片（真机上是「跳着说」的来源）。"""
    text = "一" * 20 + "，" + "二" * 45 + "。"
    parts = split_sentences(text)
    assert parts[0] == "一" * 20 + "，"
    assert "".join(parts) == text

    assert split_sentences("字" * 60 + "。") == ["字" * 60]


# ---------- 设备工具（MCP 透传）----------

def test_device_tools_are_renamed_for_the_model_and_keep_the_raw_name():
    """`self.camera.take_photo` → `self_camera_take_photo`：函数名只认字母数字下划线，
    调用时还得换回设备的原名。"""
    schemas, raw_names = device_ws_module.device_tools_to_openai([
        {
            "name": "self.camera.take_photo",
            "description": "take a photo",
            "inputSchema": {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
        },
        {"name": "self.audio_speaker.set_volume", "description": "volume",
         "inputSchema": {"type": "object", "properties": {}}},
    ])

    assert [item["function"]["name"] for item in schemas] == [
        "self_camera_take_photo", "self_audio_speaker_set_volume",
    ]
    assert raw_names["self_camera_take_photo"] == "self.camera.take_photo"
    assert schemas[0]["function"]["parameters"]["required"] == ["question"]


def test_device_tool_without_a_schema_still_gets_a_valid_one():
    schemas, _ = device_ws_module.device_tools_to_openai([{"name": "weird.name"}])
    parameters = schemas[0]["function"]["parameters"]
    assert parameters["type"] == "object"


def test_dangerous_device_tools_are_not_offered_to_the_model():
    """改 Wi-Fi / 改长按说话不交给模型：一句话听错就会把设备和用户习惯改掉。"""
    schemas, raw_names = device_ws_module.device_tools_to_openai([
        {"name": "self.system.reconfigure_wifi"},
        {"name": "self.set_press_to_talk"},
        {"name": "self.camera.take_photo"},
    ])

    assert [item["function"]["name"] for item in schemas] == [
        "self_camera_take_photo",
    ]
    assert "self_system_reconfigure_wifi" not in raw_names


def test_device_tool_result_text_keeps_the_vision_answer():
    """拍照回来的是视觉模型写的一句人话，原样交给模型；别包 JSON 让它念出来。"""
    assert device_ws_module.tool_result_text("桌上有两个杯子。") == "桌上有两个杯子。"
    assert device_ws_module.tool_result_text(True) == "成功"
    assert device_ws_module.tool_result_text(
        {"content": [{"type": "text", "text": "音量调到 40 了"}]}
    ) == "音量调到 40 了"


def test_device_vision_url_follows_the_websocket_entry(monkeypatch):
    """看图地址跟着设备连进来的那一面走（容器里 SERVER_HOST 是 0.0.0.0，设备访问不到）。"""
    monkeypatch.setattr(server, "DEVICE_WS_URL", "")
    assert server._device_vision_url("192.168.2.40:8208") == \
        "http://192.168.2.40:8208/xiaozhi/vision/"

    monkeypatch.setattr(server, "DEVICE_WS_URL",
                        "ws://192.168.2.40:8208/xiaozhi/v1/")
    assert server._device_vision_url("") == \
        "http://192.168.2.40:8208/xiaozhi/vision/"


def test_device_vision_url_prefers_the_ota_base(monkeypatch):
    """固件的 WS Host 头不带端口（真机 2026-11-30：`Host: 192.168.2.40`），
    照它拼会落到 80 端口、照片传不上来；用 OTA 那次看到的 host:port。"""
    monkeypatch.setattr(server, "DEVICE_WS_URL", "")
    assert server._device_vision_url("192.168.2.40", "http://192.168.2.40:8208") == \
        "http://192.168.2.40:8208/xiaozhi/vision/"


def test_ota_remembers_the_public_base(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(server, "_device_public_bases", {})
    monkeypatch.setattr(server, "_save_device_bases", lambda **_kw: None)
    client = TestClient(server.app)

    client.post(
        "/xiaozhi/ota/",
        headers={"device-id": "aa:bb", "host": "192.168.2.40:8208"},
        json={},
    )

    assert server._device_public_bases["aa:bb"] == "http://192.168.2.40:8208"


def test_device_tools_are_asked_for_and_run_for_the_model(monkeypatch):
    """设备报 features.mcp：要工具清单，模型调用时由会话层发 tools/call 执行，
    结果回到模型上下文里，让它自己组织回答（不是把设备原文念出来）。"""
    seen = {}

    class ToolAssistant:
        def process_text(self, text, client_id=None, **kwargs):
            seen["names"] = set(kwargs.get("device_tool_names") or ())
            execute = kwargs.get("device_execute")
            seen["result"] = execute(
                "self_camera_take_photo", {"question": "桌上有什么"}
            )
            return {"type": "chat", "reply": "我看到了：%s" % seen["result"]}

    _configure(monkeypatch, stub="桌上有什么", assistant=ToolAssistant())
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        ws.send_json({
            "type": "hello", "version": 1, "transport": "websocket",
            "features": {"mcp": True},
            "audio_params": {
                "format": "opus", "sample_rate": 16000,
                "channels": 1, "frame_duration": 60,
            },
        })
        hello = ws.receive_json()
        assert hello["type"] == "hello"

        initialize = ws.receive_json()
        assert initialize["type"] == "mcp"
        assert initialize["payload"]["method"] == "initialize"
        vision = initialize["payload"]["params"]["capabilities"]["vision"]
        assert vision["url"] == "http://testserver/xiaozhi/vision/"
        ws.send_json({"type": "mcp", "payload": {
            "jsonrpc": "2.0", "id": initialize["payload"]["id"],
            "result": {"protocolVersion": "2024-11-05"},
        }})

        listing = ws.receive_json()
        assert listing["payload"]["method"] == "tools/list"
        ws.send_json({"type": "mcp", "payload": {
            "jsonrpc": "2.0", "id": listing["payload"]["id"],
            "result": {"tools": [{
                "name": "self.camera.take_photo",
                "description": "take a photo",
                "inputSchema": {
                    "type": "object",
                    "properties": {"question": {"type": "string"}},
                    "required": ["question"],
                },
            }]},
        }})
        # tools/list 的应答是异步处理的：等会话真的收下清单再开一轮
        time.sleep(0.2)

        session_id = hello["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})

        events = []
        for _ in range(20):
            event = ws.receive_json()
            events.append(event)
            if event.get("type") == "mcp" and \
                    event["payload"].get("method") == "tools/call":
                assert event["payload"]["params"]["name"] == \
                    "self.camera.take_photo"
                ws.send_json({"type": "mcp", "payload": {
                    "jsonrpc": "2.0", "id": event["payload"]["id"],
                    "result": "桌上有一只白杯子。",
                }})
            if event.get("type") == "tts" and event.get("state") == "stop":
                break

    assert "self_camera_take_photo" in seen["names"]
    assert seen["result"] == "桌上有一只白杯子。"
    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "桌上有一只白杯子" in spoken


def test_device_tool_failure_is_reported_not_invented(monkeypatch):
    """设备回错误（拍照失败）时如实交回模型，不能编一个「看到了」。"""
    seen = {}

    class ToolAssistant:
        def process_text(self, text, client_id=None, **kwargs):
            seen["result"] = kwargs.get("device_execute")(
                "self_camera_take_photo", {"question": "看看"}
            )
            return {"type": "chat", "reply": seen["result"]}

    _configure(monkeypatch, stub="看看有什么", assistant=ToolAssistant())
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        ws.send_json({
            "type": "hello", "version": 1, "transport": "websocket",
            "features": {"mcp": True},
            "audio_params": {"format": "opus", "sample_rate": 16000,
                             "channels": 1, "frame_duration": 60},
        })
        hello = ws.receive_json()
        initialize = ws.receive_json()
        ws.send_json({"type": "mcp", "payload": {
            "jsonrpc": "2.0", "id": initialize["payload"]["id"], "result": {},
        }})
        listing = ws.receive_json()
        ws.send_json({"type": "mcp", "payload": {
            "jsonrpc": "2.0", "id": listing["payload"]["id"],
            "result": {"tools": [{"name": "self.camera.take_photo",
                                  "inputSchema": {"type": "object",
                                                  "properties": {}}}]},
        }})
        time.sleep(0.2)

        session_id = hello["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})

        for _ in range(20):
            event = ws.receive_json()
            if event.get("type") == "mcp" and \
                    event["payload"].get("method") == "tools/call":
                ws.send_json({"type": "mcp", "payload": {
                    "jsonrpc": "2.0", "id": event["payload"]["id"],
                    "error": {"code": -32603, "message": "Failed to capture photo"},
                }})
            if event.get("type") == "tts" and event.get("state") == "stop":
                break

    assert seen["result"].startswith("错误：")
    assert "Failed to capture photo" in seen["result"]


def test_device_photo_upload_answers_with_a_json_string(monkeypatch):
    """设备把照片 POST 过来：响应体必须是合法 JSON 值（它原样当工具结果）。"""

    class VisionAssistant:
        def __init__(self):
            self.seen = None

        def describe_image(self, question, images, client_id="xiaozhi"):
            self.seen = (question, images, client_id)
            return "桌上有一个杯子。"

    vision = VisionAssistant()
    monkeypatch.setattr(server, "DEVICE_TOKEN", "dev-token")
    monkeypatch.setattr(server, "assistant", vision)
    client = TestClient(server.app)

    response = client.post(
        "/xiaozhi/vision/",
        data={"question": "桌上有什么"},
        files={"file": ("camera.jpg", b"\xff\xd8jpeg-bytes", "image/jpeg")},
        headers={"Authorization": "Bearer dev-token", "Device-Id": "aa:bb"},
    )

    assert response.status_code == 200
    assert json.loads(response.text) == "桌上有一个杯子。"
    question, images, client_id = vision.seen
    assert question == "桌上有什么"
    assert images[0].startswith("data:image/jpeg;base64,")
    assert client_id == "device:aa:bb"


def test_device_photo_upload_needs_the_device_token(monkeypatch):
    monkeypatch.setattr(server, "DEVICE_TOKEN", "dev-token")
    client = TestClient(server.app)

    response = client.post(
        "/xiaozhi/vision/",
        data={"question": "桌上有什么"},
        files={"file": ("camera.jpg", b"jpeg", "image/jpeg")},
        headers={"Authorization": "Bearer wrong", "Device-Id": "aa:bb"},
    )

    assert response.status_code == 401


# ---------- OTA 接口 ----------

def test_ota_answers_with_websocket_url_and_token(monkeypatch):
    _configure(monkeypatch)
    client = TestClient(server.app)

    response = client.post(
        "/xiaozhi/ota/",
        headers={"device-version": "1.6.2", "device-id": "aa:bb"},
        json={"application": {"version": "1.6.2"}},
    )

    assert response.status_code == 200
    body = response.json()
    # 地址按设备访问我们时的 Host 头拼：局域网直连不用配置
    assert body["websocket"]["url"] == "ws://testserver/xiaozhi/v1/"
    assert body["websocket"]["token"] == "dev-token"
    assert body["firmware"]["version"] == "1.6.2"


def test_ota_uses_explicit_ws_url_when_configured(monkeypatch):
    _configure(monkeypatch, ws_url="ws://192.168.2.40:8208/xiaozhi/v1/")
    client = TestClient(server.app)

    body = client.post("/xiaozhi/ota/", json={}).json()

    assert body["websocket"]["url"] == "ws://192.168.2.40:8208/xiaozhi/v1/"


def test_ota_is_closed_without_token(monkeypatch):
    _configure(monkeypatch, token="")
    client = TestClient(server.app)

    assert client.post("/xiaozhi/ota/", json={}).status_code == 503
    assert client.get("/xiaozhi/ota/").status_code == 503


def test_get_ota_does_not_leak_the_token(monkeypatch):
    _configure(monkeypatch)
    client = TestClient(server.app)

    body = client.get("/xiaozhi/ota/").json()

    assert body == {"ok": True}


def test_get_ota_shows_explicit_url_only(monkeypatch):
    """没显式配地址就别猜：这里没有设备请求，Host 头是 127.0.0.1。"""
    _configure(monkeypatch, ws_url="ws://192.168.2.40:8208/xiaozhi/v1/")
    client = TestClient(server.app)

    body = client.get("/xiaozhi/ota/").json()

    assert body["websocket"] == "ws://192.168.2.40:8208/xiaozhi/v1/"


# ---------- WebSocket ----------

def test_handshake_answers_with_downlink_audio_params(monkeypatch):
    _configure(monkeypatch)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        hello = _hello(ws)

    assert hello["type"] == "hello"
    assert hello["transport"] == "websocket"
    assert hello["session_id"]
    assert hello["audio_params"]["sample_rate"] == 24000
    assert hello["audio_params"]["frame_duration"] == 60


def test_one_turn_streams_stt_then_tts(monkeypatch):
    fake = _configure(monkeypatch, stub="明天提醒我交电费")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    kinds = [(event["type"], event.get("state")) for event in events]
    assert ("stt", None) in kinds
    assert ("tts", "start") in kinds
    assert ("tts", "sentence_start") in kinds
    assert kinds[-1] == ("tts", "stop")

    stt = [event for event in events if event["type"] == "stt"][0]
    assert stt["text"] == "明天提醒我交电费"
    assert fake.calls == [("明天提醒我交电费", "device:aa:bb:cc:dd:ee:ff")]


def test_without_a_stub_it_stays_silent(monkeypatch):
    """识别还没接上：回一条空 stt，不许假装听懂。"""
    fake = _configure(monkeypatch, stub="")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        event = ws.receive_json()

    assert event["type"] == "stt"
    assert event["text"] == ""
    assert fake.calls == []


def test_recognized_text_from_the_transcriber_reaches_the_assistant(monkeypatch):
    """阶段②：上行音频交给识别，识别出来的话进 agent loop。"""
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server, "device_asr", _FakeASR("冰箱里还有三个鸡蛋"))
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_bytes(b"\x01" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    stt = [event for event in events if event["type"] == "stt"][0]
    assert stt["text"] == "冰箱里还有三个鸡蛋"
    assert fake.calls == [("冰箱里还有三个鸡蛋", "device:aa:bb:cc:dd:ee:ff")]


def test_unintelligible_speech_gets_one_honest_line(monkeypatch):
    """真听到了但没识别出字：说一句「没听清」，不要装作听懂了。"""
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server, "device_asr", _FakeASR(""))
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "没听清" in spoken
    assert fake.calls == []


def test_transcriber_failure_does_not_break_the_session(monkeypatch):
    """模型炸了也只是这一轮没听清，连接不能断。"""
    _configure(monkeypatch, stub="")
    monkeypatch.setattr(server, "device_asr", _BrokenASR())
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)
        # 连接还活着：还能再握一次
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        again = ws.receive_json()

    assert events[0]["type"] == "stt"
    assert again["type"] == "stt"


def test_silence_sends_the_device_back_to_standby(monkeypatch):
    """设备不会自己安静下来：15 秒没人说话就该下发 session idle（麦克风关掉）。"""
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    monkeypatch.setattr(server, "device_asr", _FakeASR(""))
    monkeypatch.setattr(device_ws_module, "IDLE_AFTER_VOICE_SECONDS", 0.15)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_bytes(b"\x00" * 40)  # 有声音 → 重新计时
        idle = ws.receive_json()

    assert idle["type"] == "session"
    assert idle["state"] == "idle"
    assert fake.calls == []


def test_auto_mode_without_speech_still_goes_back_to_standby(monkeypatch):
    """AEC 关掉时固件报 mode=auto：设备一直上行、自己不发 stop。

    待机计时不能按「收到帧」续，否则每帧都续命，设备永远卡在「聆听中」、麦克风
    常开（2026-12-01 真机：双击 BOOT 关掉 AEC 后，一条提醒念完就再没回过待机）。
    要看 VAD 的 `speaking`——这一帧有没有人在说话。
    """
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    endpointer = _QuietEndpointer()
    monkeypatch.setattr(server, "_new_endpointer", lambda **_kw: endpointer)

    touches = []
    original_touch = device_ws_module.DeviceSession._touch

    def counting_touch(self):
        touches.append(1)
        return original_touch(self)

    monkeypatch.setattr(device_ws_module.DeviceSession, "_touch", counting_touch)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "auto",
            "session_id": session_id,
        })
        for _ in range(10):
            ws.send_bytes(b"\x00" * 40)

    # 启动时续一次；十帧静音一帧都不该续
    assert len(touches) == 1
    assert endpointer.fed == 10
    assert fake.calls == []


def test_auto_mode_speech_still_keeps_the_mic_open(monkeypatch):
    """auto 模式下真有人说话时要续待机计时，不能说着说着被切回待机。"""
    _configure(monkeypatch, stub="")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    endpointer = _QuietEndpointer(speaking=True)
    monkeypatch.setattr(server, "_new_endpointer", lambda **_kw: endpointer)

    touches = []
    original_touch = device_ws_module.DeviceSession._touch

    def counting_touch(self):
        touches.append(1)
        return original_touch(self)

    monkeypatch.setattr(device_ws_module.DeviceSession, "_touch", counting_touch)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "auto",
            "session_id": session_id,
        })
        for _ in range(3):
            ws.send_bytes(b"\x00" * 40)

    assert len(touches) == 4  # 启动 1 次 + 每一帧说话


def test_idle_link_gets_a_heartbeat_before_the_device_times_out(monkeypatch):
    """固件「120 秒收不到服务端数据」就判通道超时：隔两分钟再唤醒会先重连，
    还会丢掉唤醒词文本。待机时定期发一条 session idle 把计时刷掉。"""
    _configure(monkeypatch)
    monkeypatch.setattr(device_ws_module, "HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(device_ws_module, "HEARTBEAT_QUIET_SECONDS", 0)
    monkeypatch.setattr(device_ws_module, "IDLE_AFTER_VOICE_SECONDS", 30)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        event = ws.receive_json()

    assert event["type"] == "session"
    assert event["state"] == "idle"
    assert event["session_id"] == session_id


def test_heartbeat_does_not_interrupt_a_link_with_fresh_traffic(monkeypatch):
    """链路刚有动静就别发心跳：设备在聆听态收到 idle 会被强行打断。"""
    fake = _configure(monkeypatch, stub="小马")
    monkeypatch.setattr(device_ws_module, "HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(device_ws_module, "HEARTBEAT_QUIET_SECONDS", 30)
    monkeypatch.setattr(device_ws_module, "IDLE_AFTER_VOICE_SECONDS", 30)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    assert not [event for event in events if event["type"] == "session"]
    assert fake.calls == []


def test_events_that_arrive_before_hello_are_replayed_in_order(monkeypatch):
    """重连时设备可能先把攒着的事件/音频发上来：握手后按原序补处理，别丢这一段。"""
    fake = _configure(monkeypatch, stub="小马")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        ws.send_json({"type": "listen", "state": "start", "session_id": "early"})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": "early"})
        session_id = _hello(ws)["session_id"]
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "在呢" in spoken
    assert fake.calls == []


def test_detect_is_a_wake_word_not_the_end_of_speech(monkeypatch):
    """真机上 `listen detect` 带的是唤醒词文本（「我醒了」），不是「我说完了」：
    它后面紧跟着 `start`，当成一轮会被立刻取消，于是既没应答也没回答。"""
    fake = _configure(monkeypatch, stub="今天天气怎么样")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "detect", "text": "小马",
            "session_id": session_id,
        })
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "在呢" in spoken
    assert fake.calls == []


def test_speaking_right_after_wake_skips_the_ack(monkeypatch):
    """D158：唤醒后立刻开口，就不该再插一句「在呢」——那句话会盖掉问句开头。

    电视/短视频那种「小马……然后一直说」的场景，走的就是这条路：不出声，
    交给这一轮验声纹。
    """
    fake = _configure(monkeypatch, stub="今天天气怎么样")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server, "_new_endpointer",
                        lambda **_kw: _FakeEndpointer(frames=3))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "detect", "text": "小马",
            "session_id": session_id,
        })
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        for _ in range(3):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "在呢" not in spoken
    assert fake.calls and fake.calls[0][0] == "今天天气怎么样"


def _speaker_setup(monkeypatch, stranger):
    """登记一个人，再给一个「不是他」的音色向量。"""
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "ignore")
    monkeypatch.setattr(server, "speaker_embedder",
                        _FakeEmbedder([0.0, 1.0] if stranger else [1.0, 0.0]))


def test_someone_else_saying_only_the_wake_word_gets_no_reply(monkeypatch):
    """D158：电视/短视频喊「小马」，只喊一句又没声纹——不该有「在呢」。

    这一句是从话筒收进来的（喊完唤醒词之后的音频），所以验得了。
    """
    recorder = _Recorder()
    # 延后窗口放大到 0.5 秒：让这一轮先开始，确定「开口了就不要再应答」这条
    _configure(monkeypatch, stub="小马", assistant=recorder, wake_ack_delay=0.5)
    _speaker_setup(monkeypatch, stranger=True)
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server, "_new_endpointer",
                        lambda **_kw: _FakeEndpointer(frames=10))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "detect", "text": "小马",
            "session_id": session_id,
        })
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        # 10 帧 = 0.6 秒，够 0.5 秒的声纹下限（真机「小马」也有这么久）
        for _ in range(10):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_idle(ws)

    assert recorder.calls == []
    # 只看有没有「真的出声」：回待机时那条空 tts stop 不算
    spoken = [e.get("text") for e in events
              if e.get("type") == "tts"
              and e.get("state") in ("start", "sentence_start")]
    assert spoken == []
    assert any(e.get("type") == "session" and e.get("state") == "idle"
               for e in events)


def test_the_family_saying_only_the_wake_word_is_acknowledged(monkeypatch):
    """反过来：家里人的声音，只喊一声「小马」也要有应答，别把人晾着。"""
    fake = _configure(monkeypatch, stub="小马")
    _speaker_setup(monkeypatch, stranger=False)
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server, "_new_endpointer",
                        lambda **_kw: _FakeEndpointer(frames=10))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "detect", "text": "小马",
            "session_id": session_id,
        })
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        for _ in range(10):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event.get("type") == "tts")
    assert "在呢" in spoken
    assert fake.calls == []


def test_the_voiceprint_floor_follows_the_configured_seconds():
    """0.5 秒是实测能分开的时长（D158）：别再按写死的 1 秒把短句放过去。"""
    short = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": ""},
        wake_words=("小马",), identify_seconds=0.5,
    )
    assert short.identify_frames == 8          # 500ms ÷ 60ms
    long_enough = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": ""},
        wake_words=("小马",),
    )
    assert long_enough.identify_frames == device_ws_module.MIN_IDENTIFY_FRAMES


def test_realtime_mode_ends_the_turn_by_voice_activity(monkeypatch):
    """AEC 开着时设备不发 stop：由服务端 VAD 判断这一轮说完了。"""
    fake = _configure(monkeypatch, stub="今天天气怎么样")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(
        server, "_new_endpointer", lambda **_kw: _FakeEndpointer(frames=3)
    )
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        for _ in range(3):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert fake.calls and fake.calls[0][0] == "今天天气怎么样"
    assert "交电费" in spoken


def test_realtime_mode_without_vad_falls_back_to_a_time_slice(monkeypatch):
    """没有 VAD 模型也不能让设备一直干说：攒够兜底时长就先识别这一轮。"""
    fake = _configure(monkeypatch, stub="今天天气怎么样")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server, "_new_endpointer", lambda **_kw: None)
    monkeypatch.setattr(device_ws_module, "REALTIME_FALLBACK_MS", 120)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        for _ in range(2):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_tts_stop(ws)

    assert fake.calls and fake.calls[0][0] == "今天天气怎么样"


def test_audio_during_our_own_playback_never_becomes_the_next_turn(monkeypatch):
    """realtime 下设备在播报时照样上行（而且整轮只发过一次 start）。那些帧是我们
    自己播出来的回声，不能攒成下一句——真机上表现为连着答了三遍「。」。"""
    fake = SlowAssistant()
    _configure(monkeypatch, stub="今天天气怎么样", assistant=fake)
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    endpointer = _FakeEndpointer(frames=1)
    monkeypatch.setattr(server, "_new_endpointer", lambda **_kw: endpointer)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        ws.send_bytes(b"\x00" * 40)  # 收尾 → 这一轮开始（卡在 assistant 里）
        time.sleep(0.2)
        for _ in range(4):
            ws.send_bytes(b"\x00" * 40)  # 播报期间的上行：必须丢掉
        fake.release.set()
        _events_until_tts_stop(ws)

    assert len(fake.calls) == 1
    # 一轮结束后收尾判断要归零，否则下一帧立刻又判「说完了」
    assert endpointer.resets >= 1


def test_punctuation_only_recognition_is_not_a_question(monkeypatch):
    """ASR 从噪声里挤出个「。」：不能拿去问模型，回一句没听清就够了。"""
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server.device_asr, "available", lambda: True)
    monkeypatch.setattr(server, "_device_transcribe", lambda frames: "。")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "没听清" in spoken
    assert fake.calls == []


def test_only_real_characters_count_as_heard_text():
    assert device_ws_module._has_content("今天天气怎么样")
    assert device_ws_module._has_content("PM2.5 是多少")
    assert not device_ws_module._has_content("。")
    assert not device_ws_module._has_content("，。？！ …")
    assert not device_ws_module._has_content("   ")


def test_take_sentences_keeps_the_unfinished_tail():
    assert device_ws_module.take_sentences("好的。明天") == (["好的。"], "明天")
    assert device_ws_module.take_sentences("好的") == ([], "好的")
    assert device_ws_module.take_sentences("") == ([], "")
    long_text = "字" * 70
    sentences, rest = device_ws_module.take_sentences(long_text)
    assert sentences and rest == "字" * 10


def test_streamed_reply_is_played_sentence_by_sentence():
    """流式回答：模型给一句，这边合成一句播一句，最后不重复。"""
    spoken = []
    calls = []

    async def audio(sentence):
        spoken.append(sentence)
        yield b"\x01"

    def ask(text, speaker=None, tools=None, execute=None, task_id=None,
            item_id=None, on_delta=None):
        calls.append(on_delta is not None)
        on_delta("第一句。")
        on_delta("第二句")
        return {"reply": "第一句。第二句。"}

    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), ask, stub_text="说话", speak_audio=audio,
    )
    session.session_id = "s-stream"

    async def main():
        session._event_loop = asyncio.get_running_loop()
        await session._run_turn()
        if session._idle_task is not None:
            session._idle_task.cancel()

    asyncio.run(main())

    assert calls == [True]
    assert spoken == ["第一句。", "第二句。"]
    kinds = [(event.get("type"), event.get("state"))
             for event in session.websocket.sent]
    assert kinds.count(("tts", "start")) == 1
    assert kinds.count(("tts", "stop")) == 1


def test_streaming_can_be_switched_off():
    """DEVICE_STREAM_REPLY=0 时退回整段播报，行为与以前一致。"""
    calls = []
    spoken = []

    async def audio(sentence):
        spoken.append(sentence)
        yield b"\x01"

    def ask(text, speaker=None, tools=None, execute=None, task_id=None,
            item_id=None, on_delta=None):
        calls.append(on_delta)
        return {"reply": "第一句。第二句。"}

    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), ask, stub_text="说话", speak_audio=audio,
        stream_reply=False,
    )
    session.session_id = "s-stream"

    async def main():
        session._event_loop = asyncio.get_running_loop()
        await session._run_turn()
        if session._idle_task is not None:
            session._idle_task.cancel()

    asyncio.run(main())

    assert calls == [None]
    assert spoken == ["第一句。", "第二句。"]


def test_tts_stop_waits_until_the_audio_is_almost_done():
    """发完包就发 tts stop 会把最后一句砍掉（真机：说一半停了）：
    设备收到 stop 就从「说话中」切「聆听中」。"""
    websocket = _FakeWebSocket()

    async def audio(sentence):
        for _ in range(10):
            yield b"\x09"

    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""}, speak_audio=audio,
    )
    session.session_id = "s"

    started = time.monotonic()
    asyncio.run(_speak_and_close(session, "你好。"))
    elapsed = time.monotonic() - started

    expected = 10 * device_ws_module.FRAME_MS / 1000.0 \
        + device_ws_module.TTS_STOP_MARGIN_SECONDS
    assert elapsed >= expected - 0.1
    assert websocket.sent[-1]["type"] == "tts"
    assert websocket.sent[-1]["state"] == "stop"


async def _speak_and_close(session, text):
    await session._speak(text)
    if session._idle_task is not None:
        session._idle_task.cancel()


def test_first_packet_starts_playback_without_waiting_for_the_whole_sentence():
    """首包一到就播：不再等整句合成完（改之前要等 1 秒以上才出第一个字）。"""
    websocket = _FakeWebSocket()
    finished = {}

    async def audio(sentence):
        yield b"\x01"
        await asyncio.sleep(0.5)
        yield b"\x02"
        finished["at"] = time.monotonic()

    session = device_ws_module.DeviceSession(
        websocket,
        lambda text, speaker=None, tools=None, execute=None, task_id=None,
        item_id=None, on_delta=None: {"reply": ""},
        speak_audio=audio,
    )
    session.session_id = "s"

    asyncio.run(_speak_and_close(session, "你好。"))

    started = [i for i, event in enumerate(websocket.sent)
               if event.get("state") == "start"]
    assert started and websocket.sent[started[0]]["type"] == "tts"
    assert websocket.audio == [b"\x01", b"\x02"]
    assert websocket.sent_at[started[0]] < finished["at"] - 0.3


def test_shouting_stop_during_playback_cuts_the_reply_off():
    """播报中喊「停」：立刻停，后面的句子不再下发。"""
    websocket = _FakeWebSocket()

    async def audio(sentence):
        for _ in range(20):
            yield b"\x09"
            await asyncio.sleep(0.01)

    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""},
        transcribe=lambda frames: "停", speak_audio=audio,
        barge_in=_FakeEndpointer(frames=1),
    )
    session.session_id = "s"

    async def scenario():
        speaking = asyncio.ensure_future(session._speak("第一句。第二句。"))
        await asyncio.sleep(0.4)                # 等第一句的包合成完、开始下发
        session._on_audio_frame(b"\x00" * 40)   # 播报中这一帧被 VAD 判成说话
        await asyncio.sleep(0.3)
        await speaking
        if session._barge_task is not None:
            await session._barge_task

    asyncio.run(scenario())

    subtitles = [payload["text"] for payload in websocket.sent
                 if payload.get("state") == "sentence_start"]
    assert subtitles == ["第一句。"]
    assert any(payload.get("state") == "stop" for payload in websocket.sent
               if payload["type"] == "tts")
    assert len(websocket.audio) < 40


def test_playback_audio_that_is_not_an_interrupt_keeps_playing():
    """扬声器漏音识别成「。」：不算喊停，继续念。"""
    websocket = _FakeWebSocket()

    async def audio(sentence):
        for _ in range(5):
            yield b"\x09"
            await asyncio.sleep(0.005)

    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""},
        transcribe=lambda frames: "。", speak_audio=audio,
        barge_in=_FakeEndpointer(frames=1),
    )
    session.session_id = "s"

    async def scenario():
        speaking = asyncio.ensure_future(session._speak("第一句。第二句。"))
        await asyncio.sleep(0.03)
        session._on_audio_frame(b"\x00" * 40)
        await asyncio.sleep(0.1)
        await speaking

    asyncio.run(scenario())

    subtitles = [payload["text"] for payload in websocket.sent
                 if payload.get("state") == "sentence_start"]
    assert subtitles == ["第一句。", "第二句。"]


def test_auto_mode_ends_the_turn_with_its_own_vad(monkeypatch):
    """auto 模式（AEC 关掉时固件报的）设备**从不发 stop**：真机上连唤两次，只上行
    音频、一句都没识别。所以「说完了」也要由服务端 VAD 判，不能等设备。"""
    fake = _configure(monkeypatch, stub="今天天气怎么样")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(
        server, "_new_endpointer", lambda **_kw: _FakeEndpointer(frames=3)
    )
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "start", "mode": "auto",
            "session_id": session_id,
        })
        for _ in range(3):
            ws.send_bytes(b"\x00" * 40)
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert fake.calls and fake.calls[0][0] == "今天天气怎么样"
    assert "交电费" in spoken


def test_device_stop_does_not_cancel_a_turn_our_vad_already_started():
    """auto 模式下设备也会发 stop（按 BOOT、或它自己的 VAD）。服务端 VAD 已经起了
    同一轮时再起一次，会把正在说的回复取消掉，或者空跑一句「没听清」。"""
    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": ""}, stub_text="",
    )
    session.session_id = "s"

    async def scenario():
        started = asyncio.ensure_future(asyncio.sleep(5))
        session._turn = started
        await session._handle({
            "type": "listen", "state": "stop", "session_id": "s",
        })
        assert not started.cancelled()
        started.cancel()

    asyncio.run(scenario())


def test_a_short_stop_that_already_ended_is_still_transcribed():
    """「停」只有 240ms、说完就静音：不能死等 400ms 的完整音节，否则永远不打断。

    2026-12-01 真机：200ms 就送识别只拿到半个音节，三声「停」被识成「行」。
    """
    websocket = _FakeWebSocket()

    class _Brief(_FakeEndpointer):
        @property
        def speaking(self):
            return False

        @property
        def speech_ms(self):
            return device_ws_module.BARGE_IN_MIN_SPEECH_MS

    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""},
        transcribe=lambda frames: "停",
        barge_in=_Brief(frames=1),
    )
    session.session_id = "s"
    session._rx_frames = 1

    async def scenario():
        session._feed_barge_in(b"\x00" * 40)
        if session._barge_task is not None:
            await session._barge_task

    asyncio.run(scenario())

    assert any(payload.get("state") == "stop" for payload in websocket.sent
               if payload["type"] == "tts")


def test_the_word_must_be_complete_before_transcribing():
    """还在说的时候要等够 400ms：200ms 那次只拿到半个音节。"""

    class _Speaking(_FakeEndpointer):
        @property
        def speaking(self):
            return True

        @property
        def speech_ms(self):
            return 240

    websocket = _FakeWebSocket()
    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""},
        transcribe=lambda frames: "停",
        barge_in=_Speaking(frames=1),
    )
    session.session_id = "s"

    session._feed_barge_in(b"\x00" * 40)

    assert session._barge_task is None


def test_single_syllable_stop_is_recognised_by_its_usual_mishearing():
    """单声「停」最容易被听成「平」「行」：很短的一声且只有一个字时照样认作喊停。"""
    assert device_ws_module._is_short_stop("平。", 360)
    assert device_ws_module._is_short_stop("行", 240)
    assert device_ws_module._is_short_stop("停", 480)
    # 长了就不是「短促一声」，别把正常说话里的字当喊停
    assert not device_ws_module._is_short_stop("行", 1200)
    assert not device_ws_module._is_short_stop("今天天气怎么样", 400)
    assert not device_ws_module._is_short_stop("。", 300)


def test_the_word_that_stopped_playback_is_not_a_new_question(monkeypatch):
    """喊停之后的尾音和回声不能变成下一轮（真机：刚停下又问了一句「停。」）。

    静默窗口过去以后要照常能听新问题，别把设备变聋。
    """
    monkeypatch.setattr(device_ws_module, "BARGE_IN_IGNORE_SECONDS", 0.05)
    websocket = _FakeWebSocket()
    session = device_ws_module.DeviceSession(
        websocket, lambda *a, **k: {"reply": ""}, stub_text="",
        transcribe=lambda frames: "停",
    )
    session.session_id = "s"
    session._realtime = True
    session._endpointer = _FakeEndpointer(frames=1)

    async def scenario():
        await session._stop_playback()
        session._on_audio_frame(b"\x00" * 40)
        assert session._turn is None

        await asyncio.sleep(0.1)           # 静默窗口过去
        session._on_audio_frame(b"\x00" * 40)
        assert session._turn is not None
        session._turn.cancel()

    asyncio.run(scenario())


def test_interrupt_words_are_recognised_but_not_their_negation():
    assert device_ws_module._is_interrupt("停")
    assert device_ws_module._is_interrupt("停下来")
    assert device_ws_module._is_interrupt("别说了。")
    assert device_ws_module._is_interrupt("不用了")
    assert not device_ws_module._is_interrupt("别停")
    assert not device_ws_module._is_interrupt("不要停")
    assert not device_ws_module._is_interrupt("今天天气怎么样")
    assert not device_ws_module._is_interrupt("。")


def test_reminder_is_spoken_and_keeps_listening_for_a_reply():
    """服务端主动播报：没有 stt、不进模型；念完**不马上回待机**，
    留一个话口让「办完了 / 扔了」接得上（真机 2026-11-30：刚播完就 idle，
    用户还没来得及回，麦克风已经关了）。"""
    websocket = _FakeWebSocket()
    session = device_ws_module.DeviceSession(
        websocket, lambda text, speaker=None, tools=None, execute=None, task_id=None, item_id=None, on_delta=None: {"reply": ""}, client_id="device:aa:bb",
    )
    session.session_id = "s-reminder"

    asyncio.run(session.speak_reminder("牛奶还有两天到期"))
    if session._idle_task is not None:
        session._idle_task.cancel()

    types = [payload.get("type") for payload in websocket.sent]
    assert types[0] == "llm"
    assert "tts" in types
    # 不再主动发 idle：聆听态留着，15 秒静音后由待机计时收尾
    assert not [payload for payload in websocket.sent
                if payload["type"] == "session"]
    assert not [payload for payload in websocket.sent if payload["type"] == "stt"]


def test_reminder_binds_the_next_turn_to_that_task():
    """提醒播完，下一句「完成了」要落到那条任务上，不再先 task_list 或猜。"""
    websocket = _FakeWebSocket()
    calls = []

    def ask(text, speaker=None, tools=None, execute=None, task_id=None,
            item_id=None, on_delta=None):
        calls.append((text, task_id, item_id))
        return {"type": "task", "action": "complete", "reply": "好，这条办完了。"}

    session = device_ws_module.DeviceSession(
        websocket, ask, client_id="device:aa:bb", stub_text="完成了",
    )
    session.session_id = "s-reminder"

    async def main():
        async def no_speak(text):
            return None

        async def no_standby():
            return None

        session._speak = no_speak
        session._go_standby = no_standby
        await session.speak_reminder("提醒：交电费。", task_id=7, task_title="交电费")
        await session._run_turn()
        if session._idle_task is not None:
            session._idle_task.cancel()

    asyncio.run(main())

    assert calls == [("完成了", 7, 0)]
    # 办完就解绑：下一句不该再被拉回这条任务
    assert session._reminder_ref is None


def test_item_reminder_binds_the_next_turn_to_that_item():
    """物品提醒同理：「扔了 / 喝完了」要落到刚提醒的那一件。"""
    websocket = _FakeWebSocket()
    calls = []

    def ask(text, speaker=None, tools=None, execute=None, task_id=None,
            item_id=None, on_delta=None):
        calls.append((text, task_id, item_id))
        return {"type": "chat", "action": "delete", "reply": "好，删掉了。"}

    session = device_ws_module.DeviceSession(
        websocket, ask, client_id="device:aa:bb", stub_text="扔了",
    )
    session.session_id = "s-reminder"

    async def main():
        async def no_speak(text):
            return None

        async def no_standby():
            return None

        session._speak = no_speak
        session._go_standby = no_standby
        await session.speak_reminder("牛奶还有两天到期。", item_id=3, item_name="牛奶")
        await session._run_turn()
        if session._idle_task is not None:
            session._idle_task.cancel()

    asyncio.run(main())

    assert calls == [("扔了", 0, 3)]
    assert session._reminder_ref is None


def test_stale_reminder_binding_is_dropped():
    """十分钟都没回，就别拿那条任务去套今天的话。"""
    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": ""},
    )
    session._bind_reminder(task_id=7, task_title="交电费")
    session._reminder_ref["at"] -= device_ws_module.REMINDER_BIND_SECONDS + 1

    assert session._reminder_ids() == (0, 0)
    assert session._reminder_ref is None


def test_reminder_without_a_reference_clears_the_old_binding():
    """设备事件（门锁）这类没有 id 的播报，不能顶着上一条任务的绑定。"""
    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": ""},
    )
    session._bind_reminder(task_id=7, task_title="交电费")

    session._bind_reminder()

    assert session._reminder_ids() == (0, 0)


def test_question_right_after_the_wake_word_is_still_answered(monkeypatch):
    """「小马，今天天气怎么样」一口气说完：应答还在念，问题也要接住，
    不能等应答念完再听（realtime 下设备不会再发 start）。"""
    fake = _configure(monkeypatch, stub="")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server.device_asr, "available", lambda: True)
    monkeypatch.setattr(server, "_device_transcribe",
                        lambda frames: "今天天气怎么样")
    monkeypatch.setattr(server, "_new_endpointer", lambda **_kw: _FakeEndpointer(frames=2))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({
            "type": "listen", "state": "detect", "text": "小马",
            "session_id": session_id,
        })
        ws.send_json({
            "type": "listen", "state": "start", "mode": "realtime",
            "session_id": session_id,
        })
        ws.send_bytes(b"\x00" * 40)
        ws.send_bytes(b"\x00" * 40)
        _events_until_tts_stop(ws)

    assert fake.calls and fake.calls[0][0] == "今天天气怎么样"


def test_recognised_voice_is_passed_with_the_turn(monkeypatch):
    """声纹认出是谁，就随这一轮交给 agent（只用来称呼，不作凭据）。"""

    class Recorder:
        def __init__(self):
            self.calls = []

        def process_text(self, text, client_id=None, **kwargs):
            self.calls.append((text, kwargs.get("speaker")))
            return {"type": "chat", "reply": "好。"}

    recorder = Recorder()
    _configure(monkeypatch, stub="今天天气怎么样", assistant=recorder)
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.5)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([1.0, 0.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        _events_until_tts_stop(ws)

    assert recorder.calls[0][1] == {"speaker_id": "峰哥", "name": "峰哥"}


def test_unknown_voice_is_passed_as_nobody(monkeypatch):
    class Recorder:
        def __init__(self):
            self.calls = []

        def process_text(self, text, client_id=None, **kwargs):
            self.calls.append((text, kwargs.get("speaker")))
            return {"type": "chat", "reply": "好。"}

    recorder = Recorder()
    _configure(monkeypatch, stub="今天天气怎么样", assistant=recorder)
    # answer = 旧行为：没认出来也照常回答（D110 之后默认是 ignore）
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "answer")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        _events_until_tts_stop(ws)

    assert recorder.calls[0][1] is None


def test_unknown_voice_is_ignored_without_answering(monkeypatch):
    """未登记的声音（电视/客人）默认不回答：不进模型、不出声，直接回待机。"""
    recorder = _Recorder()
    _configure(monkeypatch, stub="换做以前这可能是一个公司干几个月的项目",
               assistant=recorder)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "ignore")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        _send_frames(ws, session_id, 20)
        events = _events_until_idle(ws)

    assert recorder.calls == []
    assert any(e.get("type") == "session" and e.get("state") == "idle"
               for e in events)
    # 只把识别结果发到屏幕，不发 tts
    assert any(e.get("type") == "stt" for e in events)
    assert not any(e.get("type") == "tts" for e in events)


def test_unknown_voice_can_still_enroll(monkeypatch):
    """要先能登记声音才谈得上认人：「记住我的声音」不能被门槛挡住（D110）。"""
    recorder = _Recorder()
    _configure(monkeypatch, stub="记住我的声音，我叫小明", assistant=recorder)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "ignore")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        _send_frames(ws, session_id, 20)
        _events_until_tts_stop(ws)

    assert recorder.calls and recorder.calls[0][0] == "记住我的声音，我叫小明"


def test_unknown_voice_brief_mode_says_one_line(monkeypatch):
    """brief：回一句就停，不展开、不进模型。"""
    recorder = _Recorder()
    _configure(monkeypatch, stub="换做以前这可能是一个公司干几个月的项目",
               assistant=recorder)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "brief")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        _send_frames(ws, session_id, 20)
        events = _events_until_idle(ws)

    assert recorder.calls == []
    spoken = [e.get("text") for e in events if e.get("type") == "tts"
              and e.get("state") == "sentence_start"]
    assert spoken and "没听出是谁" in spoken[0]


def test_unknown_voice_still_answered_when_nobody_is_enrolled(monkeypatch):
    """一个人都没登记：认不出是必然的，ignore 不能把全家挡在外面。"""
    recorder = _Recorder()
    _configure(monkeypatch, stub="今天天气怎么样", assistant=recorder)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "ignore")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:")
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        _send_frames(ws, session_id, 20)
        _events_until_tts_stop(ws)

    assert recorder.calls and recorder.calls[0][0] == "今天天气怎么样"


def test_short_utterance_is_not_blocked_by_speaker_gate(monkeypatch):
    """不到 1 秒的「关灯」声纹算不准，不能因此把人挡掉（D88 已知风险）。"""
    recorder = _Recorder()
    _configure(monkeypatch, stub="关灯", assistant=recorder)
    monkeypatch.setattr(server, "DEVICE_UNKNOWN_SPEAKER", "ignore")
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:", threshold=0.9)
    store.enroll("峰哥", [1.0, 0.0])
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.0, 1.0]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        _send_frames(ws, session_id, 3)
        _events_until_tts_stop(ws)

    assert recorder.calls and recorder.calls[0][0] == "关灯"


def test_speaker_enroll_tool_saves_this_turns_voice(monkeypatch):
    """「记住我的声音，我叫爸爸」：模型调工具，会话层用这一轮的录音登记。"""

    class EnrollAssistant:
        def process_text(self, text, client_id=None, **kwargs):
            return {
                "type": "device_call", "reply": "",
                "device_call": {
                    "name": "speaker_enroll", "arguments": {"name": "爸爸"},
                },
            }

    _configure(monkeypatch, stub="记住我的声音，我叫爸爸", assistant=EnrollAssistant())
    monkeypatch.setattr(server.opus_codec, "available", lambda: False)
    store = server.Speakers(":memory:")
    monkeypatch.setattr(server, "speakers", store)
    monkeypatch.setattr(server, "speaker_embedder", _FakeEmbedder([0.3, 0.7]))
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "start", "session_id": session_id})
        ws.send_bytes(b"\x00" * 40)
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        _events_until_tts_stop(ws)

    assert store.count() == 1
    assert store.all()[0]["name"] == "爸爸"


def test_wake_word_is_acknowledged_not_treated_as_a_request(monkeypatch):
    """④：设备唤醒后把「小马」发上来，这是「我在听」，不是让模型回答「谁是小马」。"""
    fake = _configure(monkeypatch, stub="小马")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "在呢" in spoken
    assert fake.calls == []  # 没进模型


def test_wake_word_right_after_detect_is_not_acknowledged_twice():
    """detect 时已经答过「在呢」；用户紧接着又说了一声「小马」，不能再答一遍——
    第二次应答会把下一句的开头盖掉（真机 2026-11-30：「小马，今天有什么提醒」
    只到「有什么提醒？」）。"""
    def make():
        session = device_ws_module.DeviceSession(
            _FakeWebSocket(), lambda *a, **k: {"reply": ""}, stub_text="小马",
            wake_ack="在呢，你说。", wake_words=("小马",),
        )
        session.session_id = "s1"
        spoken = []

        async def record(text):
            spoken.append(text)

        session._speak = record
        return session, spoken

    session, spoken = make()
    session._acked_at = time.monotonic()
    asyncio.run(session._run_turn())
    assert spoken == []

    # 隔久了（不是紧接着的那一声）照常应答
    session, spoken = make()
    session._acked_at = time.monotonic() - 60
    asyncio.run(session._run_turn())
    assert spoken == ["在呢，你说。"]


def test_losing_terminal_swallows_the_turn(monkeypatch):
    """两台同时听到唤醒词：输的那台这一轮不识别、不回答，直接回待机（D100）。"""
    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": "不该说话"},
        stub_text="今天天气怎么样", wake_words=("小马",),
    )
    session.session_id = "s1"
    session._skip_turn_until = time.monotonic() + 8

    asyncio.run(session._run_turn())

    sent = session.websocket.sent
    assert sent and sent[-1]["type"] == "session"
    assert sent[-1]["state"] == "idle"
    # 只吞这一轮：标记清掉，下一轮照常
    assert session._skip_turn_until == 0.0


def test_echo_of_wake_ack_is_dropped():
    """唤醒应答被麦克风收回来（真机「在呢，你说。」）：不当提问、不回 stt。

    这一天真机上它白跑了一轮模型：识别成用户提问 → 回复 → 用户真正的问题又
    把那一轮打断，听起来就是「答一半、等很久」。
    """
    calls = []

    def ask(*args, **kwargs):
        calls.append(args)
        return {"reply": "不该答"}

    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), ask, stub_text="在呢，你说。", wake_words=("小马",),
    )
    session.session_id = "s1"
    session._spoken_text = device_ws_module._normalize_speech("在呢，你说。")
    session._spoken_at = time.monotonic()

    asyncio.run(session._run_turn())

    assert calls == []
    assert not [event for event in session.websocket.sent if event["type"] == "stt"]


def test_short_confirmation_is_not_mistaken_for_echo():
    """「好」「对」这种短确认会被包含在很多回复里：不能当成回声丢掉。"""
    calls = []

    def ask(*args, **kwargs):
        calls.append(args)
        return {"reply": "好嘞，改到明天。"}

    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), ask, stub_text="好", wake_words=("小马",),
    )
    session.session_id = "s1"
    session._spoken_text = device_ws_module._normalize_speech(
        "好，明天下午三点提醒你交电费。")
    session._spoken_at = time.monotonic()

    asyncio.run(session._run_turn())

    assert len(calls) == 1


def test_echo_window_expires():
    """念完过一会儿，同样的话就是用户真的在说，不是回声。"""
    calls = []

    def ask(*args, **kwargs):
        calls.append(args)
        return {"reply": "好的。"}

    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), ask, stub_text="在呢你说", wake_words=("小马",),
    )
    session.session_id = "s1"
    session._spoken_text = device_ws_module._normalize_speech("在呢，你说。")
    session._spoken_at = time.monotonic() - 60

    asyncio.run(session._run_turn())

    assert len(calls) == 1


def test_mute_expires_so_the_terminal_is_not_deaf(monkeypatch):
    """抢答窗口过了还没开口，说明人不在它跟前：不能一直压着。"""
    session = device_ws_module.DeviceSession(
        _FakeWebSocket(), lambda *a, **k: {"reply": "好"},
        stub_text="今天天气怎么样", wake_words=("小马",),
    )
    session.session_id = "s1"
    session._skip_turn_until = time.monotonic() - 1     # 已经过期

    asyncio.run(session._run_turn())

    assert session.websocket.sent[0]["type"] == "stt"


def test_wake_word_with_punctuation_still_matches(monkeypatch):
    fake = _configure(monkeypatch, stub="小马小马？")
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        event = ws.receive_json()

    assert event["type"] == "stt"
    assert fake.calls == []


def test_exit_intent_speaks_goodbye_then_goes_idle(monkeypatch):
    """④：说「我睡了」→ 念完告别回待机（连接不关，提醒还能到）。"""

    class ExitAssistant:
        def __init__(self):
            self.kwargs = None

        def process_text(self, text, client_id=None, **kwargs):
            self.kwargs = kwargs
            return {
                "type": "device_call", "reply": "",
                "device_call": {
                    "name": "handle_exit_intent",
                    "arguments": {"say_goodbye": "好，晚安。"},
                },
            }

    fake = _configure(monkeypatch, stub="我睡了", assistant=ExitAssistant())
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events = _events_until_tts_stop(ws)
        idle = ws.receive_json()

    spoken = "".join(event.get("text", "") for event in events
                     if event["type"] == "tts")
    assert "晚安" in spoken
    assert idle["type"] == "session"
    assert idle["state"] == "idle"
    # 结束会话的工具有交给模型（不然它根本不知道能「结束」）
    tools = fake.kwargs.get("extra_tools") or []
    assert [tool["function"]["name"] for tool in tools] == [
        "handle_exit_intent", "speaker_enroll",
    ]


def test_audio_frames_are_sent_between_tts_events(monkeypatch):
    """阶段③：每句字幕后面跟着这包的 Opus 数据，最后才是 tts stop。"""
    _configure(monkeypatch, stub="明天提醒我交电费")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)

    async def fake_audio(sentence):
        yield b"\x01\x02" * 10

    monkeypatch.setattr(server, "_device_speak_audio", fake_audio)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        assert ws.receive_json()["type"] == "stt"
        assert ws.receive_json()["type"] == "llm"
        assert ws.receive_json()["state"] == "start"
        assert ws.receive_json()["state"] == "sentence_start"
        assert ws.receive_bytes() == b"\x01\x02" * 10
        assert ws.receive_json()["state"] == "stop"


def test_next_sentence_is_synthesized_while_the_previous_one_is_sent(monkeypatch):
    """阶段③的体验优化：预合成要重叠，不然四句话就是串行等四遍 edge-tts。"""
    events = []

    async def timed_audio(sentence):
        events.append(("start", sentence))
        await asyncio.sleep(0.05)
        events.append(("end", sentence))
        yield b"\x09"

    class MultiSentenceAssistant:
        def __init__(self):
            self.calls = []

        def process_text(self, text, client_id=None, **kwargs):
            self.calls.append((text, client_id))
            return {"type": "chat", "reply": "好。明天下午三点。还有别的吗？"}

    _configure(monkeypatch, stub="提醒我交电费", assistant=MultiSentenceAssistant())
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)
    monkeypatch.setattr(server, "_device_speak_audio", timed_audio)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        events_seen = []
        while True:
            message = ws.receive()
            if message.get("text"):
                payload = json.loads(message["text"])
                events_seen.append(payload)
                if payload.get("type") == "tts" and payload.get("state") == "stop":
                    break

    # 第二句在第一句结束前就开工了（串行实现里 start-B 必然在 end-A 之后）
    assert events.index(("start", "明天下午三点。")) < events.index(("end", "好。"))
    # 但下发顺序仍然是原句序
    starts = [event["text"] for event in events_seen
              if event.get("state") == "sentence_start"]
    assert starts == ["好。", "明天下午三点。", "还有别的吗？"]


def test_audio_failure_degrades_to_subtitles(monkeypatch):
    """TTS/编码挂了也要把 tts stop 发出去，别让设备一直停在「说话中」。"""
    _configure(monkeypatch, stub="明天提醒我交电费")
    monkeypatch.setattr(server.opus_codec, "available", lambda: True)

    async def broken_audio(sentence):
        raise RuntimeError("edge-tts 抽风")
        yield b""  # pragma: no cover

    monkeypatch.setattr(server, "_device_speak_audio", broken_audio)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        ws.receive_json()  # stt
        ws.receive_json()  # llm
        ws.receive_json()  # tts start
        ws.receive_json()  # sentence_start
        stop = ws.receive_json()

    assert stop["type"] == "tts"
    assert stop["state"] == "stop"


def test_abort_stops_the_turn_before_the_reply_is_spoken(monkeypatch):
    slow = SlowAssistant()
    _configure(monkeypatch, stub="讲个很长的故事", assistant=slow)
    client = TestClient(server.app)

    with client.websocket_connect("/xiaozhi/v1/", headers=_device_headers()) as ws:
        session_id = _hello(ws)["session_id"]
        ws.send_json({"type": "listen", "state": "stop", "session_id": session_id})
        assert ws.receive_json()["type"] == "stt"
        ws.send_json({"type": "abort", "session_id": session_id})
        event = ws.receive_json()
        slow.release.set()

    assert event["type"] == "tts"
    assert event["state"] == "stop"


def test_wrong_token_is_rejected(monkeypatch):
    _configure(monkeypatch)
    client = TestClient(server.app)

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/xiaozhi/v1/", headers=_device_headers(token="wrong")
        ) as ws:
            ws.receive_json()


def test_ws_is_closed_when_device_features_are_disabled(monkeypatch):
    _configure(monkeypatch, token="")
    client = TestClient(server.app)

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/xiaozhi/v1/") as ws:
            ws.receive_json()
