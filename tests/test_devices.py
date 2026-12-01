"""多终端（D100）：位置表、提醒按房间分流、唤醒抢答。

设备语音入口只跑默认空间，所以这些都用默认空间的模块级 `assistant`。
"""
import asyncio
from datetime import datetime

import server
from adapters import device_ws as device_ws_module
from domain.store import AgentStore


# ---------- 位置表 ----------

def test_device_room_roundtrip():
    store = AgentStore(":memory:")
    row = store.set_device("aa:bb", room="卧室", name="卧室小马")
    assert row["room"] == "卧室" and row["name"] == "卧室小马"

    # 只改名字时房间不动（网页上分两次保存也不会把房间清掉）
    row = store.set_device("aa:bb", name="换了个名字")
    assert row["room"] == "卧室" and row["name"] == "换了个名字"
    assert store.get_device("aa:bb")["room"] == "卧室"
    assert [d["device_id"] for d in store.list_devices()] == ["aa:bb"]


def test_touch_device_creates_empty_row_and_keeps_room():
    store = AgentStore(":memory:")
    row = store.touch_device("cc:dd", now=datetime(2026, 12, 1, 9, 0))
    assert row["device_id"] == "cc:dd" and row["room"] == ""
    assert row["last_seen"].startswith("2026-12-01T09:00")

    store.set_device("cc:dd", room="客厅")
    store.touch_device("cc:dd")
    assert store.get_device("cc:dd")["room"] == "客厅"


def test_set_device_rejects_empty_id():
    store = AgentStore(":memory:")
    try:
        store.set_device("", room="卧室")
    except ValueError:
        pass
    else:
        raise AssertionError("空 device_id 应该报错")


# ---------- 提醒按房间分流 ----------

class _Session:
    def __init__(self, room):
        self.room = room
        self.session_id = "s-%s" % (room or "none")
        self.spoken = []

    async def speak_reminder(self, text, **kwargs):
        self.spoken.append(text)


def _isolate(monkeypatch, sessions):
    monkeypatch.setattr(server, "device_sessions", set(sessions))
    monkeypatch.setattr(server, "_subscribers", set())
    monkeypatch.setattr(server, "_device_subscribers", set())
    monkeypatch.setattr(server, "push_sender", None)


def test_soft_fallback_only_speaks_in_bedroom(monkeypatch):
    bedroom, living = _Session("卧室"), _Session("客厅")
    _isolate(monkeypatch, [bedroom, living])

    asyncio.run(server._notify(
        "牛奶今天过期", {"type": "reminder"}, rooms=("卧室",),
    ))

    assert bedroom.spoken == ["牛奶今天过期"]
    assert living.spoken == []


def test_room_offline_falls_back_to_all_devices(monkeypatch):
    """卧室那台没在线：宁可在客厅念一遍，也不能让提醒没人听见。"""
    living = _Session("客厅")
    _isolate(monkeypatch, [living])

    asyncio.run(server._notify(
        "牛奶今天过期", {"type": "reminder"}, rooms=("卧室",),
    ))

    assert living.spoken == ["牛奶今天过期"]


def test_hard_reminder_goes_to_every_device(monkeypatch):
    bedroom, living = _Session("卧室"), _Session("客厅")
    _isolate(monkeypatch, [bedroom, living])

    asyncio.run(server._notify("该吃药了", {"type": "reminder"}))

    assert bedroom.spoken == ["该吃药了"]
    assert living.spoken == ["该吃药了"]


# ---------- 唤醒抢答 ----------

def test_first_wake_claims_the_answer():
    device_ws_module.reset_wake_claim()
    assert device_ws_module.claim_wake("dev-a", now=100.0) is True
    # 同一句话另一台后到：闭嘴
    assert device_ws_module.claim_wake("dev-b", now=100.5) is False
    # 2 秒后是另一次搭话，换一台也该答
    assert device_ws_module.claim_wake("dev-b", now=103.0) is True
    # 同一台设备（重连后 device_id 不变）永远不会压自己
    assert device_ws_module.claim_wake("dev-b", now=103.1) is True
    device_ws_module.reset_wake_claim()
