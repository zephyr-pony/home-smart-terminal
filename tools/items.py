"""物品工具：清单、到期日、删除、历史价格。"""

from datetime import date, timedelta

from .common import _build


def _add_item(items, name, expiry_date=None, proposals=None):
    if proposals is not None:
        return proposals.add_item(name, expiry_date)
    try:
        item = items.add(name, expiry_date)
    except ValueError as exc:
        return f"无法添加物品：{exc}"
    return f"已添加物品：{item['name']}，到期日 {item['expiry_date'] or '未知'}"


def get_items_tools(items, proposals=None):
    """物品管理工具（4 件套，阶段 B 加入）。items 由调用方传入（保持单例）。"""
    def _fmt_items(item_list):
        if not item_list:
            return "（暂无物品记录）"
        lines = []
        for it in item_list:
            exp = it.get("expiry_date") or "未知"
            left = it.get("days_left")
            if left is not None:
                exp = f"{exp}（{'已过期' + str(-left) + '天' if left < 0 else '还剩' + str(left) + '天'}）"
            lines.append(f"- {it['name']}：到期 {exp}")
        return "\n".join(lines)

    return [
        _build(
            name="item_add",
            description=(
                "添加一个会过期的物品（食品/药品等）到物品清单。"
                "用户说'酸奶8月5号过期''鸡蛋下周三到期'这类话时调用。"
                "没说到期日就留空 expiry_date，不要编日期，也不用先查清单有没有记过。"
                "expiry_date 有的话必须转成 YYYY-MM-DD 格式（如 2026-08-05）。"
            ),
            properties={
                "name": {"type": "string", "description": "物品名称，如 '酸奶'"},
                "expiry_date": {"type": "string", "description": "到期日期 YYYY-MM-DD，如 2026-08-05"},
            },
            required=["name"],
            execute=lambda name, expiry_date=None: _add_item(
                items, name, expiry_date, proposals
            ),
        ),
        _build(
            name="item_search",
            description="按名称查找物品清单。用户问'酸奶还有几天过期''冰箱里有什么东西'时调用。",
            properties={
                "keyword": {"type": "string", "description": "物品名称关键词，如 '酸奶'"},
            },
            required=["keyword"],
            execute=lambda keyword: _fmt_items(items.search(keyword)),
        ),
        _build(
            name="item_list",
            description="列出全部物品。用户问'我记了哪些东西''物品清单'时调用。",
            properties={},
            required=[],
            execute=lambda: _fmt_items(items.list_all()),
        ),
        _build(
            name="purchase_search",
            description=(
                "查某个东西以前买过多少钱：最近几次、最便宜的一次、平均单价、在哪买的。"
                "价格只来自小票「记上」时抄下的票面金额；没记过就说没有，不要按市场价猜。"
                "name 不传就按日期范围汇总所有买东西的钱。days 默认 180 天。"
                "不同规格的单价不能直接比，回答时带上规格。"
            ),
            properties={
                "name": {"type": "string", "description": "品名关键词，如「鸡蛋」；不传=全部"},
                "days": {"type": "integer", "description": "往前查几天，默认 180"},
            },
            required=[],
            execute=lambda name="", days=180: _purchase_text(items, name, days),
        ),
        _build(
            name="item_delete",
            description=(
                "删除物品。用户说'删掉酸奶''不要酸奶了'时调用。"
                "只删名称完全相同的物品，不做模糊匹配：删「酸奶」不会碰「酸奶机」。"
                "找不到同名物品时返回清单里的相似名称，不要自己改名字重试。"
            ),
            properties={
                "name": {"type": "string", "description": "要删除的物品名称，用清单里的全名"},
            },
            required=["name"],
            execute=lambda name: _delete_item(items, name),
        ),
    ]


def _delete_item(items, name):
    """删物品：精确同名才动，相似项只作为提示。"""
    name = str(name or "").strip()
    deleted = items.delete_exact(name)
    if deleted:
        return "已删除 %d 个物品：%s" % (
            len(deleted), "、".join(d["name"] for d in deleted),
        )
    candidates = [row["name"] for row in items.search(name)][:5]
    if candidates:
        return "没有叫「%s」的物品，什么都没删。清单里有：%s。要删哪个请说完整名称。" % (
            name, "、".join(candidates),
        )
    return "没有找到「%s」这个物品，什么都没删。" % name


def _purchase_text(items, name="", days=180):
    """单品价格流水的口语化事实：最近几次、最低、平均；不替模型下结论。"""
    if not hasattr(items, "purchases"):
        return "价格流水没启用。"
    name = str(name or "").strip()
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 180
    days = max(1, min(days, 3650))
    since = (date.today() - timedelta(days=days)).isoformat()

    rows = items.purchases(name=name, since=since, limit=20)
    summary = items.purchase_summary(name=name, since=since)
    if not rows or not summary.get("count"):
        if name:
            return "没记过「%s」的价格。小票「记上」时才会存价格。" % name
        return "最近 %d 天没有价格记录。" % days

    label = "「%s」" % name if name else "所有东西"
    head = "%s最近 %d 天买过 %d 次" % (label, days, summary["count"])
    if summary.get("total_amount") is not None:
        head += "，共 %.2f 元" % summary["total_amount"]
    lines = [head + "："]

    for row in rows:
        parts = [row["bought_at"] or "日期未知"]
        if row["store"]:
            parts.append(row["store"])
        if row["name"] and not name:
            parts.append(row["name"])
        if row["spec"]:
            parts.append(row["spec"])
        if row["quantity"]:
            parts.append("×%s" % row["quantity"])
        if row["unit_price"] is not None and row["amount"] is not None:
            parts.append("单价 %.2f，共 %.2f 元" % (row["unit_price"], row["amount"]))
        elif row["amount"] is not None:
            parts.append("%.2f 元" % row["amount"])
        elif row["unit_price"] is not None:
            parts.append("单价 %.2f 元" % row["unit_price"])
        lines.append("- " + " · ".join(parts))

    cheapest = summary.get("cheapest") or {}
    if cheapest.get("unit_price") is not None:
        when = cheapest.get("bought_at") or "日期未知"
        where = cheapest.get("store") or "店名没记"
        spec = cheapest.get("spec") or ""
        lines.append("最便宜的一次：%.2f 元/单位（%s · %s%s）" % (
            cheapest["unit_price"], when, where,
            " · " + spec if spec else "",
        ))
    if summary.get("avg_unit_price") is not None:
        lines.append("平均单价：%.2f 元" % summary["avg_unit_price"])
    if not name:
        lines.append("（没给品名时按所有记录汇总；比价请指定东西，规格不同不能直接比。）")
    return "\n".join(lines)
