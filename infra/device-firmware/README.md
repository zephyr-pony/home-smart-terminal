# 设备固件补丁：让提醒随时能到（D78）

上游 `78/xiaozhi-esp32` 是「人先说话、设备才连」的模型：会话一结束、连接就关，
服务端再想主动说话也没门路。反向提醒（D25）在这个前提下只能等用户先喊一声，
那就不叫提醒了。

## 发布说明：这里是补丁，不是整棵固件源码

- **上游**：[`78/xiaozhi-esp32`](https://github.com/78/xiaozhi-esp32)，MIT，
  补丁基于提交 `92d400d`（2026-11-29）。板级代码（`main/boards/lckfb/szpi-esp32s3/`）
  是上游自带的，我们没有改，所以不重复提交一份源码。
- **本目录**：四份补丁 + 一份非机密的构建配置（`sdkconfig.fragment`）+ `apply.sh`，
  同样以仓库的 MIT 发布；使用时请保留上游的 `LICENSE` 和版权声明。
- **什么不进仓库**：`sdkconfig`（有 WiFi、服务地址、`DEVICE_TOKEN` / `DISPLAY_TOKEN`）、
  `build/`、`managed_components/`、烧录出来的 `*.bin`。带令牌的整包固件尤其不能发——
  那等于把家里设备的接入凭据一起发了。
- **上游还在动**：补丁只保证在 `92d400d` 上干净应用。升级上游先
  `DRY_RUN=1 bash apply.sh` 试一遍；`dashboard.patch` 动的是 `lcd_display.cc`，
  冲突概率最高。

这个补丁改三处 `main/application.cc`（以及 `application.h` 的声明）：

1. **开机就把连接建起来，然后停在待机**——重启之后不用等人先喊一声。
2. **收到 `{"type":"session","state":"idle"}` 回待机、但不关连接**——待机时麦克风关、
   WebSocket 留着，服务端随时能把语音推下来（`application.cc` 里待机只开本地唤醒词检测，
   不关通道；`tts start` 会强制进 `kDeviceStateSpeaking`，所以待机照样能念）。
3. **断了自动重连**——「说再见」、服务器重启、WiFi 抖一下都会把连接关掉；加一个 5 秒
   重连定时器（失败翻倍退避到 60 秒），只有待机状态才重连，说话/聆听/配网时不去抢。
   没有这一条，说一句「再见」就得等人再喊一声。

配套的服务端改动在 `infra/xiaozhi-server/`：`close_connection_no_voice_time` 调到很大
（不再挂断）+ 新增 `idle_after_voice_time`（安静这么久就下发待机指令）。

## 怎么打

```bash
# 一条命令：克隆上游 → 切到 92d400d → 按顺序打四份补丁
bash infra/device-firmware/apply.sh
cd xiaozhi-esp32
idf.py set-target esp32s3
idf.py menuconfig    # 照 infra/device-firmware/sdkconfig.fragment 填
idf.py build
idf.py -p COM<x> flash
```

手工打（或者想看清楚每一步）就是下面这几行：

```bash
git clone https://github.com/78/xiaozhi-esp32.git
cd xiaozhi-esp32
git checkout 92d400d          # 补丁就是在这个提交上生成的
git apply /path/to/keepalive.patch
git apply /path/to/dashboard.patch
git apply /path/to/wakewords.patch      # 多唤醒词，改的是 scripts/，不动固件代码
git apply /path/to/reconnect-audio.patch  # 2026-12-01 真机修的一轮（见下）
# 板型、AEC、OTA、唤醒词的 menuconfig 见 docs/device-lichuang-s3.md
idf.py build
idf.py -p COM<x> flash
```

`reconnect-audio.patch` **必须最后打**：它是在「keepalive + dashboard + wakewords 都打上」
之后的状态上生成的，重连/待机/音频这三块的**最新**版本都在里面（前面几份补丁是更早的
快照）。按上面顺序打完之后，`main/application.cc`、`main/application.h`、
`main/protocols/protocol.h` 应与 2026-12-01 烧进设备的那份逐字节一致（当天的验证方法：
干净树重打四份补丁，三个文件逐个比 sha256）。

它修的是真机上四个问题：

1. **重连链会断**：`ReconnectAudioChannel` 在非待机态直接 return，返回后没人再排定时器
   ——撞上一次播报就永久不重连。现在非待机态也会续排；卡在「连接中」先退回待机再重连；
   网络恢复时立刻重试（不等退避到 60 秒）。
2. **半开连接**：通道开着但两分钟没有任何数据（服务端待机每 60 秒发一次 `session idle`）
   就主动关掉重连，别等下次说话才发现发不出去。
3. **音频静默丢帧**：`PushPacketToDecodeQueue` 默认 `wait=false`，解码队列（20 包 /
   1.2 秒）一满就丢，听起来就是「跳字、少念一段」。改成阻塞收包（TCP 反压），
   并在「不在播报态却收到音频」时打限流告警——那条是另一种丢字（开头几个字）。
4. `Protocol::IsTimeout()` 从 protected 挪到 public，供上面第 2 条的看门狗调用。
5. **重连成功后 `DismissAlert()`**：WS 协议不回调 `Protocol::OnConnected`（只有 MQTT 调），
   断线时挂上的「无法连接服务」错误会一直留在屏幕上、待机看板也不回来。


刷之前记得先整片备份：`esptool read-flash 0x0 0x1000000 backup.bin`
（2026-11-26 的备份在 `D:\esp\flash-backup\lichuang-s3-2026-11-26.bin`）。

## 多唤醒词补丁（D44）

上游一个 `CONFIG_CUSTOM_WAKE_WORD` 只放得下一个唤醒词，但固件运行时的
`CustomWakeWord::Initialize` 本来就按 `index.json` 里的 `commands` 数组逐条
`esp_mn_commands_add`，**支持多个**。缺的只是构建期：`scripts/build_default_assets.py`
把它写死成一条。

这个补丁让构建脚本按逗号拆：

```text
CONFIG_CUSTOM_WAKE_WORD="xiao ma,xiao ma xiao ma,ni hao xiao ma,xiao niu ma"
CONFIG_CUSTOM_WAKE_WORD_DISPLAY="小马,小马小马,你好小马,小牛马"
```

→ `generated_assets.bin` 的 `index.json` 里变成 4 条 `{"command","text","action":"wake"}`，
设备喊中哪条就把哪条的 `text` 当唤醒词发给服务端。

注意：它只改构建脚本，**不碰固件 C 代码**，所以不用重新验证整机行为；但多一个词就多
一份误触发概率，阈值（`CONFIG_CUSTOM_WAKE_WORD_THRESHOLD`，默认 20）要真机调。


## 待机看板补丁（D85）

`dashboard.patch` 把待机屏从「一个机器人图标」改成一块暖米色小看板：

```
 09:58                       11月28日 周六
                              农历十月十四
                                还有 1 件
 ────────────────────────────────────────
            阴 6℃ · 体感 1°
         西北风 6级 · 6° / 1°

 取快递                          逾期 3 天
 交电费                          今天 09:00
```

它**在 keepalive 补丁之后**应用，顺序别反：

```bash
git checkout 92d400d
git apply /path/to/keepalive.patch
git apply /path/to/dashboard.patch
```

然后 `idf.py menuconfig` → `Xiaoma Dashboard (D85)`：

- `XIAOMA_DASHBOARD_URL`：`http://<PC-IP>:8208/api/display`，留空则整个功能关闭
- `XIAOMA_DASHBOARD_TOKEN`：小马 `.env` 里的 `DISPLAY_TOKEN`（不是 `API_TOKEN`）

时间想用 46px：`Component config → LVGL → Font usage → Montserrat 46` 打开；不开也能编，
时间退回 20px 正文字体。补丁只改标准 LCD 界面（本板 `CONFIG_USE_EMOTE_MESSAGE_STYLE`
没开），emote 表情模式不在范围内。配色写死在 `lcd_display.cc` 的 `kStandby*` 常量里，
跟网页控制台那套暖米一致；聊天/提醒界面仍用上游主题。

**做自定义界面时别写死旧字体**：LVGL 样式里存的是 `lv_font_t*` 裸指针，开机后资产分区里的
20px 字体会替换主题字体，旧字体（内置 14px）随即释放。自定义 label 如果显式设了旧
`text_font`，下一次布局就会 dereference 悬空指针，表现为开机 `Guru Meditation
(InstrFetchProhibited)`，backtrace 落在 `lv_font_get_glyph_width`。让 label 继承屏幕字体，
或在 `SetTheme()` 里把字体重绑到新主题。

**HTTP 状态码要先收响应头**：`esp_http_client_open()` 之后直接 `esp_http_client_get_status_code()`
拿到的是 0（不是网络错误）；先 `esp_http_client_fetch_headers()`，再读状态码和 body。

## 现在的行为

- 上电/重启 → 自动建连 → 待机（屏幕表情，麦克风关）
- 说「你好小智」→ 正常对话；回答完 15 秒没声音 → 回待机，连接还在
- 任何时候有提醒 → 直接念（不用先唤醒）
- 说「再见」/ 按按键 / 服务器重启 / WiFi 抖动 → 5 秒后自己接回来，仍是待机
- 只有断电才不会自己回来（重新上电即恢复）
