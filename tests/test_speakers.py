"""声纹库：只存名字 + embedding，认不出来比叫错人好。"""
import pytest

from domain.speakers import Speakers


def test_enroll_and_identify_the_same_voice():
    store = Speakers(":memory:", threshold=0.6)
    store.enroll("峰哥", [1.0, 0.0, 0.0])

    match, score = store.identify([0.99, 0.01, 0.0])
    assert match and match["name"] == "峰哥"
    assert score > 0.99


def test_enroll_twice_updates_instead_of_duplicating():
    store = Speakers(":memory:")
    store.enroll("峰哥", [1.0, 0.0])
    result = store.enroll("峰哥", [0.0, 1.0])

    assert result["replaced"] is True
    assert store.count() == 1
    match, _ = store.identify([0.0, 1.0])
    assert match["name"] == "峰哥"


def test_below_the_threshold_is_not_recognised():
    store = Speakers(":memory:", threshold=0.6)
    store.enroll("峰哥", [1.0, 0.0])

    match, score = store.identify([0.0, 1.0])
    assert match is None
    assert score == pytest.approx(0.0, abs=1e-6)


def test_two_similar_voices_are_not_guessed():
    """两个人分不开时宁可认不出：叫错人比不认伤得多。"""
    store = Speakers(":memory:", threshold=0.5, margin=0.1)
    store.enroll("爸爸", [1.0, 0.0])
    store.enroll("妈妈", [0.98, 0.02])

    match, _ = store.identify([0.99, 0.01])
    assert match is None


def test_dimension_mismatch_is_skipped():
    store = Speakers(":memory:", threshold=0.1)
    store.enroll("峰哥", [1.0, 0.0, 0.0])

    match, score = store.identify([1.0, 0.0])
    assert match is None
    assert score == 0.0


def test_remove_and_list():
    store = Speakers(":memory:")
    store.enroll("峰哥", [1.0, 0.0])
    assert [row["name"] for row in store.all()] == ["峰哥"]
    assert store.remove("峰哥") is True
    assert store.remove("峰哥") is False
    assert store.count() == 0


def test_empty_name_or_embedding_is_rejected():
    store = Speakers(":memory:")
    with pytest.raises(ValueError):
        store.enroll("  ", [1.0, 0.0])
    with pytest.raises(ValueError):
        store.enroll("峰哥", [])
