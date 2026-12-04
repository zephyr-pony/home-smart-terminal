"""生活数据（D112）：快递、油价、药品说明书、台风、空气质量、商品条码。

只给事实和结构化数据，不给成品话术；日期/时刻统一成中文格式。第三方聚合，
不是官方数据源，查不到、没开通、额度用完都如实说。
"""

from datetime import datetime

from adapters.apizero import ApiZeroError

from .common import _build

MEDICINE_NOTE = "仅供参考，不能替代医生/药师；以药盒说明书和医嘱为准。"
TYPHOON_NOTE = "以气象台最新预报为准。"
PRICE_NOTE = "参考价，以当地加油站为准。"

# 免费版不支持、且没有在本项目里接 PRO 的承运商；命中就直接退让到 web_search。
_UNSUPPORTED_COM = {
    "韵达": "yunda", "韵达快递": "yunda", "yunda": "yunda",
    "京东": "jd", "京东物流": "jd", "jd": "jd",
    "ems": "ems", "邮政": "ems", "邮政ems": "ems", "中国邮政": "ems",
}


def get_life_tools(apizero):
    """没配 Key 时返回空列表：别在模型眼前摆一堆查不了的工具。"""
    if apizero is None or not apizero.enabled():
        return []
    return [
        _build(
            name="express_track",
            description=(
                "查快递到哪了：给单号和快递公司（顺丰/圆通/中通/申通/百世/极兔）。"
                "顺丰、中通可能还要手机号后 4 位。只支持这六家；韵达、京东、EMS 免费版"
                "查不了，可以用 web_search 查，查不到就如实说。只按单号查，不能按手机号"
                "查所有快递；phone 只是核验字段。单号只用于这次查询，返回里也只显示后四位。"
            ),
            properties={
                "number": {"type": "string",
                           "description": "快递单号，8–40 位字母数字"},
                "company": {"type": "string",
                            "description": "快递公司：顺丰/圆通/中通/申通/百世/极兔；不传按单号前缀猜"},
                "phone": {"type": "string",
                          "description": "手机号后 4 位；顺丰/中通有时需要"},
            },
            required=["number"],
            execute=lambda number="", company="", phone="": _express_track(
                apizero, number, company, phone),
        ),
        _build(
            name="fuel_price",
            description=(
                "查今天的汽柴油零售价：92/95/98 号汽油和 0 号柴油，按省或城市。"
                "不给地区就用家里城市。价格是参考价，回答时带「以当地加油站为准」。"
            ),
            properties={
                "region": {"type": "string",
                           "description": "省或城市，如「山东」「烟台」；不传用家里城市"},
            },
            required=[],
            execute=lambda region="": _fuel_price(apizero, region),
        ),
        _build(
            name="medicine_info",
            description=(
                "查药品说明书：先按药名搜，拿到 id 后再查用法用量、禁忌等详情。"
                "只复述工具返回的说明书内容；工具没给的剂量、禁忌、注意事项，不要凭印象补。"
                "药品说明书是参考，不能替代医生/药师；回答时带「以药盒说明书/医嘱为准」。"
                "免费额度只有 5 次/日，用户只问「治什么」时用搜索结果就够，别急着查详情。"
            ),
            properties={
                "name": {"type": "string",
                         "description": "药品名称关键词，如「布洛芬」"},
                "id": {"type": "string",
                       "description": "搜索结果里的说明书 ID；查详情时传"},
            },
            required=[],
            execute=lambda name="", id="": _medicine_info(apizero, name, id),
        ),
        _build(
            name="typhoon_track",
            description=(
                "查西北太平洋/南海的活跃台风和路径。问「现在有台风吗」用 action=list；"
                "要看某个台风走到哪、往哪走，用 list 返回的 id 再查 detail。"
                "数据是第三方聚合，回答带「以气象台最新预报为准」。"
            ),
            properties={
                "action": {"type": "string", "enum": ["list", "detail"],
                           "description": "list 活跃列表 / detail 单台风路径"},
                "id": {"type": "string",
                       "description": "台风 ID，action=detail 时必填"},
            },
            required=[],
            execute=lambda action="list", id="": _typhoon_track(
                apizero, action, id),
        ),
        _build(
            name="air_quality_history",
            description=(
                "查空气质量：某城市某个月的逐日 AQI，包含今天（日值，不是逐小时实时）。"
                "month 不传默认本月；查上个月传「上个月」。问今天/现在空气质量用这个，"
                "weather_query 不返回空气质量。回答时说明今天的是日值。"
            ),
            properties={
                "city": {"type": "string",
                         "description": "城市名；不传用家里城市"},
                "month": {"type": "string",
                          "description": "年月，如 2026-11 / 202611 / 上个月"},
            },
            required=[],
            execute=lambda city="", month="": _air_quality(apizero, city, month),
        ),
        _build(
            name="barcode_lookup",
            description=(
                "查商品条码：给 8–13 位条码，返回商品名称、品牌、厂商、规格和参考价。"
                "用户发包装照片或念条码时用；查不到就说没收录，别编商品名。"
            ),
            properties={
                "barcode": {"type": "string",
                            "description": "8–13 位商品条码数字"},
            },
            required=["barcode"],
            execute=lambda barcode: _barcode(apizero, barcode),
        ),
    ]


# ---------- 各工具的格式化 ----------


def _express_track(apizero, number, company, phone):
    company_text = str(company or "").strip().lower()
    if company_text in _UNSUPPORTED_COM:
        return ("%s免费版查不了（要付费 PRO）。可以先用 web_search 查一下单号状态；"
                "查不到就如实说没查到。" % str(company).strip())
    if not str(number or "").strip():
        if str(phone or "").strip():
            return ("只按单号查；手机号后 4 位只是顺丰/中通/极兔的核验，"
                    "不能按手机号查所有快递。把单号发我。")
        return "要查哪个快递单号？"
    try:
        data = apizero.express(number, com=company, phone=phone)
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    com_name = data.get("com_name") or company or "快递"
    status = data.get("status_desc") or data.get("status") or "状态未知"
    lines = ["%s｜%s｜单号 %s" % (com_name, status, _mask_number(number))]
    traces = data.get("traces") or []
    if not traces:
        lines.append("还没有物流轨迹。")
        return "\n".join(lines)
    lines.append("共 %d 条轨迹，最近：" % len(traces))
    for row in traces[:3]:
        lines.append("%s %s" % (_when(row.get("time")), row.get("content") or ""))
    return "\n".join(lines)


def _fuel_price(apizero, region):
    try:
        data = apizero.oil_price(region)
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    head = data.get("province") or region or "本地"
    updated = data.get("update_date") or data.get("change_rate_as_of")
    if updated:
        head += "｜数据更新 %s" % _date(updated)
    lines = [head]
    for row in data.get("prices") or []:
        lines.append("%s %s %s" % (
            row.get("name") or "油品", _num(row.get("price")),
            row.get("unit") or "元/升"))
    if data.get("next_adjustment"):
        lines.append(str(data["next_adjustment"]))
    if data.get("forecast"):
        lines.append("预测：%s" % data["forecast"])
    lines.append(PRICE_NOTE)
    return "\n".join(lines)


def _medicine_info(apizero, name, drug_id):
    try:
        if drug_id:
            return _drug_detail(apizero.drug_detail(drug_id))
        if not name:
            return "要查哪种药？说个药名，比如「布洛芬」。"
        data = apizero.drug_search(name)
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    if not data.get("found"):
        return "没查到「%s」的说明书。药名再具体一点，或者看看药盒上的通用名。" % name
    rows = data.get("list") or []
    lines = ["找到 %d 条：" % len(rows)]
    for row in rows[:5]:
        lines.append("%s（%s）id=%s" % (
            row.get("name") or "未命名",
            row.get("approval_no") or "无批准文号",
            row.get("id") or ""))
        if row.get("indications"):
            lines.append("  适应症：%s" % _clip(row["indications"], 200))
    if len(rows) > 5:
        lines.append("……还有 %d 条" % (len(rows) - 5))
    lines.append("以上只是适应症摘要；剂量、禁忌、注意事项要按 id 查详情，别凭印象补。%s"
                 % MEDICINE_NOTE)
    return "\n".join(lines)


def _drug_detail(data):
    if not data.get("found"):
        return "没查到这份说明书的正文。"
    lines = ["%s（说明书 ID %s）" % (data.get("name") or "药品", data.get("id") or "")]
    total = 0
    for section in data.get("sections") or []:
        name = str(section.get("name") or "").strip()
        content = str(section.get("content") or "").strip()
        if not name or not content:
            continue
        content = _clip(content, 600)
        total += len(content)
        if total > 3600:
            lines.append("……说明书太长，后面的小节省略了。")
            break
        lines.append("%s：%s" % (name, content))
    lines.append(MEDICINE_NOTE)
    return "\n".join(lines)


def _typhoon_track(apizero, action, typhoon_id):
    action = str(action or "list").strip().lower()
    try:
        if action == "detail":
            if not typhoon_id:
                return "要先查活跃台风列表，拿到 id 再看路径。"
            return _typhoon_detail(apizero.typhoon_detail(typhoon_id))
        data = apizero.typhoon_list()
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    rows = [row for row in (data.get("typhoons") or []) if row.get("is_active", True)]
    if not rows:
        return "现在西北太平洋和南海没有活跃台风。"
    lines = ["现在有 %d 个活跃台风：" % len(rows)]
    for row in rows[:5]:
        lines.append("%s（%s）id=%s｜%s" % (
            row.get("name_cn") or "未命名", row.get("tc_num") or "?",
            row.get("id") or "",
            row.get("description") or row.get("state") or ""))
    lines.append("要看路径，用 id 再查。%s" % TYPHOON_NOTE)
    return "\n".join(lines)


def _typhoon_detail(data):
    current = data.get("current") or {}
    lines = ["%s（%s）当前：%s" % (
        data.get("name_cn") or "台风", data.get("tc_num") or "?",
        _typhoon_point(current))]
    points = data.get("points") or []
    analysis = [row for row in points if row.get("type") != "forecast"]
    forecast = [row for row in points if row.get("type") == "forecast"]
    if analysis:
        lines.append("最近实况：")
        for row in analysis[-3:]:
            lines.append("  %s" % _typhoon_point(row))
    if forecast:
        lines.append("预报：")
        for row in forecast[:4]:
            lines.append("  %s" % _typhoon_point(row))
    lines.append(TYPHOON_NOTE)
    return "\n".join(lines)


def _air_quality(apizero, city, month):
    try:
        data = apizero.air_history(month=month, city=city)
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    meta = data.get("meta") or {}
    summary = data.get("summary") or {}
    daily = data.get("daily") or []
    is_current = str(meta.get("month") or "") == datetime.now().strftime("%Y%m")
    lines = []
    if is_current:
        today = _today_row(daily)
        if today:
            lines.append("%s %s（今天）：AQI %s（%s），首要污染物 %s%s" % (
                meta.get("city") or city or "本地",
                _date(today.get("date")),
                _num(today.get("aqi")),
                today.get("level") or "?",
                today.get("primary_pollutant") or "无",
                _pollutant_note(today)))
            lines.append("今天的 AQI 是日值，不是逐小时实时。")
        else:
            lines.append("今天的空气质量数据还没出来。")
    title = "本月至今" if is_current else (meta.get("month_format") or "")
    lines.append("%s %s：平均 AQI %s（%s），有效 %s 天" % (
        meta.get("city") or city or "本地", title,
        _num(summary.get("aqi_avg")), summary.get("aqi_avg_level") or "?",
        meta.get("total_days") or "?"))
    dist = summary.get("days_distribution") or {}
    if dist:
        lines.append("优 %s 天、良 %s 天、轻度 %s 天、中度 %s 天、重度 %s 天、严重 %s 天" % (
            dist.get("excellent", 0), dist.get("good", 0), dist.get("light", 0),
            dist.get("medium", 0), dist.get("heavy", 0), dist.get("severe", 0)))
    best = summary.get("best_day") or {}
    worst = summary.get("worst_day") or {}
    if best:
        lines.append("最好 %s（AQI %s，%s）" % (
            _date(best.get("date")), best.get("aqi") or "?", best.get("level") or ""))
    if worst:
        lines.append("最差 %s（AQI %s，%s）" % (
            _date(worst.get("date")), worst.get("aqi") or "?", worst.get("level") or ""))
    if not is_current and summary.get("overall_text"):
        lines.append(str(summary["overall_text"]))
    lines.append("数据仅供参考。")
    return "\n".join(lines)


def _today_row(daily):
    today = datetime.now().strftime("%Y-%m-%d")
    for row in daily:
        if str(row.get("date")) == today:
            return row
    return None


def _pollutant_note(row):
    pollutants = row.get("pollutants") or {}
    parts = []
    if pollutants.get("pm2_5") is not None:
        parts.append("PM2.5 %s 微克/立方米" % _num(pollutants["pm2_5"]))
    if pollutants.get("pm10") is not None:
        parts.append("PM10 %s 微克/立方米" % _num(pollutants["pm10"]))
    return "，%s" % "、".join(parts) if parts else ""


def _barcode(apizero, code):
    try:
        data = apizero.barcode(code)
    except ApiZeroError as exc:
        return "没查到：%s" % exc
    if not data.get("found"):
        return "没查到这条码对应的商品（可能没收录，或是新上市的）。"
    parts = [data.get("name") or "未命名商品"]
    if data.get("brand"):
        parts.append("品牌 %s" % data["brand"])
    if data.get("manufacturer"):
        parts.append("厂商 %s" % data["manufacturer"])
    if data.get("spec"):
        parts.append("规格 %s" % data["spec"])
    if data.get("price") is not None:
        parts.append("参考价 %s 元" % _num(data["price"]))
    if data.get("category"):
        parts.append("分类 %s" % data["category"])
    return "；".join(parts) + "\n参考价不是实时市场价。"


# ---------- 小工具 ----------


def _mask_number(number):
    text = str(number or "").strip()
    if len(text) <= 4:
        return text
    return "****%s" % text[-4:]


def _clip(text, limit):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "?")
    if number == int(number):
        return str(int(number))
    return ("%.2f" % number).rstrip("0").rstrip(".")


def _date(value):
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            when = datetime.strptime(text, fmt)
            return "%d月%d日" % (when.month, when.day)
        except ValueError:
            continue
    return text


def _when(value):
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            when = datetime.strptime(text, fmt)
            return "%d月%d日 %02d:%02d" % (
                when.month, when.day, when.hour, when.minute)
        except ValueError:
            continue
    return _date(text)


def _typhoon_point(row):
    if not row:
        return "暂无数据"
    parts = []
    if row.get("time_cst"):
        parts.append(_when(row["time_cst"]))
    if row.get("grade"):
        parts.append(str(row["grade"]))
    try:
        longitude = float(row.get("longitude"))
        latitude = float(row.get("latitude"))
    except (TypeError, ValueError):
        longitude = latitude = None
    if longitude is not None and latitude is not None:
        parts.append("东经%.1f度、北纬%.1f度" % (longitude, latitude))
    if row.get("pressure"):
        parts.append("气压%s百帕" % row["pressure"])
    if row.get("wind_speed"):
        parts.append("最大风速%s米/秒" % row["wind_speed"])
    if row.get("wind_dir"):
        parts.append("向%s移动" % row["wind_dir"])
    return "，".join(parts) if parts else "暂无数据"
