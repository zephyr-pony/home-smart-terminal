"""写工具参数护栏测试：凭空补日期、凭空建任务都要被挡住。"""
import json
from datetime import date, timedelta

from agent.clarify import Clarifier
from agent.guard import guard_false_claim, guard_write_args, is_grounded
from assistant import Assistant
from domain.facts import Facts
from domain.store import AgentStore
from domain.tasks import Tasks
from items import Items
from memory import Memory

TODAY = date(2026, 11, 21)


def test_item_expiry_dropped_without_date_phrase():
    """「冰箱里还有三个鸡蛋」不该产生到期日（实测模型会编出今天/12-21/12-31）。"""
    args, blocked = guard_write_args(
        "item_add", {"name": "鸡蛋", "expiry_date": "2026-11-21"},
        "冰箱里还有三个鸡蛋", TODAY,
    )
    assert blocked is None
    assert args["name"] == "鸡蛋"
    assert args["expiry_date"] is None


def test_item_expiry_replaced_by_parsed_date():
    args, blocked = guard_write_args(
        "item_add", {"name": "牛奶", "expiry_date": "2026-11-26"},
        "牛奶下周三过期", TODAY,
    )
    assert blocked is None
    # 模型算成了周四，以句子里解析出的日期为准
    assert args["expiry_date"] == "2026-11-25"


def test_item_expiry_kept_when_phrase_unparsed():
    """有日期线索但解析不了（如「月底」）时不贸然丢掉。"""
    args, _ = guard_write_args(
        "item_add", {"name": "牛奶", "expiry_date": "2026-11-30"},
        "牛奶月底过期", TODAY,
    )
    assert args["expiry_date"] == "2026-11-30"


def test_task_rejected_when_title_not_grounded():
    """「我家水费户号是多少」被模型当成 task_add 时要整次拒绝。"""
    args, blocked = guard_write_args(
        "task_add", {"title": "交电费", "due_at": "2026-11-22"},
        "我家水费户号是多少", TODAY,
    )
    assert blocked is not None
    assert "交电费" in blocked


def test_task_due_from_sentence():
    args, blocked = guard_write_args(
        "task_add", {"title": "交电费", "due_at": "2026-11-22"},
        "明天下午三点提醒我交电费", TODAY,
    )
    assert blocked is None
    assert args["due_at"] == "2026-11-22T15:00"


def test_task_due_dropped_without_date_phrase():
    args, blocked = guard_write_args(
        "task_add", {"title": "取快递", "due_at": "2026-11-22"},
        "记得取快递", TODAY,
    )
    assert blocked is None
    assert args["due_at"] is None


def test_is_grounded_basics():
    assert is_grounded("交电费", "明天下午三点提醒我交电费")
    assert is_grounded("牛奶", "冰箱里的牛奶快过期了")
    assert not is_grounded("交电费", "我家水费户号是多少")
    assert is_grounded("", "随便说点什么")


# ---------- 记忆摘要：只能删字，不能加字 ----------

def test_summary_kept_when_it_only_drops_words():
    args, blocked = guard_write_args(
        "memory_store",
        {"text": "冰箱里还有三个鸡蛋", "summary": "冰箱里有三个鸡蛋"},
        "冰箱里还有三个鸡蛋",
    )
    assert blocked is None
    assert args["summary"] == "冰箱里有三个鸡蛋"


def test_summary_with_invented_date_falls_back_to_user_words():
    """实测模型把「明天」算成「8月9日」：摘要里的日期没有依据，退回原话。"""
    args, blocked = guard_write_args(
        "memory_store",
        {"text": "明天买电池", "summary": "8月9日买电池"},
        "明天买电池",
    )
    assert blocked is None
    assert args["text"] == "明天买电池"
    assert args["summary"] == "明天买电池"


def test_summary_with_renamed_noun_falls_back():
    args, _ = guard_write_args(
        "memory_store",
        {"text": "酸奶还有三天过期", "summary": "牛奶快过期了"},
        "酸奶还有三天过期",
    )
    assert args["summary"] == "酸奶还有三天过期"


def test_summary_punctuation_is_ignored():
    args, _ = guard_write_args(
        "memory_store",
        {"text": "明天交电费", "summary": "明天交电费。"},
        "明天交电费",
    )
    assert args["summary"] == "明天交电费。"


def test_summary_may_skip_middle_words():
    """原话里插了别的话，摘要仍可以只挑要紧的部分。"""
    args, _ = guard_write_args(
        "memory_store",
        {"text": "我明天要去超市，顺便买电池", "summary": "明天买电池"},
        "我明天要去超市，顺便买电池",
    )
    assert args["summary"] == "明天买电池"


def _scripted(replies):
    class ScriptedLLM:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = []

        def chat_with_tools(self, messages, tools, **kwargs):
            self.calls.append(messages)
            return self.responses.pop(0)

    return ScriptedLLM(replies)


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


def _stop(content):
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def _assistant(llm):
    items = Items(":memory:")
    return Assistant(
        memory=Memory(":memory:"),
        items=items,
        llm=llm,
        clarifier=Clarifier(store=AgentStore(":memory:"), items=items),
        tasks=Tasks(":memory:"),
        facts=Facts(":memory:"),
    )


def test_agent_loop_drops_fabricated_expiry():
    llm = _scripted([
        _tool_call("item_add", {"name": "鸡蛋", "expiry_date": "2026-12-31"}),
        _stop("记好了"),
    ])
    assistant = _assistant(llm)
    assistant.process_text("冰箱里还有三个鸡蛋")
    rows = assistant.items.list_all()
    assert len(rows) == 1
    assert rows[0]["expiry_date"] is None


def test_agent_loop_blocks_fabricated_task():
    llm = _scripted([
        _tool_call("task_add", {"title": "交电费", "due_at": "2026-11-22"}),
        _stop("我没记过你家的水费户号"),
    ])
    assistant = _assistant(llm)
    result = assistant.process_text("我家水费户号是多少")
    assert assistant.tasks.list_all() == []
    assert "task_add" not in result["used_tools"]

def test_task_update_title_rejected_when_not_grounded():
    args, blocked = guard_write_args(
        "task_update", {"task_id": 1, "title": "交水费"},
        "把那个提醒改到明天", TODAY,
    )
    assert blocked is not None
    assert "交水费" in blocked


def test_task_update_due_from_sentence():
    args, blocked = guard_write_args(
        "task_update", {"task_id": 1, "due_at": "2026-11-30"},
        "取快递改到明天下午三点", TODAY,
    )
    assert blocked is None
    assert args["due_at"] == "2026-11-22T15:00"


def test_task_update_without_due_keeps_other_fields():
    args, blocked = guard_write_args(
        "task_update", {"task_id": 1, "title": "取快递"},
        "取快递改个名字叫取快递包裹", TODAY,
    )
    assert blocked is None
    assert "due_at" not in args

def test_postpone_target_date_from_phrase():
    """「明天」「三天后」「下周一」是目标日期，不是「在到期日上加几天」。"""
    args, blocked = guard_write_args(
        "task_postpone", {"task_id": 1}, "这个提醒明天再说", TODAY
    )
    assert blocked is None
    assert args["due_at"] == "2026-11-22"

    args, _ = guard_write_args(
        "task_postpone", {"task_id": 1}, "三天后再提醒我", TODAY
    )
    assert args["due_at"] == "2026-11-24"

    # 2026-11-21 是周六，下周一 = 11-23
    args, _ = guard_write_args(
        "task_postpone", {"task_id": 1}, "下周一再提醒我", TODAY
    )
    assert args["due_at"] == "2026-11-23"


def test_postpone_without_phrase_defaults_to_one():
    args, blocked = guard_write_args(
        "task_postpone", {"task_id": 1}, "这个先往后放放", TODAY
    )
    assert blocked is None
    assert args["days"] == 1


def test_postpone_blocked_when_user_did_not_ask():
    """「再见」不是改期（2026-11-30 真机：上一句问「要顺延到明天吗」，
    用户答「再见」，电费被真的改到了第二天）。没有日期也没有改期说法就不执行。"""
    args, blocked = guard_write_args(
        "task_postpone", {"task_id": 24, "days": 1}, "小再见。", TODAY
    )
    assert blocked
    assert "改期" in blocked or "改到" in blocked

    # 同理，「晚安」也不能当成「晚点再说」
    _, blocked = guard_write_args(
        "task_postpone", {"task_id": 24}, "晚安", TODAY
    )
    assert blocked


def test_postpone_keeps_working_without_date():
    """「先别办」这类没有具体日期的改期，仍按原来的 +1 天兜底。"""
    for text in ("这个先放着吧", "电费缓缓再说", "往后放放"):
        _, blocked = guard_write_args("task_postpone", {"task_id": 1}, text, TODAY)
        assert blocked is None, text


def test_postpone_accepts_day_counts():
    """「晚一天」「拖两天」是没有具体日期的改期说法，不能被误拦
    （2026-11-30 评测回归：「取快递晚一天」被护栏挡了）。"""
    for text in ("取快递晚一天", "这个拖两天", "推三天再说", "缓一天"):
        _, blocked = guard_write_args("task_postpone", {"task_id": 1}, text, TODAY)
        assert blocked is None, text

    # 但「晚安」不是改期
    _, blocked = guard_write_args("task_postpone", {"task_id": 1}, "晚安", TODAY)
    assert blocked


def test_postpone_ignores_model_days_when_phrase_present():
    """模型自己算的天数不如原话可靠，有原话时以原话为准。"""
    args, _ = guard_write_args(
        "task_postpone", {"task_id": 1, "days": 30}, "明天再说", TODAY
    )
    assert args["due_at"] == "2026-11-22"
    assert "days" not in args

def test_agent_postpone_uses_phrase_not_model_days():
    """模型传了 days=30，但用户说的是「明天再说」，实际应只顺延一天。"""
    llm = _scripted([
        _tool_call("task_list", {}),
        _tool_call("task_postpone", {"task_id": 1, "days": 30}),
        _stop("好的，明天再说"),
    ])
    assistant = _assistant(llm)
    assistant.tasks.add("交电费", (date.today() + timedelta(days=1)).isoformat(), "bill")

    assistant.process_text("这个提醒明天再说", client_id="c1")

    task = assistant.tasks.list_all()[0]
    # 用户说的是「明天」，就该改成明天，而不是「原到期日再 +1」
    expected = (date.today() + timedelta(days=1)).isoformat()
    assert task["due_at"].startswith(expected)
    assert task["status"] == "pending"

def test_guard_catches_fake_device_claim():
    """没调 home_control 却回「已经把灯关了」：设备根本没动。"""
    reply, replaced = guard_false_claim("把客厅灯关了", [], "已经把客厅灯关了")

    assert replaced is True
    assert "设备没动" in reply


def test_guard_keeps_device_reply_when_tool_ran():
    reply, replaced = guard_false_claim(
        "把客厅灯关了", ["home_control"], "已经把客厅灯关了"
    )

    assert replaced is False
    assert reply == "已经把客厅灯关了"

# ---------- 周期提醒（2026-11-23） ----------

def test_recurrence_derived_from_user_words():
    args, blocked = guard_write_args(
        "task_add", {"title": "吃药"}, "每天早上八点提醒我吃药", TODAY,
    )
    assert blocked is None
    assert args["recur"] == "daily"
    assert args["due_at"].endswith("T08:00")


def test_recurring_without_time_asks_instead_of_inventing():
    """「每天提醒我吃药」没说几点：不落库、不替用户定时间。"""
    args, blocked = guard_write_args(
        "task_add", {"title": "吃药", "due_at": "2026-11-22"}, "每天提醒我吃药", TODAY,
    )
    assert blocked is not None
    assert "几点" in blocked


def test_model_invented_recurrence_is_dropped():
    args, blocked = guard_write_args(
        "task_add", {"title": "取快递", "recur": "daily"},
        "明天下午三点提醒我取快递", TODAY,
    )
    assert blocked is None
    assert args["recur"] == ""
