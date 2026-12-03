"""本地生活：公交线路/站点、换乘（D106）。

重点不是措辞，而是几条会真出事的规矩：
- 没有 Key 就别在模型眼前摆空工具；
- 高德失败要如实说「没查到」，不能编路线；
- 换乘给的是预计耗时，不能当成实时到站；
- 线路/站点缓存，别每次问都打接口。
"""

import pytest

from adapters.amap import Amap, AmapError, _hhmm
from memory import Memory
from tools import get_all_tools
from tools.local import get_local_tools


class FakeAmap:
    def __init__(self, enabled=True, error=None):
        self._enabled = enabled
        self.error = error

    def enabled(self):
        return self._enabled

    def bus_lines(self, keywords, city=""):
        if self.error:
            raise self.error
        return {"city": "杭州", "keywords": keywords, "lines": [{
            "name": "1路", "start": "杭州清廉馆总站", "end": "凤起路十四中",
            "first": "06:00", "last": "21:30", "price": "2.00",
            "stops": 20, "type": "公交",
        }]}

    def bus_stops(self, keywords, city=""):
        if self.error:
            raise self.error
        return {"city": "杭州", "keywords": keywords, "stops": [{
            "name": "武林广场", "location": "120.16,30.27",
            "lines": ["1路", "2路"], "line_count": 2,
        }]}

    def transit(self, origin, destination, city=""):
        if self.error:
            raise self.error
        return {
            "city": "杭州",
            "origin": {"query": origin, "matches": [
                {"name": "西湖", "location": "120.15,30.25"},
            ]},
            "destination": {"query": destination, "matches": [
                {"name": "杭州东站", "location": "120.21,30.29"},
            ]},
            "plans": [{
                "duration_min": 37, "walking_m": 1253, "fare": "4.00",
                "segments": [
                    {"type": "步行", "distance_m": 300, "duration_min": 5},
                    {"type": "地铁", "line": "地铁1号线", "from": "凤起路",
                     "to": "火车东站", "stops": 5, "duration_min": 12},
                ],
            }],
        }


def tools_of(amap):
    return {tool["schema"]["function"]["name"]: tool["execute"]
            for tool in get_local_tools(amap)}


def test_tools_are_hidden_without_key():
    names = [tool["schema"]["function"]["name"]
             for tool in get_all_tools(Memory(":memory:"), amap=FakeAmap(enabled=False))]
    assert "bus_line" not in names and "transit_route" not in names

    names = [tool["schema"]["function"]["name"]
             for tool in get_all_tools(Memory(":memory:"), amap=FakeAmap())]
    assert "bus_line" in names and "bus_stop" in names and "transit_route" in names


def test_bus_line_reports_clock_and_stops():
    text = tools_of(FakeAmap())["bus_line"]("1路")
    assert "首班 06:00" in text and "末班 21:30" in text
    assert "票价 2.00 元" in text and "途经 20 站" in text


def test_bus_stop_lists_lines():
    text = tools_of(FakeAmap())["bus_stop"]("武林广场")
    assert "武林广场" in text and "1路" in text


def test_transit_says_estimate_not_arrival():
    text = tools_of(FakeAmap())["transit_route"]("西湖", "杭州东站")
    assert "约 37 分钟" in text and "地铁1号线" in text
    assert "下一班" not in text


def test_transit_reports_unrecognized_address():
    class NoGeo(FakeAmap):
        def transit(self, origin, destination, city=""):
            data = super().transit(origin, destination, city)
            data["destination"]["matches"] = []
            return data

    text = tools_of(NoGeo())["transit_route"]("西湖", "不存在的地方")
    assert "地址没认出来" in text and "不存在的地方" in text


def test_tool_does_not_invent_on_error():
    tools = tools_of(FakeAmap(error=AmapError("高德接口连不上")))
    text = tools["bus_line"]("1路")
    assert "没查到" in text and "连不上" in text


def test_hhmm():
    assert _hhmm("0600") == "06:00"
    assert _hhmm("21:30") == "21:30"
    assert _hhmm("") == ""


def test_city_priority_and_missing():
    amap = Amap("key", city="杭州")
    assert amap.city("上海") == "上海"
    amap = Amap("key", city="杭州", city_lookup=lambda: "宁波")
    assert amap.city() == "宁波"
    with pytest.raises(AmapError):
        Amap("key").city()


def test_bus_lines_are_cached(monkeypatch):
    calls = []

    class Response:
        def json(self):
            return {"status": "1", "info": "OK", "buslines": [{
                "name": "1路", "start_stop": "A", "end_stop": "B",
                "start_time": "0600", "end_time": "2100",
                "busstops": [1, 2, 3],
            }]}

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        return Response()

    monkeypatch.setattr("adapters.amap.requests.get", fake_get)
    amap = Amap("key", city="杭州")
    first = amap.bus_lines("1路")
    second = amap.bus_lines("1路")
    assert first == second
    assert len(calls) == 1
    assert first["lines"][0]["first"] == "06:00"


def test_bus_lines_prefer_exact_name(monkeypatch):
    """查「1路」时高德会带出「200路」「分水1路」，只留同名的两条方向。"""
    class Response:
        def json(self):
            return {"status": "1", "buslines": [
                {"name": "1路(A--B)", "start_stop": "A", "end_stop": "B"},
                {"name": "1路(B--A)", "start_stop": "B", "end_stop": "A"},
                {"name": "200路(C--D)", "start_stop": "C", "end_stop": "D"},
                {"name": "分水1路(E--F)", "start_stop": "E", "end_stop": "F"},
            ]}

    monkeypatch.setattr("adapters.amap.requests.get",
                        lambda *args, **kwargs: Response())
    data = Amap("key", city="杭州").bus_lines("1路")
    assert [line["name"] for line in data["lines"]] == ["1路(A--B)", "1路(B--A)"]


def test_amap_error_status(monkeypatch):
    class Response:
        def json(self):
            return {"status": "0", "info": "INVALID_USER_KEY"}

    monkeypatch.setattr("adapters.amap.requests.get",
                        lambda *args, **kwargs: Response())
    with pytest.raises(AmapError) as exc:
        Amap("bad", city="杭州").bus_lines("1路")
    assert "INVALID_USER_KEY" in str(exc.value)
