"""LLM 用量记录与花费折算（阶段 6 的成本统计）。

这一层的用途只有一个：能回答「这个月花了多少」。所以断言都围绕
「token 有没有记对」「没填单价时不许编钱」「网关不给用量要如实说」。
"""
import json
from datetime import date, timedelta

from fastapi.testclient import TestClient

import server
from agent import usage


def _use_temp_log(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "LOG_PATH", str(tmp_path / "usage.jsonl"))
    monkeypatch.setattr(usage, "ENABLED", True)
    monkeypatch.setattr(usage, "PRICE_INPUT", 0.0)
    monkeypatch.setattr(usage, "PRICE_OUTPUT", 0.0)


def _at(day_offset=0):
    return (date.today() - timedelta(days=day_offset)).isoformat() + "T10:00:00"


def test_record_and_tail(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    usage.record("deepseek-v4.1-flash", {
        "prompt_tokens": 7000, "completion_tokens": 120, "total_tokens": 7120,
        "prompt_tokens_details": {"cached_tokens": 6000},
        "completion_tokens_details": {"reasoning_tokens": 40},
    }, 2.5, "chat")
    usage.record("deepseek-v4.1-flash", {}, 1.2, "stream")

    items = usage.tail(10)
    assert len(items) == 2
    first = items[0]
    assert first["prompt"] == 7000 and first["completion"] == 120
    assert first["total"] == 7120
    assert first["cached"] == 6000 and first["reasoning"] == 40
    assert first["kind"] == "chat" and first["no_usage"] is False
    # 网关没给 usage：照样记一条调用，但明确标出来，别把 0 混进平均值
    assert items[1]["no_usage"] is True and items[1]["total"] == 0


def test_summary_groups_by_day_and_model(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    path = tmp_path / "usage.jsonl"
    rows = [
        {"at": _at(0), "model": "m-a", "kind": "chat", "seconds": 2.0,
         "prompt": 1000, "completion": 100, "total": 1100},
        {"at": _at(0), "model": "m-b", "kind": "stream", "seconds": 4.0,
         "prompt": 2000, "completion": 200, "total": 2200},
        {"at": _at(1), "model": "m-a", "kind": "chat", "seconds": 1.0,
         "prompt": 500, "completion": 50, "total": 550},
        # 超出窗口的那条不参与汇总
        {"at": _at(30), "model": "m-a", "kind": "chat", "seconds": 1.0,
         "prompt": 999999, "completion": 999999, "total": 999999 * 2},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    stats = usage.summary(7)
    assert stats["calls"] == 3
    assert stats["prompt"] == 3500 and stats["completion"] == 350
    assert stats["total"] == 3850
    assert stats["avg_seconds"] == 2.33
    # 今天的单独一块
    assert stats["today"]["calls"] == 2 and stats["today"]["total"] == 3300
    # 按天：最近的一天在前
    assert [row["date"] for row in stats["days"]] == [_at(0)[:10], _at(1)[:10]]
    assert stats["days"][1]["calls"] == 1
    # 按模型：调用多的在前
    assert stats["models"][0]["model"] == "m-a"
    assert stats["models"][0]["calls"] == 2


def test_cost_needs_price_and_uses_both_sides(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    usage.record("m", {"prompt_tokens": 1000000, "completion_tokens": 1000000,
                       "total_tokens": 2000000}, 5.0)
    # 没填单价：cost 是 None，不是 0——「不知道花了多少」和「花了 0 元」不是一回事
    assert usage.summary(7)["cost"] is None
    assert usage.summary(7)["price"]["priced"] is False

    monkeypatch.setattr(usage, "PRICE_INPUT", 1.0)
    monkeypatch.setattr(usage, "PRICE_OUTPUT", 4.0)
    stats = usage.summary(7)
    assert stats["price"]["priced"] is True
    assert stats["cost"] == 5.0          # 1 元 + 4 元
    assert stats["price"]["currency"] == "元"


def test_disabled_writes_nothing(monkeypatch, tmp_path):
    path = tmp_path / "usage.jsonl"
    monkeypatch.setattr(usage, "LOG_PATH", str(path))
    monkeypatch.setattr(usage, "ENABLED", False)
    usage.record("m", {"prompt_tokens": 10, "completion_tokens": 1,
                       "total_tokens": 11}, 1.0)
    assert not path.exists()
    assert usage.tail(5) == []
    assert usage.summary(7)["calls"] == 0


def test_summary_survives_corrupt_line(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    path = tmp_path / "usage.jsonl"
    path.write_text('{"at": "%s", "prompt": 10, "completion": 1, "total": 11}\n'
                    'not-json\n' % _at(0), encoding="utf-8")
    stats = usage.summary(7)
    assert stats["calls"] == 1 and stats["total"] == 11


def test_api_usage_reads_only(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    usage.record("m-a", {"prompt_tokens": 800, "completion_tokens": 20,
                         "total_tokens": 820}, 2.0)
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    client = TestClient(server.app)

    resp = client.get("/api/usage?days=7", headers={"Authorization": "Bearer secret"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["enabled"] is True
    assert data["calls"] == 1 and data["total"] == 820
    assert data["days"][0]["calls"] == 1


def test_api_usage_requires_token(monkeypatch, tmp_path):
    _use_temp_log(monkeypatch, tmp_path)
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    client = TestClient(server.app)
    assert client.get("/api/usage").status_code == 401


def test_overview_page_shows_usage_panel(monkeypatch):
    """概览页要有「用量与花费」：手机上也看得到这个月用了多少。"""
    monkeypatch.setattr(server, "API_TOKEN", "")
    client = TestClient(server.app)
    html = client.get("/").text
    assert 'id="usage-list"' in html
    assert 'id="usage-summary"' in html
    assert "用量与花费" in html
    assert "/api/usage" in html
