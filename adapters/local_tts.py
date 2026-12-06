"""本地 TTS：sherpa-onnx 跑 VITS，断网也能出声（D145）。

为什么放 adapters：和 `device_asr` / `device_vad` 一样，模型运行时属于渠道适配，
领域层和 `assistant` 都不该依赖 onnxruntime。

两条出口，对应现有两条播报链路：

- **设备**：`iter_bytes()` 吐 WAV 字节 → `device_audio` 的 ffmpeg 转 Opus，
  下发节奏、拆包、缓存全都不变，只是音频来源从云端换成本地。
- **网页 / CLI**：`synthesize_bytes()` 吐 mp3（有 ffmpeg 就转一道），前端不用改；
  没 ffmpeg 就退回 WAV，`mime` 跟着变。

实测（4 核 Xeon E-2224，vits-zh-ll 130MB）：RTF 0.15–0.19，
「在呢」0.16s、「17 字一句」0.43s，峰值内存 213MB。

并发：`OfflineTts.generate` 不是线程安全的，网页和设备可能同时要声音，
所以合成入口全部串在同一把锁上——宁可排队 0.2 秒，也不要算出半句杂音。
"""
import asyncio
import io
import os
import shutil
import threading
import wave

from agent.speech import speakable

# 合成到 mp3 的目标参数：和 edge-tts 那档尽量一致，前端/设备都不用改
MP3_RATE = 24000
MP3_BITRATE = "64k"
# 响度与「小喇叭适配」（D149）：
# 设备那对单体在 200Hz 以下几乎不发声，130Hz 左右的 F0 能量全浪费了。
# 实测（ESP32 播报同一句）：1–2kHz 只有 -27dB、2–4kHz -31dB，人耳判断「清楚/够响」
# 靠的正是这段；而 200–500Hz 反而有 -19dB，听起来浑但不响。
# 所以不是简单拉总音量，而是：高通切掉浑浊的低频、抬 1–3kHz、再整体归一到 -13 LUFS。
# 实测效果：1–2kHz +5.1dB、2–4kHz +6.5dB，整体 +1.6dB 且峰值仍留 1.2dB 余量。
LOUDNORM_FILTER = (
    "highpass=f=200,"
    "equalizer=f=300:width_type=o:width=1:g=-4,"
    "equalizer=f=1200:width_type=o:width=1.5:g=6,"
    "equalizer=f=2800:width_type=o:width=1.5:g=5,"
    "acompressor=threshold=-20dB:ratio=2:attack=10:release=150,"
    "loudnorm=I=-13:TP=-1:LRA=8"
)


def find_model_file(root):
    """目录里的 onnx 模型文件。

    sherpa 的模型命名不统一：`model.onnx`、`vits-zh-hf-fanchen-C.onnx` 都有，
    写死名字会在换模型时直接找不到（而且报错信息还看不出是命名问题）。
    优先 `model.onnx`，否则取目录里最大的那个 onnx。
    """
    default = os.path.join(root, "model.onnx")
    if os.path.exists(default):
        return default
    candidates = []
    try:
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if name.endswith(".onnx") and os.path.isfile(path):
                candidates.append(path)
    except OSError:
        return ""
    if not candidates:
        return ""
    return max(candidates, key=os.path.getsize)


def _pcm16(samples):
    """float32 [-1, 1] 采样 → 16-bit 小端 PCM 字节。"""
    import numpy as np

    data = np.asarray(samples, dtype=np.float32)
    if data.size:
        data = np.clip(data, -1.0, 1.0)
    return (data * 32767.0).astype("<i2").tobytes()


def _encode_wav(samples, sample_rate):
    """float 采样 → 单声道 16-bit WAV 字节（ffmpeg 直接能读）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(_pcm16(samples))
    return buf.getvalue()


def _wav_to_mp3(wav):
    """WAV → mp3（顺带做响度/小喇叭适配）；没有 ffmpeg 就返回 None（调用方退回 WAV）。"""
    if not shutil.which("ffmpeg"):
        return None
    import subprocess

    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-i", "pipe:0",
             "-af", LOUDNORM_FILTER,
             "-c:a", "libmp3lame", "-b:a", MP3_BITRATE,
             "-ar", str(MP3_RATE), "-ac", "1", "-f", "mp3", "pipe:1"],
            input=wav, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def _shape_wav(wav):
    """WAV → WAV，只过响度/小喇叭适配（设备链路用）。

    失败返回 None，调用方退回未处理的 WAV——设备宁可声音小一点，也不能没声。
    """
    if not shutil.which("ffmpeg"):
        return None
    import subprocess

    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-i", "pipe:0",
             "-af", LOUDNORM_FILTER,
             "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
             "-f", "wav", "pipe:1"],
            input=wav, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


class LocalTTS:
    """sherpa-onnx 的 VITS 包装；接口和 `tts.TTS` 对齐。"""

    def __init__(self, model_dir, speaker=0, threads=2, speed=1.0):
        self.model_dir = model_dir
        self.speaker = int(speaker)
        self.threads = int(threads)
        self.speed = float(speed)
        self._tts = None
        # 必须可重入：_synth_wav 先拿锁，里面 _ensure 再拿一次；用 Lock 会自锁
        self._lock = threading.RLock()
        # 网页链路要的是 mp3；没有 ffmpeg 就直出 WAV，让 mime 说实话
        self.mime = "audio/mpeg" if shutil.which("ffmpeg") else "audio/wav"

    # ---------- 加载 ----------

    def _ensure(self):
        """懒加载模型（自己拿锁，供外部调用）。"""
        with self._lock:
            return self._ensure_locked()

    def _ensure_locked(self):
        """调用方已持锁时用这个，避免重入（RLock 允许，但明确一点更好读）。"""
        if self._tts is not None:
            return self._tts
        import sherpa_onnx

        root = self.model_dir
        model = find_model_file(root)
        if not model:
            raise FileNotFoundError("找不到 TTS 模型（*.onnx）：%s" % root)
        rule_fsts = ",".join(
            os.path.join(root, name)
            for name in ("date.fst", "number.fst",
                         "phone.fst", "new_heteronym.fst")
            if os.path.exists(os.path.join(root, name))
        )
        dict_dir = os.path.join(root, "dict")
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=model,
                    lexicon=os.path.join(root, "lexicon.txt"),
                    tokens=os.path.join(root, "tokens.txt"),
                    dict_dir=dict_dir if os.path.isdir(dict_dir) else "",
                ),
                num_threads=self.threads,
                provider="cpu",
            ),
            rule_fsts=rule_fsts,
            max_num_sentences=1,
        )
        self._tts = sherpa_onnx.OfflineTts(config)
        return self._tts

    def warmup(self):
        """启动时先合成一句，把模型加载的 0.5 秒挪出第一句话。"""
        self._synth_wav("好")

    # ---------- 合成 ----------

    def _synth_wav(self, text):
        """串行合成一句话，返回 WAV 字节。"""
        with self._lock:
            tts = self._ensure_locked()
            audio = tts.generate(text, sid=self.speaker, speed=self.speed)
            return _encode_wav(audio.samples, audio.sample_rate)

    async def iter_bytes(self, text):
        """设备链路：吐一段**响度已适配小喇叭**的 WAV，交给 device_audio 转 Opus。

        设备不走 mp3 那条路，所以 EQ/响度必须在这里做；否则网页端听着正常、
        设备上又变回「小而闷」。同样的 ffmpeg 滤镜链，只是输出 WAV。
        """
        text = speakable(text).strip()
        if not text:
            return
        wav = await asyncio.to_thread(self._synth_wav, text)
        if not wav:
            return
        shaped = await asyncio.to_thread(_shape_wav, wav)
        yield shaped or wav

    async def synthesize_bytes(self, text):
        """网页 / CLI：返回 mp3（无 ffmpeg 时返回 WAV）。"""
        text = speakable(text).strip()
        if not text:
            return b""
        wav = await asyncio.to_thread(self._synth_wav, text)
        if not wav:
            return b""
        mp3 = await asyncio.to_thread(_wav_to_mp3, wav)
        if mp3 is None:
            self.mime = "audio/wav"
            return wav
        return mp3


def from_config():
    """按 .env 建一个本地 TTS（不检查模型是否存在，交给 warmup 抛）。"""
    from config import (TTS_LOCAL_MODEL_DIR, TTS_LOCAL_SPEAKER,
                        TTS_LOCAL_SPEED, TTS_LOCAL_THREADS)

    return LocalTTS(
        TTS_LOCAL_MODEL_DIR,
        speaker=TTS_LOCAL_SPEAKER,
        threads=TTS_LOCAL_THREADS,
        speed=TTS_LOCAL_SPEED,
    )
