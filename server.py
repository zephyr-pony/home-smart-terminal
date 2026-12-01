"""家庭智能终端 - FastAPI 服务端（阶段 2 + 阶段 3 物品提醒）

提供：
- POST /api/voice  语音文件 → 识别+理解+回答（返回 mp3 音频 base64）
- POST /api/chat   文字 → 理解+回答（返回 mp3 音频 base64）
- GET  /api/status 健康检查（含 due_items 到期物品提醒）
- GET  /api/events SSE 事件流（主动推送到期提醒）
- GET  /           静态 Web 客户端（static/index.html）

启动：python server.py  （或 uvicorn server:app --host 0.0.0.0 --port 8000）
"""
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import traceback
import uuid
import wave
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Optional

import config
from fastapi import (
    FastAPI, UploadFile, File, Form, HTTPException, Header, Depends, Request,
    WebSocket,
)
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import (
    API_TOKEN,
    DATA_DIR,
    DEVICE_ASR_MODEL_DIR,
    DEVICE_ASR_THREADS,
    DEVICE_STUB_TEXT,
    DEVICE_TOKEN,
    DEVICE_VAD_MODEL,
    DEVICE_VAD_SILENCE_MS,
    DEVICE_SPEAKER_MODEL,
    DEVICE_SPEAKER_THRESHOLD,
    DEVICE_STREAM_REPLY,
    DEVICE_WAKE_ACK,
    DEVICE_WAKE_WORDS,
    DEVICE_WS_URL,
    DIALOGUE_ENABLED,
    DIALOGUE_KEEP_DAYS,
    DISPLAY_TOKEN,
    HOME_SCAN_SECONDS,
    MAX_AUDIO_SECONDS,
    MAX_CLIENT_ID_CHARS,
    MAX_TEXT_CHARS,
    MAX_UPLOAD_BYTES,
    MCP_TOKEN,
    MEMORY_DISTILL_CHECK_SECONDS,
    MEMORY_DISTILL_ENABLED,
    MEMORY_DISTILL_HOUR,
    MEMORY_DISTILL_INTERVAL_HOURS,
    MEMORY_DISTILL_MAX_GROUPS,
    MEMORY_DISTILL_SUMMARY_CHARS,
    MEMORY_DISTILL_THRESHOLD,
    PRINTER_MAX_PAGES,
    PRINTER_NAME,
    PRINTER_SERVER,
    PRINT_FILES_DIR,
    PROFILE_MINING_ENABLED,
    PUSH_ENABLED,
    PUSH_MAX_FAILURES,
    PUSH_TTL_SECONDS,
    REMINDER_COOLDOWN_HOURS,
    REMINDER_DAYS,
    REMINDER_INTERVAL_SECONDS,
    SERVER_HOST,
    SERVER_PORT,
    SOFT_FALLBACK_ROOM,
    SOFT_REMINDER_LAST_HOUR,
    SOFT_REMINDER_LAST_MINUTE,
    SPEAKERS_DB_PATH,
    STT_ENABLED,
    VAPID_PRIVATE_KEY,
    VAPID_PUBLIC_KEY,
    VAPID_SUBJECT,
)
from agent import wording
from agent import thinking
from agent import usage as usage_log
from agent.dates import parse_date_text
from agent.distill import MemoryDistiller, distillation_due
from agent.profile_miner import ProfileMiner
from adapters.printer import (
    SUPPORTED_EXTENSIONS, PrintError, kind_of, office_available, pdf_page_count,
    validate_file,
)
from assistant import Assistant
from adapters.home_ws import run_event_stream
from adapters.mcp_endpoint import MCPEndpoint
from adapters import opus_codec
from adapters import device_audio
from adapters import device_vad
from adapters.device_asr import SenseVoiceASR
from adapters.device_speaker import SpeakerEmbedder
from domain.speakers import Speakers
from adapters.device_ws import DeviceSession, ota_payload
from domain.push import PushStore
from domain.prints import PrintStore, STATUSES as PRINT_STATUSES
from domain.space import (
    DEFAULT_SPACE_ID, ensure_space, list_spaces, normalize_space_id, space_paths,
)
from push_sender import WebPushSender
from stt import STT
from llm import LLM, build_decision_llm
from memory import Memory
from items import Items
from tts import TTS


# ---------- 启动前的安全检查 ----------

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")


def _check_exposure(host=None, token=None):
    """监听非本机又没设 API_TOKEN 时拒绝启动。

    默认 127.0.0.1 不会被拦；一旦为了局域网把 SERVER_HOST 改成 0.0.0.0，
    必须同时设 Token——否则记忆、任务、删除接口对同网段所有人开放。
    """
    host = (SERVER_HOST if host is None else host) or ""
    token = API_TOKEN if token is None else token
    if token:
        return
    if host.strip().lower() in _LOOPBACK_HOSTS:
        return
    raise RuntimeError(
        "SERVER_HOST=%s 且 API_TOKEN 为空：这会把家庭记忆和任务接口暴露给"
        "同网段所有人。请在 .env 设置 API_TOKEN，或改回 127.0.0.1。" % host
    )


# ---------- 访问日志脱敏 ----------
# 小智的 MCP 接入点只能用查询参数带 token（上游就是这么连的），uvicorn 的
# 访问日志会原样打印完整 URL。日志被贴到 issue 里就等于泄露 token，落地前抹掉。

_TOKEN_IN_QUERY_RE = re.compile(
    r"((?:[?&;]|^)(?:token|access_token|key)=)[^&\s\"']+", re.I
)


class _TokenRedactingFilter(logging.Filter):
    @staticmethod
    def _clean(value):
        if not isinstance(value, str):
            return value
        return _TOKEN_IN_QUERY_RE.sub(r"\1***", value)

    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: self._clean(v) for k, v in record.args.items()}
        if isinstance(record.msg, str):
            record.msg = self._clean(record.msg)
        return True


def _install_log_redaction():
    # 两个都要挂：HTTP 请求走 `uvicorn.access`，但 WebSocket 握手（MCP 接入点就靠它）
    # 是 `uvicorn.error` 打的 `%s - "WebSocket %s" [accepted]`，只挂 access 会漏掉
    # `?token=`，容器日志里就是明文。
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _TokenRedactingFilter) for f in logger.filters):
            logger.addFilter(_TokenRedactingFilter())


_install_log_redaction()


# ---------- 全局单例（lifespan 中初始化，避免 import 即加载模型） ----------
stt: STT = None
tts: TTS = None
assistant: Assistant = None

# Web Push：push_store 存订阅，push_sender 负责真正发推（lifespan 里建）
push_store: PushStore = None
push_sender: WebPushSender = None

# 记忆蒸馏（D60）：lifespan 里建，后台循环按深夜/阈值触发
distiller: MemoryDistiller = None

# 夜间画像提炼（D84）：和蒸馏同一班车，产物只进 proposals 等用户点头
profile_miner: ProfileMiner = None

# 待打印文件（D61/D65）：元数据在 prints.db，文件在 PRINT_FILES_DIR（卷里）。
# 重启后记录和文件都还在，「再打一份」不用重传；过期由 `_purge_print_files` 清。
print_store = None

# 空间路由（D71）：默认空间沿用模块里的 `assistant` / `print_store`（启动时建好的那套，
# 测试也靠 monkeypatch 这几个名字），其它空间按需建一套，互不共享库文件。
# 只做「手动路由」：请求带 X-Space-Id 就落到那个空间，不带就是 default。
# 谁该用哪个空间（声纹/设备归属）还没接，别在这里猜。
MAX_SPACES = 16
_space_assistants = {}
_space_lock = threading.Lock()
_shared_llm = None
_shared_decision_llm = None


class Space:
    """一次请求落在哪个空间（D71）。

    默认空间绕回模块级变量：升级前就是那一套，测试也靠 monkeypatch 注入假实现；
    其它空间用 `assistant.print_store` / `print_files_dir`，各空间一套文件。
    """

    def __init__(self, space_id, assistant_obj, paths):
        self.id = space_id
        self.assistant = assistant_obj
        self.dir = paths["dir"]

    @property
    def print_store(self):
        if self.id == DEFAULT_SPACE_ID:
            return print_store
        return getattr(self.assistant, "print_store", None)

    @property
    def print_dir(self):
        if self.id == DEFAULT_SPACE_ID:
            return PRINT_FILES_DIR
        return getattr(self.assistant, "print_files_dir", PRINT_FILES_DIR)


def _build_space_assistant(space_id, paths):
    """新空间的一套 store；测试会替换这个函数，别在别处硬编码构造。"""
    store = PrintStore(path=paths["prints"])
    store.prune()
    return Assistant(
        llm=_shared_llm or LLM(),
        decision_llm=_shared_decision_llm,
        print_store=store,
        space_id=space_id,
    )


def _assistant_for(space_id):
    """返回 (assistant, paths)；新空间第一次访问时创建，之后复用。"""
    if space_id == DEFAULT_SPACE_ID:
        return assistant, space_paths(space_id)
    with _space_lock:
        found = _space_assistants.get(space_id)
        if found is not None:
            return found, space_paths(space_id)
        if len(_space_assistants) >= MAX_SPACES:
            raise HTTPException(
                status_code=409,
                detail="空间数量已达上限（%d），先清理不用的空间" % MAX_SPACES,
            )
        paths = ensure_space(space_id)
        found = _build_space_assistant(space_id, paths)
        _space_assistants[space_id] = found
        print("🗂 空间 %s 已就绪：%s" % (space_id, paths["dir"]), flush=True)
        return found, paths


def current_space(x_space_id: str = Header(default="", alias="X-Space-Id")):
    """按请求头选空间；名字非法直接 400，不静默退回 default（那样会写错库）。"""
    try:
        space_id = normalize_space_id(x_space_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    assistant_obj, paths = _assistant_for(space_id)
    return Space(space_id, assistant_obj, paths)


def _purge_print_files(now=None, store=None):
    """清掉过期文件（默认留 PRINT_KEEP_DAYS 天）。文件没了只留历史记录。"""
    store = print_store if store is None else store
    if store is not None:
        store.prune(now)


def _get_print_file(file_id, client_id="", store=None):
    """取一个待打印文件；不存在/已过期/不属于这个客户端都返回 None。"""
    store = print_store if store is None else store
    if store is None:
        return None
    return store.get(file_id, client_id)


# 到期提醒缓存（提醒循环按 REMINDER_INTERVAL_SECONDS 刷新）
due_items = []
due_tasks = []

# SSE 订阅者队列集合（每个在线客户端一个 asyncio.Queue，提醒循环向其广播）
_subscribers = set()
# 设备通道（小智服务端的提醒桥接器）：单独一组，投递时优先且不合成 mp3。
# 为什么不复用页面订阅：页面要 mp3 自己播，设备走自己的 speak_txt；两条路径的负载不一样。
_device_subscribers = set()
# 自建设备语音（D96）的在线会话：提醒直接走这条 WebSocket，不再经过小智桥。
# 只在事件循环线程里增删（WS handler / 提醒循环都在这个循环里），不用加锁。
device_sessions = set()

# 设备对外地址（`http://host:port`），来自 OTA 请求的 Host 头。
# 为什么不在 WS 里现拼：固件的 WebSocket 客户端发的 Host 不带端口
# （2026-11-30 实测），照它拼拍照地址会落到 80 端口，照片传不上来。
_device_public_bases = {}
_DEVICE_BASE_FILE = os.path.join(DATA_DIR, "device_public.json")


def _load_device_bases():
    """重启后设备不一定马上重新 OTA，地址得留在磁盘上，不然拍照又坏。"""
    try:
        with open(_DEVICE_BASE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return {str(key): str(value) for key, value in data.items() if value}
    except Exception:
        return {}


def _save_device_bases():
    try:
        with open(_DEVICE_BASE_FILE, "w", encoding="utf-8") as fh:
            json.dump(_device_public_bases, fh, ensure_ascii=False)
    except Exception as exc:
        print("⚠️ 记不下设备对外地址：%s" % exc, flush=True)


_device_public_bases = _load_device_bases()

# 因订阅队列满而丢弃的事件次数（丢最旧或补投失败都计入；/api/status 暴露）
dropped_events = 0

# 进程启动时间（lifespan 里写）；/api/status 用它算「跑了多久」
started_at = None

# FunASR 非线程安全：同一时间只允许一个识别请求
stt_lock = asyncio.Semaphore(1)

# 临时音频文件保留目录（关闭时清理）
_tmp_dir = None

# 本地 .env（系统配置页只写白名单字段）
ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
_config_lock = threading.Lock()

CONFIG_FIELDS = {
    "TTS_VOICE": ("str", 1, 100),
    "REMINDER_DAYS": ("int", 0, 30),
    "REMINDER_INTERVAL_SECONDS": ("int", 5, 3600),
    "REMINDER_COOLDOWN_HOURS": ("int", 0, 720),
    "SESSION_CONTEXT_TURNS": ("int", 0, 50),
    "SESSION_CONTEXT_MAX_CHARS": ("int", 0, 2000),
    "PROPOSAL_DEDUPE_SECONDS": ("int", 0, 86400),
    "PENDING_ACTION_TTL_SECONDS": ("int", 60, 86400),
    "DIALOGUE_ENABLED": ("int", 0, 1),
    "DIALOGUE_KEEP_DAYS": ("int", 0, 365),
    "PROFILE_MINING_ENABLED": ("int", 0, 1),
    "WAKE_WORD": ("str", 1, 20),
    "WAKE_ACK_TEXT": ("str", 0, 50),
    # 单价（元 / 百万 token）：填了才把用量折算成钱，0 = 只显示 token
    "LLM_PRICE_INPUT": ("float", 0, 10000),
    "LLM_PRICE_OUTPUT": ("float", 0, 10000),
}


async def require_api_token(authorization: str = Header(default="")):
    if not API_TOKEN:
        return
    scheme, _, supplied = authorization.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(supplied, API_TOKEN):
        raise HTTPException(status_code=401, detail="需要有效的 API Token")


def _coerce_config_value(key, value):
    spec = CONFIG_FIELDS.get(key)
    if spec is None:
        raise ValueError(f"不允许修改 {key}")
    kind, low, high = spec
    if kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是整数")
        if number < low or number > high:
            raise ValueError(f"{key} 必须在 {low}..{high} 之间")
        return number
    if kind == "float":
        # 单价是「元 / 百万 token」，小数很常见（0.5）；写回 .env 时去掉多余的 0
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")
        if number < low or number > high:
            raise ValueError(f"{key} 必须在 {low}..{high} 之间")
        return round(number, 6)

    text = str(value or "").strip()
    if "\n" in text or len(text) < low or len(text) > high:
        raise ValueError(f"{key} 长度必须在 {low}..{high} 之间")
    return text


def _update_env(updates):
    """把白名单配置写回本地 .env，保留注释和其他行。"""
    with _config_lock:
        lines = []
        if os.path.exists(ENV_PATH):
            with open(ENV_PATH, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()

        remaining = dict(updates)
        output = []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in line:
                key = line.split("=", 1)[0].strip()
                if key in remaining:
                    output.append(f"{key}={remaining.pop(key)}")
                    continue
            output.append(line)

        for key, value in remaining.items():
            output.append(f"{key}={value}")

        text = "\n".join(output).rstrip() + "\n"
        tmp_path = ENV_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, ENV_PATH)


def _safe_config():
    return {
        "llm": {
            "model": config.LLM_MODEL,
            "configured": bool(config.LLM_BASE_URL and config.LLM_API_KEY),
        },
        "api_token_enabled": bool(config.API_TOKEN),
        "push": {
            "enabled": bool(config.PUSH_ENABLED and config.VAPID_PRIVATE_KEY),
            "subscriptions": push_store.count_active() if push_store else 0,
        },
        "values": {
            key: getattr(config, key) for key in CONFIG_FIELDS
        },
        "server": {
            "host": config.SERVER_HOST,
            "port": config.SERVER_PORT,
        },
        "db_paths": {
            "memory": config.MEMORY_DB_PATH,
            "items": config.ITEMS_DB_PATH,
            "agent": config.AGENT_DB_PATH,
            "tasks": config.TASKS_DB_PATH,
            "facts": config.FACTS_DB_PATH,
            "dialogue": config.DIALOGUE_DB_PATH,
        },
    }


def _page(rows, limit, offset):
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    return rows[offset:offset + limit], len(rows), limit, offset


def _require_confirm(confirm):
    if not confirm:
        raise HTTPException(status_code=400, detail="需要确认删除")


def _device_snapshot():
    """设备语音链路的在线情况（概览页「设备」一栏用）。

    只给连接数和丢弃计数：不读音频、不碰会话。`dropped_events` 是 SSE 队列满
    时丢掉的提醒条数，非零说明有人收得比发得慢，值得看一眼。

    多终端（D100）：顺手带上位置表，网页上能直接看到「客厅 / 卧室」和在不在线。
    """
    sessions = len(device_sessions)
    online_ids = {
        str(getattr(session, "device_id", "") or "") for session in device_sessions
    }
    rooms = []
    devices = []
    try:
        store = assistant.clarifier.store
        devices = store.list_devices()
        for row in devices:
            row["online"] = row.get("device_id") in online_ids
        rooms = [row.get("room") for row in devices if row.get("room")]
    except Exception:
        devices = []
    return {
        "online": bool(sessions or _device_subscribers),
        "sessions": sessions,          # 自建语音链路上在线的设备数（D96）
        "channels": len(_device_subscribers),  # 回退栈（小智桥）的 SSE 订阅数
        "dropped_events": dropped_events,
        "rooms": rooms,                # 在线终端登记过的房间
        "devices": devices,            # 位置表（含离线过的）
    }


def _stats_sync(space=None):
    """统计当前空间；`space` 为空时按默认空间（提醒循环等内部调用）。"""
    assistant_obj = space.assistant if space is not None else assistant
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
        "due_items": assistant_obj.items.get_due(days=REMINDER_DAYS),
        "due_tasks": assistant_obj.tasks.get_due(days=REMINDER_DAYS),
        "device": _device_snapshot(),
        "runtime": _runtime_sync(
            space.dir if space is not None else DATA_DIR,
            space.print_dir if space is not None else PRINT_FILES_DIR,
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


def _weather_snapshot(force=False):
    """天气快照（结构化）。失败也缓存 60 秒，别让页面每个请求都去打上游。"""
    weather = getattr(assistant, "weather", None)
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


def _home_snapshot(assistant_obj):
    home = getattr(assistant_obj, "home", None)
    snapshot = getattr(home, "snapshot", None)
    if not callable(snapshot):
        return {"configured": False, "devices": []}
    try:
        return snapshot()
    except Exception as exc:
        print("⚠️ 设备快照读取失败：%s" % exc)
        return {"configured": False, "devices": [], "error": "设备读数暂时拿不到"}


def _board_sync(space, force=False):
    """看板数据：今天要办的 + 家里 + 最近 + 天气。"""
    now = datetime.now()
    if not force:
        with _board_lock:
            cached = _board_cache.get(space.id)
        if cached and (time.time() - cached["at"]) < BOARD_CACHE_SECONDS:
            return cached["data"]

    assistant_obj = space.assistant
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

    recent_memories = []
    try:
        for row in assistant_obj.memory.list_all(4):
            recent_memories.append({
                "id": row.get("id"),
                "text": row.get("summary") or row.get("text") or "",
                "time": row.get("time") or "",
            })
    except Exception as exc:
        print("⚠️ 最近记忆读取失败：%s" % exc)

    recent_prints = []
    store = space.print_store
    if store is not None:
        try:
            rows, _total = store.list("", "", 3, 0)
            for row in rows:
                recent_prints.append({
                    "id": row.get("id"),
                    "name": row.get("name") or "文件",
                    "status": row.get("status") or "",
                    "copies": row.get("copies") or 1,
                    "created_at": row.get("created_at"),
                })
        except Exception as exc:
            print("⚠️ 最近打印读取失败：%s" % exc)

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
        "home": _home_snapshot(assistant_obj),
        "printer": assistant_obj.printer_status() if hasattr(assistant_obj, "printer_status") else {},
        "recent": {"memories": recent_memories, "prints": recent_prints},
        "weather": _weather_snapshot(),
    }
    with _board_lock:
        _board_cache[space.id] = {"at": time.time(), "data": data}
    return data


def _audio_duration(path, ext):
    if ext != ".wav":
        raise ValueError("当前服务端只支持 WAV 音频的时长校验")
    try:
        with wave.open(path, "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
            if not rate:
                raise ValueError("音频采样率无效")
            return frames / float(rate)
    except (wave.Error, OSError) as exc:
        raise ValueError("音频格式无效") from exc


def _reminder_text(item):
    """把到期物品转成一句口语化提醒。"""
    name = item.get("name", "物品")
    left = item.get("days_left")
    if left is None:
        return f"提醒：{name} 快到保质期了"
    if left < 0:
        return f"提醒：{name} 已经过期 {-left} 天了"
    if left == 0:
        return f"提醒：{name} 今天到期"
    return f"提醒：{name} 还有 {left} 天过期"


def _task_reminder_text(task):
    """把到期任务转成一句口语化提醒。"""
    title = task.get("title", "任务")
    recur = task.get("recur") or ""
    if recur:
        # 周期任务不用「到期」：它天天到点，说清楚是哪一个周期就行
        label = wording.recur_label(recur, task.get("due_at"))
        return "提醒：%s（%s）" % (title, label) if label else "提醒：%s" % title
    left = task.get("days_left")
    if left is None:
        return f"提醒：{title}"
    if left < 0:
        return f"提醒：{title} 已经过期 {-left} 天了"
    if left == 0:
        return f"提醒：{title} 今天到期"
    return f"提醒：{title} 还有 {left} 天到期"


def _item_reminder_facts(item, soft=False):
    """给模型的提醒事实（只给事实，话由它组织）：物品名、到期日、还剩几天、现在几点。"""
    lines = ["这是物品快到期提醒。", "物品：%s" % (item.get("name") or "物品")]
    expiry = str(item.get("expiry_date") or "")
    if expiry:
        lines.append("到期日：%s" % expiry)
    left = item.get("days_left")
    if left is None:
        pass
    elif left < 0:
        lines.append("已经过期 %d 天" % -left)
    elif left == 0:
        lines.append("今天就到期")
    else:
        lines.append("还有 %d 天到期" % left)
    if soft:
        lines.append("这是白天没机会说的软提醒，现在补一句。")
    lines.append("现在：%s" % datetime.now().strftime("%Y年%m月%d日 %H:%M"))
    return "\n".join(lines)


def _task_reminder_facts(task, soft=False):
    """任务版的事实：标题、到期时间、逾期/剩余天数、周期、现在几点。"""
    lines = ["这是到点提醒。" if not task.get("recur") else "这是周期提醒。"]
    lines.append("事项：%s" % (task.get("title") or "任务"))
    due = str(task.get("due_at") or "")
    if due:
        lines.append("到期：%s" % due)
    recur = task.get("recur") or ""
    if recur:
        label = wording.recur_label(recur, due)
        if label:
            lines.append("周期：%s" % label)
    left = task.get("days_left")
    if left is not None:
        if left < 0:
            lines.append("已经过期 %d 天" % -left)
        elif left == 0:
            lines.append("今天到期")
        else:
            lines.append("还有 %d 天到期" % left)
    if soft:
        lines.append("这是白天没机会说的软提醒，现在补一句。")
    lines.append("现在：%s" % datetime.now().strftime("%Y年%m月%d日 %H:%M"))
    return "\n".join(lines)


async def _broadcast(event, subscribers=None):
    """把事件推给所有 SSE 订阅者；队列满时丢最旧的，保证最新提醒送达。

    丢事件不再静默：计数累加并通过 /api/status 的 dropped_events 暴露。
    subscribers 为空时默认推给网页订阅者。
    """
    global dropped_events
    payload = json.dumps(event, ensure_ascii=False)
    targets = _subscribers if subscribers is None else subscribers
    for queue in list(targets):
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            # 队列满 = 该客户端消费过慢（或已断连但尚未清理）
            dropped_events += 1
            try:
                queue.get_nowait()
                queue.put_nowait(payload)
                print(f"⚠️ SSE 队列满，丢弃最旧事件（累计 {dropped_events} 次）")
            except Exception:
                print(f"⚠️ SSE 队列满且补投失败，事件未送达（累计 {dropped_events} 次）")
                traceback.print_exc()


async def _send_push(text, event, title=None):
    """把一条提醒推给所有有效订阅；失败按 404/410 或失败次数清理。

    title 为空时用「小马提醒」——提醒走这个标题；本机自检/备份失败这类
    普通通知由 /api/push/notify 自己给标题（D90）。
    返回 (sent, removed, failed)，failed 只用于 /api/push/test 的排障提示。
    """
    if push_sender is None or push_store is None or not push_sender.available:
        return 0, 0, 0

    subscriptions = await asyncio.to_thread(push_store.list_active)
    if not subscriptions:
        return 0, 0, 0

    task = event.get("task") or {}
    item = event.get("item") or {}
    payload = {
        "title": title or "小马提醒",
        "body": text,
        "url": "/",
        "tag": event.get("tag") or "xiaoma-reminder",
        # 点通知时要能定位到具体任务（网页端据此把这一轮绑定到那条提醒）
        "kind": "task" if task else ("item" if item else ""),
        "task_id": task.get("id") or 0,
        "task_title": task.get("title") or "",
        "item_id": item.get("id") or 0,
        "item_name": item.get("name") or "",
    }

    async def deliver(subscription):
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(push_sender.send, subscription, payload),
                timeout=15,
            )
        except asyncio.TimeoutError:
            print("⚠️ 推送超时：%s" % subscription.get("endpoint", "")[:60])
            return None

    results = await asyncio.gather(
        *[deliver(sub) for sub in subscriptions], return_exceptions=True
    )

    sent, removed, failed = 0, 0, 0
    for subscription, result in zip(subscriptions, results):
        endpoint = subscription.get("endpoint")
        if isinstance(result, Exception):
            print("⚠️ 推送异常：%s" % result)
            failed += 1
            await asyncio.to_thread(push_store.mark_failure, endpoint, PUSH_MAX_FAILURES)
        elif result is None:
            failed += 1
            await asyncio.to_thread(push_store.mark_failure, endpoint, PUSH_MAX_FAILURES)
        elif result.ok:
            sent += 1
            await asyncio.to_thread(push_store.mark_success, endpoint)
        elif result.gone:
            # 设备已卸载或权限被撤，订阅作废，直接删掉
            removed += 1
            await asyncio.to_thread(push_store.remove, endpoint)
        else:
            failed += 1
            print("⚠️ 推送失败（%s）：%s" % (result.status_code, result.error))
            await asyncio.to_thread(push_store.mark_failure, endpoint, PUSH_MAX_FAILURES)
    return sent, removed, failed


async def _notify(text, event, rooms=None):
    """多端投递：设备、网页、Web Push 各发一条（D91）。

    设备常连不代表人在家——它在客厅等着，你人在外面。以前「同一提醒只走一条」，
    设备在线就把网页和手机都挡掉了，结果是提醒只念给空屋子听（2026-11-29 定改）。
    三个出口各自按「这一端能不能听」降级：

    - 设备在就让它自己念，设备有自己的 TTS，不需要我们合成 mp3；
    - 网页同时拿到这条（看板浮一条、聊天里留一条），但**设备已经念了这一轮就不给
      mp3**，免得同一句话在客厅响两遍；设备不在线时网页接过出声这活，和以前一致；
    - 手机推给所有有效订阅，不看设备在不在。

    `rooms` 只筛**设备**这一路（多终端，D100）：晚间兜底的软提醒只念卧室那台，
    其余（硬提醒、门口事件）不传，所有在线终端都念。指定的房间没有在线终端时
    退回「全部在线终端」，宁可多念一间，也别让提醒没人听见。

    「同一条提醒只发一次」的去重仍由 `claim_due_reminders` 的 `reminded_at` 负责，
    多端只改变「发给几个出口」，不会变成每轮都弹。
    """
    print("🔔 提醒：%s" % text, flush=True)
    # 自建设备语音（D96）：设备连着我们的 WS 就直接念，不用再绕小智桥。
    # 任务/物品提醒顺手把 id 交给会话：下一轮「完成了 / 扔了」才落对地方。
    task = event.get("task") or {}
    item = event.get("item") or {}
    reminder_task_id = task.get("id") or 0
    reminder_task_title = task.get("title") or ""
    reminder_item_id = item.get("id") or 0
    reminder_item_name = item.get("name") or ""
    targets = list(device_sessions)
    wanted = {str(room).strip() for room in (rooms or ()) if str(room or "").strip()}
    if wanted and targets:
        picked = [
            session for session in targets
            if str(getattr(session, "room", "") or "").strip() in wanted
        ]
        if picked:
            targets = picked
        else:
            print("🔔 %s 没有在线终端，改在所有终端播报" % "/".join(sorted(wanted)),
                  flush=True)
    spoke_on_device = False
    for session in targets:
        try:
            await session.speak_reminder(
                text,
                task_id=reminder_task_id, task_title=reminder_task_title,
                item_id=reminder_item_id, item_name=reminder_item_name,
            )
            spoke_on_device = True
        except Exception as exc:
            print("⚠️ 设备播报失败（%s）：%s" % (session.session_id[:8], exc), flush=True)
    spoke_on_device = spoke_on_device or bool(_device_subscribers)
    if _device_subscribers:
        await _broadcast(dict(event, reply=text), _device_subscribers)
    if _subscribers:
        payload = dict(event, reply=text)
        if not spoke_on_device:
            payload["audio"] = await _synthesize(text)
        await _broadcast(payload, _subscribers)
    await _send_push(text, event)


def _soft_window_open(now=None):
    """软提醒的晚间兜底到点了吗（SOFT_REMINDER_LAST_CALL）。

    白天 soft 的只走「聊天里顺口提」，到这个点还没机会说，才按准点提醒发一次，
    免得事情悄悄过期。物品到期也算 soft：它只有一个日期，没有「到点」可言。
    """
    now = now or datetime.now()
    cutoff = now.replace(
        hour=SOFT_REMINDER_LAST_HOUR,
        minute=SOFT_REMINDER_LAST_MINUTE,
        second=0,
        microsecond=0,
    )
    return now >= cutoff


async def _scan_once(now=None):
    """跑一轮到期扫描：刷新缓存，必要时领取并投递。

    单独抽出来是为了可测试——提醒循环只负责节奏和异常兜底。
    """
    global due_items, due_tasks
    now = now or datetime.now()
    soft_open = _soft_window_open(now)
    due_items = await asyncio.to_thread(assistant.items.get_due, days=REMINDER_DAYS)
    due_tasks = await asyncio.to_thread(assistant.tasks.get_due, days=REMINDER_DAYS)
    push_count = 0
    if push_store is not None:
        push_count = await asyncio.to_thread(push_store.count_active)
    if not (_device_subscribers or _subscribers or device_sessions or push_count):
        return 0

    # 软提醒等晚间兜底：白天不领取，就不会在饭桌上突然播报，
    # 也不会把 reminded_at 提前写掉（否则晚上反而提不了）。
    fresh_items = []
    if soft_open:
        fresh_items = await asyncio.to_thread(
            assistant.items.claim_due_reminders,
            REMINDER_DAYS,
            REMINDER_COOLDOWN_HOURS,
            now,
        )
    fresh_tasks = await asyncio.to_thread(
        assistant.tasks.claim_due_reminders,
        REMINDER_DAYS,
        REMINDER_COOLDOWN_HOURS,
        now,
        "timely",
    )
    if soft_open:
        fresh_soft = await asyncio.to_thread(
            assistant.tasks.claim_due_reminders,
            REMINDER_DAYS,
            REMINDER_COOLDOWN_HOURS,
            now,
            "soft",
        )
        fresh_tasks = list(fresh_tasks) + list(fresh_soft)
    delivered = 0
    # 晚间兜底只念卧室（D100）：这时候人一般在卧室，客厅那台念了也是给空屋子听。
    # 物品到期和 soft 任务都算「白天没说、晚上补一句」，硬提醒（timely）不筛房间。
    fallback_rooms = (SOFT_FALLBACK_ROOM,) if SOFT_FALLBACK_ROOM else None
    compose = getattr(assistant, "reminder_sentence", None)
    for item in fresh_items:
        fallback = _reminder_text(item)
        text = fallback
        if compose is not None:
            text = await asyncio.to_thread(
                compose, _item_reminder_facts(item, soft=True), fallback,
                item.get("name"), soft=True,
            )
        await _notify(text, {
            "type": "reminder",
            "item": item,
            "tag": "item-%s" % item.get("id", ""),
        }, rooms=fallback_rooms)
        delivered += 1
    for task in fresh_tasks:
        soft = task.get("mode") == "soft"
        fallback = _task_reminder_text(task)
        text = fallback
        if compose is not None:
            text = await asyncio.to_thread(
                compose, _task_reminder_facts(task, soft=soft), fallback,
                task.get("title"), soft=soft,
            )
        await _notify(text, {
            "type": "reminder",
            "task": task,
            "tag": "task-%s" % task.get("id", ""),
        }, rooms=fallback_rooms if soft else None)
        delivered += 1
    return delivered


async def _has_receivers():
    """有人在收吗：在线设备、在线页面或未停用的 push 订阅。没有就别消耗提醒额度。"""
    if _device_subscribers:
        return True
    if device_sessions:
        return True
    if _subscribers:
        return True
    if push_store is None:
        return False
    count = await asyncio.to_thread(push_store.count_active)
    return bool(count)


async def _scan_home():
    """设备巡检：滤芯余量、故障码、盯住的事件。

    和到期提醒共用「有人在收才发」的规矩：没有在线页面也没有 push 订阅时，
    提醒没法送到人，就不消耗去重额度。
    """
    watcher = getattr(assistant, "home_watch", None)
    if watcher is None:
        return 0
    if not await _has_receivers():
        return 0
    alerts = await asyncio.to_thread(watcher.check)
    for alert in alerts:
        await _notify(alert["text"], {
            "type": "reminder",
            "device": {"kind": alert["kind"], "entity_id": alert["entity_id"]},
            "tag": alert["tag"],
        })
    return len(alerts)


async def home_loop():
    """设备巡检单独跑：门铃/有人停留这类事件等 60 秒就没意义了。

    60 秒的循环留给物品和任务（天级的事情），设备看 HOME_SCAN_SECONDS。
    """
    while True:
        try:
            await _scan_home()
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(HOME_SCAN_SECONDS)


async def _on_home_event(entity_id, new_state, attributes):
    """WS 推来一条关注的事件：去重、冷却、投递都走和轮询同一套判定。

    没有人在收（无在线页面也无 push 订阅）时直接返回，不写去重状态——
    否则额度被消耗掉，而人根本没收到。丢了也不要紧：轮询那边还有 3 分钟
    新鲜度窗口兜着。
    """
    watcher = getattr(assistant, "home_watch", None)
    if watcher is None:
        return
    if not await _has_receivers():
        return
    alert = await asyncio.to_thread(
        watcher.annotate_event,
        entity_id,
        new_state,
        attributes.get("friendly_name") or entity_id,
        attributes,
    )
    if not alert:
        return
    await _notify(alert["text"], {
        "type": "reminder",
        "device": {"kind": alert["kind"], "entity_id": alert["entity_id"]},
        "tag": alert["tag"],
    })


async def reminder_loop():
    """后台提醒循环：扫描到期物品与任务，领取后推给在线页面或 push 订阅。

    只有存在「在线页面或 push 订阅」时才领取——否则没通知到人，
    不应消耗 reminded_at 的去重额度。
    """
    while True:
        try:
            await _scan_once()
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(REMINDER_INTERVAL_SECONDS)


# ---------- 记忆蒸馏（D60）与夜间画像提炼（D84） ----------

_DISTILL_STATE = os.path.join(DATA_DIR, "distill_state.json")
_MINE_STATE = os.path.join(DATA_DIR, "profile_mine_state.json")


def _load_last_distill(path=None):
    try:
        with open(path or _DISTILL_STATE, encoding="utf-8") as fh:
            return datetime.fromisoformat(json.load(fh)["last_run"])
    except Exception:
        return None


def _save_last_distill(when, path=None):
    try:
        target = path or _DISTILL_STATE
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump({"last_run": when.isoformat()}, fh)
    except Exception:
        traceback.print_exc()


async def distill_loop():
    """每天深夜蒸馏一次，记忆超过阈值时补跑（D60）。

    状态存 DATA_DIR 下的小 JSON：重启不该把当天已经跑过的再跑一遍；
    失败也别频繁重试——等下一个检查周期，别把模型额度打满。

    清过期对话、提炼画像候选（D84）挂在这条班车上：都是每天一次、
    都是半夜没人聊天时干、失败了也不该影响回答。
    """
    while True:
        try:
            now = datetime.now()
            if distiller is not None:
                count = await asyncio.to_thread(assistant.memory.count)
                if distillation_due(
                    now, count, _load_last_distill(),
                    hour=MEMORY_DISTILL_HOUR,
                    threshold=MEMORY_DISTILL_THRESHOLD,
                    interval_hours=MEMORY_DISTILL_INTERVAL_HOURS,
                ):
                    result = await asyncio.to_thread(distiller.run)
                    _save_last_distill(datetime.now())
                    print("🧠 记忆蒸馏：%d 组，更新 %d 条，跳过 %d 组" % (
                        result["groups"], result["updated"], result["skipped"],
                    ), flush=True)
            await _nightly_maintenance(now)
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(MEMORY_DISTILL_CHECK_SECONDS)


async def _nightly_maintenance(now=None):
    """清过期对话 + 提炼画像候选，一天一次（D84）。

    单独记一份状态：蒸馏按「记忆条数」也会触发，不该把提炼跟着打乱；
    `distillation_due` 传 count=0 时只剩「到点且当天没跑过」这一条。
    """
    now = now or datetime.now()
    if assistant is None:
        return
    if not distillation_due(
        now, 0, _load_last_distill(_MINE_STATE),
        hour=MEMORY_DISTILL_HOUR, threshold=10 ** 9, interval_hours=24,
    ):
        return
    try:
        purged = await asyncio.to_thread(assistant.dialogue.purge)
        if purged:
            print("🧹 对话记录清理：%d 条超过保留期" % purged, flush=True)
    except Exception:
        traceback.print_exc()
    if profile_miner is None:
        return
    try:
        result = await asyncio.to_thread(profile_miner.run, now)
        _save_last_distill(now, _MINE_STATE)
        print("🧭 画像提炼：%d 句对话，%d 条候选，跳过 %d 条，%d 条习惯退场" % (
            result["turns"], result["candidates"], result["skipped"],
            result.get("expired", 0),
        ), flush=True)
        if result["candidates"] or result.get("expired"):
            # 画像变了（新候选不影响上下文，但习惯退场会），下一轮重建快照（D58）
            assistant.invalidate_hot_context()
    except Exception:
        traceback.print_exc()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global stt, tts, assistant, _tmp_dir, push_store, push_sender, distiller, print_store
    global _shared_llm, _shared_decision_llm
    global started_at, PRINT_FILES_DIR
    global profile_miner
    _check_exposure()
    started_at = time.time()
    print("🔧 正在初始化系统（首次会加载 STT 模型，约需几十秒）...")
    _tmp_dir = tempfile.mkdtemp(prefix="home_terminal_")
    # 空间（D68）：单家庭先只有 default，路径与升级前一致；接多成员时按人换 space_id
    space = ensure_space(DEFAULT_SPACE_ID)
    PRINT_FILES_DIR = space["print_files"]
    print_store = PrintStore(path=space["prints"])
    _purge_print_files()
    tts = TTS()
    _shared_decision_llm = build_decision_llm()
    _shared_llm = LLM()
    assistant = Assistant(llm=_shared_llm, decision_llm=_shared_decision_llm,
                          print_store=print_store, space_id=DEFAULT_SPACE_ID)
    print("🧠 决策轮模型：%s" % (
        _shared_decision_llm.model_name if _shared_decision_llm else "同回答轮"
    ))
    # 记忆蒸馏（D60）：只重算摘要，不删原文；跑在后台，失败不影响对话
    distiller = None
    if MEMORY_DISTILL_ENABLED:
        distiller = MemoryDistiller(
            assistant.memory,
            assistant.llm,
            max_groups=MEMORY_DISTILL_MAX_GROUPS,
            summary_max_chars=MEMORY_DISTILL_SUMMARY_CHARS,
        )
    # 夜间画像提炼（D84）：读昨天留下的对话，产物只进 proposals 等用户点头
    profile_miner = None
    if PROFILE_MINING_ENABLED and DIALOGUE_ENABLED:
        profile_miner = ProfileMiner(
            assistant.dialogue, assistant.proposals, assistant.llm,
        )
    if STT_ENABLED:
        stt = STT()  # 预热 FunASR
    else:
        print("🔇 语音识别已关闭（STT_ENABLED=0），只提供文字入口", flush=True)
    # 设备语音入口（D96）：说话的是 ESP32，识别在这里（sherpa-onnx），别和上面的
    # /api/voice（网页按住说话，FunASR）混为一谈
    if DEVICE_TOKEN:
        if DEVICE_STUB_TEXT:
            print("🗣 设备语音入口：已启用（识别用固定文本，仅验协议）", flush=True)
        elif device_asr.available() and opus_codec.available():
            voice = "sherpa-onnx SenseVoice 识别"
            if device_audio.ffmpeg_available():
                voice += " + edge-tts 出声"
            else:
                voice += "（缺 ffmpeg，只发字幕）"
            if device_vad.Endpointer(DEVICE_VAD_MODEL).available():
                voice += " + silero VAD 收尾"
            else:
                voice += "（缺 silero VAD，realtime 模式只能按 8 秒切）"
            if speaker_embedder.available():
                voice += " + 声纹（已登记 %d 人）" % speakers.count()
            else:
                voice += "（缺声纹模型，不认人）"
            print("🗣 设备语音入口：已启用（%s）" % voice, flush=True)
        else:
            print("🗣 设备语音入口：已启用但听不到——缺 ASR 模型或 libopus，"
                  "先跑 scripts/fetch_asr_model.py", flush=True)
    else:
        print("🔇 设备语音入口未启用（DEVICE_TOKEN 为空）", flush=True)
    # Web Push：没有密钥就整体降级为纯 SSE，不影响其他功能
    push_store = PushStore()
    push_sender = None
    if PUSH_ENABLED and VAPID_PRIVATE_KEY:
        try:
            push_sender = WebPushSender(
                VAPID_PRIVATE_KEY, VAPID_SUBJECT, ttl=PUSH_TTL_SECONDS
            )
            print(f"📬 Web Push 已启用，订阅 {push_store.count_active()} 台设备")
        except Exception:
            traceback.print_exc()
            print("⚠️ Web Push 初始化失败，降级为仅 SSE 提醒")
    else:
        print("📭 Web Push 未启用（PUSH_ENABLED/VAPID 密钥缺失）")
    # 启动到期提醒后台任务
    reminder_task = asyncio.create_task(reminder_loop())
    distill_task = None
    if distiller is not None or profile_miner is not None:
        distill_task = asyncio.create_task(distill_loop())
    home_task = None
    ws_task = None
    watcher = getattr(assistant, "home_watch", None)
    if watcher is not None:
        home_task = asyncio.create_task(home_loop())
        print(f"🏠 设备巡检已启用（每 {HOME_SCAN_SECONDS} 秒）", flush=True)
        if watcher.event_ids:
            ws_task = asyncio.create_task(
                run_event_stream(assistant.home.client, watcher.event_ids, _on_home_event)
            )
            print(f"📡 事件订阅已启用（{len(watcher.event_ids)} 路，秒级推送）", flush=True)
    print(f"✅ 系统就绪。记忆库 {assistant.memory.count()} 条 | 物品 {assistant.items.count()} 件 | 网页: http://{SERVER_HOST}:{SERVER_PORT}")
    if DIALOGUE_ENABLED:
        print("🗣️ 对话记录：保留 %d 天（设置页可看、可清空）" % DIALOGUE_KEEP_DAYS,
              flush=True)
    else:
        print("🙈 对话记录已关闭（DIALOGUE_ENABLED=0）", flush=True)
    try:
        yield
    finally:
        reminder_task.cancel()
        try:
            await reminder_task
        except asyncio.CancelledError:
            pass
        if distill_task is not None:
            distill_task.cancel()
            try:
                await distill_task
            except asyncio.CancelledError:
                pass
        if home_task is not None:
            home_task.cancel()
            try:
                await home_task
            except asyncio.CancelledError:
                pass
        if ws_task is not None:
            ws_task.cancel()
            try:
                await ws_task
            except asyncio.CancelledError:
                pass
        if assistant is not None:
            assistant.close()
        if print_store is not None:
            print_store.close()
        if push_store is not None:
            push_store.close()
        if _tmp_dir:
            shutil.rmtree(_tmp_dir, ignore_errors=True)
        _subscribers.clear()
        stt = None
        tts = None
        assistant = None
        print_store = None
        push_store = None
        push_sender = None
        distiller = None
        print_store = None
        _tmp_dir = None
        print("🛑 服务关闭")


app = FastAPI(
    title="家庭智能终端",
    lifespan=lifespan,
    # 公网/隧道入口下不暴露接口文档，避免 schema 泄露
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _mcp_ask(text, speaker):
    """MCP 接入点唯一入口：设备上所有对话都走这里。

    声纹用来分会话上下文、并在这一轮给模型一个称呼线索（D88），**不作凭据**：
    认不出来就用设备默认会话，写操作照样走提案/确认，身份不能绕过护栏。
    """
    if assistant is None:
        return "小马还没准备好，稍后再试。"
    speaker_id = (speaker or {}).get("speaker_id") or ""
    client_id = "mcp:%s" % speaker_id if speaker_id else "mcp:device"
    result = assistant.process_text(text, client_id, speaker=speaker)
    return result.get("reply") or ""


mcp_endpoint = MCPEndpoint(_mcp_ask)

# 设备语音识别：懒加载，第一次真有人说话才吃那 400MB（D96 阶段②）
device_asr = SenseVoiceASR(DEVICE_ASR_MODEL_DIR, DEVICE_ASR_THREADS)
# 声纹（④）：28MB 模型，第一次真要认人时才载入；库只存名字 + embedding
speaker_embedder = SpeakerEmbedder(DEVICE_SPEAKER_MODEL)
speakers = Speakers(SPEAKERS_DB_PATH, DEVICE_SPEAKER_THRESHOLD)


def _new_endpointer(threshold=0.5):
    """每条连接一个：VAD 有内部状态（说话/静音计时），不能跨连接共用。"""
    return device_vad.Endpointer(
        DEVICE_VAD_MODEL, DEVICE_VAD_SILENCE_MS, threshold=threshold,
    )


def _device_transcribe(frames):
    """设备上行的 Opus 包 → 文字。解码或识别失败时抛异常，由会话层决定怎么说。"""
    return device_asr.transcribe_opus(frames)


async def _device_speak_audio(text):
    """设备下行：一句话 → Opus 包（阶段③）。tts 在 lifespan 里建，没起来就只发字幕。"""
    if tts is None:
        return
    async for packet in device_audio.synthesize_opus(text, tts):
        yield packet


# 设备语音入口自己实现的「结束会话」工具（④）。小智那边由它自己的插件做；
# 自建之后得我们把这个 schema 交给模型，模型一调就由会话层收尾（念完告别回待机）。
# 别把整个 tools.py 搬过来——设备上的工具是设备的，本机工具走原本的注册表。
_DEVICE_EXIT_TOOL = {
    "type": "function",
    "function": {
        "name": "handle_exit_intent",
        "description": (
            "用户明确要结束这次对话时调用，比如「我睡了」「先这样」「去忙了」"
            "「不用了」「没别的事了」；只是聊天里提到「再见」、或还在问事情时"
            "不要调用。say_goodbye 用一句简短告别。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "say_goodbye": {
                    "type": "string",
                    "description": "一句简短的告别语",
                },
            },
            "required": ["say_goodbye"],
        },
    },
}

# 声纹登记（④）：用户说「记住我的声音，我叫爸爸」时由模型调用，会话层用**这一轮的
# 录音**提 embedding 落库。只登记声纹，不碰别的数据；认错也只能叫错名字（D88）。
_DEVICE_SPEAKER_TOOL = {
    "type": "function",
    "function": {
        "name": "speaker_enroll",
        "description": (
            "用户明确要求记住自己的声音时调用，比如「记住我的声音，我叫爸爸」"
            "「以后听出我是谁」。name 填用户说出的称呼。只是聊天里提到声音、"
            "或让自己录一段给别人听时不要调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "用户的称呼，比如「爸爸」「妈妈」",
                },
            },
            "required": ["name"],
        },
    },
}


# ---------- 请求模型 ----------

class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    client_id: str = Field(default="", max_length=MAX_CLIENT_ID_CHARS)
    # 从到期提醒点进来时带上的任务/物品；只影响这一轮，不落库
    task_id: Optional[int] = Field(default=None, ge=0)
    item_id: Optional[int] = Field(default=None, ge=0)
    # 网页里先上传的待打印文件（D61）；只在这一轮生效
    file_id: Optional[str] = Field(default=None, max_length=64)


class ConfigUpdate(BaseModel):
    values: dict


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    due_at: Optional[str] = None
    type: Optional[str] = None


class TaskPostpone(BaseModel):
    days: int = 1
    due_at: Optional[str] = None
    # 任务卡上的固定候选；交给 agent/dates.py 算，别在客户端拼日期
    preset: Optional[str] = None


# 延期候选：前端只传 preset，日期口径和语音里的「明天/三天后/下周一」共用一套解析
POSTPONE_PRESETS = {
    "tomorrow": "明天",
    "in_3_days": "三天后",
    "next_monday": "下周一",
}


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


class AskRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    client_id: str = Field(default="", max_length=MAX_CLIENT_ID_CHARS)
    want_audio: bool = False


class TtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class ChatCompletionRequest(BaseModel):
    """只取需要的字段：xiaozhi-server 会带一堆 OpenAI 参数，多余的忽略。"""

    model: str = ""
    messages: list = Field(default_factory=list)
    # 设备工具清单（function_call 模式下 xiaozhi 会把设备端 MCP 工具一起发过来）。
    # 现在只用它判断「这台终端有没有摄像头」，不把这些工具交给我们的模型。
    tools: list = Field(default_factory=list)
    stream: bool = False


# ---------- 核心处理 ----------

def _slim_memories(memories):
    """记忆列表精简成前端展示字段。"""
    if not memories:
        return []
    if isinstance(memories[0], dict):
        return [{"text": m["text"], "time": m["time"]} for m in memories]
    return [{"text": str(m), "time": ""} for m in memories]


def _handle_voice_sync(audio_path: str, client_id: str, task_id=None,
                       assistant_obj=None, item_id=None) -> dict:
    """同步处理语音文件（在 to_thread 里跑：STT 识别 + 编排）。"""
    assistant_obj = assistant_obj or assistant
    result = assistant_obj.process_voice(
        stt, audio_path, client_id, task_id=task_id, item_id=item_id,
    )
    return result


def _sse_chunk(completion_id, created, model, delta, finish_reason=None):
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


async def _chat_completion_stream(text, completion_id, created, model,
                                  device_camera=False, camera_tool=None,
                                  extra_tools=None):
    """把 agent loop 的流式输出转成 OpenAI SSE。

    agent 在 to_thread 里跑（同步阻塞），通过 queue 把 delta 交回事件循环；
    已经发出去的片段会在结束时对齐，避免重复。
    """
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def on_delta(piece):
        loop.call_soon_threadsafe(queue.put_nowait, ("delta", piece))

    def work():
        try:
            result = assistant.process_text(
                text, "xiaozhi", on_delta=on_delta, device_camera=device_camera,
                extra_tools=extra_tools,
            )
            loop.call_soon_threadsafe(queue.put_nowait, ("done", result))
        except Exception as exc:
            traceback.print_exc()
            loop.call_soon_threadsafe(queue.put_nowait, ("error", str(exc)))

    worker = asyncio.create_task(asyncio.to_thread(work))

    emitted = ""
    tool_call_sent = False
    try:
        yield _sse_chunk(completion_id, created, model, {"role": "assistant"})
        while True:
            kind, payload = await queue.get()
            if kind == "delta":
                emitted += payload
                yield _sse_chunk(completion_id, created, model, {"content": payload})
                continue

            if kind == "done":
                result = payload or {}
                device_call = result.get("device_call")
                if device_call:
                    # 要看东西：交给 xiaozhi 去驱动设备拍照。照片结果由视觉端点
                    # 直接播报，不再回到这里生成第二段话。
                    arguments = json.dumps(
                        device_call.get("arguments") or {}, ensure_ascii=False
                    )
                    yield _sse_chunk(completion_id, created, model, {
                        "tool_calls": [{
                            "index": 0,
                            "id": "call_" + secrets.token_hex(8),
                            "type": "function",
                            "function": {
                                "name": _device_call_name(device_call, camera_tool),
                                "arguments": arguments,
                            },
                        }],
                    })
                    yield _sse_chunk(completion_id, created, model, {}, "tool_calls")
                    tool_call_sent = True
                    break

                full = (result.get("reply") or "").strip()
                if not emitted:
                    rest = full
                elif full.startswith(emitted):
                    rest = full[len(emitted):]
                else:
                    rest = ""   # 已经播出去的内容不重复
                if rest:
                    yield _sse_chunk(completion_id, created, model, {"content": rest})
                break

            # 出错也按正常收尾，避免语音端一直等
            if not emitted:
                yield _sse_chunk(
                    completion_id, created, model,
                    {"content": "抱歉，我这边出错了，请再说一次。"},
                )
            break

        if not tool_call_sent:
            yield _sse_chunk(completion_id, created, model, {}, "stop")
        yield "data: [DONE]\n\n"
    finally:
        await worker


async def _chat_completion_reply(reply, completion_id, created, model):
    """把一次性生成的回复也按 SSE 发出去（调用方要的是流式协议）。"""
    yield _sse_chunk(completion_id, created, model, {"role": "assistant"})
    if reply:
        yield _sse_chunk(completion_id, created, model, {"content": reply})
    yield _sse_chunk(completion_id, created, model, {}, "stop")
    yield "data: [DONE]\n\n"


def _user_text_and_images(message):
    """一条 user 消息 → (文本, 图片 url 列表)。

    content 可能是字符串，也可能是多段 parts：语音终端传文本，摄像头传 image_url。
    """
    content = (message or {}).get("content")
    if isinstance(content, str):
        return content.strip(), []
    texts = []
    images = []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind in (None, "text"):
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
            elif kind == "image_url":
                image = part.get("image_url")
                url = image.get("url") if isinstance(image, dict) else image
                if isinstance(url, str) and url:
                    images.append(url)
    return "".join(texts).strip(), images


def _last_user_message(messages):
    for message in reversed(messages or []):
        if (message or {}).get("role") == "user":
            return message
    return {}


def _last_user_text(messages):
    """OpenAI messages → 最后一条用户文本。"""
    return _user_text_and_images(_last_user_message(messages))[0]


def _normalize_tool_name(name):
    """工具名归一。

    小智把设备工具名里的点换成下划线再给 LLM（`self.camera.take_photo` →
    `self_camera_take_photo`），调用时要用它给的那个名字，不能用原始名。
    """
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


_CAMERA_TOOL_KEY = _normalize_tool_name("self.camera.take_photo")


def _camera_tool_name(tools):
    """在设备工具清单里找拍照工具，返回请求里**原样**的名字。

    返回 None 表示这台终端没有摄像头。名字可能带点也可能带下划线，两种都认。
    """
    for tool in tools or []:
        function = (tool or {}).get("function") or {}
        name = function.get("name") or ""
        if name and _normalize_tool_name(name) == _CAMERA_TOOL_KEY:
            return name
    return None


def _has_camera_tool(tools):
    """设备工具清单里有没有拍照（有才把 camera_look 给模型看）。"""
    return _camera_tool_name(tools) is not None


# 小智服务端自己的插件工具：我们把 schema 转给模型，模型一调用就回 tool_calls
# 让服务端自己执行。没有 `handle_exit_intent`，说「再见」之后服务端不会置
# close_after_chat，设备就一直停在聆听中（2026-11-28 真机踩到）。
_PASSTHROUGH_TOOL_NAMES = frozenset(("handle_exit_intent",))
# 上游给这个工具的描述只有「当用户想结束对话时调用」，模型很少自己想到；
# 补一句可判定的边界（仍是「什么时候能用」，不是关键词路由）。
_EXIT_TOOL_HINT = (
    "用户明确要结束这次对话时调用，比如「我睡了」「先这样」「去忙了」「不用了」"
    "「没别的事了」；只是聊天里提到「再见」、或还在问事情时不要调用。"
    "say_goodbye 用一句简短告别。"
)


def _passthrough_tools(tools):
    """从请求的工具清单里挑出「交给服务端执行」的那几个，schema 原样保留。

    只补 `handle_exit_intent` 的描述：上游那句太笼统，模型听不出「去忙了」也算结束。
    """
    picked = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        function = dict(tool.get("function") or {})
        if function.get("name") not in _PASSTHROUGH_TOOL_NAMES:
            continue
        if function.get("name") == "handle_exit_intent":
            function["description"] = (str(function.get("description") or "").strip()
                                       + " " + _EXIT_TOOL_HINT).strip()
        picked.append(dict(tool, function=function))
    return picked


# 设备端拍照工具在请求里的名字（小智会把点换成下划线），回 tool_calls 必须用原名
_CAMERA_CALL_NAMES = frozenset(("self.camera.take_photo", "camera_look"))


def _device_call_name(device_call, camera_tool):
    """这一轮要交回去的工具名：拍照用请求里的原名，其它（结束会话）用它的本名。"""
    name = (device_call or {}).get("name") or ""
    if name in _CAMERA_CALL_NAMES or not name:
        return camera_tool or name or "self.camera.take_photo"
    return name


async def _synthesize(reply: str) -> str:
    """合成回复语音，返回 base64 mp3（空回复返回空串）。

    TTS 失败只丢语音，不影响文字回复。
    """
    if not reply:
        return ""
    try:
        data = await tts.synthesize_bytes(reply)
    except Exception:
        traceback.print_exc()
        return ""
    if not data:
        return ""
    return base64.b64encode(data).decode("ascii")


async def _save_upload(file, ext):
    if _tmp_dir is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")
    handle = tempfile.NamedTemporaryFile(dir=_tmp_dir, suffix=ext, delete=False)
    tmp_path = handle.name
    total = 0
    try:
        while True:
            chunk = await file.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"音频过大，最大 {MAX_UPLOAD_BYTES // 1024 // 1024}MB")
            await asyncio.to_thread(handle.write, chunk)
        handle.close()
        if total == 0:
            raise HTTPException(status_code=400, detail="音频为空")
        try:
            duration = _audio_duration(tmp_path, ext)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if duration > MAX_AUDIO_SECONDS:
            raise HTTPException(status_code=413, detail=f"音频过长，最大 {MAX_AUDIO_SECONDS} 秒")
        return tmp_path
    except Exception:
        try:
            handle.close()
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        raise


# ---------- API 路由 ----------

@app.websocket("/mcp_endpoint/mcp/")
@app.websocket("/mcp_endpoint/call/")
async def mcp_endpoint_ws(websocket: WebSocket):
    """小智 MCP 接入点（出站 WebSocket + 裸 JSON-RPC）。

    两个路径指向同一个处理器：小智服务端会把配置里的 `/mcp/` 自动改写成
    `/call/`（它给自己接入点的约定），我们不改它的代码，加一个等价路由即可。

    没配 MCP_TOKEN 就整体关闭：这是一个能写库的入口，不能默认对外。
    """
    if not MCP_TOKEN:
        await websocket.close(code=1008)
        return
    token = websocket.query_params.get("token", "")
    if not secrets.compare_digest(token, MCP_TOKEN):
        await websocket.close(code=1008)
        return
    await mcp_endpoint.handle_ws(websocket)


# ---------- 设备语音（D96）----------
# 设备固件是小智的：开机先来 OTA 拿 websocket 地址和令牌，再连上来说话。
# 这里回答这两件事；识别与出声分阶段补，见 adapters/device_ws.py 开头。

def _device_ws_url(host):
    """设备该连回来的地址：显式配置优先，否则按它访问我们的 Host 头拼。"""
    if DEVICE_WS_URL:
        return DEVICE_WS_URL
    host = str(host or "").strip()
    if not host:
        return "ws://127.0.0.1:%d/xiaozhi/v1/" % SERVER_PORT
    return "ws://%s/xiaozhi/v1/" % host


def _device_key(value):
    """设备标识归一（OTA 与 WS 两处的头可能大小写不同、可能为空）。"""
    return str(value or "").strip()[:64] or "-"


def _device_vision_url(host, base=""):
    """设备拍完照往哪传：和 websocket 同一个入口，换成 http 的路径。

    地址必须在设备能访问到的那一面上，所以跟着它连进来的 Host 走，不读
    SERVER_HOST（容器里那是 0.0.0.0，设备访问不到）。

    `base` 是 OTA 那次请求看到的对外地址（`http://host:port`）。固件的
    **WebSocket 客户端发来的 Host 头不带端口**（2026-11-30 实测：
    `Host: 192.168.2.40`），照它拼出来会落到 80 端口，照片永远传不上来。
    """
    if DEVICE_WS_URL:
        scheme = "https://" if DEVICE_WS_URL.startswith("wss://") else "http://"
        rest = DEVICE_WS_URL.split("://", 1)[1] if "://" in DEVICE_WS_URL else DEVICE_WS_URL
        return scheme + rest.split("/", 1)[0] + "/xiaozhi/vision/"
    if base:
        return base.rstrip("/") + "/xiaozhi/vision/"
    host = str(host or "").strip()
    if not host:
        return ""
    return "http://%s/xiaozhi/vision/" % host


@app.post("/xiaozhi/vision/")
async def device_vision(
    question: str = Form(""),
    file: UploadFile = File(...),
    authorization: str = Header(""),
    device_id: str = Header("", alias="Device-Id"),
):
    """设备拍完照自己 POST 过来（D96 阶段④）。

    设备拿到的就是这条 URL（MCP `initialize` 里给），拍完带上 `Authorization:
    Bearer <DEVICE_TOKEN>` 把 JPEG 传上来，再把**响应体原样**当工具结果交回模型。
    所以这里必须回一个合法 JSON 值——回纯文本会让那条 MCP 应答变成畸形 JSON。
    照片只在这一问里用一次：不落盘、不进记忆、日志不打内容（D48）。
    """
    if not DEVICE_TOKEN:
        raise HTTPException(status_code=503, detail="设备语音入口未启用")
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") \
        else ""
    if not secrets.compare_digest(token, DEVICE_TOKEN):
        raise HTTPException(status_code=401, detail="令牌不对")
    if assistant is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="没有图片")
    # QVGA JPEG 一般 20–60KB；几 MB 说明不是摄像头的图，别往视觉模型里塞
    if len(data) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片太大")
    mime = str(file.content_type or "image/jpeg")
    client_id = "device:%s" % (str(device_id or "").strip()[:64] or "unknown")
    image_url = "data:%s;base64,%s" % (
        mime, base64.b64encode(data).decode("ascii"),
    )
    reply = await asyncio.to_thread(
        assistant.describe_image, question.strip(), [image_url], client_id,
    )
    return Response(content=json.dumps(reply, ensure_ascii=False),
                    media_type="application/json")


@app.post("/xiaozhi/ota/")
async def device_ota(request: Request):
    """设备开机/重连来拿配置（形状照小智上游，见 adapters/device_ws.py）。"""
    if not DEVICE_TOKEN:
        raise HTTPException(status_code=503, detail="设备语音入口未启用")
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    application = body.get("application")
    version = ""
    if isinstance(application, dict):
        version = str(application.get("version") or "")
    version = version or request.headers.get("device-version", "") \
        or request.headers.get("firmware-version", "")
    host = request.headers.get("host")
    if host:
        # OTA 是普通 HTTP 客户端发的，Host 带端口；记下来给拍照回调用
        _device_public_bases[_device_key(request.headers.get("device-id"))] = (
            "http://%s" % host
        )
        _save_device_bases()
    # 令牌只放进应答体，不写日志（uvicorn 的访问日志只记 URL）
    return ota_payload(
        _device_ws_url(host), DEVICE_TOKEN,
        device_version=version,
    )


@app.get("/xiaozhi/ota/")
async def device_ota_probe():
    """看一眼接口活着：只报状态，**不回令牌**，也不猜地址。

    上游这一条会把人话和 ws 地址打出来；我们少说一句——地址取决于设备从哪个
    入口访问（Host 头），这里没有设备请求，编一个反而容易把端口看错。
    """
    if not DEVICE_TOKEN:
        raise HTTPException(status_code=503, detail="设备语音入口未启用")
    body = {"ok": True}
    if DEVICE_WS_URL:
        body["websocket"] = DEVICE_WS_URL
    return body


def _device_token_from(websocket):
    """设备令牌：查询参数或 `Authorization: Bearer`（OTA 应答里给的就是它）。"""
    token = websocket.query_params.get("token", "")
    if token:
        return token
    scheme, _, value = str(websocket.headers.get("authorization", "")).partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


@app.websocket("/xiaozhi/v1/")
async def device_voice_ws(websocket: WebSocket):
    """ESP32 的语音上行/下行（裸 Opus 包 + JSON 事件）。

    没配 DEVICE_TOKEN 就整体关闭：这条链路能直接让设备开口说话，
    和 MCP 一样不能默认对外。
    """
    if not DEVICE_TOKEN:
        await websocket.close(code=1008)
        return
    if not secrets.compare_digest(_device_token_from(websocket), DEVICE_TOKEN):
        await websocket.close(code=1008)
        return
    if assistant is None:
        await websocket.close(code=1011)
        return
    device_id = str(websocket.headers.get("device-id", "") or "")[:64]
    client_id = "device:%s" % (device_id or "unknown")
    def ask(text, speaker=None, device_tools=None, device_execute=None,
            task_id=None, item_id=None, on_delta=None):
        schemas = list(device_tools or [])
        return assistant.process_text(
            text, client_id,
            extra_tools=[_DEVICE_EXIT_TOOL, _DEVICE_SPEAKER_TOOL] + schemas,
            speaker=speaker,
            device_execute=device_execute,
            device_tool_names={t["function"]["name"] for t in schemas},
            task_id=task_id,
            item_id=item_id,
            on_delta=on_delta,
            # 设备从第二轮才开始流：第一轮可能边说边调写工具（B 方案）
            stream_from_round=1 if on_delta is not None else 0,
        )

    def identify(frames):
        """这一轮是谁在说。没登记过任何人、或算不出来就返回 None。"""
        if not speaker_embedder.available() or speakers.count() == 0:
            return None
        embedding = speaker_embedder.embed_opus(frames)
        if not embedding:
            return None
        match, score = speakers.identify(embedding)
        if match is None:
            print("🗣 声纹：没认出来（最高 %.2f）" % score, flush=True)
            return None
        print("🗣 声纹：%s（%.2f）" % (match["name"], score), flush=True)
        return {"speaker_id": match["name"], "name": match["name"]}

    def enroll(name, frames):
        """用这一轮的录音登记一个人。名字由模型从用户原话里取。"""
        embedding = speaker_embedder.embed_opus(frames)
        if not embedding:
            raise RuntimeError("这段太短，没听够一秒")
        result = speakers.enroll(name, embedding)
        print("🗣 声纹：记住 %s（%d 维%s）" % (
            result["name"], result["dim"], "，覆盖旧样本" if result["replaced"] else "",
        ), flush=True)
        return result

    transcribe = None
    if device_asr.available() and opus_codec.available():
        transcribe = _device_transcribe
    speak_audio = _device_speak_audio if opus_codec.available() else None
    # realtime 模式（AEC 开）下设备不发 stop，收尾靠这个；没有就当没装，用兜底时长
    endpointer = _new_endpointer() if opus_codec.available() else None
    if endpointer is not None and not endpointer.available():
        endpointer = None
    # 播报中判「喊停」：要识别，所以没有 ASR 就不做（宁可不打断，也别被自己打断）
    barge_in = None
    if endpointer is not None and transcribe is not None:
        # 播报时扬声器在响，人声比平时小；门槛比收尾那个低一档才听得见「停」
        barge_in = _new_endpointer(threshold=0.35)
        if not barge_in.available():
            barge_in = None
    wake_words = [
        word.strip()
        for word in DEVICE_WAKE_WORDS.replace("，", ",").split(",")
        if word.strip()
    ]

    # 终端位置（D100）：连上来先记一笔，再把房间交给会话——晚间兜底的软提醒
    # 只念卧室那台。没登记过的先建一行空房间，网页「设备」里可以直接填。
    room = ""
    try:
        device_row = assistant.clarifier.store.touch_device(device_id)
        room = str((device_row or {}).get("room") or "")
    except Exception as exc:
        print("⚠️ 终端登记失败（%s）：%s" % (device_id or "?", exc), flush=True)

    session = DeviceSession(
        websocket, ask, client_id=client_id, stub_text=DEVICE_STUB_TEXT,
        transcribe=transcribe, speak_audio=speak_audio,
        wake_words=wake_words, wake_ack=DEVICE_WAKE_ACK,
        endpointer=endpointer, barge_in=barge_in, room=room,
        identify=identify, enroll=enroll,
        stream_reply=DEVICE_STREAM_REPLY,
        vision={
            # 照片回调地址：优先用 OTA 那次看到的对外地址（Host 带端口），
            # WS 自己的 Host 头不带端口，见 _device_vision_url 的说明
            "url": _device_vision_url(
                websocket.headers.get("host"),
                _device_public_bases.get(_device_key(device_id), ""),
            ),
            "token": DEVICE_TOKEN,
        },
    )
    # 提醒要能找到这条连接（`_notify`）：设备连着我们，就不该再绕小智桥
    device_sessions.add(session)
    try:
        await session.run()
    finally:
        device_sessions.discard(session)


@app.get("/healthz")
async def healthz():
    """容器/反代探活：不鉴权、不带数据，只回答“进程起没起来”。

    别往这里加统计或配置——这个地址通常会对整条反代链路开放。
    """
    if assistant is None:
        raise HTTPException(status_code=503, detail="尚未就绪")
    return {"ok": True}


def _runtime_sync(data_dir=None, print_dir=None):
    """运行观察（D67）：跑多久、数据占多少、磁盘还剩多少。

    只数空间目录顶层的库、打印目录和思考日志，不去 walk `work/`、`home/`
    —— 那里可能有几百 MB 的 pip 包和模型，走一遍很慢且对判断没帮助。
    """
    data_dir = DATA_DIR if data_dir is None else data_dir
    print_dir = PRINT_FILES_DIR if print_dir is None else print_dir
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
        "uptime_seconds": int(time.time() - started_at) if started_at else 0,
        "core_mb": round(core_bytes / 1048576, 1),
        "print_files": print_files,
        "print_mb": round(print_bytes / 1048576, 1),
        "disk_total_gb": round(total / 1073741824, 1),
        "disk_free_gb": round(free / 1073741824, 1),
    }


@app.get("/api/status")
async def api_status(space: Space = Depends(current_space),
                     _auth=Depends(require_api_token)):
    memory_count, item_count, task_count = await asyncio.to_thread(
        lambda: (
            space.assistant.memory.count(),
            space.assistant.items.count(),
            space.assistant.tasks.count(),
        )
    )
    push_count = await asyncio.to_thread(push_store.count_active) if push_store else 0
    runtime = await asyncio.to_thread(
        _runtime_sync, space.dir, space.print_dir
    )
    return {
        "ok": True,
        "stt_ready": stt is not None,
        "memory_count": memory_count,
        "item_count": item_count,
        "task_count": task_count,
        "due_items": due_items,  # 到期物品提醒（提醒循环刷新）
        "due_tasks": due_tasks,  # 到期任务提醒（提醒循环刷新）
        "dropped_events": dropped_events,  # SSE 队列满导致丢弃的事件数
        "push_enabled": bool(push_sender is not None and push_sender.available),
        "push_subscriptions": push_count,
        "device_channels": len(_device_subscribers),  # SSE 设备订阅数（回退栈的小智桥）
        "device_sessions": len(device_sessions),  # 自建语音链路上在线的设备数（D96）
        "device_online": bool(device_sessions or _device_subscribers),
        "sessions": len(space.assistant.sessions),
        "space_id": space.id,
        "runtime": runtime,  # 跑多久 / 数据多大 / 磁盘还剩多少（D67）
    }


def _lunar_text(day):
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


def _display_sync(space):
    """设备待机屏（320×240）要的几行字：天气 + 今天最急的两件事。

    不返回网页看板那一整包（设备、打印机、最近记忆）——屏幕放不下，也少泄露。
    """
    now = datetime.now()
    weather = _weather_snapshot()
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
            return "逾期 %d 天" % -left
        if left == 0:
            due = str(entry.get("due_at") or "")
            if entry.get("kind") == "task" and "T" in due:
                return "今天 %s" % due.split("T", 1)[1][:5]
            return "今天到期"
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
        "lunar": _lunar_text(now),
        "weather": slim_weather,
        "today": {"count": len(entries), "items": items},
    }


@app.get("/api/display")
async def api_display(x_display_token: str = Header(default="", alias="X-Display-Token"),
                      space: Space = Depends(current_space)):
    """ESP32 待机屏的只读数据源。

    单独一个 `DISPLAY_TOKEN`（请求头 X-Display-Token）：固件里不能编完整的
    API_TOKEN，设备丢了最多泄露「今天有什么事」。空 token = 接口不启用。
    """
    if not DISPLAY_TOKEN:
        raise HTTPException(status_code=503, detail="待机屏接口未启用（DISPLAY_TOKEN 为空）")
    if not x_display_token or not secrets.compare_digest(x_display_token, DISPLAY_TOKEN):
        raise HTTPException(status_code=403, detail="待机屏令牌不正确")
    return await asyncio.to_thread(_display_sync, space)


@app.get("/api/spaces")
async def api_spaces(_auth=Depends(require_api_token)):
    """现有空间（D71）。只列名字和默认标记，不读别的空间的库。

    计数请带上 `X-Space-Id` 请求头去调 `/api/status`——这里刻意不做汇总，
    否则以后空间多了会把每个库都打开一遍。
    """
    ids = await asyncio.to_thread(list_spaces)
    return {
        "ok": True,
        "spaces": [
            {"id": space_id, "default": space_id == DEFAULT_SPACE_ID}
            for space_id in ids
        ],
        "max_spaces": MAX_SPACES,
    }


@app.get("/api/stats")
async def api_stats(space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
    data = await asyncio.to_thread(_stats_sync, space)
    data["ok"] = True
    data["space_id"] = space.id
    return data


@app.get("/api/board")
async def api_board(refresh: int = 0, space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
    """网页看板的一次性数据源（D82）。

    `refresh=1` 跳过 30 秒缓存：看板上点了「办了/明天」之后要立刻看到变化。
    """
    return await asyncio.to_thread(_board_sync, space, bool(refresh))


@app.get("/api/weather")
async def api_weather(refresh: int = 0, _auth=Depends(require_api_token)):
    """结构化天气（看板顶栏 + 三天预报弹层）。失败时 `ok=false`，前端整块隐藏。"""
    return await asyncio.to_thread(_weather_snapshot, bool(refresh))


@app.get("/api/thinking")
async def api_thinking(limit: int = 50, _auth=Depends(require_api_token)):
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


@app.get("/api/usage")
async def api_usage(days: int = 7, _auth=Depends(require_api_token)):
    """LLM 用量与花费（阶段 6 的成本统计）：按天 + 按模型。

    只读观测数据（`data/usage.jsonl`），不是用户资产，删了不影响任何回答。
    花费按 `.env` 的 `LLM_PRICE_INPUT` / `LLM_PRICE_OUTPUT`（元 / 百万 token）折算；
    没填就返回 `cost=None`、`priced=false`，前端只说 token 不编钱数。
    """
    data = await asyncio.to_thread(usage_log.summary, days)
    data["ok"] = True
    data["enabled"] = bool(usage_log.ENABLED)
    return data


@app.get("/api/prints")
async def api_prints(q: str = "", status: str = "", limit: int = 20,
                     offset: int = 0, space: Space = Depends(current_space),
                     _auth=Depends(require_api_token)):
    """打印历史（D65）：名字、时间、份数、结果。不返回容器内路径。

    `status` 取 ready / printing / printed / failed / cancelled。
    返回里的 `id` 就是上传时的 file_id，可以带回去再打一份。
    """
    store = space.print_store
    if store is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")
    if status and status not in PRINT_STATUSES:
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


@app.get("/api/printer")
async def api_printer(refresh: int = 0, _auth=Depends(require_api_token)):
    """打印机状态：网页先看能不能打，别等传完文件才报错。

    `refresh=1` 绕过 30 秒缓存（概览页的重查按钮）；打印机断电时
    `lpstat` 可能等到超时，所以状态本身带缓存，别让轮询把请求线程占住。
    """
    if assistant is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")
    detail = await asyncio.to_thread(assistant.printer_status, bool(refresh))
    payload = {"ok": True}
    payload.update(detail)
    return payload


@app.get("/api/dialogue")
async def api_dialogue(limit: int = 20, space: Space = Depends(current_space),
                       _auth=Depends(require_api_token)):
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


@app.delete("/api/dialogue")
async def api_dialogue_clear(space: Space = Depends(current_space),
                             _auth=Depends(require_api_token)):
    """一键清空对话原文。画像和记忆是提炼后的结论，不受影响。"""
    store = getattr(space.assistant, "dialogue", None)
    if store is None or not getattr(store, "enabled", False):
        return {"ok": True, "deleted": 0}
    deleted = await asyncio.to_thread(store.clear)
    return {"ok": True, "deleted": deleted}


@app.get("/api/speakers")
async def api_speakers(space: Space = Depends(current_space),
                       _auth=Depends(require_api_token)):
    """已登记的声纹（只核对，登记在设备上说一句）。

    声纹只服务默认空间：`/xiaozhi/v1/` 这个设备语音入口本来就只跑默认空间，
    别的空间以后接自己的设备再按空间存。
    """
    if space.id != DEFAULT_SPACE_ID:
        return {"ok": True, "enabled": False, "space_id": space.id,
                "threshold": DEVICE_SPEAKER_THRESHOLD, "speakers": []}
    ready = bool(speaker_embedder is not None and speaker_embedder.available())
    rows = []
    if speakers is not None:
        rows = await asyncio.to_thread(speakers.all)
    return {
        "ok": True,
        "enabled": ready,
        "space_id": space.id,
        "threshold": DEVICE_SPEAKER_THRESHOLD,
        "speakers": rows,
    }


@app.delete("/api/speakers/{name}")
async def api_speaker_delete(name: str, space: Space = Depends(current_space),
                             _auth=Depends(require_api_token)):
    """删掉一个人的声纹：换人、录错了都靠它（重录在设备上说一句）。"""
    if space.id != DEFAULT_SPACE_ID:
        raise HTTPException(status_code=400, detail="声纹只服务默认空间")
    if speakers is None:
        raise HTTPException(status_code=503, detail="声纹未启用")
    removed = await asyncio.to_thread(speakers.remove, name)
    if not removed:
        raise HTTPException(status_code=404, detail="没有这个人的声纹")
    return {"ok": True, "removed": True, "name": name}


class DeviceUpdate(BaseModel):
    room: str = Field(default="", max_length=20)
    name: str = Field(default="", max_length=30)


@app.get("/api/devices")
async def api_devices(space: Space = Depends(current_space),
                      _auth=Depends(require_api_token)):
    """终端位置表（D100）：哪台在哪间屋、在不在线。

    设备语音入口只跑默认空间，别的空间返回空表（以后接自己的设备再按空间存）。
    """
    if space.id != DEFAULT_SPACE_ID:
        return {"ok": True, "space_id": space.id, "devices": []}
    store = space.assistant.clarifier.store
    rows = await asyncio.to_thread(store.list_devices)
    online = {
        getattr(session, "device_id", "") for session in device_sessions
    }
    for row in rows:
        row["online"] = row.get("device_id") in online
    return {"ok": True, "space_id": space.id, "devices": rows}


@app.put("/api/devices/{device_id}")
async def api_device_update(device_id: str, req: DeviceUpdate,
                            space: Space = Depends(current_space),
                            _auth=Depends(require_api_token)):
    """给一台终端设房间/名字，之后提醒按房间分流（D100）。

    在线的会话立刻换房间，不用等它重连；下一轮投递就按新房间算。
    """
    if space.id != DEFAULT_SPACE_ID:
        raise HTTPException(status_code=400, detail="设备位置只服务默认空间")
    device_id = (device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    store = space.assistant.clarifier.store
    room = (req.room or "").strip()
    name = (req.name or "").strip()
    row = await asyncio.to_thread(store.set_device, device_id, room, name)
    for session in device_sessions:
        if getattr(session, "device_id", "") == device_id:
            session.room = room
    return {"ok": True, "device": row}


class ProfileDecision(BaseModel):
    action: str = Field(default="", max_length=20)


@app.get("/api/profile/suggestions")
async def api_profile_suggestions(limit: int = 20,
                                  space: Space = Depends(current_space),
                                  _auth=Depends(require_api_token)):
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


@app.post("/api/profile/suggestions/{proposal_id}")
async def api_profile_decide(proposal_id: int, req: ProfileDecision,
                             space: Space = Depends(current_space),
                             _auth=Depends(require_api_token)):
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


@app.get("/api/memories")
async def api_memories(q: str = "", sort: str = "newest", limit: int = 20,
                       offset: int = 0, space: Space = Depends(current_space),
                       _auth=Depends(require_api_token)):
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
    page, total, limit, offset = _page(rows, limit, offset)
    return {
        "memories": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/items")
async def api_items(q: str = "", status: str = None, limit: int = 20,
                    offset: int = 0, space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
    if status and status not in ("active", "reminded", "expired"):
        raise HTTPException(status_code=400, detail="status 必须是 active/reminded/expired")
    rows = await asyncio.to_thread(space.assistant.items.list_all, status)
    if q:
        keyword = q.strip().lower()
        rows = [
            item for item in rows
            if keyword in str(item.get("name", "")).lower()
        ]
    page, total, limit, offset = _page(rows, limit, offset)
    return {
        "items": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/tasks")
async def api_tasks(q: str = "", status: str = None, sort: str = "due",
                    limit: int = 20, offset: int = 0,
                    space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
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
    page, total, limit, offset = _page(rows, limit, offset)
    return {
        "tasks": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/facts")
async def api_facts(q: str = "", limit: int = 20, offset: int = 0,
                    space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
    rows = await asyncio.to_thread(
        space.assistant.facts.search, q or None, None, None, 500
    )
    page, total, limit, offset = _page(rows, limit, offset)
    return {
        "facts": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/entities")
async def api_entities(q: str = "", type: str = None, limit: int = 20,
                       offset: int = 0, space: Space = Depends(current_space),
                       _auth=Depends(require_api_token)):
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
    page, total, limit, offset = _page(rows, limit, offset)
    return {
        "entities": page,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.delete("/api/memories/{memory_id}")
async def api_delete_memory(memory_id: int, confirm: bool = False,
                            space: Space = Depends(current_space),
                            _auth=Depends(require_api_token)):
    _require_confirm(confirm)
    ok = await asyncio.to_thread(space.assistant.memory.delete_by_id, memory_id)
    if not ok:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return {"ok": True}


@app.delete("/api/items/{item_id}")
async def api_delete_item(item_id: int, confirm: bool = False,
                          space: Space = Depends(current_space),
                          _auth=Depends(require_api_token)):
    _require_confirm(confirm)
    deleted = await asyncio.to_thread(
        space.assistant.items.delete_by_id, item_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="物品不存在")
    return {"ok": True, "deleted": deleted}


@app.delete("/api/facts/{fact_id}")
async def api_delete_fact(fact_id: int, confirm: bool = False,
                          space: Space = Depends(current_space),
                          _auth=Depends(require_api_token)):
    _require_confirm(confirm)
    deleted = await asyncio.to_thread(
        space.assistant.facts.delete_by_id, fact_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="事实不存在")
    return {"ok": True, "deleted": deleted}


@app.delete("/api/tasks/{task_id}")
async def api_delete_task(task_id: int, confirm: bool = False,
                          space: Space = Depends(current_space),
                          _auth=Depends(require_api_token)):
    _require_confirm(confirm)
    deleted = await asyncio.to_thread(
        space.assistant.tasks.delete_by_id, task_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True, "deleted": deleted}


@app.patch("/api/tasks/{task_id}")
async def api_update_task(task_id: int, req: TaskUpdate,
                          space: Space = Depends(current_space),
                          _auth=Depends(require_api_token)):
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


@app.post("/api/tasks/{task_id}/complete")
async def api_task_complete(task_id: int,
                            space: Space = Depends(current_space),
                            _auth=Depends(require_api_token)):
    ok = await asyncio.to_thread(space.assistant.tasks.complete, task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在或已完成")
    # 周期任务「完成」只是跳过这一次：把下一次的时间带回前端，卡片别写「已完成」
    task = await asyncio.to_thread(space.assistant.tasks.get, task_id)
    return {"ok": True, "task": task}


@app.post("/api/tasks/{task_id}/cancel")
async def api_task_cancel(task_id: int,
                          space: Space = Depends(current_space),
                          _auth=Depends(require_api_token)):
    ok = await asyncio.to_thread(space.assistant.tasks.cancel, task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在或已结束")
    return {"ok": True}


@app.post("/api/tasks/{task_id}/postpone")
async def api_task_postpone(task_id: int, req: TaskPostpone,
                            space: Space = Depends(current_space),
                            _auth=Depends(require_api_token)):
    due_at = (req.due_at or "").strip()
    if req.preset:
        text = POSTPONE_PRESETS.get(req.preset)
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


@app.get("/api/config")
async def api_config(_auth=Depends(require_api_token)):
    return {"ok": True, **_safe_config()}


@app.patch("/api/config")
async def api_config_update(req: ConfigUpdate, _auth=Depends(require_api_token)):
    updates = {}
    for key, value in req.values.items():
        try:
            updates[key] = _coerce_config_value(key, value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if not updates:
        raise HTTPException(status_code=400, detail="没有可更新的配置")

    await asyncio.to_thread(_update_env, updates)
    return {
        "ok": True,
        "restart_required": True,
        "updated": sorted(updates),
    }


@app.get("/api/push/key")
async def api_push_key(_auth=Depends(require_api_token)):
    """下发前端订阅用的公钥；私钥永不出现在响应里。"""
    enabled = bool(
        PUSH_ENABLED and VAPID_PUBLIC_KEY and push_sender is not None
        and push_sender.available
    )
    return {
        "ok": True,
        "enabled": enabled,
        "publicKey": VAPID_PUBLIC_KEY if enabled else "",
    }


@app.post("/api/push/subscribe")
async def api_push_subscribe(req: PushSubscribeRequest, _auth=Depends(require_api_token)):
    if push_store is None:
        raise HTTPException(status_code=503, detail="推送存储未初始化")
    if not req.endpoint.startswith("https://"):
        raise HTTPException(status_code=400, detail="endpoint 必须是 https 地址")
    try:
        await asyncio.to_thread(
            push_store.save,
            req.endpoint,
            req.keys.p256dh,
            req.keys.auth,
            req.user_agent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    total = await asyncio.to_thread(push_store.count_active)
    return {"ok": True, "subscriptions": total}


@app.post("/api/push/unsubscribe")
async def api_push_unsubscribe(req: PushEndpointRequest, _auth=Depends(require_api_token)):
    if push_store is None:
        raise HTTPException(status_code=503, detail="推送存储未初始化")
    removed = await asyncio.to_thread(push_store.remove, req.endpoint)
    total = await asyncio.to_thread(push_store.count_active)
    return {"ok": True, "removed": removed, "subscriptions": total}


@app.post("/api/push/notify")
async def api_push_notify(req: PushNotifyRequest, _auth=Depends(require_api_token)):
    """推一条普通通知（不是提醒）：本机自检、备份失败这类要让人知道的事。

    和 /api/push/test 的区别：文案由调用方给，标题也是；不带任务绑定，
    点了只打开首页。D90 的 update 脚本就靠它报错。
    """
    body = (req.body or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="body 不能为空")
    if push_sender is None or not push_sender.available:
        raise HTTPException(status_code=503, detail="服务端未配置推送密钥")
    title = (req.title or "小马").strip()[:40] or "小马"
    sent, removed, failed = await _send_push(
        body[:500], {"tag": (req.tag or "xiaoma-alert")[:40]}, title=title,
    )
    return {"ok": sent > 0, "sent": sent, "removed": removed, "failed": failed}


@app.post("/api/push/test")
async def api_push_test(_auth=Depends(require_api_token)):
    if push_sender is None or not push_sender.available:
        raise HTTPException(status_code=503, detail="服务端未配置推送密钥")
    sent, removed, failed = await _send_push("推送测试：这是一条来自小马的提醒", {
        "type": "reminder",
        "tag": "push-test",
    })
    total = await asyncio.to_thread(push_store.count_active)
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


@app.post("/api/asr")
async def api_asr(file: UploadFile = File(...), _auth=Depends(require_api_token)):
    """语音转文字（设备网关用）：只识别，不进 agent。"""
    if stt is None:
        raise HTTPException(status_code=503, detail="语音识别未就绪")
    if not file.filename or not file.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail="仅支持 WAV 音频")

    tmp_path = None
    try:
        tmp_path = await _save_upload(file, ".wav")
        async with stt_lock:
            text = await asyncio.to_thread(stt.transcribe, tmp_path)
    except HTTPException:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"识别失败: {exc}")
    finally:
        await file.close()
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    return {"ok": True, "text": str(text or "").strip()}


@app.post("/api/tts")
async def api_tts(req: TtsRequest, _auth=Depends(require_api_token)):
    """文字转语音（设备网关用）：返回 mp3 字节，交给调用方转 Opus。

    Edge TTS 偶发 NoAudioReceived（对端直接断流），重试一次再报错；
    设备端等不起长尾失败，宁可多一次请求。
    """
    if tts is None:
        raise HTTPException(status_code=503, detail="语音合成未就绪")
    data = b""
    for _attempt in range(2):
        try:
            data = await tts.synthesize_bytes(req.text)
        except Exception:
            traceback.print_exc()
            data = b""
        if data:
            break
    if not data:
        raise HTTPException(status_code=502, detail="语音合成失败")
    return Response(content=data, media_type="audio/mpeg")


@app.post("/api/ask")
async def api_ask(req: AskRequest, space: Space = Depends(current_space),
                  _auth=Depends(require_api_token)):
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
        payload["audio"] = await _synthesize(result.get("reply", ""))
    return payload


@app.post("/v1/chat/completions")
async def api_chat_completions(req: ChatCompletionRequest,
                               _auth=Depends(require_api_token)):
    """OpenAI 兼容入口：让 xiaozhi-server 把整轮对话直接交给家里的 Agent。

    语音终端那边只做 VAD/ASR/TTS，理解和工具调用全在这里，避免两套 agent。
    """
    if assistant is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")

    message = _last_user_message(req.messages)
    text, images = _user_text_and_images(message)

    created = int(time.time())
    completion_id = "chatcmpl-" + secrets.token_hex(8)
    model = req.model or "xiaoma"

    # 看图：摄像头拍完把图传到小智的 vision 端点，那边再转到这里。
    # 照片只在这一句里用一次，不落盘、不进记忆，也不走 agent（不是一次对话）。
    if images:
        reply = await asyncio.to_thread(
            assistant.describe_image,
            text or "看看画面里有什么",
            images,
            client_id="xiaozhi",
        )
        if req.stream:
            return StreamingResponse(
                _chat_completion_reply(reply, completion_id, created, model),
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
    camera_tool = _camera_tool_name(req.tools)
    device_camera = camera_tool is not None
    # 服务端插件（结束会话）：模型能调，执行在服务端，我们只转交
    extra_tools = _passthrough_tools(req.tools)

    if req.stream:
        # 先把 head 发出去，再在后台线程跑 agent loop，按 delta 实时下发，
        # 让语音端第一句就能开始合成。
        return StreamingResponse(
            _chat_completion_stream(
                text, completion_id, created, model, device_camera, camera_tool,
                extra_tools=extra_tools,
            ),
            media_type="text/event-stream",
        )

    try:
        result = await asyncio.to_thread(
            assistant.process_text, text, "xiaozhi", device_camera=device_camera,
            extra_tools=extra_tools,
        )
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"处理失败: {exc}")

    # 要看东西：不生成回复，回一个 tool_calls 让 xiaozhi 驱动设备拍照
    device_call = result.get("device_call")
    if device_call:
        arguments = json.dumps(device_call.get("arguments") or {}, ensure_ascii=False)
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
                            "name": _device_call_name(device_call, camera_tool),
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


@app.get("/api/events")
async def api_events(role: str = "browser", _auth=Depends(require_api_token)):
    """SSE 事件流：主动推送到期提醒。

    前端用 fetch 流式读取（EventSource 无法携带 Authorization 头）。
    每个连接一个队列，提醒循环通过 _broadcast 投递。

    role=device 是给小智服务端的提醒桥接器用的：和其他两端同时收到（D91），
    事件里不带 mp3（设备用自己的 TTS 念）。其余情况都按网页处理。
    """
    if role not in ("browser", "device"):
        raise HTTPException(status_code=400, detail="role 只能是 browser 或 device")

    queue = asyncio.Queue(maxsize=50)
    targets = _device_subscribers if role == "device" else _subscribers
    targets.add(queue)

    async def event_stream():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=25)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"  # 心跳，防代理/浏览器断流
                    continue
                yield f"data: {payload}\n\n"
        finally:
            targets.discard(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chat")
async def api_chat(req: ChatRequest, space: Space = Depends(current_space),
                   _auth=Depends(require_api_token)):
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="text 不能为空")

    attachment = None
    if req.file_id:
        attachment = _get_print_file(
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
        "memories": _slim_memories(result.get("memories", [])),
        "text": req.text,
        "audio": await _synthesize(result.get("reply", "")),
        "used_tools": result.get("used_tools", []),
        "domain": result.get("domain", "chat"),
        "action": result.get("action", "chat"),
        "pending_action": result.get("pending_action"),
    }


@app.post("/api/print/files")
async def api_print_upload(file: UploadFile = File(...), client_id: str = Form(""),
                           space: Space = Depends(current_space),
                           _auth=Depends(require_api_token)):
    """接收待打印文件（D61/D65）：落持久目录，返回 file_id，随下一条聊天消息使用。"""
    store = space.print_store
    if space.assistant is None or store is None:
        raise HTTPException(status_code=503, detail="服务尚未就绪")
    # 打印机是物理设备，不分空间：状态统一用默认那份（只查一次 CUPS）
    detail = await asyncio.to_thread(assistant.printer_status)
    available = detail.get("available")
    if not available and detail.get("state") == "checking":
        # 后台正在检测（打印机断电要等超时）：别急着拒绝，用启动时的结论兜一下
        available = bool(getattr(assistant, "printer_ready", False))
    if not available:
        reason = detail.get("error") or (
            "正在检测打印机，稍后再试"
            if detail.get("state") == "checking" else "Linux 服务器需要 CUPS"
        )
        raise HTTPException(status_code=503, detail="打印机不可用：%s" % reason)
    if len(client_id) > MAX_CLIENT_ID_CHARS:
        raise HTTPException(status_code=422, detail="client_id 过长")

    original = os.path.basename(file.filename or "").strip()
    ext = os.path.splitext(original)[1].lower()
    if not original or ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail="不支持的文件类型；支持 PDF、图片、TXT/Markdown、Office",
        )

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件太大，最多 10MB")

    file_id = uuid.uuid4().hex
    folder = space.print_dir
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, file_id + ext)
    with open(path, "wb") as fh:
        fh.write(data)
    try:
        validate_file(path, original)
    except PrintError as exc:
        try:
            os.remove(path)
        except OSError:
            pass
        raise HTTPException(status_code=415, detail=str(exc))

    kind = kind_of(original)
    if kind == "office" and not office_available():
        try:
            os.remove(path)
        except OSError:
            pass
        raise HTTPException(
            status_code=415,
            detail="服务器没装 LibreOffice，Office 文档先另存为 PDF 再发",
        )
    pages = pdf_page_count(path) if kind == "pdf" else None
    _purge_print_files(store=store)
    store.add(
        file_id, original, path, kind=kind, size=len(data),
        pages=pages, client_id=(client_id or "").strip(), source="upload",
    )
    return {
        "file_id": file_id,
        "name": original,
        "kind": kind,
        "size": len(data),
        "pages": pages,
    }


@app.post("/api/voice")
async def api_voice(file: UploadFile = File(...), client_id: str = Form(""),
                    task_id: Optional[int] = Form(None),
                    item_id: Optional[int] = Form(None),
                    space: Space = Depends(current_space),
                    _auth=Depends(require_api_token)):
    if stt is None:
        raise HTTPException(
            status_code=503, detail="语音识别未启用（STT_ENABLED=0）"
        )
    if len(client_id) > MAX_CLIENT_ID_CHARS:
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
        tmp_path = await _save_upload(file, ext)
        async with stt_lock:
            result = await asyncio.to_thread(
                _handle_voice_sync, tmp_path, client_id, task_id,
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
        "memories": _slim_memories(result.get("memories", [])),
        "text": result.get("text", ""),
        "audio": await _synthesize(result.get("reply", "")),
        "used_tools": result.get("used_tools", []),
        "domain": result.get("domain", "chat"),
        "action": result.get("action", "chat"),
        "pending_action": result.get("pending_action"),
    }


# ---------- 静态客户端 ----------

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index():
    response = FileResponse(os.path.join(STATIC_DIR, "index.html"))
    # iOS 的启发式缓存很凶：没有 Cache-Control 时会把 HTML 存很久，装了主屏图标
    # 之后一直看到旧界面。首页必须每次回源校验（带 ETag，没变就是 304）。
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/manifest.json")
async def manifest():
    """PWA 清单：安卓 Chrome / iOS Safari 靠它识别「可安装」。"""
    response = FileResponse(
        os.path.join(STATIC_DIR, "manifest.json"),
        media_type="application/manifest+json",
    )
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/sw.js")
async def service_worker():
    """Service Worker 必须挂在根路径，作用域才是整个站点。"""
    path = os.path.join(STATIC_DIR, "sw.js")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Service worker 未生成")
    response = FileResponse(path, media_type="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


if __name__ == "__main__":
    import uvicorn

    _check_exposure()
    uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT, log_level="info")
