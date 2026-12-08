"""在 3070 上合并 D153 训练数据：旧 426 条 + 新 159 条。

新数据带 `context`（任务清单），旧的没有——`build_example` 里 `context` 为空
时就退回原来的 system，所以两种样本可以混在一起训。

用法（3070，work14 目录）：
    python merge153.py
产物：C:\\ai\\work14\\train_v3.jsonl
"""
import json
import random

OLD = r"C:\ai\work14\train_v2.jsonl"
NEW = r"C:\ai\work14\router_tasks.jsonl"
OUT = r"C:\ai\work14\train_v3.jsonl"

rows = []
with open(OLD, encoding="utf-8") as fh:
    for line in fh:
        line = line.strip()
        if line:
            rows.append(json.loads(line))
old_count = len(rows)

with open(NEW, encoding="utf-8") as fh:
    for line in fh:
        line = line.strip()
        if line:
            rows.append(json.loads(line))
new_count = len(rows) - old_count

# 新数据 159 条相对 426 条偏少，而它们恰是这次要学的东西——要加权。
# 但**不能加太多**：×2（即新数据占 43%）时任务类工具占到全量 45%，模型变得
# 「什么都想选任务工具」，45 条评测掉了「牛奶是什么牌子的」（判成 family_search，
# 2026-12-08 实测；同一句在旧模型上是 fact_search）。
# 所以只保留一份新数据：426 + 159 = 585，新数据占 27%，任务类降到 36%。
boost = rows[old_count:]
rows = rows[:old_count] + boost

random.seed(7)
random.shuffle(rows)
with open(OUT, "w", encoding="utf-8") as fh:
    for row in rows:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")

print("旧 %d + 新 %d×3 = %d -> %s" % (old_count, new_count, len(rows), OUT))
