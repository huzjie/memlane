"""Atom 持久化。

一条规矩：**atom 只追加，不更新**。

唯一允许的"修改"是 tombstone（清空正文，保留骨架）。连这个也不做 UPDATE
而是走单独的方法，命名就叫 ``tombstone``，让调用方在代码里显式看到
"我在做一件不可逆的事"。叫 ``update`` 的通用方法会让它被随手调用。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..contract.atom import Atom, AtomStatus, SourceRef
from ..contract.errors import ContractError, StoreError
from ..contract.scope import Scope
from .db import Database

_COLUMNS = (
    "id", "tenant", "subject", "stream", "scope_key", "kind", "role", "text",
    "created_at", "src_kind", "src_ref", "src_trace", "status", "tokens",
    "digest", "meta_json",
)

# 旧库可能用 input/text 两种列名。这里只是防御性兜底 ——
# 真正的问题在契约层，别指望靠这个兜底兜住所有。
_ALIASES = {"text": ("text", "text_json", "body")}


def _row_to_atom(row: sqlite3.Row) -> Atom:
    keys = row.keys()
    text = ""
    for alias in _ALIASES["text"]:
        if alias in keys and row[alias] is not None:
            text = row[alias]
            break
    meta_raw = row["meta_json"] if "meta_json" in keys else "{}"
    try:
        meta = json.loads(meta_raw or "{}")
    except ValueError:
        meta = {}
    return Atom(
        id=row["id"],
        scope=Scope(row["tenant"], row["subject"], row["stream"]),
        kind=row["kind"],
        text=text,
        created_at=row["created_at"],
        source=SourceRef(row["src_kind"], row["src_ref"], row["src_trace"]),
        role=row["role"],
        status=row["status"],
        tokens=int(row["tokens"] or 0),
        digest=row["digest"],
        meta=meta,
    )


class AtomStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # -- 写 -----------------------------------------------------------
    def insert(self, atom: Atom, conn: Optional[sqlite3.Connection] = None) -> bool:
        """插入一条。已存在（同 id）则跳过并返回 False。

        ``INSERT OR IGNORE`` 而不是先查再插：两条线程同时插同一条记录时，
        先查再插会有一方拿到 IntegrityError。OR IGNORE 让它变成幂等。
        """
        sql = "INSERT OR IGNORE INTO atoms (%s) VALUES (%s)" % (
            ", ".join(_COLUMNS), ", ".join("?" * len(_COLUMNS)))
        params = (
            atom.id, atom.scope.tenant, atom.scope.subject, atom.scope.stream,
            atom.scope.key, atom.kind, atom.role, atom.text, atom.created_at,
            atom.source.kind, atom.source.ref, atom.source.trace, atom.status,
            atom.tokens, atom.digest,
            json.dumps(atom.meta, ensure_ascii=False, sort_keys=True),
        )
        target = conn or self.db.conn()
        cur = target.execute(sql, params)
        if conn is None:
            self.db.commit()
        return cur.rowcount > 0

    def insert_many(self, atoms: Iterable[Atom],
                    conn: Optional[sqlite3.Connection] = None) -> int:
        """批量插入，返回真正新增的条数。

        用 ``executemany`` + 一个事务。逐条 commit 在 500 条上会慢 30 倍，
        因为每次 commit 都是一次 fsync。
        """
        atoms = list(atoms)
        if not atoms:
            return 0
        sql = "INSERT OR IGNORE INTO atoms (%s) VALUES (%s)" % (
            ", ".join(_COLUMNS), ", ".join("?" * len(_COLUMNS)))
        rows = [(
            a.id, a.scope.tenant, a.scope.subject, a.scope.stream,
            a.scope.key, a.kind, a.role, a.text, a.created_at,
            a.source.kind, a.source.ref, a.source.trace, a.status,
            a.tokens, a.digest,
            json.dumps(a.meta, ensure_ascii=False, sort_keys=True),
        ) for a in atoms]
        before = self.count()
        if conn is not None:
            conn.executemany(sql, rows)
        else:
            with self.db.tx() as c:
                c.executemany(sql, rows)
        return self.count() - before

    def tombstone(self, atom_id: str, reason: str = "",
                  requested_by: str = "") -> bool:
        """清空正文，保留骨架与 digest。

        正文置空 + status 改 tombstoned，**digest 不动**。
        这样能证明"内容曾经是 X，现在被清空了"，而不是"内容变成了空"。
        """
        atom = self.get(atom_id)
        if atom is None:
            return False
        from ..contract.timeutil import iso_now
        with self.db.tx() as c:
            c.execute(
                "UPDATE atoms SET text='', status=?, tokens=0, meta_json=? "
                "WHERE id=?",
                (AtomStatus.TOMBSTONED,
                 json.dumps(dict(atom.meta, tombstoned_at=iso_now(),
                                 tombstone_reason=reason),
                            ensure_ascii=False, sort_keys=True),
                 atom_id))
            c.execute(
                "INSERT INTO forget_log (atom_id, reason, requested_by, "
                "created_at, digest) VALUES (?,?,?,?,?)",
                (atom_id, reason, requested_by, iso_now(), atom.digest))
        return True

    # -- 读 -----------------------------------------------------------
    def get(self, atom_id: str) -> Optional[Atom]:
        row = self.db.one("SELECT * FROM atoms WHERE id=?", (atom_id,))
        return _row_to_atom(row) if row else None

    def get_many(self, ids: Sequence[str]) -> Dict[str, Atom]:
        if not ids:
            return {}
        # SQLite 的变量上限是 999（旧版），分批查避免 SQLITE_TOOBIG
        out: Dict[str, Atom] = {}
        chunk = 400
        for i in range(0, len(ids), chunk):
            part = list(ids[i:i + chunk])
            marks = ", ".join("?" * len(part))
            for row in self.db.query(
                    "SELECT * FROM atoms WHERE id IN (%s)" % marks, part):
                a = _row_to_atom(row)
                out[a.id] = a
        return out

    def list_scope(self, scope: Scope, limit: int = 100,
                   newest_first: bool = True,
                   kinds: Optional[Sequence[str]] = None,
                   include_tombstoned: bool = False) -> List[Atom]:
        sql = ["SELECT * FROM atoms WHERE scope_key=?"]
        params: List[Any] = [scope.key]
        if not include_tombstoned:
            sql.append("AND status='active'")
        if kinds:
            sql.append("AND kind IN (%s)" % ", ".join("?" * len(kinds)))
            params.extend(kinds)
        sql.append("ORDER BY created_at %s LIMIT ?" %
                   ("DESC" if newest_first else "ASC"))
        params.append(int(limit))
        return [_row_to_atom(r) for r in self.db.query(" ".join(sql), params)]

    def list_range(self, scope: Scope, since: str = "", until: str = "",
                   limit: int = 500) -> List[Atom]:
        sql = ["SELECT * FROM atoms WHERE scope_key=? AND status='active'"]
        params: List[Any] = [scope.key]
        if since:
            sql.append("AND created_at >= ?")
            params.append(since)
        if until:
            sql.append("AND created_at <= ?")
            params.append(until)
        sql.append("ORDER BY created_at ASC LIMIT ?")
        params.append(int(limit))
        return [_row_to_atom(r) for r in self.db.query(" ".join(sql), params)]

    def scan(self, batch: int = 500,
             after_id: str = "") -> Tuple[List[Atom], str]:
        """按 id 游标分页扫全表，用于重建索引与 GC。

        用 id 游标而不是 OFFSET：OFFSET 在并发删除下会漏行，
        而且深度翻页是 O(n)。
        """
        sql = "SELECT * FROM atoms WHERE id > ? ORDER BY id ASC LIMIT ?"
        rows = self.db.query(sql, (after_id, int(batch)))
        atoms = [_row_to_atom(r) for r in rows]
        next_cursor = atoms[-1].id if atoms else after_id
        return atoms, next_cursor

    # -- 统计 ---------------------------------------------------------
    def count(self, scope: Optional[Scope] = None) -> int:
        if scope is None:
            return int(self.db.scalar("SELECT COUNT(*) FROM atoms", default=0))
        return int(self.db.scalar(
            "SELECT COUNT(*) FROM atoms WHERE scope_key=?", (scope.key,),
            default=0))

    def scopes(self) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT tenant, subject, stream, scope_key, COUNT(*) AS n, "
            "MAX(created_at) AS last FROM atoms "
            "GROUP BY scope_key ORDER BY last DESC")
        return [dict(r) for r in rows]

    def total_tokens(self) -> int:
        return int(self.db.scalar(
            "SELECT COALESCE(SUM(tokens),0) FROM atoms "
            "WHERE status='active'", default=0))

    # -- 标签 ---------------------------------------------------------
    def tag(self, atom_id: str, tag: str, weight: float = 1.0) -> None:
        """打标签。同 atom 同 tag 覆盖权重（upsert）。"""
        tag = tag.strip().lower()
        if not tag:
            raise ContractError("标签不能为空")
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO tags (atom_id, tag, weight) VALUES (?,?,?) "
                "ON CONFLICT(atom_id, tag) DO UPDATE SET weight=excluded.weight",
                (atom_id, tag, float(weight)))

    def tags_of(self, atom_id: str) -> List[Tuple[str, float]]:
        rows = self.db.query(
            "SELECT tag, weight FROM tags WHERE atom_id=? ORDER BY weight DESC",
            (atom_id,))
        return [(r["tag"], float(r["weight"])) for r in rows]

    def by_tag(self, scope: Scope, tag: str, limit: int = 100) -> List[Atom]:
        rows = self.db.query(
            "SELECT a.* FROM atoms a JOIN tags t ON t.atom_id=a.id "
            "WHERE a.scope_key=? AND t.tag=? AND a.status='active' "
            "ORDER BY a.created_at DESC LIMIT ?",
            (scope.key, tag.strip().lower(), int(limit)))
        return [_row_to_atom(r) for r in rows]

    def all_tags(self, scope: Scope, limit: int = 200) -> List[Tuple[str, int]]:
        rows = self.db.query(
            "SELECT t.tag AS tag, COUNT(*) AS n FROM tags t "
            "JOIN atoms a ON a.id=t.atom_id WHERE a.scope_key=? "
            "GROUP BY t.tag ORDER BY n DESC LIMIT ?", (scope.key, int(limit)))
        return [(r["tag"], int(r["n"])) for r in rows]

    # -- 维护 ---------------------------------------------------------
    def orphans(self) -> List[str]:
        """被 claim 引用但已不存在的 atom。出现就说明事务边界错了。"""
        rows = self.db.query(
            "SELECT DISTINCT c.atom_id FROM claims c "
            "LEFT JOIN atoms a ON a.id=c.atom_id "
            "WHERE c.atom_id<>'' AND a.id IS NULL")
        return [r["atom_id"] for r in rows]

    def vacuum(self) -> None:
        """回收空间。只能在没有活动事务时跑。"""
        try:
            self.db.conn().execute("VACUUM")
        except sqlite3.Error as exc:
            raise StoreError("VACUUM 失败：%s" % exc,
                             hint="确认没有其它进程仍在写这个库") from exc
