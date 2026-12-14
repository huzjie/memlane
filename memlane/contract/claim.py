"""Claim —— 可仲裁的事实陈述。

这是整个系统里最重要的一个数据结构。原因：

**记忆系统的真实事故不是"检索不准"，是"两条互斥的事实同时被检索出来"。**

模型看到"部署只在周四"和"部署可以随时做"，会挑一个看起来更新的，
但它挑的依据是**文本在上下文里的位置**，不是时间。于是行为随机。

解法是把记忆的写入单位从"文本块"改成 **claim**：

    key   = 这件事的标识（deploy.window）
    value = 值（thursday）
    scope = 作用域

同一个 (scope, key) 只有一个 **current** 值。旧值不删，标记
``superseded``，并记住"被谁取代、什么时候"。这一条设计带来了：

- 检索时永远只返回 current，不会自相矛盾
- 追责时能看到"当时是这么定的、什么时候改的"
- 写入时可以做**冲突检测**，而不是盲追加
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .canon import stable_hash
from .errors import ClaimConflict, ContractError
from .scope import Scope

# key 的合法形状：点分段、每段小写字母数字与下划线，段数 >= 2
#
# 为什么要求段数 >= 2：只有一段的 key 说明它是"标签"不是"事实"，
# 比如 "note"、"misc"。这类 key 上做 current 仲裁毫无意义 —— 每次写入
# 都会把上一条顶掉，用户看到的是"只剩最后一条笔记"。
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_KEY_MAX = 96


def normalize_key(key: str) -> str:
    """把用户写的 key 归一到合法形状。

    归一化而不是直接报错，因为 key 来自模型或人手写，
    ``Deploy Window`` / ``deploy-window`` / ``deploy.window`` 都该收。
    但归一化必须**确定性**，否则同一件事写出两个 key，仲裁就失效了。
    """
    if not isinstance(key, str):
        raise ContractError(
            "claim key 必须是字符串，收到 %r" % (type(key).__name__,),
            hint="可以写成 'deploy.window' 这种点分形式")
    k = key.strip().lower()
    k = re.sub(r"[\s\-/\\:]+", ".", k)
    k = re.sub(r"[^a-z0-9._]", "", k)
    k = re.sub(r"\.{2,}", ".", k).strip(".")
    if not k:
        raise ContractError("claim key 归一化后为空：%r" % key,
                           hint="至少给一个英文或拼音标识，例如 'ui.theme'")
    if len(k) > _KEY_MAX:
        raise ContractError(
            "claim key 长度 %d 超过 %d：%r" % (len(k), _KEY_MAX, k[:40] + "..."),
            hint="key 是标识不是描述，长描述放 value 里")
    if not _KEY_RE.match(k):
        raise ContractError(
            "claim key 形状不合法：%r" % k,
            hint="要求：小写点分、至少两段，如 'deploy.window' / 'ui.theme.mode'")
    return k


@dataclass(frozen=True)
class ClaimKey:
    """作用域 + key 的唯一标识。"""

    scope: Scope
    key: str

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope):
            raise ContractError(
                "ClaimKey.scope 必须是 Scope",
                hint="用 Scope.parse('acme/alice') 构造")
        object.__setattr__(self, "key", normalize_key(self.key))

    @property
    def digest(self) -> str:
        return stable_hash([self.scope.to_dict(), self.key], salt="claimkey")

    def __str__(self) -> str:
        return "%s#%s" % (self.scope.key.replace("\x1f", "/"), self.key)


@dataclass
class Claim:
    """一条事实陈述。

    ``status`` 三态：
      - ``current``    当前有效
      - ``superseded`` 被更新值取代（保留，用于回溯）
      - ``retracted``  明确撤回（用户说"这条别记了"，但不删原始对话）
    """

    key: ClaimKey
    value: Any
    confidence: float = 0.8
    status: str = "current"
    atom_id: str = ""
    supersedes: str = ""
    superseded_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    evidence: List[str] = field(default_factory=list)
    note: str = ""

    STATUSES = ("current", "superseded", "retracted")

    def __post_init__(self) -> None:
        if self.status not in self.STATUSES:
            raise ContractError(
                "claim.status 必须是 %s 之一，收到 %r"
                % ("/".join(self.STATUSES), self.status),
                hint="新写入用 current；被取代用 superseded；撤回用 retracted")
        self.confidence = float(self.confidence)
        if not (0.0 <= self.confidence <= 1.0):
            raise ContractError(
                "confidence 必须在 [0, 1]，收到 %r" % (self.confidence,),
                hint="模型陈述用 0.6-0.8；用户明确说是 0.9+")
        self.evidence = [str(e) for e in (self.evidence or [])]

    @property
    def is_active(self) -> bool:
        return self.status == "current"

    def value_digest(self) -> str:
        return stable_hash(self.value, salt="claimvalue")

    def contradicts(self, other: "Claim") -> bool:
        """同 key 且值不同 = 互斥。

        用**规范化 JSON 的哈希**比较而不是 ``==``：``1`` 与 ``True``
        在 Python 里相等但语义不同；``{"a":1,"b":2}`` 与
        ``{"b":2,"a":1}`` 相等但 JSON 串不同。两边都归一一次才可靠。
        """
        if self.key.digest != other.key.digest:
            return False
        return self.value_digest() != other.value_digest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key.key,
            "scope": self.key.scope.to_dict(),
            "value": self.value,
            "confidence": self.confidence,
            "status": self.status,
            "atom_id": self.atom_id,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "evidence": list(self.evidence),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Claim":
        return cls(
            key=ClaimKey(Scope.from_dict(data.get("scope")), data.get("key", "")),
            value=data.get("value"),
            confidence=data.get("confidence", 0.8),
            status=data.get("status", "current"),
            atom_id=data.get("atom_id", ""),
            supersedes=data.get("supersedes", ""),
            superseded_by=data.get("superseded_by", ""),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
            evidence=list(data.get("evidence") or []),
            note=data.get("note", ""),
        )


class ClaimSet:
    """一组 claim 的合并与冲突处理。

    ``merge`` 的三条规则（按优先级）：

    1. 同一 key、值相同 → 只保留置信度更高的一条（并集 evidence）
    2. 同一 key、值不同 → 低置信度的让位；置信度相同则**新的赢**
    3. 跨 scope 永远不合并

    第 2 条里"新的赢"不是随手定的：同一置信度下，后说的更可能反映
    用户最新意图。但**如果调用方要求严格**（``on_conflict='raise'``），
    就不许静默覆盖 —— 因为"部署窗口从周四改成周五"这种事，
    值得记一条 superseded 记录给审计看。
    """

    def __init__(self, claims: Optional[Iterable[Claim]] = None) -> None:
        self.claims: List[Claim] = list(claims or [])

    def __iter__(self):
        return iter(self.claims)

    def __len__(self) -> int:
        return len(self.claims)

    def active(self) -> List[Claim]:
        return [c for c in self.claims if c.is_active]

    def by_key(self) -> Dict[str, Claim]:
        """只返回 current 的，按 key.digest 索引。

        只索引 current 是有意的：如果这里也放 superseded，
        每个调用方都得自己过滤，迟早有人忘。
        """
        out: Dict[str, Claim] = {}
        for c in self.claims:
            if c.is_active:
                out[c.key.digest] = c
        return out

    def add(self, claim: Claim) -> "ClaimSet":
        self.claims.append(claim)
        return self

    def find(self, key: ClaimKey) -> Optional[Claim]:
        for c in self.claims:
            if c.is_active and c.key.digest == key.digest:
                return c
        return None

    def merge(self, other: "ClaimSet",
              on_conflict: str = "newest_wins") -> "ClaimSet":
        """把 other 合并进 self，返回新的 ClaimSet（不改 self）。

        ``on_conflict``:
          - ``newest_wins``  默认；冲突时保留置信度更高者，相同则新的赢
          - ``last_wins``    完全按顺序，后者覆盖前者
          - ``raise``        有互斥就抛 ClaimConflict（批处理导入用）
        """
        if on_conflict not in ("newest_wins", "last_wins", "raise"):
            raise ContractError(
                "on_conflict 取值非法：%r" % (on_conflict,),
                hint="可选 newest_wins / last_wins / raise")

        merged: Dict[str, Claim] = {}
        history: List[Claim] = []

        for src in (self.claims, list(other)):
            for c in src:
                d = c.key.digest
                prev = merged.get(d)
                if prev is None:
                    merged[d] = c
                    continue
                if prev.value_digest() == c.value_digest():
                    # 同值：并集 evidence，取更高 confidence
                    ev = sorted(set(prev.evidence) | set(c.evidence))
                    winner = c if c.confidence >= prev.confidence else prev
                    winner.evidence = ev
                    merged[d] = winner
                    continue

                if on_conflict == "raise":
                    raise ClaimConflict(
                        "同一 key 出现互斥值：%s\n  A=%r\n  B=%r"
                        % (c.key, prev.value, c.value),
                        hint="确认哪条是新的，再决定用 supersede 还是丢弃")

                if on_conflict == "last_wins":
                    winner, loser = c, prev
                else:
                    if c.confidence > prev.confidence:
                        winner, loser = c, prev
                    elif c.confidence < prev.confidence:
                        winner, loser = prev, c
                    else:
                        # 平手：比较 created_at；都为空时按"后处理的新"
                        if prev.created_at and c.created_at:
                            winner, loser = (
                                (c, prev) if c.created_at >= prev.created_at
                                else (prev, c))
                        else:
                            winner, loser = c, prev

                loser.status = "superseded"
                loser.superseded_by = winner.atom_id or winner.key.digest[:12]
                winner.supersedes = loser.atom_id or loser.key.digest[:12]
                history.append(loser)
                merged[d] = winner

        live = [c for c in merged.values() if c.is_active]
        return ClaimSet(live + history)

    def diff(self, other: "ClaimSet") -> Tuple[List[Claim], List[Claim], List[Tuple[Claim, Claim]]]:
        """对比两组 claim：新增 / 消失 / 变更。用于写前审计。"""
        mine = self.by_key()
        theirs = other.by_key()
        added = [theirs[k] for k in theirs if k not in mine]
        removed = [mine[k] for k in mine if k not in theirs]
        changed = [(mine[k], theirs[k]) for k in mine
                   if k in theirs
                   and mine[k].value_digest() != theirs[k].value_digest()]
        return added, removed, changed

    def to_list(self) -> List[Dict[str, Any]]:
        return [c.to_dict() for c in self.claims]

    @classmethod
    def from_list(cls, items: Iterable[Dict[str, Any]]) -> "ClaimSet":
        return cls(Claim.from_dict(d) for d in items)
