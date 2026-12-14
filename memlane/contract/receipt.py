"""回执 —— 每次写入都必须留下的一条账。

为什么不是"记日志"就够了：

日志是**给人看的**，回执是**给程序验的**。两者差别在三点：

1. 回执带 ``prev_digest`` —— 链式哈希，能证明"这条之后没有别的写入被偷偷插进来"
2. 回执带 ``effect`` —— 这次写入到底改了什么（新增几条 atom、取代几条 claim）。
   日志写"已处理"，回执写 ``atoms_added=3, claims_superseded=1``
3. 回执带 ``idempotency_key`` —— 重放安全。网络重试提交同一批数据，
   第二次必须识别为重复并返回第一次的结果，而不是写两遍

第三点是最容易漏的。agent 调用走 HTTP，超时重试是常态，
没有幂等键的后果是"用户说了一次，记忆写了两条"，检索时重复占预算。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .canon import stable_hash
from .errors import ContractError


class ReceiptAction:
    APPEND = "append"        # 只追加原始记录
    EXTRACT = "extract"      # 从记录提炼 claim
    SUPERSEDE = "supersede"  # 取代旧 claim
    RETRACT = "retract"      # 撤回 claim
    FORGET = "forget"        # 显式删除（tombstone）
    GC = "gc"                # 容量回收
    REPLAY = "replay"        # 重放已有回执（未产生新写入）


@dataclass
class Receipt:
    """一次写入的完整凭证。"""

    seq: int
    action: str
    scope_key: str
    created_at: str
    idempotency_key: str = ""
    prev_digest: str = ""
    effect: Dict[str, int] = field(default_factory=dict)
    detail: Dict[str, Any] = field(default_factory=dict)
    actor: str = "system"
    digest: str = ""

    ACTIONS = (ReceiptAction.APPEND, ReceiptAction.EXTRACT,
               ReceiptAction.SUPERSEDE, ReceiptAction.RETRACT,
               ReceiptAction.FORGET, ReceiptAction.GC, ReceiptAction.REPLAY)

    def __post_init__(self) -> None:
        if self.action not in self.ACTIONS:
            raise ContractError(
                "未知回执动作 %r" % (self.action,),
                hint="可选：%s" % ", ".join(self.ACTIONS))
        if self.seq < 0:
            raise ContractError("回执 seq 不能为负")
        if not self.digest:
            self.digest = self.compute_digest()

    def body(self) -> Dict[str, Any]:
        """摘要覆盖的字段。``digest`` 自己当然不在里面。

        ``created_at`` 是否入摘要？入。否则"改写时间"不会被发现，
        而时间会直接参与衰减计算 —— 改时间等于改排序，属于篡改。
        """
        return {
            "seq": self.seq,
            "action": self.action,
            "scope": self.scope_key,
            "created_at": self.created_at,
            "idem": self.idempotency_key,
            "prev": self.prev_digest,
            "effect": dict(sorted(self.effect.items())),
            "detail": self.detail,
            "actor": self.actor,
        }

    def compute_digest(self) -> str:
        return stable_hash(self.body(), salt="receipt")

    def verify(self) -> bool:
        return self.compute_digest() == self.digest

    def to_dict(self) -> Dict[str, Any]:
        d = self.body()
        d["digest"] = self.digest
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Receipt":
        return cls(
            seq=int(data.get("seq", 0)),
            action=str(data.get("action", "")),
            scope_key=str(data.get("scope", "")),
            created_at=str(data.get("created_at", "")),
            idempotency_key=str(data.get("idem", "")),
            prev_digest=str(data.get("prev", "")),
            effect=dict(data.get("effect") or {}),
            detail=dict(data.get("detail") or {}),
            actor=str(data.get("actor", "system")),
            digest=str(data.get("digest", "")),
        )


@dataclass
class ChainCheck:
    """链校验结果。"""

    ok: bool
    checked: int = 0
    first_bad_seq: Optional[int] = None
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.ok:
            return "链完整，%d 条回执全部通过" % self.checked
        head = self.problems[0] if self.problems else "未知问题"
        return "链异常（seq=%s）：%s" % (self.first_bad_seq, head)
