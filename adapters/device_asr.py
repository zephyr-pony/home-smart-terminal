"""设备语音识别：sherpa-onnx 跑 SenseVoice（int8），替掉固定的 DEVICE_STUB_TEXT。

为什么不用 FunASR（小智那边那套）：同一个模型，PyTorch 版本载入后常驻 3.2GB，
ONNX 运行时 413MB（2026-11-29 在同一条 4 秒音频上实测，RTF 0.027 vs 0.05）。
产品要 4GB 的 BOM，差的就是这 2.8GB。

模型（228MB）放数据卷，不进镜像：`DEVICE_ASR_MODEL_DIR`，用
`scripts/fetch_asr_model.py` 下。缺模型时 `available()` 为假，上层如实说
「还听不到」，不许拿假识别顶上。
"""
import os
import re
import threading

from adapters import opus_codec

SAMPLE_RATE = 16000
MODEL_FILE = "model.int8.onnx"
TOKENS_FILE = "tokens.txt"
# SenseVoice 会在句子里吐 <|zh|> <|NEUTRAL|> 这类标签（stt.py 里也剥过一次）
_TAG_RE = re.compile(r"<\|[^|]+\|>")


def clean_text(text):
    """去掉 SenseVoice 的标签和多余空白。"""
    return _TAG_RE.sub("", str(text or "")).strip()


class SenseVoiceASR:
    """懒加载：第一次真有人说话才载入模型（约 1 秒、400MB）。"""

    def __init__(self, model_dir, threads=2):
        self.model_dir = model_dir or ""
        self.threads = max(1, int(threads or 1))
        self._recognizer = None
        self._lock = threading.RLock()
        self._import_ok = None

    # ---------- 对外 ----------

    def files_present(self):
        """模型文件在不在（不看运行时库）。"""
        if not self.model_dir:
            return False
        return os.path.exists(os.path.join(self.model_dir, MODEL_FILE)) \
            and os.path.exists(os.path.join(self.model_dir, TOKENS_FILE))

    def available(self):
        """能不能真识别：模型文件 + 运行库都能用。

        2026-11-29 踩过：镜像里只装了 sherpa-onnx、漏了 numpy，启动横幅照样写
        「识别已启用」，一说话才报 ModuleNotFoundError。所以这里真导一次包，
        结果缓存——启动时就把问题摆在日志里，别等用户对着设备说话。
        """
        if not self.files_present():
            return False
        if self._import_ok is None:
            try:
                import numpy  # noqa: F401
                import sherpa_onnx  # noqa: F401
                self._import_ok = True
            except Exception as exc:
                print("⚠️ 设备语音识别不可用（%s）；补依赖或跑 "
                      "scripts/fetch_asr_model.py" % exc, flush=True)
                self._import_ok = False
        return self._import_ok

    def transcribe_pcm(self, pcm):
        """16-bit 小端 PCM（16k 单声道）→ 文本。听不清就返回空串。"""
        if not pcm:
            return ""
        if not self.available():
            raise RuntimeError("ASR 模型不存在：%s" % self.model_dir)
        samples = _to_float32(pcm)
        recognizer = self._load()
        with self._lock:
            stream = recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            recognizer.decode_stream(stream)
            text = stream.result.text
        return clean_text(text)

    def transcribe_opus(self, frames):
        """设备上行的 Opus 包 → 文本（解码 + 识别）。"""
        pcm = opus_codec.decode_frames(frames)
        return self.transcribe_pcm(pcm)

    # ---------- 内部 ----------

    def _load(self):
        if self._recognizer is not None:
            return self._recognizer
        with self._lock:
            if self._recognizer is not None:
                return self._recognizer
            import sherpa_onnx  # 只在真要识别时才载入（约 400MB）

            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=os.path.join(self.model_dir, MODEL_FILE),
                tokens=os.path.join(self.model_dir, TOKENS_FILE),
                num_threads=self.threads,
                use_itn=True,
                language="zh",
            )
            return self._recognizer


def _to_float32(pcm):
    """PCM int16 → [-1, 1] 的 float32；numpy 由 sherpa-onnx 带进来。"""
    import numpy as np

    if isinstance(pcm, (bytes, bytearray)):
        array = np.frombuffer(bytes(pcm), dtype=np.int16)
    else:
        array = np.asarray(pcm, dtype=np.int16)
    return array.astype("float32") / 32768.0
