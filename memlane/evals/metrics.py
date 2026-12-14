"""指标。

四个数字决定"这个记忆层到底好不好用"：

- ``recall_hit``   有答案的查询里，答案被召回到前 K 的比例
- ``token_eff``    每 100 token 上下文带回了多少条有用记忆
- ``stale_ratio``  current claim 里有多少天的没更新过（越大越说明记忆在腐烂）
- ``supersede``    平均每个 key 有几代（过大说明归一化不好，同义值在反复取代）

刻意不用"向量召回率"这类指标：它衡量的是模型，不是记忆层。
记忆层的价值在于"把该记的记住、该更新的更新、该解释的解释"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from ..contract.timeutil import iso_now, parse_iso


@dataclass
class Metrics:
    atoms: int = 0
    tokens: int = 0
    claims_current: int = 0
    claims_superseded: int = 0
    claims_retracted: int = 0
    receipts: int = 0
    recall_logged: int = 0
    avg_tokens_per_atom: float = 0.0
    supersede_ratio: float = 0.0
    stale_ratio: float = 0.0
    coverage: float = 0.0
    drift_events: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v)
                for k, v in self.__dict__.items()}

    def table(self) -> str:
        rows = [
            ("记忆条数", str(self.atoms)),
            ("总 token", str(self.tokens)),
            ("平均 token/条", "%.1f" % self.avg_tokens_per_atom),
            ("当前事实", str(self.claims_current)),
            ("已被取代", str(self.claims_superseded)),
            ("世代比", "%.2f" % self.supersede_ratio),
            ("陈旧占比", "%.1f%%" % (self.stale_ratio * 100)),
            ("账本条数", str(self.receipts)),
            ("账本覆盖率", "%.1f%%" % (self.coverage * 100)),
            ("漂移事件", str(self.drift_events)),
        ]
        width = max(len(a) for a, _ in rows)
        return "\n".join("%-*s  %s" % (width + 2, a, b) for a, b in rows)


def compute_metrics(engine: Any, stale_days: int = 90) -> Metrics:
    m = Metrics()
    m.atoms = engine.atoms.count()
    m.tokens = engine.atoms.total_tokens()
    m.avg_tokens_per_atom = (m.tokens / m.atoms) if m.atoms else 0.0
    counts = engine.claims.counts()
    m.claims_current = counts.get("current", 0)
    m.claims_superseded = counts.get("superseded", 0)
    m.claims_retracted = counts.get("retracted", 0)
    total_gens = m.claims_current + m.claims_superseded
    m.supersede_ratio = (m.claims_superseded / total_gens) if total_gens else 0.0
    m.receipts = engine.receipts.count()

    now = parse_iso(iso_now())
    stale = 0
    rows = engine.db.query(
        "SELECT updated_at FROM claims WHERE status='current'")
    for r in rows:
        try:
            age = (now - parse_iso(r["updated_at"])).days
        except ValueError:
            continue
        if age >= stale_days:
            stale += 1
    m.stale_ratio = (stale / len(rows)) if rows else 0.0

    m.recall_logged = int(engine.db.scalar(
        "SELECT COUNT(*) FROM recall_log", default=0))
    # 覆盖率：账本能还原的 atom 数 / 实际 atom 数
    from ..ledger.replay import Replayer
    plan = Replayer(engine.journal).plan()
    m.coverage = min(1.0, plan.atoms / float(m.atoms)) if m.atoms else 1.0
    m.drift_events = int(engine.db.scalar(
        "SELECT COUNT(*) FROM recall_log WHERE feedback<0", default=0))
    return m


def health_verdict(m: Metrics) -> str:
    """一句话结论。给运维看的，不给机器看。"""
    if m.atoms == 0:
        return "空库：还没有任何记忆，先 remember 几条再评估"
    if m.coverage < 0.95:
        return "覆盖率偏低（%.0f%%）：部分记忆没进账本，无法重放恢复" % (
            m.coverage * 100)
    if m.stale_ratio > 0.6:
        return "陈旧事实偏多（%.0f%%）：建议跑一次 recall 校准，或检查更新链路" % (
            m.stale_ratio * 100)
    if m.supersede_ratio > 0.7:
        return "世代比偏高：同义值在反复取代，建议补 lexicon 归一"
    return "健康：覆盖率 %.0f%%，陈旧 %.0f%%，世代比 %.2f" % (
        m.coverage * 100, m.stale_ratio * 100, m.supersede_ratio)
