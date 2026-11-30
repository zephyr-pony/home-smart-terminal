# 客厅终端：立创·实战派 S3（电池版 1000mAh / 200W 摄像头）

2026-11-23 实物下单。本文只记**这台机器的事实**与刷机/验收步骤；选型背景见
`docs/ROADMAP.md` §18，硬件前清单见 `docs/pre-hardware.md`。

## 结论：上游原生支持，不用自己写板级代码

`78/xiaozhi-esp32` 里已经有这块板：

| 项 | 值 |
|---|---|
| 目录 | `main/boards/lckfb/szpi-esp32s3/` |
| 板型宏 | `BOARD_TYPE_LICHUANG_DEV_S3` |
| menuconfig 显示名 | `LCKFB SZPI ESP32-S3 (立创·实战派)` |
| 板级文件 | `lichuang_dev_board.cc`（类名 `LichuangDevBoard`） |
| 默认 AEC | `config.json` 的 `builds` 带 `CONFIG_USE_DEVICE_AEC=y` |
| 摄像头 | 板级已初始化 `Esp32Camera`（DVP，RGB565 / QVGA） |
| 触摸 | 已接 `esp_lcd_touch_ft5x06`（失败只告警，不影响语音） |

也就是说：**刷官方开源固件、选这个板型就行**，不需要我们改 C++。D23（买成品还是自己配）
按「买成品、但必须是可刷开源固件的板」收口。

## 实物参数 → 对我们意味着什么

| 实物 | 参数 | 对方案的影响 |
|---|---|---|
| 模组 | ESP32-S3-WROOM-1 **N16R8**（16MB Flash / 8MB PSRAM） | 满足固件最低要求，WakeNet/AFE + Opus + 摄像头取帧都放得下 |
| 屏幕 | ST7789 2.0" 320×240 IPS，SPI | 板级按 320×240 + `SWAP_XY` 配成竖屏；表情界面照常 |
| 触摸 | FT6336 电容，I2C | 可以做「点一下开始说话」，但语音主路径仍是唤醒词 |
| 音频 | ES8311 DAC + ES7210 四通道 ADC + NS4150B 功放 + 1811 腔体喇叭 1W | **关键项**：ES7210 四通道 + `AUDIO_INPUT_REFERENCE=true`，MIC3 接播放回采 → 硬件 AEC |
| 麦克风 | ZTS6216 模拟双麦（MIC1/MIC2） | 双麦 + AFE 降噪，远场比单麦 DIY 板好；但 1W 小喇叭，客厅 3–5 米仍要实测 |
| 摄像头 | 200W DVP（30W/200W 两个版本，200W 常见 OV2640） | 固件只取 QVGA 送给视觉服务，**不是视频通话**；单张拍照问答已定方向（ROADMAP §26），实现待排 |
| 姿态 | QMI8658 六轴 | 暂时不用（可做拿起唤醒/翻转让它闭嘴，以后再说） |
| 电源 | 1000mAh 电池 + SY8088AAC 双路 1A + 充电指示灯 | 摄像头 + WiFi 峰值电流要留意；先不接摄像头跑语音，排除掉压重启 |
| 按键 | BOOT（打断/单击开始/启动时进配网）+ 复位 + 长按 3 s 开关机 | 单击 = 开始/打断；**双击 = AEC 开关**（仅 AEC 编译进来时） |
| 接口 | Type-C（供电/烧录/串口）、Micro SD、GH1.25 ×2（5V/3.3V、GPIO/CAN/I2C/UART/PWM） | 以后接门磁/温湿度不用拆板 |
| 无线 | 2.4G WiFi 4 + BLE 5 | **只支持 2.4G**，家里 5G SSID 连不上，配网别选错 |

## 刷机步骤（到货后按顺序做）

前置：`ESP-IDF v6.0.1+`（上游当前要求），Windows 上装好后 `idf.py` 可用。

1. 克隆并进入：`git clone https://github.com/78/xiaozhi-esp32.git`
2. `idf.py set-target esp32s3`
3. `idf.py menuconfig`：
   - `Xiaozhi Assistant` → `Board Type` → `LCKFB SZPI ESP32-S3 (立创·实战派)`
   - `Enable Device-Side AEC` → 开（这块板要开，回采在 MIC3）
   - `Wake Word` → 见下面「唤醒词」
   - `OTA URL` → `http://192.168.2.40:8208/xiaozhi/ota/`（**小马自建入口**，D96；
     2026-11-29 起）。想回到小智那套（8403）**不用重刷固件**：把服务器 `.env` 的
     `DEVICE_WS_URL` 指回 `ws://192.168.2.40:8400/xiaozhi/v1/` 再重建容器即可
4. `idf.py -p COM<x> flash monitor`（Type-C 直接烧，不需要额外 USB-TTL）
5. 首次启动进配网（AP `Xiaozhi-xxxx`），手机连上填 **2.4G** WiFi
6. 设备连上后看**小马的容器日志**：应出现 `🔌 设备连接 session=... device=<MAC>`；
   连的是小马自己的服务（`:8208/xiaozhi/v1/`，地址由 OTA 应答下发，不是固件里写死的）。
   想让设备回到小智那套（8403）不用重刷固件，见上面第 3 条的 `DEVICE_WS_URL`。

> 语音链路怎么跑见 `docs/device-voice.md`；小智服务端（`docs/xiaozhi-setup.md`）
> 2026-11-30 起已停，只作回退。提醒从这条 WS 直投，刷完固件就能收到。

## 待机看板（D85）

待机时屏幕不再只有一个机器人图标，而是一块暖米色的小看板（配色跟网页控制台同一套）：

```
 09:58                       11月28日 周六
                              农历十月十四
                                还有 1 件
 ────────────────────────────────────────
            阴 6℃ · 体感 4°
         东南风 3级 · 6° / 1°

 取快递                          逾期 3 天
 交电费                          今天 09:00
```

- 屏幕**只有一个时间**：待机时状态栏那句 `09:58` 不再显示（文字先存着，退出看板时补上），
  只保留左上 Wi-Fi、右上电量。
- **农历由服务端算好**（`GET /api/display` 的 `lunar` 字段，服务端已有 cnlunar）：
  固件只显示这一行字符串，不用加字体、不用联网查；没装 cnlunar 时这行直接不显示。
- **天气两行**：第一行天气+气温+体感温度，第二行风向风级+今天高低温；缺哪个字段就少哪段。
- 待办放**两条**，多的用「还有 N 件」交代（放在日期块下面）；没有待办显示「今天没事」。
- 对话、提醒、配网和错误时回到原来的表情与状态界面，不抢语音链路的画面。

- **服务端**：`GET /api/display`，请求头 `X-Display-Token`（`.env` 的 `DISPLAY_TOKEN`，
  和 `API_TOKEN` 分开；留空接口关闭）。只返回天气、农历和今天最急的两件事，不是网页看板的整包。
- **固件**：`infra/device-firmware/dashboard.patch`，在 `keepalive.patch` **之后**应用。
  `idf.py menuconfig` → `Xiaoma Dashboard (D85)`：
  - `XIAOMA_DASHBOARD_URL` = `http://<PC-IP>:8208/api/display`
  - `XIAOMA_DASHBOARD_TOKEN` = `.env` 里的 `DISPLAY_TOKEN`
- **大时间**：`CONFIG_LV_FONT_MONTSERRAT_46=y`（menuconfig → LVGL → Font usage）让时间用
  46px；不开也能编，时间退回 20px 正文字体（会矮一截，版式还成立）。
- **暖米配色整机统一**：`LcdDisplay::SetTheme` 里直接覆盖主题色（底 `#e7d2ab`、正文 `#332a24`、
  次要 `#8a7a6c`、分割线 `#ecdfd0`、逾期 `#b4472f`），不是只给待机那一屏上色——否则说话/聆听
  时一切回黑白，屏幕会跳色，看起来像「主题没生效」。资产刷新会再次调用 `SetTheme`，所以
  覆盖写在 `SetTheme` 里而不是构造函数。
- **底色调深的原因**（2026-11-28 真机排查）：这块屏是 2.0 寸 IPS、ST7789、320×240、SPI 80MHz、
  RGB565（`LV_COLOR_DEPTH_16`，flush 时 swap 字节）。抓屏快照确认 LVGL 画出来的就是 `0xEF19`
  （`#ede0c8`），但同一张照片里屏面只比机壳白色暖 11/255（R−B），75% 背光下眼睛直接读成白。
  红色文字能看见是因为它够暗（亮度 40%），浅米在 90% 亮度上被冲掉了。所以设备底色用
  `#e7d2ab`，比网页的 `#f5e7d5` 深一档；屏幕如果还贴着出厂保护膜，撕掉后颜色会明显更准。
- **刷新**：每 5 分钟拉一次，失败 60 秒后重试；从对话回到待机时立即刷新一次。
  断网时保留上一次的天气/待办，时间照走；没配 URL 时固件行为和上游一致。
- **失败不编**：`weather.ok=false` 就不显示天气，任务读不到就不显示那一行；
  OTA 还没校时时显示 `--:--`，不会把 1970 当成真的。
## 唤醒词：已选 MultiNet「小马」（D44，2026-11-29）

| 做法 | 成本 | 风险 |
|---|---|---|
| A. 内置「你好小智」 | 0，直接编译 | 家里人得改口；与产品名不一致 |
| **B. `USE_CUSTOM_WAKE_WORD`（MultiNet，拼音 `xiao ma`）** | 改 4 行 sdkconfig + 重编 | **已采用**：MultiNet 是命令词模型，远场命中率/误触发不如 WakeNet，必须实测 |
| C. 定制 WakeNet「小马」模型 | 找乐鑫定制，周期与费用 | B 不行时再走；周期不可控，可能卡住验收 |

sdkconfig 里实际生效的项（`C:\esp\xiaozhi-esp32`，2026-11-29 编过一遍）：

```
# CONFIG_USE_AFE_WAKE_WORD is not set      ← 关掉内置 WakeNet「你好小智」
CONFIG_USE_CUSTOM_WAKE_WORD=y             ← 换成 MultiNet
CONFIG_CUSTOM_WAKE_WORD="xiao ma,xiao ma xiao ma,ni hao xiao ma,xiao niu ma"
CONFIG_CUSTOM_WAKE_WORD_DISPLAY="小马,小马小马,你好小马,小牛马"
CONFIG_CUSTOM_WAKE_WORD_THRESHOLD=20      ← 数字越小越灵敏；误触发多就调高
CONFIG_SR_MN_CN_MULTINET7_QUANT=y         ← 中文 MultiNet 模型（原来是 NONE）
```

**多个唤醒词**靠 `infra/device-firmware/wakewords.patch`：它改构建脚本
（`scripts/build_default_assets.py`），把逗号分隔的字符串拆成多条 MultiNet 命令写进
`index.json`。固件本来就支持 `commands` 数组，所以不用改 C 代码。验证方式：
`build/generated_assets.bin` 里搜 `multinet_model`，命令条数应该跟配置一致。

几个已知代价：

- 多一个词就多一份误触发概率；三个词里都含「xiao ma」，喊「小马小马」时也可能先命中
  「小马」——功能上没差别（都是唤醒），但发给服务端的唤醒词文本可能是短的。
- MultiNet 是命令词模型，**不是**自由唤醒词：拼音要按音节空格分开（「你好，小马」→
  `ni hao xiao ma`），标点不能进配置。

两个后续要注意：

- **唤醒后会把「小马」当第一条消息发给服务端**（`SEND_WAKE_WORD_DATA=y`）。小智那边有
  唤醒词应答缓存（「在的呢，请随时吩咐我」）；换成小马自建服务端之后要在协议层
  处理这条，否则它会被当成一句用户请求（阶段②/④的活，见 `docs/device-voice.md`）。
- 阈值 20 是默认值，**真机量过再调**：3 m / 5 m 各喊 5 次记命中率，同时记误触发
  （电视声、说话声）。

刷机（设备在手边时）：

```powershell
# 1. 先整片备份（坏了能刷回来；下面这条要在已激活 IDF 的 PowerShell 里跑）
python -m esptool --chip esp32s3 -p COM3 read_flash 0x0 0x1000000 D:\esp\flash-backup\lichuang-s3-before-wakeword.bin
# 2. 刷（和固件重连修复一起，同一次）
powershell -NoProfile -ExecutionPolicy Bypass -File C:\esp\flash_firmware.ps1 -Port COM3
```


2026-11-23 核实：上游已支持 B（`USE_CUSTOM_WAKE_WORD` + `CUSTOM_WAKE_WORD` /
`CUSTOM_WAKE_WORD_THRESHOLD`），所以 **B 不再依赖定制**，可以先用 B 跑真机；
命中率不行再回头走 C。

## 真机验收清单（到货当天照这个走）

> **2026-11-26 首轮实测结果**（详见 `docs/changes-2026-11.md` 第三十九节）
>
> | 项 | 结果 |
> |---|---|
> | 唤醒词（内置「你好小智」） | 命中，回「我在这里哦」；3 m / 5 m 命中率**还没量** |
> | 反向提醒 | **通过**（修完 D76 两个 bug 后确认有声）；空闲时设备会断开 WS，只在会话期间能收到 |
> | 拍照问答 | **通过**：识别→调 `self_camera_take_photo`→`/mcp/vision/explain`→播报，全程约 6 s |
> | 一句说完的首句时间 / 多轮 / 打断与 AEC / 断网恢复 / 续航发热 | 还没测 |
> | 通道互斥（设备在线时网页不弹、手机不推） | 待确认（提醒确实只走了设备，但手机是否静默没核对） |
>
> **结论（2026-11-26）：验收到此为止，主线通过**。剩下的（唤醒词远场命中率、首句延迟、
> 多轮、打断与 AEC、断网恢复、续航）**不专门测了**——放到日常使用里，遇到问题再当缺陷修。
> 反过来说：这些项没有测量数据，出问题时先补测再改。

语音主路径（全部要过）：

- [ ] 唤醒：叫唤醒词 → 屏幕/提示音响应；3 米、5 米各试 5 次，记命中率
- [ ] 一句说完：「今天有什么提醒」→ 首句时间（用 `tts/start` 之前的日志时间戳）
- [ ] 多轮：连续追问「那明天呢」不重新唤醒
- [ ] **打断**：播报中说「停」/ 按 BOOT → 立即停；不应被自己的声音触发（AEC 生效）
- [ ] AEC 对比：双击 BOOT 关掉 AEC，再试打断，确认「开着才不误触发」
- [ ] 写操作：说「明天下午三点提醒我取快递」→ 确认/落库/回话与 `data/tasks.db` 一致
- [ ] 反向提醒：造一条今天到期的物品，设备主动念（D91 起设备/网页/推送同时投递，出声只交给一端）
- [ ] 多端投递：设备在线时网页那条不带 mp3、手机推送照常；关掉设备后网页接过语音
- [ ] 断网恢复：断开 WiFi / 停小马服务，设备给提示；恢复后自动重连不用重启
- [ ] 续航与发热：满电连续对话 + 播放，记到自动关机的时长
- [ ] 待机看板：待机显示时间/日期/天气/今天最急的一件事；说一句「今天没事」后那行要变；
      断网时保留上一轮数据、时间照走，恢复后 5 分钟内刷新

摄像头（方向已定，见 `docs/ROADMAP.md` §26；刷完固件即可验证）：

- [ ] **先验网络**：手机（关 Tailscale）打开 `http://<PC-IP>:8208/xiaozhi/ota/` 应返回 JSON；
      `ws://<PC-IP>:8208` 也要能连。本机访问自己的 LAN IP 会超时（Docker Desktop 转发），不能当判据
- [ ] 看 monitor 里 sensor 探测到的型号（确认 200W 版本实际是哪颗）
- [ ] 说「看看桌上有什么」→ 屏幕出现 `% self_camera_take_photo`，3–5 秒内播报
- [ ] 记「拍照 → 开口」的实测耗时，和纯文字对比
- [ ] 遮住镜头 / 拔掉 WiFi 再说「看看」→ 要给失败提示，不能编内容
- [ ] 连拍两张，确认不糊、不串（第二张不是第一张的画面）

## 已知风险 / 未知

| 项 | 说明 | 处理 |
|---|---|---|
| 30W / 200W 两个版本 | sensor 不同，固件探测失败会没有摄像头功能 | 不影响语音；型号以 monitor 日志为准 |
| 局域网端口可达性 | 本机访问自己的 `192.168.2.40:8400/8403` 超时（Docker Desktop 端口转发只对 loopback 生效），**真机未必**如此；另注意 Windows 保留端口段会变，`8300/8303` 已被 `8298-8397` 吃掉 | 刷机前用手机验证；不通就加防火墙规则或改 Docker 端口发布方式 |
| 1000mAh + 摄像头 | 拍照瞬间电流峰值，SY8088 双路 1A 偏紧 | 先不接摄像头测语音，稳定后再开 |
| 1W 喇叭 | 客厅背景噪声下听感偏小 | 真机听；必要时外接有源音箱（GH1.25/3.5 转接） |
| 双麦在侧边开孔 | 指向性朝向随摆放变化 | 摆位当作验收项，不当作可调参数 |
| 无音量键 | 板级 `VOLUME_UP/DOWN = NC` | 音量走服务端下发/屏幕，或后续加按键 |
| 只支持 2.4G | 5G SSID 连不上 | 配网前确认路由 2.4G 开着 |
