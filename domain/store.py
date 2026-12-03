"""Agent 领域存储：实体与待澄清动作。

与 memory / items 分开，避免把通用领域状态塞进具体业务表。
线程安全：check_same_thread=False + RLock。
"""
import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlparse

from config import AGENT_DB_PATH, PENDING_ACTION_TTL_SECONDS
from domain.migrate import add_column, ensure_schema

_JUNK_RE = re.compile(r"[\s，。！？、,.!?~～…]+")

# 库结构版本（见 domain/migrate.py）。1 = 实体/待澄清/提案/设备事件；
# 2 = 待澄清动作的 action_type（两阶段提交的载荷类型）；3 = payload；
# 4 = 终端位置表（device_id → 房间）：多终端时提醒要知道「哪间屋」「哪台在卧室」；
# 5 = 事件流水（看板「最近」用的那条时间线，D101）；
# 6 = 车辆表（D107）：限行/算路要按车牌，网页上可以登记多辆。
AGENT_MIGRATIONS = [
    [
        """
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            aliases TEXT DEFAULT '[]',
            created_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS pending_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            original_text TEXT NOT NULL,
            missing_slot TEXT NOT NULL,
            question TEXT NOT NULL,
            candidates TEXT DEFAULT '[]',
            created_at TEXT,
            expires_at TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_pending_conversation "
        "ON pending_actions(conversation_id)",
        """
        CREATE TABLE IF NOT EXISTS proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL,
            result TEXT,
            idempotency_key TEXT,
            created_at TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_proposals_key "
        "ON proposals(idempotency_key, created_at)",
        """
        CREATE TABLE IF NOT EXISTS home_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            last_value TEXT,
            last_alert_at TEXT,
            UNIQUE(kind, entity_id)
        )
        """,
    ],
    lambda conn: add_column(conn, "pending_actions", "action_type", "TEXT"),
    lambda conn: add_column(conn, "pending_actions", "payload", "TEXT"),
    [
        """
        CREATE TABLE IF NOT EXISTS devices (
            device_id TEXT PRIMARY KEY,
            room TEXT DEFAULT '',
            name TEXT DEFAULT '',
            updated_at TEXT,
            last_seen TEXT
        )
        """,
    ],
    [
        """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            text TEXT NOT NULL,
            at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_events_at ON events(at)",
    ],
    [
        """
        CREATE TABLE IF NOT EXISTS vehicles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT DEFAULT '',
            plate TEXT NOT NULL UNIQUE,
            city TEXT DEFAULT '',
            plate_kind TEXT DEFAULT 'local',
            cartype INTEGER DEFAULT 0,
            is_default INTEGER DEFAULT 0,
            created_at TEXT
        )
        """,
    ],
    [
        """
        CREATE TABLE IF NOT EXISTS restriction_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_id TEXT NOT NULL,
            city TEXT NOT NULL,
            plate_kind TEXT NOT NULL,
            all_numbers INTEGER DEFAULT 0,
            windows TEXT NOT NULL,
            tails TEXT DEFAULT '{}',
            scope TEXT DEFAULT '',
            note TEXT DEFAULT '',
            source_url TEXT DEFAULT '',
            source_title TEXT DEFAULT '',
            quote TEXT DEFAULT '',
            effective_from TEXT DEFAULT '',
            origin TEXT DEFAULT 'llm',
            status TEXT DEFAULT 'proposed',
            fetched_at TEXT,
            confirmed_at TEXT,
            review_after TEXT,
            checked_at TEXT,
            created_at TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_rules_city_status "
        "ON restriction_rules(city, status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_rules_proposal "
        "ON restriction_rules(proposal_id, plate_kind)",
        """
        CREATE TABLE IF NOT EXISTS rule_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT NOT NULL,
            plate_kind TEXT DEFAULT '',
            question TEXT DEFAULT '',
            asked_at TEXT,
            status TEXT DEFAULT 'open',
            resolved_at TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_gaps_status ON rule_gaps(status, city)",
    ],
]


def normalize_text(text):
    """去掉空白和标点，用于实体/候选匹配。"""
    return _JUNK_RE.sub("", str(text or ""))


def normalize_plate(plate):
    """车牌归一：去掉空格、点、间隔号，统一大写（浙A·12345 → 浙A12345）。"""
    text = str(plate or "").upper()
    for char in (" ", "\t", "·", ".", "-", "_"):
        text = text.replace(char, "")
    return text


class AgentStore:
    def __init__(self, db_path=AGENT_DB_PATH):
        if db_path:
            db_dir = os.path.dirname(db_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._db_path = db_path or ":memory:"
        self.conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._create_schema()
        self.conn.commit()

    def _create_schema(self):
        ensure_schema(
            self.conn, "agent", AGENT_MIGRATIONS,
            self._db_path if self._db_path != ":memory:" else None,
        )

    # ---------- 实体 ----------

    def add_entity(self, type, canonical_name, aliases=None):
        """新增或更新实体，返回 id。"""
        canonical_name = str(canonical_name or "").strip()
        if not canonical_name:
            return None
        aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]

        with self._lock:
            row = self.conn.execute(
                "SELECT id, aliases FROM entities WHERE type=? AND canonical_name=?",
                (type, canonical_name),
            ).fetchone()
            if row:
                existing = set(json.loads(row[1] or "[]"))
                existing.update(aliases)
                self.conn.execute(
                    "UPDATE entities SET aliases=? WHERE id=?",
                    (json.dumps(sorted(existing), ensure_ascii=False), row[0]),
                )
                self.conn.commit()
                return row[0]

            cur = self.conn.execute(
                "INSERT INTO entities (type, canonical_name, aliases, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    type,
                    canonical_name,
                    json.dumps(aliases, ensure_ascii=False),
                    datetime.now().isoformat(),
                ),
            )
            self.conn.commit()
            return cur.lastrowid

    def list_entities(self, type=None):
        with self._lock:
            if type:
                rows = self.conn.execute(
                    "SELECT id, type, canonical_name, aliases FROM entities "
                    "WHERE type=? ORDER BY id",
                    (type,),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT id, type, canonical_name, aliases FROM entities "
                    "ORDER BY type, id"
                ).fetchall()
        return [
            {
                "id": row[0],
                "type": row[1],
                "canonical_name": row[2],
                "aliases": json.loads(row[3] or "[]"),
            }
            for row in rows
        ]

    def get_entity(self, type, name):
        """按规范名或别名精确查找实体。"""
        normalized = normalize_text(name)
        if not normalized:
            return None
        for entity in self.list_entities(type):
            for candidate in [entity["canonical_name"]] + entity["aliases"]:
                if normalize_text(candidate) == normalized:
                    return entity
        return None

    def update_entity(self, entity_id, canonical_name, aliases):
        with self._lock:
            self.conn.execute(
                "UPDATE entities SET canonical_name=?, aliases=? WHERE id=?",
                (
                    canonical_name,
                    json.dumps(sorted(set(aliases)), ensure_ascii=False),
                    entity_id,
                ),
            )
            self.conn.commit()

    def find_entity(self, type, text):
        """按规范名/别名在文本中找实体，取最长匹配。"""
        normalized = normalize_text(text)
        if not normalized:
            return None

        best = None
        best_length = 0
        for entity in self.list_entities(type):
            for name in [entity["canonical_name"]] + entity["aliases"]:
                candidate = normalize_text(name)
                if candidate and candidate in normalized and len(candidate) > best_length:
                    best = entity
                    best_length = len(candidate)
        return best

    def find_any_entity(self, text, types=None):
        """跨类型找实体（最长匹配）；事实检索靠它把「饮水机」认出是「净水器」。"""
        normalized = normalize_text(text)
        if not normalized:
            return None
        best = None
        best_length = 0
        for entity in self.list_entities():
            if types and entity.get("type") not in types:
                continue
            for name in [entity["canonical_name"]] + entity["aliases"]:
                candidate = normalize_text(name)
                if candidate and candidate in normalized and len(candidate) > best_length:
                    best = entity
                    best_length = len(candidate)
        return best

    # ---------- 待澄清动作 ----------

    def create_pending(self, conversation_id, original_text, missing_slot,
                       question, candidates=None, ttl_seconds=None,
                       action_type=None, action_payload=None):
        ttl = PENDING_ACTION_TTL_SECONDS if ttl_seconds is None else ttl_seconds
        now = datetime.now()
        expires_at = (now + timedelta(seconds=ttl)).isoformat()
        candidates_json = json.dumps(candidates or [], ensure_ascii=False)
        action_payload_json = json.dumps(
            action_payload or {}, ensure_ascii=False
        )

        with self._lock:
            # 一个会话同时只保留一个待澄清/待确认动作
            self.conn.execute(
                "DELETE FROM pending_actions WHERE conversation_id=?",
                (conversation_id,),
            )
            cur = self.conn.execute(
                "INSERT INTO pending_actions "
                "(conversation_id, original_text, missing_slot, question, "
                " candidates, created_at, expires_at, action_type, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation_id,
                    original_text,
                    missing_slot,
                    question,
                    candidates_json,
                    now.isoformat(),
                    expires_at,
                    action_type,
                    action_payload_json,
                ),
            )
            self.conn.commit()
            return cur.lastrowid

    def get_pending(self, conversation_id):
        with self._lock:
            row = self.conn.execute(
                "SELECT id, conversation_id, original_text, missing_slot, "
                "       question, candidates, created_at, expires_at, "
                "       action_type, payload "
                "FROM pending_actions WHERE conversation_id=? "
                "ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if not row:
                return None
            if row[7] and row[7] <= datetime.now().isoformat():
                self.conn.execute("DELETE FROM pending_actions WHERE id=?", (row[0],))
                self.conn.commit()
                return None

        return {
            "id": row[0],
            "conversation_id": row[1],
            "original_text": row[2],
            "missing_slot": row[3],
            "question": row[4],
            "candidates": json.loads(row[5] or "[]"),
            "created_at": row[6],
            "expires_at": row[7],
            "action_type": row[8],
            "payload": json.loads(row[9] or "{}"),
        }

    def clear_pending(self, pending_id):
        with self._lock:
            self.conn.execute(
                "DELETE FROM pending_actions WHERE id=?", (pending_id,)
            )
            self.conn.commit()

    # ---------- 写操作提案 / 审计 ----------

    def find_recent_proposal(self, idempotency_key, since_iso):
        with self._lock:
            row = self.conn.execute(
                "SELECT id, action_type, payload, status, result, created_at "
                "FROM proposals WHERE idempotency_key=? AND created_at>=? "
                "ORDER BY id DESC LIMIT 1",
                (idempotency_key, since_iso),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row[0],
            "action_type": row[1],
            "payload": json.loads(row[2] or "{}"),
            "status": row[3],
            "result": row[4],
            "created_at": row[5],
        }

    def get_proposal(self, proposal_id):
        """按 id 取一条提案（网页采纳/忽略画像提议时用）。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT id, action_type, payload, status, result, created_at "
                "FROM proposals WHERE id=?",
                (int(proposal_id),),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row[0],
            "action_type": row[1],
            "payload": json.loads(row[2] or "{}"),
            "status": row[3],
            "result": row[4],
            "created_at": row[5],
        }

    def record_proposal(self, action_type, payload, status, result,
                        idempotency_key=None):
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO proposals "
                "(action_type, payload, status, result, idempotency_key, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    action_type,
                    json.dumps(payload or {}, ensure_ascii=False),
                    status,
                    result,
                    idempotency_key,
                    datetime.now().isoformat(),
                ),
            )
            self.conn.commit()
            return cur.lastrowid

    def list_proposals(self, limit=20, status=None, action_type=None):
        """列提案（可按状态/动作筛）。网页「待确认的画像」用 status=proposed。"""
        sql = (
            "SELECT id, action_type, payload, status, result, created_at "
            "FROM proposals"
        )
        clauses = []
        params = []
        if status:
            clauses.append("status=?")
            params.append(str(status))
        if action_type:
            clauses.append("action_type=?")
            params.append(str(action_type))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [
            {
                "id": row[0],
                "action_type": row[1],
                "payload": json.loads(row[2] or "{}"),
                "status": row[3],
                "result": row[4],
                "created_at": row[5],
            }
            for row in rows
        ]

    def update_proposal(self, proposal_id, status, result=""):
        """改提案状态（采纳/忽略）。返回是否命中。"""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE proposals SET status=?, result=? WHERE id=?",
                (str(status), str(result or ""), int(proposal_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    # ---------- 设备提醒去重 ----------

    def get_home_alert(self, kind, entity_id):
        """取某条设备提醒的上次状态；没有返回 None。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT last_value, last_alert_at FROM home_alerts "
                "WHERE kind=? AND entity_id=?",
                (kind, entity_id),
            ).fetchone()
        if not row:
            return None
        return {"last_value": row[0], "last_alert_at": row[1]}

    def record_home_alert(self, kind, entity_id, value, alerted_at=None):
        """记下这次看到的值和提醒时间（upsert）。"""
        with self._lock:
            self.conn.execute(
                "INSERT INTO home_alerts (kind, entity_id, last_value, last_alert_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(kind, entity_id) DO UPDATE SET "
                "last_value=excluded.last_value, last_alert_at=excluded.last_alert_at",
                (kind, entity_id, str(value), alerted_at),
            )
            self.conn.commit()

    def touch_home_alert(self, kind, entity_id, value):
        """只更新「看到的值」，不动提醒时间（用于新事件首次记录）。"""
        with self._lock:
            self.conn.execute(
                "INSERT INTO home_alerts (kind, entity_id, last_value) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(kind, entity_id) DO UPDATE SET last_value=excluded.last_value",
                (kind, entity_id, str(value)),
            )
            self.conn.commit()

    # ---------- 终端位置（多终端，2026-12-01） ----------

    def set_device(self, device_id, room=None, name=None, now=None):
        """登记一台终端的位置/名字；只改传进来的字段。

        `device_id` 是固件报的 MAC（`Device-Id` 头），换板子就是新的一行。
        房间名是自由文本（「客厅」「主卧」），服务端只按它做提醒分流（D100）。
        """
        device_id = str(device_id or "").strip()
        if not device_id:
            raise ValueError("device_id 不能为空")
        ts = (now or datetime.now()).isoformat()
        with self._lock:
            self.conn.execute(
                "INSERT INTO devices (device_id, room, name, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(device_id) DO UPDATE SET "
                "room=COALESCE(?, room), name=COALESCE(?, name), updated_at=?",
                (device_id, room or "", name or "", ts,
                 None if room is None else str(room).strip(),
                 None if name is None else str(name).strip(),
                 ts),
            )
            self.conn.commit()
        return self.get_device(device_id)

    def get_device(self, device_id):
        with self._lock:
            row = self.conn.execute(
                "SELECT device_id, room, name, updated_at, last_seen FROM devices "
                "WHERE device_id=?",
                (str(device_id or "").strip(),),
            ).fetchone()
        return self._device_row(row)

    def list_devices(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT device_id, room, name, updated_at, last_seen FROM devices "
                "ORDER BY room, device_id"
            ).fetchall()
        return [self._device_row(row) for row in rows]

    def touch_device(self, device_id, now=None):
        """设备连上来时记一笔「见过」；没登记过的先建一行空房间。"""
        device_id = str(device_id or "").strip()
        if not device_id:
            return None
        ts = (now or datetime.now()).isoformat()
        with self._lock:
            self.conn.execute(
                "INSERT INTO devices (device_id, room, name, last_seen) "
                "VALUES (?, '', '', ?) "
                "ON CONFLICT(device_id) DO UPDATE SET last_seen=excluded.last_seen",
                (device_id, ts),
            )
            self.conn.commit()
        return self.get_device(device_id)

    @staticmethod
    def _device_row(row):
        if not row:
            return None
        return {
            "device_id": row[0],
            "room": row[1] or "",
            "name": row[2] or "",
            "updated_at": row[3],
            "last_seen": row[4],
        }

    # ---------- 车辆（D107）----------
    #
    # 车牌不写进 .env：家里可能有两三辆车，还要能改。存在空间库里，网页上增删。
    # plate_kind 决定限行规则：local=本地号牌 / regional=区域号牌 / foreign=外地号牌。

    def add_vehicle(self, plate, name="", city="", plate_kind="local",
                    cartype=0, is_default=False):
        plate = normalize_plate(plate)
        if not plate:
            raise ValueError("车牌号是空的")
        kind = str(plate_kind or "local").strip().lower()
        if kind not in ("local", "regional", "foreign"):
            kind = "local"
        try:
            cartype = int(cartype)
        except (TypeError, ValueError):
            cartype = 0
        if cartype not in (0, 1, 2):
            cartype = 0
        now = datetime.now().isoformat()
        with self._lock:
            if is_default:
                self.conn.execute("UPDATE vehicles SET is_default=0")
            self.conn.execute(
                "INSERT INTO vehicles (name, plate, city, plate_kind, cartype, "
                "is_default, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(plate) DO UPDATE SET name=excluded.name, "
                "city=excluded.city, plate_kind=excluded.plate_kind, "
                "cartype=excluded.cartype, is_default=excluded.is_default",
                (str(name or "").strip(), plate, str(city or "").strip(),
                 kind, cartype, 1 if is_default else 0, now),
            )
            # 第一辆车自动当默认车，省得用户还要多点一次
            count = self.conn.execute(
                "SELECT COUNT(*) FROM vehicles"
            ).fetchone()[0]
            if count == 1:
                self.conn.execute("UPDATE vehicles SET is_default=1")
            self.conn.commit()
            row = self.conn.execute(
                "SELECT id, name, plate, city, plate_kind, cartype, is_default, "
                "created_at FROM vehicles WHERE plate=?", (plate,),
            ).fetchone()
        return self._vehicle_row(row)

    def list_vehicles(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, name, plate, city, plate_kind, cartype, is_default, "
                "created_at FROM vehicles ORDER BY is_default DESC, id"
            ).fetchall()
        return [self._vehicle_row(row) for row in rows]

    def delete_vehicle(self, vehicle_id):
        with self._lock:
            row = self.conn.execute(
                "SELECT id, name, plate, city, plate_kind, cartype, is_default, "
                "created_at FROM vehicles WHERE id=?", (int(vehicle_id),),
            ).fetchone()
            if not row:
                return None
            self.conn.execute("DELETE FROM vehicles WHERE id=?", (int(vehicle_id),))
            # 删掉的是默认车就把最早那辆顶上，别让「默认车」悬空
            if row[6]:
                self.conn.execute(
                    "UPDATE vehicles SET is_default=1 WHERE id=("
                    "SELECT id FROM vehicles ORDER BY id LIMIT 1)"
                )
            self.conn.commit()
        return self._vehicle_row(row)

    def set_default_vehicle(self, vehicle_id):
        with self._lock:
            self.conn.execute("UPDATE vehicles SET is_default=0")
            self.conn.execute(
                "UPDATE vehicles SET is_default=1 WHERE id=?", (int(vehicle_id),)
            )
            self.conn.commit()
        return self.get_default_vehicle()

    def get_default_vehicle(self):
        with self._lock:
            row = self.conn.execute(
                "SELECT id, name, plate, city, plate_kind, cartype, is_default, "
                "created_at FROM vehicles ORDER BY is_default DESC, id LIMIT 1"
            ).fetchone()
        return self._vehicle_row(row)

    @staticmethod
    def _vehicle_row(row):
        if not row:
            return None
        return {
            "id": row[0], "name": row[1] or "", "plate": row[2] or "",
            "city": row[3] or "", "plate_kind": row[4] or "local",
            "cartype": row[5] or 0, "is_default": bool(row[6]),
            "created_at": row[7],
        }

    # ---------- 限行规则与缺口（D109）----------
    #
    # 规则不写死在代码里：模型查到官方公告后先提议（proposed），用户在网页上确认
    # 才生效（active）。确认新规则会把同城市同号牌类型的旧规则标成 replaced，
    # 留作追溯；review_after 到期后工具会提示「可能过期」。

    def add_rule_proposal(self, city, plate_kind, windows, tails,
                          all_numbers=False, scope="", note="",
                          source_url="", source_title="", quote="",
                          effective_from="", origin="llm", proposal_id=""):
        city = str(city or "").strip()[:20]
        plate_kind = str(plate_kind or "").strip().lower()
        if not city:
            raise ValueError("城市是空的")
        if plate_kind not in ("local", "regional", "foreign"):
            raise ValueError("号牌类型只能是 local/regional/foreign")
        proposal_id = str(proposal_id or uuid.uuid4().hex)[:40]
        now = datetime.now().isoformat()
        row = (
            proposal_id, city, plate_kind, 1 if all_numbers else 0,
            json.dumps(windows or [], ensure_ascii=False),
            json.dumps(tails or {}, ensure_ascii=False),
            str(scope or "").strip()[:120], str(note or "").strip()[:200],
            str(source_url or "").strip()[:500],
            str(source_title or "").strip()[:120],
            str(quote or "").strip()[:500],
            str(effective_from or "").strip()[:10],
            str(origin or "llm"), "proposed", now, now,
        )
        with self._lock:
            self.conn.execute(
                "INSERT INTO restriction_rules (proposal_id, city, plate_kind, "
                "all_numbers, windows, tails, scope, note, source_url, "
                "source_title, quote, effective_from, origin, status, "
                "fetched_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, ?, ?)", row,
            )
            self.conn.commit()
            found = self._rules_locked("proposal_id=?", (proposal_id,))
        return {"proposal_id": proposal_id, "rules": found}

    def list_rules(self, status="", city=""):
        clauses, params = [], []
        if status:
            clauses.append("status=?")
            params.append(status)
        if city:
            clauses.append("city=?")
            params.append(city)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            return self._rules_locked(where.lstrip(), tuple(params))

    def active_rule(self, city, plate_kind):
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM restriction_rules WHERE city=? AND plate_kind=? "
                "AND status='active' ORDER BY id DESC LIMIT 1",
                (str(city or "").strip(), str(plate_kind or "").strip()),
            ).fetchone()
        return _rule_row(row)

    def active_rules(self, city):
        if not city:
            return []
        with self._lock:
            return self._rules_locked(
                "WHERE city=? AND status='active'", (city,)
            )

    def active_rule(self, city, plate_kind):
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM restriction_rules WHERE city=? AND plate_kind=? "
                "AND status='active' ORDER BY id DESC LIMIT 1",
                (str(city or "").strip(), str(plate_kind or "").strip()),
            ).fetchone()
        return _rule_row(row)

    def active_rule(self, city, plate_kind):
        with self._lock:
            rows = self._rules_locked(
                "WHERE city=? AND plate_kind=? AND status='active'",
                (str(city or "").strip(),
                 str(plate_kind or "").strip().lower()),
            )
        return rows[-1] if rows else None

    def pending_rules(self, city=""):
        return self.list_rules(status="proposed", city=city)

    def confirm_rule(self, proposal_id):
        """确认一组提案（同一 proposal_id 的所有号牌类型）。"""
        proposal_id = str(proposal_id or "").strip()
        if not proposal_id:
            return None
        now = datetime.now()
        with self._lock:
            rows = self._rules_locked("proposal_id=?", (proposal_id,))
            if not rows:
                return None
            for row in rows:
                self.conn.execute(
                    "UPDATE restriction_rules SET status='superseded', checked_at=? "
                    "WHERE city=? AND plate_kind=? AND status='active'",
                    (now.isoformat(), row["city"], row["plate_kind"]),
                )
            self.conn.execute(
                "UPDATE restriction_rules SET status='active', confirmed_at=?, "
                "checked_at=? WHERE proposal_id=?",
                (now.isoformat(), now.isoformat(), proposal_id),
            )
            for city in {row["city"] for row in rows}:
                self.conn.execute(
                    "UPDATE rule_gaps SET status='resolved', resolved_at=? "
                    "WHERE city=? AND resolved_at IS NULL",
                    (now.isoformat(), city),
                )
            self.conn.commit()
            return self._rules_locked("proposal_id=?", (proposal_id,))

    def confirm_rule_row(self, rule_id):
        """按单条 id 确认（网页上一条一条点）；连它的 proposal 一起生效。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT proposal_id FROM restriction_rules WHERE id=?",
                (int(rule_id),),
            ).fetchone()
        return self.confirm_rule(row[0]) if row else None

    def reject_rule(self, proposal_id):
        with self._lock:
            cur = self.conn.execute(
                "UPDATE restriction_rules SET status='rejected' "
                "WHERE proposal_id=? AND status='proposed'",
                (str(proposal_id or "").strip(),),
            )
            self.conn.commit()
        return cur.rowcount > 0

    def reject_rule_row(self, rule_id):
        with self._lock:
            cur = self.conn.execute(
                "UPDATE restriction_rules SET status='rejected' "
                "WHERE id=? AND status='proposed'",
                (int(rule_id),),
            )
            self.conn.commit()
        return cur.rowcount > 0

    def record_rule_gap(self, city, plate_kind="", question=""):
        city = str(city or "").strip()[:20]
        if not city:
            return None
        now = datetime.now().isoformat()
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM rule_gaps WHERE city=? AND status='open' "
                "ORDER BY id DESC LIMIT 1", (city,),
            ).fetchone()
            if row:
                self.conn.execute(
                    "UPDATE rule_gaps SET asked_at=?, question=?, plate_kind=? "
                    "WHERE id=?",
                    (now, str(question or "")[:200], str(plate_kind or ""),
                     row[0]),
                )
            else:
                self.conn.execute(
                    "INSERT INTO rule_gaps (city, plate_kind, question, "
                    "asked_at, status) VALUES (?, ?, ?, ?, 'open')",
                    (city, str(plate_kind or ""), str(question or "")[:200], now),
                )
            self.conn.commit()
        return city

    def list_rule_gaps(self, status="open", limit=20):
        sql = "SELECT id, city, plate_kind, question, asked_at, status, resolved_at FROM rule_gaps"
        params = []
        if status == "open":
            sql += " WHERE resolved_at IS NULL"
        elif status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY asked_at DESC LIMIT ?"
        params.append(max(1, min(int(limit or 20), 100)))
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [{
            "id": row[0], "city": row[1], "plate_kind": row[2] or "",
            "question": row[3] or "", "asked_at": row[4],
            "status": row[5], "resolved_at": row[6],
        } for row in rows]

    def _rules_locked(self, where="", params=()):
        """调用方必须已持锁；内部用。where 不带 WHERE 时也能用。"""
        sql = ("SELECT id, proposal_id, city, plate_kind, all_numbers, windows, "
               "tails, scope, note, source_url, source_title, quote, "
               "effective_from, origin, status, fetched_at, confirmed_at, "
               "review_after, checked_at, created_at FROM restriction_rules")
        if where:
            if not where.upper().startswith("WHERE"):
                where = "WHERE " + where
            sql += " " + where
        sql += " ORDER BY id"
        rows = self.conn.execute(sql, params).fetchall()
        return [_rule_row(row) for row in rows]

    # ---------- 事件流水（D101）----------
    #
    # 看板「最近」显示的是「这个家最近发生了什么」：门锁/灯这类设备事件、提醒念过的
    # 那几句。只记结论（谁在什么时候干了什么），不存原始属性——那是设备状态的备份，
    # 不是这里要的东西。保留期见 EVENT_KEEP_DAYS（默认 7 天，夜里清）。

    def record_event(self, kind, text, at=None):
        """记一条事件；空文本直接忽略（宁可少一条，也不要有空行）。"""
        text = str(text or "").strip()
        if not text:
            return None
        stamp = (at or datetime.now()).isoformat(timespec="seconds")
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO events (kind, text, at) VALUES (?, ?, ?)",
                (str(kind or "event"), text, stamp),
            )
            self.conn.commit()
        return cur.lastrowid

    def recent_events(self, limit=6):
        """最近几条事件，新的在前。"""
        limit = max(1, min(int(limit or 6), 50))
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, kind, text, at FROM events ORDER BY at DESC, id DESC "
                "LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {"id": row[0], "kind": row[1], "text": row[2], "at": row[3]}
            for row in rows
        ]

    def purge_events(self, before_iso):
        """清掉早于这个时刻的事件，返回清掉的条数。"""
        with self._lock:
            cur = self.conn.execute("DELETE FROM events WHERE at < ?", (before_iso,))
            self.conn.commit()
        return cur.rowcount or 0

    def count_events(self):
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def close(self):
        with self._lock:
            self.conn.close()


_RULE_FIELDS = (
    "id", "proposal_id", "city", "plate_kind", "all_numbers", "windows",
    "tails", "scope", "note", "source_url", "source_title", "quote",
    "effective_from", "origin", "status", "fetched_at", "confirmed_at",
    "review_after", "checked_at", "created_at",
)


def _rule_row(row):
    if not row:
        return None
    data = dict(zip(_RULE_FIELDS, row))
    try:
        data["windows"] = json.loads(data.get("windows") or "[]")
    except (TypeError, ValueError):
        data["windows"] = []
    try:
        data["tails"] = json.loads(data.get("tails") or "{}")
    except (TypeError, ValueError):
        data["tails"] = {}
    data["all_numbers"] = bool(data.get("all_numbers"))
    return data


def _official_url(url):
    """政府域名才算官方来源；别把自媒体当公告。"""
    try:
        host = urlparse(str(url or "")).hostname or ""
    except ValueError:
        return False
    return host == "gov.cn" or host.endswith(".gov.cn")
