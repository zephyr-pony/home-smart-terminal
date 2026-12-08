"""本地第一轮路由（D137）：只提前决定调哪个工具，不绕过任何护栏。"""

import json

from adapters import local_router
from agent.clarify import Clarifier
from assistant import Assistant
from domain.facts import Facts
from domain.store import AgentStore
from domain.tasks import Tasks
from items import Items
from memory import Memory


class FakeLLM:
    def __init__(self, reply="好的"):
        self.reply = reply
        self.calls = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(list(messages))
        return {"choices": [{"message": {"content": self.reply},
                             "finish_reason": "stop"}]}


class FakeRouter:
    def __init__(self, pick):
        self.pick = pick
        self.seen = []
        self.extras = []
        self.contexts = []

    def decide(self, text, schemas, allow_extra=(), context="",
               task_note="", task_tools=()):
        self.seen.append((text, [s["function"]["name"] for s in schemas]))
        self.extras.append(set(allow_extra or ()))
        # 记下「清单是在哪一步给的」：None 表示这一轮没要清单
        self.contexts.append(task_note if task_note else "")
        return self.pick


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def make_assistant(llm=None):
    items = Items(":memory:")
    clarifier = Clarifier(store=AgentStore(":memory:"), items=items)
    return Assistant(
        memory=Memory(":memory:"),
        items=items,
        llm=llm or FakeLLM(),
        clarifier=clarifier,
        tasks=Tasks(":memory:"),
        facts=Facts(":memory:"),
    )


def test_lean_schema_matches_training_shape():
    schema = {"type": "function", "function": {
        "name": "task_add",
        "description": "创建账单、日程或自定义提醒。用户说'明天交电费'时用。",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "任务标题，很长很长的说明"},
            "due_at": {"type": "string", "description": "时间"},
        }, "required": ["title"]},
    }}
    lean = local_router.lean_schema(schema)
    fn = lean["function"]
    assert fn["name"] == "task_add"
    assert fn["description"].startswith("创建账单")
    assert len(fn["description"]) <= 41
    # 参数只留名字/类型，描述不能带进去（训练时就是这样）
    assert fn["parameters"]["properties"]["title"] == {"type": "string"}
    assert fn["parameters"]["required"] == ["title"]


def test_parse_call_accepts_tool_calls_and_xml():
    name, args = local_router.parse_call({"tool_calls": [{"function": {
        "name": "item_add", "arguments": json.dumps({"name": "牛奶"})}}]})
    assert (name, args) == ("item_add", {"name": "牛奶"})

    xml = '<function name="time_now"><param name="tz">Asia/Shanghai</param></function>'
    assert local_router.parse_call({"content": xml}) == ("time_now", {"tz": "Asia/Shanghai"})


def test_decide_filters_unknown_tools_and_survives_failure():
    router = local_router.LocalRouter(
        "http://x", {"time_now"}, post=lambda *a, **k: FakeResponse({
            "choices": [{"message": {"tool_calls": [{"function": {
                "name": "time_now", "arguments": "{}"}}]}}]}))
    assert router.decide("现在几点", [{"type": "function", "function": {
        "name": "time_now", "description": "现在几点", "parameters": {}}}])["name"] == "time_now"

    # 模型给了白名单以外的工具：不采纳，回落云端
    router2 = local_router.LocalRouter(
        "http://x", {"time_now"}, post=lambda *a, **k: FakeResponse({
            "choices": [{"message": {"tool_calls": [{"function": {
                "name": "run_shell", "arguments": "{}"}}]}}]}))
    assert router2.decide("跑个命令", []) is None

    def boom(*args, **kwargs):
        raise TimeoutError("boom")

    router3 = local_router.LocalRouter("http://x", {"time_now"}, post=boom)
    assert router3.decide("现在几点", [{"type": "function", "function": {
        "name": "time_now", "parameters": {}}}]) is None
    assert "TimeoutError" in router3.last_error


def test_assistant_uses_local_call_and_still_asks_llm_once():
    llm = FakeLLM("现在九点。")
    assistant = make_assistant(llm=llm)
    assistant.local_router = FakeRouter(
        {"name": "time_now", "arguments": {}, "seconds": 0.05})
    result = assistant.process_text("现在几点了", client_id="t-local")
    assert "time_now" in result["used_tools"]
    # 决策轮被本地接管，云端只组织了一次回答
    assert len(llm.calls) == 1
    assert assistant.local_router.seen


def test_router_skipped_when_task_context_present():
    llm = FakeLLM("办完了。")
    assistant = make_assistant(llm=llm)
    router = FakeRouter({"name": "task_list", "arguments": {}})
    assistant.local_router = router
    assistant.process_text("完成了", client_id="t-task", task_id=9999)
    assert router.seen == []


def test_router_none_falls_back_to_cloud():
    llm = FakeLLM("在呢。")
    assistant = make_assistant(llm=llm)
    router = FakeRouter(None)
    assistant.local_router = router
    result = assistant.process_text("在吗", client_id="t-fallback")
    assert router.seen, "应该先问过本地路由"
    assert llm.calls, "决定不了时要回落到云端"
    assert result["reply"] == "在呢。"

def test_device_tools_reach_the_router():
    """设备语音这条链路以前一次都没用到本地路由（2026-12-07 查日志发现）。

    两个原因叠在一起：
    ① 它每轮都带 `extra_tools`（结束会话/登记声纹/设备工具），旧判据是
       「`passthrough_names` 非空就跳过」；
    ② 它没绑提醒时传的是 `task_id=0`（不是 None），旧判据 `task_id is None`
       会把 0 当成「点开了第 0 条提醒」，同样跳过。
    现在设备工具要能交给它挑，但 `handle_exit_intent` 必须挡在候选名单外
    （实测 26 句里它会把 10 句闲聊判成「结束会话」）。
    """
    llm = FakeLLM("音量调好了。")
    assistant = make_assistant(llm=llm)
    router = FakeRouter({"name": "self_audio_speaker_set_volume",
                         "arguments": {"volume": 50}})
    assistant.local_router = router

    def fn(name):
        return {"type": "function", "function": {
            "name": name, "parameters": {"type": "object", "properties": {}}}}

    device_tools = [fn("self_audio_speaker_set_volume"),
                    fn("self_camera_take_photo")]
    assistant.process_text(
        "声音大一点", client_id="t-device",
        task_id=0, item_id=0,          # 设备真实传的就是 0
        extra_tools=[fn("speaker_enroll")] + device_tools,
        device_tool_names={t["function"]["name"] for t in device_tools},
    )
    assert router.seen, "设备链路必须能用到本地路由"
    allowed = router.extras[0]
    assert "self_audio_speaker_set_volume" in allowed
    assert "self_camera_take_photo" in allowed
    # 登记声纹交给它没问题（实测认得准）
    assert "speaker_enroll" in allowed
    # 结束会话不给：听错一句就把对话关了
    assert "handle_exit_intent" not in allowed


def test_exit_intent_is_never_a_router_candidate():
    """带 `handle_exit_intent` 的轮次**仍然**用本地路由，但这个工具不给它。

    2B 在 26 句常见话里把「昨晚睡得不好」「我回来了」「太吵了」「晚安」都判成
    结束会话——听错一句就把对话关了。它不在候选里时这些句子被判成「不调工具」，
    回落云端由大模型决定，正好是我们想要的行为。
    """
    llm = FakeLLM("晚安峰哥。")
    assistant = make_assistant(llm=llm)
    router = FakeRouter(None)
    assistant.local_router = router
    assistant.process_text(
        "我睡了", client_id="t-exit",
        extra_tools=[{"type": "function", "function": {
            "name": "handle_exit_intent",
            "parameters": {"type": "object", "properties": {}}}}],
    )
    assert router.seen, "这一轮仍该先问本地路由"
    assert "handle_exit_intent" not in router.extras[0]


def test_router_skipped_for_unknown_passthrough_tools():
    """别人的插件（非设备工具）仍然整轮排除：小模型没见过的工具别让它乱点。"""
    llm = FakeLLM("好的。")
    assistant = make_assistant(llm=llm)
    router = FakeRouter({"name": "time_now", "arguments": {}})
    assistant.local_router = router
    assistant.process_text(
        "今天几号", client_id="t-plugin",
        extra_tools=[{"type": "function", "function": {
            "name": "someone_else_tool", "parameters": {"type": "object",
                                                        "properties": {}}}}],
    )
    assert router.seen == []


def test_failure_opens_cooldown_breaker():
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        raise TimeoutError("down")

    router = local_router.LocalRouter("http://x", {"time_now"}, post=boom, cooldown=60)
    schema = [{"type": "function", "function": {"name": "time_now", "parameters": {}}}]
    assert router.decide("现在几点", schema) is None
    assert router.decide("现在几点", schema) is None
    # 第二次不再发请求：服务没开时不能每条消息都白等一个 timeout
    assert len(calls) == 1
