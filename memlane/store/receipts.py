"""回执持久化。

回执表的主键是 ``seq``，由一段**独立的单调序号**分配。

为什么不用 ``AUTOINCREMENT``：它只在插入时递增，删除后不复用但也不保证
连续（回滚也算消耗）。而我们要的是"能从 1 数到 N 一根不差"，
这是链式审计的前提。所以自己在 ``meta`` 表里维护 ``seq_head``，
在同一个事务里 `+1` 并写入，回滚时一起回滚 —— 连续性由事务保证。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from ..contract.errors import LedgerCorrupt, LedgerGap
from ..contract.receipt import ChainCheck, Receipt
from ..contract.timeutil import iso_now
from .db import Database

_SEQ_KEY = "seq_head"


class ReceiptStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # -- 序号 ---------------------------------------------------------
    def head(self) -> int:
        row = self.db.one("SELECT v FROM meta WHERE k=?", (_SEQ_KEY,))
        return int(row["v"]) if row else 0

    def _bump(self, conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO meta (k, v) VALUES (?, '1') "
            "ON CONFLICT(k) DO UPDATE SET v = CAST(CAST(meta.v AS INTEGER)+1 "
            "AS TEXT)", (_SEQ_KEY,))
        assert cur is not None
        row = conn.execute("SELECT v FROM meta WHERE k=?", (_SEQ_KEY,)).fetchone()
        return int(row["v"])

    # -- 写 -----------------------------------------------------------
    def append(self, receipt: Receipt,
               conn: Optional[sqlite3.Connection] = None) -> Receipt:
        """追加一条回执。

        两条约束在这里一并成立：
        - ``prev_digest`` 必须等于当前 head 的 digest（否则链断了）
        - ``seq`` 必须等于 head + 1（否则有洞）

        任一不满足就抛 ``LedgerGap`` —— 这是唯一要求停机的错误。
        续写会让洞被永久掩盖，而审计的全部价值就在"能证明没有洞"。
        """
        target = conn or self.db.conn()
        own_tx = conn is None
        if own_tx:
            target.execute("BEGIN IMMEDIATE")
        try:
            head = self._head_in(target)
            last = target.execute(
                "SELECT seq, digest FROM receipts WHERE seq=?", (head,)
            ).fetchone() if head else None
            expected_prev = last["digest"] if last else ""
            if receipt.prev_digest and receipt.prev_digest != expected_prev:
                raise LedgerGap(
                    "回执 prev_digest 与链头不一致：期望 %r，收到 %r"
                    % (expected_prev[:16], receipt.prev_digest[:16]),
                    hint="不要手工修补；用 'memlane ledger verify' 定位断点")
            receipt.prev_digest = expected_prev
            receipt.seq = self._bump(target)
            receipt.digest = receipt.compute_digest()
            target.execute(
                "INSERT INTO receipts (seq, action, scope_key, created_at, idem,"
                " prev, effect_json, detail_json, actor, digest) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (receipt.seq, receipt.action, receipt.scope_key,
                 receipt.created_at or iso_now(), receipt.idempotency_key,
                 receipt.prev_digest,
                 json.dumps(receipt.effect, sort_keys=True),
                 json.dumps(receipt.detail, ensure_ascii=False, sort_keys=True),
                 receipt.actor, receipt.digest))
            if own_tx:
                target.execute("COMMIT")
            return receipt
        except Exception:
            if own_tx:
                target.execute("ROLLBACK")
            raise

    def _head_in(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT v FROM meta WHERE k=?", (_SEQ_KEY,)).fetchone()
        return int(row["v"]) if row else 0

    # -- 读 -----------------------------------------------------------
    def get(self, seq: int) -> Optional[Receipt]:
        row = self.db.one("SELECT * FROM receipts WHERE seq=?", (int(seq),))
        return _row_to_receipt(row) if row else None

    def by_idem(self, idem: str) -> Optional[Receipt]:
        if not idem:
            return None
        row = self.db.one("SELECT * FROM receipts WHERE idem=? "
                          "ORDER BY seq DESC LIMIT 1", (idem,))
        return _row_to_receipt(row) if row else None

    def recent(self, limit: int = 50, scope_key: str = "") -> List[Receipt]:
        if scope_key:
            rows = self.db.query(
                "SELECT * FROM receipts WHERE scope_key=? "
                "ORDER BY seq DESC LIMIT ?", (scope_key, int(limit)))
        else:
            rows = self.db.query(
                "SELECT * FROM receipts ORDER BY seq DESC LIMIT ?", (int(limit),))
        return [_row_to_receipt(r) for r in rows]

    def range(self, start: int, end: int) -> List[Receipt]:
        rows = self.db.query(
            "SELECT * FROM receipts WHERE seq BETWEEN ? AND ? ORDER BY seq ASC",
            (int(start), int(end)))
        return [_row_to_receipt(r) for r in rows]

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM receipts", default=0))

    # -- 校验 ---------------------------------------------------------
    def verify(self, from_seq: int = 1) -> ChainCheck:
        """逐条校验：seq 连续 + digest 正确 + prev 指向正确。"""
        problems: List[str] = []
        checked = 0
        first_bad: Optional[int] = None
        expected_seq = from_seq
        expected_prev = ""
        if from_seq > 1:
            prev = self.get(from_seq - 1)
            expected_prev = prev.digest if prev else ""

        for r in self.range(from_seq, self.head()):
            checked += 1
            if r.seq != expected_seq:
                problems.append("seq 跳号：期望 %d，实际 %d"
                                % (expected_seq, r.seq))
                first_bad = first_bad or expected_seq
                break
            if r.prev_digest != expected_prev:
                problems.append(
                    "seq=%d 的 prev 与上一条 digest 不符" % r.seq)
                first_bad = first_bad or r.seq
            if not r.verify():
                problems.append("seq=%d 的 digest 与内容不符（被改过）" % r.seq)
                first_bad = first_bad or r.seq
            expected_prev = r.digest
            expected_seq += 1

        tail = self.head()
        if not problems and from_seq == 1 and expected_seq - 1 != tail:
            problems.append("尾部不连续：头部标 %d，实际最后一条 %d"
                            % (tail, expected_seq - 1))
            first_bad = first_bad or expected_seq - 1

        return ChainCheck(ok=not problems, checked=checked,
                          first_bad_seq=first_bad, problems=problems)

    def gaps(self) -> List[Tuple[int, int]]:
        """找出所有缺失区间，返回 [(from, to)] 闭区间。"""
        head = self.head()
        if head == 0:
            return []
        present = {int(r["seq"]) for r in self.db.query("SELECT seq FROM receipts")}
        missing: List[Tuple[int, int]] = []
        run_start = 0
        for i in range(1, head + 1):
            if i not in present:
                if run_start == 0:
                    run_start = i
            else:
                if run_start:
                    missing.append((run_start, i - 1))
                    run_start = 0
        if run_start:
            missing.append((run_start, head))
        return missing


def _row_to_receipt(row: sqlite3.Row) -> Receipt:
    try:
        effect = json.loads(row["effect_json"] or "{}")
    except ValueError:
        effect = {}
    try:
        detail = json.loads(row["detail_json"] or "{}")
    except ValueError:
        detail = {}
    return Receipt(
        seq=int(row["seq"]),
        action=row["action"],
        scope_key=row["scope_key"],
        created_at=row["created_at"],
        idempotency_key=row["idem"] or "",
        prev_digest=row["prev"] or "",
        effect={k: int(v) for k, v in effect.items()},
        detail=detail,
        actor=row["actor"] or "system",
        digest=row["digest"] or "",
    )
