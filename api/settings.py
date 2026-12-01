"""settings 路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

`build(srv)` 里的 srv 就是 server 模块本身：`python server.py` 时它叫
`__main__`、uvicorn 时叫 `server`，两种启动方式都要读到同一份状态，
而 tests 里 `monkeypatch.setattr(server, "assistant", ...)` 也才照常生效。
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field


def build(srv):
    router = APIRouter()

    class ConfigUpdate(BaseModel):
        values: dict


    class PushKeys(BaseModel):
        p256dh: str = Field(min_length=1, max_length=500)
        auth: str = Field(min_length=1, max_length=500)


    class PushSubscribeRequest(BaseModel):
        endpoint: str = Field(min_length=10, max_length=2000)
        keys: PushKeys
        user_agent: str = Field(default="", max_length=300)


    class PushEndpointRequest(BaseModel):
        endpoint: str = Field(min_length=10, max_length=2000)


    class PushNotifyRequest(BaseModel):
        """普通通知（不是提醒）：标题可省，正文必填。"""
        body: str = Field(default="", max_length=500)
        title: str = Field(default="", max_length=40)
        tag: str = Field(default="", max_length=40)


    @router.get("/api/config")
    async def api_config(_auth=Depends(srv.require_api_token)):
        return {"ok": True, **srv._safe_config()}


    @router.patch("/api/config")
    async def api_config_update(req: ConfigUpdate, _auth=Depends(srv.require_api_token)):
        updates = {}
        for key, value in req.values.items():
            try:
                updates[key] = srv._coerce_config_value(key, value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        if not updates:
            raise HTTPException(status_code=400, detail="没有可更新的配置")

        await asyncio.to_thread(srv._update_env, updates)
        return {
            "ok": True,
            "restart_required": True,
            "updated": sorted(updates),
        }


    @router.get("/api/push/key")
    async def api_push_key(_auth=Depends(srv.require_api_token)):
        """下发前端订阅用的公钥；私钥永不出现在响应里。"""
        enabled = bool(
            srv.PUSH_ENABLED and srv.VAPID_PUBLIC_KEY and srv.push_sender is not None
            and srv.push_sender.available
        )
        return {
            "ok": True,
            "enabled": enabled,
            "publicKey": srv.VAPID_PUBLIC_KEY if enabled else "",
        }


    @router.post("/api/push/subscribe")
    async def api_push_subscribe(req: PushSubscribeRequest, _auth=Depends(srv.require_api_token)):
        if srv.push_store is None:
            raise HTTPException(status_code=503, detail="推送存储未初始化")
        if not req.endpoint.startswith("https://"):
            raise HTTPException(status_code=400, detail="endpoint 必须是 https 地址")
        try:
            await asyncio.to_thread(
                srv.push_store.save,
                req.endpoint,
                req.keys.p256dh,
                req.keys.auth,
                req.user_agent,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        total = await asyncio.to_thread(srv.push_store.count_active)
        return {"ok": True, "subscriptions": total}


    @router.post("/api/push/unsubscribe")
    async def api_push_unsubscribe(req: PushEndpointRequest, _auth=Depends(srv.require_api_token)):
        if srv.push_store is None:
            raise HTTPException(status_code=503, detail="推送存储未初始化")
        removed = await asyncio.to_thread(srv.push_store.remove, req.endpoint)
        total = await asyncio.to_thread(srv.push_store.count_active)
        return {"ok": True, "removed": removed, "subscriptions": total}


    @router.post("/api/push/notify")
    async def api_push_notify(req: PushNotifyRequest, _auth=Depends(srv.require_api_token)):
        """推一条普通通知（不是提醒）：本机自检、备份失败这类要让人知道的事。

        和 /api/push/test 的区别：文案由调用方给，标题也是；不带任务绑定，
        点了只打开首页。D90 的 update 脚本就靠它报错。
        """
        body = (req.body or "").strip()
        if not body:
            raise HTTPException(status_code=400, detail="body 不能为空")
        if srv.push_sender is None or not srv.push_sender.available:
            raise HTTPException(status_code=503, detail="服务端未配置推送密钥")
        title = (req.title or "小马").strip()[:40] or "小马"
        sent, removed, failed = await srv._send_push(
            body[:500], {"tag": (req.tag or "xiaoma-alert")[:40]}, title=title,
        )
        return {"ok": sent > 0, "sent": sent, "removed": removed, "failed": failed}


    @router.post("/api/push/test")
    async def api_push_test(_auth=Depends(srv.require_api_token)):
        if srv.push_sender is None or not srv.push_sender.available:
            raise HTTPException(status_code=503, detail="服务端未配置推送密钥")
        sent, removed, failed = await srv._send_push("推送测试：这是一条来自小马的提醒", {
            "type": "reminder",
            "tag": "push-test",
        })
        total = await asyncio.to_thread(srv.push_store.count_active)
        if sent:
            detail = "已发送 %d 台" % sent
        elif failed:
            detail = "有 %d 台推送失败：服务端连不上推送服务或密钥不对" % failed
        elif removed:
            detail = "订阅已失效并清理，请重新开启通知"
        elif not total:
            detail = "没有可用的订阅，请先开启通知"
        else:
            detail = "没有可用的订阅"
        return {
            "ok": sent > 0,
            "sent": sent,
            "removed": removed,
            "failed": failed,
            "subscriptions": total,
            "detail": detail,
        }

    return router
