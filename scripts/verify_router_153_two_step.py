"""D153 两段式验证：本地路由在容器里跑（走两段式），看评测那条 + 任务动作。"""
import sys

sys.path.insert(0, "/app")

from assistant import Assistant  # noqa: E402
from config import LOCAL_ROUTER_TOOLS  # noqa: E402

a = Assistant()
schemas = [t["schema"] for t in a.tools if t.get("schema")]
task_note = a._router_tasks_note()

print("=== 清单 ===")
print(task_note or "（空）")
print()

print("=== 查询类（不该被清单带偏）===")
for text in ["牛奶是什么牌子的", "牛奶什么牌子", "电费户号是多少",
             "今天几号", "天气怎么样"]:
    pick = a.local_router.decide(text, schemas, task_note=task_note,
                                 task_tools=a._TASK_ID_TOOLS)
    print("  %-16s -> %s" % (text, pick["name"] if pick else "(不调/交云端)"))

print()
print("=== 任务动作（要 task_id）===")
for text in ["电费交了", "取消取快递", "取快递改到后天"]:
    pick = a.local_router.decide(text, schemas, task_note=task_note,
                                 task_tools=a._TASK_ID_TOOLS)
    if pick:
        print("  %-16s -> %-16s %s" % (text, pick["name"], pick.get("arguments")))
    else:
        print("  %-16s -> (交云端)" % text)
