"""限行政策的官方入口（D109）。

只收核实过的政府/公安交管站点，不给媒体、百科和本地宝：那些页面常把旧规则
抄错日期，而语音里念错限行时间比说「没查到」糟得多。

用途有两个：模型先打开入口找「限行 / 通告」栏目；入口里没有时，用域名拼
`site:` 再搜一次，比让通用搜索引擎猜「哪个网站是官方的」可靠。清单是参考，
不是规则本身——规则仍要 web_fetch 读到原文、rule_propose 核对、用户确认。
"""
from urllib.parse import urlparse

_ENTRIES = {
    "北京": ("北京市公安局公安交通管理局", "https://jtgl.beijing.gov.cn/"),
    "上海": ("上海市公安局", "https://gaj.sh.gov.cn/"),
    "南京": ("南京市公安局", "https://gaj.nanjing.gov.cn/"),
    "武汉": ("武汉市公安局", "https://gaj.wuhan.gov.cn/"),
    "天津": ("天津市公安局", "https://ga.tj.gov.cn/"),
    "重庆": ("重庆市公安局", "https://gaj.cq.gov.cn/"),
    "杭州": ("杭州市人民政府", "https://www.hangzhou.gov.cn/"),
    "西安": ("西安市人民政府", "https://www.xa.gov.cn/"),
    "苏州": ("苏州市人民政府", "https://www.suzhou.gov.cn/"),
}


def city_key(city):
    """「上海市」和「上海」查同一份入口；只去掉行政后缀，不做拼音转换。"""
    text = str(city or "").strip()
    for suffix in ("特别行政区", "市"):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[:-len(suffix)]
    return text


def entries_for(city):
    row = _ENTRIES.get(city_key(city))
    return [row] if row else []


def official_note(city):
    """给模型看的一段入口提示；没收录返回空串，不占上下文。"""
    rows = entries_for(city)
    if not rows:
        return ""
    name, url = rows[0]
    host = urlparse(url).netloc
    if host.startswith("www."):
        host = host[4:]
    return (
        "官方入口：%s %s\n"
        "先打开这个入口找「限行 / 通告 / 交通管理」栏目；"
        "入口里没有，再用 web_search 搜「site:%s 限行 通告」。"
        % (name, url, host)
    )
