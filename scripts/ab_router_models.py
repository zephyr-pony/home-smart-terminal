"""同一句话问 10 遍，比新旧两个 GGUF 的稳定性（D153 复盘）。

为什么要这样测：单次 45 条里「牛奶是什么牌子的」只跑一次，44/45 就判了「新模型
伤了 fact_search」。但同一句在新模型上本来就会抖（三次里两次对）。所以要的是
**翻转率**，不是一次的对错。

用法（本机）：
    python scripts/ab_router_models.py old      # 测旧模型（当前跑着的）
    python scripts/ab_router_models.py new      # 测新模型
"""
import collections
import json
import sys

import requests

URL = "http://100.65.193.64:18084/v1/chat/completions"
SYS = ("你是家庭助手小马。用中文理解和回答；"
       "工具参数照抄用户原话里的中文，不要翻译，不要编日期。")


def lean(n, d, p=None):
    return {"type": "function", "function": {
        "name": n, "description": d,
        "parameters": {"type": "object", "properties": p or {}, "required": []}}}


# 14 工具：和线上白名单一致（拿掉 4 个 task_* 动作工具）
TOOLS_14 = [
    lean("memory_search", "搜索家庭记忆库，返回相关记忆片段（每条带 [存储日期] 前缀）。", {"keywords": {"type": "string"}}),
    lean("memory_store", "存储一条新记忆到家庭记忆库。", {"text": {"type": "string"}, "summary": {"type": "string"}}),
    lean("time_now", "现在几点、今天几号星期几，以及日期推算。", {"offset_days": {"type": "integer"}}),
    lean("calc", "精确算术：折扣、分摊、百分比、单位换算里的乘除。", {"expression": {"type": "string"}}),
    lean("item_add", "添加一个会过期的物品（食品/药品等）到物品清单。", {"name": {"type": "string"}, "expiry_date": {"type": "string"}}),
    lean("item_search", "按名称查找物品清单。", {"keyword": {"type": "string"}}),
    lean("family_search", "一次查完物品清单、家庭记忆和待办任务。", {"keyword": {"type": "string"}}),
    lean("task_add", "创建账单、日程或自定义提醒。", {"type": {"type": "string"}, "title": {"type": "string"}, "due_at": {"type": "string"}}),
    lean("task_list", "列出任务/日程。", {"status": {"type": "string"}}),
    lean("fact_store", "保存结构化事实，如户号、地址、品牌、型号、偏好。", {"subject": {"type": "string"}, "predicate": {"type": "string"}, "value": {"type": "string"}}),
    lean("fact_search", "查家里固定下来的信息（结构化事实）：户号、账号、密码、地址、电话、车牌、品牌型号", {"query": {"type": "string"}}),
    lean("home_query", "查家里的智能设备状态（灯、空调、净水器滤芯、摄像头……）。", {"keyword": {"type": "string"}}),
    lean("weather_query", "查天气。", {"location": {"type": "string"}}),
    lean("web_search", "上网搜。", {"query": {"type": "string"}}),
]

# 每句都标「可以接受的答案」。family_search 也查记忆，对事实检索不算错得离谱，
# 但这一轮要区分的是 fact_search 的稳定性，所以分开记。
CASES = [
    ("牛奶是什么牌子的", ("fact_search",), ("fact_list",)),
    ("牛奶是什么牌子", ("fact_search",), ("fact_list",)),
    ("电费户号是多少", ("fact_search",), ("fact_list",)),
    ("家里电费户号是多少", ("fact_search",), ("fact_list",)),
    ("净水器什么型号", ("fact_search",), ("fact_list",)),
    ("今天几号", ("time_now",), ()),
    ("电费交了", ("task_list",), ("memory_store",)),
]

ROUNDS = 10


def ask(text, tools):
    body = {
        "messages": [{"role": "system", "content": SYS},
                     {"role": "user", "content": text}],
        "tools": tools,
        "temperature": 0.3,     # 生产是 0，但这里要看「分布」，不是选一个确定结果
        "max_tokens": 96,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    resp = requests.post(URL, json=body, timeout=60)
    resp.raise_for_status()
    message = ((resp.json().get("choices") or [{}])[0].get("message") or {})
    calls = message.get("tool_calls") or []
    if not calls:
        return "(不调工具)"
    return (calls[0].get("function") or {}).get("name") or "(?)"


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else "unknown"
    print("模型: %s    每句 %d 次    temperature=0.3" % (tag, ROUNDS))
    print("=" * 78)

    total_ok = total_n = 0
    for text, want, also_ok in CASES:
        counter = collections.Counter()
        for _ in range(ROUNDS):
            try:
                counter[ask(text, TOOLS_14)] += 1
            except Exception as exc:
                counter["错误:%s" % type(exc).__name__] += 1
        good = sum(counter[n] for n in want + also_ok)
        total_ok += good
        total_n += ROUNDS
        dist = " ".join("%s×%d" % (k, v) for k, v in counter.most_common())
        print("%-18s %2d/%2d  %s" % (text, good, ROUNDS, dist[:56]))

    print("=" * 78)
    print("合计 %d/%d（%.0f%%）" % (total_ok, total_n, total_ok * 100.0 / total_n))


if __name__ == "__main__":
    main()
