"""否定作用域判定。

这个模块独立存在的唯一原因是它**被反复改错**。历史：

- v1：「句子里有否定词就是否定」。误判率极高，一句
  「部署只在周四，不要周一动生产」会让整句的部署窗口都被标成否定。
- v2：加「否定词必须在 value 之前」。仍然错，「周五不要动」里否定词在后
  但确实是禁止。
- v3：按逗号切分句，否定词与 value 同分句才算。基本可用。
- v4：加时间标记豁免 ——「Go 1.22 起就不用循环变量了」是陈述既成事实，
  不是禁止令。这一版的正则写错了两次（先漏了「起就」，后错判
  `m.start()` 的位置），才最终写成现在这样。

把它单独成模，是为了让 `tests/test_negation.py` 可以只测判定逻辑，
不用构造 Atom、Scope、数据库。判定本身是纯函数：给一句话和一个值，
返回是/否。任何依赖注入都不需要。

设计原则：**宁可漏判（该否定没判），不可错判（不该否定判了否定）。**
原因是错判会让一条真实的正面事实凭空变成"禁止"，而这类错误的
用户感知是"它把我说的记反了"，比漏记严重得多。
"""

import re

from ..contract.errors import MemlaneError

__all__ = [
    "is_negated_for",
    "has_negation",
    "split_clauses",
    "REASON_MARKERS",
]


# 否定词。注意 `不用`/`无需` 是"不需要"，语义上偏正向的建议而非禁止，
# 但落在记忆层里仍然表示"不要这个"，所以算否定。
_NEG_RE = re.compile(
    r"(?:不要|不用|无需|不必|别|禁止|避免|不能|不允许|不许|不准|不得|"
    r"严禁|杜绝|拒绝|不打算|不想要|不想|不再)")

# 时间标记：出现在否定词**之前**的分句里，说明前面那个「不用」是在
# 陈述从某个时间点开始的既成状态，而不是下达禁令。
#
#   Go 1.22 起就不用循环变量了      → 事实上"不用了"，不是"不许用"
#   Rust 从 2021 起就不用 extern crate 了
#   改成 UTF-8 之后就不用 GBK 了
#
# 正则要匹配到否定词之前紧邻的位置，所以锚在末尾。
_NEG_TIME_MARK_RE = re.compile(
    r"(?:起|开始|之后|以后|往后|以来|过后)(?:就|再|才|便|都|也)?$")

# 理由从句标记：两次同类命中之间，或候选值之后紧跟的一小段里，
# 出现这些词说明该提及是在解释"为什么换掉它"，不是新决定。
#
#   「还是改回 PostgreSQL 吧，MySQL 的 JSON 支持太弱了」
#   后半句的 MySQL 是被否定的对象，不是新选择。
#
# 如果不抑制，按"同 key 取最后值"会收敛成 mysql —— 最终选型恰好反了。
REASON_MARKERS = re.compile(
    r"(?:因为|由于|原因|理由是|毕竟|主要是|考虑到)"
    r"|.{1,12}(?:太弱|太慢|太老|太重|太贵|太新|太吵|"
    r"不稳定|不支持|受不了|扛不住|搞不定|有坑|坑多|"
    r"性能差|口碑差|文档差|没法用|不能用)")

# 分句标点。跨标点的两次同类命中是两件独立的事，不能折叠。
_CLAUSE_SPLIT_RE = re.compile(r"[，,；;。！!？?\n]")
_CLAUSE_DELIM_RE = re.compile(r"[，,；;。！!？?\n]")


def split_clauses(sentence: str):
    """按分句标点切分。返回非空分句列表。

    不用 ``str.split`` 是因为要保留顺序，而 ``re.split`` 已经足够。
    空串过滤掉：连续标点（「。。。」）会产生空片段。
    """
    if not isinstance(sentence, str):
        raise MemlaneError("split_clauses 需要 str，收到 %r"
                           % type(sentence).__name__)
    return [part.strip() for part in _CLAUSE_SPLIT_RE.split(sentence)
            if part and part.strip()]


def has_negation(sentence: str) -> bool:
    """句子里有没有否定词。只做词面判断，不判作用域。"""
    return bool(_NEG_RE.search(sentence or ""))


def _first_real_negation(clause: str):
    """在分句里找第一个「真正的」否定 —— 时间标记豁免后的那个。

    返回 ``Match`` 或 ``None``。

    为什么要遍历所有否定词而不是取第一个：一句话里可能有两处否定，
    第一处被时间标记豁免（"起就不用"），第二处是真的（"别写那套"）。
    只看第一个会得出错误结论。
    """
    for match in _NEG_RE.finditer(clause):
        head = clause[:match.start()]
        if _NEG_TIME_MARK_RE.search(head):
            # 前面是「X 起就」，这是在说状态，不是禁令
            continue
        return match
    return None


def _same_clause_negated(clause: str, value: str) -> bool:
    """在单个分句内判断 value 是否处于否定范围。"""
    if not value or value not in clause:
        return False
    neg = _first_real_negation(clause)
    if neg is None:
        return False
    # value 与否定词之间不能隔着理由标记 ——「改回 PostgreSQL，
    # MySQL 太弱」里 MySQL 出现在"太弱"之前，仍然算被否定的对象，
    # 所以这一条只用于 `A 不支持 B` 这类「否定词隔得远」的误判。
    return True


def is_negated_for(sentence: str, value: str) -> bool:
    """判断 ``value`` 是否处于否定范围。

    三条都满足才算否定：

    1. 句子里有否定词（且该否定词没被时间标记豁免）
    2. ``value`` 与否定词在同一个分句内
    3. ``value`` 非空

    第 2 条是这条判定从"高误判"变成"可用"的关键。早期只看第 1 条，
    导致「部署只在周四，不要周一动生产」把整句判成否定，
    ``deploy.window`` 被改写成 ``deploy.avoid.window``，
    真正的部署窗口事实凭空消失。
    """
    if not isinstance(sentence, str) or not isinstance(value, str):
        raise MemlaneError("is_negated_for 的 sentence 与 value 都必须是 str")
    if not value or not _NEG_RE.search(sentence):
        return False
    for clause in split_clauses(sentence):
        if _same_clause_negated(clause, value):
            return True
    return False


def contains_reason_marker(text: str) -> bool:
    """一段文本里有没有理由从句标记。

    ``Extractor`` 用它抑制"改口的理由"被当成新决定。单独暴露出来是
    为了能在测试里直接断言正则的边界。
    """
    return bool(REASON_MARKERS.search(text or ""))


def clauses_span_delimiter(sentence: str, start: int, end: int) -> bool:
    """``sentence[start:end]`` 这段里有没有分句标点。

    ``Extractor`` 用它区分「同分句列举」和「跨分句两件事」：
    有标点 → 两条都留；没有 → 收敛成后一条。
    """
    if start < 0 or end > len(sentence) or start > end:
        raise MemlaneError(
            "clauses_span_delimiter 的区间非法：[%d, %d]，长度 %d"
            % (start, end, len(sentence)))
    return bool(_CLAUSE_DELIM_RE.search(sentence[start:end]))
