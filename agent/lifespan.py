"""东西的两种钟：会坏的（保质期）和会用的（更换/补货周期）。

一块肉的问题是「哪天之前吃掉」，一管牙膏的问题是「大概还能用多久」。两者都要在
物品库落到「一个该处理的日子」上，所以放在同一个模块里算，但**依据不同**：

- 食品看**品类 + 储存条件**（叶菜冷藏 2–3 天、冷鲜肉 2–3 天……），取保守值——
  包装上印的是「没开封、冷链完好」的期限，家里拆封、反复开关冰箱门都不是那个条件；
- 日用品看**用量**（牙膏按克、洗发水按毫升、垃圾袋按只），估不出来就用品类默认值。
  这类东西没有「过期」，只有「该换了/该补货了」。

日期一律在这里算，不许模型编：小票识别只负责认出「这是什么、多少」。和
`agent/dates.py` 是同一条原则。估不出来就给空（界面显示「未估」），
不要拿一个猜的日子去提醒人。
"""

import re
from datetime import date, timedelta

KIND_FOOD = "food"
KIND_SUPPLY = "supply"

# (key, 名字, 类型, 最少天数, 最多天数, 存放/用法, 处理建议, 到期说法)
# 食品：天数是从「买回来那天」算的食用窗口；用品：是从「开始用那天」算的更换周期。
CATEGORIES = [
    # ---------- 食品 ----------
    ("frozen", "冷冻", KIND_FOOD, 60, 90, "冷冻，−18℃ 以下", "解冻后别再冻回去", "吃完"),
    ("egg", "蛋", KIND_FOOD, 30, 40, "冷藏，大头朝上", "打散前先闻一下，有异味就扔", "吃完"),
    ("root", "根茎", KIND_FOOD, 14, 30, "常温通风，别装袋闷着", "土豆发芽、发绿的部分别吃", "吃完"),
    ("fruit_temperate", "水果", KIND_FOOD, 14, 28, "冷藏，和香蕉分开放（苹果会催熟）",
     "软了就尽快吃，别等出酒味", "吃完"),
    ("dairy", "乳品", KIND_FOOD, 7, 10, "冷藏", "开封后按包装上的开封期限喝完", "喝完"),
    ("berry", "浆果", KIND_FOOD, 4, 7, "冷藏，吃多少洗多少，别提前洗",
     "坏一颗就挑出来，别带着一盒一起放", "吃完"),
    ("mushroom", "菌菇", KIND_FOOD, 3, 5, "冷藏，纸袋装着，别密封", "出水发黏就别吃了", "吃完"),
    ("staple", "主食", KIND_FOOD, 3, 5, "阴凉干燥；面包冷藏会变硬，切片冷冻更好",
     "吃不完切片冷冻，下次烤一下", "吃完"),
    ("fruit_tropical", "热带水果", KIND_FOOD, 3, 5, "常温，表皮起斑点就当天吃",
     "别放冰箱，冻伤就不好吃了", "吃完"),
    ("raw_meat", "冷鲜肉", KIND_FOOD, 2, 3, "冷藏，当天吃不完分装冷冻",
     "吃不完先分装冷冻，别反复解冻", "吃完"),
    ("soy", "豆制品", KIND_FOOD, 2, 3, "冷藏", "发酸、发黏就扔，别舍不得", "吃完"),
    ("leafy", "叶菜", KIND_FOOD, 2, 3, "冷藏，厨房纸包住再装袋，别洗",
     "先吃叶子，清炒或做汤都行", "吃完"),
    ("seafood", "水产", KIND_FOOD, 1, 2, "冷藏，当天吃完；冻起来能放很久",
     "当天吃掉，隔夜就别留", "吃完"),
    ("cooked", "熟食", KIND_FOOD, 1, 2, "冷藏，盖好", "隔夜要热透，闻着不对就扔", "吃完"),
    # ---------- 日用品 ----------
    ("toothpaste", "牙膏", KIND_SUPPLY, 45, 60, "早晚各一次，挤豌豆大小",
     "挤不出来就剪开，还能用两天", "该买新的"),
    ("toothbrush", "牙刷", KIND_SUPPLY, 90, 90, "刷完冲干净，竖着晾",
     "刷毛塌了、颜色变了就提前换", "该换新的"),
    ("brush_head", "电动刷头", KIND_SUPPLY, 90, 90, "刷头和机身分开晾",
     "刷毛变形就提前换，别等满三个月", "该换新的"),
    ("towel", "毛巾", KIND_SUPPLY, 90, 90, "用完挂起来，别堆在盆里",
     "发黏、有异味就提前换", "该换新的"),
    ("towel_bath", "浴巾", KIND_SUPPLY, 180, 180, "每次用完摊开晾",
     "发硬、发黏就提前换", "该换新的"),
    ("shampoo", "洗发水", KIND_SUPPLY, 75, 120, "两三天洗一次",
     "快见底时兑点水还能用一次", "该补货"),
    ("body_wash", "沐浴露", KIND_SUPPLY, 75, 120, "按泵数估的，天天洗用得快",
     "见底前先买一瓶", "该补货"),
    ("face_wash", "洗面奶", KIND_SUPPLY, 90, 150, "早晚各一次",
     "挤不出来就剪开，还能用几天", "该补货"),
    ("skincare", "护肤品", KIND_SUPPLY, 180, 365, "开封后按包装上的开封期限用",
     "味道变了、分层了就别用了", "该补货"),
    ("laundry", "洗衣液", KIND_SUPPLY, 80, 120, "按洗衣次数估的",
     "见底前先买一桶", "该补货"),
    ("dish_soap", "洗洁精", KIND_SUPPLY, 50, 80, "按洗碗次数估的",
     "兑点水还能再用几天", "该补货"),
    ("tissue", "纸品", KIND_SUPPLY, 20, 60, "按包数估的",
     "剩最后一包就该买了", "该补货"),
    ("toilet_paper", "卷纸", KIND_SUPPLY, 20, 60, "按卷数估的",
     "剩最后两卷就该买了", "该补货"),
    ("trash_bag", "垃圾袋", KIND_SUPPLY, 30, 120, "按只数估的，一天一只",
     "剩最后十只就该买了", "该补货"),
    ("wrap", "保鲜膜", KIND_SUPPLY, 90, 240, "厨房抽屉里",
     "用完前记着补", "该补货"),
    ("cleaning_cloth", "抹布", KIND_SUPPLY, 14, 30, "厨房/卫生间各一块",
     "有异味、发黏就换，别等满两周", "该换新的"),
    ("filter", "滤芯", KIND_SUPPLY, 180, 180, "按说明书上的更换周期",
     "水质变差、出水量变小就提前换", "该换滤芯"),
    ("battery", "电池", KIND_SUPPLY, 180, 365, "遥控器、门锁这类小电器的",
     "备两节在抽屉里", "该换电池"),
    ("bulb", "灯泡", KIND_SUPPLY, 730, 1095, "按每天开灯小时数估的",
     "闪、发暗就提前换", "该换灯泡"),
    ("razor_blade", "刀片", KIND_SUPPLY, 30, 60, "每用几次冲一下",
     "拉着疼就提前换", "该换刀片"),
    ("lens_solution", "护理液", KIND_SUPPLY, 60, 90, "开封后三个月内用完",
     "开封日期写在瓶身上", "该补货"),
    ("mask", "口罩", KIND_SUPPLY, 30, 90, "按只数估的",
     "剩最后一盒就该买了", "该补货"),
]

# 名称关键词 → 品类。按长度从长到短匹配，否则「牛奶」会先命中「牛」被当成肉。
_KEYWORDS = {
    "frozen": ("冷冻", "速冻", "冻品"),
    "egg": ("鸡蛋", "鸭蛋", "鹅蛋", "鹌鹑蛋", "皮蛋", "咸蛋"),
    "root": ("土豆", "马铃薯", "红薯", "洋葱", "胡萝卜", "山药", "南瓜",
             "芋头", "莲藕", "生姜", "大蒜", "蒜头"),
    "fruit_temperate": ("苹果", "雪梨", "香梨", "梨", "橙子", "脐橙", "柚子",
                        "柠檬", "猕猴桃", "奇异果", "桃子", "水蜜桃", "李子",
                        "柿子", "石榴", "冬枣"),
    "dairy": ("牛奶", "酸奶", "奶酪", "芝士", "黄油", "淡奶油", "炼乳"),
    "berry": ("草莓", "蓝莓", "樱桃", "车厘子", "葡萄", "提子", "青提", "红提",
              "桑葚", "杨梅"),
    "mushroom": ("香菇", "蘑菇", "杏鲍菇", "平菇", "金针菇", "口蘑", "蟹味菇",
                 "白玉菇", "草菇"),
    "staple": ("面包", "吐司", "馒头", "花卷", "米饭", "面条", "饺子", "馄饨",
               "包子", "年糕", "米粉"),
    "fruit_tropical": ("香蕉", "芒果", "木瓜", "火龙果", "菠萝", "榴莲",
                       "百香果", "荔枝", "龙眼", "山竹"),
    "raw_meat": ("牛腩", "牛里脊", "肋条", "牛排", "牛肉", "五花肉", "梅花肉",
                 "猪肉", "里脊", "排骨", "肉末", "肉馅", "羊肉", "羊排",
                 "鸡翅", "鸡腿", "鸡胸", "鸡肉", "鸭肉", "培根", "香肠",
                 "腊肉", "火腿", "肉"),
    "soy": ("豆腐", "豆干", "豆皮", "豆浆", "腐竹", "千张", "素鸡", "豆泡"),
    "leafy": ("生菜", "菠菜", "青菜", "小白菜", "油菜", "芹菜", "韭菜", "香菜",
              "空心菜", "茼蒿", "油麦菜", "娃娃菜", "上海青", "芥蓝", "菜心",
              "大白菜", "包菜", "卷心菜"),
    "seafood": ("三文鱼", "带鱼", "鲈鱼", "虾仁", "大虾", "基围虾", "螃蟹",
                "生蚝", "蛤蜊", "鱿鱼", "贝", "鱼"),
    "cooked": ("卤味", "卤肉", "熟食", "凉菜", "剩菜", "沙拉", "烤鸡", "酱鸭"),
    # 日用品
    "toothpaste": ("牙膏",),
    "toothbrush": ("电动牙刷", "牙刷"),
    "brush_head": ("刷头", "牙刷头"),
    "towel": ("毛巾", "面巾"),
    "towel_bath": ("浴巾",),
    "shampoo": ("洗发水", "洗发露", "洗发精", "护发素"),
    "body_wash": ("沐浴露", "沐浴乳", "浴液"),
    "face_wash": ("洗面奶", "洁面"),
    "skincare": ("面霜", "乳液", "精华液", "防晒霜", "爽肤水"),
    "laundry": ("洗衣液", "洗衣粉", "柔顺剂", "洗衣凝珠"),
    "dish_soap": ("洗洁精",),
    "tissue": ("抽纸", "纸巾", "面巾纸", "湿巾"),
    "toilet_paper": ("卷纸", "卫生纸"),
    "trash_bag": ("垃圾袋",),
    "wrap": ("保鲜膜", "保鲜袋", "锡纸", "油纸"),
    "cleaning_cloth": ("洗碗布", "百洁布", "抹布", "海绵"),
    "filter": ("净水器滤芯", "滤芯", "滤网"),
    "battery": ("电池",),
    "bulb": ("灯泡", "灯管"),
    "razor_blade": ("剃须刀片", "刀片"),
    "lens_solution": ("隐形眼镜护理液", "护理液"),
    "mask": ("口罩",),
}

_LABEL_TO_KEY = {item[1]: item[0] for item in CATEGORIES}
_BY_KEY = {item[0]: item for item in CATEGORIES}

# 关键词按长度倒序，长词优先（「牛奶」不会被「牛」抢走）
_KEYWORD_ORDER = sorted(
    ((word, key) for key, words in _KEYWORDS.items() for word in words),
    key=lambda pair: -len(pair[0]),
)

# 规格 → 每天的用量：只收「能算准」的几类，算不准就用品类默认天数
# 单位统一成 g / ml / 包 / 卷 / 只
_SPEC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|g|克|千克|ml|l|毫升|升|包|卷|只|个|颗|片|支)\b", re.I)
_USAGE = {
    # 品类: (单位, 每个单位能用几天)
    "toothpaste": ("g", 0.5),        # 每天早晚两次、每次约 1g → 100g 约 50 天
    "shampoo": ("ml", 0.18),         # 500ml 约 90 天
    "body_wash": ("ml", 0.18),
    "face_wash": ("ml", 0.18),
    "lens_solution": ("ml", 0.15),
    "laundry": ("g", 0.033),         # 3kg 约 100 天
    "dish_soap": ("g", 0.06),        # 1kg 约 60 天
    "tissue": ("包", 4.0),           # 一包抽纸约 4 天
    "toilet_paper": ("卷", 3.0),
    "trash_bag": ("只", 1.0),
}


def categories_text():
    """给提示词用的品类清单（模型只能从这些里选）。"""
    return "、".join(item[1] for item in CATEGORIES)


def keyword_match(text):
    """名称里能认出的品类：返回 (品类 key, 命中的词)；认不出返回 None。"""
    text = str(text or "").strip()
    if not text:
        return None
    for word, key in _KEYWORD_ORDER:
        if word in text:
            return key, word
    return None


def match_category(text):
    """名称/模型给的品类 → 品类 key；认不出返回 None。"""
    text = str(text or "").strip()
    if not text:
        return None
    if text in _LABEL_TO_KEY:
        return _LABEL_TO_KEY[text]
    hit = keyword_match(text)
    return hit[0] if hit else None


def rule_of(key):
    return _BY_KEY.get(key)


def kind_of(key):
    rule = rule_of(key)
    return rule[2] if rule else ""


def days_left(expiry_date, today=None):
    """还剩几天；日期不合法返回 None。"""
    try:
        return (date.fromisoformat(str(expiry_date)) - (today or date.today())).days
    except (TypeError, ValueError):
        return None


def _valid_date(value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        return None


def spec_amount(spec):
    """规格里的数量和单位：'450g' → (450, 'g')，'1kg' → (1000, 'g')。"""
    match = _SPEC_RE.search(str(spec or ""))
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    if unit in ("kg", "千克"):
        return value * 1000, "g"
    if unit in ("l", "升"):
        return value * 1000, "ml"
    if unit == "克":
        return value, "g"
    if unit == "毫升":
        return value, "ml"
    return value, unit


def days_from_spec(key, spec):
    """按规格估「能用几天」；这一类不可算或规格对不上就返回 None。"""
    usage = _USAGE.get(key)
    amount = spec_amount(spec)
    if not usage or not amount:
        return None
    value, unit = amount
    if unit != usage[0]:
        return None
    return value * usage[1]


def plan(name, spec=None, category=None, expiry_date=None, storage=None,
         tip=None, today=None, allow_past=False):
    """一件东西 → 表里那一行（品项/规格/存放/期限/剩余/处理动作）。

    `expiry_date` 是包装或小票上真写着的日期，有就用它（那是硬信息）；
    没有才按品类估：食品给「可放到」的窗口，用品给「还能用多久」。
    `allow_past` 只给人手动填的日期用：用户说「这个昨天就到期了」要照收，
    小票认出来的旧日期则当认错丢掉。
    """
    today = today or date.today()
    given = match_category(category)
    hit = keyword_match(name)
    key = given
    # 名字里认得出具体品类时，比模型挑的「水果」这种大类靠谱：
    # 「阳光玫瑰青提」按水果算能放 28 天，按浆果只有 5–7 天，差出来的就是坏掉的那几串。
    if hit and len(hit[1]) >= 2 and given in (None, "fruit_temperate"):
        if hit[0] != "fruit_temperate":
            key = hit[0]
    if key is None and hit:
        key = hit[0]
    rule = rule_of(key)
    kind = rule[2] if rule else ""
    verb = rule[7] if rule else "用完"

    keep_from = None
    expires = _valid_date(expiry_date)
    if expires is not None:
        left = days_left(expires, today)
        # 早于今天的日期说明认错了（小票上的生产日期之类），不拿它当依据
        if left is None or (left < 0 and not allow_past):
            expires = None
    if expires is None and rule is not None:
        low, high = rule[3], rule[4]
        if kind == KIND_SUPPLY:
            days = days_from_spec(key, spec)
            if days is not None:
                # 算出来的天数也夹在品类区间里：规格离谱时不至于标成「三年后换」
                days = max(low * 0.5, min(high * 3, days))
                low = high = int(round(days))
            expires = (today + timedelta(days=high)).isoformat()
            if high != low:
                keep_from = (today + timedelta(days=low)).isoformat()
        else:
            keep_from = (today + timedelta(days=low)).isoformat()
            expires = (today + timedelta(days=high)).isoformat()

    tip_text = str(tip or "").strip() or (rule[6] if rule else "")
    storage_text = str(storage or "").strip() or (rule[5] if rule else "")
    action = action_text(expires, tip_text, kind, verb, today)

    return {
        "name": str(name or "").strip(),
        "spec": str(spec or "").strip(),
        "kind": kind,
        "category": rule[1] if rule else "",
        "storage": storage_text,
        "keep_from": keep_from,
        "expiry_date": expires,
        "keep_text": display_range(keep_from, expires),
        "days_left": days_left(expires, today),
        "tip": tip_text,
        "action": action,
    }


def action_text(expiry_date, tip="", kind=KIND_FOOD, verb="用完", today=None):
    """处理动作：先说「什么时候之前」，再说怎么弄。

    日期只在真的估出来时才有；估不出来就只给建议，不编一个期限。
    食品说「吃掉」，用品说「该换新的/该补货」。
    """
    tip = str(tip or "").strip()
    left = days_left(expiry_date, today) if expiry_date else None
    if left is None:
        return tip
    if kind == KIND_SUPPLY:
        if left < 0:
            head = "已经超了 %d 天，%s" % (-left, verb)
        elif left == 0:
            head = "今天%s" % verb
        elif left == 1:
            head = "明天%s" % verb
        else:
            head = "%d 天后%s" % (left, verb)
    else:
        if left < 0:
            head = "已经过期 %d 天" % -left
        elif left == 0:
            head = "今天吃掉"
        elif left == 1:
            head = "明天吃掉"
        else:
            head = "%d 天内吃掉" % left
    return head + ("：" + tip if tip else "")


def display_range(keep_from, expiry_date):
    """表里「期限」那一列：有窗口就写成 12-04 至 12-05，没有就给单日或空。"""
    start = str(keep_from or "")[:10]
    end = str(expiry_date or "")[:10]
    if start and end and start != end:
        if start[:4] == end[:4]:
            return "%s 至 %s" % (start[5:], end[5:])
        return "%s 至 %s" % (start, end)
    return end[5:] if end else ""


def soon_days(kind):
    """多久内算「该处理了」：食品临期一天内，用品一周内（换之前得买）。"""
    return 7 if kind == KIND_SUPPLY else 1


def clean_name(text):
    """小票上的商品名去掉促销、条码这类噪声，只留能认的东西。"""
    text = str(text or "").strip()
    text = re.sub(r"[（(].*?[)）]", "", text)          # 括号里的规格说明
    text = re.sub(r"\d+\s*(g|kg|ml|l|克|千克|毫升|升)\b", "", text, flags=re.I)
    text = re.sub(r"(特价|促销|临期|打折|秒杀|会员价)\S*", "", text)
    return text.strip(" 　*-—·")
