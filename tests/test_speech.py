"""本地 TTS 的文本清洗（D147）：每个字符都得是模型认识的。

真机踩到：模型回「现在 16:30：今天…」，`：` 不在 lexicon 里，sherpa **静默跳过**，
听感是句子中间少一截，很容易被当成模型的毛病。这里的守则是：
`speakable()` 的输出里，除汉字/字母/数字外，只允许出现 `tokens.txt` 里那几个标点。
"""
import re
import unittest

from agent.speech import speakable, plain_text

# sherpa-onnx vits-zh-ll 的 tokens.txt 里只有这几个标点（其余是注音符号）
MODEL_PUNCT = set("，。！？—…")
# 汉字、字母、数字、空格、小数点
ALLOWED_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9.\s]")

CASES = [
    ("现在 16:30：今天有几件事", "现在 16点30，今天有几件事"),
    ("好的，**提醒**你：明天下午三点（周三）取快递", None),
    ("户号是 87654321，余额 ¥23.5", None),
    ("温度 12—15℃，湿度 83%", None),
    ("A/B 两种方案…你选一个", None),
    ("「取快递」这条已经完成了", None),
    ("进度 50%, 预计 3.5 小时", None),
    ("【提醒】交电费 -> 明天 15:00!", None),
    ("他说：“好的”，然后走了。", None),
    ("单价 12.5 元/斤 × 3 斤 = 37.5 元", None),
]


class SpeakableTest(unittest.TestCase):
    def test_no_char_outside_model_vocab(self):
        """输出里不许出现模型不认识的标点——这是「吃字」的根因。"""
        for text, _ in CASES:
            out = speakable(text)
            bad = [ch for ch in out
                   if not ALLOWED_RE.match(ch) and ch not in MODEL_PUNCT]
            self.assertEqual(bad, [], "%r 清洗后还剩下 %r" % (text, bad))

    def test_clock_becomes_chinese(self):
        self.assertIn("16点30", speakable("现在 16:30"))
        self.assertIn("15点00", speakable("明天 15:00"))

    def test_currency_and_percent_order(self):
        self.assertIn("23.5元", speakable("余额 ¥23.5"))
        self.assertIn("百分之83", speakable("湿度 83%"))

    def test_markdown_removed(self):
        out = speakable("好的，**提醒**你")
        self.assertNotIn("*", out)
        self.assertIn("提醒", out)

    def test_empty_and_blank(self):
        self.assertEqual(speakable(""), "")
        self.assertEqual(speakable("   "), "")
        self.assertEqual(speakable(None), "")

    def test_keeps_meaning(self):
        """清洗不是删内容：字数不该明显变少。"""
        text = "明天下午三点提醒你取快递，别忘了带身份证。"
        out = speakable(text)
        # 只允许少掉标点，汉字一个都不能少
        for ch in re.findall(r"[\u4e00-\u9fff]", text):
            self.assertIn(ch, out, "汉字 %r 被吞掉了" % ch)

    def test_plain_text_unchanged(self):
        """plain_text 的旧行为不能被这次改动破坏。"""
        self.assertEqual(plain_text("# 标题"), "标题")
        self.assertEqual(plain_text("- 一条"), "一条")
        self.assertEqual(plain_text("[文字](http://x)"), "文字")


if __name__ == "__main__":
    unittest.main()
