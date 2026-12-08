"""本地第一轮工具路由（D137）。

用微调过的 2B（llama.cpp 服务）在 0.1 秒内决定「调哪个工具 + 参数」，
然后把它当成模型第一轮的 tool_call 交回 agent loop——后面的参数护栏、
确认流程、回复校验全部照旧。判不出来、超时、服务没开，就返回 None，
调用方走原来的云端路径，行为完全不变。

注意：这里只负责「提前决定」，不执行任何工具、不写库、不碰确认流程。
"""

import json
import re
import time

import requests

# 训练时用的系统提示（与 SFT 数据一致，改了要重训）
SYSTEM = (
    "你是家庭助手小马。用中文理解和回答；"
    "工具参数照抄用户原话里的中文，不要翻译，不要编日期。"
)

# 与训练时一样的精简：描述只留第一句（≤40 字），参数只留名字和类型
_DESC_LIMIT = 40


def lean_schema(schema):
    """把工具 schema 压成训练时的形状（多余的描述会改变输入分布）。"""
    fn = schema.get("function") or {}
    desc = " ".join((fn.get("description") or "").split())
    for mark in ("。", "；", "\n"):
        cut = desc.find(mark)
        if 0 < cut <= _DESC_LIMIT:
            desc = desc[:cut + 1]
            break
    else:
        desc = desc[:_DESC_LIMIT]
    params = fn.get("parameters") or {}
    props = {
        name: {"type": (value or {}).get("type", "string")}
        for name, value in (params.get("properties") or {}).items()
    }
    return {"type": "function", "function": {
        "name": fn.get("name", ""),
        "description": desc,
        "parameters": {
            "type": "object",
            "properties": props,
            "required": params.get("required") or [],
        },
    }}


def parse_call(message):
    """从 OpenAI 风格的返回里取 (name, arguments)。兼容 XML 老格式。"""
    calls = message.get("tool_calls") or []
    if calls:
        fn = (calls[0] or {}).get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        return fn.get("name"), (args if isinstance(args, dict) else {})
    text = message.get("content") or ""
    match = re.search(r'<function\s+name="([a-zA-Z0-9_]+)"', text)
    if not match:
        return None, {}
    params = {}
    for pm in re.finditer(r'<param\s+name="([^"]+)">(.*?)</param>', text, re.S):
        params[pm.group(1)] = pm.group(2).strip()
    return match.group(1), params


def tool_call_message(name, arguments, index=0):
    """把决定包装成模型第一轮会返回的那种 dict，交回 agent loop。"""
    return {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "local-router-%d" % index,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments or {}, ensure_ascii=False),
                    },
                }],
            },
            "finish_reason": "tool_calls",
        }]
    }


class LocalRouter:
    """一个 llama.cpp/OpenAI 兼容端点；allowed 是它训练过的工具名。"""

    def __init__(self, url, allowed, timeout=1.5, post=None, cooldown=60.0):
        self.url = url
        self.allowed = set(allowed or ())
        self.timeout = timeout
        self._post = post or requests.post
        self.last_error = ""
        # 服务没开/超时后先冷 60 秒：否则每条消息都要白等一个 timeout，
        # 3070 关机时那是实打实的回归。
        self.cooldown = cooldown
        self._down_until = 0.0

    def decide(self, text, schemas, allow_extra=(), context="", task_note="",
               task_tools=()):
        """返回 {"name", "arguments", "seconds"} 或 None（不调工具 / 失败）。

        `allow_extra` 是本轮额外可选的工具名（设备 MCP 工具：音量、亮度、拍照）。
        它们没进训练集，但 schema 和系统工具长得一样，实测能正确选（2026-12-07）。
        只放宽「能选哪些」，判不出来照样返回 None 交回云端。

        `task_note` / `task_tools` 处理「需要 task_id 的工具」（D153）。
        **不能一开始就把任务清单塞进 system**：清单里会有「买牛奶」，用户问
        「牛奶是什么牌子的」就被拽到 family_search（2026-12-08 实测，新旧模型都中）。
        所以分两步：
        1. 先不带清单问一次。不是要动任务，就到此为止，跟以前完全一样；
        2. 只有它选了 `task_tools` 里的工具，才带着清单重问一次拿 id。
           第二次如果改选了别的工具，说明清单反而把它带偏了——直接返回 None
           交回云端，不冒险。
        """
        if time.monotonic() < self._down_until:
            return None
        first = self._request(text, schemas, allow_extra, "")
        if first is None:
            return None
        name = first.get("name")
        if not task_note or name not in set(task_tools or ()):
            return first
        second = self._request(text, schemas, allow_extra, task_note)
        if second is None or second.get("name") not in set(task_tools or ()):
            # 带上清单反而选了别的：说明清单在干扰，不采纳
            return None
        return second

    def _request(self, text, schemas, allow_extra, context):
        """发一次请求，返回 {"name", "arguments", "seconds"} 或 None。"""
        extra = set(allow_extra or ())
        allowed = self.allowed | extra
        tools = [
            lean_schema(s) for s in schemas
            if (s.get("function") or {}).get("name") in allowed
        ]
        if not tools:
            return None
        system = SYSTEM if not context else (SYSTEM + "\n\n" + str(context))
        body = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": text},
            ],
            "tools": tools,
            "temperature": 0,
            "max_tokens": 96,
            # 小模型默认会先思考，96 个 token 会被思考吃光
            "chat_template_kwargs": {"enable_thinking": False},
        }
        started = time.monotonic()
        try:
            resp = self._post(self.url, json=body, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # 服务没开 / 超时 / 端口错：静默回落云端
            self.last_error = "%s: %s" % (type(exc).__name__, str(exc)[:80])
            self._down_until = time.monotonic() + self.cooldown
            print("⚠️ 本地路由不可用，%d 秒内走云端：%s" % (
                int(self.cooldown), self.last_error))
            return None
        message = ((data.get("choices") or [{}])[0].get("message") or {})
        name, arguments = parse_call(message)
        if name not in allowed:
            return None
        self.last_error = ""
        self._down_until = 0.0
        return {
            "name": name,
            "arguments": arguments if isinstance(arguments, dict) else {},
            "seconds": time.monotonic() - started,
        }
# 要 task_id 的工具：本地路由只有选中这几个，才需要任务清单（D153）
TASK_ID_TOOLS = ("task_complete", "task_postpone", "task_cancel",
                 "task_update")


def from_config():
    """按 .env 建一个；没启用或没配工具名就返回 None（不注册、不打扰）。"""
    from config import (LOCAL_ROUTER_ENABLED, LOCAL_ROUTER_TIMEOUT,
                        LOCAL_ROUTER_TOOLS, LOCAL_ROUTER_URL)
    if not LOCAL_ROUTER_ENABLED:
        return None
    names = [name.strip() for name in (LOCAL_ROUTER_TOOLS or "").split(",")
             if name.strip()]
    if not names:
        return None
    return LocalRouter(LOCAL_ROUTER_URL, names, LOCAL_ROUTER_TIMEOUT)
