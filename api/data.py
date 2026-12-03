"""data 路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

`build(srv)` 里的 srv 就是 server 模块本身：`python server.py` 时它叫
`__main__`、uvicorn 时叫 `server`，两种启动方式都要读到同一份状态，
而 tests 里 `monkeypatch.setattr(server, "assistant", ...)` 也才照常生效。
"""

import asyncio
import base64
import io
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from agent import lifespan as life
from agent import receipt as receipt_mod
from agent.dates import parse_date_text

# 小票照片压到这个边长再送模型：手机原图 4MB 上下，压完两三百 KB，
# 票面文字照样认得出，接口也不会因为一张图慢上十几秒。
RECEIPT_MAX_SIDE = 1600
RECEIPT_MAX_BYTES = 12 * 1024 * 1024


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


    @router.post("/api/items/receipt")
    async def api_items_receipt(file: UploadFile = File(...),
                                space: srv.Space = Depends(srv.current_space),
                                _auth=Depends(srv.require_api_token)):
        """小票照片 → 物品表（只预览，不写库；D103）。

        写库要用户在看板上改完、点一下才走 `/api/items/commit`：这张图是外面来的，
        不能让一次识别顺手往正式表里塞 11 行。
        """
        if space.assistant is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")
        data = await file.read(RECEIPT_MAX_BYTES + 1)
        if not data:
            raise HTTPException(status_code=400, detail="图片是空的")
        if len(data) > RECEIPT_MAX_BYTES:
            raise HTTPException(status_code=413, detail="图片太大，最多 12MB")
        try:
            image_url = await asyncio.to_thread(
                _receipt_data_url, data, file.content_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc))
        try:
            parsed = await asyncio.to_thread(
                space.assistant.parse_receipt, [image_url],
            )
        except receipt_mod.ReceiptError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        except Exception as exc:
            print("⚠️ 小票解析失败：%s" % exc)
            raise HTTPException(
                status_code=502, detail="小票没认出来，过一会儿再试一次？",
            )
        if isinstance(parsed, list):      # 兼容老调用方/测试
            parsed = {"items": parsed, "store": "", "date": ""}
        items = parsed.get("items") or []
        return {
            "ok": True,
            "items": items,
            "count": len(items),
            "receipt_id": uuid.uuid4().hex,
            "store": parsed.get("store") or "",
            "bought_at": parsed.get("date") or datetime.now().date().isoformat(),
        }


    @router.get("/api/items/estimate")
    async def api_items_estimate(name: str = "", spec: str = "",
                                 space: srv.Space = Depends(srv.current_space),
                                 _auth=Depends(srv.require_api_token)):
        """给手动加的一行估期限（预览里改完名字就能看到「多久该处理」）。"""
        name = life.clean_name(name)
        if not name:
            raise HTTPException(status_code=400, detail="先写个名字")
        return {"ok": True, "item": life.plan(name, spec=spec)}


    class ItemCommit(BaseModel):
        items: List[dict] = []
        receipt_id: str = ""
        store: str = ""
        bought_at: str = ""


    @router.post("/api/items/commit")
    async def api_items_commit(payload: ItemCommit,
                               space: srv.Space = Depends(srv.current_space),
                               _auth=Depends(srv.require_api_token)):
        """预览里点「记上」：这一下才算用户确认，落库仍走提案。"""
        if space.assistant is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")
        rows = _clean_item_rows(payload.items)
        if not rows:
            raise HTTPException(status_code=400, detail="没有能记的东西")
        result = await asyncio.to_thread(
            space.assistant.add_items, rows,
            {"receipt_id": payload.receipt_id, "store": payload.store,
             "bought_at": payload.bought_at},
        )
        out = {"ok": True}
        out.update(result)
        return out


    @router.get("/api/docs")
    async def api_docs(space: srv.Space = Depends(srv.current_space),
                       _auth=Depends(srv.require_api_token)):
        """文档知识库列表（D105）：说明书/保修单。"""
        docs = getattr(space.assistant, "docs", None)
        if docs is None or not docs.enabled():
            return {"ok": True, "enabled": False, "docs": [], "total": 0}
        rows = await asyncio.to_thread(docs.list_docs)
        return {"ok": True, "enabled": True, "docs": rows, "total": len(rows)}


    @router.post("/api/docs")
    async def api_docs_upload(file: UploadFile = File(...),
                              model: str = Form(""), title: str = Form(""),
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        """上传一份说明书进知识库：解析、核对型号、切块索引都在服务端。"""
        from agent.docs import DocError

        docs = getattr(space.assistant, "docs", None)
        if docs is None or not docs.enabled():
            raise HTTPException(status_code=503, detail="文档知识库没启用")
        limit = int(getattr(srv, "DOC_MAX_MB", 40)) * 1024 * 1024
        data = await file.read(limit + 1)
        if not data:
            raise HTTPException(status_code=400, detail="文件是空的")
        if len(data) > limit:
            raise HTTPException(
                status_code=413,
                detail="文件太大，最多 %d MB" % int(getattr(srv, "DOC_MAX_MB", 40)),
            )
        try:
            result = await asyncio.to_thread(
                docs.add, "", model=model.strip(), title=title.strip(),
                data=data, name=file.filename or "document",
                source_label="上传",
            )
        except DocError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            print("⚠️ 文档入库失败：%s" % exc)
            raise HTTPException(status_code=502, detail="文档解析失败，换一份试试")
        doc = result.get("doc") or {}
        return {
            "ok": True,
            "status": result.get("status"),
            "chunks": result.get("chunks"),
            "model_page": result.get("model_page"),
            "doc": doc,
        }


    @router.delete("/api/docs/{doc_id}")
    async def api_doc_delete(doc_id: int, confirm: bool = False,
                             space: srv.Space = Depends(srv.current_space),
                             _auth=Depends(srv.require_api_token)):
        if not confirm:
            raise HTTPException(status_code=400, detail="删除需要 confirm=true")
        docs = getattr(space.assistant, "docs", None)
        if docs is None or not docs.enabled():
            raise HTTPException(status_code=503, detail="文档知识库没启用")
        row = await asyncio.to_thread(docs.remove, doc_id)
        if row is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        return {"ok": True, "deleted": row}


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

    class VehicleIn(BaseModel):
        plate: str
        name: Optional[str] = ""
        city: Optional[str] = ""
        plate_kind: Optional[str] = "local"
        cartype: Optional[int] = 0
        is_default: Optional[bool] = False

    @router.get("/api/vehicles")
    async def api_vehicles(space: srv.Space = Depends(srv.current_space),
                           _auth=Depends(srv.require_api_token)):
        """登记的车（D107）：限行/算路按这里的车牌查。"""
        service = getattr(space.assistant, "vehicles", None)
        if service is None:
            return {"ok": True, "vehicles": []}
        rows = await asyncio.to_thread(service.list)
        return {"ok": True, "vehicles": rows}

    @router.post("/api/vehicles")
    async def api_vehicle_add(req: VehicleIn,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        service = getattr(space.assistant, "vehicles", None)
        if service is None:
            raise HTTPException(status_code=503, detail="车辆登记没启用")
        try:
            row = await asyncio.to_thread(
                service.add, req.plate, name=req.name or "", city=req.city or "",
                plate_kind=req.plate_kind or "local",
                cartype=req.cartype or 0, is_default=bool(req.is_default),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "vehicle": row}

    @router.post("/api/vehicles/{vehicle_id}/default")
    async def api_vehicle_default(vehicle_id: int,
                                  space: srv.Space = Depends(srv.current_space),
                                  _auth=Depends(srv.require_api_token)):
        service = getattr(space.assistant, "vehicles", None)
        if service is None:
            raise HTTPException(status_code=503, detail="车辆登记没启用")
        row = await asyncio.to_thread(service.set_default, vehicle_id)
        if row is None:
            raise HTTPException(status_code=404, detail="车辆不存在")
        return {"ok": True, "vehicle": row}

    @router.delete("/api/vehicles/{vehicle_id}")
    async def api_vehicle_delete(vehicle_id: int, confirm: bool = False,
                                 space: srv.Space = Depends(srv.current_space),
                                 _auth=Depends(srv.require_api_token)):
        if not confirm:
            raise HTTPException(status_code=400, detail="删除车辆要带 confirm=true")
        service = getattr(space.assistant, "vehicles", None)
        if service is None:
            raise HTTPException(status_code=503, detail="车辆登记没启用")
        row = await asyncio.to_thread(service.delete, vehicle_id)
        if row is None:
            raise HTTPException(status_code=404, detail="车辆不存在")
        return {"ok": True, "vehicle": row}

    @router.get("/api/rules")
    async def api_rules(space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        """限行规则（D109）：生效的、待确认的、还没收录的城市。"""
        service = getattr(space.assistant, "rules", None)
        if service is None:
            return {"ok": True, "active": [], "pending": [], "gaps": []}
        return {
            "ok": True,
            "active": await asyncio.to_thread(service.active),
            "pending": await asyncio.to_thread(service.pending),
            "gaps": await asyncio.to_thread(service.gaps),
        }

    @router.post("/api/rules/{rule_id}/confirm")
    async def api_rule_confirm(rule_id: int,
                               space: srv.Space = Depends(srv.current_space),
                               _auth=Depends(srv.require_api_token)):
        service = getattr(space.assistant, "rules", None)
        if service is None:
            raise HTTPException(status_code=503, detail="限行规则没启用")
        row = await asyncio.to_thread(service.confirm, rule_id)
        if row is None:
            raise HTTPException(status_code=404, detail="规则不存在或已处理")
        return {"ok": True, "rule": row}

    @router.post("/api/rules/{rule_id}/reject")
    async def api_rule_reject(rule_id: int,
                              space: srv.Space = Depends(srv.current_space),
                              _auth=Depends(srv.require_api_token)):
        service = getattr(space.assistant, "rules", None)
        if service is None:
            raise HTTPException(status_code=503, detail="限行规则没启用")
        await asyncio.to_thread(service.reject, rule_id)
        return {"ok": True}

    return router


def _receipt_data_url(data, content_type="image/jpeg"):
    """小票图 → data URL：先压到 1600px 边长。

    压缩失败就原样送（上限已经卡过）；但 PIL 明确说「这不是图」时直接拒，
    不然把一段乱码当图片送模型，等它回一句「没看清」，用户还以为是自己拍糊了。
    """
    try:
        from PIL import Image
    except ImportError:
        return _raw_data_url(data, content_type)
    try:
        image = Image.open(io.BytesIO(data))
        image = image.convert("RGB")
        image.thumbnail((RECEIPT_MAX_SIDE, RECEIPT_MAX_SIDE))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=85)
    except (OSError, ValueError):
        # UnidentifiedImageError 也是 OSError：打不开就是「不是图」，别硬送模型
        raise ValueError("这不是一张图片，换一张小票照片试试")
    except Exception as exc:
        print("⚠️ 小票图片压缩失败（用原图）：%s" % exc)
        return _raw_data_url(data, content_type)
    return "data:image/jpeg;base64," + base64.b64encode(
        buf.getvalue()
    ).decode("ascii")


def _raw_data_url(data, content_type):
    mime = (content_type or "image/jpeg").split(";")[0].strip()
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return "data:%s;base64," % mime + base64.b64encode(data).decode("ascii")


def _clean_item_rows(items):
    """预览提交上来的行：只留认识的字段，期限由服务端重算（客户端不可信）。

    用户可能在预览里改了名字、规格或日期：
    - 日期给了、也在合理范围内 → 就按这个日期；
    - 没给（新加的一行、或者改成了别的名字）→ 按品类/规格重新估；
    - 「处理动作」不让客户端拼：从 `tip` 重新生成，日期前缀永远跟日期一致。

    日期容差「昨天到两年后」：冷冻品标一年很正常，标 2038 年多半是认错了。
    """
    rows = []
    seen = set()
    for item in (items or [])[:receipt_mod.MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        name = life.clean_name(item.get("name"))
        if not name or len(name) > receipt_mod.MAX_NAME_CHARS or name in seen:
            continue
        spec = str(item.get("spec") or "").strip()[:20]
        expiry = str(item.get("expiry_date") or "").strip()[:10]
        left = life.days_left(expiry) if expiry else None
        if left is None or left < -1 or left > 730:
            expiry = ""
        tip = str(item.get("tip") or "").strip()[:120]
        amount = _clean_money(item.get("amount"))
        unit_price = _clean_money(item.get("unit_price"))
        plan = life.plan(
            name, spec=spec,
            category=str(item.get("category") or "").strip()[:20],
            expiry_date=expiry,
            storage=str(item.get("storage") or "").strip()[:80],
            tip=tip,
            allow_past=bool(expiry),   # 用户自己填的日期照收，小票认错的另说
        )
        seen.add(name)
        rows.append({
            "name": name,
            "spec": spec,
            "quantity": str(item.get("quantity") or "").strip()[:20],
            "unit_price": unit_price,
            "amount": amount,
            "kind": plan["kind"],
            "category": plan["category"],
            "storage": plan["storage"][:80],
            "keep_from": plan["keep_from"],
            "expiry_date": plan["expiry_date"],
            "action": plan["action"][:120],
        })
    return rows


def _clean_money(value):
    """客户端传来的金额：只收有限的非负数；别的当没填，宁缺勿假。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0 or number > 99999:
        return None
    return round(number, 2)
