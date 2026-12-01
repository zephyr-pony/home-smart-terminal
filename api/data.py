"""data 路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

`build(srv)` 里的 srv 就是 server 模块本身：`python server.py` 时它叫
`__main__`、uvicorn 时叫 `server`，两种启动方式都要读到同一份状态，
而 tests 里 `monkeypatch.setattr(server, "assistant", ...)` 也才照常生效。
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from agent.dates import parse_date_text


def build(srv):
    router = APIRouter()

    class TaskUpdate(BaseModel):
        title: Optional[str] = None
        due_at: Optional[str] = None
        type: Optional[str] = None


    class TaskPostpone(BaseModel):
        days: int = 1
        due_at: Optional[str] = None
        # 任务卡上的固定候选；交给 agent/dates.py 算，别在客户端拼日期
        preset: Optional[str] = None


    @router.get("/api/memories")
    async def api_memories(q: str = "", sort: str = "newest", limit: int = 20,
                           offset: int = 0, space: srv.Space = Depends(srv.current_space),
                           _auth=Depends(srv.require_api_token)):
        if sort not in ("newest", "oldest"):
            raise HTTPException(status_code=400, detail="sort 必须是 newest/oldest")
        if q:
            rows = await asyncio.to_thread(
                space.assistant.memory.search_details, q, 500
            )
        else:
            rows = await asyncio.to_thread(space.assistant.memory.list_all, 500)
        if sort == "oldest":
            rows = list(reversed(rows))
        page, total, limit, offset = srv._page(rows, limit, offset)
        return {
            "memories": page,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


    @router.get("/api/items")
    async def api_items(q: str = "", status: str = None, limit: int = 20,
                        offset: int = 0, space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        if status and status not in ("active", "reminded", "expired"):
            raise HTTPException(status_code=400, detail="status 必须是 active/reminded/expired")
        rows = await asyncio.to_thread(space.assistant.items.list_all, status)
        if q:
            keyword = q.strip().lower()
            rows = [
                item for item in rows
                if keyword in str(item.get("name", "")).lower()
            ]
        page, total, limit, offset = srv._page(rows, limit, offset)
        return {
            "items": page,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


    @router.get("/api/tasks")
    async def api_tasks(q: str = "", status: str = None, sort: str = "due",
                        limit: int = 20, offset: int = 0,
                        space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        allowed = ("pending", "reminded", "done", "cancelled")
        if status and status not in allowed:
            raise HTTPException(status_code=400, detail="status 无效")
        if sort not in ("due", "created", "title"):
            raise HTTPException(status_code=400, detail="sort 必须是 due/created/title")
        rows = await asyncio.to_thread(space.assistant.tasks.list_all, status)
        if q:
            keyword = q.strip().lower()
            rows = [
                task for task in rows
                if keyword in str(task.get("title", "")).lower()
            ]
        if sort == "created":
            rows = sorted(rows, key=lambda t: str(t.get("created_at") or ""), reverse=True)
        elif sort == "title":
            rows = sorted(rows, key=lambda t: str(t.get("title") or ""))
        page, total, limit, offset = srv._page(rows, limit, offset)
        return {
            "tasks": page,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


    @router.get("/api/facts")
    async def api_facts(q: str = "", limit: int = 20, offset: int = 0,
                        space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        rows = await asyncio.to_thread(
            space.assistant.facts.search, q or None, None, None, 500
        )
        page, total, limit, offset = srv._page(rows, limit, offset)
        return {
            "facts": page,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


    @router.get("/api/entities")
    async def api_entities(q: str = "", type: str = None, limit: int = 20,
                           offset: int = 0, space: srv.Space = Depends(srv.current_space),
                           _auth=Depends(srv.require_api_token)):
        rows = await asyncio.to_thread(
            space.assistant.clarifier.store.list_entities, type
        )
        if q:
            keyword = q.strip().lower()
            rows = [
                entity for entity in rows
                if keyword in str(entity.get("canonical_name", "")).lower()
                or any(
                    keyword in str(alias).lower()
                    for alias in entity.get("aliases", [])
                )
            ]
        page, total, limit, offset = srv._page(rows, limit, offset)
        return {
            "entities": page,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


    @router.delete("/api/memories/{memory_id}")
    async def api_delete_memory(memory_id: int, confirm: bool = False,
                                space: srv.Space = Depends(srv.current_space),
                                _auth=Depends(srv.require_api_token)):
        srv._require_confirm(confirm)
        ok = await asyncio.to_thread(space.assistant.memory.delete_by_id, memory_id)
        if not ok:
            raise HTTPException(status_code=404, detail="记忆不存在")
        return {"ok": True}


    @router.delete("/api/items/{item_id}")
    async def api_delete_item(item_id: int, confirm: bool = False,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        srv._require_confirm(confirm)
        deleted = await asyncio.to_thread(
            space.assistant.items.delete_by_id, item_id
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="物品不存在")
        return {"ok": True, "deleted": deleted}


    @router.delete("/api/facts/{fact_id}")
    async def api_delete_fact(fact_id: int, confirm: bool = False,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        srv._require_confirm(confirm)
        deleted = await asyncio.to_thread(
            space.assistant.facts.delete_by_id, fact_id
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="事实不存在")
        return {"ok": True, "deleted": deleted}


    @router.delete("/api/tasks/{task_id}")
    async def api_delete_task(task_id: int, confirm: bool = False,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        srv._require_confirm(confirm)
        deleted = await asyncio.to_thread(
            space.assistant.tasks.delete_by_id, task_id
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"ok": True, "deleted": deleted}


    @router.patch("/api/tasks/{task_id}")
    async def api_update_task(task_id: int, req: TaskUpdate,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        if req.title is None and req.due_at is None and req.type is None:
            raise HTTPException(status_code=400, detail="没有可更新的字段")
        try:
            ok = await asyncio.to_thread(
                space.assistant.tasks.update,
                task_id,
                req.title,
                req.due_at,
                req.type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"ok": True}


    @router.post("/api/tasks/{task_id}/complete")
    async def api_task_complete(task_id: int,
                                space: srv.Space = Depends(srv.current_space),
                                _auth=Depends(srv.require_api_token)):
        ok = await asyncio.to_thread(space.assistant.tasks.complete, task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="任务不存在或已完成")
        # 周期任务「完成」只是跳过这一次：把下一次的时间带回前端，卡片别写「已完成」
        task = await asyncio.to_thread(space.assistant.tasks.get, task_id)
        return {"ok": True, "task": task}


    @router.post("/api/tasks/{task_id}/cancel")
    async def api_task_cancel(task_id: int,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        ok = await asyncio.to_thread(space.assistant.tasks.cancel, task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="任务不存在或已结束")
        return {"ok": True}


    @router.post("/api/tasks/{task_id}/postpone")
    async def api_task_postpone(task_id: int, req: TaskPostpone,
                                space: srv.Space = Depends(srv.current_space),
                                _auth=Depends(srv.require_api_token)):
        due_at = (req.due_at or "").strip()
        if req.preset:
            text = srv.POSTPONE_PRESETS.get(req.preset)
            if not text:
                raise HTTPException(status_code=400, detail="preset 无效")
            parsed = parse_date_text(text)
            if not parsed:
                raise HTTPException(status_code=400, detail="无法计算延期日期")
            due_at = parsed["date"]
        try:
            if due_at:
                task = await asyncio.to_thread(
                    space.assistant.tasks.postpone, task_id, due_at=due_at,
                )
            else:
                task = await asyncio.to_thread(
                    space.assistant.tasks.postpone, task_id, req.days,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在或已结束")
        return {"ok": True, "task": task}

    return router
