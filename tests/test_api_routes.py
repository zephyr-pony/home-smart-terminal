"""路由拆分的守卫（api/）。

拆出来的路由只允许通过 `build(srv)` 拿 server 模块对象。这条不是风格偏好：
`python server.py` 启动时模块名是 `__main__`，`import server` 会把模块再加载一份，
路由读到的就是另一份空的 assistant / push_store —— 端口能起，但所有接口都空着。
"""
import inspect

from fastapi import APIRouter
from fastapi.testclient import TestClient

import server
from api import data as api_data, settings as api_settings, views as api_views

GROUPS = (api_views, api_data, api_settings)


def test_router_modules_never_import_server():
    for module in GROUPS:
        source = inspect.getsource(module)
        assert "import server" not in source, module.__name__
        assert "from server import" not in source, module.__name__


def test_build_returns_router_with_routes():
    for module in GROUPS:
        router = module.build(server)
        assert isinstance(router, APIRouter)
        assert router.routes, module.__name__


def test_routes_are_registered_on_app():
    paths = {getattr(route, "path", "") for route in server.app.routes}
    for path in ("/api/status", "/api/board", "/api/devices", "/api/memories",
                 "/api/tasks/{task_id}/postpone", "/api/config", "/api/push/key"):
        assert path in paths, path


def test_router_reads_the_patched_module(monkeypatch):
    """patch server.assistant 之后，api/ 里的路由必须看到它（同一份模块对象）。"""
    class FakeAssistant:
        def printer_status(self, force=False):
            return {"configured": True, "state": "idle"}

    monkeypatch.setattr(server, "assistant", FakeAssistant())
    monkeypatch.setattr(server, "API_TOKEN", "")
    client = TestClient(server.app)
    body = client.get("/api/printer").json()
    assert body["ok"] is True
