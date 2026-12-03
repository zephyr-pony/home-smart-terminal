"""本地生活：公交线路/站点、公共交通换乘、限行（D106/D107）。

只给事实，不给建议话术。高德公开接口没有实时到站，工具描述里把这条写死，
免得模型把「预计耗时」说成「下一班还有几分钟」。
"""

from agent import restrictions, rule_sources

from .common import _build


def get_local_tools(amap, vehicles=None, rules=None):
    """amap 没配 Key 时调用方不会传进来（assistant 侧判断）。"""
    tools = [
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
        _build(
            name="traffic_restriction",
            description=(
                "查某城市今天限行几号、我的车今天限不限。只覆盖已收录规则的城市"
                "（现在只有杭州样例）；没收录的城市要如实说「还没收录」，"
                "**不要拿杭州/别的城市规则去套**。政策会变，答案要带「以官方公告为准」。"
                "**只要用户问限行/限号/尾号，就必须先调用本工具**，哪怕你觉得知道这个城市；"
                "工具说没收录时，不要直接答不知道：先看工具返回的「官方入口」，"
                "用 web_fetch 打开找「限行 / 通告」栏目；入口里没有，再用 web_search 搜"
                "「site:<入口域名> 限行 通告」，仍没有再搜「<城市> 交警 限行 通告」"
                "（必应搜不到会自动换百度；配了 Google 搜索也会兜底）。"
                "找到原文后调用 rule_propose 记成待确认（网页采纳后才生效）；"
                "查不到就照实说没找到官方公告。"
                "用户没说哪辆车时先用 vehicle_list 看默认车。"
            ),
            properties={
                "city": {"type": "string", "description": "城市名；不传用车的城市或家里城市"},
                "plate": {"type": "string", "description": "车牌号；不传用默认车"},
                "plate_kind": {
                    "type": "string",
                    "enum": ["local", "regional", "foreign"],
                    "description": "号牌类型：local=本地 / regional=区域号牌 / foreign=外地；不传按车牌猜",
                },
            },
            required=[],
            execute=lambda city="", plate="", plate_kind="": _restriction(
                amap, vehicles, rules, city, plate, plate_kind
            ),
        ),
        _build(
            name="driving_restriction",
            description=(
                "带车牌算一条具体路线，现在会不会被限行（全国，高德算路数据）。"
                "只回答「走这条路会不会限」，不是「今天限几号」；政策问题用 traffic_restriction。"
                "origin/destination 用具体地点或地址，别把「家」「公司」直接当地名。"
            ),
            properties={
                "origin": {"type": "string", "description": "起点：地点名或地址"},
                "destination": {"type": "string", "description": "终点：地点名或地址"},
                "plate": {"type": "string", "description": "车牌号；不传用默认车"},
                "city": {"type": "string", "description": "城市名；不传用家里城市"},
            },
            required=["origin", "destination"],
            execute=lambda origin, destination, plate="", city="": _driving(
                amap, vehicles, origin, destination, plate, city
            ),
        ),
    ]
    if vehicles is not None:
        tools.append(_build(
            name="vehicle_list",
            description=(
                "看家里登记了哪些车（名称、车牌、城市、号牌类型、默认车）。"
                "用户说「我的车」但没说是哪辆时，先查这个；没登记就让他去网页「设置 → 车辆」加。"
            ),
            properties={},
            required=[],
            execute=lambda: _vehicle_list(vehicles),
        ))
    return tools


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


def _vehicle_list(vehicles):
    rows = vehicles.list()
    if not rows:
        return ("还没登记车辆。去网页「设置 → 车辆」加一辆（车牌、城市、号牌类型），"
                "我才能按车牌判断限行。")
    from agent.vehicles import KIND_LABELS

    lines = []
    for row in rows:
        parts = [row["plate"]]
        if row["name"]:
            parts.insert(0, row["name"])
        extra = []
        if row["city"]:
            extra.append(row["city"])
        extra.append(KIND_LABELS.get(row["plate_kind"], row["plate_kind"]))
        if row["is_default"]:
            extra.append("默认")
        lines.append("- %s（%s）" % (" · ".join(parts), "，".join(extra)))
    return "登记的车：\n" + "\n".join(lines)


def _restriction(amap, vehicles, rules, city, plate, plate_kind):
    car = None
    if vehicles is not None:
        if plate:
            car = vehicles.pick(plate=plate)
        else:
            car = vehicles.pick()
    effective_plate = plate or (car or {}).get("plate", "")
    kind = plate_kind or (car or {}).get("plate_kind", "")
    city = city or (car or {}).get("city", "")
    if not city and amap is not None:
        try:
            city = amap.city()
        except Exception as exc:
            return "还不知道城市：%s" % exc
    if not city:
        return "要查哪个城市？告诉我城市和车牌，我才知道按哪套规则算。"

    if rules is not None:
        info = rules.check(city, effective_plate, kind)
    else:
        info = restrictions.check(city, effective_plate, kind)

    if info is None:
        if rules is not None:
            rules.record_gap(city, kind)
            pending = rules.pending(city)
            if pending:
                sources = "、".join(sorted({
                    (row.get("source_title") or "来源未记") for row in pending
                }))
                return ("「%s」已经查到 %d 条规则，但还没确认（来源：%s）。"
                        "去网页「设置 → 限行规则」点「采纳」后才会生效；"
                        "没确认前我不拿它当答案。" % (city, len(pending), sources))
        lines = ["还没收录「%s」的限行规则。" % city]
        note = rule_sources.official_note(city)
        if note:
            lines.append(note)
        lines.append(
            "查证顺序：官方入口 → web_search（必应，搜不到自动换百度）→ Google"
            "（配了才用）。再搜「%s 交警 限行 通告」「%s 公安局 限行措施」，"
            "用 web_fetch 打开政府/交警页面；找到原文后**先调 rule_propose 记成待确认**"
            "（用户确认后才生效），再组织回答；没记成待确认就不要念具体时段/范围。"
            "**最多换两次关键词**，还没有就停下照实说没找到，不要凭记忆答，"
            "也不要反复搜同一类词。**没查到原文时不要说出任何限行时段、尾号或范围**"
            "（哪怕是「大概」「通常」），只给官方入口和查询办法。"
            % (city, city)
        )
        return "\n".join(lines)

    plate_line = "没登记车牌，只能给规则"
    if effective_plate:
        if info["restricted_today"] is None:
            plate_line = "%s：今天不按尾号限（%s）" % (
                effective_plate, info["plate_kind_label"])
        elif info["restricted_today"]:
            plate_line = "%s（尾号 %s）：今天限行" % (
                effective_plate, info["tail"])
        else:
            plate_line = "%s（尾号 %s）：今天不限" % (
                effective_plate, info["tail"])
        if info["restricted_today"]:
            plate_line += "；现在%s在限行时段" % (
                "正" if info["restricted_now"] else "不")

    if not info["is_workday"]:
        rule_line = "今天不是工作日（周末/法定节假日），不限行。"
    elif info["all_numbers"]:
        rule_line = "今天工作日，%s全号段限行；时段 %s。" % (
            info["plate_kind_label"], "、".join(info["windows"]))
    else:
        tails = " 和 ".join(str(t) for t in info["tails"]) or "无"
        rule_line = "今天工作日，%s限尾号 %s；时段 %s。" % (
            info["plate_kind_label"], tails, "、".join(info["windows"]))

    holiday = "" if info["holiday_source"] == "chinese-calendar" else \
        "（没装节假日数据，只按周一到周五算，调休可能不准）"
    lines = [
        "%s %s（%s）：" % (info["city"], info["date"], info["weekday"]),
        "- " + rule_line + holiday,
        "- " + plate_line,
        "- 范围：%s。%s" % (info["scope"], info["note"]),
        "- 规则核对：%s · %s；以官方公告为准。" % (
            info["updated"] or "日期未知", info["source"]),
    ]
    if info.get("stale"):
        lines.append("- 这条规则已经很久没核对，可能已过期；建议我重新查一次官方公告。")
    return "\n".join(lines)


def _driving(amap, vehicles, origin, destination, plate, city):
    car = None
    if vehicles is not None and not plate:
        car = vehicles.pick()
    effective_plate = plate or (car or {}).get("plate", "")
    try:
        data = amap.driving_restriction(origin, destination, effective_plate, city)
    except Exception as exc:
        return "没查到：%s" % exc
    start = data["origin"]["matches"]
    end = data["destination"]["matches"]
    if not start or not end:
        return "地址没认出来：起点「%s」、终点「%s」。给我更具体的门牌或地标。" % (
            origin, destination)
    if not data["paths"]:
        return "没找到从「%s」到「%s」的驾车路线。" % (
            start[0]["name"], end[0]["name"])
    path = data["paths"][0]
    head = "从「%s」到「%s」：约 %d 分钟，%.1f 公里。" % (
        start[0]["name"], end[0]["name"], path["duration_min"],
        path["distance_m"] / 1000.0)
    if not effective_plate:
        return head + "没给车牌，判断不了限行；告诉我车牌或先在设置里登记。"
    if path["restricted"]:
        tail = "这辆车（%s）走这条路线**有限行路段，无法规避**。" % effective_plate
    else:
        tail = "这辆车（%s）按当前规则走这条路线不限行。" % effective_plate
    return head + tail + "\n按高德算路数据，具体以现场标志和官方公告为准。"
