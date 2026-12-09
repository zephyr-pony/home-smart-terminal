"""views 路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

`build(srv)` 里的 srv 就是 server 模块本身：`python server.py` 时它叫
`__main__`、uvicorn 时叫 `server`，两种启动方式都要读到同一份状态，
而 tests 里 `monkeypatch.setattr(server, "assistant", ...)` 也才照常生效。
"""

import asyncio
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from agent import thinking, usage as usage_log
from agent import lifespan as life
from domain.space import list_spaces, space_paths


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
            runtime_sync, srv, space.dir, space.print_dir
        )
        return {
            "ok": True,
            "version": srv.config.APP_VERSION,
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
        return await asyncio.to_thread(display_sync, srv, space)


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
        data = await asyncio.to_thread(stats_sync, srv, space)
        data["ok"] = True
        data["space_id"] = space.id
        return data


    @router.get("/api/board")
    async def api_board(refresh: int = 0, space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        """网页看板的一次性数据源（D82）。

        `refresh=1` 跳过 30 秒缓存：看板上点了「办了/明天」之后要立刻看到变化。
        """
        return await asyncio.to_thread(board_sync, srv, space, bool(refresh))


    @router.get("/api/weather")
    async def api_weather(refresh: int = 0, _auth=Depends(srv.require_api_token)):
        """结构化天气（看板顶栏 + 三天预报弹层）。失败时 `ok=false`，前端整块隐藏。"""
        return await asyncio.to_thread(weather_snapshot, srv, bool(refresh))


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


    @router.get("/api/ledger")
    async def api_ledger(space: srv.Space = Depends(srv.current_space),
                         _auth=Depends(srv.require_api_token)):
        """数据账本（D159）：本地存了什么、这一阵向外发了几次。

        只读。目的不是「管理数据」，是让用户**自己看得见**——产品页上说
        「数据不出门」，能验证的那半句全靠这一页。多空间时只报当前空间。
        """
        return await asyncio.to_thread(ledger_sync, srv, space)


    @router.get("/api/export")
    async def api_export(space: srv.Space = Depends(srv.current_space),
                         _auth=Depends(srv.require_api_token)):
        """一键导出（D159）：把当前空间的库和文档原件打成一个 zip。

        为什么不用「拷 data 目录」：SQLite 正在写的时候直接拷文件可能拿到半个
        事务。这里每个库都用 `sqlite3.Connection.backup()` 出一份一致的快照。
        打印原件不进包（几百 MB 的 PDF/图片，用户要的话单独取）。
        """
        folder, filename = await asyncio.to_thread(export_sync, space)
        return FileResponse(
            os.path.join(folder, filename),
            media_type="application/zip",
            filename=filename,
            background=BackgroundTask(shutil.rmtree, folder, True),
        )

    return router


# ---------- 看板/统计的数据聚合（2026-12-02 从 server.py 搬来） ----------
# 只服务上面那组只读接口。`srv` 仍是 server 模块对象：缓存和 `assistant` 这类
# 状态都在那边，`monkeypatch.setattr(server, "assistant", ...)` 照常生效。


def device_snapshot(srv):
    """设备语音链路的在线情况（概览页「设备」一栏用）。

    只给连接数和丢弃计数：不读音频、不碰会话。`dropped_events` 是 SSE 队列满
    时丢掉的提醒条数，非零说明有人收得比发得慢，值得看一眼。

    多终端（D100）：顺手带上位置表，网页上能直接看到「客厅 / 卧室」和在不在线。
    """
    sessions = len(srv.device_sessions)
    online_ids = {
        str(getattr(session, "device_id", "") or "") for session in srv.device_sessions
    }
    rooms = []
    devices = []
    try:
        store = srv.assistant.clarifier.store
        devices = store.list_devices()
        for row in devices:
            row["online"] = row.get("device_id") in online_ids
        rooms = [row.get("room") for row in devices if row.get("room")]
    except Exception:
        devices = []
    return {
        "online": bool(sessions or srv._device_subscribers),
        "sessions": sessions,          # 自建语音链路上在线的设备数（D96）
        "channels": len(srv._device_subscribers),  # 回退栈（小智桥）的 SSE 订阅数
        "dropped_events": srv.dropped_events,
        "rooms": rooms,                # 在线终端登记过的房间
        "devices": devices,            # 位置表（含离线过的）
    }


def stats_sync(srv, space=None):
    """统计当前空间；`space` 为空时按默认空间（提醒循环等内部调用）。"""
    assistant_obj = space.assistant if space is not None else srv.assistant
    items_by_status = {
        status: len(assistant_obj.items.list_all(status))
        for status in ("active", "reminded", "expired")
    }
    tasks_by_type = {}
    all_tasks = assistant_obj.tasks.list_all()
    for task in all_tasks:
        task_type = task.get("type") or "custom"
        tasks_by_type[task_type] = tasks_by_type.get(task_type, 0) + 1
    today = datetime.now().strftime("%Y-%m-%d")
    due_today = sum(
        1 for task in all_tasks
        if task.get("status") in ("pending", "reminded")
        and str(task.get("due_at") or "").startswith(today)
    )
    return {
        "counts": {
            "memories": assistant_obj.memory.count(),
            "items": assistant_obj.items.count(),
            "tasks": assistant_obj.tasks.count(),
            "facts": assistant_obj.facts.count(),
            "entities": len(assistant_obj.clarifier.store.list_entities()),
        },
        "items_by_status": items_by_status,
        "tasks_by_type": tasks_by_type,
        "tasks_by_status": {
            status: assistant_obj.tasks.count(status)
            for status in ("pending", "reminded", "done", "cancelled")
        },
        "due_today": due_today,
        "due_items": assistant_obj.items.get_due(days=srv.REMINDER_DAYS),
        "due_tasks": assistant_obj.tasks.get_due(days=srv.REMINDER_DAYS),
        "device": device_snapshot(srv),
        "runtime": runtime_sync(
            srv, space.dir if space is not None else srv.DATA_DIR,
            space.print_dir if space is not None else srv.PRINT_FILES_DIR,
        ),
    }


# ---------- 网页看板（D82）----------
#
# 看板是「一直开着」的页面，手机/平板每 60 秒问一次。所以：
# - 一次请求拿全（今天要办的、家里、最近、天气），别让页面打四五个接口；
# - 服务端各给一道缓存：看板 30 秒，天气 10 分钟（上游按小时更新，问太勤没意义）；
# - 用户在看板上点了「办了/明天」，前端带 refresh=1 跳过缓存，看到的就是刚落的库。

BOARD_CACHE_SECONDS = 30
WEATHER_CACHE_SECONDS = 600

_weather_cache = {"at": 0.0, "data": None}
_weather_lock = threading.Lock()
_board_cache = {}
_board_lock = threading.Lock()


def weather_snapshot(srv, force=False):
    """天气快照（结构化）。失败也缓存 60 秒，别让页面每个请求都去打上游。"""
    weather = getattr(srv.assistant, "weather", None)
    city = ""
    if weather is not None:
        try:
            city = weather.city_for()
        except Exception:
            city = ""
    now = time.time()
    with _weather_lock:
        cached = _weather_cache["data"]
        if cached is not None:
            age = now - _weather_cache["at"]
            # 城市是运行时说的（D55）：换城市必须立刻重查，不能等 10 分钟缓存过期
            if (_weather_cache.get("city", "") == city
                    and not force
                    and age < (60 if not cached.get("ok") else WEATHER_CACHE_SECONDS)):
                return cached
    if weather is None:
        data = {"ok": False, "error": "天气服务还没配置"}
    else:
        data = weather.snapshot()
    with _weather_lock:
        _weather_cache["data"] = data
        _weather_cache["at"] = time.time()
        _weather_cache["city"] = city
    return data


def home_snapshot(assistant_obj):
    home = getattr(assistant_obj, "home", None)
    snapshot = getattr(home, "snapshot", None)
    if not callable(snapshot):
        return {"configured": False, "devices": []}
    try:
        return snapshot()
    except Exception as exc:
        print("⚠️ 设备快照读取失败：%s" % exc)
        return {"configured": False, "devices": [], "error": "设备读数暂时拿不到"}


def board_sync(srv, space, force=False):
    """看板数据：今天要办的 + 家里 + 最近 + 物品 + 天气。"""
    now = datetime.now()
    assistant_obj = space.assistant
    # 写库之后旧快照不能再算「新数据」：`_invalidate_hot_contexts` 每写一次就加一
    rev = getattr(assistant_obj, "data_rev", 0)
    if not force:
        with _board_lock:
            cached = _board_cache.get(space.id)
        if cached and cached.get("rev") == rev \
                and (time.time() - cached["at"]) < BOARD_CACHE_SECONDS:
            return cached["data"]
    due_tasks = assistant_obj.tasks.get_due(days=0)
    due_items = assistant_obj.items.get_due(days=0)

    # 今天已经办掉的：看板折叠成一行「已办 N 件」，不然办完就消失像没发生过
    done_today = []
    try:
        stamp = now.strftime("%Y-%m-%d")
        for row in assistant_obj.tasks.list_all("done"):
            if str(row.get("completed_at") or "")[:10] == stamp:
                done_today.append({"id": row.get("id"), "title": row.get("title") or ""})
    except Exception as exc:
        print("⚠️ 今天已办任务读取失败：%s" % exc)

    # 「最近」= 这个家刚才发生了什么（D101）：门锁/灯这类设备事件 + 提醒念过的几句。
    # 以前这里是「最近的记忆 + 最近的打印」，那更像「我的资料」，不是「家里的事」。
    recent_events = []
    try:
        store = assistant_obj.clarifier.store
        recent_events = store.recent_events(6)
    except Exception as exc:
        print("⚠️ 最近事件读取失败：%s" % exc)

    # 库存（D103）：食材 + 日用品，一次采购/一次补货变成一张有期限的表，
    # 按「该处理的日子」从近到远。剩余天数在这里算，前端只管显示。
    stock_rows = []
    list_stock = getattr(assistant_obj.items, "list_stock", None)
    if callable(list_stock):
        try:
            for row in list_stock(60):
                stock_rows.append({
                    "id": row.get("id"),
                    "name": row.get("name") or "",
                    "spec": row.get("spec") or "",
                    "kind": row.get("kind") or "food",
                    "category": row.get("category") or "",
                    "storage": row.get("storage") or "",
                    "keep_text": life.display_range(
                        row.get("keep_from"), row.get("expiry_date"),
                    ),
                    "expiry_date": row.get("expiry_date") or "",
                    "days_left": life.days_left(row.get("expiry_date")),
                    "action": row.get("action") or "",
                })
        except Exception as exc:
            print("⚠️ 库存读取失败：%s" % exc)

    data = {
        "ok": True,
        "space_id": space.id,
        "at": now.isoformat(timespec="seconds"),
        "today": {
            "tasks": [
                {
                    "id": task.get("id"),
                    "title": task.get("title") or "",
                    "type": task.get("type") or "custom",
                    "mode": task.get("mode") or "timely",
                    "recur": task.get("recur") or "",
                    "due_at": task.get("due_at") or "",
                    "days_left": task.get("days_left"),
                }
                for task in due_tasks
            ],
            "items": [
                {
                    "id": item.get("id"),
                    "name": item.get("name") or "",
                    "expiry_date": item.get("expiry_date") or "",
                    "days_left": item.get("days_left"),
                }
                for item in due_items
            ],
            "done": done_today[:5],
        },
        "home": home_snapshot(assistant_obj),
        "printer": assistant_obj.printer_status() if hasattr(assistant_obj, "printer_status") else {},
        "recent": {"events": recent_events},
        "stock": stock_rows,
        "weather": weather_snapshot(srv),
    }
    with _board_lock:
        _board_cache[space.id] = {"at": time.time(), "rev": rev, "data": data}
    return data


def runtime_sync(srv, data_dir=None, print_dir=None):
    """运行观察（D67）：跑多久、数据占多少、磁盘还剩多少。

    只数空间目录顶层的库、打印目录和思考日志，不去 walk `work/`、`home/`
    —— 那里可能有几百 MB 的 pip 包和模型，走一遍很慢且对判断没帮助。
    """
    data_dir = srv.DATA_DIR if data_dir is None else data_dir
    print_dir = srv.PRINT_FILES_DIR if print_dir is None else print_dir
    core_bytes = 0
    for name in ("memory.db", "items.db", "tasks.db", "facts.db",
                 "agent.db", "push.db", "prints.db", "dialogue.db",
                 "thinking.jsonl", "usage.jsonl", "distill_state.json",
                 "profile_mine_state.json"):
        path = os.path.join(data_dir, name)
        try:
            core_bytes += os.path.getsize(path)
        except OSError:
            pass
    print_files = 0
    print_bytes = 0
    try:
        for entry in os.scandir(print_dir):
            if entry.is_file(follow_symlinks=False):
                print_files += 1
                print_bytes += entry.stat().st_size
    except OSError:
        pass
    try:
        usage = shutil.disk_usage(data_dir)
        total, free = usage.total, usage.free
    except OSError:
        total = free = 0
    return {
        "uptime_seconds": int(time.time() - srv.started_at) if srv.started_at else 0,
        "core_mb": round(core_bytes / 1048576, 1),
        "print_files": print_files,
        "print_mb": round(print_bytes / 1048576, 1),
        "disk_total_gb": round(total / 1073741824, 1),
        "disk_free_gb": round(free / 1073741824, 1),
    }


# ---------- 数据账本 / 一键导出（D159）----------
# 「数据不出门」里能自证的那一半：存了什么、向外发了几次。多空间时只报当前空间。

# 这几条是架构事实，不是统计出来的：写死是因为它们的可信度来自「代码里就在本地做」，
# 而不是来自一次读数。改这里之前先改代码。
_NEVER_LEAVES = [
    ("原始录音", "识别完即丢，不落盘"),
    ("声纹 embedding", "只在本机库里比，不存原始录音"),
    ("数据库文件", "记忆/物品/任务/事实/文档都在数据卷里"),
    ("照片", "看图只在内存用一次，不进记忆"),
]
_LEAVES = [
    ("问题文本", "发给 LLM 组织回答"),
    ("检索命中的片段", "比如某条户号、某段说明书原文"),
    ("天气 / 搜索关键词", "查天气、上网查的时候发出"),
]


def ledger_sync(srv, space):
    """本地存了什么 + 这一阵向外发了几次。"""
    assistant = space.assistant
    store = getattr(getattr(assistant, "clarifier", None), "store", None)

    rows = []

    def add(key, label, fn):
        if not callable(fn):
            return
        try:
            value = int(fn() or 0)
        except Exception:
            value = None
        rows.append({"key": key, "label": label, "count": value})

    add("memories", "记忆", getattr(assistant.memory, "count", None))
    add("items", "物品", getattr(assistant.items, "count", None))
    add("tasks", "任务 / 提醒", getattr(assistant.tasks, "count", None))
    add("facts", "事实（户号 / 地址 / 品牌…）",
        getattr(assistant.facts, "count", None))
    if store is not None:
        add("entities", "实体（家里有哪些东西和人）",
            lambda: len(store.list_entities() or []))
        add("events", "事件流水（门锁 / 提醒）",
            getattr(store, "count_events", None))
    add("dialogue", "对话原文（会自动过期）",
        getattr(assistant.dialogue, "count", None))
    # DocService 没有 count，真正记账的是它包着的 store
    docs_store = getattr(getattr(assistant, "docs", None), "store", None)
    add("docs", "知识库文档", getattr(docs_store, "count", None))
    printer = space.print_store
    add("prints", "打印记录", getattr(printer, "count", None))
    # 声纹库是进程级的，只服务默认空间（D110 的网页入口也只做默认空间）
    if space.id == srv.DEFAULT_SPACE_ID:
        add("speakers", "登记过声音的人", getattr(srv.speakers, "count", None))

    try:
        usage = usage_log.summary(30)
    except Exception:
        usage = {}
    hosts = [
        {"host": row.get("host") or "", "calls": row.get("calls") or 0,
         "tokens": row.get("total") or 0}
        for row in (usage.get("hosts") or [])
    ]
    return {
        "ok": True,
        "version": srv.config.APP_VERSION,
        "space_id": space.id,
        "stored": rows,
        "runtime": runtime_sync(srv, space.dir, space.print_dir),
        "outbound": {
            "days": usage.get("days_window") or 30,
            "calls": usage.get("calls") or 0,
            "tokens": usage.get("total") or 0,
            "today_calls": (usage.get("today") or {}).get("calls") or 0,
            "hosts": hosts,
            "cost": usage.get("cost"),
            "priced": bool((usage.get("price") or {}).get("priced")),
            "currency": (usage.get("price") or {}).get("currency") or "元",
        },
        "never_leaves": [{"what": what, "why": why}
                         for what, why in _NEVER_LEAVES],
        "leaves": [{"what": what, "when": when}
                   for what, when in _LEAVES],
    }


# 导出包里放哪些库：用户自己的数据全在里面；push.db 是订阅端点，也算用户的。
_EXPORT_DB_KEYS = ("memory", "items", "tasks", "facts", "agent", "prints",
                   "dialogue", "speakers", "docs", "push")


def _snapshot_db(src, dst):
    """用 sqlite 的 backup 出一份一致快照（直接拷文件可能拿到半个事务）。"""
    source = sqlite3.connect(src, timeout=10)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def export_sync(space):
    """把当前空间的库 + 文档原件打成一个 zip，返回 (临时目录, 文件名)。

    打印原件不进包（几百 MB 的图片/PDF），用户要的话从打印目录单独取；
    zip 落在临时目录里，响应发完由 BackgroundTask 整个删掉。
    """
    paths = space_paths(space.id)
    folder = tempfile.mkdtemp(prefix="xiaoma-export-")
    stamp = time.strftime("%Y%m%d-%H%M")
    name = "xiaoma-export-%s-%s.zip" % (space.id, stamp)
    zpath = os.path.join(folder, name)

    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for key in _EXPORT_DB_KEYS:
            src = paths.get(key)
            if not src or not os.path.exists(src):
                continue
            snap = os.path.join(folder, "snap-%s.db" % key)
            try:
                _snapshot_db(src, snap)
            except (sqlite3.Error, OSError):
                continue          # 单个库坏了不该让整包失败
            zf.write(snap, "db/%s.db" % key)
            try:
                os.remove(snap)
            except OSError:
                pass
        docs_dir = paths.get("docs_dir")
        if docs_dir and os.path.isdir(docs_dir):
            for root, _dirs, files in os.walk(docs_dir):
                for fname in files:
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, docs_dir)
                    zf.write(full, os.path.join("docs", rel))

        zf.writestr(
            "README.txt",
            "小马数据导出（版本 %s，空间 %s）\n\n"
            "db/    每个库的一致快照（SQLite，可直接用 sqlite3 打开）\n"
            "docs/  知识库里的原件（说明书、保修单）\n\n"
            "没有放进来的：原始录音（本来就不存）、声纹原始音频（只存向量）、\n"
            "打印原件（体积大，在打印目录里单独取）。\n"
            % (_version_text(), space.id),
        )
    return folder, name


def _version_text():
    try:
        from config import APP_VERSION
        return APP_VERSION
    except Exception:
        return "dev"


def lunar_text(day):
    """待机屏那一行农历：「农历十月十四」+ 节气/节日（有才加）。

    屏幕只有一行位置，所以由服务端拼好；缺 cnlunar 时返回空串，固件不显示这一行，
    而不是显示一个猜的日子。
    """
    try:
        from agent import lunar as lunar_mod
        if not lunar_mod.available():
            return ""
        info = lunar_mod.day_info(day)
        month = ("闰" if info.get("leap") else "") + (info.get("month_text") or "")
        text = "农历" + month + (info.get("day_text") or "")
        note = info.get("term") or ""
        if not note and info.get("festivals"):
            note = info["festivals"][0]
        if note:
            text += " · " + note
        return text
    except Exception as exc:
        print("⚠️ 待机屏农历计算失败：%s" % exc)
        return ""


def display_sync(srv, space):
    """设备待机屏（320×240）要的几行字：天气 + 今天最急的两件事。

    不返回网页看板那一整包（设备、打印机、最近记忆）——屏幕放不下，也少泄露。
    """
    now = datetime.now()
    weather = weather_snapshot(srv)
    day = ((weather.get("days") or [{}])[0]) if weather.get("ok") else {}
    current = weather.get("now") or {}
    slim_weather = {
        "ok": bool(weather.get("ok")),
        "city": weather.get("city") or "",
        "sky": current.get("sky") or day.get("sky") or "",
        "temp": current.get("temp"),
        "feels": current.get("feels"),
        # 风向和风级分开取，缺哪个就少哪段，不拼「None」
        "wind": " ".join(
            str(part) for part in (current.get("wind_dir"), current.get("wind_level"))
            if part
        ),
        "high": day.get("high"),
        "low": day.get("low"),
    }

    entries = []
    assistant_obj = space.assistant
    try:
        for task in assistant_obj.tasks.get_due(days=0):
            entries.append({
                "kind": "task",
                "title": task.get("title") or "提醒",
                "days_left": task.get("days_left"),
                "due_at": task.get("due_at") or "",
            })
    except Exception as exc:
        print("⚠️ 待机屏任务读取失败：%s" % exc)
    try:
        for item in assistant_obj.items.get_due(days=0):
            entries.append({
                "kind": "item",
                # 待机屏也分食材/日用品：牙刷不该写「到期」
                "item_kind": item.get("kind") or "",
                "title": item.get("name") or "物品",
                "days_left": item.get("days_left"),
                "due_at": item.get("expiry_date") or "",
            })
    except Exception as exc:
        print("⚠️ 待机屏物品读取失败：%s" % exc)

    def when_text(entry):
        left = entry.get("days_left")
        if left is None:
            return ""
        if left < 0:
            return ("超了 %d 天" % -left) if entry.get("item_kind") == "supply" \
                else ("逾期 %d 天" % -left)
        if left == 0:
            due = str(entry.get("due_at") or "")
            if entry.get("kind") == "task" and "T" in due:
                return "今天 %s" % due.split("T", 1)[1][:5]
            return "今天该换" if entry.get("item_kind") == "supply" else "今天到期"
        return "%d 天后" % left

    def has_time(entry):
        return entry.get("kind") == "task" and "T" in str(entry.get("due_at") or "")

    # 逾期越久越靠前；同一天里带具体时刻的（「今天 09:00」）排在只有日期的前面
    entries.sort(key=lambda entry: (
        entry.get("days_left") is None,
        entry.get("days_left") or 0,
        0 if has_time(entry) else 1,
        entry.get("due_at") or "",
    ))
    # 屏幕只放得下两条；剩下的用「还有 N 件」交代，别让用户以为只有这两件
    items = [{
        "kind": entry["kind"],
        "title": entry["title"],
        "when": when_text(entry),
    } for entry in entries[:2]]
    return {
        "ok": True,
        "at": now.isoformat(timespec="seconds"),
        "lunar": lunar_text(now),
        "weather": slim_weather,
        "today": {"count": len(entries), "items": items},
    }
