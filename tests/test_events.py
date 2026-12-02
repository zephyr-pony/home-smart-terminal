"""事件流水（D101）：看板「最近」的数据来源。

只记结论（谁在什么时候干了什么），不存设备原始属性；按 EVENT_KEEP_DAYS 清。
"""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import server
from domain.store import AgentStore


def test_events_are_listed_newest_first():
    store = AgentStore(":memory:")
    store.record_event("device", "妈妈用指纹开了门", at=datetime(2026, 12, 1, 8, 0))
    store.record_event("reminder", "交电费，今天到期", at=datetime(2026, 12, 1, 9, 0))

    rows = store.recent_events(6)

    assert [row["text"] for row in rows] == ["交电费，今天到期", "妈妈用指纹开了门"]
    assert rows[0]["kind"] == "reminder"
    assert rows[0]["at"].startswith("2026-12-01T09:00")


def test_blank_event_is_ignored():
    store = AgentStore(":memory:")
    store.record_event("device", "   ")
    assert store.count_events() == 0


def test_purge_drops_events_older_than_the_window():
    store = AgentStore(":memory:")
    store.record_event("device", "很久以前", at=datetime.now() - timedelta(days=9))
    store.record_event("device", "昨天", at=datetime.now() - timedelta(days=1))

    cutoff = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")

    assert store.purge_events(cutoff) == 1
    assert [row["text"] for row in store.recent_events()] == ["昨天"]


def test_notify_records_device_and_reminder_events(monkeypatch):
    """提醒和门口事件都从 `_notify` 这一个出口走，记事件就记在这里。"""
    store = AgentStore(":memory:")
    monkeypatch.setattr(server, "assistant", SimpleNamespace(
        clarifier=SimpleNamespace(store=store)))

    asyncio.run(server._notify("取快递已经过期6天了", {
        "type": "reminder", "task": {"id": 1, "title": "取快递"},
    }))
    asyncio.run(server._notify("门从里面打开了", {
        "type": "reminder", "device": {"kind": "door"},
    }))

    rows = store.recent_events(6)
    assert [row["kind"] for row in rows] == ["device", "reminder"]
    assert rows[0]["text"] == "门从里面打开了"


def test_event_recording_can_be_switched_off(monkeypatch):
    """EVENT_KEEP_DAYS=0 表示不留：连写都不写。"""
    store = AgentStore(":memory:")
    monkeypatch.setattr(server, "assistant", SimpleNamespace(
        clarifier=SimpleNamespace(store=store)))
    monkeypatch.setattr(server, "EVENT_KEEP_DAYS", 0)

    asyncio.run(server._notify("取快递已经过期6天了", {"type": "reminder"}))

    assert store.count_events() == 0
