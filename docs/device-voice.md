# 设备语音：小马自己接 ESP32（D96）

小智服务端（`infra/xiaozhi-server`）原本是设备语音的**整条管线**（WS、Opus、VAD、ASR、TTS、
提醒桥），常驻 3.0GB、镜像 10.8GB。产品化要 4GB 的 BOM 时这套装不下，所以按 D96 搬到了
小马这边——**2026-11-30 已切完并停掉那三个容器**，下面的内容描述的就是现在线上跑的这条链路，
`infra/xiaozhi-server/` 只留作回退。

**原则：服务端兼容固件，不重写固件。** ESP32 跑的仍是小智固件（仓库里只加了
待机保连和待机看板两个补丁），换服务端只是把 OTA 应答里的地址改指向小马。

## 协议（照 `scripts/xiaozhi_probe.py` 和上游实现抄的形状）

### 1. 设备开机：POST `/xiaozhi/ota/`

```http
POST /xiaozhi/ota/ HTTP/1.1
Device-Id: aa:bb:cc:dd:ee:ff
Client-Id: <uuid>
device-version: 1.6.2
Content-Type: application/json

{"application": {"version": "1.6.2"}, "board": {"type": "..."}}
```

```json
{
  "server_time": {"timestamp": 1795930820605, "timezone_offset": 480},
  "firmware": {"version": "1.6.2", "url": ""},
  "websocket": {"url": "ws://192.168.2.40:8208/xiaozhi/v1/", "token": "<DEVICE_TOKEN>"}
}
```

要点：

- `firmware.version` **回显设备自报的版本**、`url` 留空。乱填一个更高的版本，设备
  会去下载一个不存在的固件（真机上表现为开机卡在检查更新）。
- 地址默认按设备访问我们时的 `Host` 头拼，局域网直连不用配置；反代/Tailscale 场景
  用 `DEVICE_WS_URL` 覆盖。
- 设备从应答里拿到 `websocket.token`，不编进固件——这是 `DEVICE_TOKEN` 唯一的
  分发渠道。**GET 这条只回答「活着」，不回令牌。**

### 2. 连上来：`/xiaozhi/v1/`

鉴权：`?token=` 或 `Authorization: Bearer <DEVICE_TOKEN>`（两者都认，设备用后者）。

上行：设备先发一条 JSON `hello`，之后是**裸 Opus 包**（二进制帧），夹杂 JSON 事件。

```json
{"type": "hello", "version": 1, "transport": "websocket",
 "audio_params": {"format": "opus", "sample_rate": 16000,
                  "channels": 1, "frame_duration": 60},
 "features": {"mcp": true, "aec": true}}
```

服务端回 hello（**下行 24k**，和 Edge TTS 的输出一致）：

```json
{"type": "hello", "transport": "websocket", "session_id": "<hex>",
 "audio_params": {"format": "opus", "sample_rate": 24000,
                  "channels": 1, "frame_duration": 60}}
```

对话控制：

| 方向 | 消息 | 含义 |
|---|---|---|
| 设备→服务端 | `{"type":"listen","state":"detect","text":"小马"}` | **唤醒词**（固件 `SendWakeWordDetected`）：我醒了，后面紧跟 `start` |
| 设备→服务端 | `{"type":"listen","state":"start","mode":"realtime"}` | 开始收音（服务端丢掉上一轮）；`mode` 有 realtime / auto / manual |
| 设备→服务端 | `{"type":"listen","state":"stop"}` | 说完了。**这份固件里只有按键会触发它**（`StopListening()` 只被板级按键调用）；auto 模式并不自己判收尾 |
| 设备→服务端 | `{"type":"abort"}` | 打断：停止播放当前回复 |
| 服务端→设备 | `{"type":"stt","text":"...","session_id":"..."}` | 识别结果 |
| 服务端→设备 | `{"type":"llm","emotion":"neutral","text":"..."}` | 表情（可省） |
| 服务端→设备 | `{"type":"tts","state":"start"}` | 开始播报 |
| 服务端→设备 | `{"type":"tts","state":"sentence_start","text":"..."}` | 下一句字幕 |
| 服务端→设备 | 二进制帧 | 24k 单声道 Opus，60ms 一帧 |
| 服务端→设备 | `{"type":"tts","state":"stop"}` | 播报结束 |
| 服务端→设备 | `{"type":"session","state":"idle"}` | 安静够久，回待机（保留连接）；待机时也当心跳 |

### realtime 模式：谁说「说完了」

这块板开着 AEC，固件 `GetDefaultListeningMode()` 就直接返回 **realtime**：设备只管
一直上行，**从不发 `listen stop`**，由服务端判断换气停顿（上游小智服务端有自己的
VAD）。所以自建这边也必须有一个，否则用户说完只能干等 30 秒缓存上限。

`adapters/device_vad.py` 用 sherpa-onnx 的 silero VAD（2MB，和 ASR 模型一起下）：
说过话（≥250ms）之后连续静音 `DEVICE_VAD_SILENCE_MS`（默认 600ms）就收尾。一直
安静不算说完，所以唤醒后没人说话不会莫名其妙跑一轮；`IDLE_AFTER_VOICE_SECONDS`
到点照样下发 `session idle` 把麦克风关掉。没有 VAD 模型时退回「攒 8 秒先切一刀」。

### auto 模式（双击 BOOT 关掉 AEC 之后）

固件在 AEC 关掉时上报 `mode=auto`。原来文档和代码都以为「auto 由设备自己发
`listen stop`」——**真机上它从来不发**（`StopListening()` 在这份固件里只由按键调用，
`kListeningModeAutoStop` 没有内部的 VAD 收尾）。2026-12-01 真机表现为：唤醒后能应一声
「在呢」，但后面说什么都不识别，15 秒后回待机。

所以 **VAD 两种模式都跑**，「说完了」一律由服务端判。设备真发 `stop` 时照收，但那一轮
已经起过就不要再起一次（会把正在说的回复取消掉，或者空跑一句「没听清」）。

另一个副作用要知道：**auto 模式下播报期间设备不上行**（固件在「说话中」且非 realtime
时 `EnableVoiceProcessing(false)`，麦克风关掉）。所以**只有开着 AEC（realtime）才可能
打断**；关掉 AEC 时喊「停」是物理上收不到，只能用 BOOT 键停。

### 打断（喊停）

播报中用户喊「停」要能立刻停住（实测一声「停」约 0.2 秒）。做法不是「VAD 听到声音
就停」——扬声器漏一点音 VAD 也会有反应，那样设备会自己打断自己。真正的判据是
**识别结果**：

1. 播报期间第二个 VAD 实例一直在跑（`barge_in`），**等这一声说完整**（400ms）或者
   用户已经安静下来（≥240ms）就把最近 2.2 秒送去识别；这个实例的 silero 门槛是
   **0.35**（收尾那个 0.5）——播报时扬声器在响，人声比平时小，0.5 会漏
   （2026-11-30 真机：喊几声声「停」都没进识别）。**200ms 就送是错的**：只截到半个
   音节，「停」被识成「行」（2026-12-01 真机，连喊三声才停）;
2. 识别文本命中「停 / 别说了 / 不用了 / 闭嘴 / 打住…」才打断（「别停」「不要停」除外）。
   单声「停」最不稳（整句合成时都会听成「平」），所以**很短的一声 + 只有一个字**时，
   「平/皮/听/亭/顶/行/挺/定」也算喊停（`_is_short_stop`），长句子里不算；
3. 打断 = 取消这一轮 + 下发 `tts stop`；`_speak` 每发一个包都检查 `_interrupt`，
   立刻停止继续下发。之后静默 0.8 秒（`BARGE_IN_IGNORE_SECONDS`），把「停」的尾音和
   `tts stop` 前后的回声丢掉——不清的话设备会立刻把「停」当成新问题再答一次。

没有 ASR 就不做打断（宁可不打断，也别误停）。`✋ 播报中听到：停（420ms）` 这条日志
把检测到的语音时长也打出来了：没触发打断时，分得清是「没听见人说话」还是
「听见了但没识别成『停』」。播报期间的上行音频照旧攒着——唤醒应答之后用户常常接着
说下一句，那一句还是要听的；一轮结束时 `_after_turn` 会清掉。

### 待机心跳

固件 `Protocol::IsTimeout()` 是「距上次收到服务端数据 > **120 秒**」就判通道超时。
待机时我们一句话不说，于是隔两分钟再喊唤醒词，设备会先重连——而且这条重连路径上
**会丢掉唤醒词文本**（没有 `>> 小马`，服务端也就没回「在呢」）。所以待机时每 60 秒
发一条 `session idle`（空闲态收到它不改状态），把那个时间戳刷掉。链路刚有动静
30 秒内不发，别打断正在说话的人。

### 远程看真机（设备插在服务器上）

设备插在服务器的 USB 口上时是 `/dev/ttyACM0`（`/dev/serial/by-id/` 里能按 MAC 认出来），
用 `scripts/device_serial.py` 就能从任何地方看它的串口：

```bash
python3 scripts/device_serial.py --port /dev/ttyACM0 --seconds 30 \
    --grep 'Application:,StateMachine,Wake'
```

服务器上要让 `xiaoma` 能读串口：`sudo usermod -aG dialout xiaoma`（重新登录生效），
或者临时 `echo '<口令>' | sudo -S python3 scripts/device_serial.py ...`。
Windows 本地就是 `--port COM3`。脚本只读不写，不会打扰正在跑的连接。

### 提醒怎么到设备

设备连在这条 WS 上时，提醒**不再绕小智桥**：`server.device_sessions` 登记在线会话，
`_notify` 先调 `DeviceSession.speak_reminder()`（打断当前一轮 → 念完），网页和手机推送
照常同时发（D91）。`_has_receivers` 与 `_scan_once` 都把它算成「有人在收」，否则提醒
会被标成已送达、实际谁都没听见。

**念完不马上回待机**（2026-11-30 真机）：以前播完就发 `session idle`，设备切回待机、
麦克风关了，用户还没来得及说「办完了」。现在聆听态留着，15 秒没人说话由待机计时收尾
（设备本来就是这个规则），耗电不变——「办完了 / 扔了」直接接在提醒后面说，不用重新唤醒。

**提醒播完之后要接着处理**（2026-11-30）：`_notify` 把任务/物品的 `id`（和标题/名字）
一起交给 `speak_reminder`，会话记下「刚播的是哪条」；下一轮对话把它当
`process_text(task_id=…, item_id=…)` 传进去，用户说「完成了 / 挪明天」或
「扔了 / 喝完了」就直接落到那条，不用先 `task_list` / `item_list`，也不会挑错。
绑定和网页点通知一致 **10 分钟**过期（`REMINDER_BIND_SECONDS`），这一轮 `action`
是 complete/cancel/delete 就立刻解绑；没有 id 的播报（门锁这类设备事件）会清掉
旧绑定。物品的删除工具只认全名，所以物品提示里给的是名字——删除仍走确认，
绑错一句也删不掉东西。

播报期间设备照样上行（realtime），那些帧是我们自己的回声：一律丢掉，一轮结束清帧
并重置 VAD——不清的话下一轮会拿回声当用户的话（真机上连着答了三遍「。」）。

## 现在的实现状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| ① | OTA 应答、握手、`listen`/`abort`、stt/llm/tts 事件 | **已落地**（`adapters/device_ws.py`、`server.py`） |
| ② | 识别：libopus 解码 + sherpa-onnx SenseVoice int8 + silero VAD 收尾 | **已落地**（`adapters/opus_codec.py`、`adapters/device_asr.py`、`adapters/device_vad.py`） |
| ③ | 出声：edge-tts → ffmpeg 转 Ogg/Opus（24k/60ms）逐句下发，**边合成边转** | **已落地**（`adapters/device_audio.py`） |
| ④ | 设备能力：唤醒词文本、结束会话（`handle_exit_intent`）、声纹认人、MCP 透传（拍照/音量） | **已落地**（2026-11-30） |

阶段④ 的四件：

- **唤醒词文本**：设备醒来后先把命中的词发上来（`小马` / `小马小马` / …）。这是
  「我在听」的信号，不能当命令丢给模型，否则它要回答「谁是小马」。现在比对
  `DEVICE_WAKE_WORDS`（忽略标点），命中就回一句 `DEVICE_WAKE_ACK`，不进 agent。
- **结束会话**：设备入口自己给模型一个 `handle_exit_intent` 工具（schema 在
  `server.py` 的 `_DEVICE_EXIT_TOOL`）。模型调用时念完 `say_goodbye` 再下发
  `{"type":"session","state":"idle"}` —— **不关连接**：待机保连是我们自己的补丁
  换来的，关掉反而要等 5 秒重连，这段时间提醒会落到网页/推送。
- **声纹认人**（见下一节）。
- **MCP 透传**（见下下节）。

### 声纹（谁在说话）

用 sherpa-onnx 的 CAM++ 中文模型（`$DATA_DIR/models/speaker.onnx`，28MB，和 ASR/VAD
同一个运行时）。增删改查在 `domain/speakers.py`：**只存名字 + 192 维 embedding，不存
原始录音**（录音是可冒充的素材，embedding 反推不出原声）。

判据是余弦相似度：最高分 ≥ `DEVICE_SPEAKER_THRESHOLD`（默认 0.65）**且**比第二名高出
0.05 才认。**认不出比叫错人好**——认错一次比不认伤得多。认出后只做两件事：称呼，
以及参考 `用户/<名字>` 的画像（`Assistant.process_text(..., speaker=...)` 注入一条
system 提示，不进会话历史）。**声纹不作凭据、不参与鉴权**（D88）：认错顶多叫错名字，
不能因为它放行任何写操作；也不许拿它当户号/地址这类事实的依据。

登记有两条路：

- **设备上当场说**：「记住我的声音，我叫爸爸」→ 模型调 `speaker_enroll`（schema 在
  `server.py` 的 `_DEVICE_SPEAKER_TOOL`）→ 会话层用**这一轮**的录音提 embedding 落库。
  这一句本身不进对话内容判断。
- **预先录**（改阈值/换模型时也用它）：

```bash
# 16k 单声道 wav（m4a 先转：ffmpeg -i x.m4a -ac 1 -ar 16000 -sample_fmt s16 x.wav）
docker exec xiaoma python3 /app/scripts/enroll_speaker.py --name 爸爸 --wav /data/work/dad.wav
docker exec xiaoma python3 /app/scripts/enroll_speaker.py --list
```

脚本会顺手做一次自比对（自己跟自己的余弦），对不上说明模型或录音有问题，别等真机
才发现。少于 1 秒的音频算不出稳定声纹，会直接拒绝。

日常核对和删除在网页「设置 → 谁的声音」（`GET /api/speakers` /
`DELETE /api/speakers/{name}`）：看得出登记了谁、什么时候更新的、阈值多少。重录仍
回设备上说一句——网页不提供「上传一段音频」的口子，少一条能伪造身份的路；这套接口
也只服务默认空间（设备语音入口本来只跑默认空间）。

实测（2026-11-30，同一个人 13.6 秒录音切两半）：前半/后半余弦 **0.861**，整段 vs 前半
**0.974**。远场收音会偏低，真机上叫错/认不出先看阈值，一次挪 0.03，别大改。

### 设备工具（MCP 透传）

设备在 hello 里报 `features.mcp`，我们就用同一条 WebSocket 上的 `type=mcp` 消息
（裸 JSON-RPC 2.0）和它对话：

1. `initialize`（旧版 2024-11-05）：顺带把看图地址交给它——
   `capabilities.vision = {url: http(s)://<设备访问到的地址>/xiaozhi/vision/, token: DEVICE_TOKEN}`。
   **地址取 OTA 那次的 Host（带端口）**，不是 WS 的 Host：固件的 WebSocket 客户端发
   `Host: 192.168.2.40`（不带端口），照它拼会变成 80 端口，设备报 "Failed to upload
   photo"、我们这侧一条请求都看不到（2026-11-30 真机踩到）。OTA 看到的值落在
   `DATA_DIR/device_public.json`，重启后设备不重新 OTA 也不会坏。
2. `tools/list`：拿 `self.camera.take_photo`、`self.audio_speaker.set_volume`、
   `self.get_device_status` 这些。名字里的点换成下划线（`self.camera.take_photo` →
   `self_camera_take_photo`）才符合 OpenAI 的 function name，调用时再换回设备的原名。
3. 模型调用时 `tools/call` 发给设备，**同步等它回**（`DEVICE_TOOL_TIMEOUT_SECONDS`，
   默认 45 秒：拍照要抓取+编码+上传+视觉，网关忙时 7–10 秒），结果作为普通工具返回
   回到这一轮，**由模型自己组织回答**——不是把设备原文念出来。设备回错误时也一样
   交回（「错误：Failed to capture photo」），让模型说没拍到。

拍照是设备自己把 JPEG `POST` 到我们的 `/xiaozhi/vision/`（`Authorization: Bearer
DEVICE_TOKEN`，带 `Device-Id` 头），我们把图转成 data URL 交给 `describe_image`，
**响应体是那个回答的 JSON 字符串**——设备会把它原样嵌进 MCP 应答，回纯文本会让
JSON-RPC 变成畸形 JSON。照片不落盘、不进记忆，日志不打内容（D48）。

几个真机上容易踩的点：

- **清单/执行都在会话层**（`adapters/device_ws.py`），`assistant` 只多两个参数：
  `device_execute`（同步执行函数）和 `device_tool_names`（哪些工具归设备执行）。
  执行发生在 worker 线程里，用 `run_coroutine_threadsafe` 回到事件循环发 ws 请求。
- **两个工具不给模型**（`HIDDEN_DEVICE_TOOLS`）：`self.system.reconfigure_wifi`
  （一句话听错就把设备切进配网、这条连接直接没了）和 `self.set_press_to_talk`
  （改掉用户的操作习惯）。这两件得用户自己动手。
- 清单是异步拿的：没拿到之前只是没有设备工具，**对话不受影响**；设备不回就当没这个能力。
- 端点 `/xiaozhi/vision/` 由 `DEVICE_TOKEN` 把关：这条能直接让视觉模型跑起来，
  和 `/v1`、`/xiaozhi/ota/` 一个原则，不能默认对外。

阶段③ 的实现选择（走过弯路，别改）：

- **编码用 ffmpeg，不用 ctypes 调 libopus**。手写 ctypes 编码器 2026-11-29 在真机上
  连挂两次：输出缓冲区按 `c_char_p` 传会丢结果，`handle` 不按 `c_void_p` 传会被截成
  32 位、直接段错误把服务打挂（容器 `restart: unless-stopped` 自己拉回来了）。
  `ffmpeg -c:a libopus -b:a 24k -ar 24000 -ac 1 -frame_duration 60 -f ogg` 一条命令就够。
- **解码仍用 ctypes**（`opus_codec.OpusDecoder`）：那条路走的是 `c_void_p` +
  `POINTER(c_int16)`，签名都对，实测稳。
- **边合成边转码**（2026-11-30）：原来是「整句 mp3 收完再一起转」，首包要等整句
  合成（一句话 1 秒以上）。现在 edge-tts 的块直接写进 ffmpeg 的 stdin，ffmpeg 出一页
  Ogg 就拆一包发一包，`adapters/opus_codec.py` 的 `OggPacketReader` 负责增量拆页。
  **`-page_duration` 必须调小**：ffmpeg 默认攒满 1 秒音频才写一页，那一秒就是白等的
  首包延迟，现在设 120ms（两帧），页头开销约 6%。
  实测（本机，edge-tts 首字节平均 1.43s）管道只多加 **0.09s**（最大 0.17s）就出第一个
  Opus 包；改造前这段时间等于「剩余整句的合成时间」（0.6–1.2s）。
  剩下的等待全在 edge-tts 自己身上，要再快只能换流式 TTS（CosyVoice/火山）。

实测（Xeon E-2224，容器里，2026-11-29）：

```
合成+转码一句话（4.0 秒音频）  1.72s，67 个 Opus 包 ≈ 9.8KB
回放自检：Opus → 解回 16k → 再识别
  原句     「明天下午三点提醒你交电费，别忘了。」
  回放识别 「明天下午3点提醒你交电费，别忘了。」   ← 内容一致
探针一次四句回答              下行 56868 字节（约 4.7 秒音频），首句 8.9s、完成 19.3s
打断（abort）                 停止后只剩已进内核缓冲的几帧（<0.5s），随后 tts stop
容器 anon                     386 MB（识别模型在位）
```

**首句 8.9s / 完成 19.3s 不是音频的锅**：LLM 两轮（工具+回答）就要 5–9s，四句话
edge-tts 串行合成又是 2–3s 一句。句子级预合成已经落地（`AUDIO_PREFETCH`，下一句在
上一句播放时合成）；2026-11-30 又加了**流式播报**（B 方案）：只对「这一轮确定没有
写入」的最终回答边生成边合成，第一轮不流（模型可能边说边调写工具）。模型没流时
退回整段播报，多句预合成照旧。要关：`DEVICE_STREAM_REPLY=0`。

阶段② 的模型在数据卷上（不进镜像）：

```bash
docker exec xiaoma python3 /app/scripts/fetch_asr_model.py   # 228MB，1GB 的包只取 int8
```

缺模型或镜像里没有 `libopus0` 时，入口照样握手，但**只回一条空 stt、不说话**——
启动日志会写清是缺哪一样（`🗣 设备语音入口：已启用但听不到……`）。

实测（Xeon E-2224，2026-11-29）：int8 模型 228MB、载入后常驻 **413MB**、4 秒音频
**0.11s**（RTF 0.027）；同一个模型走 PyTorch/FunASR 是 3.2GB、0.20s。
容器里真跑的观感（探针 → 真语音 → 真模型）：

```
第一次「我有哪些提醒」   识别 1090 ms（含载模型）
之后「今天天气怎么样」   识别  101 ms
之后「冰箱里还有几个鸡蛋」 识别  120 ms
容器 anon：80 MB（未载模型）→ 389 MB（载入后）
```

阶段 ① 的验证方式（不需要真机）：

```bash
# 服务器上，DEVICE_TOKEN 配好之后
python scripts/xiaozhi_probe.py --token "$DEVICE_TOKEN" \
    --ws ws://127.0.0.1:8208/xiaozhi/v1/ "明天提醒我交电费"
```

探针会合成一句人话（`/api/tts` + ffmpeg 转 Opus）、按协议推上去、打印识别文本、
首句时间和下行的字节数。阶段②之后这条路径就是**真识别**了；`DEVICE_STUB_TEXT`
只在想单独验协议（跳过识别）时设置——设了它，识别就不跑。

> 探针跑的是真 `Assistant`：问句会被真正执行（写库、改任务都算数）。验链路请用
> 只读问句（「我有哪些提醒」「今天天气怎么样」），别拿它在生产库上造数据。

> 改完 `.env` 要用 `docker compose up -d --force-recreate xiaoma`：`docker restart`
> 不会重新读 `env_file`，新加的变量进不去（2026-11-29 踩到，表现为 OTA 一直 503）。

## 真机验收（2026-11-30 晚，家里人在场）

跑了一个多小时，逐项对着 `docs/device-lichuang-s3.md` 的清单。过的：

| 项 | 结果 |
|---|---|
| 唤醒 | 待机态连叫 5 次，5 次都 `listen detect 文本=小马`（每次间隔 ~18 秒等它回待机） |
| 一轮对话 | 「今天有什么提醒」识别准确，两件都报（取快递逾期 5 天、交电费逾期 1 天） |
| 多轮 | 「那明天呢」不重新唤醒 |
| 打断 | 喊「停」→ `播报中听到：停（240ms）` → 立刻 `打断播报` |
| 声纹 | 现场重录后 0.78 / 0.87，认成「峰哥」；同一句短话会掉到 0.63 不认（认不出比叫错好） |
| 拍照 | 问完到工具结果 ~8 秒（抓拍+上传+视觉），回答「桌面上有一个键盘和一个白色的鼠标」 |
| 提醒 | 主动念完后**不用唤醒**直接说「办完了」，落成 `task_complete #37`，没反问是哪条 |
| 重连 | 容器重启、设备断电重启都自己连回来（OTA 重拿地址） |
| 结束会话 | 「再见」→ 念告别 → 回待机，没再误改任务 |

验收过程中改掉的五个真问题（都是「说得不对」，不是「说得不够好」）：

1. **「再见」被当成「把电费顺延到明天」**：上一句问了「要不要顺延」，模型把「再见」
   当同意，`task_postpone` 真写了。护栏原来在「原话没日期」时默认 `days=1`——现在
   既没日期、也没有「改到/挪/延后/往后/放着」这类说法就拦下不执行（`has_postpone_hint`）。
2. **问「今天有什么提醒」只报软提醒那一条**：逾期的准点提醒不在注入的上下文里，模型
   只能说「就一件」。现在「今天的事」把「已提醒过、还没办」的也列出来并标明；问到
   就都要算上。
3. **回答里的 `**取快递**` 被念成「星号」**：新增 `agent/speech.py` 的 `plain_text`，
   语音和字幕都过一遍（网页仍渲染 Markdown）。
4. **喊「停」没反应**：播报时扬声器在响，人声被压小，0.5 的 VAD 门槛够不着；打断那个
   实例降到 0.35、窗口 200ms、音频 2.2 秒。
5. **唤醒后应答重复、吃掉下一句开头**：detect 答过「在呢」，紧接着那声「小马」又被
   切成一整轮、再答一遍，「小马，今天有什么提醒」只剩「有什么提醒？」。5 秒内不重复答。

以及两个只在真机上才看得见的小事：提醒念完立刻回待机会让「办完了」说不出口（现在留
15 秒话口）；拍照地址不能用 WS 的 Host（不带端口，见上面）。

**不用等真机的回归**：`scripts/device_soft_test.py` 用合成语音走同一套链路，五个场景
（识别+首包、唤醒应答、多终端抢答、播报中喊停、结束会话）都带断言，只读不写库。打断那条会先量
「不打断完整念多久」再对比——2026-12-01 实测 1.2s vs 17.1s，只看「几秒内收到 stop」
会把自然说完误判成打断成功。改完设备链路先跑它，再去动真机。

### 不想等真机：整链软测试

`scripts/device_soft_test.py` 用合成语音当设备，走服务器上的真实链路，五个场景都只读：

| 场景 | 断言 | 2026-12-01 实测 |
|---|---|---|
| 识别 + 回答 + 首包 | 识别出「提醒」、有句子、有音频、首包 < 15s | 首包 3.6s，4 句 |
| 唤醒应答 | detect「小马」→ 有应答、不应产生 stt | 「在呢，你说。」1.1s |
| 多终端抢答 | 两台同时 detect，恰好一台应答；输的那台再说一句也不接、回待机（D100） | A 应答、B 静默并回待机（本机验过） |
| 播报中喊停 | 先量不打断要念多久，再打断，要明显更早停 | 1.2s vs 17.1s |
| 结束会话 | 「我睡了」→ 有告别 + `session idle` | 晚安 + 回待机 |

```bash
docker exec -e PYTHONPATH=/app xiaoma python3 /app/scripts/device_soft_test.py \
    --ws ws://127.0.0.1:8000/xiaozhi/v1/ --api http://127.0.0.1:8000
```

打断那条**不能只看「几秒内收到 stop」**：答案本来就可能在那时自然说完。脚本会先跑一遍
不打断的完整时长（17 秒），要求打断后小于它的 70%。

## 切过去之前必须过的判据

> **2026-11-29 晚已切真机**（固件 OTA 指到 `:8208`），**2026-11-30 三个小智容器已停**。
> 下面六条里已过的：识别与首句延迟（真机一轮「今天天气怎么样」：说完到首句 ~9 秒，
> 和小智时期相当）、提醒全部播报且念完回待机、唤醒后没人说话 13 秒回待机、OTA 正常应答、
> 播报中喊「停」（服务端判「停」后立刻 `tts stop`）。声纹与 MCP 透传的代码在
> 2026-11-30 落地（单测覆盖），真机验收等家里人回来。
> 还没验：连续 24 小时、相机 tool_calls（MCP 透传已实现，待真机）。
> **出声首包（2026-11-30，服务器容器实测 6 次）**：edge-tts 首字节平均 1.22 秒，
> 管道再加 0.12 秒（最大 0.18）就出第一个 Opus 包——改造前这段时间等于「剩余整句的合成」。
> 回退不重刷固件：`docker start xiaozhi-esp32-server voiceprint-api voiceprint-mysql`，
> 再把服务器 `.env` 的 `DEVICE_WS_URL` 指回 `ws://192.168.2.40:8400/xiaozhi/v1/` 并重建容器。

1. 10 句固定音频，识别文本与小智那套（SenseVoice）一致 ≥ 9/10
2. 说完到第一个下行音频包 ≤ 现在的 1.1 倍
3. 20 条提醒全部播报，且念完回待机
4. 播报中喊「停」，500ms 内停住
5. 连续 24 小时：内存不涨、不断连
6. 相机 tool_calls、退出会话、OTA 三个边角不退化

回退：设备从 OTA 应答里拿 ws 地址，把 `.env` 的 `DEVICE_WS_URL` 指回小智（8403）就回去了，
不需要重刷固件。
