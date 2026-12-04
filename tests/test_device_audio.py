"""设备下行音频（`adapters/device_audio.py`）：Ogg 拆包是纯计算，转码要 ffmpeg。"""
import asyncio
import subprocess
import time

import pytest

from adapters import device_audio, opus_codec


@pytest.fixture(autouse=True)
def _clear_phrase_cache():
    """短句缓存是模块级的：每个用例从空开始，别让上一个用例的「你好」命中。"""
    device_audio._phrase_cache.clear()
    yield
    device_audio._phrase_cache.clear()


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


def test_ogg_reader_handles_fragments():
    """边合成边下发时数据是一小段一小段到的：半页先攒着，凑齐再吐。"""
    data = (
        _ogg_page(b"OpusHead")
        + _ogg_page(b"OpusTags")
        + _ogg_page(b"\x11\x22", sequence=2)
        + _ogg_page(b"\x33\x44", sequence=3)
    )
    reader = opus_codec.OggPacketReader()
    got = []
    for start in range(0, len(data), 5):
        got.extend(reader.feed(data[start:start + 5]))

    assert got == [b"OpusHead", b"OpusTags", b"\x11\x22", b"\x33\x44"]


def test_ogg_reader_waits_for_a_complete_page():
    page = _ogg_page(b"\x11\x22")
    reader = opus_codec.OggPacketReader()

    assert reader.feed(page[:-1]) == []
    assert reader.feed(page[-1:]) == [b"\x11\x22"]


def test_ffmpeg_is_reported_honestly():
    assert isinstance(device_audio.ffmpeg_available(), bool)


requires_ffmpeg = pytest.mark.skipif(
    not device_audio.ffmpeg_available(), reason="这台机器没有 ffmpeg"
)


@requires_ffmpeg
def test_mp3_to_opus_packets_rejects_garbage():
    with pytest.raises(RuntimeError):
        asyncio.run(device_audio.mp3_to_opus_packets(b"not an mp3"))


def _mp3_bytes(tmp_path, seconds=2.0):
    """用 ffmpeg 造一段真的 mp3（假 TTS 得有东西可喂）。"""
    path = str(tmp_path / "tone.mp3")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=%s" % seconds,
         "-c:a", "libmp3lame", "-b:a", "48k", "-ar", "24000", "-ac", "1", path],
        check=True,
    )
    with open(path, "rb") as handle:
        return handle.read()


@requires_ffmpeg
def test_first_packet_comes_out_before_the_sentence_is_finished(tmp_path):
    """整句合成完再转码，首包要等 1 秒以上；流式之后首包在合成中途就出来了。

    这是 2026-11-30 那次改造的全部意义：不改变「说什么」，只把「什么时候开始说」
    提前。
    """
    data = _mp3_bytes(tmp_path)
    fed = {}

    class SlowTTS:
        async def iter_bytes(self, text):
            step = max(1, len(data) // 8)
            for start in range(0, len(data), step):
                yield data[start:start + step]
                await asyncio.sleep(0.05)
            fed["at"] = time.monotonic()

    async def main():
        times = []
        async for packet in device_audio.synthesize_opus("你好", SlowTTS()):
            times.append(time.monotonic())
        assert packet
        return times

    started = time.monotonic()
    times = asyncio.run(main())

    assert times, "至少得有一个包"
    first_at = times[0] - started
    feed_seconds = fed["at"] - started
    assert feed_seconds > 0.3              # 这段 mp3 是慢慢喂进去的
    assert first_at < feed_seconds - 0.1   # 首包没等合成完


@requires_ffmpeg
def test_synthesize_opus_works_with_a_client_that_only_has_synthesize_bytes(
        tmp_path):
    """老接口（只有整段合成）也要能出声：退化成「整段转」，行为不变。"""
    data = _mp3_bytes(tmp_path, seconds=0.5)

    class BatchTTS:
        async def synthesize_bytes(self, text):
            return data

    async def main():
        packets = [p async for p in device_audio.synthesize_opus(
            "你好", BatchTTS())]
        return packets

    packets = asyncio.run(main())
    assert packets


@requires_ffmpeg
def test_short_phrase_is_reused_from_cache(tmp_path):
    """D117：固定的短句（唤醒应答）第一次播完就记住，第二次不再找 edge-tts。"""
    data = _mp3_bytes(tmp_path, seconds=0.3)

    class CountingTTS:
        def __init__(self):
            self.calls = 0

        async def iter_bytes(self, text):
            self.calls += 1
            yield data

    tts = CountingTTS()

    async def main():
        first = [p async for p in device_audio.synthesize_opus(
            "在呢，你说。", tts)]
        second = [p async for p in device_audio.synthesize_opus(
            "在呢，你说。", tts)]
        return first, second

    first, second = asyncio.run(main())

    assert tts.calls == 1
    assert second == first
    assert device_audio.cached_phrases() == ["在呢，你说。"]


@requires_ffmpeg
def test_long_text_is_not_cached(tmp_path):
    """长句不缓存：内容多变，缓存只会白占内存。"""
    data = _mp3_bytes(tmp_path, seconds=0.3)
    long_text = "这是一段明显超过二十四个字的回答内容，用来确认它不会被缓存下来。"

    class CountingTTS:
        def __init__(self):
            self.calls = 0

        async def iter_bytes(self, text):
            self.calls += 1
            yield data

    tts = CountingTTS()

    async def main():
        for _ in range(2):
            async for _packet in device_audio.synthesize_opus(long_text, tts):
                pass

    asyncio.run(main())

    assert tts.calls == 2
    assert device_audio.cached_phrases() == []
