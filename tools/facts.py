"""家庭档案工具：事实、画像、实体。"""

from domain.facts import profile_subject

from .common import _build


def get_entity_tools(entities):
    """实体管理工具：新增、改名、别名、列表。"""
    entity_type_schema = {
        "type": "string",
        "enum": ["property", "person", "product", "provider", "place", "device"],
        "description": "实体类型：property 住所 / person 人 / product 物品 / provider 缴费单位 / place 地点 / device 设备",
    }

    return [
        _build(
            name="entity_add",
            description=(
                "新增家庭实体，或给已有实体加别名。"
                "用户说'把爸妈家也叫父母家''新建一个房子叫老家'时调用。"
            ),
            properties={
                "type": entity_type_schema,
                "canonical_name": {
                    "type": "string",
                    "description": "规范名称，如 '爸妈家'",
                },
                "aliases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "别名列表，如 ['父母家', '我爸妈家']",
                },
            },
            required=["type", "canonical_name"],
            execute=lambda type, canonical_name, aliases=None: entities.add_entity(
                type, canonical_name, aliases
            ),
        ),
        _build(
            name="entity_rename",
            description=(
                "修改实体规范名。用户说'把爸妈家改名叫父母家'时调用。"
                "旧名字会自动保留为别名。"
            ),
            properties={
                "type": entity_type_schema,
                "old_name": {"type": "string", "description": "旧名称或别名"},
                "new_name": {"type": "string", "description": "新规范名"},
            },
            required=["type", "old_name", "new_name"],
            execute=lambda type, old_name, new_name: entities.rename_entity(
                type, old_name, new_name
            ),
        ),
        _build(
            name="entity_list",
            description=(
                "列出已记录的家庭实体和别名。用户问'看看我记了哪些房子/人/地点'时调用。"
                "不传 type 时列出全部。"
            ),
            properties={
                "type": entity_type_schema,
            },
            required=[],
            execute=lambda type=None: entities.list_entities(type),
        ),
    ]


def _fmt_facts(facts):
    if not facts:
        return "（暂无结构化事实）"
    lines = []
    for fact in facts:
        source = f"（来源：{fact['source']}）" if fact.get("source") else ""
        lines.append(
            f"- {fact['subject']} · {fact['predicate']}：{fact['value']}{source}"
        )
    return "\n".join(lines)


def get_fact_tools(facts, proposals=None):
    """结构化事实工具：户号、地址、品牌、型号、偏好等。"""
    def store_fact(subject, predicate, value, source=None):
        if proposals is not None:
            return proposals.store_fact(subject, predicate, value, source)
        try:
            fact = facts.store(subject, predicate, value, source)
        except ValueError as exc:
            return f"无法保存事实：{exc}"
        message = f"已保存：{fact['subject']} · {fact['predicate']} = {fact['value']}"
        replaced = fact.get("replaced") or []
        if replaced:
            message += "（原值 %s 已失效）" % "、".join(replaced)
        return message

    def search_facts(query=None, subject=None, predicate=None):
        return _fmt_facts(facts.search(query, subject, predicate))

    return [
        _build(
            name="fact_store",
            description=(
                "保存结构化事实，如户号、地址、品牌、型号、偏好。"
                "用户说'爸妈家电费户号是123''牛奶是蒙牛的'时调用。"
                "「我家在杭州」「我们住在杭州」记成 subject='家'、predicate='所在城市'（天气等共用这一条）。"
                "只记用户自己说出来的；你从对话里推断的偏好用 profile_set。"
                "同一主体+属性再次保存会关闭旧值、保留历史。"
            ),
            properties={
                "subject": {"type": "string", "description": "主体，如 '爸妈家'；某个人的偏好用 '用户' 或 '用户/妈妈'"},
                "predicate": {"type": "string", "description": "属性，如 '电费户号'"},
                "value": {"type": "string", "description": "值，如 '123456'"},
                "source": {"type": "string", "description": "来源，可选"},
            },
            required=["subject", "predicate", "value"],
            execute=store_fact,
        ),
        _build(
            name="fact_search",
            description=(
                "查家里固定下来的信息（结构化事实）：户号、账号、密码、地址、电话、"
                "车牌、品牌型号、保修期、尺寸、生日、纪念日……"
                "用户问「我们家的某某是什么」时先查这里，查不到再让用户告诉你，不要猜。"
                "query 用关键词，如 '电费户号'、'wifi 密码'、'车牌'。"
            ),
            properties={
                "query": {"type": "string", "description": "关键词，如 '电费户号'、'wifi 密码'"},
                "subject": {"type": "string", "description": "主体筛选，可选，如 '爸妈家'"},
                "predicate": {"type": "string", "description": "属性筛选，可选，如 '电费户号'"},
            },
            required=[],
            execute=search_facts,
        ),
        _build(
            name="fact_list",
            description="列出最近保存的结构化事实。",
            properties={},
            required=[],
            execute=lambda: _fmt_facts(facts.list_all()),
        ),
    ]


def get_profile_tools(facts, proposals=None):
    """用户画像：只装「模型推断出的偏好」，必须先问用户（D59）。

    为什么不和 fact_store 合并：fact_store 记的是用户自己说出来的事实
    （「我妈不吃辣」），猜错也是用户自己说的；这条是模型从对话里推测的
    （「用户可能喜欢简短回答」），猜错会一直污染后续对话，所以必须让用户
    点头。确认由 assistant 无条件拦下，不依赖 CONFIRM_WRITE_ACTIONS。
    """

    def set_profile(subject, predicate, value, evidence=""):
        subject = profile_subject(subject)
        predicate = str(predicate or "").strip()
        value = str(value or "").strip()
        evidence = str(evidence or "").strip()
        if not predicate or not value:
            return "无法保存画像：方面和内容都不能为空"
        if proposals is not None:
            return proposals.store_profile(subject, predicate, value, evidence)
        source = "模型推断"
        if evidence:
            source += "：%s" % evidence[:80]
        try:
            fact = facts.store(subject, predicate, value, source)
        except ValueError as exc:
            return f"无法保存画像：{exc}"
        return "已保存画像：%s · %s = %s" % (
            fact["subject"], fact["predicate"], fact["value"],
        )

    return [
        _build(
            name="profile_set",
            description=(
                "记录你从对话里推断出来的用户偏好、习惯、口味、称呼或沟通风格。"
                "只在用户没有直接说明、而是你推测出来时用；"
                "用户明确说出的事实（如「我妈不吃辣」）用 fact_store。"
                "这个工具保存前会自动向用户确认，调用后不用再自己问一遍。"
            ),
            properties={
                "subject": {
                    "type": "string",
                    "description": "这是谁的画像：当前说话人填「用户」，别人填「用户/妈妈」这样的名字",
                },
                "predicate": {
                    "type": "string",
                    "description": "哪个方面，如 口味 / 作息 / 称呼 / 沟通风格 / 偏好",
                },
                "value": {
                    "type": "string",
                    "description": "你推断出的内容，一句话说清",
                },
                "evidence": {
                    "type": "string",
                    "description": "依据：用户哪句话让你这么判断，引用原话片段",
                },
            },
            required=["subject", "predicate", "value"],
            execute=set_profile,
        ),
    ]
