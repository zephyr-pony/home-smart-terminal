"""极数本源生活数据（D112）：快递、油价、药品说明书、台风、空气质量、商品条码。

为什么单独一层：六个接口共用一套鉴权、错误码、超时和缓存；`tools/` 只负责把
事实讲给模型。它是第三方聚合，不是官方数据源，查不到就说查不到。

额度很紧（多数 20 次/日，药品只有 5 次/日），所以缓存按数据类型分开：
快递 10 分钟、油价 6 小时、药品 7 天、台风 10 分钟、空气 6 小时、条码 7 天。

**定位是可选增强（D114）**：用户 2026-12-04 定了「暂时不要太依赖」。不要在这里
加新接口、新参数或离线缓存；查不到就走 `web_search` 退让。整个模块靠 APIZERO_KEY
是否存在来决定要不要注册工具，清空即关闭。
"""

import json
import threading
import time
from datetime import datetime

import requests

BASE = "https://v1.apizero.cn/api/"
TIMEOUT_SECONDS = 6
CACHE_MAX = 256

EXPRESS_TTL = 10 * 60
OIL_TTL = 6 * 3600
DRUG_TTL = 7 * 24 * 3600
TYPHOON_TTL = 10 * 60
AIR_TTL = 6 * 3600
BARCODE_TTL = 7 * 24 * 3600

FALLBACK_HINT = "可以先用 web_search 查公开信息；查不到就如实说没查到。"

_COM_ALIASES = {
    "顺丰": "sf", "顺丰速运": "sf", "顺丰快递": "sf", "sf": "sf",
    "圆通": "yto", "圆通速递": "yto", "圆通快递": "yto", "yto": "yto",
    "中通": "zto", "中通快递": "zto", "zto": "zto",
    "申通": "sto", "申通快递": "sto", "sto": "sto",
    "百世": "best", "百世快递": "best", "best": "best",
    "极兔": "jt", "极兔速递": "jt", "极兔快递": "jt", "jt": "jt",
}


class ApiZeroError(RuntimeError):
    """生活数据查询失败；消息直接给用户/模型看。"""


class ApiZero:
    def __init__(self, key="", city="", city_lookup=None, timeout=TIMEOUT_SECONDS):
        self.key = str(key or "").strip()
        self.default_city = str(city or "").strip()
        self._city_lookup = city_lookup
        self.timeout = timeout
        self._cache = {}
        self._lock = threading.RLock()

    def enabled(self):
        return bool(self.key)

    def set_city_lookup(self, lookup):
        self._city_lookup = lookup

    def city(self, value=""):
        """城市：调用方给的 > facts 里的家 > 配置兜底；都没有就明说不知道。"""
        city = str(value or "").strip()
        if city:
            return city
        if self._city_lookup is not None:
            try:
                city = str(self._city_lookup() or "").strip()
            except Exception:
                city = ""
        city = city or self.default_city
        if not city:
            raise ApiZeroError("还不知道城市。告诉我你在哪个城市，我再查。")
        return city

    # ---------- 六个能力 ----------

    def express(self, number, com="", phone=""):
        number = str(number or "").strip()
        if not number:
            raise ApiZeroError("要查哪个快递单号？")
        com = _express_com(com, number)
        if not com:
            raise ApiZeroError("这是哪家快递？顺丰、圆通、中通、申通、百世、极兔，说一个。")
        params = {"number": number, "com": com}
        if phone:
            params["phone"] = str(phone).strip()[-4:]
        return self._request("GET", "express", "快递查询", params=params,
                             ttl=EXPRESS_TTL)

    def oil_price(self, region=""):
        province = str(region or "").strip() or self.city()
        return self._request("POST", "oil-price", "油价",
                             payload={"province": province}, ttl=OIL_TTL)

    def drug_search(self, name):
        name = str(name or "").strip()
        if not name:
            raise ApiZeroError("要查哪种药？说个药名，比如「布洛芬」。")
        return self._request("GET", "drug-insert", "药品说明书",
                             params={"name": name}, ttl=DRUG_TTL)

    def drug_detail(self, drug_id):
        drug_id = str(drug_id or "").strip()
        if not drug_id:
            raise ApiZeroError("要先按药名搜到说明书 ID，再查详情。")
        return self._request("GET", "drug-insert", "药品说明书",
                             params={"id": drug_id}, ttl=DRUG_TTL)

    def typhoon_list(self):
        return self._request("POST", "typhoon", "台风",
                             payload={"action": "list", "status": "active"},
                             ttl=TYPHOON_TTL)

    def typhoon_detail(self, typhoon_id):
        typhoon_id = str(typhoon_id or "").strip()
        if not typhoon_id:
            raise ApiZeroError("要先查活跃台风列表，拿到 id 再看路径。")
        return self._request("POST", "typhoon", "台风",
                             payload={"action": "detail", "id": typhoon_id},
                             ttl=TYPHOON_TTL)

    def air_history(self, month="", city=""):
        region = str(city or "").strip() or self.city()
        return self._request("POST", "air-history", "空气质量",
                             payload={"city": region, "month": _normalize_month(month)},
                             ttl=AIR_TTL)

    def barcode(self, code):
        code = str(code or "").strip()
        if not code.isdigit() or not 8 <= len(code) <= 13:
            raise ApiZeroError("商品条码是 8–13 位数字，念一下或发图给我。")
        return self._request("GET", "barcode-lookup", "商品条码",
                             params={"barcode": code}, ttl=BARCODE_TTL)

    # ---------- HTTP 与缓存 ----------

    def _request(self, method, path, label, params=None, payload=None, ttl=0):
        if not self.enabled():
            raise ApiZeroError("还没配置 APIZERO_KEY。")
        cache_key = (
            method, path,
            tuple(sorted((str(key), str(value)) for key, value in (params or {}).items())),
            json.dumps(payload or {}, sort_keys=True, ensure_ascii=False),
        )
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > now:
                return cached[1]

        last_error = ""
        body = None
        headers = {"Authorization": "Bearer " + self.key}
        for _ in range(2):
            try:
                if method == "GET":
                    response = requests.get(
                        BASE + path, params=params, headers=headers,
                        timeout=self.timeout,
                    )
                else:
                    response = requests.post(
                        BASE + path, json=payload, headers=headers,
                        timeout=self.timeout,
                    )
                body = response.json()
                break
            except (requests.RequestException, ValueError) as exc:
                last_error = str(exc)[:80]
                continue
        if body is None:
            raise ApiZeroError("%s接口连不上：%s。%s" % (
                label, last_error or "网络错误", FALLBACK_HINT))
        if body.get("code") != 0:
            raise ApiZeroError(_error_text(body, label))

        data = body.get("data") or {}
        with self._lock:
            if len(self._cache) >= CACHE_MAX:
                self._cache = {
                    key: value for key, value in self._cache.items()
                    if value[0] > now
                }
                if len(self._cache) >= CACHE_MAX:
                    self._cache.clear()
            self._cache[cache_key] = (now + ttl, data)
        return data


def _express_com(value, number):
    """公司名归一；没给就按单号前缀猜，猜不出返回空让模型问。"""
    key = str(value or "").strip().lower()
    if key in _COM_ALIASES:
        return _COM_ALIASES[key]
    if key:
        return ""
    upper = str(number or "").upper()
    for prefix, code in (("SF", "sf"), ("YT", "yto"), ("JT", "jt"),
                         ("BEST", "best"), ("STO", "sto")):
        if upper.startswith(prefix):
            return code
    return ""


def _normalize_month(value):
    """月份归一成 YYYYMM；空=本月，也认「上月」「2026-11」。"""
    text = str(value or "").strip()
    today = datetime.now()
    if not text or text in ("本月", "这个月", "current", "current month"):
        year, month = today.year, today.month
    elif text in ("上月", "上个月", "last month", "last-month"):
        year, month = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    else:
        year = month = 0
        if len(text) == 6 and text.isdigit():
            year, month = int(text[:4]), int(text[4:])
        elif "-" in text:
            parts = text.split("-")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                year, month = int(parts[0]), int(parts[1])
        elif "年" in text and "月" in text:
            head, tail = text.split("年", 1)
            if head.isdigit():
                year = int(head)
                month_text = tail.replace("月", "").strip()
                if month_text.isdigit():
                    month = int(month_text)
        if not year or not 1 <= month <= 12:
            raise ApiZeroError("月份说成「2026-11」或「202611」，我好查。")
        if (year, month) > (today.year, today.month):
            raise ApiZeroError("这个月还没过完，查不了。")
        if year < 2013:
            raise ApiZeroError("空气质量数据从 2013 年 1 月才有。")
    return "%04d%02d" % (year, month)


def _error_text(body, label):
    """把上游错误码翻成用户能听懂的话；不返回原始报文。"""
    code = body.get("code")
    if code == 4031:
        return "「%s」还没开通：去 apizero.cn 的接口页点「开通接口」（免费）。%s" % (
            label, FALLBACK_HINT)
    if code in (4011, 4013, 4014, 4015):
        return "极数本源的 API Key 无效或被限制，检查 .env 里的 APIZERO_KEY。%s" % (
            FALLBACK_HINT)
    if code == 4029:
        return "查得太快了，等一秒再试。"
    if code == 4030:
        return "「%s」今天的免费额度用完了，明天再试。%s" % (label, FALLBACK_HINT)
    if code == 4022:
        return "极数本源余额不足。%s" % FALLBACK_HINT
    if code in (4040, 4041):
        return "这个接口已下线或不存在。%s" % FALLBACK_HINT
    if code in (5000, 5020, 5021, 5030):
        return "上游暂时不可用，稍后再试。%s" % FALLBACK_HINT
    if code == 4000:
        return "参数不对：%s" % (body.get("msg") or "检查一下再试")
    return "查询失败：%s" % (body.get("msg") or "未知原因")
