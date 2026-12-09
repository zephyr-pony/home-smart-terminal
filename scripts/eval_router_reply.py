"""验证 2B 会不会「看到工具回执说一句人话」（D157）。

和训练数据**刻意不重合**：这里用的句子和回执都是新写的，训完能在这些句子上
说对，才说明学到的是「照着回执说」而不是背下了训练集。

两件事分开测，因为它们的失败方式不一样：
  - `reply`：工具已执行，要回一句确认。以前 0/5（全说「好呀，你说。」）
  - `chat` ：闲聊，不该调工具，也不该是那一句固定的客套

用法（对着 3070 上的 llama-server）：
    python scripts/eval_router_reply.py
    python scripts/eval_router_reply.py --url http://127.0.0.1:18084/v1/chat/completions
"""
import argparse
import json
import re
import sys

import requests

DEFAULT_URL = "http://192.168.0.136:18084/v1/chat/completions"

# 训练时那句 SYSTEM（改了要连带重训）
SYSTEM = ("你是家庭助手小马。用中文理解和回答；"
          "工具参数照抄用户原话里的中文，不要翻译，不要编日期。")

# 精简 schema（和线上 lean_schema 同形，只留名字和类型）
def lean(name, desc, props):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props,
                       "required": [k for k in props]}}}


TOOLS = [
    lean("fact_store", "存一条结构化事实。", {"subject": {"type": "string"},
                                          "predicate": {"type": "string"},
                                          "value": {"type": "string"}}),
    lean("task_add", "新建提醒/任务。", {"title": {"type": "string"},
                                     "due_at": {"type": "string"}}),
    lean("item_add", "记一样物品和到期日。", {"name": {"type": "string"},
                                        "expiry_date": {"type": "string"}}),
    lean("memory_store", "存一条记忆。", {"text": {"type": "string"},
                                      "summary": {"type": "string"}}),
]

# (用户原话, 工具名, 回执, 回复里必须出现的字, 绝对不能出现的字)
REPLY_CASES = [
    ("燃气户号是55667788", "fact_store",
     "已保存：家 · 燃气户号 = 55667788", ("55667788",), ()),
    ("洗衣机的品牌是海尔", "fact_store",
     "已保存：洗衣机 · 品牌 = 海尔（原值 小天鹅 已失效）", ("海尔",), ("小天鹅只是旧值",)),
    ("明天早上九点提醒我买菜", "task_add",
     "已创建任务 #77：买菜，时间 2026-12-09T09:00:00", ("买菜",), ()),
    ("鸡蛋下周一过期", "item_add",
     "已添加物品：鸡蛋，到期日 2026-12-14", ("鸡蛋",), ()),
    ("记一下，雨伞在门口", "memory_store", "已存储", (), ()),
]

CHAT_CASES = [
    "谢谢你", "讲个笑话", "晚安", "你是谁", "我今天心情不好",
]

# 这一句是老毛病，出现就算失败
BAD_REPLY = "好呀，你说"


def _post(url, messages, want_tools=True, max_tokens=160):
    body = {"messages": messages, "temperature": 0, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False}}
    if want_tools:
        body["tools"] = TOOLS
    resp = requests.post(url, json=body, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    calls = msg.get("tool_calls") or []
    if calls:
        fn = calls[0].get("function") or {}
        return {"tool": fn.get("name"), "text": ""}
    return {"tool": None, "text": (msg.get("content") or "").strip()}


def check_reply(url):
    passed = 0
    for user, tool, receipt, must, must_not in REPLY_CASES:
        msgs = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call_0", "type": "function",
                "function": {"name": tool, "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_0", "content": receipt},
        ]
        out = _post(url, msgs)
        text = out["text"]
        problems = []
        if out["tool"]:
            problems.append("又调工具 %s" % out["tool"])
        if not text:
            problems.append("空回复")
        if BAD_REPLY in text:
            problems.append("还是那句固定客套")
        for needle in must:
            if needle not in text:
                problems.append("缺「%s」" % needle)
        for needle in must_not:
            if needle in text:
                problems.append("不该有「%s」" % needle)
        ok = not problems
        passed += 1 if ok else 0
        print("%s [回复] %-22s → %s%s" % (
            "✅" if ok else "❌", user, text[:44] or "(空)",
            "" if ok else "   ← " + "；".join(problems)))
    return passed, len(REPLY_CASES)


def check_chat(url):
    passed = 0
    for user in CHAT_CASES:
        out = _post(url, [{"role": "system", "content": SYSTEM},
                          {"role": "user", "content": user}])
        text = out["text"]
        problems = []
        if out["tool"]:
            problems.append("不该调工具 %s" % out["tool"])
        if not text:
            problems.append("空回复")
        if BAD_REPLY in text:
            problems.append("还是那句固定客套")
        ok = not problems
        passed += 1 if ok else 0
        print("%s [闲聊] %-22s → %s%s" % (
            "✅" if ok else "❌", user, text[:44] or "(空)",
            "" if ok else "   ← " + "；".join(problems)))
    return passed, len(CHAT_CASES)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    print("端点：%s\n" % args.url)
    print("=== 写回执 -> 说人话 ===")
    r_ok, r_n = check_reply(args.url)
    print("\n=== 闲聊 ===")
    c_ok, c_n = check_chat(args.url)

    print("\n写好回执 %d/%d    闲聊 %d/%d" % (r_ok, r_n, c_ok, c_n))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"reply": [r_ok, r_n], "chat": [c_ok, c_n]}, fh)
    return 0 if r_ok + c_ok == r_n + c_n else 1


if __name__ == "__main__":
    sys.exit(main())
