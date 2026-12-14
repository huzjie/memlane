"""容量回收（GC）。

规则只有一条必须记住：**默认 dry-run**。

原因是不对称的代价：该删没删，多占几 MB 磁盘；该留删了，用户找不到，
而且失败方式极其恶劣 —— GC 删掉了承载某条 current claim 的 atom，
claim 还在、证据空了，检索会给出一条无法追溯的断言。

所以 GC 只做三件"绝对安全"的事：

1. 删**没有任何 claim 引用、且超过 min_age_days、且不在最近 N 条里**的 atom
2. 删孤儿 postings / docstats（atom 已不存在）
3. 报告（不执行）其它可回收项

真正要把一条记忆"忘掉"，走 ``forget``（tombstone），那是业务动作，
需要显式理由，会记进 ``forget_log``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Set

from ..contract.errors import ContractError
from ..contract.scope import Scope
from ..contract.timeutil import iso_now, parse_iso
from ..store.atoms import AtomStore
from ..store.db import Database
from .config import RuntimeConfig


@dataclass
class GCReport:
    dry_run: bool = True
    candidates: int = 0
    deleted: int = 0
    orphan_postings: int = 0
    orphan_docstats: int = 0
    protected_by_claim: int = 0
    protected_by_age: int = 0
    protected_by_recent: int = 0
    scopes: Dict[str, int] = field(default_factory=dict)
    details: List[Dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        head = ("GC %s：候选 %d 条 atom（已删除 %d）"
                % ("预演" if self.dry_run else "执行", self.candidates,
                   self.deleted))
        tail = ("；受保护：被事实引用 %d、未满最小年龄 %d、属于最近记录 %d"
                % (self.protected_by_claim, self.protected_by_age,
                   self.protected_by_recent))
        orph = ""
        if self.orphan_postings or self.orphan_docstats:
            orph = "；清理孤儿索引 postings %d / docstats %d" % (
                self.orphan_postings, self.orphan_docstats)
        return head + tail + orph + "。"

    def to_dict(self) -> Dict[str, Any]:
        return {"dry_run": self.dry_run, "candidates": self.candidates,
                "deleted": self.deleted,
                "orphan_postings": self.orphan_postings,
                "orphan_docstats": self.orphan_docstats,
                "protected_by_claim": self.protected_by_claim,
                "protected_by_age": self.protected_by_age,
                "protected_by_recent": self.protected_by_recent,
                "scopes": dict(self.scopes), "details": list(self.details)}


class GarbageCollector:
    KEEP_RECENT_PER_SCOPE = 200

    def __init__(self, cfg: RuntimeConfig, db: Database,
                 atoms: AtomStore) -> None:
        self.cfg = cfg
        self.db = db
        self.atoms = atoms

    def run(self, scope: Scope, dry_run: Optional[bool] = None) -> GCReport:
        dry = self.cfg.gc_dry_run if dry_run is None else dry_run
        report = GCReport(dry_run=dry)
        now = iso_now()

        claimed: Set[str] = {r["atom_id"] for r in self.db.query(
            "SELECT DISTINCT atom_id FROM claims WHERE atom_id<>''")}

        recent_ids = {a.id for a in self.atoms.list_scope(
            scope, limit=self.KEEP_RECENT_PER_SCOPE)}

        pool = self.atoms.list_scope(
            scope, limit=max(self.cfg.gc_max_atoms_per_scope, 1000))
        candidates: List[str] = []
        for atom in pool:
            if atom.id in claimed:
                report.protected_by_claim += 1
                continue
            if atom.id in recent_ids:
                report.protected_by_recent += 1
                continue
            age_days = (parse_iso(now) - parse_iso(atom.created_at)).days
            if age_days < self.cfg.gc_min_age_days:
                report.protected_by_age += 1
                continue
            candidates.append(atom.id)
            if len(report.details) < 20:
                report.details.append({"atom_id": atom.id,
                                       "age_days": age_days,
                                       "chars": len(atom.text)})

        report.candidates = len(candidates)
        report.scopes[scope.key] = len(candidates)

        if not dry and candidates:
            with self.db.tx() as conn:
                for i in range(0, len(candidates), 400):
                    part = candidates[i:i + 400]
                    marks = ", ".join("?" * len(part))
                    conn.execute(
                        "DELETE FROM tags WHERE atom_id IN (%s)" % marks, part)
                    conn.execute(
                        "DELETE FROM postings WHERE atom_id IN (%s)" % marks,
                        part)
                    conn.execute(
                        "DELETE FROM docstats WHERE atom_id IN (%s)" % marks,
                        part)
                    conn.execute(
                        "DELETE FROM atoms WHERE id IN (%s)" % marks, part)
            report.deleted = len(candidates)

        # 孤儿索引：与上面无关，永远可以清
        self._clean_orphans(report, dry)
        return report

    def _clean_orphans(self, report: GCReport, dry: bool) -> None:
        op = int(self.db.scalar(
            "SELECT COUNT(*) FROM postings p WHERE NOT EXISTS "
            "(SELECT 1 FROM atoms a WHERE a.id=p.atom_id)", default=0))
        od = int(self.db.scalar(
            "SELECT COUNT(*) FROM docstats d WHERE NOT EXISTS "
            "(SELECT 1 FROM atoms a WHERE a.id=d.atom_id)", default=0))
        report.orphan_postings = op
        report.orphan_docstats = od
        if dry or (op == 0 and od == 0):
            return
        with self.db.tx() as conn:
            conn.execute(
                "DELETE FROM postings WHERE NOT EXISTS "
                "(SELECT 1 FROM atoms a WHERE a.id=postings.atom_id)")
            conn.execute(
                "DELETE FROM docstats WHERE NOT EXISTS "
                "(SELECT 1 FROM atoms a WHERE a.id=docstats.atom_id)")

    def forget(self, atom_id: str, reason: str, requested_by: str = ""
               ) -> bool:
        """显式遗忘。tombstone 而非 DELETE。理由见 contract/atom.py。"""
        if not reason.strip():
            raise ContractError(
                "排除记忆必须给出理由",
                hint="理由会写进 forget_log，是合规审计的一部分")
        atom = self.atoms.get(atom_id)
        if atom is None:
            raise ContractError("atom 不存在：%s" % atom_id,
                               hint="用 'memlane search' 确认 id")
        # 相关 claim 一并 retract：留着会让"已遗忘"的内容通过 claim 泄露
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE claims SET status='retracted', updated_at=?, note=? "
                "WHERE atom_id=? AND status='current'",
                (iso_now(), "因遗忘 atom 而撤回：" + reason[:80], atom_id))
        return self.atoms.tombstone(atom_id, reason, requested_by)

    def budget_report(self) -> Dict[str, Any]:
        """容量画像。给运维看的，也是"该不该开 GC"的依据。"""
        total_atoms = self.atoms.count()
        total_tokens = self.atoms.total_tokens()
        claims = self.db.one(
            "SELECT status, COUNT(*) AS n FROM claims GROUP BY status") 
        rows = self.db.query(
            "SELECT status, COUNT(*) AS n FROM claims GROUP BY status")
        return {
            "atoms": total_atoms,
            "tokens": total_tokens,
            "claims": {r["status"]: int(r["n"]) for r in rows},
            "scopes": len(self.atoms.scopes()),
            "db_bytes": self._db_size(),
        }

    def _db_size(self) -> int:
        try:
            import os
            return os.path.getsize(self.cfg.db_path)
        except OSError:
            return 0
