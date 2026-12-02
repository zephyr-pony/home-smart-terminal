"""小票 → 物品表：认东西归模型，算日期归 `agent/lifespan.py`。

分工（2026-12-02）：
- 模型只做两件它擅长的事：从票面认出「买的是什么、多少」，以及给一句怎么用；
- 「期限」由品类/规格规则算，票面上真印着到期日才用票面的；
- 写库仍走 `ProposalService`，这里是纯函数，不碰数据库。

为什么对 JSON 这么较真：这张图是外面来的（拍照、截图），正文会被当成资料读，
不能让它顺手决定「记什么进库」——所以解析结果只回给调用方预览，用户改完点了才落库。
"""

import json
import re

from agent import lifespan

# 一张小票能认出的上限：超市小票动辄二三十行，再多就不是「看一眼票」了
MAX_ITEMS = 40
MAX_NAME_CHARS = 30

# 票面上常见但不是「家里的东西」的行：配送费、优惠这类噪声
_NOISE = (
    "塑料袋", "购物袋", "配送费", "运费", "优惠", "折扣", "积分", "抵扣",
    "餐盒费", "打包费", "小计", "合计", "找零", "应付", "实付", "会员",
)

SYSTEM_PROMPT = """你在看一张购物小票或订单的照片，要把里面的**东西**整理成一张表。

只输出 JSON，不要解释、不要 Markdown 代码块。格式：
{"items": [{"name": "生菜", "spec": "450g", "category": "叶菜", "tip": "包五花肉或切丝炒饭"}]}

规则：
- 食品和日用品都要列。日用品包括牙膏、牙刷、毛巾、洗发水、洗衣液、洗洁精、
  抽纸、垃圾袋、电池这类会用完、会换的东西。
- 塑料袋、配送费、优惠、积分、日用品以外的杂货不要列。
- name 只写东西本身，去掉促销字样和条码；同一件东西出现两次就合成一条。
- spec 是规格/重量/数量，原样抄（450g、1kg、2 盒、100 只）；看不出来就留空。
- category 只能从这些里选：%s。拿不准就留空。
- tip 是一句话：怎么吃、怎么用、怎么存能别放坏/别用坏。**不要写日期**，日期由系统算。
- 票面上**明确印着**到期日才填 "expiry_date": "YYYY-MM-DD"；没有就一个字都不要写，
  绝对不要自己推算。
- 看不清、认不出的行直接不要，不要凑数。
""" % lifespan.categories_text()

USER_PROMPT = "把小票里的东西整理成表。"


class ReceiptError(Exception):
    """解析失败（看不清 / 模型没按格式答）。消息直接给用户看。"""


def extract(text):
    """从模型回复里抠出 items 列表；格式不对抛 ReceiptError。"""
    raw = str(text or "").strip()
    if not raw:
        raise ReceiptError("这张图我没看清，换一张清楚点的？")
    # 模型偶尔还是会包一层 ```json
    raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ReceiptError("这张图我没读出东西来，换一张清楚点的？")
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        raise ReceiptError("这张图我没读出东西来，换一张清楚点的？")

    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ReceiptError("这张图我没读出东西来，换一张清楚点的？")

    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = lifespan.clean_name(item.get("name"))
        if not name or len(name) > MAX_NAME_CHARS:
            continue
        if any(word in name for word in _NOISE):
            continue
        rows.append({
            "name": name,
            "spec": str(item.get("spec") or "").strip()[:20],
            "category": str(item.get("category") or "").strip(),
            "tip": str(item.get("tip") or "").strip()[:60],
            "expiry_date": str(item.get("expiry_date") or "").strip(),
        })
    return rows[:MAX_ITEMS]


def build_rows(items, today=None):
    """解析结果 → 带期限的行；同名合并，认不出的品类留空（显示「未估」）。"""
    rows = []
    seen = set()
    for item in items or []:
        name = lifespan.clean_name(item.get("name"))
        if not name or name in seen:
            continue
        seen.add(name)
        row = lifespan.plan(
            name,
            spec=item.get("spec"),
            category=item.get("category"),
            expiry_date=item.get("expiry_date"),
            storage=item.get("storage"),
            tip=item.get("tip"),
            today=today,
        )
        rows.append(row)
    rows.sort(key=lambda row: (
        row.get("expiry_date") or "9999-12-31",
        row.get("name") or "",
    ))
    return rows


def parse_reply(text, today=None):
    """模型回复 → 表行；一条都认不出就抛 ReceiptError。"""
    rows = build_rows(extract(text), today=today)
    if not rows:
        raise ReceiptError("这张小票里我没认出能记的东西，换一张清楚点的？")
    return rows
