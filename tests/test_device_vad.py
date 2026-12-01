"""设备语音的「说完了」判断（silero VAD）不需要真模型：把 VAD 换成假的就能测逻辑。"""
import pytest

from adapters import device_vad


class _FakeVad:
    def __init__(self, speech=True):
        self.speech = speech
        self.resets = 0

    def accept_waveform(self, samples):
        # sherpa-onnx 2.0.3 的签名只有 samples（采样率在 VadModelConfig 里）
        assert len(samples) > 0

    def is_speech_detected(self):
        return self.speech

    def reset(self):
        self.resets += 1


class _FakeDecoder:
    def __init__(self, fail=False):
        self.fail = fail

    def decode(self, packet):
        if self.fail:
            raise RuntimeError("坏包")
        return b"\x00\x00" * 960


def _endpointer(monkeypatch, speech=True, silence_ms=600, fail_decode=False):
    pointer = device_vad.Endpointer("/nowhere/silero_vad.onnx", silence_ms)
    fake_vad = _FakeVad(speech)
    # 跳过模型载入（单测机器上没有 onnx 模型），直接注入两个假实现
    monkeypatch.setattr(pointer, "files_present", lambda: True)
    monkeypatch.setattr(
        pointer, "_load", lambda: (fake_vad, _FakeDecoder(fail_decode))
    )
    # 真实 _load 会把两个对象挂到实例上（reset 要用），这里也一样
    pointer._vad = fake_vad
    pointer._decoder = _FakeDecoder(fail_decode)
    return pointer, fake_vad


def test_silence_before_any_speech_never_ends_the_turn(monkeypatch):
    """用户还没开口：一直安静不算「说完了」，否则一唤醒就把麦克风关掉。"""
    pointer, _ = _endpointer(monkeypatch, speech=False)
    for _ in range(40):
        assert pointer.feed(b"packet") is False
    assert pointer.heard_speech is False


def test_speaking_is_per_frame_not_a_latch(monkeypatch):
    """待机计时看「这一帧还在说话」，不看 `heard_speech` 那个闩。

    2026-12-01 真机：一轮说完后 `heard_speech` 仍是 True，`_touch()` 被每帧调用，
    设备十几分钟不回待机，还把自己播的话当成新问题。
    """
    pointer, fake_vad = _endpointer(monkeypatch, speech=True, silence_ms=600)
    for _ in range(5):
        pointer.feed(b"packet")
    assert pointer.heard_speech is True
    assert pointer.speaking is True

    fake_vad.speech = False
    pointer.feed(b"packet")        # 第一帧静音：还没说完，但已经不是「在说话」
    assert pointer.heard_speech is True    # 闩还立着
    assert pointer.speaking is False       # 但这一帧不是语音


def test_silence_after_speech_ends_the_turn(monkeypatch):
    pointer, fake_vad = _endpointer(monkeypatch, speech=True, silence_ms=600)

    # 说 300ms（5 帧）：只有语音，不收尾
    for _ in range(5):
        assert pointer.feed(b"packet") is False
    assert pointer.heard_speech is True

    # 转静音：540ms 还不够
    fake_vad.speech = False
    for _ in range(9):
        assert pointer.feed(b"packet") is False
    # 600ms 到了
    assert pointer.feed(b"packet") is True


def test_short_noise_does_not_count_as_speech(monkeypatch):
    """咳一声（不足 250ms）不算开口，后面静音也不该收尾。"""
    pointer, fake_vad = _endpointer(monkeypatch, speech=True)
    assert pointer.feed(b"packet") is False  # 60ms
    fake_vad.speech = False
    for _ in range(20):
        assert pointer.feed(b"packet") is False
    assert pointer.heard_speech is False


def test_broken_packet_is_not_an_end_of_speech(monkeypatch):
    pointer, _ = _endpointer(monkeypatch, speech=True, fail_decode=True)
    assert pointer.feed(b"bad") is False


def test_reset_clears_the_counters(monkeypatch):
    pointer, fake_vad = _endpointer(monkeypatch, speech=True)
    for _ in range(5):
        pointer.feed(b"packet")
    assert pointer.heard_speech is True
    pointer.reset()
    assert pointer.heard_speech is False
    assert fake_vad.resets == 1


def test_missing_model_raises_instead_of_pretending(monkeypatch):
    pointer = device_vad.Endpointer("")
    assert pointer.files_present() is False
    with pytest.raises(RuntimeError):
        pointer.feed(b"packet")
