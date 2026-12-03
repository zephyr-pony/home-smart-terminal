"""车辆登记与限行（D107）。

规矩：
- 只给收录了规则的城市算政策；没收录就如实说，不拿杭州套别的城市；
- 节假日/调休用 chinese-calendar，周末不算限行日；
- 路线级限行只回答「这条路会不会限」，不冒充「今天限几号」。
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import server
from agent import restrictions
from agent.vehicles import VehicleService
from domain.store import AgentStore
from tools.local import get_local_tools


class FakeAmap:
    def enabled(self):
        return True

    def city(self, value=""):
        return "杭州"

    def driving_restriction(self, origin, destination, plate="", city=""):
        return {
            "city": "杭州",
            "origin": {"query": origin, "matches": [
                {"name": "西湖", "location": "120.15,30.25"},
            ]},
            "destination": {"query": destination, "matches": [
                {"name": "杭州东站", "location": "120.21,30.29"},
            ]},
            "plate": plate,
            "paths": [{
                "distance_m": 8000, "duration_min": 30,
                "restricted": True, "restriction": "1",
            }],
        }


def tools_of(amap, vehicles=None):
    return {tool["schema"]["function"]["name"]: tool["execute"]
            for tool in get_local_tools(amap, vehicles)}


def test_hangzhou_tail_rule_and_now(monkeypatch):
    # 2026-12-03 周四 08:00：限 4/6
    info = restrictions.check(
        "杭州", "浙A12346", now=datetime(2026, 12, 3, 8, 0)
    )
    assert info["is_workday"] is True
    assert info["tails"] == [4, 6]
    assert info["tail"] == 6
    assert info["restricted_today"] is True
    assert info["restricted_now"] is True
    # 不在高峰时段
    later = restrictions.check(
        "杭州", "浙A12346", now=datetime(2026, 12, 3, 12, 0)
    )
    assert later["restricted_today"] is True
    assert later["restricted_now"] is False


def test_weekend_is_not_restricted():
    info = restrictions.check("杭州", "浙A12346", now=datetime(2026, 12, 5, 8, 0))
    assert info["is_workday"] is False
    assert info["restricted_today"] is False
    assert info["restricted_now"] is False


def test_unknown_city_returns_none():
    assert restrictions.check("上海", "沪A12345") is None


def test_regional_plate_is_all_numbers():
    info = restrictions.check(
        "杭州", "浙A12345", plate_kind="regional",
        now=datetime(2026, 12, 3, 8, 0),
    )
    assert info["all_numbers"] is True
    assert info["restricted_today"] is True


def test_tool_says_city_not_covered():
    text = tools_of(FakeAmap())["traffic_restriction"](
        city="上海", plate="沪A12345"
    )
    assert "还没收录" in text and "上海" in text


def test_tool_reports_restricted_today():
    text = tools_of(FakeAmap())["traffic_restriction"](
        city="杭州", plate="浙A12346"
    )
    assert "今天工作日" in text or "今天不是工作日" in text
    # 用固定日期不好断言「限行」，但必须给出尾号规则和官方口径
    assert "尾号" in text or "不限行" in text
    assert "以官方公告为准" in text


def test_vehicle_list_and_default():
    store = AgentStore(":memory:")
    service = VehicleService(store)
    assert "还没登记车辆" in tools_of(FakeAmap(), service)["vehicle_list"]()
    service.add("浙A12345", name="我的车", city="杭州")
    text = tools_of(FakeAmap(), service)["vehicle_list"]()
    assert "浙A12345" in text and "默认" in text


def test_driving_restriction_reports_route_flag():
    text = tools_of(FakeAmap())["driving_restriction"](
        "西湖", "杭州东站", plate="浙A12346"
    )
    assert "有限行路段" in text and "浙A12346" in text


def test_vehicle_store_crud_and_normalize():
    store = AgentStore(":memory:")
    first = store.add_vehicle("浙A·12345", name="我的车")
    assert first["plate"] == "浙A12345"
    assert first["is_default"] is True          # 第一辆自动默认
    second = store.add_vehicle("浙A12346", is_default=True)
    assert store.get_default_vehicle()["plate"] == "浙A12346"
    assert len(store.list_vehicles()) == 2
    assert store.delete_vehicle(second["id"])["plate"] == "浙A12346"
    assert store.get_default_vehicle()["plate"] == "浙A12345"
    with pytest.raises(ValueError):
        store.add_vehicle("  ")


def test_vehicles_api(tmp_path, monkeypatch):
    store = AgentStore(":memory:")
    service = VehicleService(store)

    class FakeAssistant:
        vehicles = service

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    assert client.get("/api/vehicles").json()["vehicles"] == []

    response = client.post("/api/vehicles", json={
        "plate": "浙A12345", "name": "我的车", "city": "杭州",
        "plate_kind": "local", "is_default": True,
    })
    assert response.status_code == 200, response.text
    vehicle_id = response.json()["vehicle"]["id"]

    listed = client.get("/api/vehicles").json()["vehicles"]
    assert listed[0]["plate"] == "浙A12345"

    denied = client.delete("/api/vehicles/%d" % vehicle_id)
    assert denied.status_code == 400
    removed = client.delete("/api/vehicles/%d?confirm=true" % vehicle_id)
    assert removed.status_code == 200
    assert client.get("/api/vehicles").json()["vehicles"] == []
