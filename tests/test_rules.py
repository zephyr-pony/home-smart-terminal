"""限行规则自我补全（D109）：提案不生效、确认才生效、原文核对、缺口记录。"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import server
from agent import rule_sources
from agent.restrictions import RestrictionService
from domain.store import AgentStore
from tools.local import _restriction
from tools.rules import get_rule_tools


def service():
    return RestrictionService(AgentStore(":memory:"))


def test_official_entries_normalize_city_suffix():
    assert rule_sources.entries_for("上海市") == rule_sources.entries_for("上海")
    assert rule_sources.entries_for("上海市")[0][1] == "https://gaj.sh.gov.cn/"
    assert rule_sources.entries_for("不存在的城市") == []


def test_missing_rule_message_points_to_official_entry():
    text = _restriction(None, None, None, "上海", "", "")
    assert "还没收录" in text
    assert "官方入口" in text
    assert "gaj.sh.gov.cn" in text
    assert "rule_propose" in text
    assert "不要说出任何限行时段" in text


def test_seed_hangzhou_is_active():
    svc = service()
    assert len(svc.active("杭州")) == 3
    info = svc.check("杭州", "浙A12346", "local",
                     now=datetime(2026, 12, 3, 8, 0))
    assert info["restricted_today"] is True
    assert info["tails"] == [4, 6]


def test_proposal_does_not_take_effect_until_confirmed():
    svc = service()
    _, rows = svc.propose(
        "上海", "foreign", [["07:00", "10:00"]], {},
        all_numbers=True, scope="快速路",
        source_url="https://www.shanghai.gov.cn/a.html",
        source_title="上海市限行公告", quote="工作日七点到十点",
    )
    assert svc.check("上海", "沪A12345", "foreign") is None
    assert len(svc.pending("上海")) == 1
    assert svc.confirm(rows[0]["id"]) is not None
    info = svc.check("上海", "沪A12345", "foreign",
                     now=datetime(2026, 12, 3, 8, 0))
    assert info["all_numbers"] is True
    assert info["restricted_today"] is True


def test_new_rule_replaces_old_and_resolves_gap():
    svc = service()
    svc.record_gap("上海", "foreign")
    _, rows = svc.propose(
        "上海", "foreign", [["07:00", "10:00"]], {}, all_numbers=True,
        source_url="https://www.shanghai.gov.cn/a.html",
        source_title="公告", quote="工作日七点到十点",
    )
    svc.confirm(rows[0]["id"])
    assert svc.gaps() == []

    _, rows2 = svc.propose(
        "上海", "foreign", [["07:00", "09:00"]], {}, all_numbers=True,
        source_url="https://www.shanghai.gov.cn/b.html",
        source_title="新公告", quote="新的时段",
    )
    svc.confirm(rows2[0]["id"])
    active = svc.active("上海")
    assert len(active) == 1
    assert active[0]["windows"] == [["07:00", "09:00"]]


def test_reject_does_not_activate():
    svc = service()
    _, rows = svc.propose(
        "上海", "foreign", [["07:00", "10:00"]], {}, all_numbers=True,
        source_url="https://example.com/a.html",
        source_title="转载", quote="工作日七点到十点",
    )
    svc.reject(rows[0]["id"])
    assert svc.check("上海", "沪A12345", "foreign") is None
    assert svc.pending("上海") == []


def test_rule_tool_checks_quote(monkeypatch):
    svc = service()
    monkeypatch.setattr(
        "tools.rules.web.fetch",
        lambda url, max_chars=20000: "公告正文：工作日七点到十点限行，外地号牌全号段限行。",
    )
    tool = get_rule_tools(svc)[0]["execute"]

    text = tool(
        city="上海", plate_kind="foreign",
        windows=["07:00-10:00"], tails={}, all_numbers=True,
        scope="快速路", note="", source_url="https://www.shanghai.gov.cn/a.html",
        source_title="上海市公告",
        quote="工作日七点到十点限行，外地号牌全号段限行",
    )
    assert "待确认" in text
    assert len(svc.pending("上海")) == 1

    bad = tool(
        city="上海", plate_kind="local",
        windows=["07:00-10:00"], tails={"0": [1, 9]},
        source_url="https://www.shanghai.gov.cn/a.html",
        source_title="上海市公告", quote="这句话页面上根本不存在",
    )
    assert "没找到这段原文" in bad
    assert len(svc.pending("上海")) == 1


def test_rule_tool_rejects_bad_fields(monkeypatch):
    svc = service()
    tool = get_rule_tools(svc)[0]["execute"]
    text = tool(
        city="上海", plate_kind="foreign",
        windows=["09:00-07:00"], tails={}, all_numbers=True,
        source_url="https://www.shanghai.gov.cn/a.html",
        source_title="公告", quote="足够长的原文引用",
    )
    assert "开始要早于结束" in text


def test_rules_api_confirm(tmp_path, monkeypatch):
    svc = service()
    _, rows = svc.propose(
        "上海", "foreign", [["07:00", "10:00"]], {}, all_numbers=True,
        source_url="https://www.shanghai.gov.cn/a.html",
        source_title="公告", quote="工作日七点到十点",
    )

    class FakeAssistant:
        rules = svc

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    listed = client.get("/api/rules").json()
    assert listed["pending"][0]["city"] == "上海"

    response = client.post("/api/rules/%d/confirm" % rows[0]["id"])
    assert response.status_code == 200, response.text
    active = client.get("/api/rules").json()["active"]
    assert any(row["city"] == "上海" for row in active)
