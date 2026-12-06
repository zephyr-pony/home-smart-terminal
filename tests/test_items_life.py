"""物品的两种钟（D103）：保质期估算、小票解析、落库、看板。

这里的分工是刻意的：模型只认「买的是什么」，日期全在这侧的代码里算。
所以测试重点不是「模型答得准不准」，而是**没有依据时不许出现日期**，
以及「牙刷不该被说成过期、青提不该按水果放 28 天」这类会真出事的地方。
"""
import io
import json
import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import server
from agent import lifespan, receipt
from agent.propose import ProposalService
from api import views as api_views
from domain.store import AgentStore
from items import Items

TODAY = date(2026, 12, 2)


# ---------- 品类与期限 ----------

@pytest.mark.parametrize("name,label", [
    ("牛奶", "乳品"),          # 别被「牛」当成肉
    ("生菜", "叶菜"),
    ("阳光玫瑰青提", "浆果"),
    ("冷鲜牛肋条", "冷鲜肉"),
    ("香蕉", "热带水果"),
    ("鸡蛋", "蛋"),
    ("苹果", "水果"),
])
def test_food_category_by_keyword(name, label):
    assert lifespan.plan(name, today=TODAY)["category"] == label


@pytest.mark.parametrize("name,label,kind", [
    ("牙膏", "牙膏", "supply"),
    ("软毛牙刷", "牙刷", "supply"),
    ("浴巾", "浴巾", "supply"),
    ("蓝月亮洗衣液", "洗衣液", "supply"),
    ("抽纸", "纸品", "supply"),
    ("垃圾袋", "垃圾袋", "supply"),
    ("净水器滤芯", "滤芯", "supply"),
])
def test_supply_category_by_keyword(name, label, kind):
    row = lifespan.plan(name, today=TODAY)
    assert row["category"] == label
    assert row["kind"] == kind


def test_plan_estimates_food_window_from_category():
    row = lifespan.plan("生菜", today=TODAY)
    assert row["keep_from"] == "2026-12-04"
    assert row["expiry_date"] == "2026-12-05"
    assert row["days_left"] == 3
    assert row["kind"] == "food"
    assert row["storage"].startswith("冷藏")
    assert row["action"].startswith("3 天内吃掉")


def test_specific_name_beats_broad_model_category():
    """模型把青提归成「水果」时按浆果算：28 天会放坏，5–7 天才是对的。"""
    row = lifespan.plan("阳光玫瑰青提", category="水果", today=TODAY)
    assert row["category"] == "浆果"
    assert row["expiry_date"] == "2026-12-09"

    # 模型给的是具体品类就听它的（名字里认不出时更是如此）
    row = lifespan.plan("某某净菜", category="叶菜", today=TODAY)
    assert row["category"] == "叶菜"


def test_plan_uses_printed_date_only_and_keeps_it():
    """包装上真印着日期就用它，不再套品类窗口。"""
    row = lifespan.plan("牛奶", expiry_date="2026-12-06", today=TODAY)
    assert row["expiry_date"] == "2026-12-06"
    assert row["keep_from"] is None
    assert "4 天内吃掉" in row["action"]


def test_plan_ignores_past_date_but_allows_it_when_users_typed_it():
    """小票上的旧日期当认错；用户手动填「昨天就过期了」要照收。"""
    row = lifespan.plan("牛奶", expiry_date="2026-11-30", today=TODAY)
    assert row["expiry_date"] == "2026-12-12"

    row = lifespan.plan("牛奶", expiry_date="2026-11-30", today=TODAY, allow_past=True)
    assert row["expiry_date"] == "2026-11-30"
    assert "已经过期 2 天" in row["action"]


def test_unknown_item_gets_no_invented_date():
    row = lifespan.plan("神秘酱料", tip="拌面", today=TODAY)
    assert row["expiry_date"] is None
    assert row["days_left"] is None
    assert row["action"] == "拌面"


def test_supply_uses_spec_to_estimate_usage():
    """牙膏按克算：100g 早晚各一次约 50 天。"""
    row = lifespan.plan("牙膏", spec="100g", today=TODAY)
    assert row["kind"] == "supply"
    assert row["days_left"] == 50
    assert "50 天后该买新的" in row["action"]

    # 规格对不上（没有数量）就用品类默认值
    row = lifespan.plan("牙膏", today=TODAY)
    assert row["days_left"] == 60


def test_supply_defaults_come_from_category():
    assert lifespan.plan("牙刷", today=TODAY)["days_left"] == 90
    assert lifespan.plan("毛巾", today=TODAY)["days_left"] == 90
    assert lifespan.plan("垃圾袋", spec="100只", today=TODAY)["days_left"] == 100
    assert lifespan.plan("洗衣液", spec="3kg", today=TODAY)["days_left"] == 99


def test_supply_action_says_swap_not_expire():
    row = lifespan.plan("牙刷", today=TODAY)
    assert "该换新的" in row["action"]
    assert "过期" not in row["action"]
    assert lifespan.plan("生菜", today=TODAY)["action"].startswith("3 天内吃掉")


def test_action_text_marks_today_and_overdue():
    assert lifespan.action_text("2026-12-02", "吃掉", today=TODAY) == "今天吃掉：吃掉"
    assert lifespan.action_text("2026-12-03", "", today=TODAY) == "明天吃掉"
    assert lifespan.action_text("2026-11-29", "", today=TODAY) == "已经过期 3 天"
    assert lifespan.action_text(
        "2026-11-29", "", "supply", "该换新的", TODAY,
    ) == "已经超了 3 天，该换新的"


def test_soon_threshold_is_kind_aware():
    assert lifespan.soon_days("food") == 1
    assert lifespan.soon_days("supply") == 7


def test_display_range_is_short_and_readable():
    assert lifespan.display_range("2026-12-04", "2026-12-05") == "12-04 至 12-05"
    assert lifespan.display_range("", "2026-12-05") == "12-05"
    assert lifespan.display_range("2026-12-30", "2027-01-02") == "2026-12-30 至 2027-01-02"
    assert lifespan.display_range("", "") == ""


def test_clean_name_drops_promo_and_weight():
    assert lifespan.clean_name("生菜（促销装）450g") == "生菜"
    assert lifespan.clean_name("临期特价 香蕉 500g") == "香蕉"


# ---------- 小票解析 ----------

def test_receipt_parses_fenced_json_and_cleans_names():
    text = ('```json\n{"items": [{"name": "生菜（促销装）450g", "spec": "450g", '
            '"category": "叶菜", "tip": "包五花肉或切丝炒饭"}]}\n```')
    parsed = receipt.parse_reply(text, today=TODAY)
    rows = parsed["items"]
    assert len(rows) == 1
    assert rows[0]["name"] == "生菜"
    assert rows[0]["spec"] == "450g"
    assert rows[0]["expiry_date"] == "2026-12-05"


def test_receipt_parses_store_date_and_prices():
    text = json.dumps({
        "store": "盒马鲜生",
        "date": "2026/12/02",
        "items": [{"name": "鸡蛋", "spec": "30枚", "quantity": "1",
                   "unit_price": "￥12.90", "amount": 12.9}],
    }, ensure_ascii=False)
    parsed = receipt.parse_reply(text, today=TODAY)
    assert parsed["store"] == "盒马鲜生"
    assert parsed["date"] == "2026-12-02"
    item = parsed["items"][0]
    assert item["unit_price"] == 12.9
    assert item["amount"] == 12.9


def test_receipt_does_not_invent_prices():
    text = json.dumps({"items": [{"name": "鸡蛋", "unit_price": "市场价",
                                  "amount": -1}]}, ensure_ascii=False)
    item = receipt.parse_reply(text, today=TODAY)["items"][0]
    assert item["unit_price"] is None
    assert item["amount"] is None


def test_receipt_parses_supplies_too():
    text = json.dumps({"items": [
        {"name": "牙膏", "spec": "100g", "tip": "早晚各一次"},
        {"name": "垃圾袋", "spec": "100只"},
    ]}, ensure_ascii=False)
    rows = receipt.parse_reply(text, today=TODAY)["items"]
    assert {row["name"] for row in rows} == {"牙膏", "垃圾袋"}
    assert all(row["kind"] == "supply" for row in rows)


def test_receipt_drops_noise_and_duplicates():
    text = json.dumps({"items": [
        {"name": "生菜", "category": "叶菜"},
        {"name": "生菜", "category": "叶菜"},
        {"name": "配送费"},
        {"name": "塑料袋"},
    ]}, ensure_ascii=False)
    rows = receipt.parse_reply(text, today=TODAY)["items"]
    assert [row["name"] for row in rows] == ["生菜"]


def test_receipt_refuses_garbage_reply():
    with pytest.raises(receipt.ReceiptError):
        receipt.parse_reply("这张图看不清", today=TODAY)
    with pytest.raises(receipt.ReceiptError):
        receipt.parse_reply('{"items": []}', today=TODAY)


def test_receipt_caps_item_count():
    payload = json.dumps({"items": [
        {"name": "菜%d" % i, "category": "叶菜"} for i in range(60)
    ]}, ensure_ascii=False)
    assert len(receipt.parse_reply(payload, today=TODAY)["items"]) == receipt.MAX_ITEMS


# ---------- 物品库 ----------

def test_new_database_gets_item_columns(tmp_path):
    db = Items(str(tmp_path / "items.db"))
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(items)")}
    assert {"spec", "category", "storage", "keep_from", "action", "source", "kind"} <= columns
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == len(
        __import__("items").MIGRATIONS
    )


def test_old_database_is_upgraded_in_place(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
        "expiry_date TEXT, status TEXT DEFAULT 'active', created_at TEXT, reminded_at TEXT)"
    )
    conn.execute(
        "INSERT INTO items (name, expiry_date, status) VALUES ('酸奶', '2026-12-08', 'active')"
    )
    conn.commit()
    conn.close()

    db = Items(path)          # 打开即迁移，老数据照旧

    rows = db.list_all()
    assert rows[0]["name"] == "酸奶"
    assert rows[0]["spec"] is None
    assert rows[0]["kind"] is None
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_list_stock_sorts_by_expiry_and_puts_unknown_last():
    db = Items(":memory:")
    db.add("苹果", "2026-12-20")
    db.add("生菜", "2026-12-04", spec="450g", keep_from="2026-12-03")
    db.add("说不清的东西", None)

    rows = db.list_stock()

    assert [row["name"] for row in rows] == ["生菜", "苹果", "说不清的东西"]
    assert rows[0]["spec"] == "450g"


def test_get_due_reports_kind():
    db = Items(":memory:")
    db.add("牙刷", "2026-12-09", kind="supply")
    rows = db.get_due(days=10)
    assert rows[0]["kind"] == "supply"


def test_update_item_resets_reminder_state():
    db = Items(":memory:")
    item = db.add("生菜", "2026-12-04")
    with db._lock:
        db.conn.execute(
            "UPDATE items SET status='reminded', reminded_at='2026-12-01T10:00:00' WHERE id=?",
            (item["id"],),
        )
        db.conn.commit()

    updated = db.update_item(item["id"], "2026-12-06", spec="500g", action="4 天内吃掉")

    assert updated["expiry_date"] == "2026-12-06"
    assert updated["status"] == "active"
    assert updated["spec"] == "500g"


# ---------- 提案 ----------

def test_add_item_batch_creates_then_updates_same_name():
    from datetime import timedelta

    items = Items(":memory:")
    store = AgentStore(":memory:")
    service = ProposalService(store=store, memory=None, items=items)

    # 日期不能写死：写死的日期一过就变成 expired，同名合并走不到，测试会假挂
    day1 = (date.today() + timedelta(days=5)).isoformat()
    day2 = (date.today() + timedelta(days=6)).isoformat()
    keep1 = (date.today() + timedelta(days=4)).isoformat()

    first = service.add_item_batch([{
        "name": "生菜", "expiry_date": day1, "spec": "450g",
        "category": "叶菜", "storage": "冷藏", "keep_from": keep1,
        "action": "3 天内吃掉", "kind": "food",
    }])
    assert len(first["added"]) == 1 and not first["updated"]

    second = service.add_item_batch([{"name": "生菜", "expiry_date": day2}])
    assert len(second["updated"]) == 1 and not second["added"]
    assert items.list_stock()[0]["expiry_date"] == day2

    audits = [row for row in store.list_proposals(20)
              if row.get("action_type") == "food_add"]
    assert len(audits) == 2           # 两次「记上」都有记录


# ---------- 接口 ----------

def _tiny_png():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_receipt_endpoint_returns_preview(monkeypatch):
    seen = {}

    class FakeAssistant:
        def parse_receipt(self, images):
            seen["images"] = images
            return [{"name": "生菜", "days_left": 3, "action": "3 天内吃掉"}]

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    response = client.post(
        "/api/items/receipt",
        files={"file": ("receipt.png", _tiny_png(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert seen["images"][0].startswith("data:image/jpeg;base64,")   # 压过再送


def test_receipt_endpoint_rejects_non_image(monkeypatch):
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", SimpleNamespace(parse_receipt=lambda images: []))
    client = TestClient(server.app)
    response = client.post(
        "/api/items/receipt",
        files={"file": ("x.png", b"not an image", "image/png")},
    )
    assert response.status_code == 415


def test_receipt_endpoint_maps_parse_failure_to_502(monkeypatch):
    class FakeAssistant:
        def parse_receipt(self, images):
            raise receipt.ReceiptError("这张小票里我没认出能记的东西")

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)
    response = client.post(
        "/api/items/receipt",
        files={"file": ("receipt.png", _tiny_png(), "image/png")},
    )
    assert response.status_code == 502
    assert "没认出" in response.json()["detail"]


def test_estimate_endpoint_fills_supply_duration(monkeypatch):
    monkeypatch.setattr(server, "API_TOKEN", "")
    client = TestClient(server.app)

    response = client.get("/api/items/estimate?name=牙膏&spec=100g")

    assert response.status_code == 200
    item = response.json()["item"]
    assert item["kind"] == "supply"
    assert item["days_left"] == 50


def test_item_commit_recomputes_dates_and_actions(monkeypatch):
    seen = {}

    class FakeAssistant:
        def add_items(self, rows, receipt=None):
            seen["rows"] = rows
            seen["receipt"] = receipt
            return {"added": rows, "updated": [], "failed": [],
                    "message": "记了 %d 项物品" % len(rows)}

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    today = date.today()
    response = client.post("/api/items/commit", json={"items": [
        # 用户改过名字/规格、没填日期 → 服务端按品类估
        {"name": "牙膏", "spec": "100g", "tip": "早晚各一次"},
        # 用户手填了日期（打折临期）→ 用这个日期，动作前缀跟着变
        {"name": "生菜", "spec": "450g", "expiry_date": today.isoformat(),
         "tip": "清炒"},
        # 明显认错的日期丢掉，退回估算
        {"name": "苹果", "expiry_date": "2099-01-01"},
        # 噪声行被清掉
        {"name": "   "},
    ]})

    assert response.status_code == 200
    rows = seen["rows"]
    assert [row["name"] for row in rows] == ["牙膏", "生菜", "苹果"]

    toothpaste = rows[0]
    assert toothpaste["kind"] == "supply"
    assert toothpaste["expiry_date"] == date.fromordinal(
        today.toordinal() + 50).isoformat()
    assert toothpaste["action"].startswith("50 天后该买新的")

    lettuce = rows[1]
    assert lettuce["expiry_date"] == today.isoformat()
    assert lettuce["action"].startswith("今天吃掉")

    assert rows[2]["expiry_date"] != "2099-01-01"
    assert rows[2]["action"].startswith("28 天内吃掉")


def test_item_commit_rejects_empty_payload(monkeypatch):
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", SimpleNamespace(
        add_items=lambda rows: {"added": rows},
    ))
    client = TestClient(server.app)
    response = client.post("/api/items/commit", json={"items": []})
    assert response.status_code == 400


def test_board_cache_is_dropped_after_a_write(monkeypatch):
    """写库后 30 秒缓存必须失效：否则「记上」之后看板还是旧的。"""
    items = Items(":memory:")

    class FakeAssistant:
        def __init__(self):
            self.items = items
            self.data_rev = 0
            self.tasks = SimpleNamespace(
                get_due=lambda days=0: [],
                list_all=lambda status=None: [],
            )
            self.clarifier = SimpleNamespace(
                store=SimpleNamespace(recent_events=lambda n=6: []),
            )

        def printer_status(self):
            return {}

    assistant_obj = FakeAssistant()
    space = SimpleNamespace(id="stock-rev-test", assistant=assistant_obj)
    monkeypatch.setattr(api_views, "_board_cache", {})
    monkeypatch.setattr(api_views, "weather_snapshot", lambda srv: {"ok": False})

    first = api_views.board_sync(server, space)
    assert not any(row["name"] == "苹果" for row in first["stock"])

    items.add("苹果", "2026-12-20")
    assistant_obj.data_rev += 1     # 写库之后 _invalidate_hot_contexts 会做这件事
    second = api_views.board_sync(server, space)

    assert any(row["name"] == "苹果" for row in second["stock"])


def test_board_includes_stock_table(monkeypatch):
    items = Items(":memory:")
    items.add("生菜", "2026-12-05", spec="450g", keep_from="2026-12-03",
              storage="冷藏", action="3 天内吃掉", kind="food")
    items.add("牙刷", "2026-12-09", kind="supply", action="7 天后该换新的")

    class FakeAssistant:
        def __init__(self):
            self.items = items
            self.tasks = SimpleNamespace(
                get_due=lambda days=0: [],
                list_all=lambda status=None: [],
            )
            self.clarifier = SimpleNamespace(
                store=SimpleNamespace(recent_events=lambda n=6: []),
            )

        def printer_status(self):
            return {}

    space = SimpleNamespace(id="stock-board-test", assistant=FakeAssistant())
    monkeypatch.setattr(api_views, "_board_cache", {})
    monkeypatch.setattr(api_views, "weather_snapshot", lambda srv: {"ok": False})

    board = api_views.board_sync(server, space, force=True)

    rows = {row["name"]: row for row in board["stock"]}
    assert rows["生菜"]["keep_text"] == "12-03 至 12-05"
    assert rows["生菜"]["kind"] == "food"
    assert rows["牙刷"]["kind"] == "supply"
    assert rows["牙刷"]["days_left"] is not None
