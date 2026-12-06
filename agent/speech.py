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

# ---- 本地 TTS 的字符清洗（D147）----
# sherpa 的 VITS lexicon 只认很少的符号，遇到不认识的会**静默跳过**
# （日志 `Ignore OOV '：'`）——听感是「句子中间少了一截」，真机上很容易被当成模型毛病。
# `tokens.txt` 里只有这 6 个标点：， 。 ！ ？ — …  其余一律要先换掉或删掉。
# 冒号单独处理：`16:30` 要念成「16点30」，不能直接删成「1630」。
_CLOCK_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")
# 成对/落单的引号括号，念出来没意义
_BRACKETS_RE = re.compile(r"[「」『』【】〔〕《》〈〉“”‘’\"'()（）\[\]{}]")
# 破折号统一成模型认识的「—」，省略号统一成「…」
_DASH_RE = re.compile(r"[–―‒﹣－~～]+")
_ELLIPSIS_RE = re.compile(r"\.{3,}")
# 白名单之外的标点：能当停顿的就换成「，」，纯装饰的直接删
_PUNCT_MAP = {
    "：": "，", ":": "，",
    "；": "，", ";": "，",
    "、": "，",
    ",": "，",
    "/": "，", "\\": "，",
    "·": "，", "•": "，",
    "_": "",
    "+": "加", "=": "等于",
    "@": "艾特", "#": "号",
    "&": "和",
    "!": "！", "?": "？",
}
# 箭头、引导符这类拼出来的符号，先整体换掉再逐字处理
_ARROW_RE = re.compile(r"\s*(?:->|=>|→|->)\s*")
_LEAD_RE = re.compile(r"^\s*(?:[-*•·>]+|\d+[.)])\s*")
# 「单位在数字后面」的符号要先摆到数字后面再换字：¥23.5 → 23.5元
_PREFIX_CURRENCY_RE = re.compile(r"([¥$])\s*(\d[\d.,]*)")
_PERCENT_RE = re.compile(r"(\d[\d.,]*)\s*%")
_CURRENCY_NAMES = {"¥": "元", "$": "美元"}
# 单位符号：念出来比留着好（℃ 这类不在 lexicon 里会被跳过）
_UNIT_MAP = {"℃": "度", "℉": "华氏度", "°": "度", "‰": "千分之",
             "×": "乘", "÷": "除以", "≈": "约等于", "≥": "大于等于",
             "≤": "小于等于", "≠": "不等于"}


def speakable(text):
    """把文本清成「本地 TTS 念得出来、且不会吞字」的样子。

    只做替换和删除，不改语序、不改字义；目标是让每个字符都在 `tokens.txt` 里。
    先过 `plain_text` 去 Markdown，再处理标点。
    """
    value = plain_text(text)
    if not value:
        return ""
    # 数值单位先摆正，否则换成汉字后语序会反（「元23.5」「83百分之」）
    value = _PREFIX_CURRENCY_RE.sub(
        lambda m: m.group(2) + _CURRENCY_NAMES.get(m.group(1), ""), value)
    value = _PERCENT_RE.sub(r"百分之\1", value)
    # 时刻：冒号要留到这一步之前换，否则会被当标点删成「1630」
    value = _CLOCK_RE.sub(r"\1点\2", value)
    value = _ELLIPSIS_RE.sub("…", value)
    value = _DASH_RE.sub("—", value)
    value = _ARROW_RE.sub("，", value)
    value = _BRACKETS_RE.sub("", value)
    for src, dst in _UNIT_MAP.items():
        value = value.replace(src, dst)
    for src, dst in _PUNCT_MAP.items():
        value = value.replace(src, dst)
    # 连续标点压成一个，免得念出多个停顿
    value = re.sub(r"[，,]{2,}", "，", value)
    value = re.sub(r"[。！？!?]{2,}", "。", value)
    # 首尾多余的标点
    return value.strip(" ，,。")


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
