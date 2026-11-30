"""库结构迁移（`PRAGMA user_version`）：加列、建索引这类事只在这里做。

为什么现在补（2026-11-30）：`dialogue.turns` 加 `speaker` 时还是「临时 PRAGMA 判断」，
而项目自己的规矩是「下次改表之前先加版本号 + 备份 + 旧库升级测试」。趁改动还少把它
立起来，比第三次改表时再补便宜。

约定：

- 每个库一个迁移清单，**从 1 开始**；第 N 步把库从版本 N-1 带到 N。
- 每一步是「一组 SQL」或 `callable(conn)`；`CREATE ... IF NOT EXISTS` 和
  `add_column()` 在旧库上重放也安全（老库里可能已经有那一列，是版本号之前的临时迁移）。
- `user_version` 记「已经跑到第几步」；只往前跑，库比代码新（回滚过版本）就不动。
- **动结构之前先备份**：走 sqlite 的 `backup()`，不是复制文件（避免半写状态）；
  每个库只留最近 `MAX_BACKUPS` 份 `*.bak-时间戳`，别把盘塞满。
"""
import os
import sqlite3
from datetime import datetime

MAX_BACKUPS = 3


def ensure_schema(conn, name, migrations, db_path=None):
    """把连接上的库结构升到 `migrations` 的版本，返回当前版本。

    失败直接抛：迁移半途停下比带着半套结构继续跑更糟（下一次启动会从版本号重来）。
    """
    target = len(migrations)
    current = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    if current >= target:
        return current
    if db_path and db_path != ":memory:" and _has_tables(conn):
        _backup(conn, db_path)
    for version in range(current + 1, target + 1):
        step = migrations[version - 1]
        if callable(step):
            step(conn)
        else:
            for sql in step:
                conn.execute(sql)
        conn.execute("PRAGMA user_version=%d" % version)
    conn.commit()
    return target


def add_column(conn, table, column, declaration):
    """给老库补一列；已经有就跳过（版本号之前做过临时迁移的库也能重放）。"""
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)
    }
    if column not in columns:
        conn.execute(
            "ALTER TABLE %s ADD COLUMN %s %s" % (table, column, declaration)
        )


def _has_tables(conn):
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master "
        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()
    return bool(row and row[0])


def _backup(conn, db_path):
    """sqlite 原生备份：连接还在用，直接复制文件可能拿到半截。"""
    folder, base = os.path.split(db_path)
    folder = folder or "."
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(folder, "%s.bak-%s" % (base, stamp))
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    _prune(folder, base)
    return target


def _prune(folder, base):
    prefix = base + ".bak-"
    try:
        names = sorted(
            name for name in os.listdir(folder) if name.startswith(prefix)
        )
    except OSError:
        return
    for name in names[:-MAX_BACKUPS]:
        try:
            os.remove(os.path.join(folder, name))
        except OSError:
            pass
