"""本地 TTS（D145）：不加载真模型，只验接线与降级。

真模型的音质/速度在服务器上实测（RTF 0.15–0.19），pytest 里没必要拖 130MB 进来；
这里守住三件事：① 字节真的是 WAV 且能被 device_audio 转走；② 空文本不合成；
③ 模型缺失时 build_tts 回落 edge 而不是把服务起崩。
"""
import asyncio
import io
import wave

import pytest

from adapters import local_tts
from adapters.local_tts import LocalTTS, _pcm16, _encode_wav


class FakeTTS:
    """冒充 sherpa_onnx.OfflineTts，吐固定长度的正弦采样。"""

    sample_rate = 16000

    def __init__(self, seconds=0.3):
        self.seconds = seconds

    def generate(self, text, sid=0, speed=1.0):
        import numpy as np

        n = int(self.sample_rate * self.seconds)
        samples = (0.1 * np.sin(np.linspace(0, 100, n))).tolist()
        return type("Audio", (), {
            "samples": samples, "sample_rate": self.sample_rate,
        })()


def _client(tmp_path, with_model=True):
    client = LocalTTS(str(tmp_path), threads=1)
    if with_model:
        client._tts = FakeTTS()
        client._ensure = lambda: client._tts       # 跳过真模型加载
    return client


def test_encode_wav_is_valid_mono_16bit():
    import numpy as np

    wav = _encode_wav(np.zeros(16000, dtype=np.float32), 16000)
    with wave.open(io.BytesIO(wav), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 16000


def test_pcm16_clips_out_of_range():
    import numpy as np

    data = _pcm16(np.array([-2.0, 0.0, 2.0], dtype=np.float32))
    assert len(data) == 6
    low, mid, high = (int.from_bytes(data[i:i + 2], "little", signed=True)
                      for i in (0, 2, 4))
    assert low == -32767
    assert mid == 0
    assert high == 32767


def test_iter_bytes_yields_wav(tmp_path):
    client = _client(tmp_path)

    async def run():
        return b"".join([chunk async for chunk in client.iter_bytes("该取快递了")])

    data = _wav_ok(run())
    assert data.startswith(b"RIFF")


def _wav_ok(coro):
    data = asyncio.run(coro)
    with wave.open(io.BytesIO(data), "rb") as handle:
        assert handle.getnframes() > 0
    return data


def test_empty_text_makes_no_audio(tmp_path):
    client = _client(tmp_path)

    async def run():
        return [chunk async for chunk in client.iter_bytes("   ")]

    assert asyncio.run(run()) == []
    assert asyncio.run(client.synthesize_bytes("")) == b""


def test_synthesize_bytes_returns_mp3_or_wav(tmp_path, monkeypatch):
    """有 ffmpeg 出 mp3，没有就退回 WAV（并且 mime 跟着变）。"""
    client = _client(tmp_path)
    data = asyncio.run(client.synthesize_bytes("在呢"))
    assert data
    if data.startswith(b"RIFF"):
        assert client.mime == "audio/wav"
    else:
        # ffmpeg 默认会带 ID3 头；没有头时以帧同步 0xFFEx 开头
        assert data.startswith(b"ID3") or data[0] == 0xFF


def test_build_tts_uses_local_when_available(monkeypatch):
    """配了 local 时，build_tts 必须真的用上 from_config 返回的客户端。

    这条是给「写成 LocalTTS.from_config() 导致每次都回落 edge」那次事故补的：
    回落是设计好的降级，所以接错线时服务照常启动、日志里只有一行警告，很容易看漏。
    这里把 from_config 换成一个假实现——只要接对了，它就该被调用并返回结果。
    """
    import tts as tts_module

    class FakeLocal:
        model_dir = "/fake"

        def warmup(self):
            self.warmed = True

    fake = FakeLocal()
    calls = []

    def fake_from_config():
        calls.append(1)
        return fake

    import adapters.local_tts as local_tts_module

    monkeypatch.setattr("config.TTS_BACKEND", "local")
    monkeypatch.setattr(local_tts_module, "from_config", fake_from_config)

    client = tts_module.build_tts()
    assert client is fake              # 没被回落成 edge
    assert calls == [1]                # from_config 真的被调了
    assert getattr(fake, "warmed", False)  # 启动时预热过


def test_build_tts_falls_back_when_model_missing(monkeypatch, tmp_path):
    """模型没下时不能把服务起崩，要回落 edge。"""
    import tts as tts_module

    monkeypatch.setattr(tts_module, "TTS_BACKEND", "local", raising=False)
    # from_config 读的是 config，这里直接改模块内引用
    monkeypatch.setattr("config.TTS_BACKEND", "local")
    monkeypatch.setattr("config.TTS_LOCAL_MODEL_DIR", str(tmp_path / "nope"))
    monkeypatch.setattr("config.TTS_LOCAL_SPEAKER", 0)
    monkeypatch.setattr("config.TTS_LOCAL_THREADS", 1)
    monkeypatch.setattr("config.TTS_LOCAL_SPEED", 1.0)

    client = tts_module.build_tts()
    assert isinstance(client, tts_module.TTS)
