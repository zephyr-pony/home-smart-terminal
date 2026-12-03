"""限行规则（D107/D109）：城市规则表 + 工作日判断 + 自我补全。

规则不再只写在代码里：内置一份杭州样例，其余城市由模型查官方公告后**提案**，
用户在网页确认后才生效（proposed → active）。没收录的城市先把缺口记下来，
不许拿别的城市规则套。

分层：
- `CITY_RULES`：内置样例，首次启动时写进库（origin=builtin）；
- `RestrictionService`：读写库里的 active/proposed 规则、确认/拒绝、记缺口；
- `evaluate`：纯函数，给一条规则和当前时间，算「今天/现在限不限」。
"""

import uuid
from datetime import date, datetime, time as dtime
from urllib.parse import urlparse

REVIEW_DAYS = 180
KIND_LABELS = {
    "local": "本地号牌",
    "regional": "区域号牌",
    "foreign": "外地号牌",
}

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


class RestrictionService:
    """库里的限行规则：查、提议、确认、拒绝、缺口。"""

    def __init__(self, store):
        self.store = store
        self._seed()

    def _seed(self):
        """第一次用：把内置杭州样例写进库；已经有规则就不动。"""
        try:
            if self.store.list_rules(city="杭州"):
                return
            proposal_id = "seed-hangzhou"
            data = CITY_RULES["杭州"]
            for kind, plan in data["kinds"].items():
                self.store.add_rule_proposal(
                    "杭州", kind,
                    [[start, end] for start, end in plan["windows"]],
                    {str(day): list(tails)
                     for day, tails in (plan["tails"] or {}).items()},
                    all_numbers=plan["tails"] is None,
                    scope=plan["scope"], note=data["note"],
                    source_title="内置规则（D107）",
                    quote="内置规则（D107），未附官方链接",
                    effective_from=data["updated"],
                    origin="builtin", proposal_id=proposal_id,
                )
            self.store.confirm_rule(proposal_id)
        except Exception:
            # 库坏了也不能让限行工具整个不可用；调用方会退回内置规则
            pass

    # ---------- 读 ----------

    def check(self, city, plate="", plate_kind="", now=None):
        city = str(city or "").strip()
        if not city:
            return None
        plate = str(plate or "").strip().upper()
        kind = str(plate_kind or "").strip().lower()
        if kind not in KIND_LABELS:
            kind = _guess_kind(plate)
        try:
            rule = self.store.active_rule(city, kind)
        except Exception:
            rule = None
        if rule is None:
            return check(city, plate, kind, now)   # 内置样例兜底
        return evaluate(rule, plate, kind, now)

    def active(self, city=""):
        try:
            return self.store.list_rules(status="active", city=city)
        except Exception:
            return []

    def pending(self, city=""):
        try:
            return self.store.list_rules(status="proposed", city=city)
        except Exception:
            return []

    def gaps(self):
        try:
            return self.store.list_rule_gaps()
        except Exception:
            return []

    # ---------- 写 ----------

    def propose(self, city, plate_kind, windows, tails, all_numbers=False,
                scope="", note="", source_url="", source_title="", quote="",
                effective_from="", proposal_id=""):
        proposal_id = str(proposal_id or "").strip() or uuid.uuid4().hex
        result = self.store.add_rule_proposal(
            city, plate_kind, windows, tails, all_numbers=all_numbers,
            scope=scope, note=note, source_url=source_url,
            source_title=source_title, quote=quote,
            effective_from=effective_from, origin="llm",
            proposal_id=proposal_id,
        )
        return result["proposal_id"], result["rules"]

    def confirm(self, rule_id):
        return self.store.confirm_rule_row(rule_id)

    def reject(self, rule_id):
        return self.store.reject_rule_row(rule_id)

    def record_gap(self, city, plate_kind="", question=""):
        return self.store.record_rule_gap(city, plate_kind, question)


def evaluate(rule, plate="", plate_kind="", now=None):
    """给一条库里的规则，算今天/现在限不限（纯函数，不碰数据库）。"""
    now = now or datetime.now()
    day = now.date()
    is_workday, holiday_source = _is_workday(day)
    plate = str(plate or "").strip().upper()
    kind = str(plate_kind or "").strip().lower()
    if kind not in KIND_LABELS:
        kind = _guess_kind(plate)

    tails_map = {int(key): list(value)
                 for key, value in (rule.get("tails") or {}).items()
                 if str(key).isdigit()}
    all_numbers = bool(rule.get("all_numbers"))
    tails = []
    if is_workday and not all_numbers:
        tails = tails_map.get(day.weekday(), [])
    all_numbers_today = is_workday and all_numbers
    tail = _tail_digit(plate) if plate else None
    if not is_workday:
        restricted_today = False
    elif all_numbers_today:
        restricted_today = True
    elif tail is not None and tails_map:
        restricted_today = tail in tails
    else:
        restricted_today = None

    restricted_now = False
    windows = rule.get("windows") or []
    if restricted_today:
        for start, end in windows:
            if _in_window(now.time(), start, end):
                restricted_now = True
                break

    checked = _as_date(rule.get("checked_at") or rule.get("confirmed_at"))
    stale = bool(checked and (date.today() - checked).days > REVIEW_DAYS)
    return {
        "city": rule.get("city") or "",
        "date": day.isoformat(),
        "weekday": _WEEKDAYS[day.weekday()],
        "is_workday": is_workday,
        "holiday_source": holiday_source,
        "plate": plate,
        "plate_kind": kind,
        "plate_kind_label": KIND_LABELS.get(kind, kind),
        "tail": tail,
        "tails": tails,
        "all_numbers": all_numbers_today,
        "windows": ["%s-%s" % (pair[0], pair[1])
                    for pair in windows if len(pair) >= 2],
        "restricted_today": restricted_today,
        "restricted_now": restricted_now,
        "scope": rule.get("scope") or "",
        "note": rule.get("note") or "",
        "source": rule.get("source_title") or "内置规则",
        "source_url": rule.get("source_url") or "",
        "updated": rule.get("effective_from") or (
            checked.isoformat() if checked else ""),
        "stale": stale,
        "effective_from": rule.get("effective_from") or "",
        "quote": rule.get("quote") or "",
    }


def check(city, plate="", plate_kind="", now=None):
    """内置样例的纯函数入口（没有库时/测试用）。"""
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
    if not is_workday:
        restricted_today = False
    elif all_numbers:
        restricted_today = True
    elif tail is not None and plan["tails"]:
        restricted_today = tail in tails
    else:
        restricted_today = None
    restricted_now = False
    if restricted_today:
        for start, end in plan["windows"]:
            if _in_window(now.time(), start, end):
                restricted_now = True
                break
    return {
        "city": city, "date": day.isoformat(),
        "weekday": _WEEKDAYS[day.weekday()], "is_workday": is_workday,
        "holiday_source": holiday_source, "plate": plate,
        "plate_kind": kind, "plate_kind_label": plan["label"],
        "tail": tail, "tails": tails, "all_numbers": all_numbers,
        "windows": ["%s-%s" % pair for pair in plan["windows"]],
        "restricted_today": restricted_today,
        "restricted_now": restricted_now,
        "scope": plan["scope"], "note": rule["note"],
        "source": rule["source"], "source_url": "",
        "updated": rule["updated"], "stale": False,
        "effective_from": "", "quote": "",
    }


def cities():
    return sorted(CITY_RULES)


def has_city(city):
    return str(city or "").strip() in CITY_RULES


def is_official(url):
    try:
        host = urlparse(str(url or "")).hostname or ""
    except ValueError:
        return False
    return host == "gov.cn" or host.endswith(".gov.cn")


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


def _as_date(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None
