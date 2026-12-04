"""实时公交到站（D111）：缓存、同名站、错误口径和工具输出。"""

import pytest

import adapters.bus_realtime as bus_mod
from adapters.bus_realtime import BusError, BusRealtime
from tools.bus import get_bus_tools


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def _ok(data):
    return _Response({"code": 0, "msg": "成功", "data": data})


STATIONS_AMBIGUOUS = {
    "stations": [
        {"name": "南大街鑫荟金行", "kind": "bus", "queryable": True},
        {"name": "南大街中国黄金", "kind": "bus", "queryable": True},
        {"name": "南大街（光大银行烟台分行）", "kind": "bus", "queryable": True},
    ],
}

ARRIVAL = {
    "city": "烟台",
    "station": "南大街鑫荟金行",
    "direction": 1,
    "platform_count": 2,
    "line_count": 3,
    "lines": [
        {"line": "1路", "terminal": "宫家岛", "price": "2元", "buses": [
            {"bus_id": "鲁F07603D", "status": "1站", "stops_remaining": 1,
             "travel_minutes": 2},
            {"bus_id": "鲁F01392D", "status": "2站", "stops_remaining": 2,
             "travel_minutes": 4},
        ]},
        {"line": "1路政府班车路", "terminal": "西炮台", "price": "2元",
         "buses": []},
        {"line": "2路", "terminal": "福泰场站", "price": "2元", "buses": [
            {"bus_id": "鲁F02151D", "status": "1站", "stops_remaining": 1,
             "travel_minutes": 2},
        ]},
    ],
    "updated_at": "2026-12-04 10:03:34",
}

LINE_LIVE = {
    "city": "烟台",
    "line": "1路",
    "start": "宫家岛",
    "end": "火车站",
    "buses": [
        {"bus_id": "鲁F07603D", "status": "运行至南大街",
         "station": "南大街", "order": 6},
    ],
    "updated_at": "2026-12-04 10:03:34",
}


def _fake_post(monkeypatch, handler):
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        return handler(json)

    monkeypatch.setattr(bus_mod.requests, "post", post)
    return calls


def _handler(payload):
    if payload["type"] == "stations":
        return _ok(STATIONS_AMBIGUOUS)
    if payload["type"] == "line-live":
        return _ok(LINE_LIVE)
    return _ok(ARRIVAL)


def test_station_and_arrival_are_cached(monkeypatch):
    calls = _fake_post(monkeypatch, _handler)
    bus = BusRealtime("sk_test", city="烟台")

    first = bus.arrivals("南大街鑫荟金行")
    second = bus.arrivals("南大街鑫荟金行")

    assert first["station"] == "南大街鑫荟金行"
    assert first["lines"][0]["buses"][0]["minutes"] == 2
    assert second["lines"] == first["lines"]
    # 站名搜索 + 到站查询各一次；第二次全走缓存
    assert len(calls) == 2


def test_same_name_stations_return_candidates(monkeypatch):
    _fake_post(monkeypatch, _handler)
    bus = BusRealtime("sk_test", city="烟台")

    data = bus.arrivals("南大街")

    assert data["candidates"][0] == "南大街鑫荟金行"
    assert "lines" not in data


def test_unknown_station_is_reported(monkeypatch):
    _fake_post(monkeypatch, lambda payload: _ok({"stations": []}))
    bus = BusRealtime("sk_test", city="烟台")

    with pytest.raises(BusError) as exc:
        bus.arrivals("不存在站")
    assert "没查到" in str(exc.value)


def test_not_activated_key_has_a_clear_message(monkeypatch):
    _fake_post(monkeypatch, lambda payload: _Response({
        "code": 4031, "msg": "请先开通「bus-realtime」"}))
    bus = BusRealtime("sk_test", city="烟台")

    with pytest.raises(BusError) as exc:
        bus.arrivals("南大街鑫荟金行")
    assert "开通接口" in str(exc.value)
    assert "web_search" in str(exc.value)


def test_line_filter_keeps_exact_line_only(monkeypatch):
    _fake_post(monkeypatch, _handler)
    bus = BusRealtime("sk_test", city="烟台")

    data = bus.arrivals("南大街鑫荟金行", line="1路")

    assert [row["line"] for row in data["lines"]] == ["1路"]


def test_unknown_line_lists_what_the_stop_has(monkeypatch):
    _fake_post(monkeypatch, _handler)
    bus = BusRealtime("sk_test", city="烟台")

    data = bus.arrivals("南大街鑫荟金行", line="99路")

    assert data["lines"] == []
    assert "1路" in data["available_lines"]


def test_tool_is_not_registered_without_key():
    assert get_bus_tools(BusRealtime("")) == []
    assert get_bus_tools(None) == []


def test_tool_formats_arrival_facts(monkeypatch):
    _fake_post(monkeypatch, _handler)
    execute = get_bus_tools(BusRealtime("sk_test", city="烟台"))[0]["execute"]

    text = execute(station="南大街鑫荟金行", line="1路")

    assert "烟台「南大街鑫荟金行」1号站台" in text
    assert "1路 → 宫家岛" in text
    assert "鲁F07603D 1站，约2分钟" in text
    assert "以车辆实际到站为准" in text
    assert "1路政府班车路" not in text


def test_tool_formats_line_status(monkeypatch):
    _fake_post(monkeypatch, _handler)
    execute = get_bus_tools(BusRealtime("sk_test", city="烟台"))[0]["execute"]

    text = execute(line="1路")

    assert "烟台「1路」宫家岛→火车站" in text
    assert "鲁F07603D：运行至南大街（第6站）" in text


def test_tool_asks_for_station_or_line(monkeypatch):
    _fake_post(monkeypatch, _handler)
    execute = get_bus_tools(BusRealtime("sk_test", city="烟台"))[0]["execute"]

    assert "哪一站" in execute()
