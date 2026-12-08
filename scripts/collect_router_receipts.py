"""采集五种写工具的**真实**返回文案（D157）。

为什么不手写：模型要学的是「看到这句回执，该回什么话」。回执措辞一旦和线上
不一样，学到的映射就是错的——这正是 D156 查出来的病根（训练数据里根本没有任何
「工具已执行 -> 说人话」的样本）。

跑完写 `data/tool_receipts.json`，再由 `gen_router_reply_data.py` 消费。
改了 `ProposalService` 的回执文案就要重跑一次，否则数据比代码旧。

用法：
    python scripts/collect_router_receipts.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent.propose import ProposalService  # noqa: E402
from domain.facts import Facts             # noqa: E402
from domain.store import AgentStore        # noqa: E402
from domain.tasks import Tasks             # noqa: E402
from items import Items                    # noqa: E402
from memory import Memory                  # noqa: E402

OUT = os.path.join(ROOT, "data", "tool_receipts.json")


def collect():
    store = AgentStore(":memory:")
    mem, items = Memory(":memory:"), Items(":memory:")
    tasks, facts = Tasks(":memory:"), Facts(":memory:")
    service = ProposalService(store, mem, items, tasks=tasks, facts=facts)

    out = {}
    out["memory_store"] = [
        service.store_memory("冰箱里有三个鸡蛋", "冰箱三个鸡蛋"),
        service.store_memory("备用钥匙在鞋柜第二层", "备用钥匙在鞋柜第二层"),
    ]
    out["task_add"] = [
        service.add_task("取快递", "2026-12-09T15:00", "schedule"),
        service.add_task("交电费", "2026-12-10T15:00", "bill"),
        service.add_task("吃药", "2026-12-09T08:00", "custom", recur="daily"),
        service.add_task("开会", "2026-12-09T15:00", "schedule", recur="weekly"),
        service.add_task("交房租", "2027-01-01T09:00", "bill", recur="monthly"),
    ]
    # 同名再改期走的是「合并」那条路（D94）
    out["task_add_reschedule"] = [
        service.add_task("取快递", "2026-12-11T15:00", "schedule"),
    ]
    out["item_add"] = [
        service.add_item("牛奶", "2026-12-09"),
        service.add_item("牛奶", "2026-12-16"),     # 同名更新
        service.add_item("鸡蛋", None),             # 无到期日
    ]
    out["fact_store"] = [
        service.store_fact("家", "水费户号", "12345678"),
        service.store_fact("家", "电费户号", "87654321"),
        service.store_fact("家", "宽带账号", "abc8899"),
        service.store_fact("家", "燃气户号", "55667788"),
        service.store_fact("牛奶", "品牌", "蒙牛"),
        service.store_fact("牛奶", "品牌", "伊利"),   # 覆盖旧值
        service.store_fact("家", "水费户号", "99998888"),  # 覆盖旧值
    ]
    facts.store("洗衣机", "品牌", "小天鹅")
    out["fact_store_replace"] = [
        service.store_fact("洗衣机", "品牌", "海尔"),   # 覆盖旧值
    ]
    return out


def main():
    receipts = collect()
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(receipts, fh, ensure_ascii=False, indent=1)
    for key, rows in receipts.items():
        print("=== %s ===" % key)
        for row in rows:
            print("  %s" % row)
    print("\n已写 %s" % OUT)


if __name__ == "__main__":
    main()
