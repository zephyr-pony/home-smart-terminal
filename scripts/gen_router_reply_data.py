"""生成「写回执 → 说人话」训练数据（D157）。

## 为什么要这个

D156 查出来：159 条路由训练数据里 **141 条答案是 tool_call、18 条答案是空**，
**一条「工具已经执行完 → 说一句人话」的样本都没有**。所以模型遇到写回执时
只会说唯一背下来的那句「好呀，你说。」（查询回执没事，因为里面有数据可以复述）。

## 这批数据学什么

输入 = 用户原话 + 已经执行过的工具调用 + 工具真实返回；
输出 = 一句口语的确认，**只能用回执里出现的信息**。

## 四个约束（都踩过）

1. **回执必须是真的**。先跑 `scripts/collect_router_receipts.py` 采下来；
   手写「已存好」会让训练分布和线上对不上（D150 的教训）。
2. **原话、回执、回复必须一对一配对**。第一版图省事写成「所有回执 × 所有
   回复」的笛卡尔积，结果把「水费户号是12345678」配上了电费户号的回执，
   等于教模型说错话（2026-12-08 当场发现）。
3. **不要教它重复调工具**。所有期望输出都是纯文本，不带 tool_call。
4. **闲聊的答案不能是空**。旧数据那 18 条「不调工具」样本答案是空，
   模型把「不调」学成了「好呀，你说。」。

用法：
    python scripts/collect_router_receipts.py     # 先采真实回执
    python scripts/gen_router_reply_data.py -o data/router_reply.jsonl
"""
import argparse
import datetime
import json
import os
import random
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# ---------------------------------------------------------------- 闲聊
_CHAT = [
    ("你好小马", "你好呀，有事你说。"),
    ("你好", "你好呀，有事你说。"),
    ("在吗", "在的，你说。"),
    ("谢谢你", "不客气～"),
    ("谢谢", "不客气～"),
    ("讲个笑话", "有一天小马问爸爸：为什么天是蓝的？爸爸说：因为我在想你呢～"),
    ("说个笑话", "给你讲一个：我把冰箱门关了，鸡蛋说「你怎么把我关外面了」。"),
    ("我今天心情不好", "怎么啦？想说就说，我听着。"),
    ("我有点累", "累了就先歇会儿，别硬撑。"),
    ("你是谁", "我是小马，帮你记事情、查事情、管东西。"),
    ("你叫什么", "我叫小马。"),
    ("晚安", "晚安，早点睡。"),
    ("我回来了", "回来啦。"),
    ("我出门了", "路上小心。"),
    ("今天好热", "是挺热的，多喝水。"),
    ("太吵了", "那我把声音放小点，你说。"),
    ("早上好", "早上好呀。"),
    ("辛苦了", "不辛苦，应该的。"),
]

# ------------------------------------------------------- 记忆（回执只有「已存储」）
_MEMORY = [
    "冰箱里有三个鸡蛋", "备用钥匙在鞋柜第二层", "牛奶还剩半盒",
    "楼下快递柜取件码是 8823", "充电器在客厅茶几上", "洗衣机的水龙头没关紧",
    "猫粮剩得不多了", "药箱在卧室衣柜上面", "今天把阳台的衣服收了",
    "电视遥控器在沙发缝里", "自行车停在楼道口",
]
_MEMORY_TEMPLATES = ["记一下，{x}", "帮我记一下{x}", "{x}，记一下", "记着，{x}"]
_MEMORY_REPLIES = ["好的，记下了。", "好，记住了。", "行，记下了。", "好嘞，记下了。"]

# --------------------------------------- 事实：回执和回复都带值，必须配对
# (用户原话, 主体, 属性, 新值, 旧值或 None, 期望回复们)
_FACTS = [
    ("水费户号是12345678", "家", "水费户号", "12345678", None, [
        "好的，水费户号记下了：12345678。",
        "好，水费户号是 12345678，记住了。",
    ]),
    ("电费户号是87654321", "家", "电费户号", "87654321", None, [
        "好的，电费户号记下了：87654321。",
        "好，电费户号是 87654321。",
    ]),
    ("家里的宽带账号是abc8899", "家", "宽带账号", "abc8899", None, [
        "好的，宽带账号记下了：abc8899。",
    ]),
    ("燃气户号是55667788", "家", "燃气户号", "55667788", None, [
        "好的，燃气户号记下了：55667788。",
    ]),
    ("牛奶的品牌是蒙牛", "牛奶", "品牌", "蒙牛", None, [
        "好的，牛奶的品牌记下了，是蒙牛。",
    ]),
    ("牛奶现在是伊利的", "牛奶", "品牌", "伊利", "蒙牛", [
        "好的，牛奶改成伊利了，原来记的蒙牛不再算。",
        "好，牛奶的品牌更新成伊利了。",
    ]),
    ("水费户号改成99998888", "家", "水费户号", "99998888", "12345678", [
        "好的，水费户号改成 99998888 了，原来那个不再算。",
    ]),
    ("洗衣机是海尔的", "洗衣机", "品牌", "海尔", "小天鹅", [
        "好的，洗衣机改成海尔了，原来记的小天鹅不再算。",
    ]),
]

# ------------------------------------------------------- 物品（回执带名字和到期日）
_ITEM_ADD = [
    ("牛奶下周三过期", "牛奶", "2026-12-16"),
    ("冰箱里放了一盒酸奶", "酸奶", "2026-12-08"),
    ("鸡蛋还有三天过期", "鸡蛋", "2026-12-11"),
    ("面包明天过期", "面包", "2026-12-09"),
]
_ITEM_UPDATE = [
    ("牛奶改成下周三过期", "牛奶", "2026-12-09", "2026-12-16"),
]

# ------------------------------------------------------- 任务
# 回复里**不念 ISO 串**：回执是 2026-12-09T15:00:00，人话要说「明天下午三点」。
# (标题, due_at, recur, 时间说法, 回复模板们)
# 时间说法是「这句话里怎么说的」，回复必须照它，不能自己算。
_TASK_SHAPES = [
    ("取快递", "2026-12-09T15:00:00", "", "明天下午三点", [
        "好的，{when}{title}，提醒设好了。",
        "好，{when}提醒你{title}。",
    ]),
    ("交电费", "2026-12-09T00:00:00", "", "明天", [
        "好的，{when}{title}，记下了。",
        "好，{when}提醒你{title}。",
    ]),
    ("出门", "2026-12-09T07:00:00", "", "明天早上七点", [
        "好的，{when}提醒你{title}。",
    ]),
    ("吃药", "2026-12-09T08:00:00", "daily", "每天早上八点", [
        "好的，{when}提醒你{title}。",
    ]),
    ("开会", "2026-12-09T15:00:00", "weekly", "每周三下午三点", [
        "好的，{when}提醒你{title}。",
    ]),
    ("交房租", "2027-01-01T09:00:00", "monthly", "每月一号早上九点", [
        "好的，{when}提醒你{title}。",
    ]),
    ("给妈妈打电话", "2026-12-09T19:00:00", "", "今天晚上七点", [
        "好的，{when}提醒你{title}。",
    ]),
    ("倒垃圾", "2026-12-09T20:00:00", "", "晚上八点", [
        "好的，{when}{title}。",
    ]),]

# 用户原话的说法池（同一个任务有多种问法，别让模型只认一种）
_TASK_UTTER = {
    "取快递": ["明天下午三点提醒我取快递", "下午三点提醒我取快递",
               "帮我定个明天下午三点的取快递提醒"],
    "交电费": ["提醒我明天交电费", "明天交电费", "明天要交电费，记一下"],
    "出门": ["明天早上七点叫我起床出门", "明天早上七点提醒我出门"],
    "吃药": ["每天早上八点提醒我吃药", "每天八点提醒吃药"],
    "开会": ["每周三下午三点提醒我开会", "周三下午三点开会，提醒我"],
    "交房租": ["每月1号早上九点提醒我交房租", "每月一号提醒我交房租"],
    "给妈妈打电话": ["今天晚上七点提醒我给妈妈打电话"],
    "倒垃圾": ["晚上八点提醒我倒垃圾"],
}

_TASK_RESCHEDULE = (
    ["取快递改到后天", "取快递挪到后天", "把取快递改到后天"],
    "已把原来那条「取快递」（明天下午3点）改到 12月11日（周五）下午3点，没有新建重复任务",
    ["好的，原来那条取快递我挪到后天了，没有重复记。",
     "好，取快递改到后天，没有另记一条。"],
)


def cn_date(iso):
    """2026-12-16 -> 12月16日（说明日期就得说人话，别让模型念 ISO 串）。"""
    try:
        moment = datetime.date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)
    return "%d月%d日" % (moment.month, moment.day)


def recur_label(recur, due_at):
    """和 agent/wording.py 的 recur_label 一致。"""
    recur = str(recur or "").strip()
    if recur == "daily":
        return "每天"
    if recur not in ("weekly", "monthly"):
        return ""
    try:
        moment = datetime.datetime.fromisoformat(str(due_at))
    except (TypeError, ValueError):
        return "每周" if recur == "weekly" else "每月"
    if recur == "weekly":
        return "每周%s" % "一二三四五六日"[moment.weekday()]
    return "每月%d号" % moment.day


def build(receipts, rng):
    rows = []

    # --- 记忆：回执固定是「已存储」，可以自由换说法
    # 记忆的确认句就那几个字，`task_add` / `fact_store` 才是要学的重头。
    # 让它占 60% 会把「记下了」训成万金油（2026-12-08 调比例时改的）。
    memory_pairs = [(tpl, item) for item in _MEMORY for tpl in _MEMORY_TEMPLATES]
    rng.shuffle(memory_pairs)
    for tpl, item in memory_pairs[:14]:
        for reply in rng.sample(_MEMORY_REPLIES, 2):
            rows.append({
                "user": tpl.replace("{x}", item),
                "receipt": "已存储",
                "text": reply,
                "group": "memory_store",
            })

    # --- 事实：回执由主体/属性/值拼，和回复一一对应
    for user, subject, pred, value, old, replies in _FACTS:
        if old:
            receipt = "已保存：%s · %s = %s（原值 %s 已失效）" % (
                subject, pred, value, old)
            group = "fact_store_replace"
        else:
            receipt = "已保存：%s · %s = %s" % (subject, pred, value)
            group = "fact_store"
        for text in replies:
            rows.append({"user": user, "receipt": receipt, "text": text,
                         "group": group})

    # --- 物品：新增 / 更新
    for user, name, expiry in _ITEM_ADD:
        rows.append({
            "user": user,
            "receipt": "已添加物品：%s，到期日 %s" % (name, expiry),
            # 日期要说人话：「2026-12-16」念出来是「二零二六减十二减十六」
            "text": "好的，%s记上了，%s到期。" % (name, cn_date(expiry)),
            "group": "item_add",
        })
    for user, name, old, new in _ITEM_UPDATE:
        rows.append({
            "user": user,
            "receipt": "已更新物品：%s，到期日 %s → %s" % (name, old, new),
            "text": "好的，%s的到期日改到%s了。" % (name, cn_date(new)),
            "group": "item_add_updated",
        })
    # 没日期的物品
    rows.append({
        "user": "冰箱里放了一盒酸奶",
        "receipt": "已添加物品：酸奶，到期日 未知",
        "text": "好的，酸奶记上了，没说什么时候到期。",
        "group": "item_add",
    })

    # --- 任务：回执按 ProposalService 的真实格式拼
    # 同一件事 × 多种问法 × 多种说法，让它学「照着回执说」，不是背某一句
    for title, due, recur, when, templates in _TASK_SHAPES:
        receipt = "已创建任务 #%d：%s，时间 %s" % (
            rng.randint(1, 200), title, due)
        label = recur_label(recur, due)
        if label:
            receipt += "，%s" % label
        for utter in _TASK_UTTER.get(title, ["提醒我%s" % title]):
            for tpl in templates:
                rows.append({
                    "user": utter,
                    "receipt": receipt,
                    "text": tpl.format(when=when, title=title),
                    "group": "task_add",
                })

    # --- 同名改期
    utters, receipt, replies = _TASK_RESCHEDULE
    for utter in utters:
        for text in replies:
            rows.append({"user": utter, "receipt": receipt, "text": text,
                         "group": "task_add_reschedule"})

    # --- 闲聊
    for user, reply in _CHAT:
        rows.append({"user": user, "receipt": "", "text": reply,
                     "group": "chat"})

    return [r for r in rows if r.get("user") and r.get("text")]


def check(rows, receipts):
    """自检，比着线上会犯的错查。

    1. 回执必须来自真实采集（或按真实格式拼的）。
    2. **回复里的年份不能是 ISO 串**：念「2026-12-16」用户听不出对错。
    3. **回复里的数字必须在用户原话或回执里出现**：两边都没有的数字，
       等于在教模型编（D156 实测它已经会编号码了）。
    """
    problems = []
    known = set()
    for values in receipts.values():
        known |= set(values)

    number_re = re.compile(r"\d{3,}")
    for row in rows:
        receipt = row["receipt"]
        text = row["text"]
        user = row["user"]
        if receipt and receipt not in known:
            if row["group"] not in ("task_add", "item_add",
                                    "item_add_updated", "task_add_reschedule"):
                problems.append("回执不是采来的：%s" % receipt)
        if re.search(r"\d{4}-\d{2}-\d{2}", text):
            problems.append("回复里出现 ISO 日期：%s -> %s" % (user, text))
        for num in number_re.findall(text):
            if num not in user and num not in receipt:
                problems.append("回复里的数字没出处：%s -> %s" % (user, text))
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default=os.path.join(ROOT, "data",
                                                        "router_reply.jsonl"))
    ap.add_argument("--seed", type=int, default=20261208)
    args = ap.parse_args()

    path = os.path.join(ROOT, "data", "tool_receipts.json")
    with open(path, encoding="utf-8") as fh:
        receipts = json.load(fh)

    rng = random.Random(args.seed)
    rows = build(receipts, rng)
    rng.shuffle(rows)

    problems = check(rows, receipts)
    for line in problems[:5]:
        print("⚠️ " + line)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    counts = {}
    for row in rows:
        counts[row["group"]] = counts.get(row["group"], 0) + 1
    print("写出 %d 条 -> %s" % (len(rows), args.out))
    for name, count in sorted(counts.items()):
        print("  %-22s %d" % (name, count))


if __name__ == "__main__":
    main()
