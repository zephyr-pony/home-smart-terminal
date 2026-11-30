"""下设备语音要用的模型：SenseVoice int8（228MB）+ silero VAD（2MB）+ 声纹（28MB）。

为什么不烤进镜像：只在设备语音用得上，放数据卷才能换/升级模型而不重建镜像；
`data/` 也不进 git。缺 ASR 模型时 `/xiaozhi/v1/` 仍然握手，但只回空 stt；
缺 VAD 模型时 realtime 模式（AEC 开）只能按 8 秒硬切；缺声纹模型就只是不认人
（它不作凭据，缺了不影响对话）。

用法（服务器上，容器里跑最省事，因为容器已经装好依赖）：

    docker exec xiaoma python3 /app/scripts/fetch_asr_model.py
    # 或者本机：python scripts/fetch_asr_model.py --dest data/models/sense_voice

SenseVoice 上游包是 1GB 的 tar.bz2（同时含 fp32 和 int8 两个模型），我们只取 int8 的
`model.int8.onnx` 和 `tokens.txt`，解出来 228MB。VAD 是单个 2MB 的 onnx 文件。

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
VAD_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "silero_vad.onnx"
)
# 声纹（说话人 embedding）：CAM++ 中文 16k，28MB
SPEAKER_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
WANTED = ("model.int8.onnx", "tokens.txt")
VAD_FILE = "silero_vad.onnx"
SPEAKER_FILE = "speaker.onnx"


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
    parser = argparse.ArgumentParser(description="下设备语音的 SenseVoice + silero VAD 模型")
    parser.add_argument("--url", default=os.environ.get("ASR_MODEL_URL", DEFAULT_URL))
    parser.add_argument("--dest", default=os.environ.get(
        "DEVICE_ASR_MODEL_DIR", os.path.join("data", "models", "sense_voice")))
    parser.add_argument("--vad-dest", default=os.environ.get(
        "DEVICE_VAD_MODEL", ""),
        help="VAD 模型文件路径；默认放在 ASR 目录的上一级")
    parser.add_argument("--speaker-dest", default=os.environ.get(
        "DEVICE_SPEAKER_MODEL", ""),
        help="声纹模型文件路径；默认放在 ASR 目录的上一级")
    parser.add_argument("--proxy", default=os.environ.get("https_proxy")
                        or os.environ.get("HTTPS_PROXY") or "")
    parser.add_argument("--force", action="store_true", help="已经有了也重下")
    parser.add_argument("--skip-asr", action="store_true", help="只下 VAD 和声纹")
    args = parser.parse_args(argv)

    dest = os.path.abspath(args.dest)
    os.makedirs(dest, exist_ok=True)
    vad_path = os.path.abspath(
        args.vad_dest or os.path.join(os.path.dirname(dest), VAD_FILE)
    )
    speaker_path = os.path.abspath(
        args.speaker_dest or os.path.join(os.path.dirname(dest), SPEAKER_FILE)
    )

    failures = 0
    if not args.skip_asr:
        failures += _fetch_asr(dest, args)
    failures += _fetch_vad(vad_path, args)
    failures += _fetch_speaker(speaker_path, args)
    return 1 if failures else 0


def _fetch_asr(dest, args):
    missing = [name for name in WANTED
               if not os.path.exists(os.path.join(dest, name))]
    if not missing and not args.force:
        print("✅ ASR 模型已存在：%s" % dest)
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
    print("✅ ASR 完成：%s" % dest)
    for name in WANTED:
        print("   %-18s %6.1f MB" % (
            name, os.path.getsize(os.path.join(dest, name)) / 1048576.0,
        ))
    return 0


def _fetch_vad(path, args):
    """VAD 只有 2MB 一个文件，缺了 realtime 模式就没法判「说完了」。"""
    if os.path.exists(path) and not args.force:
        print("✅ VAD 模型已存在：%s（%.1f MB）"
              % (path, os.path.getsize(path) / 1048576.0))
        return 0
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="vad_model_")
    temp_path = os.path.join(workdir, VAD_FILE)
    try:
        _download(VAD_URL, temp_path, proxy=args.proxy or None)
        shutil.move(temp_path, path)
    except Exception as exc:
        print("❌ VAD 下载失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("✅ VAD 完成：%s（%.1f MB）"
          % (path, os.path.getsize(path) / 1048576.0))
    return 0


def _fetch_speaker(path, args):
    """声纹模型 28MB 一个文件；缺了就只能不认人（不影响对话）。"""
    if os.path.exists(path) and not args.force:
        print("✅ 声纹模型已存在：%s（%.1f MB）"
              % (path, os.path.getsize(path) / 1048576.0))
        return 0
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="speaker_model_")
    temp_path = os.path.join(workdir, SPEAKER_FILE)
    try:
        _download(SPEAKER_URL, temp_path, proxy=args.proxy or None)
        shutil.move(temp_path, path)
    except Exception as exc:
        print("❌ 声纹模型下载失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("✅ 声纹完成：%s（%.1f MB）"
          % (path, os.path.getsize(path) / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
