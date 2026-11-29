# 设备语音：小马自己接 ESP32（D96）

小智服务端现在是设备语音的**整条管线**（WS、Opus、VAD、ASR、TTS、提醒桥），
常驻 3.0GB、镜像 10.8GB。产品化要 4GB 的 BOM 时这套装不下，所以按 D96 逐步搬到
小马这边。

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
| 设备→服务端 | `{"type":"listen","state":"start"}` | 开始收音（服务端丢掉上一轮） |
| 设备→服务端 | `{"type":"listen","state":"stop"}` | 说完了，开始处理 |
| 设备→服务端 | `{"type":"listen","state":"detect"}` | 设备侧 VAD 判「说完了」 |
| 设备→服务端 | `{"type":"abort"}` | 打断：停止播放当前回复 |
| 服务端→设备 | `{"type":"stt","text":"...","session_id":"..."}` | 识别结果 |
| 服务端→设备 | `{"type":"llm","emotion":"neutral","text":"..."}` | 表情（可省） |
| 服务端→设备 | `{"type":"tts","state":"start"}` | 开始播报 |
| 服务端→设备 | `{"type":"tts","state":"sentence_start","text":"..."}` | 下一句字幕 |
| 服务端→设备 | 二进制帧 | 24k 单声道 Opus，60ms 一帧 |
| 服务端→设备 | `{"type":"tts","state":"stop"}` | 播报结束 |
| 服务端→设备 | `{"type":"session","state":"idle"}` | 安静够久，回待机（保留连接） |

## 现在的实现状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| ① | OTA 应答、握手、`listen`/`abort`、stt/llm/tts 事件（无音频） | **已落地**（`adapters/device_ws.py`、`server.py`） |
| ② | 识别：libopus 解码 + sherpa-onnx SenseVoice int8 | **已落地**（`adapters/opus_codec.py`、`adapters/device_asr.py`） |
| ③ | 出声：TTS → 24k Opus 帧 | 未做 |
| ④ | 设备能力：MCP 工具透传（拍照、退出会话）、声纹透传、唤醒词文本处理 | 未做 |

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

## 切过去之前必须过的判据

1. 10 句固定音频，识别文本与现在（小智 + FunASR）一致 ≥ 9/10
2. 说完到第一个下行音频包 ≤ 现在的 1.1 倍
3. 20 条提醒全部播报，且念完回待机
4. 播报中喊「停」，500ms 内停住
5. 连续 24 小时：内存不涨、不断连
6. 相机 tool_calls、退出会话、OTA 三个边角不退化

回退：设备从 OTA 应答里拿 ws 地址，把 OTA 地址指回小智（8403）就回去了，
不需要重刷固件。
