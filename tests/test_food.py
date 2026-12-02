"""食材表（D103）：品类估算、小票解析、落库、看板。

这里的分工是刻意的：模型只认「买的是什么」，日期全在这侧的代码里算。
所以测试重点不是「模型答得准不准」，而是**没有依据时不许出现日期**。
"""
import io
import json
import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import server
from agent import food, receipt
from agent.propose import ProposalService
from api import views as api_views
from domain.store import AgentStore
from items import Items

TODAY = date(2026, 12, 2)


# ---------- 品类与日期 ----------

@pytest.mark.parametrize("name,label", [
    ("牛奶", "乳品"),          # 别被「牛」当成肉
    ("生菜", "叶菜"),
    ("阳光玫瑰青提", "浆果"),
    ("冷鲜牛肋条", "冷鲜肉"),
    ("香蕉", "热带水果"),
    ("鸡蛋", "蛋"),
    ("苹果", "水果"),
])
def test_category_by_keyword(name, label):
    assert food.plan(name, today=TODAY)["category"] == label


def test_plan_estimates_window_from_category():
    row = food.plan("生菜", today=TODAY)
    assert row["keep_from"] == "2026-12-04"
    assert row["expiry_date"] == "2026-12-05"
    assert row["days_left"] == 3
    assert row["storage"].startswith("冷藏")
    assert row["action"].startswith("3 天内吃掉")


def test_specific_name_beats_broad_model_category():
    """模型把青提归成「水果」时按浆果算：28 天会放坏，5–7 天才是对的。"""
    row = food.plan("阳光玫瑰青提", category="水果", today=TODAY)
    assert row["category"] == "浆果"
    assert row["expiry_date"] == "2026-12-09"

    # 模型给的是具体品类就听它的（名字里认不出时更是如此）
    row = food.plan("某某净菜", category="叶菜", today=TODAY)
    assert row["category"] == "叶菜"


def test_plan_uses_printed_date_only_and_keeps_it():
    """包装上真印着日期就用它，不再套品类窗口。"""
    row = food.plan("牛奶", expiry_date="2026-12-06", today=TODAY)
    assert row["expiry_date"] == "2026-12-06"
    assert row["keep_from"] is None
    assert "4 天内吃掉" in row["action"]


def test_plan_ignores_past_date_and_falls_back_to_category():
    """小票上的生产日期/旧日期不能当到期日。"""
    row = food.plan("牛奶", expiry_date="2026-11-30", today=TODAY)
    assert row["expiry_date"] == "2026-12-12"      # 乳品 7–10 天
    assert row["keep_from"] == "2026-12-09"


def test_unknown_item_gets_no_invented_date():
    row = food.plan("神秘酱料", tip="拌面", today=TODAY)
    assert row["expiry_date"] is None
    assert row["days_left"] is None
    assert row["action"] == "拌面"


def test_action_text_marks_today_and_overdue():
    assert food.action_text("2026-12-02", "吃掉", TODAY) == "今天吃掉：吃掉"
    assert food.action_text("2026-12-03", "", TODAY) == "明天吃掉"
    assert food.action_text("2026-11-29", "", TODAY) == "已经过期 3 天"


def test_display_range_is_short_and_readable():
    assert food.display_range("2026-12-04", "2026-12-05") == "12-04 至 12-05"
    assert food.display_range("", "2026-12-05") == "12-05"
    assert food.display_range("2026-12-30", "2027-01-02") == "2026-12-30 至 2027-01-02"
    assert food.display_range("", "") == ""


# ---------- 小票解析 ----------

def test_receipt_parses_fenced_json_and_cleans_names():
    text = ('```json\n{"items": [{"name": "生菜（促销装）450g", "spec": "450g", '
            '"category": "叶菜", "tip": "包五花肉或切丝炒饭"}]}\n```')
    rows = receipt.parse_reply(text, today=TODAY)
    assert len(rows) == 1
    assert rows[0]["name"] == "生菜"        # 括号里的促销词和重量都去掉
    assert rows[0]["spec"] == "450g"
    assert rows[0]["expiry_date"] == "2026-12-05"


def test_receipt_drops_non_food_and_duplicates():
    text = json.dumps({"items": [
        {"name": "生菜", "category": "叶菜"},
        {"name": "生菜", "category": "叶菜"},
        {"name": "垃圾袋", "spec": "30 只"},
    ]}, ensure_ascii=False)
    rows = receipt.parse_reply(text, today=TODAY)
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
    assert len(receipt.parse_reply(payload, today=TODAY)) == receipt.MAX_ITEMS


# ---------- 物品库 ----------

def test_new_database_gets_food_columns(tmp_path):
    db = Items(str(tmp_path / "items.db"))
    columns = {row[1] for row in db.conn.execute("PRAGMA table_info(items)")}
    assert {"spec", "category", "storage", "keep_from", "action", "source"} <= columns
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
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_list_food_sorts_by_expiry_and_puts_unknown_last():
    db = Items(":memory:")
    db.add("苹果", "2026-12-20")
    db.add("生菜", "2026-12-04", spec="450g", keep_from="2026-12-03")
    db.add("说不清的东西", None)

    rows = db.list_food()

    assert [row["name"] for row in rows] == ["生菜", "苹果", "说不清的东西"]
    assert rows[0]["spec"] == "450g"


def test_update_food_resets_reminder_state():
    db = Items(":memory:")
    item = db.add("生菜", "2026-12-04")
    with db._lock:
        db.conn.execute(
            "UPDATE items SET status='reminded', reminded_at='2026-12-01T10:00:00' WHERE id=?",
            (item["id"],),
        )
        db.conn.commit()

    updated = db.update_food(item["id"], "2026-12-06", spec="500g", action="4 天内吃掉")

    assert updated["expiry_date"] == "2026-12-06"
    assert updated["status"] == "active"
    assert updated["spec"] == "500g"


# ---------- 提案 ----------

def test_add_food_batch_creates_then_updates_same_name():
    items = Items(":memory:")
    store = AgentStore(":memory:")
    service = ProposalService(store=store, memory=None, items=items)

    first = service.add_food_batch([{
        "name": "生菜", "expiry_date": "2026-12-05", "spec": "450g",
        "category": "叶菜", "storage": "冷藏", "keep_from": "2026-12-04",
        "action": "3 天内吃掉",
    }])
    assert len(first["added"]) == 1 and not first["updated"]

    second = service.add_food_batch([{"name": "生菜", "expiry_date": "2026-12-06"}])
    assert len(second["updated"]) == 1 and not second["added"]
    assert items.list_food()[0]["expiry_date"] == "2026-12-06"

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
        "/api/food/receipt",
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
        "/api/food/receipt",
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
        "/api/food/receipt",
        files={"file": ("receipt.png", _tiny_png(), "image/png")},
    )
    assert response.status_code == 502
    assert "没认出" in response.json()["detail"]


def test_food_commit_cleans_client_payload(monkeypatch):
    seen = {}

    class FakeAssistant:
        def add_food_items(self, rows):
            seen["rows"] = rows
            return {"added": rows, "updated": [], "failed": [],
                    "message": "记了 1 项食材"}

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    response = client.post("/api/food/commit", json={"items": [{
        "name": "生菜（促销装）450g",
        "expiry_date": "2099-01-01",      # 明显是认错了，丢掉
        "action": "x" * 200,              # 太长，截断
        "storage": "冷藏",
    }]})

    assert response.status_code == 200
    row = seen["rows"][0]
    assert row["name"] == "生菜"
    assert row["expiry_date"] == ""
    assert len(row["action"]) == 120
    assert row["storage"] == "冷藏"


def test_food_commit_rejects_empty_payload(monkeypatch):
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", SimpleNamespace(
        add_food_items=lambda rows: {"added": rows},
    ))
    client = TestClient(server.app)
    response = client.post("/api/food/commit", json={"items": []})
    assert response.status_code == 400


def test_board_includes_food_table(monkeypatch):
    items = Items(":memory:")
    items.add("生菜", "2026-12-05", spec="450g", keep_from="2026-12-03",
              storage="冷藏", action="3 天内吃掉")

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

    space = SimpleNamespace(id="food-board-test", assistant=FakeAssistant())
    monkeypatch.setattr(api_views, "_board_cache", {})
    monkeypatch.setattr(api_views, "weather_snapshot", lambda srv: {"ok": False})

    board = api_views.board_sync(server, space, force=True)

    row = board["food"][0]
    assert row["name"] == "生菜"
    assert row["keep_text"] == "12-03 至 12-05"
    assert row["days_left"] is not None
    assert row["action"] == "3 天内吃掉"
