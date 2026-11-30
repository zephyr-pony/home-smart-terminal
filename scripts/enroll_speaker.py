"""给声纹库登记一个人：一段 16k 单声道 wav → 一个 embedding。

设备上直接说「记住我的声音，我叫爸爸」也能登记（走 `speaker_enroll` 工具）；这个脚本
是给「手头只有录音、想预先录好」的场景用的，改阈值/换模型时也靠它验证。

用法（容器里跑，模型和库都在数据卷上）：

    docker exec xiaoma python3 /app/scripts/enroll_speaker.py \
        --name 爸爸 --wav /data/work/dad.wav

    docker exec xiaoma python3 /app/scripts/enroll_speaker.py --list
    docker exec xiaoma python3 /app/scripts/enroll_speaker.py --remove 爸爸

只存名字 + embedding，**不存原始录音**；声纹不参与鉴权，认错也只能叫错名字。
"""
import argparse
import os
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters.device_speaker import SAMPLE_RATE, SpeakerEmbedder  # noqa: E402
from config import DEVICE_SPEAKER_MODEL, DEVICE_SPEAKER_THRESHOLD  # noqa: E402
from config import SPEAKERS_DB_PATH  # noqa: E402
from domain.speakers import Speakers  # noqa: E402


def read_pcm(path):
    """读 wav，统一成 16k / 单声道 / 16-bit 小端。不规范就明说，别偷偷重采样。"""
    with wave.open(path, "rb") as fh:
        channels = fh.getnchannels()
        rate = fh.getframerate()
        width = fh.getsampwidth()
        frames = fh.readframes(fh.getnframes())
    if channels != 1:
        raise ValueError("要单声道，这段是 %d 声道（先 ffmpeg -ac 1 转一下）" % channels)
    if rate != SAMPLE_RATE:
        raise ValueError("要 %d Hz，这段是 %d Hz（先 ffmpeg -ar 16000 转一下）"
                         % (SAMPLE_RATE, rate))
    if width != 2:
        raise ValueError("要 16-bit PCM，这段是 %d 字节采样" % width)
    return frames


def main(argv=None):
    parser = argparse.ArgumentParser(description="登记/查看/删除声纹")
    parser.add_argument("--name", help="称呼，比如「爸爸」")
    parser.add_argument("--wav", help="16k 单声道 16-bit wav")
    parser.add_argument("--list", action="store_true", help="列出已登记的人")
    parser.add_argument("--remove", metavar="NAME", help="删掉某个人")
    parser.add_argument("--model", default=DEVICE_SPEAKER_MODEL)
    parser.add_argument("--db", default=SPEAKERS_DB_PATH)
    parser.add_argument("--threshold", type=float, default=DEVICE_SPEAKER_THRESHOLD)
    args = parser.parse_args(argv)

    store = Speakers(args.db, args.threshold)

    if args.list:
        rows = store.all()
        if not rows:
            print("（还没有登记任何人）")
        for row in rows:
            print("- %-10s %d 维  更新于 %s" % (
                row["name"], row["dim"], row["updated_at"]))
        return 0

    if args.remove:
        print("✅ 已删除 %s" % args.remove if store.remove(args.remove)
              else "❌ 没有叫「%s」的人" % args.remove)
        return 0

    if not args.name or not args.wav:
        parser.error("登记要同时给 --name 和 --wav（或 --list / --remove）")

    embedder = SpeakerEmbedder(args.model)
    if not embedder.available():
        print("❌ 声纹模型不可用：%s（先跑 scripts/fetch_asr_model.py）"
              % args.model, file=sys.stderr)
        return 1
    try:
        pcm = read_pcm(args.wav)
    except (OSError, ValueError, wave.Error) as exc:
        print("❌ 读不了这段录音：%s" % exc, file=sys.stderr)
        return 1

    seconds = len(pcm) / 2.0 / SAMPLE_RATE
    if seconds < 1:
        print("❌ 太短了（%.1f 秒），至少要 1 秒" % seconds, file=sys.stderr)
        return 1
    embedding = embedder.embed_pcm(pcm)
    if not embedding:
        print("❌ 算不出声纹，换一段清楚一点的录音", file=sys.stderr)
        return 1

    result = store.enroll(args.name, embedding)
    print("✅ 记住 %s：%d 维，%.1f 秒%s" % (
        result["name"], result["dim"], seconds,
        "（覆盖了旧样本）" if result["replaced"] else ""))
    # 顺手比一遍：自己跟自己对不上，说明模型或录音有问题，别等真机才发现
    match, score = store.identify(embedding)
    print("   自比对：%s（%.2f，阈值 %.2f）" % (
        (match or {}).get("name", "没认出来"), score, store.threshold))
    return 0


if __name__ == "__main__":
    sys.exit(main())
