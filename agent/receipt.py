"""小票 → 物品表 + 单品价格流水：认东西归模型，算日期归 `agent/lifespan.py`。

分工（2026-12-02 / 2026-12-03）：
- 模型只做它擅长的事：从票面认出「谁家、哪天、买的是什么、多少、多少钱」；
- 「期限」由品类/规格规则算，票面上真印着到期日才用票面的；
- 写库仍走 `ProposalService`，这里是纯函数，不碰数据库。

为什么对 JSON 这么较真：这张图是外面来的（拍照、截图），正文会被当成资料读，
不能让它顺手决定「记什么进库」——所以解析结果只回给调用方预览，用户改完点了才落库。

价格只抄票面：模型不许拿单价×数量去凑金额，也不许按「市场价」补。抄不出来就空着，
宁可这一行没有价格，也不要给比价留一条假数据。
"""

import json
import re
from datetime import date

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
{"store": "盒马鲜生", "date": "2026-12-02", "items": [{"name": "生菜", "spec": "450g", "quantity": "1", "unit_price": 3.5, "amount": 3.5, "category": "叶菜", "tip": "包五花肉或切丝炒饭"}]}

规则：
- store 是票面上的店名/商家；date 是票面日期（YYYY-MM-DD）。认不出就留空，不要猜。
- 食品和日用品都要列。日用品包括牙膏、牙刷、毛巾、洗发水、洗衣液、洗洁精、
  抽纸、垃圾袋、电池这类会用完、会换的东西。
- 塑料袋、配送费、优惠、积分、日用品以外的杂货不要列。
- name 只写东西本身，去掉促销字样和条码；同一件东西出现两次就合成一条。
- spec 是规格/重量/包装（450g、1kg、30枚），原样抄；看不出来就留空。
- quantity 是票面数量（1、2、0.5kg），原样抄；看不出来就留空。
- unit_price 是票面单价，amount 是这一项的实付金额，单位都是元，只填数字。
  **只抄票面印着的**；没有就留空，绝对不要用单价×数量自己算，也不要按市场价补。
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
    """从模型回复里抠出 {store, date, items}；格式不对抛 ReceiptError。"""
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
        payload = json.loads(raw[start:end + 1])
    except ValueError:
        raise ReceiptError("这张图我没读出东西来，换一张清楚点的？")

    if isinstance(payload, list):
        payload = {"items": payload}
    if not isinstance(payload, dict):
        raise ReceiptError("这张图我没读出东西来，换一张清楚点的？")

    items = payload.get("items")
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
            "quantity": str(item.get("quantity") or "").strip()[:20],
            "unit_price": _money(item.get("unit_price")),
            "amount": _money(item.get("amount")),
            "category": str(item.get("category") or "").strip(),
            "tip": str(item.get("tip") or "").strip()[:60],
            "expiry_date": str(item.get("expiry_date") or "").strip(),
        })
    return {
        "store": str(payload.get("store") or "").strip()[:30],
        "date": _iso_date(payload.get("date")),
        "items": rows[:MAX_ITEMS],
    }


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
    """模型回复 → {"items": 表行, "store": 店名, "date": 票面日期}。

    一条都认不出就抛 ReceiptError；店名/日期认不出就留空，由调用方用自己的默认值。
    """
    parsed = extract(text)
    rows = build_rows(parsed["items"], today=today)
    if not rows:
        raise ReceiptError("这张小票里我没认出能记的东西，换一张清楚点的？")
    # build_rows 只算期限，不认价格；把票面价格按品名并回去（同名前面已合并）
    prices = {item["name"]: item for item in parsed["items"]}
    for row in rows:
        source = prices.get(row["name"], {})
        row["quantity"] = source.get("quantity", "")
        row["unit_price"] = source.get("unit_price")
        row["amount"] = source.get("amount")
    return {"items": rows, "store": parsed["store"], "date": parsed["date"]}


def _money(value):
    """票面金额：只接受数字（允许 ￥/元/逗号），非法或离谱就返回 None。"""
    text = str(value if value is not None else "").strip()
    for junk in ("￥", "¥", "元", ",", " "):
        text = text.replace(junk, "")
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number < 0 or number > 99999:
        return None
    return round(number, 2)


def _iso_date(value):
    """票面日期归一成 YYYY-MM-DD；认不出或年份离谱就留空，不猜。"""
    text = str(value or "").strip().replace("/", "-").replace(".", "-")
    if not text:
        return ""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return ""
    if day.year < 2000 or day.year > 2100:
        return ""
    return day.isoformat()
