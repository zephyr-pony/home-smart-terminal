"""同名任务改期：先问一句「改原来那条，还是另记一条」（D94）。"""
import json
from datetime import date, timedelta

from agent.clarify import Clarifier
from assistant import Assistant
from domain.facts import Facts
from domain.store import AgentStore
from domain.tasks import Tasks
from items import Items
from memory import Memory

TOMORROW = (date.today() + timedelta(days=1)).isoformat()
# 护栏以用户原话为准：「后天」就是今天 +2，模型给的日期会被它改掉
AFTER_TOMORROW = (date.today() + timedelta(days=2)).isoformat()
LATER = (date.today() + timedelta(days=3)).isoformat()


class ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)

    def chat_with_tools(self, messages, tools, **kwargs):
        return self.responses.pop(0)


def _tool_call(name, arguments):
    return {
        "choices": [{
            "message": {
                "content": "",
                "tool_calls": [{
                    "id": "call-1",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }],
            },
            "finish_reason": "tool_calls",
        }]
    }


def _stop(content="好的"):
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def make_assistant():
    items = Items(":memory:")
    tasks = Tasks(":memory:")
    assistant = Assistant(
        memory=Memory(":memory:"),
        items=items,
        llm=ScriptedLLM([
            _tool_call("task_add", {"title": "交电费", "due_at": LATER, "type": "bill"}),
            _stop(),
        ]),
        clarifier=Clarifier(store=AgentStore(":memory:"), items=items),
        tasks=tasks,
        facts=Facts(":memory:"),
    )
    assistant.confirm_write_actions = frozenset()
    # 有「自己家」这个地点，交费类才不会被澄清引擎拦下问「是哪里的电费」
    assistant.clarifier.store.add_entity("property", "自己家")
    task = tasks.add("交电费", TOMORROW + "T15:00:00", "bill")
    return assistant, task


def test_conflict_is_handled_before_the_model():
    """先问一句是代码做的，不指望模型自己想起来（它反问完就接不上，2026-11-29）。"""
    assistant, _task = make_assistant()
    pending_before = len(assistant.llm.responses)

    result = assistant.process_text("后天提醒我交电费", client_id="c1")

    assert result["type"] == "confirm"
    assert len(assistant.llm.responses) == pending_before   # 模型一次都没调


def test_bound_task_skips_the_conflict_question():
    """点开某条提醒再说「改到后天」：已经指了哪一条，不该再问改还是另记。"""
    items = Items(":memory:")
    tasks = Tasks(":memory:")
    task = tasks.add("取快递", TOMORROW + "T15:00:00", "custom")
    assistant = Assistant(
        memory=Memory(":memory:"), items=items,
        llm=ScriptedLLM([
            _tool_call("task_postpone", {"task_id": task["id"], "due_at": AFTER_TOMORROW}),
            _stop("好，改到后天了。"),
        ]),
        clarifier=Clarifier(store=AgentStore(":memory:"), items=items),
        tasks=tasks, facts=Facts(":memory:"),
    )
    assistant.confirm_write_actions = frozenset()

    result = assistant.process_text("改到后天", client_id="c1", task_id=task["id"])

    assert result["type"] != "confirm"
    assert "task_postpone" in (result.get("used_tools") or [])
    assert assistant.tasks.get(task["id"])["due_at"] == AFTER_TOMORROW + "T15:00:00"


def test_same_title_new_date_asks_before_changing():
    assistant, task = make_assistant()

    result = assistant.process_text("后天提醒我交电费", client_id="c1")

    assert result["type"] == "confirm"
    assert "交电费" in result["reply"]
    assert "另记一条" in result["reply"]
    # 还没动库
    rows = assistant.tasks.list_all()
    assert len(rows) == 1
    assert rows[0]["due_at"] == task["due_at"]


def test_confirm_moves_the_existing_task():
    assistant, task = make_assistant()
    assert assistant.process_text("后天提醒我交电费", client_id="c1")["type"] == "confirm"

    result = assistant.process_text("改那条", client_id="c1")

    assert result["type"] == "record"
    assert "挪到" in result["reply"]
    rows = assistant.tasks.list_all()
    assert len(rows) == 1
    # 只说了日期，时刻保留原来的下午三点
    assert rows[0]["due_at"] == AFTER_TOMORROW + "T15:00:00"


def test_confirm_can_record_a_second_task():
    assistant, task = make_assistant()
    assert assistant.process_text("后天提醒我交电费", client_id="c1")["type"] == "confirm"

    result = assistant.process_text("另记一条", client_id="c1")

    assert result["type"] == "record"
    assert "另记了一条" in result["reply"]
    rows = assistant.tasks.list_all()
    assert len(rows) == 2
    due_sets = {row["due_at"] for row in rows}
    assert due_sets == {task["due_at"], AFTER_TOMORROW + "T15:00:00"}


def test_cancel_leaves_the_task_alone():
    assistant, task = make_assistant()
    assert assistant.process_text("后天提醒我交电费", client_id="c1")["type"] == "confirm"

    result = assistant.process_text("算了", client_id="c1")

    assert result["action"] == "cancel"
    rows = assistant.tasks.list_all()
    assert len(rows) == 1
    assert rows[0]["due_at"] == task["due_at"]


def test_unrelated_answer_asks_again():
    assistant, _task = make_assistant()
    question = assistant.process_text("后天提醒我交电费", client_id="c1")["reply"]

    result = assistant.process_text("啊？", client_id="c1")

    assert result["type"] == "confirm"
    assert result["reply"] == question

