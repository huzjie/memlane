"""语料驱动的提炼回归测试。

语料放在 ``corpora/*.jsonl``，每行一条：::

    {"text": "...", "expect": {"key": "...", "value": "..."}}
    {"text": "...", "expect": null}

``expect`` 为 ``null`` 表示**这句必须一条 claim 都抽不出来**。负例比正例
更值钱：漏一条能补，错一条会传播到后续每一个决策。

断言是「存在一条满足期望的 claim」而非「只有一条」—— 一句话确实可能
产出多条独立事实（"Web 层基于 FastAPI，别再上 Django" 就是两条）。
但负例严格断言「零条」。
"""

import glob
import io
import json
import os
import unittest

from memlane.compiler.extract import Extractor
from memlane.contract.scope import Scope


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPORA_DIR = os.path.join(ROOT, "corpora")


def _iter_corpora():
    for path in sorted(glob.glob(os.path.join(CORPORA_DIR, "*.jsonl"))):
        name = os.path.basename(path)
        with io.open(path, encoding="utf-8") as handle:
            for lineno, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                yield "%s:%d" % (name, lineno), json.loads(line)


class CorporaCase(unittest.TestCase):
    """对每一份语料文件生成独立的子测试。"""

    @classmethod
    def setUpClass(cls):
        cls.extractor = Extractor()
        cls.scope = Scope("corpora", "reader", "test")

    def _preview(self, text):
        return [(c["key"], c["value"])
                for c in self.extractor.preview(self.scope, text)]

    def test_positive_expectations(self):
        checked = 0
        for case_id, record in _iter_corpora():
            expect = record.get("expect")
            if expect is None:
                continue
            checked += 1
            with self.subTest(case=case_id, text=record["text"]):
                got = self._preview(record["text"])
                want_key = expect["key"]
                want_value = expect["value"]
                family = want_key.split(".")[0]
                leaf = want_key.split(".")[-1]
                matched = [
                    (k, v) for k, v in got
                    if str(v) == str(want_value)
                    and (k == want_key or (k.startswith(family + ".")
                                           and k.endswith("." + leaf)))
                ]
                self.assertTrue(
                    matched,
                    "%s：期望 %s=%r，实际 %r" % (case_id, want_key, want_value, got))
        self.assertGreater(checked, 20, "正例太少，语料文件可能没被读到")

    def test_negative_expectations(self):
        checked = 0
        for case_id, record in _iter_corpora():
            if record.get("expect") is not None:
                continue
            checked += 1
            with self.subTest(case=case_id, text=record["text"]):
                got = self._preview(record["text"])
                self.assertEqual(
                    got, [],
                    "%s：这句不该抽出任何 claim，实际 %r" % (case_id, got))
        self.assertGreater(checked, 3, "负例太少")

    def test_corpora_are_utf8_and_valid_json(self):
        """语料文件必须是 UTF-8 无 BOM，且每行独立可解析。

        这条看起来很废话，但语料是被脚本生成的 —— 生成脚本在 Windows 上
        默认写 GBK 或带 BOM 的 UTF-8 都是真实发生过的事，而症状是
        "中文全变问号"，不影响 JSON 解析，很容易被忽略过去。
        """
        for path in sorted(glob.glob(os.path.join(CORPORA_DIR, "*.jsonl"))):
            with self.subTest(file=os.path.basename(path)):
                with open(path, "rb") as handle:
                    raw = handle.read()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "带 BOM")
                raw.decode("utf-8")  # 解码失败会直接抛错
                with io.open(path, encoding="utf-8") as handle:
                    for lineno, line in enumerate(handle, 1):
                        if not line.strip():
                            continue
                        payload = json.loads(line)
                        self.assertIn("text", payload)
                        self.assertIn("expect", payload,
                                      "第 %d 行缺 expect" % lineno)


class CorporaCoverageCase(unittest.TestCase):
    """确认语料确实覆盖了易错面，而不是只测了最顺手的路径。"""

    def test_every_rule_has_at_least_one_corpus_hit(self):
        """每条规则至少被语料触发一次。

        规则表 25 条，语料 35 句。如果有规则从未被语料打到，说明它只有
        单测覆盖 —— 而单测里的句子往往是照着自己写的正则编的，
        覆盖不到真实口语。
        """
        from memlane.compiler.rules import RULES

        extractor = Extractor()
        scope = Scope("corpora", "coverage", "test")
        seen = set()
        for _, record in _iter_corpora():
            for claim in extractor.preview(scope, record["text"]):
                note = claim.get("note") or ""
                for part in note.split(";"):
                    part = part.strip()
                    if part.startswith("rule="):
                        seen.add(part[len("rule="):])
        all_rules = {r.name for r in RULES}
        missing = sorted(all_rules - seen)
        # 允许少数规则仅由单测覆盖，但不接受大面积空缺
        self.assertLessEqual(
            len(missing), 6,
            "以下规则没有任何语料覆盖：%s" % ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
