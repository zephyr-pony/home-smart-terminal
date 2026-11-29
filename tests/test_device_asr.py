"""设备语音识别（`adapters/device_asr.py`）：不载模型，只验边界行为。

真识别要在服务器上打（模型 228MB），这里保证「没模型就别假装听见」。
"""
import os

import pytest

from adapters.device_asr import SenseVoiceASR, clean_text


def test_clean_text_strips_sensevoice_tags():
    assert clean_text("<|zh|><|NEUTRAL|><|Speech|>明天提醒我交电费") == "明天提醒我交电费"
    assert clean_text("  <|en|>hello  ") == "hello"
    assert clean_text(None) == ""


def test_available_is_false_without_model_dir(tmp_path):
    asr = SenseVoiceASR(str(tmp_path / "nope"))
    assert asr.files_present() is False
    assert asr.available() is False


def test_available_needs_both_files(tmp_path):
    (tmp_path / "model.int8.onnx").write_bytes(b"x")
    asr = SenseVoiceASR(str(tmp_path))
    assert asr.files_present() is False  # 缺 tokens.txt

    (tmp_path / "tokens.txt").write_text("a 1\n", encoding="utf-8")
    assert asr.files_present() is True


def test_available_also_requires_the_runtime(tmp_path):
    """文件齐了但依赖没装（2026-11-29 漏过 numpy）：available() 必须是 False。"""
    (tmp_path / "model.int8.onnx").write_bytes(b"x")
    (tmp_path / "tokens.txt").write_text("a 1\n", encoding="utf-8")
    asr = SenseVoiceASR(str(tmp_path))

    try:
        import sherpa_onnx  # noqa: F401
        import numpy  # noqa: F401
        runtime = True
    except Exception:
        runtime = False

    assert asr.available() is runtime


def test_transcribe_without_model_raises_instead_of_guessing(tmp_path):
    asr = SenseVoiceASR(str(tmp_path / "nope"))
    with pytest.raises(RuntimeError):
        asr.transcribe_pcm(b"\x00\x00")


def test_transcribe_empty_audio_is_empty_text(tmp_path):
    """空音频不载模型、也不算错。"""
    asr = SenseVoiceASR(str(tmp_path))
    assert asr.transcribe_pcm(b"") == ""


def test_pcm_is_converted_to_float_range():
    np = pytest.importorskip("numpy")
    from adapters.device_asr import _to_float32

    samples = _to_float32(np.array([0, 16384, -16384, 32767], dtype="int16").tobytes())
    assert samples.dtype == np.float32
    assert samples[0] == pytest.approx(0.0)
    assert samples[1] == pytest.approx(0.5, abs=1e-4)
    assert samples[2] == pytest.approx(-0.5, abs=1e-4)
    assert samples[3] <= 1.0


def test_default_model_dir_points_into_data():
    """默认路径必须跟着 DATA_DIR 走（space/容器迁移时不用改配置）。"""
    import config

    assert os.path.abspath(config.DEVICE_ASR_MODEL_DIR).startswith(
        os.path.abspath(config.DATA_DIR)
    )
