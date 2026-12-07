"""TTS 兜底（D151）：默认 edge 主用，本地 VITS 兜底。

这些用例都不碰真接口：主/备都用假实现，只验切换规则和
「已经出声的一轮不重头再来」这两件容易写错的事。
"""
import asyncio

import pytest

import tts as tts_module


class BrokenPrimary:
    mime = "audio/mpeg"

    def __init__(self):
        self.calls = 0

    async def synthesize_bytes(self, text):
        self.calls += 1
        raise RuntimeError("edge down")

    async def iter_bytes(self, text):
        self.calls += 1
        raise RuntimeError("edge down")


class FakeBackup:
    mime = "audio/wav"

    def __init__(self):
        self.calls = 0

    async def synthesize_bytes(self, text):
        self.calls += 1
        return b"local"

    async def iter_bytes(self, text):
        self.calls += 1
        yield b"local"


def _wrapper(primary, backup):
    return tts_module.FallbackTTS(primary, lambda: backup, retry_seconds=60)


def test_edge_failure_switches_to_local_and_updates_mime():
    primary = BrokenPrimary()
    backup = FakeBackup()
    client = _wrapper(primary, backup)

    data = asyncio.run(client.synthesize_bytes("在呢"))
    assert data == b"local"
    assert client.mime == "audio/wav"
    assert primary.calls == 1 and backup.calls == 1

    # 熔断窗口内不再等一次 edge 超时，直接走本地
    assert asyncio.run(client.synthesize_bytes("下一句")) == b"local"
    assert primary.calls == 1
    assert backup.calls == 2


def test_real_edge_primary_success_keeps_mime():
    class EdgeOK:
        mime = "audio/mpeg"

        def __init__(self):
            self.calls = 0

        async def synthesize_bytes(self, text):
            self.calls += 1
            return b"edge"

        async def iter_bytes(self, text):
            self.calls += 1
            yield b"edge"

    backup = FakeBackup()
    client = _wrapper(EdgeOK(), backup)

    assert asyncio.run(client.synthesize_bytes("你好")) == b"edge"
    assert client.mime == "audio/mpeg"
    assert backup.calls == 0


def test_iter_bytes_does_not_replay_after_partial_audio():
    """已经吐过音频再失败：这一轮就断，不能从头用本地再念一遍。"""

    class PartialPrimary:
        mime = "audio/mpeg"

        async def iter_bytes(self, text):
            yield b"half"
            raise RuntimeError("edge died mid-stream")

        async def synthesize_bytes(self, text):
            raise RuntimeError("edge died mid-stream")

    backup = FakeBackup()
    client = _wrapper(PartialPrimary(), backup)
    chunks = []

    async def run():
        async for chunk in client.iter_bytes("一句话"):
            chunks.append(chunk)

    with pytest.raises(RuntimeError):
        asyncio.run(run())
    assert chunks == [b"half"]
    assert backup.calls == 0

    # 但下一轮已经切到本地
    assert asyncio.run(client.synthesize_bytes("下一句")) == b"local"
    assert backup.calls == 1


def test_iter_bytes_falls_back_before_any_audio():
    class FailBeforeAudio:
        mime = "audio/mpeg"

        async def iter_bytes(self, text):
            raise RuntimeError("connect failed")
            yield  # pragma: no cover

    backup = FakeBackup()
    client = _wrapper(FailBeforeAudio(), backup)

    async def run():
        return [chunk async for chunk in client.iter_bytes("在呢")]

    assert asyncio.run(run()) == [b"local"]
    assert client.mime == "audio/wav"


def test_build_tts_defaults_to_edge_with_local_fallback(monkeypatch):
    monkeypatch.setattr("config.TTS_BACKEND", "edge")
    backup = FakeBackup()
    monkeypatch.setattr(tts_module, "_local_backup_factory", lambda: (lambda: backup))

    client = tts_module.build_tts()
    assert isinstance(client, tts_module.FallbackTTS)
    assert isinstance(client.primary, tts_module.TTS)
    assert client._backup_client() is backup


def test_build_tts_edge_without_model_returns_plain_tts(monkeypatch, tmp_path):
    monkeypatch.setattr("config.TTS_BACKEND", "edge")
    monkeypatch.setattr("config.TTS_LOCAL_MODEL_DIR", str(tmp_path / "nope"))

    client = tts_module.build_tts()
    assert type(client) is tts_module.TTS
