"""本地生活：公交线路/站点、公共交通换乘（D106）。

只给事实，不给建议话术。高德公开接口没有实时到站，工具描述里把这条写死，
免得模型把「预计耗时」说成「下一班还有几分钟」。
"""

from .common import _build


def get_local_tools(amap):
    """amap 没配 Key 时调用方不会传进来（assistant 侧判断）。"""
    return [
        _build(
            name="bus_line",
            description=(
                "查一条公交/地铁线路：首末班时间、票价、始发终到、途经站数。"
                "keywords 给线路名，如「1路」「地铁1号线」；city 不传就用家里所在城市。"
                "高德没有实时到站，**给不了「下一班几分钟」**，只能给线路本身的时刻。"
            ),
            properties={
                "keywords": {"type": "string", "description": "线路名，如「1路」「地铁1号线」"},
                "city": {"type": "string", "description": "城市名；不传用家里城市"},
            },
            required=["keywords"],
            execute=lambda keywords, city="": _bus_line(amap, keywords, city),
        ),
        _build(
            name="bus_stop",
            description=(
                "查一个公交站经过哪些线路。keywords 是站名，如「武林广场」。"
                "想查「从 A 到 B 怎么坐车」用 transit_route，不要拿这个工具拼路线。"
            ),
            properties={
                "keywords": {"type": "string", "description": "公交站名"},
                "city": {"type": "string", "description": "城市名；不传用家里城市"},
            },
            required=["keywords"],
            execute=lambda keywords, city="": _bus_stop(amap, keywords, city),
        ),
        _build(
            name="transit_route",
            description=(
                "查从 A 到 B 的公共交通方案：步行、公交/地铁换乘、预计耗时和票价。"
                "origin/destination 用具体地点或地址；用户说「家」「公司」时，"
                "先查事实库里的地址再传，别把「家」直接当地名。"
                "给的是**预计耗时**，不是实时到站；用户问「下一班几分钟」要如实说查不到。"
            ),
            properties={
                "origin": {"type": "string", "description": "起点：地点名或地址"},
                "destination": {"type": "string", "description": "终点：地点名或地址"},
                "city": {"type": "string", "description": "城市名；不传用家里城市"},
            },
            required=["origin", "destination"],
            execute=lambda origin, destination, city="": _transit(
                amap, origin, destination, city
            ),
        ),
    ]


def _bus_line(amap, keywords, city):
    try:
        data = amap.bus_lines(keywords, city)
    except Exception as exc:
        return "没查到：%s" % exc
    if not data["lines"]:
        return "没查到「%s」这条线路，可能要写全（比如「1路」）。" % data["keywords"]
    lines = []
    for line in data["lines"]:
        parts = ["%s（%s → %s）" % (line["name"], line["start"], line["end"])]
        clock = []
        if line["first"]:
            clock.append("首班 %s" % line["first"])
        if line["last"]:
            clock.append("末班 %s" % line["last"])
        if clock:
            parts.append("，".join(clock))
        if line["price"]:
            parts.append("票价 %s 元" % line["price"])
        if line["stops"]:
            parts.append("途经 %d 站" % line["stops"])
        lines.append("；".join(parts))
    return "%s「%s」：\n%s" % (data["city"], data["keywords"], "\n".join(
        "- " + line for line in lines
    ))


def _bus_stop(amap, keywords, city):
    try:
        data = amap.bus_stops(keywords, city)
    except Exception as exc:
        return "没查到：%s" % exc
    if not data["stops"]:
        return "没查到「%s」这个站。" % data["keywords"]
    lines = []
    for stop in data["stops"]:
        shown = "、".join(stop["lines"][:12]) or "暂无线路信息"
        more = "（共 %d 条）" % stop["line_count"] if stop["line_count"] > 12 else ""
        lines.append("- %s：%s%s" % (stop["name"], shown, more))
    return "%s「%s」：\n%s" % (data["city"], data["keywords"], "\n".join(lines))


def _transit(amap, origin, destination, city):
    try:
        data = amap.transit(origin, destination, city)
    except Exception as exc:
        return "没查到：%s" % exc
    start = data["origin"]["matches"]
    end = data["destination"]["matches"]
    if not start or not end:
        missing = []
        if not start:
            missing.append("起点「%s」" % data["origin"]["query"])
        if not end:
            missing.append("终点「%s」" % data["destination"]["query"])
        return "地址没认出来：%s。给我更具体的门牌或附近地标。" % "、".join(missing)
    if not data["plans"]:
        return "没找到从「%s」到「%s」的公共交通方案。" % (
            start[0]["name"], end[0]["name"]
        )
    head = "%s → %s：" % (start[0]["name"], end[0]["name"])
    plans = []
    for index, plan in enumerate(data["plans"], 1):
        parts = ["方案%d：约 %d 分钟" % (index, plan["duration_min"])]
        if plan["walking_m"]:
            parts.append("步行 %d 米" % plan["walking_m"])
        if plan["fare"]:
            parts.append("票价 %s 元" % plan["fare"])
        detail = []
        for segment in plan["segments"]:
            if segment["type"] == "步行":
                detail.append("步行 %d 米" % segment["distance_m"])
            else:
                detail.append("%s %s（%s → %s，%d 站，约 %d 分钟）" % (
                    segment["type"], segment["line"], segment["from"],
                    segment["to"], segment["stops"], segment["duration_min"],
                ))
        line = "，".join(parts)
        if detail:
            line += "\n  " + "；".join(detail)
        plans.append(line)
    return head + "\n" + "\n".join(plans)
