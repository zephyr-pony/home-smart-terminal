"""会话路由（从 server.py 拆出来：只加 srv. 前缀，逻辑没动）。

对话类的四个入口：网页文字 `/api/chat`、网页录音 `/api/voice`、设备 `ask_xiaoma`
用的 `/api/ask`、和小智兼容的 `/v1/chat/completions`。它们共用下面这些模块级
helper（`_synthesize` / `_slim_memories` / `_handle_voice_sync` …），所以一律走
`srv.` 读——tests 里 `monkeypatch.setattr(server, "_synthesize", ...)` 才照常生效。
"""

import asyncio
import json
import os
import secrets
import time
import traceback
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse


def build(srv):
    router = APIRouter()

    @router.post("/api/ask")
    async def api_ask(req: srv.AskRequest,
                      space: srv.Space = Depends(srv.current_space),
                      _auth=Depends(srv.require_api_token)):
        """整句交给 Agent（设备端 ask_xiaoma 工具的后端）。

        client_id 决定多轮上下文与待澄清动作的归属，设备应传稳定的设备 ID。
        """
        if space.assistant is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")
        client_id = req.client_id or "xiaozhi"
        try:
            result = await asyncio.to_thread(
                space.assistant.process_text, req.text, client_id
            )
        except Exception as exc:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"处理失败: {exc}")

        payload = {
            "ok": True,
            "type": result.get("type", "chat"),
            "reply": result.get("reply", ""),
            "summary": result.get("summary", ""),
            "used_tools": result.get("used_tools", []),
            "domain": result.get("domain", "chat"),
            "action": result.get("action", "chat"),
            "pending_action": result.get("pending_action"),
        }
        if req.want_audio:
            payload["audio"] = await srv._synthesize(result.get("reply", ""))
        return payload

    @router.post("/v1/chat/completions")
    async def api_chat_completions(req: srv.ChatCompletionRequest,
                                   _auth=Depends(srv.require_api_token)):
        """OpenAI 兼容入口：让 xiaozhi-server 把整轮对话直接交给家里的 Agent。

        语音终端那边只做 VAD/ASR/TTS，理解和工具调用全在这里，避免两套 agent。
        """
        if srv.assistant is None:
            raise HTTPException(status_code=503, detail="服务尚未就绪")

        message = srv._last_user_message(req.messages)
        text, images = srv._user_text_and_images(message)

        created = int(time.time())
        completion_id = "chatcmpl-" + secrets.token_hex(8)
        model = req.model or "xiaoma"

        # 看图：摄像头拍完把图传到小智的 vision 端点，那边再转到这里。
        # 照片只在这一句里用一次，不落盘、不进记忆，也不走 agent（不是一次对话）。
        if images:
            reply = await asyncio.to_thread(
                srv.assistant.describe_image,
                text or "看看画面里有什么",
                images,
                client_id="xiaozhi",
            )
            if req.stream:
                return StreamingResponse(
                    srv._chat_completion_reply(reply, completion_id, created, model),
                    media_type="text/event-stream",
                )
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": len(text), "completion_tokens": len(reply),
                          "total_tokens": len(text) + len(reply)},
            }

        if not text:
            raise HTTPException(status_code=400, detail="messages 里没有用户文本")

        # 有摄像头才让模型用 camera_look；没摄像头就别让它说「我看到了」。
        # 名字要用请求里给的那个（小智会把点换成下划线），否则它认不出这次调用。
        camera_tool = srv._camera_tool_name(req.tools)
        device_camera = camera_tool is not None
        # 服务端插件（结束会话）：模型能调，执行在服务端，我们只转交
        extra_tools = srv._passthrough_tools(req.tools)

        if req.stream:
            # 先把 head 发出去，再在后台线程跑 agent loop，按 delta 实时下发，
            # 让语音端第一句就能开始合成。
            return StreamingResponse(
                srv._chat_completion_stream(
                    text, completion_id, created, model, device_camera, camera_tool,
                    extra_tools=extra_tools,
                ),
                media_type="text/event-stream",
            )

        try:
            result = await asyncio.to_thread(
                srv.assistant.process_text, text, "xiaozhi",
                device_camera=device_camera, extra_tools=extra_tools,
            )
        except Exception as exc:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"处理失败: {exc}")

        # 要看东西：不生成回复，回一个 tool_calls 让 xiaozhi 驱动设备拍照
        device_call = result.get("device_call")
        if device_call:
            arguments = json.dumps(device_call.get("arguments") or {},
                                   ensure_ascii=False)
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_" + secrets.token_hex(8),
                            "type": "function",
                            "function": {
                                "name": srv._device_call_name(device_call, camera_tool),
                                "arguments": arguments,
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }],
                "usage": {"prompt_tokens": len(text), "completion_tokens": 0,
                          "total_tokens": len(text)},
            }

        reply = result.get("reply", "") or ""

        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": len(text), "completion_tokens": len(reply),
                      "total_tokens": len(text) + len(reply)},
        }

    @router.post("/api/chat")
    async def api_chat(req: srv.ChatRequest,
                       space: srv.Space = Depends(srv.current_space),
                       _auth=Depends(srv.require_api_token)):
        if not req.text.strip():
            raise HTTPException(status_code=400, detail="text 不能为空")

        attachment = None
        if req.file_id:
            attachment = srv._get_print_file(
                req.file_id, req.client_id, store=space.print_store
            )
            if attachment is None:
                raise HTTPException(status_code=400, detail="文件已过期，请重新上传")

        try:
            # 编排是同步阻塞（memory 检索 + LLM 调用），丢线程池避免卡事件循环
            result = await asyncio.to_thread(
                space.assistant.process_text, req.text, req.client_id,
                task_id=req.task_id, item_id=req.item_id, attachment=attachment,
                # 网页文字聊天是唯一能和子任务一起「等」的入口（D89）：网页录音和
                # 设备语音都不给，那几十秒里用户听不到任何声音。
                allow_subagent=True,
            )
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"处理失败: {e}")

        return {
            "type": result.get("type", "chat"),
            "reply": result.get("reply", ""),
            "summary": result.get("summary", ""),
            "memories": srv._slim_memories(result.get("memories", [])),
            "text": req.text,
            # 语音按需（D115）：合成要 1-2 秒，而网页只有点播放才听。要语音的调用方
            # 显式传 want_audio，或者自己走 /api/tts。
            "audio": (await srv._synthesize(result.get("reply", "")))
            if req.want_audio else "",
            "used_tools": result.get("used_tools", []),
            "domain": result.get("domain", "chat"),
            "action": result.get("action", "chat"),
            "pending_action": result.get("pending_action"),
        }

    @router.post("/api/voice")
    async def api_voice(file: UploadFile = File(...), client_id: str = Form(""),
                        task_id: Optional[int] = Form(None),
                        item_id: Optional[int] = Form(None),
                        space: srv.Space = Depends(srv.current_space),
                        _auth=Depends(srv.require_api_token)):
        if srv.stt is None:
            raise HTTPException(
                status_code=503, detail="语音识别未启用（STT_ENABLED=0）"
            )
        if len(client_id) > srv.MAX_CLIENT_ID_CHARS:
            raise HTTPException(status_code=422, detail="client_id 过长")
        if task_id is not None and task_id < 0:
            raise HTTPException(status_code=422, detail="task_id 无效")
        if item_id is not None and item_id < 0:
            raise HTTPException(status_code=422, detail="item_id 无效")
        if not file.filename or not file.filename.lower().endswith(".wav"):
            raise HTTPException(status_code=400, detail="仅支持 WAV 音频")

        ext = ".wav"
        tmp_path = None
        try:
            tmp_path = await srv._save_upload(file, ext)
            async with srv.stt_lock:
                result = await asyncio.to_thread(
                    srv._handle_voice_sync, tmp_path, client_id, task_id,
                    space.assistant, item_id,
                )
        except HTTPException:
            raise
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"处理失败: {e}")
        finally:
            await file.close()
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        return {
            "type": result.get("type", "empty"),
            "reply": result.get("reply", ""),
            "summary": result.get("summary", ""),
            "memories": srv._slim_memories(result.get("memories", [])),
            "text": result.get("text", ""),
            "audio": await srv._synthesize(result.get("reply", "")),
            "used_tools": result.get("used_tools", []),
            "domain": result.get("domain", "chat"),
            "action": result.get("action", "chat"),
            "pending_action": result.get("pending_action"),
        }

    return router
