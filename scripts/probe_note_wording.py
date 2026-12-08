"""测清单措辞的影响（D153）：同一句话，清单怎么写会决定判成 fact_search 还是 family_search。"""
import requests

URL = "http://100.65.193.64:18084/v1/chat/completions"
SYS = ("你是家庭助手小马。用中文理解和回答；"
       "工具参数照抄用户原话里的中文，不要翻译，不要编日期。")


def lean(n, d, p=None):
    return {"type": "function", "function": {
        "name": n, "description": d,
        "parameters": {"type": "object", "properties": p or {}, "required": []}}}


TOOLS = [
    lean("memory_search", "搜索家庭记忆库，返回相关记忆片段（每条带 [存储日期] 前缀）。", {"keywords": {"type": "string"}}),
    lean("memory_store", "存储一条新记忆到家庭记忆库。", {"text": {"type": "string"}, "summary": {"type": "string"}}),
    lean("time_now", "现在几点、今天几号星期几，以及日期推算。", {"offset_days": {"type": "integer"}}),
    lean("calc", "精确算术：折扣、分摊、百分比、单位换算里的乘除。", {"expression": {"type": "string"}}),
    lean("item_add", "添加一个会过期的物品（食品/药品等）到物品清单。", {"name": {"type": "string"}, "expiry_date": {"type": "string"}}),
    lean("item_search", "按名称查找物品清单。", {"keyword": {"type": "string"}}),
    lean("family_search", "一次查完物品清单、家庭记忆和待办任务。", {"keyword": {"type": "string"}}),
    lean("task_add", "创建账单、日程或自定义提醒。", {"type": {"type": "string"}, "title": {"type": "string"}, "due_at": {"type": "string"}}),
    lean("task_list", "列出任务/日程。", {"status": {"type": "string"}}),
    lean("task_complete", "把任务标记为完成。", {"task_id": {"type": "integer"}}),
    lean("task_postpone", "把任务往后顺延。", {"task_id": {"type": "integer"}, "due_at": {"type": "string"}}),
    lean("task_cancel", "取消任务（不删除记录）。", {"task_id": {"type": "integer"}}),
    lean("task_update", "修改已存在的任务。", {"task_id": {"type": "integer"}, "title": {"type": "string"}}),
    lean("fact_store", "保存结构化事实，如户号、地址、品牌、型号、偏好。", {"subject": {"type": "string"}, "predicate": {"type": "string"}, "value": {"type": "string"}}),
    lean("fact_search", "查家里固定下来的信息（结构化事实）：户号、账号、密码、地址、电话、车牌、品牌型号", {"query": {"type": "string"}}),
    lean("home_query", "查家里的智能设备状态（灯、空调、净水器滤芯、摄像头……）。", {"keyword": {"type": "string"}}),
    lean("weather_query", "查天气。", {"location": {"type": "string"}}),
    lean("web_search", "上网搜。", {"query": {"type": "string"}}),
]

TASKS = "#12 买牛奶（2026-12-09T18:00:00）\n#38 交电费（2026-12-10T15:00:00）"

NOTES = {
    "A 现在版（强调从这选）": "现在挂着的任务（用户说「完成了/改到/不用了」时 task_id 从这里选，选不到就不要调那个工具）：\n" + TASKS,
    "B 改成参考语气": "参考：这个家当前挂着的几条待办，仅用于 task_complete/task_postpone/task_cancel/task_update 填 task_id。纯查询类问题不要参考它。\n" + TASKS,
    "C 只列 id 和标题": "待办列表：\n" + TASKS,
    "D 明说不影响查事实": "待办列表（只用于改任务；问东西/问品牌/问户号时完全不参考）：\n" + TASKS,
    "E 无清单": "",
}

CASES = [
    ("牛奶是什么牌子的", "fact_search"),
    ("电费户号是多少", "fact_search"),
    ("电费交了", "task_complete"),
    ("取消买牛奶", "task_cancel"),
    ("今天几号", "time_now"),
]


def probe(text, note):
    system = SYS if not note else SYS + "\n\n" + note
    body = {"messages": [{"role": "system", "content": system},
                         {"role": "user", "content": text}],
            "tools": TOOLS, "temperature": 0, "max_tokens": 96,
            "chat_template_kwargs": {"enable_thinking": False}}
    r = requests.post(URL, json=body, timeout=30)
    m = ((r.json().get("choices") or [{}])[0].get("message") or {})
    c = m.get("tool_calls") or []
    return c[0]["function"]["name"] if c else "(不调)"


for label, note in NOTES.items():
    row = []
    for text, want in CASES:
        got = probe(text, note)
        row.append("%s:%s" % (text[:4], "✅" if got == want else "✗" + got))
    print("%-22s %s" % (label, "  ".join(row)))
