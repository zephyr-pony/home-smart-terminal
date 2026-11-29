"""设备下行音频（`adapters/device_audio.py`）：切帧是纯计算，编解码要 libopus。"""
import asyncio
import math
import struct

import pytest

from adapters import device_audio, opus_codec

requires_opus = pytest.mark.skipif(
    not opus_codec.available(), reason="这台机器没有 libopus"
)


def test_pcm_frames_pads_the_last_frame():
    """Opus 只吃整帧：最后不满一帧要补零，否则编码会报长度不对。"""
    frames = list(opus_codec.pcm_frames(b"\x01\x02" * 5, 4))

    assert len(frames) == 3
    assert all(len(frame) == 4 for frame in frames)
    assert frames[-1] == b"\x01\x02\x00\x00"


def test_pcm_frames_rejects_a_bad_frame_size():
    with pytest.raises(ValueError):
        list(opus_codec.pcm_frames(b"\x00\x00", 0))


def _tone(ms=180, rate=24000):
    samples = [
        int(8000 * math.sin(2 * math.pi * 440 * index / rate))
        for index in range(rate // 1000 * ms)
    ]
    return struct.pack("<%dh" % len(samples), *samples)


@requires_opus
def test_encoder_produces_one_packet_per_frame():
    pcm = _tone(ms=180)  # 3 帧（60ms）
    packets = list(device_audio.encode_frames(pcm))

    assert len(packets) == 3
    assert all(packet for packet in packets)
    # 24kbps / 60ms ≈ 180 字节；只要不是空包也不是原始 PCM 的 2880 字节
    assert all(20 <= len(packet) <= 600 for packet in packets)


@requires_opus
def test_encode_then_decode_gives_back_three_frames():
    pcm = _tone(ms=180)
    packets = list(device_audio.encode_frames(pcm))

    decoded = opus_codec.decode_frames(packets)

    # 用 16k 解码器解 24k 的包：libopus 自己重采样，3 帧 × 60ms × 16000 × 2 字节
    assert len(decoded) == 3 * 960 * 2


def test_ffmpeg_is_reported_honestly():
    assert isinstance(device_audio.ffmpeg_available(), bool)


@pytest.mark.skipif(not device_audio.ffmpeg_available(),
                    reason="这台机器没有 ffmpeg")
def test_mp3_to_pcm_rejects_garbage():
    with pytest.raises(RuntimeError):
        asyncio.run(device_audio.mp3_to_pcm(b"not an mp3"))
