"""LLM 用量与花费（阶段 6 的「成本统计」）。

为什么单独记一份：一个家的用量看不出问题，但「这个月花了多少」「换模型值不值」
「本地兜底省不省钱」都得有数。以前 `llm.py` 把响应里的 `usage` 整包丢掉了，
线上没有任何一处能回答这三个问题。

记录点放在 `llm.py` 的响应出口——网页、CLI、设备语音、看图、子任务、提醒措辞
全都经过那里；各调用点各写一遍必然漏掉一处（D84 记对话时的教训）。

为什么不写库：和思考日志（D63）一样是观测数据，不是用户资产；按大小滚动，
删了不影响任何回答。费用在**读取时**才折算，所以以后补上单价，历史用量也跟着
能算——token 数不会因为改价而变。
"""
import json
import os
import threading
import time
from datetime import date, timedelta

from config import (
    DATA_DIR,
    LLM_PRICE_INPUT,
    LLM_PRICE_OUTPUT,
    USAGE_LOG_ENABLED,
)

ENABLED = bool(USAGE_LOG_ENABLED)
MAX_BYTES = 5 * 1024 * 1024
LOG_PATH = os.path.join(DATA_DIR, "usage.jsonl")
# 单价：元 / 百万 token。0 表示没填，汇总里 `cost` 就是 None，前端只说 token。
PRICE_INPUT = float(LLM_PRICE_INPUT or 0)
PRICE_OUTPUT = float(LLM_PRICE_OUTPUT or 0)
CURRENCY = "元"
_lock = threading.Lock()


def priced():
    """填了单价才算钱（只填一边也算：另一边按 0 算）。"""
    return bool(PRICE_INPUT or PRICE_OUTPUT)


def cost_of(prompt_tokens, completion_tokens):
    """按当前单价折算一次调用的钱；没填单价返回 None（不是 0）。"""
    if not priced():
        return None
    return round(
        (float(prompt_tokens or 0) * PRICE_INPUT
         + float(completion_tokens or 0) * PRICE_OUTPUT) / 1000000.0,
        4,
    )


def _tokens(usage_data):
    """从 OpenAI 兼容的 usage 里取数字；各家字段不全，缺的就当 0。"""
    usage_data = usage_data or {}
    details = usage_data.get("prompt_tokens_details") or {}
    out_details = usage_data.get("completion_tokens_details") or {}
    prompt = int(usage_data.get("prompt_tokens") or 0)
    completion = int(usage_data.get("completion_tokens") or 0)
    total = int(usage_data.get("total_tokens") or (prompt + completion))
    return {
        "prompt": prompt,
        "completion": completion,
        "total": total,
        # 缓存命中的提示词（部分网关给），看清楚缓存省了多少
        "cached": int(details.get("cached_tokens") or 0),
        # 思考 token（算在 completion 里，单独记一份便于对比开/关思考）
        "reasoning": int(out_details.get("reasoning_tokens") or 0),
    }


def record(model, usage_data, seconds, kind="chat", host=""):
    """记一次调用。写失败不许影响回答；网关没给 usage 也照样记一条（tokens 记 0）。

    网关不给 usage 时记 `no_usage=True`，汇总里会说「有几成调用拿不到用量」，
    而不是把 0 混进平均值假装很便宜。

    `host` 是这一发打给了谁（只有域名，不带路径和 query）。数据账本靠它回答
    「今天向外发了几次、发给谁」——这是「数据不出门」里唯一能自证的那半句。
    """
    if not ENABLED:
        return
    counts = _tokens(usage_data)
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": str(model or "")[:60],
        "kind": str(kind or "chat")[:12],
        "host": host_of(host) if host else "",
        "seconds": round(float(seconds or 0), 2),
        "no_usage": not bool(usage_data),
    }
    entry.update(counts)
    line = json.dumps(entry, ensure_ascii=False)
    try:
        with _lock:
            folder = os.path.dirname(LOG_PATH)
            if folder:
                os.makedirs(folder, exist_ok=True)
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > MAX_BYTES:
                os.replace(LOG_PATH, LOG_PATH + ".1")
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass


def _read_all():
    try:
        with _lock:
            with open(LOG_PATH, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
    except OSError:
        return []
    items = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            items.append(item)
    return items


def tail(limit=50):
    """最近 N 条，新的在后。"""
    try:
        limit = max(1, min(int(limit or 50), 500))
    except (TypeError, ValueError):
        limit = 50
    return _read_all()[-limit:]


def _blank():
    return {"calls": 0, "prompt": 0, "completion": 0, "total": 0,
            "cached": 0, "reasoning": 0, "seconds": 0.0, "no_usage": 0}


def host_of(url):
    """把一个 URL 收成 `host[:port]`：账本只说「发给了谁」，不记路径和参数。

    query 里可能有 key（有些网关就这么带），只留域名才敢给人看。
    """
    text = str(url or "").strip()
    if not text:
        return ""
    without_scheme = text.split("://", 1)[-1]
    host = without_scheme.split("/", 1)[0].split("?", 1)[0]
    return host[:80]


def _add(bucket, item):
    bucket["calls"] += 1
    for key in ("prompt", "completion", "total", "cached", "reasoning"):
        bucket[key] += int(item.get(key) or 0)
    bucket["seconds"] += float(item.get("seconds") or 0)
    if item.get("no_usage"):
        bucket["no_usage"] += 1


def _finish(bucket):
    """补齐派生字段：平均耗时、花费。"""
    out = dict(bucket)
    out["seconds"] = round(bucket["seconds"], 1)
    out["avg_seconds"] = (
        round(bucket["seconds"] / bucket["calls"], 2) if bucket["calls"] else 0
    )
    out["cost"] = cost_of(bucket["prompt"], bucket["completion"])
    return out


def summary(days=7):
    """按天 + 按模型汇总最近 N 天（含今天）的用量，最近的一天排在最前。"""
    try:
        days = max(1, min(int(days or 7), 90))
    except (TypeError, ValueError):
        days = 7
    today = date.today()
    oldest = (today - timedelta(days=days - 1)).isoformat()

    by_day = {}
    by_model = {}
    by_host = {}
    total = _blank()
    for item in _read_all():
        day = str(item.get("at") or "")[:10]
        if not day or day < oldest:
            continue
        _add(total, item)
        day_bucket = by_day.setdefault(day, _blank())
        _add(day_bucket, item)
        model = str(item.get("model") or "未记录")
        model_bucket = by_model.setdefault(model, _blank())
        _add(model_bucket, item)
        host = str(item.get("host") or "未记录")
        host_bucket = by_host.setdefault(host, _blank())
        _add(host_bucket, item)

    day_rows = []
    for day in sorted(by_day, reverse=True):
        row = _finish(by_day[day])
        row["date"] = day
        day_rows.append(row)
    model_rows = []
    for model in sorted(by_model, key=lambda name: -by_model[name]["calls"]):
        row = _finish(by_model[model])
        row["model"] = model
        model_rows.append(row)
    host_rows = []
    for host in sorted(by_host, key=lambda name: -by_host[name]["calls"]):
        row = _finish(by_host[host])
        row["host"] = host
        host_rows.append(row)

    finished = _finish(total)
    finished["today"] = _finish(by_day.get(today.isoformat(), _blank()))
    finished["days"] = day_rows
    finished["models"] = model_rows
    # 出站去给了谁（数据账本用）：只有域名和次数，不含任何内容
    finished["hosts"] = host_rows
    finished["days_window"] = days
    finished["price"] = {
        "input": PRICE_INPUT,
        "output": PRICE_OUTPUT,
        "currency": CURRENCY,
        "priced": priced(),
    }
    return finished
