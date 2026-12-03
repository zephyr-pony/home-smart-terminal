"""单品价格流水（D108）：按品名查历史价、最低价、平均价。

价格来自小票「记上」时抄的票面金额；没有金额的行不记，绝不按市场价补。
"""

from agent.propose import ProposalService
from domain.store import AgentStore
from items import Items
from memory import Memory
from tools.items import get_items_tools


def make_items():
    return Items(":memory:")


def row(name, amount=None, unit_price=None, spec="", quantity=""):
    return {"name": name, "amount": amount, "unit_price": unit_price,
            "spec": spec, "quantity": quantity}


def test_record_and_summary():
    items = make_items()
    saved = items.record_purchases(
        [row("鸡蛋", 12.9, 12.9, "30枚"), row("生菜", 3.5, 3.5, "450g")],
        receipt_id="r1", bought_at="2026-12-02", store="盒马",
    )
    assert saved == 2
    assert items.purchases(name="鸡蛋")[0]["store"] == "盒马"

    items.record_purchases(
        [row("鸡蛋", 11.5, 11.5, "30枚")],
        receipt_id="r2", bought_at="2026-11-20", store="永辉",
    )
    summary = items.purchase_summary(name="鸡蛋")
    assert summary["count"] == 2
    assert summary["min_unit_price"] == 11.5
    assert summary["cheapest"]["store"] == "永辉"
    assert summary["latest"]["bought_at"] == "2026-12-02"


def test_lines_without_price_are_not_recorded():
    items = make_items()
    assert items.record_purchases([row("纸巾")], receipt_id="r1") == 0
    assert items.purchases(name="纸巾") == []


def test_same_receipt_is_not_double_counted():
    items = make_items()
    payload = [row("鸡蛋", 12.9, 12.9)]
    assert items.record_purchases(payload, receipt_id="r1",
                                  bought_at="2026-12-02") == 1
    assert items.record_purchases(payload, receipt_id="r1",
                                  bought_at="2026-12-02") == 0
    assert items.purchase_summary(name="鸡蛋")["count"] == 1


def test_name_filter_is_contains_and_escaped():
    items = make_items()
    items.record_purchases([row("土鸡蛋", 20, 20), row("鸡蛋", 12, 12)],
                           receipt_id="r1")
    assert len(items.purchases(name="鸡蛋")) == 2
    assert items.purchases(name="%") == []


def test_batch_commit_records_purchases_once():
    service = ProposalService(
        AgentStore(":memory:"), Memory(":memory:"), make_items(),
    )
    rows = [row("鸡蛋", 12.9, 12.9, "30枚")]
    receipt = {"receipt_id": "r1", "bought_at": "2026-12-02", "store": "盒马"}
    first = service.add_item_batch(rows, receipt=receipt)
    assert first["purchases"] == 1
    second = service.add_item_batch(rows, receipt=receipt)
    assert second["purchases"] == 0
    assert service.items.purchase_summary(name="鸡蛋")["count"] == 1


def test_purchase_tool_reports_latest_and_cheapest():
    items = make_items()
    items.record_purchases([row("鸡蛋", 12.9, 12.9, "30枚")],
                           receipt_id="r1", bought_at="2026-12-02", store="盒马")
    items.record_purchases([row("鸡蛋", 11.5, 11.5, "30枚")],
                           receipt_id="r2", bought_at="2026-11-20", store="永辉")
    tools = {tool["schema"]["function"]["name"]: tool["execute"]
             for tool in get_items_tools(items)}
    text = tools["purchase_search"]("鸡蛋", 180)
    assert "买过 2 次" in text
    assert "最便宜的一次：11.50" in text and "永辉" in text
    assert "平均单价" in text


def test_purchase_tool_says_when_nothing_recorded():
    tools = {tool["schema"]["function"]["name"]: tool["execute"]
             for tool in get_items_tools(make_items())}
    assert "没记过" in tools["purchase_search"]("鸡蛋")
