"""SQLite 连接与事务。

用 SQLite 的三个理由，每个都很具体：

1. **零运维**。记忆层是 agent 的附属组件，不该要求用户先起一个 Postgres。
2. **单文件可搬运**。备份就是 ``cp``，迁移就是发个文件。
3. **WAL 模式下单写多读够用**。agent 的写频率是"每轮对话一次"，
   不是"每秒千次"。

三个必须设的 PRAGMA（少一个都会出事）：

- ``journal_mode=WAL``    否则读写互斥，读的时候写会 ``database is locked``
- ``busy_timeout=5000``   否则并发写直接抛异常而不等待
- ``foreign_keys=ON``     SQLite 默认**不检查**外键，claim 能指向不存在的 atom
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional, Sequence, Tuple


class Database:
    """一个薄封装。不做 ORM，因为 ORM 会把"这一行什么时候查的"藏起来，
    而缓存的正确性依赖这一点。"""

    def __init__(self, path: str, read_only: bool = False) -> None:
        self.path = path
        self.read_only = read_only
        self._local = threading.local()
        self._conns: List[sqlite3.Connection] = []
        self._lock = threading.Lock()
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)

    # -- 连接管理 -----------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        """每线程一个连接。

        sqlite3 连接不能跨线程共享（默认 ``check_same_thread=True``）。
        选择"每线程一个"而不是"全局一个 + 锁"：读多写少的场景下
        锁会成为瓶颈，而且一旦某个线程持锁时抛异常，整库卡死。
        """
        c: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if c is not None:
            return c
        if self.path == ":memory:":
            # 内存库跨连接不共享，用 shared cache 让同进程的线程看到同一份
            uri = "file:memlane_mem?mode=memory&cache=shared"
            c = sqlite3.connect(uri, uri=True, timeout=5.0)
        elif self.read_only:
            uri = "file:%s?mode=ro" % self.path.replace("\\", "/")
            c = sqlite3.connect(uri, uri=True, timeout=5.0)
        else:
            c = sqlite3.connect(self.path, timeout=5.0)
        c.row_factory = sqlite3.Row
        self._apply_pragmas(c)
        self._local.conn = c
        with self._lock:
            self._conns.append(c)
        return c

    def _apply_pragmas(self, c: sqlite3.Connection) -> None:
        cur = c.cursor()
        if not self.read_only and self.path != ":memory:":
            cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA temp_store=MEMORY")
        c.commit()

    def close(self) -> None:
        with self._lock:
            for c in self._conns:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._conns.clear()
        self._local = threading.local()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- 查询 ---------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self.conn().execute(sql, tuple(params))

    def executemany(self, sql: str,
                    rows: Sequence[Sequence[Any]]) -> sqlite3.Cursor:
        return self.conn().executemany(sql, [tuple(r) for r in rows])

    def query(self, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
        return list(self.execute(sql, params).fetchall())

    def one(self, sql: str, params: Sequence[Any] = ()) -> Optional[sqlite3.Row]:
        return self.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] = (),
               default: Any = None) -> Any:
        row = self.one(sql, params)
        if row is None:
            return default
        return row[0] if row[0] is not None else default

    def commit(self) -> None:
        self.conn().commit()

    def rollback(self) -> None:
        try:
            self.conn().rollback()
        except sqlite3.Error:
            pass

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """显式事务。

        ``BEGIN IMMEDIATE`` 而不是默认的 deferred：deferred 事务在第一条写
        语句时才拿写锁，两个线程同时进事务、各自读到旧值、后写的覆盖先写的
        —— 这正是"取代 claim 时两条都还是 current"的成因。
        """
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    def table_exists(self, name: str) -> bool:
        row = self.one(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
        return row is not None

    def tables(self) -> List[str]:
        return [r[0] for r in self.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]

    def stats(self) -> dict:
        out = {}
        for t in self.tables():
            out[t] = self.scalar("SELECT COUNT(*) FROM %s" % t, default=0)
        return out


def connect(path: str, read_only: bool = False) -> Database:
    return Database(path, read_only=read_only)


@contextmanager
def transaction(db: Database) -> Iterator[sqlite3.Connection]:
    with db.tx() as c:
        yield c


def rows_to_dicts(rows: Sequence[sqlite3.Row]) -> List[dict]:
    return [dict(r) for r in rows]


def explain(db: Database, sql: str,
            params: Sequence[Any] = ()) -> List[Tuple[int, str]]:
    """返回查询计划。

    只用来回答一个问题：这个查询走没走索引。
    记忆库到几万条以后，"按 scope 过滤"如果退化成全表扫，
    每次召回都是几十毫秒，P50 看不出来、P99 会超时。
    """
    rows = db.query("EXPLAIN QUERY PLAN " + sql, params)
    return [(int(r[0]), str(r[3])) for r in rows]
