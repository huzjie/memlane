"""抽取器 —— 把一批 atom 变成一批 claim。

流水线四步，每步都可单独测试：

    atom.text
      → split_sentences      切句（保标点，供否定判断）
      → normalize             全角/半角、星期写法
      → match_rules           套规则，得候选
      → canonical_value       值归一（同义词 / 形状）
      → Claim                 带 atom_id、note、confidence

关键的三个决策：

1. **一句多 claim 全部保留**。一句"我们用 PostgreSQL，每周四部署"是两条事实，
   去重会丢一条。仲裁交给 claim 层。
2. **negated 不丢，降置信度**。``不要用 Oracle`` 本身就是一条约束，
   只是它不是"用 Oracle"这条事实。
3. **每个 claim 都带 ``atom_id`` 和 ``note``**。前者给回溯、后者给解释。
   没有这两样，claim 就只是一句断言，用户无法验证。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ..contract.atom import Atom
from ..contract.claim import Claim, ClaimKey
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from .resolve import (
    Lexicon,
    canonical_value,
    resolve_pronouns,
    split_sentences,
    value_shape,
)
from .rules import RuleHit, match_rules, trim_value

_QUESTION_RE = re.compile(r"[?？]\s*$")

# 否定判定已经独立到 `negation.py` —— 那段逻辑被改错过四次，
# 单独成模才能把它当纯函数测（不构造 Atom / Scope / 数据库）。
# 这里只做 re-export，保持既有 import 路径可用。
from .negation import (  # noqa: E402,F401
    REASON_MARKERS as _REASON_CLAUSE_RE,
    clauses_span_delimiter,
    contains_reason_marker,
    is_negated_for,
)

@dataclass
class ExtractOptions:
    """抽取行为开关。默认值即"保守"。"""

    domain: str = "general"
    min_confidence: float = 0.55
    max_claims_per_atom: int = 8
    max_text_chars: int = 8000
    allow_questions: bool = False
    use_pronoun_resolution: bool = True
    lexicon: Optional[Lexicon] = None
    # 只抽这些前缀的 key（空 = 不限制）
    key_prefixes: Sequence[str] = field(default_factory=tuple)


@dataclass
class ExtractReport:
    atoms: int = 0
    sentences: int = 0
    candidates: int = 0
    claims: int = 0
    skipped_short: int = 0
    skipped_question: int = 0
    skipped_confidence: int = 0
    by_category: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return ("扫描 %d 条记录 / %d 个句子，产出 %d 条 claim"
                "（候选 %d，因置信度过滤 %d，问句跳过 %d）"
                % (self.atoms, self.sentences, self.claims, self.candidates,
                   self.skipped_confidence, self.skipped_question))

    def to_dict(self) -> Dict[str, Any]:
        return {"atoms": self.atoms, "sentences": self.sentences,
                "candidates": self.candidates, "claims": self.claims,
                "skipped_short": self.skipped_short,
                "skipped_question": self.skipped_question,
                "skipped_confidence": self.skipped_confidence,
                "by_category": dict(self.by_category),
                "warnings": list(self.warnings)}


class Extractor:
    """规则驱动的 claim 抽取器。"""

    def __init__(self, options: Optional[ExtractOptions] = None) -> None:
        self.opt = options or ExtractOptions()

    # -- 主入口 -------------------------------------------------------
    def extract(self, atoms: Sequence[Atom],
                recent: Optional[Sequence[Claim]] = None
                ) -> tuple:
        """返回 (claim 列表, 报告)。"""
        report = ExtractReport()
        out: List[Claim] = []
        recent = list(recent or [])

        for atom in atoms:
            report.atoms += 1
            if atom.is_tombstoned or not atom.text.strip():
                continue
            if atom.kind == "tool_result":
                # 工具返回里几乎没有"用户陈述的事实"，抽了都是噪声
                continue
            text = atom.text[:self.opt.max_text_chars]
            claims = self.extract_text(atom, text, report, recent)
            out.extend(claims[:self.opt.max_claims_per_atom])
        report.claims = len(out)
        return out, report

    def extract_text(self, atom: Atom, text: str, report: ExtractReport,
                     recent: Sequence[Claim]) -> List[Claim]:
        scope = atom.scope
        claims: List[Claim] = []
        for sent in split_sentences(text):
            report.sentences += 1
            s = sent.strip()
            if len(s) < 4:
                report.skipped_short += 1
                continue
            if _QUESTION_RE.search(s) and not self.opt.allow_questions:
                # 问句里的"能不能用 PG"不是事实。允许关掉这个过滤，
                # 因为客服场景下"你们支持 PG 吗"往往隐含"我用 PG"。
                report.skipped_question += 1
                continue
            probe = s
            if self.opt.use_pronoun_resolution and recent:
                probe = resolve_pronouns(s, recent)
            pending: List[Any] = []
            for hit in match_rules(probe, self.opt.domain,
                                   self.opt.min_confidence):
                report.candidates += 1
                if not self._prefix_ok(hit.key):
                    continue
                if hit.confidence < self.opt.min_confidence:
                    report.skipped_confidence += 1
                    continue
                pending.append(hit)
            # 同一句里同一个 key 命中多次，要分两种情形处理 ——
            # 这两种情形的语义完全相反，一刀切必错：
            #
            # ① **跨分句**（命中之间隔着逗号）：是两个独立事实。
            #    「Web 层基于 FastAPI，别再上 Django」两句各说一件事，
            #    一条是"用什么"，一条是"别用什么"，**两条都要留**。
            #    早期一刀切"取最后一个"，于是 FastAPI 被 Django 挤掉，
            #    用户明确说的技术选型凭空消失。
            #
            # ② **同分句内**（命中之间只有「或/、/和」之类）：是一个
            #    列举或改口。「部署只能安排在周二或周四」应当收敛成
            #    最后一个（周四），否则仲裁出来的值是周二。
            #
            # 判据用位置：两次命中之间是否出现过分句标点。
            # ③ **理由从句**：命中之后出现了「因为 / 由于 / 的原因是」
            #    或「X 的 Y 太弱/太慢/不支持」这类评价，说明后面的提及
            #    是被否定的对象或旧值，不是新的决定。
            #    「算了，还是改回 PostgreSQL 吧，MySQL 的 JSON 支持太弱了」
            #    —— 后半句里的 MySQL 是**改口的理由**，把它落成
            #    stack.database=mysql 会让最终选型变成 mysql，与语义相反。
            #    这条规则只对同一 key 的后继命中生效，不影响跨分句的
            #    不同 key（「用 FastAPI，别上 Django」里两条 key 不同）。
            collapsed: List[Any] = []
            last_of_run: Optional[Any] = None
            for hit in pending:
                if last_of_run is not None and last_of_run.key == hit.key:
                    between = s[last_of_run.span[1]:hit.span[0]]
                    # 评价跟在候选值之后：「MySQL 的 JSON 支持太弱」里
                    # 「太弱」位于 MySQL 之后。所以要同时看 hit 后面到
                    # 句末（或下一个分句）的那一小段。
                    after = s[hit.span[1]:hit.span[1] + 24]
                    if contains_reason_marker(between):
                        # 后半句是在解释为什么换掉它，丢弃这次命中
                        continue
                    if contains_reason_marker(after):
                        # 候选值本身带着负面评价（"MySQL 支持太弱"），
                        # 它是被否定的对象，不是新的选择
                        continue
                    if not clauses_span_delimiter(
                            s, last_of_run.span[1], hit.span[0]):
                        # 同分句，覆盖前一次
                        collapsed[-1] = hit
                        last_of_run = hit
                        continue
                collapsed.append(hit)
                last_of_run = hit
            for hit in collapsed:
                claim = self._to_claim(hit, atom, s, probe)
                if claim is None:
                    continue
                claims.append(claim)
                report.by_category[hit.rule.category] = (
                    report.by_category.get(hit.rule.category, 0) + 1)
        return claims

    def _prefix_ok(self, key: str) -> bool:
        if not self.opt.key_prefixes:
            return True
        return any(key.startswith(p) for p in self.opt.key_prefixes)

    def _to_claim(self, hit: RuleHit, atom: Atom, sentence: str,
                  probe: str) -> Optional[Claim]:
        negated = is_negated_for(sentence, hit.value)
        canon = canonical_value(hit.value, self.opt.lexicon)
        value = canon.value
        if value is None or str(value).strip() == "":
            return None

        key = hit.rule.key_template
        # 否定句：不写进同一个 key，否则"不要用 Oracle"会被仲裁成
        # stack.database = oracle 并取代真实的数据库选择。
        #
        # 改写规则是「在最后一段前插入 avoid」而不是「整个 key 换成
        # constraint.avoid.<末段>」。原写法把领域信息整条丢掉：
        # ``rule.key_template = "deploy.forbidden_day"`` 会变成
        # ``constraint.avoid.day``，读侧按 ``deploy.*`` 前缀检索时
        # 这条禁止令彻底不可见 —— 不报错，只是查不到。
        # 现写法：``deploy.forbidden_day`` → ``deploy.avoid.forbidden_day``，
        # ``stack.database`` → ``stack.avoid.database``。
        if negated and hit.rule.negatable:
            head, _, tail = key.rpartition(".")
            key = "%s.avoid.%s" % (head, tail) if head else "avoid." + tail

        note_parts = ["rule=%s" % hit.rule.name]
        if canon.note:
            note_parts.append("归一到 %s（%s）" % (value, canon.note))
        if negated:
            note_parts.append("否定语气")
        if probe != sentence:
            note_parts.append("指代已消解：%s" % probe[:40])

        return Claim(
            key=ClaimKey(Scope(atom.scope.tenant, atom.scope.subject,
                               atom.scope.stream), key),
            value=value,
            confidence=hit.confidence,
            atom_id=atom.id,
            created_at=atom.created_at or iso_now(),
            evidence=[atom.id],
            note="; ".join(note_parts),
        )

    # -- 单条文本快捷入口 ---------------------------------------------
    def extract_from_text(self, scope: Scope, text: str,
                          kind: str = "message",
                          created_at: str = "") -> List[Claim]:
        """不落库地把一段文本变成 claim。给示例和测试用。"""
        from ..contract.atom import make_atom
        atom = make_atom(scope, text, created_at or iso_now(), kind=kind)
        claims, _ = self.extract([atom])
        return claims

    def preview(self, scope: Scope, text: str) -> List[Dict[str, Any]]:
        """返回便于打印的预览。"""
        return [{
            "key": c.key.key,
            "value": c.value,
            "confidence": c.confidence,
            "note": c.note,
        } for c in self.extract_from_text(scope, text)]
