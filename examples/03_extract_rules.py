"""示例 03：提炼规则怎么工作，以及什么时候「故意不抽」。

这层的取舍是「宁可漏，不可错」：一条错的事实会长期污染后续对话，
而漏抽只是「没记住」，用户可以说第二次。

演示四类输入：能抽的、问句（不抽）、否定句（改写到约束 key）、
以及跨分句的值（丢弃）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Scope
from memlane.compiler import Extractor
from memlane.compiler.rules import RULES, match_rules


def main() -> None:
    print("已装载 %d 条规则，按类别：" % len(RULES))
    cats = {}
    for r in RULES:
        cats[r.category] = cats.get(r.category, 0) + 1
    for cat, n in sorted(cats.items(), key=lambda kv: -kv[1]):
        print("   %-12s %d" % (cat, n))

    scope = Scope.parse("acme/alice/dev")
    ex = Extractor()

    samples = [
        ("能抽", "数据库用 PostgreSQL。"),
        ("能抽", "部署只在周四。"),
        ("能抽", "端口改成 8080。"),
        ("问句不抽", "能不能用 PG？"),
        ("否定改写", "不要用 Oracle。"),
        ("纯动词不抽", "不要上线。"),
        ("跨分句丢弃", "不要 周五上线，也不要周末"),
    ]

    print()
    for tag, text in samples:
        hits = match_rules(text)
        claims = ex.extract_from_text(scope, text)
        print("[%s] %s" % (tag, text))
        print("   规则命中 %d 条，产出 claim %d 条" % (len(hits), len(claims)))
        for c in claims:
            print("   -> %-24s = %-14s conf=%.2f" % (
                c.key.key, c.value, c.confidence))
        if not claims:
            print("   -> （没有产出，这是预期行为）")
        print()


if __name__ == "__main__":
    main()
