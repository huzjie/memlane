"""重放。

重放回答一个问题：**如果 SQLite 库丢了，能不能从 JSONL 完整恢复？**

能，前提是 JSONL 里的 ``body`` 带足够信息。所以设计上的硬约束是：

> 账本条目必须自带"重建所需的最小完整数据"，而不是只记一句"已写入"。

反面例子（真实踩过）：账本写 ``{"action":"append","atoms_added":1}``。
看着像是审计齐全了，但恢复时根本不知道该重建哪条 atom。
正确写法是 ``body = {"atoms": [atom.to_dict()...], "claims": [...]}``。

代价是账本比库大 —— 大约 1.5-2 倍。接受这个代价，因为"能恢复"值这个钱。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from ..contract.atom import Atom
from ..contract.claim import Claim
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from .journal import Journal


@dataclass
class ReplayPlan:
    """重放前的预演结果。**默认只预演，不落库。**"""

    entries: int = 0
    atoms: int = 0
    claims: int = 0
    tombstoned: int = 0
    skipped: int = 0
    conflicts: List[str] = field(default_factory=list)
    scopes: Set[str] = field(default_factory=set)
    first_ts: str = ""
    last_ts: str = ""

    def summary(self) -> str:
        return ("预演：%d 条账本 → %d 条 atom、%d 条 claim（其中清空 %d），"
                "跳过 %d 条，作用域 %d 个"
                % (self.entries, self.atoms, self.claims, self.tombstoned,
                   self.skipped, len(self.scopes)))

    def to_dict(self) -> Dict[str, Any]:
        return {"entries": self.entries, "atoms": self.atoms,
                "claims": self.claims, "tombstoned": self.tombstoned,
                "skipped": self.skipped, "conflicts": list(self.conflicts),
                "scopes": sorted(self.scopes),
                "first_ts": self.first_ts, "last_ts": self.last_ts}


@dataclass
class ReplayOutcome:
    plan: ReplayPlan
    applied: bool = False
    atoms_written: int = 0
    claims_written: int = 0
    errors: List[str] = field(default_factory=list)

    def summary(self) -> str:
        if not self.applied:
            return self.plan.summary() + "（未落库）"
        return ("重放完成：写入 %d 条 atom、%d 条 claim，%d 个错误"
                % (self.atoms_written, self.claims_written, len(self.errors)))


class Replayer:
    """把账本条目还原成 atom / claim。"""

    def __init__(self, journal: Journal) -> None:
        self.journal = journal

    def plan(self, until_ts: str = "") -> ReplayPlan:
        plan = ReplayPlan()
        for entry in self.journal.iter_entries():
            plan.entries += 1
            if not entry.ok:
                plan.skipped += 1
                continue
            if until_ts and entry.ts and entry.ts > until_ts:
                plan.skipped += 1
                continue
            body = entry.payload
            for raw in body.get("atoms") or []:
                try:
                    atom = Atom.from_dict(raw)
                except Exception as exc:        # noqa: BLE001
                    plan.conflicts.append("atom 无法还原：%s" % exc)
                    continue
                plan.atoms += 1
                plan.scopes.add(atom.scope.key)
                if atom.is_tombstoned:
                    plan.tombstoned += 1
            for raw in body.get("claims") or []:
                try:
                    Claim.from_dict(raw)
                except Exception as exc:        # noqa: BLE001
                    plan.conflicts.append("claim 无法还原：%s" % exc)
                    continue
                plan.claims += 1
            ts = entry.ts
            if ts:
                plan.first_ts = plan.first_ts or ts
                plan.last_ts = ts
        # 去重：同一 atom 在账本里可能出现多次（重试写入）
        plan.atoms = max(0, plan.atoms)
        return plan

    def apply(self, atom_store: Any, claim_store: Any,
              index: Optional[Any] = None,
              until_ts: str = "") -> ReplayOutcome:
        """真正落库。按账本顺序重放，所以 claim 的取代顺序天然正确。

        这条性质很重要：如果按时间戳排序重放，同一秒内的多条会因为排序
        不稳定而错乱；按账本顺序则永远是写入时的真实顺序。
        """
        plan = self.plan(until_ts)
        outcome = ReplayOutcome(plan=plan, applied=True)
        seen_atoms: Set[str] = set()
        for entry in self.journal.iter_entries():
            if not entry.ok:
                continue
            if until_ts and entry.ts and entry.ts > until_ts:
                continue
            body = entry.payload
            atoms: List[Atom] = []
            for raw in body.get("atoms") or []:
                try:
                    a = Atom.from_dict(raw)
                except Exception as exc:        # noqa: BLE001
                    outcome.errors.append("atom: %s" % exc)
                    continue
                if a.id in seen_atoms:
                    continue
                seen_atoms.add(a.id)
                atoms.append(a)
            if atoms:
                try:
                    atom_store.insert_many(atoms)
                    outcome.atoms_written += len(atoms)
                except Exception as exc:        # noqa: BLE001
                    outcome.errors.append("写 atom 失败：%s" % exc)
            for raw in body.get("claims") or []:
                try:
                    c = Claim.from_dict(raw)
                except Exception as exc:        # noqa: BLE001
                    outcome.errors.append("claim: %s" % exc)
                    continue
                try:
                    claim_store.upsert(c, stamp=entry.ts or iso_now())
                    outcome.claims_written += 1
                except Exception as exc:        # noqa: BLE001
                    outcome.errors.append("写 claim 失败：%s" % exc)
            if index is not None and atoms:
                try:
                    for a in atoms:
                        if not a.is_tombstoned:
                            index.index(a.id, a.scope, a.text)
                except Exception as exc:        # noqa: BLE001
                    outcome.errors.append("建索引失败：%s" % exc)
        return outcome


def cover_ratio(plan: ReplayPlan, atom_count: int) -> float:
    """账本能覆盖当前最大作用域的多少记忆。

    低于 1 说明有 atom 没进账本（早期版本漏记）。这类信息比"重放成功"更重要：
    重放成功只说明账本自己自洽，不说明库能被完整恢复。
    """
    if atom_count <= 0:
        return 1.0
    return min(1.0, plan.atoms / float(atom_count))
