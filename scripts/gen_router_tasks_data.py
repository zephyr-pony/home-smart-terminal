"""生成「任务动作」路由训练数据（D153）。

为什么单独一个脚本：这批数据不是从真实对话里挖的，是**照着工具的判定边界写的**，
所以它本身就是一份规格——改了 `_router_tasks_note` 的措辞或工具的语义，这里要
跟着改，否则训练分布和线上输入对不上。

三个约束（都是 2026-12-08 实测踩出来的）：

1. **必须带任务清单**。`task_complete` / `task_postpone` / `task_cancel` /
   `task_update` 都要 `task_id`，不给清单模型只能瞎猜；实测给了清单但没训练过，
   它依然只会选 `task_list`。
2. **清单里的 id 每次都不同**。固定 id 会让模型记住「电费=13」而不是「从清单里
   找交电费那条」，换台设备就全错。
3. **要有「清单里没有」的负例**。用户说「水费交了」而清单里只有交电费，这时
   正确行为是**不调**（回落云端问清），不是把交电费标成完成。这一类是护栏
   存在的理由，训练里必须有。

用法：
    python scripts/gen_router_tasks_data.py -o data/router_tasks.jsonl
"""
import argparse
import json
import random

DEFAULT_LIMIT = 8

# 清单里常见的几条任务。due 只用于展示，日期不参与判定。
_SEEDS = [
    ("交电费", "2026-12-10T15:00:00"),
    ("交水费", "2026-12-12T10:00:00"),
    ("取快递", "2026-12-11T15:00:00"),
    ("开家长会", "2026-12-12T19:00:00"),
    ("带妈妈复查", "2026-12-15T09:00:00"),
    ("给车做保养", "2026-12-20T14:00:00"),
    ("交房租", "2027-01-01T09:00:00"),
    ("买牛奶", "2026-12-09T18:00:00"),
    ("还信用卡", "2026-12-18T20:00:00"),
    ("接孩子放学", "2026-12-09T16:30:00"),
    ("预约体检", "2026-12-22T11:00:00"),
    ("换净水器滤芯", "2026-12-28T10:00:00"),
]

# 完成类：句子 -> 命中的任务标题关键字
_COMPLETE = [
    ("电费交了", "交电费"), ("电费我交过了", "交电费"),
    ("水费已经交了", "交水费"), ("快递取回来了", "取快递"),
    ("取快递这事办完了", "取快递"), ("家长会开完了", "开家长会"),
    ("家长会参加完了", "开家长会"), ("带妈妈复查完了", "带妈妈复查"),
    ("车保养做好了", "给车做保养"), ("房租交了", "交房租"),
    ("牛奶买了", "买牛奶"), ("信用卡还了", "还信用卡"),
    ("孩子接回来了", "接孩子放学"), ("体检约好了", "预约体检"),
    ("滤芯换过了", "换净水器滤芯"),
]

# 改期类：句子 -> (任务标题, 期望 due_at 原样回填用户说法)
_POSTPONE = [
    ("取快递改到后天", "取快递", "后天"),
    ("取快递晚一天吧", "取快递", "晚一天"),
    ("开家长会改到周五", "开家长会", "周五"),
    ("交电费推到下周一", "交电费", "下周一"),
    ("交水费往后挪两天", "交水费", "往后挪两天"),
    ("带妈妈复查延到下个月", "带妈妈复查", "下个月"),
    ("车保养改期到下周末", "给车做保养", "下周末"),
    ("房租晚几天再交", "交房租", "晚几天"),
    ("体检推到下周二", "预约体检", "下周二"),
    ("接孩子改到六点", "接孩子放学", "六点"),
]

# 取消类
_CANCEL = [
    ("取快递不用了", "取快递"), ("取消取快递", "取快递"),
    ("家长会不去了", "开家长会"), ("开家长会取消掉", "开家长会"),
    ("交水费这个提醒删了吧", "交水费"), ("体检不做了", "预约体检"),
    ("车保养先不去了", "给车做保养"), ("牛奶不用提醒了", "买牛奶"),
    ("房租这事先放放", "交房租"), ("接孩子不用提醒", "接孩子放学"),
]

# 改内容类
_UPDATE = [
    ("电费改成账单", "交电费", {"type": "bill"}),
    ("交电费改成每月提醒", "交电费", {"recur": "monthly"}),
    ("取快递改个名字，叫拿包裹", "取快递", {"title": "拿包裹"}),
    ("开家长会改成日程", "开家长会", {"type": "schedule"}),
    ("交房租改成聊天时提", "交房租", {"mode": "soft"}),
    ("买牛奶改成准点提醒", "买牛奶", {"mode": "timely"}),
    ("体检改成例行提醒", "预约体检", {"type": "schedule"}),
    ("还信用卡改到每月5号", "还信用卡", {"recur": "monthly"}),
]

# 「清单里没有」的负例：不该调那四个工具（交云端问清/另记）
_MISSING = [
    ("水费交了", ["交电费", "取快递"]),
    ("燃气费交了", ["交电费", "交水费"]),
    ("快递放哪了", ["交电费", "交水费"]),
    ("明天提醒我买鸡蛋", ["交电费", "取快递"]),
    ("今天天气怎么样", ["交电费", "取快递"]),
    ("家里净水器滤芯还有多久换", ["交电费", "取快递"]),
]

# 别被这些句子骗去调任务动作（清单里有同名也不能动）
_NO_TOUCH = [
    ("取快递要带身份证吗", "取快递"),
    ("交电费多少钱", "交电费"),
    ("家长会几点开始", "开家长会"),
    ("房租什么时候到期", "交房租"),
]


def _note(rows):
    lines = [
        "#%s %s（%s）" % (task_id, title, due)
        for task_id, (title, due) in rows
    ]
    return (
        "现在挂着的任务（用户说「完成了/改到/不用了」时 task_id 从这里选，"
        "选不到就不要调那个工具）：\n" + "\n".join(lines)
    )


def _make_list(rng, wanted, size=None):
    """造一份任务清单，保证 `wanted` 在里面，id 随机且不重复。"""
    pool = [item for item in _SEEDS if item[0] != wanted]
    rng.shuffle(pool)
    size = size or rng.randint(2, 6)
    chosen = list(pool[:size])
    entry = next((item for item in _SEEDS if item[0] == wanted), None)
    if entry:
        chosen.append(entry)
    rng.shuffle(chosen)
    ids = rng.sample(range(1, 200), len(chosen))
    return [(str(task_id), item) for task_id, item in zip(ids, chosen)]


def _find_id(rows, title):
    for task_id, (name, _due) in rows:
        if name == title:
            return int(task_id)
    return None


def build(rng):
    out = []

    for text, title in _COMPLETE:
        rows = _make_list(rng, title)
        tid = _find_id(rows, title)
        if tid is None:
            continue
        out.append({"user": text, "tool": "task_complete",
                    "arguments": {"task_id": tid}, "context": _note(rows)})

    for text, title, said in _POSTPONE:
        rows = _make_list(rng, title)
        tid = _find_id(rows, title)
        if tid is None:
            continue
        # due_at 照抄用户说法，由 guard 换算成绝对日期（训练时也这么写）
        out.append({"user": text, "tool": "task_postpone",
                    "arguments": {"task_id": tid, "due_at": said},
                    "context": _note(rows)})

    for text, title in _CANCEL:
        rows = _make_list(rng, title)
        tid = _find_id(rows, title)
        if tid is None:
            continue
        out.append({"user": text, "tool": "task_cancel",
                    "arguments": {"task_id": tid}, "context": _note(rows)})

    for text, title, extra in _UPDATE:
        rows = _make_list(rng, title)
        tid = _find_id(rows, title)
        if tid is None:
            continue
        args = {"task_id": tid}
        args.update(extra)
        out.append({"user": text, "tool": "task_update",
                    "arguments": args, "context": _note(rows)})

    # 负例：清单里没有它说的那条 —— 正确行为是不调工具（交云端）。
    # 用 task_list 也不行：这不是「查一下」，是「办完了/取消了」。
    for text, titles in _MISSING:
        rows = _make_list(rng, titles[0])
        out.append({"user": text, "tool": None, "arguments": {},
                    "context": _note(rows)})

    # 问句：清单里有同名任务，但用户是在问、不是要动它。
    # 这类判成 task_list 是合理的（去查），判成 complete/cancel 就错了。
    for text, title in _NO_TOUCH:
        rows = _make_list(rng, title)
        out.append({"user": text, "tool": "task_list", "arguments": {},
                    "context": _note(rows)})

    # 每条再采样两个不同的清单，让同一个句子见到不同 id（防记忆 id）
    base = list(out)
    for row in base:
        for _ in range(2):
            clone = dict(row)
            clone["arguments"] = dict(row.get("arguments") or {})
            if clone["tool"] in ("task_complete", "task_postpone",
                                 "task_cancel", "task_update"):
                # 换一份清单，重新找 id
                title = None
                for tid_s, (name, _due) in _parse_note(row["context"]):
                    if str(clone["arguments"].get("task_id")) == tid_s:
                        title = name
                        break
                if title:
                    rows = _make_list(rng, title)
                    new_id = _find_id(rows, title)
                    if new_id is None:
                        continue
                    clone["arguments"]["task_id"] = new_id
                    clone["context"] = _note(rows)
                else:
                    continue
            else:
                # 负例/问句：换个清单形状即可
                clone["context"] = _note(_make_list(rng, _SEEDS[0][0]))
            out.append(clone)
    return out


def _parse_note(note):
    """从清单文本里取回 (id, (title, due))，给「换清单」那一步用。"""
    rows = []
    for line in str(note or "").splitlines():
        line = line.strip()
        if not line.startswith("#"):
            continue
        body = line[1:]
        if " " not in body:
            continue
        task_id, rest = body.split(" ", 1)
        title = rest
        due = ""
        if "（" in rest and rest.endswith("）"):
            title, due = rest[:-1].split("（", 1)
        rows.append((task_id, (title.strip(), due.strip())))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default="data/router_tasks.jsonl")
    ap.add_argument("--seed", type=int, default=20261208)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    rows = build(rng)
    rng.shuffle(rows)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    counts = {}
    for row in rows:
        counts[row["tool"]] = counts.get(row["tool"], 0) + 1
    print("写出 %d 条 -> %s" % (len(rows), args.out))
    for name, count in sorted(counts.items(), key=lambda kv: str(kv[0])):
        print("  %-16s %d" % (name or "(不调工具)", count))


if __name__ == "__main__":
    main()
