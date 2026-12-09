"""集中配置 - 所有可调参数从 .env 加载

密钥等敏感信息只放在本地 .env（已被 .gitignore 排除），
随 GitHub 上传的只有 .env.example 模板。
"""
import os

from dotenv import load_dotenv

load_dotenv()
# 网页「设置」保存的配置写在这份覆盖文件里（数据卷上），**优先于 `.env`**。
# 为什么不写回 `.env`：容器里那份属于另一个 uid，单文件挂载既读不了也写不了
# （2026-12-08 踩过：PATCH 200 但宿主机 `.env` 没变、重启即丢）。
# `override=True` 让这里的键盖住 `.env` 里的同名字段。
_CONFIG_OVERRIDE = os.environ.get("CONFIG_OVERRIDE_PATH") or os.path.join(
    os.environ.get("DATA_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data"),
    "config-override.env")
load_dotenv(_CONFIG_OVERRIDE, override=True)


def _app_version():
    """版本号只写在仓库根的 `VERSION` 里，发版时改那一处。

    读不到就回 "dev"（本地直跑、还没打 tag 的部署不该因为缺文件启动失败）。
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read().strip() or "dev"
    except OSError:
        return "dev"


APP_VERSION = _app_version()


def _get(key, default):
    """读取环境变量，空值回退默认。"""
    val = os.environ.get(key)
    return val if val not in (None, "") else default


def _get_float(key, default):
    try:
        return float(_get(key, default))
    except (TypeError, ValueError):
        return default


def _get_int(key, default):
    try:
        return int(float(_get(key, default)))
    except (TypeError, ValueError):
        return default


def _get_bool(key, default):
    """1/true/yes/on 都算开；其余按关处理。"""
    val = str(_get(key, "1" if default else "0")).strip().lower()
    return val in ("1", "true", "yes", "on")


def _get_clock(key, default):
    """HH:MM → (时, 分)。写错就退回默认值：一个配置项不该拦住启动。"""
    raw = str(_get(key, "") or "").strip()
    try:
        hour, _, minute = raw.partition(":")
        hour, minute = int(hour), int(minute)
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour, minute
    except ValueError:
        pass
    return default


# ---- LLM（远端 OpenAI 兼容网关）----
LLM_BASE_URL = _get("LLM_BASE_URL", "")
LLM_API_KEY = _get("LLM_API_KEY", "")
LLM_MODEL = _get("LLM_MODEL", "")
# 第一轮（决策/调工具）可换更快的模型；留空表示两轮都用 LLM_MODEL
LLM_MODEL_DECISION = _get("LLM_MODEL_DECISION", "")
# 思考模式：值原样传给网关（commandcode: off 关闭 / low…max 按档位；aisp: none 关闭）
# 留空表示不传该参数；网关不认这个字段时留空，改用 LLM_CHAT_TEMPLATE_KWARGS
LLM_REASONING_EFFORT = _get("LLM_REASONING_EFFORT", "")
# 模型自己调 set_thinking(true) 后用的思考档位；语音场景默认 off，需要时再升。
LLM_THINKING_EFFORT = _get("LLM_THINKING_EFFORT", "medium")
# 记不记录「这轮有没有开思考」（data/thinking.jsonl，调试用，可关）
THINKING_LOG_ENABLED = _get_int("THINKING_LOG_ENABLED", 1)
# 记不记录每次 LLM 调用的用量（data/usage.jsonl：模型、输入/输出 token、耗时）。
# 和思考日志一样是观测数据，删了不影响回答；用来回答「这个月花了多少」。
USAGE_LOG_ENABLED = _get_int("USAGE_LOG_ENABLED", 1)
# 单价（元 / 百万 token），只用来把 token 折算成钱；留 0 就只显示 token。
# 各家价格差很多（还分缓存命中/未命中），这里不猜默认值，照账单填自己的。
LLM_PRICE_INPUT = _get_float("LLM_PRICE_INPUT", 0)
LLM_PRICE_OUTPUT = _get_float("LLM_PRICE_OUTPUT", 0)
# 部分后端（llama.cpp / vLLM）用 chat_template_kwargs 关思考，值是 JSON，如
# LLM_CHAT_TEMPLATE_KWARGS={"enable_thinking": false}
LLM_CHAT_TEMPLATE_KWARGS = _get("LLM_CHAT_TEMPLATE_KWARGS", "")
# 可选：访问 LLM 网关走本机代理，如 http://127.0.0.1:10808。
# 留空 = 交给 requests 的默认行为。2026-11-23 实测：同一条请求直连 65 s、
# 走本机代理 4.7 s（NO_PROXY 设了值会让 requests 跳过 Windows 注册表代理）。
LLM_PROXY = _get("LLM_PROXY", "")
# 上网搜索/抓页面走哪个代理；留空 = 直连（默认不借 LLM_PROXY）。
WEB_PROXY = _get("WEB_PROXY", "")
# 可选：Google 可编程搜索（Custom Search JSON API）。网页版只回 JS 壳，
# 抓不到结果；两个都填了才在必应之后试 Google，留空就跳过。
GOOGLE_SEARCH_KEY = _get("GOOGLE_SEARCH_KEY", "")
GOOGLE_SEARCH_CX = _get("GOOGLE_SEARCH_CX", "")

# 看一眼之后，画面描述在会话里保留多久（秒）。只在内存里，不进记忆库：
# 用户拍完接着问「那是什么牌子」要能接上，但三天后还拿旧画面回答就是错的。
VISION_CONTEXT_SECONDS = _get_int("VISION_CONTEXT_SECONDS", 180)

# ---- TTS 语音合成 ----
TTS_VOICE = _get("TTS_VOICE", "zh-CN-XiaoxiaoNeural")
# ---- 本地 TTS（D145 / D151 / D154）----
# edge-tts 是微软的云接口，音色最好；本地 VITS 用 sherpa-onnx 合成，断网可用。
# 三个档位：
#   edge    （默认）edge 主用、本地兜底，失败后 60 秒内走本地再试 edge
#   local   本地主用，起不来回落 edge
#   offline 只用本地、绝不碰网络（断网/离线部署用这个，没有 10 秒连接超时）
# 模型放数据卷、用 scripts/fetch_tts_model.py 下（走 hf-mirror，无需代理）。
TTS_BACKEND = _get("TTS_BACKEND", "edge")
# edge-tts 连不上微软时等多久放弃（秒）。出厂 10 秒，断网时要干等这么久才轮到
# 本地兜底；部署在弱网里可调到 3–4 秒。设 0/负数会被 TTS 类兜回 10。
TTS_EDGE_CONNECT_TIMEOUT = _get_int("TTS_EDGE_CONNECT_TIMEOUT", 4)
# 模型目录。默认用 fanchen-C：真机盲听时它的音色（#4/#5/#6/#9 那批）最「实」，
# zh-ll 听起来偏气声（2026-12-06 用户定）。换模型只是改这个路径。
#   男声单音色：vits-zh-hf-fanchen-wnj / 中英：vits-melo-tts-zh_en / 5音色：vits-zh-ll
TTS_LOCAL_MODEL_NAME = "vits-zh-hf-fanchen-C"
TTS_LOCAL_MODEL_DIR = _get("TTS_LOCAL_MODEL_DIR", "")
# 音色编号。fanchen-C 共 187 个（12 个男声在 #40/#58/#69/#74/#100/#107/#119/#124 等），
# 默认 #50（女声）。常用备选：#69（男）、#124（最低沉男声）。
TTS_LOCAL_SPEAKER = _get_int("TTS_LOCAL_SPEAKER", 50)
# 合成线程数：和 ASR 抢同一批核，默认 2，机器空闲再调高
TTS_LOCAL_THREADS = _get_int("TTS_LOCAL_THREADS", 2)
# 语速：这几个模型本身偏慢，1.15–1.3 还能保持自然；先给 1.0，觉得慢再调
TTS_LOCAL_SPEED = _get_float("TTS_LOCAL_SPEED", 1.0)

# ---- STT 语音识别 ----
# 关掉后服务端不加载 FunASR（首跑省 900MB 下载），/api/voice 返回 503；文字入口不受影响
STT_ENABLED = _get_bool("STT_ENABLED", True)
STT_MODEL = _get("STT_MODEL", "iic/SenseVoiceSmall")
STT_LANGUAGE = _get("STT_LANGUAGE", "zh")

# ---- 数据目录 ----
# 所有库默认都在 DATA_DIR 下；单独设 *_DB_PATH 的仍以它为优先（迁移/测试用）
DATA_DIR = _get("DATA_DIR", "./data")
# 本地 TTS 的默认模型路径要拼 DATA_DIR，所以放在这里解析（上面那段只留名字）
TTS_LOCAL_MODEL_DIR = TTS_LOCAL_MODEL_DIR or os.path.join(
    DATA_DIR, "models", "tts", TTS_LOCAL_MODEL_NAME)


def _db_path(filename, key):
    return _get(key, os.path.join(DATA_DIR, filename))


# ---- 记忆存储 ----
MEMORY_DB_PATH = _db_path("memory.db", "MEMORY_DB_PATH")
ITEMS_DB_PATH = _db_path("items.db", "ITEMS_DB_PATH")

# ---- Agent 状态（实体 / 待澄清动作）----
AGENT_DB_PATH = _db_path("agent.db", "AGENT_DB_PATH")
# 声纹库（谁的声音像谁）：名字 + embedding，不存原始录音
SPEAKERS_DB_PATH = _db_path("speakers.db", "SPEAKERS_DB_PATH")
PENDING_ACTION_TTL_SECONDS = _get_int("PENDING_ACTION_TTL_SECONDS", 30 * 60)
PROPOSAL_DEDUPE_SECONDS = _get_int("PROPOSAL_DEDUPE_SECONDS", 5 * 60)
# 弱模型模式：写操作是否先复述参数等确认
#   0/off     关闭（默认，大模型直接用）
#   1/all     四个写工具全部确认
#   tasks     只确认任务（误提醒代价最高），物品/记忆/事实直接写
CONFIRM_WRITE_ACTIONS = _get("CONFIRM_WRITE_ACTIONS", "0")

# ---- 本地第一轮工具路由（D137）----
# 用微调过的 2B（llama.cpp 的 OpenAI 兼容端点）先决定调哪个工具，
# 决定不了或服务没开就照旧走云端。只影响白名单里的工具，不改变任何护栏。
LOCAL_ROUTER_ENABLED = _get_int("LOCAL_ROUTER_ENABLED", 0)
LOCAL_ROUTER_URL = _get("LOCAL_ROUTER_URL", "http://127.0.0.1:18084/v1/chat/completions")
LOCAL_ROUTER_TIMEOUT = _get_float("LOCAL_ROUTER_TIMEOUT", 1.5)
# 训练时覆盖的工具名，必须和模型一致；新增/改名要重训（见 ROADMAP D132–D135）
# D153 起把「完成/改期/取消/改任务」也放进来：它们要 `task_id`，所以
# `Assistant._router_tasks_note` 会把当前任务清单喂给路由，`guard` 再兜一道。
LOCAL_ROUTER_TOOLS = _get(
    "LOCAL_ROUTER_TOOLS",
    "task_add,task_list,task_complete,task_postpone,task_cancel,task_update,"
    "item_add,item_search,memory_store,memory_search,"
    "fact_store,fact_search,weather_query,time_now,calc,web_search,"
    "family_search,home_query",
)

# ---- 通用任务与结构化事实 ----
TASKS_DB_PATH = _db_path("tasks.db", "TASKS_DB_PATH")
FACTS_DB_PATH = _db_path("facts.db", "FACTS_DB_PATH")

# ---- 对话记录与画像提炼（D84）----
# 只留最近几天：给「昨天说到哪」和夜间画像提炼当原料，过期自动删。
# 原文是用户说过的话，属于敏感数据——保留期要短，设置页能看、能清、能关。
DIALOGUE_DB_PATH = _db_path("dialogue.db", "DIALOGUE_DB_PATH")
DIALOGUE_ENABLED = _get_int("DIALOGUE_ENABLED", 1)
DIALOGUE_KEEP_DAYS = _get_int("DIALOGUE_KEEP_DAYS", 7)
# 事件流水（D101）：看板「最近」那条时间线（门锁/灯 + 提醒念过的几句）。
# 只记结论，保留期短一点：一周够回看「这几天家里发生过什么」。
EVENT_KEEP_DAYS = _get_int("EVENT_KEEP_DAYS", 7)
# 夜间从昨天的对话里找稳定偏好，只写「候选」等用户点头（D59 的确认制不变）
PROFILE_MINING_ENABLED = _get_int("PROFILE_MINING_ENABLED", 1)

# ---- 音频录制 ----
SAMPLE_RATE = _get_int("SAMPLE_RATE", 16000)
CHUNK_SIZE = _get_int("CHUNK_SIZE", 1024)
MAX_RECORD_SECONDS = _get_int("MAX_RECORD_SECONDS", 15)
SILENCE_THRESHOLD = _get_float("SILENCE_THRESHOLD", 0.015)
SILENCE_DURATION = _get_float("SILENCE_DURATION", 1.2)

# ---- Web 服务端 ----
SERVER_HOST = _get("SERVER_HOST", "127.0.0.1")
SERVER_PORT = _get_int("SERVER_PORT", 8000)
API_TOKEN = _get("API_TOKEN", "")
# MCP 接入点（外部 MCP 客户端出站连接，如小智服务端）。空 = 不启用，避免默认开一个能写库的入口
MCP_TOKEN = _get("MCP_TOKEN", "")
# 设备待机屏只读接口（时间/天气/今天待办）。空 = 不启用；单独一个令牌，
# 别把完整 API_TOKEN 编进固件——设备丢了也只泄露「今天有什么事」。
DISPLAY_TOKEN = _get("DISPLAY_TOKEN", "")
# 设备语音协议（D96）：小马自己接 ESP32 的 WebSocket，替掉小智服务端。
# 空 = 不启用，和 MCP 一样不能默认对外；设备从 OTA 应答里拿它，不编进固件。
DEVICE_TOKEN = _get("DEVICE_TOKEN", "")
# 原型阶段的固定「识别结果」：识别（sherpa-onnx）是下一步，先拿它验协议。
# 留空就只握手、不回话——宁可安静，也不假装听懂了。
DEVICE_STUB_TEXT = _get("DEVICE_STUB_TEXT", "")
# 设备该连回来的地址；留空按设备访问我们时的 Host 头拼，局域网直连不用配
DEVICE_WS_URL = _get("DEVICE_WS_URL", "")
# 设备语音识别（D96 阶段②）：sherpa-onnx 跑 SenseVoice int8。模型 228MB、
# 载入后常驻约 400MB，放数据卷不进镜像；用 scripts/fetch_asr_model.py 下。
DEVICE_ASR_MODEL_DIR = _get(
    "DEVICE_ASR_MODEL_DIR", os.path.join(DATA_DIR, "models", "sense_voice")
)
DEVICE_ASR_THREADS = _get_int("DEVICE_ASR_THREADS", 2)
# 设备语音的「说完了」判断（D96 阶段②）：AEC 开着时固件用 realtime 模式，从不发
# `listen stop`，只能由服务端判断换气停顿。silero VAD 只有 2MB，和 ASR 一起下。
DEVICE_VAD_MODEL = _get(
    "DEVICE_VAD_MODEL", os.path.join(DATA_DIR, "models", "silero_vad.onnx")
)
# 说过话之后连续静音多久算说完；太短会切碎长句，太长用户要干等
DEVICE_VAD_SILENCE_MS = _get_int("DEVICE_VAD_SILENCE_MS", 600)
# 声纹（阶段④）：谁在说话。CAM++ 模型 28MB，和 ASR/VAD 同一个运行时。
# 只用来称呼和挑画像，**不作凭据**（D88）：认错也只能叫错名字。
DEVICE_SPEAKER_MODEL = _get(
    "DEVICE_SPEAKER_MODEL", os.path.join(DATA_DIR, "models", "speaker.onnx")
)
# 余弦相似度阈值：认不出比叫错人好，别为了「都能认出来」调低
DEVICE_SPEAKER_THRESHOLD = _get_float("DEVICE_SPEAKER_THRESHOLD", 0.65)
# 没认出声纹的这一轮怎么处理（D110）：
#   answer = 照常回答（旧行为，声纹只用来称呼）
#   ignore = 静默回待机，不出声、不进对话记录（电视/背景音误唤醒时用）
#   brief  = 回一句「没听出是谁，先不聊了」再回待机
# 只在「库里已登记过人、音频够长、识别没出错」时生效；一个人都没登记时认不出是
# 必然的，按 ignore 会把全家挡在外面，所以自动退回 answer。
DEVICE_UNKNOWN_SPEAKER = _get("DEVICE_UNKNOWN_SPEAKER", "ignore").strip().lower()
# 声纹判定至少要这么长的音频（秒）。2026-12-09 实测（CAM++，合成音色）：
# 0.5 秒时家人 0.769、陌生人 0.17–0.23，阈值 0.65 分得开；0.3 秒才塌到 0.25。
# 所以 0.5 秒是「能信」的下限。调高会漏掉更短的电视句子，调低会把家里人的
# 短句误拦——短句被拦等于设备没反应，宁可漏一点噪声也别把主人晾着（D110）。
DEVICE_SPEAKER_MIN_SECONDS = _get_float("DEVICE_SPEAKER_MIN_SECONDS", 0.5)
# 唤醒应答延后（秒，D158）：设备是**本地唤醒**的，唤醒那一刻服务端还没有任何音频，
# 立刻说「在呢」等于谁来都应。延后这么久，如果这段时间里已经有人开始说话，就
# 不出声，等这一轮声纹判完再决定——电视/短视频说「小马」因此完全没回应。
# 只喊一声「小马」就等的，照样在延后之后应答。设 0 退回「一唤醒就应答」的旧行为。
DEVICE_WAKE_ACK_DELAY = _get_float("DEVICE_WAKE_ACK_DELAY", 0.7)
# 流式播报（2026-11-30，B 方案）：只对「这一轮确定没有写入」的最终回答边生成
# 边合成；第一轮不流（模型可能在同一条消息里边说边调写工具）。播放管线出问题时
# 设 0 退回整段播报，行为与以前一致。
DEVICE_STREAM_REPLY = _get_bool("DEVICE_STREAM_REPLY", True)
# 唤醒词文本（阶段④）：设备唤醒后把命中的那个词当第一条话发上来，
# 不能当成用户请求丢给模型。逗号分隔，和固件 sdkconfig 里那几组对应。
DEVICE_WAKE_WORDS = _get("DEVICE_WAKE_WORDS", "小马,小马小马,你好小马,小牛马")
# 被叫醒时回一句（别太热情，也别让用户对着空气等）；留空就只是安静待命
DEVICE_WAKE_ACK = _get("DEVICE_WAKE_ACK", "在呢，你说。")
MAX_TEXT_CHARS = _get_int("MAX_TEXT_CHARS", 2000)
MAX_CLIENT_ID_CHARS = _get_int("MAX_CLIENT_ID_CHARS", 128)
MAX_UPLOAD_BYTES = _get_int("MAX_UPLOAD_BYTES", 10 * 1024 * 1024)

# ---- 执行通道（D86）----
# run_shell / run_python 交给另一个 uid 的常驻进程跑（容器里是 work 用户），
# 这样模型的代码读不到也改不到 /data 下的正式库。套接字不存在时退回本机运行，
# 那是开发机/Windows 的行为；容器里由 docker-entrypoint.sh 拉起。
SHELL_WORKER_SOCKET = _get("SHELL_WORKER_SOCKET", "/run/xiaoma/shell.sock")
MAX_AUDIO_SECONDS = _get_int("MAX_AUDIO_SECONDS", 30)
SESSION_TTL_SECONDS = _get_int("SESSION_TTL_SECONDS", 24 * 60 * 60)

# ---- 工具描述精简（D150）----
# 55 个工具的 schema 约 2.6 万字符，是首轮 prompt 一万 token 的大头。
# 置 1 时只把 description 压到第一句（参数名/enum/required 不动），实测省约三成。
# 默认关：先在评测里比对工具选择率，确认不掉再开。
TOOL_SCHEMA_SLIM = _get_int("TOOL_SCHEMA_SLIM", 0)
MAX_SESSIONS = _get_int("MAX_SESSIONS", 1000)

# ---- 唤醒词（CLI 常驻监听）----
WAKE_WORD = _get("WAKE_WORD", "小马")
WAKE_WORD_MAX_SECONDS = _get_int("WAKE_WORD_MAX_SECONDS", 8)
WAKE_ACK_TEXT = _get("WAKE_ACK_TEXT", "我在")

# ---- 多轮对话上下文（注入 agent 的历史轮次）----
SESSION_CONTEXT_TURNS = _get_int("SESSION_CONTEXT_TURNS", 5)
SESSION_CONTEXT_MAX_CHARS = _get_int("SESSION_CONTEXT_MAX_CHARS", 300)

# ---- 智能家居（Home Assistant 当设备网关）----
# HA 里装小米官方集成（Xiaomi Home），小马只跟 HA 的本地 REST 说话，
# 不直接碰小米云，也不碰 miIO 协议。
HOME_BASE_URL = _get("HOME_BASE_URL", "http://127.0.0.1:8123")
# 长期访问令牌（HA 个人资料 → 安全 → 长期访问令牌）。留空则不注册设备工具。
HOME_TOKEN = _get("HOME_TOKEN", "")
HOME_TIMEOUT_SECONDS = _get_float("HOME_TIMEOUT_SECONDS", 5)
# 小马认识哪些设备：逗号分隔，可写成 `entity_id=别名`。
# MIoT 会把每个属性都变成一个实体（一台空调 60 多个），不做白名单根本没法读。
# 留空则回退到自动过滤，效果很差，仅用于快速看一眼。
HOME_DEVICES = _get("HOME_DEVICES", "")
# 允许语音直接控制的设备：逗号分隔 entity_id，或 `light.` 这样的域前缀。
# 留空 = 全部只读；门锁/燃气/热水器必须显式列出且每次确认。
HOME_CONTROL_ALLOW = _get("HOME_CONTROL_ALLOW", "")
# 设备主动提醒：滤芯余量跌破这个百分比就提醒；同一设备多久内不重复提醒
HOME_FILTER_ALERT_PERCENT = _get_float("HOME_FILTER_ALERT_PERCENT", 10)
HOME_ALERT_COOLDOWN_HOURS = _get_int("HOME_ALERT_COOLDOWN_HOURS", 24)
# 盯哪些 event 实体（逗号分隔），如摄像头「有人出现了」。留空 = 不盯，
# 因为移动侦测的触发频率按小时算，默认开会把客厅变成刷屏机器。
HOME_WATCH_EVENTS = _get("HOME_WATCH_EVENTS", "")
HOME_EVENT_COOLDOWN_SECONDS = _get_int("HOME_EVENT_COOLDOWN_SECONDS", 600)
# 门锁事件里的「操作ID」是锁上报的凭据编号，换成名字才好念：
# `501=爸爸,2001=爸爸,2004=妈妈`。人脸和指纹各一个号，同一人可能要写两遍。
# 不配就念「501 号用户」——听见编号再补，比先去哪里查编号现实。
HOME_LOCK_USERS = _get("HOME_LOCK_USERS", "")
# 门锁事件的冷却（秒）：默认 0 = 每条都报。10 分钟里进来两个人，
# 第二个不能被普通事件的冷却吞掉；重复上报靠时间戳去重。
HOME_LOCK_COOLDOWN_SECONDS = _get_int("HOME_LOCK_COOLDOWN_SECONDS", 0)
# 设备巡检间隔：门铃/有人停留这类事件等 60 秒就没意义了，单独跑短周期
HOME_SCAN_SECONDS = _get_int("HOME_SCAN_SECONDS", 15)

# ---- 天气 ----
# 默认走 Open-Meteo（不需要 key）：填 WEATHER_CITY 即可；配了和风的
# Host+Key 则优先用和风（中国局地数据更准）。两者都没配就不注册天气工具。
WEATHER_API_HOST = _get("WEATHER_API_HOST", "")
WEATHER_API_KEY = _get("WEATHER_API_KEY", "")
WEATHER_CITY = _get("WEATHER_CITY", "")
# Open-Meteo 的城市名匹配偶尔会撞上同名小地方（「烟台」命中辽宁小村），
# 填了经纬度就跳过 geocoding，最稳。
WEATHER_LAT = _get("WEATHER_LAT", "")
WEATHER_LON = _get("WEATHER_LON", "")

# ---- 本地生活（D106，高德 Web 服务）----
# 只做公交线路/站点和换乘；没有 Key 就不注册这三个工具。
# 城市优先取 facts 的「家 / 所在城市」，这里只作兜底。
AMAP_KEY = _get("AMAP_KEY", "")
AMAP_CITY = _get("AMAP_CITY", "")
# 实时公交到站（D111）：极数本源聚合接口，免费账号 20 次/日；空 = 不注册工具。
# 第三方数据，不是公交集团官方；工具里带缓存、超时和降级，答案以车辆实际到站为准。
APIZERO_KEY = _get("APIZERO_KEY", "").strip()

# ---- 热点上下文（D58）----
# 会话开始时把画像、常用事实、最近记忆注入 system prompt，会话内不变（冻结快照）。
# 目的是省掉「查一次记忆」那一轮 LLM（语音场景约 2-5 秒），所以必须小：
# 预算超了就按 画像 > 常用事实 > 最近记忆 的优先级截断。
HOT_CONTEXT_ENABLED = _get_bool("HOT_CONTEXT_ENABLED", True)
HOT_CONTEXT_MAX_CHARS = _get_int("HOT_CONTEXT_MAX_CHARS", 900)
HOT_CONTEXT_FACTS = _get_int("HOT_CONTEXT_FACTS", 6)
HOT_CONTEXT_MEMORIES = _get_int("HOT_CONTEXT_MEMORIES", 5)

# ---- 记忆蒸馏（D60）----
# 合并同主题记忆，只重算 summary、不删原文。深夜跑一次，超阈值再补跑。
MEMORY_DISTILL_ENABLED = _get_bool("MEMORY_DISTILL_ENABLED", True)
MEMORY_DISTILL_HOUR = _get_int("MEMORY_DISTILL_HOUR", 3)
MEMORY_DISTILL_THRESHOLD = _get_int("MEMORY_DISTILL_THRESHOLD", 500)
MEMORY_DISTILL_INTERVAL_HOURS = _get_int("MEMORY_DISTILL_INTERVAL_HOURS", 6)
MEMORY_DISTILL_MAX_GROUPS = _get_int("MEMORY_DISTILL_MAX_GROUPS", 10)
MEMORY_DISTILL_SUMMARY_CHARS = _get_int("MEMORY_DISTILL_SUMMARY_CHARS", 60)
MEMORY_DISTILL_CHECK_SECONDS = _get_int("MEMORY_DISTILL_CHECK_SECONDS", 900)

# ---- 打印（D61）----
# 部署在 Linux，走 CUPS（lp / lpstat）；Windows 打印队列不在支持范围。
PRINTER_ENABLED = _get_bool("PRINTER_ENABLED", True)
# CUPS 队列名（`lpstat -a` 第一列）；空 = 系统默认队列
PRINTER_NAME = _get("PRINTER_NAME", "")
# 远程 CUPS 服务器（host:port，如 192.168.1.15:631）；空 = 本机 CUPS。
# 容器部署时填家里共享打印机那台 CUPS，容器里不用自己跑 cupsd。
PRINTER_SERVER = _get("PRINTER_SERVER", "")
# 允许使用的队列（逗号分隔）；空 = 只允许 PRINTER_NAME / 系统默认
PRINTER_ALLOWED = _get("PRINTER_ALLOWED", "")
PRINTER_MAX_PAGES = _get_int("PRINTER_MAX_PAGES", 50)
PRINTER_MAX_COPIES = _get_int("PRINTER_MAX_COPIES", 20)
# 打印记录（D65）：文件留几天（在 DATA_DIR/print 里，连历史一起进 prints.db）
PRINTS_DB_PATH = _db_path("prints.db", "PRINTS_DB_PATH")
PRINT_KEEP_DAYS = _get_int("PRINT_KEEP_DAYS", 7)
# 打印文件放哪（要在卷里，容器重建不丢；/tmp 会被清掉）
PRINT_FILES_DIR = _get("PRINT_FILES_DIR", os.path.join(DATA_DIR, "print"))
# 多久内算「刚才的文件」；说「再打一份」时自动接上（重启后也算）
PRINT_REUSE_HOURS = _get_int("PRINT_REUSE_HOURS", 24)

# ---- 文档知识库（D105）----
# 说明书/保修单这类静态资料：原件放 DOCS_DIR，切块索引进 docs.db。
# 和数据卷一起进加密备份——说明书丢了很难再找。
DOCS_ENABLED = _get_bool("DOCS_ENABLED", True)
DOCS_DB_PATH = _db_path("docs.db", "DOCS_DB_PATH")
DOCS_DIR = _get("DOCS_DIR", os.path.join(DATA_DIR, "docs"))
# 上传/下载的单个文档上限；手册常见 5–20MB，扫描版能到 50MB
DOC_MAX_MB = _get_int("DOC_MAX_MB", 40)
# 一次解析最多读多少页（防止有人传一本 800 页的产品目录把 CPU 占满）
DOC_MAX_PAGES = _get_int("DOC_MAX_PAGES", 200)

# ---- 到期提醒 ----
REMINDER_DAYS = _get_int("REMINDER_DAYS", 3)                    # 未来几天内算"即将到期"
REMINDER_INTERVAL_SECONDS = _get_int("REMINDER_INTERVAL_SECONDS", 60)  # 后台扫描间隔
REMINDER_COOLDOWN_HOURS = _get_int("REMINDER_COOLDOWN_HOURS", 24)      # 同一物品再次提醒的间隔（0=只提醒一次）
# 软提醒的兜底时刻（D81）：mode=soft 的任务和物品到期，白天只在聊天里顺口提；
# 到这个点还没机会说，才按准点提醒走一次（设备 → 网页 → push）。
SOFT_REMINDER_LAST_CALL = _get("SOFT_REMINDER_LAST_CALL", "20:30")
SOFT_REMINDER_LAST_HOUR, SOFT_REMINDER_LAST_MINUTE = _get_clock(
    "SOFT_REMINDER_LAST_CALL", (20, 30)
)
# 晚间兜底提醒念给哪个房间（多终端，D100）。白天没机会说的软提醒到点才播，
# 这时候人一般在卧室；房间里没有在线的终端就退回「所有在线终端」，不漏播。
# 留空 = 不按房间分，跟以前一样三端全念。
SOFT_FALLBACK_ROOM = _get("SOFT_FALLBACK_ROOM", "卧室")

# ---- Web Push（页面关闭时的到期提醒）----
# 私钥用 base64(PEM) 单行存放，.env 里不能有多行值；用 scripts/gen_vapid.py 生成。
PUSH_ENABLED = _get_bool("PUSH_ENABLED", False)
PUSH_DB_PATH = _db_path("push.db", "PUSH_DB_PATH")
VAPID_PUBLIC_KEY = _get("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = _get("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = _get("VAPID_SUBJECT", "mailto:noreply@example.com")
PUSH_TTL_SECONDS = _get_int("PUSH_TTL_SECONDS", 12 * 60 * 60)   # 推送在推送服务里的存活时间
PUSH_MAX_FAILURES = _get_int("PUSH_MAX_FAILURES", 5)            # 连续失败几次后标记停用
