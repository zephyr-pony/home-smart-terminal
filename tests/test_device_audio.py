"""设备下行音频（`adapters/device_audio.py`）：Ogg 拆包是纯计算，转码要 ffmpeg。"""
import asyncio

import pytest

from adapters import device_audio, opus_codec


def _ogg_page(payload, sequence=0, header_type=0):
    """拼一个最小的 Ogg 页（拆包只看 "OggS" + lacing，不校验 CRC）。"""
    lacing = [len(payload)]
    assert lacing[0] < 255
    header = (
        b"OggS" + bytes([0, header_type])
        + (0).to_bytes(8, "little")          # granule
        + (1).to_bytes(4, "little")          # serial
        + sequence.to_bytes(4, "little")
        + b"\x00\x00\x00\x00"                # crc（不校验）
        + bytes([len(lacing)]) + bytes(lacing)
    )
    return header + payload


def test_ogg_packets_split_by_lacing():
    data = (
        _ogg_page(b"OpusHead")
        + _ogg_page(b"OpusTags")
        + _ogg_page(b"\x11\x22", sequence=2)
        + _ogg_page(b"\x33\x44", sequence=3)
    )

    assert opus_codec.iter_ogg_packets(data) == [
        b"OpusHead", b"OpusTags", b"\x11\x22", b"\x33\x44",
    ]
    assert opus_codec.audio_packets(data) == [b"\x11\x22", b"\x33\x44"]


def test_ogg_parser_ignores_truncated_pages():
    data = _ogg_page(b"\x11\x22") + b"OggS\x00"
    assert opus_codec.audio_packets(data) == [b"\x11\x22"]


def test_ffmpeg_is_reported_honestly():
    assert isinstance(device_audio.ffmpeg_available(), bool)


requires_ffmpeg = pytest.mark.skipif(
    not device_audio.ffmpeg_available(), reason="这台机器没有 ffmpeg"
)


@requires_ffmpeg
def test_mp3_to_opus_packets_rejects_garbage():
    with pytest.raises(RuntimeError):
        asyncio.run(device_audio.mp3_to_opus_packets(b"not an mp3"))
