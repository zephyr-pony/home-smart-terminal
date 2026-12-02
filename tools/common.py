"""工具注册的公共构件：造条目、夹参数、把日期说成「11月25日（周三）」。

每个工具是 `{"schema": OpenAI JSON Schema, "execute": 可调用函数}`。
"""

from datetime import datetime, timedelta


def _clamp_int(value, default, low, high):
    """把 LLM 传来的数值参数限制在安全范围内（缺省/非法值回退）。"""
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    return max(low, min(value, high))


def _build(name, description, properties, required, execute):
    """构造一个标准工具条目。"""
    return {
        "schema": {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        },
        "execute": execute,
    }


_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _cn_date(when):
    """中文日期（语音里念得出来的那种）：2026年11月26日（周四）。"""
    return "%d年%d月%d日（%s）" % (
        when.year, when.month, when.day, _WEEKDAYS[when.weekday()]
    )


def _utc_offset(when):
    """时区偏移写成 UTC+08:00，别只给 CST（它有好几种含义）。"""
    offset = when.utcoffset()
    if offset is None:
        return ""
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return "UTC%s%02d:%02d" % (sign, minutes // 60, minutes % 60)
