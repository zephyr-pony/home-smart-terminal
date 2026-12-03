"""设备链路软测试：不开真机，用合成语音把整条链跑一遍（有断言）。

和 `scripts/xiaozhi_probe.py` 的分工：探针是「人工看一眼」，这里是**回归**——
改完设备链路跑一遍就知道有没有坏。五个场景都不写业务库（只问、不听、不记）：

    0. 临时登记合成音色   见下（D110：未登记的声音默认不回答）
    1. 识别 + 回答 + 首包   问「今天有什么提醒」
    2. 唤醒应答             detect 文本=小马，应该回一句「在呢」
    3. 多终端抢答           两台同时 detect，只能有一台应答（D100）
    4. 播报中喊停           播报中发一段「停」，应该在几秒内停住
    5. 结束会话             「我睡了」→ 告别 + session idle

为什么先登记：`DEVICE_UNKNOWN_SPEAKER=ignore`（默认）时，没认出声纹的一轮会被
静默丢掉。合成语音是 edge-tts 的固定音色，跟家里人不一样，所以脚本先让它说
「记住我的声音，我叫软测试」把这个音色临时登记上，跑完再删掉——否则除了唤醒
应答，后面的场景都会「没有回答」。

用法（容器里最省事：ffmpeg、令牌、模型都在）：

    docker exec -e PYTHONPATH=/app xiaoma python3 /app/scripts/device_soft_test.py \
        --ws ws://127.0.0.1:8000/xiaozhi/v1/ --api http://127.0.0.1:8000

    # 只跑一个场景：--only 打断
    # 本机：python scripts/device_soft_test.py --ws ws://127.0.0.1:8208/xiaozhi/v1/

两个令牌别混：`API_TOKEN` 进 `/api/tts`（合成「用户说的话」），
`DEVICE_TOKEN` 是这个 WebSocket 的鉴权，都从环境变量取。

注意：这些对话会写进 `dialogue.db`（服务端统一记录），但都是安排类指令，
夜间画像提炼不会把它们当偏好；7 天后自动清掉。
"""
import argparse
import asyncio
import contextlib
import json
import os
import sys
import time

import requests
import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xiaozhi_probe import (  # noqa: E402
    FRAME_MS, SAMPLE_RATE, synth_user_audio,
)

# 每个场景一个新设备号：服务端按 device-id 分会话上下文，别互相串
DEVICE_IDS = {
    "登记": "aa:bb:cc:dd:ee:00",
    "识别": "aa:bb:cc:dd:ee:01",
    "唤醒": "aa:bb:cc:dd:ee:02",
    "打断": "aa:bb:cc:dd:ee:03",
    "结束": "aa:bb:cc:dd:ee:04",
    "抢答A": "aa:bb:cc:dd:ee:05",
    "抢答B": "aa:bb:cc:dd:ee:06",
}
# 临时登记的合成音色名字：跑完删掉，别在声纹库里留下一个 edge-tts 的声音
PROBE_SPEAKER = "软测试"

FAST_FIRST_AUDIO_SECONDS = 15   # 首包超过这个就算卡住（正常 3–8 秒）
INTERRUPT_SECONDS = 6           # 喊停后这么久还没停，算没打断
EXIT_SECONDS = 30
# 抢答窗口（服务端 WAKE_ARBITRATION_SECONDS=2s）过期再开测，别被上一个场景压住
ARBITRATION_SETTLE_SECONDS = 2.5


@contextlib.asynccontextmanager
async def device(ws_url, device_token, device_id):
    """连上去、握手，交出一个 (ws, session_id)。"""
    headers = {
        "device-id": device_id,
        "client-id": "soft-test",
        "protocol-version": "1",
    }
    if device_token:
        headers["authorization"] = "Bearer " + device_token
    try:
        cm = websockets.connect(ws_url, max_size=None, additional_headers=headers)
    except TypeError:  # websockets < 14
        cm = websockets.connect(ws_url, max_size=None, extra_headers=headers)
    async with cm as ws:
        await ws.send(json.dumps({
            "type": "hello",
            "version": 1,
            "transport": "websocket",
            "audio_params": {
                "format": "opus", "sample_rate": SAMPLE_RATE,
                "channels": 1, "frame_duration": FRAME_MS,
            },
        }))
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        yield ws, hello.get("session_id", "")


async def say(ws, session_id, packets):
    """按 manual 模式发一整句：start → N 包音频 → stop。"""
    await ws.send(json.dumps({
        "session_id": session_id, "type": "listen",
        "state": "start", "mode": "manual",
    }))
    for packet in packets:
        await ws.send(packet)
        await asyncio.sleep(FRAME_MS / 1000.0)
    await ws.send(json.dumps({
        "session_id": session_id, "type": "listen",
        "state": "stop", "mode": "manual",
    }))


async def next_event(ws, timeout):
    """等一条事件：("audio", 字节数) 或 ("json", dict)；超时返回 None。"""
    try:
        message = await asyncio.wait_for(ws.recv(), timeout=max(0.1, timeout))
    except asyncio.TimeoutError:
        return None
    if isinstance(message, bytes):
        return ("audio", len(message))
    return ("json", json.loads(message))


async def wait_tts_stop(ws, timeout):
    """读到 tts stop 为止，返回 (句子列表, 音频字节数, 首包秒数, 事件列表)。"""
    sentences, audio, first_audio, events = [], 0, None, []
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        event = await next_event(ws, timeout - (time.monotonic() - started))
        if event is None:
            break
        kind, payload = event
        if kind == "audio":
            audio += payload
            if first_audio is None:
                first_audio = time.monotonic() - started
            continue
        events.append(payload)
        if payload.get("type") == "tts":
            if payload.get("state") == "sentence_start":
                sentences.append(payload.get("text", ""))
            elif payload.get("state") == "stop":
                break
    return sentences, audio, first_audio, events


# ---------- 临时声纹（D110）----------

def _api(args, method, path, api_token):
    """调小马的 API（只用来核对/清理临时声纹）。"""
    response = requests.request(
        method, args.api.rstrip("/") + path,
        headers={"Authorization": "Bearer " + api_token}, timeout=30)
    response.raise_for_status()
    return response.json()


def _probe_speaker_state(args, api_token):
    """返回 (声纹是否启用, 临时名字在不在)。"""
    try:
        body = _api(args, "GET", "/api/speakers", api_token)
    except Exception as exc:  # 查不到就按「没启用」处理，别挡住测试
        print("提示：查不到声纹列表（%s）" % exc, file=sys.stderr)
        return False, False
    names = [row.get("name") for row in body.get("speakers") or []]
    return bool(body.get("enabled")), PROBE_SPEAKER in names


def _delete_probe_speaker(args, api_token):
    try:
        _api(args, "DELETE",
             "/api/speakers/" + requests.utils.quote(PROBE_SPEAKER), api_token)
        return True
    except Exception as exc:
        print("⚠️ 临时声纹没删掉（%s）：到网页「设置 → 谁的声音」删一下"
              % exc, file=sys.stderr)
        return False


async def enroll_probe(args, api_token):
    """用合成语音说「记住我的声音」，让服务端把这一轮的录音登记成临时声纹。"""
    packets = synth_user_audio(
        "记住我的声音，我叫%s" % PROBE_SPEAKER, args.api, api_token)
    async with device(args.ws, args.token, DEVICE_IDS["登记"]) as (ws, sid):
        await say(ws, sid, packets)
        await wait_tts_stop(ws, args.timeout)
    _, present = _probe_speaker_state(args, api_token)
    return present


# ---------- 场景 ----------

async def scenario_turn(args, api_token):
    """识别、回答、首包：问一句今天有什么事。"""
    packets = synth_user_audio("今天有什么提醒？", args.api, api_token)
    async with device(args.ws, args.token, DEVICE_IDS["识别"]) as (ws, sid):
        await say(ws, sid, packets)
        sentences, audio, first_audio, events = await wait_tts_stop(
            ws, args.timeout)
    heard = "".join(event.get("text", "") for event in events
                    if event.get("type") == "stt")
    problems = []
    if "提醒" not in heard:
        problems.append("识别结果不对：%r" % heard)
    if not sentences:
        problems.append("没有回答")
    if not audio:
        problems.append("没有下行音频")
    if first_audio is None or first_audio > FAST_FIRST_AUDIO_SECONDS:
        problems.append("首包 %.1fs 超过 %ds" % (first_audio or -1,
                                             FAST_FIRST_AUDIO_SECONDS))
    detail = "识别=%r 首包=%.1fs 句子=%d 音频=%d 字节" % (
        heard, first_audio or -1, len(sentences), audio)
    return not problems, detail + ("；" + "；".join(problems) if problems else "")


async def scenario_wake(args, api_token):
    """唤醒应答：detect 一句唤醒词，应该回一句短话，不调模型。"""
    async with device(args.ws, args.token, DEVICE_IDS["唤醒"]) as (ws, sid):
        await ws.send(json.dumps({
            "session_id": sid, "type": "listen",
            "state": "detect", "text": "小马",
        }))
        sentences, audio, first_audio, events = await wait_tts_stop(ws, 20)
    problems = []
    if not sentences:
        problems.append("没有应答")
    if not audio:
        problems.append("应答没有声音")
    if any(event.get("type") == "stt" for event in events):
        problems.append("唤醒词被当成了一轮对话（不该有 stt）")
    detail = "应答=%r 首包=%.1fs" % (
        " / ".join(sentences)[:40], first_audio or -1)
    return not problems, detail + ("；" + "；".join(problems) if problems else "")


async def scenario_arbitration(args, api_token):
    """两台同时听到唤醒词：只有一台应答，另一台连这一轮都不接（D100 抢答）。

    服务端只按「谁先报上来」判（2 秒窗口），不看音量/距离，所以断言就是这条。
    第二段再让输的那台「说一句」：它该被整轮丢掉并回待机，而不是悄悄答一遍。
    """
    # 上一个场景可能刚发过 detect：等抢答窗口过去，别把自己的场景压掉
    await asyncio.sleep(ARBITRATION_SETTLE_SECONDS)
    packets = synth_user_audio("今天有什么提醒？", args.api, api_token)

    async def collect(ws, seconds):
        """在固定窗口里收事件：返回 (说了哪几句, 有没有回待机)。"""
        sentences, idle = [], False
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            event = await next_event(ws, seconds - (time.monotonic() - started))
            if event is None:
                break
            if event[0] == "audio":
                continue
            payload = event[1]
            if payload.get("type") == "tts" and payload.get("state") == "sentence_start":
                sentences.append(payload.get("text", ""))
            elif payload.get("type") == "session" and payload.get("state") == "idle":
                idle = True
        return sentences, idle

    async with device(args.ws, args.token, DEVICE_IDS["抢答A"]) as (ws_a, sid_a), \
            device(args.ws, args.token, DEVICE_IDS["抢答B"]) as (ws_b, sid_b):
        detect = {"type": "listen", "state": "detect", "text": "小马"}
        await ws_a.send(json.dumps(dict(detect, session_id=sid_a)))
        await ws_b.send(json.dumps(dict(detect, session_id=sid_b)))
        # 应答很短（「在呢」），4 秒窗口足够；固定窗口是为了不把「应答的 stop」
        # 当成整段结束（后面还有真正的一轮）
        ack_a, ack_b = await asyncio.gather(
            collect(ws_a, 4), collect(ws_b, 4))

        answered = [name for name, (sentences, _idle) in
                    (("A", ack_a), ("B", ack_b)) if sentences]
        loser_ws, loser_sid = (
            (ws_b, sid_b) if answered == ["A"] else (ws_a, sid_a))
        # 输的那台再说一句：这一轮应被整轮丢掉，并回待机
        await say(loser_ws, loser_sid, packets)
        loser_sentences, loser_idle = await collect(loser_ws, 8)

    problems = []
    if len(answered) != 1:
        problems.append("应答 %d 台（应为恰好 1 台：%r / %r）" % (
            len(answered), ack_a[0], ack_b[0]))
    if loser_sentences:
        problems.append("输的那台还答了一句：%r" % (loser_sentences,))
    if not loser_idle:
        problems.append("输的那台没有回待机（这一轮没被丢掉）")
    detail = "应答=%s；输的那台 %s" % (
        "/".join(answered) or "无",
        "回待机、没出声" if loser_idle and not loser_sentences else "异常")
    return not problems, detail + ("；" + "；".join(problems) if problems else "")


async def scenario_interrupt(args, api_token):
    """播报中喊停：先量一遍同样的问题（不打断）要念多久，再打断对比。

    只看「几秒内收到 stop」不够——答案本来就可能在那时自然结束。真断言是
    「打断后明显更早停」：停下的时长要小于完整播报的 70%。
    """
    question_text = "把今天的两件事都说一下"
    question = synth_user_audio(question_text, args.api, api_token)
    stop_audio = synth_user_audio("停", args.api, api_token)

    # 第一遍：不打断，量完整时长（从第一包音频到 stop）
    async with device(args.ws, args.token, DEVICE_IDS["打断"] + "-full") as (ws, sid):
        await say(ws, sid, question)
        t0 = time.monotonic()
        _, _, first_audio, _ = await wait_tts_stop(ws, args.timeout)
        full_seconds = (time.monotonic() - t0) - (first_audio or 0)

    # 第二遍：第一包音频一到就喊停
    async with device(args.ws, args.token, DEVICE_IDS["打断"]) as (ws, sid):
        await say(ws, sid, question)
        started = time.monotonic()
        while time.monotonic() - started < 20:
            event = await next_event(ws, 20)
            if event is None:
                break
            if event[0] == "audio":
                break
        sent_at = time.monotonic()
        for packet in stop_audio:
            await ws.send(packet)
            await asyncio.sleep(FRAME_MS / 1000.0)
        stopped_at = None
        while time.monotonic() - sent_at < INTERRUPT_SECONDS + 6:
            event = await next_event(
                ws, INTERRUPT_SECONDS + 6 - (time.monotonic() - sent_at))
            if event is None:
                break
            if event[0] == "audio":
                continue
            if event[1].get("type") == "tts" and event[1].get("state") == "stop":
                stopped_at = time.monotonic() - sent_at
                break

    problems = []
    if stopped_at is None:
        problems.append("喊停后 %ds 内没有停" % INTERRUPT_SECONDS)
    elif stopped_at > INTERRUPT_SECONDS:
        problems.append("停了，但用了 %.1fs" % stopped_at)
    if full_seconds > 8 and stopped_at is not None and stopped_at > full_seconds * 0.7:
        problems.append("停得不够早（完整要 %.1fs，打断用了 %.1fs）" % (
            full_seconds, stopped_at))
    detail = "喊停到停 %.1fs（不打断完整 %.1fs）" % (
        stopped_at if stopped_at is not None else -1, full_seconds)
    return not problems, detail + ("；" + "；".join(problems) if problems else "")


async def scenario_exit(args, api_token):
    """结束会话：说「我睡了」，应该念一句告别并回待机（session idle）。"""
    packets = synth_user_audio("我睡了", args.api, api_token)
    goodbye, idle = [], False
    async with device(args.ws, args.token, DEVICE_IDS["结束"]) as (ws, sid):
        await say(ws, sid, packets)
        started = time.monotonic()
        while time.monotonic() - started < EXIT_SECONDS:
            event = await next_event(ws, EXIT_SECONDS - (time.monotonic() - started))
            if event is None:
                break
            if event[0] == "audio":
                continue
            payload = event[1]
            if payload.get("type") == "tts" and payload.get("state") == "sentence_start":
                goodbye.append(payload.get("text", ""))
            if payload.get("type") == "session" and payload.get("state") == "idle":
                idle = True
                break
    problems = []
    if not goodbye:
        problems.append("没有告别")
    if not idle:
        problems.append("没有回待机")
    detail = "告别=%r 回待机=%s" % (" / ".join(goodbye)[:40], idle)
    return not problems, detail + ("；" + "；".join(problems) if problems else "")


SCENARIOS = (
    ("识别", scenario_turn),
    ("唤醒", scenario_wake),
    ("抢答", scenario_arbitration),
    ("打断", scenario_interrupt),
    ("结束", scenario_exit),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ws", default=os.environ.get(
        "XIAOMA_WS") or "ws://127.0.0.1:8208/xiaozhi/v1/")
    parser.add_argument("--api", default=os.environ.get(
        "XIAOMA_API") or "http://127.0.0.1:8208")
    parser.add_argument("--token", default=os.environ.get("DEVICE_TOKEN", ""),
                        help="设备语音令牌（DEVICE_TOKEN）")
    parser.add_argument("--only", default="", help="只跑名字里含这个词的场景")
    parser.add_argument("--timeout", type=int, default=60,
                        help="单个场景等回答的上限（秒）")
    parser.add_argument("--no-enroll", action="store_true",
                        help="不临时登记合成音色（服务端 DEVICE_UNKNOWN_SPEAKER=answer 时可跳过）")
    args = parser.parse_args()

    api_token = os.environ.get("API_TOKEN", "")
    if not api_token:
        print("❌ 没设 API_TOKEN，合成不了「用户说的话」", file=sys.stderr)
        return 2
    if not args.token:
        print("提示：没设 DEVICE_TOKEN，服务端会直接断开", file=sys.stderr)

    probe_added = False
    failures = 0
    try:
        if not args.no_enroll:
            enabled, present = _probe_speaker_state(args, api_token)
            if present:
                # 上一次跑到一半留下的（或音色变了）：先删掉再重录
                _delete_probe_speaker(args, api_token)
                present = False
            if enabled:
                print("…… 临时登记合成音色「%s」" % PROBE_SPEAKER)
                if asyncio.run(enroll_probe(args, api_token)):
                    probe_added = True
                else:
                    print("⚠️ 合成音色没登记上：服务端若是 DEVICE_UNKNOWN_SPEAKER=ignore，"
                          "后面的回答场景会被静默丢掉", file=sys.stderr)

        for name, scenario in SCENARIOS:
            if args.only and args.only not in name:
                continue
            started = time.monotonic()
            try:
                ok, detail = asyncio.run(scenario(args, api_token))
            except Exception as exc:  # 连不上/超时都算这个场景失败，别中断后面
                ok, detail = False, "异常：%s" % exc
                if os.environ.get("SOFT_TEST_DEBUG"):
                    import traceback
                    traceback.print_exc()
            seconds = time.monotonic() - started
            print("%s %s（%.1fs）：%s" % (
                "✅" if ok else "❌", name, seconds, detail))
            if not ok:
                failures += 1
    finally:
        if probe_added:
            if _delete_probe_speaker(args, api_token):
                print("已删除临时声纹「%s」" % PROBE_SPEAKER)

    print("—— %s（%d 个场景失败）" % (
        "全部通过" if failures == 0 else "有失败", failures))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
