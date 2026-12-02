"""记忆工具：写入 / 检索 / 列举 / 删除。"""

from memory import Memory

from .common import _build, _clamp_int


def get_memory_tools(memory: Memory, proposals=None):
    """memory 相关工具（4 件套）。memory 由调用方传入（保持单例）。"""
    def store_memory(text, summary):
        if proposals is not None:
            return proposals.store_memory(text, summary)
        memory.store(text, summary)
        return "已存储"

    return [
        _build(
            name="memory_search",
            description=(
                "搜索家庭记忆库，返回相关记忆片段（每条带 [存储日期] 前缀）。"
                "用户以前说过的话、家里发生过的事、当时随口记下的原话，都从这里找——"
                "包括'上次换鼠标电池是什么时候''酸奶还有几天过期''他说过那家店叫什么'这类。"
                "不确定有没有记过就先查一次，别凭印象答；确实没有就如实说没记过。"
                "keywords 用空格分隔多个关键词，如'酸奶 过期'。"
            ),
            properties={
                "keywords": {
                    "type": "string",
                    "description": "搜索关键词，空格分隔，如 '酸奶 过期'",
                },
                "n_results": {
                    "type": "integer",
                    "description": "返回条数，默认 5",
                },
            },
            required=["keywords"],
            execute=lambda keywords, n_results=5: _fmt_memories(
                memory.search(keywords, _clamp_int(n_results, 5, 1, 50))
            ),
        ),
        _build(
            name="memory_store",
            description=(
                "存储一条新记忆到家庭记忆库。当用户陈述家庭事实（如'明天交电费''冰箱里还有三个鸡蛋'）时调用。"
                "text 为原文；summary 是精简摘要（15 字内），只能删掉原话里的字，不要改写、不要换算日期。"
            ),
            properties={
                "text": {"type": "string", "description": "用户原话"},
                "summary": {"type": "string", "description": "精简摘要，只删原话的字，不加内容"},
            },
            required=["text", "summary"],
            execute=store_memory,
        ),
        _build(
            name="memory_list",
            description="列出家庭记忆库最近的记忆（按时间倒序）。用户问'看看记忆''记了什么'时调用。",
            properties={
                "n": {"type": "integer", "description": "返回条数，默认 10"},
            },
            required=[],
            execute=lambda n=10: _fmt_memories(
                memory.list_all(_clamp_int(n, 10, 1, 50))
            ),
        ),
        _build(
            name="memory_delete",
            description="按关键词删除记忆库中匹配的记忆。用户说'忘掉X''删掉X'时调用。返回被删除的记录。",
            properties={
                "keywords": {"type": "string", "description": "要删除的记忆关键词，如 '酸奶'"},
            },
            required=["keywords"],
            execute=lambda keywords: (
                lambda deleted: f"已删除 {len(deleted)} 条关于 {keywords} 的记忆" if deleted
                else f"没有找到关于 {keywords} 的记忆"
            )(memory.delete_by_keywords(keywords)),
        ),
    ]


def _fmt_memories(memories):
    """记忆条目转文本（dict 或 str 都兼容）。"""
    if not memories:
        return "（没有相关记忆）"
    if isinstance(memories[0], dict):
        return "\n".join(f"[{m['time']}] {m['text']}" for m in memories)
    return "\n".join(str(m) for m in memories)
