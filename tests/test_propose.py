from datetime import date, timedelta

from agent.clarify import Clarifier
from agent.propose import ProposalService
from assistant import Assistant
from domain.facts import Facts
from domain.store import AgentStore
from domain.tasks import Tasks
from items import Items
from memory import Memory

# 别写死日期：物品合并只对「还没过期」的记录生效，写死的月末日期过几天就失效
SOON = (date.today() + timedelta(days=5)).isoformat()
LATER = (date.today() + timedelta(days=8)).isoformat()


def make_service():
    store = AgentStore(":memory:")
    return ProposalService(store, Memory(":memory:"), Items(":memory:")), store


def test_memory_store_dedupes_within_window():
    service, store = make_service()

    assert service.store_memory("明天交电费", "11月6日交电费") == "已存储"
    assert service.store_memory("明天交电费", "11月6日交电费") == "已存在相同记忆，未重复写入"

    assert service.memory.count() == 1
    statuses = [proposal["status"] for proposal in store.list_proposals()]
    assert statuses == ["duplicate", "committed"]


def test_memory_store_rejects_empty_text():
    service, _store = make_service()

    assert service.store_memory("", "x") == "无法记录：记忆原文不能为空"
    assert service.memory.count() == 0


def test_item_add_dedupes_and_allows_different_expiry():
    service, _store = make_service()

    assert service.add_item("牛奶", "2026-11-10").startswith("已添加物品")
    assert service.add_item("牛奶", "2026-11-10") == "已存在相同物品，未重复添加"
    assert service.items.count() == 1

    assert service.add_item("牛奶", "2026-11-12").startswith("已添加物品")
    assert service.items.count() == 2


def test_item_add_invalid_date_is_rejected():
    service, store = make_service()

    result = service.add_item("牛奶", "2026-02-30")

    assert "无法添加物品" in result
    assert service.items.count() == 0
    assert store.list_proposals()[0]["status"] == "rejected"


def test_task_add_dedupes_within_window():
    store = AgentStore(":memory:")
    service = ProposalService(
        store, Memory(":memory:"), Items(":memory:"), Tasks(":memory:"), Facts(":memory:")
    )

    assert service.add_task("交电费", "2026-11-10", "bill").startswith("已创建任务")
    assert service.add_task("交电费", "2026-11-10", "bill") == "已存在相同任务，未重复创建"
    assert service.tasks.count() == 1


def test_task_add_receipt_carries_recur_label():
    """周期任务的回执必须带「每天/每周X」，否则语音只会念 ISO 串。

    2026-12-08 发现：`tools/tasks.py` 的 `add_task` 一直有 `_recur_label`，
    但线上走的是 `ProposalService.add_task`，那条漏了——用户听到的是
    「吃药，时间 2026-12-09T08:00:00」，听不出这是「每天早上八点」。
    """
    store = AgentStore(":memory:")
    service = ProposalService(
        store, Memory(":memory:"), Items(":memory:"), Tasks(":memory:"), Facts(":memory:")
    )

    daily = service.add_task("吃药", "2026-12-09T08:00", "custom", recur="daily")
    assert "每天" in daily, daily

    weekly = service.add_task("开会", "2026-12-09T15:00", "schedule", recur="weekly")
    assert "每周三" in weekly, weekly

    # 一次性任务不该冒出周期说法
    once = service.add_task("取快递", "2026-12-11T15:00", "schedule")
    assert "每天" not in once and "每周" not in once, once


def test_fact_store_dedupes_within_window():
    store = AgentStore(":memory:")
    service = ProposalService(
        store, Memory(":memory:"), Items(":memory:"), Tasks(":memory:"), Facts(":memory:")
    )

    assert service.store_fact("爸妈家", "电费户号", "123456").startswith("已保存")
    assert service.store_fact("爸妈家", "电费户号", "123456") == "已存在相同事实，未重复保存"
    assert service.facts.count() == 1


def test_assistant_memory_tool_uses_proposal_service():
    items = Items(":memory:")
    store = AgentStore(":memory:")
    assistant = Assistant(
        memory=Memory(":memory:"),
        items=items,
        llm=object(),
        clarifier=Clarifier(store=store, items=items),
        tasks=Tasks(":memory:"),
        facts=Facts(":memory:"),
    )
    tool = next(
        tool for tool in assistant.tools
        if tool["schema"]["function"]["name"] == "memory_store"
    )

    assert tool["execute"]("明天交电费", "11月6日交电费") == "已存储"
    assert tool["execute"]("明天交电费", "11月6日交电费") == "已存在相同记忆，未重复写入"
    assert assistant.memory.count() == 1


def test_item_add_merges_same_name_with_new_expiry():
    """同名物品再报一次日期应该更新，而不是多出一条。"""
    service, _ = make_service()
    service.add_item("牛奶", SOON)
    message = service.add_item("牛奶", LATER)

    rows = service.items.list_all()
    assert len(rows) == 1
    assert rows[0]["expiry_date"] == LATER
    assert "已更新" in message


def test_item_add_same_name_without_date_keeps_old():
    service, _ = make_service()
    service.add_item("牛奶", SOON)
    message = service.add_item("牛奶")

    rows = service.items.list_all()
    assert len(rows) == 1
    assert rows[0]["expiry_date"] == SOON
    assert "未重复添加" in message


def test_item_add_same_name_same_date_is_noop():
    service, _ = make_service()
    service.add_item("牛奶", SOON)
    message = service.add_item("牛奶", SOON)

    assert len(service.items.list_all()) == 1
    assert "未重复添加" in message


def test_item_add_different_names_stay_separate():
    service, _ = make_service()
    service.add_item("牛奶", "2026-11-25")
    service.add_item("酸奶", "2026-11-25")

    assert len(service.items.list_all()) == 2


def test_item_add_after_expired_creates_new_row():
    """已经过期的旧记录不该被新买的同名物品改掉，保留历史。"""
    service, _ = make_service()
    service.items.add("牛奶", "2026-01-01")   # 早已过期
    service.add_item("牛奶", SOON)

    rows = service.items.list_all()
    assert len(rows) == 2
    active = [r for r in rows if r["status"] != "expired"]
    assert len(active) == 1
    assert active[0]["expiry_date"] == SOON


def test_item_merge_records_audit_status():
    service, store = make_service()
    service.add_item("牛奶", SOON)
    service.add_item("牛奶", LATER)

    statuses = [p.get("status") for p in store.list_proposals()]
    assert "merged" in statuses


# ---------- 任务同名合并（D91 之后补的）----------

def make_task_service():
    store = AgentStore(":memory:")
    service = ProposalService(
        store, Memory(":memory:"), Items(":memory:"), Tasks(":memory:"), Facts(":memory:")
    )
    return service, store


def test_task_add_moves_open_same_title_instead_of_duplicating():
    """「交电费」说过两次：把还没办完的那条改期，不要在看板上堆成两行。"""
    service, store = make_task_service()
    first = service.tasks.add("交电费", "2026-11-26", "bill")

    message = service.add_task("交电费", "2026-11-29", "bill")

    rows = service.tasks.list_all()
    assert len(rows) == 1
    assert rows[0]["id"] == first["id"]
    assert rows[0]["due_at"].startswith("2026-11-29")
    assert rows[0]["status"] == "pending"
    assert "改到" in message and "没有新建重复任务" in message
    assert [p["status"] for p in store.list_proposals()][0] == "merged"


def test_task_add_same_title_keeps_clock_and_clears_reminded():
    """改期保留原时刻，并且清掉 reminded_at——否则 24 小时冷却会挡掉新时间。"""
    service, _ = make_task_service()
    task = service.tasks.add("交电费", "2026-11-26T15:00:00", "bill")
    service.tasks.conn.execute(
        "UPDATE tasks SET status='reminded', reminded_at='2026-11-28T11:14:45' WHERE id=?",
        (task["id"],),
    )
    service.tasks.conn.commit()

    service.add_task("交电费", "2026-11-29", "bill")

    row = service.tasks.get(task["id"])
    assert row["due_at"] == "2026-11-29T15:00:00"
    assert row["status"] == "pending"
    assert row["reminded_at"] is None


def test_task_add_same_title_without_date_does_not_create_second():
    service, _ = make_task_service()
    first = service.tasks.add("交电费", "2026-11-26", "bill")

    message = service.add_task("交电费", None, "bill")

    rows = service.tasks.list_all()
    assert len(rows) == 1
    assert rows[0]["due_at"] == first["due_at"]
    assert "没有重复记" in message


def test_task_add_same_title_same_date_is_noop():
    service, _ = make_task_service()
    first = service.tasks.add("交电费", "2026-11-29", "bill")

    message = service.add_task("交电费", "2026-11-29", "bill")

    rows = service.tasks.list_all()
    assert len(rows) == 1
    assert rows[0]["due_at"] == first["due_at"]
    assert "没有重复记" in message


def test_task_add_same_title_updates_mode():
    """原来那条是软提醒，这次说准点，就该按准点提醒。"""
    service, _ = make_task_service()
    task = service.tasks.add("交电费", "2026-11-26", "bill", mode="soft")

    service.add_task("交电费", "2026-11-29", "bill", mode="timely")

    assert service.tasks.get(task["id"])["mode"] == "timely"


def test_task_add_after_done_creates_new_row():
    """办完的那条是上一次，不该被这次改期。"""
    service, _ = make_task_service()
    old = service.tasks.add("交电费", "2026-11-26", "bill")
    service.tasks.complete(old["id"])

    service.add_task("交电费", "2026-11-29", "bill")

    rows = service.tasks.list_all()
    assert len(rows) == 2
    assert service.tasks.get(old["id"])["status"] == "done"


def test_task_add_recurring_does_not_merge():
    """周期任务说的是「以后每天/每周」，不能把一次性那条改掉。"""
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-26", "bill")

    service.add_task("交电费", "2026-11-29", "bill", recur="monthly")

    assert len(service.tasks.list_all()) == 2


def test_task_conflict_payload_keeps_original_clock():
    """改期前先问一句用到的内容：新时间沿用原时刻，方便直接复述。"""
    service, _ = make_task_service()
    task = service.tasks.add("交电费", "2026-11-26T15:00:00", "bill")

    conflict = service.task_reschedule_conflict("交电费", "2026-11-29", "", "bill")

    assert conflict is not None
    assert conflict["task_id"] == task["id"]
    assert conflict["old_due"] == "2026-11-26T15:00:00"
    assert conflict["due_at"] == "2026-11-29T15:00:00"
    assert conflict["new_task"]["due_at"] == "2026-11-29T15:00:00"


def test_task_conflict_is_none_when_nothing_changes():
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-29T15:00:00", "bill")

    assert service.task_reschedule_conflict("交电费", "2026-11-29") is None
    assert service.task_reschedule_conflict("交电费", None) is None


def test_task_conflict_ignores_finished_task():
    service, _ = make_task_service()
    old = service.tasks.add("交电费", "2026-11-26", "bill")
    service.tasks.complete(old["id"])

    assert service.task_reschedule_conflict("交电费", "2026-11-29") is None


def test_task_conflict_ignores_recurring_task():
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-26", "bill", recur="monthly")

    assert service.task_reschedule_conflict("交电费", "2026-11-29") is None


def test_conflict_for_text_matches_task_name_and_date():
    """用户在句子里直接改某条没办完的任务：调模型之前就认出来（D94）。"""
    service, _ = make_task_service()
    task = service.tasks.add("交电费", "2026-11-26T15:00:00", "bill")

    conflict = service.reschedule_conflict_for_text(
        "大后天提醒我交电费", today=date(2026, 11, 29)
    )

    assert conflict is not None
    assert conflict["task_id"] == task["id"]
    assert conflict["due_at"] == "2026-12-02T15:00:00"


def test_conflict_for_text_ignores_completion_and_missing_date():
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-26", "bill")

    assert service.reschedule_conflict_for_text("交电费交了", today=date(2026, 11, 29)) is None
    assert service.reschedule_conflict_for_text("交电费的提醒", today=date(2026, 11, 29)) is None


def test_conflict_for_text_matches_task_with_property_suffix():
    """标题是「交电费（自己家）」时，说「交电费」也要认出来（真机里就是这么存的）。"""
    service, _ = make_task_service()
    task = service.tasks.add("交电费（自己家）", "2026-11-26", "bill")

    conflict = service.reschedule_conflict_for_text(
        "大后天提醒我交电费", today=date(2026, 11, 29)
    )

    assert conflict is not None
    assert conflict["task_id"] == task["id"]


def test_conflict_for_text_ignores_explicit_reschedule_verbs():
    """「取快递改到后天」已经说清是改期，不用再问改还是另记。"""
    service, _ = make_task_service()
    service.tasks.add("取快递", "2026-11-30T15:00:00", "custom")

    assert service.reschedule_conflict_for_text(
        "取快递改到后天", today=date(2026, 11, 29)
    ) is None
    assert service.reschedule_conflict_for_text(
        "把交电费挪到12月5日", today=date(2026, 11, 29)
    ) is None


def test_conflict_for_text_ignores_unrelated_tasks():
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-26", "bill")

    assert service.reschedule_conflict_for_text(
        "明天提醒我取快递", today=date(2026, 11, 29)
    ) is None


def test_task_add_different_titles_stay_separate():
    service, _ = make_task_service()
    service.tasks.add("交电费", "2026-11-26", "bill")
    service.add_task("交水费", "2026-11-29", "bill")

    assert len(service.tasks.list_all()) == 2