"""迁移执行器。

迁移只做加法：加表、加列（SQLite 的 ``ALTER TABLE ADD COLUMN`` 只能加
不能删）、加索引。**不做删列、不做类型收紧**。

理由是部署现实：记忆库会被拷来拷去、被多个版本同时打开（agent 部署了
新版本，CI 里还跑着旧版本的测试）。破坏性迁移一旦在旧版本上执行，
旧版本的 INSERT 会因为少一列而失败 —— 而那个失败发生在别人的机器上。

需要真正删数据时，走 GC 与 FORGET 流程，那是业务动作，不是 schema 迁移。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from typing import List, Optional

from .db import Database
from .schema import MIGRATIONS, SCHEMA_VERSION, migrate


@dataclass
class MigrationReport:
    from_version: int
    to_version: int
    applied: int = 0
    backup: str = ""
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.applied == 0:
            return "schema 已是最新（v%d），无需迁移" % self.to_version
        head = "schema v%d → v%d（应用 %d 个迁移）" % (
            self.from_version, self.to_version, self.applied)
        if self.backup:
            head += "，备份在 %s" % self.backup
        return head


def run_migrations(db: Database, backup: bool = True) -> MigrationReport:
    """把库升到最新版本。改动前默认先备份。"""
    cur = db.conn()
    current = int(cur.execute("PRAGMA user_version").fetchone()[0])
    report = MigrationReport(from_version=current, to_version=SCHEMA_VERSION)

    if current >= SCHEMA_VERSION:
        report.applied = 0
        return report

    if backup and db.path != ":memory__":
        try:
            dst = db.path + ".bak.v%d" % current
            shutil.copyfile(db.path, dst)
            report.backup = dst
        except OSError as exc:
            report.warnings.append("备份失败（继续迁移）：%s" % exc)

    unknown = [v for v in MIGRATIONS if v > SCHEMA_VERSION]
    if unknown:
        report.warnings.append(
            "库里记录的版本高于当前代码支持的版本：%s" % unknown)

    applied = migrate(cur)
    report.applied = len(applied)
    return report


def verify_schema(db: Database) -> List[str]:
    """检查必需的表是否都在。返回缺少的表名。"""
    required = ["meta", "atoms", "claims", "receipts", "tags", "lexicon",
                "recall_log", "atom_claims", "forget_log", "postings",
                "docstats"]
    present = set(db.tables())
    return [t for t in required if t not in present]
