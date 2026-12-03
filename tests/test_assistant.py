import json
from datetime import date, timedelta

from agent import wording
from agent.clarify import Clarifier
from assistant import Assistant
from domain.facts import Facts
from domain.store import AgentStore
from domain.tasks import Tasks
from items import Items
from memory import Memory


class FakeLLM:
    """默认返回一句闲聊；记录收到的 messages 供断言。"""

    def __init__(self, reply="好的"):
        self.reply = reply
        self.calls = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(list(messages))
        return _stop_reply(self.reply)


class ScriptedLLM:
    """按预设顺序返回响应，用于模拟工具调用回合。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.tools_seen = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(list(messages))
        self.tools_seen.append([t["function"]["name"] for t in tools])
        return self.responses.pop(0)


class FailingLLM:
    def __init__(self, error=None):
        self.error = error or RuntimeError("boom")

    def chat_with_tools(self, messages, tools, **kwargs):
        raise self.error


class StreamingLLM:
    """决策轮调工具，回答轮按片段流式给；记录每轮用的是哪条路。"""

    def __init__(self, tool_reply=None, answer="", deltas=None):
        self.tool_reply = tool_reply or _stop_reply(answer)
        self.answer = answer or "好的"
        self.deltas = list(deltas or [])
        self.rounds = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.rounds.append("tools")
        return self.tool_reply

    def chat_with_tools_stream(self, messages, tools, on_delta=None, **kwargs):
        self.rounds.append("stream")
        for delta in self.deltas:
            if on_delta is not None:
                on_delta(delta)
        return _stop_reply(self.answer)


def _future_day(offset=10):
    """测试用的「若干天后」：别写死日期，跑在什么日子都要成立。"""
    return (date.today() + timedelta(days=offset)).isoformat()


def _future_spoken(offset=10):
    day = date.today() + timedelta(days=offset)
    weekdays = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    return "%d月%d日（%s）" % (day.month, day.day, weekdays[day.weekday()])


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


def _tool_call_reply(name, arguments, call_id="call-1"):
    return {
        "choices": [{
            "message": {
                "content": "",
                "tool_calls": [{
                    "id": call_id,
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }],
            },
            "finish_reason": "tool_calls",
        }]
    }


def _stop_reply(content):
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def test_research_loop_exhausted_says_no_source():
    llm = ScriptedLLM([_tool_call_reply("web_search", {"query": "上海 限行"})])
    assistant = make_assistant(llm=llm)
    assistant.max_agent_loops = 1

    result = assistant.process_text("上海限行吗", "test-research-loop")

    assert "没找到能确认的官方原文" in result["reply"]
    assert "绕晕" not in result["reply"]


def test_decision_llm_used_only_on_first_turn():
    """第一轮换模型：决策轮用它，工具结果回来那轮用回答模型。"""
    decision = ScriptedLLM([_tool_call_reply("task_list", {})])
    answer = FakeLLM("现在没有待办提醒。")
    assistant = make_assistant(llm=answer)
    assistant.decision_llm = decision
    assistant.process_text("我有哪些提醒", "test-decision-llm")
    assert len(decision.calls) == 1
    assert len(answer.calls) == 1
    # 回答轮看得到工具结果，决策轮看不到
    assert not any(m.get("role") == "tool" for m in decision.calls[0])
    assert any(m.get("role") == "tool" for m in answer.calls[0])


def test_no_decision_llm_keeps_single_model():
    answer = FakeLLM("好")
    assistant = make_assistant(llm=answer)
    assert assistant.decision_llm is None
    assistant.process_text("你好", "test-single-model")
    assert len(answer.calls) == 1


def test_home_city_reads_from_facts_and_ignores_other_households():
    """D55：用户说过的城市存在 facts，天气与看板共用这一条。"""
    assistant = make_assistant()
    assistant.facts.store("爸妈家", "所在城市", "青岛")
    assert assistant._home_city() == ""

    assistant.facts.store("家", "所在城市", "杭州")
    assert assistant._home_city() == "杭州"


def test_fact_store_home_city_feeds_weather():
    """用户说「我家在杭州」→ fact_store 落库 → 天气立刻用杭州（不用重启）。"""
    assistant = make_assistant()

    assistant._run_tool_by_name(
        "fact_store", {"subject": "家", "predicate": "所在城市", "value": "杭州"}
    )

    assert assistant._home_city() == "杭州"
    assert assistant.weather.city_for() == "杭州"


def test_weather_tool_registered_before_city_is_known():
    """城市是运行时才说的：工具不能等重启才注册，否则说完城市还是查不了。"""
    assistant = make_assistant()
    names = [item["schema"]["function"]["name"] for item in assistant.tools]
    assert "weather_query" in names


def test_tool_metadata():
    assert Assistant._tool_metadata(["item_search", "time_now"]) == ("items", "search")
    assert Assistant._tool_metadata(["memory_store"]) == ("memory", "store")
    assert Assistant._tool_metadata([]) == ("chat", "chat")


def test_session_ttl_and_limit():
    assistant = make_assistant()
    assistant.session_ttl_seconds = 0
    assistant._record_turn("old", "hello", "hi")
    assert assistant.get_history("old") == []

    assistant.session_ttl_seconds = 3600
    assistant.max_sessions = 1
    assistant._record_turn("first", "a", "b")
    assistant._record_turn("second", "c", "d")
    assert assistant.get_history("first") == []
    assert assistant.get_history("second") == [("c", "d")]
    assistant._record_turn("", "ignored", "ignored")
    assert "" not in assistant.sessions


def test_empty_result_has_structured_metadata():
    result = make_assistant().process_text("")
    assert result["type"] == "chat"
    assert result["domain"] == "chat"
    assert result["action"] == "chat"
    assert result["used_tools"] == []


def test_agent_loop_injects_session_history():
    """多轮上下文：同 client_id 的历史轮次要进 agent 的 messages。"""
    assistant = make_assistant()
    assistant._record_turn("c1", "我买了酸奶", "已记录")

    assistant.process_text("那牛奶呢", client_id="c1")

    messages = assistant.llm.calls[-1]
    pairs = [(m["role"], m["content"]) for m in messages]
    assert ("user", "我买了酸奶") in pairs
    assert ("assistant", "已记录") in pairs
    # 本轮问题必须排在最后
    assert messages[-1] == {"role": "user", "content": "那牛奶呢"}
    # 系统提示在最前
    assert messages[0]["role"] == "system"


def test_agent_loop_without_client_id_has_no_history():
    """无 client_id 时退化为单轮：messages 只有 system + 本轮。"""
    assistant = make_assistant()
    assistant._record_turn("c1", "我买了酸奶", "已记录")

    assistant.process_text("你好")

    messages = assistant.llm.calls[-1]
    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert messages[1] == {"role": "user", "content": "你好"}


def test_context_messages_clips_long_history():
    assistant = make_assistant()
    assistant.session_context_max_chars = 4
    assistant._record_turn("c1", "很长的用户输入文本", "很长的助手回复内容")
    messages = assistant._context_messages("c1")
    assert messages[0]["content"] == "很长的用…"
    assert messages[1]["content"] == "很长的助…"


def test_context_messages_injects_configured_turns():
    """注入轮数按配置走（本机 8）：只带最近 8 轮，早的滚出去。"""
    assistant = make_assistant()
    assistant.session_context_turns = 8
    for index in range(1, 11):
        assistant._record_turn("c1", "第%d句" % index, "回%d" % index)

    messages = assistant._context_messages("c1")

    assert len(messages) == 16          # 8 轮 × (user + assistant)
    assert messages[0] == {"role": "user", "content": "第3句"}
    assert messages[-1] == {"role": "assistant", "content": "回10"}


def test_agent_loop_returns_record_summary():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply(
            "memory_store",
            {"text": "明天买电池", "summary": "明天买电池"},
        ),
        _stop_reply("记住了"),
    ]))
    result = assistant.process_text("明天买电池")

    assert result["type"] == "record"
    assert result["reply"] == "记住了"
    assert result["summary"] == "明天买电池"


def test_agent_loop_write_uses_second_round():
    """写操作之后仍交给模型组织回话：宁慢一点，不让模板代替理解。"""
    llm = ScriptedLLM([
        _tool_call_reply("item_add",
                         {"name": "牛奶", "expiry_date": _future_day()}),
        _stop_reply("记好了，牛奶快过期了"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("%s牛奶过期" % _future_spoken())

    assert len(llm.calls) == 2
    # 回复里没提到日期，回显会先补一句正确的
    assert result["reply"].endswith("记好了，牛奶快过期了")
    assert _future_spoken() in result["reply"]
    assert assistant.items.count() == 1


def test_agent_loop_query_still_uses_a_second_round():
    """读操作没有模板句，仍要模型组织回答。"""
    llm = ScriptedLLM([
        _tool_call_reply("item_list", {}),
        _stop_reply("清单里没有东西"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("我记了哪些东西")

    assert len(llm.calls) == 2
    assert result["reply"] == "清单里没有东西"


def test_agent_loop_mixed_write_and_query_uses_second_round():
    llm = ScriptedLLM([
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1", "type": "function",
                            "function": {
                                "name": "item_add",
                                "arguments": json.dumps(
                                    {"name": "牛奶", "expiry_date": _future_day()},
                                    ensure_ascii=False,
                                ),
                            },
                        },
                        {
                            "id": "c2", "type": "function",
                            "function": {"name": "item_list", "arguments": "{}"},
                        },
                    ],
                },
                "finish_reason": "tool_calls",
            }]
        },
        _stop_reply("记好了，清单里现在有牛奶"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("%s牛奶过期，顺便看看清单" % _future_spoken())

    assert len(llm.calls) == 2
    # 回复里没提到日期，回显会先补一句正确的
    assert result["reply"].endswith("记好了，清单里现在有牛奶")
    assert _future_spoken() in result["reply"]


def test_agent_loop_failed_write_still_asks_the_model():
    """没写进去时不能让模板冒充成功。"""
    llm = ScriptedLLM([
        _tool_call_reply("item_add", {"name": "", "expiry_date": "2026-12-02"}),
        _stop_reply("这次没记上，物品名是空的"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("12月2日牛奶过期")

    assert len(llm.calls) == 2
    assert result["reply"] == "这次没记上，物品名是空的"
    assert assistant.items.count() == 0


def test_invented_summary_is_replaced_by_user_words():
    """模型把「明天」算成「8月9日」：记忆照记，摘要退回原话。"""
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply(
            "memory_store",
            {"text": "明天买电池", "summary": "8月9日买电池"},
        ),
        _stop_reply("记住了"),
    ]))
    result = assistant.process_text("明天买电池")

    rows = assistant.memory.list_all()
    assert len(rows) == 1
    assert rows[0]["summary"] == "明天买电池"
    assert "8月9日" not in rows[0]["summary"]
    assert result["summary"] == "明天买电池"
    assert "8月9日" not in result["reply"]


def test_agent_loop_returns_task_record():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply(
            "task_add",
            {"type": "custom", "title": "买电池", "due_at": "2026-11-10"},
        ),
        _stop_reply("记下了"),
    ]))

    result = assistant.process_text("11月10日提醒我买电池")

    assert result["type"] == "record"
    assert result["domain"] == "tasks"
    assert result["summary"] == "买电池"
    assert assistant.tasks.count() == 1


def test_agent_loop_item_add_is_record():
    """物品写入也要是 record：网页与统计按 type 分卡片，缺了会被当成闲聊。"""
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("item_add", {"name": "牛奶", "expiry_date": "2026-11-25"}),
        _stop_reply("记好了"),
    ]))

    result = assistant.process_text("牛奶11月25日过期")

    assert result["type"] == "record"
    assert result["domain"] == "items"


def test_agent_loop_returns_task_complete():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("task_list", {}),
        _tool_call_reply("task_complete", {"task_id": 1}, call_id="call-2"),
        _stop_reply("完成了"),
    ]))
    assistant.tasks.add("交电费", "2026-11-08")

    result = assistant.process_text("电费交了")

    assert result["type"] == "chat"
    assert result["domain"] == "tasks"
    assert result["action"] == "complete"
    assert assistant.tasks.list_all()[0]["status"] == "done"


def test_agent_loop_returns_task_list_query():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("task_list", {}),
        _stop_reply("你有一个任务"),
    ]))

    result = assistant.process_text("我有哪些提醒")

    assert result["type"] == "query"
    assert result["domain"] == "tasks"
    assert result["action"] == "list"


def test_assistant_asks_property_before_bill():
    assistant = make_assistant()
    assistant.clarifier.store.add_entity("property", "自己家")
    assistant.clarifier.store.add_entity("property", "爸妈家")

    result = assistant.process_text("明天要交电费", client_id="c1")

    assert result["type"] == "clarify"
    assert "自己家" in result["reply"]
    assert "爸妈家" in result["reply"]
    assert result["pending_action"]["missing_slot"] == "property"

    result2 = assistant.process_text("爸妈家", client_id="c1")

    assert result2["type"] == "chat"
    assert assistant.llm.calls[-1][-1] == {
        "role": "user",
        "content": "爸妈家，明天要交电费",
    }


def test_agent_loop_returns_search_memories():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("memory_search", {"keywords": "酸奶 过期"}),
        _stop_reply("酸奶8月5号过期"),
    ]))
    assistant.memory.store("酸奶8月5号过期", "酸奶8月5号过期")

    result = assistant.process_text("酸奶什么时候过期")

    assert result["type"] == "query"
    assert result["memories"]
    assert "酸奶" in result["memories"][0]


def test_agent_loop_degrades_when_llm_fails():
    result = make_assistant(FailingLLM()).process_text("你好")

    assert result["type"] == "chat"
    assert result["domain"] == "chat"
    assert result["action"] == "chat"
    assert result["used_tools"] == []
    assert "抱歉" in result["reply"]


def test_assistant_delete_requires_confirmation():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("memory_delete", {"keywords": "酸奶"}),
    ]))
    assistant.memory.store("酸奶8月5号过期", "酸奶过期")

    result = assistant.process_text("忘掉酸奶", client_id="c1")

    assert result["type"] == "confirm"
    assert "确认删除" in result["reply"]
    assert assistant.memory.count() == 1

    result2 = assistant.process_text("确认", client_id="c1")

    assert result2["type"] == "delete"
    assert len(result2["deleted"]) == 1
    assert assistant.memory.count() == 0


def test_assistant_item_delete_requires_confirmation():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("item_delete", {"name": "牛奶"}),
        _stop_reply("好的"),
    ]))
    assistant.items.add("蒙牛牛奶")

    result = assistant.process_text("删掉牛奶", client_id="c1")

    assert result["type"] == "confirm"
    assert assistant.items.count() == 1

    result2 = assistant.process_text("确认", client_id="c1")

    assert result2["type"] == "chat"
    assert assistant.items.count() == 0


def test_dangerous_shell_command_asks_before_running():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("run_shell", {"command": "rm -rf /data/work/x"}),
    ]))

    result = assistant.process_text("把 work 清一下", client_id="c1")

    assert result["type"] == "confirm"
    assert "rm -rf /data/work/x" in result["reply"]
    pending = assistant.confirmations.get_pending("c1")
    assert pending["action_type"] == "run_shell"


def test_safe_shell_command_does_not_ask(monkeypatch):
    """普通命令不该多一轮确认（语音里每句话都是几秒）。"""
    from adapters import shell as shell_mod

    ran = {}

    def fake_run(command, timeout=None, cwd=""):
        ran["command"] = command
        return {"returncode": 0, "stdout": "ok", "stderr": ""}

    monkeypatch.setattr(shell_mod, "run", fake_run)
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("run_shell", {"command": "ls /data/work"}),
        _stop_reply("看完了"),
    ]))

    result = assistant.process_text("看看 work 里有什么", client_id="c1")

    assert result["type"] == "chat"
    assert ran["command"] == "ls /data/work"


def test_agent_loop_reports_unknown_tool_without_crashing():
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply("no_such_tool", {}),
        _stop_reply("好的"),
    ]))
    result = assistant.process_text("你好")

    assert result["reply"] == "好的"
    tool_messages = [
        m["content"] for m in assistant.llm.calls[-1] if m.get("role") == "tool"
    ]
    assert tool_messages == ["错误：未知工具 no_such_tool"]


def test_fact_update_tool_result_carries_the_invalidated_value():
    """事实被覆盖时，「原值已失效」要进模型上下文，否则它会以为旧值还有效。"""
    assistant = make_assistant(ScriptedLLM([
        _tool_call_reply(
            "fact_store",
            {"subject": "牛奶", "predicate": "品牌", "value": "伊利"},
        ),
        _stop_reply("牛奶现在是伊利，原来的蒙牛已经失效了"),
    ]))
    assistant.facts.store("牛奶", "品牌", "蒙牛")

    result = assistant.process_text("牛奶现在是伊利的")

    tool_messages = [
        m["content"] for m in assistant.llm.calls[-1] if m.get("role") == "tool"
    ]
    assert any("原值 蒙牛 已失效" in content for content in tool_messages)
    assert "伊利" in result["reply"]


def test_empty_query_question_is_appended():
    """按错词查空了：换成固定问句，而不是顺着错词下结论。"""
    llm = ScriptedLLM([
        _tool_call_reply("family_search", {"query": "寄东西"}),
        _stop_reply("没查到寄东西的信息"),
    ])
    assistant = make_assistant(llm)
    assistant._tools_by_name["family_search"] = (
        lambda **kwargs: "（没有找到相关记录）"
    )

    result = assistant.process_text("我寄了哪些东西")

    assert result["reply"] == wording.EMPTY_QUERY_REPLY
    assert len(llm.calls) == 1  # 空结果不再花一轮生成


def test_empty_query_replaces_a_wrong_followup_question():
    """模型自己追问「寄给谁」也算顺着错词走：一样换掉。"""
    llm = ScriptedLLM([
        _tool_call_reply("memory_search", {"keywords": "寄东西"}),
        _stop_reply("没查到。你寄的是什么，寄给谁？"),
    ])
    assistant = make_assistant(llm)
    assistant._tools_by_name["memory_search"] = lambda **kwargs: "（没有相关记忆）"

    result = assistant.process_text("我寄了哪些东西")

    assert result["reply"] == wording.EMPTY_QUERY_REPLY
    assert len(llm.calls) == 1  # 空结果不再花一轮生成


def test_empty_list_does_not_trigger_the_question():
    """清单类（task_list）本来就没有关键词，不该被当成听错。"""
    llm = ScriptedLLM([
        _tool_call_reply("task_list", {}),
        _stop_reply("你现在没有待办"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("我有哪些提醒")

    assert result["reply"] == "你现在没有待办"


# ---------- 摄像头（2026-11-23） ----------

def test_camera_tool_hidden_without_device():
    """网页/CLI 没有摄像头：schema 里不给这个工具，模型就没机会说「看到了」。"""
    llm = ScriptedLLM([_stop_reply("好的")])
    assistant = make_assistant(llm)

    assistant.process_text("你好")

    assert "camera_look" not in llm.tools_seen[0]


def test_camera_tool_offered_on_device():
    llm = ScriptedLLM([_stop_reply("好的")])
    assistant = make_assistant(llm)

    assistant.process_text("你好", device_camera=True)

    assert "camera_look" in llm.tools_seen[0]


def test_camera_look_becomes_device_call():
    """带摄像头时，「看看」不执行也不写库，而是把拍照交给调用方。"""
    llm = ScriptedLLM([_tool_call_reply("camera_look", {"question": "桌上有什么"})])
    assistant = make_assistant(llm)

    result = assistant.process_text("看看桌上有什么", "xiaozhi", device_camera=True)

    assert result["type"] == "device_call"
    assert result["reply"] == ""
    assert result["device_call"] == {
        "name": "self.camera.take_photo",
        "arguments": {"question": "桌上有什么"},
    }
    assert assistant.memory.count() == 0
    assert len(llm.calls) == 1  # 不再花一轮组织回话，照片结果由设备直接播报


def test_camera_look_falls_back_to_user_words():
    """模型没给 question 时用原话，别让设备拍完却问了个空问题。"""
    llm = ScriptedLLM([_tool_call_reply("camera_look", {})])
    assistant = make_assistant(llm)

    result = assistant.process_text("看看冰箱里还有牛奶吗", "xiaozhi", device_camera=True)

    assert result["device_call"]["arguments"]["question"] == "看看冰箱里还有牛奶吗"


EXIT_INTENT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "handle_exit_intent",
        "description": "当用户想结束对话或需要退出系统时调用",
        "parameters": {
            "type": "object",
            "properties": {"say_goodbye": {"type": "string"}},
            "required": ["say_goodbye"],
        },
    },
}


def test_passthrough_tool_goes_back_to_caller():
    """小智服务端自己的插件（结束会话）不在本机执行，原样交回调用方。"""
    llm = ScriptedLLM([
        _tool_call_reply("handle_exit_intent", {"say_goodbye": "好的，再见"}),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("再见", "xiaozhi",
                                    extra_tools=[EXIT_INTENT_SCHEMA])

    assert "handle_exit_intent" in llm.tools_seen[0]
    # 模型不会自己想到「结束会话」要调工具，系统提示里点了一句
    assert "handle_exit_intent" in llm.calls[0][0]["content"]
    assert result["type"] == "device_call"
    assert result["reply"] == ""
    assert result["device_call"] == {
        "name": "handle_exit_intent",
        "arguments": {"say_goodbye": "好的，再见"},
    }
    assert len(llm.calls) == 1  # 服务端执行工具后自己会说告别语，不再花一轮


DEVICE_CAMERA_SCHEMA = {
    "type": "function",
    "function": {
        "name": "self_camera_take_photo",
        "description": "take a photo and explain it",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
}


def test_device_tool_is_executed_in_the_loop_and_the_model_answers():
    """设备工具（MCP 透传，D96 ④）当场执行：结果作为工具返回，模型据此组织回答。"""
    llm = ScriptedLLM([
        _tool_call_reply("self_camera_take_photo", {"question": "桌上有什么"}),
        _stop_reply("桌上有一只白杯子。"),
    ])
    assistant = make_assistant(llm)
    calls = []

    def execute(name, args):
        calls.append((name, args))
        return "白色的马克杯，旁边有一本书。"

    result = assistant.process_text(
        "看看桌上有什么", "device:aa",
        extra_tools=[DEVICE_CAMERA_SCHEMA],
        device_execute=execute,
        device_tool_names={"self_camera_take_photo"},
    )

    assert calls == [("self_camera_take_photo", {"question": "桌上有什么"})]
    assert result["type"] == "chat"
    assert result["reply"] == "桌上有一只白杯子。"
    assert result["used_tools"] == ["self_camera_take_photo"]
    tool_messages = [m for m in llm.calls[1] if m.get("role") == "tool"]
    assert tool_messages and "白色的马克杯" in tool_messages[0]["content"]


def test_device_tool_failure_is_handed_back_instead_of_raising():
    """设备执行失败要如实成为工具结果，让模型说没拍到，而不是抛出去断掉这一轮。"""
    llm = ScriptedLLM([
        _tool_call_reply("self_camera_take_photo", {"question": "看看"}),
        _stop_reply("这次没拍成，等一下再试？"),
    ])
    assistant = make_assistant(llm)

    def execute(name, args):
        raise RuntimeError("设备没有响应")

    result = assistant.process_text(
        "看看有什么", "device:aa",
        extra_tools=[DEVICE_CAMERA_SCHEMA],
        device_execute=execute,
        device_tool_names={"self_camera_take_photo"},
    )

    assert result["reply"] == "这次没拍成，等一下再试？"
    tool_messages = [m for m in llm.calls[1] if m.get("role") == "tool"]
    assert "设备没有响应" in tool_messages[0]["content"]


def test_item_reminder_note_points_at_that_item():
    """物品提醒绑定的那一件要写进上下文：「扔了」不用先 item_list。"""
    llm = ScriptedLLM([_stop_reply("好，我把牛奶记着了。")])
    assistant = make_assistant(llm)
    item = assistant.items.add("牛奶", "2026-12-02")

    assistant.process_text("扔了", "device:aa", item_id=item["id"])

    joined = "\n".join(str(m.get("content")) for m in llm.calls[0])
    assert "当前物品：#%d" % item["id"] in joined
    assert "item_delete" in joined
    assert "牛奶" in joined


def test_item_reminder_note_when_the_item_is_gone():
    llm = ScriptedLLM([_stop_reply("这件已经不在清单里了。")])
    assistant = make_assistant(llm)

    assistant.process_text("扔了", "device:aa", item_id=999)

    joined = "\n".join(str(m.get("content")) for m in llm.calls[0])
    assert "已经不在清单里" in joined


def test_device_streaming_starts_after_the_read_tool_round():
    """B 方案：设备只从第二轮开始流（第一轮可能边说边调写工具）。"""
    llm = StreamingLLM(
        tool_reply=_tool_call_reply("task_list", {}),
        answer="现在没有待办提醒。",
        deltas=["现在没有", "待办提醒。"],
    )
    assistant = make_assistant(llm)
    seen = []

    result = assistant.process_text(
        "我有哪些提醒", "device:aa",
        on_delta=seen.append, stream_from_round=1,
    )

    assert llm.rounds == ["tools", "stream"]
    assert "".join(seen) == "现在没有待办提醒。"
    assert result["reply"] == "现在没有待办提醒。"


def test_device_streaming_never_starts_on_the_decision_round():
    """第一轮哪怕直接给了回答也不流：同一条消息里可能跟着写工具。"""
    llm = StreamingLLM(answer="今天天气不错。", deltas=["今天天气不错。"])
    assistant = make_assistant(llm)
    seen = []

    assistant.process_text(
        "今天怎么样", "device:aa", on_delta=seen.append, stream_from_round=1,
    )

    assert llm.rounds == ["tools"]
    assert seen == []


def test_streaming_holds_back_an_unsourced_long_number():
    """没有出处的六位以上数字不流出去，等最终校验统一处理。"""
    llm = StreamingLLM(
        tool_reply=_tool_call_reply("task_list", {}),
        answer="电费户号是 12345678。",
        deltas=["电费户号是 ", "12345678。"],
    )
    assistant = make_assistant(llm)
    seen = []

    assistant.process_text(
        "户号多少", "device:aa", on_delta=seen.append, stream_from_round=1,
    )

    assert "12345678" not in "".join(seen)


def test_streaming_allows_a_number_that_is_in_the_evidence():
    """用户自己说的号码有出处，照常流（天气温度这类工具给的数也一样）。"""
    llm = StreamingLLM(
        tool_reply=_tool_call_reply("task_list", {}),
        answer="你的户号是 12345678。",
        deltas=["你的户号是 12345678。"],
    )
    assistant = make_assistant(llm)
    seen = []

    assistant.process_text(
        "我的户号 12345678 对吧", "device:aa",
        on_delta=seen.append, stream_from_round=1,
    )

    assert "12345678" in "".join(seen)


def test_web_streaming_still_starts_on_the_first_round():
    """默认 stream_from_round=0：网页/旧接口的第一轮流式不变。"""
    llm = StreamingLLM(answer="好的。", deltas=["好的。"])
    assistant = make_assistant(llm)
    seen = []

    assistant.process_text("你好", "web:1", on_delta=seen.append)

    assert llm.rounds == ["stream"]
    assert "".join(seen) == "好的。"


def test_passthrough_tool_without_an_executor_still_goes_to_the_caller():
    """给了执行器但不在设备工具名单里（结束会话、登记声纹）仍交回会话层。"""
    llm = ScriptedLLM([
        _tool_call_reply("handle_exit_intent", {"say_goodbye": "好"}),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text(
        "再见", "device:aa",
        extra_tools=[EXIT_INTENT_SCHEMA, DEVICE_CAMERA_SCHEMA],
        device_execute=lambda name, args: "不该执行",
        device_tool_names={"self_camera_take_photo"},
    )

    assert result["type"] == "device_call"
    assert result["device_call"]["name"] == "handle_exit_intent"


def test_camera_look_without_device_says_it_cannot():
    llm = ScriptedLLM([
        _tool_call_reply("camera_look", {"question": "桌上有什么"}),
        _stop_reply("这个入口看不到画面。"),
    ])
    assistant = make_assistant(llm)

    result = assistant.process_text("看看桌上有什么")

    assert result["type"] == "chat"
    assert "camera_look" in result["used_tools"]
    assert result["reply"] == "这个入口看不到画面。"


class VisionLLM:
    def __init__(self, reply="左边是个红色的方块。", error=None):
        self.reply = reply
        self.error = error
        self.messages = None

    def chat(self, messages, **kwargs):
        self.messages = messages
        if self.error:
            raise self.error
        return _stop_reply(self.reply)


def test_describe_image_passes_image_to_model():
    llm = VisionLLM("桌上有一盒牛奶。")
    assistant = make_assistant(llm)

    reply = assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AAAA"])

    assert reply == "桌上有一盒牛奶。"
    parts = llm.messages[1]["content"]
    assert parts[0] == {"type": "text", "text": "桌上有什么"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64,AAAA"
    assert assistant.memory.count() == 0  # 画面不进记忆


def test_describe_image_keeps_two_images_at_most():
    llm = VisionLLM()
    assistant = make_assistant(llm)

    assistant.describe_image("看看", ["data:image/jpeg;base64,A"] * 5)

    assert len(llm.messages[1]["content"]) == 3  # 文本 + 两张图


def test_describe_image_degrades_on_error():
    """看图失败要老实说没看清，不能编一句「看到了」。"""
    assistant = make_assistant(VisionLLM(error=RuntimeError("gateway down")))

    reply = assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AAAA"])

    assert "没看清" in reply


class ObservationLLM:
    """同时扮演看图（chat）和 agent（chat_with_tools）。"""

    def __init__(self, vision_reply="桌上有一盒牛奶。", reply="是伊利的。", error=None):
        self.vision_reply = vision_reply
        self.reply = reply
        self.error = error
        self.calls = []
        self.vision_calls = 0

    def chat(self, messages, **kwargs):
        self.vision_calls += 1
        if self.error:
            raise self.error
        return _stop_reply(self.vision_reply)

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(list(messages))
        return _stop_reply(self.reply)


def test_vision_description_is_used_in_follow_up():
    """拍完接着问，要把刚才看到的带进这一轮，而不是再拍一张。"""
    llm = ObservationLLM()
    assistant = make_assistant(llm)

    assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AA"])
    assistant.process_text("那是什么牌子的", "xiaozhi", device_camera=True)

    messages = llm.calls[-1]
    assert any("桌上有一盒牛奶" in str(m.get("content") or "")
               for m in messages if m.get("role") == "system")
    assert llm.vision_calls == 1  # 没有重新拍


def test_vision_description_expires():
    llm = ObservationLLM()
    assistant = make_assistant(llm)
    assistant.vision_context_seconds = 0

    assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AA"])
    assistant.process_text("那是什么牌子的", "xiaozhi", device_camera=True)

    messages = llm.calls[-1]
    assert not any("桌上有一盒牛奶" in str(m.get("content") or "") for m in messages)


def test_failed_vision_leaves_no_observation():
    llm = ObservationLLM(error=RuntimeError("boom"))
    assistant = make_assistant(llm)

    assert "没看清" in assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AA"])
    assistant.process_text("那是什么牌子的", "xiaozhi", device_camera=True)

    messages = llm.calls[-1]
    assert not any("刚才摄像头看到" in str(m.get("content") or "") for m in messages)


def test_vision_observation_is_per_client():
    """一个客户端的画面不该被另一个客户端拿来回答。"""
    llm = ObservationLLM()
    assistant = make_assistant(llm)

    assistant.describe_image("桌上有什么", ["data:image/jpeg;base64,AA"], client_id="xiaozhi")
    assistant.process_text("那是什么牌子的", "cli")

    messages = llm.calls[-1]
    assert not any("刚才摄像头看到" in str(m.get("content") or "") for m in messages)


# ---------- 任务上下文（点提醒进来） ----------

def test_bound_task_is_told_to_the_model():
    """点开提醒后，「完成了」要指向那条任务，不用先 task_list。"""
    llm = FakeLLM("好，这条完成了")
    assistant = make_assistant(llm)
    task = assistant.tasks.add("交电费", due_at="2026-11-24T09:00:00", type="bill")

    assistant.process_text("完成了", "web", task_id=task["id"])

    notes = [
        str(m.get("content") or "")
        for m in llm.calls[0] if m.get("role") == "system"
    ]
    joined = "\n".join(notes)
    assert "当前任务：#%d" % task["id"] in joined
    assert "task_id=%d" % task["id"] in joined
    assert "不要先 task_list" in joined


def test_bound_task_lets_the_model_complete_without_listing():
    llm = ScriptedLLM([
        _tool_call_reply("task_complete", {"task_id": 1}),
        _stop_reply("交电费这条完成了"),
    ])
    assistant = make_assistant(llm)
    task = assistant.tasks.add("交电费", due_at="2026-11-24T09:00:00", type="bill")

    result = assistant.process_text("完成了", "web", task_id=task["id"])

    assert result["used_tools"] == ["task_complete"]
    assert assistant.tasks.get(task["id"])["status"] == "done"


def test_missing_bound_task_is_flagged_not_guessed():
    """旧通知点进来，任务已经没了：要说清楚，不拿别的任务顶。"""
    llm = FakeLLM("这条提醒已经不在了")
    assistant = make_assistant(llm)

    assistant.process_text("完成了", "web", task_id=9999)

    notes = [
        str(m.get("content") or "")
        for m in llm.calls[0] if m.get("role") == "system"
    ]
    joined = "\n".join(notes)
    assert "9999" in joined
    assert "已经不存在" in joined


def test_task_context_only_applies_to_that_turn():
    """绑定只在这一轮注入，不能留在历史里带偏下一句。"""
    llm = FakeLLM("好的")
    assistant = make_assistant(llm)
    task = assistant.tasks.add("交电费", due_at="2026-11-24T09:00:00", type="bill")

    assistant.process_text("完成了", "web", task_id=task["id"])
    assistant.process_text("今天天气怎么样", "web")

    notes = [
        str(m.get("content") or "")
        for m in llm.calls[-1] if m.get("role") == "system"
    ]
    assert not any("task_id=%d" % task["id"] in text for text in notes)


class FakeHome:
    """只关心一件事：这套网关让不让控制设备。"""

    def __init__(self, control_enabled):
        self.control_enabled = control_enabled

    def query(self, keyword=""):
        return ""

    def control(self, device, action, value=None):
        return ""


def test_system_prompt_follows_whether_control_is_allowed():
    """能控制时说「还不能控制」等于自己把工具藏起来（真踩过）。"""
    allowed = Assistant(
        memory=Memory(":memory:"), items=Items(":memory:"), llm=FakeLLM(),
        tasks=Tasks(":memory:"), facts=Facts(":memory:"), home=FakeHome(True),
    )
    prompt = allowed._system_prompt()
    assert "home_control" in prompt
    assert "还不能控制" not in prompt

    readonly = Assistant(
        memory=Memory(":memory:"), items=Items(":memory:"), llm=FakeLLM(),
        tasks=Tasks(":memory:"), facts=Facts(":memory:"), home=FakeHome(False),
    )
    prompt = readonly._system_prompt()
    assert "还不能控制" in prompt
    assert "home_control" not in prompt


def test_system_prompt_today_includes_weekday():
    """系统的「今天」要带星期。

    只给日期时模型自己算星期：2026-12-01（周二）真机答成了「周一」。
    """
    from datetime import date, datetime

    from agent import wording

    prompt = make_assistant()._system_prompt()
    assert datetime.now().strftime("%Y年%m月%d日") in prompt
    assert wording.weekday_cn(date.today()) in prompt


def test_system_prompt_without_home_has_no_device_lines():
    prompt = make_assistant()._system_prompt()

    assert "home_query" not in prompt
    assert "home_control" not in prompt


class ChatLLM:
    """只实现 chat()：提醒措辞不走工具。"""

    def __init__(self, reply="", error=None):
        self.reply = reply
        self.error = error
        self.messages = []

    def chat(self, messages, **kwargs):
        self.messages.append(list(messages))
        if self.error:
            raise self.error
        return _stop_reply(self.reply)


def test_reminder_sentence_uses_model_wording():
    llm = ChatLLM("交电费的时间到了，现在交还是晚点再说？")
    assistant = make_assistant(llm)

    text = assistant.reminder_sentence(
        "事项：交电费\n今天到期", "提醒：交电费 今天到期", must_include="交电费",
    )

    assert text == "交电费的时间到了，现在交还是晚点再说？"


def test_reminder_sentence_falls_back_when_title_missing():
    """模型把「交电费」换成别的事，宁可念模板。"""
    llm = ChatLLM("水费该交了啊。")
    assistant = make_assistant(llm)

    text = assistant.reminder_sentence(
        "事项：交电费\n今天到期", "提醒：交电费 今天到期", must_include="交电费",
    )

    assert text == "提醒：交电费 今天到期"


def test_reminder_sentence_falls_back_on_llm_error():
    assistant = make_assistant(ChatLLM(error=RuntimeError("boom")))

    text = assistant.reminder_sentence(
        "事项：交电费\n今天到期", "提醒：交电费 今天到期", must_include="交电费",
    )

    assert text == "提醒：交电费 今天到期"


def test_reminder_sentence_soft_mode_switches_prompt():
    """软提醒的晚间兜底用另一套语气：像忽然想起来，不是到点播报。"""
    llm = ChatLLM("对了，取快递别忘了。")
    assistant = make_assistant(llm)

    text = assistant.reminder_sentence(
        "事项：取快递\n今天到期", "提醒：取快递 今天到期",
        must_include="取快递", soft=True,
    )

    assert text == "对了，取快递别忘了。"
    assert llm.messages[0][0]["content"] == assistant.SOFT_REMINDER_PROMPT


def test_soft_reminder_note_lists_today_with_id_and_date():
    assistant = make_assistant()
    task = assistant.tasks.add("取快递", date.today().isoformat(), mode="soft")

    note = assistant._soft_reminder_note()

    assert "任务 #%d" % task["id"] in note
    assert "取快递" in note
    assert "今天到期" in note
    assert "别硬提" in note
    # 日期型 due_at 在库里也带 T00:00:00，不能念成「凌晨0点」
    assert "凌晨" not in note


def test_soft_reminder_note_overdue_task_uses_chinese_date():
    assistant = make_assistant()
    yesterday = date.today() - timedelta(days=1)
    assistant.tasks.add("交电费", yesterday.isoformat(), type="bill", mode="soft")

    note = assistant._soft_reminder_note()

    assert "%d月%d日" % (yesterday.month, yesterday.day) in note
    assert "逾期 1 天" in note


def test_soft_reminder_note_skips_timely_tasks():
    assistant = make_assistant()
    assistant.tasks.add("吃药", date.today().isoformat() + "T08:00")

    assert assistant._soft_reminder_note() == ""


def test_soft_reminder_note_includes_reminded_timely_task():
    """准点提醒响过一遍、还挂着没办的，也要进上下文——
    不然问「今天有什么提醒」时模型只看得到软提醒那一条（2026-11-30 真机）。"""
    assistant = make_assistant()
    assistant.tasks.add("取快递", (date.today() - timedelta(days=5)).isoformat())
    assistant.tasks.claim_due_reminders(days=3, cooldown_hours=0)

    note = assistant._soft_reminder_note()

    assert "取快递" in note
    assert "已提醒过" in note


def test_soft_reminder_note_includes_expiring_items():
    assistant = make_assistant()
    assistant.items.add("牛奶", date.today().isoformat())

    assert "牛奶" in assistant._soft_reminder_note()


def test_soft_reminder_note_skips_long_expired_items():
    """过期太久的旧账不该每轮在耳边念。"""
    assistant = make_assistant()
    assistant.items.add("老酸奶", (date.today() - timedelta(days=30)).isoformat())

    assert assistant._soft_reminder_note() == ""


def test_soft_reminder_note_is_injected_after_history_before_user_text():
    llm = FakeLLM("好")
    assistant = make_assistant(llm)
    assistant.tasks.add("取快递", date.today().isoformat(), mode="soft")

    assistant.process_text("今天天气怎么样", client_id="c1")

    messages = llm.calls[0]
    assert messages[-1]["role"] == "user"
    index = [
        i for i, m in enumerate(messages)
        if m["role"] == "system" and "取快递" in str(m.get("content"))
    ][0]
    assert index == len(messages) - 2


def test_soft_reminder_note_not_in_other_clients_history():
    """注入只在这一轮上下文，不写进会话历史（下一轮重新算）。"""
    llm = FakeLLM("好")
    assistant = make_assistant(llm)
    assistant.tasks.add("取快递", date.today().isoformat(), mode="soft")

    assistant.process_text("你好", client_id="c1")
    turns = assistant.sessions["c1"]["turns"]

    assert all("软提醒" not in str(turn) for turn in turns)


def test_speaker_note_is_a_hint_only_for_this_turn():
    """声纹认出来的人给一句称呼线索（D88），但**不写进会话历史**。"""
    llm = FakeLLM("好")
    assistant = make_assistant(llm)

    assistant.process_text("今天几号", client_id="mcp:spk-feng",
                           speaker={"speaker_id": "spk-feng", "name": "峰哥"})
    systems = [m["content"] for m in llm.calls[0] if m["role"] == "system"]
    assert any("峰哥" in text for text in systems), systems

    assert all("峰哥" not in str(turn)
               for turn in assistant.sessions["mcp:spk-feng"]["turns"])

    llm.calls.clear()
    assistant.process_text("明天呢", client_id="mcp:spk-feng")
    assert not any("峰哥" in (m.get("content") or "") for m in llm.calls[0])


def test_speaker_note_needs_a_name_and_never_authorizes():
    assistant = make_assistant()
    assert assistant._speaker_note(None) == ""
    assert assistant._speaker_note({"speaker_id": "spk-1"}) == ""
    assert assistant._speaker_note({"name": "  "}) == ""

    note = assistant._speaker_note({"speaker_id": "spk-1", "name": "峰哥"})
    assert "峰哥" in note
    assert "确认" in note and "身份" in note
