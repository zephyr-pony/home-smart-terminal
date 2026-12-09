import io
import os
import sqlite3
import zipfile
from types import SimpleNamespace

from fastapi.testclient import TestClient

import config
import server
from api import views as api_views
from domain.dialogue import DialogueStore
from domain.facts import Facts
from domain.speakers import Speakers
from domain.tasks import Tasks
from items import Items
from memory import Memory


class _LedgerAssistant:
    """只要计数齐全就够：账本读的是各库的 count()，不碰编排。"""

    def __init__(self):
        self.memory = Memory(":memory:")
        self.items = Items(":memory:")
        self.tasks = Tasks(":memory:")
        self.facts = Facts(":memory:")
        self.dialogue = DialogueStore(":memory:", enabled=True)
        self.docs = None
        self.clarifier = SimpleNamespace(store=None)
        self.sessions = {}


def _prepare(monkeypatch, token="secret"):
    monkeypatch.setattr(server, "API_TOKEN", token)
    monkeypatch.setattr(server, "assistant", _LedgerAssistant())
    monkeypatch.setattr(server, "speakers", Speakers(":memory:"))
    return {"Authorization": "Bearer " + token}


def test_status_reports_the_version(monkeypatch):
    """/api/status 带版本号：网页和运维脚本都得能问出「跑的是哪一版」。"""
    headers = _prepare(monkeypatch)
    client = TestClient(server.app)
    data = client.get("/api/status", headers=headers).json()
    assert data["version"] == config.APP_VERSION
    assert data["version"] != ""


def test_version_file_is_readable():
    """版本号只有一处：仓库根的 VERSION，读不到才回 dev。"""
    assert os.path.exists("VERSION")
    with open("VERSION", encoding="utf-8") as handle:
        assert config.APP_VERSION == handle.read().strip()


def test_ledger_says_what_is_local_and_what_leaves(monkeypatch):
    """数据账本：本地存了什么 + 向外发了几次 + 哪几样从来不出门。"""
    headers = _prepare(monkeypatch)
    client = TestClient(server.app)

    data = client.get("/api/ledger", headers=headers).json()
    assert data["ok"] is True
    assert data["version"] == config.APP_VERSION
    keys = {row["key"] for row in data["stored"]}
    assert {"memories", "items", "tasks", "facts"} <= keys
    # 计数要么是整数，要么是「读不出来」（不能编一个 0 出来）
    assert all(row["count"] is None or isinstance(row["count"], int)
               for row in data["stored"])
    never = {row["what"] for row in data["never_leaves"]}
    assert "原始录音" in never and "声纹 embedding" in never
    assert isinstance(data["outbound"]["hosts"], list)
    assert data["outbound"]["days"] >= 1


def test_export_zips_a_consistent_snapshot(monkeypatch, tmp_path):
    """导出：走 sqlite backup 出快照，而不是直接拷正在写的文件。"""
    headers = _prepare(monkeypatch)
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE memories_raw (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("INSERT INTO memories_raw (text) VALUES ('鸡蛋在三层')")
    conn.commit()
    conn.close()

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "washer").write_text("说明书原件", encoding="utf-8")

    monkeypatch.setattr(api_views, "space_paths",
                        lambda _sid: {"memory": str(db), "docs_dir": str(docs)})
    client = TestClient(server.app)

    resp = client.get("/api/export", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"

    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    names = archive.namelist()
    assert "db/memory.db" in names
    assert "docs/washer" in names
    assert "README.txt" in names

    snap = tmp_path / "snap.db"
    snap.write_bytes(archive.read("db/memory.db"))
    rows = sqlite3.connect(str(snap)).execute(
        "SELECT text FROM memories_raw").fetchall()
    assert rows == [("鸡蛋在三层",)]


def test_ledger_and_export_need_the_token(monkeypatch):
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    client = TestClient(server.app)
    assert client.get("/api/export").status_code == 401
    assert client.get("/api/ledger").status_code == 401
