"""物品管理模块 - SQLite items 表（结构化：名称 + 到期日期）

与 memory（自然语言记忆）互补：物品到期信息存这里，精确匹配优先。
线程安全：check_same_thread=False + RLock（仿 memory.py）。

2026-12-02 起多记几列（规格 / 品类 / 储存方式 / 可放到起 / 处理动作），
给「食材表」用：小票解析出来的东西要能显示成一张有期限的表，而不是只剩
「名称 + 到期日」。老库靠 `domain/migrate.py` 补列，老数据不受影响。
"""
import sqlite3
import os
import threading
from datetime import datetime, date, timedelta

from config import ITEMS_DB_PATH
from domain.migrate import add_column, ensure_schema

# 食材表用到的列（顺序变了要同步 _row_to_dict）
_FIELDS = (
    "id", "name", "expiry_date", "status", "created_at",
    "spec", "category", "storage", "keep_from", "action", "source", "kind",
)
_COLS = ", ".join(_FIELDS)

# 可以随物品一起存的补充信息：都是展示用，不参与提醒判断
_EXTRA_FIELDS = ("spec", "category", "storage", "keep_from", "action", "source", "kind")
# 长度上限和接口那侧保持一致，别在这里悄悄截断用户的处理动作
_EXTRA_LIMITS = {"spec": 20, "category": 20, "storage": 80, "action": 120,
                 "source": 20, "kind": 10}


def _step_food_columns(conn):
    """第 1 步：补上物品表那几列（老库里已经有就跳过）。"""
    for column, declaration in (
        ("spec", "TEXT"),        # 规格，如 450g
        ("category", "TEXT"),    # 品类，如 叶菜
        ("storage", "TEXT"),     # 储存方式 / 用法
        ("keep_from", "TEXT"),   # 可放到（最早那天）
        ("action", "TEXT"),      # 处理动作
        ("source", "TEXT"),      # 来路：receipt / manual
    ):
        add_column(conn, "items", column, declaration)


def _step_item_kind(conn):
    """第 2 步：区分「会坏的」和「会用的」（food / supply）。

    空值按食品处理（老数据都是食材），别为了一个标签回填整张表。
    """
    add_column(conn, "items", "kind", "TEXT")


MIGRATIONS = [_step_food_columns, _step_item_kind]


class Items:
    def __init__(self, db_path=ITEMS_DB_PATH):
        """初始化物品库。"""
        if db_path:
            db_dir = os.path.dirname(db_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path or ":memory:", check_same_thread=False)
        self._create_schema()
        # 动结构走迁移（会先备份）：老库升级、新库从零建都走同一条路
        ensure_schema(self.conn, "items", MIGRATIONS, db_path)
        self.conn.commit()

    def _create_schema(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                expiry_date TEXT,          -- YYYY-MM-DD，可为空（不明）
                status TEXT DEFAULT 'active',  -- active / reminded / expired
                created_at TEXT,
                reminded_at TEXT
            )
        """)

    # ---------- 写操作 ----------

    @staticmethod
    def _validate_expiry(expiry_date):
        if expiry_date == "":
            expiry_date = None
        if expiry_date is not None:
            try:
                date.fromisoformat(str(expiry_date))
            except (TypeError, ValueError):
                raise ValueError("到期日必须是 YYYY-MM-DD 格式的有效日期")
            expiry_date = str(expiry_date)
        return expiry_date

    @classmethod
    def _validate(cls, name, expiry_date):
        name = str(name or "").strip()
        if not name:
            raise ValueError("物品名称不能为空")
        return name, cls._validate_expiry(expiry_date)

    @classmethod
    def _extra(cls, fields):
        """只留认识的补充字段；空串当没填，日期必须是合法 YYYY-MM-DD。"""
        data = {}
        for key in _EXTRA_FIELDS:
            value = fields.get(key)
            if key == "keep_from":
                value = cls._validate_expiry(value)
            else:
                limit = _EXTRA_LIMITS.get(key, 60)
                value = str(value or "").strip()[:limit] or None
            data[key] = value
        return data

    def add(self, name, expiry_date=None, **fields):
        """添加一个物品。expiry_date: 'YYYY-MM-DD' 或 None。"""
        name, expiry_date = self._validate(name, expiry_date)
        extra = self._extra(fields)
        ts = datetime.now().isoformat()
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO items (name, expiry_date, status, created_at, "
                "spec, category, storage, keep_from, action, source, kind) "
                "VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, expiry_date, ts, extra["spec"], extra["category"],
                 extra["storage"], extra["keep_from"], extra["action"],
                 extra["source"], extra["kind"]),
            )
            self.conn.commit()
            rid = cur.lastrowid
        result = {"id": rid, "name": name, "expiry_date": expiry_date,
                  "status": "active"}
        result.update(extra)
        return result

    def update_item(self, item_id, expiry_date=None, **fields):
        """整行改写：新日期 + 新的储存/处理动作，并把提醒状态退回 active。

        小票重新拍一次、或者买了同名的第二份时走这里：清单里不出现两行，
        新日期能重新提醒（否则旧的 reminded_at 会挡着）。
        """
        expiry_date = self._validate_expiry(expiry_date)
        extra = self._extra(fields)
        with self._lock:
            cur = self.conn.execute(
                "UPDATE items SET expiry_date=?, status='active', reminded_at=NULL, "
                "spec=?, category=?, storage=?, keep_from=?, action=?, source=?, kind=? "
                "WHERE id=?",
                (expiry_date, extra["spec"], extra["category"], extra["storage"],
                 extra["keep_from"], extra["action"], extra["source"],
                 extra["kind"], item_id),
            )
            self.conn.commit()
            if cur.rowcount <= 0:
                return None
            row = self.conn.execute(
                "SELECT %s FROM items WHERE id=?" % _COLS, (item_id,),
            ).fetchone()
        return self._row_to_dict(row)

    def find_active_by_name(self, name):
        """精确查同名且未结束的物品，用于同名合并（避免清单里出现两条牛奶）。"""
        name = str(name or "").strip()
        if not name:
            return None
        with self._lock:
            self._sync_expired_status_locked()
            row = self.conn.execute(
                "SELECT " + _COLS + " FROM items "
                "WHERE name=? AND status IN ('active', 'reminded') "
                "ORDER BY id DESC LIMIT 1",
                (name,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def update_expiry(self, item_id, expiry_date):
        """改到期日；清掉提醒计时并把状态退回 active，让新日期能再次提醒。"""
        expiry_date = self._validate_expiry(expiry_date)
        with self._lock:
            cur = self.conn.execute(
                "UPDATE items SET expiry_date=?, status='active', reminded_at=NULL "
                "WHERE id=?",
                (expiry_date, item_id),
            )
            self.conn.commit()
            if cur.rowcount <= 0:
                return None
            row = self.conn.execute(
                "SELECT " + _COLS + " FROM items WHERE id=?",
                (item_id,),
            ).fetchone()
        return self._row_to_dict(row)

    def find_exact(self, name):
        """按名字精确匹配（去首尾空格、不分大小写）。

        删除、改期这类动作只认这个：用户说「酸奶」，就不该动到「酸奶机」。
        """
        name = str(name or "").strip()
        if not name:
            return []
        with self._lock:
            self._sync_expired_status_locked()
            rows = self.conn.execute(
                "SELECT " + _COLS + " FROM items "
                "WHERE TRIM(name) = ? COLLATE NOCASE "
                "ORDER BY created_at DESC, id DESC",
                (name,),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def resolve_name(self, name):
        """把用户说的名字落到清单里的真实名字。

        - 精确同名 → 原样返回
        - 只命中一条相似项 → 返回它的全名（用户说「牛奶」，清单里是「蒙牛牛奶」）
        - 多条或没有 → None，调用方不要自己猜

        删除是不可逆的，所以「猜名字」这件事只允许在唯一候选时发生。
        """
        name = str(name or "").strip()
        if not name:
            return None
        if self.find_exact(name):
            return name
        hits = self.search(name)
        if len(hits) == 1:
            return hits[0]["name"]
        return None

    def delete_exact(self, name):
        """只删同名物品。

        旧实现是 LIKE 匹配后全删：用户说「删掉酸奶」，清单里的「酸奶机」会一起消失。
        精确匹配不到就什么都不删，相似项只用来提示，由用户补全名字。
        """
        rows = self.find_exact(name)
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        with self._lock:
            placeholders = ",".join("?" * len(ids))
            self.conn.execute(
                "DELETE FROM items WHERE id IN (%s)" % placeholders, ids,
            )
            self.conn.commit()
        return rows

    def delete(self, name):
        """按名称模糊匹配并删除全部命中物品。"""
        name = str(name or "").strip()
        if not name:
            return []
        with self._lock:
            hits = self.conn.execute(
                "SELECT id, name, expiry_date, status FROM items WHERE name LIKE ? ORDER BY id ASC",
                (f"%{name}%",),
            ).fetchall()
            if not hits:
                return []
            ids = [h[0] for h in hits]
            placeholders = ",".join("?" * len(ids))
            self.conn.execute(f"DELETE FROM items WHERE id IN ({placeholders})", ids)
            self.conn.commit()
        return [
            {"id": h[0], "name": h[1], "expiry_date": h[2], "status": h[3]} for h in hits
        ]

    # ---------- 读操作 ----------

    def _sync_expired_status_locked(self, today=None):
        """把已过期的物品标记为 expired。调用方必须已持有 self._lock。"""
        today = today or date.today()
        self.conn.execute(
            "UPDATE items SET status='expired' "
            "WHERE expiry_date IS NOT NULL AND expiry_date < ? AND status <> 'expired'",
            (today.isoformat(),),
        )
        self.conn.commit()

    @staticmethod
    def _row_to_dict(row):
        data = dict(zip(_FIELDS, row))
        for key in _FIELDS[len(row):]:
            data[key] = None
        return data

    def get(self, item_id):
        """按 id 取一件物品（提醒绑定时用），不存在返回 None。"""
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            return None
        with self._lock:
            self._sync_expired_status_locked()
            row = self.conn.execute(
                "SELECT " + _COLS + " FROM items "
                "WHERE id=?",
                (item_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_all(self, status=None):
        """列出物品。status: active/reminded/expired/None=全部。"""
        with self._lock:
            self._sync_expired_status_locked()
            if status:
                rows = self.conn.execute(
                    "SELECT " + _COLS + " FROM items "
                    "WHERE status=? ORDER BY created_at DESC, id DESC",
                    (status,),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT " + _COLS + " FROM items "
                    "ORDER BY created_at DESC, id DESC"
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def search(self, keyword):
        """按名称模糊查找物品。"""
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        with self._lock:
            self._sync_expired_status_locked()
            rows = self.conn.execute(
                "SELECT " + _COLS + " FROM items "
                "WHERE name LIKE ? ORDER BY created_at DESC, id DESC",
                (f"%{keyword}%",),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_stock(self, limit=60):
        """库存（食材 + 日用品）：按「该处理的日子」从近到远，没有日期的排最后。

        `active` / `reminded` / `expired` 都算，过期了更该看见；没有日期的
        （说不清什么时候坏/什么时候换）也列出来，只是排在后面。
        """
        with self._lock:
            self._sync_expired_status_locked()
            rows = self.conn.execute(
                "SELECT " + _COLS + " FROM items "
                "ORDER BY (expiry_date IS NULL), expiry_date ASC, id ASC "
                "LIMIT ?",
                (int(limit or 60),),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_due(self, days=3):
        """获取即将到期（含已过期）的物品。

        Args:
            days: 未来几天内算"即将到期"

        Returns:
            list[dict]: 每条含 days_left 字段（负数=已过期）和 kind（food/supply）
        """
        today = date.today()
        with self._lock:
            self._sync_expired_status_locked(today)
            rows = self.conn.execute(
                "SELECT id, name, expiry_date, status, kind FROM items "
                "WHERE expiry_date IS NOT NULL"
            ).fetchall()
        result = []
        for rid, name, exp, status, kind in rows:
            try:
                exp_date = date.fromisoformat(exp)
            except ValueError:
                continue
            days_left = (exp_date - today).days
            if days_left <= days:
                result.append({
                    "id": rid, "name": name, "expiry_date": exp,
                    "status": status, "kind": kind or "", "days_left": days_left,
                })
        result.sort(key=lambda x: (x["days_left"], x["expiry_date"], x["id"]))
        return result

    def claim_due_reminders(self, days=3, cooldown_hours=24, now=None):
        """领取“需要新提醒”的到期物品，并落库去重（供后台提醒循环调用）。

        返回本次应当提醒的物品（含 days_left），并把这些物品的 reminded_at 置为 now，
        使其在 cooldown_hours 内不再重复提醒（cooldown_hours<=0 表示只提醒一次）。
        过期状态同步、选择与标记在同一把锁内完成，避免并发窗口。

        Args:
            days: 未来几天内算“即将到期”（含已过期）
            cooldown_hours: 同一物品再次提醒的最小间隔小时数
            now: 注入当前时间（便于测试），默认 datetime.now()
        """
        now = now or datetime.now()
        today = now.date()
        if cooldown_hours and cooldown_hours > 0:
            cutoff = (now - timedelta(hours=cooldown_hours)).isoformat()
            where = "(reminded_at IS NULL OR reminded_at <= ?)"
            params = (cutoff,)
        else:
            where = "reminded_at IS NULL"
            params = ()

        with self._lock:
            self._sync_expired_status_locked(today)
            rows = self.conn.execute(
                "SELECT id, name, expiry_date, status, kind FROM items "
                f"WHERE expiry_date IS NOT NULL AND {where}",
                params,
            ).fetchall()
            claimed = []
            for rid, name, exp, status, kind in rows:
                try:
                    exp_date = date.fromisoformat(exp)
                except (TypeError, ValueError):
                    continue
                days_left = (exp_date - today).days
                if days_left <= days:
                    claimed.append({
                        "id": rid, "name": name, "expiry_date": exp,
                        "status": status, "kind": kind or "",
                        "days_left": days_left,
                    })
            if claimed:
                ids = [c["id"] for c in claimed]
                placeholders = ",".join("?" * len(ids))
                self.conn.execute(
                    "UPDATE items SET reminded_at=?, "
                    "status=CASE WHEN status='active' THEN 'reminded' ELSE status END "
                    f"WHERE id IN ({placeholders})",
                    [now.isoformat()] + ids,
                )
                self.conn.commit()

        claimed.sort(key=lambda x: (x["days_left"], x["expiry_date"], x["id"]))
        return claimed

    def delete_by_id(self, item_id):
        """按 id 删除物品，返回被删除的记录或 None。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT " + _COLS + " FROM items WHERE id=?",
                (item_id,),
            ).fetchone()
            if not row:
                return None
            self.conn.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.conn.commit()
        return {
            "id": row[0],
            "name": row[1],
            "expiry_date": row[2],
            "status": row[3],
            "created_at": row[4],
        }

    def count(self):
        """物品总数。"""
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def close(self):
        with self._lock:
            self.conn.close()