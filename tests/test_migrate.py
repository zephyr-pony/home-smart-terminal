"""库结构迁移（domain/migrate.py）：版本号、备份、旧库升级。"""
import glob
import os
import sqlite3

from domain.dialogue import DIALOGUE_MIGRATIONS, DialogueStore
from domain.facts import FACTS_MIGRATIONS, Facts
from domain.migrate import add_column, ensure_schema
from domain.store import AGENT_MIGRATIONS, AgentStore
from domain.tasks import TASKS_MIGRATIONS, Tasks


def _version(conn):
    return int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)


def test_steps_run_in_order_and_record_the_version():
    conn = sqlite3.connect(":memory:")
    steps = [
        ["CREATE TABLE IF NOT EXISTS demo (id INTEGER PRIMARY KEY)"],
        lambda c: add_column(c, "demo", "note", "TEXT"),
    ]

    assert ensure_schema(conn, "demo", steps) == 2
    assert _version(conn) == 2
    columns = {row[1] for row in conn.execute("PRAGMA table_info(demo)")}
    assert "note" in columns


def test_second_call_is_a_no_op():
    conn = sqlite3.connect(":memory:")
    calls = []
    steps = [lambda c: calls.append("ran")]

    ensure_schema(conn, "demo", steps)
    ensure_schema(conn, "demo", steps)

    assert calls == ["ran"]


def test_add_column_skips_a_column_that_already_exists():
    """版本号之前做过临时迁移的老库，重放不能炸。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, note TEXT)")

    add_column(conn, "demo", "note", "TEXT")
    add_column(conn, "demo", "extra", "INTEGER")

    columns = [row[1] for row in conn.execute("PRAGMA table_info(demo)")]
    assert columns.count("note") == 1
    assert "extra" in columns


def test_old_database_is_backed_up_before_migrating(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO demo (id) VALUES (1)")
    conn.commit()

    ensure_schema(conn, "demo", [
        ["CREATE TABLE IF NOT EXISTS demo (id INTEGER PRIMARY KEY)"],
        lambda c: add_column(c, "demo", "note", "TEXT"),
    ], db_path=path)
    conn.close()

    backups = glob.glob(path + ".bak-*")
    assert len(backups) == 1
    backup = sqlite3.connect(backups[0])
    try:
        # 备份是迁移前的样子：有数据、没有新列
        assert backup.execute("SELECT id FROM demo").fetchall() == [(1,)]
        assert "note" not in [
            row[1] for row in backup.execute("PRAGMA table_info(demo)")
        ]
    finally:
        backup.close()


def test_reopening_does_not_make_another_backup(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id TEXT DEFAULT '', role TEXT NOT NULL,
            text TEXT NOT NULL, at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()

    for _ in range(3):
        DialogueStore(path, enabled=True).close()

    assert len(glob.glob(path + ".bak-*")) == 1


def test_a_database_from_a_newer_version_is_left_alone(tmp_path):
    path = str(tmp_path / "future.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY)")
    conn.execute("PRAGMA user_version=9")
    conn.commit()

    assert ensure_schema(conn, "demo", [["CREATE TABLE other (id INTEGER)"]],
                         db_path=path) == 9
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert "other" not in tables


def test_old_backups_are_pruned(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY)")
    conn.commit()
    for index in range(5):
        open("%s.bak-2026010%d-000000" % (path, index), "w").close()

    ensure_schema(conn, "demo", [
        ["CREATE TABLE IF NOT EXISTS demo (id INTEGER PRIMARY KEY)"],
        lambda c: add_column(c, "demo", "note", "TEXT"),
    ], db_path=path)
    conn.close()

    assert len(glob.glob(path + ".bak-*")) <= 3


def test_new_database_gets_no_pointless_backup(tmp_path):
    path = str(tmp_path / "fresh.db")

    DialogueStore(path, enabled=True).close()

    assert glob.glob(path + ".bak-*") == []
    conn = sqlite3.connect(path)
    assert _version(conn) == len(DIALOGUE_MIGRATIONS)
    conn.close()


def test_legacy_tasks_table_gains_recur_mode_and_keeps_rows(tmp_path):
    path = str(tmp_path / "tasks.db")
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL, title TEXT NOT NULL, due_at TEXT,
            status TEXT DEFAULT 'pending', entity_id INTEGER,
            payload TEXT DEFAULT '{}', created_at TEXT,
            reminded_at TEXT, completed_at TEXT
        )
    """)
    conn.execute(
        "INSERT INTO tasks (type, title, due_at, status) VALUES (?, ?, ?, ?)",
        ("custom", "交电费", "2026-12-01T15:00", "pending"),
    )
    conn.commit()
    conn.close()

    store = Tasks(path)
    rows = store.list_all()
    store.close()

    assert rows[0]["title"] == "交电费"
    assert rows[0]["recur"] == ""
    assert rows[0]["mode"] == "timely"
    conn = sqlite3.connect(path)
    assert _version(conn) == len(TASKS_MIGRATIONS)
    conn.close()


def test_legacy_facts_table_gains_entity_id(tmp_path):
    path = str(tmp_path / "facts.db")
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL, predicate TEXT NOT NULL, value TEXT NOT NULL,
            source TEXT, valid_from TEXT, valid_to TEXT, created_at TEXT
        )
    """)
    conn.execute(
        "INSERT INTO facts (subject, predicate, value) VALUES ('家', '所在城市', '杭州')"
    )
    conn.commit()
    conn.close()

    store = Facts(path)
    assert store.search(subject="家", predicate="所在城市")[0]["value"] == "杭州"
    store.close()
    conn = sqlite3.connect(path)
    assert _version(conn) == len(FACTS_MIGRATIONS)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(facts)")]
    assert "entity_id" in columns
    # 第 4 步：画像的时间/类别（2026-12-01）
    assert "last_seen" in columns and "profile_kind" in columns
    conn.close()


def test_legacy_agent_pending_actions_gain_columns(tmp_path):
    path = str(tmp_path / "agent.db")
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE pending_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL, original_text TEXT NOT NULL,
            missing_slot TEXT NOT NULL, question TEXT NOT NULL,
            candidates TEXT DEFAULT '[]', created_at TEXT, expires_at TEXT
        )
    """)
    conn.commit()
    conn.close()

    store = AgentStore(path)
    store.close()
    conn = sqlite3.connect(path)
    assert _version(conn) == len(AGENT_MIGRATIONS)
    columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(pending_actions)"
    )]
    assert "action_type" in columns and "payload" in columns
    conn.close()
