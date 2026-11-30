"""声纹库：谁的声音像谁（D96 阶段④）。

只存「名字 + embedding」，**不存原始录音**——声纹是身份线索，留一段录音等于多留一份
可冒充的素材，而 embedding 反推不出原声。

判据是余弦相似度：最高分过阈值、且比第二名高出一截才认。宁可认不出，也别叫错人
（认错一次比不认伤得多）。声纹**不参与鉴权**，只决定称呼和用谁的画像（D88）。
"""
import array
import os
import sqlite3
import threading
from datetime import datetime

DEFAULT_THRESHOLD = 0.65
# 第一名和第二名太近就认不出：两个声音都像时，说话人自己也会觉得被叫错
DEFAULT_MARGIN = 0.05


class Speakers:
    """声纹库。embedding 是定长 float 向量，按名字唯一。"""

    def __init__(self, db_path, threshold=DEFAULT_THRESHOLD,
                 margin=DEFAULT_MARGIN):
        if db_path and db_path != ":memory:":
            folder = os.path.dirname(db_path)
            if folder:
                os.makedirs(folder, exist_ok=True)
        self.threshold = float(threshold)
        self.margin = float(margin)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path or ":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self._create()

    def _create(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS speakers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                embedding BLOB NOT NULL,
                dim INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(name)
            )
        """)
        self.conn.commit()

    # ---------- 写 ----------

    def enroll(self, name, embedding):
        """登记一个人（同名覆盖，等于重新录一遍）。返回那条记录。"""
        name = str(name or "").strip()
        if not name:
            raise ValueError("声纹名字不能为空")
        vector = _to_vector(embedding)
        if not vector:
            raise ValueError("embedding 为空")
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM speakers WHERE name = ?", (name,)
            ).fetchone()
            if row:
                self.conn.execute(
                    "UPDATE speakers SET embedding = ?, dim = ?, updated_at = ? "
                    "WHERE id = ?",
                    (_to_blob(vector), len(vector), now, row["id"]),
                )
            else:
                self.conn.execute(
                    "INSERT INTO speakers (name, embedding, dim, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (name, _to_blob(vector), len(vector), now, now),
                )
            self.conn.commit()
        return {"name": name, "dim": len(vector), "replaced": bool(row)}

    def remove(self, name):
        with self._lock:
            cursor = self.conn.execute(
                "DELETE FROM speakers WHERE name = ?", (str(name or "").strip(),)
            )
            self.conn.commit()
            return cursor.rowcount > 0

    # ---------- 读 ----------

    def all(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT name, dim, created_at, updated_at FROM speakers ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def count(self):
        with self._lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM speakers").fetchone()[0])

    def identify(self, embedding):
        """比一遍：返回 (命中的记录或 None, 最高分)。

        阈值和「领先第二名」都要过——认不出比叫错人好。
        """
        vector = _to_vector(embedding)
        if not vector:
            return None, 0.0
        with self._lock:
            rows = self.conn.execute(
                "SELECT name, embedding, dim FROM speakers"
            ).fetchall()
        scores = []
        for row in rows:
            if int(row["dim"]) != len(vector):
                continue
            scores.append((_cosine(vector, _from_blob(row["embedding"])),
                           row["name"]))
        if not scores:
            return None, 0.0
        scores.sort(reverse=True)
        best_score, best_name = scores[0]
        if best_score < self.threshold:
            return None, best_score
        if len(scores) > 1 and best_score - scores[1][0] < self.margin:
            return None, best_score
        return {"name": best_name, "score": round(best_score, 3)}, best_score


def _to_vector(embedding):
    try:
        return [float(value) for value in embedding]
    except (TypeError, ValueError):
        return []


def _to_blob(vector):
    return array.array("f", vector).tobytes()


def _from_blob(blob):
    data = array.array("f")
    data.frombytes(bytes(blob))
    return list(data)


def _cosine(left, right):
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = sum(a * a for a in left) ** 0.5
    norm_right = sum(b * b for b in right) ** 0.5
    if not norm_left or not norm_right:
        return 0.0
    return dot / (norm_left * norm_right)
