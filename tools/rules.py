"""限行规则提案（D109）：模型查完官方公告后，把规则记成待确认。

为什么不让模型直接写 active：限行错一次可能吃罚单。这里只做三件事：
1. 校验字段（时段/尾号/号牌类型）是不是能算；
2. 抓一次来源页面，确认 `quote` 确实是原文里的子串（防止编来源）；
3. 写进 `proposed`，等用户在网页「设置 → 限行规则」点采纳。
"""

import re
from urllib.parse import urlparse

from adapters import web

from .common import _build


def get_rule_tools(rules):
    return [
        _build(
            name="rule_propose",
            description=(
                "把查到的**官方**限行规则记成待确认提案（不会立即生效，要用户在网页确认）。"
                "只用于「今天限几号/尾号/时段」这类政策；某条具体路线会不会限用 driving_restriction。"
                "调用前必须先用 web_search 找到政府/交警公告，并用 web_fetch 读过原文；"
                "quote 必须原样摘录页面里的一段话（代码会重新抓页面核对，摘错会被拒）。"
                "windows 形如 [\"07:00-09:00\",\"16:30-18:30\"]；"
                "tails 形如 {\"0\":[1,9],\"1\":[2,8],...}（0=周一，6=周日）；"
                "全号段限行时 all_numbers=true、tails 留空。"
                "来源不是 .gov.cn 也能提，但网页会标「非政府域名」，让用户自己判断。"
            ),
            properties={
                "city": {"type": "string", "description": "城市名，如「上海」"},
                "plate_kind": {
                    "type": "string",
                    "enum": ["local", "regional", "foreign"],
                    "description": "local=本地号牌 / regional=区域号牌 / foreign=外地号牌",
                },
                "windows": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "限行时段，如 [\"07:00-09:00\",\"16:30-18:30\"]",
                },
                "tails": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                    "description": "尾号规则 {\"0\":[1,9],...}，0=周一；全号段可留空",
                },
                "all_numbers": {
                    "type": "boolean",
                    "description": "是否全号段限行（区域号牌/外地号牌常见）",
                },
                "scope": {"type": "string", "description": "限行范围，如「绕城内高架、快速路」"},
                "note": {"type": "string", "description": "补充说明，如地面道路是否限"},
                "source_url": {"type": "string", "description": "官方公告链接（http/https）"},
                "source_title": {"type": "string", "description": "公告标题/发布单位"},
                "quote": {"type": "string", "description": "原文摘录（会重新抓页面核对）"},
                "effective_from": {"type": "string", "description": "生效日期 YYYY-MM-DD，可不填"},
            },
            required=["city", "plate_kind", "windows", "source_url",
                      "source_title", "quote"],
            execute=lambda city, plate_kind, windows, tails=None,
                           all_numbers=False, scope="", note="", source_url="",
                           source_title="", quote="", effective_from="": _propose(
                rules, city, plate_kind, windows, tails, all_numbers, scope,
                note, source_url, source_title, quote, effective_from,
            ),
        ),
    ]


def _propose(rules, city, plate_kind, windows, tails, all_numbers, scope,
             note, source_url, source_title, quote, effective_from):
    city = str(city or "").strip()
    if not city:
        return "城市是空的，没法提案。"
    if plate_kind not in ("local", "regional", "foreign"):
        return "号牌类型只能是 local / regional / foreign。"
    try:
        windows = _parse_windows(windows)
        tails = _parse_tails(tails, all_numbers)
    except ValueError as exc:
        return "字段不合格：%s" % exc

    source_url = str(source_url or "").strip()
    if not web.is_public_url(source_url):
        return "来源必须是公网 http/https 地址。"
    quote = str(quote or "").strip()
    if len(quote) < 10:
        return "quote 太短，摘一段能说明规则的原文（至少 10 个字）。"
    try:
        page = web.fetch(source_url, max_chars=20000)
    except Exception as exc:
        return "来源页面打不开：%s" % exc
    if _norm(quote) not in _norm(page):
        return ("来源页面里没找到这段原文，先别记。"
                "请把 quote 改成页面上原样的一句话（不要改写、不要摘别的页面）。")

    existing = [row for row in rules.pending(city)
                if row["plate_kind"] == plate_kind
                and row["source_url"] == source_url]
    if existing:
        return "这个城市/号牌/来源已经有一条待确认的规则了，去网页上确认或拒绝它。"

    proposal_id, rows = rules.propose(
        city, plate_kind, windows, tails,
        all_numbers=bool(all_numbers), scope=scope, note=note,
        source_url=source_url, source_title=source_title, quote=quote,
        effective_from=effective_from,
    )
    official = _is_official(source_url)
    return ("已记成待确认（提案 %s，%d 条）。来源%s：%s\n"
            "去网页「设置 → 限行规则」点「采纳」后才会生效；现在还不能拿它回答。"
            % (proposal_id[:8], len(rows),
               "（政府域名）" if official else "（**非政府域名**，采纳前请自己核对）",
               source_title or source_url))


def _parse_windows(value):
    windows = []
    for item in value or []:
        text = str(item or "").strip()
        if "-" not in text:
            raise ValueError("时段要写成 07:00-09:00")
        start, end = [part.strip() for part in text.split("-", 1)]
        for part in (start, end):
            if not re.match(r"^\d{2}:\d{2}$", part):
                raise ValueError("时段要写成 HH:MM-HH:MM")
            hour, minute = [int(piece) for piece in part.split(":")]
            if hour > 23 or minute > 59:
                raise ValueError("时段不是有效时间")
        if _minutes(start) >= _minutes(end):
            raise ValueError("时段的开始要早于结束")
        windows.append([start, end])
    if not windows:
        raise ValueError("至少要给一个限行时段")
    return windows[:6]


def _parse_tails(value, all_numbers):
    if all_numbers:
        return {}
    if not isinstance(value, dict) or not value:
        raise ValueError("不是全号段限行时，tails 要给周几→尾号")
    tails = {}
    for key, digits in value.items():
        try:
            day = int(key)
        except (TypeError, ValueError):
            raise ValueError("tails 的键是 0-6（0=周一）")
        if day < 0 or day > 6:
            raise ValueError("tails 的键是 0-6（0=周一）")
        numbers = []
        for digit in digits or []:
            try:
                number = int(digit)
            except (TypeError, ValueError):
                raise ValueError("尾号只能是 0-9")
            if number < 0 or number > 9:
                raise ValueError("尾号只能是 0-9")
            numbers.append(number)
        tails[str(day)] = sorted(set(numbers))
    return tails


def _norm(text):
    return re.sub(r"\s+", "", str(text or ""))


def _minutes(text):
    hour, minute = [int(piece) for piece in text.split(":")]
    return hour * 60 + minute


def _is_official(url):
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return False
    return host == "gov.cn" or host.endswith(".gov.cn")
