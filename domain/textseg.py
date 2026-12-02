"""中文检索的分词口径：逐字空格化。

FTS5 的 unicode61 分词器不切中文，会把整串当一个词；逐字空格化之后
「电饭煲」就能被「饭煲」「煲」命中。记忆检索和文档检索共用这一份，
别各写一遍——两处口径一旦不同，同一个问题在两个库里会给出不同答案。
"""


def segment(text):
    """把中文/数字串逐字符空格化，供 FTS5 检索。"""
    return " ".join(ch for ch in str(text or "") if not ch.isspace())
