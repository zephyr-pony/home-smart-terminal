"""views 路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

`build(srv)` 里的 srv 就是 server 模块本身：`python server.py` 时它叫
`__main__`、uvicorn 时叫 `server`，两种启动方式都要读到同一份状态，
而 tests 里 `monkeypatch.setattr(server, "assistant", ...)` 也才照常生效。
"""

import asyncio
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from agent import thinking, usage as usage_log
from domain.space import list_spaces


def build(srv):
    router = APIRouter()

    @router.get("/api/status")
    async def api_status(space: srv.Space = Depends(srv.current_space),
                         _auth=Depends(srv.require_api_token)):
        memory_count, item_count, task_count = await asyncio.to_thread(
            lambda: (
                space.assistant.memory.count(),
                space.assistant.items.count(),
                space.assistant.tasks.count(),
            )
        )
        push_count = await asyncio.to_thread(srv.push_store.count_active) if srv.push_store else 0
        runtime = await asyncio.to_thread(
            srv._runtime_sync, space.dir, space.print_dir
        )
        return {
            "ok": True,
            "stt_ready": srv.stt is not None,
            "memory_count": memory_count,
            "item_count": item_count,
            "task_count": task_count,
            "due_items": srv.due_items,  # 到期物品提醒（提醒循环刷新）
            "due_tasks": srv.due_tasks,  # 到期任务提醒（提醒循环刷新）
            "dropped_events": srv.dropped_events,  # SSE 队列满导致丢弃的事件数
            "push_enabled": bool(srv.push_sender is not None and srv.push_sender.available),
            "push_subscriptions": push_count,
            "device_channels": len(srv._device_subscribers),  # SSE 设备订阅数（回退栈的小智桥）
            "device_sessions": len(srv.device_sessions),  # 自建语音链路上在线的设备数（D96）
            "device_online": bool(srv.device_sessions or srv._device_subscribers),
            "sessions": len(space.assistant.sessions),
            "space_id": space.id,
            "runtime": runtime,  # 跑多久 / 数据多大 / 磁盘还剩多少（D67）
        }


    @router.get("/api/display")
    async def api_display(x_display_token: str = Header(default="", alias="X-Display-Token"),
                          space: srv.Space = Depends(srv.current_space)):
        """ESP32 待机屏的只读数据源。

        单独一个 `DISPLAY_TOKEN`（请求头 X-Display-Token）：固件里不能编完整的
        API_TOKEN，设备丢了最多泄露「今天有什么事」。空 token = 接口不启用。
        """
        if not srv.DISPLAY_TOKEN:
            raise HTTPException(status_code=503, detail="待机屏接口未启用（DISPLAY_TOKEN 为空）")
        if not x_display_token or not secrets.compare_digest(x_display_token, srv.DISPLAY_TOKEN):
            raise HTTPException(status_code=403, detail="待机屏令牌不正确")
        return await asyncio.to_thread(srv._display_sync, space)


    @router.get("/api/spaces")
    async def api_spaces(_auth=Depends(srv.require_api_token)):
        """现有空间（D71）。只列名字和默认标记，不读别的空间的库。

        计数请带上 `X-Space-Id` 请求头去调 `/api/status`——这里刻意不做汇总，
        否则以后空间多了会把每个库都打开一遍。
        """
        ids = await asyncio.to_thread(list_spaces)
        return {
            "ok": True,
            "spaces": [
                {"id": space_id, "default": space_id == srv.DEFAULT_SPACE_ID}
                for space_id in ids
            ],
            "max_spaces": srv.MAX_SPACES,
        }


    @router.get("/api/stats")
    async def api_stats(space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        data = await asyncio.to_thread(srv._stats_sync, space)
        data["ok"] = True
        data["space_id"] = space.id
        return data


    @router.get("/api/board")
    async def api_board(refresh: int = 0, space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        """网页看板的一次性数据源（D82）。

        `refresh=1` 跳过 30 秒缓存：看板上点了「办了/明天」之后要立刻看到变化。
        """
        return await asyncio.to_thread(srv._board_sync, space, bool(refresh))


    @router.get("/api/weather")
    async def api_weather(refresh: int = 0, _auth=Depends(srv.require_api_token)):
        """结构化天气（看板顶栏 + 三天预报弹层）。失败时 `ok=false`，前端整块隐藏。"""
        return await asyncio.to_thread(srv._weather_snapshot, bool(refresh))


    @router.get("/api/thinking")
    async def api_thinking(limit: int = 50, _auth=Depends(srv.require_api_token)):
        """观察「模型自己决定的思考开关」（D63）：最近 N 轮 + 粗统计。

        只读调试数据，不是用户资产；`data/thinking.jsonl` 删了也不影响任何功能。
        """
        rows = await asyncio.to_thread(thinking.tail, limit)
        stats = await asyncio.to_thread(thinking.summary, max(limit, 200))
        return {
            "ok": True,
            "enabled": bool(thinking.ENABLED),
            "items": rows,
            "summary": stats,
        }


    @router.get("/api/usage")
    async def api_usage(days: int = 7, _auth=Depends(srv.require_api_token)):
        """LLM 用量与花费（阶段 6 的成本统计）：按天 + 按模型。

        只读观测数据（`data/usage.jsonl`），不是用户资产，删了不影响任何回答。
        花费按 `.env` 的 `LLM_PRICE_INPUT` / `LLM_PRICE_OUTPUT`（元 / 百万 token）折算；
        没填就返回 `cost=None`、`priced=false`，前端只说 token 不编钱数。
        """
        data = await asyncio.to_thread(usage_log.summary, days)
        data["ok"] = True
        data["enabled"] = bool(usage_log.ENABLED)
        return data


    @router.get("/api/prints")
    async def api_prints(q: str = "", status: str = "", limit: int = 20,
                         offset: int = 0, space: srv.Space = Depends(srv.current_space),
                         _auth=Depends(srv.require_api_token)):
        """打印历史（D65）：名字、时间、份数、结果。不返回容器内路径。

        `status` 取 ready / printing / printed / failed / cancelled。
        返回里的 `id` 就是上传时的 file_id，可以带回去再打一份。
        """
        store = space.print_store
        if store is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")
        if status and status not in srv.PRINT_STATUSES:
            raise HTTPException(status_code=400, detail="status 不认识")
        rows, total = await asyncio.to_thread(
            store.list, q, status, limit, offset
        )
        keep = ("id", "created_at", "name", "kind", "size", "pages",
                "copies", "status", "printer", "job_id", "error", "source")
        return {
            "ok": True,
            "total": total,
            "items": [{key: row.get(key) for key in keep} for row in rows],
        }


    @router.get("/api/printer")
    async def api_printer(refresh: int = 0, _auth=Depends(srv.require_api_token)):
        """打印机状态：网页先看能不能打，别等传完文件才报错。

        `refresh=1` 绕过 30 秒缓存（概览页的重查按钮）；打印机断电时
        `lpstat` 可能等到超时，所以状态本身带缓存，别让轮询把请求线程占住。
        """
        if srv.assistant is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")
        detail = await asyncio.to_thread(srv.assistant.printer_status, bool(refresh))
        payload = {"ok": True}
        payload.update(detail)
        return payload


    @router.get("/api/dialogue")
    async def api_dialogue(limit: int = 20, space: srv.Space = Depends(srv.current_space),
                           _auth=Depends(srv.require_api_token)):
        """对话记录（D84）：设置页「存了什么」用；关掉时如实返回 enabled=false。"""
        store = getattr(space.assistant, "dialogue", None)
        if store is None or not getattr(store, "enabled", False):
            return {"ok": True, "enabled": False, "keep_days": 0,
                    "count": 0, "turns": []}
        limit = max(1, min(int(limit), 100))
        turns = await asyncio.to_thread(store.recent, limit)
        count = await asyncio.to_thread(store.count)
        return {
            "ok": True, "enabled": True, "keep_days": store.keep_days,
            "count": count, "turns": turns,
        }


    @router.delete("/api/dialogue")
    async def api_dialogue_clear(space: srv.Space = Depends(srv.current_space),
                                 _auth=Depends(srv.require_api_token)):
        """一键清空对话原文。画像和记忆是提炼后的结论，不受影响。"""
        store = getattr(space.assistant, "dialogue", None)
        if store is None or not getattr(store, "enabled", False):
            return {"ok": True, "deleted": 0}
        deleted = await asyncio.to_thread(store.clear)
        return {"ok": True, "deleted": deleted}


    @router.get("/api/speakers")
    async def api_speakers(space: srv.Space = Depends(srv.current_space),
                           _auth=Depends(srv.require_api_token)):
        """已登记的声纹（只核对，登记在设备上说一句）。

        声纹只服务默认空间：`/xiaozhi/v1/` 这个设备语音入口本来就只跑默认空间，
        别的空间以后接自己的设备再按空间存。
        """
        if space.id != srv.DEFAULT_SPACE_ID:
            return {"ok": True, "enabled": False, "space_id": space.id,
                    "threshold": srv.DEVICE_SPEAKER_THRESHOLD, "speakers": []}
        ready = bool(srv.speaker_embedder is not None and srv.speaker_embedder.available())
        rows = []
        if srv.speakers is not None:
            rows = await asyncio.to_thread(srv.speakers.all)
        return {
            "ok": True,
            "enabled": ready,
            "space_id": space.id,
            "threshold": srv.DEVICE_SPEAKER_THRESHOLD,
            "speakers": rows,
        }


    @router.delete("/api/speakers/{name}")
    async def api_speaker_delete(name: str, space: srv.Space = Depends(srv.current_space),
                                 _auth=Depends(srv.require_api_token)):
        """删掉一个人的声纹：换人、录错了都靠它（重录在设备上说一句）。"""
        if space.id != srv.DEFAULT_SPACE_ID:
            raise HTTPException(status_code=400, detail="声纹只服务默认空间")
        if srv.speakers is None:
            raise HTTPException(status_code=503, detail="声纹未启用")
        removed = await asyncio.to_thread(srv.speakers.remove, name)
        if not removed:
            raise HTTPException(status_code=404, detail="没有这个人的声纹")
        return {"ok": True, "removed": True, "name": name}


    class DeviceUpdate(BaseModel):
        room: str = Field(default="", max_length=20)
        name: str = Field(default="", max_length=30)


    @router.get("/api/devices")
    async def api_devices(space: srv.Space = Depends(srv.current_space),
                          _auth=Depends(srv.require_api_token)):
        """终端位置表（D100）：哪台在哪间屋、在不在线。

        设备语音入口只跑默认空间，别的空间返回空表（以后接自己的设备再按空间存）。
        """
        if space.id != srv.DEFAULT_SPACE_ID:
            return {"ok": True, "space_id": space.id, "devices": []}
        store = space.assistant.clarifier.store
        rows = await asyncio.to_thread(store.list_devices)
        online = {
            getattr(session, "device_id", "") for session in srv.device_sessions
        }
        for row in rows:
            row["online"] = row.get("device_id") in online
        return {"ok": True, "space_id": space.id, "devices": rows}


    @router.put("/api/devices/{device_id}")
    async def api_device_update(device_id: str, req: DeviceUpdate,
                                space: srv.Space = Depends(srv.current_space),
                                _auth=Depends(srv.require_api_token)):
        """给一台终端设房间/名字，之后提醒按房间分流（D100）。

        在线的会话立刻换房间，不用等它重连；下一轮投递就按新房间算。
        """
        if space.id != srv.DEFAULT_SPACE_ID:
            raise HTTPException(status_code=400, detail="设备位置只服务默认空间")
        device_id = (device_id or "").strip()
        if not device_id:
            raise HTTPException(status_code=400, detail="device_id 不能为空")
        store = space.assistant.clarifier.store
        room = (req.room or "").strip()
        name = (req.name or "").strip()
        row = await asyncio.to_thread(store.set_device, device_id, room, name)
        for session in srv.device_sessions:
            if getattr(session, "device_id", "") == device_id:
                session.room = room
        return {"ok": True, "device": row}


    class ProfileDecision(BaseModel):
        action: str = Field(default="", max_length=20)


    @router.get("/api/profile/suggestions")
    async def api_profile_suggestions(limit: int = 20,
                                      space: srv.Space = Depends(srv.current_space),
                                      _auth=Depends(srv.require_api_token)):
        """等用户点头的画像提议（D84）：夜里提炼出来的候选，采纳才落库。"""
        rows = await asyncio.to_thread(
            space.assistant.proposals.store.list_proposals,
            50, "proposed", "profile_set",
        )
        items = []
        for row in rows:
            payload = row.get("payload") or {}
            value = str(payload.get("value") or "").strip()
            predicate = str(payload.get("predicate") or "").strip()
            if not value or not predicate:
                continue
            items.append({
                "id": row.get("id"),
                "subject": str(payload.get("subject") or "用户"),
                "predicate": predicate,
                "value": value,
                "evidence": str(payload.get("evidence") or ""),
                "kind": str(payload.get("kind") or ""),
                "created_at": row.get("created_at"),
            })
            if len(items) >= max(1, min(int(limit), 50)):
                break
        return {"ok": True, "suggestions": items}


    @router.post("/api/profile/suggestions/{proposal_id}")
    async def api_profile_decide(proposal_id: int, req: ProfileDecision,
                                 space: srv.Space = Depends(srv.current_space),
                                 _auth=Depends(srv.require_api_token)):
        """采纳或忽略一条画像提议。采纳 = 这次点击就是 D59 要的那声「点头」。"""
        action = (req.action or "").strip().lower()
        if action not in ("accept", "dismiss"):
            raise HTTPException(status_code=400, detail="action 只能是 accept / dismiss")
        store = space.assistant.proposals.store
        row = await asyncio.to_thread(store.get_proposal, proposal_id)
        if row is None or row.get("action_type") != "profile_set":
            raise HTTPException(status_code=404, detail="没有这条画像提议")
        if row.get("status") != "proposed":
            raise HTTPException(status_code=409, detail="这条提议已经处理过了")
        if action == "dismiss":
            await asyncio.to_thread(store.update_proposal, proposal_id, "cancelled", "用户忽略")
            return {"ok": True, "action": "dismiss"}

        payload = row.get("payload") or {}
        subject = str(payload.get("subject") or "用户").strip() or "用户"
        predicate = str(payload.get("predicate") or "").strip()
        value = str(payload.get("value") or "").strip()
        if not predicate or not value:
            raise HTTPException(status_code=400, detail="这条提议缺属性或结论")
        evidence = str(payload.get("evidence") or "").strip()
        source = "对话提炼" + ("：%s" % evidence[:60] if evidence else "")
        kind = str(payload.get("kind") or "said").strip().lower()
        try:
            fact = await asyncio.to_thread(
                lambda: space.assistant.facts.store(
                    subject, predicate, value, source,
                    profile_kind="seen" if kind == "seen" else "said",
                )
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail="无法保存画像：%s" % exc)
        await asyncio.to_thread(store.update_proposal, proposal_id, "committed", "用户采纳")
        # 热点快照里可能有旧的画像行，写完必须作废（D58）
        space.assistant.invalidate_hot_context()
        return {"ok": True, "action": "accept", "fact": fact}

    return router
