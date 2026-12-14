"""compiler 层 —— 把原始对话提炼成结构化 claim。

三个子模块，职责严格分开：

- ``rules``  —— 模式库。什么句子形态对应什么 claim。纯数据 + 正则
- ``extract``—— 抽取器。把一段文本切成候选，套规则，产出 Claim
- ``resolve``—— 消解器。跨句指代、代词回指、同义值归一

这一层的取舍是**宁可漏，不可错**：

抽错的成本很高。一条假 claim "deploy.window = make"（从"部署的时候记得
不要 make"里抽出来的）会一直干扰后续所有对话，而用户不知道它存在。
抽漏的成本只是"没记住"，用户可以再说一次。

所以规则设计的默认倾向是：只在句子形态足够明确时抽取。
"""

from __future__ import annotations

from .extract import Extractor, ExtractReport, ExtractOptions
from .rules import Rule, RuleHit, RULES, match_rules, rules_by_category
from .resolve import (
    Lexicon,
    canonical_value,
    resolve_pronouns,
    split_sentences,
    value_shape,
)

__all__ = [
    "Extractor",
    "ExtractReport",
    "ExtractOptions",
    "Rule",
    "RuleHit",
    "RULES",
    "match_rules",
    "rules_by_category",
    "Lexicon",
    "canonical_value",
    "resolve_pronouns",
    "split_sentences",
    "value_shape",
]
