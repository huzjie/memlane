"""示例 06：账本 —— 可验证、可重放。

账本回答两个运维最关心的问题：

* 数据被改过吗？（哈希链能不能验出来）
* 库丢了能恢复吗？（能不能从 JSONL 重建）

本示例演示：写入 → 校验全绿 → 从 JSONL 全量重放 → 重放结果与库一致。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope
from memlane.ledger.chain import ChainVerifier, anchor_digest
from memlane.ledger.replay import Replayer, cover_ratio
from memlane.store import AtomStore, ClaimStore, connect, run_migrations


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_06_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")
        for t in ("部署只在周四。", "数据库用 PostgreSQL。", "测试必须跑 pytest -q。"):
            engine.remember(t, scope=scope)

        print("账本文件：%s（%d 字节）" % (
            engine.cfg.journal_path, engine.journal.size()))

        verifier = ChainVerifier(engine.journal)
        rep = verifier.verify(strict_seq=False)
        print("链校验：%s" % rep.summary())

        head = verifier.head_digest()
        print("外部锚点（贴进 commit message 即可防篡改）：%s"
              % anchor_digest(rep, head))

        print()
        print("模拟灾难：把库丢掉，只留 JSONL")
        live_atoms = engine.atoms.count()
        live_claims = engine.claims.counts()["current"]
        atom_ids = [a.id for a in engine.atoms.list_scope(scope, limit=100)]

        fresh = connect(":memory:")
        run_migrations(fresh)
        fresh_atoms, fresh_claims = AtomStore(fresh), ClaimStore(fresh)
        out = Replayer(engine.journal).apply(fresh_atoms, fresh_claims)
        print("  重放：%s" % out.summary())
        print("  重建后 atom=%d / claim=%d（原库 %d / %d）" % (
            fresh_atoms.count(), fresh_claims.counts()["current"],
            live_atoms, live_claims))
        plan = Replayer(engine.journal).plan()
        print("  覆盖率：%.0f%%" % (cover_ratio(plan, live_atoms) * 100))

        same = all(fresh_atoms.get(aid) is not None for aid in atom_ids)
        print("  逐条比对：%s" % ("一致" if same else "不一致"))
        fresh.close()


if __name__ == "__main__":
    main()
