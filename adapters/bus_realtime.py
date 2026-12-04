"""实时公交到站（D111）：极数本源（apizero.cn）聚合接口。

为什么单独一层：这是第三方聚合，不是公交集团官方；超时、缓存、额度、
错误口径都在这里统一处理，`tools/` 只负责把事实讲给模型。

三条边界（也写进工具描述，不靠模型自觉）：
- 到站分钟数是上游测算，答案要带「以车辆实际到站为准」；
- 查不到、没开通、额度用完都抛 `BusError`，消息直接给模型看，不编造；
- 免费额度 20 次/日，所以站名缓存 24 小时、到站缓存 45 秒、线路缓存 6 小时。
"""

import threading
import time

import requests

BUS_BASE = "https://v1.apizero.cn/api/bus-realtime"
TIMEOUT_SECONDS = 6
STATION_TTL = 24 * 3600
ARRIVAL_TTL = 45
LINE_TTL = 6 * 3600
CACHE_MAX = 256

FALLBACK_HINT = "可以先用 web_search 查公开信息；查不到就如实说没查到。"


class BusError(RuntimeError):
    """实时公交查询失败；消息直接给用户/模型看。"""


class BusRealtime:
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
            raise BusError("还不知道城市。告诉我你在哪个城市，我再查实时公交。")
        return city

    # ---------- 两个能力 ----------

    def arrivals(self, station, city="", platform=1, line=""):
        """某一站各线路的实时到站；同名站有多个且没有精确同名时返回候选。"""
        station = str(station or "").strip()
        if not station:
            raise BusError("要查哪一站？比如「南大街鑫荟金行」。")
        city = self.city(city)
        platform = _platform(platform)
        rows = self._stations(city, station)
        usable = [row for row in rows if row.get("queryable")]
        if not usable:
            if rows:
                raise BusError("「%s」不是能查到站的公交站（可能是地铁站），"
                               "换个站名试试。" % station)
            raise BusError("没查到「%s」这个公交站，站名说准一点？" % station)

        exact = [row for row in usable if row.get("name") == station]
        pick = exact[0] if exact else (usable[0] if len(usable) == 1 else None)
        if pick is None:
            return {
                "city": city,
                "query": station,
                "candidates": [row.get("name") for row in usable][:6],
            }

        data = self._post({
            "type": "query", "city": city,
            "station": pick.get("name"), "direction": platform,
        }, ARRIVAL_TTL)
        lines = []
        for item in data.get("lines") or []:
            lines.append({
                "line": item.get("line") or "",
                "terminal": item.get("terminal") or "",
                "price": item.get("price") or "",
                "buses": [_bus(row) for row in (item.get("buses") or [])][:3],
            })
        result = {
            "city": city,
            "station": data.get("station") or pick.get("name"),
            "platform": data.get("direction") or platform,
            "platform_count": data.get("platform_count") or 1,
            "updated_at": data.get("updated_at") or "",
            "lines": lines,
        }
        if not line:
            return result

        wanted = _line_key(line)
        matched = [row for row in lines if _line_key(row["line"]) == wanted]
        if not matched:
            matched = [row for row in lines if wanted and wanted in _line_key(row["line"])]
        if not matched:
            result["lines"] = []
            result["available_lines"] = [row["line"] for row in lines][:12]
        else:
            result["lines"] = matched
        return result

    def line_status(self, line, city=""):
        """一条线当前所有在途车辆；station 不给时用这个回答「车到哪了」。"""
        line = str(line or "").strip()
        if not line:
            raise BusError("要查哪一路？比如「1路」。")
        city = self.city(city)
        data = self._post({
            "type": "line-live", "city": city, "line": line,
        }, ARRIVAL_TTL)
        return {
            "city": city,
            "line": data.get("line") or line,
            "start": data.get("start") or "",
            "end": data.get("end") or "",
            "updated_at": data.get("updated_at") or "",
            "buses": [{
                "plate": row.get("bus_id") or "",
                "status": row.get("status") or "",
                "station": row.get("station") or "",
                "order": row.get("order"),
                "stops_remaining": row.get("stops_remaining"),
            } for row in (data.get("buses") or [])][:8],
        }

    # ---------- HTTP 与缓存 ----------

    def _stations(self, city, keyword):
        data = self._post({
            "type": "stations", "city": city, "station": keyword,
        }, STATION_TTL)
        return data.get("stations") or []

    def _post(self, payload, ttl):
        cache_key = tuple(sorted((key, str(value))
                                 for key, value in payload.items()))
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > now:
                return cached[1]

        last_error = ""
        body = None
        for _ in range(2):
            try:
                response = requests.post(
                    BUS_BASE, json=dict(payload),
                    headers={
                        "Authorization": "Bearer " + self.key,
                        "Content-Type": "application/json",
                    },
                    timeout=self.timeout,
                )
                body = response.json()
                break
            except (requests.RequestException, ValueError) as exc:
                last_error = str(exc)[:80]
                continue
        if body is None:
            raise BusError("实时公交接口连不上：%s。%s" % (
                last_error or "网络错误", FALLBACK_HINT))
        if body.get("code") != 0:
            raise BusError(_error_text(body))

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


def _bus(row):
    return {
        "plate": row.get("bus_id") or "",
        "status": row.get("status") or "",
        "stops_remaining": row.get("stops_remaining"),
        "minutes": row.get("travel_minutes"),
    }


def _platform(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 1
    return max(1, min(4, number))


def _line_key(name):
    """线路名归一：去掉空格和「路」，用来判断「1」和「1路」是同一条。"""
    return str(name or "").replace(" ", "").replace("路", "").lower()


def _error_text(body):
    """把上游错误码翻成用户能听懂的话；不返回原始报文（可能带内部信息）。"""
    code = body.get("code")
    if code == 4031:
        return "实时公交接口还没开通：去 apizero.cn 的接口页点「开通接口」（免费）。%s" % (
            FALLBACK_HINT)
    if code in (4011, 4015):
        return "实时公交的 API Key 无效，检查 .env 里的 APIZERO_KEY。%s" % FALLBACK_HINT
    if code in (4029, 4030):
        return "实时公交今天额度用完了或查得太频繁，缓一会儿再试。%s" % FALLBACK_HINT
    if code == 4040:
        return "实时公交接口已下线。%s" % FALLBACK_HINT
    return "实时公交查询失败：%s。%s" % (
        body.get("msg") or "未知原因", FALLBACK_HINT)
