# Oxpony（小牛马）

[![tests](https://github.com/zephyr-pony/oxpony/actions/workflows/tests.yml/badge.svg)](https://github.com/zephyr-pony/oxpony/actions/workflows/tests.yml)

当前版本 **0.1.0**，变更见 [CHANGELOG.md](CHANGELOG.md)。
发版流程：改 `VERSION`、在 `CHANGELOG.md` 加一节，然后 `git tag v0.1.0 && git push --tags`
——CI 会构建 `ghcr.io/zephyr-pony/oxpony` 镜像并建 Release（`.github/workflows/release.yml`）。

以**记忆**为核心的家庭 AI 助手：记得家里的事，也会提醒、看家、打印、上网查。通过语音记录家庭琐事（"酸奶 8 月 5 号过期"、"明天交电费"），之后随时语音提问（"酸奶还有几天过期？"），系统自动检索并回答。

## 界面

<img src="docs/images/board-desktop.jpg" alt="桌面端看板：今天、家里、最近三张卡" width="100%">

<p align="center">
  <img src="docs/images/board-mobile.jpg" width="45%" alt="看板：今天要办的事、家里状态、最近记录">&nbsp;
  <img src="docs/images/overview-mobile.jpg" width="45%" alt="概览：统计、待确认的习惯与到期提醒">
</p>
<p align="center">
  <img src="docs/images/data-mobile.jpg" width="45%" alt="数据：任务列表，可直接完成或改期">&nbsp;
  <img src="docs/images/settings-mobile.jpg" width="45%" alt="设置：主题外观与系统配置">
</p>

<p align="center"><sub>手机四屏依次为：看板 · 概览 · 数据 · 设置（iPhone 12，390×844，默认暖米主题）</sub></p>

打开网页先看见的是看板：今天要办的事（点一下就「办好了 / 挪明天」）、家里的状态（门锁、温湿度、打印机）和最近记下的事；右下角或「按住说话」叫出聊天浮层。概览里的「待确认的习惯」是夜里从聊天中整理出的偏好候选，你点头才写进画像。截图用的是示例数据，不是真实家庭记录。

## 功能特性

- 🎤 **全程语音交互**：麦克风说话 → 识别 → 理解 → 语音回答
- 🗣️ **语音唤醒**：CLI 常驻监听，说「小马」唤醒；支持「小马，明天要交电费」一次说完
- 🧠 **记忆为核心**：陈述事实自动记录，疑问句自动检索回答
- 🧩 **主动澄清**：电费/水费缺「哪个家」、物品有多个候选时，先追问再记录，避免歧义
- 🧾 **写操作可审计**：记忆/物品创建走提案服务，短时间重复内容自动去重
- 🛡️ **高风险确认**：删除记忆/物品先问「确认还是取消」，确认后才执行
- 🧱 **实体管理**：新增/改名/别名，如把「爸妈家」也叫「父母家」
- 🔍 **中文全文检索**：任意子串匹配，零依赖（SQLite FTS5 中文空格化方案）；记忆和事实都认实体别名，存「净水器」、问「饮水机」也查得到
- 🧮 **时间、算术与农历**：问「现在几点」「三天后是哪天」走 `time_now`，折扣/分摊/百分比走 `calc`，农历/节气/传统节日走 `lunar_calendar`（公历↔农历双向），都不让模型口算
- 🤖 **Agent 驱动**：LLM 通过 function calling 自主选择工具（记忆 / 物品 / 日期），不是硬编码规则
- 💬 **多轮对话**：同一客户端最近几轮上下文注入 agent，支持"那个、它、还有呢"这类追问
- 🧭 **会记住你的习惯**（D84/D99）：对话原文只在本地留 7 天，夜里从最近一周的对话里整理出「怕冷」「不吃辣」这类稳定偏好，作为候选放在网页上——你点头才写进画像，不点头就不算数；看出来的习惯最近不再出现会自己退场，说过的偏好（「叫我峰哥」）不会。设置页能看、能一键清空
- 🗓️ **物品与到期提醒**：记录物品到期日，服务端主动推送（设备 / 网页 SSE / Web Push）即将到期 / 已过期提醒并语音播报
- ✅ **通用任务提醒**：账单、日程、自定义提醒统一进 tasks，和物品到期一起推送；说「电费交了」可标记完成
- 🔁 **周期提醒**：说「每天八点吃药」「每周三下午三点开会」「每月1号交房租」，到点才提醒；完成只跳过这一次，取消才停整个系列
- 🗣️ **软提醒**（D81）：该准点的事照常响（吃药、出门、开会），牛奶过期 / 取快递这类则等你聊天时顺口提一句，由你当场定「办了 / 往后放」；到 20:30 还没机会说，才兜底播报一次。提醒那句话由模型拿事实组织，不是模板句
- 🏠 **设备主动提醒**（Home Assistant）：滤芯余量、故障码巡检，门铃/门锁事件秒级推送；门锁会说清「爸爸用指纹开了门」「妈妈刷脸开了门」「门从里面打开了」，还会报撬锁、频繁开锁失败、门未关 / 门虚掩
- 🔌 **客厅语音终端**（ESP32 + 自建语音服务）：唤醒、对话、反向提醒、拍照问答；VAD / 识别 / 声纹 / 出声都跑在小马自己的服务里（`/xiaozhi/ota` + `/xiaozhi/v1`），终端待机也不断线。要不要结束会话（「再见」「先这样」）由模型判断，不靠关键词
- 🛋️ **多终端**（D100）：几台终端放进一个家时，在「概览 → 设备」给每台填房间。晚间兜底的软提醒只念卧室那台（卧室没在线就念所有在线终端），准点硬提醒照旧全念；几台同时听到「小马」时只有先醒的那台应答，其他同步闭嘴
- 🖥️ **Web 看板**（D82）：打开网页先看见今天要办的事、家里状态和天气，点条目直接办掉；聊天收成浮层，点右下角或按住说话才出来。四套暖色主题可切（默认暖米），觉得晚上太亮可以开「19:00 后自动切暖深」
- 📟 **待机小看板**（D85）：ESP32 待机时不只一个表情图标——暖米底色上显示时间、日期、农历、天气（含体感温度和风力）和今天最急的两件事（「取快递 · 逾期 3 天」），全屏只有一个时间；整机配色跟网页控制台一致；说话、提醒、配网时自动退回原来的界面
- 🖨️ **打印**（D61）：网页/手机传文件 → 说要求 → 确认 → 远程 CUPS 出纸；Office 转 PDF，纯文本含中文自动转 PDF（D77）
- 🌐 **通用能力**（D62/D74）：读附件、跑 Python、执行命令、上网搜索和抓页面，都由模型现场组合；不为「缩到一页」「转格式」这类需求单独加工具
- 📷 **摄像头看一眼**（带摄像头的语音终端）：说「看看桌上有什么」，设备拍一张图由模型回答；图片只在内存里用一次，不落盘、不做人脸识别，详见 [ROADMAP §26](docs/ROADMAP.md)
- 📊 **数据账本**（D159）：设置页一页看清「本地存了什么」（记忆/物品/任务/事实/对话/文档各多少条）、「最近 30 天向外发了几次、发给谁」，以及哪几样从来不出门（原始录音、声纹向量、数据库、照片）
- 📦 **一键导出**（D159）：把当前空间的库（用 sqlite 快照，不是直接拷正在写的文件）和文档原件打成一个 zip，用户拿得走自己的数据
- 🔒 **出站可核对**（D161）：[docs/egress.md](docs/egress.md) 列清每一处会出网的请求（LLM / TTS / 天气 / 搜索 / 地图 / 快递…）和关闭方式，附最小 nftables 规则与自验命令；数据账本能看到实际次数和域名
- ⚙️ **配置集中管理**：所有参数在 `.env` 中，密钥不入库；网页能改的写进数据卷的 `config-override.env`（优先于 `.env`）

## 演进方向：家庭生活 Agent

当前系统正在从「记忆 + 提醒」向「家庭生活 Agent」演进：已经能理解家庭实体、主动追问消歧、
接入本地生活服务（公交/换乘/到站、限行、快递、油价、空气、药品、台风）和文档知识库（说明书/保修单），
并逐步支持小程序、App 等更多终端。

完整计划、数据模型、分阶段任务和待决策事项见 **[docs/ROADMAP.md](docs/ROADMAP.md)**。

近期重点：

1. 设备真机剩下几项：遮住镜头 / 连拍两张要有失败提示、待机屏肉眼确认、续航、WiFi 侧断网恢复
   （唤醒、多轮、打断、拍照整链、提醒绑定、声纹、容器重启/断电重连都已在真机验过）
2. 连续 24 小时不涨内存、不断连
3. 语音延迟：只剩流式 ASR 和付费流式 TTS 两条路（D98），先不动「说什么」（D43）
4. 本地第一轮路由（D137–D157）：14 工具版已稳定；新模型补好了「写回执 → 说人话」（5/5），
   默认仍关着，开关在设置页
5. 之后才是 RAG 扩充（说明书已上线，政策/社区公告往后）、多空间认人、Android App

> 当前状态：语音终端（ESP32 + 自建语音服务）已在真机跑起来，服务跑在家庭服务器（Ubuntu Server + Docker）上，
> 备份加密后每天同步一份到异地；Web 控制台与 CLI 继续维护；Android App 与多空间认人延后。
> 配置页只允许白名单字段写入数据卷的 `config-override.env`，密钥不会返回前端；保存后重启服务端生效。

### 设计取向

同一个模型，编排不同，可能是「语音版命令行」，也可能是家里人。几条写进代码的取向：

- **先「说得对」，再「说得自然」**。冲突时选对的——生硬但正确，好过顺耳但错误。
- **该模型开口的地方别替它写话**。工具给事实和边界，不给成品话术；模板只留在「说了就得对」的两处（写操作回显、校验失败兜底）。
- **时机也是智能**。什么时候说和说什么一样重要（软提醒顺口提，不到点弹）。
- **「活」不等于放任**。编造日期、说错号码、危险动作由代码拦（`guard` / `verify` / `confirm`）——这些兜底是为了让模型敢自由说话。
- **不把交互写成硬指令**。没有关键词路由、没有「只有…才能…」的规则墙；默认值都能被一句话推翻。
- **歧义靠画像，事实不靠猜**。中性、有歧义的问题按用户习惯（画像层）靠；户号、日期、谁是谁这种确定性问题一律以事实和工具结果为准。

展开见 [AGENTS.md](AGENTS.md) 的「让助手像个人」和 [ROADMAP §1](docs/ROADMAP.md)。

## 工作流程

```
输入（语音 / 文字）
   ↓  （语音识别：设备链路走 sherpa-onnx，网页录音走 FunASR）
Agent：LLM 按 function calling 自主决策调哪个工具
   ├─ memory_* / fact_* / entity_*   → 记 / 查家庭事实、结构化信息与别名
   ├─ item_* / task_*                → 物品到期、账单 / 日程 / 提醒（软 / 硬）
   ├─ time_now / calc / lunar_calendar → 时刻与日期推算、算术、农历
   ├─ file_read / run_python / run_shell / web_search / web_fetch → 通用能力
   ├─ printer_print                  → 上传的文件出纸（确认后）
   ├─ doc_*                          → 说明书 / 保修单检索（带文件名和第几页）
   ├─ bus_* / transit_route / traffic_restriction / express_track / fuel_price …
   │                                 → 公交到站、换乘、限行、快递、油价等本地生活数据
   ├─ home_* / camera_look           → 家庭设备查询控制、设备拍照（终端带摄像头时）
   ↓
回答（文字 + 语音：默认 Edge TTS，断网时本地 VITS 兜底；设备在线时直接推到客厅音响）
```

## 环境要求

- Windows（CLI / 开发）或 Linux（服务端、打印）
- Python 3.9+
- 麦克风 + 音箱（语音链路需要；只聊天可以不要）
- 网络（Edge TTS 与 LLM 需联网；LLM 可用本机服务，断网时出声走本地 VITS）
- Docker（可选，长期部署推荐：Linux 镜像，打印走 CUPS）

## 快速开始

```bash
# 1. 克隆并进入目录
git clone <你的仓库地址>
cd 家庭智能终端

# 2. 创建虚拟环境，按需要装依赖（三份可以叠加，也可以一次装全）
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # Linux/macOS

pip install -r requirements-server.txt   # 网页 / API / 提醒 / 推送（必装）
pip install -r requirements-stt.txt      # 语音识别：约 2GB，首跑再下 900MB 模型
pip install -r requirements-cli.txt      # CLI 录音与播放；Linux 先装 portaudio19-dev
# 一次装全：pip install -r requirements.txt
#
# 只想用文字聊天：只装 server，并在 .env 设 STT_ENABLED=0。

# 3. 配置 LLM 服务（OpenAI 兼容接口，如 llama.cpp / LM Studio / OneAPI 网关）
#    只有这三项是必填的，其余都有默认值
cat > .env <<'EOF'
LLM_BASE_URL=https://你的网关/v1
LLM_API_KEY=sk-...
LLM_MODEL=你的模型名
EOF
# Windows 用记事本 / VS Code 新建 .env，写同样三行即可
#
# 想调端口、语音、Web Push、智能家居，再复制完整模板：
#   copy .env.example .env      # Windows
#   cp .env.example .env        # Linux/macOS

# 4. 启动前自检：不加载模型、不发网络请求，几秒钟把配置/目录/端口问题一次说完
python scripts/doctor.py
```

接下来按需要选一种运行方式：

**Web 服务端（手机/平板访问，推荐）**
```bash
start.bat            # Windows 一键启动
# 或 python server.py
```
浏览器打开 `http://<电脑IP>:8000`（本机测试用 `http://127.0.0.1:8000`），
支持按住说话（麦克风）或文字聊天。首次启动加载 STT 模型约需几十秒。

> 局域网访问需放行防火墙：以管理员运行 PowerShell 执行
> `New-NetFirewallRule -DisplayName "HomeSmartTerminal" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow`

> **手机想用推送和「添加到主屏」就必须走 HTTPS**（两者只在安全上下文可用，`http://<局域网IP>` 不行）。
> 推荐 Tailscale Serve：`tailscale serve --bg http://127.0.0.1:8000` 之后，手机装 Tailscale 加入同一
> tailnet，用 `https://<主机名>.<tailnet>.ts.net` 打开即可，证书由 Tailscale 自动签发。
> 换机或换域名等于换源：每台设备要重新开启通知、重新「添加到主屏」。

> 若 `8000` 端口被占用或被系统保留（Windows 上可用 `netsh interface ipv4 show excludedportrange protocol=tcp` 查看），改 `.env` 的 `SERVER_PORT` 即可。

> **安全**：`SERVER_HOST` 不是 `127.0.0.1` 又没设 `API_TOKEN` 时，服务端会拒绝启动。
> 如果改用 `uvicorn server:app --host 0.0.0.0` 启动，应用看不到命令行里的地址，请自己确保已设 token。

**命令行模式（本机语音交互）**
```bash
start.bat cli        # 或 python main.py
```

**唤醒词常驻模式（说「小马」唤醒）**
```bash
start.bat wake       # 或 python main.py wake
```

> 唤醒词目前只做在 CLI（本机麦克风常驻监听）；Web 端仍为按住说话。
> 唤醒后可以直接说指令，也可以只喊「小马」等回应后再说。说「退出」或按 Ctrl+C 结束。

> 首次运行会自动下载 FunASR 语音识别模型（约 900MB），需要一些时间。
> 只想用文字聊天/调网页：在 `.env` 设 `STT_ENABLED=0`，跳过模型下载，`/api/voice` 返回 503。

**Docker（可选，适合长期跑在 NAS / 小主机上）**

```bash
cp docker-compose.example.yml docker-compose.yml
cp .env.example .env          # 至少填 LLM 三项；容器里必须设 API_TOKEN
docker compose up -d --build
```

- 镜像默认**不带语音识别**（compose 里把 `STT_ENABLED` 固定为 `0`）：网页文字、API、
  到期提醒都能用，只有 `/api/voice` 返回 503。需要语音识别：`docker compose build --build-arg INSTALL_STT=1`
  （先装 CPU 版 torch，镜像会大 2GB 以上），再把 compose 里的 `STT_ENABLED` 改成 `"1"`；
  只改 `.env` 不改这里不会生效，`doctor.py` 也会在缺依赖时报错。
- 容器里 `SERVER_HOST` 固定 `0.0.0.0`，**必须设 `API_TOKEN`**，否则 `_check_exposure()`
  会直接拒绝启动——这是刻意的，别为了省事关掉。
- 打印：镜像默认装 CUPS 客户端和 LibreOffice（`INSTALL_PRINT=1`，镜像会大几百 MB）。
  不需要打印就 `--build-arg INSTALL_PRINT=0`；打印队列在 `.env` 里配：
  `PRINTER_SERVER=192.168.1.15:631`、`PRINTER_NAME=HP1020`。容器只向远程 CUPS
  发 IPP 任务，不用自己跑 cupsd；宿主机/容器能访问到那台 CUPS 即可。
- 数据放在命名卷 `xiaoma-data`（容器内 `/data`，对应 `DATA_DIR`）。备份要用
  `python scripts/backup_docker.py`（自动找卷、容器里走 sqlite 热备、打包校验），
  别直接拷卷文件；换机器/搬家也用它导出的 zip。细节见 `docs/backup.md`。
- **两个 uid（D86）**：服务端以 `xiaoma`（10001）跑，`run_shell` / `run_python`
  交给 `work`（10002）跑，库文件 640，模型写的代码读不到也改不到正式库。入口脚本
  以 root 摆权限再降权，所以**容器以 root 启动**、最后只剩两个非 root 进程；升级时
  要 `docker compose up -d --build`（旧镜像没有这个入口脚本），老卷里的库权限会被
  自动收到 640。`doctor.py` 的「执行通道」能确认它真的生效。
- 容器日志默认 JSON 文件会一直长；`docker-compose.example.yml` 里已配
  `logging`（10MB × 3 份轮转）。自己改过 compose 的别忘了抄这一段，否则跑几个月能把盘吃满。
- 语音模型缓存在 `xiaoma-cache` 卷（`/home/xiaoma/.cache`），重建容器不用重下 900MB 模型。
- 长期部署（Ubuntu Server + 开机自启 + 定时加密备份）见 [`infra/ubuntu/README.md`](infra/ubuntu/README.md)；
  新机器没有显示器键盘也能装：`infra/installer/` 把官方 ISO 做成带 autoinstall 的安装盘，
  HPE 机器一条命令挂到 iLO 上（见 [`infra/installer/README.md`](infra/installer/README.md)）。
- 拉不到 `docker.io` 时（国内网络常见）先给 Docker 配镜像加速器或改用可访问的镜像源拉
  `python:3.12-slim` 并打回同名标签，Dockerfile 本身不用改。系统包/ pip 也连不上时，
  构建加镜像源参数：`APT_MIRROR=mirrors.aliyun.com`、`PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`
  （写进 compose 的 `build.args` 或 `--build-arg`）。
- **Windows + Docker Desktop（WSL2）**：端口发布到局域网要在 **Hyper-V 防火墙**放行，
  普通 Windows 防火墙规则不管用。`networkingMode=mirrored` 时尤其如此：
  ```powershell
  # 管理员 PowerShell
  New-NetFirewallHyperVRule -DisplayName "Xiaoma-8208" -Direction Inbound -Action Allow -Protocol TCP -LocalPorts 8208
  ```
  加完从**手机或另一台电脑**访问 `http://<这台机器 IP>:8208` 验证；
  宿主机自己访问自己的局域网 IP 可能超时（WSL 镜像模式的 hairpin），这不算失败。
  如果 Hyper-V 规则加了还是连不上（本机实测：WSL 监听只在 VM 里，Windows 侧没有监听），
  再补一条 Windows 端口转发（设备语音入口，固件 OTA 指向这里，见 `docs/device-voice.md`）：
  ```powershell
  # 管理员 PowerShell；listenaddress 换成这台机器的局域网 IP
  netsh interface portproxy add v4tov4 listenaddress=192.168.2.40 listenport=8208 connectaddress=127.0.0.1 connectport=8208
  netsh interface portproxy show all   # 确认已生效
  ```
  手机装 PWA / 开 Web Push 要用 HTTPS，推荐 `tailscale serve --bg http://127.0.0.1:8208`，
  用返回的 `https://<机器名>.<tailnet>.ts.net` 打开（手机 Tailscale 要在线）；
  局域网 IP 那条（HTTP）只适合临时看，装不了 PWA、收不到推送。

## 服务端 API

| 接口 | 方法 | 说明 |
|---|---|---|
| `/healthz` | GET | 探活，**不需要鉴权**，只回 `{"ok": true}`（容器/反代用） |
| `/api/status` | GET | 状态、记忆/物品/任务数量和当前到期提醒（`due_items` / `due_tasks`）；`device_sessions` / `device_online` 看设备在不在线，`runtime` 里有运行时长、数据大小、磁盘剩余 |
| `/api/board` | GET | 看板一次拿全：今天到期/逾期、已办、家里设备、打印机、最近事件、物品表（食材 + 日用品）、天气；30 秒缓存，`refresh=1` 跳过 |
| `/api/display` | GET | ESP32 待机屏的只读数据：天气（含体感/风力）+ 农历 + 今天最急的两件事 + 还有几件；请求头 `X-Display-Token`，需在 `.env` 设 `DISPLAY_TOKEN` |
| `/api/weather` | GET | 结构化天气（现在 + 三天），10 分钟缓存；还没设城市或上游失败回 `ok=false`，网页据此隐藏天气块 |
| `/api/spaces` | GET | 已存在的空间（`X-Space-Id` 请求头选空间，不带 = 默认空间） |
| `/api/stats` | GET | 概览统计：数量、任务状态、到期物品/任务、设备在线情况 |
| `/api/thinking` | GET | 「这轮有没有开思考」的观察记录（最近 20 轮 + 统计），`limit` 可调 |
| `/api/usage` | GET | LLM 用量与花费：按天 + 按模型（`days` 默认 7）；单价没填就只给 token |
| `/api/dialogue` | GET / DELETE | 对话记录：存了几句、保留几天、最近几句；`DELETE` 清空原文（画像和记忆是提炼后的结论，不清） |
| `/api/profile/suggestions` | GET | 等用户点头的画像候选：结论 + 原话证据（夜里提炼出来的） |
| `/api/profile/suggestions/{id}` | POST | 采纳 / 忽略一条候选：`{action: "accept" \| "dismiss"}`；采纳就是 D59 要的那声点头 |
| `/api/devices` | GET | 终端位置表（D100）：每台设备的房间、最近连接时间、在不在线 |
| `/api/devices/{device_id}` | PUT | 给一台终端设房间 / 名字：`{room, name}`；在线的会话立刻生效，不用重连 |
| `/api/prints` | GET | 打印历史：名字、时间、份数、结果、CUPS 任务号；`q` / `status` / `limit` / `offset` |
| `/api/printer` | GET | 打印机状态：在线 / 队列 / 积压 / 原因（30 秒缓存，断电不会挂住页面） |
| `/api/memories` | GET | 记忆列表，支持 `q` / `limit` / `offset` |
| `/api/items` | GET | 物品列表（食材 + 日用品），支持 `q` / `status` / `limit` / `offset`；规格 / 品类 / 存放 / 期限 / 处理动作一起返回 |
| `/api/items/receipt` | POST | 上传小票照片（`file`，图片）→ 认出品项、规格和期限，**只回预览不写库**；图片压到 1600px 再送模型，不落盘 |
| `/api/items/estimate` | GET | 按名字/规格估期限（预览里改完名字就能看到「多久该处理」）：`name` / `spec` |
| `/api/items/commit` | POST | 预览里改完点「记上」才落库：`{items: [...]}`，期限和「处理动作」在服务端重算；同名物品更新而不是新增 |
| `/api/docs` | GET / POST | 文档知识库：列表；上传一份说明书（`file` + 可选 `model`），服务端解析、核对型号、切块索引；型号对不上返回 400 |
| `/api/docs/{id}` | DELETE | 删掉一份文档和它的切块，必须 `confirm=true` |
| `/api/tasks` | GET | 任务列表，支持 `q` / `status` / `limit` / `offset` |
| `/api/facts` | GET | 结构化事实列表 / 搜索，支持 `q` / `limit` / `offset` |
| `/api/entities` | GET | 实体与别名列表，支持 `q` / `type` / `limit` / `offset` |
| `/api/tasks/{id}/complete` | POST | 完成任务 |
| `/api/tasks/{id}/cancel` | POST | 取消任务 |
| `/api/tasks/{id}/postpone` | POST | 延期：`days` / `due_at` / `preset`（`tomorrow` / `in_3_days` / `next_monday`） |
| `/api/tasks/{id}` | PATCH | 编辑任务标题 / 时间 / 类型 |
| `/api/{memories\|items\|facts\|tasks}/{id}?confirm=true` | DELETE | 删除记录，必须显式确认 |
| `/api/config` | GET / PATCH | 读取脱敏配置 / 更新白名单字段 |
| `/api/push/key` | GET | 推送公钥与启用状态（私钥永不下发） |
| `/api/push/subscribe` | POST | 保存设备推送订阅 `{endpoint, keys}` |
| `/api/push/unsubscribe` | POST | 删除设备推送订阅 |
| `/api/push/test` | POST | 给已订阅设备发一条测试通知 |
| `/api/chat` | POST | 文字交互 `{text, client_id}` → 回复 + mp3 音频 base64；可带 `file_id`（打之前传的文件）、`task_id`（点开的那条提醒） |
| `/api/print/files` | POST | 上传待打印文件（multipart: file + client_id），返回 `file_id`；落 `DATA_DIR/print`，由 Linux CUPS 出纸 |
| `/api/voice` | POST | WAV 语音交互（multipart: file + client_id） |
| `/api/asr` | POST | 设备网关：WAV → 文本（只识别，不进 Agent） |
| `/api/tts` | POST | 设备网关：`{text}` → mp3 字节 |
| `/api/ask` | POST | 设备网关：`{text, client_id, want_audio}` → Agent 回复（ask_xiaoma 的后端） |
| `/v1/chat/completions` | POST | OpenAI 兼容入口（给小智服务端 / 其它客户端用）：带工具时回 `tool_calls`（拍照），带图时走视觉问答 |
| `/api/events` | GET | SSE 事件流，主动推送提醒；`?role=device` 只剩回退栈（小智提醒桥）会用，设备语音已走自建的 `/xiaozhi/v1` |

配置 `API_TOKEN` 后，除 `/healthz` 外所有接口都需要请求头 `Authorization: Bearer <API_TOKEN>`。当前服务端限制文本 2000 字符、音频 10MB/30 秒；Web 页面会保存并自动发送 Token。

> `/api/events` 返回 `text/event-stream`；因浏览器 `EventSource` 无法携带请求头，Web 客户端改用 `fetch` 流式读取以便统一鉴权。

### 兼容接口（小智服务端 / ESP32）

> 客厅设备现在走自建语音链路（`/xiaozhi/ota` + `/xiaozhi/v1`，见
> [`docs/device-voice.md`](docs/device-voice.md)）。下面这组是给**回退栈**和外部客户端留的：
> 小智服务端（若 `docker start` 回来）和任何 OpenAI 兼容客户端都能用。

给语音终端用的三个内部接口，都要 `Authorization: Bearer <API_TOKEN>`：

```bash
# 1. 识别（WAV → 文本）
curl -X POST http://127.0.0.1:8200/api/asr \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@utterance.wav;type=audio/wav"

# 2. 合成（文本 → mp3 字节）
curl -X POST http://127.0.0.1:8200/api/tts \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"好的，已记下"}' --output reply.mp3

# 3. 把整句交给 Agent（ask_xiaoma 的后端）
curl -X POST http://127.0.0.1:8200/api/ask \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"明天提醒我交电费","client_id":"xiaozhi-001"}'
```

- `/api/ask` 的 `client_id` 决定多轮上下文与待澄清动作归属，设备应传稳定的设备 ID
- `want_audio: true` 会让 `/api/ask` 额外返回 base64 mp3
- `/api/asr` 只识别，不触发 Agent；`/api/tts` 失败会自动重试一次

#### MCP 接入点（外部客户端出站连接）

小智服务端（或别的 MCP 客户端）作为 **MCP 客户端**，出站连到小马，把小马注册成一个工具 `ask_xiaoma`：

```
ws://<小马 IP>:8200/mcp_endpoint/mcp/?token=<MCP_TOKEN>
```

> 客厅设备 2026-11-30 起不再经过这里（设备语音直接走 `/xiaozhi/v1`），这个接入点留给外部客户端；
> `MCP_TOKEN` 为空时它整体关闭。

- `MCP_TOKEN` 留空则接入点关闭；非空时用查询参数鉴权
- 传输是裸 JSON-RPC 2.0（`initialize` / `tools/list` / `tools/call`），不用官方 MCP SDK
- 客户端若在 `tools/call` 的 `params._meta` 里带 `speakerId` / `speakerName`（小智的声纹识别结果），
  小马只拿它**分会话上下文**，不作安全凭据
- 自带探针（按小智报文形状发一遍）：

```bash
python scripts/mcp_probe.py --token <MCP_TOKEN> \
    --text "你好" --speaker-id spk-dad --speaker-name 爸爸
```

细节、报文形状与实测记录见 [`docs/xiaozhi-mcp.md`](docs/xiaozhi-mcp.md)。

#### 摄像头（拍照问答）

设备带摄像头时（如立创·实战派 S3），拍照链路按设备连的是哪套服务端分两种：

- **自建语音链路（现在跑着的）**：模型调用设备工具 `self.camera.take_photo`
  （透传时点换下划线，`self_camera_take_photo`），小马在同一个 WS 上发 `tools/call`；
  设备拍完把 JPEG `POST /xiaozhi/vision/`（`Bearer DEVICE_TOKEN`），小马转 data URL 交给
  视觉模型，**响应体是回答的 JSON 字符串**（设备原样当工具结果用）。
- **`/v1` 兼容入口（回退栈 / 外部客户端）**：`/v1/chat/completions` 回一个
  `tool_calls`（`finish_reason=tool_calls`），参数是 `{"question": "桌上有什么"}`；
  设备拍完把图发到客户端的视觉端点，再由它带着 `image_url` 调 `/v1`。

要点：

- 只有请求里的 `tools` 含拍照工具时，模型才看得见 `camera_look`
  （网页 / CLI 没有摄像头，不会说「我看到了」）
- 工具名的点要归一化；回 `tool_calls` 时用客户端给的那个名字，否则它查不到工具
- 图片不进记忆、不落盘、日志不打印 base64；画面里有人也不做身份推断
- 没有硬件也能验整条链：`python scripts/fake_camera_device.py --image 一张测试图.jpg`
  （协议形状对着小智固件做的假设备，报工具、收调用、把图 POST 到视觉端点，打印服务端念出来的话；
  它先试 LAN 地址再退 `127.0.0.1`，不能替代「另一台设备能不能连」的验证）

## 到期提醒

- 服务端后台任务按 `REMINDER_INTERVAL_SECONDS`（默认 60s）扫描物品和任务，未来 `REMINDER_DAYS`（默认 3）天内到期或已过期的会**主动推送**。同一条提醒**三端同时投递**（D91）：客厅设备自己念，网页同时收到（看板浮一条、聊天里留一条，设备在念时不重复播放语音），手机也照推——设备常连只说明连接在，不代表你人在家。设备不在线时网页接过语音，推送只在订阅了通知的手机上发。
- **软提醒**（D81）：`mode=soft` 的任务（牛奶过期、取快递这类当天提一句就行的事，软硬由模型判断）和物品到期，白天不在固定时间播报，只在聊天里顺口带一句，由你当场定「办了 / 往后放」；到 `SOFT_REMINDER_LAST_CALL`（默认 20:30）还没机会说，才按准点提醒发一次。吃药、出门、开会这类错过就没用的仍走准点提醒（`mode=timely`，默认）。
- 同一物品在 `REMINDER_COOLDOWN_HOURS`（默认 24h）内不重复提醒；设为 `0` 表示只提醒一次。
- 提醒状态落库（`reminded_at`），重启服务也不会重复打扰。
- 点开任务提醒（网页卡片或系统通知）后，输入框上方会出现「正在处理：…」：接下来一句
  「完成了」「延到周五」直接落到那条任务，不用再说一遍是哪条；10 分钟内有效，可手动取消。
- 任务卡上可以直接「完成 / 延期 / 取消」；「延期」展开明天、三天后、下周一，或选「我自己说」
  再用一句话指定日期。延期保留原来的时刻（下午三点的提醒还是下午三点）。
- 看板的「今天」卡列出到期和逾期的事，提醒到达时顶部浮一条，不切页面也能办掉或挪到明天。

### 手机系统通知（Web Push）

页面关掉也能收到提醒，需要一次性配置：

1. 用 `python scripts/gen_vapid.py` 生成密钥，把输出的四行贴到 `.env`。
2. 重启服务端，日志出现 `📬 Web Push 已启用`。
3. 手机上从主屏图标打开小马 → 设置 → 「开启通知」→ 允许通知。
4. 点「发测试通知」确认能收到。

iPhone 的限制：必须在 iOS 16.4+，且只能从「添加到主屏幕」的图标打开时才能授权；Safari 标签页里不支持。通知送达依赖 Apple 推送服务，网络差时会延迟。系统静默轮换订阅会自动重新上报；但删除图标或清除网站数据会让订阅失效，需要重新开启一次。

点通知会打开小马，并把这条提醒的原文显示在聊天里（带蓝色边框标记），不是只回到空白主页。


## 配置说明（.env）

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `LLM_BASE_URL` | （必填） | LLM 服务地址，如 `http://127.0.0.1:8081/v1` |
| `LLM_API_KEY` | （必填） | API 密钥 |
| `LLM_MODEL` | （必填） | 模型名 |
| `LLM_MODEL_DECISION` | 空 | 第一轮（挑工具）单独用更快的模型；留空 = 两轮都用 `LLM_MODEL` |
| `LLM_REASONING_EFFORT` | `off` | 默认思考档位，值原样传给网关：commandcode 用 `off` 关，aisp 用 `none` 关；留空表示不传该参数 |
| `LLM_THINKING_EFFORT` | `medium` | 模型自己调 `set_thinking(true)` 后本轮用的档位（默认关，够用才开） |
| `THINKING_LOG_ENABLED` | `1` | 记录「这轮有没有开思考」到 `data/thinking.jsonl`，`GET /api/thinking` 可看 |
| `USAGE_LOG_ENABLED` | `1` | 记录每次 LLM 调用的用量（模型、输入/输出 token、耗时）到 `data/usage.jsonl`，`GET /api/usage` 可看 |
| `LLM_PRICE_INPUT` | `0` | 输入单价（元 / 百万 token），用来把用量折算成钱；`0` 只显示 token |
| `LLM_PRICE_OUTPUT` | `0` | 输出单价（元 / 百万 token），同上 |
| `LLM_PROXY` | 空 | 访问网关的备用代理（如 `http://127.0.0.1:10808`）。**先直连，连不上才走它**；直连失败后 5 分钟内优先代理，之后自动再试直连 |
| `WEB_PROXY` | 空 | 搜索/抓页面用哪个代理；留空直连（不借用 `LLM_PROXY`） |
| `GOOGLE_SEARCH_KEY` | 空 | 可选：Google Custom Search JSON API 的 key；和 `GOOGLE_SEARCH_CX` 都填了才在必应之后兜底 |
| `GOOGLE_SEARCH_CX` | 空 | 可选：Google 可编程搜索的搜索引擎 ID（cx） |
| `VISION_CONTEXT_SECONDS` | `180` | 拍照后「刚才看到什么」在会话里保留多久；只在内存，不进记忆库 |
| `LLM_CHAT_TEMPLATE_KWARGS` | 空 | 本地 llama.cpp/vLLM 关思考用，JSON，如 `{"enable_thinking": false}` |
| `TTS_VOICE` | `zh-CN-XiaoxiaoNeural` | 语音角色（女声）；男声用 `zh-CN-YunxiNeural` |
| `TTS_BACKEND` | `edge` | 语音来源：`edge`（微软云，音色好，本地兜底）/ `local`（本地主用）/ `offline`（**只本地、不联网**，起不来就启动失败） |
| `TTS_EDGE_CONNECT_TIMEOUT` | `4` | edge 连不上微软时多久放弃（秒）；只影响「域名能解析但连不上」的半断网，真断网 DNS 立刻失败 |
| `TTS_LOCAL_MODEL_DIR` | `<DATA_DIR>/models/tts/vits-zh-hf-fanchen-C` | 本地 VITS 模型目录，用 `scripts/fetch_tts_model.py` 下 |
| `TTS_LOCAL_SPEAKER` | `50` | 本地模型音色编号；fanchen-C 里 `#69` 是男声 |
| `TTS_LOCAL_THREADS` | `2` | 本地合成线程数 |
| `TTS_LOCAL_SPEED` | `1.0` | 本地语速 |
| `STT_ENABLED` | `1` | 设 `0` 不加载 FunASR（首跑省 900MB），仅保留文字入口，`/api/voice` 返回 503 |
| `STT_MODEL` | `iic/SenseVoiceSmall` | 语音识别模型 |
| `STT_LANGUAGE` | `zh` | 识别语言 |
| `DATA_DIR` | `./data` | 所有数据库的默认目录；单独设下面 `*_DB_PATH` 的仍以它为优先 |
| `SHELL_WORKER_SOCKET` | `/run/xiaoma/shell.sock` | 执行通道套接字（D86）；容器里由入口脚本拉起，本地开发不存在时退回本机运行 |
| `MEMORY_DB_PATH` | `<DATA_DIR>/memory.db` | 记忆库位置（一般不用改） |
| `ITEMS_DB_PATH` | `<DATA_DIR>/items.db` | 物品库位置 |
| `AGENT_DB_PATH` | `<DATA_DIR>/agent.db` | 实体 / 待澄清动作 / 提案库位置 |
| `TASKS_DB_PATH` | `<DATA_DIR>/tasks.db` | 任务 / 提醒库位置 |
| `FACTS_DB_PATH` | `<DATA_DIR>/facts.db` | 结构化事实库位置 |
| `PENDING_ACTION_TTL_SECONDS` | `1800` | 待澄清动作过期时间（秒） |
| `PROPOSAL_DEDUPE_SECONDS` | `300` | 相同写提案的去重窗口（秒） |
| `CONFIRM_WRITE_ACTIONS` | `0` | 弱模型模式：`0` 关闭 / `1` 所有写操作先确认 / `tasks` 只确认任务。开启后同时拦下「没调工具却说已记好」 |
| `LOCAL_ROUTER_ENABLED` | `0` | 本地第一轮路由（D137）：先问微调过的 2B「该调哪个工具」，命中就跳过云端决策轮。默认关 |
| `LOCAL_ROUTER_URL` | `http://127.0.0.1:18084/v1/chat/completions` | 本地路由的 OpenAI 兼容端点（llama.cpp） |
| `LOCAL_ROUTER_TIMEOUT` | `1.5` | 等本地路由的超时（秒）。冷启动约 1.4 秒，服务器上建议 2.5；设太小会必然超时并触发 60 秒冷却 |
| `LOCAL_ROUTER_TOOLS` | 14 个核心工具 | 必须和模型训练时的工具集合一致；新增 / 改名要重训（D132–D135、D153） |
| `TOOL_SCHEMA_SLIM` | `0` | 把工具描述压到第一句，省约 40% prompt，但实测掉准确率（D150），默认关 |
| `SAMPLE_RATE` | `16000` | 录音采样率 |
| `CHUNK_SIZE` | `1024` | 音频块大小 |
| `MAX_RECORD_SECONDS` | `15` | CLI 最长录音时长（秒） |
| `SILENCE_THRESHOLD` | `0.015` | 静音能量阈值 |
| `SILENCE_DURATION` | `1.2` | 停顿多久视为说完（秒） |
| `WAKE_WORD` | `小马` | CLI 常驻监听的唤醒词 |
| `WAKE_WORD_MAX_SECONDS` | `8` | 唤醒句最长录音时长（秒） |
| `WAKE_ACK_TEXT` | `我在` | 只喊唤醒词时的应答，留空则不播报 |
| `SERVER_HOST` | `127.0.0.1` | 服务监听地址；局域网使用可改为 `0.0.0.0` |
| `SERVER_PORT` | `8000` | 服务端口 |
| `API_TOKEN` | 空 | API Bearer Token；局域网使用建议必填 |
| `MCP_TOKEN` | 空 | 小智 MCP 接入点令牌（`?token=`）；留空则接入点关闭 |
| `DISPLAY_TOKEN` | 空 | ESP32 待机屏只读令牌（请求头 `X-Display-Token`）；和 `API_TOKEN` 分开，留空则接口关闭 |
| `DEVICE_TOKEN` | 空 | 设备语音令牌（WebSocket 连接与看图上传都用它），设备从 OTA 应答里拿；留空则 `/xiaozhi/ota/`、`/xiaozhi/v1/`、`/xiaozhi/vision/` 关闭（D96） |
| `DEVICE_STUB_TEXT` | 空 | 原型用：固定「识别结果」验协议；空 = 只握手不回话 |
| `DEVICE_WS_URL` | 空 | 设备该连回来的 ws 地址；留空按 `Host` 头拼 |
| `DEVICE_ASR_MODEL_DIR` | `$DATA_DIR/models/sense_voice` | 设备语音的 SenseVoice int8 模型目录；用 `scripts/fetch_asr_model.py` 下 |
| `DEVICE_ASR_THREADS` | `2` | 设备语音识别线程数 |
| `DEVICE_VAD_MODEL` | `$DATA_DIR/models/silero_vad.onnx` | 「说完了」判断的 silero VAD 模型；同 `fetch_asr_model.py` 一起下 |
| `DEVICE_VAD_SILENCE_MS` | `600` | 说过话之后连续静音多久算说完（realtime 模式靠它收尾） |
| `DEVICE_SPEAKER_MODEL` | `$DATA_DIR/models/speaker.onnx` | 声纹模型（CAM++，28MB）；同 `fetch_asr_model.py` 一起下。只用来称呼，不作凭据 |
| `DEVICE_SPEAKER_THRESHOLD` | `0.65` | 声纹余弦相似度阈值；认不出比叫错人好，别为了「都能认出来」调低 |
| `DEVICE_UNKNOWN_SPEAKER` | `ignore` | 没认出声纹的一轮怎么处理：`answer` 照常答 / `ignore` 静默回待机 / `brief` 回一句就停。没人登记或音频不足 `DEVICE_SPEAKER_MIN_SECONDS` 时自动照常回答 |
| `DEVICE_SPEAKER_MIN_SECONDS` | `0.5` | 声纹判定至少要这么长的音频。实测 0.5 秒即可分开家人和陌生人（D158）；调高会漏掉电视短句，调低会误拦家里人的短句 |
| `DEVICE_STREAM_REPLY` | `1` | 流式播报：只对「确定没有写入」的最终回答边生成边合成；设 0 退回整段播报 |
| `DEVICE_WAKE_WORDS` | `小马,小马小马,你好小马,小牛马` | 唤醒词文本（唤醒后设备先发这个词，别当成用户请求）；和固件配置对应 |
| `DEVICE_WAKE_ACK` | `在呢，你说。` | 被叫醒时回一句；留空则安静待命 |
| `DEVICE_WAKE_ACK_DELAY` | `0.7` | 唤醒应答延后多少秒（D158）：唤醒词在设备本地认，那一刻服务端没有音频，立刻应答等于谁来都应。期间有人开口就不出声，等声纹判完再决定；设 0 退回旧行为 |
| `MAX_TEXT_CHARS` | `2000` | 单次文本上限 |
| `MAX_CLIENT_ID_CHARS` | `128` | 会话 ID 上限 |
| `MAX_UPLOAD_BYTES` | `10485760` | WAV 上传上限 |
| `MAX_AUDIO_SECONDS` | `30` | WAV 音频时长上限 |
| `SESSION_TTL_SECONDS` | `86400` | 会话空闲过期时间（秒） |
| `MAX_SESSIONS` | `1000` | 最大内存会话数 |
| `SESSION_CONTEXT_TURNS` | `5` | 注入 agent 的历史轮数（0 = 关闭多轮上下文） |
| `SESSION_CONTEXT_MAX_CHARS` | `300` | 单条历史注入的最大字符数 |
| `DIALOGUE_ENABLED` | `1` | 保存最近几天的对话原文（跨天接着聊 + 夜间提炼习惯的原料）；`0` 不建库、不记录 |
| `DIALOGUE_KEEP_DAYS` | `7` | 对话原文保留几天，过期自动删；`0` 表示不留 |
| `DIALOGUE_DB_PATH` | `<DATA_DIR>/dialogue.db` | 对话记录库位置 |
| `PROFILE_MINING_ENABLED` | `1` | 夜里从昨天的对话提炼「习惯候选」，只写待确认、等用户在网页点头 |
| `EVENT_KEEP_DAYS` | `7` | 事件流水（看板「最近」：设备事件 + 提醒念过的几句）保留几天，夜里清；`0` 表示不留 |
| `REMINDER_DAYS` | `3` | 未来几天内算"即将到期" |
| `REMINDER_INTERVAL_SECONDS` | `60` | 后台到期扫描间隔（秒） |
| `REMINDER_COOLDOWN_HOURS` | `24` | 同一物品再次提醒的冷却（小时，0 = 只提醒一次） |
| `SOFT_REMINDER_LAST_CALL` | `20:30` | 软提醒兜底时刻（HH:MM）：到点还没在聊天里提过就准点提醒一次 |
| `SOFT_FALLBACK_ROOM` | `卧室` | 多终端时晚间兜底只念哪间屋（留空 = 所有在线终端都念；该房间没在线就退回全部） |
| `PUSH_ENABLED` | `0` | 是否启用 Web Push 系统通知（页面关闭时也能收到） |
| `PUSH_DB_PATH` | `<DATA_DIR>/push.db` | 推送订阅库位置 |
| `VAPID_PUBLIC_KEY` | 空 | 推送公钥（`scripts/gen_vapid.py` 生成） |
| `VAPID_PRIVATE_KEY` | 空 | 推送私钥，base64(PEM) 单行；绝不返回前端 |
| `VAPID_SUBJECT` | `mailto:noreply@example.com` | VAPID 联系地址 |
| `PUSH_TTL_SECONDS` | `43200` | 推送在推送服务里的存活时间（秒） |
| `PUSH_MAX_FAILURES` | `5` | 连续推送失败几次后停用该订阅 |
| `HOME_BASE_URL` | `http://127.0.0.1:8123` | Home Assistant 地址（小米设备的网关） |
| `HOME_TOKEN` | 空 | HA 长期访问令牌；留空则不注册设备工具 |
| `HOME_TIMEOUT_SECONDS` | `5` | 调 HA 的超时（秒） |
| `HOME_DEVICES` | 空 | 小马认识的设备，`entity_id=别名` 逗号分隔 |
| `HOME_CONTROL_ALLOW` | 空 | 允许语音控制的设备（entity_id 或 `light.` 前缀）；空 = 全部只读 |
| `HOME_FILTER_ALERT_PERCENT` | `10` | 滤芯余量低于此百分比就主动提醒 |
| `HOME_ALERT_COOLDOWN_HOURS` | `24` | 同一设备多久内不重复提醒 |
| `HOME_WATCH_EVENTS` | 空 | 盯哪些 `event` 实体（摄像头移动侦测、门铃、门锁锁事件/异常等），空 = 不盯 |
| `HOME_EVENT_COOLDOWN_SECONDS` | `600` | 同一路事件多久内不重复提醒 |
| `HOME_LOCK_USERS` | 空 | 门锁凭据ID→名字，如 `501=爸爸,2001=爸爸,2004=妈妈`；人脸/指纹各一个号 |
| `HOME_LOCK_COOLDOWN_SECONDS` | `0` | 门锁事件冷却（秒）；0 = 每条都报，10 分钟内进两个人不会漏 |
| `HOME_SCAN_SECONDS` | `15` | 设备巡检间隔（秒）；物品/任务仍是 60 秒 |
| `WEATHER_CITY` | 空 | 兜底的默认城市；平时说一句「我家在杭州」就存进 facts（`家 / 所在城市`），天气和看板共用，优先级高于这里 |
| `WEATHER_LAT` / `WEATHER_LON` | 空 | 可选，填了跳过城市名匹配，避免撞同名小地方 |
| `WEATHER_API_HOST` | 空 | 可选，和风专属 API Host；与 Key 都填才启用和风 |
| `WEATHER_API_KEY` | 空 | 可选，和风 API KEY（不是 JWT） |
| `AMAP_KEY` | 空 | 高德 Web 服务 Key（个人认证即可）；留空则不注册公交/换乘工具。注意高德没有实时到站 |
| `AMAP_CITY` | 空 | 兜底城市；平时优先用 facts 里的「家 / 所在城市」，没设时用 `WEATHER_CITY` |
| `APIZERO_KEY` | 空 | 极数本源 Key（公交/快递/油价/药品/台风/空气/条码，多数 20 次/日，药品 5 次/日）；留空则不注册这些工具。每个接口要单独开通；第三方聚合 |
| `HOT_CONTEXT_ENABLED` | `1` | 会话开始时把画像/常用事实/最近记忆注入 system prompt（冻结快照） |
| `HOT_CONTEXT_MAX_CHARS` | `900` | 热点上下文总字符预算，超了按 画像 > 常用事实 > 最近记忆 截断 |
| `HOT_CONTEXT_FACTS` | `6` | 常用事实最多注入几条 |
| `HOT_CONTEXT_MEMORIES` | `5` | 最近记忆最多注入几条 |
| `MEMORY_DISTILL_ENABLED` | `1` | 记忆蒸馏：合并同主题记忆，只重算摘要、不删原文 |
| `MEMORY_DISTILL_HOUR` | `3` | 每天几点跑蒸馏（本机时间） |
| `MEMORY_DISTILL_THRESHOLD` | `500` | 记忆达到多少条时不等半夜、直接补跑 |
| `MEMORY_DISTILL_INTERVAL_HOURS` | `6` | 超阈值补跑的最小间隔（小时） |
| `MEMORY_DISTILL_MAX_GROUPS` | `10` | 每轮最多合并几组（一组一次模型调用） |
| `MEMORY_DISTILL_SUMMARY_CHARS` | `60` | 合并后的摘要最多多少字 |
| `MEMORY_DISTILL_CHECK_SECONDS` | `900` | 后台检查是否该蒸馏的间隔（秒） |
| `PRINTER_ENABLED` | `1` | 网页上传文件，用 Linux CUPS 队列出纸（服务器部署） |
| `PRINTER_SERVER` | 空 | 远程 CUPS 服务器 `host:port`（如 `192.168.1.15:631`）；空 = 本机 CUPS |
| `PRINTER_NAME` | 空 | CUPS 队列名（`lpstat -h <server> -a` 第一列）；空 = 默认队列 |
| `PRINTER_ALLOWED` | 空 | 允许使用的队列（逗号分隔）；空 = 只允许默认那个 |
| `PRINTER_MAX_PAGES` | `50` | 一次最多打印多少页 |
| `PRINTER_MAX_COPIES` | `20` | 一次最多打印多少份 |
| `PRINT_KEEP_DAYS` | `7` | 打印文件保留几天（`DATA_DIR/print`），过期连文件一起清；历史记录一直在 |
| `PRINT_REUSE_HOURS` | `24` | 多久内算「刚才的文件」；「再打一份」不用重传，重启后也算 |
| `PRINT_FILES_DIR` | `<DATA_DIR>/print` | 打印原件目录（要在卷上，容器重建不丢） |
| `PRINTS_DB_PATH` | `<DATA_DIR>/prints.db` | 打印记录库（文件 id、结果、CUPS 任务号） |
| `DOCS_ENABLED` | `1` | 文档知识库（说明书/保修单）开关；`0` 不建库、不注册工具 |
| `DOC_MAX_MB` | `40` | 单个文档上限（官网手册常见 5–20MB） |
| `DOC_MAX_PAGES` | `200` | 一次最多解析多少页（扫描件 OCR 很吃 CPU） |
| `DOCS_DB_PATH` | `<DATA_DIR>/docs.db` | 文档索引库（文档、切块、FTS） |
| `DOCS_DIR` | `<DATA_DIR>/docs` | 原件目录（按 sha256 命名，重复上传不重复存） |

## 使用方式

```
按 Enter      开始语音录音（说完停顿自动结束）
直接输入文字   以文本方式交互
输入 quit     退出
```

### Web 控制台

```
看板    打开网页就是看板（D82）：
        顶栏    时间 + 天气（现在温度、体感、今天高低温、降水概率、风力；点开三天预报）
        今天    到期/逾期任务和物品，直接「办好了 / 挪明天 / 不用了 / 扔了」
        家里    门锁状态与电量（猫眼电量低于 20% 时末尾补「猫眼 11%」）、室内温湿度（灯全关或全离线时末尾补一句「灯全关着」）、打印机
        最近    这个家刚才发生了什么：门锁/灯这类设备事件 + 提醒念过的几句，按时间倒序（D101）
        右下角气泡或「按住说话」进聊天；提醒到达时顶部浮一条，不切页面也能处理
聊天    文字 / 语音对话，保留 SSE 提醒（手机整屏，宽屏右侧抽屉）
概览    记忆 / 物品 / 任务 / 事实 / 实体数量，到期提醒
        待确认的习惯：夜里从对话里提炼的偏好候选（结论 + 原话），点「是，记住」才写进画像
        思考开关：最近 20 轮开没开、原因、工具、耗时（GET /api/thinking）
        最近打印：打印机在线/队列状态，结果、时间、份数，点「再打一份」回到确认
                  （GET /api/printer、GET /api/prints）
        运行状态：已运行多久、数据多大、打印文件数量、磁盘剩余
数据    记忆 / 物品 / 任务 / 事实 / 实体列表
        支持搜索、状态筛选、分页
        任务可完成 / 取消 / 编辑；删除需二次确认
设置    外观：暖米 / 陶土 / 鼠尾草 / 暖深四套主题、纯色或晨光背景、可开「19:00 后自动切暖深」（默认关）
        （只存这台设备的 localStorage，不影响别人）
        聊天记录：本机 localStorage，最多 120 条，可一键清空
        对话记录：服务端存了几句、保留几天、最近几句；可刷新、可清空原文
        语音角色、提醒天数/间隔/冷却、上下文轮数等
        写本地 .env，重启服务端后生效，密钥不返回前端
```

支持安装成 PWA：手机浏览器打开后「添加到主屏幕」，全屏运行、有独立图标；
断网时至少能打开界面（数据接口仍需要服务端在线）。Service Worker 挂在 `/sw.js`，
Web Push 也走同一个入口（见上一节）。

### 打印文件（Linux + CUPS）

1. 服务器先配好 CUPS 队列：`lpstat -a` 看队列名，填进 `PRINTER_NAME`
2. 点聊天输入框左边的 📎，选一个文件（PDF / 图片 / TXT、Markdown / Office）
3. 说「打印」或「打印两份，1到2页」
4. 小马复述文件、份数、页码和队列，回复「确认」才提交打印

- 需要 CUPS 客户端（`lp` / `lpstat`）；Office 文档还需要 LibreOffice（`soffice`）
  - Debian/Ubuntu：`sudo apt install cups-client cups-filters libreoffice-core fonts-noto-cjk`
- 打印机可以挂在别的机器上：`PRINTER_SERVER=192.168.1.15:631`、`PRINTER_NAME=HP1020`，
  容器只发 IPP 任务，不用自己跑 cupsd
- PDF / 图片 / 纯文本直接交给 CUPS 过滤器转换；Office 先由 LibreOffice 转 PDF
- 文件存 `DATA_DIR/print`（Docker 里在卷上），默认留 `PRINT_KEEP_DAYS` 天；「刚才的文件再打一份」
  在 `PRINT_REUSE_HOURS` 内不用重传，**重启/重建容器也认得**（记录在 `prints.db`）
- 概览页有「最近打印」：打过什么、成没成功、CUPS 任务号，点「再打一份」直接回到确认那一步
- 语音终端只能确认，不能传文件；文件必须从网页或 API 上传
- 不支持 Windows 打印队列：服务器部署是 Linux（D61）

### 唤醒词模式

```
说「小马，明天要交电费」   唤醒并直接执行后半句
说「小马」                 回应「我在」，再说指令
说「退出」 / Ctrl+C        结束
```

### 示例对话

| 用户说 | 系统行为 |
|---|---|
| 我今天给鼠标换了电池 | 记为记忆：相对时间自动换算成绝对日期（如"8月X日"） |
| 明天要交电费 | 创建账单任务，到期前主动提醒 |
| 电费交了 | 找到对应任务并标记完成 |
| 我有哪些提醒？ | 列出待办任务 |
| 酸奶 8 月 5 号过期 | 记入物品清单：酸奶，到期日 2026-08-05 |
| 我的酸奶还有几天过期？ | 查物品 → 结合今天日期回答"还有 4 天"（或已过期 X 天） |
| 冰箱里有什么东西？ | 列出物品清单及到期情况 |
| 我什么时候换的鼠标电池？ | 检索记忆 → 回答（带正确的记忆日期） |
| 看看我的记忆 / 忘掉酸奶 | 模型自己选 `memory_list` / `memory_delete`；删除仍要回「确认」 |
| 牛奶今天过期 | 记入物品；白天不弹提醒，聊到相关话题时顺口问一句，20:30 还没说才兜底播报 |
| 我家在杭州 | 记进结构化事实（`家 / 所在城市`），以后天气、看板都用它，不用改配置 |
| 今天天气怎么样 | 查家里所在城市的实时/今天/未来几天；还没说过城市就问一句，不猜 |
| 每天八点提醒我吃药 | 创建周期任务，到点准点提醒（`mode=timely`） |
| （门锁被打开时） | 设备/网页/手机会主动说「爸爸用指纹开了门」「妈妈刷脸开了门」，不用问 |
| 你好 | 闲聊回复 |

## 目录结构

```
├── main.py          # CLI 入口（含唤醒词常驻模式）
├── wake_word.py     # 唤醒词解析
├── assistant.py     # 核心编排和 Agent loop（软提醒注入、回复校验、提醒措辞）
├── tools/           # OpenAI function calling 工具注册（按领域分文件，__init__ 聚合）
├── server.py        # FastAPI 服务端：启动/依赖/提醒循环/设备语音，路由在 api/
├── api/             # 从 server.py 拆出的路由组（views 看板统计 / data 列表增删 / settings 配置推送 / chat 会话）
├── config.py        # 集中配置（从 .env 加载）
├── audio_io.py      # PyAudio 录音与 pygame 播放
├── stt.py           # FunASR SenseVoice 语音识别
├── llm.py           # OpenAI 兼容 LLM 交互
├── memory.py        # SQLite FTS5 中文记忆检索
├── items.py         # SQLite 物品管理（名称/到期日/规格/品类/存放）
├── tts.py           # TTS：edge 为主，本地 VITS 兜底（D151）
├── agent/           # 澄清 / 提案 / 确认 / 护栏 / 回复校验 / 蒸馏 / 画像提炼 / 小票 / 期限 / 限行 / 技能 / 子任务
├── domain/          # 领域层：实体 / 待澄清 / 提案 / 任务 / 事实 / 空间 / 打印 / 对话 / 文档 / 声纹
├── adapters/        # Home Assistant、打印机（CUPS）、文档、命令、上网、设备语音、小智 MCP、高德、生活数据
├── static/index.html # Web 客户端（单文件，无构建）
├── infra/           # 部署件：ESP32 固件补丁、Ubuntu 部署、一键安装盘（小智服务端补丁已停用，只作回退）
├── docs/            # ROADMAP、changes、设备语音/备份/提醒等文档
├── scripts/
│   ├── backup.py             # 数据备份 / 校验 / 恢复（见 docs/backup.md）
│   ├── backup_docker.py      # 命名卷备份 / 恢复（容器里走 sqlite 热备）
│   ├── doctor.py             # 启动前自检（配置 / 目录 / 端口 / 可选模块）
│   ├── deploy_server.sh      # 服务器部署：拉代码 → 重建镜像 → 健康检查 → 自动评测（失败回滚）
│   ├── eval_accuracy.py      # 45 条固定评测集（真模型，不进 pytest；--json 存结果）
│   ├── eval_compare.py       # 两次评测结果的对比（纯计算，有 pytest）
│   ├── eval_diff.py          # 命令行对比：before.json after.json，有回归才退出 1
│   ├── fetch_asr_model.py    # 下设备链路的 ASR / VAD / 声纹模型
│   ├── fetch_tts_model.py    # 下本地 VITS 兜底模型（走 hf-mirror）
│   ├── fake_camera_device.py # 假设备：无硬件验摄像头整条链
│   ├── device_soft_test.py   # 整链软测试：合成语音走真实链路，五个场景带断言
│   ├── device_serial.py      # 真机串口只读日志（插在服务器上时看状态）
│   ├── xiaozhi_probe.py      # 单句探针：合成一句话 → 小智协议 → 打印识别与回答
│   └── record_diagnostic.py  # 手工录音/播放诊断（不参与 pytest）
├── tests/           # pytest 自动化测试
├── requirements-server.txt  # 网页 / API / 提醒 / 推送
├── requirements-stt.txt     # 语音识别（torch + FunASR）
├── requirements-cli.txt     # CLI 录音与播放（pyaudio / pygame）
├── requirements.txt         # 上面三份的组合
├── requirements-dev.txt
├── requirements-ci.txt      # CI 用：server + pytest，不含 torch/funasr/pyaudio
├── Dockerfile               # 服务端镜像，默认不含语音识别
├── docker-compose.example.yml
├── .env.example     # 配置模板（复制为 .env）
├── LICENSE          # MIT
├── CONTRIBUTING.md  # 开发说明
└── data/            # 数据库（已 gitignore，不入库；可用 DATA_DIR 改位置）
                     # 其它空间的数据在 data/spaces/<space_id>/（D68）
```

## 技术栈

- **语音识别**：[FunASR](https://github.com/modelscope/FunASR) SenseVoice（中文识别率优于 Whisper，CPU 可实时）；
  设备链路走 sherpa-onnx 的同一个模型（int8，常驻约 400MB）
- **语音合成**：默认 Edge TTS（微软神经网络语音，音色好）；本地 VITS 做断网兜底（D145/D151）
- **大模型**：任意 OpenAI 兼容服务（llama.cpp / LM Studio / OneAPI 网关 / 云端 API），需支持 function calling
- **记忆存储**：SQLite FTS5（中文逐字空格化实现任意子串检索，零依赖）
- **家庭设备**：Home Assistant（小米官方集成）+ 本地 REST / WebSocket；语音终端走自建小智服务端
- **打印**：Linux CUPS（`lp` / `lpstat`）+ LibreOffice（Office 转 PDF）
- **部署**：Docker Compose；手机经 Tailscale + PWA 访问

## 隐私说明

- 记忆、物品、任务、事实、打印记录、说明书索引只存在本地 `DATA_DIR`（`memory.db` / `items.db` / `tasks.db` / `facts.db` / `agent.db` / `push.db` / `prints.db` / `dialogue.db` / `docs.db`），不上传、不入库
- 对话原文另存在 `dialogue.db`，默认只留 7 天、过期自动删；设置页能看到存了什么、一键清空，`DIALOGUE_ENABLED=0` 可整体关掉（连库都不建）。夜里提炼出的习惯只是候选，你在网页上点头才写进画像
- 打印原件留在 `DATA_DIR/print`，按 `PRINT_KEEP_DAYS` 清理；`data/thinking.jsonl` 只是调试观测（可关）
- 对话文本会发给你在 `.env` 里配置的 LLM 服务（本地服务则不出内网）——这是它回答问题的前提；API 密钥只存在本地 `.env`
- 语音音频是临时文件，处理完即删；摄像头图片只在内存里用一次，不落盘、不做人脸识别
- Home Assistant 的令牌、Web Push 私钥都只放 `.env`，接口不返回前端

## 路线图

已完成：

- [x] 阶段 1：本地语音 MVP
- [x] 阶段 2：FastAPI 服务端 + Web 客户端
- [x] 阶段 3：Agent 化（function calling）+ 物品管理 + 到期提醒
- [x] 增强：多轮对话上下文、SSE 主动推送、API Token、输入边界、自动化测试与评测集
- [x] 唤醒词「小马」（CLI 常驻监听）
- [x] 实体消歧与两阶段提交、删除确认、实体管理、通用任务/结构化事实
- [x] Web 控制台（聊天 / 统计 / 列表 / 搜索筛选 / 分页 / 任务编辑 / 删除确认 / 配置）
- [x] 周期提醒（每天 / 每周 / 每月）、Web Push、设备反向提醒
- [x] 小智设备接入（MCP `ask_xiaoma`）、单张拍照问答
- [x] 家庭设备：Home Assistant 只读 + 白名单控制 + 事件订阅
- [x] 提醒点开处理（任务绑定、完成 / 延期 / 取消，详见 [docs/ROADMAP.md](docs/ROADMAP.md) §16）
- [x] Linux / Docker 部署：容器内跑服务端，手机经 Tailscale + PWA 访问
- [x] 打印（D61）：网页/手机上传 → 说要求 → 确认 → 远程 CUPS 出纸；Office 转 PDF，表格自己算列宽、超宽转横向、压缩到一页
- [x] 通用文件能力（D62）：`file_read` / `find_tools` / `run_python` / `run_shell` / `web_search` / `web_fetch`，读表、改表、装环境、上网查都由模型现场组合，不为单个需求加工具
- [x] 思考开关交给模型（D63）：默认快，模型判断需要多步推理时自己开；每轮记录开没开（`GET /api/thinking`）
- [x] 最近文件各端共用 30 分钟（D64）：「刚才的文件再打一份」「改成横向」不用重新上传
- [x] 打印记录落库（D65）：文件留在卷上、历史进 `prints.db`，重启/重建容器后「再打一份」照用，概览页能查打印历史
- [x] 事实与实体关联（D66）：事实挂 `entity_id`，存「净水器」、问「饮水机」也查得到；别名只需加实体别名
- [x] 运维：容器日志轮转（10MB × 3）+ 概览「运行状态」（运行时长 / 数据大小 / 磁盘剩余）
- [x] 备份可加密（AES-256-GCM，`--encrypt`）+ Linux systemd timer 定时（`docs/backup.md`）
- [x] 概览「打印机状态」：在线/队列/积压/原因，上传前就能看到（`GET /api/printer`）
- [x] 空间隔离地基（D68）+ 手动路由（D71）：一个空间一套库（默认空间路径不变，其它在 `data/spaces/<id>/`）；请求带 `X-Space-Id` 就落到那个空间，`GET /api/spaces` 可列
- [x] 设备保持连接（D78）：待机不收麦克风、WebSocket 常驻，提醒不用先喊一声；固件开机自连 + 断线重连
- [x] 软提醒（D81）：`mode=timely/soft` 由模型判，白天软提醒只在聊天里顺口提，`SOFT_REMINDER_LAST_CALL`（默认 20:30）兜底；提醒文案由模型组织
- [x] 门锁事件解码：谁、用什么方式、门内门外、撬锁/频繁失败/门未关/门虚掩都能说清（`HOME_LOCK_USERS` 把凭据编号映射成名字）
- [x] 迁移预演：`infra/ubuntu/`（compose oneshot + 加密备份 systemd 单元），目标机 HPE Gen10 Plus / Ubuntu Server 26.04
- [x] 搬到家庭服务器（2026-11-28）：Gen10 Plus 用 iLO 装成 Ubuntu Server，三个服务切到 `192.168.2.155`；加密备份每天 03:30，异地同步 OneDrive 04:10
- [x] 设备语音自建（D96）：`/xiaozhi/ota` + `/xiaozhi/v1` 接管识别 / VAD / 声纹 / 出声，小智服务端已停
- [x] 多端同时投递（D91）：一条提醒同时发设备、网页、Web Push，出声只交给一端
- [x] 整链软测试（`scripts/device_soft_test.py`）：识别+首包、唤醒应答、播报中喊停、结束会话，不接真机
- [x] 部署后自动评测（D95）：健康检查通过才跑 45 条，和上一份比，只告警不回滚
- [x] 画像里的习惯动态化（D99）：7 天滑动窗口判定，习惯久了不出现自动退场，说过的偏好不动
- [x] 多终端（D100）：位置表（`/api/devices`）、晚间兜底只念卧室、几台同时被唤醒时先醒的应答
- [x] LLM 用量与花费：每次调用记 token / 耗时（`data/usage.jsonl`），概览页按天看，填了单价就折算成钱
- [x] 本地生活（D106/D107/D111/D112）：公交线路/站点/换乘、实时到站、限行政策 + 按车牌算路、车辆登记，
  以及快递 / 油价 / 药品 / 台风 / 空气 / 条码；接口不可用时退让 `web_search`（D113）
- [x] 文档知识库（D105）：说明书 / 保修单上传或按型号下载 → 解析（PDF 文字层优先，扫描件 RapidOCR）
  → 切块进 FTS5；回答带「文件名 · 第 N 页」；真机验收通过
- [x] 小票 → 物品表（D103/D108）：认品项与规格，按品类 / 用量算期限（食材按天、日用品按更换周期），
  预览可改完再记上；价格按单品进流水，可比价
- [x] 本地 TTS（D145/D149/D151）：sherpa-onnx VITS 做 edge 失败后的兜底，断网也能出声；
  小喇叭做了高通 + 抬 1–3kHz + 响度归一的适配，Opus 编码从 `voip` 换成 `lowdelay`
- [x] 本地第一轮工具路由（D137–D141）：微调过的 2B 先决定调哪个工具，默认关；
  14 工具版在 45 条评测上 45/45，决策 0.1–0.4 秒
- [x] 备份恢复演练：从异地（OneDrive）取回加密包 → 解密 → 恢复 → 逐项比对（2026-12-02）

下一步：

- [ ] 设备真机剩下几项：遮镜头 / 连拍两张（失败要如实说，不编内容）、待机屏肉眼确认、续航、WiFi 侧断网恢复
- [ ] 连续 24 小时稳定：内存不涨、不断连、`dropped_events` 不异常
- [ ] 软提醒真机验收：聊到相关话题时是否顺口提、白天是否不再播报、20:30 是否兜底
- [ ] 门锁异常 / 门未关真机验证（异常事件还没被真实触发过，目前只有单测）
- [ ] 传感器事件（水浸 / 烟感 / 门磁）真机验证，等传感器到位
- [ ] 本地路由「完成 / 改期 / 取消 / 改任务」那一版（D153）：代码和护栏已就绪，模型还在训练与验收；
  **训完之前不要把这四个工具加进 `LOCAL_ROUTER_TOOLS`**
- [ ] Android App / 小程序
- [ ] 多空间认人：声纹 / 设备归属 → `space_id`（手动路由已就绪，见 D71），再做多家庭成员权限
- [ ] 本地兜底（D97）：连接失败切本地模型并明说——方向已定，先搁置
- [ ] 更远：菜谱推荐、蓝牙音箱联动、图像连续理解（单张已支持）

## License

MIT，见 [LICENSE](LICENSE)。参与开发见 [CONTRIBUTING.md](CONTRIBUTING.md)。
