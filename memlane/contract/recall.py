"""召回查询与结果的契约。

召回是**两段式**：先 ``RecallQuery`` 描述"要什么"，再 ``RecallResult``
描述"给了什么、为什么给、哪些没给"。

``RecallResult`` 里必须有 ``dropped``（因预算被砍掉的候选）和
``explain``（每条为什么被选中）。这两件事不是调试信息，是产品能力：

- 没有 ``dropped``，用户调小预算后只会觉得"变笨了"，不知道是预算问题
- 没有 ``explain``，模型拿到一条过时记忆无法判断可信度
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .errors import ContractError
from .scope import Scope


@dataclass
class RecallQuery:
    """一次召回请求。"""

    scope: Scope
    text: str = ""
    budget_tokens: int = 1200
    kinds: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    since: str = ""
    until: str = ""
    require_claims: bool = True
    include_superseded: bool = False
    min_score: float = 0.0
    limit: int = 50
    strategy: str = "hybrid"

    STRATEGIES = ("hybrid", "lexical", "claim_first", "recency")

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope):
            raise ContractError("RecallQuery.scope 必须是 Scope")
        if self.budget_tokens <= 0:
            raise ContractError(
                "budget_tokens 必须为正",
                hint="召回预算指的是塞进上下文的上限；调大到 2000-4000 通常更划算")
        if self.strategy not in self.STRATEGIES:
            raise ContractError(
                "未知召回策略 %r" % (self.strategy,),
                hint="可选：%s" % ", ".join(self.STRATEGIES))
        if self.limit <= 0:
            raise ContractError("limit 必须为正")
        if not (0.0 <= self.min_score <= 1.0):
            raise ContractError("min_score 必须在 [0, 1]")


@dataclass
class RecallItem:
    """一条被选中的记忆。"""

    atom_id: str
    text: str
    score: float
    created_at: str
    kind: str = "message"
    role: str = "user"
    why: str = ""
    claim_key: str = ""
    claim_value: Any = None
    decay: float = 1.0
    relevance: float = 0.0
    tokens: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "atom_id": self.atom_id,
            "text": self.text,
            "score": round(self.score, 4),
            "created_at": self.created_at,
            "kind": self.kind,
            "role": self.role,
            "why": self.why,
            "claim_key": self.claim_key,
            "claim_value": self.claim_value,
            "decay": round(self.decay, 4),
            "relevance": round(self.relevance, 4),
            "tokens": self.tokens,
        }


@dataclass
class RecallResult:
    """召回结果 + 可解释信息。"""

    items: List[RecallItem] = field(default_factory=list)
    dropped: List[Dict[str, Any]] = field(default_factory=list)
    claims: List[Dict[str, Any]] = field(default_factory=list)
    tokens_used: int = 0
    budget_tokens: int = 0
    truncated: bool = False
    strategy: str = "hybrid"
    elapsed_ms: float = 0.0

    @property
    def count(self) -> int:
        return len(self.items)

    def render(self, style: str = "markdown") -> str:
        """渲染成可直接塞进上下文的文本。

        三种风格：
          - ``markdown`` 人读 + 模型读都行，默认
          - ``plain``    纯文本，省 token（无标记符号）
          - ``json``     结构化，给程序消费
        """
        if style == "json":
            import json
            return json.dumps(
                {"claims": self.claims,
                 "items": [i.to_dict() for i in self.items]},
                ensure_ascii=False, sort_keys=True, indent=2)
        lines: List[str] = []
        if self.claims:
            lines.append("## 已确认事实")
            for c in self.claims:
                if style == "markdown":
                    lines.append("- **%s** = `%s`" % (
                        c.get("key", ""), c.get("value")))
                else:
                    lines.append("%s = %s" % (c.get("key", ""), c.get("value")))
            lines.append("")
        if self.items:
            lines.append("## 相关记录")
            for it in self.items:
                if style == "markdown":
                    lines.append("- [%s] %s" % (it.created_at[:10], it.text))
                else:
                    lines.append("%s: %s" % (it.created_at[:10], it.text))
        return "\n".join(lines).strip()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "items": [i.to_dict() for i in self.items],
            "dropped": list(self.dropped),
            "claims": list(self.claims),
            "tokens_used": self.tokens_used,
            "budget_tokens": self.budget_tokens,
            "truncated": self.truncated,
            "strategy": self.strategy,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


@dataclass
class RecallPlan:
    """召回的执行计划。策略层决定了"先做什么、后做什么"。"""

    steps: List[str] = field(default_factory=list)
    budget_split: Dict[str, int] = field(default_factory=dict)
    fallback: Optional[str] = None

    def add(self, step: str, budget: int = 0) -> "RecallPlan":
        self.steps.append(step)
        if budget:
            self.budget_split[step] = budget
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {"steps": list(self.steps),
                "budget_split": dict(self.budget_split),
                "fallback": self.fallback}
