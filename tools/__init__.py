"""Agent 工具注册表 - 标准 Tool 定义（OpenAI function calling 协议）

每个工具 = {"schema": OpenAI JSON Schema（给 LLM 看）, "execute": 可调用函数}
模块自治：按领域分文件，`get_all_tools` 聚合，assistant.py 注册。
新增工具加到对应领域的文件里，agent loop 核心循环无需改动。
"""

from agent import lunar as lunar_mod
from memory import Memory

from .bus import get_bus_tools
from .channels import (get_agent_tool, get_capability_tools, get_file_tools,
                       get_skill_tools, get_thinking_tool)
from .docs import get_doc_tools
from .facts import get_entity_tools, get_fact_tools, get_profile_tools
from .home import (get_camera_tool, get_home_tools, get_printer_tool,
                   get_weather_tool)
from .items import get_items_tools
from .life import get_life_tools
from .rules import get_rule_tools
from .local import get_local_tools
from .memory import get_memory_tools
from .search import get_family_search_tool
from .tasks import get_task_tools
from .utility import (get_calc_tool, get_lunar_tool, get_time_tool)

__all__ = [
    "get_all_tools", "get_memory_tools", "get_task_tools", "get_items_tools",
    "get_entity_tools", "get_fact_tools", "get_profile_tools",
    "get_family_search_tool", "get_time_tool", "get_calc_tool",
    "get_lunar_tool", "get_weather_tool", "get_home_tools", "get_camera_tool",
    "get_local_tools", "get_rule_tools", "get_file_tools", "get_capability_tools", "get_skill_tools",
    "get_agent_tool", "get_thinking_tool", "get_printer_tool", "get_bus_tools",
    "get_life_tools",
]


def get_all_tools(memory: Memory, items=None, proposals=None, entities=None,
                  tasks=None, facts=None, home=None, weather=None, amap=None,
                  vehicles=None, rules=None, skills=None, subagent_runner=None,
                  docs=None, bus=None, apizero=None):
    """聚合全部工具（memory + 日期 + items + 实体 + 任务 + 事实 + 设备 + 天气）。

    skills 是装好的技能（D89），subagent_runner 是只读子任务的入口；两者都由
    Assistant 传入，没传就不注册——没技能时别在模型眼前摆两个空工具。
    docs 是文档知识库（D105），没启用时同样不注册。
    """
    tools = get_memory_tools(memory, proposals) + [
        get_time_tool(), get_calc_tool(),
    ]
    # 农历能算就给；没装 cnlunar 时不要露出这个 schema，否则模型会去调一个算不了的
    # 工具，用户听到的是「算不了」而不是「今天公历几号」。
    if lunar_mod.available():
        tools.append(get_lunar_tool())
    if items is not None:
        tools += get_items_tools(items, proposals)
        tools.append(get_family_search_tool(memory, items, tasks))
    if entities is not None:
        tools += get_entity_tools(entities)
    if tasks is not None:
        tools += get_task_tools(tasks, proposals)
    if facts is not None:
        tools += get_fact_tools(facts, proposals)
        tools += get_profile_tools(facts, proposals)
    if home is not None:
        tools += get_home_tools(home)
    if weather is not None:
        tools.append(get_weather_tool(weather))
    # 本地生活（D106）：公交/换乘；没配高德 Key 时 amap 是空壳，不给模型看空工具
    if amap is not None and getattr(amap, "enabled", lambda: False)():
        tools += get_local_tools(amap, vehicles, rules)
    # 限行规则提案不依赖高德 Key：规则库在本地，查证用 web 工具
    if rules is not None:
        tools += get_rule_tools(rules)
    # 实时公交到站（D111）：第三方聚合，没配 APIZERO_KEY 时 get_bus_tools 返回空
    tools += get_bus_tools(bus)
    # 生活数据（D112）：快递/油价/药品/台风/空气/条码，没配 Key 时返回空
    tools += get_life_tools(apizero)
    # 摄像头只在带摄像头的终端上可用；assistant 会按入口决定给不给模型看这个 schema
    tools.append(get_camera_tool())
    # 文件读写同样只在带附件的那一轮露出来
    tools += get_file_tools()
    tools += get_capability_tools()
    tools.append(get_thinking_tool())
    if skills:
        tools += get_skill_tools(skills)
    if subagent_runner is not None:
        tools.append(get_agent_tool(subagent_runner))
    # 文档知识库：库没启用、或者索引坏了，就不把 schema 摆在模型眼前
    if docs is not None and getattr(docs, "enabled", lambda: False)():
        tools += get_doc_tools(docs)
    return tools
