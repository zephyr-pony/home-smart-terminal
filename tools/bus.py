"""实时公交到站（D111）：只给事实，不给话术。

上游是第三方聚合（极数本源），到站分钟是它测算的；工具里把口径写清楚，
模型照着说，别把「约 3 分钟」说成「一定 3 分钟到」。
"""

from datetime import datetime

from adapters.bus_realtime import BusError

from .common import _build

DISCLAIMER = "（到站分钟为上游测算，以车辆实际到站为准）"


def get_bus_tools(bus):
    """没配 Key 时返回空列表：别在模型眼前摆一个查不了的工具。"""
    if bus is None or not bus.enabled():
        return []
    return [_build(
        name="bus_arrival",
        description=(
            "查实时公交到站：某一站还有几站、几分钟到；或一条线路当前的车都在哪。"
            "station 给站名（如「南大街鑫荟金行」）；同名站有多个时工具会返回候选，"
            "挑一个再查。line 可选，只留这条线（如「1路」）。"
            "用户问「下一班还有几分钟」「车到哪了」用这个；查首末班/票价用 bus_line，"
            "查经过哪些线路用 bus_stop。"
            "覆盖 700 多个城市，但具体城市/线路可能没有实时数据；查不到就如实说，"
            "别把预计耗时当成到站时间。到站分钟是上游测算，回答时带上「以车辆实际到站为准」。"
        ),
        properties={
            "station": {"type": "string",
                        "description": "公交站名；不传 line 时必填"},
            "line": {"type": "string",
                     "description": "线路名，如「1路」；只查这条线"},
            "platform": {"type": "integer",
                         "description": "同名站台序号，默认 1；查不到这条线时试 2/3/4"},
            "city": {"type": "string", "description": "城市名；不传用家里城市"},
        },
        required=[],
        execute=lambda station="", line="", platform=1, city="": _bus_arrival(
            bus, station, line, platform, city
        ),
    )]


def _bus_arrival(bus, station, line, platform, city):
    station = str(station or "").strip()
    line = str(line or "").strip()
    try:
        city_name = bus.city(city)
        if station:
            data = bus.arrivals(
                station, city=city_name,
                platform=_to_int(platform, 1), line=line,
            )
        elif line:
            data = bus.line_status(line, city=city_name)
        else:
            return "要查哪一站或哪一路？比如「南大街鑫荟金行」或「1路」。"
    except BusError as exc:
        return "没查到：%s" % exc

    if data.get("candidates"):
        return "%s有好几个同名站：%s。要查哪一个？" % (
            data.get("city") or city_name, "、".join(data["candidates"]))
    if "buses" in data and "lines" not in data:
        return _format_line(data)
    return _format_station(data, line)


def _format_station(data, line):
    head = "%s「%s」%s号站台（共%s个）" % (
        data.get("city") or "", data.get("station") or "",
        data.get("platform") or 1, data.get("platform_count") or 1,
    )
    when = _when(data.get("updated_at"))
    if when:
        head += "，更新 %s" % when
    lines = data.get("lines") or []
    if not lines:
        available = data.get("available_lines") or []
        if line and available:
            return "%s\n这一站没有「%s」这条线；经过的有：%s。" % (
                head, line, "、".join(available))
        return head + "\n这一站暂时没有线路数据。"
    rows = []
    for item in lines[:8]:
        rows.append("%s → %s：%s" % (
            item.get("line") or "", item.get("terminal") or "",
            _bus_text(item.get("buses") or []),
        ))
    return head + "\n" + "\n".join(rows) + "\n" + DISCLAIMER


def _bus_text(buses):
    if not buses:
        return "暂无实时"
    parts = []
    for bus in buses[:3]:
        label = bus.get("status") or ""
        if not label and bus.get("stops_remaining") is not None:
            label = "%s站" % bus.get("stops_remaining")
        text = "%s %s" % (bus.get("plate") or "", label)
        if bus.get("minutes"):
            text += "，约%d分钟" % _to_int(bus.get("minutes"), 0)
        parts.append(text.strip())
    return "；".join(parts)


def _format_line(data):
    buses = data.get("buses") or []
    head = "%s「%s」%s→%s" % (
        data.get("city") or "", data.get("line") or "",
        data.get("start") or "?", data.get("end") or "?",
    )
    when = _when(data.get("updated_at"))
    if when:
        head += "，更新 %s" % when
    if not buses:
        return head + "\n现在没有在途车辆。"
    rows = []
    for bus in buses[:8]:
        where = bus.get("station") or ""
        order = bus.get("order")
        if where and order is not None:
            rows.append("%s：运行至%s（第%s站）" % (
                bus.get("plate") or "", where, order))
        else:
            rows.append("%s：%s" % (
                bus.get("plate") or "", bus.get("status") or "在途"))
    return head + "\n" + "\n".join(rows)


def _when(value):
    """上游时间戳 → 中文时刻（别把 ISO 串丢给模型念）。"""
    try:
        when = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value or "")
    return "%d月%d日 %02d:%02d" % (when.month, when.day, when.hour, when.minute)


def _to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
