"""下设备语音的 ASR 模型（SenseVoice int8，228MB）到数据卷。

为什么不烤进镜像：模型 228MB、只在设备语音用得上，放数据卷才能换/升级模型而不
重建镜像；`data/` 也不进 git。缺模型时 `/xiaozhi/v1/` 仍然握手，但只回空 stt。

用法（服务器上，容器里跑最省事，因为容器已经装好依赖）：

    docker exec xiaoma python3 /app/scripts/fetch_asr_model.py
    # 或者本机：python scripts/fetch_asr_model.py --dest data/models/sense_voice

上游包是 1GB 的 tar.bz2（同时含 fp32 和 int8 两个模型），我们只取 int8 的
`model.int8.onnx` 和 `tokens.txt`，解出来 228MB。

GitHub 在国内常要代理：设 `https_proxy` / `HTTPS_PROXY`，或传 `--proxy`。
"""
import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request

DEFAULT_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2"
)
WANTED = ("model.int8.onnx", "tokens.txt")


def _download(url, target, proxy=None):
    if proxy:
        handler = urllib.request.ProxyHandler({
            "http": proxy, "https": proxy,
        })
        opener = urllib.request.build_opener(handler)
    else:
        opener = urllib.request.build_opener()
    print("⬇️ 下载 %s" % url, flush=True)
    with opener.open(url, timeout=120) as response, open(target, "wb") as fh:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        step = 50 * 1024 * 1024
        next_mark = step
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if done >= next_mark:
                if total:
                    print("   %d%%（%d/%d MB）" % (
                        done * 100 // total, done >> 20, total >> 20,
                    ), flush=True)
                else:
                    print("   %d MB" % (done >> 20), flush=True)
                next_mark += step
    if total and done != total:
        raise RuntimeError("下载不完整：%d/%d 字节" % (done, total))


def _extract(tar_path, dest):
    """只解出需要的那两个文件（包里还有 900MB 的 fp32 模型，别解）。"""
    found = []
    with tarfile.open(tar_path, "r:bz2") as tar:
        for member in tar:
            name = os.path.basename(member.name)
            if name not in WANTED:
                continue
            source = tar.extractfile(member)
            if source is None:
                continue
            target = os.path.join(dest, name)
            with open(target, "wb") as fh:
                shutil.copyfileobj(source, fh)
            found.append(name)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="下设备语音的 SenseVoice int8 模型")
    parser.add_argument("--url", default=os.environ.get("ASR_MODEL_URL", DEFAULT_URL))
    parser.add_argument("--dest", default=os.environ.get(
        "DEVICE_ASR_MODEL_DIR", os.path.join("data", "models", "sense_voice")))
    parser.add_argument("--proxy", default=os.environ.get("https_proxy")
                        or os.environ.get("HTTPS_PROXY") or "")
    parser.add_argument("--force", action="store_true", help="已经有了也重下")
    args = parser.parse_args(argv)

    dest = os.path.abspath(args.dest)
    os.makedirs(dest, exist_ok=True)
    missing = [name for name in WANTED
               if not os.path.exists(os.path.join(dest, name))]
    if not missing and not args.force:
        print("✅ 模型已存在：%s" % dest)
        for name in WANTED:
            print("   %-18s %6.1f MB" % (
                name, os.path.getsize(os.path.join(dest, name)) / 1048576.0,
            ))
        return 0

    workdir = tempfile.mkdtemp(prefix="asr_model_")
    tar_path = os.path.join(workdir, "model.tar.bz2")
    try:
        _download(args.url, tar_path, proxy=args.proxy or None)
        print("📦 解包（只取 %s）" % "、".join(WANTED), flush=True)
        found = _extract(tar_path, dest)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    missing = [name for name in WANTED if name not in found]
    if missing:
        print("❌ 包里没有：%s" % "、".join(missing), file=sys.stderr)
        return 1
    print("✅ 完成：%s" % dest)
    for name in WANTED:
        print("   %-18s %6.1f MB" % (
            name, os.path.getsize(os.path.join(dest, name)) / 1048576.0,
        ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
