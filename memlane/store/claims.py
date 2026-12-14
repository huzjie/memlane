"""Claim 持久化与仲裁。

这是全库唯一允许写 ``claims`` 表的地方。理由前面说过：``value_json`` 与
``value_digest`` 必须同源，分两处写迟早不一致，而仲裁读 digest、
展示读 json —— 不一致的表现是"界面显示周五，仲裁认为还是周四"。

`upsert` 的语义是"写入一条事实，并处理与现有事实的关系"：

1. 没有同 key 的 current  → 新增，回执 effect.claims_added=1
2. 有同 key、同值        → 只提升置信度、并集 evidence，不新增
3. 有同 key、不同值      → 旧的行改 superseded，新的插入，**两行都在**
4. 同 key 已 retracted   → 允许重新写入（用户改主意了）

第 3 条里"两行都在"是核心：删掉旧行就失去了"什么时候改的、从什么改成什么"。
追责时最常问的恰恰是这个问题。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..contract.canon import canonical_json, stable_hash
from ..contract.claim import Claim, ClaimKey
from ..contract.errors import ContractError, StoreError
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from .db import Database


_gen_counter = {"n": 0}


def _claim_id(key: ClaimKey, status: str, stamp: str, nonce: int = 0) -> str:
    """claim 行的主键。

    含 **世代序号**，否则同一秒内的两次取代会算出同一个 id，
    ``INSERT OR REPLACE`` 直接把上一代的历史覆盖掉 —— 表现是
    "history() 只返回一条"，而审计最需要的正是那几条。

    nonce 由 ``ClaimStore`` 维护的库内计数器给出（见 ``_next_gen``），
    不用进程内自增：重启后归零会导致 id 撞车。
    """
    return "cl_" + stable_hash(
        [key.scope.to_dict(), key.key, status, stamp, nonce],
        salt="claim")[:20]


def _row_to_claim(row: sqlite3.Row) -> Claim:
    try:
        value = json.loads(row["value_json"])
    except ValueError:
        # 坏 JSON 不能静默变成 None —— 那会让"值 = null"看起来是合法事实
        raise StoreError(
            "claim %s 的 value_json 无法解析" % row["id"],
            hint="用 'memlane doctor --repair' 尝试从证据 atom 重建")
    try:
        evidence = json.loads(row["evidence_json"] or "[]")
    except ValueError:
        evidence = []
    return Claim(
        key=ClaimKey(Scope(row["tenant"], row["subject"], row["stream"]),
                     row["ckey"]),
        value=value,
        confidence=float(row["confidence"]),
        status=row["status"],
        atom_id=row["atom_id"] or "",
        supersedes=row["supersedes"] or "",
        superseded_by=row["superseded_by"] or "",
        created_at=row["created_at"] or "",
        updated_at=row["updated_at"] or "",
        evidence=list(evidence),
        note=row["note"] or "",
    )


class ClaimStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # -- 写 -----------------------------------------------------------
    def _next_gen(self, conn: sqlite3.Connection) -> int:
        """库内单调世代号。跨进程/重启都不归零。

        注意：**不能**在这里用 ``INSERT ... ON CONFLICT DO UPDATE``
        再 SELECT 读回。那个写法的自增部分在 SQLite 里可能被优化掉
        （实测：``CAST(CAST(meta.v AS INTEGER)+1 AS TEXT)`` 在 v 已存在时
        一次都不加，gen 恒为 1），于是同 key 的第二次取代撞主键、
        上一代被 REPLACE 覆盖。改为"读-加-写"三个明确动作。
        """
        row = conn.execute("SELECT v FROM meta WHERE k='claim_gen'").fetchone()
        n = (int(row["v"]) if row else 0) + 1
        conn.execute(
            "INSERT INTO meta (k, v) VALUES ('claim_gen', ?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(n),))
        # 回读校验：写进去的必须真的变了
        back = conn.execute(
            "SELECT v FROM meta WHERE k='claim_gen'").fetchone()
        if int(back["v"]) != n:
            raise StoreError(
                "世代号写入后回读不一致：期望 %d，实际 %s" % (n, back["v"]),
                hint="meta 表可能被外部进程同时写；检查是否有多个实例共用一个库")
        return n

    def upsert(self, claim: Claim, conn: Optional[sqlite3.Connection] = None,
               stamp: str = "") -> Dict[str, int]:
        """写入一条 claim，返回 effect 计数。"""
        stamp = stamp or claim.updated_at or iso_now()
        effect = {"claims_added": 0, "claims_superseded": 0,
                  "claims_touched": 0}
        key = claim.key
        own_tx = conn is None
        # 「新值已存在」时先记下新 id，但必须等拿到世代号才能算。
        # 这里用一个可变容器把"要不要取代旧行"的决定延后到插入前，
        # 避免出现"旧行已 superseded、新行插入失败"的半成状态。
        will_supersede = False
        old_id = ""

        if own_tx:
            with self.db.tx() as target:
                return self._upsert_on(target, claim, stamp, key, effect)
        return self._upsert_on(conn, claim, stamp, key, effect)

    def _upsert_on(self, target: Any, claim: Claim, stamp: str,
                   key: ClaimKey, effect: Dict[str, int]) -> Dict[str, int]:
        will_supersede = False
        old_id = ""
        row = target.execute(
            "SELECT * FROM claims WHERE scope_key=? AND ckey=? "
            "AND status='current'", (key.scope.key, key.key)).fetchone()

        if row is not None:
            existing = _row_to_claim(row)
            if existing.value_digest() == claim.value_digest():
                new_conf = max(existing.confidence, claim.confidence)
                ev = sorted(set(existing.evidence) | set(claim.evidence))
                if ev:
                    ev = ev[-20:]
                target.execute(
                    "UPDATE claims SET confidence=?, evidence_json=?, "
                    "updated_at=? WHERE id=?",
                    (new_conf, json.dumps(ev, ensure_ascii=False),
                     stamp, row["id"]))
                effect["claims_touched"] = 1
                return effect
            will_supersede = True
            old_id = row["id"]

        gen = self._next_gen(target)
        cid = _claim_id(key, claim.status, stamp, gen)

        if will_supersede:
            target.execute(
                "UPDATE claims SET status='superseded', superseded_by=?, "
                "updated_at=? WHERE id=?", (cid, stamp, old_id))
            claim.supersedes = old_id
            effect["claims_superseded"] = 1

        target.execute(
            "INSERT OR REPLACE INTO claims (id, tenant, subject, stream, "
            "scope_key, ckey, value_json, value_digest, confidence, status, "
            "atom_id, supersedes, superseded_by, created_at, updated_at, "
            "evidence_json, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, key.scope.tenant, key.scope.subject, key.scope.stream,
             key.scope.key, key.key, canonical_json(claim.value),
             claim.value_digest(), float(claim.confidence), claim.status,
             claim.atom_id, claim.supersedes, claim.superseded_by,
             claim.created_at or stamp, stamp,
             json.dumps(claim.evidence, ensure_ascii=False), claim.note))
        claim.updated_at = stamp
        if not claim.created_at:
            claim.created_at = stamp
        effect["claims_added"] = 1

        if claim.atom_id:
            target.execute(
                "INSERT OR IGNORE INTO atom_claims (atom_id, claim_id) "
                "VALUES (?,?)", (claim.atom_id, cid))
        return effect

    def supersede(self, key: ClaimKey, new_value: Any, atom_id: str = "",
                  confidence: float = 0.9) -> Claim:
        """显式取代：把 key 的当前值换成 new_value。"""
        c = Claim(key=key, value=new_value, confidence=confidence,
                  atom_id=atom_id, status="current")
        self.upsert(c)
        got = self.current(key)
        if got is None:
            raise StoreError("取代后仍查不到 current claim：%s" % key,
                             hint="检查 scope 是否一致")
        return got

    def retract(self, key: ClaimKey, reason: str = "") -> bool:
        """撤回：标记 retracted。行保留，检索不再返回。"""
        stamp = iso_now()
        with self.db.tx() as c:
            cur = c.execute(
                "UPDATE claims SET status='retracted', updated_at=?, note=? "
                "WHERE scope_key=? AND ckey=? AND status='current'",
                (stamp, reason[:200], key.scope.key, key.key))
            return cur.rowcount > 0

    # -- 读 -----------------------------------------------------------
    def current(self, key: ClaimKey) -> Optional[Claim]:
        row = self.db.one(
            "SELECT * FROM claims WHERE scope_key=? AND ckey=? "
            "AND status='current'", (key.scope.key, key.key))
        return _row_to_claim(row) if row else None

    def history(self, key: ClaimKey) -> List[Claim]:
        """按时间正序返回该 key 的全部世代。第一代在最前。"""
        rows = self.db.query(
            "SELECT * FROM claims WHERE scope_key=? AND ckey=? "
            "ORDER BY created_at ASC, id ASC", (key.scope.key, key.key))
        return [_row_to_claim(r) for r in rows]

    def list_current(self, scope: Scope, limit: int = 500,
                     prefix: str = "") -> List[Claim]:
        if prefix:
            sql = ("SELECT * FROM claims WHERE scope_key=? AND status='current' "
                   "AND ckey LIKE ? ORDER BY updated_at DESC LIMIT ?")
            params: Tuple[Any, ...] = (scope.key, prefix.rstrip(".") + ".%",
                                       int(limit))
        else:
            sql = ("SELECT * FROM claims WHERE scope_key=? AND status='current' "
                   "ORDER BY updated_at DESC LIMIT ?")
            params = (scope.key, int(limit))
        return [_row_to_claim(r) for r in self.db.query(sql, params)]

    def by_atom(self, atom_id: str) -> List[Claim]:
        rows = self.db.query(
            "SELECT c.* FROM claims c JOIN atom_claims ac ON ac.claim_id=c.id "
            "WHERE ac.atom_id=? ORDER BY c.updated_at DESC", (atom_id,))
        return [_row_to_claim(r) for r in rows]

    def search_value(self, scope: Scope, needle: str,
                     limit: int = 50) -> List[Claim]:
        """按 value 原文模糊查（走 LIKE，只能算兜底）。

        精确比较请用 value_digest；这个接口用于"我记得有个值叫 PG 开头"式查询。
        """
        if not needle:
            return []
        rows = self.db.query(
            "SELECT * FROM claims WHERE scope_key=? AND status='current' "
            "AND value_json LIKE ? ORDER BY updated_at DESC LIMIT ?",
            (scope.key, "%" + needle.replace("%", "\\%") + "%", int(limit)))
        return [_row_to_claim(r) for r in rows]

    # -- 统计 ---------------------------------------------------------
    def counts(self, scope: Optional[Scope] = None) -> Dict[str, int]:
        if scope is None:
            rows = self.db.query(
                "SELECT status, COUNT(*) AS n FROM claims GROUP BY status")
        else:
            rows = self.db.query(
                "SELECT status, COUNT(*) AS n FROM claims WHERE scope_key=? "
                "GROUP BY status", (scope.key,))
        out = {"current": 0, "superseded": 0, "retracted": 0}
        for r in rows:
            out[r["status"]] = int(r["n"])
        return out

    def dangling_supersede(self) -> List[str]:
        """``superseded_by`` 指向不存在的行。链条断了，回溯会中断。"""
        rows = self.db.query(
            "SELECT id FROM claims c WHERE c.superseded_by<>'' "
            "AND NOT EXISTS (SELECT 1 FROM claims x WHERE x.id=c.superseded_by)")
        return [r["id"] for r in rows]
