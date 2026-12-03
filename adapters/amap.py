"""高德 Web 服务：公交线路/站点、地理编码、公共交通换乘（D106）。

为什么单独一层：`tools/` 只负责把事实讲给模型，超时、重试、缓存、错误口径
都在这里统一处理，三个工具不各写一遍。

边界（写进工具描述，不靠模型自觉）：
- 高德公开接口**没有实时到站**，这里给的是「预计耗时」，不是「下一班几分钟」；
- 接口失败抛 `AmapError`，消息直接给用户看，不返回编造的结果；
- 缓存按数据类型分：线路/站点 6 小时（首末班很少变），换乘 5 分钟（路况会变），
  地理编码 30 天（地址不会动）。
"""

import threading
import time

import requests

AMAP_BASE = "https://restapi.amap.com/v3"
TIMEOUT_SECONDS = 6
BUS_TTL = 6 * 3600
ROUTE_TTL = 5 * 60
GEO_TTL = 30 * 24 * 3600
CACHE_MAX = 512


class AmapError(RuntimeError):
    """高德调用失败；消息直接给用户/模型看。"""


class Amap:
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
            raise AmapError("还不知道城市。告诉我你在哪个城市，我再查。")
        return city

    # ---------- 三个能力 ----------

    def bus_lines(self, keywords, city=""):
        """按线路名查：首末班、票价、始发终到、途经站数。"""
        keywords = str(keywords or "").strip()
        if not keywords:
            raise AmapError("要查哪条线路？比如「1路」「地铁1号线」。")
        city = self.city(city)
        data = self._get("/bus/linename", {
            "city": city, "keywords": keywords, "extensions": "all",
        }, BUS_TTL)
        lines = []
        for item in (data.get("buslines") or [])[:8]:
            lines.append({
                "name": item.get("name") or "",
                "start": item.get("start_stop") or "",
                "end": item.get("end_stop") or "",
                "first": _hhmm(item.get("start_time")),
                "last": _hhmm(item.get("end_time")),
                "price": item.get("total_price") or item.get("basic_price") or "",
                "stops": len(item.get("busstops") or []),
                "type": item.get("type") or "公交",
            })
        # 高德的线路搜索是模糊的：查「1路」会带出「200路」「分水1路」。
        # 有精确同名（含两个方向）就只留它们，别让模型念错线路的时刻。
        exact = [line for line in lines if _line_key(line["name"]) == _line_key(keywords)]
        return {"city": city, "keywords": keywords, "lines": exact or lines[:5]}

    def bus_stops(self, keywords, city=""):
        """按站名查：经过这个站的线路。"""
        keywords = str(keywords or "").strip()
        if not keywords:
            raise AmapError("要查哪个站？比如「武林广场」。")
        city = self.city(city)
        data = self._get("/bus/stopname", {
            "city": city, "keywords": keywords,
        }, BUS_TTL)
        stops = []
        for item in (data.get("busstops") or [])[:5]:
            names = [line.get("name") or "" for line in (item.get("buslines") or [])]
            stops.append({
                "name": item.get("name") or "",
                "location": item.get("location") or "",
                "lines": [name for name in names if name][:20],
                "line_count": len(names),
            })
        return {"city": city, "keywords": keywords, "stops": stops}

    def geocode(self, address, city=""):
        """地址/地点名 → 坐标；返回前几个候选，避免把同名地方认错。"""
        address = str(address or "").strip()
        if not address:
            raise AmapError("要查的地址是空的。")
        city = self.city(city)
        data = self._get("/geocode/geo", {
            "address": address, "city": city,
        }, GEO_TTL)
        matches = []
        for item in (data.get("geocodes") or [])[:3]:
            matches.append({
                "name": item.get("formatted_address") or address,
                "location": item.get("location") or "",
                "district": item.get("district") or "",
                "city": item.get("city") or "",
            })
        return {"city": city, "query": address, "matches": matches}

    def transit(self, origin, destination, city=""):
        """A → B 的公共交通方案（步行 + 公交/地铁换乘 + 预计耗时）。"""
        city = self.city(city)
        start = self.geocode(origin, city)
        end = self.geocode(destination, city)
        result = {
            "city": city,
            "origin": start,
            "destination": end,
            "plans": [],
        }
        if not start["matches"] or not end["matches"]:
            return result
        data = self._get("/direction/transit/integrated", {
            "city": city,
            "origin": start["matches"][0]["location"],
            "destination": end["matches"][0]["location"],
        }, ROUTE_TTL)
        for item in ((data.get("route") or {}).get("transits") or [])[:3]:
            plans = result["plans"]
            plans.append({
                "duration_min": _minutes(item.get("duration")),
                "walking_m": _int(item.get("walking_distance")),
                "fare": item.get("cost") or "",
                "segments": _segments(item.get("segments") or []),
            })
        return result

    def driving_restriction(self, origin, destination, plate="", city=""):
        """带车牌算路：这条路现在会不会被限行（全国，高德算路数据）。

        给的是「这条路线」的结论，不是「今天限几号」的政策。
        """
        city = self.city(city)
        start = self.geocode(origin, city)
        end = self.geocode(destination, city)
        result = {
            "city": city,
            "origin": start,
            "destination": end,
            "plate": str(plate or "").strip().upper(),
            "paths": [],
        }
        if not start["matches"] or not end["matches"]:
            return result
        params = {
            "origin": start["matches"][0]["location"],
            "destination": end["matches"][0]["location"],
            "show_fields": "cost",
        }
        if result["plate"]:
            params["plate"] = result["plate"]
        data = self._get("/direction/driving", params, ROUTE_TTL,
                         base="https://restapi.amap.com/v5")
        for item in ((data.get("route") or {}).get("paths") or [])[:3]:
            cost = item.get("cost") or {}
            result["paths"].append({
                "distance_m": _int(item.get("distance")),
                "duration_min": _minutes(cost.get("duration")),
                "restricted": str(item.get("restriction")) not in ("0", "None", ""),
                "restriction": str(item.get("restriction") or ""),
            })
        return result

    # ---------- HTTP 与缓存 ----------

    def _get(self, path, params, ttl, base=None):
        params = {key: value for key, value in params.items()
                  if value not in (None, "")}
        cache_key = (path, tuple(sorted(params.items())))
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > now:
                return cached[1]

        last_error = ""
        data = None
        for _ in range(2):
            try:
                response = requests.get(
                    (base or AMAP_BASE) + path,
                    params=dict(params, key=self.key),
                    timeout=self.timeout,
                )
                data = response.json()
                break
            except (requests.RequestException, ValueError) as exc:
                last_error = str(exc)[:80]
                continue
        if data is None:
            raise AmapError("高德接口连不上：%s" % last_error)
        if str(data.get("status")) != "1":
            raise AmapError("高德接口返回失败：%s" % (data.get("info") or "未知原因"))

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


def _hhmm(value):
    """高德给 "0600" / "2100"，念之前转成 06:00。"""
    text = str(value or "").strip()
    if len(text) == 4 and text.isdigit():
        return "%s:%s" % (text[:2], text[2:])
    return text


def _line_key(name):
    """线路名归一：去掉方向括号和空格，用来判断「1路」是不是同一条。"""
    return str(name or "").split("(")[0].split("（")[0].replace(" ", "").lower()


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _minutes(seconds):
    number = _int(seconds)
    if not number:
        return 0
    return max(1, int(round(number / 60.0)))


def _segments(segments):
    """把高德的换乘段压成「步行/公交/地铁」几行，去掉坐标和无关字段。"""
    result = []
    for segment in segments:
        walking = segment.get("walking") or {}
        if _int(walking.get("distance")):
            result.append({
                "type": "步行",
                "distance_m": _int(walking.get("distance")),
                "duration_min": _minutes(walking.get("duration")),
            })
        bus = segment.get("bus") or {}
        for line in (bus.get("buslines") or [])[:1]:
            result.append({
                "type": line.get("type") or "公交",
                "line": line.get("name") or "",
                "from": (line.get("departure_stop") or {}).get("name") or "",
                "to": (line.get("arrival_stop") or {}).get("name") or "",
                "stops": _int(line.get("via_num")),
                "duration_min": _minutes(line.get("duration")),
            })
        railway = segment.get("railway") or {}
        if railway.get("name"):
            result.append({
                "type": "火车",
                "line": railway.get("name") or "",
                "from": (railway.get("departure_stop") or {}).get("name") or "",
                "to": (railway.get("arrival_stop") or {}).get("name") or "",
                "stops": 0,
                "duration_min": _minutes(railway.get("time")),
            })
    return result
