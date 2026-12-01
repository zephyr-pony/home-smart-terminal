"""设备语音的「说完了」判断：sherpa-onnx 的 silero VAD（2MB）。

为什么需要它：这块板开着 AEC，固件的默认聆听模式就是 **realtime**
（`application.cc` 的 `GetDefaultListeningMode`：AEC 开 → Realtime）。realtime 下
设备只管一直上行，**从不发 `listen stop`**——由服务端决定这一轮说到哪儿收尾
（上游小智服务端也是这么做的，它有自己的 VAD）。设备还会在 `listen detect` 里
把唤醒词文本带上来，那是「我醒了」，不是「我说完了」，两件事别混。

没有 VAD 的话，realtime 只能等 30 秒缓存上限，用户说完要干等——所以宁可多带一个
2MB 的模型（对比 ASR 的 228MB，可以忽略）。模型放数据卷，用
`scripts/fetch_asr_model.py` 一起下。

这里的判据是「说过话之后再连续静音够久」：一直安静不算说完（用户可能还没开口）。
"""
import os
import threading

from adapters import opus_codec

SAMPLE_RATE = 16000
FRAME_MS = 60
MODEL_FILE = "silero_vad.onnx"
# 说过话之后要静多久才算说完：0.6 秒，够接上换气，又不至于让用户干等
DEFAULT_SILENCE_MS = 600
# 少于这个时长的「说话」不算数，避免一声咳嗽就触发一轮
MIN_SPEECH_MS = 250


class Endpointer:
    """按帧判断一句话有没有说完。只处理一帧，不看全局（方便单测）。"""

    def __init__(self, model_path, silence_ms=DEFAULT_SILENCE_MS,
                 min_speech_ms=MIN_SPEECH_MS, threshold=0.5, log=None):
        self.model_path = model_path or ""
        self.silence_ms = max(FRAME_MS, int(silence_ms or DEFAULT_SILENCE_MS))
        self.min_speech_ms = max(0, int(min_speech_ms))
        # 播报中判「喊停」的实例用更低的门槛：扬声器在响，人声被压得比正常小声，
        # 0.5 会漏掉（2026-11-30 真机：喊了几声「停」都没触发识别）
        self.threshold = float(threshold or 0.5)
        self.log = log
        self._vad = None
        self._decoder = None
        self._lock = threading.RLock()
        self._speech_ms = 0
        self._silence_ms = 0
        self._import_ok = None

    # ---------- 对外 ----------

    def files_present(self):
        return bool(self.model_path) and os.path.exists(self.model_path)

    def available(self):
        """模型 + 运行库都能用。启动时就把问题摆出来，别等用户说完才报错。"""
        if not self.files_present():
            return False
        if self._import_ok is None:
            try:
                import numpy  # noqa: F401
                import sherpa_onnx  # noqa: F401
                self._import_ok = True
            except Exception as exc:
                print("⚠️ 设备语音 VAD 不可用（%s）；补依赖或跑 "
                      "scripts/fetch_asr_model.py" % exc, flush=True)
                self._import_ok = False
        return self._import_ok

    @property
    def heard_speech(self):
        return self._speech_ms >= self.min_speech_ms

    @property
    def speaking(self):
        """上一帧是不是语音（不是「这一轮说过话」的闩）。

        待机计时只能用这个：`heard_speech` 一旦成立就一直真到 `reset()`，
        拿它每帧 `_touch()` 等于麦克风永不回落（2026-12-01 真机：一场对话之后
        设备十几分钟都停在聆听态，还把自己念的话当新问题）。
        """
        return self._speech_ms > 0 and self._silence_ms == 0

    @property
    def speech_ms(self):
        """连续说了多久（毫秒）：播报中靠它判断「有人开口了」。"""
        return self._speech_ms

    @property
    def silence_ms_since_speech(self):
        return self._silence_ms

    def reset(self):
        with self._lock:
            self._speech_ms = 0
            self._silence_ms = 0
            if self._vad is not None:
                try:
                    self._vad.reset()
                except Exception:
                    pass

    def feed(self, packet):
        """喂一个 Opus 包；返回 True 表示「这句话说完了」。

        解码失败不算说话（坏包不该把一轮对话搞崩）。
        """
        if not self.files_present():
            raise RuntimeError("VAD 模型不存在：%s" % self.model_path)
        with self._lock:
            vad, decoder = self._load()
            try:
                pcm = decoder.decode(packet)
            except RuntimeError:
                return False
            if not pcm:
                return False
            vad.accept_waveform(_to_float32(pcm))
            speech = bool(vad.is_speech_detected())
            if speech:
                self._speech_ms += FRAME_MS
                self._silence_ms = 0
                return False
            if not self.heard_speech:
                # 还没开口（或只咳了一声）：不开始计静音，否则一进来就判「说完」
                self._silence_ms = 0
                return False
            self._silence_ms += FRAME_MS
            return self._silence_ms >= self.silence_ms

    # ---------- 内部 ----------

    def _load(self):
        if self._vad is not None and self._decoder is not None:
            return self._vad, self._decoder
        with self._lock:
            if self._vad is not None and self._decoder is not None:
                return self._vad, self._decoder
            import sherpa_onnx

            config = sherpa_onnx.VadModelConfig()
            config.silero_vad.model = self.model_path
            config.silero_vad.threshold = self.threshold
            config.sample_rate = SAMPLE_RATE
            config.num_threads = 1
            self._vad = sherpa_onnx.VoiceActivityDetector(config, 30)
            self._decoder = opus_codec.OpusDecoder(SAMPLE_RATE, 1)
            return self._vad, self._decoder


def _to_float32(pcm):
    import numpy as np

    array = np.frombuffer(bytes(pcm), dtype=np.int16)
    return array.astype("float32") / 32768.0
