"""念之前把 Markdown 去掉（2026-11-30 真机：回答里的 `**取快递**` 被念成星号）。"""
from agent.speech import plain_text


def test_bold_markers_removed_but_text_kept():
    assert plain_text("就这两件：\n1. **取快递**：11月25号\n2. **交电费**") == (
        "就这两件：\n1. 取快递：11月25号\n2. 交电费"
    )


def test_inline_code_and_links():
    assert plain_text("跑 `scripts/doctor.py` 看 `doctor`") == (
        "跑 scripts/doctor.py 看 doctor"
    )
    assert plain_text("见[文档](https://example.com/a)") == "见文档"


def test_headings_quotes_bullets_and_tables():
    assert plain_text("## 今天\n> 引用\n- 一项\n| a | b |") == (
        "今天\n引用\n一项\na，b"
    )


def test_plain_text_is_idempotent():
    text = "**重点** 和 `代码`"
    assert plain_text(plain_text(text)) == plain_text(text)
