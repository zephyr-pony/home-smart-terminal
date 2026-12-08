"""生成 18 工具的精简 schema（D153）。在 3070 上跑，产物 tools_lean18.json。

为什么不在 3070 上手写：schema 要和线上 `lean_schema()` 完全一致，抄错一个字
都会让训练分布和推理分布对不上（D150 就是这么踩过）。
"""
import json
import sys

sys.path.insert(0, "/app")

from assistant import Assistant  # noqa: E402
from adapters.local_router import lean_schema  # noqa: E402

NAMES = [
    "memory_search", "memory_store", "time_now", "calc",
    "item_add", "item_search", "family_search",
    "task_add", "task_list", "task_complete", "task_postpone",
    "task_cancel", "task_update",
    "fact_store", "fact_search", "home_query", "weather_query", "web_search",
]

a = Assistant()
by = {t["schema"]["function"]["name"]: t["schema"] for t in a.tools if t.get("schema")}
lean = [lean_schema(by[n]) for n in NAMES if n in by]
missing = [n for n in NAMES if n not in by]
if missing:
    print("缺少工具：", missing, file=sys.stderr)
print(json.dumps(lean, ensure_ascii=False, indent=1))
print("共 %d 个" % len(lean), file=sys.stderr)
