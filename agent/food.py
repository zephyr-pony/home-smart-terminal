"""食材的保质期估算：按品类给「可放到」的时间窗，不靠模型编日期。

为什么放在代码里（2026-12-02）：小票识别只负责认出「这是什么、多少克」，
日期一旦交给模型，它就会按「常识」写出一个看起来合理、实际没有依据的日子，
而这张表的作用恰恰是提醒别放坏。品类 → 天数的对照是确定性的，写在这里，
看得见、改得动、能测。和 `agent/dates.py` 同一条原则：日期只由代码算。

表里的天数取常见家庭的保守值（冷藏 4℃ 左右），比包装上的保质期短：
包装写的是「没开封、冷链完好」的期限，家里拆开、反复开关冰箱门都不是那个条件。
估算不出来就给空，界面上显示「未估」，不要拿一个猜的日子去提醒人。
"""

import re
from datetime import date, timedelta

# 品类：(key, 名字, 最少天数, 最多天数, 储存方式, 处理建议)
# 天数是从「买回来那天」算起的建议食用窗口。
CATEGORIES = [
    ("frozen", "冷冻", 60, 90, "冷冻，−18℃ 以下", "解冻后别再冻回去"),
    ("egg", "蛋", 30, 40, "冷藏，大头朝上", "打散前先闻一下，有异味就扔"),
    ("root", "根茎", 14, 30, "常温通风，别装袋闷着", "土豆发芽、发绿的部分别吃"),
    ("fruit_temperate", "水果", 14, 28, "冷藏，和香蕉分开放（苹果会催熟）", "软了就尽快吃，别等出酒味"),
    ("dairy", "乳品", 7, 10, "冷藏", "开封后按包装上的开封期限喝完"),
    ("berry", "浆果", 4, 7, "冷藏，吃多少洗多少，别提前洗", "坏一颗就挑出来，别带着一盒一起放"),
    ("mushroom", "菌菇", 3, 5, "冷藏，纸袋装着，别密封", "出水发黏就别吃了"),
    ("staple", "主食", 3, 5, "阴凉干燥；面包冷藏会变硬，切片冷冻更好", "吃不完切片冷冻，下次烤一下"),
    ("fruit_tropical", "热带水果", 3, 5, "常温，表皮起斑点就当天吃", "别放冰箱，冻伤就不好吃了"),
    ("raw_meat", "冷鲜肉", 2, 3, "冷藏，当天吃不完分装冷冻", "吃不完先分装冷冻，别反复解冻"),
    ("soy", "豆制品", 2, 3, "冷藏", "发酸、发黏就扔，别舍不得"),
    ("leafy", "叶菜", 2, 3, "冷藏，厨房纸包住再装袋，别洗", "先吃叶子，清炒或做汤都行"),
    ("seafood", "水产", 1, 2, "冷藏，当天吃完；冻起来能放很久", "当天吃掉，隔夜就别留"),
    ("cooked", "熟食", 1, 2, "冷藏，盖好", "隔夜要热透，闻着不对就扔"),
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
}

_LABEL_TO_KEY = {label: key for key, label, _, _, _, _ in CATEGORIES}
_SHORT_NAMES = {key: label for key, label, _, _, _, _ in CATEGORIES}

# 关键词按长度倒序，长词优先（「牛奶」不会被「牛」抢走）
_KEYWORD_ORDER = sorted(
    ((word, key) for key, words in _KEYWORDS.items() for word in words),
    key=lambda pair: -len(pair[0]),
)


def categories_text():
    """给提示词用的品类清单（模型只能从这些里选）。"""
    return "、".join(label for _, label, _, _, _, _ in CATEGORIES)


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


def _rule(key):
    for item in CATEGORIES:
        if item[0] == key:
            return item
    return None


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


def plan(name, spec=None, category=None, expiry_date=None, storage=None,
         tip=None, today=None):
    """一件食材 → 表里那一行（品项/规格/储存/可放到/剩余/处理动作）。

    `expiry_date` 是包装或小票上真写着的日期，有就用它（那是硬信息）；
    没有才按品类估一个窗口，窗口的两端分别记成「可放到」的起止。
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
    rule = _rule(key)

    keep_from = None
    expires = _valid_date(expiry_date)
    if expires is not None:
        left = days_left(expires, today)
        # 早于今天的日期说明认错了（小票上的生产日期之类），不拿它当依据
        if left is None or left < 0:
            expires = None
    if expires is None and rule is not None:
        keep_from = (today + timedelta(days=rule[2])).isoformat()
        expires = (today + timedelta(days=rule[3])).isoformat()

    storage = str(storage or "").strip() or str(storage_of(rule) or "")
    action = action_text(expires, tip or (rule[5] if rule else ""), today)

    return {
        "name": str(name or "").strip(),
        "spec": str(spec or "").strip(),
        "category": rule[1] if rule else "",
        "storage": storage,
        "keep_from": keep_from,
        "expiry_date": expires,
        "keep_text": display_range(keep_from, expires),
        "days_left": days_left(expires, today),
        "action": action,
    }


def storage_of(rule):
    return rule[4] if rule else ""


def action_text(expiry_date, tip="", today=None):
    """处理动作：先说「什么时候之前吃完」，再说怎么吃。

    日期只在真的估出来时才有；估不出来就只给建议，不编一个期限。
    """
    tip = str(tip or "").strip()
    left = days_left(expiry_date, today) if expiry_date else None
    if left is None:
        return tip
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
    """表里「可放到」那一列：有窗口就写成 12-04 至 12-05，没有就给单日或空。"""
    start = str(keep_from or "")[:10]
    end = str(expiry_date or "")[:10]
    if start and end and start != end:
        if start[:4] == end[:4]:
            return "%s 至 %s" % (start[5:], end[5:])
        return "%s 至 %s" % (start, end)
    return end[5:] if end else ""


def clean_name(text):
    """小票上的商品名去掉促销、条码这类噪声，只留能认的东西。"""
    text = str(text or "").strip()
    text = re.sub(r"[（(].*?[)）]", "", text)          # 括号里的规格说明
    text = re.sub(r"\d+\s*(g|kg|ml|l|克|千克|毫升|升)\b", "", text, flags=re.I)
    return text.strip(" 　*-—·")
