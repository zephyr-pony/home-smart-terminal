"""下载本地 TTS 模型（sherpa-onnx VITS 中文）。

为什么单独成脚本：模型 130MB 不进镜像，放数据卷，和生产数据一起进加密备份；
容器里没有网络工具链，下载放到宿主机的数据目录更省事。

    python scripts/fetch_tts_model.py                 # 默认 vits-zh-ll（5 发音人）
    python scripts/fetch_tts_model.py --model fanchen  # 187 发音人
    python scripts/fetch_tts_model.py --list

下载完把 `TTS_BACKEND=local` 和 `TTS_LOCAL_MODEL_DIR` 指过去即可。
"""
import argparse
import os
import sys
import tarfile
import urllib.request

BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models"
MODELS = {
    "zh-ll": "sherpa-onnx-vits-zh-ll",           # 5 发音人，16kHz，约 130MB
    "fanchen": "vits-zh-hf-fanchen-C",           # 187 发音人，16kHz，约 116MB
    "theresa": "vits-zh-hf-theresa",             # 804 发音人，22.05kHz，约 117MB
    "doom": "vits-zh-hf-doom",                   # 单发音人，自然度最高，约 600MB
}
DEFAULT_DIR = os.path.join(
    os.environ.get("DATA_DIR", "data"), "models", "tts", "vits-zh-ll"
)


def _download(url, target):
    print("下载 %s" % url)
    with urllib.request.urlopen(url, timeout=120) as resp, open(target, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total:
                print("\r  %.0f%%（%.0f/%.0f MB）" % (
                    done * 100.0 / total, done / 1e6, total / 1e6), end="")
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="zh-ll", choices=sorted(MODELS))
    ap.add_argument("--out", default="", help="模型目录（默认 DATA_DIR/models/tts/<名字>）")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        for key, name in sorted(MODELS.items()):
            print("%-10s %s" % (key, name))
        return 0

    name = MODELS[args.model]
    out_dir = args.out or os.path.join(
        os.path.dirname(DEFAULT_DIR), name)
    archive = os.path.join(out_dir + ".tar.bz2")
    os.makedirs(os.path.dirname(archive), exist_ok=True)
    if not os.path.exists(archive):
        _download("%s/%s.tar.bz2" % (BASE, name), archive)
    else:
        print("已有压缩包，跳过下载：%s" % archive)

    print("解压到 %s" % os.path.dirname(out_dir))
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(os.path.dirname(out_dir))

    model = os.path.join(out_dir, "model.onnx")
    if not os.path.exists(model):
        print("解压后没找到 model.onnx，检查压缩包：%s" % archive, file=sys.stderr)
        return 1
    print("完成：%s" % out_dir)
    print("在 .env 里设：TTS_BACKEND=local")
    print("            TTS_LOCAL_MODEL_DIR=%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
