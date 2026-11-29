"""Opus 解码（`adapters/opus_codec.py`）：没有 libopus（Windows 开发机）就跳过。"""
import pytest

from adapters import opus_codec

requires_opus = pytest.mark.skipif(
    not opus_codec.available(), reason="这台机器没有 libopus"
)


def test_available_is_a_boolean():
    assert isinstance(opus_codec.available(), bool)


@requires_opus
def test_decoding_garbage_yields_no_audio():
    """坏包不该让整句挂掉：跳过这一帧，返回已经解出来的部分。"""
    assert opus_codec.decode_frames([b"not an opus packet"]) == b""


@requires_opus
def test_decoder_rejects_bad_packets_without_crashing():
    decoder = opus_codec.OpusDecoder()
    try:
        with pytest.raises(RuntimeError):
            decoder.decode(b"not an opus packet")
    finally:
        decoder.close()
