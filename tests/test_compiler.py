"""提炼层测试。

这一层的核心风险是**误抽**（抽出一条错的事实，会长期污染后续对话），
所以测试的重点是「不该抽的确实没抽」，而不是「能抽多少条」。

四个必测的反例：

* 问句不抽（"能不能用 PG" 不是事实）
* 否定句要改写 key（"不要用 Oracle" 不能覆盖 "用 PG"）
* 值跨了分句就丢（"周五上线，也不要周末" 不是一条事实）
* 归一化要能反向展开（thursday ← 周四）
"""

from __future__ import annotations

import sys
import unittest

sys.path.insert(0, ".")

from memlane.compiler import (
    Extractor,
    Lexicon,
    canonical_value,
    rules_by_category,
    split_sentences,
    value_shape,
)
from memlane.compiler.extract import ExtractOptions, is_negated_for
from memlane.compiler.resolve import merge_evidence, resolve_pronouns
from memlane.compiler.rules import RULES, active_rules, match_rules, trim_value
from memlane.contract import Claim, ClaimKey, Scope, iso_now
from memlane.contract.atom import make_atom


class TestSplit(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(len(split_sentences("一。二！三？")), 3)

    def test_keeps_abbrev(self):
        parts = split_sentences("用 e.g. FastAPI 就行。")
        self.assertTrue(parts[0].startswith("用"))

    def test_long_sentence_split_by_comma(self):
        text = "，".join(["这是一个很长的分句"] * 20) + "。"
        self.assertGreater(len(split_sentences(text)), 1)

    def test_empty(self):
        self.assertEqual(split_sentences(""), [])


class TestCanonicalValue(unittest.TestCase):
    def test_weekday_variants(self):
        for raw in ("周四", "星期四", "礼拜四", "周四"):
            self.assertEqual(canonical_value(raw).value, "thursday")

    def test_db_variants(self):
        for raw in ("PG", "Postgres", "postgresql", "pgsql"):
            self.assertEqual(canonical_value(raw).value, "postgresql")

    def test_bool(self):
        self.assertEqual(canonical_value("开启").value, "on")
        self.assertEqual(canonical_value("关闭").value, "off")

    def test_int(self):
        r = canonical_value("8080")
        self.assertEqual(r.value, 8080)
        self.assertEqual(value_shape(r.value), "number")

    def test_lexicon_override(self):
        lex = Lexicon({"发版": "release"})
        self.assertEqual(canonical_value("发版", lex).value, "release")

    def test_note_records_conversion(self):
        self.assertIn("周四", canonical_value("周四").note)

    def test_shapes(self):
        self.assertEqual(value_shape(True), "bool")
        self.assertEqual(value_shape("thursday"), "weekday")
        self.assertEqual(value_shape([1]), "list")
        self.assertEqual(value_shape({"a": 1}), "map")
        self.assertEqual(value_shape(None), "null")
        self.assertEqual(value_shape("2026-12-14"), "date")


class TestNegation(unittest.TestCase):
    def test_negated_for_same_clause(self):
        s = "不要周一动生产"
        self.assertTrue(is_negated_for(s, "周一"))

    def test_not_negated_when_value_elsewhere(self):
        # 关键反例：「部署只在周四，不要周一动生产」
        # 整句含"不要"，但"周四"在另一个分句里，不该被否定
        s = "部署只在周四，不要周一动生产"
        self.assertFalse(is_negated_for(s, "周四"))
        self.assertTrue(is_negated_for(s, "周一"))

    def test_plain_negation_without_object_not_negated(self):
        # 「不要紧」里没有规则会抽出的对象；传一个不相干的值不该被判否定
        self.assertFalse(is_negated_for("不要紧，慢慢来", "周四"))


class TestRules(unittest.TestCase):
    def test_rules_have_unique_names(self):
        names = [r.name for r in RULES]
        self.assertEqual(len(names), len(set(names)))

    def test_all_keys_two_segments(self):
        for r in RULES:
            self.assertGreaterEqual(len(r.key_template.split(".")), 2,
                                    r.name)

    def test_categories_present(self):
        for cat in ("preference", "deploy", "stack", "workflow"):
            self.assertTrue(rules_by_category(cat))

    def test_active_rules_domain(self):
        eng = active_rules("engineering")
        self.assertTrue(any(r.category == "deploy" for r in eng))

    def test_trim_value(self):
        self.assertEqual(trim_value("周四。"), "周四")
        self.assertEqual(trim_value("周五吧"), "周五")

    def test_match_returns_hits(self):
        hits = match_rules("部署只在周四。")
        self.assertTrue(any(h.key == "deploy.window" for h in hits))

    def test_bad_value_chars_rejected(self):
        hits = match_rules("不要 周五上线，也不要周末")
        for h in hits:
            self.assertNotIn("，", h.value)


class TestExtractor(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("t", "u", "s")
        self.ex = Extractor()

    def _keys(self, text):
        return {c.key.key: c.value for c in
                self.ex.extract_from_text(self.scope, text)}

    def test_deploy_window(self):
        got = self._keys("部署只在周四。")
        self.assertEqual(got.get("deploy.window"), "thursday")

    def test_db(self):
        got = self._keys("数据库用 PostgreSQL。")
        self.assertEqual(got.get("stack.database"), "postgresql")

    def test_negated_written_to_constraint_key(self):
        got = self._keys("不要用 Oracle。")
        self.assertFalse(any(k == "stack.database" and v == "oracle"
                             for k, v in got.items()))
        # 否定值落在「原 key 的最后一段前插入 avoid」的键上，
        # 而不是整条换成 constraint.avoid。<段>。
        # 换掉整个前缀会把领域信息丢掉：deploy.forbidden_day 变成
        # constraint.avoid.day，按 deploy.* 检索时禁止令彻底不可见。
        self.assertIn("stack.avoid.database", got)
        self.assertEqual(got["stack.avoid.database"], "oracle")

    def test_question_not_extracted(self):
        self.assertEqual(self._keys("能不能用 PG？"), {})

    def test_question_allowed_when_enabled(self):
        ex = Extractor(ExtractOptions(allow_questions=True))
        claims = ex.extract_from_text(self.scope, "能不能用 PG？")
        self.assertTrue(claims)

    def test_multi_claim_one_sentence(self):
        claims = self.ex.extract_from_text(
            self.scope, "我们用 PostgreSQL，部署只在周四。")
        keys = {c.key.key for c in claims}
        self.assertIn("stack.database", keys)
        self.assertIn("deploy.window", keys)

    def test_claim_has_atom_id_and_note(self):
        claims = self.ex.extract_from_text(self.scope, "部署只在周四。")
        self.assertTrue(claims[0].atom_id)
        self.assertTrue(claims[0].note.startswith("rule="))

    def test_confidence_in_range(self):
        for c in self.ex.extract_from_text(self.scope, "部署只在周四。"):
            self.assertTrue(0.0 <= c.confidence <= 1.0)

    def test_tool_result_skipped(self):
        atom = make_atom(self.scope, "部署只在周四", iso_now(),
                         kind="tool_result")
        claims, report = self.ex.extract([atom])
        self.assertEqual(claims, [])

    def test_prefix_filter(self):
        ex = Extractor(ExtractOptions(key_prefixes=("deploy",)))
        claims = ex.extract_from_text(
            self.scope, "数据库用 PG，部署只在周四。")
        self.assertTrue(all(c.key.key.startswith("deploy") for c in claims))

    def test_empty_text(self):
        self.assertEqual(self.ex.extract_from_text(self.scope, ""), [])

    def test_short_text_skipped(self):
        self.assertEqual(self.ex.extract_from_text(self.scope, "嗯"), [])

    def test_report_counts(self):
        atom = make_atom(self.scope, "部署只在周四。数据库用 PG。", iso_now())
        _claims, rep = self.ex.extract([atom])
        self.assertEqual(rep.atoms, 1)
        self.assertGreater(rep.sentences, 0)
        self.assertGreater(rep.claims, 0)

    def test_lexicon_applied(self):
        # Lexicon 只作用于「值的归一」，不改变「能不能抽出来」。
        # 想让它生效，得先有一条能命中规则的句子。
        ex = Extractor(ExtractOptions(lexicon=Lexicon({"pg": "postgresql"})))
        claims = ex.extract_from_text(self.scope, "数据库用 PG。")
        self.assertTrue(claims)
        self.assertEqual(claims[0].value, "postgresql")


class TestResolve(unittest.TestCase):
    def test_pronoun_resolution(self):
        scope = Scope("t", "u", "s")
        recent = [Claim(key=ClaimKey(scope, "stack.database"),
                        value="postgresql")]
        out = resolve_pronouns("那个迁到 RDS 吧", recent)
        self.assertIn("postgresql", out)

    def test_no_pronoun_no_change(self):
        s = "部署只在周四"
        self.assertEqual(resolve_pronouns(s, []), s)

    def test_merge_evidence_dedupes(self):
        out = merge_evidence(["a", "b"], ["b", "c"])
        self.assertEqual(out, ["a", "b", "c"])

    def test_merge_evidence_caps(self):
        out = merge_evidence(["x%d" % i for i in range(30)], [])
        self.assertLessEqual(len(out), 20)


# ---------------------------------------------------------------------------
# 回归用例集：每一条都对应一个真实踩过的坑。
#
# 写这组测试的原则是「一句话说清错在哪」。如果一条测试的失败信息
# 不能让人立刻知道该改哪里，说明拆得还不够细。
# ---------------------------------------------------------------------------

class TestRuleRegressions(unittest.TestCase):
    """规则表回归。对应 eval-cases.json 里的同类场景。"""

    def setUp(self):
        self.ex = Extractor()
        self.sc = Scope.parse("t/s")

    def _claims(self, text):
        return {c["key"]: c["value"] for c in self.ex.preview(self.sc, text)}

    def test_language_suffix_form(self):
        """后置说法：用中文回复"""
        self.assertEqual(self._claims("以后都用中文跟我说话")["pref.language.code"],
                         "zh")

    def test_language_specifies_code_not_name(self):
        """存 BCP-47 码，不存中文名，下游要能直接塞进 language 字段"""
        self.assertEqual(self._claims("请用英文回答")["pref.language.code"], "en")

    def test_language_not_swallowed_by_pref_dont(self):
        """踩坑：早期「都用中文跟我说话，别整英文了」被 pref.dont 抢去，
        抽出 constraint.avoid = "整英文了" —— 真事实丢失，垃圾入库。"""
        got = self._claims("以后都用中文跟我说话，别整英文了")
        self.assertIn("pref.language.code", got)
        self.assertNotIn("constraint.avoid", got)

    def test_timezone_maps_to_iana(self):
        self.assertEqual(self._claims("所有时间都按北京时间显示")["pref.timezone"],
                         "Asia/Shanghai")

    def test_timezone_utc8_equals_beijing(self):
        self.assertEqual(self._claims("时间统一用 UTC+8")["pref.timezone"],
                         self._claims("时间统一用北京时间")["pref.timezone"])

    def test_channel_maps_to_slug(self):
        self.assertEqual(self._claims("有异常直接发我企业微信")["pref.channel"],
                         "wecom")

    def test_runtime_version_keeps_both_parts(self):
        """踩坑：早期只捕获第 1 组，``Python 3.11`` 抽成 ``python``，
        用户问「几版」永远答不上来。"""
        got = self._claims("这个项目锁死 Python 3.11")
        self.assertEqual(got["stack.runtime.version"], "python 3.11")

    def test_runtime_version_simple_form(self):
        self.assertEqual(self._claims("Node 那边用的是 18")["stack.runtime.version"],
                         "node 18")

    def test_runtime_version_with_dash(self):
        self.assertEqual(self._claims("JDK 17 跑生产")["stack.runtime.version"],
                         "jdk 17")

    def test_db_change_back_verb(self):
        """踩坑：只认「换成」不认「改回」，用户说改回 PG 记忆还停在 MySQL。"""
        self.assertEqual(self._claims("算了，还是改回 PostgreSQL 吧")["stack.database"],
                         "postgresql")

    def test_window_bare_change_verb(self):
        """踩坑：多轮对话里「改到周四」没有场景词，早期完全不命中。"""
        self.assertEqual(self._claims("改到周四")["deploy.window"], "thursday")

    def test_phrase_value_rejected(self):
        """踩坑：``别整英文了`` 抽出 constraint.avoid="整英文了"，永远检索不到。"""
        got = self._claims("别整英文了")
        self.assertNotIn("constraint.avoid", got)

    def test_phrase_verb_prefix_rejected(self):
        """``别升到 3.12`` 抽出 "升到" —— 纯动词碎片，丢弃。"""
        got = self._claims("别升到 3.12 了")
        self.assertNotIn("constraint.avoid", got)

    def test_real_object_kept(self):
        """``别发邮件`` 里的「发邮件」是真正的约束对象，必须留。"""
        self.assertEqual(self._claims("别发邮件")["constraint.avoid"], "发邮件")

    def test_time_marker_not_negation(self):
        """踩坑：``Go 1.22 起就不用循环变量了`` 是陈述事实，
        「不用」前面的「起」说明这是时间起点，不是禁止。"""
        got = self._claims("Go 1.22 起就不用循环变量了")
        self.assertFalse(any(k.startswith("constraint.avoid") for k in got))
        self.assertEqual(got["stack.runtime.version"], "go 1.22")

    def test_since_negation_still_works(self):
        """确认上一条的修复没有把真否定一起放过去。

        否定值应当落在 ``stack.avoid.database`` 而不是 ``stack.database`` ——
        写进同一个 key 会让「不要用 MySQL」取代掉真实的数据库选型。
        """
        got = self._claims("不要用 MySQL")
        self.assertEqual(got.get("stack.avoid.database"), "mysql")
        self.assertNotIn("stack.database", got)

    def test_multi_fact_single_sentence(self):
        got = self._claims("数据库用 PostgreSQL，服务端口定在 8080")
        self.assertEqual(got["stack.database"], "postgresql")
        self.assertEqual(got["config.port"], 8080)


class TestValueJoin(unittest.TestCase):
    """Rule.value_join 的行为：只有显式开启时才拼多组。"""

    def test_default_takes_first_group(self):
        from memlane.compiler.rules import Rule
        r = Rule("x", "x.y", "fact", value_pattern=r"(a)(b)")
        hit = r.match("ab")
        self.assertEqual(hit.value, "a")

    def test_join_concatenates_groups(self):
        from memlane.compiler.rules import Rule
        r = Rule("x", "x.y", "fact", value_pattern=r"(a)(b)", value_join=" ")
        hit = r.match("ab")
        self.assertEqual(hit.value, "a b")

    def test_join_skips_empty_groups(self):
        from memlane.compiler.rules import Rule
        r = Rule("x", "x.y", "fact", value_pattern=r"(a)(c)?", value_join=" ")
        hit = r.match("ab")
        self.assertEqual(hit.value, "a")


class TestEvalCasesFile(unittest.TestCase):
    """评测用例文件本身要能通过。用例红了说明提炼能力退化了。"""

    def test_all_cases_pass(self):
        import os
        import tempfile
        from memlane.runtime.engine import Engine
        from memlane.evals.suite import load_cases, run_suite, suite_summary

        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "configs", "eval-cases.json")
        if not os.path.exists(path):
            self.skipTest("没有评测用例文件")
        d = tempfile.mkdtemp()
        eng = Engine.open(None, base_dir=d)
        try:
            cases = load_cases(path)
            self.assertGreaterEqual(len(cases), 10)
            results = run_suite(eng, cases, nonce="unittest")
            failed = [r.line() for r in results if not r.passed]
            self.assertEqual(failed, [], suite_summary(results))
        finally:
            eng.close()


if __name__ == "__main__":
    unittest.main()
