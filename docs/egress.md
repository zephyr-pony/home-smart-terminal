# 出站流量：小马会连哪些地方（D161）

「数据不出门」的准确说法是**「数据不上传，问题要上云」**。语音识别、VAD、声纹、
数据库、提醒全在本机；只有「组织回答」这一步要把问题文本发给 LLM。这份文档把
**实际会出网的每一处**列清楚，方便自己核对或做系统级限制。

> 应用层的「我不发」没人信。要证明，要么断网看它还能不能识别/提醒/查库，
> 要么在系统层（nftables / 路由器）拦住，然后看数据账本里的出站次数。

## 一、运行时会出网的清单

| 组件 | 目标 | 什么时候发 | 能不能关 |
|---|---|---|---|
| LLM | `LLM_BASE_URL` 的域名 | 每轮对话、看图、提醒措辞、子任务 | 关掉就没有回答；可指到内网模型 |
| edge TTS | 微软 edge-tts 端点（由库决定，`speech.platform.bing.com` 等） | 合成语音，`TTS_BACKEND=edge` 或 `local` 兜底时 | `TTS_BACKEND=offline` 完全不碰 |
| 天气 | `api.open-meteo.com`、`geocoding-api.open-meteo.com` | 看板/天气问答 | 不配城市就不查；断网整块隐藏 |
| 上网搜 | `cn.bing.com`、`html.duckduckgo.com`、`www.baidu.com`、`www.googleapis.com`（CSE） | 模型判断需要查资料时 | 不注册工具做不到；系统层可拦 |
| 抓网页 | **任意 http(s)**（`web_fetch`） | 模型要看某个页面原文 | 同上；它天然是「任意地址」 |
| 高德 | `restapi.amap.com` | 公交/换乘/限行算路 | 不配 `AMAP_KEY` 就不注册 |
| 极数本源 | `v1.apizero.cn` | 快递/油价/药品/台风/空气/条码/到站 | 不配 `APIZERO_KEY` 就不注册 |
| Home Assistant | `HOME_URL`（通常局域网） | 设备事件、设备状态 | 不配 `HOME_TOKEN` 不启用 |
| Web Push | 浏览器厂商的推送端点 | 提醒推送到手机 | 关掉推送订阅即可 |
| 设备语音 | 局域网 `ws://<host>:8208` | 上行音频/下行音频 | 不出网 |
| 更新（部署/固件） | GitHub / 模型镜像 | 手动部署、下模型时 | 不升级就不发生 |

几点说明：

- **原始录音、声纹 embedding、数据库、照片不出网**。照片只在内存里用一次。
- 语音识别（sherpa-onnx）、VAD（silero）、声纹（CAM++）、TTS（本地 VITS）
  都在本机跑，断网仍然可用（`TTS_BACKEND=offline`）。
- 网关如果要求把 key 放在 query 里，`usage.jsonl` 也**只记域名**，不记路径和参数。

## 二、系统层怎么拦

Linux 上最小可用的一套（**先看规则再生产，别直接粘**）：

```bash
# 只允许 DNS、本机回环、已建立连接，以及指定域名的 443
# 注意：域名解析出的 IP 会变，规则要跟着刷新（下面给了取 IP 的办法）
nft add table inet xiaoma
nft add chain inet xiaoma out '{ type filter hook output priority 0; policy drop; }'
nft add rule inet xiaoma out oif lo accept
nft add rule inet xiaoma out ct state established,related accept
nft add rule inet xiaoma out udp dport 53 accept
for ip in $(getent ahostsv4 api.deepseek.com | awk '{print $1}' | sort -u); do
  nft add rule inet xiaoma out ip daddr $ip tcp dport 443 accept
done
```

代价与限制：

- `web_search` / `web_fetch` 是「任意地址」，要么一起放开 443，要么把这两个工具
  关掉（目前没有应用内开关）。
- 天气/高德/极数本源/推送各有域名，配了才用；没配的不用放进白名单。
- 出站白名单**不是沙箱**：它只限制网络，不限制本机文件。

## 三、应用内已有的两个开关

1. `TTS_BACKEND=offline`：语音合成完全不联网（设置页也有开关）。
2. `LOCAL_ROUTER_ENABLED`：第一轮工具决策交给内网 2B，不走云端（默认关）。

## 四、怎么自己验证

```bash
# 这次启动以来向外发了几次、发给谁（只有域名，没有内容）
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8208/api/ledger

# 系统层规则
sudo nft list ruleset

# 当前连接（看有哪些出站 TCP）
ss -tnp | grep -v 127.0.0.1
```

断网实验：拔掉外网只留局域网，然后依次试「小马，记一下酸奶下周过期」「今天有什么提醒」
「牛奶还有几天过期」——这三件不依赖外网；问天气、问新闻会失败，这是预期行为。

## 五、还没定的

`web_fetch` 需要任意地址，和「出站白名单」天然冲突。两个选项：

- **A（默认）**：允许任意 443，白名单只在整机出厂时按「常用域名」收窄，接受
  「模型理论上能访问任意网站」这个事实；
- **B（更严）**：新增一个总开关关掉 `web_search` / `web_fetch`，之后只能查本机和
  已配置的第三方接口。

这条留给产品决定，见 `docs/ROADMAP.md` 的 D161。
