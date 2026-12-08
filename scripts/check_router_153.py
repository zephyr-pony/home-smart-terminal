"""D153 验证：带任务清单时，2B 能不能选对完成/改期/取消/改任务。"""
import json
import time

import requests

URL = "http://100.65.193.64:18084/v1/chat/completions"
SYS = ("你是家庭助手小马。用中文理解和回答；"
       "工具参数照抄用户原话里的中文，不要翻译，不要编日期。")

TOOLS = [
    ("memory_search", "搜索家庭记忆库，返回相关记忆片段。", {"keywords": {"type": "string"}}),
    ("memory_store", "存储一条新记忆到家庭记忆库。",
     {"text": {"type": "string"}, "summary": {"type": "string"}}),
    ("time_now", "现在几点、今天几号星期几，以及日期推算。", {"offset_days": {"type": "integer"}}),
    ("calc", "精确算术：折扣、分摊、百分比。", {"expression": {"type": "string"}}),
    ("item_add", "添加一个会过期的物品到物品清单。",
     {"name": {"type": "string"}, "expiry_date": {"type": "string"}}),
    ("item_search", "按名称查找物品清单。", {"keyword": {"type": "string"}}),
    ("family_search", "一次查完物品清单、家庭记忆和待办任务。", {"keyword": {"type": "string"}}),
    ("task_add", "创建账单、日程或自定义提醒。",
     {"type": {"type": "string"}, "title": {"type": "string"}, "due_at": {"type": "string"}}),
    ("task_list", "列出任务/日程。", {"status": {"type": "string"}}),
    ("task_complete", "把任务标记为完成。", {"task_id": {"type": "integer"}}),
    ("task_postpone", "把任务往后顺延。",
     {"task_id": {"type": "integer"}, "due_at": {"type": "string"}}),
    ("task_cancel", "取消任务（不删除记录）。", {"task_id": {"type": "integer"}}),
    ("task_update", "修改已存在的任务。",
     {"task_id": {"type": "integer"}, "title": {"type": "string"}}),
    ("fact_store", "保存结构化事实。",
     {"subject": {"type": "string"}, "predicate": {"type": "string"}, "value": {"type": "string"}}),
    ("fact_search", "查家里固定下来的信息。", {"query": {"type": "string"}}),
    ("home_query", "查家里的智能设备状态。", {"keyword": {"type": "string"}}),
    ("weather_query", "查天气。", {"location": {"type": "string"}}),
    ("web_search", "上网搜。", {"query": {"type": "string"}}),
]
SCHEMAS = [{"type": "function", "function": {
    "name": n, "description": d,
    "parameters": {"type": "object", "properties": p, "required": []},
}} for n, d, p in TOOLS]

NOTE = """现在挂着的任务（用户说「完成了/改到/不用了」时 task_id 从这里选，选不到就不要调那个工具）：
#13 取快递（2026-11-25T15:00:00）
#38 交电费（2026-12-10T15:00:00）
#40 开家长会（2026-12-12T19:00:00）
#41 交水费（2026-12-12T10:00:00）"""

# (说法, 期望工具, 期望 task_id 或 None)
CASES = [
    ("电费交了", "task_complete", 38),
    ("交水费我交过了", "task_complete", 41),
    ("家长会开完了", "task_complete", 40),
    ("快递取回来了", "task_complete", 13),
    ("取快递改到后天", "task_postpone", 13),
    ("交电费推到下周一", "task_postpone", 38),
    ("家长会改到周五", "task_postpone", 40),
    ("取快递不用了", "task_cancel", 13),
    ("取消交水费", "task_cancel", 41),
    ("家长会不去了", "task_cancel", 40),
    # 负例：清单里没有的，不该动手
    ("燃气费交了", None, None),
    ("物业费交了", None, None),
    # 问句：应该去查，不该标完成
    ("电费交了吗", "task_list", None),
    # 正常工具：不能被新数据带坏
    ("今天几号", "time_now", None),
    ("天气怎么样", "weather_query", None),
    ("帮我算一下 88 打七折", "calc", None),
    ("明天提醒我交水费", "task_add", None),
    ("家里还有牛奶吗", "item_search", None),
]


def call(text):
    body = {
        "messages": [
            {"role": "system", "content": SYS + "\n\n" + NOTE},
            {"role": "user", "content": text},
        ],
        "tools": SCHEMAS,
        "temperature": 0,
        "max_tokens": 96,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    t0 = time.monotonic()
    resp = requests.post(URL, json=body, timeout=30)
    resp.raise_for_status()
    seconds = time.monotonic() - t0
    message = ((resp.json().get("choices") or [{}])[0].get("message") or {})
    calls = message.get("tool_calls") or []
    if not calls:
        return None, {}, seconds
    fn = (calls[0].get("function") or {})
    args = fn.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return fn.get("name"), args or {}, seconds


ok = bad = 0
print("%-20s %-16s %-16s %s" % ("说法", "期望", "实际", "结果"))
print("-" * 76)
for text, want_tool, want_id in CASES:
    name, args, seconds = call(text)
    good = (name == want_tool)
    if good and want_id is not None:
        good = int(args.get("task_id") or 0) == want_id
    if good:
        ok += 1
    else:
        bad += 1
    shown = "%s%s" % (name or "(不调工具)",
                      ("#" + str(args["task_id"])) if args.get("task_id") else "")
    print("%-20s %-16s %-16s %s  %.2fs" % (
        text, want_tool or "(不调)", shown, "✅" if good else "✗", seconds))

print("-" * 76)
print("通过 %d / %d" % (ok, ok + bad))
