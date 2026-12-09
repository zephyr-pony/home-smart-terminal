# AGENTS.md

给在此仓库工作的 AI 编码代理（以及人类开发者）的说明。目标是快速理解结构、遵守既有约定、避免踩坑。

## 项目概览

家庭智能终端「小马」：语音/文字输入 → FunASR 识别 → LLM 通过 function calling 自主调用工具（记忆 / 物品 / 日期）→ 文字 + Edge TTS 回答。SQLite 本地存储，数据不上传。

当前正在从「记忆 + 提醒」演进为家庭生活 Agent，完整计划见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 模块职责

| 文件 | 职责 |
|---|---|
| `main.py` | CLI 入口：录音 → STT → `Assistant` → 打印 + TTS 播报；含唤醒词常驻模式 |
| `wake_word.py` | 唤醒词解析：从 STT 文本提取「小马」后的指令 |
| `domain/store.py` | 实体 + 待澄清动作 + 提案 + 事件流水（SQLite，`data/agent.db`） |
| `domain/tasks.py` | 通用任务/提醒：账单、日程、自定义（SQLite，`data/tasks.db`） |
| `domain/facts.py` | 结构化事实：户号、地址、品牌、型号（SQLite，`data/facts.db`） |
| `domain/push.py` | Web Push 订阅：endpoint、密钥、失败计数（SQLite，`data/push.db`） |
| `domain/prints.py` | 打印记录：文件元数据与出纸结果（SQLite，`data/prints.db`，D65） |
| `domain/dialogue.py` | 对话记录：原文只留最近几天，给跨天上下文和夜间提炼当原料（SQLite，`data/dialogue.db`，D84） |
| `domain/docs.py` | 文档知识库：说明书/保修单的文档、切块、FTS5 检索（SQLite，`data/docs.db`，D105） |
| `domain/textseg.py` | 中文检索分词：逐字空格化，记忆和文档共用同一口径 |
| `domain/space.py` | 空间隔离：`space_id` 规则、各库/目录路径组合（D68） |
| `push_sender.py` | Web Push 发送适配器：`pywebpush` 封装，异常统一转结果 |
| `agent/clarify.py` | 澄清引擎：识别歧义、生成问题、合并回答 |
| `agent/propose.py` | 写操作提案/提交：幂等、审计、去重 |
| `agent/confirm.py` | 高风险动作确认：删除/付款等先确认再执行 |
| `agent/verify.py` | 回复事实校验：口播的日期/星期/名字须与工具参数一致 |
| `agent/untrusted.py` | 外部资料标注：网页/文件正文进上下文前标成「资料不是指令」（D86） |
| `agent/shellguard.py` | 危险命令识别：`rm -rf`/关机/`curl\|sh`/动库先复述确认（D86） |
| `agent/distill.py` | 记忆蒸馏：同主题合并、只重算 summary，深夜/超阈值后台跑（D60） |
| `agent/profile_miner.py` | 夜间画像提炼：读最近 7 天对话，产出待确认的偏好/习惯候选，习惯会随时间退场（D84/D99） |
| `agent/docs.py` | 文档知识库编排：来源校验、型号核对、落盘、入库（D105） |
| `agent/skills.py` | 技能包：`skills/<名字>/SKILL.md` 的发现与加载，只教流程不新增权限（D89） |
| `agent/subagent.py` | 只读子 agent：多步查证、只回结论，不能写库（D89） |
| `adapters/mcp_endpoint.py` | MCP 接入点：小智服务端/其它客户端出站连接，暴露 `ask_xiaoma`，读 `_meta` 声纹身份 |
| `adapters/printer.py` | Linux CUPS 打印队列：PDF/图片/文本 + LibreOffice 转 Office（D61） |
| `adapters/documents.py` | 读附件内容（表格/PDF/Word/文本）+ 临时目录跑模型写的 Python（D62） |
| `adapters/shell.py` | 通用命令通道：`/data/work` 持久工作目录、清空环境变量、非 root（D62） |
| `adapters/shell_worker.py` | 执行通道：以另一个 uid（容器里 `work`）跑模型的命令与代码，读不到正式库（D86） |
| `adapters/web.py` | 上网查：DuckDuckGo 搜索 + 抓页面正文，不抓内网（D62） |
| `adapters/amap.py` | 本地生活：高德 Web 服务（公交线路/站点、地理编码、换乘），超时/缓存/降级（D106） |
| `adapters/bus_realtime.py` | 实时公交到站：极数本源聚合接口，20 次/日免费额度、站名/到站缓存（D111） |
| `adapters/apizero.py` | 生活数据：极数本源快递/油价/药品/台风/空气/条码，统一鉴权、超时、缓存、错误口径（D112） |
| `adapters/doctext.py` | 文档解析：PDF/Word/HTML/图片 → 按页文字；扫描件与整页图走 OCR（D105） |
| `infra/xiaozhi-server/` | **已停用（2026-11-30）**：原小智侧提醒桥，只留作回退；设备语音已由 `/xiaozhi/*` 接管 |
| `infra/device-firmware/` | ESP32 固件补丁（待机保连接、开机自连、断线重连、待机看板，D78/D85）：四份 patch + `apply.sh` + 非机密 `sdkconfig.fragment`，不存整棵上游源码 |
| `infra/ubuntu/` | 迁移到 Ubuntu Server 的部署件：开机拉起 compose、加密备份的 systemd 单元 |
| `infra/installer/` | 一键安装盘：官方 Ubuntu Server ISO → 带 autoinstall 的镜像；iLO（Redfish）挂载、一次性启动、装完找新机 |
| `infra/xiaozhi-server/voiceprint/` | **已停用（2026-11-30）**：原声纹服务（voiceprint-api + MySQL）；现在声纹在小马进程里（`domain/speakers.py` + CAM++） |
| `agent/entities.py` | 实体管理：新增、改名、别名、列表 |
| `agent/synonyms.py` | 检索同义词：户号/账号、燃气/煤气等归一，只影响查询 |
| `agent/legacy.py` | 旧数据迁移：记忆分类、日期解析、迁移计划 |
| `agent/lifespan.py` | 物品的两种钟：食品保质期、日用品更换/补货周期（品类 + 规格 → 期限，日期只在代码里算，D103） |
| `agent/receipt.py` | 小票 → 物品表：提示词、JSON 容错、洗掉运费/配送费这类行（只解析不写库，D103） |
| `agent/restrictions.py` | 限行规则表：城市/号牌类型/时段 → 今天限不限，节假日靠 `chinesecalendar`（D107） |
| `agent/vehicles.py` | 车辆登记：多辆、默认车、车牌/城市/号牌类型，存 `agent.db` 的 `vehicles`（D107） |
| `server.py` | FastAPI 服务端：启动/依赖/提醒循环/设备语音/MCP，路由组在 `api/` |
| `api/views.py` | 只读看板与统计路由：`/api/status` `/stats` `/board` `/weather` `/display` `/thinking` `/usage` `/prints` `/printer` `/dialogue` `/speakers` `/devices` `/profile` `/spaces` |
| `api/data.py` | 列表与写入路由：记忆/物品/任务/事实/实体的查询、删除、任务完成/取消/改期，小票与库存 `/api/items/receipt` `/api/items/commit` `/api/items/estimate`，车辆 `/api/vehicles` |
| `api/settings.py` | 系统配置与 Web Push 路由（`/api/config`、`/api/push/*`） |
| `api/chat.py` | 会话路由：`/api/ask`、`/api/chat`、`/api/voice`、`/v1/chat/completions`（2026-12-02 从 server.py 搬出） |
| `assistant.py` | 核心编排 + 手写 Agent loop；CLI 与服务端共用 |
| `tools/` | OpenAI function calling 工具注册表（schema + execute），按领域分文件：`common` / `memory` / `tasks` / `items` / `facts` / `search` / `home` / `utility` / `bus` / `life` / `local` / `rules` / `docs` / `channels`，`__init__.get_all_tools` 聚合（按 store 与 Key 决定注册哪些，15–57 个） |
| `llm.py` | OpenAI 兼容 `/chat/completions` 客户端（带 tools） |
| `memory.py` | 记忆库：SQLite FTS5 + 中文逐字空格化检索 |
| `items.py` | 物品库：SQLite（名称 / 到期日 / 提醒状态，D103 起还存规格、品类、储存方式、处理动作） |
| `config.py` | 集中配置，全部从 `.env` 加载 |
| `stt.py` | FunASR SenseVoice 识别（模型懒加载） |
| `tts.py` | Edge TTS 合成（CLI 播放 / 服务端返回 mp3 字节） |
| `audio_io.py` | PyAudio 录音、pygame 播放 |
| `static/index.html` | 单文件 Web 客户端，无构建步骤 |
| `tests/` | pytest 自动化测试 |

## 演进路线与架构约束

当前优先语音设备真机（ESP32 + 自建语音服务）与真机验收；Web 控制台、CLI 和既有服务端能力继续维护；Android App 与 RAG 延后。

设备语音**已经跑在小马自己身上**（2026-11-30 切完）：`POST /xiaozhi/ota/` 发 ws 地址和令牌，
`WS /xiaozhi/v1/` 收上行 Opus、跑 sherpa-onnx 识别、silero VAD 收尾、CAM++ 声纹、edge-tts 出声，
路由名沿用 `xiaozhi` 是因为**固件是上游 `78/xiaozhi-esp32` 加补丁**，协议不能改。
`infra/xiaozhi-server/`（原第三方小智服务端 + 声纹服务）**已停、只留作回退**，
不是小马的模块依赖。网页/手机/API 不装它也能用。

「要不要结束会话」这类判断交给模型：小马把 `handle_exit_intent` 的 schema 直接给模型（设备链路由会话层收尾，见下「设备语音自建」）；编排层没有关键词预检（2026-11-27 去掉，见下「Agent 编排」）。

### 开发顺序

1. 阶段 0：分层重构（`domain/` / `agent/` / `adapters/`），保持现有行为。
2. 阶段 1：`entities` + `pending_actions`，电费/牛奶澄清，两阶段提交。
3. 阶段 2：通用化 `facts` / `tasks` / 提醒。
4. 阶段 3：Web 控制台（统计 / 列表 / 系统配置）。
5. 阶段 4：Android App。
6. 阶段 5：RAG + 本地生活工具（延后）。
7. 阶段 6：ESP32 与语音终端。

### 硬性约束

- LLM 不得直接写正式表；写操作走「提案 → 实体解析 → 澄清 → 提交」。
- 领域层不 import LLM、FastAPI、音频或具体渠道 SDK。
- 澄清只问关键槽位，一轮最多一个问题，优先给候选。
- 删除/付款/通知他人等高风险动作必须确认。
- RAG 只放静态知识；路线、公交、天气、余额走实时工具。
- 工具返回结构化结果，外部工具必须有超时、缓存和降级。
- 多终端阶段引入 `space_id`，为多家庭/多设备预留隔离；当前单家庭版本先集中在默认空间。
- 新增产品决策先写入 `docs/ROADMAP.md` 的「待决策」，不要擅自定。

### 规划中的模块

- `adapters/`：已有 `home.py` / `home_ws.py`（Home Assistant）、`mcp_endpoint.py`（外部 MCP）、
  `device_ws.py` / `device_asr.py` / `device_vad.py` / `device_audio.py` / `opus_codec.py`（自建设备语音，D96）、
  `amap.py`（高德）、`bus_realtime.py` / `apizero.py`（生活数据）、`documents.py` / `doctext.py`（文档解析）、
  `shell.py` / `shell_worker.py`（降权执行通道）、`web.py`（搜索抓页面）、`local_tts.py` / `local_router.py`；
  CLI 入口仍在 `main.py`、Web/API 在 `server.py`（路由已拆进 `api/`），尚未迁进 `adapters/`；MQTT 未做。
- `rag/`：**没有这个包，也不打算建**（D105）。文档知识库的分工是
  `adapters/doctext.py` → `domain/docs.py`（`docs.db` + FTS5）→ `agent/docs.py` → `tools/docs.py`，
  **关键词检索，不用向量**。真到上千份、关键词开始漏召回，才按 D69 的 B 步上 `sqlite-vec`。

## 运行

要求 Python 3.9+（不要使用 3.10+ 语法，如 `X | None`、`match`）。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements-server.txt   # 网页/API/提醒/推送
pip install -r requirements-stt.txt      # 语音识别（约 2GB，可不装）
pip install -r requirements-cli.txt      # CLI 录音/播放（可不装）
# 或者一次装全：pip install -r requirements.txt

cp .env.example .env   # 填入 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
```

```bash
python scripts/doctor.py   # 启动前自检：配置 / 数据目录 / 端口 / 可选模块
python server.py       # Web 服务端，http://127.0.0.1:8000
start.bat              # Windows 一键启动服务端
start.bat cli          # Windows 启动 CLI
python main.py         # CLI 模式
start.bat wake         # Windows 启动唤醒词常驻监听
python main.py wake    # 常驻监听唤醒词「小马」
```

首次启动会下载 FunASR 模型（约 900MB），服务端启动时同步加载，属正常现象。
只想文字调试时设 `STT_ENABLED=0`：不加载模型，`/api/voice` 返回 503，其它入口不受影响。

Docker：`Dockerfile` 默认 `INSTALL_STT=0`（只装 `requirements-server.txt`），
`--build-arg INSTALL_STT=1` 才装 CPU 版 torch 与 FunASR；容器内 `SERVER_HOST=0.0.0.0`，
所以 `API_TOKEN` 必填，否则 `_check_exposure()` 拒绝启动。数据在 `/data`（`DATA_DIR`）。

## 测试

```bash
pip install -r requirements-dev.txt
pytest tests -q
```

- 测试不需要 `.env`：`LLM` 的配置在实例化时校验，测试里用 `FakeLLM` / monkeypatch 注入。
- 不要把时区写死（比如 `+08:00`）：CI 在 UTC 跑，涉及时刻的断言用「本机时区」倒推（见 `test_home_watch`）。
- 手工诊断脚本在 `scripts/record_diagnostic.py`，不会被 pytest 收集。
- 正确率基线在 `scripts/eval_accuracy.py`：45 条固定输入（含摄像头决策 2 条、周期提醒 4 条、软硬提醒 2 条、同义检索 2 条、提醒绑定 3 条、
  「再见」不改期、今天两件都要报）、真模型、每个用例独立内存库，
  卡类型/工具/库状态/关键事实而不是措辞。慢且有网络依赖，按需手动跑；
  已知问题的用例标 `known=True`，**不计入分母**（以前 `total` 把它算进去，才出现
  「41/43」和「41/41」两个分母）。**单次结果有 LLM 抖动**（2026-11-27 连跑四次：
  40/41、40/41、40/41、41/41，每次挂的是不同用例）；判断回归看同一类用例是否连续下滑，
  别按单次数字下结论，也别为了让某条变绿去反复调工具描述——那是拟合噪声。
  改描述/换模型前后各存一份，用对比看有没有真退化：
  `python scripts/eval_accuracy.py --json data/eval/before.json`，改完再跑一次，
  `python scripts/eval_diff.py data/eval/before.json data/eval/after.json`
  （或 `--baseline` 直接比）。判据只有一条：**基线通过、这次失败**才算回归，按类目拆开；
  对比逻辑在 `scripts/eval_compare.py`，有 pytest（不打模型）。`case()` 的 `device_camera=True` 走「终端带摄像头」分支；
  `bound_task="latest"`（或具体 id）模拟「点开提醒」，配合 `not_tools` 断言没有多调 `task_list`。
  热点上下文（D59）已把事实/记忆塞进提示词，答案正确、只是没调工具的用例可以用
  `context_ok=True` 放行（回复内容和库状态照验，通过行会标「上下文作答」）。
  别把日期写死；「下周三」用脚本里的 `NEXT_WEEK_WED`（2026-11-26 修过一次：
  周四~周日会多算一周）。
- **部署完自动跑一遍评测**（`scripts/deploy_server.sh` 的 `run_eval`）：容器里
  `python3 /app/scripts/eval_accuracy.py --json /data/eval/deploy-<sha>-<时间>.json`，
  再 `docker cp` 到仓库 `data/eval/`，和上一份比（`scripts/eval_deploy.py`，复用
  `eval_compare`）。失败集和用例集都相同就**不留**新文件（`DROP`），有变化才留
  （`KEEP`）；**只告警不回滚**——服务那时已经健康，为一次模型抖动把整套退回去不划算。
  `--no-eval` / `EVAL_ENABLE=0` 跳过，`EVAL_TIMEOUT` 默认 900 秒。这是 2026-11-29
  定下的：改工具描述/编排的回归 pytest 拦不住，当天就是它先抓到「取快递改到后天」
  被多问了一句。
  评测脚本自己在导入配置前把 `DIALOGUE_ENABLED` / `THINKING_LOG_ENABLED` 关掉
  （`scripts/eval_accuracy.py` 开头）——43 句测试话进 `dialogue.db` 会被当晚的画像
  提炼当成用户偏好，「我家在杭州」混进去就成真的了。新增用例不要指望它写正式库。
- 生产数据在 Docker 命名卷里，备份用 `scripts/backup_docker.py`（容器里 sqlite 热备 →
  宿主机打包）；`scripts/backup.py --data-dir` 是它复用的底层，单独跑只备仓库 `data/`。
  恢复要求 `--yes`（会先停用该卷的容器），演练用临时卷，见 `docs/backup.md`。
  **离开本机的那一份必须加密**：`--encrypt`，口令只走 `BACKUP_PASSPHRASE` 或
  `--passphrase-file`（别写进命令行历史），产物是 `.zip.enc`，明文 zip 加密后立即删除。
  备份不能只留在同一块盘上——单盘部署时盘坏了原数据和备份一起没。
  服务器上的异地那份走 rclone：`infra/ubuntu/xiaoma-backup-upload.timer` 每天 04:10
  把 `backups/*.zip.enc` 传到 `onedrive:xiaoma-backup/`（用户级 timer + linger，
  只上传加密包、只增不删），细节见 `docs/backup.md`。
- 设备联调探针在 `scripts/xiaozhi_probe.py`（合成一句话 → 走小智协议 → 打印识别与回答），链路与验收步骤见 `docs/device-voice.md`。
- 整链**软测试**在 `scripts/device_soft_test.py`：五个场景（识别+首包、唤醒应答、多终端抢答、
  播报中喊停、结束会话），不接真机、不写业务库，改完设备链路先跑它：
  `docker exec -e PYTHONPATH=/app xiaoma python3 /app/scripts/device_soft_test.py --ws ws://127.0.0.1:8000/xiaozhi/v1/ --api http://127.0.0.1:8000`
  （容器里 ffmpeg、令牌、模型都在；`--only 打断` 单跑一条）。打断那条会先量「不打断完整念多久」再对比，
  2026-12-01 实测 1.2s vs 17.1s——只看「几秒内收到 stop」会把自然说完误判成打断成功。
- 真机串口在 `scripts/device_serial.py`（只读，`--port /dev/ttyACM0` 或 `COM3`，`--grep`
  按关键字过滤）。设备插在服务器上时是 `/dev/ttyACM0`，`xiaoma` 要先进 `dialout` 组，
  否则用 `echo <口令> | sudo -S`。在外面也能这样看家里的设备状态。
- 摄像头整条链用 `scripts/fake_camera_device.py --image 图.jpg`：假设备报工具、收调用、把图 POST 到
  `vision_explain`，验证 `tool_calls` 名字、设备驱动和播报。它先试 LAN 地址再退 `127.0.0.1`，
  **不能替代**「另一台设备能不能连小马语音端口（当前 8208）」的验证。
- 旧数据迁移：`python scripts/migrate_legacy.py`（默认 dry-run，`--apply` 才写入并自动备份）。迁移逻辑在 `agent/legacy.py`，测试在 `tests/test_legacy.py`。
- 测试里用 `Memory(":memory:")` / `Items(":memory:")` / `AgentStore(":memory:")`，不要碰 `data/`。
- 澄清测试在 `tests/test_clarify.py`；写提案在 `tests/test_propose.py`；确认流程在 `tests/test_confirm.py`；实体管理在 `tests/test_entities.py`；任务/事实在 `tests/test_tasks.py` / `tests/test_facts.py`；对话记录在 `tests/test_dialogue.py`，夜间提炼在 `tests/test_profile_miner.py`。
- `tests/conftest.py` 默认把 `domain.dialogue.DIALOGUE_ENABLED` 关掉（否则每个 `Assistant()` 都会建 `data/dialogue.db`）；要测记录行为就显式传 `DialogueStore(":memory:", enabled=True)`。
- 服务端测试通过 `monkeypatch.setattr(server, "assistant", FakeAssistant())` 注入假实现；`assistant` 测试通过注入带 `chat_with_tools` 方法的 FakeLLM 模拟 LLM。
- Web API 的统计/列表/搜索/分页/删除/编辑/配置测试在 `tests/test_server.py`；配置写入测试用 `monkeypatch.setattr(server, "ENV_PATH", ...)` 指向临时文件。

## 必须保持的约定

### Agent 编排

- `Assistant` 是唯一业务编排层，CLI / 服务端不要重复实现业务逻辑。
- Agent loop 最多 `max_agent_loops`（5）轮：LLM → 执行工具 → 工具结果回传 → 再决策。
- `self.llm.chat_with_tools(...)` 对网络错误和畸形响应自动重试；重试耗尽后 agent loop 降级为文字回复，不向 API 抛 500。
- `process_text` 返回的 dict 是对外契约：
  - 通用：`type`、`reply`、`used_tools`、`domain`、`action`
  - `record`：额外带 `summary`
  - `query`：额外带 `memories`（`"[时间] 原文"` 字符串列表）
  - `delete`：额外带 `deleted`（删除确认后真的删掉的那几条）
  - `device_call`：额外带 `device_call`（`{"name", "arguments"}`），`reply` 为空——这一轮交给设备执行，`/v1` 据此回 OpenAI `tool_calls`
  - 修改 `_agent_loop` 时必须同步维护这些字段，CLI 和 API 都依赖它们。
- **没有内置命令预检**（2026-11-27 去掉）：以前「看看我的记忆」「忘掉酸奶」按关键词直接分流、不进模型，还会误伤（「取消取快递」先被当成删记忆）。现在一律进 agent loop，由模型选 `memory_search` / `memory_list` / `memory_delete`；删除仍走确认。代价是这两类每轮多一次 LLM（语音约 +2 秒）。
- **本地第一轮路由（D137，默认关闭）**：`LOCAL_ROUTER_ENABLED=1` 时，`Assistant` 在第一轮先问微调过的 2B（`adapters/local_router.py`，llama.cpp 的 OpenAI 兼容端点）；它给出 tool_call 就用它、**跳过云端决策轮**，判不出/超时/白名单外一律回落云端。
  **只替换「决策」这一步**：执行仍走 `guard_write_args`、提案、澄清、确认、回复校验，一条不少——它不是第二条执行通道，也不碰库。
  带附件、设备相机、外部/设备工具、点开提醒（`task_id`/`item_id`）时不启用：这些场景要云端看到当轮上下文，小模型看不到。
  白名单（`LOCAL_ROUTER_TOOLS`）必须和训练时的工具集合一致，**新增/改名工具要重训**（D132–D135，warm start 即可，不用从基座重来）。
- `process_text(..., task_id=)` / `process_voice(..., task_id=)`：用户点开到期提醒时带上那条任务，
  `_agent_loop` 只在这一轮注入一条 system 提示（`_task_context_note`），让「完成了 / 延期」
  直接落到那条任务，省掉 `task_list` 一轮；任务不存在或已完成时如实说明，不改别的任务。
  **只注入上下文，不代执行**——写操作仍走工具、护栏和确认；提示不进会话历史。
  `/api/chat` 的 `task_id`、`/api/voice` 的表单字段、Web Push 的 `task_id`/`task_title`/`kind`
  都走这条链；MCP（`ask_xiaoma`）目前没有任务上下文。
- `process_text(..., speaker=)`：小智声纹认出来的人（`{"speaker_id", "name"}`，来自 MCP
  `_meta`，D88）。只在**这一轮**注入一句 system 提示（`_speaker_note`），用来称呼和参考
  `用户/<名字>` 的画像；**不进会话历史、不参与鉴权**，也不许拿它当户号/地址这类事实的依据。
  认不出来就不注入，行为跟以前一样。提醒播完之后用户回的那句也走这里，所以「谁在回答这条
  提醒」同样带上名字。

### 澄清

- 写操作前先过 `Clarifier`；缺关键槽位时返回 `type=clarify`，不要直接写库。
- `pending_action` 按 `conversation_id` 保存，默认 30 分钟过期；一个会话同时只保留一个。
- 一轮只问一个问题，回答后合并成完整文本再进 agent loop。
- **追问的回答要像个槽位值**（D93）：`_looks_like_slot_value` 会挡掉太长、带提醒类说法、
  带账单名、能被日期解析器认出来的回答。原来问「是哪里的电费？」时用户又重复了一遍
  「明天提醒我交电费」，整句被存成 `property` 实体，之后每次提到电费/水费都会被拼成
  「明天提醒我交电费，用户的这一句」——模型照着这段字面把交水费改到了电费那条上
  （2026-11-29 真机查到）。库里已存着不像名字的实体时，`_check_entity_rule` 直接忽略。
- CLI 固定传 `client_id="cli"`，否则待澄清动作无法关联。

### 实体

- 实体类型固定为 `property` / `person` / `product` / `provider` / `place` / `device`。
- 新增、改名、别名走 `EntityService`；别名冲突必须报错，不能静默合并。
- 澄清规则只依赖实体和别名，不要把家庭结构硬编码进规则。
- 实体变更写入 `proposals` 审计。

### 写操作

- `memory_store` / `item_add` / `task_add` / `fact_store` / `profile_set` 不直接写库，统一走 `ProposalService`。
- `profile_set` 是「模型推断的偏好」，**无条件**先确认再落库，不跟 `CONFIRM_WRITE_ACTIONS` 走；
  用户自己说出的事实仍走 `fact_store` 直接写。画像主体统一挂 `用户` / `用户/<名字>` 前缀
  （`domain/facts.py` 的 `profile_subject`），热点上下文靠它识别画像（D59）。
- 画像候选只有两条来路（D84）：用户当面说的（`profile_set` 当场确认，D59 不变）和
  **夜里提炼**的（`agent/profile_miner.py`）。提炼读最近 `LOOKBACK_DAYS`（7 天）的对话，
  产物只是 `proposals`（`action_type=profile_set`、`status=proposed`）；网页「概览 → 待确认的习惯」
  点「是，记住」才落 `用户/...`，点「不是」标 `cancelled` 并且不再提。**证据必须是用户原话的
  子串**，对不上整条丢掉——模型编证据比编结论容易得多。一次性的请求、对助手的要求、
  户号地址这类事实，都不算偏好（提示里点了名：问提醒/问天气/让讲笑话/让看桌面都不是）。
- **习惯是动态的（D99，2026-12-01 用户定）**：候选分 `kind=said`（用户说过的偏好）和
  `kind=seen`（从行为里看出来的习惯）。`seen` 要求在窗口里出现过两次（同一句在不同轮次
  也算），采纳后 `facts` 里记 `profile_kind='seen'` 和 `last_seen`；`STALE_DAYS`（7 天）
  没再被观察到的习惯由 `Facts.expire_stale_profiles` 标 `valid_to` 退场，`said` 不动
  ——「叫我峰哥」说一次就一直算，「常问提醒」最近不问了就该消失。同属性出现新结论会
  再走一次确认，采纳后旧值标失效（版本化本来就有）。
- 提案记录在 `proposals` 表，带 `idempotency_key`；`PROPOSAL_DEDUPE_SECONDS` 内相同内容自动去重。
- 新增写工具也应走 `ProposalService`，为后续确认、审计和回滚留位置。
- 同名物品在 `ProposalService.add_item` 里合并：带新日期就更新到期日（清 `reminded_at`、状态退回 `active`），不带日期就保留原值，避免清单出现两条同名物品、提醒两次。
- 同名任务**没办完、这次又要换时间时先问一句**（D94）：`task_add` 执行前由
  `ProposalService.task_reschedule_conflict` 认出同名、无实体、非周期、还是
  `pending` / `reminded` 的那条，agent loop 抛 `ConfirmationRequired`
  （`action_type=task_reschedule`），问「原来那条（11月26日）我把它挪到明天下午三点，
  还是另记一条？」。回答后才动：「改那条」走 `Tasks.postpone`（保留原时刻、清
  `reminded_at`、状态退回 `pending`，提醒方式按这次说的）；「另记一条」原任务不动、
  新建一条；「算了」什么都不改。已办完的、周期任务、挂了实体的不追问。没有确认流程的
  调用方（直接调 `ProposalService.add_task`）仍走合并兜底。
  起因是「交电费」隔三天说了两次，看板上出现两行、提醒两遍（2026-11-29）。
- `Facts.store` 同一「主体 + 属性」再次保存会把旧行标 `valid_to`、新行记 `valid_from`，返回值带 `replaced`；检索默认只返回当前有效的，看历史用 `include_history=True` / `history()`。不要改回直接覆盖（丢历史）或只插新行（模型会拿到过期值）。
- `Facts.search` 的 `query` 会拆成二字组、逐词 AND 匹配「主体+属性+值」拼接文本（D46）：整串连续子串的要求太脆，「水费户号」跨 subject/predicate 就查不到。拆词不放松到「命中任一」，否则「自己家电费户号」会把水费那条也捞出来。
- 同义说法在**检索侧**归一（`agent/synonyms.py`：户号/账号、燃气/煤气/天然气、宽带/网费……）：查询串和库里的文本都 `canonicalize` 之后再比，所以存「户号」、问「账号」也能命中，两个方向都通。只收真正可互换的词，不做单字替换，也不收「水费/水表」这类相关但不同的说法——放宽一个词不会放松同一查询里的其它词（「电费账号」不会捞出「水费户号」），宁可查不到也不查错。写入内容不受影响，用户原话照存。
- 事实挂实体（D66）：`facts.entity_id` 由 `Assistant` 注入的 `AgentStore.find_any_entity` 在存的时候按主体最长匹配填；`Facts.search` 先把查询里命中的实体名下的事实并进来，再用去掉实体名之后剩的词筛。主体文字不改成规范名（用户原话照存），画像 `用户/...` 不挂实体。新增「东西的别名」只需加实体别名，不要往 `agent/synonyms.py` 里加（那是通用说法，不是家里的东西）。
- 记忆也认实体（D83）：`Memory.set_entity_lookup` 同样由 `Assistant` 注入 `find_any_entity`，但**不建关联表、不在写入时挂实体**——查询里认出实体就把它的规范名和别名再捞一轮（存「净水器」、问「饮水机」也查得到），老记忆零迁移立刻受益。补召回排在原文命中**之后**（关键词是模型挑的，通常更准；硬置顶会让「家里」这类宽别名把无关记忆顶到前面），只加在 `search` / `search_details`；删除（`delete_by_keywords` / `find_matching`）**不展开别名**，「忘掉饮水机」不该顺手删掉写成「净水器」的那些。实体解析在记忆库的锁外做，别把两把锁套起来。
- 家里城市存 facts（D55）：用户说「我家在杭州」走 `fact_store` 记成 `家 / 所在城市`，`Assistant._home_city()` 注入给 `Weather`，天气、看板共用一份；`.env` 的 `WEATHER_CITY` 只作兜底。城市是运行时才说的，天气工具不能等「配置了城市」才注册；没城市时如实回「还不知道城市」，由模型问用户，别猜一个城市去查。读取时只认主体是「家」这一类（家/我家/我的家/家里/自家/家庭）、属性是城市（所在城市/城市/城市名）的当前事实，别把「爸妈家」当成自己家，也别把「位置」这类可能是地址的事实当城市。
- 删除类动作（`memory_delete` / `item_delete`）不直接执行，先经 `ConfirmationManager` 请求确认。
- 写工具参数在 agent loop 里先过 `agent/guard.py`：日期一律以 `agent/dates.py` 从用户原话解析的结果为准，句子里没有日期线索就把日期留空；`task_add` 的标题在原话里找不到依据时整次调用不执行。
- 所有「念给用户听」的写操作文案统一走 `agent/wording.py`：日期说成「11月25日（周三）」或「明天」，确认句引用用户原话，执行后只补模型没说到的日期。不要在工具或编排里自己拼句子——三处各写一遍，日期格式就会三处不一致，而语音里念成「二零二六 杠 十一 杠 二五」用户根本听不出对错。
- 记忆摘要只能用原话里已有的字（`agent/guard.py` 的 `summary_grounded`，子序列判据）：模型会把「明天」算成「8月9日」，而摘要进 FTS 索引，编造的日期会让这条记忆查不到或查到错的。校验不过就**用原话当摘要**，不拒收记忆本身——记忆是用户的真实陈述，摘要是可降级的。
- `task_postpone` 的日期也由护栏换算：用户说「明天」「下周一」是**目标日期**（绝对改期），只有说不出具体日期才退化成「原到期日 + N 天」。
- 改期只给日期时保留原时刻（`domain/tasks.py` 的 `_keep_clock`）：用户说「取快递改到后天」，指的是还是下午三点那个提醒；原话里带了时间才覆盖。
- 回复发出前过 `agent/verify.py`：模型口播的日期、星期、**时刻**、引号里的名字必须和工具参数一致，不一致就整句换成 `wording.written_sentence` 拼的模板句——不修补、不拼接，避免「一句对一句错」。这一轮发生过写入时最终回答不走流式（推出去的片段收不回来）。时刻只在真的写了时间时才核（只写日期时，「一点」这类词会被误判）。
- 回复里的**长数字**（6 位以上，户号/电话/卡号）必须有出处：本轮 system prompt（含热点上下文）、会话历史、用户原话、工具返回之一。没有就整句换成 `wording.UNVERIFIED_NUMBER_REPLY`——号码念错比不给答案糟得多。门槛定 6 位是为了放过年份、页码、时刻、金额。
- **写操作之后仍由模型组织回话**（`4554eae` 曾跳过第二轮，`D45` 已撤回）。参数里的模板只用于两处：回复校验失败时的兜底、确认模式执行后的回显。不用它代替模型总结，宁可多等 2 秒。
- 关键词查询（`memory_search` / `item_search` / `fact_search` / `family_search` / `home_query`）全空时，**在答复轮之前**直接回 `wording.EMPTY_QUERY_REPLY`（「我这边没查到相关记录。你要查的是哪件事？」），不再花一轮生成。ASR 同音会把「记」听成「寄」，让模型顺着错词答（还会追问「寄给谁」），等于告诉用户「它听不懂我」。语音是流式播报，模型的话一出口就收不回来，所以必须在生成前短接、不能事后替换。清单类（`task_list` / `item_list`）不做这个替换。
- 延迟优化只能改「怎么说」，不能改「说什么」：不为了快跳过校验、不用关键词路由代替理解、不用模板掩盖失败（D43，2026-11-23 定）。事实被覆盖时确认回显要补 `wording.replaced_note(result)` 的「原值已失效」。
- 护栏只负责落库正确，模型仍可能口播旧值；`correction_note` 会把校正结果附在工具返回里让它改口。
- 本地小模型开 `CONFIRM_WRITE_ACTIONS=1`（弱模型模式）：四个写工具执行前先复述参数等用户确认，确认后才真正落库；同时拦下「没调工具却回已记好」的假确认。代价是每次写多一句话。
- 待确认动作存在 `pending_actions`（`missing_slot=confirm`），用户回复确认/取消后才执行。
- 付款、通知他人等未来高风险动作也走同一入口。

### 工具注册

- 新工具在对应领域的 `tools/<模块>.py` 里用 `_build(...)` 注册，返回 `{"schema", "execute"}`；`get_all_tools` 自动聚合，核心循环不用改。按主题放：记忆 `memory.py`、任务 `tasks.py`、物品 `items.py`、事实/画像/实体 `facts.py`、设备与天气 `home.py`、时间/算术/农历 `utility.py`、通用通道 `channels.py`；跨库检索放 `search.py`。
- `execute(**kwargs)` 必须返回**字符串**（直接进 LLM 上下文）。
- **工具描述也是代码（D75）**：只写真实能力和边界，不写「只有…才可用」「没有网络」这类没核实的话，
  也不许提已经删掉的工具（`file_process` 就这样让模型空调过）。删工具或改行为时，
  全仓搜一遍描述；`tests/test_tools.py` 有一条守卫拦已删工具名。
- 参数名与 JSON Schema 保持一致；`assistant` 会把 `memory_store` 的 `summary`、`memory_search` 的关键词提取进返回值，改动工具名/参数时注意同步。
- `camera_look` 是摄像头入口的例外：照片在设备上，`execute` 只在没有摄像头的入口（CLI / 网页）被调用，回一句「看不到」。`/v1` 只在请求 `tools` 里出现 `self.camera.take_photo` 时才把它的 schema 给模型；模型一调用就转成 `device_call` 收尾，不执行、不落库、不写会话（写进去下一句会被带着继续拍）。
- 小智会把设备工具名的点换成下划线（`self.camera.take_photo` → `self_camera_take_photo`）再给 LLM；`/v1` 回 `tool_calls` 时**必须用请求里那个名字**，用带点的原始名它查不到工具，拍照会静默失败。判断有没有摄像头也要按归一化后的名字比。
- **服务端插件透传（结束会话）**：`/v1` 把请求 `tools` 里的 `handle_exit_intent` 原样交给模型（`Assistant.process_text(extra_tools=...)`），模型一调用就回 `tool_calls`，由**小智服务端自己执行**——它执行时置 `close_after_chat`，告别语播完就关连接，设备重连回待机。没有这条，说「再见」之后服务端不结束会话，设备就停在「聆听中」（2026-11-28 真机踩到）。透传工具不在本机执行，别在 `tools/` 里再实现一个同名的。
- `/v1` 里带 `image_url` 的请求走 `Assistant.describe_image`，不进 agent、不进记忆；图片只在内存里用一次，日志不打印 base64。描述本身在 `vision_context` 里留 `VISION_CONTEXT_SECONDS`（默认 180 秒）供下一句追问，过期即删、不进记忆库。
- 打印（D61）：`printer_print` 只要有打印机就把 schema 给模型（D62 起不要求本轮先有附件，
  否则「run_python 生成文件再打印」走不通）；不经过 `execute`，确认后由
  `ConfirmationManager.print_runner` 调 `adapters/printer.py`。
  文件经 `POST /api/print/files` 落到 `PRINT_FILES_DIR`（默认 `DATA_DIR/print`，容器里在卷上），
  元数据进 `prints.db`（`domain/prints.py`，D65）；上传时登记的 `client_id` 只约束按 file_id 直接取。
  重启/重建容器后「刚才的文件再打一份」仍然认得（`PRINT_REUSE_HOURS`，默认 24 小时），
  默认留 `PRINT_KEEP_DAYS` 天；**打印成功不删文件**（卡纸重打很常见）。
  每次出纸/失败/取消都要 `PrintStore.mark(...)`，`GET /api/prints` 和概览页「最近打印」
  靠它；概览的「再打一份」就是带着原 `file_id` 再走一次确认，不要新开直接出纸的接口。
  这份「最近文件」**各端共用**（D64）：单家庭阶段不分设备，上多用户再按 `space_id` 拆。
  服务器是 Linux，打印走 CUPS（`lp` / `lpstat`），Office 用 LibreOffice 转 PDF；
  不要写任何 Windows 专用代码（打印队列、GDI、Office COM 都不在支持范围）。
  **纯文本里有非 ASCII（中文）必须先转 PDF**（D77）：CUPS 的文本过滤器只认单字节字体，
  中文 txt 直打是一页乱码；`text_needs_pdf()` 判断，纯 ASCII 仍直打。没装 LibreOffice
  就明说「会乱码、请另存为 PDF」，别打废纸。
- 打印机状态（`GET /api/printer`）给概览页用：在线/队列/积压/原因，30 秒缓存
  （`Assistant.printer_status`），打印机断电时 `lpstat` 会等到超时，轮询不能每次去碰它。
  `Printer.status()` 不抛异常，原因放 `error`；上传接口的 503 也带上这个原因，
  别只说「没有可用的打印机」。网页是「先看能不能打，再传文件」，不是传完才报错。

### 技能与子任务（D89）

参照 OpenClaw 的经验，但只取「提示词」那一半，权限模型一个字不动。

- **技能只教流程，不新增权限**。`skills/<名字>/SKILL.md` 是给模型看的工作说明，
  脚本只能通过 `run_python` / `run_shell`（D86 的降权通道）执行，**不许 import 进
  主进程**——那等于把「LLM 不得直接写正式表」拆了。技能里也不能写「必须这样说」
  的话术，不能覆盖 `guard` / `verify` / `confirm`。
- 两个工具够用：`skill_list`（名字 + 一句话）和 `skill_load`（正文 + 脚本清单，
  不含脚本源码）。没装技能时**不注册**这两个工具，别在模型眼前摆空工具。
- 仓库 `skills/` 是内置的，`<空间目录>/skills/` 是用户装的，同名以用户为准
  （`agent/skills.py` 的 `discover` 顺序即优先级）。
- **子 agent 只读**（`agent/subagent.py`）：白名单工具（fail-closed，新增工具默认
  不进子任务），不带用户会话历史，最多 8 步 / 90 秒，只回结论。它**不能写库、
  不能打印、不能控制设备、不能再开子 agent**——子任务里没有用户，确认流程走不了，
  这是 D59/D61 的护栏能成立的前提，不是性能取舍。
- **入口只有网页文字和 CLI**（`process_text(..., allow_subagent=True)`，由
  `/api/chat` 与 `main.py` 传）。设备语音、`/api/voice`、MCP 一律不给：子任务要
  几十秒，语音里那段时间用户听不到任何声音。新增入口默认不给，别顺手打开。
- 子任务的结论就是普通工具返回，自动进 `executed_results`，所以日期/时刻/长数字
  的出处校验照旧生效——不要为它单开一条「免检」通道。

### 通用能力，不按需求加工具（D62）

- 用户的每个新想法都不该变成一个新参数或新工具（「缩到一页」「转格式」「两列相乘」……）。
  先问缺的是哪种**通用能力**：看见文件、查环境里有什么、跑代码/命令、上网查。
- 对应通道：`file_read`（读内容）、`find_tools`（查已装命令和包）、`run_python`
  （临时目录跑代码，产出新文件后自动成为待打印文件）、`run_shell`（bash，`/data/work`
  持久、`pip install --user` 装到 `/data/home`）、`web_search` / `web_fetch`。
- 这些工具的描述只写**能力与边界**（能干什么、装不装得下、有没有网络），不写操作步骤；
  具体用哪个库、走哪条命令，由模型自己查、自己定。
- 执行类工具的安全边界必须保持：子进程清空环境变量（密钥不进命令）、有超时、
  以另一个 uid 运行（D86，读不到正式库）、`web_fetch` 不抓内网地址。它们**不是**
  沙箱，别在文档里说成沙箱。
- 新增能力优先做成「通道 + 清单」，而不是「功能开关」；确实需要固定契约的
  （打印、写库）才做专用工具。
- **时间/算术/农历（D72）**：`time_now` 给时刻和日期推算（系统提示只有日期，模型
  看不到表、跨月跨年会算错）；`calc` 是 `ast` 白名单求值（不是 `eval`，也拦了
  `9**9**9` 这种），折扣/分摊/百分比别让模型口算；`lunar_calendar` 走 `cnlunar`
  做公历↔农历、节气、传统节日（1901–2099），**没装就不注册这个工具**（
  `get_all_tools` 里判断 `lunar_mod.available()`），否则模型会去调一个算不了的。
- **设备电量（D73）**：立创 S3 没有电量采样（板级没重写 `GetBatteryLevel`），
  `/v1` 也只透传拍照工具。问「还有多少电」只能如实说设备没报，**不要猜百分比**；
  真要做得先焊分压 + 改板级代码，再谈小马这侧的透传。
- **不知道就上网查（D74）**：`web_search` / `web_fetch` 所有入口都注册、没有开关。
  时效性事实（放假、政策、新闻、价格、赛事、产品参数）先搜再答，**不许直接回
  「查不到」**——这句写在工具描述里，不要加进系统提示（那是换个地方写路由，D56）。
  改描述前后差别很大：改之前模型答「我查不到」，改之后会搜、会 `web_fetch` 看原文。
- **接口不可用时退让（D113，2026-12-04 用户定）**：第三方数据接口额度用完、没开通、
  Key 失效、余额不足、接口下线、上游不可用或网络连不上时，`apizero` / `bus_realtime`
  的错误消息统一带「可以先用 web_search 查公开信息；查不到就如实说没查到」。模型据此
  改用 `web_search`，查到就回答并说明来源，查不到就诚实说没查到；不要让工具直接回
  一句「额度用完」就结束。快递遇到韵达/京东/EMS（免费版不支持）也给同样的退让提示。
  只用于公开数据（公交/快递/油价/药品/台风/空气/条码）；本地设备、打印、文档库查不到
  就是查不到，不要上网搜。
- **极数本源冻结为可选增强（D114，2026-12-04 用户定）**：七个生活数据/实时公交工具
  保持现状，`APIZERO_KEY` 为空即整体关闭。**不再为它加功能**（新工具、新参数、新页面），
  也不做「接口挂了也要答」的离线缓存；查不到就走 D113 退让。理由是这个品牌新、曾有过压
  公告，这些数据在家庭场景里是锦上添花。高德（线路/换乘/限行算路）不在冻结范围。

### 执行通道：模型跑代码碰不到正式库（D86）

- `run_shell` / `run_python` 跑在**另一个 uid**（容器里 `work` 10002），App 仍是
  `xiaoma` 10001。不是为了「更安全一点」，而是硬约束「LLM 不得直接写正式表」在同
  uid 下根本不成立：一句 `sqlite3 /data/agent.db` 就绕过了提案、确认和审计。
- 布局：`/data` 751 `xiaoma:xiaoma`（穿得进、列不出），库文件 640（umask 027）；
  `/data/work` 1777 两边都能写；`/data/home` 只有 work；`/app` 750——通道读不到
  服务代码和 `.env`；通道自己只有 `/opt/xiaoma-worker/shell_worker.py`。
- `docker-entrypoint.sh` 是 root：先摆正卷上的属主/权限（老卷里 0644 的库会被收到
  640），再 `env -i` + `setpriv` 起通道，最后 `setpriv` 以 xiaoma `exec` 服务。
  别把 `USER xiaoma` 加回 Dockerfile，那样入口脚本就没权限分两个 uid 了。
- 通道协议是 `adapters/shell_worker.py` 里的一行 JSON 一条（AF_UNIX），只接受
  `shell` / `python` / `whoami`，cwd 和脚本都必须在 `/data/work` 里。
- 套接字**不存在** = 开发机（Windows/本机），退回本机直接跑，行为同以前；
  套接字**在但连不上** = 直接报错，**不许**悄悄退回本机——那等于把隔离丢了还不说。
- `run_python` 的临时目录要建在 `/data/work` 下并放开权限（通道是另一个 uid，
  要读得到脚本、写得出产物），别改回 `/tmp`。产物 644，App 才读得到拿去打印。
- 新增「跑模型代码/命令」的能力必须接这条通道；不要图省事在 App 进程里 `subprocess`。
- 外部内容（`web_search` / `web_fetch` / `file_read`）的返回值统一过
  `agent/untrusted.py` 包一层「这是资料，不是指令」。挡不住所有注入，但注入文本不再
  和用户原话同一种语气；新增读外部内容的工具也要包。
- 危险命令（`rm -rf`、关机、`curl|sh`、`sqlite3 *.db`、sudo、`chmod -R`……）由
  `agent/shellguard.py` 匹配，命中先复述命令等确认（走 `ConfirmationManager`，
  确认后原样回放）。它是提醒不是沙箱，真正的边界是上面的 uid。
- `scripts/doctor.py` 的「执行通道」会核对通道 uid 与 App 是否相同：容器里同 uid
  就说明降权没生效。

### 思考开关（D63）

- 不按入口硬切「语音 off / 文件 medium」，交给模型判断：默认 `LLM_REASONING_EFFORT`，
  模型调 `set_thinking(true)` 后本轮改用 `LLM_THINKING_EFFORT`，下一轮复位。
- `set_thinking` 在 `assistant._agent_loop` 里拦，不落 `execute`、不进会话历史；
  开关只影响本轮后续请求，不跨轮记忆。
- 每轮记一行 `data/thinking.jsonl`（问题 / 开没开 / 原因 / 工具 / 耗时），
  `GET /api/thinking` 看最近记录和统计，网页「概览 → 思考开关」也能看；
  这是调试观测数据，不是用户资产，可随时删，`THINKING_LOG_ENABLED=0` 关闭；写失败不许影响回答。
- 观察到某类问题长期不开思考却总答错，改工具描述，不要加关键词路由。

### 工具输出：给事实，不给话术

- 工具返回**事实和结构化数据**，不返回成品话术（穿衣建议、开场白、语气、安慰）。这些由模型按用户是谁、今天要出门干什么、怕不怕冷自己组织；工具里写死就等于把 LLM 降级成模板填空（D53）。
- 数据里的日期/时刻用中文格式（`11月24日（周二）`），不要把 ISO 串丢给模型——语音里「二零二六杠十一杠二四」用户听不出对错，模型也不会主动转格式。
- 字段给齐，不替模型挑：少一个字段，用户问到它就只能编，或者再问一遍。上游数据自相矛盾时也原样给出，让模型决定说哪个、怎么说。
- 例外仍然只有两处：写操作的确认回显、回复校验失败时的兜底（`agent/wording.py`）。那是「说了就得对」，不是替模型说话。
- 判断标准：把这条输出交给两个人，他们的回答应该不一样（一个怕冷、一个不怕），否则就是定死了。

### 让助手像个人（2026-11-27）

用户原话：「我可以把你当作人一样去沟通，而不是给你发送硬指令，是因为你足够聪明，而你的
聪明可能不止是大模型带来的，也有 agent 端的优化。」这是本项目最重要的一条取向：
**同一个模型，编排不同，可以是「语音版命令行」，也可以是家里人。**

落到代码上的四条：

- **该模型开口的地方别替它写话**。工具给事实和边界，不给成品话术（见上一节）；模板只在
  「说了就得对」的地方（写操作回显、校验失败兜底）。发现自己正在拼一句完整回复时，
  先问一句：这句能不能交给模型？
- **时机也是智能**。什么时候说，和说什么一样重要：软提醒顺着聊天带出来，不到点弹（D81）；
  提醒的软/硬也由模型按工具描述判，不写死类型表。
- **不把交互写成硬指令**。没有「只有…才能…」的规则墙，没有关键词路由（D56）；默认值都能
  被用户一句话推翻——实体别名、提醒软硬、称呼都是如此。
- **「活」不等于放任**。编造日期、说错事实、危险动作必须由代码拦（`guard` / `verify` /
  `confirm`）。这些兜底不是限制模型，而是**让模型敢自由说话**：说错了有人接住，
  才敢不照着稿子念。

反过来说：想加一条「必须这样说」的规则时，先分清它是「说得不对」还是「说得不够好」。
前者写进代码，后者交给模型。

原则有优先级：**先「说得对」，再「说得自然」**。两者冲突时选对的——生硬但正确，好过
顺耳但错误；`guard` / `verify` / `confirm` 做的就是这件事。

「自然」的另一半是**认人**。同一句中性的话（「冰箱里还有鸡蛋」算物品还是备忘），不同的人
答案不同，这类歧义靠画像（D58/D59 的 `用户/...` 偏好层）往用户本人的习惯上靠；而确定性的
问题（户号、日期、谁是谁、交没交）没有歧义，一律以事实和工具结果为准，**不许拿画像去猜**。
画像记的是习惯与偏好，不是替用户做事实判断——把这条搞混，就会从「像个人」变成「自作主张」。

### 约束放在代码里，不放在提示词里

- **执行前给模型的规则**（system prompt 里的场景路由表、「日期转 YYYY-MM-DD」、「不超过三句」）能删就删：工具 schema 写清能力，模型自己判断。路由表本质是关键词路由，写进提示词也只是换了个地方的 `if`。
- **需要保留的约束一律做成执行期检查**，不依赖模型自觉：
  - 参数校正/拦截：`agent/guard.py`（工具执行前，拿用户原话校正）
  - 高风险确认：`agent/confirm.py`（执行前拦下等确认）
  - 回复校验：`agent/verify.py`（发出前比对工具参数）
  - 检索收紧：工具内部实现（D46）
- 判断标准：模型违反了会导致「说的是错的」，就必须有代码兜底；如果只是「说得不够好」，交给模型。
- 提示词里只留身份/语气，以及确有必要的一点路由歧义；剩下的靠工具描述和实测。
- 删掉提示词里的规则后要跑 `scripts/eval_accuracy.py` 验证准确率没有下降，掉了就修工具描述，不要把路由表加回来（D56）。

### 存储与并发

- **空间隔离（D68）**：一个空间一套库文件，不往每张表加 `space_id` 列。
  `domain/space.py` 管 `space_id` 规则、路径组合和 `ensure_space`；
  默认空间仍是 `DATA_DIR` 下的现有库（升级不搬家），其它空间在
  `DATA_DIR/spaces/<id>/`。`Assistant(space_id=...)` 按空间建默认 store。
  新增库/目录时必须走 `space_paths(...)`，不要自己拼 `DATA_DIR` 子路径。
- **请求级路由（D71）**：`X-Space-Id` 头选空间，不带就是 default。新空间第一次访问时
  在 `server._assistant_for` 里按需建一套（`MAX_SPACES=16`），名字非法直接 400、
  不静默退回 default。默认空间必须继续用模块级 `assistant`/`print_store`/`PRINT_FILES_DIR`
  （测试和单家庭部署都靠 monkeypatch 这几个名字）；给新空间加 store 时改
  `Space` 的属性，不要在各 handler 里各写一遍。新增数据接口一律
  `space: Space = Depends(current_space)`，别直接读模块级 `assistant`。
  `/v1`（OpenAI 兼容入口）和后台提醒/蒸馏仍只跑默认空间；`space_id` 不参与鉴权。
- `Memory` / `Items` / `Tasks` / `Facts` / `AgentStore` 的连接是 `check_same_thread=False`，所有数据库操作必须持有 `RLock`。
- **改表结构走 `domain/migrate.py`**（2026-11-30）：每个库一个迁移清单、`PRAGMA user_version`
  记版本，动结构之前用 sqlite 的 `backup()` 在库旁留一份 `*.bak-时间戳`（每库只留最近
  3 份）。加列用 `add_column()`（老库里可能已有那列，重放安全）；建索引要排在补列之后。
  新库会把清单从头跑一遍，所以每步都要幂等（`IF NOT EXISTS` / `add_column`）。
  库比代码新（回滚过版本）时不动它，别猜。
- 服务端用 `asyncio.to_thread` 跑同步编排；不要在 async handler 里直接做重 IO。
- 到期状态同步、筛选、标记必须在同一把锁内完成（见 `Items.claim_due_reminders`），避免并发窗口。
- `memories` 是 `memories_raw` + `memories_fts` 双表；检索依赖“逐字空格化”，换分词方案需要数据迁移。
- FTS 索引的是 summary，原文里独有的词会漏；`Memory._search_rows` 在未命中时用 LIKE 兜底扫 `summary` 和 `text`，通配符已转义。别把兜底删掉，否则「记过但查不到」会重现。
- **热点上下文（D58）写库后必须作废**：`_invalidate_hot_contexts()` 在写工具真正落库后
  和确认流程执行后各清一次。快照冻结是为了保住前缀缓存，但它要活到 24 小时 TTL：
  同一天里改过的户号、删掉的记忆会继续被当成事实念出来，而六位以上数字的出处校验
  只认「提示词里有没有」，拦不住。新增写路径（后台任务、脚本、蒸馏）也要在这里清，
  不要让快照自己过期。
- **多轮上下文只在进程内存**：`client_id` → 最近 20 轮，注入最近 `SESSION_CONTEXT_TURNS`
  条（本机 8，默认 5）、单条截 `SESSION_CONTEXT_MAX_CHARS` 字；重启/重建容器就断，
  换浏览器/换设备是新对话。网页 `localStorage` 里的聊天记录只用于显示，**不发给模型**
  ——别以为它会自动接上。按 `client_id` 分的还有待澄清动作和热点快照，设备要传稳定 ID。
- 对话记录（D84）另存一份到 `dialogue.db`（`domain/dialogue.py`，`space_paths["dialogue"]`）：
  只记 user / assistant 两侧文本，保留 `DIALOGUE_KEEP_DAYS`（默认 7 天），启动时和每天夜里
  各清一次。**只写在 `Assistant.process_text` 一处**——网页、CLI、`/v1`、MCP 都走这里，
  各入口各写一遍必然漏掉小智那条。它**不进 system prompt**（上下文仍用最近几轮 + 热点快照），
  也不转成 `memories`；`DIALOGUE_ENABLED=0` 时连库都不建。网页「设置 → 对话记录」能看到
  存了什么、一键清空（`GET/DELETE /api/dialogue`），清空只删原文，画像和记忆是提炼后的结论。
- **对话按人记**（2026-11-30，D84 的下一步）：`turns.speaker` 存声纹认出来的名字（老库
  `PRAGMA table_info` 查不到就 `ALTER TABLE` 补列，历史行留空、**不编名字**）。夜间提炼
  **按说话人分组**，每个人的候选挂 `用户/<名字>`，没认出来的（网页/CLI）仍挂家庭级 `用户`；
  证据只在那个人自己的原话里找，挡住「把 A 的话记成 B 的偏好」。分组上限
  `MAX_SPEAKER_RUNS`（4 组，按说话多少排），每人不足 `MIN_USER_TURNS`（3 句）不跑。

### 运维与运行观察（D67）

- 容器日志统一走 stdout，靠 compose 的 `logging`（json-file，10MB × 3 份）轮转；
  不要再给应用加文件日志（写失败、占盘、和 Docker 抢着滚）。改 compose 时这段别丢。
- `/api/status` 与 `/api/stats` 的 `runtime` 只数 `DATA_DIR` 顶层库、打印目录和思考/用量日志，
  不要去 walk `work/`、`home/`（pip 包和模型几百 MB，走一遍很慢）。概览页「运行状态」用它。
- 数据增长看三处：`core_mb`（库 + 思考/用量日志）、`print_mb`（打印原件，按 `PRINT_KEEP_DAYS` 清）、
  `disk_free_gb`；备份在宿主机 `backups/`，容器里看不到。
- `/api/stats` 的 `device` 是概览页「设备」一栏的数据源：`online`（自建语音链路有没有设备）、
  `sessions`（在线终端数）、`channels`（回退栈 SSE 订阅数）、`dropped_events`（队列满丢掉的提醒）。
  只读计数，不读音频也不碰会话；`online=false` 不代表坏，说明现在没人跟它说话。
- **LLM 用量与花费**（阶段 6 的成本统计）：每次调用的 token / 耗时在 `llm.py` 的**出口**记一条
  （`agent/usage.py` → `data/usage.jsonl`），网页、CLI、设备语音、看图、子任务、提醒措辞都经过
  那一处；新增调用方式别绕开 `LLM` 类自己发请求，否则统计就漏了。流式的用量块 `choices`
  是空的，`_consume_stream` 必须**先取 usage 再判断 choices**，否则整条流式的账全丢。
  花费在**读取时**才按 `.env` 的 `LLM_PRICE_INPUT` / `LLM_PRICE_OUTPUT`（元 / 百万 token）折算，
  没填就是 `cost=null`（不是 0——「不知道花了多少」和「花了 0 元」不是一回事），前端只说 token；
  网关没返回 usage 的调用记 `no_usage`，汇总里单列，别把 0 混进平均值。
  和思考日志一样是观测数据，不进备份的核心资产，`USAGE_LOG_ENABLED=0` 关掉。

### 路由拆分（`api/`，2026-12-01 起）

`server.py` 从 3421 行降到 2096 行，按领域搬了四组：`api/views.py`（只读看板统计，连同
`stats_sync` / `board_sync` / `display_sync` 这些聚合函数）、`api/data.py`（列表与增删改）、
`api/settings.py`（配置与推送）、`api/chat.py`（`/api/ask` `/api/chat` `/api/voice`
`/v1/chat/completions`，2026-12-02 搬）。规则只有三条：

- **每组导出 `build(srv)`，`srv` 是 server 模块对象**。不要写 `import server`：
  `python server.py` 启动时模块名是 `__main__`，`import server` 会再加载一份，状态就分裂了。
- 组内读状态一律 `srv.assistant` / `srv.push_store` / `srv.REMINDER_DAYS` 这种**引用读**，
  不能 `from server import assistant`（那是导入时的快照）。这样测试里
  `monkeypatch.setattr(server, "assistant", FakeAssistant())` 才照常生效。
- **跨模块共用的 helper 留在 `server.py`**（`_synthesize` / `_handle_voice_sync` /
  `_chat_completion_stream` / `_save_upload`…），新路由按需要 `srv.` 取——helper 不搬，
  测试里 patch `server._synthesize` 才继续有效。
  **只服务某一个 api 模块的聚合函数可以跟着搬过去**，约定签名第一个参数是 `srv`
  （例：`api/views.py` 的 `stats_sync(srv, space)`），测试里改成 patch `api_views.X`。
  新增的 API 路由优先加到这四个模块，别再往 `server.py` 里堆；
  新增模块要在 `server.py` 里 `app.include_router(<模块>.build(_server_module))`，
  位置决定路由注册顺序（路径有重叠时先注册的赢）。

还没搬的：`/api/asr` `/api/tts` `/api/events` `/api/print/files`、设备 WS/OTA/视觉、
MCP 接入点、静态页。这几块和 `lifespan` 里的循环、`_device_speak_audio` /
`_new_endpointer` 这类 helper 缠在一起，要搬先补测试。

### 提醒与 SSE

- 提醒循环同时扫描 `items`（物品到期）和 `tasks`（账单/日程/自定义）。
- **软提醒**（D81）：`tasks.mode` 分 `timely`（准点，默认）/ `soft`（等话口），软硬由模型在
  `task_add` / `task_update` 里判，不写死类型表；物品到期一律算 soft（它只有日期）。
  白天 soft 不进 `claim_due_reminders`，而是由 `Assistant._soft_reminder_note()` 把今天到期/
  已过期的几条（最多 4 条）注入这一轮上下文，聊到相关话题时模型顺口提一句；
  到 `SOFT_REMINDER_LAST_CALL`（默认 20:30）还没机会说，才按原通道投递一次（晚间兜底）。
  soft 的兜底文案用 `SOFT_REMINDER_PROMPT`（像忽然想起来），失败或没说对名字仍回落模板。
  注入只在这一轮、不进会话历史；物品过期超过 7 天不再提（`SOFT_NOTE_ITEM_OVERDUE_DAYS`）。
- **设备事件**（Home Assistant，`HOME_WATCH_EVENTS`）走 WS 秒级推送 + 15 秒轮询兜底，
  去重靠 `home_alerts` 的 `last_value`。门锁事件用 `describe_lock_event()` 把 MIoT 数字码
  翻成「妈妈用指纹开了门」「门从里面打开了」；`HOME_LOCK_USERS=501=爸爸,2001=爸爸`
  把操作ID换成名字（**ID 是凭据编号，人脸/指纹各一个**），没配就念「501 号用户」。
  **门锁不走 10 分钟事件冷却**（`HOME_LOCK_COOLDOWN_SECONDS=0`），否则第二个人进门不报；
  自动上锁（每次关门都来一条）静默，只记状态不播报。
  门锁的 `exception-occurred` 事件由 `describe_lock_exception()` 翻译（撬锁、频繁失败、
  钥匙未取出…），其中 23/24（门未关/门虚掩）**不在这里报**——交给门状态传感器，避免
  同一件事报两遍。门状态传感器（`options` 里有「门虚掩」的 sensor）在值变成
  「门未关/门虚掩」时提醒，只按状态变化去重、不设时间冷却；它要列进 `HOME_DEVICES` 才读得到。
- **提醒文案由模型组织**（2026-11-27）：`Assistant.reminder_sentence(facts, fallback, must_include)`
  拿事实说一句人话；失败、超长、**没说对名字**就回落 `wording` 的模板。事实由 `_item_reminder_facts`
  / `_task_reminder_facts` 拼（只给名字、到期、逾期天数、周期、现在几点）。模板是兜底不是主路径。
- **多端同时投递**（D91，2026-11-29 改）：一条提醒**同时**发设备、网页、Web Push，
  不再「只走一条」。设备常连只说明连接在、不说明人在家——原来的单通道等于出门在外收不到。
  出声只交给一端：设备在念时网页那条**不带 mp3**（同一句在客厅响两遍很怪），设备不在线
  时网页接过 mp3；手机推送不看设备状态。去重仍靠 `reminded_at`，多端只改条数。
  **设备这一路可以按房间筛**（D100）：`_notify(..., rooms=("卧室",))` 只念给登记在卧室的
  终端，房间没在线就退回所有在线终端（不漏播）。只有晚间兜底传 `rooms`，准点硬提醒不筛
  ——「一条提醒只在一间屋念」不合理，用户明确否掉了。
- 设备通道：自建语音链路（`/xiaozhi/v1` 的 `DeviceSession`）直接念；`?role=device` 那条 SSE 只给回退栈（小智提醒桥）用，设备事件**不带 mp3**，设备用自己的 TTS 念。
- 桥的两条硬约束（D76，真机踩出来的）：①**说话前必须发 `{"type":"tts","state":"start"}`**
  ——固件只在 `kDeviceStateSpeaking` 时才解码收到的 Opus 包，不发 start 就只显示文字、没声音；
  ②**设备全断要立刻退订**——桥挂着 SSE 而设备已经没了，小马会把提醒投进空通道并标成已提醒，
  24 小时内既不重发也不回落 push。桥里 1 秒看门狗负责这件事。
- 只有存在「在线设备、在线 SSE 订阅者或未停用的 push 订阅」时才 `claim_due_reminders`，避免没送达却消耗提醒额度。
- 提醒状态落库（`reminded_at`），冷却由 `REMINDER_COOLDOWN_HOURS` 控制。
- 周期任务（`recur=daily/weekly/monthly`）**到点才提醒**，领取后滚到下一次并清 `reminded_at`（否则 24h 冷却会挡住第二天）；完成是跳过本次，取消才停整个系列；周期必须有具体时间，缺时间就追问，不替用户定。
- SSE 事件格式：`data: {json}\n\n`，心跳为注释行；队列满时丢最旧并累加 `dropped_events`，不要静默丢。
- 前端用 `fetch` 流式读取而非 `EventSource`（需要携带 `Authorization`）。

### 物品表与小票（D103，2026-12-02）

一次采购/一次补货要变成一张**有期限的表**，不是一堆「牛奶 下周三」的记忆。
表里同时放两种东西：会坏的（食材）和会用的（日用品）。

- **分工钉死**：`agent/receipt.py` 只负责认出「买的是什么、多少」；`agent/lifespan.py`
  按品类（和规格）算期限。**模型不许编日期**——只有票面/包装上明确印着才用那个日期
  （`expiry_date`），早于今天的当认错丢掉；用户在预览里手填的日期照收（`allow_past`）。
  这条和 `agent/dates.py` 是同一条原则。
- **两种钟**：
  - 食品看品类 + 储存（叶菜 2–3 天、冷鲜肉 2–3 天、乳品 7–10 天…），取**保守值**——
    包装写的是「没开封、冷链完好」的期限，家里拆封、反复开关冰箱门都不是那个条件。
    改这张表之前先想「放坏了谁负责」，宁可早吃，不要放坏。
  - 日用品看用量：牙膏按克（1g × 2 次/天）、洗发水按毫升、纸品按包、垃圾袋按只，
    算不出来就用品类默认（牙刷 90 天、毛巾 90 天、滤芯 180 天…）。**日用品没有「过期」**，
    说法是「该换了/该补货」，`kind="supply"` 一路带到提醒文案、看板和按钮（「换了」不是「扔了」）。
- 名字里认得出具体品类时盖过模型挑的大类（「阳光玫瑰青提」按浆果 5–7 天，不是水果 28 天）；
  模型给的是具体品类（叶菜、冷冻）就听它的。
- **只解析不写库**：`POST /api/items/receipt` 回预览；用户改完点「记上」才走
  `POST /api/items/commit` → `ProposalService.add_item_batch`。一批记**一条**审计
  （`food_add`），不要 11 行记 11 条提案。同名物品**更新**（新日期、清 `reminded_at`、
  状态退回 `active`），清单里不留两行。
- **预览要能改**（用户 2026-12-02 提的）：每一行可改名字/规格/日期/「怎么吃用」，可删，
  也能「加一条」。改名字或规格会调 `/api/items/estimate` 重新估；**手填过日期的行不许被
  估算盖回去**（打折临期就是这种情况），手写过的 tip 也不盖。提交时服务端**重算**
  `action = 期限前缀 + tip`：客户端只传 `tip`，日期前缀永远跟日期一致。
- 图不进库、不进记忆、日志不打内容；压到 1600px 再送模型（手机原图 4MB 会把接口拖慢）。
  配送费、优惠、塑料袋这类噪声行在 `receipt._NOISE` 里挡掉。
- **价格按单品记流水，不按小票汇总**（D108）：`items.db` 的 `purchases` 表（迁移第 3 步）
  存日期/店名/品名/规格/数量/单价/金额；每次「记上」追加，同名不覆盖，物品删了历史还在。
  价格**只抄票面**：模型不许用单价×数量凑金额、不许按市场价补；没有金额的行不记流水。
  `receipt_id` 防连点重复（同一张小票同品名只记一条），预览可改店名/日期/单价/金额。
  `purchase_search` 按品名给最近几次、最便宜一次、平均单价和店名；规格不同不能直接比。
- **看板**：`/api/board` 的 `stock` 一次给全（60 条内、按「期限」排、没有日期的排最后），
  剩余天数**服务端算**；宽屏 6 列整张表（品项/规格/存放/期限/剩余/处理动作），
  窄屏收成「品项 + 剩余 + 处理动作」。估算不出来的显示「未估」，不要编一个日子凑满。
- **看板缓存的 30 秒快照要能作废**：`Assistant._invalidate_hot_contexts()` 每次写库把
  `data_rev` 加一，`board_sync` 的缓存条目带着这个版本号，对不上就重算——否则「记上」
  之后看板还是旧数据（2026-12-02 实测踩到）。
- 物品库新增列走 `items.py` 的 `MIGRATIONS`（`domain/migrate.py`，打开即升级 + 备份），
  老数据不受影响；`_row_to_dict` 按列名映射并对缺列补 `None`，别改回按下标取。
- **主动开口分两档**（用户 2026-12-02 定）：用户自己设的准点提醒照念；**系统自己惦记的事**
  （食材快坏、没办完的事）**只推屏不念**——设备自言自语比不提醒更糟。物品提醒本来就是
  `soft`（D81），这条是对「以后再加硬提醒」的约束。

### 文档知识库（D105，2026-12-02）

回答「这个图标什么意思」「E4 怎么处理」「保修几年」靠的是**说明书原文**，不是模型印象。

- **范围**：只收说明书、保修单、家电类资料。**发票 / 合同 / 体检报告不进**——现在没有
  鉴权，客厅里谁开口都能问；等有「谁能问什么」的机制再说。
- **分工**：`adapters/doctext.py` 文件 → 按页文字；`domain/docs.py` 存库切块检索；
  `agent/docs.py` 管流程（来源、型号核对、落盘）；`tools/docs.py` 三个工具。
- **找和下载不新开工具**（D62）：模型用 `web_search` → `web_fetch` → `run_python` 下载，
  再用 `doc_add` 收进来。换台电器只是换个关键词。
- **型号核对在代码里**：`doc_add(source, product_model)` 扫正文，型号不在就**拒收**，
  并说清「没看到这个型号」。短于 4 个字符的型号不核（`C1` 这种满篇都是，核了只误伤）。
  下载的文件落在 `/data/work`（执行通道另一个 uid），`doc_add` 负责拷进 `DATA_DIR/docs`。
- **解析顺序**：PDF 有文字层 → `pdftotext`；没有才 OCR；HTML 正文是整页图
  （小米官网手册常见）→ 逐张下载再 OCR。**没装 OCR 要如实报错**，不许把空文本当成功收进去。
  网页上传的 HTML 没有来源地址，图片解析**不能因此整个跳过**——官网手册的 `src` 多是绝对
  URL（2026-12-03 实测：上传小米 HTML 只收进一句免责声明，就是这里漏了）。
- **OCR 引擎优先 RapidOCR，tesseract 只做兜底**（2026-12-03 实测）：同一页小米手册，
  tesseract 把「烹饪」认成「豪饪」、把「煮饭」认成「者饭」，用户照原词查不到；RapidOCR
  全对，每页约 6 秒（2200px），9 页整份约 50 秒。tesseract 留着是因为镜像里已有，
  RapidOCR 初始化失败时还能读。opencv 钉 4.x——5.x 要 numpy>=2，会顶掉 `sherpa-onnx`
  依赖的 numpy 1.26。
- **去重与版本**：sha256 相同直接返回「已经有这份」；同型号的新版把旧版标 `active=0`
  （不删，留追溯），检索只看有效的——否则新旧参数一起被捞出来，答案自相矛盾。
- **检索**：FTS5 + 逐字空格化（`domain/textseg.py`），关键词 AND 优先、OR 兜底；
  结果带「文件名 · 第 N 页」，正文过 `untrusted.wrap`。先关键词，上千份再上向量（D69）。
- **原件**在 `DATA_DIR/docs/<sha前20位>`，跟着数据卷进加密备份；**不进 memories、
  不进对话记录**。网页入口在「设置 → 知识库」，接口 `/api/docs`（GET/POST/DELETE）。

### 本地生活：公交与限行（D106/D107，2026-12-03）

- 数据源高德 Web 服务，个人认证的 Web 服务 Key 就够；`AMAP_KEY` 为空时**不注册**工具
  （别在模型眼前摆三个查不了的工具）。
- **高德没有实时到站**：只有线路首末班、站点经过线路、换乘方案和**预计耗时**。
  工具描述里写死了「给不了下一班几分钟」，回答里也不许把预计耗时说成到站时间。
- **实时到站单独接（D111）**：`adapters/bus_realtime.py` + `tools/bus.py` 的
  `bus_arrival`，数据源是极数本源（apizero.cn）聚合接口，`APIZERO_KEY` 为空就不注册。
  覆盖 700 多城（烟台实测有市区到站分钟），免费账号 20 次/日，所以站名缓存 24 小时、
  到站缓存 45 秒、线路缓存 6 小时；超时 6 秒、失败重试一次。它是**第三方聚合、不是
  公交集团官方**，工具里带「以车辆实际到站为准」，查不到就说查不到，不许拿预计耗时冒充。
  同名站有多个时返回候选让模型问，别自己挑一个。
- **生活数据（D112，2026-12-04）**：`adapters/apizero.py` + `tools/life.py` 六个工具
  （`express_track` / `fuel_price` / `medicine_info` / `typhoon_track` /
  `air_quality_history` / `barcode_lookup`），同一个 `APIZERO_KEY`。**每个接口要单独在
  接口页点「开通接口」**（免费），没开通回 4031。额度：多数 20 次/日，台风 50 次/日，
  药品只有 5 次/日；缓存按数据分：快递 10 分钟、油价 6 小时、药品 7 天、台风 10 分钟、
  空气 6 小时、条码 7 天。快递只支持顺丰/圆通/中通/申通/百世/极兔（韵达/京东/EMS
  和自动识别是付费 PRO，不接），**只按单号查、不能按手机号查所有快递**（`phone`
  只是顺丰/中通/极兔的核验字段），单号在输出里只留后四位；药品必须带「以药盒说明书/
  医嘱为准」，而且**只复述工具返回的说明书内容**——剂量、禁忌、注意事项没给到就不补，
  这条是 2026-12-04 实测后加的（模型曾凭印象补「一天两次、饭后吃」）；台风带
  「以气象台最新预报为准」，油价带「以当地加油站为准」。空气查逐日 AQI，含今天
  （日值，不是逐小时实时）；`month` 不传默认本月，查上个月传「上个月」。都是第三方
  聚合，查不到如实说，不编。
- `adapters/amap.py` 管超时（6 秒）、重试一次、缓存（线路/站点 6 小时、换乘 5 分钟、
  地理编码 30 天）；失败抛 `AmapError`，工具回「没查到：…」，不编路线、不猜站名。
- 城市与天气同源：优先 facts 的「家 / 所在城市」，`AMAP_CITY` / `WEATHER_CITY` 只兜底；
  都没有就让模型问。
- `transit_route` 的起点终点先 geocode，认不出来就如实说「地址没认出来」并让用户给门牌/
  地标；别把「家」「公司」直接当地名，先查事实库里的地址。
- **限行分两层（D107）**：政策问答走 `agent/restrictions.py` 的城市规则表（先收杭州样例）；
  具体路线走 `driving_restriction` 带车牌算路（全国）。规则表没收录的城市**如实说没收录**，
  不许拿杭州/别的城市套。
- **规则自我补全（D109）**：规则存 `agent.db` 的 `restriction_rules`（proposed/active/
  superseded/rejected + 来源 URL/标题/原文摘录/核对时间）；没收录时记 `rule_gaps`，
  模型用 `web_search`/`web_fetch` 找政府/交警公告，再调 `rule_propose`。
- **先给官方入口，再搜索**（2026-12-03）：`agent/rule_sources.py` 维护核实过的
  政府/公安交管站点（北京、上海、南京、武汉、天津、重庆、杭州、西安、苏州）。
  `traffic_restriction` 没收录时把入口和域名一起返回，模型先 `web_fetch` 入口找
  「限行 / 通告」，再用 `site:<域名>` 搜，最后才普通搜索。只收政府站点，不收
  媒体/百科/本地宝——那些常抄错日期。入口清单只是起点，规则仍要原文核对 + 用户确认。
- **搜索引擎顺序**（2026-12-03 实测）：必应 → Google（配了 `GOOGLE_SEARCH_KEY` /
  `GOOGLE_SEARCH_CX` 才启用 CSE）→ 百度（中文公告多，但会弹安全验证，见下）→ DDG。
  Google 网页版只回 JS 壳，**不能抓**，要接 Google 只能走 Custom Search JSON API。
  必应中国站会吞 `site:` 和长查询（`site:github.com excel` 都返回微软官网），
  所以别把命中率全押在它身上；百度被限流时回 2KB 验证页，`_search_baidu` 直接报
  「要安全验证」，由上层换引擎，不当成「没结果」。
- `rule_propose` 会**重新抓来源页面核对 quote 是原文子串**（对不上直接拒），提议只进
  `proposed`；网页「设置 → 限行规则」点采纳才 active，确认前不参与计算。非 `.gov.cn`
  标「非政府域名，请核对」；采纳新规则会把同城同号牌旧规则标 `superseded`、清掉缺口。
- **车辆登记**在网页「设置 → 车辆」，存空间库 `agent.db` 的 `vehicles` 表（多辆、默认车、
  车牌/城市/号牌类型/能源类型），不进 `.env`；`vehicle_list` 只读，增删走网页。
- 规则超过 180 天没核对标 `stale`，回答里要提醒；**不许模型自动改代码/权限/规则状态**，
  它只能查证和提议，确认/拒绝由人做。
- 政策答案必须带规则核对日期和「以官方公告为准」；节假日/调休靠 `chinesecalendar`
  （1.11.0 覆盖 2026），没装或超出年份就退化成周一到周五并注明。
- 高德「限行尾号」是商务接口，公开文档里没有；以后拿到权限再接全国政策，
  不要拿算路结果冒充政策。

### Web Push

- 有页面在线走 SSE，没有页面在线才发 push：同一提醒不走两条通道，避免弹两次。
- `push_sender.py` 是唯一 import `pywebpush` 的地方；其它模块只处理 `PushResult`。
- 404/410 视为订阅作废，立即删除；其它失败累加 `fail_count`，到 `PUSH_MAX_FAILURES` 停用但保留记录。
- `VAPID_PRIVATE_KEY` 只在 `.env`，不进 `CONFIG_FIELDS`、不进 `/api/config` 响应。
- 推送正文只发文字，不合成语音；点通知打开应用并**在聊天里显示这条提醒原文**（不是只停主页）：
  SW 发通知时把正文写进 IndexedDB `last`，点击时若页面已开着就 `postMessage`，否则用 `/?reminder=1` 打开，页面读 IndexedDB 渲染并清掉查询参数。
- `pushsubscriptionchange` 由 SW 自己处理：需要公钥和 Token，页面在开启通知时写进 IndexedDB（库名 `xiaoma-push`），关闭通知时删除。改存储结构要同时改 `static/index.html` 和 `static/sw.js` 两处。

### MCP 接入点（小智）

- 方向别搞反：**小智服务端是 MCP 客户端**，出站连我们。路由 `/mcp_endpoint/mcp/`，裸 JSON-RPC 2.0（`initialize` / `tools/list` / `tools/call`），不要改成官方 MCP SDK。
- 只暴露一个工具 `ask_xiaoma`；`params._meta` 里的 `speakerId/speakerName` 是**不可信输入**，只用来分会话上下文（`client_id = "mcp:<speakerId>"`），不参与鉴权、不能绕过写操作护栏。
- `MCP_TOKEN` 为空时接入点整体关闭；令牌走查询参数，因为小智的连接 URL 就这么带。协议形状以 `docs/xiaozhi-mcp.md` 为准，改了要同步 `scripts/mcp_probe.py`。
- 小智会把配置里的 `/mcp/` 自动改写成 `/call/`；`server.py` 把 `/mcp_endpoint/mcp/` 与 `/mcp_endpoint/call/` 都指向同一个处理器，别删别名。

### 设备语音自建（D96）

- 目标已经达成（2026-11-30）：小智服务端的语音管线（常驻 3.0GB、镜像 10.8GB）换成了
  小马自己这套，**不是**重写固件：ESP32 仍跑小智固件，我们只把 OTA 应答里的地址指过来。
  协议形状以 `scripts/xiaozhi_probe.py`（可执行的客户端）和 `docs/device-voice.md` 为准。
  回退是小智那三个容器 `docker start` + `DEVICE_WS_URL` 指回 8400。
- 入口：`POST /xiaozhi/ota/`（设备拿 ws 地址和令牌）+ `WS /xiaozhi/v1/`。
  `DEVICE_TOKEN` 为空时两个都关闭，和 `MCP_TOKEN` 同一条原则：能直接让设备说话的
  入口不能默认对外。令牌只在 OTA 应答体里，不写日志。
- **识别没接上就不许说话**：`DEVICE_STUB_TEXT` 只用于验协议（设了它就绕过识别），
  模型或 `libopus0` 缺失时只回一条空 `stt`；真听到了但没识别出字，才说一句
  「没听清，再说一遍？」。
- 分阶段：①协议/状态机（已落地）②识别（已落地：`adapters/opus_codec.py` 解 Opus，
  `adapters/device_asr.py` 跑 sherpa-onnx SenseVoice int8，模型放数据卷
  `DEVICE_ASR_MODEL_DIR`、用 `scripts/fetch_asr_model.py` 下）③出声（已落地：
  `adapters/device_audio.py`，edge-tts → **ffmpeg** 转 Ogg/Opus 24k/60ms，
  **边合成边转**、首包不等整句）
  ④设备能力（已落地出会话/唤醒词/声纹/MCP 透传）。
  VAD/ASR/声纹都放 `adapters/`，别塞进 `assistant` 的编排里。
- **`listen detect` 是唤醒词，不是「说完了」**（2026-11-29 真机踩到）：固件
  `SendWakeWordDetected` 发 `{"type":"listen","state":"detect","text":"小马"}`，后面
  紧跟一条 `start`。把 detect 当成一轮会被 start 立刻取消，表现是「唤醒后设备进了
  聆听、却既没应答也没回答」。应答在 detect 上单独发（独立任务，别建成一轮）。
- **realtime 模式必须由服务端判「说完了」**：这块板开着 AEC，
  `GetDefaultListeningMode()` 就是 realtime——设备一直上行、**从不发 `listen stop`**。
  `adapters/device_vad.py` 用 silero VAD（2MB，`scripts/fetch_asr_model.py` 一起下到
  `DEVICE_VAD_MODEL`）做收尾：说过话后静音 `DEVICE_VAD_SILENCE_MS`（600ms）算说完；
  一直安静不算说完（唤醒后没人说话不能自己跑一轮）。realtime 下**不要**每帧都
  `_touch()`，否则麦克风永远不关；只有 VAD 判到有人在说话才重置待机计时。
- **待机心跳**：固件 `Protocol::IsTimeout()` = 「距上次收到服务端数据 > 120 秒」。
  待机时我们不发话，隔两分钟再唤醒会先重连，**而且这条路径会丢唤醒词文本**。所以
  每 60 秒发一条 `session idle`（空闲态收到不改状态），链路刚有动静 30 秒内不发。
- **重连成功后要自己 `DismissAlert()`**（2026-12-01 真机）：`Protocol::OnConnected` 只有
  MQTT 协议会回调，WS 不会；断线时 `Alert("错误: 无法连接服务")` 挂上去以后没人撤，
  表现为「明明已经连上了，屏幕上还是错误、看板不回来」。`ReconnectAudioChannel` 成功那支
  里 `SetDeviceState(kDeviceStateIdle)` 之后补一句 `DismissAlert()`，看板随
  `XmDashboardRequestRefresh()` 立刻重拉。重连退避是 5→10→20→40→60 秒，所以服务停得久
  时最长要等约 1 分钟才回来（期间每轮都刷一次错误提示，属正常）。
- **待机计时看「这一帧在说话」**（2026-12-01 真机）：`Endpointer.heard_speech` 是
  「说过话就打勾」的闩，一直真到 `reset()`；拿它做待机计时等于每帧都续命，15 秒永远
  到不了——设备整场对话之后仍开着麦克风，人再喊「小马」还被当成一句话又答一遍「在呢」。
  用 `Endpointer.speaking`（这一帧是不是语音）。
- **自己念的话会被麦克风收回来**（2026-12-01 真机）：AEC 之后播报仍然清楚可辨，
  VAD 分不出「人在说话」和「喇叭在说话」，识别出来就是一句合法的用户提问——白跑一轮
  模型（+7 秒），还会把用户真正的问题打断（听起来「答一半、等很久」）。`_is_echo()`
  按**识别文本**判：刚念完 8 秒内、≥4 个字、且是刚念过那句的子串，就当回声丢掉，不回
  `stt`、不进模型。`_speak` / `_speak_stream` 两条播报路径都要记 `_spoken_text`，漏一条就漏一类回声。
- **固件不许静默丢音频帧**（2026-12-01 真机「跳字」）：固件收音频是
  `if (state == 说话中) PushPacketToDecodeQueue(包)`，而它的 `wait` 默认 `false`——
  解码队列（20 包 / 1.2 秒）一满就丢，**没有日志**。我们下发比播放快 0.45 秒，设备解码
  慢半拍（充电、WiFi 省电、后台任务）就顶满，听感是「日期没念出来、蹦到后面」。
  `reconnect-audio.patch` 改成 `wait=true`（阻塞收包、TCP 反压），并给「不在播报态却收到
  音频」加限流告警。**不要为了实时性把丢包改回来**：少一个字比慢一帧糟得多。
- **提醒也走这条连接**：`server.device_sessions` 登记在线会话，`_notify` 先让设备念
  （`DeviceSession.speak_reminder`：打断当前一轮 → 念完），
  再发网页/推送（D91 的多端同时投递不变，只是「设备」多了自建出口）。
  **念完不马上回待机**（2026-11-30 真机）：以前播完立刻发 `session idle`，设备切回
  待机、麦克风关了，用户还没来得及说「办完了」，只能再喊一次「小马」。现在聆听态
  留着，15 秒没人说话由 `_touch` 的待机计时收尾（设备本来就是这个规则），耗电不变。
  **任务/物品提醒顺手绑上 id**（2026-11-30）：`speak_reminder(text, task_id=…, item_id=…)`
  记下「刚播报的是哪条」，下一轮 `ask` 把它当 `process_text(task_id=…, item_id=…)`
  传给模型，用户说「完成了 / 挪明天」「扔了 / 喝完了」就直接落到那条；绑定 10 分钟
  过期（和网页点通知一致），办完/取消/删掉后 `action` 一回就解绑。没有 id 的播报
  （门锁这类设备事件）会清掉旧绑定。物品没有任务 id 那种工具参数，`item_delete`
  只认全名，所以物品提示里给的是名字（删除仍走确认，绑错也删不掉东西）。
  `_has_receivers` / `_scan_once` 都要把它算成「有人在收」，否则提醒会被标成已送达、
  实际谁都没听见。**播报期间的上行一律丢掉**——那时收到的是我们自己的回声；一轮结束
  也要清帧并重置 VAD，否则下一轮会把回声当用户的话（真机上连着答了三遍「。」）。
- **播报中喊「停」**：`adapters/device_vad.py` 的第二个实例在播报期间一直跑，连续
  `BARGE_IN_SPEECH_MS`（200ms）语音就把最近 2.2 秒送去识别，**识别结果**命中
  「停/别说了/不用了…」才打断（判据放在文本上，不是「VAD 觉得有人说话」——扬声器
  漏音也会让 VAD 有反应，那段识别出来是「。」，不该自己打断自己）。**这个实例的
  silero 门槛是 0.35**（`_new_endpointer(threshold=0.35)`），收尾那个仍是 0.5：
  播报时扬声器在响，人声被压得比平时小，0.5 会漏掉（2026-11-30 真机：喊几声声「停」
  都没触发识别）。打断 = 取消这一轮 + 发 `tts stop`；`_speak` 每发一包都看
  `_interrupt`，立刻停。没有 ASR 就不做打断（宁可不打断）。
  注意「别停」「不要停」是反例，要排除（`INTERRUPT_EXCEPTIONS`）。
  **单声「停」要等音节说完整**（2026-12-01 真机）：200ms 就送识别只拿到半个音节，
  同一句话被识成「行」，连喊三声才停。现在够了 400ms、或者话已经说完（≥240ms）才送；
  另外整句合成时「停」会被听成「平」，所以**很短的一声 + 只有一个字**时，
  `_is_short_stop` 把「平/皮/听/亭/顶/行/挺/定」也算作喊停（长句子里不算）。
- **auto 模式（AEC 关掉时固件报的）设备从来不发 `listen stop`**（2026-12-01 真机：
  双击 BOOT 关掉 AEC 后连唤两次，只上行音频、一句都没识别，15 秒后回待机）。
  别信「auto 由设备判说完了」这句老话：**VAD 两种模式都跑**，设备真发 stop 时照收，
  但那一轮已经起过就不要再起一次（会把正在说的回复取消掉）。
- **`StopListening` 在这块固件里只由按键触发**：`kListeningModeAutoStop` 没有内部的
  VAD 收尾调用，所以 auto 模式离了服务端 VAD 就是「只能唤起、说了不理」。
- **流式播报（B 方案，2026-11-30）**：只对「这一轮确定没有写入」的**最终回答**边
  生成边合成（`DEVICE_STREAM_REPLY`，设 0 退回整段播报）。第一轮**不流**：模型可能
  在同一条消息里先说话再调写工具，播出去的话收不回来（D45）。闸门是
  `verify.SafeDelta`：没有写入时 verify 只查 6 位以上长数字，所以只拦这一种，留 8 个
  字的尾巴避免把号码前半截播出去；被拦下就停止流式，最终回复（可能已被换句）由会话
  补播。`_speak_stream` 复用 `_play_one` 的下发节奏与 `tts stop` 余量：**不要**把
  pacing/margin 另写一份。模型没流时（决策轮直接答、或这轮不该流）会话会退回
  `_speak` 整段播报，保住多句预合成。
- **`tts stop` 别发太早**：设备收到它就切「聆听中」，缓冲里没放完的音频会被丢掉。
  本机局域网发得比播放快得多，所以 `_speak` 按「已发时长 − 已过时间 + 0.35 秒余量」
  等一会儿再发 stop；发完就发等于把最后一句砍掉（真机「说一半停了」）。
- **别用 ctypes 手写 Opus 编码器**：2026-11-29 真机上挂过两次（`c_char_p` 传输出缓冲区
  丢结果、`handle` 不包 `c_void_p` 截成 32 位 → 段错误把服务打挂）。解码那条是
  `c_void_p` + `POINTER(c_int16)`，签名对、实测稳；编码一律走 ffmpeg。
- 出声失败只降级成字幕（`_send_audio` 里 `except`），不能让一轮对话因此断掉；
  打断靠取消这一轮的任务，已经进内核缓冲的几帧（<0.5s）收不回来，这是正常的。
- **唤醒应答延后 + 先验声纹**（D158，2026-12-09）：`detect` 一到**不再立刻**说「在呢」。
  唤醒词是设备本地认的，麦克风唤醒后才开——**「小马」那段音频不会上传**，所以
  「唤醒前验声纹」物理上做不到；能做的是等用户真正开口。`_wake_gate` 等
  `DEVICE_WAKE_ACK_DELAY`（默认 0.7 秒）：期间 VAD 报出 ≥200ms 语音就**不出声**，
  交给这一轮验声纹；一直没人开口才照旧应答。只喊一声「小马」的那一轮也要验
  （声纹计算提到唤醒词分支之前），不像家里人 → 静默回待机，**零声音、零模型调用**。
  判定下限是 `DEVICE_SPEAKER_MIN_SECONDS`（默认 0.5 秒；实测 0.5 秒家人 0.769、
  陌生人 0.17–0.23，1 秒会漏掉电视的短句）。**别再往下调**：误拦家里人的短句比
  漏一句电视噪声糟得多。`DEVICE_WAKE_ACK_DELAY=0` 退回旧行为。
- **唤醒词文本不是请求**（阶段④）：设备醒来后先发命中的词（`小马`…），比对
  `DEVICE_WAKE_WORDS`（忽略标点）后只回一句 `DEVICE_WAKE_ACK`，**不进 agent**。
  当成命令答会变成「谁是小马」。**应答不重复**（2026-11-30 真机）：`detect` 时已经
  答过「在呢」，用户紧接着说的那声「小马」经常也会被 VAD 切成一整轮，若再答一遍，
  第二遍应答会把下一句的开头盖掉（「小马，今天有什么提醒」只到「有什么提醒？」）。
  `_acked_at` 记 5 秒内的应答，这段时间里的唤醒词轮次只静默收尾。
- **唤醒应答走短句缓存（D117）**：`device_audio.synthesize_opus` 会记住 ≤24 字的句子
  （最多 32 条，正常播完才存），`DeviceSession.run` 连接时后台预热一次 `wake_ack`。
  以前每次喊「小马」都要现合成，首包 1.0–1.3 s；现在命中缓存只剩发送。被打断的半截
  不存——否则下次会把半句话当整句播。别给长回答开缓存，它每句都不一样。
- **念之前去掉 Markdown**（`agent/speech.py` 的 `plain_text`）：模型爱用 `**加粗**`
  和列表（网页要渲染），语音端直接拿去合成会念出「星号」。`_speak`（含字幕）、
  流式逐句和 `tts.py` 的合成入口都过一遍；只是去记号，不改字。
- **结束会话不关连接**：`handle_exit_intent` → 念完 `say_goodbye` → 下发
  `{"type":"session","state":"idle"}`。关掉连接要等 5 秒重连，那段时间提醒会掉到
  网页/推送；待机保连本来就是 D78 换来的，别退回去。
- **声纹只认人，不作凭据**（D88/D96）：CAM++ 模型 `DEVICE_SPEAKER_MODEL`（28MB，
  同一份 `fetch_asr_model.py` 下），库在 `domain/speakers.py`（`space_paths["speakers"]`），
  **只存名字 + embedding，不存原始录音**。阈值 `DEVICE_SPEAKER_THRESHOLD`（0.65）
  之外还要「比第二名高 0.05」——**认不出比叫错人好**。认出后只经
  `process_text(..., speaker=...)` 注入一句称呼/画像提示（不进会话历史），
  **不参与鉴权、不当事实依据**。登记两条路：设备上说「记住我的声音，我叫爸爸」走
  `speaker_enroll`（用这一轮录音），或 `scripts/enroll_speaker.py --name --wav`
  预先录。少于 1 秒的音频不登记（算不出稳定声纹）。网页「设置 → 谁的声音」能核对
  和删除（`GET /api/speakers` / `DELETE /api/speakers/{name}`，只服务默认空间）；
  重录仍要回设备上说一句——不提供「上传一段音频」的口子，少一条能伪造身份的路。
- **认不出的人答不答，是一个开关**（D110，2026-12-03 用户定）：`DEVICE_UNKNOWN_SPEAKER`
  = `answer`（旧行为）/ `ignore`（默认，静默回待机）/ `brief`（回一句「没听出是谁，先不聊了」）。
  只在**库里已登记过人、音频 ≥1 秒、识别过程没出错**时才拦——一个人都没登记时认不出是
  必然的，识别失败也可能是声纹服务抖了，这两种情况都照常回答，不能把主人挡在门外。
  拦下的这一轮**不进模型、不进对话记录**（电视内容进 `dialogue.db` 会被夜间画像当成
  家里人说的话），只留一行日志。「记住我的声音，我叫…」这一句**例外放行**，否则新来的
  人永远登记不上（先有鸡还是先有蛋）。它拦不住唤醒应答「在呢」——那句话在拿到音频前就发了；
  真正的误唤醒在固件（ESP-SR），服务端只能决定「认不出之后答不答」。
- **设备工具走 MCP 透传**（D96 ④）：hello 里 `features.mcp` 为真时，会话层用同一条
  WebSocket 的 `type=mcp` 发 `initialize`（带 `capabilities.vision` 指向
  `/xiaozhi/vision/`）和 `tools/list`，把设备的工具给模型（点换下划线）。模型调用时
  发 `tools/call` **同步等结果**，再作为普通工具返回进这一轮，**由模型组织回答**
  （不念设备原文）。`assistant` 只有两个新参数：`device_execute` 和
  `device_tool_names`；执行在 worker 线程里，用 `run_coroutine_threadsafe` 回事件循环。
  设备工具的结果也算「工具吐回来的原文」，回复里的长数字照样过出处校验。
  **改 Wi-Fi 和改长按说话这两个工具不给模型**（`HIDDEN_DEVICE_TOOLS`）：听错一句
  就会把设备切进配网或改掉用户的操作习惯，得用户自己动手。
- **拍照是设备自己传图**：JPEG `POST /xiaozhi/vision/`（Bearer `DEVICE_TOKEN`），
  我们转 data URL 交给 `describe_image`，**响应体是回答的 JSON 字符串**——设备原样
  嵌进 MCP 应答，回纯文本会让 JSON-RPC 变形。照片不落盘、不进记忆、日志不打内容（D48）。
  **看图地址用 OTA 那次看到的对外地址**（`http://host:port`），不读 `SERVER_HOST`：
  固件的 WebSocket 客户端发的 `Host` 头**不带端口**（2026-11-30 实测 `Host: 192.168.2.40`），
  照它拼会落到 80 端口，设备报 "Failed to upload photo"、我们这侧一条请求都看不到。
  OTA 的 Host 带端口，设 `DEVICE_WS_URL` 时它最优先；结果落
  `DATA_DIR/device_public.json`，重启后设备不重新 OTA 也不会坏。设备工具执行完要
  打一条结果日志（`🛠 设备工具 … -> …`），否则失败只知道「模型说没拍成」。
- **别把 FunASR 装进设备链路**：同一个模型 PyTorch 版常驻 3.2GB，ONNX 版 413MB
  （2026-11-29 实测）。设备识别走 sherpa-onnx，`STT_ENABLED` 那条（FunASR，网页按住
  说话）是另一条链路，别混。
- 切换和回退都靠 OTA 应答里的地址：`.env` 的 `DEVICE_WS_URL` 指回小智 8400（并 `docker start` 那三个容器）就回到原栈，不用重刷固件。

### 多终端（D100，2026-12-01）

家里放第二、第三台终端时，只有三件事要记住（都别做成「每屋一套配置」）：

- **位置表**在默认空间的 `agent.db`（`devices`：`device_id` / `room` / `name` / `last_seen`，
  `domain/store.py` 迁移第 4 步）。设备连上来时 `touch_device` 记一笔，房间随
  `DeviceSession(room=...)` 带进会话；`GET/PUT /api/devices`，网页「概览 → 设备」每行
  一个房间输入框，改完在线的会话立刻生效（不用重连）。房间名是自由文本，不写死枚举。
- **提醒分流的范围只到「晚间兜底」**：`_scan_once` 只给 `fresh_items` 和 soft 任务传
  `rooms=(SOFT_FALLBACK_ROOM,)`（默认卧室）；准点硬提醒、门口事件都不筛，所有在线终端
  照念。指定房间没在线时 `_notify` 退回全部——**宁可多念一间，不能让提醒没人听**。
- **唤醒抢答**（`adapters/device_ws.py` 的 `claim_wake`）：几台终端听到同一句「小马」时，
  2 秒内只有第一台应答；后到的**不回应答**，把这一轮直接丢掉并回待机（`WAKE_MUTE_SECONDS`
  8 秒内有效，过窗口就恢复，别让它变聋）。抢答键是 `device_id` 不是 `session_id`，
  同一台重连不会压住自己。它是**进程级**状态，测试里 `conftest.py` 每个用例前重置。
- 不要给每屋配不同唤醒词（用户 2026-12-01 否掉）：C3/S3 的唤醒词是编进固件的，换房间就
  得重刷；抢答才是一次性做对的那条路。

### 设备待机屏（D85）

- 待机时设备显示时间/日期/农历/天气/今天最急的两件事，数据由固件每 5 分钟从 `GET /api/display` 拉（请求头 `X-Display-Token`）。这是**只读**接口，用单独的 `DISPLAY_TOKEN`；别把 `API_TOKEN` 编进固件，设备丢了最多泄露「今天有什么事」。
- 服务端只返回天气 + 农历 + 最急的两条 + 件数，不要把网页看板整包塞给设备（屏幕放不下，也少泄露）。农历在服务端算（`agent/lunar.py`），固件只显示字符串；算不出来就给空，别显示猜的日子。
- 固件是覆盖层：对话/提醒/配网/错误时照旧显示表情与状态；只有待机且没有错误时才盖上看板。没配 URL 时固件行为与上游一致。
- **屏幕只有一个时间**：看板显示时 `SetStatus` 不再往状态栏写（上游空闲时每秒把 `HH:MM` 写进状态栏，会和看板时间一起出现），文字存起来退出看板时补上。显隐切换后要 `lv_obj_invalidate(lv_screen_active())` 整屏重绘一次——真机上只改 HIDDEN 标志会留着上一帧的「待命」两个字。
- 看板配色沿用网页控制台的暖米（正文 `#332a24` / 次要 `#8a7a6c` / 分割线 `#ecdfd0` / 逾期 `#b4472f`），但**底色要压深**：网页那档 `#f5e7d5` 在这块 2 寸 IPS 上（75% 背光）看着就是白的，设备用 `#e7d2ab`。别照抄网页的底色值。**整机一起换**：在 `LcdDisplay::SetTheme` 里覆盖主题色，而不是只给待机那屏上色——资产刷新会再调 `SetTheme`，写在构造函数里会被盖回黑白，用户看到的就是「主题没生效」。中文只有板上那颗 20px 字，别指望多档字号。
- 天气两行：第一行天气+气温+体感（`feels`），第二行风向风级（`wind`）+ 今日高低温；缺字段就少哪段，不补 `--`。缺省值见 `/api/display` 的 `weather`。
- 失败不编：天气 `ok=false` 不显示天气，任务读不到就不显示那一行；OTA 校时前显示 `--:--`。补丁在 `infra/device-firmware/dashboard.patch`，应用顺序在 `keepalive.patch` 之后。

### Web 控制台

- 页面保持单文件原生 JS，无构建步骤。
- **默认页是看板**（`#view-board`，D82）：「今天 / 家里 / 最近」三张卡 + 顶栏天气。
  看板只放「要你动手的」和「现在的状态」，不放图表（概览页负责），也不做固定仪表盘——
  卡片内容跟着当天的事变。聊天是浮层（`#chat-sheet`），已不是 tab；新增入口时别再把它塞回 tab。
- **颜色一律用 CSS 变量**（`--bg` / `--surface` / `--accent` / `--accent-weak`…），
  四套主题挂在 `body[data-theme]` 上（暖米 / 陶土 / 鼠尾草 / 暖深）。写死颜色会在切主题时露馅。
  主题与背景只存本机 `localStorage`（`hx_theme` / `hx_bg` / `hx_auto_night`），不上服务端、不进备份。
- 看板数据走 `GET /api/board`（30 秒缓存）；**动作之后必须带 `refresh=1` 重取**，
  否则会看到操作前的旧数据。天气失败时整块隐藏，不显示 `--°`、不编温度。
- **「最近」卡放的是事件流水**（D101，2026-12-02 定）：这个家刚才发生了什么——
  门锁/灯这类设备事件 + 提醒念过的几句，一条按时间倒序的时间线（手机上 4 条、桌面 6 条）。
  不是「最近的记忆 + 打印」：那是「我的资料」，不是「家里的事」。
  数据来自 `agent.db` 的 `events` 表，**唯一写入口是 `server._notify`**（设备事件 `device`、
  其余 `reminder`，写失败只打一行日志、不影响投递），`EVENT_KEEP_DAYS`（默认 7 天）夜里清。
  `EVENT_KEEP_DAYS=0` 表示连写都不写。**没人收（无在线页面、无 push 订阅）时事件不记**——
  这条沿用了「不消耗去重额度」的规矩，代价是回家看不到「白天谁来过」。
- **「家里」卡行数封顶**：门锁、室内、打印机，新设备类别并进已有行，不新开行。
  门锁那行末尾按需补两句：灯全关/全离线时室内行补「灯全关着」；猫眼电量
  （别名固定 `猫眼电量`）**低于 20%** 时在门锁行补「猫眼 11%」——它是另一块电池，
  比门锁本体掉得快，正常时不占字。门状态只在事件时上报，`unknown` 时如实显示「未知」，
  不要编「已上锁」。
- 聊天记录存本机 `localStorage`（`hst_chat_history`，最多 120 条），启动时还原；报错提示和欢迎语不入库，语音播放按钮不持久化。要做多设备同步再考虑落到服务端表。
- **回复先出字、语音按需（D115）**：`/api/chat` 默认不合成语音（`want_audio=False`，
  `audio` 为空），页面点 🔊 才去 `POST /api/tts`。别把它改回「每次先合成再返回」——
  实测每轮白等 2 秒，而多数人不点播放。iOS 上要先在点击手势里用一段极短静音解锁同一个
  `Audio` 元素，再换 `src`，否则异步拿到的 mp3 会被拦（`attachPlayButton`）。
- 聊天、统计、列表、配置共用同一套 API；不要在前端重复业务逻辑。
- 列表/统计走只读 API；任务完成/取消走 tasks，删除仍走确认。
- 系统配置只允许白名单字段写进**配置覆盖文件**（`DATA_DIR/config-override.env`，见 D155），
  密钥绝不返回前端；保存后提示重启生效。
- `server.py` 的 `CONFIG_FIELDS` 与 `static/index.html` 的 `CONFIG_FIELDS` 要保持同步
  （`tests/test_server.py::test_config_fields_match_frontend` 会拦）。
- **网页改的配置不写 `.env`，写 `DATA_DIR/config-override.env`**（D155）：容器里那份
  `.env` 属于宿主机另一个 uid，单文件挂载既读不了也写不了；写回代码目录则是容器内
  临时文件、重启即丢。覆盖文件在数据卷上、跟着备份走，`config.py` 用
  `load_dotenv(..., override=True)` 让**它优先于 `.env`**。所以 `.env` 只读：密钥和
  部署级默认值放那里，网页能改的都在覆盖文件里。排查时看启动日志
  `🔈 TTS：…` 那行，别信 `docker exec printenv`（compose `environment` 优先级更高）。
- 列表接口支持 `q` / `status` / `limit` / `offset`，返回 `total`；前端每页 20 条。
- 删除接口必须带 `confirm=true`；前端还要弹二次确认，不能静默删除。
- 任务编辑走 `PATCH /api/tasks/{id}`，只允许改标题、时间、类型。
- 任务卡延期走 `POST /api/tasks/{id}/postpone`：`days` / `due_at` / `preset`
  （`tomorrow` / `in_3_days` / `next_monday`）。**日期只在服务端算**（`agent/dates.py`），
  前端不拼日期；`Tasks.postpone(due_at=...)` 保留原时刻，别改成零点。
- **「正在处理」绑定条同时管任务和物品**（2026-11-30）：点通知/提醒卡后带的是
  任务 `task_id` 或物品 `item_id`（`/api/chat`、`/api/voice` 都收），网页据此把
  下一轮钉在那条上，10 分钟过期；物品那条查 `/api/items`，清单里没了就自动解绑。
- 「设置 → 谁的声音」只做核对和删除（`/api/speakers`），登记在设备上说一句；
  别顺手加「上传音频登记」——那等于多一条能伪造身份的路。
- 新增列表接口时保持只读；需要写操作就复用现有任务/确认逻辑。
- 移动端优先，所有操作要能在手机浏览器完成。

### 前端音频

- 录音统一转成 16kHz / 单声道 / 16-bit PCM WAV 再上传。
- `srcRate` 必须在 `cleanupAudio()` 之前读取（`audioCtx` 关闭后为 null）。
- 页面是单文件原生 JS，无打包流程；不要引入前端框架/构建工具。

### 唤醒词（CLI）

- 只有 CLI 常驻模式：`python main.py wake`；Web 端仍是按住说话。
- 被动监听用 `record_audio(verbose=False)`，避免每次检测都刷屏。
- 命中唤醒词后，同句带指令就直接执行；只喊唤醒词则播报 `WAKE_ACK_TEXT` 再录一句。
- STT 只在检测到语音段后运行；唤醒词匹配是纯文本处理（`wake_word.extract_wake_command`）。

### 配置与隐私

- 所有可调参数走 `config.py` + `.env`；新增配置项要同步 `.env.example` 和 README 配置表。
- 数据库路径统一由 `DATA_DIR` 决定，新增库用 `config._db_path("<name>.db", "<NAME>_DB_PATH")`，
  不要直接拼 `"./data/..."`：单独覆盖优先，但默认必须跟着 `DATA_DIR` 走。
  `scripts/backup.py` 仍只扫仓库下的 `data/`，`DATA_DIR` 指到别处时靠 `doctor.py` 提醒。
- 不提交 `data/`、`.env`、音频文件；日志里不要输出密钥。
- 依赖按用途分层：`requirements-server.txt`（服务端，必装）/ `requirements-stt.txt`（语音）/
  `requirements-cli.txt`（CLI 音频）；`requirements.txt` 只是三者组合，`requirements-ci.txt`
  引用 server 并加 pytest。新增依赖要放对文件并固定版本，别只加进 `requirements.txt`。
- 监听非本机（`SERVER_HOST` 不是 127.0.0.1/localhost）且 `API_TOKEN` 为空时，`_check_exposure()` 会拒绝启动；不要为了“方便”去掉这道检查。
- MCP token 只能走查询参数（上游小智就是这么连的），`uvicorn.access` 上的 `_TokenRedactingFilter` 负责把 `token=` 打码；不要移除这个过滤器，也不要把完整 URL 打进自己的日志。
- `/healthz` 不鉴权、只回 `{"ok": true}`；不要往里加统计、配置或任何用户数据。

## 代码风格

- 注释 / docstring 用中文，解释“为什么”而非“做了什么”。
- 保持模块单一职责，避免为一次性需求造抽象。
- 错误处理集中在边界（API 入口、外部服务调用），内部逻辑信任调用方。
- 外部服务（LLM / TTS）失败要降级：能回文字就不要整体 500。

## 常见坑

- 缺少 `.env` 时 `LLM()` 会在启动阶段抛 `RuntimeError`；import 模块本身不受影响，pytest 收集也不会失败。
- LLM 请求莫名变慢（65 s 级）先看 `LLM_PROXY`：设了 `NO_PROXY` 环境变量的机器上，requests 会跳过 Windows 注册表里的系统代理，变成裸连远端；本机走代理可能只要几秒。现在的策略是**先直连、连不上才走 `LLM_PROXY`**（并记住 5 分钟），配了代理也不会拖慢正常直连。
- 线上模型是 `deepseek/deepseek-v4.1-flash`（D118 回退：ultrafast 单价 2.40/9.60 是它的 16 倍，只换 0.8 s，不值）。`flash-fast` 实测不比它快（4.7 s/条），也别用。想压延迟只走不花钱的路：网页不等 TTS、短句音频缓存、少一轮工具调用。换模型前后各跑一次 `scripts/eval_accuracy.py`，并先按官网单价乘真实用量算钱（`GET /api/usage` 能看 token 结构）。
- **官方直连 DeepSeek 已验证、但暂时不启用（D123）**：`https://api.deepseek.com` + `deepseek-flash` 在 45 条上 45/45、平均 1.7 s，带工具首字 0.38–0.58 s（网关是 2.07–3.42 s），价格和 commandcode 标价完全一样。用户 2026-12-04 决定套餐到期前继续用套餐，所以先不动。真要切：关思考必须发 `{"thinking": {"type": "disabled"}}`——官方不认 `reasoning_effort=off`（直接 422，`none` 能过但不等于关思考）；并配 `LLM_FALLBACK_*` 指回 commandcode，免得余额空了设备直接哑。
- `stt.py` 内部才 `import funasr`，导入模块本身不会加载模型。
- `TTS` 的私有事件循环刻意不关闭（Windows Proactor 下 close 会产生告警）。
- agent loop 通过 `self.llm.chat_with_tools(...)` 调用 LLM，测试注入一个带同名方法的假实现即可。
- `_synthesize` 已兜底：TTS 失败只丢语音，文字回复照常返回。
- 唤醒词常驻模式会持续占用麦克风，不要和其他录音模式同时运行。
- `README.md`、`.env.example`、`config.py` 三处配置说明要同步更新。

## 提交前检查

```bash
pytest tests -q
python -m py_compile *.py tests/*.py
git diff --check
```

服务器部署用 `sudo /opt/opencode-my/scripts/deploy_server.sh`（服务器自己拉 GitHub →
重建镜像 → 重建容器 → 健康检查，失败自动回滚）。别再手搓 `git bundle` + `scp`：
漏掉 `--force-recreate` 的话镜像重建了容器还是旧的，跑的是老代码。
如果用 sudo 跑过，仓库里会留下 root 拥有的文件（`.git/objects` 尤其致命，之后不带 sudo
的 `git fetch` 会报 `insufficient permission for adding an object`）——**统一用 xiaoma 自己跑**
最省事：`cd /opt/opencode-my && TMPDIR=/var/tmp/xiaoma-deploy DEPLOY_LOG=…/deploy.log
DEPLOY_LOCK=…/deploy.lock bash scripts/deploy_server.sh`（2026-12-02 把历史遗留的
root 文件 chown 回 xiaoma 之后就这么跑）。
健康检查通过后它**顺手跑一遍准确率评测**（约 4 分钟，`--no-eval` 跳过），结果和上一份
一样就不留、有变化才存 `data/eval/`；评测失败只告警，不回滚已部署的服务。
**只改 `.env` 不会被部署脚本重启**：它看的是 git 差异，而 `.env` 不在版本库里，所以会判成
「只有文档/测试变了，不重建、不重启」。改完配置要自己
`docker compose up -d --force-recreate xiaoma`，再用 `docker exec xiaoma printenv LLM_MODEL`
核对（2026-12-04 换模型时踩到过一次）。

只在被明确要求时创建 commit。
