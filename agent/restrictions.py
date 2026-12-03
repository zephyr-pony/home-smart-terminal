"""限行规则（D107）：城市规则表 + 工作日判断。

为什么要有这张表：高德公开接口只给「带车牌算路、这条路当前限不限」，
没有「今天限几号」的政策接口（限行尾号接口是高德商务接口，个人拿不到）。
所以政策问答只能自己收：一个城市一条规则，标好来源和核对日期。

现在只收了杭州（样例）。别的城市没有规则时，如实说没收录，让用户改用
「这条路线会不会被限」的算路判断——不许拿杭州的尾号去套别的城市。
"""

from datetime import datetime, time as dtime

# 杭州：工作日高峰、按尾号限行。
# 浙A普通号牌只在绕城高速围合区域内的高架路、快速路（含匝道/桥梁/隧道）限；
# 地面道路自 2022 年起暂不实施。区域号牌和外地号牌是全号段限行，时段更长。
# 规则会变，答案里必须带「以官方公告为准」。
CITY_RULES = {
    "杭州": {
        "updated": "2026-12-03",
        "source": "杭州公安交警错峰限行规则（公开信息整理）",
        "note": "地面道路暂不实施，限的是绕城高速围合区域内的高架路、快速路（含匝道、桥梁、隧道）。",
        "kinds": {
            "local": {
                "label": "浙A号牌",
                "windows": [("07:00", "09:00"), ("16:30", "18:30")],
                "tails": {0: (1, 9), 1: (2, 8), 2: (3, 7),
                          3: (4, 6), 4: (5, 0)},
                "scope": "绕城内高架路、快速路",
            },
            "regional": {
                "label": "浙A区域号牌",
                "windows": [("07:00", "10:00"), ("16:00", "19:00")],
                "tails": None,          # None = 全号段
                "scope": "绕城内高架路、快速路（其他道路另有时段）",
            },
            "foreign": {
                "label": "非浙A号牌",
                "windows": [("07:00", "10:00"), ("16:00", "19:00")],
                "tails": None,
                "scope": "绕城内高架路、快速路（其他道路另有时段）",
            },
        },
    },
}

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def cities():
    return sorted(CITY_RULES)


def has_city(city):
    return str(city or "").strip() in CITY_RULES


def check(city, plate="", plate_kind="", now=None):
    """今天这辆车限不限行。返回 None 表示这个城市还没收录规则。

    plate_kind 不传就按车牌猜：浙A → local，其它 → foreign。浙A区域号牌
    从车牌上看不出来（要用户自己选），所以网页登记时显式存。
    """
    city = str(city or "").strip()
    rule = CITY_RULES.get(city)
    if not rule:
        return None

    now = now or datetime.now()
    day = now.date()
    is_workday, holiday_source = _is_workday(day)

    plate = str(plate or "").strip().upper()
    kind = str(plate_kind or "").strip().lower()
    if kind not in rule["kinds"]:
        kind = _guess_kind(plate)
    plan = rule["kinds"][kind]

    tails = []
    if is_workday and plan["tails"]:
        tails = list(plan["tails"].get(day.weekday(), ()))
    all_numbers = is_workday and plan["tails"] is None
    tail = _tail_digit(plate) if plate else None
    restricted_today = None
    if is_workday:
        if all_numbers:
            restricted_today = True
        elif tail is not None and plan["tails"]:
            restricted_today = tail in tails
    else:
        restricted_today = False

    restricted_now = False
    if restricted_today:
        for start, end in plan["windows"]:
            if _in_window(now.time(), start, end):
                restricted_now = True
                break

    return {
        "city": city,
        "date": day.isoformat(),
        "weekday": _WEEKDAYS[day.weekday()],
        "is_workday": is_workday,
        "holiday_source": holiday_source,
        "plate": plate,
        "plate_kind": kind,
        "plate_kind_label": plan["label"],
        "tail": tail,
        "tails": tails,
        "all_numbers": all_numbers,
        "windows": ["%s-%s" % pair for pair in plan["windows"]],
        "restricted_today": restricted_today,
        "restricted_now": restricted_now,
        "scope": plan["scope"],
        "note": rule["note"],
        "source": rule["source"],
        "updated": rule["updated"],
    }


def _is_workday(day):
    """法定节假日/调休优先用 chinese-calendar；没装或超出年份就退化成周一到周五。"""
    try:
        import chinese_calendar
        return bool(chinese_calendar.is_workday(day)), "chinese-calendar"
    except Exception:
        return day.weekday() < 5, "weekday"


def _guess_kind(plate):
    if not plate:
        return "local"
    return "local" if plate.startswith("浙A") else "foreign"


def _tail_digit(plate):
    for char in reversed(str(plate or "")):
        if char.isdigit():
            return int(char)
    return None


def _in_window(now, start, end):
    return _minutes(start) <= _minutes(now) < _minutes(end)


def _minutes(value):
    if isinstance(value, dtime):
        return value.hour * 60 + value.minute
    hour, minute = str(value).split(":")[:2]
    return int(hour) * 60 + int(minute)
