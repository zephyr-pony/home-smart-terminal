"""跨库检索：一次问遍记忆、物品、任务。"""

from .common import _build


def get_family_search_tool(memory, items, tasks=None):
    """一次查完物品 / 记忆 / 任务。

    语音链路里每一次工具调用都要多跑一轮 LLM（约 2 秒），
    「先查物品、查不到再查记忆」会把一轮查询变成三轮。
    """

    def format_items(rows):
        if not rows:
            return ""
        lines = []
        for it in rows:
            expiry = it.get("expiry_date") or "未知"
            left = it.get("days_left")
            if left is not None:
                expiry = "%s（%s）" % (
                    expiry,
                    ("已过期%d天" % -left) if left < 0 else ("还剩%d天" % left),
                )
            lines.append("- %s：到期 %s" % (it.get("name", ""), expiry))
        return "\n".join(lines)

    def run(keyword=""):
        keyword = str(keyword or "").strip()
        sections = []

        item_rows = items.search(keyword) if keyword else items.list_all()
        if item_rows:
            sections.append("【物品】\n" + format_items(item_rows))

        memories = memory.search(keyword, 5) if keyword else memory.list_all(5)
        if memories:
            sections.append("【记忆】\n" + "\n".join("- " + str(m) for m in memories))

        if tasks is not None:
            task_rows = tasks.list_all("pending")
            if keyword:
                task_rows = [
                    t for t in task_rows
                    if keyword in str(t.get("title", ""))
                ]
            if task_rows:
                sections.append("【待办】\n" + "\n".join(
                    "- %s（%s）" % (t.get("title", ""), t.get("due_at") or "无日期")
                    for t in task_rows
                ))

        return "\n".join(sections) if sections else "（没有找到相关记录）"

    return _build(
        name="family_search",
        description=(
            "一次查完物品清单、家庭记忆和待办任务。"
            "用户问'X还有几天过期''家里有什么''记过什么''我有哪些提醒'时用这个，"
            "不要分别调用 item_search / memory_search / task_list。"
            "keyword 留空则列出全部。"
        ),
        properties={
            "keyword": {
                "type": "string",
                "description": "要查的关键词，如 '牛奶'；留空列出全部",
            },
        },
        required=[],
        execute=run,
    )
