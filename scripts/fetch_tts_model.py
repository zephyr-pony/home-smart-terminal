"""下载本地 TTS 模型（sherpa-onnx 的 VITS 中文模型）。

为什么单独成脚本：模型 100MB 以上不进镜像，放数据卷，和生产数据一起进加密备份；
容器里没有下载工具链，在宿主机上跑这个更省事。

**默认走 hf-mirror.com**（HuggingFace 国内镜像），不依赖代理。
GitHub release 那条路在没代理的机器上只有十几 KB/s，100MB 要下两小时；
镜像按文件拉、支持断点续传，快得多。

    python scripts/fetch_tts_model.py                  # 默认 vits-zh-ll
    python scripts/fetch_tts_model.py --list
    python scripts/fetch_tts_model.py --model fanchen-C
    python scripts/fetch_tts_model.py --source github  # 备用：走 GitHub release 的 tar 包

下载完在 .env 里设 `TTS_BACKEND=local` 和 `TTS_LOCAL_MODEL_DIR` 指过去即可。
"""
import argparse
import os
import sys
import tarfile
import urllib.error
import urllib.request

# HuggingFace 仓库（hf-mirror 与 huggingface.co 同路径结构，换域名即可）
HF_REPOS = {
    "zh-ll": "csukuangfj/sherpa-onnx-vits-zh-ll",          # 5 音色，16k
    "fanchen-C": "csukuangfj/vits-zh-hf-fanchen-C",        # 187 音色，16k
    "fanchen-wnj": "csukuangfj/vits-zh-hf-fanchen-wnj",    # 1 男声，16k
    "theresa": "csukuangfj/vits-zh-hf-theresa",            # 804 音色，22.05k
    "eula": "csukuangfj/vits-zh-hf-eula",                  # 804 音色，22.05k
    "aishell3": "csukuangfj/vits-icefall-zh-aishell3",     # 174 音色，8k
    "melo": "csukuangfj/vits-melo-tts-zh_en",              # 1 音色，中英双语
}
# GitHub release 的 tar 包（备用源）
GH_NAMES = {
    "zh-ll": "sherpa-onnx-vits-zh-ll",
    "fanchen-C": "vits-zh-hf-fanchen-C",
    "fanchen-wnj": "vits-zh-hf-fanchen-wnj",
    "theresa": "vits-zh-hf-theresa",
    "eula": "vits-zh-hf-eula",
    "aishell3": "vits-icefall-zh-aishell3",
    "melo": "vits-melo-tts-zh_en",
}
# 默认安装目录名（和 HF 仓库同名，免得两份模型放不同文件夹）
HF_NAMES = GH_NAMES
GH_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models"
MIRRORS = ("https://hf-mirror.com", "https://huggingface.co")
DEFAULT_MODEL = "zh-ll"
# 镜像会挑 UA：urllib 默认的 `Python-urllib/3.x` 直接 403
HEADERS = {"User-Agent": "xiaoma-tts-fetch/1.0 (+https://github.com/zephyr-pony/home-smart-terminal)"}

# 这些是跑推理必需的；dict/ 里的分词词典 vits 用得到，但缺了也能出声（会退化）
REQUIRED_EXT = (".onnx", ".txt", ".fst")


def _repo_files(repo, base_url, timeout=20):
    """列仓库文件；顺便验证镜像可用。"""
    url = "%s/api/models/%s" % (base_url, repo)
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        import json
        data = json.load(resp)
    return [item["rfilename"] for item in data.get("siblings") or []]


def _download(url, target, timeout=180):
    """下载单个文件；已存在且大小对得上就跳过（支持续传）。"""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".part"
    have = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    req = urllib.request.Request(url, headers=HEADERS)
    if have:
        req.add_header("Range", "bytes=%d-" % have)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0) + have
            mode = "ab" if resp.status == 206 else "wb"
            if mode == "wb":
                have = 0
            with open(tmp, mode) as out:
                done = have
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if total:
                        print("\r  %5.1f%%（%.0f/%.0f MB）" % (
                            done * 100.0 / total, done / 1e6, total / 1e6),
                            end="", flush=True)
                    else:      # 镜像不给 Content-Length，只能报已下多少
                        print("\r  %.0f MB" % (done / 1e6),
                              end="", flush=True)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:          # 已经下完
            os.replace(tmp, target)
            return
        raise
    print()
    if total and os.path.getsize(tmp) != total:
        raise IOError("下载不完整：%s（%d/%d 字节）" % (
            target, os.path.getsize(tmp), total))
    os.replace(tmp, target)


def fetch_from_mirror(model, base_url, out_dir):
    repo = HF_REPOS[model]
    try:
        names = _repo_files(repo, base_url)
    except Exception as exc:
        print("镜像 %s 不可用：%s" % (base_url, exc), file=sys.stderr)
        return False
    if not names:
        print("镜像没返回文件列表", file=sys.stderr)
        return False
    print("从 %s 下载 %s（%d 个文件）" % (base_url, repo, len(names)))
    for name in names:
        if name.endswith(("README.md", ".md", ".py", ".sh")):
            continue
        if not name.endswith(REQUIRED_EXT) and "/" not in name:
            continue
        target = os.path.join(out_dir, name)
        if os.path.exists(target) and os.path.getsize(target) > 0:
            print("  跳过 %s（已存在）" % name)
            continue
        url = "%s/%s/resolve/main/%s" % (base_url, repo, name)
        print("  %s" % name)
        _download(url, target)
    return True


def fetch_from_github(model, out_dir):
    name = GH_NAMES[model]
    archive = out_dir.rstrip("/") + ".tar.bz2"
    if not os.path.exists(archive):
        _download("%s/%s.tar.bz2" % (GH_BASE, name), archive, timeout=300)
    else:
        print("已有压缩包：%s" % archive)
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(os.path.dirname(out_dir))
    return True


def _has_model(out_dir):
    return any(f.endswith(".onnx") for f in os.listdir(out_dir)
               ) if os.path.isdir(out_dir) else False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(HF_REPOS))
    ap.add_argument("--out", default="", help="模型目录（默认 DATA_DIR/models/tts/<名字>）")
    ap.add_argument("--source", default="auto",
                    choices=("auto", "mirror", "github"),
                    help="auto=先镜像后 GitHub")
    ap.add_argument("--mirror", default="", help="指定镜像地址（默认先 hf-mirror.com）")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        print("%-14s %-40s %s" % ("名字", "HF 仓库", "说明"))
        notes = {
            "zh-ll": "5 音色（#0-3 女、#4 男），默认",
            "fanchen-C": "187 音色，#50 女 #69 男",
            "fanchen-wnj": "1 个男声",
            "theresa": "804 音色，22.05kHz",
            "eula": "804 音色，22.05kHz",
            "aishell3": "174 音色，8kHz",
            "melo": "中英双语，1 音色",
        }
        for key in sorted(HF_REPOS):
            print("%-14s %-40s %s" % (key, HF_REPOS[key], notes.get(key, "")))
        return 0

    data_dir = os.environ.get("DATA_DIR", "data")
    out_dir = args.out or os.path.join(data_dir, "models", "tts", HF_NAMES[args.model])
    print("目标目录：%s" % out_dir)

    ok = False
    if args.source in ("auto", "mirror"):
        mirrors = [args.mirror] if args.mirror else list(MIRRORS)
        for base in mirrors:
            if fetch_from_mirror(args.model, base, out_dir):
                ok = True
                break
    if not ok and args.source in ("auto", "github"):
        print("改走 GitHub release（没有镜像时这条路很慢，建议配代理）")
        ok = fetch_from_github(args.model, out_dir)

    if not ok or not _has_model(out_dir):
        print("下载失败：没拿到 .onnx 模型文件", file=sys.stderr)
        return 1
    print("\n完成：%s" % out_dir)
    print("在 .env 里设：TTS_BACKEND=local")
    print("            TTS_LOCAL_MODEL_DIR=%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
