"""把回复里的 Markdown 去掉再念/再上屏。

为什么不在提示词里写「不要用 Markdown」：网页端渲染 Markdown 是好事（列表、加粗
看着清楚），只是语音端不该把 `**` 念成「星号」。念之前处理一次，比限制模型的
表达方式更稳——2026-11-30 真机上问「今天有什么提醒」，回答里的 **取快递**
被原样念了出来。
"""
import re

# [文字](链接) → 文字（念链接没有意义）
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# 行首标题井号与引用符号
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?", re.M)
# 列表符号：留数字（「1.」念出来是一），去掉 - * • 这类
_BULLET_RE = re.compile(r"^\s{0,3}[-*•]\s+", re.M)
# 加粗/斜体/行内代码的记号本身不发音
_EMPHASIS_RE = re.compile(r"[*`]+")


def _table_row(line):
    """表格行只留单元格，念出来是「a，b」而不是一串竖线。"""
    cells = [cell.strip() for cell in line.split("|")]
    return "，".join(cell for cell in cells if cell)


def plain_text(text):
    """给语音和字幕用的纯文本。只是去掉记号，不改字。"""
    value = str(text or "")
    if not value:
        return ""
    value = _LINK_RE.sub(r"\1", value)
    value = _HEADING_RE.sub("", value)
    value = _QUOTE_RE.sub("", value)
    value = _BULLET_RE.sub("", value)
    value = _EMPHASIS_RE.sub("", value)
    if "|" in value:
        value = "\n".join(
            _table_row(line) if "|" in line else line
            for line in value.split("\n")
        )
    return value
