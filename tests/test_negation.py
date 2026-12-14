"""否定判定的纯函数测试。

这段逻辑被改错过四次，所以单独成文件、单独成模块。测试直接打
``memlane.compiler.negation``，不经过 Extractor —— 判定本身与 Atom、
Scope、数据库都无关，混在一起测只会让失败原因变得含糊。

四类用例，对应四次真实的错：

1. 基础否定（否定词在前 / 在后）
2. 时间标记豁免（"X 起就不用"是陈述事实）
3. 跨分句隔离（同句两件事，否定不能串到另一件事上）
4. 理由从句识别（"MySQL 太弱"是被否定的对象）
"""

import unittest

from memlane.compiler.negation import (
    clauses_span_delimiter,
    contains_reason_marker,
    has_negation,
    is_negated_for,
    split_clauses,
)


class SplitClausesCase(unittest.TestCase):

    def test_splits_on_each_chinese_punctuation(self):
        self.assertEqual(split_clauses("甲，乙；丙。丁"),
                         ["甲", "乙", "丙", "丁"])

    def test_drops_empty_segments(self):
        # 「。。。」会产生空片段，不能占位
        self.assertEqual(split_clauses("。。。"), [])

    def test_keeps_single_clause_intact(self):
        self.assertEqual(split_clauses("部署安排在周四"), ["部署安排在周四"])

    def test_rejects_non_string(self):
        from memlane.contract.errors import MemlaneError
        with self.assertRaises(MemlaneError):
            split_clauses(None)


class HasNegationCase(unittest.TestCase):

    def test_detects_each_marker(self):
        for sentence in ["不要用 Oracle", "别发邮件", "禁止周五上线",
                         "避免周末发布", "不能用默认端口",
                         "不允许提交到 main", "不许动生产库",
                         "不得跳过测试", "严禁直接推主干"]:
            with self.subTest(sentence=sentence):
                self.assertTrue(has_negation(sentence))

    def test_plain_sentence_has_none(self):
        self.assertFalse(has_negation("部署安排在周四"))


class BasicNegationCase(unittest.TestCase):

    def test_marker_before_value(self):
        self.assertTrue(is_negated_for("不要用 Oracle", "Oracle"))

    def test_marker_after_value(self):
        # 中文允许后置：「周五不要动」仍然是禁止周五
        self.assertTrue(is_negated_for("周五不要动数据库", "周五"))

    def test_value_absent(self):
        self.assertFalse(is_negated_for("不要用 Oracle", "MySQL"))

    def test_empty_value(self):
        self.assertFalse(is_negated_for("不要用 Oracle", ""))

    def test_sentence_without_marker(self):
        self.assertFalse(is_negated_for("我们用 Oracle", "Oracle"))


class TimeMarkExemptionCase(unittest.TestCase):
    """时间标记豁免 —— 第一次真正把误判率降下来的改动。

    核心反例：``Go 1.22 起就不用循环变量了``。
    「不用」在这里是"从此不需要"，不是"不许用"。如果判成否定，
    ``stack.runtime.version`` 会被改写成 avoid 键，用户查"我们用什么
    Go 版本"时什么都查不到。
    """

    def test_qi_jiu_pattern(self):
        # 「起就」组合曾漏匹配：早期正则写成 [\s\d.]{0,6}$ 抓不到「起就」
        self.assertFalse(is_negated_for(
            "Go 1.22 起就不用循环变量了", "Go 1.22"))

    def test_zhi_hou_pattern(self):
        self.assertFalse(is_negated_for(
            "改成 UTF-8 之后就不用 GBK 了", "GBK"))

    def test_cong_year_qi(self):
        self.assertFalse(is_negated_for(
            "Rust 从 2021 起就不用 extern crate 了", "2021"))

    def test_real_negation_after_time_mark_still_counts(self):
        """时间标记只豁免它修饰的那个否定词，不能豁免后面的真否定。

        「Python 3.11 起就不用循环变量了，**别**写那套老代码」——
        前半句豁免，后半句的「别」是真的。
        只看第一个否定词会得出"整句无否定"的错误结论。
        """
        self.assertTrue(is_negated_for(
            "Python 3.11 起就不用循环变量了，别写那套老代码", "那套老代码"))

    def test_time_mark_requires_adjacency(self):
        """时间标记必须紧贴否定词，中间隔着别的内容就不豁免。

        「起」离「不用」太远时（「起这件事……我们不用 X」），
        不构成"从 X 起不用"的结构。
        """
        self.assertTrue(is_negated_for(
            "从周一谈起，我们不用 Oracle", "Oracle"))


class CrossClauseIsolationCase(unittest.TestCase):
    """跨分句隔离 —— 修掉「一个否定吃掉整句」的误判。"""

    def test_negation_does_not_leak_to_other_clause(self):
        # 这句曾让 deploy.window 被判否定，真实的部署窗口凭空消失
        self.assertFalse(is_negated_for(
            "部署只在周四，不要周一动生产", "周四"))

    def test_negation_applies_within_its_own_clause(self):
        self.assertTrue(is_negated_for(
            "部署只在周四，不要周一动生产", "周一"))

    def test_two_independent_negations(self):
        s = "别在周五发版，也别动生产库"
        self.assertTrue(is_negated_for(s, "周五"))
        self.assertTrue(is_negated_for(s, "生产库"))


class ReasonClauseCase(unittest.TestCase):
    """理由从句识别 —— 修掉「改口的理由被当成新决定」。

    最坏的一类错误在这里：用户说「改回 PostgreSQL，MySQL 太弱」，
    系统记下 mysql。用户说得清清楚楚，系统存了相反的结论。
    """

    def test_explicit_reason_word(self):
        self.assertTrue(contains_reason_marker("，因为 MySQL"))
        self.assertTrue(contains_reason_marker("，由于历史原因"))
        self.assertTrue(contains_reason_marker("，理由是维护成本"))

    def test_negative_evaluation(self):
        self.assertTrue(contains_reason_marker("MySQL 的 JSON 支持太弱"))
        self.assertTrue(contains_reason_marker("这个库太老了"))
        self.assertTrue(contains_reason_marker("那个方案坑多"))

    def test_plain_transition_is_not_a_reason(self):
        self.assertFalse(contains_reason_marker("，然后我们"))

    def test_enumeration_is_not_a_reason(self):
        self.assertFalse(contains_reason_marker("或周四"))


class DelimiterSpanCase(unittest.TestCase):

    def test_span_with_punctuation(self):
        s = "用 FastAPI，别上 Django"
        # "FastAPI" 结束于下标 9，"别" 起于 10，中间是逗号
        self.assertTrue(clauses_span_delimiter(s, 9, 10))

    def test_span_without_punctuation(self):
        s = "周二或周四"
        # "周二" 结束于 2，"周四" 起于 3，中间是「或」
        self.assertFalse(clauses_span_delimiter(s, 2, 3))

    def test_rejects_bad_range(self):
        from memlane.contract.errors import MemlaneError
        with self.assertRaises(MemlaneError):
            clauses_span_delimiter("短句", 5, 2)

    def test_rejects_out_of_bounds(self):
        from memlane.contract.errors import MemlaneError
        with self.assertRaises(MemlaneError):
            clauses_span_delimiter("短句", 0, 99)


if __name__ == "__main__":
    unittest.main()
