"""生活数据（D112）：缓存、开通提示、格式化，以及六个工具的输出。"""

from datetime import datetime

import pytest

import adapters.apizero as apizero_mod
from adapters.apizero import ApiZero, ApiZeroError
from tools.life import get_life_tools


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def _ok(data):
    return _Response({"code": 0, "msg": "成功", "data": data})


def _fake(monkeypatch, handler):
    calls = []

    def get(url, **kwargs):
        params = kwargs.get("params") or {}
        calls.append(("GET", url, params))
        return handler("GET", params)

    def post(url, **kwargs):
        payload = kwargs.get("json") or {}
        calls.append(("POST", url, payload))
        return handler("POST", payload)

    monkeypatch.setattr(apizero_mod.requests, "get", get)
    monkeypatch.setattr(apizero_mod.requests, "post", post)
    return calls


OIL = {
    "province": "山东",
    "update_date": "2026-12-03",
    "prices": [
        {"name": "92号汽油", "type": "gasoline_92", "price": 7.4, "unit": "元/升"},
        {"name": "95号汽油", "type": "gasoline_95", "price": 7.94, "unit": "元/升"},
        {"name": "0号柴油", "type": "diesel_0", "price": 7.0, "unit": "元/升"},
    ],
    "next_adjustment": "下次油价12月10日24时调整",
    "forecast": "预计下调120元/吨",
}

EXPRESS = {
    "number": "YT7460266600081",
    "com": "yto",
    "com_name": "圆通速递",
    "status": "TRANSIT",
    "status_desc": "运输中",
    "traces": [
        {"time": "2026-12-04 09:12:00", "content": "快件已到达烟台转运中心"},
        {"time": "2026-12-03 18:00:00", "content": "快件已发出"},
    ],
}

DRUG_SEARCH = {
    "mode": "search",
    "query": "布洛芬",
    "found": True,
    "total": 2,
    "list": [
        {"id": "sms1", "name": "布洛芬缓释胶囊", "approval_no": "国药准字H1",
         "indications": "用于缓解轻至中度疼痛。"},
        {"id": "sms2", "name": "布洛芬混悬液", "approval_no": "国药准字H2",
         "indications": "用于儿童发热。"},
    ],
}

DRUG_DETAIL = {
    "mode": "detail",
    "id": "sms1",
    "found": True,
    "name": "布洛芬缓释胶囊",
    "sections": [
        {"name": "适应症", "content": "用于缓解轻至中度疼痛。"},
        {"name": "用法用量", "content": "口服，一次1粒，一日2次。"},
    ],
}

TYPHOON_LIST = {
    "active_count": 1,
    "typhoons": [{
        "id": "3257931", "tc_num": "2609", "name_cn": "巴威",
        "is_active": True, "description": "热带风暴",
    }],
}

TYPHOON_DETAIL = {
    "id": "3257931",
    "tc_num": "2609",
    "name_cn": "巴威",
    "current": {
        "time_cst": "2026-12-04 08:00", "grade": "热带风暴",
        "longitude": 118.5, "latitude": 14.2, "pressure": 1002,
        "wind_speed": 18, "wind_dir": "西西北",
    },
    "points": [
        {"time_cst": "2026-12-04 08:00", "grade": "热带风暴",
         "longitude": 118.5, "latitude": 14.2, "type": "analysis"},
        {"time_cst": "2026-12-05 08:00", "grade": "强热带风暴",
         "longitude": 116.0, "latitude": 16.0, "type": "forecast"},
    ],
}

AIR = {
    "meta": {"city": "烟台", "month": "202611",
             "month_format": "2026年11月", "total_days": 30},
    "summary": {
        "aqi_avg": 58.3,
        "aqi_avg_level": "良",
        "best_day": {"date": "2026-11-05", "aqi": 28, "level": "优"},
        "worst_day": {"date": "2026-11-20", "aqi": 168, "level": "中度污染"},
        "days_distribution": {"excellent": 8, "good": 18, "light": 3,
                              "medium": 1, "heavy": 0, "severe": 0},
        "overall_text": "本月整体以良为主。",
    },
    "daily": [],
}

BARCODE = {
    "barcode": "6921168509256",
    "found": True,
    "name": "农夫山泉 饮用天然水550ml",
    "brand": "农夫山泉",
    "manufacturer": "农夫山泉股份有限公司",
    "spec": "550ml",
    "price": 1.5,
}


def test_oil_price_is_cached_and_uses_home_city(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(OIL))
    apizero = ApiZero("sk_test", city="烟台")

    first = apizero.oil_price()
    second = apizero.oil_price()

    assert first["province"] == "山东"
    assert second is first
    assert len(calls) == 1
    assert calls[0][2]["province"] == "烟台"


def test_express_infers_company_and_masks_number(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(EXPRESS))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[0]["execute"]

    text = execute(number="YT7460266600081")

    assert "圆通速递" in text
    assert "运输中" in text
    assert "****0081" in text
    assert "YT7460266600081" not in text
    assert "12月4日 09:12" in text
    assert calls[0][2]["com"] == "yto"


def test_express_phone_keeps_last_four(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(EXPRESS))
    apizero = ApiZero("sk_test", city="烟台")

    apizero.express("SF1234567890", com="顺丰", phone="13800001234")

    assert calls[0][2]["com"] == "sf"
    assert calls[0][2]["phone"] == "1234"


def test_express_without_company_asks(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(EXPRESS))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[0]["execute"]

    text = execute(number="1234567890")

    assert "哪家快递" in text


def test_express_unsupported_company_points_to_web_search(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(EXPRESS))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[0]["execute"]

    text = execute(number="1234567890", company="韵达")

    assert "web_search" in text
    assert "韵达" in text
    assert calls == []


def test_express_phone_alone_is_rejected(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(EXPRESS))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[0]["execute"]

    text = execute(phone="1234")

    assert "只按单号查" in text
    assert calls == []


def test_fuel_tool_formats_prices(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(OIL))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[1]["execute"]

    text = execute()

    assert "山东" in text
    assert "92号汽油 7.4 元/升" in text
    assert "0号柴油 7 元/升" in text
    assert "以当地加油站为准" in text


def test_fuel_tool_falls_back_to_change_rate_date(monkeypatch):
    data = dict(OIL)
    data["update_date"] = None
    data["change_rate_as_of"] = "2026-12-04"
    _fake(monkeypatch, lambda method, payload: _ok(data))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[1]["execute"]

    text = execute()

    assert "数据更新 12月4日" in text


def test_medicine_search_then_detail(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(
        DRUG_DETAIL if (data or {}).get("id") else DRUG_SEARCH))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[2]["execute"]

    text = execute(name="布洛芬")
    assert "布洛芬缓释胶囊" in text
    assert "sms1" in text
    assert "别凭印象补" in text
    assert "以药盒说明书和医嘱为准" in text

    detail = execute(id="sms1")
    assert "用法用量" in detail
    assert "一次1粒" in detail
    assert len(calls) == 2


def test_medicine_not_found(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(
        {"mode": "search", "query": "不存在", "found": False, "list": []}))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[2]["execute"]

    assert "没查到" in execute(name="不存在")


def test_typhoon_list_and_detail(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(
        TYPHOON_DETAIL if (data or {}).get("action") == "detail" else TYPHOON_LIST))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[3]["execute"]

    text = execute()
    assert "巴威" in text
    assert "id=3257931" in text

    detail = execute(action="detail", id="3257931")
    assert "东经118.5度、北纬14.2度" in detail
    assert "预报" in detail


def test_air_quality_history_formats_summary(monkeypatch):
    calls = _fake(monkeypatch, lambda method, data: _ok(AIR))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[4]["execute"]

    text = execute(month="2026-11")

    assert "2026年11月" in text
    assert "平均 AQI 58.3（良）" in text
    assert "最好 11月5日" in text
    assert "最差 11月20日" in text
    assert calls[0][2]["month"] == "202611"


def test_air_quality_current_month_includes_today(monkeypatch):
    today = datetime.now()
    month_code = today.strftime("%Y%m")
    today_date = today.strftime("%Y-%m-%d")
    data = {
        "meta": {"city": "烟台", "month": month_code,
                 "month_format": "%d年%d月" % (today.year, today.month),
                 "total_days": 4},
        "summary": {
            "aqi_avg": 40,
            "aqi_avg_level": "优",
            "best_day": {"date": today_date, "aqi": 36, "level": "优"},
            "worst_day": {"date": today_date, "aqi": 36, "level": "优"},
            "days_distribution": {"excellent": 4, "good": 0, "light": 0,
                                  "medium": 0, "heavy": 0, "severe": 0},
        },
        "daily": [{
            "date": today_date, "aqi": 36, "level": "优",
            "primary_pollutant": "无",
            "pollutants": {"pm2_5": 14, "pm10": 40},
        }],
    }
    calls = _fake(monkeypatch, lambda method, payload: _ok(data))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[4]["execute"]

    text = execute()

    assert "（今天）" in text
    assert "AQI 36（优）" in text
    assert "PM2.5 14 微克/立方米" in text
    assert "日值" in text
    assert calls[0][2]["month"] == month_code


def test_month_normalization():
    today = datetime.now()
    this_month = "%04d%02d" % (today.year, today.month)
    if today.month > 1:
        previous = "%04d%02d" % (today.year, today.month - 1)
    else:
        previous = "%04d12" % (today.year - 1)

    assert apizero_mod._normalize_month("") == this_month
    assert apizero_mod._normalize_month("2026-11") == "202611"
    assert apizero_mod._normalize_month("202611") == "202611"
    assert apizero_mod._normalize_month("2026年11月") == "202611"
    assert apizero_mod._normalize_month("本月") == this_month
    assert apizero_mod._normalize_month("上个月") == previous

    with pytest.raises(ApiZeroError):
        apizero_mod._normalize_month("2099-01")
    with pytest.raises(ApiZeroError):
        apizero_mod._normalize_month("2012-01")


def test_barcode_not_found(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(
        {"barcode": "12345678", "found": False}))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[5]["execute"]

    assert "没查到" in execute(barcode="12345678")


def test_barcode_formats_product(monkeypatch):
    _fake(monkeypatch, lambda method, data: _ok(BARCODE))
    execute = get_life_tools(ApiZero("sk_test", city="烟台"))[5]["execute"]

    text = execute(barcode="6921168509256")

    assert "农夫山泉 饮用天然水550ml" in text
    assert "品牌 农夫山泉" in text
    assert "参考价 1.5 元" in text


def test_not_activated_message(monkeypatch):
    _fake(monkeypatch, lambda method, data: _Response({
        "code": 4031, "msg": "请先开通「oil-price」。"}))
    apizero = ApiZero("sk_test", city="烟台")

    with pytest.raises(ApiZeroError) as exc:
        apizero.oil_price("山东")
    assert "开通接口" in str(exc.value)
    assert "web_search" in str(exc.value)


def test_tools_not_registered_without_key():
    assert get_life_tools(None) == []
    assert get_life_tools(ApiZero("")) == []
