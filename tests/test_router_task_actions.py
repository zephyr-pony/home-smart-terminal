"""把「完成/改期/取消/改任务」交给本地路由（D153）。

这 4 个工具都要 `task_id`，而路由只看得到用户这一句话。两件事都要验：
① 清单喂进去之后它选得对；② 选歪了（id 不存在 / 已完成）护栏必须拦住，
不能把别的提醒标成完成。
"""
import json

from adapters import local_router
from agent.guard import guard_write_args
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
        self.seen_tools = []

    def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(list(messages))
        self.seen_tools.append([t["function"]["name"] for t in tools])
        return {"choices": [{"message": {"content": self.reply},
                             "finish_reason": "stop"}]}


class FakeRouter:
    """记录收到的 context 和候选，返回预设结果。"""

    def __init__(self, pick):
        self.pick = pick
        self.calls = []

    def decide(self, text, schemas, allow_extra=(), context=""):
        self.calls.append({
            "text": text,
            "context": context,
            "allow": set(allow_extra or ()),
            "names": [s["function"]["name"] for s in schemas],
        })
        return self.pick


def make_assistant(llm=None):
    store = AgentStore(":memory:")
    items = Items(":memory:")
    return Assistant(
        memory=Memory(":memory:"), llm=llm or FakeLLM(), items=items,
        clarifier=Clarifier(store=store, items=items),
        tasks=Tasks(":memory:"), facts=Facts(":memory:"),
    )


def test_task_note_lists_only_active_tasks():
    """清单只给「还挂着」的，办完/取消的不喂——否则模型会去动已完成的。"""
    assistant = make_assistant()
    done = assistant.tasks.add("交电费", "2026-11-22T15:00:00", "bill")
    assistant.tasks.complete(done["id"])
    alive = assistant.tasks.add("取快递", "2026-12-10T15:00:00", "custom")

    note = assistant._router_tasks_note()
    assert "#%d" % alive["id"] in note
    assert "#%d" % done["id"] not in note
    assert "取快递" in note


def test_task_note_empty_when_nothing_pending():
    assistant = make_assistant()
    assert assistant._router_tasks_note() == ""


def test_router_gets_task_list_as_context():
    assistant = make_assistant()
    task = assistant.tasks.add("交电费", "2026-12-10T15:00:00", "bill")
    router = FakeRouter({"name": "task_complete", "arguments": {"task_id": task["id"]}})
    assistant.local_router = router

    result = assistant.process_text("电费交了", client_id="t-note")
    assert router.calls, "应该问过本地路由"
    context = router.calls[0]["context"]
    assert "#%d" % task["id"] in context
    assert "交电费" in context
    assert result["used_tools"] == ["task_complete"]
    assert assistant.tasks.get(task["id"])["status"] == "done"


def test_guard_blocks_unknown_task_id():
    """2B 猜了个不存在的 id：整次不执行，不能落到别的记录上。"""
    assistant = make_assistant()
    real = assistant.tasks.add("取快递", "2026-12-10T15:00:00", "custom")

    args, blocked = guard_write_args(
        "task_complete", {"task_id": 99999}, "电费交了", tasks=assistant.tasks)
    assert blocked, "不存在的 id 必须拦下"
    assert "99999" in blocked
    # 真的那条没被动
    assert assistant.tasks.get(real["id"])["status"] == "pending"


def test_guard_blocks_completing_done_task():
    assistant = make_assistant()
    task = assistant.tasks.add("交电费", "2026-11-22T15:00:00", "bill")
    assistant.tasks.complete(task["id"])

    _args, blocked = guard_write_args(
        "task_complete", {"task_id": task["id"]}, "电费交了", tasks=assistant.tasks)
    assert blocked
    assert "已经完成" in blocked or "取消" in blocked


def test_guard_blocks_bad_task_id_type():
    assistant = make_assistant()
    _args, blocked = guard_write_args(
        "task_complete", {"task_id": "不是数字"}, "电费交了", tasks=assistant.tasks)
    assert blocked


def test_guard_blocks_wrong_task_by_title():
    """「物业费交了」被 2B 判成交电费 #38 完成——标题不沾边必须拦下（D153 实测）。"""
    assistant = make_assistant()
    task = assistant.tasks.add("交电费", "2026-12-10T15:00:00", "bill")

    _args, blocked = guard_write_args(
        "task_complete", {"task_id": task["id"]}, "物业费交了", tasks=assistant.tasks)
    assert blocked, "标题对不上必须拦下"
    assert "交电费" in blocked
    assert assistant.tasks.get(task["id"])["status"] == "pending"


def test_guard_allows_title_match():
    assistant = make_assistant()
    task = assistant.tasks.add("交电费", "2026-12-10T15:00:00", "bill")

    args, blocked = guard_write_args(
        "task_complete", {"task_id": task["id"]}, "电费交了", tasks=assistant.tasks)
    assert blocked is None
    assert args["task_id"] == task["id"]


def test_guard_skips_title_check_for_bound_task():
    """刚播报的那条提醒，用户只回「办完了」——标题不在原话里也要放行。"""
    assistant = make_assistant()
    task = assistant.tasks.add("交电费", "2026-12-10T15:00:00", "bill")

    _args, blocked = guard_write_args(
        "task_complete", {"task_id": task["id"]}, "办完了",
        tasks=assistant.tasks, bound_task_id=task["id"])
    assert blocked is None


def test_guard_still_blocks_other_task_when_one_is_bound():
    """绑了 A 条时去动 B 条，标题又对不上——仍然拦。"""
    assistant = make_assistant()
    bound = assistant.tasks.add("交电费", "2026-12-10T15:00:00", "bill")
    other = assistant.tasks.add("取快递", "2026-12-11T15:00:00", "custom")

    _args, blocked = guard_write_args(
        "task_complete", {"task_id": other["id"]}, "办完了",
        tasks=assistant.tasks, bound_task_id=bound["id"])
    assert blocked, "绑的是另一条，动这条必须拦"


def test_guard_without_tasks_does_not_check():
    """老调用方不传 tasks 时行为不变（CLI / 直接调 ProposalService 的路径）。"""
    args, blocked = guard_write_args("task_add", {"title": "交电费"}, "明天提醒我交电费")
    assert blocked is None
    assert args["title"] == "交电费"


def test_guard_allows_valid_id():
    assistant = make_assistant()
    task = assistant.tasks.add("取快递", "2026-12-10T15:00:00", "custom")
    args, blocked = guard_write_args(
        "task_complete", {"task_id": task["id"]}, "快递取回来了", tasks=assistant.tasks)
    assert blocked is None
    assert args["task_id"] == task["id"]


def test_router_payload_keeps_user_text_intact():
    """清单放 system，用户原话保持不变——那是训练时的输入分布。"""
    posted = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {
                "tool_calls": [{"function": {"name": "task_list",
                                             "arguments": "{}"}}]}}]}

    def post(url, json=None, timeout=None):
        posted.update(json)
        return Resp()

    router = local_router.LocalRouter("http://x", {"task_list"}, post=post)
    schemas = [{"type": "function", "function": {
        "name": "task_list", "parameters": {"type": "object", "properties": {}}}}]
    router.decide("今天有什么提醒", schemas, context="现在挂着的任务：\n#12 交电费")
    system = posted["messages"][0]["content"]
    user = posted["messages"][1]["content"]
    assert "#12 交电费" in system
    assert user == "今天有什么提醒"
