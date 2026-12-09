"""说话人识别：sherpa-onnx 的 CAM++ 模型（28MB），和 ASR / VAD 同一个运行时。

只做一件事：一段 16k 单声道 PCM → 一个定长向量（192 维）。像不像谁、像到什么程度，
由 `domain/speakers.py` 决定（那里有阈值和「领先第二名」的判断）。

为什么不沿用旧的 voiceprint-api + MySQL（D96 之前那套）：它常驻 0.95GB、还要一个
MySQL，而这里 28MB 模型就能算，且和 ASR 共用 onnxruntime。

**声纹不参与鉴权**（D88）：认错了顶多称呼错，不能因为它放行任何写操作。
"""
import os
import threading

from adapters import opus_codec

SAMPLE_RATE = 16000
MODEL_FILE = "speaker.onnx"
# 默认要求 1 秒：登记样本越长越稳，短音频算出来的向量抖。
# 但**判定**可以让调用方放宽（`min_seconds`）：2026-12-09 实测 0.5 秒也能分开
# 家人和陌生人（0.769 vs 0.17–0.23），0.3 秒才塌。
MIN_SAMPLES = SAMPLE_RATE


class SpeakerEmbedder:
    def __init__(self, model_path, threads=1, min_seconds=None):
        self.model_path = model_path or ""
        self.threads = max(1, int(threads or 1))
        # None = 默认 1 秒；给了就按调用方的下限（服务端判定用 DEVICE_SPEAKER_MIN_SECONDS）
        if min_seconds is None:
            self.min_samples = MIN_SAMPLES
        else:
            self.min_samples = max(1, int(float(min_seconds) * SAMPLE_RATE))
        self._extractor = None
        self._lock = threading.RLock()
        self._import_ok = None

    # ---------- 对外 ----------

    def files_present(self):
        return bool(self.model_path) and os.path.exists(self.model_path)

    def available(self):
        if not self.files_present():
            return False
        if self._import_ok is None:
            try:
                import numpy  # noqa: F401
                import sherpa_onnx  # noqa: F401
                self._import_ok = True
            except Exception as exc:
                print("⚠️ 声纹不可用（%s）；补依赖或跑 "
                      "scripts/fetch_asr_model.py" % exc, flush=True)
                self._import_ok = False
        return self._import_ok

    def embed_pcm(self, pcm, sample_rate=SAMPLE_RATE):
        """16-bit 小端 PCM → embedding 列表；太短或算不出来返回 None。"""
        if not pcm or len(pcm) // 2 < self.min_samples:
            return None
        if sample_rate != SAMPLE_RATE:
            raise ValueError("声纹只接受 %d Hz，收到 %d" % (SAMPLE_RATE, sample_rate))
        if not self.available():
            raise RuntimeError("声纹模型不存在：%s" % self.model_path)
        samples = _to_float32(pcm)
        with self._lock:
            extractor = self._load()
            stream = extractor.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            stream.input_finished()
            if not extractor.is_ready(stream):
                return None
            return [float(value) for value in extractor.compute(stream)]

    def embed_opus(self, frames):
        """设备上行的 Opus 包 → embedding（解码 + 提取）。"""
        return self.embed_pcm(opus_codec.decode_frames(frames))

    @property
    def dim(self):
        with self._lock:
            return int(self._load().dim)

    # ---------- 内部 ----------

    def _load(self):
        if self._extractor is not None:
            return self._extractor
        with self._lock:
            if self._extractor is not None:
                return self._extractor
            import sherpa_onnx

            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=self.model_path,
                num_threads=self.threads,
                debug=False,
                provider="cpu",
            )
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            return self._extractor


def _to_float32(pcm):
    import numpy as np

    array = np.frombuffer(bytes(pcm), dtype=np.int16)
    return array.astype("float32") / 32768.0
