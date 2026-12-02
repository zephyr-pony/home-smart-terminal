"""文档知识库（D105）：说明书、保修单这类**静态资料**的存储与检索。

和记忆库的分工：
- `memories` 放「用户说过的话」，按时间、按人；文档放「产品/机构写的资料」，按份、按页。
- 两者都用 SQLite FTS5 + 逐字空格化，但文档要能回答「第几页说的」，
  所以分块时记页码，检索结果带出处。

约定：
- 一份文档一行（`docs`），正文切块进 `chunks`，FTS 只索引切块；
- 原件不动，存在 `DOCS_DIR`（按 sha256 命名，重复上传直接返回已有那份）；
- 只存文字，**不存 OCR 中间图**——图片 OCR 完就丢；
- 同一个模型的新版手册**替换**旧的（`active=0`），检索默认只看有效的，
  否则新旧参数会一起被捞出来，答案自相矛盾。
"""
import os
import sqlite3
import threading
from datetime import datetime

from domain.textseg import segment

# 一块多大：思路上跟「一屏能读完」对齐。太小会把一句话切两半，
# 太大又会把无关内容一起塞给模型，400 字是这两件事的折中。
CHUNK_CHARS = 400
CHUNK_OVERLAP = 60


class DocStore:
    def __init__(self, db_path=":memory:"):
        if db_path and db_path != ":memory:":
            folder = os.path.dirname(db_path)
            if folder:
                os.makedirs(folder, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path or ":memory:", check_same_thread=False)
        self._create_schema()
        self.conn.commit()

    def _create_schema(self):
        with self._lock:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS docs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    source TEXT,              -- 来源：上传 / 官网 URL / 设备拍照
                    path TEXT,                -- 原件路径（DOCS_DIR 下）
                    kind TEXT,                -- pdf / html / docx / txt / image
                    model TEXT,               -- 用户说的型号，用来核对和去重
                    sha256 TEXT UNIQUE,
                    pages INTEGER DEFAULT 0,
                    chars INTEGER DEFAULT 0,
                    active INTEGER DEFAULT 1,
                    added_at TEXT,
                    updated_at TEXT
                )
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    page INTEGER DEFAULT 0,
                    ord INTEGER DEFAULT 0,
                    text TEXT NOT NULL
                )
            """)
            self.conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
                USING fts5(searchable, tokenize='unicode61')
            """)
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id)"
            )
            # 同型号只留一份有效的（旧的标 active=0，不删，留着追溯）
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_docs_model ON docs(model, active)"
            )

    # ---------- 写 ----------

    def add(self, title, pages, sha256, kind="", source="", path="", model=""):
        """存一份文档：pages 是 [{"page": 1, "text": "..."}]。

        返回 {"doc": 行, "chunks": n, "replaced": [旧文档 id]}。
        """
        title = str(title or "").strip() or "未命名文档"
        pages = [
            {"page": int(page.get("page") or 0), "text": str(page.get("text") or "")}
            for page in (pages or [])
            if str(page.get("text") or "").strip()
        ]
        if not pages:
            raise ValueError("这份文档里没有可检索的文字")
        now = datetime.now().isoformat()
        replaced = []
        with self._lock:
            # 同型号旧版退场（不同来源也算一次升级）
            if model:
                rows = self.conn.execute(
                    "SELECT id FROM docs WHERE model=? AND active=1 AND sha256<>?",
                    (model, sha256 or ""),
                ).fetchall()
                for row in rows:
                    replaced.append(row[0])
                if replaced:
                    placeholders = ",".join("?" * len(replaced))
                    self.conn.execute(
                        "UPDATE docs SET active=0, updated_at=? WHERE id IN (%s)"
                        % placeholders,
                        [now] + replaced,
                    )

            cur = self.conn.execute(
                "INSERT INTO docs (title, source, path, kind, model, sha256, "
                "pages, chars, active, added_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (title, source, path, kind, model, sha256, len(pages),
                 sum(len(page["text"]) for page in pages), now, now),
            )
            doc_id = cur.lastrowid
            chunks = 0
            for page in pages:
                for ord_, text in enumerate(_split(page["text"])):
                    chunk = self.conn.execute(
                        "INSERT INTO chunks (doc_id, page, ord, text) VALUES (?, ?, ?, ?)",
                        (doc_id, page["page"], ord_, text),
                    )
                    self.conn.execute(
                        "INSERT INTO chunks_fts (rowid, searchable) VALUES (?, ?)",
                        (chunk.lastrowid, segment(text)),
                    )
                    chunks += 1
            self.conn.commit()
            doc = self._get_locked(doc_id)
        return {"doc": doc, "chunks": chunks, "replaced": replaced}

    def deactivate(self, doc_id):
        with self._lock:
            cur = self.conn.execute(
                "UPDATE docs SET active=0, updated_at=? WHERE id=? AND active=1",
                (datetime.now().isoformat(), int(doc_id)),
            )
            self.conn.commit()
        return cur.rowcount > 0

    def delete(self, doc_id):
        """真删：整份文档和它的切块。用户说「删掉那本说明书」时用。"""
        doc_id = int(doc_id)
        with self._lock:
            row = self._get_locked(doc_id)
            if row is None:
                return None
            chunk_ids = [
                r[0] for r in self.conn.execute(
                    "SELECT id FROM chunks WHERE doc_id=?", (doc_id,)
                )
            ]
            if chunk_ids:
                placeholders = ",".join("?" * len(chunk_ids))
                self.conn.execute(
                    "DELETE FROM chunks_fts WHERE rowid IN (%s)" % placeholders,
                    chunk_ids,
                )
            self.conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            self.conn.execute("DELETE FROM docs WHERE id=?", (doc_id,))
            self.conn.commit()
        return row

    # ---------- 读 ----------

    def _get_locked(self, doc_id):
        row = self.conn.execute(
            "SELECT id, title, source, path, kind, model, sha256, pages, chars, "
            "active, added_at, updated_at FROM docs WHERE id=?",
            (int(doc_id),),
        ).fetchone()
        return _doc_row(row) if row else None

    def get(self, doc_id):
        with self._lock:
            return self._get_locked(doc_id)

    def find_by_hash(self, sha256):
        if not sha256:
            return None
        with self._lock:
            row = self.conn.execute(
                "SELECT id, title, source, path, kind, model, sha256, pages, chars, "
                "active, added_at, updated_at FROM docs WHERE sha256=?",
                (sha256,),
            ).fetchone()
        return _doc_row(row) if row else None

    def list_docs(self, active_only=True):
        with self._lock:
            sql = ("SELECT id, title, source, path, kind, model, sha256, pages, "
                   "chars, active, added_at, updated_at FROM docs")
            if active_only:
                sql += " WHERE active=1"
            sql += " ORDER BY added_at DESC, id DESC"
            rows = self.conn.execute(sql).fetchall()
        return [_doc_row(row) for row in rows]

    def count(self):
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM docs WHERE active=1"
            ).fetchone()[0]

    def search(self, query, limit=6, doc_id=None):
        """返回 [{doc_id, title, page, text, source, model}]；命中不了就空。

        关键词之间先 AND（用户问「E4 什么意思」时，两个词都得在），
        一条都没有再用 OR 放宽——宁可按相关性排在后，也别一条不给。
        """
        keywords = [k for k in str(query or "").replace('"', " ").split() if k.strip()]
        if not keywords:
            return []
        and_expr = " AND ".join('"%s"' % segment(k) for k in keywords)
        or_expr = " OR ".join('"%s"' % segment(k) for k in keywords)
        where = "AND c.doc_id=?" if doc_id else ""
        params = [int(doc_id)] if doc_id else []
        with self._lock:
            for expr in (and_expr, or_expr):
                rows = self.conn.execute(
                    "SELECT c.doc_id, d.title, c.page, c.text, d.source, d.model "
                    "FROM chunks_fts f "
                    "JOIN chunks c ON c.id = f.rowid "
                    "JOIN docs d ON d.id = c.doc_id "
                    "WHERE chunks_fts MATCH ? AND d.active=1 %s "
                    "ORDER BY rank LIMIT ?" % where,
                    [expr] + params + [int(limit)],
                ).fetchall()
                if rows:
                    return [{
                        "doc_id": row[0], "title": row[1], "page": row[2],
                        "text": row[3], "source": row[4], "model": row[5],
                    } for row in rows]
        return []

    def close(self):
        with self._lock:
            self.conn.close()


def _doc_row(row):
    return {
        "id": row[0], "title": row[1], "source": row[2], "path": row[3],
        "kind": row[4], "model": row[5], "sha256": row[6], "pages": row[7],
        "chars": row[8], "active": row[9], "added_at": row[10],
        "updated_at": row[11],
    }


def _split(text):
    """按句号/换行切块，块间留一点重叠，避免答案恰好被切断。"""
    text = str(text or "").strip()
    if not text:
        return []
    if len(text) <= CHUNK_CHARS:
        return [text]
    pieces = []
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            # 尽量在句末断开：往前找最近的句号/换行/分号
            window = text[start:end]
            cut = max(window.rfind("。"), window.rfind("\n"), window.rfind("；"))
            if cut > CHUNK_CHARS // 2:
                end = start + cut + 1
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [piece for piece in pieces if piece]
